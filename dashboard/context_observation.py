"""Session-bound native context observations (never account quota or billed totals)."""
from __future__ import annotations

from datetime import datetime
import functools
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time

_SESSION_ID = re.compile(r"[A-Za-z0-9-]{8,128}\Z")
_TAIL_BYTES = 1024 * 1024
_SNAPSHOT_BYTES = 8192
_CODEX_HEADER_BYTES = 256 * 1024
_CODEX_BASELINE = 12000


def _session_id(value):
    return isinstance(value, str) and _SESSION_ID.fullmatch(value) is not None


def _window_size(value):
    return value if type(value) is int and 0 < value <= 10**12 else None


def _fields(used, size, observed_at=None):
    result = {"ctx_used": used}
    if size is not None:
        result.update(ctx_window=str(size), ctx_window_tokens=size)
    if observed_at is not None:
        result["_context_observed_at"] = observed_at
    return result


def _snapshot_path(runtime, sid):
    return Path(runtime) / "claude-context" / (sid + ".json")


def _private_directory(path):
    info = path.lstat()
    return stat.S_ISDIR(info.st_mode) and (
        os.name == "nt" or (info.st_uid == os.getuid() and not info.st_mode & 0o077))


def _transcript_location(path):
    # A configured HOME or sessions directory can itself be a symlink.
    # Require the transcript at the selected location to be a regular file.
    return os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))


def _transcript_version(path):
    info = os.stat(path, follow_symlinks=False)
    return _identity(info) if stat.S_ISREG(info.st_mode) else None


def _path_digest(path):
    return hashlib.sha256(os.fsencode(os.path.abspath(path))).hexdigest()


def claude_used_percentage(window):
    """Use Claude's own percentage for both the dashboard and the status line."""
    value = window.get("used_percentage") if isinstance(window, dict) else None
    return int(value + .5) if type(value) in (int, float) and 0 <= value <= 100 else None


def observe_claude(runtime, payload):
    """Write only context metadata; never copy conversation text or credentials."""
    sid, transcript = payload.get("session_id"), payload.get("transcript_path")
    if not _session_id(sid) or not isinstance(transcript, str) or not os.path.isabs(transcript):
        return
    window = payload.get("context_window")
    window = window if isinstance(window, dict) else {}
    path = _snapshot_path(runtime, sid)
    temporary = None
    try:
        transcript = _transcript_location(transcript)
        transcript_version = _transcript_version(transcript)
        if transcript_version is None:
            return
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not _private_directory(path.parent):
            return
        record = {
            "session_id": sid,
            "transcript_digest": _path_digest(transcript),
            "transcript_version": list(transcript_version),
            "observed_at": time.time(),
            "ctx_used": claude_used_percentage(window),
            "ctx_window_tokens": _window_size(window.get("context_window_size")),
        }
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=".", suffix=".tmp", delete=False) as out:
            temporary = Path(out.name)
            json.dump(record, out, separators=(",", ":"))
        os.replace(temporary, path)
        temporary = None
    except (OSError, ValueError):
        # Context telemetry must never break the user's existing status line.
        pass
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def _open_regular(path):
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_NONBLOCK", 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("not a regular file")
        return os.fdopen(fd, "rb", buffering=8192)
    except BaseException:
        os.close(fd)
        raise


def claude_context(runtime, sid, transcript, created, *, now=None, include_observed_at=False):
    """A sample is usable only for the same verified conversation and launch."""
    if not _session_id(sid) or not isinstance(transcript, str) or not os.path.isabs(transcript):
        return {}
    if type(created) not in (int, float) or not 0 < created < 10**12:
        return {}
    path = _snapshot_path(runtime, sid)
    try:
        if not _private_directory(path.parent) or path.is_symlink():
            return {}
        with _open_regular(path) as stream:
            metadata = os.fstat(stream.fileno())
            if metadata.st_size > _SNAPSHOT_BYTES:
                return {}
            if os.name != "nt" and (metadata.st_uid != os.getuid() or metadata.st_mode & 0o077):
                return {}
            record = json.loads(stream.read(_SNAPSHOT_BYTES + 1))
        if not isinstance(record, dict) or record.get("session_id") != sid:
            return {}
        transcript = _transcript_location(transcript)
        if record.get("transcript_digest") != _path_digest(transcript):
            return {}
        transcript_version = _transcript_version(transcript)
        if transcript_version is None or record.get("transcript_version") != list(transcript_version):
            return {}
        observed = record.get("observed_at")
        if type(observed) not in (int, float) or not created <= observed <= (time.time() if now is None else now) + 1:
            return {}
        used = record.get("ctx_used")
        if type(used) is not int or not 0 <= used <= 100:
            return {}
        return _fields(used, _window_size(record.get("ctx_window_tokens")),
                       observed if include_observed_at else None)
    except (OSError, ValueError, RecursionError):
        return {}


