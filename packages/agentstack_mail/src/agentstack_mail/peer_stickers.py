"""A pinned Peer Mail server vouches for its own authenticated agent.

Only a local Mac sticker may carry a file. Never parse a normal message
as a display request or accept a peer's path on the receiving machine.
"""
from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
import ctypes
import threading
from functools import lru_cache
import hashlib
import hmac
import http.client
import io
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import subprocess
import sys
import time
import unicodedata
import urllib.parse

from . import sticker_sync
from .peer_mail import LABEL_PATTERN, PeerDeliveryStore, PeerMailRuntime, sqlite_path_from_database_url
from .peer_mail_https import PeerMailDeliveryError, sticker_response
from .show_files import result as show_files_result

KIND = "sticker-v1"
COLORS = ("coral", "blue", "gold", "mint")
HELPER = Path("/Applications/ORRERY.app/Contents/MacOS/orrery-annotate")
RESULTS = {"shown", "unconfirmed", "id_conflict", "rate_limited", "disabled", "invalid",
           "mac_required", "helper_unavailable", "app_offline", "display_failed", "storage_unavailable"}
# Same-machine cockpit bridge for Windows and authenticated peer stickers on Mac.
# Local Mac stickers always use the native helper for Finder integration.
BRIDGE_VERSION = 1
BRIDGE_ENDPOINT = "/telemetry/sticker/display"
BRIDGE_FILE = "sticker-bridge.json"
BRIDGE_TIMEOUT = 5.0
BRIDGE_STATUSES = frozenset({"shown", "unconfirmed", "app_offline", "display_failed",
                             "disabled", "invalid", "id_conflict", "rate_limited"})
_BRIDGE_UNREACHABLE = object()


def _plain(value, limit):
    return (isinstance(value, str) and 0 < len(value) <= limit and value.strip()
            and all(unicodedata.category(c) not in {"Cc", "Cs", "Zl", "Zp"}
                    and (unicodedata.category(c) != "Cf" or c == "\u200d") for c in value))


def _valid(data):
    return (data.keys() - {"color"} == {"kind", "sender", "id", "request", "question", "detail"}
            and ("color" not in data or data["color"] in COLORS)
            and data["kind"] == KIND
            and isinstance(data["sender"], str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,31}", data["sender"])
            and type(data["id"]) is int and 0 < data["id"] < 2**63
            and isinstance(data["request"], str) and re.fullmatch(r"[A-Za-z0-9_-]{1,48}", data["request"])
            and _plain(data["question"], 120)
            and (data["detail"] is None or _plain(data["detail"], 240)))


@lru_cache(maxsize=1)
def _local_store(path: Path):
    return PeerDeliveryStore(path)


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


class _Origin(dict):
    """Local marker that cannot be supplied through a peer JSON field."""
    def __init__(self, data, path):
        super().__init__(data)
        self.path = path


def _digest(data):
    # Delivery metadata is not part of the caller's idempotency key.
    data = {k: v for k, v in data.items() if k not in ("sync", "created")}
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def _store_for(runtime, database_url):
    if runtime:
        return runtime.delivery_store
    path = sqlite_path_from_database_url(database_url)
    return _local_store(path) if path is not None else None


def _bridge_path():
    configured = os.environ.get("AGENTSTACK_HOME")
    home = Path(os.path.expanduser(configured.strip())) if isinstance(configured, str) and configured.strip() \
        else Path.home() / ".agentstack"
    return home, home / "runtime" / BRIDGE_FILE


def _valid_bridge(desc):
    if not isinstance(desc, dict) or desc.keys() - {"sync"} != {"version", "generation", "secret", "url"}:
        return False
    if "sync" in desc and (type(desc["sync"]) is not int or desc["sync"] != 1):
        return False
    if type(desc["version"]) is not int or desc["version"] != BRIDGE_VERSION:
        return False
    if not isinstance(desc["generation"], str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", desc["generation"]):
        return False
    secret = desc["secret"]
    if (not isinstance(secret, str) or len(secret) % 2 or not 32 <= len(secret) <= 128
            or not re.fullmatch(r"[0-9a-fA-F]+", secret)):
        return False
    url = desc["url"]
    if not isinstance(url, str) or len(url) > 256:
        return False
    try:
        parsed = urllib.parse.urlsplit(url)
        port = parsed.port
    except ValueError:
        return False
    return (parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "::1"}
            and not parsed.username and not parsed.password and not parsed.query and not parsed.fragment
            and port is not None and 1 <= port <= 65535 and parsed.path == BRIDGE_ENDPOINT)


