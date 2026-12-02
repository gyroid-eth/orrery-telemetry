"""Read the last turn's terminal outcome from each harness's own record.

This is display evidence, never an authenticated event.  Every reader is
bounded and fails closed: a missing, truncated, or unreadable record is
unknown, not a stalled turn.  Message content is never extracted into the
result; only the terminal status and timestamp leave this module.
"""
from __future__ import annotations

from collections import deque
from datetime import datetime
from functools import lru_cache
import json
import os
from pathlib import Path
import select
import sqlite3
import stat
import subprocess
import time

TAIL_BYTES = 512 * 1024
STALLED_MAX_AGE = 24 * 60 * 60
_ZSTD_TIMEOUT = 8.0
_DECODE_JSON_LINE = json.JSONDecoder().decode

REASONS = {
    "max_tokens": "the last turn hit the output limit",
    "api_error": "the last turn ended with an API error",
}

# The two exact sentences the public Antigravity adapter matches.  A generic
# "output token limit" phrase also appears in unrelated checkpoint messages.
_AGY_OUTPUT_LIMIT = (
    "your previous response was cut off because it exceeded the output token limit",
    "your response exceeded the maximum output token limit and was truncated",
)


def _epoch(value):
    """ISO-8601 text, Unix seconds, or Unix milliseconds; None when unknown."""
    if type(value) in (int, float):
        number = float(value)
        return int(number / 1000) if number > 10_000_000_000 else int(number)
    if not isinstance(value, str) or not value:
        return None
    try:
        return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())
    except (ValueError, OverflowError, OSError):
        return None


def _text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("message", "error", "detail"):
            if isinstance(value.get(key), str):
                return value[key]
        try:
            return json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError):
            return ""
    return ""


def _failure_kind(value):
    text = " ".join(_text(value).lower().split())
    if "max_output_tokens" in text or "max output tokens" in text:
        return "max_tokens"
    return "api_error"


def _result(state, reason="", at=None):
    return {"state": state, "reason": reason, "at": at}


