"""Short-lived cache primitives for dashboard display data."""
from __future__ import annotations

import threading
import time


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
