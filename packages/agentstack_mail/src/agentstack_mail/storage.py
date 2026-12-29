"""Filesystem and Git archive helpers for MCP Agent Mail.

Concurrency Architecture:
- Per-project archive locks (.archive.lock) serialize archive mutations
- Per-project commit locks (.commit.lock) serialize git commit operations
- Commit queue with batching reduces lock contention under high load
- Adaptive retry with exponential backoff + jitter for transient failures

Key Design Decisions:
1. File locks use SoftFileLock (cross-platform, doesn't require OS support)
2. Lock metadata (.owner.json) enables stale lock detection and cleanup
3. Process-level asyncio.Lock prevents re-entrant acquisition within same process
4. Git index.lock errors are retried with exponential backoff + stale cleanup
"""
# Derived from the frozen MCP Agent Mail live baseline.
# See NOTICE.md, UPSTREAM_LICENSE, and AGENTSTACK_LICENSE for provenance and terms.

from __future__ import annotations

import asyncio
import base64
import contextlib
import errno
import hashlib
import json
import logging
import os
import random
import re
import sys
import stat
import tempfile
import threading
import time
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, AsyncIterator, Iterable, Sequence, TypeVar

import anyio
from filelock import FileLock, SoftFileLock, Timeout
from git import Actor, Commit, Repo
from git.index.fun import run_commit_hook
from git.exc import GitCommandError
from git.objects.tree import Tree
from PIL import Image

from .config import Settings, get_settings
from .utils import validate_thread_id_format

_logger = logging.getLogger(__name__)
_IMAGE_PATTERN = re.compile(r"!\[(?P<alt>[^\]]*)\]\((?P<path>[^)]+)\)")
_SUBJECT_SLUG_RE = re.compile(r"[^a-zA-Z0-9._-]+")
_ARCHIVE_GC_INTERVAL_SECONDS = 24 * 60 * 60
_ARCHIVE_GC_MARKER_NAME = "agentstack-gc-auto.last"
_ARCHIVE_GC_LOCK_NAME = "agentstack-gc-auto.guard"
_GITPYTHON_INDEX_OPERATION_LOCK = threading.Lock()
_BATCH_COMMIT_SUBJECT = re.compile(r"batch: ([0-9]+) commits")
_BATCH_PATHS_PREFIX = "Archive-Paths: "
_BATCH_MESSAGE_INDENT = "    "


def _windows_extended_path(path: Path) -> Path:
    """Return an extended-length absolute path on native Windows.

    Project slugs intentionally preserve the canonical project identity. A
    descriptive message filename below that slug can therefore push an archive
    path beyond the legacy MAX_PATH limit. The Windows extended-length
    namespace lets Python
    address that same path without shortening any identity-bearing component.
    """

    if sys.platform != "win32":
        return path

    value = str(path)
    if value.startswith("\\\\?\\"):
        return path
    if not path.is_absolute():
        raise ValueError("Windows extended-length paths must be absolute")
    if value.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + value[2:])
    return Path("\\\\?\\" + value)


def _windows_git_path(path: Path) -> Path:
    """Return the conventional spelling GitPython needs for repository refs."""

    if sys.platform != "win32":
        return path

    value = str(path)
    if value.startswith("\\\\?\\UNC\\"):
        return Path("\\\\" + value[8:])
    if value.startswith("\\\\?\\"):
        return Path(value[4:])
    return path


# =============================================================================
# Commit Queue - Batches multiple commits to reduce lock contention
# =============================================================================

async def _wait_for_cleanup(task: asyncio.Task[Any]) -> Any:
    """Preserve cancellation after the operation is safe to leave."""
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        with anyio.CancelScope(shield=True):
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
        if not task.cancelled():
            task.exception()
        raise


class _CommitQueueUnavailable(RuntimeError):
    pass


@dataclass(slots=True)
class _CommitRequest:
    """A pending commit request in the queue."""
    repo_root: Path
    settings: Settings
    message: str
    rel_paths: list[str]
    future: asyncio.Future[None] | None = None
    finished: bool = False

    def finish(self, error: Exception | None = None) -> None:
        if self.finished:
            return
        self.finished = True
        if self.future is None:
            if error is not None:
                _logger.error("commit_async.failed", extra={"error": str(error)})
        else:
            if error is None:
                self.future.set_result(None)
            else:
                self.future.set_exception(error)


class _CommitQueue:
    """Batches and serializes git commit operations to reduce lock contention.

    Instead of each operation acquiring a lock, performing a commit, and releasing,
    this queue batches multiple pending commits into a single git operation when
    the paths don't conflict. This dramatically reduces lock contention under
    high concurrency.

    Design:
    - One background task drains queued and overflow requests in FIFO order
    - Consecutive requests with distinct paths can share a Git commit
    - Only callers waiting for a commit need a Future

    Usage:
        queue = _CommitQueue()
        await queue.start()
        await queue.enqueue(repo_root, settings, message, rel_paths)
        await queue.stop()
    """

    def __init__(
        self,
        max_batch_size: int = 10,
        max_wait_ms: float = 50.0,
        max_queue_size: int = 100,
    ) -> None:
        self._queue: asyncio.Queue[_CommitRequest] = asyncio.Queue(maxsize=max_queue_size)
        # Keep the on-disk audit writes off the Git latency path. Overflow
        # stores the commit metadata until the worker can drain a bounded batch.
        self._overflow: deque[_CommitRequest] = deque()
        self._accepting = False
        self._max_batch_size = max_batch_size
        self._max_wait_ms = max_wait_ms
        self._task: asyncio.Task[None] | None = None
        self._stop_task: asyncio.Task[None] | None = None
        self._stopped = False
        self._enqueued = 0
        self._batched = 0
        self._commits = 0
        self._pending = 0
        self._peak_pending = 0
        self._coalesced_count = 0
        self._retry_count = 0
        self._workers_started = 0
        self._batch_sizes: list[int] = []  # Rolling window of last 100 batch sizes

    @property
    def stats(self) -> dict[str, Any]:
        """Return queue statistics for monitoring."""
        batch_sizes = self._batch_sizes
        avg_batch = sum(batch_sizes) / len(batch_sizes) if batch_sizes else 0.0
        return {
            "enqueued": self._enqueued,
            "batched": self._batched,
            "commits": self._commits,
            "avg_batch_size": round(avg_batch, 2),
            "queue_size": self._queue.qsize(),
            "overflow_size": len(self._overflow),
            "peak_pending": self._peak_pending,
            "coalesced_count": self._coalesced_count,
            "retry_count": self._retry_count,
            "workers_started": self._workers_started,
            "running": self._task is not None and not self._task.done(),
        }

    async def start(self) -> None:
        """Start the background queue processor."""
        if self._task is not None:
            return
        self._stopped = False
        self._accepting = True
        self._stop_task = None
        self._task = asyncio.create_task(self._process_loop())
        self._workers_started += 1

    async def flush(self) -> None:
        """Wait for the worker to finish queued, in-flight, and overflow work."""
        await self._queue.join()

    async def stop(self, timeout_seconds: float = 5.0) -> None:
        """Stop the queue processor, draining pending commits."""
        if self._stop_task is None:
            if self._task is None:
                return
            self._accepting = False
            self._stop_task = asyncio.create_task(self._stop_worker(self._task, timeout_seconds))
        await _wait_for_cleanup(self._stop_task)

    async def _stop_worker(self, worker: asyncio.Task[None], timeout_seconds: float) -> None:
        try:
            async with asyncio.timeout(timeout_seconds):
                await self.flush()
        except TimeoutError:
            _logger.warning(
                "commit_queue.drain_timeout",
                extra={"queue_size": self._queue.qsize(), "overflow_size": len(self._overflow)},
            )
        finally:
            self._stopped = True
            worker.cancel()
            try:
                with contextlib.suppress(asyncio.CancelledError):
                    await worker
            finally:
                self._task = None
                # Resolve every request whose commit did not start.
                while not self._queue.empty():
                    request = self._queue.get_nowait()
                    request.finish(RuntimeError("archive commit queue stopped before commit"))
                    self._queue.task_done()
                while self._overflow:
                    request = self._overflow.popleft()
                    request.finish(RuntimeError("archive commit queue stopped before commit"))
                self._pending = 0

    async def enqueue(
        self,
        repo_root: Path,
        settings: Settings,
        message: str,
        rel_paths: Sequence[str],
        *,
        wait: bool = True,
    ) -> None:
        """Enqueue a commit request and optionally wait for completion.

        Args:
            repo_root: Path to git repository root
            settings: Application settings
            message: Commit message
            rel_paths: Relative paths to add and commit
            wait: When False, return as soon as the request is queued; the
                commit completes in the background and failures are logged
                instead of raised.

        Raises:
            RuntimeError: If the commit queue is closing or unavailable.
            Exception: Any exception from the actual commit operation (wait=True only)
        """
        if not rel_paths:
            return

        if not self._accepting or self._task is None or self._task.done():
            raise _CommitQueueUnavailable("archive commit queue is not accepting requests")

        future = asyncio.get_running_loop().create_future() if wait else None
        request = _CommitRequest(
            repo_root=repo_root,
            settings=settings,
            message=message,
            rel_paths=list(rel_paths),
            future=future,
        )
        if self._overflow or self._queue.full():
            self._overflow.append(request)
        else:
            self._queue.put_nowait(request)
        self._enqueued += 1
        self._pending += 1
        self._peak_pending = max(self._peak_pending, self._pending)

        if future is not None:
            # Wait for the commit to complete
            try:
                await asyncio.shield(future)
            except asyncio.CancelledError:
                # A cancelled caller does not cancel the pending audit write.
                future.add_done_callback(_log_unawaited_commit_result)
                raise

    def _refill_queue(self) -> None:
        # Refill before yielding so Queue.join() also covers overflow.
        while self._overflow and not self._queue.full():
            self._queue.put_nowait(self._overflow.popleft())

    async def _process_loop(self) -> None:
        """Background loop that processes queued commits."""
        while not self._stopped:
            batch: list[_CommitRequest] = []
            try:
                # No periodic idle wakeup is necessary; stop() cancels this
                # await after draining the queue.
                first = await self._queue.get()
                batch = [first]
                self._refill_queue()

                # Allow one short collection window, even when several
                # bursts arrive. Never wait again after draining it.
                deadline = time.monotonic() + (self._max_wait_ms / 1000.0)
                waited = False

                while len(batch) < self._max_batch_size and time.monotonic() < deadline:
                    try:
                        request = self._queue.get_nowait()
                        batch.append(request)
                        self._refill_queue()
                    except asyncio.QueueEmpty:
                        if waited:
                            break
                        waited = True
                        await asyncio.sleep(0.005)

                # Process the batch
                await self._process_batch(batch)

            except asyncio.CancelledError:
                for request in batch:
                    request.finish(RuntimeError("archive commit interrupted during shutdown"))
                raise
            except Exception as e:
                for request in batch:
                    request.finish(e)
                _logger.exception("commit_queue.error", extra={"error": str(e)})
                await asyncio.sleep(0.1)  # Back off on errors
            finally:
                self._pending -= len(batch)
                for _request in batch:
                    self._queue.task_done()

    async def _process_batch(self, batch: list[_CommitRequest]) -> None:
        """Drain in FIFO order using small, non-conflicting Git commits."""
        self._batched += len(batch)
        group: list[_CommitRequest] = []
        paths: set[str] = set()
        for req in batch:
            if group and (
                len(group) == 5
                or req.repo_root != group[0].repo_root
                or req.settings is not group[0].settings
                or not paths.isdisjoint(req.rel_paths)
            ):
                await self._commit_group(group)
                group = []
                paths.clear()
            group.append(req)
            paths.update(req.rel_paths)
        if group:
            await self._commit_group(group)

    async def _commit_group(self, requests: list[_CommitRequest]) -> None:
        first = requests[0]
        size = len(requests)
        message = first.message
        rel_paths = first.rel_paths
        if size > 1:
            entries = []
            for req in requests:
                paths_header = _BATCH_PATHS_PREFIX + json.dumps(req.rel_paths)
                entry_lines = req.message.rstrip("\n").split("\n")
                body = "\n".join(_BATCH_MESSAGE_INDENT + line for line in entry_lines)
                entries.append(f"{paths_header}\n{body}")
            message = f"batch: {size} commits\n\n" + "\n\n".join(entries)
            rel_paths = [path for req in requests for path in req.rel_paths]

        try:
            try:
                await _commit_direct(first.repo_root, first.settings, message, rel_paths)
            except (GitIndexLockError, OSError) as exc:
                if not isinstance(exc, (GitIndexLockError, TimeoutError)) and not _is_git_index_lock_error(exc):
                    raise
                # Keep this group ahead of later requests if a lock outlasts
                # the lower-level retry. Limit the extra attempt to lock errors.
                self._retry_count += 1
                await asyncio.sleep(0.1)
                await _commit_direct(first.repo_root, first.settings, message, rel_paths)
        except Exception as exc:
            if size > 1 and _is_missing_archive_path(exc, rel_paths):
                # A missing audit file must not strand its batch neighbors.
                for req in requests:
                    await self._commit_group([req])
            else:
                for req in requests:
                    req.finish(exc)
        else:
            for req in requests:
                req.finish()
            self._commits += 1
            if size > 1:
                self._coalesced_count += size - 1
                self._batch_sizes.append(size)
                if len(self._batch_sizes) > 100:
                    self._batch_sizes.pop(0)


# Global commit queue instance (lazily initialized)
_COMMIT_QUEUE: _CommitQueue | None = None
_COMMIT_QUEUE_LOCK: asyncio.Lock | None = None

# Strong references to fire-and-forget commit tasks (commit_async fallback
# paths); without these the event loop may garbage-collect a running task.
_BACKGROUND_COMMIT_TASKS: set[asyncio.Task[None]] = set()


def _log_unawaited_commit_result(future: "asyncio.Future[None]") -> None:
    """Consume a background commit future, logging failure instead of raising."""
    if future.cancelled():
        _logger.warning("commit_async.cancelled")
        return
    exc = future.exception()
    if exc is not None:
        _logger.error("commit_async.failed", extra={"error": str(exc)})


def _spawn_background_commit(
    repo_root: Path,
    settings: Settings,
    message: str,
    rel_paths: Sequence[str],
) -> None:
    """Run _commit_direct as a tracked fire-and-forget task."""
    task = asyncio.create_task(_commit_direct(repo_root, settings, message, list(rel_paths)))
    _BACKGROUND_COMMIT_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_COMMIT_TASKS.discard)
    task.add_done_callback(_log_unawaited_commit_result)


def _get_commit_queue_lock() -> asyncio.Lock:
    """Get or create commit queue lock."""
    global _COMMIT_QUEUE_LOCK
    if _COMMIT_QUEUE_LOCK is None:
        _COMMIT_QUEUE_LOCK = asyncio.Lock()
    return _COMMIT_QUEUE_LOCK


async def _get_commit_queue() -> _CommitQueue:
    """Get or create the global commit queue."""
    global _COMMIT_QUEUE
    if _COMMIT_QUEUE is not None:
        return _COMMIT_QUEUE
    async with _get_commit_queue_lock():
        if _COMMIT_QUEUE is None:
            _COMMIT_QUEUE = _CommitQueue()
            await _COMMIT_QUEUE.start()
        return _COMMIT_QUEUE


async def shutdown_commit_queue(timeout_seconds: float = 5.0) -> None:
    """Drain async archive commits and reset loop-bound global queue state."""

    global _COMMIT_QUEUE, _COMMIT_QUEUE_LOCK
    queue = _COMMIT_QUEUE
    try:
        if queue is not None:
            await queue.stop(timeout_seconds=timeout_seconds)
    finally:
        if _COMMIT_QUEUE is queue:
            _COMMIT_QUEUE = None
            _COMMIT_QUEUE_LOCK = None

    tasks = list(_BACKGROUND_COMMIT_TASKS)
    if not tasks:
        return
    try:
        async with asyncio.timeout(timeout_seconds):
            await asyncio.gather(*tasks, return_exceptions=True)
    except TimeoutError:
        _logger.warning(
            "commit_async.drain_timeout",
            extra={"task_count": len(tasks)},
        )


def get_commit_queue_stats() -> dict[str, Any]:
    """Get commit queue statistics for monitoring."""
    if _COMMIT_QUEUE is None:
        return {"running": False, "initialized": False}
    return _COMMIT_QUEUE.stats


@dataclass(slots=True)
class ProjectArchive:
    settings: Settings
    slug: str
    # Project-specific root inside the single global archive repo
    root: Path
    # The single Git repo object rooted at settings.storage.root
    repo: Repo
    # Path used for advisory file lock during archive writes
    lock_path: Path
    # Filesystem path to the Git repo working directory (archive root)
    repo_root: Path

    @property
    def attachments_dir(self) -> Path:
        return self.root / "attachments"

_PROCESS_LOCKS: dict[tuple[int, str], asyncio.Lock] = {}
_PROCESS_LOCK_OWNERS: dict[tuple[int, str], int] = {}


