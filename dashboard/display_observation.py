"""Share short-lived display observations, never mutation admission."""
from __future__ import annotations

import threading
import time
from collections.abc import Callable

SessionRows = dict[str, dict]


class SessionObservation:
    """Reuse a complete session observation while the endpoint is current."""

    def __init__(self, ttl: float = 0.75, clock=time.monotonic):
        self._ttl = ttl
        self._clock = clock
        self._build_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._epoch = 0
        self._entry = None

    def invalidate(self) -> None:
        with self._state_lock:
            self._epoch += 1
            self._entry = None

    @staticmethod
    def _copy(rows: SessionRows) -> SessionRows:
        return {name: dict(row) for name, row in rows.items()}

    def read(
        self,
        loader: Callable[[], tuple[SessionRows, bool]],
        *,
        identity: Callable[[], object | None],
        fallback: Callable[[], SessionRows],
        allow_reuse: bool = True,
    ) -> SessionRows:
        """Reuse only when the current endpoint has a verified identity.

        Check again after loading, since the endpoint can change during its
        several commands. Missing identity permits a fresh observation but
        never reuse. An invalidation overlapping a read prevents publication.
        """
        with self._build_lock:
            for _ in range(2):
                key = identity()
                with self._state_lock:
                    epoch = self._epoch
                    entry = self._entry
                    if entry is not None:
                        source, cached_key, observed, rows = entry
                        if (allow_reuse and key is not None and cached_key == key and source is loader
                                and 0 <= self._clock() - observed < self._ttl):
                            return self._copy(rows)
                        self._entry = None
                if key is None:
                    break
                observed = self._clock()
                rows, complete = loader()
                if identity() != key:
                    continue
                if complete and rows:
                    with self._state_lock:
                        if self._epoch == epoch:
                            self._entry = (loader, key, observed, self._copy(rows))
                return rows
        return fallback()
