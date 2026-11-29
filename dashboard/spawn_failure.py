"""One short reason for a failed New agent launch, safe to show anywhere.

A failed launch used to reach the phone as a fixed "check the launch settings"
and the desktop as the launcher's exit status, while the cause sat only in
``dashboard/logs/spawn.log`` (2026-11-29: a broken ``git`` on the machine).
``describe`` turns the failed result into a fixed stage code and one cleaned
sentence; the dashboard stores it with the launch status, writes it to
``dashboard.log`` and the cockpit and the phone show it. Nothing here changes
how a launch runs.

The sentence leaves the machine (the phone), so it carries no home folder,
user name, e-mail address or anything shaped like a credential.
"""
from __future__ import annotations

import os
import re

LOG_HINT = "dashboard/logs/spawn.log"
MAX_REASON = 240

# Fixed codes, in the order a launch passes them.
STAGES = ("settings", "registration", "checkout", "workspace", "startup", "launcher")

_SUFFIXES = (
    re.compile(r"; child registration '[^']*' (?:remains|may remain) because the dashboard server "
               r"has no permission to delete it$"),
    re.compile(r"\s*\((?:spawn launcher|worktree checkout) exited with status -?\d+\)$"),
    re.compile(r"\s*\(spawn launcher exited before a live tmux session was created\)$"),
)
_BARE = re.compile(r"^(?:spawn launcher|worktree checkout) exited with status -?\d+$"
                   r"|^spawn launcher exited before a live tmux session was created$")

_SETTINGS = ("dir must ", "dir does not exist:", "working directory ", "work_dir ",
             "model not allowed", "unsupported model", "configured URL/model selection is unavailable",
             "My Chrome requires ", "Install Node.js to use Chrome DevTools", "unsupported_mcp_selection")
_REGISTRATION = ("register_agent ", "set_contact_policy failed", "invalid child name from register",
                 "parent registration token unavailable", "register_agent returned")
_WORKSPACE = ("agentstack: ", "The agent's login shell stopped", "cd to the working folder failed",
              "workspace check failed")
_STARTUP = ("Claude Code's first-run setup", "Claude Code is asking", "Claude Code is showing",
            "Claude terminated before readiness", "Claude readiness timeout", "Claude trust dialog",
            "spawn launcher did not finish readiness checks")
# report_child_early_exit in spawn_child.sh: "<CLI> exited <n>s after start, ..."
_EARLY_EXIT = re.compile(r"^\w[\w .-]{0,40} exited \d+s after start\b")

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_SECRET_FIELD = re.compile(r"(?i)\b(token|bearer|secret|password|passwd|api[_-]?key|authorization)"
                           r"(\s*[=:]\s*|\s+)([^\s,;]+)")
_LONG_RUN = re.compile(r"(?<![\w/.-])[A-Za-z0-9_+/=-]{32,}(?![\w/.-])")
_HOME_PATH = re.compile(r"/(?:Users|home)/[^/\s'\"`]+")
_SPACE = re.compile(r"\s+")


def clean(text: str, *, home: str | None = None) -> str:
    """One line with no personal paths or credential-shaped values."""
    text = text if isinstance(text, str) else ""
    home = os.path.expanduser("~") if home is None else home
    if home and home not in ("/", "~"):
        text = text.replace(home.rstrip("/"), "~")
    text = _HOME_PATH.sub("~", text)
    text = _EMAIL.sub("…", text)
    text = _SECRET_FIELD.sub(lambda m: f"{m.group(1)}{m.group(2)}…", text)
    text = _LONG_RUN.sub("…", text)
    text = _SPACE.sub(" ", text).strip()
    if len(text) > MAX_REASON:
        text = text[:MAX_REASON - 1].rstrip() + "…"
    return text


def _cause(error: str) -> str:
    previous = None
    while previous != error:
        previous = error
        for suffix in _SUFFIXES:
            error = suffix.sub("", error).strip()
    return "" if _BARE.match(error) else error


def _stage(cause: str, error: str) -> str:
    if error.startswith(_SETTINGS):
        return "settings"
    if error.startswith(_REGISTRATION):
        return "registration"
    if error.startswith("worktree checkout"):
        return "checkout"
    if cause.startswith(_WORKSPACE):
        return "workspace"
    if (cause.startswith(_STARTUP) or _EARLY_EXIT.match(cause)
            or error.startswith("spawn launcher did not finish readiness checks")):
        return "startup"
    return "launcher"


def describe(result: dict, *, home: str | None = None) -> dict:
    """``{"stage", "reason", "log"}`` for a failed launch result.

    ``reason`` is empty when the launcher left no cause line; the screens then
    point to ``log`` instead of guessing.
    """
    error = result.get("error") if isinstance(result, dict) else None
    error = error.strip() if isinstance(error, str) else ""
    cause = _cause(error)
    return {"stage": _stage(cause, error), "reason": clean(cause, home=home), "log": LOG_HINT}


def log_line(name: str, provider: str, failure: dict) -> str:
    """The single dashboard.log line for one failed launch."""
    reason = failure.get("reason") or f"no cause recorded; see {failure.get('log') or LOG_HINT}"
    return (f"spawn failed: name={clean(name) or '-'} provider={clean(provider) or '-'} "
            f"stage={failure.get('stage') or 'launcher'} reason={reason}")