class _LRURepoCache:
    """LRU cache for Git Repo objects with size limit.

    This prevents file descriptor leaks by:
    1. Limiting the number of cached repos (default: 16)
    2. Evicting oldest repos when at capacity
    3. Closing evicted repos after a grace period (time-based, not refcount-based)

    IMPORTANT: Evicted repos are NOT closed immediately because they may still be in use
    by other coroutines. They are given a grace period (default 60s) before being closed.
    Cleanup runs opportunistically on both get() and put() operations.
    """

    # Grace period in seconds before evicted repos are forcibly closed.
    # This replaces the unreliable sys.getrefcount() heuristic which created
    # phantom references from iteration, locals, and stack frames, causing
    # evicted repos to accumulate indefinitely and leak file descriptors.
    def __init__(self, maxsize: int = 16, eviction_grace_seconds: float = 60.0) -> None:
        self._maxsize = max(1, maxsize)
        self._eviction_grace_seconds = max(0.0, eviction_grace_seconds)
        self._cache: dict[str, Repo] = {}
        self._order: list[str] = []  # LRU order: oldest first
        self._evicted: list[tuple[Repo, float]] = []  # (repo, eviction_timestamp) pairs
        self._cleanup_counter: int = 0  # Track operations for periodic cleanup

    def peek(self, key: str) -> Repo | None:
        """Check if key exists and return value WITHOUT updating LRU order.

        Safe to call without holding the external lock for a fast-path check.
        """
        return self._cache.get(key)

    def get(self, key: str) -> Repo | None:
        """Get a repo from cache, updating LRU order.

        Should only be called while holding the external lock.
        Also performs opportunistic cleanup of evicted repos.
        """
        if key in self._cache:
            # Move to end (most recently used)
            with contextlib.suppress(ValueError):
                self._order.remove(key)
            self._order.append(key)
            # Opportunistically try to clean up evicted repos every 4th access
            self._cleanup_counter += 1
            if self._cleanup_counter >= 4:
                self._cleanup_counter = 0
                self._cleanup_evicted()
            return self._cache[key]
        return None

    def put(self, key: str, repo: Repo) -> None:
        """Add a repo to cache, evicting oldest if at capacity.

        Should only be called while holding the external lock.
        Evicted repos are added to a pending list for later cleanup.

        Note: If the key already exists, only the LRU order is updated;
        the cached repo value is NOT replaced. This is intentional since
        the cache is only used by _ensure_repo which checks existence first.
        """
        if key in self._cache:
            # Already exists, just update LRU order
            with contextlib.suppress(ValueError):
                self._order.remove(key)
            self._order.append(key)
            return

        # Evict oldest entries if at capacity
        while len(self._cache) >= self._maxsize and self._order:
            oldest_key = self._order.pop(0)
            old_repo = self._cache.pop(oldest_key, None)
            if old_repo is not None:
                # Don't close immediately - repo may still be in use by another coroutine
                # Record eviction time for time-based cleanup
                self._evicted.append((old_repo, time.monotonic()))

        self._cache[key] = repo
        self._order.append(key)

        # Opportunistically try to close evicted repos that are no longer referenced
        self._cleanup_evicted()

    def _cleanup_evicted(self, *, force: bool = False) -> int:
        """Close evicted repos whose grace period has expired.

        Uses a time-based approach: repos are closed after EVICTION_GRACE_SECONDS
        have elapsed since eviction. This replaces the previous sys.getrefcount()
        heuristic which was unreliable -- Python refcounting creates phantom
        references from iteration, locals, and frames, causing evicted repos to
        accumulate indefinitely and leak file descriptors.

        Args:
            force: If True, close ALL evicted repos regardless of age (used
                   during emergency FD cleanup).

        Returns count of repos closed. Logs warning if evicted list grows large.
        """
        still_pending: list[tuple[Repo, float]] = []
        closed = 0
        now = time.monotonic()
        for repo, evicted_at in self._evicted:
            age = now - evicted_at
            if force or age >= self._eviction_grace_seconds:
                with contextlib.suppress(Exception):
                    repo.close()
                    closed += 1
            else:
                still_pending.append((repo, evicted_at))
        self._evicted = still_pending
        # Warn if evicted list is growing large (potential file handle pressure)
        if len(still_pending) > self._maxsize:
            _logger.warning(
                "repo_cache.evicted_backlog",
                extra={"evicted_count": len(still_pending), "maxsize": self._maxsize},
            )
        return closed

    @property
    def evicted_count(self) -> int:
        """Number of evicted repos waiting to be closed."""
        return len(self._evicted)

    @property
    def stats(self) -> dict[str, int]:
        """Return cache statistics for monitoring."""
        return {
            "cached": len(self._cache),
            "evicted": len(self._evicted),
            "maxsize": self._maxsize,
        }

    def __contains__(self, key: str) -> bool:
        return key in self._cache

    def __len__(self) -> int:
        return len(self._cache)

    def clear(self) -> int:
        """Close all cached and evicted repos and clear the cache. Returns count closed."""
        count = 0
        # Close cached repos
        for repo in self._cache.values():
            with contextlib.suppress(Exception):
                repo.close()
                count += 1
        self._cache.clear()
        self._order.clear()
        # Also close any evicted repos still in pending list
        for repo, _evicted_at in self._evicted:
            with contextlib.suppress(Exception):
                repo.close()
                count += 1
        self._evicted.clear()
        return count

    def values(self) -> list[Repo]:
        """Return list of cached repos (for iteration)."""
        return list(self._cache.values())


_RUNTIME_SETTINGS = get_settings()

# LRU cache for Repo objects with automatic cleanup.
# Defaults are intentionally conservative because high agent parallelism mostly
# targets the same archive repo and open file pressure is more damaging than a
# small amount of extra Repo() churn.
_REPO_CACHE: _LRURepoCache = _LRURepoCache(
    maxsize=max(1, _RUNTIME_SETTINGS.repo_cache_maxsize),
    eviction_grace_seconds=max(0.0, _RUNTIME_SETTINGS.repo_eviction_grace_seconds),
)
_REPO_CACHE_LOCK: asyncio.Lock | None = None

# Semaphore to limit concurrent repo operations (prevents FD exhaustion under high concurrency)
# This acts as a second line of defense beyond the LRU cache
_REPO_SEMAPHORE: asyncio.Semaphore | None = None
_REPO_SEMAPHORE_LIMIT: int = max(1, _RUNTIME_SETTINGS.repo_operation_semaphore_limit)
_FD_HEADROOM_THRESHOLD: int = max(16, _RUNTIME_SETTINGS.repo_fd_headroom_threshold)


def _get_repo_cache_lock() -> asyncio.Lock:
    """Get or create the repo cache lock (must be called from async context)."""
    global _REPO_CACHE_LOCK
    if _REPO_CACHE_LOCK is None:
        _REPO_CACHE_LOCK = asyncio.Lock()
    return _REPO_CACHE_LOCK


def _get_repo_semaphore() -> asyncio.Semaphore:
    """Get or create the repo semaphore (must be called from async context)."""
    global _REPO_SEMAPHORE
    if _REPO_SEMAPHORE is None:
        _REPO_SEMAPHORE = asyncio.Semaphore(_REPO_SEMAPHORE_LIMIT)
    return _REPO_SEMAPHORE


def get_fd_usage() -> tuple[int, int]:
    """Get current and maximum file descriptor counts.

    Returns (current_count, max_limit) tuple.
    On platforms where this isn't available, returns (-1, -1).
    """
    try:
        import resource
        soft_limit, _hard_limit = resource.getrlimit(resource.RLIMIT_NOFILE)
        # Count open file descriptors by checking /proc/self/fd (Linux) or /dev/fd (macOS)
        fd_dir = Path("/dev/fd") if sys.platform == "darwin" else Path("/proc/self/fd")
        if fd_dir.exists():
            current = len(list(fd_dir.iterdir()))
            return (current, soft_limit)
        return (-1, soft_limit)
    except (ImportError, OSError, AttributeError):
        return (-1, -1)


def get_fd_headroom() -> int:
    """Get remaining file descriptor headroom before hitting the limit.

    Returns -1 if unable to determine.
    """
    current, limit = get_fd_usage()
    if current < 0 or limit < 0:
        return -1
    return max(0, limit - current)


def get_fd_diagnostics() -> dict[str, Any]:
    """Return lightweight FD and repo-cache diagnostics for error reporting."""
    current, limit = get_fd_usage()
    return {
        "fd_current": current,
        "fd_limit": limit,
        "fd_headroom": get_fd_headroom(),
        "repo_cache": get_repo_cache_stats(),
        "repo_semaphore_limit": _REPO_SEMAPHORE_LIMIT,
        "fd_cleanup_threshold": _FD_HEADROOM_THRESHOLD,
    }


def proactive_fd_cleanup(*, threshold: int | None = None) -> int:
    """Proactively cleanup resources if file descriptor headroom is low.

    Args:
        threshold: Minimum headroom required; cleanup runs if below this.

    Returns:
        Number of repos freed (0 if no cleanup needed or unable to check).
    """
    threshold = _FD_HEADROOM_THRESHOLD if threshold is None else max(1, threshold)
    headroom = get_fd_headroom()
    if headroom < 0:
        # Can't determine headroom, skip cleanup
        return 0
    if headroom >= threshold:
        # Sufficient headroom, no cleanup needed
        return 0
    # Low headroom - force cleanup of ALL evicted repos (bypass grace period)
    freed = _REPO_CACHE._cleanup_evicted(force=True)
    # If still low, clear some cached repos too
    new_headroom = get_fd_headroom()
    if new_headroom >= 0 and new_headroom < max(1, threshold // 2):
        # Critical: clear all cached repos
        freed += _REPO_CACHE.clear()
    return freed


def clear_repo_cache() -> int:
    """Close all cached Repo objects and clear the cache.

    Returns the number of repos that were closed.
    Should be called during shutdown or between tests.
    """
    return _REPO_CACHE.clear()


def get_repo_cache_stats() -> dict[str, int]:
    """Get repository cache statistics for monitoring.

    Returns dict with 'cached', 'evicted', and 'maxsize' counts.
    Useful for diagnosing file handle pressure.
    """
    return _REPO_CACHE.stats


class AsyncFileLock:
    """Async-friendly wrapper around SoftFileLock with metadata tracking and adaptive retries.

    Features:
    - Metadata tracking (.owner.json) enables stale lock detection
    - Process-level asyncio.Lock prevents re-entrant acquisition
    - Adaptive retry with exponential backoff on acquisition failure
    - Stale lock cleanup when owner process is dead or lock is too old

    Adaptive Timeout Strategy:
    - Initial attempt uses short timeout (10% of total)
    - Failed attempts trigger stale lock cleanup check
    - Subsequent attempts use progressively longer timeouts
    - This allows fast acquisition when lock is free while still handling
      edge cases like stale locks or slow I/O
    """

    def __init__(
        self,
        path: Path,
        *,
        timeout_seconds: float = 60.0,
        stale_timeout_seconds: float = 180.0,
        max_retries: int = 5,
    ) -> None:
        self._path = Path(path)
        # thread_local=False, because acquire and release do not run on the
        # same thread. Both are dispatched with asyncio.to_thread, which draws
        # from a pool: the release usually lands on a different worker than the
        # acquire, and filelock's default thread-local counter is then zero
        # there, so release() returns without closing anything. The unlink that
        # follows removes the name while the descriptor stays open, so the leak
        # is invisible on disk and only shows up as unlinked descriptors
        # (`lsof +L1`). A live server held 140 of them after two days — 95
        # .commit.lock and 44 .archive.lock — climbing toward launchd's ceiling,
        # past which reservations fail while health_check still answers
        # (2026-08-24, found by review).
        self._lock = SoftFileLock(str(self._path), thread_local=False)
        self._timeout = float(timeout_seconds)
        self._stale_timeout = float(max(stale_timeout_seconds, 0.0))
        self._max_retries = max_retries
        self._pid = os.getpid()
        self._metadata_path = self._path.parent / f"{self._path.name}.owner.json"
        self._held = False
        self._lock_key = str(self._path.resolve())
        self._acquisition_start: float | None = None
        self._acquisition_attempts: int = 0
        self._loop_key: tuple[int, str] | None = None
        self._process_lock: asyncio.Lock | None = None
        self._process_lock_held = False

    async def _acquire(self, *args: float) -> None:
        def acquire_and_record() -> None:
            self._lock.acquire(*args)
            self._held = True
            self._write_metadata()

        # The executor can take ownership even after its caller is cancelled.
        # Wait for that result so the cancellation path can release the lock.
        await _wait_for_cleanup(asyncio.create_task(_to_thread(acquire_and_record)))

    async def __aenter__(self) -> None:
        """Acquire the file lock with adaptive retry and stale lock detection.

        Adaptive Retry Strategy:
        1. First attempt: Short timeout (10% of total) - fast path for uncontested locks
        2. On timeout: Check for stale locks and clean up if found
        3. Subsequent attempts: Exponential backoff with longer per-attempt timeouts
        4. Final attempt: Full remaining timeout

        This strategy optimizes for:
        - Fast acquisition when lock is free (common case)
        - Graceful handling of stale locks from crashed processes
        - Avoiding thundering herd with jittered backoff
        """
        self._acquisition_start = time.monotonic()
        self._acquisition_attempts = 0

        loop = asyncio.get_running_loop()
        self._loop_key = (id(loop), self._lock_key)
        process_lock = _PROCESS_LOCKS.get(self._loop_key)
        if process_lock is None:
            process_lock = asyncio.Lock()
            _PROCESS_LOCKS[self._loop_key] = process_lock
        current_task = asyncio.current_task()
        owner_id = _PROCESS_LOCK_OWNERS.get(self._loop_key)
        current_task_id = id(current_task) if current_task else id(self)
        if owner_id == current_task_id:
            raise RuntimeError(f"Re-entrant AsyncFileLock acquisition detected for {self._path}")
        self._process_lock = process_lock
        await self._process_lock.acquire()
        self._process_lock_held = True
        _PROCESS_LOCK_OWNERS[self._loop_key] = current_task_id
        try:
            total_timeout = self._timeout if self._timeout > 0 else 60.0
            remaining = total_timeout

            for attempt in range(self._max_retries + 1):
                self._acquisition_attempts = attempt + 1

                # Adaptive timeout per attempt:
                # - First attempt: 10% of total (fast path)
                # - Middle attempts: progressively longer
                # - Last attempt: all remaining time
                if attempt == 0:
                    per_attempt_timeout = min(total_timeout * 0.1, 5.0)  # 10%, max 5s
                elif attempt == self._max_retries:
                    per_attempt_timeout = remaining  # Use all remaining
                else:
                    # Exponential growth: 0.5s, 1s, 2s, 4s, ...
                    per_attempt_timeout = min(0.5 * (2 ** attempt), remaining)

                try:
                    if self._timeout <= 0:
                        await self._acquire()
                    else:
                        await self._acquire(per_attempt_timeout)

                    # Log successful acquisition if it took retries
                    if attempt > 0:
                        elapsed = time.monotonic() - self._acquisition_start
                        _logger.info(
                            "file_lock.acquired_after_retry",
                            extra={
                                "path": str(self._path),
                                "attempts": attempt + 1,
                                "elapsed_seconds": round(elapsed, 2),
                            },
                        )
                    return None

                except Timeout:
                    elapsed = time.monotonic() - self._acquisition_start
                    remaining = total_timeout - elapsed

                    if remaining <= 0 or attempt >= self._max_retries:
                        # Final attempt failed - try one last stale cleanup
                        cleaned = await _to_thread(self._cleanup_if_stale)
                        if cleaned:
                            # Stale lock was cleaned - try once more with short timeout
                            try:
                                await self._acquire(1.0)
                                _logger.info(
                                    "file_lock.acquired_after_stale_cleanup",
                                    extra={"path": str(self._path)},
                                )
                                return None
                            except Timeout:
                                pass  # Fall through to timeout error
                        raise TimeoutError(
                            f"Timed out acquiring lock {self._path} after {elapsed:.2f}s "
                            f"({attempt + 1} attempts). No stale owner detected."
                        ) from None

                    # Check for stale lock before retrying
                    cleaned = await _to_thread(self._cleanup_if_stale)
                    if cleaned:
                        _logger.info(
                            "file_lock.stale_cleaned",
                            extra={"path": str(self._path), "attempt": attempt + 1},
                        )
                        # Don't add backoff delay - immediately retry after cleanup
                        continue

                    # Add jittered backoff before retry (0.05s to 0.5s)
                    backoff = min(0.05 * (2 ** attempt), 0.5)
                    jitter = backoff * 0.25 * (2 * random.random() - 1)
                    await asyncio.sleep(backoff + jitter)

        except BaseException:
            # Best-effort cleanup on any failure (including cancellation) to avoid leaking
            # lock file handles and process-level locks.
            if self._held:
                task = asyncio.create_task(_to_thread(self._lock.release))
                try:
                    await asyncio.shield(task)
                except BaseException:
                    with contextlib.suppress(Exception):
                        await task
                self._held = False
                for cleanup_coro in (
                    _to_thread(self._metadata_path.unlink, missing_ok=True),
                    _to_thread(self._path.unlink, missing_ok=True),
                ):
                    task = asyncio.create_task(cleanup_coro)
                    try:
                        await asyncio.shield(task)
                    except BaseException:
                        with contextlib.suppress(Exception):
                            await task

            if self._loop_key is not None:
                _PROCESS_LOCK_OWNERS.pop(self._loop_key, None)
            if self._process_lock_held and self._process_lock:
                self._process_lock.release()
                self._process_lock_held = False
            if (
                self._loop_key is not None
                and self._process_lock
                and not self._process_lock.locked()
            ):
                _PROCESS_LOCKS.pop(self._loop_key, None)
            self._process_lock = None
            raise

    def _cleanup_if_stale(self) -> bool:
        """Remove lock and metadata when the lock is stale.

        A lock is considered stale if EITHER:
        1. The owning process no longer exists, OR
        2. The lock age exceeds the stale timeout

        This ensures locks are cleaned up promptly when either condition is met.
        """
        if not self._path.exists():
            return False
        now = time.time()
        metadata: dict[str, Any] = {}
        if self._metadata_path.exists():
            try:
                metadata = json.loads(self._metadata_path.read_text(encoding="utf-8"))
            except Exception:
                metadata = {}
        pid_val = metadata.get("pid")
        pid_int: int | None = None
        if pid_val is not None:
            with contextlib.suppress(Exception):
                pid_int = int(pid_val)
        owner_alive = self._pid_alive(pid_int) if pid_int else False
        created_ts = metadata.get("created_ts")
        age = None
        if isinstance(created_ts, (int, float)):
            age = now - float(created_ts)
        else:
            with contextlib.suppress(Exception):
                age = now - self._path.stat().st_mtime

        # Lock is stale if EITHER the owner is dead OR the age exceeds timeout
        # Special case: if stale_timeout is 0, only check owner liveness (ignore age)
        is_stale = False
        if not owner_alive:
            # Owner process is dead - lock is stale regardless of age
            is_stale = True
        elif self._stale_timeout > 0 and isinstance(age, (int, float)) and age >= self._stale_timeout:
            # Lock is too old - stale regardless of owner status
            # (only if stale_timeout > 0, otherwise age check is disabled)
            is_stale = True

        if not is_stale:
            return False

        # Do not claim success or discard owner metadata if the lock could
        # not be removed (for example, a Windows sharing violation).
        try:
            self._path.unlink(missing_ok=True)
        except OSError:
            return False
        with contextlib.suppress(Exception):
            self._metadata_path.unlink(missing_ok=True)
        return True

    def _write_metadata(self) -> None:
        payload = {
            "pid": self._pid,
            "created_ts": time.time(),
        }
        self._metadata_path.write_text(json.dumps(payload), encoding="utf-8")
        return None

    async def __aexit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: object) -> None:
        if self._held:
            # Release/unlink must be cancellation-safe; otherwise cancelled tasks can leak
            # lock file handles and wedge subsequent operations.
            for cleanup_coro in (
                _to_thread(self._lock.release),
                asyncio.sleep(0.01) if sys.platform == "win32" else None,
                _to_thread(self._metadata_path.unlink, missing_ok=True),
                _to_thread(self._path.unlink, missing_ok=True),
            ):
                if cleanup_coro is None:
                    continue
                task = asyncio.create_task(cleanup_coro)
                try:
                    await asyncio.shield(task)
                except BaseException:
                    with contextlib.suppress(Exception):
                        await task
            self._held = False

        # Clean up process-level locks
        if self._loop_key is not None:
            _PROCESS_LOCK_OWNERS.pop(self._loop_key, None)
        if self._process_lock_held and self._process_lock:
            self._process_lock.release()
            self._process_lock_held = False
        if (
            self._loop_key is not None
            and self._process_lock
            and not self._process_lock.locked()
        ):
            _PROCESS_LOCKS.pop(self._loop_key, None)
        self._process_lock = None
        self._loop_key = None
        return None

    @staticmethod
    def _pid_alive(pid: int) -> bool:
        """Check if a process with the given PID is alive (cross-platform)."""
        if pid <= 0:
            return False

        # Try psutil first if available (most reliable cross-platform method)
        try:
            import psutil
            return bool(psutil.pid_exists(pid))
        except ImportError:
            pass

        # Platform-specific fallbacks
        if sys.platform == 'win32':
            # Windows: Use ctypes to call OpenProcess
            try:
                import ctypes
                kernel32 = ctypes.windll.kernel32
                PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
                SYNCHRONIZE = 0x00100000
                # Try to open the process with minimal permissions
                handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, pid)
                if handle:
                    kernel32.CloseHandle(handle)
                    return True
                return False
            except Exception:
                # If ctypes fails, assume process doesn't exist
                return False
        else:
            # Unix/Linux/macOS: Use os.kill(pid, 0)
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return False
            except PermissionError:
                # Process exists but we don't have permission to signal it
                return True
            except OSError:
                return False
            return True


