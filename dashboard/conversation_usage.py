"""On-demand request and input-token totals for one bound conversation.

Reads only numeric usage fields from a verified transcript file or Hermes
SQLite sessions row. Conversation content, prompts, replies, error text, and
account details never leave this module. Unavailable or unreadable records
return explicit ``None`` values with a bounded reason code rather than zero.

``input_tokens`` always includes cache read and cache creation tokens across
harnesses so totals can be compared directly; ``cache_read_tokens`` and
``cache_creation_tokens`` carry the breakdown.
"""
from __future__ import annotations

from collections import OrderedDict
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import stat
import threading
import time

try:
    from dashboard import codex_rollout
except ModuleNotFoundError:  # Installed dashboard script.
    import codex_rollout

MAX_FILE_BYTES = 512 * 1024 * 1024
READ_TIMEOUT_SECONDS = 5.0
_CACHE_MAX = 64
_HERMES_MAX_CHAIN = 64
_DECODE = json.JSONDecoder().decode
_CLAUDE_PROGRAMS = frozenset({"claude", "claude-code"})
_CODEX_PROGRAMS = frozenset({"codex", "codex-cli"})
_CODEX_COUNTERS = ("input_tokens", "output_tokens", "total_tokens", "reasoning_output_tokens")
_HERMES_NON_COMPRESSION_MARKERS = ("_branched_from", "_delegate_from", "_reset_from")
_CACHE_LOCK = threading.Lock()
_CACHE: OrderedDict[tuple, dict] = OrderedDict()


def _unavailable(reason: str) -> dict:
    return {
        "available": False,
        "requests": None,
        "input_tokens": None,
        "cache_read_tokens": None,
        "cache_creation_tokens": None,
        "source": None,
        "reason": reason,
    }


def _available(source: str, requests: int, input_tokens: int,
               cache_read: int | None, cache_creation: int | None) -> dict:
    return {
        "available": True,
        "requests": requests,
        "input_tokens": input_tokens,
        "cache_read_tokens": cache_read,
        "cache_creation_tokens": cache_creation,
        "source": source,
        "reason": None,
    }


def _nonneg_int(value) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _decode_line(raw: bytes) -> dict | None:
    try:
        value = _DECODE(raw.decode("utf-8", "replace"))
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _open_regular(path: str):
    if not isinstance(path, str) or not os.path.isabs(path) or "\0" in path:
        return None, "unreadable"
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None, "unreadable"
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            os.close(fd)
            return None, "unreadable"
        if info.st_size > MAX_FILE_BYTES:
            os.close(fd)
            return None, "too_large"
        return os.fdopen(fd, "rb"), None
    except OSError:
        os.close(fd)
        return None, "unreadable"


def _iter_lines(path: str, *, archive: bool):
    """Yield raw lines from a plain file or Zstandard archive."""
    if archive:
        buffer = bytearray()
        with closing(codex_rollout.archive_blocks(path)) as blocks:
            for block in blocks:
                buffer += block
                while (newline := buffer.find(b"\n")) >= 0:
                    yield bytes(buffer[:newline])
                    del buffer[:newline + 1]
        if buffer:
            yield bytes(buffer)
        return
    stream, error = _open_regular(path)
    if stream is None:
        raise OSError(error)
    with stream:
        yield from stream


def _read_claude(path: str, session_id: str, deadline: float) -> dict:
    sid_bytes = session_id.encode("utf-8", "ignore")
    seen_session = False
    by_request: dict[str, list[int]] = {}
    for index, line in enumerate(_iter_lines(path, archive=False)):
        if index & 1023 == 0 and time.monotonic() > deadline:
            return _unavailable("timeout")
        if b'"assistant"' not in line:
            if not seen_session and sid_bytes in line:
                row = _decode_line(line)
                if row and row.get("sessionId") == session_id:
                    seen_session = True
            continue
        row = _decode_line(line)
        if not row or row.get("sessionId") != session_id:
            continue
        seen_session = True
        if row.get("type") != "assistant" or row.get("isSidechain") is True:
            continue
        request_id = row.get("requestId")
        message = row.get("message")
        usage = message.get("usage") if isinstance(message, dict) else None
        if not isinstance(request_id, str) or not request_id or not isinstance(usage, dict):
            continue
        inp = _nonneg_int(usage.get("input_tokens")) or 0
        cread = _nonneg_int(usage.get("cache_read_input_tokens")) or 0
        ccreate = _nonneg_int(usage.get("cache_creation_input_tokens")) or 0
        prev = by_request.get(request_id)
        if prev is None:
            by_request[request_id] = [inp, cread, ccreate]
        else:
            prev[0] = max(prev[0], inp)
            prev[1] = max(prev[1], cread)
            prev[2] = max(prev[2], ccreate)
    if not seen_session:
        return _unavailable("session_mismatch")
    uncached = sum(v[0] for v in by_request.values())
    cread_total = sum(v[1] for v in by_request.values())
    ccreate_total = sum(v[2] for v in by_request.values())
    # Anthropic input_tokens excludes cache tokens; unify to total input.
    return _available(
        "claude_transcript",
        len(by_request),
        uncached + cread_total + ccreate_total,
        cread_total,
        ccreate_total,
    )