def _load_bridge():
    """Return ("ok", desc), ("missing", None), or ("invalid", None).

    Only a regular, owner-only file owned by this user in a non-symlink
    runtime directory is trusted. Everything else fails closed.
    """
    home, path = _bridge_path()
    runtime = path.parent
    try:
        for directory in (home, runtime):
            st = os.lstat(directory)
            if (not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid()
                    or st.st_mode & 0o022):
                return "invalid", None
    except FileNotFoundError:
        return "missing", None
    except OSError:
        return "invalid", None
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        return "missing", None
    except OSError:
        return "invalid", None
    try:
        st = os.fstat(fd)
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid()
                or st.st_mode & 0o077 or st.st_size > 4096):
            return "invalid", None
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            fd = None
            raw = handle.read(4097)
    except (OSError, UnicodeError):
        return "invalid", None
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
    try:
        desc = json.loads(raw)
    except ValueError:
        return "invalid", None
    return ("ok", desc) if _valid_bridge(desc) else ("invalid", None)


def _remaining(deadline, limit):
    return limit if deadline is None else min(limit, deadline - time.monotonic())


def _post_bridge(desc, data, sender, request, deadline=None):
    color = f"Color: {data['color']}." if "color" in data else ""
    fields = {
        "sender": sender,
        "request": request,
        "question": data["question"],
        "detail": _with_notice(data["detail"], color),
    }
    if "file" in data:
        fields["file"] = data["file"]
    if desc.get("sync") == 1 and "sync" in data:
        fields["sync"] = data["sync"]
    if "created" in data:
        fields["created"] = data["created"]
    result = _bridge_exchange(desc, fields, deadline)
    # Older bridges reject unknown fields before displaying or claiming the card.
    if result == {"status": "invalid"} and "file" in fields:
        del fields["file"]
        fields["detail"] = _with_notice(data["detail"], "Windows stickers cannot open files.", color)
        result = _bridge_exchange(desc, fields, deadline)
    if result == {"status": "invalid"} and "created" in fields:
        del fields["created"]
        result = _bridge_exchange(desc, fields, deadline)
    if result is _BRIDGE_UNREACHABLE:
        return result
    if not isinstance(result, dict) or result.keys() != {"status"}:
        return "unconfirmed"
    status = result["status"]
    return status if isinstance(status, str) and status in BRIDGE_STATUSES else "unconfirmed"


def _bridge_probe(desc, deadline):
    end = time.monotonic() + 0.8
    if deadline is not None:
        end = min(deadline, end)
    result = _bridge_exchange(desc, {"kind": "sticker-probe-v1"}, end)
    if result == {"status": "invalid"}:
        return {"idle_seconds": None}  # Legacy display-only backend.
    if result == {"status": "disabled"}:
        return result
    if isinstance(result, dict) and result.keys() == {"idle_seconds"}:
        idle = result["idle_seconds"]
        if idle is None or (type(idle) in (int, float) and 0 <= idle <= 4294967.295):
            return {"idle_seconds": _seconds(idle)}
    # A timeout or malformed reply cannot establish that the screen is visible.
    return {"status": "app_offline"}


def _bridge_timeout(deadline):
    remaining = _remaining(deadline, BRIDGE_TIMEOUT)
    if remaining <= 0:
        raise TimeoutError
    return remaining


class _DeadlineReader(io.RawIOBase):
    """Refresh the socket budget even within a fragmented HTTP header or body."""

    def __init__(self, sock, deadline):
        self.sock = sock
        self.deadline = deadline
        self.stream = sock.makefile("rb", buffering=0)

    def makefile(self, mode):
        # HTTPResponse owns this reader after HTTPConnection closes its socket.
        return io.BufferedReader(self)

    def readable(self):
        return True

    def readinto(self, buffer):
        self.sock.settimeout(_bridge_timeout(self.deadline))
        return self.stream.readinto(buffer)

    def close(self):
        self.stream.close()
        super().close()