@asynccontextmanager
async def archive_write_lock(archive: ProjectArchive, *, timeout_seconds: float = 60.0) -> AsyncIterator[None]:
    """Context manager for safely mutating archive surfaces."""
    lock = AsyncFileLock(archive.lock_path, timeout_seconds=timeout_seconds)
    await lock.__aenter__()
    exc_type: type[BaseException] | None = None
    exc: BaseException | None = None
    tb: object | None = None
    try:
        yield
    except BaseException as raised:
        exc_type = type(raised)
        exc = raised
        tb = raised.__traceback__
        raise
    finally:
        # Ensure lock release even under task cancellation (Python 3.14: CancelledError is BaseException).
        task = asyncio.create_task(lock.__aexit__(exc_type, exc, tb))
        try:
            await asyncio.shield(task)
        except BaseException:
            with contextlib.suppress(Exception):
                await task


T = TypeVar('T')

async def _to_thread(func: Any, /, *args: Any, **kwargs: Any) -> Any:
    return await asyncio.to_thread(func, *args, **kwargs)


def _ensure_str(value: str | bytes) -> str:
    """Ensure a value is a string, decoding bytes if necessary."""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def collect_lock_status(settings: Settings) -> dict[str, Any]:
    """Return structured metadata about active archive locks."""

    root = Path(settings.storage.root).expanduser().resolve()
    locks: list[dict[str, Any]] = []
    summary = {"total": 0, "active": 0, "stale": 0, "metadata_missing": 0}

    if root.exists():
        now = time.time()
        for lock_path in sorted(root.rglob("*.lock"), key=lambda p: str(p)):
            metadata_path = lock_path.parent / f"{lock_path.name}.owner.json"
            if not lock_path.exists():
                continue
            metadata_present = metadata_path.exists()
            if lock_path.name != ".archive.lock" and not metadata_present:
                continue

            info: dict[str, Any] = {
                "path": str(lock_path),
                "metadata_path": str(metadata_path) if metadata_present else None,
                "status": "held",
                "metadata_present": metadata_present,
                "category": "archive" if lock_path.name == ".archive.lock" else "custom",
            }

            with contextlib.suppress(Exception):
                stat = lock_path.stat()
                info["size"] = stat.st_size
                info["modified_ts"] = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat()

            metadata: dict[str, Any] = {}
            if metadata_present:
                try:
                    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                except Exception:
                    metadata = {}
            info["metadata"] = metadata

            pid_val = metadata.get("pid")
            pid_int: int | None = None
            if pid_val is not None:
                with contextlib.suppress(Exception):
                    pid_int = int(pid_val)
            info["owner_pid"] = pid_int
            info["owner_alive"] = AsyncFileLock._pid_alive(pid_int) if pid_int else False

            created_ts = metadata.get("created_ts") if isinstance(metadata, dict) else None
            if isinstance(created_ts, (int, float)):
                info["created_ts"] = datetime.fromtimestamp(created_ts, tz=timezone.utc).isoformat()
                info["age_seconds"] = max(0.0, now - float(created_ts))
            else:
                info["created_ts"] = None
                info["age_seconds"] = None

            stale_threshold = AsyncFileLock(lock_path)._stale_timeout
            info["stale_timeout_seconds"] = stale_threshold
            age_val = info.get("age_seconds")
            # Lock is stale if EITHER the owner is dead OR the age exceeds timeout
            # Special case: if stale_timeout is 0, only check owner liveness (ignore age)
            is_stale = False
            if bool(metadata):
                if not info["owner_alive"]:
                    # Owner process is dead - lock is stale
                    is_stale = True
                elif stale_threshold > 0 and isinstance(age_val, (int, float)) and age_val >= stale_threshold:
                    # Lock is too old - stale
                    # (only if stale_timeout > 0, otherwise age check is disabled)
                    is_stale = True
            info["stale_suspected"] = is_stale

            summary["total"] += 1

            if is_stale:
                summary["stale"] += 1
            elif info["owner_alive"]:
                summary["active"] += 1
            if not metadata_present:
                summary["metadata_missing"] += 1

            locks.append(info)

    return {"locks": locks, "summary": summary}


async def ensure_archive_root(settings: Settings) -> tuple[Path, Repo]:
    repo_root = _windows_extended_path(
        Path(settings.storage.root).expanduser().resolve()
    )
    await _to_thread(repo_root.mkdir, parents=True, exist_ok=True)
    repo = await _ensure_repo(repo_root, settings)
    return repo_root, repo


async def ensure_archive(settings: Settings, slug: str) -> ProjectArchive:
    repo_root, repo = await ensure_archive_root(settings)
    project_root = repo_root / "projects" / slug
    await _to_thread(project_root.mkdir, parents=True, exist_ok=True)
    return ProjectArchive(
        settings=settings,
        slug=slug,
        root=project_root,
        repo=repo,
        # Use a per-project advisory lock to avoid cross-project contention
        lock_path=project_root / ".archive.lock",
        repo_root=repo_root,
    )


def _archive_gc_lock(root: Path) -> FileLock:
    # A kernel-backed lock is not subject to the age-based cleanup of Mail's
    # audit locks. Keep it under .git, outside the audit history.
    return FileLock(str(root / ".git" / _ARCHIVE_GC_LOCK_NAME))


def _disable_archive_auto_maintenance(root: Path, repo: Repo) -> None:
    """Suppress implicit maintenance only in this managed Git archive."""

    # Address the archive config explicitly, not the user's global config or
    # a repository selected by an inherited Git environment variable.
    config_path = str(Path(repo.git_dir) / "config")

    def disabled() -> bool:
        try:
            values = repo.git.config("--file", config_path, "--get-all", "maintenance.auto")
        except GitCommandError as exc:
            if exc.status == 1:  # No such setting.
                return False
            raise
        return values.splitlines() == ["false"]

    try:
        if not disabled():
            repo.git.config("--file", config_path, "--replace-all", "maintenance.auto", "false")
    except Exception as exc:
        # Git's config lock is sufficient. A failed setting must not make
        # Mail unavailable; native commits also override it per command.
        _logger.warning("archive.maintenance_config_failed",
                        extra={"path": str(root), "error": str(exc)})


async def _ensure_repo(root: Path, settings: Settings) -> Repo:
    """Get or create a Repo for the given root, with caching to prevent file handle leaks.

    This function implements multiple layers of protection against file descriptor exhaustion:
    1. LRU cache limits total cached repos
    2. Semaphore limits concurrent repo operations
    3. Proactive cleanup runs before creating new repos when FD headroom is low
    """
    cache_key = str(root.resolve())

    # Fast path: check cache without lock using peek() which doesn't modify LRU order
    cached = _REPO_CACHE.peek(cache_key)
    if cached is not None:
        return cached

    # Acquire semaphore to limit concurrent repo operations
    semaphore = _get_repo_semaphore()
    async with semaphore:
        # Slow path: acquire lock and check/create
        async with _get_repo_cache_lock():
            # Double-check after acquiring lock, use get() to update LRU order
            cached = _REPO_CACHE.get(cache_key)
            if cached is not None:
                return cached

            # Proactive cleanup: ensure we have headroom before creating a new repo
            # This prevents hitting EMFILE by cleaning up before it's too late
            proactive_fd_cleanup()

            needs_init = False
            git_dir = root / ".git"
            git_root = _windows_git_path(root)
            if git_dir.exists():
                repo = Repo(str(git_root))
            else:
                # Initialize a new repo while holding the lock. Keep the returned
                # Repo instance to avoid leaking an extra Repo handle.
                repo = await _to_thread(Repo.init, str(git_root))
                needs_init = True

            needs_windows_longpaths = False
            if sys.platform == "win32":
                try:
                    with repo.config_reader("repository") as reader:
                        configured = reader.get_value("core", "longpaths", None)
                    needs_windows_longpaths = str(configured).lower() != "true"
                except Exception:
                    needs_windows_longpaths = True

            if needs_init or needs_windows_longpaths:
                # Native Windows requires repository-local long-path support
                # before any concurrent caller can stage a deep archive path.
                # Do not change the user's global Git configuration.
                def _configure_repo() -> None:
                    with repo.config_writer("repository") as writer:
                        if needs_init:
                            writer.set_value("commit", "gpgsign", "false")
                        if needs_windows_longpaths:
                            writer.set_value("core", "longpaths", "true")

                try:
                    await _to_thread(_configure_repo)
                except Exception:
                    if sys.platform == "win32":
                        with contextlib.suppress(Exception):
                            repo.close()
                        raise

            # Configure both new and existing archives before caching the
            # repository or allowing its first native commit.
            await _to_thread(_disable_archive_auto_maintenance, root, repo)
            _REPO_CACHE.put(cache_key, repo)

        # Initialize archive contents outside the cache lock.
        if needs_init:
            attributes_path = root / ".gitattributes"
            if not attributes_path.exists():
                await _write_text(attributes_path, "*.json text\n*.md text\n")
            await _commit(repo, settings, "chore: initialize archive", [".gitattributes"])
            # A brand-new repository cannot benefit from gc. Seed the rate-limit
            # marker so an immediate restart does not mutate Git internals just
            # to confirm that its object count is still below the auto threshold.
            await _to_thread(_seed_archive_gc_marker, root)
        return repo


async def write_agent_profile(archive: ProjectArchive, agent: dict[str, object]) -> None:
    profile_path = archive.root / "agents" / agent["name"].__str__() / "profile.json"
    await _write_json(profile_path, agent)
    rel = profile_path.relative_to(archive.repo_root).as_posix()
    await _commit(archive.repo, archive.settings, f"agent: profile {agent['name']}", [rel])


def _build_file_reservation_commit_message(entries: Sequence[tuple[str, str]]) -> str:
    first_agent, first_pattern = entries[0]
    if len(entries) == 1:
        return f"file_reservation: {first_agent} {first_pattern}"
    subject = f"file_reservation: {first_agent} {first_pattern} (+{len(entries) - 1} more)"
    lines = [f"- {agent} {pattern}" for agent, pattern in entries]
    return subject + "\n\n" + "\n".join(lines)


async def write_file_reservation_records(
    archive: ProjectArchive,
    file_reservations: Sequence[dict[str, object]],
) -> None:
    if not file_reservations:
        return
    rel_paths: list[str] = []
    entries: list[tuple[str, str]] = []
    for file_reservation in file_reservations:
        path_pattern = str(file_reservation.get("path_pattern") or file_reservation.get("path") or "").strip()
        if not path_pattern:
            raise ValueError("File reservation record must include 'path_pattern'.")
        normalized_file_reservation = dict(file_reservation)
        normalized_file_reservation["path_pattern"] = path_pattern
        normalized_file_reservation.pop("path", None)
        digest = hashlib.sha1(path_pattern.encode("utf-8")).hexdigest()
        # Legacy path: digest of path_pattern (kept to avoid stale artifacts in existing installs)
        legacy_path = archive.root / "file_reservations" / f"{digest}.json"
        await _write_json(legacy_path, normalized_file_reservation)
        rel_paths.append(legacy_path.relative_to(archive.repo_root).as_posix())

        # Stable per-reservation artifact to avoid collisions across shared reservations
        reservation_id = normalized_file_reservation.get("id")
        id_token = str(reservation_id).strip() if reservation_id is not None else ""
        if id_token.isdigit():
            id_path = archive.root / "file_reservations" / f"id-{id_token}.json"
            await _write_json(id_path, normalized_file_reservation)
            rel_paths.append(id_path.relative_to(archive.repo_root).as_posix())
        agent_name = str(normalized_file_reservation.get("agent", "unknown"))
        entries.append((agent_name, path_pattern))
    commit_message = _build_file_reservation_commit_message(entries)
    await _commit(archive.repo, archive.settings, commit_message, rel_paths)


async def write_file_reservation_record(archive: ProjectArchive, file_reservation: dict[str, object]) -> None:
    await write_file_reservation_records(archive, [file_reservation])


async def write_message_bundle(
    archive: ProjectArchive,
    message: dict[str, object],
    body_md: str,
    sender: str,
    recipients: Sequence[str],
    extra_paths: Sequence[str] | None = None,
    commit_text: str | None = None,
) -> None:
    timestamp_obj: Any = message.get("created") or message.get("created_ts")
    now: datetime
    timestamp_str: str  # Always define to avoid UnboundLocalError
    if isinstance(timestamp_obj, datetime):
        now = timestamp_obj
        timestamp_str = now.isoformat()
    elif isinstance(timestamp_obj, str) and timestamp_obj.strip():
        timestamp_str = timestamp_obj.strip()
        # Handle Z-suffixed timestamps (ISO 8601 UTC indicator)
        parse_str = timestamp_str
        if parse_str.endswith("Z"):
            parse_str = parse_str[:-1] + "+00:00"
        try:
            now = datetime.fromisoformat(parse_str)
        except ValueError:
            now = datetime.now(timezone.utc)
            timestamp_str = now.isoformat()
    else:
        now = datetime.now(timezone.utc)
        timestamp_str = now.isoformat()

    if now.tzinfo is None or now.tzinfo.utcoffset(now) is None:
        # Treat naive timestamps as UTC (matches SQLite naive-UTC convention)
        now = now.replace(tzinfo=timezone.utc)
    y_dir = now.strftime("%Y")
    m_dir = now.strftime("%m")

    canonical_dir = archive.root / "messages" / y_dir / m_dir
    outbox_dir = archive.root / "agents" / sender / "outbox" / y_dir / m_dir
    inbox_dirs = [archive.root / "agents" / r / "inbox" / y_dir / m_dir for r in recipients]

    rel_paths: list[str] = []

    await _to_thread(canonical_dir.mkdir, parents=True, exist_ok=True)
    await _to_thread(outbox_dir.mkdir, parents=True, exist_ok=True)
    for path in inbox_dirs:
        await _to_thread(path.mkdir, parents=True, exist_ok=True)

    frontmatter = json.dumps(message, indent=2, sort_keys=True)
    content = f"---json\n{frontmatter}\n---\n\n{body_md.strip()}\n"

    # Descriptive, ISO-prefixed filename: <ISO>__<subject-slug>__<id>.md
    created_iso = now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H-%M-%SZ")
    subject_value = str(message.get("subject", "")).strip() or "message"
    subject_slug = _SUBJECT_SLUG_RE.sub("-", subject_value).strip("-_").lower()[:80] or "message"
    id_suffix = str(message.get("id", ""))
    filename = (
        f"{created_iso}__{subject_slug}__{id_suffix}.md"
        if id_suffix
        else f"{created_iso}__{subject_slug}.md"
    )
    canonical_path = canonical_dir / filename
    await _write_text(canonical_path, content)
    rel_paths.append(canonical_path.relative_to(archive.repo_root).as_posix())

    outbox_path = outbox_dir / filename
    await _write_text(outbox_path, content)
    rel_paths.append(outbox_path.relative_to(archive.repo_root).as_posix())

    for inbox_dir in inbox_dirs:
        inbox_path = inbox_dir / filename
        await _write_text(inbox_path, content)
        rel_paths.append(inbox_path.relative_to(archive.repo_root).as_posix())

    # Update thread-level digest for human review if thread_id present
    thread_id_obj = message.get("thread_id")
    if isinstance(thread_id_obj, str) and thread_id_obj.strip():
        canonical_rel = canonical_path.relative_to(archive.repo_root).as_posix()
        digest_rel = await _update_thread_digest(
            archive,
            thread_id_obj.strip(),
            {
                "from": sender,
                "to": list(recipients),
                "subject": message.get("subject", "") or "",
                "created": timestamp_str,
            },
            body_md,
            canonical_rel,
        )
        if digest_rel:
            rel_paths.append(digest_rel)

    if extra_paths:
        rel_paths.extend(extra_paths)
    thread_key = message.get("thread_id") or message.get("id")
    if commit_text:
        commit_message = commit_text if commit_text.endswith("\n") else f"{commit_text}\n"
    else:
        commit_subject = f"mail: {sender} -> {', '.join(recipients)} | {message.get('subject', '')}"
        # Enriched commit body mirroring console logs
        commit_body_lines = [
            "TOOL: send_message",
            f"Agent: {sender}",
            f"Project: {message.get('project', '')}",
            f"Started: {timestamp_str}",
            "Status: SUCCESS",
            f"Thread: {thread_key}",
        ]
        commit_message = commit_subject + "\n\n" + "\n".join(commit_body_lines) + "\n"
    await _commit(archive.repo, archive.settings, commit_message, rel_paths)


