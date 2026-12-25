"""A machine reports the commits it runs, and only when they are known."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import threading
from types import SimpleNamespace
import urllib.request

import pytest

from _dashboard_http_fixture import dashboard_http_fixture
from _installed_client_payload import _function, _installer_text, run_install_payload
from dashboard import machine_resources, running_commits, server


TELEMETRY, COCKPIT = "a" * 40, "b" * 40


def read(path):
    with dashboard_http_fixture(server) as httpd:
        worker = threading.Thread(target=httpd.handle_request)
        worker.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{httpd.server_port}{path}", timeout=5) as response:
                return json.load(response)
        finally:
            worker.join(timeout=6)


@pytest.mark.parametrize("content,expected", [
    (TELEMETRY + "\n", TELEMETRY), (TELEMETRY[:39], None), ("master\n", None), (None, None),
])
def test_only_a_full_recorded_commit_is_read(tmp_path, content, expected):
    if content is not None:
        (tmp_path / "REVISION").write_text(content)
    assert running_commits.installed(tmp_path) == expected


@pytest.mark.parametrize("record,expected", [
    ({"pid": os.getpid(), "commit": COCKPIT}, COCKPIT),
    ({"pid": os.getpid()}, None),
    ({"pid": os.getpid(), "commit": ""}, None),
    ({"commit": COCKPIT}, None),
    ([], None),
])
def test_cockpit_commit_comes_from_its_own_record(tmp_path, record, expected):
    assert running_commits.cockpit(tmp_path) is None
    (tmp_path / "cockpit-service.json").write_text(json.dumps(record))
    assert running_commits.cockpit(tmp_path) == expected


def test_a_stopped_cockpit_has_no_running_commit(tmp_path):
    stopped = subprocess.Popen(["true"])
    stopped.wait()
    (tmp_path / "cockpit-service.json").write_text(json.dumps({"pid": stopped.pid, "commit": COCKPIT}))
    assert running_commits.cockpit(tmp_path) is None


@pytest.mark.parametrize("telemetry,cockpit,commits", [
    (TELEMETRY, COCKPIT, {"telemetry": TELEMETRY, "cockpit": COCKPIT}),
    (TELEMETRY, None, {"telemetry": TELEMETRY}),
    (None, COCKPIT, {"cockpit": COCKPIT}),
    (None, None, None),
])
def test_dashboard_reports_known_commits_and_omits_the_rest(tmp_path, monkeypatch, telemetry, cockpit, commits):
    sample = {"ok": True}
    monkeypatch.setattr(machine_resources, "SUPPORTED", True)
    monkeypatch.setattr(server, "_MACHINE_RESOURCES", SimpleNamespace(snapshot=lambda: sample))
    monkeypatch.setattr(server, "INSTALLED_COMMIT", telemetry)
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    if cockpit:
        (tmp_path / "cockpit-service.json").write_text(json.dumps({"pid": os.getpid(), "commit": cockpit}))

    assert read("/api/version").get("commit") == telemetry
    assert read(machine_resources.GET_PATH) == ({"ok": True, "commits": commits} if commits else {"ok": True})
    assert sample == {"ok": True}


@pytest.mark.parametrize("state", ["clean", "clean, through a link", "edited", "untracked", "moved while copying",
                                   "no repository", "inside another checkout"])
def test_only_an_unchanged_clean_checkout_is_recorded(tmp_path, state):
    repo, install = tmp_path / "repo", tmp_path / "install"
    source = repo
    repo.mkdir()
    install.mkdir()
    git = ["git", "-C", str(repo), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid"]
    (repo / "file").write_text("one")
    if state != "no repository":
        (repo / ".gitignore").write_text("build/\n")
        for args in (["init", "-q"], ["config", "status.showUntrackedFiles", "no"], ["add", "file", ".gitignore"],
                     ["commit", "-qm", "one"]):
            subprocess.run([*git, *args], check=True)
    if "link" in state:
        source = tmp_path / "link"
        source.symlink_to(repo)
    if state == "inside another checkout":  # which ignores it, and so has no changes itself
        source = repo / "build"
        source.mkdir()
        (source / "file").write_text("one")
    if state == "edited":
        (repo / "file").write_text("two")
    if state == "untracked":
        (repo / "extra").write_text("two")
    copying = " ".join(["git", *git[1:], "commit", "-q", "--allow-empty", "-m", "two"]) if "moved" in state else ":"
    functions = "\n".join(_function(_installer_text(), name) for name in ("checkout_commit", "record_installed_commit"))
    subprocess.run(["/bin/bash", "-euo", "pipefail", "-c", f"""
        plan() {{ :; }}
        {functions}
        REPO_ROOT=$1 INSTALL_DIR=$2 DRY_RUN=false
        commit="$(checkout_commit)"
        {copying}
        record_installed_commit "$commit"
    """, "fixture", str(source), str(install)], check=True,
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path), "GIT_CEILING_DIRECTORIES": str(tmp_path)})
    if state.startswith("clean"):
        head = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
        assert running_commits.installed(install) == head
    else:
        assert not (install / "REVISION").exists()


@pytest.mark.parametrize("stopped", [False, True])
def test_copying_forgets_the_previous_commit_even_when_it_stops_halfway(tmp_path, stopped):
    install = tmp_path / "install"
    install.mkdir()
    (install / "REVISION").write_text(TELEMETRY + "\n")
    if stopped:
        (install / "codex").write_text("a file where a folder is copied")
    result = run_install_payload(install)
    assert (result.returncode != 0) is stopped, result.stderr
    assert (install / "hooks" / "spawn_child.sh").is_file()
    assert not (install / "REVISION").exists()


def test_a_dry_run_keeps_the_recorded_commit(tmp_path):
    (tmp_path / "REVISION").write_text(TELEMETRY + "\n")
    assert run_install_payload(tmp_path, dry_run=True).returncode == 0
    assert running_commits.installed(tmp_path) == TELEMETRY


def test_the_commit_is_recorded_after_the_copies_and_before_the_dashboard_starts():
    main = _function(_installer_text(), "main")
    steps = ['source_commit="$(checkout_commit)"', "\n  install_payload\n", "\n  install_gemini_provider\n",
             'record_installed_commit "$source_commit"', 'start_service "$service_kind"']
    assert sorted(steps, key=main.index) == steps