def _bridge_exchange(desc, fields, deadline):
    secret = bytes.fromhex(desc["secret"])
    payload = {
        "version": BRIDGE_VERSION,
        "generation": desc["generation"],
        "nonce": secrets.token_hex(16),
        "expires": int(time.time()) + 5,
        **fields,
    }
    payload["mac"] = hmac.new(secret, _canonical(payload), hashlib.sha256).hexdigest()
    body = _canonical(payload)
    parsed = urllib.parse.urlsplit(desc["url"])
    connection = None
    try:
        timeout = _bridge_timeout(deadline)
        connection = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=timeout)
        try:
            connection.connect()
        except TimeoutError:
            return "unconfirmed"
        except (OSError, http.client.HTTPException, ValueError):
            return _BRIDGE_UNREACHABLE
        try:
            if deadline is not None:
                connection.response_class = lambda sock, **kwargs: http.client.HTTPResponse(
                    _DeadlineReader(sock, deadline), **kwargs)
                connection.sock.settimeout(_bridge_timeout(deadline))
            connection.request("POST", parsed.path, body=body, headers={
                "Content-Type": "application/json",
                "Content-Length": str(len(body)),
                "Accept": "application/json",
                "Connection": "close",
            })
            if fields.get("action") == "close":
                code, raw = sticker_response(connection.sock, deadline)
            else:
                with connection.getresponse() as response:
                    code, raw = response.status, response.read(4097)
            if deadline is not None and time.monotonic() >= deadline:
                return "unconfirmed"
            if code != 200 or len(raw) > 4096:
                return "unconfirmed"
        except (OSError, http.client.HTTPException, ValueError):
            return "unconfirmed"
    except (OSError, http.client.HTTPException, ValueError):
        return "unconfirmed"
    finally:
        if connection is not None:
            try:
                connection.close()
            except OSError:
                pass
    try:
        result = json.loads(raw)
    except (ValueError, UnicodeError, RecursionError):
        return "unconfirmed"
    return result