async def _update_thread_digest(
    archive: ProjectArchive,
    thread_id: str,
    meta: dict[str, object],
    body_md: str,
    canonical_rel_path: str,
) -> str | None:
    """
    Append a compact entry to a thread-level digest file for human review.

    The digest lives at messages/threads/{thread_id}.md and contains an
    append-only sequence of sections linking to canonical messages.
    """
    if not validate_thread_id_format(thread_id):
        raise ValueError(
            "Invalid thread_id: must start with an alphanumeric character and contain only "
            "letters, numbers, '.', '_', or '-' (max 128)."
        )
    digest_dir = archive.root / "messages" / "threads"
    await _to_thread(digest_dir.mkdir, parents=True, exist_ok=True)
    digest_path = digest_dir / f"{thread_id}.md"

    # Ensure recipients list is typed as list[str] for join()
    to_value = meta.get("to")
    if isinstance(to_value, (list, tuple)):
        recipients_list: list[str] = [str(v) for v in to_value]
    elif isinstance(to_value, str):
        recipients_list = [to_value]
    else:
        recipients_list = []
    header = (
        f"## {meta.get('created', '')} — {meta.get('from', '')} → {', '.join(recipients_list)}\n\n"
    )
    link_line = f"[View canonical]({canonical_rel_path})\n\n"
    subject = str(meta.get("subject", "")).strip()
    subject_line = f"### {subject}\n\n" if subject else ""

    # Truncate body to a preview to keep digest readable
    preview = body_md.strip()
    if len(preview) > 1200:
        preview = preview[:1200].rstrip() + "\n..."

    entry = subject_line + header + link_line + preview + "\n\n---\n\n"

    # Append atomically
    def _append() -> None:
        mode = "a" if digest_path.exists() else "w"
        with digest_path.open(mode, encoding="utf-8") as f:
            if mode == "w":
                f.write(f"# Thread {thread_id}\n\n")
            f.write(entry)

    lock_path = digest_path.with_suffix(f"{digest_path.suffix}.lock")
    async with AsyncFileLock(lock_path):
        await _to_thread(_append)
    return digest_path.relative_to(archive.repo_root).as_posix()


def _resolve_archive_relative_path(archive: ProjectArchive, raw_path: str) -> Path:
    """Resolve a relative path safely inside the project archive root.

    Rejects directory traversal and ensures the resolved path stays within
    the project's archive root (defense-in-depth against symlink escapes).
    """
    normalized = (raw_path or "").strip().replace("\\", "/")
    if (
        not normalized
        or normalized.startswith("/")
        or normalized.startswith("..")
        or "/../" in normalized
        or normalized.endswith("/..")
        or normalized == ".."
    ):
        raise ValueError("Invalid path: directory traversal not allowed")

    safe_rel = normalized.lstrip("/")
    root = archive.root.resolve()
    candidate = (archive.root / safe_rel).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise ValueError("Invalid path: directory traversal not allowed") from exc
    return candidate


async def process_attachments(
    archive: ProjectArchive,
    body_md: str,
    attachment_paths: Iterable[str] | None,
    convert_markdown: bool,
    *,
    embed_policy: str = "auto",
) -> tuple[str, list[dict[str, object]], list[str]]:
    attachments_meta: list[dict[str, object]] = []
    commit_paths: list[str] = []
    updated_body = body_md
    # Respect explicit convert_markdown decision; embed_policy ("inline"/"file") forces conversion
    should_convert = convert_markdown or embed_policy in {"inline", "file"}
    if should_convert:
        updated_body = await _convert_markdown_images(
            archive, body_md, attachments_meta, commit_paths, embed_policy=embed_policy
        )
    else:
        # Even when not converting, surface inline data-uri images in attachments meta for visibility
        if "data:image" in body_md:
            for m in _IMAGE_PATTERN.finditer(body_md):
                raw_path = m.group("path")
                if raw_path.startswith("data:"):
                    try:
                        header = raw_path.split(",", 1)[0]
                        media_type = "image/webp"
                        if ";" in header:
                            mt = header[5:].split(";", 1)[0]
                            if mt:
                                media_type = mt
                        attachments_meta.append({"type": "inline", "media_type": media_type})
                    except Exception:
                        attachments_meta.append({"type": "inline"})
    if attachment_paths:
        for path in attachment_paths:
            p = Path(path)
            if p.is_absolute():
                if not archive.settings.storage.allow_absolute_attachment_paths:
                    raise ValueError(
                        "Absolute attachment paths are disabled. Set ALLOW_ABSOLUTE_ATTACHMENT_PATHS=true to enable."
                    )
                resolved = p.expanduser().resolve()
            else:
                resolved = _resolve_archive_relative_path(archive, path)
            meta, rel_path = await _store_image(archive, resolved, embed_policy=embed_policy)
            attachments_meta.append(meta)
            if rel_path:
                commit_paths.append(rel_path)
    return updated_body, attachments_meta, commit_paths


async def _convert_markdown_images(
    archive: ProjectArchive,
    body_md: str,
    meta: list[dict[str, object]],
    commit_paths: list[str],
    *,
    embed_policy: str = "auto",
) -> str:
    matches = list(_IMAGE_PATTERN.finditer(body_md))
    if not matches:
        return body_md
    result_parts: list[str] = []
    last_idx = 0
    for match in matches:
        path_start, path_end = match.span("path")
        result_parts.append(body_md[last_idx:path_start])
        raw_path = match.group("path")
        normalized_path = raw_path.strip()
        if raw_path.startswith("data:"):
            # Preserve inline data URI and record minimal metadata so callers can assert inline behavior
            try:
                header = normalized_path.split(",", 1)[0]
                media_type = "image/webp"
                if ";" in header:
                    mt = header[5:].split(";", 1)[0]
                    if mt:
                        media_type = mt
                meta.append({
                    "type": "inline",
                    "media_type": media_type,
                })
            except Exception:
                meta.append({"type": "inline"})
            result_parts.append(raw_path)
            last_idx = path_end
            continue
        file_path = Path(normalized_path)
        if file_path.is_absolute():
            if not archive.settings.storage.allow_absolute_attachment_paths:
                result_parts.append(raw_path)
                last_idx = path_end
                continue
            file_path = file_path.expanduser().resolve()
        else:
            try:
                file_path = _resolve_archive_relative_path(archive, normalized_path)
            except ValueError:
                result_parts.append(raw_path)
                last_idx = path_end
                continue
        if not file_path.is_file():
            result_parts.append(raw_path)
            last_idx = path_end
            continue
        attachment_meta, rel_path = await _store_image(archive, file_path, embed_policy=embed_policy)
        replacement_value: str
        if attachment_meta["type"] == "inline":
            replacement_value = f"data:image/webp;base64,{attachment_meta['data_base64']}"
        else:
            replacement_value = str(attachment_meta["path"])
        leading_ws_len = len(raw_path) - len(raw_path.lstrip())
        trailing_ws_len = len(raw_path) - len(raw_path.rstrip())
        leading_ws = raw_path[:leading_ws_len] if leading_ws_len else ""
        trailing_ws = raw_path[len(raw_path) - trailing_ws_len :] if trailing_ws_len else ""
        result_parts.append(f"{leading_ws}{replacement_value}{trailing_ws}")
        meta.append(attachment_meta)
        if rel_path:
            commit_paths.append(rel_path)
        last_idx = path_end
    result_parts.append(body_md[last_idx:])
    return "".join(result_parts)


async def _store_image(archive: ProjectArchive, path: Path, *, embed_policy: str = "auto") -> tuple[dict[str, object], str | None]:
    data = await _to_thread(path.read_bytes)

    # Open image and convert, properly closing the original to prevent file handle leaks
    def _open_and_convert(p: Path) -> Image.Image:
        with Image.open(p) as pil:
            return pil.convert("RGBA" if pil.mode in ("LA", "RGBA") else "RGB")

    img = await _to_thread(_open_and_convert, path)
    try:
        width, height = img.size
        buffer_path = archive.attachments_dir
        await _to_thread(buffer_path.mkdir, parents=True, exist_ok=True)
        digest = hashlib.sha1(data).hexdigest()
        target_dir = buffer_path / digest[:2]
        await _to_thread(target_dir.mkdir, parents=True, exist_ok=True)
        target_path = target_dir / f"{digest}.webp"
        # Optionally store original alongside (in originals/)
        original_rel: str | None = None
        if archive.settings.storage.keep_original_images:
            originals_dir = archive.root / "attachments" / "originals" / digest[:2]
            await _to_thread(originals_dir.mkdir, parents=True, exist_ok=True)
            orig_ext = path.suffix.lower().lstrip(".") or "bin"
            orig_path = originals_dir / f"{digest}.{orig_ext}"
            if not orig_path.exists():
                await _to_thread(orig_path.write_bytes, data)
            original_rel = orig_path.relative_to(archive.repo_root).as_posix()
        if not target_path.exists():
            await _save_webp(img, target_path)
        new_bytes = await _to_thread(target_path.read_bytes)
        rel_path = target_path.relative_to(archive.repo_root).as_posix()
        # Update per-attachment manifest with metadata
        try:
            manifest_dir = archive.root / "attachments" / "_manifests"
            await _to_thread(manifest_dir.mkdir, parents=True, exist_ok=True)
            manifest_path = manifest_dir / f"{digest}.json"
            manifest_payload = {
                "sha1": digest,
                "webp_path": rel_path,
                "bytes_webp": len(new_bytes),
                "width": width,
                "height": height,
                "original_path": original_rel,
                "bytes_original": len(data),
                "original_ext": path.suffix.lower(),
            }
            await _write_json(manifest_path, manifest_payload)
            await _append_attachment_audit(
                archive,
                digest,
                {
                    "event": "stored",
                    "ts": datetime.now(timezone.utc).isoformat(),
                    "webp_path": rel_path,
                    "bytes_webp": len(new_bytes),
                    "original_path": original_rel,
                    "bytes_original": len(data),
                    "ext": path.suffix.lower(),
                },
            )
        except Exception:
            pass

        should_inline = False
        if embed_policy == "inline":
            should_inline = True
        elif embed_policy == "file":
            should_inline = False
        else:
            should_inline = len(new_bytes) <= archive.settings.storage.inline_image_max_bytes
        if should_inline:
            encoded = base64.b64encode(new_bytes).decode("ascii")
            return {
                "type": "inline",
                "media_type": "image/webp",
                "bytes": len(new_bytes),
                "width": width,
                "height": height,
                "sha1": digest,
                "data_base64": encoded,
            }, rel_path
        meta: dict[str, object] = {
            "type": "file",
            "media_type": "image/webp",
            "bytes": len(new_bytes),
            "path": rel_path,
            "width": width,
            "height": height,
            "sha1": digest,
        }
        if original_rel:
            meta["original_path"] = original_rel
        return meta, rel_path
    finally:
        # Close the converted image to prevent file handle leaks
        img.close()


async def _save_webp(img: Image.Image, path: Path) -> None:
    await _to_thread(img.save, path, format="WEBP", method=6, quality=80)


async def _write_text(path: Path, content: str) -> None:
    await _to_thread(path.parent.mkdir, parents=True, exist_ok=True)
    await _to_thread(path.write_text, content, encoding="utf-8")


async def _write_json(path: Path, payload: dict[str, object]) -> None:
    content = json.dumps(payload, indent=2, sort_keys=True)
    await _write_text(path, content + "\n")


async def _append_attachment_audit(archive: ProjectArchive, sha1: str, event: dict[str, object]) -> None:
    """Append a single JSON line audit record for an attachment digest.

    Creates attachments/_audit/<sha1>.log if missing. Best-effort; failures are ignored.
    """
    try:
        audit_dir = archive.root / "attachments" / "_audit"
        await _to_thread(audit_dir.mkdir, parents=True, exist_ok=True)
        audit_path = audit_dir / f"{sha1}.log"

        def _append_line() -> None:
            line = json.dumps(event, sort_keys=True)
            with audit_path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")

        await _to_thread(_append_line)
    except Exception:
        pass


def _commit_lock_path(repo_root: Path, rel_paths: Sequence[str]) -> Path:
    """Derive the commit lock path based on project-scoped rel_paths."""
    if not rel_paths:
        return repo_root / ".commit.lock"

    project_slug: str | None = None
    for rel_path in rel_paths:
        parts = PurePosixPath(rel_path).parts
        if len(parts) < 2 or parts[0] != "projects":
            project_slug = None
            break
        slug = parts[1]
        if project_slug is None:
            project_slug = slug
        elif project_slug != slug:
            project_slug = None
            break

    if project_slug:
        return repo_root / "projects" / project_slug / ".commit.lock"
    return repo_root / ".commit.lock"


def _is_git_index_lock_error(exc: BaseException) -> bool:
    """Check if exception is a git index.lock contention error.

    Git uses .git/index.lock for atomic index operations. When multiple
    processes/threads try to modify the index concurrently, the second one
    gets FileExistsError (errno 17) or an OSError wrapping it.
    """
    # Direct FileExistsError
    if isinstance(exc, FileExistsError) and exc.errno == 17:
        return True
    # OSError wrapping FileExistsError from gitdb.util.LockedFD
    if isinstance(exc, OSError):
        err_str = str(exc).lower()
        if "index.lock" in err_str or "lock at" in err_str:
            return True
        # Check __cause__ chain
        cause = exc.__cause__
        if cause is not None and _is_git_index_lock_error(cause):
            return True
    return False


def _try_clean_stale_git_lock(repo_root: Path, max_age_seconds: float = 300.0) -> bool:
    """Attempt to remove a stale .git/index.lock file.

    Returns True if a stale lock was removed, False otherwise.
    Only removes locks older than max_age_seconds to avoid removing active locks.
    """
    lock_path = repo_root / ".git" / "index.lock"
    if not lock_path.exists():
        return False
    try:
        mtime = lock_path.stat().st_mtime
        age = time.time() - mtime
        if age > max_age_seconds:
            lock_path.unlink(missing_ok=True)
            return True
    except Exception:
        pass
    return False


class GitIndexLockError(Exception):
    """Raised when git index.lock contention cannot be resolved after retries."""

    def __init__(self, message: str, lock_path: Path, attempts: int):
        super().__init__(message)
        self.lock_path = lock_path
        self.attempts = attempts


def _is_missing_archive_path(error: Exception, rel_paths: Sequence[str]) -> bool:
    if isinstance(error, FileNotFoundError):
        return True
    # Windows stages with native git add. GitPython requests C-locale output;
    # only its missing pathspec diagnostic warrants splitting the batch.
    return (
        sys.platform == "win32"
        and isinstance(error, GitCommandError)
        and error.status == 128
        and error.command[1:3] == ["add", "--"]
        and any(f"fatal: pathspec '{path}' did not match any files" in error.stderr for path in rel_paths)
    )


def _native_archive_git(repo: Repo, command: str, *args: str, **kwargs: Any) -> Any:
    """Use the selected Git binary, preserving the existing index-lock retry."""
    try:
        return getattr(repo.git, command)(*args, **kwargs)
    except GitCommandError as exc:
        if "index.lock" in (exc.stderr or "").lower():
            # Native Git reports lock contention through stderr rather than
            # GitPython's OSError. Feed only that case into the same retry loop.
            import errno

            raise FileExistsError(errno.EEXIST, "Git index.lock contention") from exc
        raise


