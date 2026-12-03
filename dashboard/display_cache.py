"""Short-lived cache primitives for dashboard display data."""
from __future__ import annotations

import os
import threading
import time
from collections import OrderedDict


def file_version(path, *, follow_symlinks=False):
    """Include identity and metadata changes, even with a preserved mtime."""
    try:
        info = os.stat(path, follow_symlinks=follow_symlinks)
    except (OSError, ValueError):
        return None
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
            info.st_mode, info.st_uid, info.st_gid)


def directory_identity(path):
    """A directory replacement matters, a change to an unrelated entry does not."""
    version = file_version(path)
    return (version[:2], version[5:]) if version is not None else None


class _VersionedDisplayCache:
    """Bounded display values. Recheck the inputs after computing a miss."""

    def __init__(self, max_entries):
        self._max_entries = max_entries
        self._entries = OrderedDict()
        self._lock = threading.Lock()
        self._generation = 0

    def get(self, key, version, compute):
        before = version()
        with self._lock:
            generation = self._generation
            entry = self._entries.get(key)
            if entry is not None and entry[0] == before:
                self._entries.move_to_end(key)
                return entry[1]
        value = compute()
        if value is not None and before == version():
            with self._lock:
                if self._generation == generation:
                    self._entries[key] = (before, value)
                    self._entries.move_to_end(key)
                    if len(self._entries) > self._max_entries:
                        self._entries.popitem(last=False)
        return value

    def invalidate(self):
        with self._lock:
            self._generation += 1
            self._entries.clear()


class _TimedReuse:
    """Short-lived answers shared across requests, dropped by `invalidate()`.

    An entry is stored only if no invalidation happened since its computation
    started, so a computation that overlapped a state change never outlives it.
    """

    def __init__(self, seconds: float, clock=time.monotonic) -> None:
        self._seconds, self._clock = seconds, clock
        self._lock = threading.Lock()
        self._generation = 0
        self._entries: dict = {}

    def get(self, key):
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            started, value = entry
            if not 0 <= self._clock() - started < self._seconds:
                del self._entries[key]
                return None
            return value

    def begin(self) -> tuple[float, int]:
        with self._lock:
            return self._clock(), self._generation

    def put(self, key, value, mark: tuple[float, int]) -> None:
        with self._lock:
            if mark[1] == self._generation:
                self._entries[key] = (mark[0], value)

    def invalidate(self) -> None:
        with self._lock:
            self._generation += 1
            self._entries.clear()
