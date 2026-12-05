"""Antigravity resume must rebuild a leftover fixed-name launch config.

A stopped launch can leave ``<agent>.agy-config`` behind. The first resume used
to fail with ``EEXIST`` before writing any setting; only the cleanup that runs
after that failure removed the directory, so the user's second attempt
succeeded. Resume now rebuilds the directory, while a first spawn keeps the
strict existing behaviour and never removes data it did not create.
"""

from __future__ import annotations

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shlex
import stat
import subprocess
import sys
import threading

import pytest

from hooks import child_resume, gemini_interactive as agy
from test_cleanup_child_agent import HOOK as CLEANUP_HOOK, _arrange_child_state


NAME = "FixtureAgent"
PROJECT = "fixture-project"
SID = "75cea738-579c-4531-bebb-61dca40ab59f"
REGISTRATION = {"agent_id": 52, "agent_name": NAME, "project_key": PROJECT, "program": "antigravity"}
MCP = {"mcpServers": {"orrery-mail": {"command": "/fixture/mail", "args": []}}}
LAUNCHER = Path(__file__).resolve().parents[1] / "hooks" / "spawn_gemini_preregistered.sh"


def _history_text():
    return (
        "from dashboard.agy_history import DECODE_GROUP, decode_hooks\n"
        "GROUP = 'orrery-reader'\n"
        "HOOKS = ('SessionStart', 'PreInvocation')\n"
        f"def binding(*args): return {{'history_session_id': {SID!r}}}\n"
        "def confirm_resume(*args): return None\n"
    )