def _commit_archive_index(repo: Repo, message_file: Any) -> None:
    """Commit the index as it is, without looking at the files of the archive.

    ``git commit`` first compares every tracked file with the index. An archive
    keeps each message as a file, so that check grows with its whole history,
    while the paths of this commit were staged just before.
    """
    def git(command: str, *args: str, **kwargs: Any) -> str:
        # One-command override; do not change repo/user config or run hooks.
        repo.git(c=["core.hooksPath=/dev/null"])
        return _native_archive_git(repo, command, *args, **kwargs)

    parent = repo.head.commit.hexsha if repo.head.is_valid() else ""
    sha = git("commit_tree", git("write_tree"), *(("-p", parent) if parent else ()), istream=message_file)
    # The old value keeps a commit made in between; an unborn branch has none.
    git("update_ref", "-m", "commit", "HEAD", sha, parent or "0" * len(sha))


def _stage_archive_bytes(repo: Repo, rel_paths: Sequence[str]) -> None:
    """Stage raw audit bytes without ignore, clean, or newline conversion."""
    root = Path(repo.working_tree_dir)
    files: list[tuple[str, int]] = []

    def add_file(path: Path) -> None:
        mode = path.lstat().st_mode
        index_mode = 0o120000 if stat.S_ISLNK(mode) else (0o100755 if mode & stat.S_IXUSR else 0o100644)
        files.append((os.path.relpath(path, root), index_mode))

    def walk_error(error: OSError) -> None:
        raise error

    for relative in rel_paths:
        path = root / relative
        mode = path.lstat().st_mode  # Explicit missing paths must fail.
        if stat.S_ISDIR(mode):
            for directory, dirs, names in os.walk(path, onerror=walk_error):
                # The archive's Git administration is not audit content.
                dirs[:] = [name for name in dirs if name != ".git"]
                for name in names:
                    add_file(Path(directory) / name)
        else:
            add_file(path)

    if not files:
        return
    with tempfile.TemporaryFile() as index_info:
        regular = [(path, mode) for path, mode in files if mode != 0o120000]
        # Bound argv size for heal batches; no index entries are loaded in Python.
        for start in range(0, len(regular), 64):
            batch = regular[start:start + 64]
            hashes = _native_archive_git(repo, "hash_object", "-w", "--no-filters", "--",
                                         *(path for path, _ in batch)).splitlines()
            for (path, mode), sha in zip(batch, hashes, strict=True):
                index_info.write(f"{mode:o} {sha}\t".encode("ascii") + os.fsencode(path) + b"\0")
        for path, mode in files:
            if mode != 0o120000:
                continue
            # hash-object on a path follows a symlink; its blob must instead
            # contain the link text, just like IndexFile._store_path.
            with tempfile.TemporaryFile() as link_text:
                link_text.write(os.fsencode(os.readlink(root / path)))
                link_text.seek(0)
                sha = _native_archive_git(repo, "hash_object", "-w", "--no-filters", "--stdin",
                                           istream=link_text).strip()
            index_info.write(f"{mode:o} {sha}\t".encode("ascii") + os.fsencode(path) + b"\0")
        index_info.seek(0)
        _native_archive_git(repo, "update_index", "--add", "--replace", "-z", "--index-info",
                            istream=index_info)


async def _commit_direct(
    repo_root: Path,
    settings: Settings,
    message: str,
    rel_paths: Sequence[str],
) -> None:
    """Perform a git commit directly without queue batching.

    This is the core commit implementation used by both the commit queue
    and direct commits. It handles:
    - Git index.lock contention with exponential backoff
    - Stale lock cleanup
    - EMFILE recovery
    - Trailer injection for agent/thread metadata

    Args:
        repo_root: Path to the git repository root
        settings: Application settings
        message: Commit message
        rel_paths: Relative paths to add and commit
    """
    import errno

    if not rel_paths:
        return

    actor = Actor(settings.storage.git_author_name, settings.storage.git_author_email)
    # GitPython can stage long paths through Git, but its pure-Python ref
    # creation fails when the repository itself uses the extended namespace.
    # Keep filesystem locks extended while presenting the same repository with
    # conventional spelling to GitPython.
    git_repo_root = _windows_git_path(repo_root)
    repo = Repo(str(git_repo_root))
    attempt_repo = repo  # May diverge from `repo` during EMFILE recovery

    def _perform_commit(target_repo: Repo) -> None:
        # GitPython's index helpers temporarily call process-global os.chdir().
        # Async commits can otherwise overlap across worker threads and restore
        # the wrong cwd even when they target different repositories.
        with _GITPYTHON_INDEX_OPERATION_LOCK:
            # Older Linux Git may ignore core.hooksPath or maintenance.auto.
            # Keep the previous path there so hooks cannot run twice.
            native = sys.platform == "darwin" or (
                sys.platform == "linux" and target_repo.git.version_info >= (2, 30)
            )
            if native:
                _stage_archive_bytes(target_repo, rel_paths)
            elif sys.platform == "win32":
                # GitPython's IndexFile.add() calls os.lstat() on each relative
                # path before invoking Git. That call still hits MAX_PATH on
                # native Windows. Git itself supports these paths once the
                # repository-local core.longpaths option is enabled.
                target_repo.git.add("--", *rel_paths)
            else:
                target_repo.index.add(rel_paths)
            if target_repo.is_dirty(index=True, working_tree=True):
                # Append commit trailers with Agent and optional Thread if present in message text
                trailers: list[str] = []
                # Extract simple Agent/Thread heuristics from the message subject line
                # Expected message formats include:
                #   mail: <Agent> -> ... | <Subject>
                #   file_reservation: <Agent> ...
                try:
                    # Avoid duplicating trailers if already embedded
                    lower_msg = message.lower()
                    have_agent_line = "\nagent:" in lower_msg
                    if message.startswith("mail: ") and not have_agent_line:
                        head = message[len("mail: ") :]
                        agent_part = head.split("->", 1)[0].strip()
                        if agent_part:
                            trailers.append(f"Agent: {agent_part}")
                    elif message.startswith("file_reservation: ") and not have_agent_line:
                        head = message[len("file_reservation: ") :]
                        agent_part = head.split(" ", 1)[0].strip()
                        if agent_part:
                            trailers.append(f"Agent: {agent_part}")
                except Exception:
                    pass
                final_message = message
                if trailers:
                    final_message = message + "\n\n" + "\n".join(trailers) + "\n"
                if native:
                    # Match IndexFile.commit's three hooks and failure semantics:
                    # native Git otherwise adds prepare-commit-msg and ignores
                    # a failed post-commit. These helpers never read index entries.
                    index = target_repo.index
                    run_commit_hook("pre-commit", index)
                    index._write_commit_editmsg(final_message)
                    run_commit_hook("commit-msg", index, index._commit_editmsg_filepath())
                    final_message = index._read_commit_editmsg()
                    index._remove_commit_editmsg()
                    # Pass message bytes through stdin, never argv. Verbatim
                    # cleanup retains whitespace and existing trailer bytes.
                    with tempfile.TemporaryFile() as message_file:
                        message_file.write(final_message.encode("utf-8"))
                        message_file.seek(0)
                        with target_repo.git.custom_environment(
                            GIT_AUTHOR_NAME=actor.name, GIT_AUTHOR_EMAIL=actor.email,
                            GIT_COMMITTER_NAME=actor.name, GIT_COMMITTER_EMAIL=actor.email,
                        ):
                            _commit_archive_index(target_repo, message_file)
                    run_commit_hook("post-commit", index)
                else:
                    target_repo.index.commit(final_message, author=actor, committer=actor)

    commit_lock_path = _commit_lock_path(repo_root, rel_paths)
    await _to_thread(commit_lock_path.parent.mkdir, parents=True, exist_ok=True)

    try:
        async with AsyncFileLock(commit_lock_path):
            attempt_repo = repo
            # Maximum retries for git index.lock contention (happens with concurrent agents)
            max_index_lock_retries = 5
            index_lock_attempts = 0
            last_index_lock_exc: OSError | None = None
            did_last_resort_clean = False

            # +2 to allow: normal retries + 1 potential EMFILE recovery + 1 last resort after stale lock clean
            for attempt in range(max(2, max_index_lock_retries + 2)):
                try:
                    commit_task = asyncio.create_task(_to_thread(_perform_commit, attempt_repo))
                    # Native Git keeps running after the awaiting task is cancelled.
                    await _wait_for_cleanup(commit_task)
                    break
                except OSError as exc:
                    # Handle EMFILE (too many open files)
                    if exc.errno == errno.EMFILE and attempt < 1:
                        # Low ulimit environments (e.g., macOS CI) can hit EMFILE when spawning git subprocesses.
                        # Best-effort recovery: free cached repos, GC stray Repo handles, and retry with a fresh Repo.
                        with contextlib.suppress(Exception):
                            clear_repo_cache()
                        with contextlib.suppress(Exception):
                            import gc

                            gc.collect()
                        await asyncio.sleep(0.05)
                        with contextlib.suppress(Exception):
                            attempt_repo.close()
                        attempt_repo = Repo(str(git_repo_root))
                        continue

                    # Handle git index.lock contention (concurrent git operations)
                    if _is_git_index_lock_error(exc):
                        index_lock_attempts += 1
                        last_index_lock_exc = exc

                        if index_lock_attempts > max_index_lock_retries:
                            # Already exhausted normal retries
                            if not did_last_resort_clean:
                                # Try cleaning stale lock as last resort (lower threshold: 60s instead of 5min)
                                cleaned = _try_clean_stale_git_lock(repo_root, max_age_seconds=60.0)
                                if cleaned:
                                    did_last_resort_clean = True
                                    continue  # Try one more time after cleaning
                            # Give up with a helpful error
                            lock_path = repo_root / ".git" / "index.lock"
                            raise GitIndexLockError(
                                f"Git index.lock contention after {index_lock_attempts} retries. "
                                f"Another git operation may be in progress. "
                                f"If this persists, manually remove: {lock_path}",
                                lock_path=lock_path,
                                attempts=index_lock_attempts,
                            ) from exc

                        # Exponential backoff: 0.1s, 0.2s, 0.4s, 0.8s, 1.6s
                        # (index_lock_attempts is 1-indexed here, so 2^0=1 -> 0.1s first)
                        delay = 0.1 * (2 ** (index_lock_attempts - 1))
                        await asyncio.sleep(delay)

                        # Try cleaning stale lock (only if older than 5 minutes)
                        with contextlib.suppress(Exception):
                            _try_clean_stale_git_lock(repo_root, max_age_seconds=300.0)
                        continue

                    # Other OSError - re-raise
                    raise
            else:
                # Loop exhausted without break - should only happen for unexpected error patterns
                if last_index_lock_exc is not None:
                    lock_path = repo_root / ".git" / "index.lock"
                    raise GitIndexLockError(
                        f"Git index.lock contention after {index_lock_attempts} retries. "
                        f"Another git operation may be in progress. "
                        f"If this persists, manually remove: {lock_path}",
                        lock_path=lock_path,
                        attempts=index_lock_attempts,
                    ) from last_index_lock_exc
                raise RuntimeError("git commit failed after recovery attempts")

            if attempt_repo is not repo:
                with contextlib.suppress(Exception):
                    attempt_repo.close()
    finally:
        # Always close the repo we opened, even if an exception occurred.
        # This prevents file descriptor leaks when exceptions are thrown
        # between Repo() creation and the previous (non-finally) close.
        #
        # Also close attempt_repo if EMFILE recovery created a separate handle.
        # Without this, a non-OSError exception after EMFILE recovery would leak
        # the replacement repo (the original is already closed by recovery).
        if attempt_repo is not repo:
            with contextlib.suppress(Exception):
                attempt_repo.close()
        with contextlib.suppress(Exception):
            repo.close()


async def _commit(
    repo: Repo,
    settings: Settings,
    message: str,
    rel_paths: Sequence[str],
    *,
    use_queue: bool = True,
) -> None:
    """Commit changes to a git repository.

    This is the main entry point for committing changes. It wraps _commit_direct
    and optionally uses the commit queue for batching under high load.

    Args:
        repo: Git repository object
        settings: Application settings
        message: Commit message
        rel_paths: Relative paths to add and commit
        use_queue: If True, use commit queue for potential batching (default True)
    """
    if not rel_paths:
        return

    working_tree = repo.working_tree_dir
    if working_tree is None:
        raise ValueError("Repository has no working tree directory")
    repo_root = _windows_extended_path(Path(working_tree).resolve())

    # commit_async defers the audit-trail commit off the request path; the
    # archive files themselves are already on disk at this point.
    wait = not settings.storage.commit_async

    if use_queue:
        # Use commit queue for batching under high load
        queue = await _get_commit_queue()
        try:
            await queue.enqueue(repo_root, settings, message, rel_paths, wait=wait)
        except _CommitQueueUnavailable:
            if wait:
                raise
            # Audit files already exist. Let startup repair them without
            # making a completed asynchronous archive write look like a failure.
            _logger.warning("commit_async.deferred_until_startup")
    elif wait:
        # Direct commit without queue
        await _commit_direct(repo_root, settings, message, rel_paths)
    else:
        _spawn_background_commit(repo_root, settings, message, rel_paths)


def _is_archive_lock_artifact(relative_path: str) -> bool:
    """Return whether a dirty path is transient lock state, not audit data."""

    name = PurePosixPath(relative_path).name
    return name.endswith(".lock") or name.endswith(".lock.owner.json")


def _find_uncommitted_archive_paths(root: Path) -> list[str]:
    """Find new or modified archive files left outside the current commit."""

    repo = Repo(str(_windows_git_path(root)))
    try:
        # Git status normally refreshes stat data in .git/index. Startup heal
        # must be read-only when there is nothing to recover, so suppress those
        # optional index writes while asking for NUL-delimited porcelain output.
        with repo.git.custom_environment(GIT_OPTIONAL_LOCKS="0"):
            output = repo.git.status(
                "--porcelain=v1",
                "-z",
                "--untracked-files=all",
            )
        paths: set[str] = set()
        records = output.split("\0")
        index = 0
        while index < len(records):
            record = records[index]
            index += 1
            if not record:
                continue
            status = record[:2]
            candidate = record[3:]
            if ("R" in status or "C" in status) and index < len(records):
                # In -z mode the destination is in this record and the source
                # is the next NUL-delimited field; only the destination needs
                # staging for recovery.
                index += 1
            if candidate and (root / candidate).exists():
                paths.add(candidate)
        return sorted(path for path in paths if not _is_archive_lock_artifact(path))
    finally:
        repo.close()


def _archive_gc_due(root: Path, *, now: float | None = None) -> bool:
    """Rate-limit Git's own auto-gc threshold check to once per day."""

    marker = root / ".git" / _ARCHIVE_GC_MARKER_NAME
    try:
        last_check = marker.stat().st_mtime
    except FileNotFoundError:
        return True
    current = time.time() if now is None else now
    return current - last_check >= _ARCHIVE_GC_INTERVAL_SECONDS


def _gc_failure_reason(exc: Exception) -> str:
    # Git stderr can include arbitrary hook output, paths and credentials.
    # Emit only known diagnostic fragments, never the command or raw stderr.
    if isinstance(exc, OSError) and exc.errno is not None:
        return errno.errorcode.get(exc.errno, "os_error")
    if not isinstance(exc, GitCommandError):
        return "maintenance_error"
    error = str(exc.stderr or "").lower()
    for fragment, reason in (
        ("permission denied", "permission_denied"),
        ("no space left", "disk_full"),
        ("read-only file system", "read_only"),
        ("cannot allocate memory", "out_of_memory"),
        ("out of memory", "out_of_memory"),
        ("died of signal 9", "killed"),
        ("too many open files", "too_many_open_files"),
        (".lock': file exists", "lock_conflict"),
        ("corrupt", "corrupt_object"),
        ("bad object", "bad_object"),
        ("cannot lock ref", "lock_conflict"),
        ("another git process", "lock_conflict"),
        ("gc.log", "gc_log"),
        ("too many unreachable loose objects", "unreachable_objects"),
        ("failed to run repack", "repack_failed"),
    ):
        if fragment in error:
            return reason
    return "git_error"


def _gc_diagnostic(root: Path, exc: Exception) -> str:
    status = exc.status if isinstance(exc, GitCommandError) else None
    details = [
        f"type={type(exc).__name__}", f"reason={_gc_failure_reason(exc)}",
        f"returncode={status if isinstance(status, int) else 'unknown'}",
    ]
    for name in ("index.lock", "HEAD.lock", "packed-refs.lock", "gc.pid.lock", "gc.pid", "gc.log"):
        try:
            present = str((root / ".git" / name).exists())
        except OSError:
            present = "unknown"
        details.append(f"{name}={present}")
    return " ".join(details)


def _run_archive_gc_auto(root: Path) -> None:
    """Run Git's threshold-gated gc synchronously, without detaching."""

    git_root = _windows_git_path(root)
    with Repo(str(git_root)) as repo:
        # --auto delegates the expensive-run decision to Git's object-count
        # thresholds. The config form works on older macOS Git versions
        # that do not expose gc's newer --no-detach command-line flag.
        repo.git.execute(
            [
                "git",
                "-C",
                str(git_root),
                "-c",
                "gc.autoDetach=false",
                # Bound delta-search concurrency on memory-constrained hosts.
                "-c",
                "pack.threads=1",
                "gc",
                "--auto",
                "--quiet",
            ],
            env={"LC_ALL": "C"},
        )


def _record_archive_gc_check(root: Path) -> None:
    marker = root / ".git" / _ARCHIVE_GC_MARKER_NAME
    marker.write_text(datetime.now(timezone.utc).isoformat() + "\n", encoding="utf-8")


def _seed_archive_gc_marker(root: Path) -> None:
    try:
        with _archive_gc_lock(root).acquire(timeout=0):
            if not (root / ".git" / _ARCHIVE_GC_MARKER_NAME).exists():
                _record_archive_gc_check(root)
    except Timeout:
        # An actual startup GC check is already in progress. Let it record
        # success itself rather than seeding its marker during execution.
        pass