def _bridge_instance(runtime, database_url):
    path = getattr(runtime, "db_path", None) if runtime else None
    if path is None:
        path = sqlite_path_from_database_url(database_url)
    if path is not None:
        try:
            connection = sqlite3.connect(str(path), timeout=1.0)
            try:
                row = connection.execute("SELECT instance_id FROM mail_instances WHERE id=1").fetchone()
            finally:
                connection.close()
            if row and isinstance(row[0], str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", row[0]):
                return row[0]
        except sqlite3.Error:
            pass
    config = getattr(runtime, "config", None) if runtime else None
    label = getattr(config, "self_label", None)
    return label if isinstance(label, str) and label else "local"


class _Unsent(dict):
    """The local bridge provably received no bytes."""


def _claim(store, key, digest, data, runtime, enabled):
    if not enabled or not (isinstance(data, _Origin) or "sync" in data):
        if "sync" in data:
            data = {k: v for k, v in data.items() if k != "sync"}
        return store.sticker_receipt(key, digest), data
    display = dict(data)

    def route(db, claim):
        metadata = sticker_sync.bind_receipt(db, key[0], data, runtime, claim=claim)
        if not metadata:
            return False
        display["sync"] = metadata
        return True

    return store.sticker_receipt(key, digest, route=route), display


def _send_bridge(runtime, data, database_url, *, peer, deadline=None):
    kind, desc = _load_bridge()
    if kind == "missing":
        # A legacy Mac helper is safe only before attempting a bridge POST.
        if peer and sys.platform == "darwin":
            return _present(runtime.delivery_store, peer, data, runtime=runtime)
        return _Unsent(status="app_offline" if peer else "unconfigured")
    if kind != "ok":
        return {"status": "disabled"}
    try:
        store = _store_for(runtime, database_url)
    except (OSError, sqlite3.Error):
        store = None
    if store is None:
        return {"status": "storage_unavailable"}
    key = (peer, data["id"], data["request"])
    digest = _digest(data)
    receipt = store.sticker_receipt
    try:
        status, data = _claim(store, key, digest, data, runtime, desc.get("sync") == 1)
    except sqlite3.Error:
        return {"status": "storage_unavailable"}
    if status == "claimed":
        if peer:
            # Bind replies to the registration attested by the pinned peer, even if the name is reused.
            sender = dict(name=data["sender"], id=data["id"], instance="", peer_label=peer)
            request = "peer-" + hashlib.sha256(_canonical(key)).hexdigest()
        else:
            identity = data["sync"]["key"]["origin_instance"] if "sync" in data else _bridge_instance(runtime, database_url)
            sender = dict(name=data["sender"], id=data["id"], instance=identity)
            request = data["request"]
        outcome = _post_bridge(desc, data, sender, request, deadline)
        if outcome is _BRIDGE_UNREACHABLE:
            try:
                store.sticker_release(key, digest)
            except sqlite3.Error:
                return {"status": "unconfirmed"}
            return _Unsent(status="app_offline")
        status = outcome
        try:
            receipt(key, digest, status)
        except sqlite3.Error:
            status = "unconfirmed"
    return {"status": status}


def _in_words_of(data, japanese, english):
    """A notice becomes card text, so write it in the question's language."""
    return japanese if re.search("[\u3040-\u30ff\u4e00-\u9fff]", data["question"] + (data["detail"] or "")) else english


CHOICES = re.compile(r'''(?:.*[^A-Za-z0-9_*/`"'“‘「『（(\[\-])?(Pick (?:one|any)[:：]\s*[^\s|｜][^|｜]*[|｜].*[^…])''', re.IGNORECASE)


def _with_notice(detail, *messages):
    notice = " ".join(filter(None, messages))
    if not notice or not detail:
        return notice or detail
    available = 240 - len(notice) - 1
    if len(detail) > available:
        # Choices close the detail and become buttons. Shorten only the words before them.
        choices = CHOICES.fullmatch(detail)
        if choices:
            available -= len(choices[1]) + 1
            if available < 1:
                return detail
            return f"{notice} {detail[:available - 1]}… {choices[1]}"
        detail = detail[:available - 1] + "…"
    return notice + " " + detail


def _local_path(path):
    # Keep the local-only restrictions of the Mac helper, even on Linux.
    if not _plain(path, 1024) or not path.startswith("/") or "://" in path:
        return False
    parts = path.split("/")[1:]
    return (parts[0].lower() not in {"volumes", "network", "net"}
            and not {"", ".", ".."}.intersection(parts))


def send(runtime: PeerMailRuntime | None, sender, request_id, question, detail, *,
         file=None, color=None, database_url=None):
    data = dict(kind=KIND, sender=sender.name, id=sender.id, request=request_id, question=question, detail=detail)
    if not _valid(data) or (file is not None and not _local_path(file)):
        if not (_plain(question, 120) and (detail is None or _plain(detail, 240))):
            return {"status": "invalid", "reason": "question (120 characters) and detail (240) take one plain line each"}
        return {"status": "invalid"}
    if color is not None:
        if color not in COLORS:
            return {"status": "invalid", "reason": "Expected color: " + ", ".join(COLORS)}
        data["color"] = color
    if file is not None:
        data["file"] = file
    # Only a persisted Agent returned by _peer_owner has a project and a
    # credential generation. Transport-only probes never create phone notes.
    if getattr(sender, "project_id", None) is None:
        return _display_routes(runtime, data, database_url)
    path = sqlite_path_from_database_url(database_url)
    if path is None:
        return {"status": "storage_unavailable"}
    try:
        created = _record_request(path, sender, data)
    except (OSError, sqlite3.Error, ValueError):
        return {"status": "storage_unavailable"}
    if created == "id_conflict":
        return {"status": created, "code": 409}
    if isinstance(created, str):
        return {"status": created}
    data["created"] = created
    result = _display_routes(runtime, _Origin(data, path), database_url)
    if isinstance(result, _Unsent) or result.get("status") == "shown":
        from contextlib import closing
        try:
            with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=rw", uri=True, timeout=2)) as db, db:
                db.execute("""UPDATE sticker_requests SET display_status=?
                    WHERE origin_instance=(SELECT instance_id FROM mail_instances WHERE id=1)
                    AND sender_id=? AND request_id=? AND digest=? AND state='pending'""",
                    ("unsent" if isinstance(result, _Unsent) else "shown",
                     sender.id, request_id, _digest(data)))
        except sqlite3.Error:
            pass  # A lost receipt stays unconfirmed and cannot trigger another display.
    return dict(result, stored=True)


LEDGER_COLUMNS = {
    "operation_revision": "INTEGER", "operation_digest": "TEXT",
    "display_status": "TEXT NOT NULL DEFAULT 'unconfirmed'",
    "file": "TEXT",
}


# The path stays only while its sticker can be answered. The database clears it,
# so no caller and no earlier version of Mail can leave one behind.
_GONE = "BEGIN UPDATE sticker_requests SET file=NULL WHERE file IS NOT NULL AND "
LEDGER_TRIGGERS = (
    "CREATE TRIGGER IF NOT EXISTS sticker_file_resolved AFTER UPDATE OF state ON sticker_requests "
    f"WHEN NEW.state!='pending' {_GONE} handle=NEW.handle; END",
    "CREATE TRIGGER IF NOT EXISTS sticker_file_sender "
    "AFTER UPDATE OF retired_at,registration_token,credential_generation ON agents "
    "WHEN NEW.retired_at IS NOT NULL OR NEW.registration_token IS NULL "
    f"OR NEW.credential_generation IS NOT OLD.credential_generation {_GONE} sender_id=NEW.id; END",
    f"CREATE TRIGGER IF NOT EXISTS sticker_file_deleted AFTER DELETE ON agents {_GONE} sender_id=OLD.id; END",
)


def ledger_migrations(columns):
    for name, definition in LEDGER_COLUMNS.items():
        if name not in columns:
            yield f"ALTER TABLE sticker_requests ADD COLUMN {name} {definition}"



def _record_request(path, sender, data) -> int | str:
    """Return the ledger's original Unix time for delivery, or a terminal status."""
    from contextlib import closing
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, timeout=2)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        identity = db.execute("SELECT instance_id FROM mail_instances WHERE id=1").fetchone()
        if not identity or not db.execute(
                "SELECT 1 FROM agents WHERE id=? AND project_id=? AND name=? AND retired_at IS NULL "
                "AND credential_generation=? AND registration_token=?",
                (sender.id, sender.project_id, sender.name, sender.credential_generation,
                 sender.registration_token)).fetchone():
            raise ValueError("sender unavailable")
        db.execute("""CREATE TABLE IF NOT EXISTS sticker_requests (
            origin_instance TEXT NOT NULL, sender_id INTEGER NOT NULL, request_id TEXT NOT NULL,
            generation INTEGER NOT NULL, sender_name TEXT NOT NULL, digest TEXT NOT NULL,
            handle TEXT UNIQUE NOT NULL, revision INTEGER UNIQUE NOT NULL,
            created INTEGER NOT NULL, question TEXT, detail TEXT, color TEXT,
            state TEXT NOT NULL DEFAULT 'pending', operation_id TEXT UNIQUE, resolved INTEGER,
            PRIMARY KEY(origin_instance,sender_id,request_id))""")
        columns = {r[1] for r in db.execute("PRAGMA table_info(sticker_requests)")}
        for statement in ledger_migrations(columns):
            db.execute(statement)
        for statement in LEDGER_TRIGGERS:
            db.execute(statement)
        db.execute("CREATE INDEX IF NOT EXISTS sticker_time ON sticker_requests(created)")
        db.execute("CREATE INDEX IF NOT EXISTS sticker_pending ON sticker_requests(state,revision)")
        key = (identity[0], sender.id, data["request"])
        prior = db.execute("SELECT digest,state,generation,display_status,created FROM sticker_requests "
                           "WHERE origin_instance=? AND sender_id=? AND request_id=?", key).fetchone()
        digest = _digest(data)
        if prior:
            if prior[0] != digest or prior[2] != sender.credential_generation:
                return "id_conflict"
            if prior[1] != "pending" or prior[3] != "unsent":
                return prior[1]
            db.execute("""UPDATE sticker_requests SET display_status='unconfirmed'
                          WHERE origin_instance=? AND sender_id=? AND request_id=?""", key)
            return prior[4]
        if db.execute("SELECT count(*) FROM sticker_requests WHERE created>unixepoch()-60").fetchone()[0] >= 6:
            return "rate_limited"
        row = db.execute("""INSERT INTO sticker_requests
            (origin_instance,sender_id,request_id,generation,sender_name,digest,handle,revision,
             created,question,detail,color,file)
            VALUES (?,?,?,?,?,?,?,(SELECT coalesce(max(revision),0)+1 FROM sticker_requests),
                    unixepoch(),?,?,?,?) RETURNING created""",
            (*key, sender.credential_generation, sender.name, digest, secrets.token_hex(16),
             data["question"], data["detail"], data.get("color", "gold"), data.get("file"))).fetchone()
        return row[0]