def _read_codex(path: str, session_id: str, deadline: float) -> dict:
    archive = path.endswith((".zst", ".zstd"))
    header_checked = False
    previous: dict[str, int] = {}
    requests = 0
    input_tokens = 0
    cache_read: int | None = 0
    for index, line in enumerate(_iter_lines(path, archive=archive)):
        if index & 1023 == 0 and time.monotonic() > deadline:
            return _unavailable("timeout")
        if not header_checked:
            if not line.strip():
                continue
            header = _decode_line(line)
            payload = header.get("payload") if isinstance(header, dict) else None
            if (not header or header.get("type") != "session_meta"
                    or not isinstance(payload, dict) or payload.get("id") != session_id):
                return _unavailable("session_mismatch")
            header_checked = True
            continue
        if b'"token_count"' not in line:
            continue
        row = _decode_line(line)
        if not row or row.get("type") != "event_msg":
            continue
        payload = row.get("payload")
        if not isinstance(payload, dict) or payload.get("type") != "token_count":
            continue
        info = payload.get("info")
        total = info.get("total_token_usage") if isinstance(info, dict) else None
        if not isinstance(total, dict):
            continue
        counts = {key: val for key in _CODEX_COUNTERS
                  if (val := _nonneg_int(total.get(key))) is not None}
        if not counts:
            continue
        comparable = previous.keys() & counts.keys()
        if comparable and not any(counts[key] > previous[key] for key in comparable):
            continue
        requests += 1
        for key, val in counts.items():
            previous[key] = max(previous.get(key, 0), val)
        # Codex total_token_usage.input_tokens already includes cached_input_tokens.
        input_tokens = previous.get("input_tokens", input_tokens)
        cached = _nonneg_int(total.get("cached_input_tokens"))
        if cached is not None:
            cache_read = max(cache_read or 0, cached)
    if not header_checked:
        return _unavailable("session_mismatch")
    return _available("codex_rollout", requests, input_tokens, cache_read, None)


def _read_dsh(path: str, deadline: float) -> dict:
    archive = path.endswith((".zst", ".zstd"))
    seen_seqs: set[int] = set()
    requests = 0
    uncached = 0
    cache_read = 0
    cache_creation = 0
    for index, line in enumerate(_iter_lines(path, archive=archive)):
        if index & 1023 == 0 and time.monotonic() > deadline:
            return _unavailable("timeout")
        if b'"assistant/message"' not in line:
            continue
        row = _decode_line(line)
        if not row or row.get("type") != "assistant/message":
            continue
        data = row.get("data")
        usage = data.get("usage") if isinstance(data, dict) else None
        if not isinstance(usage, dict):
            continue
        seq = row.get("seq")
        if type(seq) is int:
            if seq in seen_seqs:
                continue
            seen_seqs.add(seq)
        requests += 1
        uncached += _nonneg_int(usage.get("inputTokens")) or 0
        cache_read += _nonneg_int(usage.get("cacheReadTokens")) or 0
        cache_creation += _nonneg_int(usage.get("cacheWriteTokens")) or 0
    # Installed dsh sums input + cacheRead + cacheWrite in formatCacheHitRate.
    return _available("dsh_session", requests, uncached + cache_read + cache_creation,
                      cache_read, cache_creation)


def _hermes_is_compression_child(child_source, child_config, parent_id: str, parent_end_reason) -> bool:
    if parent_end_reason != "compression" or (child_source or "") == "tool":
        return False
    if isinstance(child_config, str) and child_config:
        try:
            config = json.loads(child_config)
        except (ValueError, RecursionError):
            config = None
        if isinstance(config, dict) and any(config.get(k) == parent_id for k in _HERMES_NON_COMPRESSION_MARKERS):
            return False
    return True


