"""Desktop sticker receipts. Only a recorded display route may reach its origin."""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import closing
import hashlib
import hmac
from ipaddress import ip_address
import json
import re
import secrets
import sqlite3
import time
import uuid

from .local_http import request_from_own_page
from .peer_mail import sqlite_path_from_database_url
from .peer_mail_https import PeerMailDeliveryError

CLOSE_TIMEOUT = 1.0
CLOSE_FOREGROUND_WAIT = 0.1
PATH = "/telemetry/sticker/sync"
KIND = "sticker-sync-v1"
KEY = ("origin_instance", "sender_id", "request_id")
WHERE = "origin_instance=? AND sender_id=? AND request_id=?"
SCHEMA = """CREATE TABLE IF NOT EXISTS sticker_sync_routes (
    origin_instance TEXT, sender_id INTEGER, request_id TEXT, revision INTEGER,
    peer TEXT, inbound INTEGER, pin TEXT, PRIMARY KEY(origin_instance,sender_id,request_id,peer))"""


def valid_key(key):
    return (isinstance(key, dict) and set(key) == set(KEY)
            and type(key["sender_id"]) is int and 0 < key["sender_id"] < 2**63
            and isinstance(key["origin_instance"], str)
            and re.fullmatch("[a-zA-Z0-9_-]{1,64}", key["origin_instance"])
            and isinstance(key["request_id"], str)
            and re.fullmatch("[a-zA-Z0-9_-]{1,48}", key["request_id"]) is not None)


def _values(key):
    return tuple(key[k] for k in KEY)


def _db(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, timeout=1)


def _pin(runtime, peer):
    if not peer:
        return ""
    endpoint = getattr(runtime.config, "peers", {}).get(peer) if runtime else None
    value = endpoint.cert_sha256 if endpoint else None
    return value if isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) else None


