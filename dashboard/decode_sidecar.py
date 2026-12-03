"""Read and publish bounded, launch-bound output throughput evidence."""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import time
from uuid import uuid4


FILENAME = "decode.json"
_DECODE_LOCK = ".decode.lock"
MAX_BYTES = 4096
FRESH_SECONDS = 300
SOURCES = frozenset({"engine", "request", "stream"})
REQUEST_SOURCES = frozenset({"request"})
RATE_FIELDS = ("tps", "avg_tps", "at", "source", "active", "estimated")
FIELDS = frozenset((*RATE_FIELDS, "session_id", "launch_id"))
REQUEST_FIELDS = frozenset({"request", "tokens", "seconds"})
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}\Z")
LAUNCH_ID = re.compile(r"[a-f0-9]{32}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")


def valid_ids(session_id, launch_id):
    return (isinstance(session_id, str) and IDENTIFIER.fullmatch(session_id) is not None
            and isinstance(launch_id, str) and LAUNCH_ID.fullmatch(launch_id) is not None)


def _path(path, *, absolute):
    path = Path(path)
    if path.is_absolute() != absolute or ".." in path.parts:
        raise ValueError("invalid decode path")
    return path


@contextmanager
def open_directory(path, *, create=False):
    """Walk from the filesystem root without following any symlink."""
    path = _path(path, absolute=True)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    descriptor = os.open(path.anchor, flags)
    try:
        for index, part in enumerate(path.parts[1:], 2):
            if create and index == len(path.parts):
                try:
                    os.mkdir(part, mode=0o700, dir_fd=descriptor)
                except FileExistsError:
                    pass
            opened = os.open(part, flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = opened
        yield descriptor
    finally:
        os.close(descriptor)


@contextmanager
def open_owned_regular(directory, name, *, private=False, flags=os.O_RDONLY):
    """Open a single file under a pinned directory, with no FIFO wait."""
    fd = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=directory)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or (private and stat.S_IMODE(info.st_mode) != 0o600)):
            raise ValueError("unsafe decode file")
        yield fd
    finally:
        os.close(fd)


def read_private_json(directory, name):
    with open_owned_regular(directory, name, private=True) as fd:
        raw = os.read(fd, MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("oversized decode file")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("invalid decode file")
    return value


def write_private_json(directory, name, value):
    payload = json.dumps(value, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(payload) > MAX_BYTES:
        raise ValueError("oversized decode file")
    temporary = f".{name}-{uuid4().hex}"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(temporary, flags, 0o600, dir_fd=directory)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb", closefd=False) as stream:
            stream.write(payload)
        os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
    finally:
        os.close(fd)
        try:
            os.unlink(temporary, dir_fd=directory)
        except FileNotFoundError:
            pass


def _require_owned_directory(directory):
    info = os.fstat(directory)
    if info.st_uid != os.getuid() or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise ValueError("unsafe decode directory")


@contextmanager
def _lock(directory, name, *, wait):
    import fcntl

    _require_owned_directory(directory)
    with open_owned_regular(directory, name, private=True, flags=os.O_RDWR | os.O_CREAT) as fd:
        fcntl.flock(fd, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def try_lock(directory, name):
    return _lock(directory, name, wait=False)


def write_launch_receipt(path, value):
    """Serialize a reused directory's receipt change with sample publication."""
    with open_directory(path.parent) as directory, _lock(directory, _DECODE_LOCK, wait=True):
        write_private_json(directory, path.name, value)


def _number(value, low, high):
    return type(value) in (int, float) and low <= value <= high


def _valid_payload(value, allowed_sources):
    return (
        frozenset(value) in (FIELDS, FIELDS | REQUEST_FIELDS)
        and valid_ids(value["session_id"], value["launch_id"])
        and isinstance(value["source"], str)
        and value["source"] in SOURCES and value["source"] in allowed_sources
        and _number(value["tps"], 0.1, 5000)
        and (value["avg_tps"] is None or _number(value["avg_tps"], 0.1, 5000))
        and _number(value["at"], 0, 253402300799)
        and type(value["active"]) is bool and type(value["estimated"]) is bool
        and (value["source"] != "request" or value["active"] is False)
        and ("request" not in value or (
            isinstance(value["request"], str)
            and re.fullmatch(r"[a-f0-9]{64}", value["request"]) is not None
            and type(value["tokens"]) is int and 0 < value["tokens"] <= 2**53
            and _number(value["seconds"], 0, 2**53) and value["seconds"] > 0))
    )


def read_decode_sidecar(root, rel_dir=".", *, session_id, launch_id, allowed_sources, now=None):
    """Return the six fields expected by the agent card, or None if unavailable."""
    if not isinstance(allowed_sources, (set, frozenset, tuple, list)):
        return None
    try:
        with open_directory(_path(root, absolute=True) / _path(rel_dir, absolute=False)) as directory:
            _require_owned_directory(directory)
            value = read_private_json(directory, FILENAME)
        now = time.time() if now is None else now
        if (_valid_payload(value, allowed_sources) and value["session_id"] == session_id
                and value["launch_id"] == launch_id and now - FRESH_SECONDS <= value["at"] <= now):
            return {key: value[key] for key in RATE_FIELDS}
    except (OSError, ValueError, TypeError, AttributeError, RecursionError):
        pass
    return None


def publish_request(path, *, session_id, launch_id, request_id, tokens, seconds, at,
                    estimated, fence=None):
    """Publish a request. Writers of a reusable receipt must share the decode lock."""
    if (not valid_ids(session_id, launch_id) or not isinstance(request_id, str)
            or not 0 < len(request_id) <= 512 or type(tokens) is not int or not 0 < tokens <= 2**53
            or not _number(seconds, 0.000001, 2**53) or type(estimated) is not bool
            or not _number(at, 0, 253402300799) or not _number(tokens / seconds, 0.1, 5000)):
        return False
    now = time.time()
    if not now - FRESH_SECONDS <= at <= now:
        return False
    try:
        key = hashlib.sha256(request_id.encode()).hexdigest()
        with open_directory(path, create=fence is None) as directory, try_lock(directory, _DECODE_LOCK):
            if fence is not None and not fence(directory):
                return False
            try:
                previous = read_private_json(directory, FILENAME)
            except FileNotFoundError:
                previous = {}
            total_tokens, total_seconds = tokens, seconds
            if previous:
                if not _valid_payload(previous, REQUEST_SOURCES):
                    return False
                if previous["launch_id"] == launch_id and previous["session_id"] == session_id:
                    if at <= previous["at"] or key == previous.get("request"):
                        return False
                    total_tokens += previous.get("tokens", 0)
                    total_seconds += previous.get("seconds", 0)
                elif fence is None:
                    return False
            average = total_tokens / total_seconds
            value = dict(session_id=session_id, launch_id=launch_id, tps=round(tokens / seconds, 1),
                         avg_tps=round(average, 1), at=at, source="request", active=False,
                         estimated=estimated, request=key, tokens=total_tokens, seconds=total_seconds)
            if not _valid_payload(value, REQUEST_SOURCES):
                return False
            write_private_json(directory, FILENAME, value)
    except (OSError, ValueError, ImportError, AttributeError, RecursionError):
        return False
    return True
