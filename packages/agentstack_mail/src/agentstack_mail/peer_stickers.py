"""A pinned Peer Mail server vouches for its own authenticated agent.

There is no name, destination, file, command or navigation target in the
model-facing question. Never parse a normal message as a display request.
"""
from __future__ import annotations

from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import unicodedata

from .peer_mail import LABEL_PATTERN, PeerDeliveryStore, PeerMailRuntime, sqlite_path_from_database_url
from .peer_mail_https import PeerMailDeliveryError

KIND = "sticker-v1"
HELPER = Path("/Applications/ORRERY.app/Contents/MacOS/orrery-annotate")
RESULTS = {"shown", "unconfirmed", "id_conflict", "rate_limited", "disabled", "invalid",
           "mac_required", "helper_unavailable", "app_offline", "display_failed", "storage_unavailable"}


def _plain(value, limit):
    return (isinstance(value, str) and 0 < len(value) <= limit and value.strip()
            and all(unicodedata.category(c) not in {"Cc", "Cs", "Zl", "Zp"}
                    and (unicodedata.category(c) != "Cf" or c == "\u200d") for c in value))


def _valid(data):
    return (data.keys() == {"kind", "sender", "id", "request", "question", "detail"}
            and data["kind"] == KIND
            and isinstance(data["sender"], str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,31}", data["sender"])
            and type(data["id"]) is int and 0 < data["id"] < 2**63
            and isinstance(data["request"], str) and re.fullmatch(r"[A-Za-z0-9_-]{1,48}", data["request"])
            and _plain(data["question"], 120)
            and (data["detail"] is None or _plain(data["detail"], 240)))


@lru_cache(maxsize=1)
def _local_store(path: Path):
    return PeerDeliveryStore(path)


def send(runtime: PeerMailRuntime | None, sender, request_id, question, detail, *, database_url=None):
    data = dict(kind=KIND, sender=sender.name, id=sender.id, request=request_id, question=question, detail=detail)
    if not _valid(data):
        return {"status": "invalid"}
    peer = runtime.config.sticker_target if runtime else None
    if not peer:
        if sys.platform != "darwin":
            return {"status": "unconfigured"}
        try:
            if runtime:
                store = runtime.delivery_store
            else:
                path = sqlite_path_from_database_url(database_url)
                if path is None:
                    return {"status": "storage_unavailable"}
                store = _local_store(path)
        except (OSError, sqlite3.Error):
            return {"status": "storage_unavailable"}
        return _present(store, "", data)
    try:
        result = runtime.client.deliver(peer, data)
    except PeerMailDeliveryError as exc:
        return {"status": "unconfirmed", "reason": exc.code}
    status = result.get("status")
    return {"status": status if isinstance(status, str) and status in RESULTS else "unconfirmed"}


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
    if peer not in runtime.config.sticker_sources:
        return 200, {"status": "disabled"}
    if not LABEL_PATTERN.fullmatch(peer) or not _valid(data):
        return 200, {"status": "invalid"}
    return 200, _present(runtime.delivery_store, peer, data)


def _present(store, peer, data):
    # An empty peer is reserved for the locally authenticated owner.
    key = (peer, data["id"], data["request"])
    digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    receipt = store.sticker_receipt
    try:
        status = receipt(key, digest)
    except sqlite3.Error:
        return {"status": "storage_unavailable"}
    if status == "claimed":
        item = dict(id=data["request"], text=data["question"], detail=data["detail"])
        if peer:
            item["forwardedFrom"] = f"{data['sender']}@{peer}"
            status = _display(item)
        else:
            status = _display(item, agent=data["sender"])
        try:
            receipt(key, digest, status)
        except sqlite3.Error:
            status = "unconfirmed"
    return {"status": status}
