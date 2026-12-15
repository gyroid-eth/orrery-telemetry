"""A pinned Peer Mail server vouches for its own authenticated agent.

There is no name, destination, file, command or navigation target in the
model-facing question. Never parse a normal message as a display request.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import unicodedata

from .peer_mail import LABEL_PATTERN, PeerMailRuntime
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


def send(runtime: PeerMailRuntime, sender, request_id, question, detail):
    peer = runtime.config.sticker_target
    if not peer:
        return {"status": "unconfigured"}
    data = dict(kind=KIND, sender=sender.name, id=sender.id, request=request_id, question=question, detail=detail)
    if not _valid(data):
        return {"status": "invalid"}
    try:
        result = runtime.client.deliver(peer, data)
    except PeerMailDeliveryError as exc:
        return {"status": "unconfirmed", "reason": exc.code}
    status = result.get("status")
    return {"status": status if isinstance(status, str) and status in RESULTS else "unconfirmed"}


def _display(item):
    if sys.platform != "darwin":
        return "mac_required"
    request = {"display": 0, "seconds": 600, "items": [item]}
    try:
        process = subprocess.run(
            [str(HELPER), "peer-stickers"], input=json.dumps(request).encode(),
            env={"HOME": str(Path.home()), "PATH": "/usr/bin:/bin"}, cwd="/",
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
    key = (peer, data["id"], data["request"])
    digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    receipt = runtime.delivery_store.sticker_receipt
    try:
        status = receipt(key, digest)
    except sqlite3.Error:
        return 200, {"status": "storage_unavailable"}
    if status == "claimed":
        item = dict(id=data["request"], text=data["question"], detail=data["detail"],
                    forwardedFrom=f"{data['sender']}@{peer}")
        status = _display(item)
        try:
            receipt(key, digest, status)
        except sqlite3.Error:
            status = "unconfirmed"
    return 200, {"status": status}
