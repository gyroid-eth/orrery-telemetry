"""Exact legacy Claude transcript bindings from hook-written self receipts.

No database, tmux, process, content-name or cwd discovery takes place here.
The dashboard supplies the project registration and current tmux launch data.
"""
from __future__ import annotations

import collections
from datetime import datetime
import hashlib
import json
import math
import os
import re
import stat

try:
    from .display_cache import _VersionedDisplayCache, file_version
    from .dsh_history import same_registered_project
except ImportError:
    from display_cache import _VersionedDisplayCache, file_version
    from dsh_history import same_registered_project


CONVERSATION_RESUME_OPTION = "@agentstack_claude_conversation_resume"
_ROSTER_RECEIPTS = _VersionedDisplayCache(2048)
_ROSTER_TRANSCRIPT_HEADERS = _VersionedDisplayCache(2048)
_CONTINUATIONS = _VersionedDisplayCache(2048)
_DERIVATIONS = _VersionedDisplayCache(2048)
_CONTINUATION_TAIL = 65536
# A hook keeps reporting the first id, so every later move adds one step.
_CONTINUATION_LIMIT = 64


def invalidate_roster_cache():
    _ROSTER_RECEIPTS.invalidate()
    _ROSTER_TRANSCRIPT_HEADERS.invalidate()
    _CONTINUATIONS.invalidate()
    _DERIVATIONS.invalidate()


def conversation_resume_receipt(registration: dict, sid: str, path: str, *,
                                tmux_id: str, created: int, tmux_pid: int) -> str:
    """Fingerprint the exact conversation passed to this tmux launch."""
    fields = (registration["agent_id"], registration["agent_name"], registration["project_key"],
              registration["program"], sid, os.path.realpath(path), tmux_id, created, tmux_pid)
    return hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()


def _history_regular_json(path: str) -> dict | None:
    """Read bounded hook metadata, without following a final symlink or FIFO."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return None
            raw = handle.read(65537)
        if len(raw) > 65536:
            return None
        record = json.loads(raw)
        return record if isinstance(record, dict) else None
    except (OSError, ValueError):
        return None


class ReceiptIndex:
    """One receipt snapshot per roster, including competing self claims.

    This is deliberately independent of the resume/selfref caches. Replacing
    an index on SessionStart must invalidate an exported binding immediately.
    """

    def __init__(self, directory: str, *, roster=False):
        self.directory = directory
        self.roster = roster
        self.records = {}
        self.owners = collections.defaultdict(set)
        self._physical_dirs = {}
        self._projects_match = {}
        try:
            entries = sorted(os.listdir(self.directory))
        except OSError:
            entries = []
        versions = []
        for entry in entries:
            if not re.fullmatch(r"[0-9]+\.json", entry):
                continue
            aid = int(entry[:-5])
            ver = file_version(os.path.join(self.directory, entry))
            versions.append((aid, ver))
            record = self.read_record(entry, ver=ver)
            self.records[aid] = record
            if not record or record.get("schema_version") != 2 or record.get("binding_kind") != "self":
                continue
            if record.get("provider") not in (None, "claude") or record.get("program") not in (None, "claude", "claude-code"):
                continue
            name = record.get("agent_name")
            if not isinstance(name, str) or not name or record.get("registered_by") not in ("", name):
                continue
            sid = record.get("session_id")
            path = record.get("transcript_path")
            if isinstance(sid, str) and sid:
                self.owners[("session", sid)].add(aid)
            if isinstance(path, str) and os.path.isabs(path):
                try:
                    self.owners[("path", self.transcript_realpath(path))].add(aid)
                except (OSError, ValueError):
                    pass
        self.version = hashlib.sha256(repr((file_version(self.directory), tuple(versions))).encode()).digest()

    def read_record(self, entry, *, ver=None):
        path = os.path.join(self.directory, entry)
        if not self.roster:
            return _history_regular_json(path)
        if ver is None:
            return _ROSTER_RECEIPTS.get(path, lambda: file_version(path), lambda: _history_regular_json(path))
        first = True

        def version():
            nonlocal first
            if first:
                first = False
                return ver
            return file_version(path)

        return _ROSTER_RECEIPTS.get(path, version, lambda: _history_regular_json(path))

    def physical_dir(self, path):
        if path not in self._physical_dirs:
            self._physical_dirs[path] = os.path.realpath(path)
        return self._physical_dirs[path]

    def transcript_realpath(self, path):
        if self.roster:
            directory, name = os.path.split(path)
            if name not in ("", ".", ".."):
                candidate = os.path.join(self.physical_dir(directory), name)
                if not os.path.islink(candidate):
                    return candidate
        return os.path.realpath(path)

    def projects_match(self, saved, expected):
        if not self.roster or not isinstance(saved, str):
            return same_registered_project(saved, expected)
        key = (saved, expected)
        if key not in self._projects_match:
            self._projects_match[key] = same_registered_project(saved, expected)
        return self._projects_match[key]


_CLAUDE_BINDING_REASONS = {
    "invalid_binding": "Claude history has no valid project-scoped self-registration receipt.",
    "binding_missing": "Claude history has no SessionStart or self-registration receipt.",
    "ambiguous_binding": "More than one agent claims this Claude conversation.",
    "no_transcript": "The Claude receipt does not name a usable transcript in Claude projects.",
    "id_mismatch": "The Claude session ID, transcript filename and native metadata do not agree.",
    "receipt_predates_session": "This Claude receipt predates the current tmux session.",
}


def _claude_transcript_identity(path: str, session_id: str) -> tuple[bool, list | None]:
    """Check only native top-level metadata in a finite JSONL prefix.

    Claude has no Codex-style session_meta header. Metadata records may precede
    its first user/assistant record; a missing ID or an oversized prefix fails
    closed. Neither message text nor tool arguments supply identity evidence.
    A compact copies large file snapshots ahead of the first message, so its
    `derived-from` record is evidence too. The second value is the ids that
    record says the file was made from, or None without one.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return False, None
            remaining = 262144
            for _ in range(64):
                line = handle.readline(remaining + 1)
                remaining -= len(line)
                if remaining < 0 or not line.endswith(b"\n"):
                    break
                record = json.loads(line)
                if not isinstance(record, dict):
                    break
                kind = record.get("type")
                if kind in ("user", "assistant", "derived-from") and "sessionId" in record:
                    sources = None
                    if kind == "derived-from":
                        listed = record.get("sessions")
                        sources = [source.get("id") for source in listed if isinstance(source, dict)
                                   ] if isinstance(listed, list) else []
                    return record["sessionId"] == session_id, sources
    except (OSError, ValueError, RecursionError):
        pass
    return False, None