def _regular(path):
    """Open a regular, owned file without following a final symlink."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            os.close(descriptor)
            return None
        return descriptor, info
    except OSError:
        return None


def _rows(data):
    rows = []
    for line in data.splitlines():
        try:
            value = _DECODE_JSON_LINE(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(value, dict):
            rows.append(value)
    return rows


def _tail_rows(path, limit=TAIL_BYTES):
    opened = _regular(path)
    if opened is None:
        return None
    descriptor, info = opened
    try:
        start = max(0, info.st_size - limit)
        data = os.pread(descriptor, info.st_size - start, start)
    except OSError:
        return None
    finally:
        os.close(descriptor)
    if start and b"\n" in data:
        data = data.split(b"\n", 1)[1]
    return _rows(data.decode("utf-8", "replace"))


def _zstd_rows(path, limit=TAIL_BYTES):
    """Keep only the decompressed tail; never hold a whole large session."""
    opened = _regular(path)
    if opened is None:
        return None
    os.close(opened[0])
    try:
        process = subprocess.Popen(
            ["zstd", "-dc", "--", str(path)],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        return None
    chunks, total, trimmed = deque(), 0, False
    deadline = time.monotonic() + _ZSTD_TIMEOUT
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            if os.name != "nt":
                ready, _, _ = select.select([process.stdout], [], [], remaining)
                if not ready:
                    return None
            chunk = process.stdout.read(65536)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            while total > limit and chunks:
                total -= len(chunks[0])
                chunks.popleft()
                trimmed = True
    except (OSError, ValueError):
        return None
    finally:
        try:
            process.kill()
        except OSError:
            pass
        try:
            process.wait(timeout=2)
        except (OSError, subprocess.SubprocessError):
            pass
    data = b"".join(chunks)
    if trimmed and b"\n" in data:
        data = data.split(b"\n", 1)[1]
    return _rows(data.decode("utf-8", "replace"))


def _claude_input(row):
    """A user-side row that can start or continue a turn.

    Human and hook prompts are the common case.  A meta user row is a system
    reminder inside the current turn, not a new turn; treating it as a start
    would hide a terminal row immediately before it.  Tool results are part of
    the assistant's current turn, not a new one.
    """
    if (row.get("type") != "user" or row.get("isSidechain") is True
            or row.get("isMeta")):
        return False
    content = (row.get("message") or {}).get("content")
    if isinstance(content, list):
        return not any(isinstance(block, dict) and block.get("type") == "tool_result"
                       for block in content)
    return isinstance(content, str)


def _claude(rows):
    start = next((index for index in range(len(rows) - 1, -1, -1)
                  if _claude_input(rows[index])), None)
    # A long turn can push its human prompt out of the bounded tail.  A
    # terminal assistant row after the tail start is still evidence.
    if start is None:
        start = -1
    assistant = error = None
    for index, row in enumerate(rows[start + 1:], start + 1):
        if row.get("type") == "assistant" and row.get("isSidechain") is not True:
            assistant = (index, row)
        elif (row.get("type") == "system" and row.get("isSidechain") is not True
              and (row.get("level") == "error" or row.get("subtype") == "api_error")):
            error = (index, row)
    if assistant is None:
        return (_result("stalled", "api_error", _epoch(error[1].get("timestamp")))
                if error is not None else None)
    index, row = assistant
    at = _epoch(row.get("timestamp"))
    message = row.get("message") or {}
    stop = message.get("stop_reason")
    if row.get("isApiErrorMessage") is True:
        return _result("stalled", "api_error", at)
    if stop == "max_tokens":
        return _result("stalled", "max_tokens", at)
    if stop in ("end_turn", "stop_sequence", "refusal"):
        return _result("ok", "", at)
    # tool_use and an unfinished response are not turn ends.  An error after
    # them is the last evidence we have, so do not turn it into a normal wait.
    if error is not None and error[0] > index:
        return _result("stalled", "api_error", _epoch(error[1].get("timestamp")))
    return None


_CODEX_HOUSEKEEPING = frozenset({"token_count", "turn_context"})


def _codex_housekeeping(row):
    if row.get("type") == "turn_context":
        return True
    return (row.get("type") == "event_msg"
            and (row.get("payload") or {}).get("type") in _CODEX_HOUSEKEEPING)


def _codex(rows):
    start = next((index for index in range(len(rows) - 1, -1, -1)
                  if rows[index].get("type") == "event_msg"
                  and (rows[index].get("payload") or {}).get("type")
                  in ("task_started", "turn_started")), None)
    # A long turn can push its start out of the bounded tail; a terminal
    # event after the tail start still identifies the last turn's outcome.
    if start is None:
        start = -1
    complete = abort = trailing_error = None
    trailing_index = -1
    for index, row in enumerate(rows[start + 1:], start + 1):
        if row.get("type") != "event_msg":
            continue
        payload = row.get("payload") or {}
        kind = payload.get("type")
        if kind in ("task_complete", "turn_complete"):
            complete = row
        elif kind == "turn_aborted":
            abort = row
        elif kind == "error":
            trailing_error, trailing_index = row, index
    if complete is not None:
        payload = complete.get("payload") or {}
        failure = payload.get("error")
        at = _epoch(payload.get("completed_at") or complete.get("timestamp"))
        return (_result("stalled", _failure_kind(failure), at) if failure
                else _result("ok", "", at))
    if abort is not None:
        payload = abort.get("payload") or {}
        reason = payload.get("reason")
        if isinstance(reason, dict):
            reason = reason.get("kind")
        if isinstance(reason, str) and reason.lower() == "budget_limited":
            return _result("unknown")
        failure = payload.get("error")
        at = _epoch(payload.get("completed_at") or abort.get("timestamp"))
        return (_result("stalled", _failure_kind(failure), at) if failure
                else _result("ok", "", at))
    # An error followed by real progress is not a terminal stop.  Usage and
    # context bookkeeping can still be written after a terminal error.
    if trailing_error is not None and all(
            _codex_housekeeping(row) for row in rows[trailing_index + 1:]):
        return _result("stalled", "api_error", _epoch(trailing_error.get("timestamp")))
    return None


def _dsh(rows):
    start = next((index for index in range(len(rows) - 1, -1, -1)
                  if rows[index].get("type") == "turn/start"), None)
    end = next((index for index in range(len(rows) - 1, -1, -1)
                if rows[index].get("type") == "turn/end"), None)
    # A long turn can push its start out of the bounded tail.  Its end is
    # still the last terminal record unless a newer turn started after it.
    if end is None or (start is not None and start > end):
        return None
    row = rows[end]
    reason = (row.get("data") or {}).get("reason") or {}
    kind, at = reason.get("kind"), _epoch(row.get("time"))
    if kind == "max-tokens":
        return _result("stalled", "max_tokens", at)
    if kind == "error":
        return _result("stalled", _failure_kind(reason.get("error")), at)
    if kind in ("completed", "blocked", "interrupted", "aborted"):
        return _result("ok", "", at)
    return None


_HERMES_ERRORS = frozenset({"error", "agent_error", "content_filter"})


def _hermes(path, session_id):
    if not isinstance(session_id, str) or not session_id:
        return None
    opened = _regular(path)
    if opened is None:
        return None
    os.close(opened[0])
    try:
        connection = sqlite3.connect(Path(path).as_uri() + "?mode=ro",
                                     uri=True, timeout=0.1)
        try:
            connection.execute("PRAGMA query_only=ON")
            connection.set_progress_handler(lambda: 1, 10000)
            row = connection.execute(
                "SELECT role, finish_reason, timestamp FROM messages "
                "WHERE session_id=? ORDER BY id DESC LIMIT 1", (session_id,)).fetchone()
        finally:
            connection.close()
    except (sqlite3.Error, OSError, ValueError):
        return None
    if row is None:
        return None
    role, finish, at = row
    finish = finish.strip().lower() if isinstance(finish, str) else finish
    if role != "assistant":
        # A trailing user/tool row is interrupted, not an API failure.
        return _result("unknown")
    if finish == "length":
        return _result("stalled", "max_tokens", _epoch(at))
    if finish in _HERMES_ERRORS:
        return _result("stalled", "api_error", _epoch(at))
    return _result("ok", "", _epoch(at))


def _agy(rows):
    start = next((index for index in range(len(rows) - 1, -1, -1)
                  if rows[index].get("type") in ("USER_INPUT", "USER_EXPLICIT")), None)
    # A long turn can push its user input out of the bounded tail.
    if start is None:
        start = -1
    normal = failure = None
    for index, row in enumerate(rows[start + 1:], start + 1):
        kind, status = row.get("type"), row.get("status")
        if (kind == "PLANNER_RESPONSE" and status == "DONE"
                and not row.get("tool_calls")):
            normal = (index, row)
        elif kind == "ERROR_MESSAGE" or (kind == "PLANNER_RESPONSE" and status == "ERROR"):
            failure = (index, row)
    if normal is not None and (failure is None or normal[0] > failure[0]):
        return _result("ok", "", _epoch(normal[1].get("created_at")))
    if failure is not None:
        row = failure[1]
        text = " ".join(_text(row.get("error") or row.get("content")).lower().split())
        reason = "max_tokens" if any(marker in text for marker in _AGY_OUTPUT_LIMIT) else "api_error"
        terminal = row.get("type") == "PLANNER_RESPONSE" or reason == "max_tokens"
        if normal is None or terminal:
            return _result("stalled", reason, _epoch(row.get("created_at")))
        # A generic ERROR_MESSAGE after a normal response is a tool failure.
        return _result("ok", "", _epoch(normal[1].get("created_at")))
    return None


def _identity(path):
    try:
        info = os.stat(path, follow_symlinks=False)
    except OSError:
        return None
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


@lru_cache(maxsize=1024)
def _cached(program, transcript_path, session_id, identity):
    if program in ("claude", "claude-code"):
        rows = _tail_rows(transcript_path)
        return _claude(rows) if rows is not None else None
    if program in ("codex", "codex-cli"):
        rows = _tail_rows(transcript_path)
        return _codex(rows) if rows is not None else None
    if program == "dsh":
        rows = (_zstd_rows(transcript_path) if transcript_path.endswith(".zstd")
                else _tail_rows(transcript_path))
        return _dsh(rows) if rows is not None else None
    if program == "hermes":
        return _hermes(transcript_path, session_id)
    if program in ("agy", "antigravity", "antigravity-cli", "antigravity-agent"):
        rows = _tail_rows(transcript_path)
        return _agy(rows) if rows is not None else None
    return None


def observe(program, transcript_path, *, session_id=None, now=None):
    """The last turn's outcome for one bound transcript, or None when unknown."""
    if not isinstance(program, str) or not isinstance(transcript_path, str):
        return None
    identity = _identity(transcript_path)
    if identity is None:
        return None
    outcome = _cached(program, transcript_path, session_id, identity)
    if not outcome:
        return None
    at = outcome.get("at")
    if outcome["state"] == "stalled" and (at is None or now is None or now - at > STALLED_MAX_AGE):
        return _result("unknown")
    return outcome

