"""Search every recorded conversation of this machine for the Reader, one request at a time."""
import json
from pathlib import Path
import re
import select
import socket
import subprocess
import sys
import time

COMMAND = Path(__file__).resolve().parents[1] / "bin/orrery-find"
RECORD = re.compile(r"record-[cxadh][0-9a-f]{8}(?:-[A-Za-z0-9_-]{1,80})?")
PLACE = re.compile(r"[0-9.e+]{1,30}-[cxadh][0-9a-f]{8}-[0-9.e+]{1,30}-(?:read|missed)")
_rows = {}


def _ask(request, gone=lambda: False, seconds=12):
    """The words go through a pipe, so neither a process list nor a log has them."""
    if sys.platform == "win32":  # orrery-find uses fcntl for its search lock.
        return {"ok": False, "error": "find_unavailable"}
    try:
        process = subprocess.Popen([sys.executable, str(COMMAND), "--asked"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL)
    except OSError:
        return {"ok": False, "error": "find_unavailable"}
    deadline, sent = time.monotonic() + seconds, json.dumps(request).encode()
    with process:
        while True:
            try:
                said, _ = process.communicate(sent, timeout=0.1)
                break
            except subprocess.TimeoutExpired:
                sent = None  # communicate() takes its input once and goes on sending it.
                if gone() or time.monotonic() > deadline:
                    process.kill()
                    process.communicate()
                    return {"ok": False, "error": "find_stopped"}
    try:
        return json.loads(said)
    except ValueError:
        return {"ok": False, "error": "find_unavailable"}


def hung_up(connection):
    """Whether the asker has closed the connection: the next letter typed ends this search."""
    try:
        return bool(select.select([connection], [], [], 0)[0]) and connection.recv(1, socket.MSG_PEEK) == b""
    except (OSError, ValueError):
        return True


def search(body, held, gone):
    """`held(name)` gives the paths of the conversations a running agent's own Reader can show."""
    words, place = body.get("words"), body.get("next")
    if (set(body) - {"words", "next"} or not isinstance(words, str) or not words.strip() or len(words) > 200
            or place is not None and not (isinstance(place, str) and PLACE.fullmatch(place))):
        return 400, {"ok": False, "error": "invalid_query"}
    found = _ask(body, gone)
    if found.get("ok") is not True:
        return 409, found
    shown = {name: held(name) for name in {hit["agent"] for hit in found["hits"]}}
    for hit in found["hits"]:
        hit["live"] = hit.pop("path") in shown[hit["agent"]]
    return 200, found


def binding(key):
    """The recorded conversation behind a `record-...` name, for the same Reader route as a running agent."""
    if not RECORD.fullmatch(key):
        return None
    row = _rows.get(key)
    if row is None or not Path(row["transcript_path"]).exists():
        row = _ask({"record": key}).get("agent")
        if row:
            if len(_rows) > 200:
                _rows.clear()
            _rows[key] = row
    return row
