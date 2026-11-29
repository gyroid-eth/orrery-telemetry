"""The cause of a failed New agent launch reaches the screens and dashboard.log."""

from __future__ import annotations

import logging
import os
import pathlib
import shutil
import subprocess

import pytest

from dashboard import mobile_spawn, server, spawn_failure

ROOT = pathlib.Path(__file__).resolve().parents[1]
SPAWN = ROOT / "hooks" / "spawn_child.sh"
RETAINED = ("; child registration 'FixtureCurie' remains because the dashboard server "
            "has no permission to delete it")


def _prelude() -> str:
    text = SPAWN.read_text(encoding="utf-8")
    start = text.index("CHILD_WORKSPACE_PRELUDE='") + len("CHILD_WORKSPACE_PRELUDE='")
    return text[start:text.index("'\n", start)]


def _function(name: str) -> str:
    text = SPAWN.read_text(encoding="utf-8")
    start = text.index(f"\n{name}() {{") + 1
    return text[start:text.index("\n}\n", start) + 3]


@pytest.mark.parametrize(("error", "stage", "reason"), [
    ("agentstack: cannot resolve repository metadata for invocation target "
     "(spawn launcher exited with status 1)" + RETAINED,
     "workspace", "agentstack: cannot resolve repository metadata for invocation target"),
    ("The agent's login shell stopped before Claude started: bash: /usr/local/bin/git: "
     "Bad CPU type in executable (spawn launcher exited with status 1)" + RETAINED,
     "workspace", "The agent's login shell stopped before Claude started: bash: "
     "/usr/local/bin/git: Bad CPU type in executable"),
    ("Claude exited 2s after start, before it was ready, with nothing on its screen "
     "(spawn launcher exited with status 1)" + RETAINED,
     "startup", "Claude exited 2s after start, before it was ready, with nothing on its screen"),
    ("spawn launcher did not finish readiness checks within 120s", "startup",
     "spawn launcher did not finish readiness checks within 120s"),
    ("spawn launcher exited with status 1" + RETAINED, "launcher", ""),
    ("spawn launcher exited before a live tmux session was created", "launcher", ""),
    ("register_agent failed: refused", "registration", "register_agent failed: refused"),
    ("worktree checkout exited with status 128", "checkout", ""),
    ("dir does not exist: /home/fixture-user/projects/x", "settings", "dir does not exist: ~/projects/x"),
])
def test_describe_names_the_stage_and_only_the_cause(error, stage, reason):
    failure = spawn_failure.describe({"ok": False, "error": error}, home="/nonexistent-home")
    assert failure == {"stage": stage, "reason": reason, "log": "dashboard/logs/spawn.log"}
    assert stage in spawn_failure.STAGES


def test_clean_removes_personal_and_secret_looking_values():
    text = ("open /Users/fixture-user/vault/a.md as owner@example.com with token=abcdef "
            "and bearer xyz; key " + "Q" * 40 + "\n  next line")
    cleaned = spawn_failure.clean(text, home="/Users/fixture-user")
    assert cleaned == "open ~/vault/a.md as … with token=… and bearer …; key … next line"
    assert "\n" not in cleaned
    long = spawn_failure.clean("x " * 400, home="/nonexistent-home")
    assert len(long) == spawn_failure.MAX_REASON and long.endswith("…")


def test_log_line_points_to_spawn_log_without_a_cause():
    assert spawn_failure.log_line("FixtureCurie", "claude", {"stage": "launcher", "reason": ""}) == (
        "spawn failed: name=FixtureCurie provider=claude stage=launcher "
        "reason=no cause recorded; see dashboard/logs/spawn.log")


def test_helper_line_becomes_the_launcher_cause(tmp_path):
    log = tmp_path / "launch.log"
    log.write_text("=== spawn child=FixtureCurie ===\n"
                   "agentstack: cannot resolve repository metadata for invocation target\n")
    assert server._spawn_log_tail_and_reason(log)[1] == (
        "agentstack: cannot resolve repository metadata for invocation target")
    log.write_text("Error: first\nagentstack: second\n")
    assert server._spawn_log_tail_and_reason(log)[1] == "Error: first"


def test_failed_async_launch_is_recorded_once_with_its_cause(caplog, monkeypatch):
    monkeypatch.setattr(server, "_wsl_anchor_settle", lambda _name: None)
    name = "FixtureFailureCurie"
    server._spawn_launch_record(name, {"ok": True, "pending": True, "child_name": name,
                                       "provider": "claude"})
    with caplog.at_level(logging.WARNING):
        server._spawn_launch_record(name, {
            "ok": False, "child_name": name,
            "error": "agentstack: cannot resolve repository metadata for invocation target "
                     "(spawn launcher exited with status 1)" + RETAINED.replace("FixtureCurie", name),
            "detail": "private launcher output"})
    status = server.spawn_launch_status(name)
    assert status["state"] == "failed"
    assert status["failure"] == {
        "stage": "workspace",
        "reason": "agentstack: cannot resolve repository metadata for invocation target",
        "log": "dashboard/logs/spawn.log"}
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("spawn failed:")]
    assert lines == [f"spawn failed: name={name} provider=claude stage=workspace "
                     "reason=agentstack: cannot resolve repository metadata for invocation target"]