def _display_routes(runtime, data, database_url):
    request_id = data["request"]
    if not runtime or not runtime.config.sticker_targets:
        if runtime and runtime.config.sticker_target:
            return _remote(runtime, runtime.config.sticker_target, data, None)
        return _local(runtime, data, database_url)

    deadline = time.monotonic() + ROUTE_TIMEOUT
    targets = ["" if name == "@self" else name for name in runtime.config.sticker_targets]
    pool = ThreadPoolExecutor(max_workers=min(8, len(targets)))
    # Bound both SQLite waits and transport waits, including slow name resolution.
    def run(fn, *args, **kwargs):
        if time.monotonic() >= deadline:
            raise TimeoutError
        return pool.submit(fn, *args, **kwargs).result(timeout=max(0, deadline - time.monotonic()))

    key = ("", data["id"], request_id)
    digest = _digest(data)
    receipt = runtime.delivery_store.sticker_receipt
    try:
        status = run(receipt, key, digest, outbound=True)
        if status == "claimed":
            result = _route(runtime, data, database_url, targets, deadline, pool)
            final = "unsent" if isinstance(result, _Unsent) else result["status"]
            run(receipt, key, digest, final, outbound=True)
            return result
        if status == "route_limited":
            return _Unsent(status="rate_limited")
    except (TimeoutError, sqlite3.Error):
        return {"status": "unconfirmed"}
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return {"status": status}