def _read_hermes(path: str, session_id: str) -> dict:
    """Sum usage across a Hermes session and its compression ancestors (read-only)."""
    stream, error = _open_regular(path)
    if stream is None:
        return _unavailable(error)
    stream.close()
    try:
        connection = sqlite3.connect(Path(path).as_uri() + "?mode=ro", uri=True, timeout=0.1)
        try:
            connection.execute("PRAGMA query_only=ON")
            connection.set_progress_handler(lambda: 1, 10000)
            query = (
                "SELECT source, model_config, parent_session_id, end_reason, "
                "api_call_count, input_tokens, cache_read_tokens, cache_write_tokens "
                "FROM sessions WHERE id=?"
            )
            current = session_id
            visited: set[str] = set()
            requests = uncached = cache_read = cache_write = 0
            while current and current not in visited and len(visited) < _HERMES_MAX_CHAIN:
                row = connection.execute(query, (current,)).fetchone()
                if row is None:
                    return _unavailable("session_mismatch") if not visited else _available(
                        "hermes_state", requests, uncached + cache_read + cache_write,
                        cache_read, cache_write)
                visited.add(current)
                source, model_config, parent_id, end_reason, calls, inp, cread, cwrite = row
                requests += _nonneg_int(calls) or 0
                uncached += _nonneg_int(inp) or 0
                cache_read += _nonneg_int(cread) or 0
                cache_write += _nonneg_int(cwrite) or 0
                if not isinstance(parent_id, str) or not parent_id:
                    break
                parent = connection.execute(
                    "SELECT end_reason FROM sessions WHERE id=?", (parent_id,)
                ).fetchone()
                if parent is None or not _hermes_is_compression_child(
                        source, model_config, parent_id, parent[0]):
                    break
                current = parent_id
        finally:
            connection.close()
    except (sqlite3.Error, OSError, ValueError):
        return _unavailable("unreadable")
    # Hermes turn_usage.py records input_tokens excluding cache tokens.
    return _available("hermes_state", requests, uncached + cache_read + cache_write,
                      cache_read, cache_write)


def _compute(program: str, path: str, session_id: str) -> dict:
    deadline = time.monotonic() + READ_TIMEOUT_SECONDS
    try:
        if program in _CLAUDE_PROGRAMS:
            return _read_claude(path, session_id, deadline)
        if program in _CODEX_PROGRAMS:
            return _read_codex(path, session_id, deadline)
        if program == "dsh":
            return _read_dsh(path, deadline)
        if program == "hermes":
            return _read_hermes(path, session_id)
    except codex_rollout.ArchiveError:
        return _unavailable("unreadable")
    except OSError as exc:
        return _unavailable("too_large" if str(exc) == "too_large" else "unreadable")
    return _unavailable("unsupported_harness")


def _clear_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def read(binding: dict) -> dict:
    """Return usage totals for one verified history-binding record.

    Only successful (``available=True``) non-Hermes results are cached so a
    transient timeout or unreadable file is retried, and live Hermes WAL
    updates are never masked by an unchanged ``state.db`` stat signature.
    """
    if not isinstance(binding, dict):
        return _unavailable("not_bound")
    program = binding.get("program")
    if (program not in _CLAUDE_PROGRAMS and program not in _CODEX_PROGRAMS
            and program not in ("dsh", "hermes")):
        return _unavailable("unsupported_harness")
    if binding.get("history_binding") != "bound":
        return _unavailable("not_bound")
    path = binding.get("transcript_path")
    session_id = binding.get("history_session_id")
    if not isinstance(path, str) or not os.path.isabs(path) or not isinstance(session_id, str) or not session_id:
        return _unavailable("not_bound")
    try:
        info = os.lstat(path)
    except OSError:
        return _unavailable("unreadable")
    if not stat.S_ISREG(info.st_mode):
        return _unavailable("unreadable")
    if info.st_size > MAX_FILE_BYTES:
        return _unavailable("too_large")
    key = (program, path, session_id, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if cached is not None:
            _CACHE.move_to_end(key)
            return dict(cached)
    result = _compute(program, path, session_id)
    # Hermes writes live updates to state.db-wal without changing state.db stat.
    if result.get("available") is True and program != "hermes":
        with _CACHE_LOCK:
            _CACHE[key] = result
            _CACHE.move_to_end(key)
            while len(_CACHE) > _CACHE_MAX:
                _CACHE.popitem(last=False)
    return dict(result)