def _check_archive_gc(root: Path) -> dict[str, Any]:
    """Check, run and record GC under one archive-wide process lock."""

    summary: dict[str, Any] = {"gc_due": False, "gc_checked": False, "gc_error": None}
    try:
        # Avoid creating/touching a guard file on a normal, not-due startup.
        summary["gc_due"] = _archive_gc_due(root)
        if not summary["gc_due"]:
            return summary
        with _archive_gc_lock(root).acquire(timeout=0):
            # The marker may have changed after the fast-path check.
            summary["gc_due"] = _archive_gc_due(root)
            if summary["gc_due"]:
                try:
                    _run_archive_gc_auto(root)
                except GitCommandError as exc:
                    if _gc_failure_reason(exc) != "lock_conflict":
                        raise
                    # Only the daemon worker waits. Keep the GC guard, leave
                    # Git's locks alone and give a concurrent writer one turn.
                    _logger.warning("archive.gc_failed retry=1 %s", _gc_diagnostic(root, exc))
                    time.sleep(1)
                    _run_archive_gc_auto(root)
                _record_archive_gc_check(root)
                summary["gc_checked"] = True
    except Timeout:
        # Another process is performing the check. Do not wait for its GC or
        # start a second one; it owns the success marker.
        pass
    except Exception as exc:
        summary["gc_error"] = _gc_diagnostic(root, exc)
    return summary


def _heal_archive_lock_files(root: Path, summary: dict[str, Any], *, include_git: bool) -> None:
    # Scan the archive once. Repair locks first, then recheck each owner
    # against the current filesystem before treating it as orphaned.
    locks: list[Path] = []
    owners: list[Path] = []
    for directory, dirs, files in os.walk(root):
        if not include_git and Path(directory) == root / ".git":
            dirs.clear()
            continue
        for name in files + dirs:
            normalized = os.path.normcase(name)
            if normalized.endswith(".lock"):
                locks.append(Path(directory, name))
            elif normalized.endswith(".lock.owner.json"):
                owners.append(Path(directory, name))

    for lock_path in sorted(locks, key=str):
        summary["locks_scanned"] += 1
        try:
            lock = AsyncFileLock(lock_path, timeout_seconds=0.0, stale_timeout_seconds=0.0)
            removed = lock._cleanup_if_stale()
            if removed:
                summary["locks_removed"].append(str(lock_path))
        except FileNotFoundError:
            continue

    for metadata_path in sorted(owners, key=str):
        name = metadata_path.name
        if not name.endswith(".owner.json"):
            continue
        lock_candidate = metadata_path.parent / name[: -len(".owner.json")]
        if lock_candidate.exists():
            continue
        try:
            metadata_path.unlink()
            summary["metadata_removed"].append(str(metadata_path))
        except FileNotFoundError:
            continue
        except PermissionError:
            continue

def _heal_archive_lock_files_guarded(root: Path, summary: dict[str, Any]) -> None:
    # Preserve startup repair of crash-left Git locks, but never remove
    # them while another process holds the archive GC guard. Keep the guard
    # and cleanup in the same worker so cancellation cannot release it early.
    if (root / ".git").is_dir():
        try:
            with _archive_gc_lock(root).acquire(timeout=0):
                _heal_archive_lock_files(root, summary, include_git=True)
                return
        except Timeout:
            pass
        except OSError as exc:
            _logger.warning("archive.gc_guard_unavailable",
                            extra={"path": str(root), "error": str(exc)})
    _heal_archive_lock_files(root, summary, include_git=False)


async def heal_archive_locks(settings: Settings) -> dict[str, Any]:
    """Repair stale locks and commit uncommitted files before serving."""

    root = _windows_extended_path(
        Path(settings.storage.root).expanduser().resolve()
    )
    await _to_thread(root.mkdir, parents=True, exist_ok=True)
    summary: dict[str, Any] = {
        "locks_scanned": 0,
        "locks_removed": [],
        "metadata_removed": [],
        "recovered_paths": [],
        "recovery_error": None,
    }
    if not root.exists():
        return summary

    await _to_thread(_heal_archive_lock_files_guarded, root, summary)

    if not (root / ".git").is_dir():
        return summary

    # Startup recovery can commit before the first ensure_archive() call.
    # Configure the existing archive first, but continue if it is unavailable.
    def configure_existing() -> None:
        with Repo(str(_windows_git_path(root))) as repo:
            _disable_archive_auto_maintenance(root, repo)

    try:
        await _to_thread(configure_existing)
    except Exception as exc:
        _logger.warning("archive.maintenance_config_failed",
                        extra={"path": str(root), "error": str(exc)})

    try:
        recovered_paths = await _to_thread(_find_uncommitted_archive_paths, root)
        if recovered_paths:
            # Startup recovery is deliberately synchronous even when normal
            # request commits are async. The service does not accept work until
            # the prior run's on-disk audit files have reached Git history.
            await _commit_direct(
                root,
                settings,
                "chore: recover uncommitted archive files",
                recovered_paths,
            )
            summary["recovered_paths"] = recovered_paths
    except Exception as exc:
        summary["recovery_error"] = str(exc)

    return summary


def _run_archive_gc_in_daemon_thread(
    root: Path, loop: asyncio.AbstractEventLoop
) -> asyncio.Future[dict[str, Any]]:
    """Run the blocking GC check without tying process exit to its thread."""

    future: asyncio.Future[dict[str, Any]] = loop.create_future()

    def deliver(result: dict[str, Any] | None, error: BaseException | None) -> None:
        if future.done():
            return
        if error is not None:
            future.set_exception(error)
        else:
            future.set_result(result if result is not None else {})

    def worker() -> None:
        outcome: tuple[dict[str, Any] | None, BaseException | None]
        try:
            outcome = (_check_archive_gc(root), None)
        except BaseException as exc:
            outcome = (None, exc)
        try:
            loop.call_soon_threadsafe(deliver, *outcome)
        except RuntimeError:
            # The loop closed while the daemon thread was still working, so
            # the process is exiting. The OS releases the lock; without a
            # marker the next start simply retries after serving.
            return

    threading.Thread(
        target=worker, name="agentstack-archive-gc", daemon=True
    ).start()
    return future


async def run_archive_gc_maintenance(
    settings: Settings, *, interval_seconds: float | None = None
) -> None:
    """Check the archive GC off the startup path, then repeat daily.

    The check keeps its own archive-wide process lock and success marker, so
    an overlapping Mail process skips it. This coroutine is meant to run as a
    single background task for the server's lifetime. The GC runs in a daemon
    thread: cancelling this task does not wait for it, and a long GC cannot
    delay process exit. An interrupted GC leaves no marker, so the next start
    retries it after serving.
    """

    root = _windows_extended_path(
        Path(settings.storage.root).expanduser().resolve()
    )
    interval = _ARCHIVE_GC_INTERVAL_SECONDS if interval_seconds is None else interval_seconds
    while True:
        try:
            if (root / ".git").is_dir():
                summary = await _run_archive_gc_in_daemon_thread(
                    root, asyncio.get_running_loop()
                )
                if summary.get("gc_checked"):
                    _logger.info("archive.gc_checked", extra={"path": str(root)})
                elif summary.get("gc_error"):
                    _logger.warning(
                        "archive.gc_failed %s", summary["gc_error"],
                    )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Archive maintenance must never stop Mail from serving.
            _logger.warning("archive.gc_failed %s", _gc_diagnostic(root, exc))
        await asyncio.sleep(interval)


# ==================================================================================
# Git Archive Visualization & Analysis Helpers
# ==================================================================================


async def get_recent_commits(
    repo: Repo,
    limit: int = 50,
    project_slug: str | None = None,
    path_filter: str | None = None,
) -> list[dict[str, Any]]:
    """
    Get recent commits from the Git repository.

    Args:
        repo: GitPython Repo object
        limit: Maximum number of commits to return
        project_slug: Optional slug to filter commits for specific project
        path_filter: Optional path pattern to filter commits

    Returns:
        List of commit dicts with keys: sha, short_sha, author, email, date,
        relative_date, subject, body, files_changed, insertions, deletions
    """
    def _get_commits() -> list[dict[str, Any]]:
        commits = []
        path_spec = None

        if project_slug:
            path_spec = f"projects/{project_slug}"
        elif path_filter:
            path_spec = path_filter

        # Get commits, optionally filtered by path (explicit kwargs for better typing)
        if path_spec:
            iterator = repo.iter_commits(paths=[path_spec], max_count=limit)
        else:
            iterator = repo.iter_commits(max_count=limit)

        for commit in iterator:
            # Parse commit stats
            files_changed = len(commit.stats.files)
            insertions = commit.stats.total["insertions"]
            deletions = commit.stats.total["deletions"]

            # Calculate relative date
            commit_time = datetime.fromtimestamp(commit.authored_date, tz=timezone.utc)
            now = datetime.now(timezone.utc)
            delta = now - commit_time

            if delta.days > 30:
                relative_date = commit_time.strftime("%b %d, %Y")
            elif delta.days > 0:
                relative_date = f"{delta.days} day{'s' if delta.days != 1 else ''} ago"
            elif delta.seconds > 3600:
                hours = delta.seconds // 3600
                relative_date = f"{hours} hour{'s' if hours != 1 else ''} ago"
            elif delta.seconds > 60:
                minutes = delta.seconds // 60
                relative_date = f"{minutes} minute{'s' if minutes != 1 else ''} ago"
            else:
                relative_date = "just now"

            message_str = _ensure_str(commit.message)
            commits.append({
                "sha": commit.hexsha,
                "short_sha": commit.hexsha[:8],
                "author": commit.author.name,
                "email": commit.author.email,
                "date": commit_time.isoformat(),
                "relative_date": relative_date,
                "subject": message_str.split("\n")[0],
                "body": message_str,
                "files_changed": files_changed,
                "insertions": insertions,
                "deletions": deletions,
            })

        return commits

    result: list[dict[str, Any]] = await _to_thread(_get_commits)
    return result


async def get_commit_detail(
    repo: Repo, sha: str, max_diff_size: int = 5 * 1024 * 1024
) -> dict[str, Any]:
    """
    Get detailed information about a specific commit including full diff.

    Args:
        repo: GitPython Repo object
        sha: Commit SHA (full or abbreviated)
        max_diff_size: Maximum diff size in bytes (default 5MB)

    Returns:
        Dict with commit metadata and diff information
    """
    def _get_detail() -> dict[str, Any]:
        # Validate SHA format (basic check)
        if not sha or not (7 <= len(sha) <= 40) or not all(c in "0123456789abcdef" for c in sha.lower()):
            raise ValueError("Invalid commit SHA format")

        commit = repo.commit(sha)

        # Get parent for diff (use empty tree if initial commit)
        if commit.parents:
            parent = commit.parents[0]
            diffs = parent.diff(commit, create_patch=True)
        else:
            # Initial commit - diff against empty tree
            diffs = commit.diff(None, create_patch=True)

        # Build unified diff string
        diff_text = ""
        changed_files = []

        for diff in diffs:
            # File metadata
            a_path = diff.a_path or "/dev/null"
            b_path = diff.b_path or "/dev/null"

            # Change type
            if diff.new_file:
                change_type = "added"
            elif diff.deleted_file:
                change_type = "deleted"
            elif diff.renamed_file:
                change_type = "renamed"
            else:
                change_type = "modified"

            changed_files.append({
                "path": b_path if b_path != "/dev/null" else a_path,
                "change_type": change_type,
                "a_path": a_path,
                "b_path": b_path,
            })

            # Get diff text with size limit
            if diff.diff:
                diff_bytes = diff.diff
                if isinstance(diff_bytes, bytes):
                    decoded_diff = diff_bytes.decode("utf-8", errors="replace")
                else:
                    decoded_diff = str(diff_bytes)
                if len(diff_text) + len(decoded_diff) > max_diff_size:
                    diff_text += "\n\n[... Diff truncated - exceeds size limit ...]\n"
                    break
                diff_text += decoded_diff

        # Parse commit body into message and trailers
        message_str = _ensure_str(commit.message)
        lines = message_str.split("\n")
        subject = lines[0] if lines else ""

        # Find where trailers start (Git trailers are at end after blank line)
        # We scan backwards to find the trailer block
        body_lines: list[str] = []
        trailer_lines: list[str] = []

        rest_lines = lines[1:] if len(lines) > 1 else []
        if not rest_lines:
            body = ""
            body_lines = []
            trailer_lines = []
        else:
            # Find trailer block by scanning from end
            # Git trailers must be consecutive lines at the end
            # First, skip trailing blank lines to find last content
            end_idx = len(rest_lines) - 1
            while end_idx >= 0 and not rest_lines[end_idx].strip():
                end_idx -= 1

            # Now scan backwards collecting consecutive trailer-looking lines
            trailer_start_idx = end_idx + 1  # Default: no trailers
            for i in range(end_idx, -1, -1):
                line = rest_lines[i]
                # Trailers have format "Key: Value" with specific pattern
                if line.strip() and ": " in line and not line.startswith(" "):
                    # This looks like a trailer, keep going
                    trailer_start_idx = i
                else:
                    # Not a trailer (blank or other content), stop
                    break

            # Git spec: trailers must be separated from body by blank line
            # If we found trailers, verify there's a blank line before them
            if trailer_start_idx <= end_idx:  # We found some trailers
                if trailer_start_idx > 0:
                    # Check if line before trailers is blank
                    if rest_lines[trailer_start_idx - 1].strip():
                        # No blank line separator - these aren't trailers!
                        trailer_start_idx = end_idx + 1
                        trailer_lines = []
                    else:
                        # Valid trailers with blank separator
                        trailer_lines = rest_lines[trailer_start_idx:end_idx + 1]
                else:
                    # Trailers start at beginning (no body) - this is valid
                    trailer_lines = rest_lines[trailer_start_idx:end_idx + 1]
            else:
                trailer_lines = []

            # Split body and trailers
            body_lines = rest_lines[:trailer_start_idx]

        body = "\n".join(body_lines).strip()

        # Parse trailers into dict (only first occurrence of ": " to handle multiple colons)
        trailers = {}
        for line in trailer_lines:
            if ": " in line:
                parts = line.split(": ", 1)  # Split on first ": " only
                if len(parts) == 2:
                    trailers[parts[0].strip()] = parts[1].strip()

        commit_time = datetime.fromtimestamp(commit.authored_date, tz=timezone.utc)

        return {
            "sha": commit.hexsha,
            "short_sha": commit.hexsha[:8],
            "author": commit.author.name,
            "email": commit.author.email,
            "date": commit_time.isoformat(),
            "subject": subject,
            "body": body,
            "trailers": trailers,
            "files_changed": changed_files,
            "diff": diff_text,
            "stats": {
                "files": len(commit.stats.files),
                "insertions": commit.stats.total["insertions"],
                "deletions": commit.stats.total["deletions"],
            },
        }

    result: dict[str, Any] = await _to_thread(_get_detail)
    return result


async def get_message_commit_sha(archive: ProjectArchive, message_id: int) -> str | None:
    """
    Find the commit SHA that created a specific message.

    Args:
        archive: ProjectArchive instance
        message_id: Message ID to look up

    Returns:
        Commit SHA string or None if not found
    """
    def _find_commit() -> str | None:
        # Find message file in archive
        messages_dir = archive.root / "messages"

        if not messages_dir.exists():
            return None

        # Search for file ending with __{message_id}.md (limit search depth for performance)
        pattern = f"__{message_id}.md"

        # Use iterdir with depth limit instead of rglob for better performance
        for year_dir in messages_dir.iterdir():
            if not year_dir.is_dir():
                continue
            for month_dir in year_dir.iterdir():
                if not month_dir.is_dir():
                    continue
                for md_file in month_dir.iterdir():
                    if md_file.is_file() and md_file.name.endswith(pattern):
                        try:
                            # Get relative path from repo root
                            rel_path = md_file.relative_to(archive.repo_root)

                            # Get FIRST commit that created this file (oldest, not most recent)
                            # iter_commits returns newest first, so we need to get all and take the last
                            # Limit to 1000 commits to prevent performance issues
                            commits_list = list(archive.repo.iter_commits(paths=[str(rel_path)], max_count=1000))
                            if commits_list:
                                # The last commit in the list is the oldest (first commit)
                                return commits_list[-1].hexsha
                        except (ValueError, StopIteration, FileNotFoundError, OSError):
                            # File may have been deleted or moved during iteration
                            continue

        return None

    result: str | None = await _to_thread(_find_commit)
    return result


async def get_archive_tree(
    archive: ProjectArchive,
    path: str = "",
    commit_sha: str | None = None,
) -> list[dict[str, Any]]:
    """
    Get directory tree structure from the Git archive.

    Args:
        archive: ProjectArchive instance
        path: Relative path within the project archive (e.g., "messages/2025")
        commit_sha: Optional commit SHA to view historical tree

    Returns:
        List of tree entries with keys: name, path, type (file/dir), size, mode
    """
    def _get_tree() -> list[dict[str, Any]]:
        # Sanitize path to prevent directory traversal
        if path:
            # Normalize path separators to forward slash
            normalized = path.replace("\\", "/")
            # Reject any path traversal patterns
            if (
                normalized.startswith("/")
                or normalized.startswith("..")
                or "/../" in normalized
                or normalized.endswith("/..")
                or normalized == ".."
            ):
                raise ValueError("Invalid path: directory traversal not allowed")
            safe_path = normalized.lstrip("/")
        else:
            safe_path = ""

        # Get commit (HEAD if not specified)
        if commit_sha:
            # Validate SHA format
            if not (7 <= len(commit_sha) <= 40) or not all(c in "0123456789abcdef" for c in commit_sha.lower()):
                raise ValueError("Invalid commit SHA format")
            commit = archive.repo.commit(commit_sha)
        else:
            commit = archive.repo.head.commit

        # Navigate to the requested path within project root
        project_rel = f"projects/{archive.slug}"
        tree_path = f"{project_rel}/{safe_path}" if safe_path else project_rel

        # Get tree object at path
        try:
            tree_obj = commit.tree / tree_path
        except KeyError:
            # Path doesn't exist
            return []

        # Ensure we have a tree object (not a blob)
        if not isinstance(tree_obj, Tree):
            return []

        entries = []
        for item in tree_obj:
            entry_type = "dir" if item.type == "tree" else "file"
            size = item.size if hasattr(item, "size") else 0

            entries.append({
                "name": item.name,
                "path": f"{path}/{item.name}" if path else item.name,
                "type": entry_type,
                "size": size,
                "mode": item.mode,
            })

        # Sort: directories first, then files, both alphabetically
        entries.sort(key=lambda x: (x["type"] != "dir", str(x["name"]).lower()))

        return entries

    result: list[dict[str, Any]] = await _to_thread(_get_tree)
    return result


