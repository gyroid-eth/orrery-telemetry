"""On-demand request and input-token totals for one bound conversation.

Reads only numeric usage fields from a verified transcript file. Conversation
content, prompts, replies, error text, and account details never leave this
module. Unavailable or unreadable records return explicit ``None`` values with
a bounded reason code rather than zero.
"""
from __future__ import annotations

from contextlib import closing
from functools import lru_cache
import json
import os
import stat
import time

try:
    from dashboard import codex_rollout
except ModuleNotFoundError:  # Installed dashboard script.
    import codex_rollout

MAX_FILE_BYTES = 512 * 1024 * 1024
READ_TIMEOUT_SECONDS = 5.0
_DECODE = json.JSONDecoder().decode
_CLAUDE_PROGRAMS = frozenset({"claude", "claude-code"})
_CODEX_PROGRAMS = frozenset({"codex", "codex-cli"})
_CODEX_COUNTERS = ("input_tokens", "output_tokens", "total_tokens", "reasoning_output_tokens")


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
    return _available(
        "claude_transcript",
        len(by_request),
        sum(v[0] for v in by_request.values()),
        sum(v[1] for v in by_request.values()),
        sum(v[2] for v in by_request.values()),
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
    input_tokens = 0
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
        input_tokens += _nonneg_int(usage.get("inputTokens")) or 0
        cache_read += _nonneg_int(usage.get("cacheReadTokens")) or 0
        cache_creation += _nonneg_int(usage.get("cacheWriteTokens")) or 0
    return _available("dsh_session", requests, input_tokens, cache_read, cache_creation)


@lru_cache(maxsize=64)
def _cached(program: str, path: str, session_id: str, identity: tuple) -> dict:
    deadline = time.monotonic() + READ_TIMEOUT_SECONDS
    try:
        if program in _CLAUDE_PROGRAMS:
            return _read_claude(path, session_id, deadline)
        if program in _CODEX_PROGRAMS:
            return _read_codex(path, session_id, deadline)
        if program == "dsh":
            return _read_dsh(path, deadline)
    except codex_rollout.ArchiveError:
        return _unavailable("unreadable")
    except OSError as exc:
        return _unavailable("too_large" if str(exc) == "too_large" else "unreadable")
    return _unavailable("unsupported_harness")


def read(binding: dict) -> dict:
    """Return usage totals for one verified history-binding record."""
    if not isinstance(binding, dict):
        return _unavailable("not_bound")
    program = binding.get("program")
    if program not in _CLAUDE_PROGRAMS and program not in _CODEX_PROGRAMS and program != "dsh":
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
    identity = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
    return dict(_cached(program, path, session_id, identity))
