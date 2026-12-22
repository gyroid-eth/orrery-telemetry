"""Async archive commits (AGENTSTACK_MAIL_ARCHIVE_COMMIT_ASYNC).

Measured on 2026-08-13: every archive-writing tool call (send_message,
register_agent, file_reservation_paths, ...) blocked on a synchronous git
commit into a 53k-file audit repo — a 1.7s floor per call in isolation and
3.7-7s in production. The archive files are written to the working tree
before the commit, so deferring only the commit keeps the audit trail while
taking git out of the request path.

Commits are deferred by default; setting the environment variable to false is
the kill switch that restores synchronous commits.
"""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path

import pytest
from git import Repo

from agentstack_mail import config, storage


def _configure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **env: str) -> None:
    monkeypatch.setenv("AGENTSTACK_MAIL_ENV_FILE", str(tmp_path / "missing.env"))
    monkeypatch.setenv("AGENTSTACK_MAIL_STORAGE_ROOT", str(tmp_path / "archive"))
    monkeypatch.setenv("AGENTSTACK_MAIL_TOOLS_LOG_ENABLED", "false")
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    config.clear_settings_cache()


def _make_repo(tmp_path: Path) -> tuple[Repo, Path]:
    root = tmp_path / "archive"
    root.mkdir(parents=True, exist_ok=True)
    repo = Repo.init(str(root))
    seed = root / ".gitattributes"
    seed.write_text("* text=auto\n")
    repo.index.add([".gitattributes"])
    repo.index.commit("init")
    return repo, root


def _write_probe(root: Path, name: str) -> str:
    path = root / name
    path.write_text(f"probe {name}\n")
    return path.relative_to(root).as_posix()


def _commit_count(repo: Repo) -> int:
    return sum(1 for _ in repo.iter_commits())


