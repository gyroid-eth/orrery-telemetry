"""Saturation and recovery through the real archive Git writer."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

import pytest
from git import Actor, Repo
from git.exc import GitCommandError

from agentstack_mail import config, storage


@pytest.fixture
def archive(monkeypatch, tmp_path):
    root = tmp_path / "archive"
    monkeypatch.setenv("AGENTSTACK_MAIL_ENV_FILE", str(tmp_path / "missing.env"))
    monkeypatch.setenv("AGENTSTACK_MAIL_STORAGE_ROOT", str(root))
    monkeypatch.setenv("AGENTSTACK_MAIL_ARCHIVE_COMMIT_ASYNC", "true")
    config.clear_settings_cache()
    actor = Actor("Archive Test", "archive-test@example.invalid")
    with Repo.init(root, mkdir=True) as repo:
        repo.index.commit("init", author=actor, committer=actor)
        try:
            yield repo, root, config.get_settings()
        finally:
            config.clear_settings_cache()


def _write_audit_files(root, count):
    paths = [f"mail-{index:03d}.md" for index in range(count)]
    for path in paths:
        (root / path).write_text(f"Archive body for {path}\n", encoding="utf-8")
    return paths


def test_requests_arriving_during_batch_wait_share_the_commit(archive):
    async def run():
        repo, root, settings = archive
        paths = _write_audit_files(root, 3)
        queue = storage._CommitQueue(max_wait_ms=5000)
        await queue.start()
        try:
            await queue.enqueue(root, settings, "mail: first", paths[:1], wait=False)
            # Give the worker one turn to take the first request and yield
            # during collection. No wall-clock timing threshold is needed.
            await asyncio.sleep(0)
            assert queue.stats["queue_size"] == 0
            for path in paths[1:]:
                await queue.enqueue(root, settings, f"mail: {path}", [path], wait=False)
            await asyncio.wait_for(queue.flush(), timeout=5)
        finally:
            await queue.stop()

        assert repo.git.ls_tree("-r", "--name-only", "HEAD").splitlines() == paths
        assert queue.stats["commits"] == 1
        assert queue.stats["coalesced_count"] == 2
        assert repo.head.commit.message.startswith("batch: 3 commits\n")

    asyncio.run(run())


def test_saturated_burst_uses_one_writer_and_flushes_all_paths(archive, monkeypatch, caplog):
    async def run():
        repo, root, settings = archive
        paths = _write_audit_files(root, 260)
        first_started = asyncio.Event()
        release_first = asyncio.Event()
        last_started = asyncio.Event()
        release_last = asyncio.Event()
        commit = storage._commit_direct
        committed_batches = []
        active = peak_active = 0

        async def observed_commit(repo_root, settings, message, rel_paths):
            nonlocal active, peak_active
            active += 1
            peak_active = max(peak_active, active)
            try:
                if paths[0] in rel_paths:
                    first_started.set()
                    await release_first.wait()
                if paths[-1] in rel_paths:
                    last_started.set()
                    await release_last.wait()
                await commit(repo_root, settings, message, rel_paths)
                committed_batches.append(list(rel_paths))
            finally:
                active -= 1

        monkeypatch.setattr(storage, "_commit_direct", observed_commit)
        initial_tasks = asyncio.all_tasks()
        queue = await storage._get_commit_queue()
        worker = queue._task
        assert worker is not None
        flushing = None
        try:
            async with asyncio.timeout(5):
                await storage._commit(repo, settings, f"mail: {paths[0]}", paths[:1])
                await first_started.wait()
                for path in paths[1:]:
                    await storage._commit(repo, settings, f"mail: {path}\n\nAudit-id: {path}\n", [path])
            assert queue.stats["queue_size"] == 100
            assert queue.stats["overflow_size"] == 159
            assert queue.stats["peak_pending"] == len(paths)
            assert queue.stats["workers_started"] == 1
            assert asyncio.all_tasks() - initial_tasks == {worker}
            assert not storage._BACKGROUND_COMMIT_TASKS

            flushing = asyncio.create_task(queue.flush())
            release_first.set()
            await asyncio.wait_for(last_started.wait(), timeout=20)
            assert not flushing.done()
            release_last.set()
            await asyncio.wait_for(flushing, timeout=5)
        finally:
            release_first.set()
            release_last.set()
            await storage.shutdown_commit_queue(timeout_seconds=20)
            if flushing is not None:
                await asyncio.gather(flushing, return_exceptions=True)

        assert queue.stats["overflow_size"] == 0
        assert peak_active == 1
        assert queue.stats["retry_count"] == 0
        assert queue.stats["coalesced_count"] == len(paths) - len(committed_batches)
        assert len(committed_batches) <= 55
        assert max(map(len, committed_batches)) <= 5
        assert [path for batch in committed_batches for path in batch] == paths
        assert repo.git.ls_tree("-r", "--name-only", "HEAD").splitlines() == paths
        history = list(repo.iter_commits(reverse=True))
        assert len(history) == len(committed_batches) + 1
        audit_ids = [
            line.lstrip().removeprefix("Audit-id: ")
            for entry in history
            for line in entry.message.splitlines()
            if line.lstrip().startswith("Audit-id: ")
        ]
        assert audit_ids == paths[1:]
        assert repo.git.show(f"HEAD:{paths[-1]}") == f"Archive body for {paths[-1]}"
        assert not repo.is_dirty(untracked_files=True)
        assert not list(root.rglob("*.lock"))
        assert not [record for record in caplog.records if record.levelno >= logging.WARNING]
        assert worker.done()
        assert asyncio.all_tasks() == initial_tasks

    asyncio.run(run())


def test_shutdown_retries_saturated_group_before_later_paths(archive, monkeypatch, caplog):
    async def run():
        repo, root, settings = archive
        paths = _write_audit_files(root, 12)
        commit = storage._commit_direct
        attempts = []

        async def transient_lock(repo_root, settings, message, rel_paths):
            attempts.append(list(rel_paths))
            if len(attempts) == 1:
                raise storage.GitIndexLockError("busy index", root / ".git" / "index.lock", 6)
            await commit(repo_root, settings, message, rel_paths)

        monkeypatch.setattr(storage, "_commit_direct", transient_lock)
        initial_tasks = asyncio.all_tasks()
        queue = storage._CommitQueue(max_queue_size=1)
        await queue.start()
        try:
            for path in paths:
                await queue.enqueue(root, settings, f"mail: {path}", [path], wait=False)
            assert queue.stats["overflow_size"] == len(paths) - 1
        finally:
            await queue.stop()

        assert attempts[0] == attempts[1] == paths[:5]
        assert [path for batch in attempts[1:] for path in batch] == paths
        assert queue.stats["retry_count"] == 1
        assert queue.stats["commits"] == len(attempts) - 1
        assert queue.stats["queue_size"] == queue.stats["overflow_size"] == 0
        assert repo.git.ls_tree("-r", "--name-only", "HEAD").splitlines() == paths
        assert not repo.is_dirty(untracked_files=True)
        assert "commit_async.failed" not in caplog.messages
        assert asyncio.all_tasks() == initial_tasks

    asyncio.run(run())


@pytest.mark.parametrize("platform, missing_error", [("linux", FileNotFoundError), ("win32", GitCommandError)])
def test_missing_path_does_not_strand_other_requests_in_merged_commit(
    archive, monkeypatch, platform, missing_error,
):
    async def run():
        repo, root, settings = archive
        paths = _write_audit_files(root, 12)
        missing = paths[2]
        (root / missing).unlink()
        commit = storage._commit_direct
        attempts = []

        async def observed_commit(repo_root, settings, message, rel_paths):
            attempts.append(list(rel_paths))
            await commit(repo_root, settings, message, rel_paths)

        monkeypatch.setattr(storage, "_commit_direct", observed_commit)
        monkeypatch.setattr(storage, "sys", SimpleNamespace(platform=platform))
        queue = storage._CommitQueue(max_queue_size=1)
        await queue.start()
        try:
            # Enqueue in one burst. Only the missing request waits for its error.
            outcomes = await asyncio.gather(
                *(queue.enqueue(root, settings, f"mail: {path}", [path], wait=path == missing) for path in paths),
                return_exceptions=True,
            )
        finally:
            await queue.stop()

        assert isinstance(outcomes[2], missing_error)
        assert all(outcome is None for index, outcome in enumerate(outcomes) if index != 2)
        assert attempts == [paths[:5], *([path] for path in paths[:5]), paths[5:10], paths[10:]]
        assert queue.stats["commits"] == 6
        assert queue.stats["retry_count"] == 0
        assert repo.git.ls_tree("-r", "--name-only", "HEAD").splitlines() == [path for path in paths if path != missing]
        assert not repo.is_dirty(untracked_files=True)

    asyncio.run(run())


def test_windows_git_add_error_other_than_missing_path_is_reported(archive, monkeypatch):
    async def run():
        repo, root, settings = archive
        paths = _write_audit_files(root, 2)
        index_lock = root / ".git" / "index.lock"
        index_lock.touch()
        monkeypatch.setattr(storage, "sys", SimpleNamespace(platform="win32"))
        queue = storage._CommitQueue(max_queue_size=1)
        await queue.start()
        try:
            outcomes = await asyncio.gather(
                *(queue.enqueue(root, settings, f"mail: {path}", [path]) for path in paths),
                return_exceptions=True,
            )
            assert all(isinstance(error, GitCommandError) and "index.lock" in error.stderr for error in outcomes)
            assert outcomes[0] is outcomes[1]  # The failed batch was reported to both waiters.
            assert queue.stats["commits"] == 0
            assert index_lock.is_file()
        finally:
            await queue.stop()
            index_lock.unlink()
        assert repo.git.ls_tree("-r", "--name-only", "HEAD") == ""

    asyncio.run(run())


def test_history_projects_all_batched_messages_and_legacy_singles(archive, monkeypatch):
    async def run():
        repo, root, settings = archive
        monkeypatch.setenv("GIT_AUTHOR_DATE", "2026-12-03 01:00:00 +0000")
        expected_subjects = []

        def write_entry(project, path, content):
            relative = f"projects/{project}/{path}"
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            return relative

        legacy = "mail: Sender -> Reader | Legacy"
        await storage._commit_direct(root, settings, legacy, [write_entry("alpha", "messages/legacy.md", legacy)])
        expected_subjects.append(legacy)

        queue = storage._CommitQueue(max_queue_size=2)
        await queue.start()
        try:
            for index in range(12):
                subject = f"mail: Sender -> Reader, Watcher | Message {index}"
                expected_subjects.append(subject)
                path = write_entry("alpha", f"messages/{index}.md", subject)
                body = f"{subject}\n\nAgent: Sender\nThread: alpha-{index}\n"
                if index == 0:
                    body += '\nArchive-Paths: ["projects/alpha/messages/fake.md"]\n    mail: Fake -> Reader | Fake\n'
                await queue.enqueue(root, settings, body, [path], wait=False)
                if index % 3 == 0:
                    subject = f"mail: Other -> Recipient | Message {index}"
                    path = write_entry("beta", f"messages/{index}.md", subject)
                    await queue.enqueue(root, settings, subject, [path], wait=False)
            reservation = "file_reservation: Sender report.md"
            path = write_entry("alpha", "file_reservations/1.json", "{}")
            await queue.enqueue(root, settings, reservation, [path], wait=False)
            assert queue.stats["overflow_size"] > 0
        finally:
            await queue.stop()

        assert queue.stats["coalesced_count"] > 0
        graph = await storage.get_agent_communication_graph(repo, "alpha")
        edges = {(edge["from"], edge["to"]): edge["count"] for edge in graph["edges"]}
        assert edges == {("Sender", "Reader"): 13, ("Sender", "Watcher"): 12}
        counts = {node["id"]: (node["sent"], node["received"]) for node in graph["nodes"]}
        assert counts == {"Sender": (13, 0), "Reader": (0, 13), "Watcher": (0, 12)}
        other_graph = await storage.get_agent_communication_graph(repo, "beta")
        assert other_graph["edges"] == [{"from": "Other", "to": "Recipient", "count": 4}]

        timeline = await storage.get_timeline_commits(repo, "alpha")
        assert [event["subject"] for event in timeline] == [*expected_subjects, reservation]
        assert [event["type"] for event in timeline] == ["message"] * 13 + ["file_reservation"]
        assert timeline[0]["recipients"] == ["Reader"]
        assert all(
            event["sender"] == "Sender" and event["recipients"] == ["Reader", "Watcher"]
            for event in timeline[1:-1]
        )
        assert await storage.get_timeline_commits(repo, "alpha", limit=3) == timeline[-3:]
        assert {event["sha"] for event in timeline[1:-1]} & {
            event["sha"] for event in await storage.get_timeline_commits(repo, "beta")
        }
        detail = await storage.get_commit_detail(repo, timeline[1]["sha"])
        assert "Thread: alpha-0" in detail["body"] and "Thread: alpha-1" in detail["body"]

    asyncio.run(run())


def test_history_projects_rendered_send_message_panels(archive, monkeypatch):
    async def run():
        from agentstack_mail.app import _render_commit_panel

        repo, root, settings = archive
        project = storage.ProjectArchive(settings, "alpha", root / "projects" / "alpha", repo,
                                         root / ".archive.lock", root)
        monkeypatch.setenv("GIT_AUTHOR_DATE", "2026-12-03 01:00:00 +0000")

        async def write_message(message_id, sender, to, cc, bcc, subject):
            created = "2026-12-03T01:00:00Z"
            body = "Long message body. " * 180
            message = {
                "id": message_id, "thread_id": f"thread-{message_id}", "created": created,
                "project": "/case/alpha", "project_slug": "alpha", "from": sender,
                "to": to, "cc": cc, "bcc": bcc, "subject": subject, "attachments": [],
            }
            # As in send_message, the potentially truncated body precedes addresses
            # in the rendered payload. The canonical file retains every address.
            payload = {"id": message_id, "subject": subject, "body_md": body,
                       "from": sender, "to": to, "cc": cc, "bcc": bcc}
            result = {"deliveries": [{"project": message["project"], "payload": payload}], "count": 1}
            panel = _render_commit_panel("send_message", message["project"], sender, 1.0, 1.02, result, created)
            assert panel and "(truncated)" in panel
            await storage.write_message_bundle(project, message, body, sender, [*to, *cc, *bcc], commit_text=panel)

        # An older rendered panel used as the whole commit message.
        try:
            await write_message(1, "Sender", ["Reader"], [], [], "Existing panel")
        finally:
            await storage.shutdown_commit_queue()
        old_sha = repo.head.commit.hexsha

        ready = asyncio.Event()
        process_loop = storage._CommitQueue._process_loop

        async def gated_worker(queue):
            await ready.wait()
            await process_loop(queue)

        monkeypatch.setattr(storage._CommitQueue, "_process_loop", gated_worker)
        try:
            await write_message(2, "Sender", ["Reader"], ["Watcher"], [], "Batch subject | 文面")
            await write_message(3, "Other", ["Reader"], [], ["Observer"], "Second batch subject")
        finally:
            ready.set()
            await storage.shutdown_commit_queue()

        batch_commit = repo.head.commit
        assert batch_commit.message.startswith("batch: 2 commits\n")
        assert batch_commit.parents[0].hexsha == old_sha
        messages_dir = project.root / "messages" / "2026" / "12"
        next(messages_dir.glob("*__2.md")).write_text("Uncommitted edit\n", encoding="utf-8")

        graph = await storage.get_agent_communication_graph(repo, "alpha")
        assert {(edge["from"], edge["to"]): edge["count"] for edge in graph["edges"]} == {
            ("Sender", "Reader"): 2, ("Sender", "Watcher"): 1,
            ("Other", "Reader"): 1, ("Other", "Observer"): 1,
        }
        timeline = await storage.get_timeline_commits(repo, "alpha")
        assert [event["type"] for event in timeline] == ["message"] * 3
        assert [event["subject"] for event in timeline] == [
            "mail: Sender -> Reader | Existing panel",
            "mail: Sender -> Reader, Watcher | Batch subject | 文面",
            "mail: Other -> Reader, Observer | Second batch subject",
        ]
        assert [event["sender"] for event in timeline] == ["Sender", "Sender", "Other"]
        assert [event["recipients"] for event in timeline] == [["Reader"], ["Reader", "Watcher"], ["Reader", "Observer"]]
        assert [event["sha"] for event in timeline] == [old_sha, batch_commit.hexsha, batch_commit.hexsha]

    asyncio.run(run())