def _identity(metadata):
    return (metadata.st_dev, metadata.st_ino, metadata.st_size,
            metadata.st_mtime_ns, metadata.st_ctime_ns)


def _codex_sample(info):
    """Match the native Codex user-controllable context gauge.

    The provider's last_token_usage is the latest active context; the
    accumulated total_token_usage is deliberately not consulted. Codex
    normalizes the context gauge by its 12k fixed-prompt/compaction baseline.
    See codex-rs/tui/src/token_usage.rs (TokenUsage).
    """
    if not isinstance(info, dict):
        return None
    size = _window_size(info.get("model_context_window"))
    last = info.get("last_token_usage")
    tokens = last.get("total_tokens") if isinstance(last, dict) else None
    if size is None or size <= _CODEX_BASELINE or type(tokens) is not int or not 0 <= tokens <= 10**12:
        return None
    effective = size - _CODEX_BASELINE
    remaining = max(0, effective - max(0, tokens - _CODEX_BASELINE))
    # Rust's round() rounds .5 away from zero; avoid Python's ties-to-even.
    used = 100 - (remaining * 200 + effective) // (effective * 2)
    return used, size


def _recent_lines(stream, size):
    """Try the last 32 KiB first, retaining a split line for the bounded fallback."""
    start = max(0, size - _TAIL_BYTES)
    split = max(start, size - 32768)
    stream.seek(split)
    tail = stream.read(size - split)
    if not tail.endswith(b"\n"):
        return
    if not split:
        yield from reversed(tail.splitlines())
        return
    prefix, _, complete = tail.partition(b"\n")
    yield from reversed(complete.splitlines())
    stream.seek(max(0, start - 1))
    partial = start and stream.read(1) != b"\n"
    lines = (stream.read(split - start) + prefix).splitlines()
    yield from reversed(lines[1:] if partial else lines)


@functools.lru_cache(maxsize=256)
def _codex_tail(path, sid, identity):
    try:
        with _open_regular(path) as stream:
            if _identity(os.fstat(stream.fileno())) != identity:
                return None
            header = stream.readline(_CODEX_HEADER_BYTES + 1)
            if len(header) > _CODEX_HEADER_BYTES or not header.endswith(b"\n"):
                return None
            first = json.loads(header)
            if (not isinstance(first, dict) or first.get("type") != "session_meta"
                    or not isinstance(first.get("payload"), dict) or first["payload"].get("id") != sid):
                return None
            for line in _recent_lines(stream, identity[2]):
                if not line:
                    continue
                entry = json.loads(line)
                if not isinstance(entry, dict):
                    return None
                kind, payload = entry.get("type"), entry.get("payload")
                # Compaction and rollback invalidate previous context counts.
                if kind == "compacted" or (kind in ("event_msg", "response_item")
                                          and isinstance(payload, dict)
                                          and payload.get("type") in ("context_compacted", "context_compaction",
                                                                      "compaction", "thread_rolled_back")):
                    return None
                if kind != "event_msg" or not isinstance(payload, dict) or payload.get("type") != "token_count":
                    continue
                if payload.get("info") is None:  # quota-only event
                    continue
                sample = _codex_sample(payload["info"])
                stamp = entry.get("timestamp")
                if sample is None or not isinstance(stamp, str):
                    return None
                observed = datetime.fromisoformat(stamp)
                if observed.tzinfo is None:
                    return None
                if _identity(os.fstat(stream.fileno())) != identity:
                    return None
                return observed.timestamp(), sample
    except (OSError, ValueError, OverflowError, RecursionError):
        return None
    return None


def codex_context(sid, transcript, created, *, include_observed_at=False):
    """Read a bounded, verified rollout tail and ignore pre-launch samples."""
    if (not _session_id(sid) or not isinstance(transcript, str) or not os.path.isabs(transcript)
            or type(created) not in (int, float) or not 0 < created < 10**12):
        return {}
    try:
        path = _transcript_location(transcript)
        identity = _transcript_version(path)
        if identity is None:
            return {}
        sample = _codex_tail(path, sid, identity)
        if sample is None or _transcript_location(transcript) != path or _transcript_version(path) != identity:
            return {}
    except (OSError, ValueError):
        return {}
    observed, counts = sample
    if not created <= observed <= time.time() + 1:
        return {}
    return _fields(*counts, observed_at=observed if include_observed_at else None)