def test_commit_async_defaults_on(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _configure(monkeypatch, tmp_path)
    settings = config.get_settings()
    assert settings.storage.commit_async is True


def test_commit_async_false_is_kill_switch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _configure(monkeypatch, tmp_path, AGENTSTACK_MAIL_ARCHIVE_COMMIT_ASYNC="false")
    settings = config.get_settings()
    assert settings.storage.commit_async is False


def test_sync_commit_lands_before_return(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _configure(monkeypatch, tmp_path, AGENTSTACK_MAIL_ARCHIVE_COMMIT_ASYNC="false")
    settings = config.get_settings()
    repo, root = _make_repo(tmp_path)
    rel = _write_probe(root, "sync.md")

    async def run() -> None:
        await storage._commit(repo, settings, "probe: sync", [rel], use_queue=False)
        assert _commit_count(repo) == 2

    asyncio.run(run())


def test_async_commit_returns_first_then_lands(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _configure(monkeypatch, tmp_path)
    settings = config.get_settings()
    assert settings.storage.commit_async is True
    repo, root = _make_repo(tmp_path)
    rel = _write_probe(root, "async.md")

    async def run() -> None:
        before = _commit_count(repo)
        await storage._commit(repo, settings, "probe: async", [rel], use_queue=False)
        # The commit runs in a background task; poll for it to land.
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if _commit_count(repo) == before + 1:
                break
            await asyncio.sleep(0.05)
        assert _commit_count(repo) == before + 1

    asyncio.run(run())


def test_async_commit_via_queue_lands(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _configure(monkeypatch, tmp_path, AGENTSTACK_MAIL_ARCHIVE_COMMIT_ASYNC="true")
    settings = config.get_settings()
    repo, root = _make_repo(tmp_path)
    rel = _write_probe(root, "queued.md")

    async def run() -> None:
        queue = storage._CommitQueue()
        await queue.start()
        try:
            before = _commit_count(repo)
            await queue.enqueue(root, settings, "probe: queued async", [rel], wait=False)
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                if _commit_count(repo) == before + 1:
                    break
                await asyncio.sleep(0.05)
            assert _commit_count(repo) == before + 1
        finally:
            await queue.stop()

    asyncio.run(run())


def test_graceful_shutdown_drains_queue_and_preserves_cwd(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _configure(monkeypatch, tmp_path)
    settings = config.get_settings()
    repo, root = _make_repo(tmp_path)
    rel = _write_probe(root, "shutdown.md")
    cwd_before = Path.cwd()

    async def run() -> None:
        before = _commit_count(repo)
        await storage._commit(repo, settings, "probe: graceful shutdown", [rel])
        await storage.shutdown_commit_queue()
        assert _commit_count(repo) == before + 1

    asyncio.run(run())
    assert Path.cwd() == cwd_before


def test_async_commit_failure_is_logged_not_raised(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _configure(monkeypatch, tmp_path, AGENTSTACK_MAIL_ARCHIVE_COMMIT_ASYNC="true")
    settings = config.get_settings()
    repo, root = _make_repo(tmp_path)

    async def run() -> None:
        # Nonexistent path: the background commit fails, but the caller's
        # await returns without raising.
        await storage._commit(
            repo, settings, "probe: bad path", ["does-not-exist.md"], use_queue=False
        )
        # Give the background task a moment to fail and be consumed.
        for _ in range(100):
            if not storage._BACKGROUND_COMMIT_TASKS:
                break
            await asyncio.sleep(0.05)
        assert not storage._BACKGROUND_COMMIT_TASKS

    asyncio.run(run())


def test_saturated_async_queue_returns_before_the_single_writer_drains(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    settings = config.get_settings()
    _, root = _make_repo(tmp_path)

    async def run():
        gate = asyncio.Event()
        started = asyncio.Event()
        calls = []
        active = peak = 0

        async def commit(repo_root, config, message, paths):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            calls.extend(paths)
            started.set()
            try:
                await gate.wait()
            finally:
                active -= 1

        monkeypatch.setattr(storage, "_commit_direct", commit)
        queue = storage._CommitQueue(max_batch_size=1, max_queue_size=1)
        await queue.start()
        try:
            await queue.enqueue(root, settings, "first", ["0"], wait=False)
            await asyncio.wait_for(started.wait(), 2)
            for i in range(1, 32):
                await asyncio.wait_for(queue.enqueue(root, settings, "next", [str(i)], wait=False), 2)
            assert queue.stats["queue_size"] == 1
            assert queue.stats["overflow_size"] == 30
            assert peak == 1 and calls == ["0"]
            assert not storage._BACKGROUND_COMMIT_TASKS
        finally:
            gate.set()
            await queue.stop(timeout_seconds=5)
        assert list(map(int, calls)) == list(range(32))
        assert queue.stats["overflow_size"] == 0
        assert peak == 1

    asyncio.run(run())


def test_cancelled_sync_waiter_does_not_cancel_queued_commit(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    settings = config.get_settings()
    _, root = _make_repo(tmp_path)

    async def run():
        started = asyncio.Event()
        gate = asyncio.Event()
        calls = []

        async def commit(repo_root, config, message, paths):
            calls.extend(paths)
            started.set()
            await gate.wait()

        monkeypatch.setattr(storage, "_commit_direct", commit)
        queue = storage._CommitQueue(max_batch_size=1, max_queue_size=1)
        await queue.start()
        try:
            await queue.enqueue(root, settings, "first", ["first"], wait=False)
            await asyncio.wait_for(started.wait(), 2)
            waiter = asyncio.create_task(queue.enqueue(root, settings, "next", ["next"]))
            await asyncio.sleep(0)
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiter
            await queue.enqueue(root, settings, "third", ["third"], wait=False)
            assert queue.stats["overflow_size"] == 1
        finally:
            gate.set()
            await queue.stop(timeout_seconds=5)
        assert calls == ["first", "next", "third"]

    asyncio.run(run())


def test_queue_shutdown_unblocks_waiters_and_cleans_pending_futures(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    settings = config.get_settings()
    _, root = _make_repo(tmp_path)

    async def run():
        started = asyncio.Event()
        never = asyncio.Event()

        async def commit(*args):
            started.set()
            await never.wait()

        monkeypatch.setattr(storage, "_commit_direct", commit)
        queue = storage._CommitQueue(max_batch_size=1, max_queue_size=1)
        await queue.start()
        active = asyncio.create_task(queue.enqueue(root, settings, "first", ["first"]))
        await asyncio.wait_for(started.wait(), 2)
        pending = asyncio.create_task(queue.enqueue(root, settings, "second", ["second"]))
        await asyncio.sleep(0)
        overflow = asyncio.create_task(queue.enqueue(root, settings, "third", ["third"]))
        await asyncio.sleep(0)
        assert queue.stats["overflow_size"] == 1
        await queue.stop(timeout_seconds=0.01)
        results = await asyncio.wait_for(
            asyncio.gather(active, pending, overflow, return_exceptions=True), 2,
        )
        assert all(isinstance(result, RuntimeError) for result in results)
        assert queue.stats["queue_size"] == 0
        assert queue.stats["overflow_size"] == 0

    asyncio.run(run())


@pytest.mark.parametrize("cancel_shutdown_waiter", [False, True])
def test_concurrent_shutdown_keeps_started_native_git_locked(monkeypatch, tmp_path, cancel_shutdown_waiter):
    _configure(monkeypatch, tmp_path)
    settings = config.get_settings()
    repo, root = _make_repo(tmp_path)
    rel = _write_probe(root, "started.md")
    lock = storage._commit_lock_path(root, [rel])
    entered = threading.Event()
    release = threading.Event()
    native = storage._stage_archive_bytes

    def gated_stage(*args):
        entered.set()
        assert release.wait(5)
        return native(*args)

    monkeypatch.setattr(storage, "_stage_archive_bytes", gated_stage)

    async def run():
        await storage._commit(repo, settings, "started", [rel])
        assert await asyncio.to_thread(entered.wait, 2)
        worker = storage._COMMIT_QUEUE._task
        first = asyncio.create_task(storage.shutdown_commit_queue(0.001))
        second = None
        try:
            async with asyncio.timeout(2):
                while not worker.cancelling():
                    await asyncio.sleep(0.001)
            if cancel_shutdown_waiter:
                first.cancel()
            second = asyncio.create_task(storage.shutdown_commit_queue(0.001))
            await asyncio.sleep(0.05)
            assert lock.is_file()
            assert not first.done() and not second.done()
        finally:
            release.set()
            results = await asyncio.gather(
                *(task for task in (first, second) if task is not None), return_exceptions=True,
            )
        if cancel_shutdown_waiter:
            assert isinstance(results[0], asyncio.CancelledError)
        else:
            assert results[0] is None
        assert results[1] is None and storage._COMMIT_QUEUE is None
        assert not lock.exists()
        assert repo.git.show("HEAD:" + rel) == "probe started.md"

    if storage.sys.platform != "darwin" and not (
        storage.sys.platform == "linux" and repo.git.version_info >= (2, 30)
    ):
        pytest.skip("requires native archive staging")
    asyncio.run(run())


def test_timed_out_shutdown_releases_native_lock_acquired_during_cancel(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    settings = config.get_settings()
    repo, root = _make_repo(tmp_path)
    rel = _write_probe(root, "acquiring.md")
    lock = storage._commit_lock_path(root, [rel])
    entered = threading.Event()
    release = threading.Event()
    acquire = storage.SoftFileLock.acquire

    def gated_acquire(instance, *args, **kwargs):
        result = acquire(instance, *args, **kwargs)
        if Path(instance.lock_file) == lock:
            entered.set()
            assert release.wait(5)
        return result

    monkeypatch.setattr(storage.SoftFileLock, "acquire", gated_acquire)

    async def run():
        await storage._commit(repo, settings, "acquiring", [rel])
        assert await asyncio.to_thread(entered.wait, 2)
        stopping = asyncio.create_task(storage.shutdown_commit_queue(0.001))
        try:
            await asyncio.sleep(0.05)
            assert not stopping.done()
        finally:
            release.set()
            await stopping
        assert not lock.exists()
        assert not lock.with_name(lock.name + ".owner.json").exists()
        assert _commit_count(repo) == 1

    asyncio.run(run())


def test_async_audit_write_during_shutdown_stays_on_disk_and_sync_reports_rejection(
    monkeypatch, tmp_path, caplog,
):
    _configure(monkeypatch, tmp_path)
    settings = config.get_settings()
    repo, root = _make_repo(tmp_path)
    archive = storage.ProjectArchive(settings, "fixture", root / "projects" / "fixture", repo,
                                     root / ".archive.lock", root)
    gate = asyncio.Event()
    started = asyncio.Event()
    commit = storage._commit_direct

    async def gated_commit(*args):
        started.set()
        await gate.wait()
        await commit(*args)

    monkeypatch.setattr(storage, "_commit_direct", gated_commit)

    async def run():
        first = _write_probe(root, "first.md")
        await storage._commit(repo, settings, "first", [first])
        await asyncio.wait_for(started.wait(), 2)
        stopping = asyncio.create_task(storage.shutdown_commit_queue())
        await asyncio.sleep(0)
        try:
            await storage.write_message_bundle(
                archive, {"id": 123, "created": "2026-10-08T12:00:00Z", "subject": "fixture"},
                "synthetic message", "Sender", ["Recipient"],
            )
            assert sum("synthetic message" in path.read_text() for path in archive.root.rglob("*.md")) == 3
            _configure(monkeypatch, tmp_path, AGENTSTACK_MAIL_ARCHIVE_COMMIT_ASYNC="false")
            with pytest.raises(RuntimeError, match="not accepting"):
                await storage._commit(repo, config.get_settings(), "late sync", ["missing.md"])
        finally:
            gate.set()
            await stopping
        assert any(record.message == "commit_async.deferred_until_startup" for record in caplog.records)
        assert not storage._BACKGROUND_COMMIT_TASKS

    asyncio.run(run())
