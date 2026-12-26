"""Bounded decode throughput from the current session's local evidence."""

from __future__ import annotations

from datetime import datetime
import json
import os
import stat
import time

try:
    from .decode_sidecar import FRESH_SECONDS, REQUEST_SOURCES, read_decode_sidecar
except ImportError:  # Installed dashboard script.
    from decode_sidecar import FRESH_SECONDS, REQUEST_SOURCES, read_decode_sidecar

TAIL_BYTES = 64 * 1024
MIN_TPS, MAX_TPS = 0.1, 5000.0


def _tps(value):
    if type(value) in (int, float) and MIN_TPS <= value <= MAX_TPS:
        return round(float(value), 1)
    return None


def is_fresh(at, now):
    return type(at) in (int, float) and now - FRESH_SECONDS <= at <= now


def _result(tps, avg, *, source, at, active, estimated=False):
    tps = _tps(tps)
    if tps is None or not is_fresh(at, time.time()):
        return None
    return {"tps": tps, "avg_tps": _tps(avg), "source": source, "at": float(at),
            "active": active, "estimated": estimated}


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _record(raw):
    try:
        return _mapping(json.loads(raw))
    except (ValueError, RecursionError):
        return {}


def _history(path, *, codex=False):
    """Read at most one metadata line and a bounded tail from the same file."""
    try:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb", buffering=8192) as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return {}, [], False
            header = _record(handle.readline(TAIL_BYTES)) if codex else {}
            handle.seek(0, 2)
            size = handle.tell()
            truncated = size > TAIL_BYTES
            start = max(0, size - TAIL_BYTES)
            handle.seek(max(0, start - 1))
            partial_line = truncated and handle.read(1) != b"\n"
            data = handle.read(TAIL_BYTES)
    except (OSError, ValueError):
        return {}, [], False
    lines = data.split(b"\n")
    if partial_line:
        lines = lines[1:]
    return header, map(_record, lines), truncated


def _stamp(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.timestamp() if parsed.tzinfo is not None else None
    except (ValueError, OverflowError, OSError):
        return None


def _tokens(output):
    return type(output) is int and 0 < output <= MAX_TPS * 600


def dsh(data: dict, session_id: str) -> dict | None:
    """The current dsh session's rolling rate and measured average."""
    source = data.get("source")
    active, estimated = data.get("active"), data.get("estimated")
    if (not session_id or data.get("session_id") != session_id or source not in ("stream", "engine")
            or type(active) is not bool or type(estimated) is not bool):
        return None
    return _result(data.get("tps"), data.get("avg_tps"), source=source,
                   at=data.get("at"), active=active, estimated=estimated)


def request_sidecar(directory, session_id, launch_id):
    """Read a completed request for a verified conversation and launch."""
    return read_decode_sidecar(directory, session_id=session_id, launch_id=launch_id,
                               allowed_sources=REQUEST_SOURCES)


def _request_result(samples):
    if not samples:
        return None
    last = max(samples, key=lambda sample: sample[0])
    tokens = sum(sample[1] for sample in samples)
    seconds = sum(sample[2] for sample in samples)
    return _result(last[1] / last[2], tokens / seconds, source="request", at=last[0],
                   active=False)


def claude(path: str, session_id: str) -> dict | None:
    """Use the span between blocks, or prompt-to-block timing for a single block."""
    if not path or not session_id:
        return None
    last_sent = None
    groups = {}
    now = time.time()
    _, records, _ = _history(path)
    for record in records:
        if record.get("sessionId") != session_id or record.get("isSidechain") is True:
            continue
        stamp = _stamp(record.get("timestamp"))
        if stamp is None or stamp > now:
            continue
        if record.get("type") == "user":
            last_sent = stamp
            continue
        if record.get("type") != "assistant":
            continue
        request = record.get("requestId")
        usage = _mapping(_mapping(record.get("message")).get("usage"))
        output = usage.get("output_tokens")
        if not isinstance(request, str) or not request or not _tokens(output):
            continue
        previous = groups.get(request)
        if previous is None:
            groups[request] = (stamp, output, last_sent, stamp, 1)
            continue
        latest, tokens, sent, first, blocks = previous
        if stamp >= latest:
            # A user/tool result since the previous block begins a new
            # generation run; otherwise this request streamed another block.
            if last_sent is not None and sent is not None and last_sent > sent:
                first, blocks = stamp, 1
            else:
                blocks += 1
            latest, sent = stamp, last_sent
        groups[request] = (latest, max(tokens, output), sent, first, blocks)
    samples = []
    for latest, tokens, sent, first, blocks in groups.values():
        if sent is None or first < sent:
            continue
        # Repeated blocks exclude the prompt wait, even when their span is too
        # short to sample. One block still uses the preceding prompt/tool result.
        begin = first if blocks >= 2 else sent
        seconds = latest - begin
        if 0.5 <= seconds <= 600 and _tps(tokens / seconds) is not None:
            samples.append((latest, tokens, seconds))
    return _request_result(samples)


def codex(path: str, session_id: str) -> dict | None:
    """Effective rate over successive token_count records in a bound rollout."""
    if not path or not session_id:
        return None
    header, records, truncated = _history(path, codex=True)
    if header.get("type") != "session_meta" or _mapping(header.get("payload")).get("id") != session_id:
        return None
    previous = None if truncated else _stamp(header.get("timestamp"))
    previous_usage = {}
    samples = []
    now = time.time()
    for record in records:
        if record.get("type") != "event_msg":
            continue
        payload = _mapping(record.get("payload"))
        if payload.get("type") != "token_count" or payload.get("info") is None:
            continue
        stamp = _stamp(record.get("timestamp"))
        if stamp is None or stamp > now or (previous is not None and stamp < previous):
            continue
        info = _mapping(payload.get("info"))
        total = _mapping(info.get("total_token_usage"))
        cumulative = {
            key: total[key]
            for key in ("output_tokens", "reasoning_output_tokens", "total_tokens")
            if type(total.get(key)) is int and total[key] >= 0
        }
        comparable = previous_usage.keys() & cumulative.keys()
        # Quota updates can repeat the last request's usage. Older records
        # without cumulative counters still use the timestamp and last usage.
        if comparable and not any(cumulative[key] > previous_usage[key] for key in comparable):
            continue
        for key, count in cumulative.items():
            previous_usage[key] = max(count, previous_usage.get(key, 0))
        usage = _mapping(info.get("last_token_usage"))
        output = usage.get("output_tokens")
        if previous is not None and _tokens(output):
            seconds = stamp - previous
            if 0.2 <= seconds <= 600 and _tps(output / seconds) is not None:
                samples.append((stamp, output, seconds))
        previous = stamp
    return _request_result(samples)