async def get_file_content(
    archive: ProjectArchive,
    path: str,
    commit_sha: str | None = None,
    max_size_bytes: int = 10 * 1024 * 1024,  # 10MB default limit
) -> str | None:
    """
    Get file content from the Git archive.

    Args:
        archive: ProjectArchive instance
        path: Relative path within the project archive
        commit_sha: Optional commit SHA to view historical content
        max_size_bytes: Maximum file size to read (prevents DoS)

    Returns:
        File content as string, or None if not found
    """
    def _get_content() -> str | None:
        # Sanitize path to prevent directory traversal
        if path:
            # Normalize path separators to forward slash
            normalized = path.replace("\\", "/")
            # Reject any path traversal patterns
            if (
                normalized.startswith("/")
                or normalized.startswith("..")
                or "/../" in normalized
                or normalized.endswith("/..")
                or normalized == ".."
            ):
                raise ValueError("Invalid path: directory traversal not allowed")
            safe_path = normalized.lstrip("/")
        else:
            return None

        if commit_sha:
            # Validate SHA format
            if not (7 <= len(commit_sha) <= 40) or not all(c in "0123456789abcdef" for c in commit_sha.lower()):
                raise ValueError("Invalid commit SHA format")
            commit = archive.repo.commit(commit_sha)
        else:
            commit = archive.repo.head.commit

        project_rel = f"projects/{archive.slug}/{safe_path}"

        try:
            obj = commit.tree / project_rel
            # Check if it's a file (blob), not a directory (tree)
            if obj.type != "blob":
                raise ValueError("Path is a directory, not a file")
            # Check size before reading
            if obj.size > max_size_bytes:
                raise ValueError(f"File too large: {obj.size} bytes (max {max_size_bytes})")

            stream = obj.data_stream
            try:
                return str(stream.read().decode("utf-8", errors="replace"))
            finally:
                stream.close()
        except KeyError:
            return None

    result: str | None = await _to_thread(_get_content)
    return result


def _archive_message_subjects(commit: Commit, paths: Iterable[str], messages_path: str) -> list[str]:
    """Read mail metadata from the canonical files in the selected Git commit."""
    subjects = []
    prefix = messages_path + "/"
    for path in paths:
        relative = path.removeprefix(prefix)
        if relative == path or not re.fullmatch(r"[0-9]+/[0-9]{2}/[^/]+\.md", relative):
            continue
        try:
            blob = commit.tree / path
            if blob.type != "blob":
                continue
            content = blob.data_stream.read()
            start = content.find(b"\n") + 1
            marker = content[:start]
            if marker not in (b"---json\n", b"---json\r\n"):
                continue
            separator = b"\r\n---\r\n" if marker.endswith(b"\r\n") else b"\n---\n"
            end = content.find(separator, start)
            if end == -1:
                continue
            metadata = json.loads(content[start:end])
        except (KeyError, OSError, ValueError, RecursionError):
            continue

        if not isinstance(metadata, dict):
            continue
        sender = metadata.get("from")
        subject = metadata.get("subject")
        if not isinstance(sender, str) or not sender or not isinstance(subject, str):
            continue
        recipients = []
        for key in ("to", "cc", "bcc"):
            addresses = metadata.get(key)
            if isinstance(addresses, list):
                recipients.extend(address for address in addresses if isinstance(address, str))
        subjects.append(f"mail: {sender} -> {', '.join(recipients)} | {subject}")
    return subjects


def _archive_batch_entries(body: str) -> list[tuple[str, list[str]]]:
    lines = body.split("\n")
    entries: list[tuple[str, list[str]]] = []
    for line, entry in zip(lines, lines[1:]):
        if not (line.startswith(_BATCH_PATHS_PREFIX) and entry.startswith(_BATCH_MESSAGE_INDENT)):
            continue
        try:
            paths = json.loads(line[len(_BATCH_PATHS_PREFIX):])
        except (ValueError, RecursionError):
            continue
        if isinstance(paths, list) and all(isinstance(path, str) for path in paths):
            entries.append((entry[len(_BATCH_MESSAGE_INDENT):], paths))
    return entries


def _archive_history_subjects(commit: Commit, project_path: str, *, messages_only: bool = False) -> list[str]:
    """Project original subjects, including messages stored with rendered panels."""
    subject, _, body = _ensure_str(commit.message).partition("\n")
    batch = _BATCH_COMMIT_SUBJECT.fullmatch(subject)
    entries: Sequence[tuple[str, Sequence[str] | None]] = [(subject, None)]
    if batch is not None:
        recorded = _archive_batch_entries(body)
        if str(len(recorded)) == batch[1]:
            entries = recorded

    messages_path = project_path + "/messages"
    path_spec = messages_path if messages_only else project_path
    prefix = path_spec + "/"
    subjects = []
    for entry, paths in entries:
        if paths is not None and not any(path == path_spec or path.startswith(prefix) for path in paths):
            continue
        if entry.startswith(("mail: ", "file_reservation: ", "chore: ", "agent: ")):
            subjects.append(entry)
            continue
        # Rich panels can wrap or truncate fields. The Git snapshot has the
        # complete metadata, even for older commits without per-entry paths.
        if paths is None:
            try:
                paths = commit.repo.git.diff_tree(
                    "--root", "--no-commit-id", "--name-only", "--diff-filter=A", "-r", "-z",
                    commit.hexsha, "--", messages_path,
                ).split("\0")
            except GitCommandError:
                paths = []
        subjects.extend(_archive_message_subjects(commit, paths, messages_path) or [entry])
    return subjects


def _parse_mail_subject(subject: str) -> tuple[str | None, list[str]]:
    if subject.startswith("mail: "):
        participants = subject[len("mail: "):].partition(" | ")[0]
        sender, arrow, recipients = participants.partition(" -> ")
        if arrow:
            return sender.strip(), [recipient.strip() for recipient in recipients.split(",")]
    return None, []


async def get_agent_communication_graph(
    repo: Repo,
    project_slug: str,
    limit: int = 200,
) -> dict[str, Any]:
    """
    Analyze commit history to build an agent communication network graph.

    Args:
        repo: GitPython Repo object
        project_slug: Project slug to analyze
        limit: Maximum number of commits to analyze

    Returns:
        Dict with keys: nodes (list of agent dicts), edges (list of connection dicts)
    """
    def _analyze_graph() -> dict[str, Any]:
        project_path = f"projects/{project_slug}"
        path_spec = project_path + "/messages"

        # Track agent message counts and connections
        agent_stats: dict[str, dict[str, int]] = {}
        connections: dict[tuple[str, str], int] = {}

        for commit in repo.iter_commits(paths=[path_spec], max_count=limit):
            for subject in _archive_history_subjects(commit, project_path, messages_only=True):
                sender, recipients = _parse_mail_subject(subject)
                if sender is None:
                    continue

                # Update sender stats
                if sender not in agent_stats:
                    agent_stats[sender] = {"sent": 0, "received": 0}
                agent_stats[sender]["sent"] = agent_stats[sender].get("sent", 0) + 1

                # Update recipient stats and connections
                for recipient in recipients:
                    if not recipient:
                        continue

                    if recipient not in agent_stats:
                        agent_stats[recipient] = {"sent": 0, "received": 0}
                    agent_stats[recipient]["received"] = agent_stats[recipient].get("received", 0) + 1

                    # Track connection
                    conn_key: tuple[str, str] = (sender, recipient)
                    connections[conn_key] = int(connections.get(conn_key, 0)) + 1

        # Build nodes list
        nodes = []
        for agent_name, stats in agent_stats.items():
            total = stats["sent"] + stats["received"]
            nodes.append({
                "id": agent_name,
                "label": agent_name,
                "sent": stats["sent"],
                "received": stats["received"],
                "total": total,
            })

        # Build edges list
        edges = []
        for (sender, recipient), count in connections.items():
            edges.append({
                "from": sender,
                "to": recipient,
                "count": count,
            })

        return {
            "nodes": nodes,
            "edges": edges,
        }

    result: dict[str, Any] = await _to_thread(_analyze_graph)
    return result


async def get_timeline_commits(
    repo: Repo,
    project_slug: str,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """
    Get commits formatted for timeline visualization with Mermaid.js.

    Args:
        repo: GitPython Repo object
        project_slug: Project slug to analyze
        limit: Maximum number of timeline entries

    Returns:
        List of commit dicts with timeline-specific metadata
    """
    def _get_timeline() -> list[dict[str, Any]]:
        path_spec = f"projects/{project_slug}"

        timeline = []
        for commit in repo.iter_commits(paths=[path_spec], max_count=limit):
            commit_time = datetime.fromtimestamp(commit.authored_date, tz=timezone.utc)
            for subject in reversed(_archive_history_subjects(commit, path_spec)):
                commit_type = "other"
                if subject.startswith("mail: "):
                    commit_type = "message"
                elif subject.startswith("file_reservation: "):
                    commit_type = "file_reservation"
                elif subject.startswith("chore: "):
                    commit_type = "chore"

                sender, recipients = _parse_mail_subject(subject)
                timeline.append({
                    "sha": commit.hexsha,
                    "short_sha": commit.hexsha[:8],
                    "date": commit_time.isoformat(),
                    "timestamp": commit.authored_date,
                    "subject": subject,
                    "type": commit_type,
                    "sender": sender,
                    "recipients": recipients,
                    "author": commit.author.name,
                })
            if limit > 0 and len(timeline) >= limit:
                timeline = timeline[:limit]
                break

        # Sort by timestamp (oldest first for timeline)
        timeline.reverse()

        def _get_timestamp(x: dict[str, Any]) -> int:
            ts = x.get("timestamp", 0)
            return int(ts) if isinstance(ts, (int, float)) else 0
        timeline.sort(key=_get_timestamp)

        return timeline

    result: list[dict[str, Any]] = await _to_thread(_get_timeline)
    return result


async def get_historical_inbox_snapshot(
    archive: ProjectArchive,
    agent_name: str,
    timestamp: str,
    limit: int = 100,
) -> dict[str, Any]:
    """
    Get historical snapshot of agent inbox at specific timestamp.

    Traverses Git history to find the commit closest to (but not after)
    the specified timestamp, then lists all message files in the agent's
    inbox directory at that point in history.

    Args:
        archive: ProjectArchive instance with Git repo
        agent_name: Agent name to get inbox for
        timestamp: ISO 8601 timestamp (e.g., "2024-01-15T10:30:00")
        limit: Maximum messages to return (capped at 500)

    Returns:
        Dict with keys:
            - messages: List of message dicts with id, subject, date, from, importance
            - snapshot_time: ISO timestamp of the actual commit used
            - commit_sha: Git commit hash
            - requested_time: The original requested timestamp
    """
    # Cap limit for safety
    limit = max(1, min(limit, 500))

    def _get_snapshot() -> dict[str, Any]:
        try:
            # Parse timestamp - handle both with and without timezone
            timestamp_clean = timestamp.replace('Z', '+00:00')
            target_time = datetime.fromisoformat(timestamp_clean)

            # If naive datetime (no timezone), assume UTC
            # This handles datetime-local input which doesn't include timezone
            if target_time.tzinfo is None:
                target_time = target_time.replace(tzinfo=timezone.utc)

            target_timestamp = target_time.timestamp()
        except (ValueError, AttributeError) as e:
            return {
                "messages": [],
                "snapshot_time": None,
                "commit_sha": None,
                "requested_time": timestamp,
                "error": f"Invalid timestamp format: {e}"
            }

        # Get agent inbox directory at that commit
        inbox_path = f"projects/{archive.slug}/agents/{agent_name}/inbox"

        # Find commit closest to (but not after) target timestamp
        closest_commit = None
        try:
            commit_iter = archive.repo.iter_commits(max_count=10000, paths=[inbox_path])
        except Exception:
            commit_iter = archive.repo.iter_commits(max_count=10000)
        for commit in commit_iter:
            if commit.authored_date <= target_timestamp:
                closest_commit = commit
                break

        if not closest_commit:
            # Fall back to full history when the inbox path has never been touched
            for commit in archive.repo.iter_commits(max_count=10000):
                if commit.authored_date <= target_timestamp:
                    closest_commit = commit
                    break

        if not closest_commit:
            # No commits before this time
            return {
                "messages": [],
                "snapshot_time": None,
                "commit_sha": None,
                "requested_time": timestamp,
                "note": "No commits found before this timestamp"
            }

        messages = []
        try:
            # Navigate to the inbox folder in the commit tree
            tree = closest_commit.tree
            for part in inbox_path.split("/"):
                tree = tree / part

            # Recursively traverse inbox subdirectories (YYYY/MM/) to find message files
            def traverse_tree(subtree: Any, depth: int = 0) -> None:
                """Recursively traverse git tree looking for .md files"""
                if depth > 3:  # Safety limit: inbox/YYYY/MM is 2 levels, add buffer
                    return

                for item in subtree:
                    if item.type == "blob" and item.name.endswith(".md"):
                        # Parse filename: YYYY-MM-DDTHH-MM-SSZ__subject-slug__id.md
                        parts = item.name.rsplit("__", 2)

                        if len(parts) >= 2:
                            date_str = parts[0]
                            # Handle both 2-part and 3-part filenames
                            if len(parts) == 3:
                                subject_slug = parts[1]
                                msg_id = parts[2].replace(".md", "")
                            else:
                                # 2-part filename: date__subject.md
                                subject_slug = parts[1].replace(".md", "")
                                msg_id = "unknown"

                            # Convert slug back to readable subject
                            subject = subject_slug.replace("-", " ").replace("_", " ").title()

                            # Read file content to get From field and other metadata
                            from_agent = "unknown"
                            importance = "normal"

                            try:
                                stream = item.data_stream
                                try:
                                    blob_content = stream.read().decode('utf-8', errors='ignore')
                                finally:
                                    stream.close()

                                # Parse JSON frontmatter (format: ---json\n{...}\n---)
                                if blob_content.startswith('---json\n') or blob_content.startswith('---json\r\n'):
                                    # Find the closing --- delimiter
                                    end_marker = blob_content.find('\n---\n', 8)
                                    if end_marker == -1:
                                        end_marker = blob_content.find('\r\n---\r\n', 8)

                                    if end_marker > 0:
                                        # Extract JSON between markers
                                        # '---json\n' is 8 chars, '---json\r\n' is 9 chars
                                        json_start = 8 if blob_content.startswith('---json\n') else 9
                                        json_str = blob_content[json_start:end_marker]

                                        try:
                                            metadata = json.loads(json_str)
                                            # Extract sender from 'from' field
                                            if 'from' in metadata:
                                                from_agent = str(metadata['from'])
                                            # Extract importance
                                            if 'importance' in metadata:
                                                importance = str(metadata['importance'])
                                            # Extract actual subject
                                            if 'subject' in metadata:
                                                actual_subject = str(metadata['subject']).strip()
                                                if actual_subject:
                                                    subject = actual_subject
                                        except (json.JSONDecodeError, KeyError, TypeError):
                                            pass  # Use defaults if JSON parsing fails

                            except Exception:
                                pass  # Use defaults if parsing fails

                            messages.append({
                                "id": msg_id,
                                "subject": subject,
                                "date": date_str,
                                "from": from_agent,
                                "importance": importance,
                            })

                            if len(messages) >= limit:
                                return  # Stop when we hit the limit

                    elif item.type == "tree":
                        # Recursively traverse subdirectory
                        traverse_tree(item, depth + 1)
                        if len(messages) >= limit:
                            return  # Stop when we hit the limit

            # Start recursive traversal
            traverse_tree(tree)

        except (KeyError, AttributeError):
            # Inbox directory didn't exist at that time
            pass

        # Sort messages by date (newest first)
        messages.sort(key=lambda m: m["date"], reverse=True)

        return {
            "messages": messages,
            "snapshot_time": closest_commit.authored_datetime.isoformat(),
            "commit_sha": closest_commit.hexsha,
            "requested_time": timestamp,
        }

    result: dict[str, Any] = await _to_thread(_get_snapshot)
    return result


# -------------------------------------------------------------------------------------------------
# Push Notifications: Signal file approach for local deployments
# -------------------------------------------------------------------------------------------------
# When enabled, write a signal file when a message is delivered to an agent's inbox.
# Agents can watch these files using inotify/FSEvents/kqueue for instant notifications
# without polling. This is useful for local multi-agent workflows.
#
# Signal file path: {signals_dir}/projects/{project_slug}/agents/{agent_name}.signal
# Signal file contents: JSON with message metadata (id, from, subject, importance, timestamp)

# Debounce tracking: (project_slug, agent_name, msg_id) -> last_signal_time.
# Including msg_id ensures distinct messages within the debounce window each emit
# their own signal — debounce only suppresses duplicate emits of the SAME message
# (e.g., spurious double-fire), not legitimate back-to-back distinct messages.
# (Prior behavior used (project_slug, agent_name) which dropped 47% of inject events
#  in 3-parallel-send bursts to the same recipient during the 2026-05-21 werewolf demo.)
_SIGNAL_DEBOUNCE: dict[tuple[str, str, Any], float] = {}
_SIGNAL_WRITE_WARNING_LIMIT = 256
_SIGNAL_WRITE_WARNED: set[tuple[type[Exception], int | None, Path, Path]] = set()
_SIGNAL_WRITE_WARNING_LOCK = threading.Lock()


def _signal_component(value: Any, what: str) -> str:
    """Return one safe path component for the signal tree.

    Signal names come from project slugs, agent names and message ids.  A
    separator or a dot component would escape the intended directory, and an
    empty name would address its parent, so those are refused rather than
    silently normalised.
    """

    text = str(value)
    if not text or text in {".", ".."} or "/" in text or "\\" in text or "\x00" in text:
        raise ValueError(f"unsafe {what} for a notification signal: {text!r}")
    return text


def _signal_dir_fd_supported() -> bool:
    return (
        os.name != "nt"
        and os.open in os.supports_dir_fd
        and os.mkdir in os.supports_dir_fd
        and hasattr(os, "O_DIRECTORY")
    )


_SIGNAL_SYSTEM_SYMLINKS = {
    "/tmp",
    "/var",
    "/etc",
    "/home",
    "/bin",
    "/sbin",
    "/lib",
    "/lib64",
    "/opt",
}


def _verify_signal_ancestors(path: Path) -> None:
    """Reject a write path whose ancestors are replaceable or redirected.

    A directory owned by someone else, or writable by group/other without the
    sticky bit, lets another account swap a component between the check and the
    write.  A symlink below a user-controlled directory is refused outright;
    the few system symlinks macOS uses (``/tmp`` and friends) are followed only
    because they are root-owned, sticky or read-only anchors.
    """

    current = Path(path.anchor or "/")
    for part in path.parts[1:]:
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            raise
        if stat.S_ISLNK(info.st_mode):
            if str(current) not in _SIGNAL_SYSTEM_SYMLINKS:
                raise OSError(errno.ELOOP, "signal path contains a symlink", str(current))
            continue
        if not stat.S_ISDIR(info.st_mode):
            raise OSError(errno.ENOTDIR, "signal path ancestor is not a directory", str(current))
        if info.st_uid not in (0, os.getuid()):
            raise OSError(errno.EPERM, "signal path ancestor is owned by another user", str(current))
        if info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX:
            raise OSError(errno.EPERM, "signal path ancestor is writable by others", str(current))


def _ensure_signal_parent_dir(parent: Path) -> int:
    """Create missing parent components one at a time and return the deepest fd.

    ``Path.mkdir(parents=True, mode=0o700)`` applies the mode to the final
    component only; under ``umask 0002`` the intermediate directories become
    0775 and a second attempt fails the ownership/mode check.  Walk from the
    deepest verified directory and create each missing component relative to
    its parent, then fchmod the child before advancing.
    """

    parent = Path(os.path.abspath(os.fspath(parent)))
    missing: list[str] = []
    probe = parent
    while True:
        try:
            probe.lstat()
            break
        except FileNotFoundError:
            if probe == probe.parent:
                raise OSError(errno.ENOENT, "no existing signal parent directory", str(parent))
            missing.append(probe.name)
            probe = probe.parent
    _verify_signal_ancestors(probe)
    # An allowed OS alias can be an ancestor of the deepest existing
    # directory, not only the leaf.  Always verify the physical path too.
    physical = probe.resolve(strict=True)
    _verify_signal_ancestors(physical)
    descriptor = _open_signal_parent_dir(probe)
    try:
        for name in reversed(missing):
            created = False
            try:
                os.mkdir(name, 0o700, dir_fd=descriptor)
                created = True
            except FileExistsError:
                pass
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            flags |= getattr(os, "O_CLOEXEC", 0)
            child = os.open(name, flags, dir_fd=descriptor)
            try:
                info = os.fstat(child)
                if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
                    raise OSError(errno.EPERM, "signal parent is not owned by this user", name)
                if info.st_mode & 0o022:
                    raise OSError(errno.EPERM, "signal parent is writable by others", name)
                if created:
                    os.fchmod(child, 0o700)
            except BaseException:
                os.close(child)
                raise
            os.close(descriptor)
            descriptor = child
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def _open_signal_parent_dir(parent: Path) -> int:
    target = parent
    try:
        info = parent.lstat()
    except OSError:
        raise
    if stat.S_ISLNK(info.st_mode):
        # macOS ships /tmp as a symlink to /private/tmp. The alias itself is an
        # allowed, root-owned anchor; resolve exactly that anchor to its real
        # directory before O_NOFOLLOW would reject it. Every deeper component
        # is still created and opened relative to this fd with O_NOFOLLOW.
        if str(parent) not in _SIGNAL_SYSTEM_SYMLINKS:
            raise OSError(errno.ELOOP, "signal parent is a symlink", str(parent))
        target = parent.resolve(strict=True)
        # The logical path was checked by _verify_signal_ancestors, but the
        # real side has its own ancestry (for example /private/tmp).  Verify
        # that too before creating anything under the fd.
        _verify_signal_ancestors(target)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    flags |= getattr(os, "O_CLOEXEC", 0)
    descriptor = os.open(target, flags)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.getuid()):
            raise OSError(errno.EPERM, "signal parent is not a directory owned by this user", str(target))
        if info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX:
            raise OSError(errno.EPERM, "signal parent is writable by others", str(target))
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def _signal_open_child_dir(parent_fd: int, name: str) -> int:
    """Open a child directory relative to *parent_fd*, creating it 0700 if new.

    ``O_NOFOLLOW`` is essential: a symlink planted at ``projects`` or at an
    agent directory must not redirect signal writes outside the state tree.
    An existing directory is accepted only when it is a real directory owned by
    this user; it is never chmod'ed, because a writer does not get to change
    permissions it did not create.
    """

    created = False
    try:
        os.mkdir(name, 0o700, dir_fd=parent_fd)
        created = True
    except FileExistsError:
        pass
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    flags |= getattr(os, "O_CLOEXEC", 0)
    child = os.open(name, flags, dir_fd=parent_fd)
    try:
        info = os.fstat(child)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            raise OSError(errno.EPERM, "signal directory is not owned by this user", name)
        if info.st_mode & 0o022:
            raise OSError(errno.EPERM, "signal directory is writable by others", name)
        if created:
            # umask may have removed owner bits; this directory is ours.
            os.fchmod(child, 0o700)
    except BaseException:
        os.close(child)
        raise
    return child