@pytest.fixture
def launch_config(tmp_path, monkeypatch):
    """A real history helper so the launch settings can be built."""
    history = tmp_path / "history.py"
    history.write_text(_history_text())
    monkeypatch.setattr(agy, "history_helper", lambda: history)
    monkeypatch.delenv("AGENTSTACK_HOME", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    return tmp_path / "runtime" / f"{NAME}.agy-config"


@pytest.fixture
def resumable(tmp_path, monkeypatch):
    """A retained ``worktree=False`` child ready for ``run()`` to resume."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setenv("AGENTSTACK_PROJECT_KEY", PROJECT)
    monkeypatch.setenv("AGENT_NAME", NAME)
    monkeypatch.setenv("AGENTSTACK_CHILD_RESUME_RETENTION_DAYS", "30")
    monkeypatch.setenv("AGENTSTACK_PYTHON", sys.executable)
    monkeypatch.setenv("TMUX_PANE", "%4")
    monkeypatch.setenv("AGENTSTACK_HOME", str(Path(__file__).resolve().parents[1]))

    cwd = (tmp_path / "test workspace").resolve()
    cwd.mkdir()
    history = tmp_path / "history.py"
    history.write_text(_history_text())
    monkeypatch.setattr(agy, "history_helper", lambda: history)

    runtime = tmp_path / "runtime"
    monkeypatch.setenv("AGENTSTACK_RUNTIME_DIR", str(runtime))
    source = tmp_path / "owner.token"
    source.write_text("fixture-credential")
    source.chmod(0o600)
    child_resume._atomic_json(Path(str(source) + ".binding.json"), REGISTRATION)
    agy.prepare(runtime, NAME, PROJECT, "FixtureParent", source=source, cwd=cwd,
                binary=sys.executable, model="gemini-fixture", effort="high",
                standalone=False, worktree=False)
    child_resume.mark_retired(runtime, NAME, retention_days=30)
    child_resume.begin_resume(runtime, NAME, agent_id=REGISTRATION["agent_id"],
                              project_key=PROJECT, program="antigravity")
    state = child_resume._load_state(runtime / "child-agents" / f"{NAME}.json")
    assert state["gemini_launch"]["worktree"] is False
    return runtime, cwd, state


@contextmanager
def _cleanup_mail(monkeypatch):
    """A fixture Mail endpoint so ``run()`` can reach the cleanup guard."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            method = request["params"]["name"]
            if method == "release_file_reservations":
                result = {"released": 0}
            elif method == "retire_agent":
                result = {"status": "retired", "agent_name": NAME, "project_key": PROJECT}
            elif method == "whois":
                result = {"name": NAME, "retired_at": "2026-12-05T00:00:00Z"}
            else:
                raise AssertionError(method)
            body = json.dumps({"result": result}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("AGENTSTACK_MCP_URL", f"http://127.0.0.1:{server.server_port}/mcp")
    monkeypatch.setenv("AGENTSTACK_MAIL_HTTP_BEARER_MODE", "disabled")
    try:
        yield
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _run_without_real_cli(monkeypatch, seen):
    """Keep ``run()`` on its real config/launch path, but replace the pane CLI."""
    real_check_output = subprocess.check_output

    def check_output(command, **kwargs):
        if isinstance(command, (list, tuple)) and command and command[0] == "tmux":
            return f"{NAME}|$8|1000|123\t%4|4242\n"
        if isinstance(command, (list, tuple)) and "prepare" in command:
            return "fixture-nonce\n"
        return real_check_output(command, **kwargs)

    def managed_resume(argv, *, env, runtime, name, identity, servers, previous_history,
                       steer_settings=None):
        config_dir = Path(argv[argv.index("--add-dir") + 1])
        seen["argv"] = argv
        seen["config_dir"] = config_dir
        seen["mcp"] = json.loads((config_dir / ".agents/mcp_config.json").read_text())
        seen["hooks"] = json.loads((config_dir / ".agents/hooks.json").read_text())
        seen["mode"] = stat.S_IMODE(config_dir.stat().st_mode)
        return 0

    monkeypatch.setattr(agy.subprocess, "check_output", check_output)
    monkeypatch.setattr(agy, "_run_managed_resume", managed_resume)
    monkeypatch.setattr(agy, "_steer_settings", lambda *args: None)


def test_leftover_real_directory_is_rebuilt_and_the_first_resume_proceeds(launch_config):
    directory = launch_config
    directory.mkdir(parents=True, mode=0o700)
    (directory / "stale-from-previous-launch").write_text("stale")
    (directory / ".agents").mkdir()
    (directory / ".agents/hooks.json").write_text("{}")

    agy._configure_launch_directory(directory, {"python": sys.executable, "standalone": True}, MCP,
                                    allow_leftover_dir=True)

    assert not (directory / "stale-from-previous-launch").exists()
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert json.loads((directory / ".agents/mcp_config.json").read_text()) == MCP
    hooks = json.loads((directory / ".agents/hooks.json").read_text())
    assert any(name.startswith("orrery-child") for name in hooks)
    for path in (directory / ".agents/mcp_config.json", directory / ".agents/hooks.json"):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_run_resume_reaches_the_same_conversation_after_a_leftover_directory(
        resumable, monkeypatch):
    runtime, cwd, _ = resumable
    directory = runtime / "child-agents" / f"{NAME}.agy-config"
    directory.mkdir(mode=0o700)
    (directory / "stale-from-previous-launch").write_text("stale")
    seen = {}
    _run_without_real_cli(monkeypatch, seen)
    monkeypatch.chdir(cwd)
    with _cleanup_mail(monkeypatch):
        assert agy.run(runtime, NAME, None, SID) == 0
    assert seen["argv"][-2:] == ["--conversation", SID]
    assert not (seen["config_dir"] / "stale-from-previous-launch").exists()
    assert "mcpServers" in seen["mcp"]
    assert any(name.startswith("orrery-child") for name in seen["hooks"])
    assert seen["mode"] == 0o700
    assert seen["mcp"]["mcpServers"]["orrery-mail"]["tools"]


def test_a_first_spawn_refuses_a_leftover_directory_without_removing_it(launch_config):
    directory = launch_config
    directory.mkdir(parents=True, mode=0o700)
    (directory / "keep.txt").write_text("keep")

    with pytest.raises(FileExistsError, match="already exists"):
        agy._configure_launch_directory(directory, {"python": sys.executable, "standalone": True}, MCP)

    assert (directory / "keep.txt").read_text() == "keep"


def test_run_first_spawn_refusal_survives_the_real_cleanup(resumable, monkeypatch):
    runtime, cwd, _ = resumable
    directory = runtime / "child-agents" / f"{NAME}.agy-config"
    directory.mkdir(mode=0o700)
    (directory / "keep.txt").write_text("keep")
    _run_without_real_cli(monkeypatch, {})
    monkeypatch.chdir(cwd)
    task = runtime.parent / "handoff"
    child_resume._atomic_json(task, {"message": {"content": "Fixture task"}})
    with _cleanup_mail(monkeypatch), pytest.raises(FileExistsError):
        agy.run(runtime, NAME, task)
    assert (directory / "keep.txt").read_text() == "keep"


def test_run_foreign_owner_refusal_preserves_state_and_directory(resumable, monkeypatch):
    runtime, cwd, state = resumable
    directory = runtime / "child-agents" / f"{NAME}.agy-config"
    directory.mkdir(mode=0o700)
    (directory / "keep.txt").write_text("keep")
    _run_without_real_cli(monkeypatch, {})
    real_getuid = os.getuid

    class ForeignOS:
        def __getattr__(self, name):
            return getattr(os, name)

        def getuid(self):
            return real_getuid() + 1

    monkeypatch.setattr(agy, "os", ForeignOS())
    monkeypatch.chdir(cwd)
    with _cleanup_mail(monkeypatch), pytest.raises(PermissionError, match="another user"):
        agy.run(runtime, NAME, None, SID)
    monkeypatch.setattr(agy, "os", os)
    assert (directory / "keep.txt").read_text() == "keep"
    retained = child_resume._load_state(runtime / "child-agents" / f"{NAME}.json")
    assert retained["registration_token"] == state["registration_token"]


@pytest.mark.parametrize("kind", ["symlink", "dangling", "file"])
def test_refused_artifacts_survive_the_cleanup_guard(kind, tmp_path, monkeypatch):
    with _arrange_child_state(tmp_path) as (agent_name, env, _artifacts):
        state_dir = Path(env["AGENTSTACK_RUNTIME_DIR"]) / "child-agents"
        config = state_dir / f"{agent_name}.agy-config"
        target = tmp_path / "real-config"
        if kind == "symlink":
            target.mkdir()
            (target / "keep.txt").write_text("keep")
            config.symlink_to(target, target_is_directory=True)
        elif kind == "dangling":
            config.symlink_to(target, target_is_directory=True)
        else:
            config.write_text("not a directory")
        monkeypatch.setenv("AGENTSTACK_CHILD_RESUME_RETENTION_DAYS", "30")

        result = subprocess.run(["/bin/bash", str(CLEANUP_HOOK), agent_name], cwd=tmp_path,
                                env=env, capture_output=True, text=True, timeout=30)

        assert result.returncode == 0, result.stderr
        if kind == "file":
            assert config.is_file() and config.read_text() == "not a directory"
        else:
            assert config.is_symlink()
        if kind == "symlink":
            assert (target / "keep.txt").read_text() == "keep"
        else:
            assert not target.exists()


@pytest.mark.parametrize("kind", ["symlink", "dangling", "file"])
def test_run_finally_keeps_refused_artifacts_intact(kind, resumable, monkeypatch):
    runtime, cwd, _ = resumable
    directory = runtime / "child-agents" / f"{NAME}.agy-config"
    target = runtime / "real-config"
    if kind == "symlink":
        target.mkdir()
        (target / "keep.txt").write_text("keep")
        directory.symlink_to(target, target_is_directory=True)
    elif kind == "dangling":
        directory.symlink_to(target, target_is_directory=True)
    else:
        directory.write_text("not a directory")

    _run_without_real_cli(monkeypatch, {})
    monkeypatch.chdir(cwd)
    with _cleanup_mail(monkeypatch), pytest.raises(ValueError):
        agy.run(runtime, NAME, None, SID)

    if kind == "file":
        assert directory.is_file() and directory.read_text() == "not a directory"
    else:
        assert directory.is_symlink()
    if kind == "symlink":
        assert (target / "keep.txt").read_text() == "keep"
    else:
        assert not target.exists()


def test_a_symlink_is_refused_and_its_target_is_untouched(launch_config):
    directory = launch_config
    directory.parent.mkdir(parents=True)
    target = directory.parent / "real-config"
    target.mkdir()
    (target / "keep.txt").write_text("keep")
    directory.symlink_to(target, target_is_directory=True)

    with pytest.raises(ValueError, match="symlink"):
        agy._configure_launch_directory(directory, {"python": sys.executable, "standalone": True}, MCP,
                                        allow_leftover_dir=True)

    assert directory.is_symlink()
    assert (target / "keep.txt").read_text() == "keep"
    assert sorted(path.name for path in target.iterdir()) == ["keep.txt"]


def test_another_file_type_is_refused_without_removing_it(launch_config):
    directory = launch_config
    directory.parent.mkdir(parents=True)
    directory.write_text("not a directory")

    with pytest.raises(ValueError, match="not a directory"):
        agy._configure_launch_directory(directory, {"python": sys.executable, "standalone": True}, MCP,
                                        allow_leftover_dir=True)

    assert directory.is_file()
    assert directory.read_text() == "not a directory"


def _run_spawn_cleanup_trap(tmp_path, *, preexisted, kind):
    """Run the launcher's real ``cleanup_failure`` body in isolation."""
    text = LAUNCHER.read_text(encoding="utf-8")
    cleanup = text[text.index("cleanup_failure() {"):text.index("trap cleanup_failure EXIT")]
    runtime = tmp_path / "runtime"
    state_dir = runtime / "child-agents"
    state_dir.mkdir(parents=True)
    config = state_dir / f"{NAME}.agy-config"
    target = tmp_path / "real-config"
    if kind == "real":
        config.mkdir()
        (config / "keep.txt").write_text("keep")
    elif kind == "symlink":
        target.mkdir()
        (target / "keep.txt").write_text("keep")
        config.symlink_to(target, target_is_directory=True)
    elif kind == "dangling":
        config.symlink_to(target, target_is_directory=True)
    else:
        config.write_text("not a directory")
    quoted = shlex.quote
    script = f"""
set -u
discard_launch_note() {{ :; }}
CHILD_NAME={quoted(NAME)}
RUNTIME_DIR={quoted(str(runtime))}
TASK_EVENT_FILE={quoted(str(tmp_path / "task-event"))}
RUNNER_FILE={quoted(str(tmp_path / "runner"))}
MCP_CONFIG={quoted(str(tmp_path / "mcp"))}
GIT_EXCLUDES_FILE={quoted(str(tmp_path / "excludes"))}
TASK_FILE={quoted(str(tmp_path / "task"))}
TMUX_STARTED=false
RESERVED=false
RESERVATION_TOKEN=
DURABLE_TOKEN=
INTERACTIVE=0
WORKTREE_CREATED=false
INTERACTIVE_PREPARED=true
STANDALONE=true
USE_WORKTREE=false
AGY_CONFIG_PREEXISTED={str(preexisted).lower()}
{cleanup}
false
cleanup_failure
"""
    result = subprocess.run(["/bin/bash", "-c", script], cwd=tmp_path, capture_output=True,
                            text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    return config, target


@pytest.mark.parametrize(("preexisted", "kind", "kept"), [
    (True, "real", True),
    (False, "real", False),
    (False, "symlink", True),
    (False, "dangling", True),
    (False, "file", True),
])
def test_preregistered_cleanup_trap_keeps_preexisting_artifacts(
        tmp_path, preexisted, kind, kept):
    config, target = _run_spawn_cleanup_trap(tmp_path, preexisted=preexisted, kind=kind)
    assert (config.exists() or config.is_symlink()) if kept else not config.exists()
    if kept and kind == "real":
        assert (config / "keep.txt").read_text() == "keep"
    if kept and kind == "symlink":
        assert (target / "keep.txt").read_text() == "keep"
    if kind == "dangling":
        assert not target.exists()


def test_preregistered_trap_marks_preexisting_before_preparing():
    text = LAUNCHER.read_text(encoding="utf-8")
    assert text.index("AGY_CONFIG_PREEXISTED=true") < text.rindex("INTERACTIVE_PREPARED=true")