def bind(path, peer, data, runtime):
    """Record an outbound peer target before the display POST."""
    with closing(_db(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        return bind_receipt(db, peer, data, runtime, claim=True)


def bind_receipt(db, peer, data, runtime, *, claim):
    """Use the receipt transaction. Replays only verify the existing binding."""
    pin = _pin(runtime, peer)
    if pin is None:
        return None
    incoming = data.get("sync")
    identity = db.execute("SELECT instance_id FROM mail_instances WHERE id=1").fetchone()
    if not identity:
        return None
    if incoming is None:
        key = dict(zip(KEY, (identity[0], data["id"], data["request"])))
        row = db.execute("SELECT revision FROM sticker_requests WHERE " + WHERE +
                         " AND state='pending' AND sender_name=?", (*_values(key), data["sender"])).fetchone()
        if not row:
            return None
        revision = row[0]
    else:
        if not isinstance(incoming, dict) or set(incoming) != {"key", "revision"}:
            return None
        key, revision = incoming["key"], incoming["revision"]
        if (not valid_key(key) or not peer or key["sender_id"] != data["id"]
                or key["request_id"] != data["request"] or type(revision) is not int
                or not 0 < revision < 2**63 or identity[0] == key["origin_instance"]):
            return None
    db.execute(SCHEMA)
    if "pin" not in {r[1] for r in db.execute("PRAGMA table_info(sticker_sync_routes)")}:
        # Legacy peer labels provide no proof of certificate continuity.
        db.execute("ALTER TABLE sticker_sync_routes ADD COLUMN pin TEXT")
    existing = db.execute("SELECT peer,revision,inbound,pin FROM sticker_sync_routes WHERE " + WHERE,
                          _values(key)).fetchall()
    found = False
    for label, rev, inbound, saved in existing:
        if rev != revision or inbound != bool(incoming) or (inbound and label != peer):
            return None
        if label == peer:
            if peer and saved != pin:
                return None
            found = True
    if not found:
        if not claim:
            return None
        db.execute("INSERT INTO sticker_sync_routes VALUES(?,?,?,?,?,?,?)",
                   (*_values(key), revision, peer, int(incoming is not None), pin))
    return dict(key=key, revision=revision)


def _allowed(runtime, peer, inbound, pin):
    if not peer:
        return not inbound
    if not runtime or not pin or pin != _pin(runtime, peer):
        return False
    cfg = runtime.config
    if inbound:
        return peer in cfg.sticker_sources
    return peer == getattr(cfg, "sticker_target", None) or peer in cfg.sticker_targets


def _forward(runtime, peer, message, deadline):
    try:
        result = runtime.client.deliver(peer, dict(message, kind=KIND), deadline=deadline)
        code, state = result.get("code"), result.get("state")
        if type(code) is int and code in (403, 503):
            return {"code": code}
        if type(code) is int and code in (200, 409):
            if message["action"] == "close" or (code == 409 and state is None):
                return {"code": code}
            if state in ("pending", "replied", "dismissed") and (
                    code == 409 or message["action"] == "check"
                    or state == {"reply": "replied", "dismiss": "dismissed"}.get(message["action"])):
                return dict(code=code, state=state)
    except (PeerMailDeliveryError, OSError, ValueError, TypeError, AttributeError):
        pass
    return {"code": 503}


def _close(key, deadline):
    from . import peer_stickers as stickers
    kind, desc = stickers._load_bridge()
    if kind != "ok" or desc.get("sync") != 1:
        return {"code": 503}
    payload = dict(version=1, generation=desc["generation"], nonce=secrets.token_hex(16),
                   expires=int(time.time()) + 5, kind=KIND, action="close", key=key)
    result = stickers._signed_post(desc, payload, deadline)
    return {"code": 200 if result == "closed" else 503}


def _notify(runtime, key, targets, exclude=None):
    """Best-effort invalidation after commit. Reconciliation covers lost events."""
    try:
        deadline = time.monotonic() + CLOSE_TIMEOUT

        def send(peer):
            if time.monotonic() >= deadline:
                return
            if peer:
                return _forward(runtime, peer, dict(action="close", key=key), deadline)
            return _close(key, deadline)

        destinations = [peer for peer, pin in targets
                        if peer != exclude and _allowed(runtime, peer, False, pin)]
        if destinations:
            pool = ThreadPoolExecutor(max_workers=min(8, len(destinations)))
            try:
                jobs = [pool.submit(send, peer) for peer in destinations]
                # A committed action need not wait for a stalled display.
                wait(jobs, timeout=max(0, min(CLOSE_FOREGROUND_WAIT, deadline - time.monotonic())))
            finally:
                pool.shutdown(wait=False)
    except (OSError, sqlite3.Error, ValueError, RuntimeError):
        pass


def phone_commit(runtime, url, handle):
    path = sqlite_path_from_database_url(url)
    if path is None:
        return
    try:
        with closing(_db(path)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("""SELECT r.*
                FROM sticker_requests s JOIN sticker_sync_routes r
                USING (origin_instance,sender_id,request_id)
                WHERE s.handle=? AND s.state IN ('replied','dismissed') AND r.inbound=0""",
                (handle,)).fetchall()
        if rows:
            _notify(runtime, {k: rows[0][k] for k in KEY},
                    [(row["peer"], dict(row).get("pin")) for row in rows])
    except (OSError, sqlite3.Error):
        pass


def _resolve(db, key, message):
    from .peer_stickers import ledger_migrations
    row = db.execute("""SELECT s.* FROM sticker_requests s JOIN mail_instances m
        ON m.id=1 AND m.instance_id=s.origin_instance JOIN agents a
        ON a.id=s.sender_id AND a.name=s.sender_name AND a.retired_at IS NULL
        AND a.registration_token IS NOT NULL AND a.credential_generation=s.generation
        WHERE s.origin_instance=? AND s.sender_id=? AND s.request_id=?""", _values(key)).fetchone()
    if not row:
        return {"code": 409}, False
    state = row["state"]
    if message["action"] == "check":
        return dict(code=200, state=state), False
    op = uuid.UUID(message["operation_id"]).hex
    revision = message["revision"]
    target = "replied" if message["action"] == "reply" else "dismissed"
    digest = hashlib.sha256(("desktop:" + message["action"]).encode()).hexdigest()
    if state != "pending":
        same = (state == target and row["operation_id"] == op and
                dict(row).get("operation_revision") == revision and dict(row).get("operation_digest") == digest)
        return dict(code=200 if same else 409, state=state), False
    if row["revision"] != revision or db.execute(
            "SELECT 1 FROM sticker_requests WHERE operation_id=?", (op,)).fetchone():
        return dict(code=409, state=state), False
    for statement in ledger_migrations(row.keys()):
        db.execute(statement)
    changed = db.execute("""UPDATE sticker_requests SET state=?, operation_id=?, operation_revision=revision,
        operation_digest=?,question=NULL,detail=NULL,resolved=unixepoch(),
        revision=(SELECT max(revision)+1 FROM sticker_requests)
        WHERE handle=? AND state='pending' AND revision=?""",
        (target, op, digest, row["handle"], revision))
    if changed.rowcount != 1:
        return {"code": 409}, False
    return dict(code=200, state=target), True


def dispatch(runtime, path, message, peer=""):
    """An inbound peer can close its own displays or report actions directly to the origin."""
    action, key = message.get("action"), message.get("key")
    if not valid_key(key) or action not in ("check", "reply", "dismiss", "close"):
        return {"code": 400}
    write = action in ("reply", "dismiss")
    if write:
        if (set(message) != {"action", "key", "revision", "operation_id"}
                or type(message["revision"]) is not int or not 0 < message["revision"] < 2**63
                or not isinstance(message["operation_id"], str)
                or not re.fullmatch("[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}",
                                    message["operation_id"])):
            return {"code": 400}
    elif set(message) != {"action", "key"} or (action == "close" and not peer):
        return {"code": 400}
    if path is None:
        return {"code": 503}
    try:
        with closing(_db(path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='sticker_sync_routes'").fetchone():
                return {"code": 403}
            route = db.execute("SELECT * FROM sticker_sync_routes WHERE " + WHERE +
                               " AND (peer=? OR (inbound=1 AND ?=''))", (*_values(key), peer, peer)).fetchone()
            if not route or not _allowed(runtime, route["peer"], route["inbound"],
                                         dict(route).get("pin")):
                return {"code": 403}
            if route["inbound"]:
                if peer and action != "close":
                    return {"code": 403}
            else:
                if action == "close":
                    return {"code": 403}
                result, changed = _resolve(db, key, message)
                if changed:
                    targets = [(row["peer"], dict(row).get("pin")) for row in db.execute(
                        "SELECT * FROM sticker_sync_routes WHERE " + WHERE + " AND inbound=0", _values(key))]
        if route["inbound"]:
            if peer:
                return _close(key, time.monotonic() + CLOSE_TIMEOUT)
            return _forward(runtime, route["peer"], message, time.monotonic() + 3)
        if changed:
            _notify(runtime, key, targets, exclude=peer)
        return result
    except (sqlite3.Error, OSError, ValueError):
        return {"code": 503}


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def authenticated(runtime, path, raw):
    from . import peer_stickers as stickers
    try:
        body = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        if not isinstance(body, dict):
            return {"code": 400}
        kind, desc = stickers._load_bridge()
        if kind != "ok" or desc.get("sync") != 1:
            return {"code": 403}
        mac = body.pop("mac", None)
        secret = bytes.fromhex(desc["secret"])
        if (not isinstance(mac, str) or not re.fullmatch("[0-9a-f]{64}", mac)
                or not hmac.compare_digest(mac, hmac.digest(secret, stickers._canonical(body), "sha256").hex())
                or body.pop("kind", None) != KIND or body.pop("generation", None) != desc["generation"]
                or type(body.get("version")) is not int or body.pop("version") != 1
                or type(body.get("expires")) is not int or not 0 <= body.pop("expires")-int(time.time()) <= 5
                or not isinstance(body.get("nonce"), str) or not re.fullmatch("[0-9a-f]{32}", body["nonce"])):
            return {"code": 403}
        nonce = body.pop("nonce")
        result = dispatch(runtime, path, body)
        response = dict(result, kind=KIND, nonce=nonce, generation=desc["generation"])
        response["mac"] = hmac.digest(secret, stickers._canonical(response), "sha256").hex()
        return response
    except (ValueError, RecursionError):
        return {"code": 400}


def install(server, runtime, database_url):
    from starlette.responses import JSONResponse

    @server.custom_route(PATH, methods=["POST"], include_in_schema=False)
    async def sync(request):
        def reply(result):
            return JSONResponse(result, status_code=result["code"], headers={"Cache-Control": "no-store"})
        try:
            local = request.client and ip_address(request.client.host).is_loopback
        except ValueError:
            local = False
        if (not local
                or not request_from_own_page(request.scope) or request.scope.get("query_string")
                or any(k in request.headers for k in ("origin", "sec-fetch-site", "sec-fetch-mode",
                                                      "transfer-encoding", "content-encoding"))):
            return reply({"code": 403})
        sizes = request.headers.getlist("content-length")
        if (request.headers.getlist("content-type") != ["application/json"] or len(sizes) != 1
                or not re.fullmatch("[1-9][0-9]{0,3}", sizes[0]) or int(sizes[0]) > 2048):
            return reply({"code": 400})
        raw = await request.body()
        if len(raw) != int(sizes[0]):
            return reply({"code": 400})
        return reply(await asyncio.to_thread(authenticated, runtime, sqlite_path_from_database_url(database_url), raw))
