"""Waits that agents declare for themselves, such as for CI or a long build.

Off until the operator creates the file. Nothing here checks whether the work
is done: the agent that waits closes its own wait.
"""
from __future__ import annotations

import json
import threading
import time

MAX_SECONDS = 86400
REASON_LIMIT = 200
_OFF = {"ok": False, "error": "declared waits are off"}
_LOCK = threading.Lock()


def _read(path):
    """{name: {reason, until, session}}, or None while the file is missing (off)."""
    try:
        with open(path, encoding="utf-8") as handle:
            raw = json.load(handle)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError):
        return {}
    return {name: wait for name, wait in (raw.items() if isinstance(raw, dict) else ())
            if isinstance(wait, dict) and isinstance(wait.get("reason"), str)
            and type(wait.get("until")) is int and isinstance(wait.get("session"), str)}


def update(path, name, wait, sessions, save):
    """Bind one agent's wait to the session it runs in now, or close it with None.

    `sessions(names)` returns {name: session} of the agents running now. The other waits stay in the file: an
    agent that is not seen now may only have another pane selected."""
    with _LOCK:
        waits = _read(path)
        if waits is None:
            return _OFF
        if wait is None:
            waits.pop(name, None)
            save(path, waits)
            return {"ok": True, "removed": name}
        reason = wait.get("reason") if isinstance(wait, dict) else None
        reason = reason.strip()[:REASON_LIMIT] if isinstance(reason, str) else ""
        seconds = wait.get("ttl_seconds") if reason else None
        if type(seconds) is not int or not 0 < seconds <= MAX_SECONDS:
            return {"ok": False, "error": f"wait needs a reason and ttl_seconds from 1 to {MAX_SECONDS}"}
        session = sessions([name]).get(name)
        if not session:
            return {"ok": False, "error": "no running terminal session to bind the wait to"}
        waits = _read(path)  # again: the operator can remove the file while the terminal is read
        if waits is None:
            return _OFF
        until = int(time.time()) + seconds
        waits[name] = {"reason": reason, "until": until, "session": session}
        save(path, waits)
    return {"ok": True, "wait": {"name": name, "reason": reason, "until": until}}


def current(path, sessions):
    """The waits whose session still runs, or None while off."""
    waits = _read(path)
    if not waits:
        return waits
    running, now = sessions(waits), time.time()
    return {name: {"reason": wait["reason"], "until": wait["until"], "overdue": wait["until"] <= now}
            for name, wait in waits.items() if running.get(name) == wait["session"]}
