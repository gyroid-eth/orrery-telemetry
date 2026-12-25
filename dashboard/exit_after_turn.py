"""One pending Exit per agent: wait for the present turn to end, then leave.

The request lives on the tmux session as ``@orrery-exit``, so it disappears
with the session and survives a dashboard restart. A thread runs only while a
request is pending; there is no standing poll.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time

MARK = "@orrery-exit"
LIMIT = 1800
SETTLE = 30  # After /exit is sent, Mail stays held for this long.
_VALUE = re.compile(r"([0-9a-f]{32})\|([1-9]\d{9})\Z")


def launch_key(fields):
    """Name one launch without its clock: `ps` start times can move on WSL."""
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()[:32] if fields else ""


def pending(value, now=None):
    """(launch key, end) of a request that still holds, else None."""
    match = _VALUE.match(value or "")
    if match and int(match[2]) > (time.time() if now is None else now):
        return match[1], int(match[2])
    return None


class PendingExits:
    """``launch(name)`` returns (session id, launch key, mark) of the present
    session or None; ``state(name)`` one of terminal_exit_state's words;
    ``leave(name, key)`` sends /exit to that launch and returns its result."""

    def __init__(self, *, launch, state, leave, mark, final=lambda error: False, clock=time.time, pause=time.sleep):
        self.launch, self.state, self.leave, self.mark = launch, state, leave, mark
        self.final, self.clock, self.pause = final, clock, pause
        self._lock = threading.Lock()
        self._watched = {}

    def request(self, name):
        """Mark this launch and start waiting; False when it cannot be named."""
        current = self.launch(name)
        if current is None or not current[1]:
            return False
        session_id, key, value = current
        held = pending(value, self.clock())
        if held is None or held[0] != key:
            held = key, int(self.clock()) + LIMIT
            if not self.mark(session_id, f"{key}|{held[1]}"):
                return False
        self.watch(name, *held)
        return True

    def watch(self, name, key, end):
        with self._lock:
            if self._watched.get(name) == key:
                return
            self._watched[name] = key
        threading.Thread(target=self._run, args=(name, key, end), daemon=True).start()

    def _run(self, name, key, end):
        began, sent, unknown = self.clock(), None, 0
        try:
            while True:
                self.pause(2 if self.clock() - began < 60 else 5)
                try:
                    current = self.launch(name)
                    held = current and pending(current[2], self.clock())
                    if not held or held[0] != key or current[1] != key:
                        if current and current[2].startswith(key):
                            self.mark(current[0], None)  # Expired, or another launch took this pane.
                        return
                    if sent is not None:
                        if self.clock() - sent >= SETTLE:
                            self.mark(current[0], None)
                            return
                        continue
                    state = self.state(name)
                    unknown = unknown + 1 if state == "unknown" else 0
                    # A limit screen has no input. Exit itself knows how to leave it.
                    if state != "ready" and (not unknown or unknown % 6):
                        continue
                    result = self.leave(name, key)
                    if result.get("ok"):
                        sent = self.clock()
                    elif self.final(result.get("error")):
                        self.mark(current[0], None)
                        return
                except (OSError, RuntimeError, ValueError):
                    pass  # tmux can be briefly unavailable; the end time still holds.
                if self.clock() >= end + SETTLE:
                    return
        finally:
            with self._lock:
                if self._watched.get(name) == key:
                    del self._watched[name]