def _write_signal_file_at(directory_fd: int, name: str, payload: str) -> None:
    """Atomically write a 0600 signal file relative to *directory_fd*."""

    temporary = f".{name}.{os.getpid()}.{threading.get_ident()}.{time.time_ns()}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    flags |= getattr(os, "O_CLOEXEC", 0)
    descriptor = os.open(temporary, flags, 0o600, dir_fd=directory_fd)
    try:
        try:
            os.fchmod(descriptor, 0o600)
            data = payload.encode("utf-8")
            offset = 0
            while offset < len(data):
                offset += os.write(descriptor, data[offset:])
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        os.replace(temporary, name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
    except BaseException:
        try:
            os.unlink(temporary, dir_fd=directory_fd)
        except OSError:
            pass
        raise


def _write_notification_signal_fd_relative(
    signals_dir: Path,
    project_slug: str,
    agent_name: str,
    msg_id: Any,
    payload: str,
) -> None:
    """Create the signal tree and file by verified, fd-relative operations."""

    project = _signal_component(project_slug, "project")
    agent = _signal_component(agent_name, "agent")
    message = _signal_component(msg_id, "message id") if msg_id is not None else None

    root = signals_dir
    if not root.is_absolute():
        root = Path.cwd() / root
    if not root.name:
        raise ValueError("signals directory has no final component")
    parent_fd = _ensure_signal_parent_dir(root.parent)
    open_fds: list[int] = [parent_fd]
    try:
        root_fd = _signal_open_child_dir(parent_fd, root.name)
        open_fds.append(root_fd)
        projects_fd = _signal_open_child_dir(root_fd, "projects")
        open_fds.append(projects_fd)
        project_fd = _signal_open_child_dir(projects_fd, project)
        open_fds.append(project_fd)
        agents_fd = _signal_open_child_dir(project_fd, "agents")
        open_fds.append(agents_fd)
        if message is None:
            _write_signal_file_at(agents_fd, f"{agent}.signal", payload)
        else:
            agent_fd = _signal_open_child_dir(agents_fd, agent)
            open_fds.append(agent_fd)
            _write_signal_file_at(agent_fd, f"{message}.signal", payload)
    finally:
        for descriptor in reversed(open_fds):
            try:
                os.close(descriptor)
            except OSError:
                pass


def _write_notification_signal_portable(
    signals_dir: Path,
    project_slug: str,
    agent_name: str,
    msg_id: Any,
    payload: str,
) -> None:
    """Fallback for platforms without the directory-fd primitives."""

    project = _signal_component(project_slug, "project")
    agent = _signal_component(agent_name, "agent")
    message = _signal_component(msg_id, "message id") if msg_id is not None else None
    base = signals_dir / "projects" / project / "agents"
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    if message is None:
        target = base / f"{agent}.signal"
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    else:
        target = base / agent / f"{message}.signal"
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = target.with_name(f".{target.name}.{os.getpid()}.{time.time_ns()}.tmp")
    descriptor = -1
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        # Windows Python 3.11/3.12 has no os.fchmod. The mode passed to open()
        # is the only permission control there; never turn that absence into a
        # failed (or unlinked) signal.
        chmod = getattr(os, "fchmod", None)
        if chmod is not None:
            chmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            descriptor = -1
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    except BaseException:
        if descriptor >= 0:
            try:
                os.close(descriptor)
            except OSError:
                pass
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


async def emit_notification_signal(
    settings: Settings,
    project_slug: str,
    agent_name: str,
    message_metadata: dict[str, Any] | None = None,
) -> bool:
    """Emit a notification signal for an agent in a project.

    This creates/updates a signal file that agents can watch for incoming messages.
    The signal file contains metadata about the notification for context.

    Args:
        settings: Application settings (must have notifications enabled)
        project_slug: Project identifier
        agent_name: Target agent name
        message_metadata: Optional dict with message info (id, from, subject, importance)

    Returns:
        True if signal was emitted, False if disabled, debounced, or writing failed.
    """
    if not settings.notifications.enabled:
        return False

    # Debounce check: skip only if we already emitted THIS EXACT message recently.
    # Different msg_ids each emit independently.
    msg_id = (message_metadata or {}).get("id") if message_metadata else None
    debounce_key = (project_slug, agent_name, msg_id)
    debounce_ms = settings.notifications.debounce_ms
    now_ms = time.time() * 1000

    last_signal = _SIGNAL_DEBOUNCE.get(debounce_key, 0)
    if now_ms - last_signal < debounce_ms:
        return False  # Too soon, skip (same message re-emitted)

    _SIGNAL_DEBOUNCE[debounce_key] = now_ms

    # The signal tree is created below with verified, fd-relative operations.
    # Keep the configured path unresolved here: following a symlink before the
    # write is exactly what would let a planted link redirect the signal.
    signals_dir = Path(settings.notifications.signals_dir).expanduser()

    # Prepare signal content
    signal_data: dict[str, Any] = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "project": project_slug,
        "agent": agent_name,
    }

    if settings.notifications.include_metadata and message_metadata:
        signal_data["message"] = {
            "id": message_metadata.get("id"),
            "from": message_metadata.get("from"),
            "subject": message_metadata.get("subject"),
            "importance": message_metadata.get("importance", "normal"),
        }
        # Optional body snippet: lets the notification consumer show the
        # message without a fetch round trip. Absent for legacy callers.
        if message_metadata.get("body_snippet"):
            signal_data["message"]["body_snippet"] = message_metadata["body_snippet"]
            signal_data["message"]["body_truncated"] = bool(
                message_metadata.get("body_truncated")
            )

        if message_metadata.get("peer_note"):
            signal_data["message"]["peer_note"] = message_metadata["peer_note"]

    # Write signal file
    payload = json.dumps(signal_data, indent=2)

    def _write_signal() -> None:
        if _signal_dir_fd_supported():
            _write_notification_signal_fd_relative(
                signals_dir, project_slug, agent_name, msg_id, payload
            )
        else:
            _write_notification_signal_portable(
                signals_dir, project_slug, agent_name, msg_id, payload
            )

    try:
        await _to_thread(_write_signal)
        return True
    except Exception as exc:
        # Signal emission is best-effort. Deduplicate by destination directory
        # because the temporary filename changes on every write attempt.
        kind = type(exc)
        error_number, reason, filename = (
            (exc.errno, exc.strerror, exc.filename) if isinstance(exc, OSError) else (None, None, None)
        )
        failed_path = Path(os.fsdecode(filename)) if filename else None
        if failed_path is None:
            destination = signals_dir
        elif failed_path.is_absolute():
            destination = failed_path.parent
        else:
            # An fd-relative failure may only report the temporary basename.
            destination = signals_dir / "projects" / project_slug / "agents"
            if msg_id is not None:
                destination /= agent_name
        failure = (kind, error_number, signals_dir, destination)
        with _SIGNAL_WRITE_WARNING_LOCK:
            if (
                failure in _SIGNAL_WRITE_WARNED
                or len(_SIGNAL_WRITE_WARNED) >= _SIGNAL_WRITE_WARNING_LIMIT
            ):
                return False
            _SIGNAL_WRITE_WARNED.add(failure)
        _logger.warning(
            "Could not write notification signal: %s (errno=%s, path=%r, signals_dir=%r): %s",
            kind.__name__, error_number, str(failed_path or signals_dir), str(signals_dir), reason or "write failed",
        )
        return False


async def clear_notification_signal(
    settings: Settings,
    project_slug: str,
    agent_name: str,
    *,
    message_id: int | None = None,
    returned_ids: Sequence[int] | None = None,
) -> bool:
    """Clear notification signal for an agent (called when inbox is read).

    This removes the signal file to indicate the agent has acknowledged notifications.

    Args:
        settings: Application settings
        project_slug: Project identifier
        agent_name: Target agent name
        message_id: Clear just this acknowledged message's signal, including during the grace window.
        returned_ids: Clear only these messages' signals, outside the grace window. Others stay pending.

    Returns:
        True if signal was cleared, False if file didn't exist or error
    """
    if not settings.notifications.enabled:
        return False

    signals_dir = Path(settings.notifications.signals_dir).expanduser().resolve()
    base_dir = signals_dir / "projects" / project_slug / "agents"
    legacy_path = base_dir / f"{agent_name}.signal"
    per_msg_dir = base_dir / agent_name
    grace_seconds = settings.notifications.clear_grace_seconds

    def _within_grace(p: Path) -> bool:
        # A signal younger than the grace window survives the clear: a fetch
        # that races the watcher must not consume the push notification's
        # dirty bit. The watcher deduplicates by message id, so letting the
        # inject happen after the agent already fetched is harmless.
        if grace_seconds <= 0:
            return False
        try:
            return (time.time() - p.stat().st_mtime) < grace_seconds
        except OSError:
            return False

    def _clear_signal() -> bool:
        cleared = False
        # Remove legacy single-file signal if present.
        if message_id is None and legacy_path.exists() and not _within_grace(legacy_path):
            legacy_path.unlink()
            cleared = True
        # Remove all per-message signal files for this agent (the watcher
        # normally unlinks each on successful inject; this handles leftovers
        # such as messages whose recipient session was offline at signal time).
        if per_msg_dir.is_dir():
            ids = (message_id,) if message_id is not None else returned_ids
            candidates = per_msg_dir.glob("*.signal") if ids is None else [per_msg_dir / f"{i}.signal" for i in ids]
            for p in candidates:
                if message_id is None and _within_grace(p):
                    continue
                try:
                    p.unlink()
                    cleared = True
                except FileNotFoundError:
                    pass
            # Keep the directory identity available for the Bridge to verify
            # that an absent signal was consumed from the same directory.
        return cleared

    try:
        return await _to_thread(_clear_signal)
    except Exception:
        return False


def list_pending_signals(settings: Settings, project_slug: str | None = None) -> list[dict[str, Any]]:
    """List all pending notification signals.

    Args:
        settings: Application settings
        project_slug: Optional filter by project

    Returns:
        List of signal info dicts with project, agent, and metadata
    """
    if not settings.notifications.enabled:
        return []

    signals_dir = Path(settings.notifications.signals_dir).expanduser().resolve()
    if not signals_dir.exists():
        return []

    results: list[dict[str, Any]] = []
    projects_dir = signals_dir / "projects"

    if not projects_dir.exists():
        return []

    project_dirs = [projects_dir / project_slug] if project_slug else list(projects_dir.iterdir())

    for proj_dir in project_dirs:
        if not proj_dir.is_dir():
            continue
        agents_dir = proj_dir / "agents"
        if not agents_dir.exists():
            continue

        # Legacy single-file layout plus per-message subdirectories.
        signal_files = list(agents_dir.glob("*.signal")) + list(agents_dir.glob("*/*.signal"))
        for signal_file in signal_files:
            try:
                data = json.loads(signal_file.read_text(encoding="utf-8"))
                results.append(data)
            except Exception:
                # Corrupted signal file; include minimal info
                results.append({
                    "project": proj_dir.name,
                    "agent": signal_file.stem,
                    "error": "Failed to parse signal file",
                })

    return results
