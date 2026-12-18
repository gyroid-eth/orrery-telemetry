"""A pinned Peer Mail server vouches for its own authenticated agent.

Only a local Mac sticker may carry a file. Never parse a normal message
as a display request or accept a peer's path on the receiving machine.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import ctypes
import math
from functools import lru_cache
import hashlib
import hmac
import http.client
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

from .peer_mail import LABEL_PATTERN, PeerDeliveryStore, PeerMailRuntime, sqlite_path_from_database_url
from .peer_mail_https import PeerMailDeliveryError
from .show_files import result as show_files_result

KIND = "sticker-v1"
COLORS = ("coral", "blue", "gold", "mint")
HELPER = Path("/Applications/ORRERY.app/Contents/MacOS/orrery-annotate")
RESULTS = {"shown", "unconfirmed", "id_conflict", "rate_limited", "disabled", "invalid",
           "mac_required", "helper_unavailable", "app_offline", "display_failed", "storage_unavailable"}
# Local Windows delivery (WSL Mail -> same-PC ORRERY backend). The backend
# publishes a per-connection key only while one verified Windows main is
# connected, so an absent descriptor keeps the historical `unconfigured`.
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


def _digest(data):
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
    if not isinstance(desc, dict) or desc.keys() != {"version", "generation", "secret", "url"}:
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
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid():
                return "invalid", None
    except FileNotFoundError:
        return "missing", None
    except OSError:
        return "invalid", None
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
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


def _post_bridge(desc, data, sender, request):
    secret = bytes.fromhex(desc["secret"])
    payload = {
        "version": BRIDGE_VERSION,
        "generation": desc["generation"],
        "nonce": secrets.token_hex(16),
        "expires": int(time.time()) + 5,
        "sender": sender,
        "request": request,
        "question": data["question"],
        "detail": _with_notice(
            data["detail"],
            "Windows stickers cannot open files." if "file" in data else "",
            f"Color: {data['color']}." if "color" in data else "",
        ),
    }
    payload["mac"] = hmac.new(secret, _canonical(payload), hashlib.sha256).hexdigest()
    body = _canonical(payload)
    parsed = urllib.parse.urlsplit(desc["url"])
    connection = None
    try:
        connection = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=BRIDGE_TIMEOUT)
        try:
            connection.connect()
        except TimeoutError:
            return "unconfirmed"
        except (OSError, http.client.HTTPException, ValueError):
            return _BRIDGE_UNREACHABLE
        try:
            connection.request("POST", parsed.path, body=body, headers={
                "Content-Type": "application/json",
                "Content-Length": str(len(body)),
                "Accept": "application/json",
                "Connection": "close",
            })
            response = connection.getresponse()
            raw = response.read(4097)
            if response.status != 200 or len(raw) > 4096:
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
    except (ValueError, UnicodeError):
        return "unconfirmed"
    if not isinstance(result, dict) or result.keys() != {"status"}:
        return "unconfirmed"
    status = result["status"]
    return status if isinstance(status, str) and status in BRIDGE_STATUSES else "unconfirmed"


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


def _send_bridge(runtime, data, database_url, *, peer):
    kind, desc = _load_bridge()
    if kind == "missing":
        return {"status": "app_offline" if peer else "unconfigured"}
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
        status = receipt(key, digest)
    except sqlite3.Error:
        return {"status": "storage_unavailable"}
    if status == "claimed":
        if peer:
            sender = dict(name=data["sender"], id=0, instance="", peer_label=peer)
            request = "peer-" + hashlib.sha256(_canonical(key)).hexdigest()
        else:
            sender = dict(name=data["sender"], id=data["id"], instance=_bridge_instance(runtime, database_url))
            request = data["request"]
        outcome = _post_bridge(desc, data, sender, request)
        if outcome is _BRIDGE_UNREACHABLE:
            try:
                store.sticker_release(key, digest)
            except sqlite3.Error:
                return {"status": "unconfirmed"}
            return {"status": "app_offline"}
        status = outcome
        try:
            receipt(key, digest, status)
        except sqlite3.Error:
            status = "unconfirmed"
    return {"status": status}


def _with_notice(detail, *messages):
    notice = " ".join(filter(None, messages))
    if not notice or not detail:
        return notice or detail
    available = 240 - len(notice) - 1
    if len(detail) > available:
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
        return {"status": "invalid"}
    if color is not None:
        if color not in COLORS:
            return {"status": "invalid", "reason": "Expected color: " + ", ".join(COLORS)}
        data["color"] = color
    if file is not None:
        data["file"] = file
    if not runtime or not runtime.config.peers:
        return _local(runtime, data, database_url)

    # Claim before probing so a retry after a focus change cannot display twice.
    key = ("", data["id"], request_id)
    digest = _digest(data)
    receipt = runtime.delivery_store.sticker_receipt
    try:
        status = receipt(key, digest, outbound=True)
        if status == "claimed":
            status = _route(runtime, data, database_url)
            receipt(key, digest, status, outbound=True)
    except sqlite3.Error:
        return {"status": "unconfirmed"}
    return {"status": status}


def _local(runtime, data, database_url):
    if sys.platform == "darwin":
        try:
            store = _store_for(runtime, database_url)
        except (OSError, sqlite3.Error):
            store = None
        if store is None:
            return {"status": "storage_unavailable"}
        return _present(store, "", data)
    if isinstance(sys.platform, str) and sys.platform.startswith("linux"):
        return _send_bridge(runtime, data, database_url, peer="")
    return {"status": "unconfigured"}


PROBE = {"kind": KIND, "probe": "idle-v1"}


def _seconds(value):
    if type(value) in (int, float) and 0 <= value < 2**31 and math.isfinite(value):
        return int(value)
    return None


def _screen():
    if sys.platform == "darwin":
        if not HELPER.is_file():
            return {"status": "helper_unavailable"}
        try:
            graphics = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
            idle = graphics.CGEventSourceSecondsSinceLastEventType
            idle.argtypes = [ctypes.c_int32, ctypes.c_uint32]
            idle.restype = ctypes.c_double
            # Combined session state, any input event.
            return {"idle_seconds": _seconds(idle(0, 0xffffffff))}
        except (AttributeError, OSError):
            return {"idle_seconds": None}
    if sys.platform.startswith("linux"):
        kind, _ = _load_bridge()
        if kind == "ok":
            return {"idle_seconds": None}
        if kind == "invalid":
            return {"status": "disabled"}
    return {"status": "app_offline"}


def _probe(runtime, peer):
    if not peer:
        return _screen()
    try:
        result = runtime.client.deliver(peer, PROBE, deadline=time.monotonic() + 0.8)
    except PeerMailDeliveryError:
        return {"status": "app_offline"}
    # Older sticker-v1 receivers reject the probe before claiming a receipt.
    if result == {"status": "invalid"}:
        return {"idle_seconds": None}
    if result.keys() == {"idle_seconds"}:
        return {"idle_seconds": _seconds(result["idle_seconds"])}
    return {"status": "disabled" if result == {"status": "disabled"} else "app_offline"}


def _route(runtime, data, database_url):
    remote = data.copy()
    if remote.pop("file", None) is not None:
        remote["detail"] = _with_notice(data["detail"], "Remote stickers cannot open sender files.")

    def display(peer):
        if not peer:
            return _local(runtime, data, database_url)["status"]
        try:
            status = runtime.client.deliver(peer, remote).get("status")
        except PeerMailDeliveryError:
            return "unconfirmed"
        return status if isinstance(status, str) and status in RESULTS else "unconfirmed"

    peers = ["", *runtime.config.peers]
    with ThreadPoolExecutor(max_workers=min(8, len(peers))) as pool:
        screens = dict(zip(peers, pool.map(lambda peer: _probe(runtime, peer), peers)))
        active = {p: r["idle_seconds"] for p, r in screens.items() if "idle_seconds" in r}
        if not active:
            return "disabled" if {"status": "disabled"} in screens.values() else "app_offline"
        outcomes = []
        if None not in active.values():
            best = min(active.values())
            winners = [p for p, idle in active.items() if idle == best]
            if len(winners) == 1:
                status = display(winners[0])
                if len(active) == 1 or status not in {"app_offline", "helper_unavailable", "display_failed",
                                                       "mac_required", "unconfigured", "unconfirmed"}:
                    return status
                del active[winners[0]]
                outcomes.append(status)
        outcomes.extend(pool.map(display, active))
        for status in ("id_conflict", "shown", "unconfirmed", "rate_limited"):
            if status in outcomes:
                return status
        return outcomes[0]


def _display(item, *, agent=None):
    if sys.platform != "darwin":
        return "mac_required"
    request = {"display": 0, "seconds": 600, "items": [item]}
    env = {"HOME": str(Path.home()), "PATH": "/usr/bin:/bin"}
    if agent:
        env["AGENT_NAME"] = agent
    try:
        process = subprocess.run(
            [str(HELPER), "stickers" if agent else "peer-stickers"], input=json.dumps(request).encode(),
            env=env, cwd="/",
            capture_output=True, timeout=3, start_new_session=True,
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


def receive(runtime: PeerMailRuntime, peer: str, data: dict):
    # peer is selected by the mTLS certificate pin, never a field in data.
    if not isinstance(peer, str) or not peer:
        return 200, {"status": "invalid"}
    if peer not in runtime.config.sticker_sources:
        return 200, {"status": "disabled"}
    if data == PROBE and LABEL_PATTERN.fullmatch(peer):
        return 200, _screen()
    if not LABEL_PATTERN.fullmatch(peer) or not _valid(data):
        return 200, {"status": "invalid"}
    if isinstance(sys.platform, str) and sys.platform.startswith("linux"):
        return 200, _send_bridge(runtime, data, None, peer=peer)
    return 200, _present(runtime.delivery_store, peer, data)


def _present(store, peer, data):
    # An empty peer is reserved for the locally authenticated owner.
    key = (peer, data["id"], data["request"])
    digest = _digest(data)
    receipt = store.sticker_receipt
    try:
        status = receipt(key, digest)
    except sqlite3.Error:
        return {"status": "storage_unavailable"}
    if status == "claimed":
        item = dict(id=data["request"], text=data["question"], detail=data["detail"])
        if "color" in data:
            item["color"] = data["color"]
        if peer:
            item["forwardedFrom"] = f"{data['sender']}@{peer}"
            status = _display(item)
        else:
            if "file" in data:
                path = data["file"]
                if show_files_result([path], absolute_only=True)["present"]:
                    item["file"] = path
                else:
                    item["detail"] = _with_notice(item["detail"], "Local file missing or unreadable.")
            status = _display(item, agent=data["sender"])
        try:
            receipt(key, digest, status)
        except sqlite3.Error:
            status = "unconfirmed"
    return {"status": status}
