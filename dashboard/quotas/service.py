"""Quota provider orchestration with TTL caching and failure isolation."""

from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from typing import Protocol

from .base import QuotaSnapshot


LOGGER = logging.getLogger("agentstack.dashboard.quotas")


class QuotaProvider(Protocol):
    provider_name: str
    source_name: str
    ttl_seconds: int

    def read(self) -> QuotaSnapshot: ...


@dataclass(slots=True)
class _CacheEntry:
    fetched_at: float
    snapshot: QuotaSnapshot


class QuotaService:
    """Collect provider quota without coupling it to the hot /api/agents path."""

    def __init__(
        self,
        providers: list[QuotaProvider],
        *,
        default_ttl_seconds: int = 60,
        stale_seconds: int = 600,
        clock=time.time,
        codex_homes_error: str | None = None,
    ) -> None:
        self.providers = list(providers)
        names = [provider.provider_name for provider in self.providers]
        if len(names) != len(set(names)):
            raise ValueError("quota provider names must be unique")
        self.default_ttl_seconds = max(1, int(default_ttl_seconds))
        self.stale_seconds = max(1, int(stale_seconds))
        self._clock = clock
        self._codex_homes_error = codex_homes_error
        self._cache: dict[object, _CacheEntry] = {}
        self._last_success: dict[object, QuotaSnapshot] = {}
        self._keys: dict[str, object] = {name: name for name in names}
        self._provider_locks = {name: threading.Lock() for name in names}

    def read_all(self) -> dict[str, object]:
        providers = [provider for provider in self.providers
                     if not hasattr(provider, "is_enabled") or provider.is_enabled()]
        if len(providers) <= 1:
            readings = [self._read_provider(provider) for provider in providers]
        else:
            with ThreadPoolExecutor(
                max_workers=len(providers),
                thread_name_prefix="quota-refresh",
            ) as pool:
                futures = [pool.submit(self._read_provider, provider) for provider in providers]
                readings = [future.result() for future in futures]
        now = self._clock()
        snapshots = []
        for provider, (snapshot, stamp) in zip(providers, readings):
            # Another provider may have kept this response waiting through a login.
            if (hasattr(provider, "credential_stamp") and snapshot.reason != "refresh_in_progress"
                    and stamp != provider.credential_stamp()):
                snapshot = QuotaSnapshot(provider.provider_name, provider.source_name, int(now),
                                         "unavailable", reason="login_changed")
            snapshots.append(self._bounded_snapshot(provider, snapshot, now))
        return {
            "ts": int(now),
            "degraded": any(
                snapshot.status in {"degraded", "unavailable"} or snapshot.degraded
                for snapshot in snapshots
            ),
            "providers": [self._snapshot_payload(provider, snapshot, now)
                          for provider, snapshot in zip(providers, snapshots)],
            **({"codex_homes_error": self._codex_homes_error} if self._codex_homes_error else {}),
        }

    def _snapshot_payload(
        self, provider: QuotaProvider, snapshot: QuotaSnapshot, now: float
    ) -> dict[str, object]:
        payload = snapshot.to_dict()
        if hasattr(provider, "account_name"):
            payload["account_name"] = provider.account_name
        if snapshot.reason == "refresh_in_progress" and hasattr(provider, "credential_stamp"):
            return dict(payload, last_observed_at=None, checked_at=None)
        if snapshot.reason == "login_changed":
            return dict(payload, last_observed_at=None, checked_at=int(now))
        key = self._keys[snapshot.provider]
        previous = self._last_success.get(key)
        has_observation = bool(snapshot.buckets) or snapshot.balance is not None or snapshot.reason in {
            "observation_stale", "observation_expired",
        }
        observed = snapshot.observed_at if has_observation else (
            previous.observed_at if previous is not None else None
        )
        payload["last_observed_at"] = observed if observed is not None and observed <= now else None
        cached = self._cache.get(key)
        payload["checked_at"] = int(cached.fetched_at) if cached is not None else None
        if key is None:  # A current-only reading has no cache entry.
            payload["checked_at"] = int(now)
        return payload

    def _bind(self, provider, stamp):
        """A different login invalidates both caches, even at the same home."""
        name = provider.provider_name
        key = provider.cache_key(stamp)
        old = self._keys[name]
        if key != old:
            self._cache.pop(old, None)
            self._last_success.pop(old, None)
            self._keys[name] = key
        return key

    def _read_provider(self, provider: QuotaProvider) -> tuple[QuotaSnapshot, object]:
        name = provider.provider_name
        lock = self._provider_locks[name]
        # A route that owns credential-bound fallback must see the refresh that
        # is already in flight. Returning its generic prior success here could
        # resurrect a value while that refresh discovers a sign-out.
        managed_fallback = bool(getattr(provider, "manages_fallback", False))
        stamp_fn = getattr(provider, "credential_stamp", None)
        if not lock.acquire(blocking=managed_fallback):
            now = self._clock()
            if stamp_fn:
                # The in-flight read may discover a different account. Do not
                # wait for it or borrow the last value while its identity is unknown.
                return QuotaSnapshot(name, provider.source_name, int(now), "unavailable",
                                     reason="refresh_in_progress"), None
            return self._stale_or_unavailable(provider, now, "refresh_in_progress"), None
        try:
            now = self._clock()
            stamp = stamp_fn() if stamp_fn else None
            key = self._bind(provider, stamp) if stamp_fn else name
            ttl = max(1, int(getattr(provider, "ttl_seconds", self.default_ttl_seconds)))
            cached = self._cache.get(key)
            if cached is not None and 0 <= now - cached.fetched_at < ttl:
                return self._bounded_snapshot(provider, cached.snapshot, now), stamp

            try:
                snapshot = provider.read()
                if snapshot.provider != name:
                    raise ValueError(
                        f"provider returned snapshot for {snapshot.provider!r}, expected {name!r}"
                    )
                snapshot = self._bounded_snapshot(provider, snapshot, self._clock())
            except Exception as exc:
                LOGGER.warning(
                    "quota provider %s failed (%s)",
                    name,
                    type(exc).__name__,
                )
                snapshot = None
            if stamp_fn:
                # The response can identify a new account. A login changing
                # during the read cannot be associated with either snapshot.
                if stamp != stamp_fn():
                    self._bind(provider, None)
                    return self._failure_snapshot(provider, now), stamp
                key = self._bind(provider, stamp)
                if key is None and snapshot is not None:
                    return snapshot, stamp
            if snapshot is None:
                snapshot = self._failure_snapshot(provider, now)
                if key is None:
                    return snapshot, stamp
            else:
                if snapshot.status in {"ok", "degraded"} and (snapshot.buckets or snapshot.balance is not None):
                    self._last_success[key] = snapshot
                elif snapshot.status == "unavailable" and not getattr(
                    provider, "manages_fallback", False
                ):
                    snapshot = self._stale_or_unavailable(
                        provider,
                        now,
                        snapshot.reason or "provider_unavailable",
                        fallback=snapshot,
                    )
                elif snapshot.status == "unavailable":
                    self._last_success.pop(key, None)

            now = self._clock()
            snapshot = self._bounded_snapshot(provider, snapshot, now)
            self._cache[key] = _CacheEntry(fetched_at=now, snapshot=snapshot)
            return snapshot, stamp
        finally:
            lock.release()

    def _bounded_snapshot(
        self, provider: QuotaProvider, snapshot: QuotaSnapshot, now: float
    ) -> QuotaSnapshot:
        # Composite routes can retain each window independently, including an
        # expired name with no wire-visible value. Applying the generic 600 s
        # snapshot bound here would erase exactly that per-window state.
        if getattr(provider, "manages_bucket_freshness", False):
            return snapshot
        max_age = min(self.stale_seconds, getattr(provider, "max_age_seconds", self.stale_seconds))
        age = now - snapshot.observed_at
        if (snapshot.buckets or snapshot.balance is not None) and (age < 0 or age > max_age):
            return QuotaSnapshot(
                provider=provider.provider_name,
                source=provider.source_name,
                observed_at=snapshot.observed_at,
                status="unavailable",
                reason="observation_expired" if age >= 0 else "observation_in_future",
                measurement_kind=snapshot.measurement_kind,
            )
        if snapshot.buckets and any(
            bucket.resets_at is not None and bucket.resets_at <= now
            for bucket in snapshot.buckets
        ):
            snapshot = snapshot.with_status("stale", "window_reset_pending")
        if snapshot.status == "stale" and hasattr(provider, "credential_stamp"):
            snapshot = replace(snapshot, buckets=tuple(
                replace(bucket, value_status="unknown" if bucket.resets_at is not None
                        and bucket.resets_at <= now else "previous")
                for bucket in snapshot.buckets
            ))
        return snapshot

    def _failure_snapshot(
        self,
        provider: QuotaProvider,
        now: float,
    ) -> QuotaSnapshot:
        if getattr(provider, "manages_fallback", False):
            # The provider did not return a credential-checked snapshot. Its
            # own previous value is deliberately unavailable to this layer.
            self._last_success.pop(self._keys[provider.provider_name], None)
            return QuotaSnapshot(
                provider=provider.provider_name,
                source=provider.source_name,
                observed_at=int(now),
                status="unavailable",
                reason="provider_read_failed",
                degraded=True,
                partial=True,
                measurement_kind=getattr(provider, "measurement_kind", "quota"),
            )
        return self._stale_or_unavailable(provider, now, "provider_read_failed")

    def _stale_or_unavailable(
        self,
        provider: QuotaProvider,
        now: float,
        reason: str,
        *,
        fallback: QuotaSnapshot | None = None,
    ) -> QuotaSnapshot:
        previous = self._last_success.get(self._keys[provider.provider_name])
        if fallback is not None and fallback.reason in {"observation_stale", "observation_expired"}:
            if previous is None or fallback.observed_at > previous.observed_at:
                return fallback
        if previous is not None:
            retained = replace(
                previous.with_status("stale", reason),
                degraded=True,
            )
            return self._bounded_snapshot(provider, retained, now)
        return QuotaSnapshot(
            provider=provider.provider_name,
            source=provider.source_name,
            observed_at=int(now),
            status="unavailable",
            reason=reason,
            measurement_kind=getattr(provider, "measurement_kind", "quota"),
        )