def _remote(runtime, peer, data, deadline):
    remote = data.copy()
    if isinstance(data, _Origin):
        try:
            remote["sync"] = sticker_sync.bind(data.path, peer, data, runtime)
        except (sqlite3.Error, OSError):
            return {"status": "storage_unavailable"}
        if not remote["sync"]:
            return {"status": "id_conflict"}
    if remote.pop("file", None) is not None:
        remote["detail"] = _with_notice(data["detail"], _in_words_of(
            data, "［添付はスマホの付箋でも開けます］", "[Open the attachment in phone stickers too]"))
    try:
        status = runtime.client.deliver(peer, remote, deadline=deadline).get("status")
        # Legacy receivers reject extra fields before claiming a receipt.
        if status == "invalid" and "created" in remote:
            remote.pop("created")
            status = runtime.client.deliver(peer, remote, deadline=deadline).get("status")
        if status == "invalid" and "sync" in remote:
            remote.pop("sync")
            status = runtime.client.deliver(peer, remote, deadline=deadline).get("status")
    except PeerMailDeliveryError as exc:
        return {"status": "unconfirmed", "reason": exc.code}
    return {"status": status if isinstance(status, str) and status in RESULTS else "unconfirmed"}


def _local(runtime, data, database_url, deadline=None):
    if sys.platform == "darwin":
        try:
            store = _store_for(runtime, database_url)
        except (OSError, sqlite3.Error):
            store = None
        if store is None:
            return {"status": "storage_unavailable"}
        return _present(store, "", data, deadline, runtime=runtime)
    if isinstance(sys.platform, str) and sys.platform.startswith("linux"):
        return _send_bridge(runtime, data, database_url, peer="", deadline=deadline)
    return {"status": "unconfigured"}


ROUTE_TIMEOUT = 8.0
PROBE = {"kind": KIND, "probe": "idle-v1"}


def _seconds(value):
    if type(value) in (int, float) and 0 <= value < 2**31:
        return int(value)
    return None


def _console_visible(graphics):
    """Require a logged-in console session and an awake main display."""
    ptr = ctypes.c_void_p
    graphics.CGMainDisplayID.restype = ctypes.c_uint32
    display = graphics.CGMainDisplayID()
    if not display or not graphics.CGDisplayIsActive(display) or graphics.CGDisplayIsAsleep(display):
        return False
    cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    cf.CFRelease.argtypes = [ptr]
    cf.CFRelease.restype = None
    cf.CFDictionaryGetValue.argtypes = [ptr, ptr]
    cf.CFDictionaryGetValue.restype = ptr
    cf.CFStringCreateWithCString.argtypes = [ptr, ctypes.c_char_p, ctypes.c_uint32]
    cf.CFStringCreateWithCString.restype = ptr
    graphics.CGSessionCopyCurrentDictionary.restype = ptr
    session = graphics.CGSessionCopyCurrentDictionary()
    if not session:
        return False

    def flag(name):
        key = cf.CFStringCreateWithCString(None, name, 0x08000100)  # UTF-8
        if not key:
            raise OSError("session key unavailable")
        try:
            return cf.CFDictionaryGetValue(session, key)
        finally:
            cf.CFRelease(key)

    try:
        yes = ptr.in_dll(cf, "kCFBooleanTrue").value
        no = ptr.in_dll(cf, "kCFBooleanFalse").value
        return (flag(b"kCGSSessionOnConsoleKey") == yes
                and flag(b"kCGSessionLoginDoneKey") == yes
                and flag(b"CGSSessionScreenIsLocked") in (None, no))
    finally:
        cf.CFRelease(session)


