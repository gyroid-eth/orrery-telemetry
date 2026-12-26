"""One pending Exit per agent: wait for the present turn to end, then leave.

The request lives on the tmux session as ``@orrery-exit``, so it disappears
with the session and survives a dashboard restart. A thread runs only while a
request is pending; there is no standing poll.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import threading
import time

MARK = "@orrery-exit"
LIMIT = 1800
SETTLE = 30  # After /exit is sent, Mail stays held for this long.
# How to stop a turn, only for harnesses whose saved conversation was seen to
# resume after this key and /exit (all five on 2026-12-25). Check a new one first.
STOP_KEYS = {"claude": "Escape", "codex": "Escape", "antigravity": "Escape", "dsh": "Escape", "hermes": "C-c"}
TYPED = "|typed|"  # Before the end time: the request left its own /exit in the input.
NOT_OURS = ("ready", "working", "draft")  # The input is seen without it: empty, or with other text.
_VALUE = re.compile(r"([0-9a-f]{32})\|(typed\|)?([1-9]\d{9})\Z")


def launch_key(fields):
    """Name one launch without its clock: `ps` start times can move on WSL."""
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()[:32] if fields else ""


def pending(value, now=None):
    """(launch key, end, whether its /exit is in the input) of a request that still holds, else None."""
    match = _VALUE.match(value or "")
    if match and int(match[3]) > (time.time() if now is None else now):
        return match[1], int(match[3]), bool(match[2])
    return None


def stop_key(program):
    return next((key for name, key in STOP_KEYS.items() if (program or "").startswith(name)), None)


def stop_turn(seen, *, state, press, clock=time.monotonic, pause=time.sleep):
    """Stop the turn the person saw; return whether a key was sent.

    Each key needs a fresh screen that still shows a turn: on an empty prompt
    the same key opens a menu or closes the program. A stopped approval can
    leave the turn running, so look again, three times at most.
    """
    present, sent = state(), False
    if present != seen:
        return False
    for _ in range(3):
        if present not in ("working", "waiting") or not press():
            break
        sent, before, end = True, present, clock() + 3
        while clock() < end:
            pause(0.2)
            present = state()
            if present not in (before, "unknown"):
                break
    return sent


class PendingExits:
    """``launch(name)`` returns (session id, launch key, mark) of the present
    session or None, ``glance(name)`` the same from a recent process list;
    ``state(name)`` one of terminal_exit_state's words;
    ``leave(name, key)`` sends /exit to that launch and returns its result, with ``left``
    when it typed /exit, could not send Enter, and saw nothing that took the text away.
    With ``own_draft=True`` it also sends the /exit that an earlier try left in the input."""

    def __init__(self, *, launch, state, leave, mark, glance=None, final=lambda error: False,
                 clock=time.time, pause=time.sleep):
        self.launch, self.state, self.leave, self.mark = launch, state, leave, mark
        self.final, self.clock, self.pause = final, clock, pause
        self.glance = glance or launch
        self._lock = threading.Lock()
        self._watched, self._typed = {}, set()

    def request(self, name, asked=None):
        """Mark this launch and start waiting; False when it cannot be named or is not the ``asked`` one."""
        current = self.launch(name)
        if current is None or not current[1] or asked not in (None, current[1]):
            return False
        session_id, key, value = current
        held = pending(value, self.clock())
        if held is None or held[0] != key:
            held = key, int(self.clock()) + LIMIT
            if not self.mark(session_id, f"{key}|{held[1]}"):
                return False
        self.watch(name, *held)
        return True

    def typed(self, name, key):
        """This request left its /exit in the input. That text is not a person's
        draft, unless the input is already seen without it. A turn that has just
        begun can draw it late, so the first look of the wait decides then."""
        if self.state(name) not in ("ready", "draft"):
            with self._lock:
                if self._watched.get(name) == key:
                    self._typed.add(key)

    def watch(self, name, key, end, typed=False):
        with self._lock:
            if self._watched.get(name) == key:
                return
            self._watched[name] = key
            if typed:
                self._typed.add(key)
        threading.Thread(target=self._run, args=(name, key, end), daemon=True).start()

    def _run(self, name, key, end):
        began, sent, unknown = self.clock(), None, 0
        try:
            while True:
                self.pause(2 if self.clock() - began < 60 else 5)
                try:
                    current = self.glance(name)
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
                    if state in NOT_OURS:
                        self._typed.discard(key)  # An /exit that comes later is a person's.
                    own = key in self._typed
                    if own != held[2]:  # The mark tells a restarted dashboard.
                        self.mark(current[0], f"{key}{TYPED if own else '|'}{held[1]}")
                    unknown = unknown + 1 if state == "unknown" else 0
                    # A limit screen has no input. Exit itself knows how to leave it.
                    if state != "ready" and not (own and state == "typed") and (not unknown or unknown % 6):
                        continue
                    result = self.leave(name, key, **({"own_draft": True} if own else {}))
                    if result.get("ok"):
                        sent = self.clock()
                    elif self.final(result.get("error")):
                        self.mark(current[0], None)
                        return
                    elif result.get("left"):
                        self.typed(name, key)
                except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                    pass  # tmux can be briefly unavailable; the end time still holds.
                if self.clock() >= end + SETTLE:
                    return
        finally:
            with self._lock:
                if self._watched.get(name) == key:
                    del self._watched[name]
                    self._typed.discard(key)