def test_phone_receipt_carries_stage_and_cleaned_text_but_not_detail():
    receipt = mobile_spawn.Receipt("a" * 32, 0.0)
    receipt.failed({"ok": True, "state": "failed", "result": {
        "ok": False, "detail": "/Users/fixture-user/private log",
        "failure": {"stage": "workspace", "reason": "cd /Users/fixture-user/x failed",
                    "log": "dashboard/logs/spawn.log"}}})
    public = receipt.public()
    assert public["failure_stage"] == "workspace"
    assert public["failure_text"] == "cd ~/x failed"
    assert "private" not in repr(public)
    unknown = mobile_spawn.Receipt("a" * 32, 0.0)
    unknown.failed({"ok": False, "failure": {"stage": "elsewhere", "reason": ""}})
    assert unknown.public() == {"state": "submitting", "failure_reason": "check_settings",
                                "failure_stage": "launcher"}


SHELLS = [shell for shell in ("/bin/bash", shutil.which("zsh")) if shell]


def _run_prelude(shell, tmp_path, helper_body, *, log=True, work_dir=None):
    helper = tmp_path / "helper.sh"
    helper.write_text(helper_body)
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path),
           "AGENTSTACK_LAUNCH_WORK_DIR": str(work_dir or tmp_path),
           "AGENTSTACK_LAUNCH_CONTEXT_HELPER": str(helper),
           "AGENTSTACK_LAUNCH_PROJECT_KEY": "fixture"}
    shell_log = tmp_path / "child.launch-shell.log"
    if log:
        env["AGENTSTACK_LAUNCH_SHELL_LOG"] = str(shell_log)
    done = subprocess.run([shell, "-c", _prelude() + ' echo "ran:$FIXTURE"'],
                          env=env, capture_output=True, text=True, timeout=30)
    return done, shell_log


@pytest.mark.parametrize("shell", SHELLS)
def test_prelude_keeps_a_failing_workspace_check_for_the_launcher(shell, tmp_path):
    done, shell_log = _run_prelude(shell, tmp_path, "echo 'agentstack: fixture failure' >&2; exit 3\n")
    assert done.returncode == 3
    assert "ran:" not in done.stdout
    assert "agentstack: fixture failure" in done.stderr
    assert shell_log.read_text() == "agentstack: fixture failure\nworkspace check failed (exit 3)\n"


@pytest.mark.parametrize("shell", SHELLS)
def test_prelude_success_still_shows_warnings_and_empties_the_log(shell, tmp_path):
    done, shell_log = _run_prelude(
        shell, tmp_path, "echo 'note: fixture warning' >&2; echo 'export FIXTURE=1'\n")
    assert done.returncode == 0
    assert done.stdout == "ran:1\n"
    assert "note: fixture warning" in done.stderr
    assert shell_log.read_text() == ""


@pytest.mark.parametrize("shell", SHELLS)
def test_prelude_without_a_log_and_with_a_missing_folder(shell, tmp_path):
    done, _ = _run_prelude(shell, tmp_path, "echo 'export FIXTURE=2'\n", log=False)
    assert (done.returncode, done.stdout) == (0, "ran:2\n")
    done, shell_log = _run_prelude(shell, tmp_path, "echo 'export FIXTURE=3'\n",
                                   work_dir=tmp_path / "missing")
    assert done.returncode != 0 and "ran:" not in done.stdout
    assert shell_log.read_text().splitlines()[-1] == f"cd to the working folder failed (exit {done.returncode})"


def _early_exit(tmp_path, shell_text, last_screen=""):
    log = tmp_path / "child.launch-shell.log"
    if shell_text is not None:
        log.write_text(shell_text)
    functions = "".join(_function(name) for name in (
        "pane_nonblank_tail", "pane_normalize_nbsp", "pane_diagnostic_lines",
        "spawn_note", "spawn_reason", "report_child_early_exit"))
    script = (functions + f'SPAWN_INCIDENT_LOG="{tmp_path}/incidents.log"\n'
              f'CHILD_SHELL_LOG="{log}"\nreport_child_early_exit Claude 2 "$1"\n')
    done = subprocess.run(["/bin/bash", "-c", script, "fixture", last_screen],
                          capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    assert not log.exists()
    return [line for line in done.stderr.splitlines() if line.startswith("[spawn_child] reason: ")]


def test_early_exit_reason_prefers_the_login_shell_output(tmp_path):
    reasons = _early_exit(tmp_path, "bash: /usr/local/bin/git: Bad CPU type in executable\n"
                                    "agentstack: cannot resolve repository metadata for invocation target\n"
                                    "workspace check failed (exit 1)\n")
    assert reasons == ["[spawn_child] reason: The agent's login shell stopped before Claude started: "
                       "agentstack: cannot resolve repository metadata for invocation target"]


def test_early_exit_reason_without_shell_output(tmp_path):
    assert _early_exit(tmp_path, None) == [
        "[spawn_child] reason: Claude exited 2s after start, before it was ready, with nothing on its screen"]
    assert _early_exit(tmp_path, "", "Welcome\nLogin expired\n") == [
        "[spawn_child] reason: Claude exited 2s after start, before it was ready. "
        "Last line on its screen: Login expired"]