def _app_socket():
    directory = Path.home() / "Library/Caches/com.orrery.app/stickers"
    for path in directory.glob("*.sock"):
        if path.stem.isdecimal() and path.is_socket() and not path.is_symlink():
            try:
                os.kill(int(path.stem), 0)
            except (OSError, OverflowError, ValueError):
                continue
            return True
    return False


def _screen(deadline=None):
    if sys.platform == "darwin":
        try:
            if not HELPER.is_file() or not _app_socket():
                return {"status": "app_offline"}
            graphics = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
            if not _console_visible(graphics):
                return {"status": "app_offline"}
        except (AttributeError, OSError, ValueError):
            return {"status": "app_offline"}
        try:
            idle = graphics.CGEventSourceSecondsSinceLastEventType
            idle.argtypes = [ctypes.c_int32, ctypes.c_uint32]
            idle.restype = ctypes.c_double
            # Combined session state, any input event.
            return {"idle_seconds": _seconds(idle(0, 0xffffffff))}
        except (AttributeError, OSError):
            return {"idle_seconds": None}
    if sys.platform.startswith("linux"):
        kind, desc = _load_bridge()
        if kind == "ok":
            return _bridge_probe(desc, deadline)
        if kind == "invalid":
            return {"status": "disabled"}
    return {"status": "app_offline"}


def _probe(runtime, peer, deadline):
    now = time.monotonic()
    if now >= deadline:
        raise TimeoutError
    if not peer:
        return _screen(deadline)
    try:
        result = runtime.client.deliver(peer, PROBE, deadline=min(deadline, now + 0.8))
    except PeerMailDeliveryError:
        return {"status": "app_offline"}
    # Older sticker-v1 receivers reject the probe before claiming a receipt.
    if result == {"status": "invalid"}:
        return {"idle_seconds": None}
    if result.keys() == {"idle_seconds"}:
        return {"idle_seconds": _seconds(result["idle_seconds"])}
    return {"status": "disabled" if result == {"status": "disabled"} else "app_offline"}


def _route(runtime, data, database_url, targets, deadline, pool):
    def display(peer):
        if time.monotonic() >= deadline:
            raise TimeoutError
        if not peer:
            return _local(runtime, data, database_url, deadline)
        return {"status": _remote(runtime, peer, data, deadline)["status"]}

    def batch(fn, peers):
        jobs = [pool.submit(fn, peer) for peer in peers]
        return [job.result(timeout=max(0, deadline - time.monotonic())) for job in jobs]

    screens = batch(lambda peer: _probe(runtime, peer, deadline), targets)
    active = {p: r["idle_seconds"] for p, r in zip(targets, screens) if "idle_seconds" in r}
    if not active:
        return _Unsent(status="disabled" if {"status": "disabled"} in screens else "app_offline")
    outcomes = []
    if None not in active.values():
        best = min(active.values())
        winners = [p for p, idle in active.items() if idle == best]
        if len(winners) == 1:
            result, = batch(display, winners)
            if len(active) == 1 or result["status"] not in {
                    "app_offline", "helper_unavailable", "display_failed",
                    "mac_required", "unconfigured"}:
                return result
            del active[winners[0]]
            outcomes.append(result)
    outcomes.extend(batch(display, active))
    # Only an explicit pre-send failure is safe. A peer's status string
    # alone cannot attest that no bytes reached its desktop.
    if all(isinstance(result, _Unsent) for result in outcomes):
        return outcomes[0]
    statuses = [result["status"] for result in outcomes]
    for status in ("id_conflict", "shown", "unconfirmed", "rate_limited"):
        if status in statuses:
            return {"status": status}
    return {"status": statuses[0]}


