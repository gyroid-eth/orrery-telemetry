"""Temporary ledgers, pinned loopback peers and an isolated desktop."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import hmac
import json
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
              url=f"sqlite:///{path}", config=NS(sticker_sources=set(), sticker_target=None, sticker_targets=()))


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(stickers, "sys", NS(platform="linux"))
    with FakeBridge([{"status": "shown"}, {"status": "closed"}]) as bridge:
        path = install_bridge(tmp_path, monkeypatch, bridge.url, secret=secrets.token_hex(32))
        desc = dict(json.loads(path.read_text()), sync=1)
        path.write_text(json.dumps(desc))
        yield NS(path=path, desc=desc, requests=bridge.requests)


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


@pytest.mark.asyncio
async def test_http_callback_and_replay(tmp_path, desktop):
    node = ledger(tmp_path/"origin.db", "source")
    assert send(node)["status"] == "shown"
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


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["reply", "dismiss", "race"])
async def test_phone_commit_closes_one_exact_key(tmp_path, monkeypatch, desktop, kind):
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
            node.client = PeerMailHttpsClient(cert_path=node.cert["cert_path"], key_path=node.cert["key_path"],
                                              peers=[endpoint(other)])
        yield source, target


@pytest.mark.parametrize("kind", ["reply", "dismiss"])
def test_pinned_desktop_to_source(pair, desktop, kind):
    source, target = pair
    assert send(source, source)["status"] == "shown"
    meta = desktop.requests[0]["body"]["sync"]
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
    attempts=[]
    def deliver(label,data,**kwargs):
        attempts.append(data.copy())
        return {"status":"invalid" if "sync" in data else "shown"}
    peer.client=NS(deliver=deliver)
    assert send(peer,peer)["status"]=="shown"
    assert len(attempts)==2 and "sync" in attempts[0] and "sync" not in attempts[1]


def test_mac_helper_metadata_and_authenticated_close(tmp_path, desktop, monkeypatch):
    node = ledger(tmp_path/"local.db", "local")
    monkeypatch.setattr(stickers, "sys", NS(platform="darwin"))
    items = []
    monkeypatch.setattr(stickers, "_display", lambda item, **kw: items.append(item) or "shown")
    assert send(node)["status"] == "shown"
    meta = items[0]["sync"]
    assert meta["key"] == dict(origin_instance="local", sender_id=7, request_id="one")
    assert sync.authenticated(None, node.db_path, stickers._canonical(
        signed(desktop, **action(meta, "dismiss"))))["state"] == "dismissed"


def test_protocol_over_isolated_mail_pair(tmp_path_factory, monkeypatch, desktop):
    """Run the two actual local Mail HTTP servers with an opt-in destination."""
    import test_peer_mail as peers
    import sys
    if not sys.platform.startswith("linux"):
        pytest.skip("This pair uses the Linux display bridge")
    start = peers._start_mail_node

    def configured(root, **kw):
        if kw["label"] == "peer-a":
            path = root/"peer-mail.json"
            path.write_text(json.dumps(dict(json.loads(path.read_text()), sticker_sources=["peer-b"])))
            directory = root/"home"/".agentstack"/"runtime"
            directory.mkdir(parents=True)
            descriptor = directory/"sticker-bridge.json"
            descriptor.write_text(json.dumps(desktop.desc))
            descriptor.chmod(0o600)
        return start(root, **kw)

    monkeypatch.setattr(peers, "_start_mail_node", configured)
    from contextlib import contextmanager
    host = socket.gethostbyname("localhost")
    fake = [(f"http://{host}:{port}", []) for port in peers._free_ports(2)]
    with contextmanager(peers._start_pair)(tmp_path_factory, fake) as (target, source):
        actor = source.register("TestSender",program="codex")
        args = dict(project_key=source.project_key,sender_name=actor["name"],
                    sender_token=actor["registration_token"],request_id="one",question="Example")
        assert source.call("send_sticker",args)["status"] == "shown"
        meta = desktop.requests[0]["body"]["sync"]
        endpoint = target.mcp_url.removesuffix("/mcp")+sync.PATH
        response = httpx.post(endpoint, json=signed(desktop,**action(meta,"dismiss")),trust_env=False)
        assert response.status_code == 200 and response.json()["state"] == "dismissed"
        assert source.call("send_sticker",args)["status"] == "dismissed"
        assert len(desktop.requests) == 1


def test_fanout_excludes_reporting_screen_and_unselected_peer(tmp_path, desktop):
    node = ledger(tmp_path/"source.db", "source")
    node.config.sticker_targets = ("@self", "east", "west", "sleeping")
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
    meta = desktop.requests[0]["body"]["sync"]
    value = action(meta, "dismiss")
    assert sync.dispatch(node, node.db_path, value, "sleeping") == {"code": 403}
    for _ in range(2):
        assert sync.dispatch(node, node.db_path, value, "east") == {"code": 200, "state": "dismissed"}
    assert events == [("west", dict(kind=sync.KIND, action="close", key=meta["key"]))]
    assert [request["body"].get("action") for request in desktop.requests] == [None, "close"]
