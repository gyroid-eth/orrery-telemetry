"""Short-lived cache primitives for dashboard display data."""
from __future__ import annotations

import logging
import os
import threading
import time
from collections import OrderedDict
from concurrent.futures import Future, wait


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


class _DisplayBusy(Exception):
    """A cold display request waited too long for a shared answer."""


class _DisplayReuse:
    """Keep the last successful display result while one refresh runs per query."""

    WAIT_LIMIT = 30.0
    STALE_LIMIT = 30.0
    MAX_ENTRIES = 64

    def __init__(self, seconds: float, clock=time.monotonic) -> None:
        self._seconds, self._clock = seconds, clock
        self._lock = threading.Lock()
        self._generation = 0
        self._entries = OrderedDict()
        self._pending = {}

    def invalidate(self):
        with self._lock:
            self._generation += 1
            self._entries.clear()

    def discard(self, key, answer):
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None and entry[1] is answer:
                del self._entries[key]

    def get(self, key, compute, *, deadline: float | None = None):
        if deadline is None:
            deadline = time.monotonic() + self.WAIT_LIMIT
        while True:
            with self._lock:
                now = self._clock()
                entry = self._entries.get(key)
                if entry is not None:
                    self._entries.move_to_end(key)
                    finished, answer = entry
                    if now - finished < self._seconds:
                        return answer
                    if now - finished >= self.STALE_LIMIT:
                        entry = None
                pending = self._pending.get(key)
                leader = pending is None
                if leader:
                    pending = self._pending[key] = (self._generation, Future())
                generation, future = pending

            if entry is not None:
                if leader:
                    worker = threading.Thread(target=self._refresh, name="dashboard-display",
                                              args=(key, compute, generation, future),
                                              kwargs={"background": True}, daemon=True)
                    try:
                        worker.start()
                    except RuntimeError as error:
                        with self._lock:
                            del self._pending[key]
                            future.set_exception(error)
                        logging.exception("Unable to start dashboard %s refresh", key[0])
                return answer

            if leader:
                self._refresh(key, compute, generation, future)
            if not wait((future,), timeout=max(0, deadline - time.monotonic())).done:
                raise _DisplayBusy()
            with self._lock:
                if generation != self._generation:
                    # A POST invalidated this result while it was being built.
                    if time.monotonic() >= deadline:
                        raise _DisplayBusy()
                    continue
            return future.result()

    def _refresh(self, key, compute, generation, future, *, background=False):
        try:
            result = compute()
        except BaseException as error:
            with self._lock:
                del self._pending[key]
                future.set_exception(error)
            if background:
                logging.exception("Dashboard %s refresh failed", key[0])
        else:
            with self._lock:
                if generation == self._generation:
                    self._entries[key] = (self._clock(), result)
                    self._entries.move_to_end(key)
                    if len(self._entries) > self.MAX_ENTRIES:
                        self._entries.popitem(last=False)
                del self._pending[key]
                future.set_result(result)

    def capture(self, key, compute, *, deadline):
        with self._lock:
            generation = self._generation
        return generation, self.get(key, compute, deadline=deadline)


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
