"""Temporary ledgers, pinned loopback peers and an isolated desktop."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
import hmac
import json
import os
import threading
import secrets
import socket
import sqlite3
import time
from types import SimpleNamespace as NS
import uuid

import httpx
import pytest
from fastmcp import FastMCP

from agentstack_mail import app, config, db, peer_stickers as stickers, sticker_sync as sync
from agentstack_mail.peer_mail import PeerDeliveryStore
from agentstack_mail.peer_mail_https import (
    PeerEndpoint, PeerMailHttpsClient, PeerMailHttpsServer, generate_self_signed_ip_cert,
)
from test_peer_stickers import FakeBridge, install_bridge


def ledger(path, label):
    actor = NS(id=7, name="Example", project_id=1, credential_generation=1,
               registration_token=uuid.uuid4().hex)
    with sqlite3.connect(path) as conn:
        conn.executescript("""
            CREATE TABLE mail_instances(id,instance_id);
            CREATE TABLE agents(id,name,project_id,credential_generation,registration_token,retired_at);
            CREATE TABLE messages(body_md);
        """)
        conn.execute("INSERT INTO mail_instances VALUES(1,?)", (label,))
        conn.execute("INSERT INTO agents VALUES(7,'Example',1,1,?,NULL)", (actor.registration_token,))
    return NS(db_path=path, delivery_store=PeerDeliveryStore(path), actor=actor,
              url=f"sqlite:///{path}", config=NS(peers={}, sticker_sources=set(), sticker_target=None, sticker_targets=()))


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(stickers, "sys", NS(platform="linux"))
    with FakeBridge([{"status": "shown"}, {"status": "closed"}]) as bridge:
        path = install_bridge(tmp_path, monkeypatch, bridge.url, secret=secrets.token_hex(32))
        desc = dict(json.loads(path.read_text()), sync=1)
        path.write_text(json.dumps(desc))
        yield NS(path=path, desc=desc, requests=bridge.requests, responses=bridge.responses)


def signed(desktop, **fields):
    body = dict(version=1, generation=desktop.desc["generation"], kind=sync.KIND,
                expires=int(time.time())+5, nonce=secrets.token_hex(16))
    body.update(fields)
    body["mac"] = hmac.digest(bytes.fromhex(desktop.desc["secret"]), stickers._canonical(body), "sha256").hex()
    return body


def send(node, runtime=None):
    return stickers.send(runtime, node.actor, "one", "Question", "Details", database_url=node.url)


def action(metadata, name="reply"):
    return dict(metadata, action=name, operation_id=str(uuid.uuid4()))


def test_http_callback_and_replay(tmp_path, desktop):
    asyncio.run(_http_callback_and_replay(tmp_path, desktop))


async def _http_callback_and_replay(tmp_path, desktop):
    node = ledger(tmp_path/"origin.db", "source")
    assert send(node)["status"] == "shown"
    with sqlite3.connect(node.db_path) as db:
        assert desktop.requests[0]["body"]["created"] == db.execute("SELECT created FROM sticker_requests").fetchone()[0]
    meta = desktop.requests[0]["body"]["sync"]
    server = FastMCP("fixture")
    sync.install(server, None, node.url)
    host = socket.gethostbyname("localhost")
    transport = httpx.ASGITransport(app=server.http_app(), client=(host, 42000))
    async with httpx.AsyncClient(transport=transport, base_url=f"http://{host}:12345") as client:
        async def post(body, **headers):
            return await client.post(sync.PATH, json=body, headers=headers)
        value = action(meta)
        request = signed(desktop, **value)
        assert (await post(value)).status_code == 403
        assert (await post(request, Origin="https://example.invalid")).status_code == 403
        assert (await post(dict(request, action="dismiss"))).status_code == 403
        assert (await post(signed(desktop, generation="expired", **value))).status_code == 403
        assert (await post(signed(desktop, expires=0, **value))).status_code == 403
        assert (await post(signed(desktop, sender="Other", **value))).status_code == 400
        forged = dict(value, key=dict(meta["key"], sender_id=8))
        assert (await post(signed(desktop, **forged))).status_code == 403
        assert (await post(signed(desktop, **dict(value, revision=10)))).status_code == 409
        for _ in range(2):
            response = await post(request)
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
            result = response.json()
            signature = result.pop("mac")
            assert result["nonce"] == request["nonce"] and result["state"] == "replied"
            assert signature == hmac.digest(bytes.fromhex(desktop.desc["secret"]),
                                            stickers._canonical(result), "sha256").hex()
        assert (await post(signed(desktop, **action(meta, "dismiss")))).status_code == 409
    with sqlite3.connect(node.db_path) as conn:
        assert conn.execute("SELECT state,revision,question,detail FROM sticker_requests").fetchall() == [
            ("replied", 2, None, None)]
        assert not conn.execute("SELECT * FROM messages").fetchall()
    assert len(desktop.requests) == 1


def test_concurrent_actions_and_retired_owner(tmp_path, desktop):
    node = ledger(tmp_path/"origin.db", "source")
    send(node)
    meta = desktop.requests[0]["body"]["sync"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda kind: sync.dispatch(None, node.db_path, action(meta, kind)),
                                ("reply", "dismiss")))
    assert sorted(r["code"] for r in results) == [200, 409]
    assert len({r["state"] for r in results}) == 1
    with sqlite3.connect(node.db_path) as conn:
        conn.execute("UPDATE agents SET credential_generation=2")
    assert sync.dispatch(None, node.db_path, action(meta))["code"] == 409


@pytest.mark.parametrize("kind", ["reply", "dismiss", "race"])
def test_phone_commit_closes_one_exact_key(tmp_path, monkeypatch, desktop, kind):
    asyncio.run(_phone_commit_closes_one_exact_key(tmp_path, monkeypatch, desktop, kind))


async def _phone_commit_closes_one_exact_key(tmp_path, monkeypatch, desktop, kind):
    from fastmcp import Client
    path = tmp_path/"fixture.db"
    for k, v in dict(ENV_FILE=tmp_path/"missing", DATABASE_URL="sqlite+aiosqlite:///"+str(path),
                     DB=path, STORAGE_ROOT=tmp_path/"archive", NOTIFICATIONS_ENABLED="false",
                     TOOLS_LOG_ENABLED="false").items():
        monkeypatch.setenv("AGENTSTACK_MAIL_"+k, str(v))
    db.reset_database_state()
    config.clear_settings_cache()
    try:
        async with Client(app.build_mcp_server()) as client:
            project = str(tmp_path/"project")
            async def call(name, **kw):
                result = await client.call_tool(name, dict(project_key=project, **kw))
                return result.structured_content or result.data
            await client.call_tool("ensure_project", dict(human_key=project))
            credential = uuid.uuid4().hex
            actor = await call("register_agent", program="codex", model="fixture", registration_token=credential)
            args = dict(sender_name=actor["name"], sender_token=credential, request_id="one")
            assert (await call("send_sticker", **args, question="Private"))["status"] == "shown"
            with sqlite3.connect(path) as conn:
                handle, revision = conn.execute("SELECT handle,revision FROM sticker_requests").fetchone()
            if kind == "race":
                meta = desktop.requests[0]["body"]["sync"]
                mobile = action(dict(key=handle, revision=revision), "dismiss")
                phone, computer = await asyncio.gather(
                    call("send_sticker", **args, question="Resolve", resolution=mobile),
                    asyncio.to_thread(sync.dispatch, None, path, action(meta)))
                assert sorted([phone.get("code", 200), computer["code"]]) == [200, 409]
                assert len(desktop.requests) == (2 if phone["status"] == "resolved" else 1)
                with sqlite3.connect(path) as conn:
                    assert conn.execute("SELECT count(*) FROM messages").fetchone()[0] == 0
                return
            resolution = action(dict(key=handle, revision=revision), kind)
            if kind == "reply":
                resolution.update(text="Private reply")
            assert (await call("send_sticker", **args, question="Resolve", resolution=resolution))["status"] == "resolved"
            if kind == "reply":
                from fastmcp.exceptions import ToolError
                with pytest.raises(ToolError, match="sticker_conflict"):
                    await call("send_sticker", **args, question="Resolve", resolution=resolution)
            else:
                assert (await call("send_sticker", **args, question="Resolve", resolution=resolution))["code"] == 409
            display, close = [r["body"] for r in desktop.requests]
            assert close == signed(desktop, **{k:v for k,v in close.items() if k!="mac"})
            assert set(close) == {"action","kind","key","nonce","expires","generation","version","mac"}
            assert close["action"] == "close" and close["key"] == display["sync"]["key"]
            assert sync.dispatch(None, path, action(display["sync"]))["code"] == 409
            with sqlite3.connect(path) as conn:
                assert conn.execute("SELECT count(*) FROM messages").fetchone()[0] == int(kind=="reply")
    finally:
        db.reset_database_state()
        config.clear_settings_cache()


def test_owner_closes_only_its_own_sticker(tmp_path, monkeypatch, desktop):
    asyncio.run(_owner_closes_only_its_own_sticker(tmp_path, monkeypatch, desktop))


async def _owner_closes_only_its_own_sticker(tmp_path, monkeypatch, desktop):
    from fastmcp import Client
    path = tmp_path/"fixture.db"
    for k, v in dict(ENV_FILE=tmp_path/"missing", DATABASE_URL="sqlite+aiosqlite:///"+str(path),
                     DB=path, STORAGE_ROOT=tmp_path/"archive", NOTIFICATIONS_ENABLED="false",
                     TOOLS_LOG_ENABLED="false").items():
        monkeypatch.setenv("AGENTSTACK_MAIL_"+k, str(v))
    # Two displays, then every later request acknowledges a close.
    desktop.responses[:] = [{"status": "shown"}, {"status": "shown"}, {"status": "closed"}]
    db.reset_database_state()
    config.clear_settings_cache()
    try:
        async with Client(app.build_mcp_server()) as client:
            project = str(tmp_path/"project")
            async def call(name, **kw):
                result = await client.call_tool(name, dict(project_key=project, **kw))
                return result.structured_content or result.data
            async def agent():
                credential = uuid.uuid4().hex
                actor = await call("register_agent", program="codex", model="fixture",
                                   registration_token=credential)
                return dict(sender_name=actor["name"], sender_token=credential)
            def states():
                with sqlite3.connect(path) as conn:
                    return conn.execute("SELECT sender_name,state,question,detail FROM sticker_requests "
                                        "ORDER BY created,rowid").fetchall()
            def closes():
                return [r["body"]["key"] for r in desktop.requests if r["body"].get("action") == "close"]
            await client.call_tool("ensure_project", dict(human_key=project))
            owner, other = await agent(), await agent()
            close = dict(request_id="one", question="Resolve", close=True)
            # No ledger exists before the first sticker.
            assert await call("send_sticker", **owner, **close) == {"status": "not_found"}
            await call("send_sticker", **owner, request_id="one", question="Private", detail="More")
            owner_key = desktop.requests[0]["body"]["sync"]["key"]
            # Another agent cannot name the owner's sticker, even with the same ID.
            assert await call("send_sticker", **other, **close) == {"status": "not_found"}
            await call("send_sticker", **other, request_id="one", question="Own")
            assert (await call("send_sticker", **other, **close))["state"] == "dismissed"
            assert [row[1] for row in states()] == ["pending", "dismissed"]
            assert owner_key not in closes()
            for extra in (dict(resolution={"action": "dismiss"}), dict(resolution={}),
                          dict(detail=owner["sender_token"])):
                assert await call("send_sticker", **owner, **close, **extra) == {"status": "invalid"}
            assert await call("send_sticker", **owner, **dict(close, request_id="two")) == {"status": "not_found"}
            assert states()[0][1] == "pending"
            display = dict(detail="More", color="mint", file="/work/draft.png")
            for attempt, extra in enumerate((display, {}), 1):
                assert await call("send_sticker", **owner, **close, **extra) == {
                    "status": "closed", "state": "dismissed", "verified_sender": True}
                assert closes().count(owner_key) == attempt
            assert states()[0] == (owner["sender_name"], "dismissed", None, None)
            # Re-sending the original request never shows it again.
            shown = len(desktop.requests)
            again = await call("send_sticker", **owner, request_id="one", question="Private", detail="More")
            assert again["status"] == "dismissed" and len(desktop.requests) == shown

            from fastmcp.exceptions import ToolError
            for actor, key in ((owner, "old"), (other, "foreign")):
                await call("send_sticker", **actor, request_id=key, question="Waiting")
            with sqlite3.connect(path) as conn:
                conn.execute("UPDATE agents SET retired_at=CURRENT_TIMESTAMP WHERE name=?",
                             (owner["sender_name"],))
            old = dict(close, request_id="old")
            assert (await call("send_sticker", **owner, **old))["status"] == "closed"
            assert (await call("send_sticker", **owner, **old))["status"] == "not_found"
            foreign = dict(close, request_id="foreign")
            assert (await call("send_sticker", **owner, **foreign))["status"] == "conflict"
            for key in ("new", "old"):
                with pytest.raises(ToolError):
                    await call("send_sticker", **owner, request_id=key, question="Update")
            with pytest.raises(ToolError):
                await call("send_sticker", **dict(owner, sender_token="wrong"), **old)
            assert [row[1] for row in states()][-2:] == ["dismissed", "pending"]
            with sqlite3.connect(path) as conn:
                conn.execute("UPDATE agents SET credential_generation=credential_generation+1 WHERE name=?",
                             (other["sender_name"],))
            assert (await call("send_sticker", **other, **foreign))["status"] == "conflict"
            assert states()[-1][1] == "pending"
            with sqlite3.connect(path) as conn:
                assert conn.execute("SELECT count(*) FROM messages").fetchone()[0] == 0
    finally:
        db.reset_database_state()
        config.clear_settings_cache()


@pytest.fixture
def pair(tmp_path):
    ip = socket.gethostbyname("localhost")
    source, target = (ledger(tmp_path/(name+".db"), name) for name in ("source", "target"))
    source.config.sticker_target = "target"
    target.config.sticker_sources = {"source"}
    def setup(node, name):
        node.cert = generate_self_signed_ip_cert(tmp_path/(name+".pem"), tmp_path/(name+".key"),
                                                 bind_ip=ip, common_name=name)
        node.name = name
        node.events = []

    def endpoint(node):
        return PeerEndpoint(label=node.name, base_url=getattr(node,"url_tls",f"https://{ip}:443"),
                            ca_cert_path=node.cert["cert_path"], cert_sha256=node.cert["cert_sha256"])

    def receiver(node):
        def deliver(label, data):
            if data.get("kind") == sync.KIND:
                node.events.append((label,data.copy()))
                if getattr(node, "oversize", False):
                    return 200, dict(code=200, state="pending", padding="x"*5000)
                data.pop("kind")
                return 200, sync.dispatch(node,node.db_path,data,label)
            return stickers.receive(node,label,data)
        return deliver

    setup(source, "source")
    setup(target, "target")
    with ExitStack() as stack:
        for node, other in ((source,target),(target,source)):
            server = stack.enter_context(PeerMailHttpsServer(
                bind_ip=ip, port=0, cert_path=node.cert["cert_path"], key_path=node.cert["key_path"],
                peers=[endpoint(other)], on_deliver=receiver(node)))
            node.url_tls = server.base_url
        for node, other in ((source,target),(target,source)):
            node.config.peers[other.name] = endpoint(other)
            node.client = PeerMailHttpsClient(cert_path=node.cert["cert_path"], key_path=node.cert["key_path"],
                                              peers=[endpoint(other)])
        yield source, target


@pytest.mark.parametrize("kind", ["reply", "dismiss"])
@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_pinned_desktop_to_source(pair, desktop, kind, platform, monkeypatch):
    source, target = pair
    monkeypatch.setattr(stickers, "sys", NS(platform=platform))
    assert send(source, source)["status"] == "shown"
    display = desktop.requests[0]["body"].copy()
    signature = display.pop("mac")
    assert signature == hmac.digest(bytes.fromhex(desktop.desc["secret"]),
                                    stickers._canonical(display), "sha256").hex()
    assert display["sender"]["id"] == source.actor.id
    with sqlite3.connect(source.db_path) as db:
        assert display["created"] == db.execute("SELECT created FROM sticker_requests").fetchone()[0]
    meta = display["sync"]
    assert meta["key"] == dict(origin_instance="source",sender_id=7,request_id="one")
    value = action(meta,kind)
    assert sync.dispatch(source,source.db_path,value,"other")["code"] == 403
    assert sync.dispatch(source,source.db_path,value)["code"] == 403
    assert sync.dispatch(target,target.db_path,value,"source")["code"] == 403
    target.config.sticker_sources.clear()
    assert sync.dispatch(target,target.db_path,value)["code"] == 403
    target.config.sticker_sources.add("source")
    raw = stickers._canonical(signed(desktop,**value))
    for _ in range(2):
        receipt = sync.authenticated(target,target.db_path,raw)
        assert receipt["code"] == 200
        assert receipt["state"] == ("replied" if kind=="reply" else "dismissed")
    assert sync.dispatch(target,target.db_path,action(meta))["code"] == 409
    assert all(label=="target" for label,_ in source.events)
    assert not target.events
    with sqlite3.connect(source.db_path) as conn:
        assert conn.execute("SELECT revision,question,detail FROM sticker_requests").fetchone() == (2,None,None)
        assert not conn.execute("SELECT * FROM messages").fetchall()


@pytest.mark.parametrize("connected", [True,False])
def test_forward_close_and_reconcile(pair,desktop,connected):
    source, target = pair
    assert send(source,source)["status"] == "shown"
    meta = desktop.requests[0]["body"]["sync"]
    check = dict(action="check",key=meta["key"])
    assert sync.dispatch(target,target.db_path,check)==dict(code=200,state="pending")
    real_client = target.client
    def offline(*args, **kw):
        raise OSError
    target.client = NS(deliver=offline)
    assert sync.dispatch(target,target.db_path,action(meta)) == {"code": 503}
    target.client = real_client
    assert sync.dispatch(target,target.db_path,check)==dict(code=200,state="pending")
    if not connected:
        desktop.path.unlink()
    with sqlite3.connect(source.db_path) as conn:
        handle, = conn.execute("SELECT handle FROM sticker_requests").fetchone()
        conn.execute("UPDATE sticker_requests SET state='dismissed',revision=2,question=NULL,detail=NULL")
    sync.phone_commit(source,source.url,handle)
    assert target.events == [("source",dict(kind=sync.KIND,action="close",key=meta["key"]))]
    assert len(desktop.requests)==(2 if connected else 1)
    if connected:
        assert desktop.requests[-1]["body"]["key"]==meta["key"]
    else:
        assert sync.authenticated(target,target.db_path,stickers._canonical(signed(desktop,**check)))["code"]==403
        desktop.desc.update(generation="new",secret=secrets.token_hex(32))
        desktop.path.write_text(json.dumps(desktop.desc))
        desktop.path.chmod(0o600)
    result = sync.authenticated(target,target.db_path,stickers._canonical(signed(desktop,**check)))
    assert (result["code"],result["state"]) == (200,"dismissed")
    assert send(source,source)=={"status":"dismissed"}


@pytest.mark.parametrize("state", ["dismissed", "replied"])
def test_recover_pre_upgrade_route_once(pair, desktop, state):
    source, target = pair
    assert send(source, source)["status"] == "shown"
    key = desktop.requests[0]["body"]["sync"]["key"]
    denied = set()
    asyncio.run(sync._retry_batch(source, denied))
    assert not target.events  # Still pending.
    with closing(sqlite3.connect(source.db_path)) as conn, conn:
        conn.execute("DROP TABLE sticker_close_acks")
        conn.execute("""UPDATE sticker_requests SET state=?, resolved=unixepoch()-60,
                        revision=8, question=NULL, detail=NULL""", (state,))
    original = source.config.peers["target"]
    source.config.peers["target"] = NS(cert_sha256=secrets.token_hex(32))
    asyncio.run(sync._retry_batch(source, denied))
    assert not target.events
    source.config.peers["target"] = original
    desktop.path.unlink()
    asyncio.run(sync._retry_batch(source, denied))
    assert len(target.events) == 1 and len(desktop.requests) == 1
    assert len(sync._pending_closes(source.db_path)) == 1
    target.events.clear()
    desktop.path.write_text(json.dumps(desktop.desc))
    desktop.path.chmod(0o600)
    asyncio.run(sync._retry_batch(source, denied))
    asyncio.run(sync._retry_batch(source, set()))
    assert target.events == [("source", dict(kind=sync.KIND, action="close", key=key))]
    assert len(desktop.requests) == 2 and desktop.requests[1]["body"]["key"] == key
    assert not sync._pending_closes(source.db_path)


def test_legacy_bridge_retries_only_the_unsupported_timestamp(monkeypatch):
    calls = []
    def exchange(desc, fields, deadline):
        calls.append(fields.copy())
        return {"status": "invalid" if "created" in fields else "shown"}
    monkeypatch.setattr(stickers, "_bridge_exchange", exchange)
    data = dict(question="Review?", detail=None, created=1797809100, sync={"revision": 1})
    assert stickers._post_bridge({"sync": 1}, data, {}, "one") == "shown"
    assert calls[0] == dict(calls[1], created=1797809100)
    assert calls[1]["sync"] == data["sync"]


def test_legacy_display_fallback(tmp_path,desktop):
    node=ledger(tmp_path/"legacy.db","legacy")
    desc=desktop.desc.copy()
    del desc["sync"]
    desktop.path.write_text(json.dumps(desc))
    assert send(node)["status"]=="shown"
    assert "sync" not in desktop.requests[0]["body"]
    assert sync.authenticated(None,node.db_path,b"{}")["code"]==403
    peer=ledger(tmp_path/"origin.db","other")
    peer.config.sticker_target="legacy"
    peer.config.peers["legacy"] = NS(cert_sha256=secrets.token_hex(32))
    attempts=[]
    def deliver(label,data,**kwargs):
        attempts.append(data.copy())
        return {"status":"invalid" if "sync" in data else "shown"}
    peer.client=NS(deliver=deliver)
    assert send(peer,peer)["status"]=="shown"
    assert len(attempts)==3 and "created" in attempts[0]
    assert "created" not in attempts[1] and "sync" in attempts[1] and "sync" not in attempts[2]


def test_mac_helper_metadata_and_authenticated_close(tmp_path, desktop, monkeypatch):
    node = ledger(tmp_path/"local.db", "local")
    monkeypatch.setattr(stickers, "sys", NS(platform="darwin"))
    items = []
    monkeypatch.setattr(stickers, "_display", lambda item, **kw: items.append(item) or "shown")
    assert send(node)["status"] == "shown"
    with sqlite3.connect(node.db_path) as db:
        assert items[0]["created"] == db.execute("SELECT created FROM sticker_requests").fetchone()[0]
    meta = items[0]["sync"]
    assert meta["key"] == dict(origin_instance="local", sender_id=7, request_id="one")
    assert sync.authenticated(None, node.db_path, stickers._canonical(
        signed(desktop, **action(meta, "dismiss"))))["state"] == "dismissed"


@pytest.fixture
def mail_pair(tmp_path_factory, monkeypatch, desktop, request):
    """Run the two actual local Mail HTTP servers with an opt-in destination."""
    import test_peer_mail as peers
    import sys
    if not sys.platform.startswith("linux"):
        pytest.skip("This pair uses the Linux display bridge")
    start = peers._start_mail_node

    def configured(root, **kw):
        path = root/"peer-mail.json"
        config = json.loads(path.read_text())
        desc = desktop.desc
        if kw["label"] == "peer-a":
            config["sticker_sources"] = ["peer-b"]
        elif "origin_screen" in request.fixturenames:
            config["sticker_targets"] = ["@self", config.pop("sticker_target")]
            desc = request.getfixturevalue("origin_screen").desc
        path.write_text(json.dumps(config))
        if kw["label"] == "peer-a" or "origin_screen" in request.fixturenames:
            directory = root/"home"/".agentstack"/"runtime"
            directory.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            directory.mkdir(mode=0o700)
            descriptor = directory/"sticker-bridge.json"
            descriptor.write_text(json.dumps(desc))
            descriptor.chmod(0o600)
        node = start(root, **kw)
        node.restart = lambda: start(root, **kw)
        return node

    monkeypatch.setattr(peers, "_start_mail_node", configured)
    host = socket.gethostbyname("localhost")
    fake = [(f"http://{host}:{port}", []) for port in peers._free_ports(2)]
    yield from peers._start_pair(tmp_path_factory, fake)


@pytest.fixture
def origin_screen(desktop):
    with FakeBridge([{"idle_seconds": 0}, {"status": "shown"}, {"status": "closed"}]) as bridge:
        bridge.desc = dict(desktop.desc, url=bridge.url, secret=secrets.token_hex(32))
        yield bridge


@pytest.mark.parametrize("scenario", ["local", "remote", "restart"])
def test_mirror_over_isolated_mail_pair(origin_screen, mail_pair, desktop, scenario):
    import test_peer_mail as peers

    target, source = mail_pair
    # Equal idle times select both screens under the existing routing policy.
    desktop.responses.insert(0, {"idle_seconds": 0})
    actor = source.register("TestSender", program="codex")
    args = dict(project_key=source.project_key, sender_name=actor["name"],
                sender_token=actor["registration_token"], request_id="one", question="Example")
    assert source.call("send_sticker", args)["status"] == "shown"
    meta = origin_screen.requests[1]["body"]["sync"]
    assert len(desktop.requests) == 2 and desktop.requests[1]["body"]["sync"] == meta
    if scenario == "restart":
        target.proc.terminate()
        target.proc.wait(timeout=8)
    node, screen, other = ((target, desktop, origin_screen) if scenario == "remote"
                           else (source, origin_screen, desktop))
    endpoint = node.mcp_url.removesuffix("/mcp") + sync.PATH
    operation = "dismiss" if scenario == "local" else "reply"
    response = httpx.post(endpoint, json=signed(screen, **action(meta, operation)), trust_env=False)
    expected = "dismissed" if operation == "dismiss" else "replied"
    assert response.status_code == 200 and response.json()["state"] == expected
    if scenario == "restart":
        assert len(other.requests) == 2
        target.proc = target.restart().proc
        peers._wait_liveness(target.mcp_port, target.proc, log_path=target.log_path,
                             deadline=time.monotonic() + 30)
    deadline = time.monotonic() + (25 if scenario == "restart" else 2)
    while len(other.requests) < 3 and time.monotonic() < deadline:
        time.sleep(.05)
    assert len(other.requests) == 3
    close = other.requests[2]["body"]
    assert close["action"] == "close" and close["key"] == meta["key"]
    assert not {"question", "detail", "file", "color"}.intersection(close)


def test_protocol_over_isolated_mail_pair(mail_pair, desktop):
    target, source = mail_pair
    actor = source.register("TestSender", program="codex")
    args = dict(project_key=source.project_key, sender_name=actor["name"],
                sender_token=actor["registration_token"], request_id="one", question="Example")
    assert source.call("send_sticker", args)["status"] == "shown"
    meta = desktop.requests[0]["body"]["sync"]
    endpoint = target.mcp_url.removesuffix("/mcp") + sync.PATH
    response = httpx.post(endpoint, json=signed(desktop, **action(meta, "dismiss")), trust_env=False)
    assert response.status_code == 200 and response.json()["state"] == "dismissed"
    assert source.call("send_sticker", args)["status"] == "dismissed"
    assert len(desktop.requests) == 1


@pytest.mark.parametrize("method", ["mcp", "cli"])
def test_owner_close_over_isolated_mail_pair(mail_pair, desktop, tmp_path, method):
    from dashboard import mobile_stickers

    _, source = mail_pair
    actor = source.register("TestSender", program="codex")
    args = dict(project_key=source.project_key, sender_name=actor["name"],
                sender_token=actor["registration_token"], request_id="decision-1")

    def phone_items():
        with closing(sqlite3.connect(source.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            return mobile_stickers.page(conn)["items"]

    show = dict(args, question="Example", color="mint")
    assert source.call("send_sticker", show) == {"status": "shown", "stored": True}
    key = desktop.requests[0]["body"]["sync"]["key"]
    assert len(phone_items()) == 1
    if method == "mcp":
        # Omitting the required question fails before the owner close handler.
        ok, error = source.call_raw("send_sticker", dict(args, close=True))
        assert not ok and "question" in str(error)
        other = source.register("OtherSender", program="codex")
        wrong_owner = dict(args, question="Close", close=True, sender_name=other["name"],
                           sender_token=other["registration_token"])
        assert source.call("send_sticker", wrong_owner) == {"status": "not_found"}
        assert len(phone_items()) == len(desktop.requests) == 1
        result = source.call("send_sticker", dict(show, close=True))
    else:
        import test_sticker_cli as cli
        home, tool, runtime = cli._install(tmp_path, source.mcp_url, source.project_key)
        cli._store(runtime, actor["name"], actor["registration_token"])
        proc = cli._run(tmp_path, home, tool, "--request-id", args["request_id"], "--close",
                        AGENT_NAME=actor["name"], secrets=(actor["registration_token"],))
        assert proc.returncode == 0, proc.stderr
        result = json.loads(proc.stdout)
    assert result == {"status": "closed", "state": "dismissed", "verified_sender": True}
    assert not phone_items()
    # The display notification can finish after the ledger commit returns.
    deadline = time.monotonic() + sync.CLOSE_TIMEOUT
    while len(desktop.requests) < 2 and time.monotonic() < deadline:
        time.sleep(.01)
    assert len(desktop.requests) == 2
    close = desktop.requests[1]["body"]
    assert close["action"] == "close" and close["key"] == key
    assert not {"question", "detail", "file", "color"}.intersection(close)


def test_fanout_excludes_reporting_screen_and_unselected_peer(tmp_path, desktop):
    node = ledger(tmp_path/"source.db", "source")
    desktop.responses.insert(0, {"idle_seconds": None})
    node.config.sticker_targets = ("@self", "east", "west", "sleeping")
    node.config.peers = {k: NS(cert_sha256=secrets.token_hex(32)) for k in ("east", "west", "sleeping")}
    events = []

    def deliver(label, payload, **kwargs):
        if payload == stickers.PROBE:
            return {"status": "app_offline"} if label == "sleeping" else {"idle_seconds": None}
        if payload["kind"] == stickers.KIND:
            return {"status": "shown"}
        events.append((label, payload))
        return {"code": 200}

    node.client = NS(deliver=deliver)
    assert send(node, node)["status"] == "shown"
    assert desktop.requests[0]["body"]["kind"] == "sticker-probe-v1"
    meta = desktop.requests[1]["body"]["sync"]
    value = action(meta, "dismiss")
    assert sync.dispatch(node, node.db_path, value, "sleeping") == {"code": 403}
    for _ in range(2):
        assert sync.dispatch(node, node.db_path, value, "east") == {"code": 200, "state": "dismissed"}
    assert events == [("west", dict(kind=sync.KIND, action="close", key=meta["key"]))]
    assert [request["body"].get("action") for request in desktop.requests] == [None, None, "close"]

def inbound(index):
    key = dict(origin_instance="source", sender_id=7, request_id=str(index))
    return dict(kind=stickers.KIND, sender="Example", id=7, request=str(index),
                question="Sample", detail=None, sync=dict(key=key, revision=index))


def test_routes_only_for_admitted_receipts(tmp_path, desktop):
    node = ledger(tmp_path/"target.db", "target")
    node.config.sticker_sources = {"source"}
    node.config.peers["source"] = NS(cert_sha256=secrets.token_hex(32))

    def receive(data):
        return stickers.receive(node, "source", data)[1]["status"]

    original = inbound(1)
    assert receive(original) == receive(original) == "shown"
    for change in (dict(origin_instance="different"), dict(origin_instance="target")):
        altered = inbound(1)
        altered["sync"]["key"].update(change)
        assert receive(altered) == "id_conflict"
    assert receive(dict(original, sync=dict(original["sync"], revision=2))) == "id_conflict"
    assert receive(dict(original, question="Other")) == "id_conflict"
    for i in range(2,7):
        receive(inbound(i))
    assert receive(inbound(7)) == "rate_limited"
    assert len(desktop.requests) == 6
    with sqlite3.connect(node.db_path) as conn:
        assert conn.execute("SELECT count(*) FROM peer_stickers").fetchone() == (6,)
        assert conn.execute("SELECT origin_instance,revision FROM sticker_sync_routes ORDER BY revision").fetchall() == [
            ("source", i) for i in range(1,7)]
        conn.execute("UPDATE peer_stickers SET created=0")
        conn.execute("""CREATE TRIGGER refuse_claim BEFORE INSERT ON peer_stickers
                     BEGIN SELECT RAISE(ABORT, 'fixture'); END""")
    assert receive(inbound(8)) == "storage_unavailable"
    with sqlite3.connect(node.db_path) as conn:
        assert conn.execute("SELECT count(*) FROM sticker_sync_routes").fetchone() == (6,)


def test_repaired_peer_label_cannot_reuse_route(pair, desktop):
    source, target = pair
    assert send(source, source)["status"] == "shown"
    meta = desktop.requests[0]["body"]["sync"]
    check = dict(action="check", key=meta["key"])
    source.oversize = True
    assert sync.dispatch(target, target.db_path, check) == {"code": 503}
    source.oversize = False
    new = NS(cert_sha256=secrets.token_hex(32))
    target.config.peers["source"] = new
    assert sync.dispatch(target, target.db_path, check) == {"code": 403}
    assert sync.dispatch(target, target.db_path, dict(check,action="close"),"source") == {"code": 403}
    source.config.peers["target"] = new
    for message in (check, action(meta), action(meta, "dismiss")):
        assert sync.dispatch(source, source.db_path, message, "target") == {"code": 403}
    with sqlite3.connect(source.db_path) as conn:
        handle, = conn.execute("SELECT handle FROM sticker_requests").fetchone()
        conn.execute("UPDATE sticker_requests SET state='dismissed', revision=2")
    sync.phone_commit(source, source.url, handle)
    assert not target.events and len(desktop.requests) == 1


def test_fifo_and_writable_parents_are_rejected(desktop):
    for directory in (desktop.path.parent, desktop.path.parent.parent):
        directory.chmod(0o720)
        assert stickers._load_bridge()[0] == "invalid"
        directory.chmod(0o700)
    desktop.path.unlink()
    os.mkfifo(desktop.path, mode=0o600)
    start = time.monotonic()
    assert stickers._load_bridge()[0] == "invalid"
    assert time.monotonic()-start < .5


def test_absolute_response_deadline_and_size():
    from agentstack_mail.peer_mail_https import sticker_response
    start_line = b"HTTP/1.1 200 OK\r\n"
    for data in (b"Content-Length: 4097\r\n\r\n", b"X: "+b"x"*8192+b"\r\n\r\n",
                 b"Transfer-Encoding: chunked\r\n\r\n1001\r\n"+b"x"*4097+b"\r\n0\r\n\r\n"):
        left, right = socket.socketpair()
        # A full response can exceed the macOS socketpair send buffer.
        with left, right:
            left.settimeout(2)
            writer = threading.Thread(target=left.sendall, args=(start_line + data,), daemon=True)
            writer.start()
            try:
                with pytest.raises(OSError):
                    sticker_response(right, time.monotonic() + 1)
            finally:
                writer.join(timeout=3)
                assert not writer.is_alive()
    left, right = socket.socketpair()
    stop = threading.Event()

    def trickle():
        while not stop.wait(.02):
            left.sendall(b"x")

    with left, right, ThreadPoolExecutor(max_workers=1) as pool:
        left.sendall(start_line+b"Content-Length: 100\r\n\r\n")
        job = pool.submit(trickle)
        start = time.monotonic()
        try:
            with pytest.raises(TimeoutError):
                sticker_response(right,start+.15)
        finally:
            stop.set()
            job.result(timeout=1)
        assert time.monotonic()-start < .6


def test_committed_action_never_joins_stalled_targets(tmp_path, desktop, monkeypatch):
    node = ledger(tmp_path/"origin.db", "origin")
    desktop.responses.insert(0, {"idle_seconds": None})
    node.config.sticker_targets = ("@self","east","west")
    node.config.peers = {p:NS(cert_sha256=secrets.token_hex(32)) for p in ("east","west")}
    stop = threading.Event()
    calls = []

    def deliver(label, payload, **kw):
        if payload == stickers.PROBE:
            return {"idle_seconds": None}
        if payload["kind"] == stickers.KIND:
            return {"status": "shown"}
        calls.append(label)
        stop.wait(2)
        return {"code": 503}

    node.client = NS(deliver=deliver)
    assert send(node,node)["status"] == "shown"
    meta = desktop.requests[1]["body"]["sync"]
    monkeypatch.setattr(sync, "CLOSE_TIMEOUT", 1.0)
    start = time.monotonic()
    try:
        result = sync.dispatch(node,node.db_path,action(meta,"dismiss"))
        assert result == {"code": 200, "state": "dismissed"}
        assert time.monotonic()-start < .6
        assert sorted(calls) == ["east","west"]
        with sqlite3.connect(node.db_path) as conn:
            assert conn.execute("SELECT state FROM sticker_requests").fetchone() == ("dismissed",)
    finally:
        stop.set()

def test_local_close_does_not_block_committed_result(tmp_path, desktop, monkeypatch):
    node = ledger(tmp_path/"local.db", "local")
    assert send(node)["status"] == "shown"
    with sqlite3.connect(node.db_path) as conn:
        handle, = conn.execute("SELECT handle FROM sticker_requests").fetchone()
        conn.execute("UPDATE sticker_requests SET state='dismissed', revision=2")
    with FakeBridge([{"status": "closed"}], delay=.8) as stalled:
        desktop.path.write_text(json.dumps(dict(desktop.desc, url=stalled.url)))
        monkeypatch.setattr(sync, "CLOSE_TIMEOUT", .25)
        start = time.monotonic()
        sync.phone_commit(node, node.url, handle)
        assert time.monotonic()-start < .5
        assert len(stalled.requests) == 1
    assert send(node) == {"status": "dismissed"}


def test_legacy_peer_route_cannot_acquire_current_pin(pair, desktop):
    source, target = pair
    assert send(source,source)["status"] == "shown"
    meta = desktop.requests[0]["body"]["sync"]
    for node in (source, target):
        with sqlite3.connect(node.db_path) as conn:
            conn.execute("ALTER TABLE sticker_sync_routes DROP COLUMN pin")
    assert sync.dispatch(source,source.db_path,action(meta),"target")["code"] == 403
    assert sync.dispatch(target,target.db_path,action(meta))["code"] == 403
    assert sync.bind(source.db_path, "target", dict(id=7, request="one", sender="Example"), source) is None

def test_preconnect_release_removes_route_in_receipt_transaction(tmp_path, desktop, monkeypatch):
    node = ledger(tmp_path/"receiver.db", "receiver")
    node.config.sticker_sources = {"source"}
    node.config.peers["source"] = NS(cert_sha256=secrets.token_hex(32))
    connect = node.delivery_store._connect
    transactions = []

    def traced():
        conn = connect()
        conn.set_trace_callback(transactions.append)
        return conn

    monkeypatch.setattr(node.delivery_store, "_connect", traced)
    with monkeypatch.context() as patch:
        patch.setattr(stickers, "_post_bridge", lambda *a: stickers._BRIDGE_UNREACHABLE)
        assert stickers.receive(node, "source", inbound(1))[1] == {"status": "app_offline"}
    with sqlite3.connect(node.db_path) as conn:
        for table in ("sticker_sync_routes", "peer_stickers"):
            assert not conn.execute(f"SELECT 1 FROM {table}").fetchone()
    first_commit = transactions.index("COMMIT")
    assert any("INSERT INTO sticker_sync_routes" in sql for sql in transactions[:first_commit])
    assert any("INSERT INTO peer_stickers" in sql for sql in transactions[:first_commit])
    assert stickers.receive(node, "source", inbound(1))[1] == {"status": "shown"}