def _display(item, *, agent=None, deadline=None):
    if sys.platform != "darwin":
        return "mac_required"
    request = {"display": 0, "seconds": 600, "items": [item]}
    env = {"HOME": str(Path.home()), "PATH": "/usr/bin:/bin"}
    if agent:
        env["AGENT_NAME"] = agent
    try:
        timeout = _remaining(deadline, 3)
        if timeout <= 0:
            return "unconfirmed"
        process = subprocess.run(
            [str(HELPER), "stickers" if agent else "peer-stickers"], input=json.dumps(request).encode(),
            env=env, cwd="/",
            capture_output=True, timeout=timeout, start_new_session=True,
        )
    except OSError:
        return "helper_unavailable"
    except subprocess.TimeoutExpired:
        return "unconfirmed"
    if process.returncode:
        if process.returncode == 2:
            return "helper_unavailable"
        return "app_offline" if b"ORRERY offline" in process.stderr else "display_failed"
    try:
        ack = json.loads(process.stdout)
    except (ValueError, UnicodeError):
        return "unconfirmed"
    return ("shown" if isinstance(ack, dict) and ack.get("status") == "shown"
            and ack.get("ids") == [item["id"]] else "unconfirmed")


_probe_lock = threading.Lock()


@lru_cache(maxsize=64)
def _cached_screen(peer, second):
    return Future()


def _receive_probe(peer):
    now = time.monotonic()
    deadline = now + 0.8
    with _probe_lock:
        future = _cached_screen(peer, int(now))
        owner = not future.running() and not future.done()
        if owner:
            future.set_running_or_notify_cancel()
    if owner:
        result = {"status": "app_offline"}
        try:
            result = _screen(deadline)
        finally:
            future.set_result(result)
    try:
        return future.result(timeout=max(0, deadline - time.monotonic())).copy()
    except TimeoutError:
        return {"status": "app_offline"}


def receive(runtime: PeerMailRuntime, peer: str, data: dict):
    # peer is selected by the mTLS certificate pin, never a field in data.
    if not isinstance(peer, str) or not peer:
        return 200, {"status": "invalid"}
    if peer not in runtime.config.sticker_sources:
        return 200, {"status": "disabled"}
    if data == PROBE and LABEL_PATTERN.fullmatch(peer):
        return 200, _receive_probe(peer)
    if "created" in data and (type(data["created"]) is not int or not 0 < data["created"] <= 253402300799):
        return 200, {"status": "invalid"}
    if not LABEL_PATTERN.fullmatch(peer) or not _valid({k: v for k, v in data.items() if k not in ("sync", "created")}):
        return 200, {"status": "invalid"}
    if "sync" in data and not isinstance(data["sync"], dict):
        return 200, {"status": "invalid"}
    if sys.platform == "darwin" or (isinstance(sys.platform, str) and sys.platform.startswith("linux")):
        return 200, _send_bridge(runtime, data, None, peer=peer)
    return 200, _present(runtime.delivery_store, peer, data, runtime=runtime)


def _present(store, peer, data, deadline=None, *, runtime=None):
    enabled = False
    if isinstance(data, _Origin) or "sync" in data:
        kind, desc = _load_bridge()
        enabled = kind == "ok" and desc.get("sync") == 1
    # An empty peer is reserved for the locally authenticated owner.
    key = (peer, data["id"], data["request"])
    digest = _digest(data)
    receipt = store.sticker_receipt
    try:
        status, data = _claim(store, key, digest, data, runtime, enabled)
    except sqlite3.Error:
        return {"status": "storage_unavailable"}
    if status == "claimed":
        item = dict(id=data["request"], text=data["question"], detail=data["detail"])
        if "created" in data:
            item["created"] = data["created"]
        if "sync" in data:
            item["sync"] = data["sync"]
        if "color" in data:
            item["color"] = data["color"]
        if peer:
            item["forwardedFrom"] = f"{data['sender']}@{peer}"
            # Without the cockpit bridge the helper cannot offer a reply field.
            item["detail"] = _with_notice(item["detail"], _in_words_of(
                data, "［返事は Reader かスマホの付箋で］", "[Answer in Reader or phone stickers]"))
            status = _display(item)
        else:
            if "file" in data:
                path = data["file"]
                if show_files_result([path], absolute_only=True)["present"]:
                    item["file"] = path
                else:
                    item["detail"] = _with_notice(item["detail"], "Local file missing or unreadable.")
            options = {"deadline": deadline} if deadline is not None else {}
            status = _display(item, agent=data["sender"], **options)
        try:
            receipt(key, digest, status)
        except sqlite3.Error:
            status = "unconfirmed"
    return {"status": status}