def _claude_transcript_matches(path: str, session_id: str) -> bool:
    return _claude_transcript_identity(path, session_id)[0]


def _continued_in(path: str) -> str | None:
    """The id a transcript's tail hands over to, "" for none, None if unreadable.

    Reading backwards, a conversation record before any `continued-in` means
    this file is still the conversation (it was resumed after the hand-over).
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode):
                return None
            start = max(0, info.st_size - _CONTINUATION_TAIL)
            handle.seek(start)
            lines = handle.read(_CONTINUATION_TAIL).split(b"\n")
    except OSError:
        return None
    # A tail normally begins in the middle of a record.
    for line in reversed(lines[1 if start else 0:]):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except (ValueError, RecursionError):
            return ""
        kind = record.get("type") if isinstance(record, dict) else None
        if kind in ("user", "assistant"):
            return ""
        if kind == "continued-in":
            target = record.get("continuedInSessionId")
            if isinstance(target, str) and re.fullmatch(r"[A-Za-z0-9-]{8,128}", target):
                return target
            return ""
    return ""


def continuation_chain(path: str, session_id: str, *, agent_id: int, index) -> list[tuple[str, str]]:
    """[(id, transcript)] from this transcript to where Claude Code moved it.

    A step is taken only to `<id>.jsonl` in the same folder that carries that
    id, says it was derived from this one and is no other agent's; anything
    else leaves the conversation where it was. `index()` returns the
    ReceiptIndex and is called only when there is a step to check.
    """
    chain = [(session_id, path)]
    seen = {session_id}
    while len(chain) <= _CONTINUATION_LIMIT:
        current_id, current = chain[-1]
        target = _CONTINUATIONS.get(current, lambda: file_version(current),
                                    lambda: _continued_in(current))
        if not target or target in seen:
            break
        successor = os.path.join(os.path.dirname(current), target + ".jsonl")
        matched, sources = _claude_transcript_identity(successor, target)
        if not matched or current_id not in (sources or ()):
            break
        receipts = index()
        if not (receipts.owners.get(("session", target), set()) <= {agent_id}
                and receipts.owners.get(("path", receipts.transcript_realpath(successor)), set())
                <= {agent_id}):
            break
        seen.add(target)
        chain.append((target, successor))
    return chain


def conversation_ids(path: str, session_id: str) -> list[str]:
    """This id, then the ids its transcript says it was made from, nearest first."""
    ids = [session_id]
    for current in ids:  # grows while it is walked
        if len(ids) > _CONTINUATION_LIMIT:
            break
        transcript = os.path.join(os.path.dirname(path), current + ".jsonl")

        def sources():
            matched, listed = _claude_transcript_identity(transcript, current)
            return tuple(listed or ()) if matched else None

        # The prefix of a transcript does not change while it is appended to.
        for source in _DERIVATIONS.get(transcript, lambda: (file_version(transcript) or ())[:2],
                                       sources) or ():
            if (isinstance(source, str) and re.fullmatch(r"[A-Za-z0-9-]{8,128}", source)
                    and source not in ids):
                ids.append(source)
    return ids


def history_binding(
    session: str, registration: dict | None, *, projects: str, index: ReceiptIndex,
    session_created: float | None = None, conversation_resume: tuple[str, int, str] | None = None,
    stopped: bool = False,
) -> dict:
    """Export an exact legacy Claude receipt, never the heuristic resolver."""
    def unbound(reason):
        return {"history_binding": "unbound",
                "history_binding_reason": _CLAUDE_BINDING_REASONS[reason],
                "history_binding_reason_code": reason,
                "transcript_path": None, "history_session_id": None,
                "history_receipt_ts": None}

    if registration is None:
        return unbound("invalid_binding")
    aid = registration["agent_id"]
    if aid not in index.records:
        return unbound("binding_missing")
    record = index.records[aid]
    if not record or not (
        record.get("schema_version") == 2 and record.get("binding_kind") == "self"
        and type(record.get("agent_id")) is int and record["agent_id"] == aid
        and record.get("agent_name") == session
        and index.projects_match(record.get("project_key"), registration["project_key"])
        and record.get("registered_by") in ("", session)
        and record.get("provider") in (None, "claude")
        and record.get("program") in (None, registration["program"])
    ):
        return unbound("invalid_binding")
    sid = record.get("session_id")
    if not isinstance(sid, str) or not re.fullmatch(r"[A-Za-z0-9-]{8,128}", sid):
        return unbound("invalid_binding")
    path = record.get("transcript_path")
    if not isinstance(path, str) or not os.path.isabs(path):
        return unbound("no_transcript")
    root = index.physical_dir(projects) if index.roster else os.path.realpath(projects)
    try:
        real_path = index.transcript_realpath(path)
    except (OSError, ValueError):
        return unbound("no_transcript")
    # Only a top-level native transcript: not a subagent file, arbitrary path,
    # symlink alias, or a session inferred from the receipt's cwd.
    relative = os.path.relpath(real_path, root)
    if (real_path != os.path.abspath(path) or relative.startswith(".." + os.sep)
            or len(relative.split(os.sep)) != 2 or not os.path.isfile(real_path)):
        return unbound("no_transcript")
    if os.path.basename(real_path) != sid + ".jsonl":
        return unbound("id_mismatch")
    if (index.owners[("session", sid)] != {aid}
            or index.owners[("path", real_path)] != {aid}):
        return unbound("ambiguous_binding")
    def matches():
        return _claude_transcript_matches(real_path, sid)

    if stopped and index.roster:
        # Keep competing-claim and path checks above live on every poll.
        matched = _ROSTER_TRANSCRIPT_HEADERS.get((real_path, sid), lambda: file_version(real_path),
                                                 lambda: matches() or None)
    else:
        matched = matches()
    if not matched:
        return unbound("id_mismatch")
    # Claude Code can move a conversation to a new file while its hooks keep
    # reporting the old id, so the receipt alone cannot name the live one.
    chain = continuation_chain(real_path, sid, agent_id=aid, index=lambda: index)
    # Do not publish a snapshot whose own receipt changed while we validated
    # the transcript (resume, /clear, failed rewrite, or explicit removal).
    if index.read_record(f"{aid}.json") != record:
        return unbound("invalid_binding")
    receipt_ts = record.get("ts")
    receipt_epoch = None
    try:
        # The legacy writer uses time.strftime: no offset, dashboard host time.
        # Preserve that value for display; do not label it as UTC.
        if not isinstance(receipt_ts, str) or len(receipt_ts) > 64:
            raise ValueError("no receipt timestamp")
        receipt_epoch = datetime.fromisoformat(receipt_ts).timestamp()
    except (ValueError, OverflowError, OSError):
        receipt_ts = None
    current_sid, current_path = chain[-1]
    metadata = {"history_session_id": current_sid, "history_receipt_ts": receipt_ts}
    if (receipt_epoch is not None and type(session_created) in (int, float)
            and math.isfinite(session_created) and 0 < session_created
            and receipt_epoch < session_created):
        # Hooks are disabled in conversation-only mode. Its tmux receipt can
        # confirm freshness for this launch after the self receipt has proved
        # ownership of the same native conversation.
        tmux_id, tmux_pid, receipt = conversation_resume or ("", 0, "")
        proven_keys = {registration["project_key"], record["project_key"]}
        # The launch may predate a move: any step of the chain proves it.
        if not (re.fullmatch(r"\$\d+", tmux_id) and tmux_pid > 0
                and any(receipt == conversation_resume_receipt(
                    {**registration, "project_key": key}, step_sid, step_path, tmux_id=tmux_id,
                    created=int(session_created), tmux_pid=tmux_pid)
                    for key in proven_keys for step_sid, step_path in chain)):
            result = unbound("receipt_predates_session")
            result.update(metadata, history_binding="stale")
            return result
    return {"history_binding": "bound", "history_binding_reason": "",
            "history_binding_reason_code": "bound", "transcript_path": current_path,
            **metadata}
