"""Regression coverage for Dashboard NEW AGENT Antigravity integration."""
from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import types

import pytest

import dashboard.provider_server as server
import dashboard.server as canonical_server
import dashboard.service_runner as service_runner
from hooks import child_tools


ROOT = pathlib.Path(__file__).resolve().parent.parent
ADAPTER = ROOT / "hooks" / "spawn_gemini_preregistered.sh"
gemini_runtime = sys.modules["_orrery_provider_dashboard_gemini"]
_REAL_RUN = subprocess.run
_REAL_POPEN = subprocess.Popen


@pytest.fixture(autouse=True)
def _no_live_gemini_catalog(monkeypatch):
    # Existing launch tests use static fixtures, never the developer's live agy CLI.
    monkeypatch.setattr(gemini_runtime, "_discover_models", lambda: ())


def _git(*args: str, cwd: pathlib.Path) -> str:
    result = _REAL_RUN(
        ["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid", *args],
        cwd=cwd, text=True, capture_output=True, check=True,
    )
    return result.stdout.strip()


def _executable(path: pathlib.Path, body: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    return path


def _make_repo(tmp_path: pathlib.Path, links: dict[str, str] | None = None,
               root_escape: bool = True) -> pathlib.Path:
    """A committed repository with one escaping and one internal symlink.

    ``links`` adds more symlinks (relative path -> target); ``{outside}`` in a
    target is the absolute outside directory, so it survives a worktree checkout.
    ``root_escape=False`` omits the top-level escape, which would otherwise
    already match a leading wildcard.
    """
    repo = tmp_path / "repo"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("outside\n", encoding="utf-8")
    (outside / "x").write_text("outside\n", encoding="utf-8")
    for relative in ("src/app.py", "tests/test_app.py", "docs/guide.md"):
        (repo / relative).parent.mkdir(parents=True, exist_ok=True)
        (repo / relative).write_text("x\n", encoding="utf-8")
    _git("init", "-q", str(repo), cwd=tmp_path)
    # Keep Git's background maintenance out of the dry-run side-effect snapshot.
    _git("config", "maintenance.auto", "false", cwd=repo)
    _git("config", "gc.auto", "0", cwd=repo)
    if root_escape:
        (repo / "escape").symlink_to(outside, target_is_directory=True)
    (repo / "src" / "shared").symlink_to("../docs", target_is_directory=True)
    for relative, target in (links or {}).items():
        (repo / relative).parent.mkdir(parents=True, exist_ok=True)
        (repo / relative).symlink_to(target.format(outside=outside))
    _git("add", "-A", cwd=repo)
    _git("commit", "-q", "-m", "fixture", cwd=repo)
    return repo


class _Launches:
    """Fake launcher processes keyed by script, with real git subprocesses."""

    def __init__(self) -> None:
        self.launched: list[tuple[list[str], dict]] = []
        self.registrations: dict[str, dict] = {}
        self.mcp_calls: list[tuple[str, dict]] = []
        self.blockers: dict[str, threading.Event] = {}
        self.started: dict[str, threading.Event] = {}
        self._lock = threading.Lock()

    def block(self, script: str) -> threading.Event:
        release = threading.Event()
        self.blockers[script] = release
        self.started[script] = threading.Event()
        return release

    def popen(self, args, **kwargs):
        args = list(args)
        if os.path.basename(str(args[0])) == "git":
            return _REAL_POPEN(args, **kwargs)
        with self._lock:
            self.launched.append((args, kwargs))
        release = self.blockers.get(args[0])
        if release is not None:
            self.started[args[0]].set()

        class Proc:
            pid = 424242

            def wait(self, timeout=None):
                if release is not None:
                    assert release.wait(timeout=10), "launcher was never released"
                return 0

        return Proc()

    def run(self, args, *a, **k):
        if args and args[0] == "tmux":
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
        return _REAL_RUN(args, *a, **k)

    def mcp(self, method, args, timeout=15):
        with self._lock:
            self.mcp_calls.append((method, dict(args)))
            if method == "whois" or "existing_agent_id" in args:
                return {"ok": True, "data": {"id": 17, "project_id": 3, "name": "Parent",
                                             "program": "claude-code", "model": "claude-opus-5-5"}}
            if method == "register_agent":
                self.registrations[args["name"]] = dict(args)
        data = {"id": 73, "name": args["name"], "registration_token": "server-child-token"} \
            if method == "register_agent" else {}
        if "peer_parent" in args:
            data["peer_parent"] = args["peer_parent"]
        return {"ok": True, "data": data}

    def for_script(self, script: str) -> list[tuple[list[str], dict]]:
        return [item for item in self.launched if item[0][0] == str(script)]


@pytest.fixture
def gemini_env(monkeypatch, tmp_path):
    repo = _make_repo(tmp_path)
    hooks = tmp_path / "agentstack" / "hooks"
    adapter = _executable(hooks / "spawn_gemini_preregistered.sh", "#!/bin/bash\n")
    home = tmp_path / "agentstack"
    for name in ("agentstack-gemini-child-mail", "agentstack-gemini-stream",
                 "agentstack-gemini-mcp"):
        _executable(home / "bin" / name, "#!/bin/sh\n")
    fake_bin = tmp_path / "fake-bin"
    _executable(fake_bin / "agy", "#!/bin/sh\n")
    _executable(fake_bin / "tmux", "#!/bin/sh\n")
    claude_launcher = _executable(tmp_path / "spawn_child.sh", "#!/bin/bash\n")
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "agent_token_Parent").write_text("parent-owner-token", encoding="utf-8")
    launches = _Launches()

    monkeypatch.setenv("PATH", f"{fake_bin}:{os.environ['PATH']}")
    monkeypatch.setenv("AGENTSTACK_HOME", str(home))
    monkeypatch.setenv("AGENTSTACK_PYTHON", sys.executable)
    monkeypatch.delenv("AGENTSTACK_GEMINI_BIN", raising=False)
    monkeypatch.delenv("AGENTSTACK_GEMINI_MODELS", raising=False)
    monkeypatch.setattr(server, "HOOKS_DIR", str(hooks))
    monkeypatch.setattr(server, "SPAWN_SCRIPT", str(claude_launcher))
    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(server, "HERE", str(tmp_path))
    monkeypatch.setattr(server, "_project_key", lambda: "/project")
    monkeypatch.setattr(server, "_spawn_name_status", lambda _: "available")
    monkeypatch.setattr(server, "_mcp_call", launches.mcp)
    monkeypatch.setattr(server.time, "sleep", lambda _: None)
    monkeypatch.setattr(server.subprocess, "Popen", launches.popen)
    monkeypatch.setattr(server.subprocess, "run", launches.run)
    return types.SimpleNamespace(
        repo=repo, adapter=adapter, home=home, runtime=runtime, tmp=tmp_path,
        claude_launcher=claude_launcher, launches=launches,
    )


def _gemini_payload(env, **extra) -> dict:
    payload = {
        "parent": "Parent",
        "name": "Sunny-Curie",
        "task": "implement the requested change",
        "dir": str(env.repo),
        "provider": "gemini",
        "model": "gemini-4-neon-high",
        "effort": "medium",
        "resources": "src/**, tests/**",
    }
    payload.update(extra)
    return payload


def test_gemini_dry_run_does_not_create_handoffs_or_launch(monkeypatch, gemini_env):
    def forbidden(*args, **kwargs):
        pytest.fail(f"Gemini preview attempted a side effect: {args!r}")

    monkeypatch.setattr(gemini_runtime, "_write_task_file", forbidden)
    monkeypatch.setattr(server, "_runtime_agent_token", forbidden)
    monkeypatch.setattr(server, "_mcp_call", forbidden)
    def read_only_run(args, *a, **k):
        if args and args[0] == "tmux":
            forbidden(args)
        return _REAL_RUN(args, *a, **k)

    monkeypatch.setattr(server.subprocess, "run", read_only_run)
    before = sorted(gemini_env.tmp.rglob("*"))
    result = server.do_spawn(_gemini_payload(gemini_env, dry_run=True, **{"async": True}))
    assert result["ok"] is True and result["dry_run"] is True
    assert result["provider"] == "gemini"
    assert result["model"] == "gemini-4-neon-medium"
    assert result["effort"] == "medium" and result["dir"] == str(gemini_env.repo)
    assert result["argv"] == [str(gemini_env.adapter), "--pre-registered", "Sunny-Curie",
                              "--child-token-file", "<child-token-file>", "--model",
                              "gemini-4-neon-medium", "--worktree",
                              "implement the requested change", str(gemini_env.repo)]
    assert result["launcher_env"]["AGENTSTACK_GEMINI_TASK_FILE"] == "<gemini-task-file>"
    assert gemini_env.launches.launched == [] and gemini_env.launches.mcp_calls == []
    assert sorted(gemini_env.tmp.rglob("*")) == before


def test_gemini_mac_spawn_passes_managed_screen_to_the_adapter(monkeypatch, gemini_env):
    monkeypatch.setattr(server.sys, "platform", "darwin")
    monkeypatch.setattr(server, "_child_tools_module", lambda: child_tools)
    monkeypatch.setattr(server, "PORT", 53162)
    monkeypatch.setenv("AGENTSTACK_PORT", "+9999")
    result = server.do_spawn(_gemini_payload(gemini_env, dry_run=True,
                                            tools={"screen": "read"}))
    assert result["ok"], result
    argv = result["argv"]
    assert argv[argv.index("--tools") + 1] == "screen:read:orrery-screen"
    assert result["launcher_env"]["AGENTSTACK_PORT"] == "53162"
    assert gemini_env.launches.launched == []


# --------------------------------------------------------------------------- #
# Catalog and the single explicit-effort policy owner
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("platform", ["darwin", "linux"])
@pytest.mark.parametrize("cli_available", [True, False])
def test_spawn_catalog_exposes_gemini_provider(monkeypatch, tmp_path, platform, cli_available):
    monkeypatch.setattr(gemini_runtime, "sys", types.SimpleNamespace(platform=platform))
    cli = tmp_path / "agy"
    if cli_available:
        _executable(cli, "#!/bin/sh\n")
    monkeypatch.setenv("AGENTSTACK_GEMINI_BIN", str(cli))
    monkeypatch.setattr(gemini_runtime, "_runtime_requirements", lambda base: ({}, "" if cli_available else "CLI missing"))
    monkeypatch.delenv("AGENTSTACK_GEMINI_MODELS", raising=False)
    monkeypatch.setattr(
        server,
        "_spawn_scientist_statuses",
        lambda _adjectives, scientists: {name: "unknown" for name in scientists},
    )
    data = server.spawn_names_payload()
    assert data["api"] == server.API_GENERATION
    assert data["supports_efficient_file_io"] is True
    gemini = next(provider for provider in data["providers"] if provider["id"] == "gemini")
    assert gemini == {
        "id": "gemini",
        "label": "Antigravity",
        "program": "antigravity",
        "harnesses": [{"id": "antigravity", "label": "Antigravity", "available": cli_available,
                       "default": cli_available, "reason": None if cli_available else "runtime_not_prepared"}],
        "models": ["gemini-4-neon-high", "gemini-4-neon-medium", "gemini-4-neon-low"],
        "default_model": "gemini-4-neon-high",
        "model_source": "bundled",
        "efforts": ["low", "medium", "high"],
        "model_efforts": {model: ["low", "medium", "high"] for model in (
            "gemini-4-neon-high", "gemini-4-neon-medium", "gemini-4-neon-low")},
        "effort_default": "high",
        "provider_key": "google",
        "capabilities": {
            "effort": True,
            "effort_required": True,
            "mcp": True,
            "resume": True,
            "runtime": True,
            "transcript": True,
            "standalone": True,
            "worktree_required": False,
            "resources_required": True,
        },
    }


@pytest.mark.parametrize(('status', 'unavailable'), [('stopped', True), ('debugging', True), ('ready', False), ('interop', False)])
def test_spawn_catalog_reports_my_chrome_health_for_managed_browser_harnesses(monkeypatch, status, unavailable):
    tools = server._child_tools_module()
    modes = {key:['off','temporary','personal'] for key in ('claude-code','codex','dsh','hermes','antigravity')}
    monkeypatch.setattr(server, '_is_wsl', lambda: True)
    monkeypatch.setattr(tools, 'native_codex_config', lambda **_: {})
    monkeypatch.setattr(tools, 'ego_state', lambda: {'state': 'unavailable', 'version': '', 'binary': ''}, raising=False)
    monkeypatch.setattr(tools, 'launch_browser_modes', lambda _, **options: modes)
    monkeypatch.setattr(server.chrome_readiness, '_windows_state', lambda browser=None: status)

    catalog = server._spawn_browser_catalog()
    assert catalog['browser_modes'] == modes
    if status == 'ready':
        assert 'personal_browser_status' not in catalog
    else:
        entries = catalog['personal_browser_status']
        assert entries.keys() == modes.keys() - {'claude-code'}
        assert all(entry['unavailable'] is unavailable for entry in entries.values())
        assert 'chrome://inspect/#remote-debugging' in entries['dsh']['reason']


@pytest.mark.parametrize(('failure', 'reason', 'socket_state'), [
    ('missing_executable', 'powershell_not_found', 'unknown'),
    ('socket_lookup', 'interop_socket_lookup_failed', 'unknown'),
    ('timeout', 'powershell_timeout', 'present'),
    ('start', 'powershell_start_failed', 'missing'),
    ('exit', 'powershell_nonzero_exit=7', 'unset'),
])
def test_windows_chrome_probe_logs_one_failure_and_reports_unverified(
        monkeypatch, tmp_path, caplog, failure, reason, socket_state):
    from dashboard import wsl_anchor

    probe = server.chrome_readiness
    monkeypatch.setattr(wsl_anchor, '_powershell',
                        lambda: None if failure == 'missing_executable' else 'powershell.exe')
    socket_path = tmp_path / 'private-socket'
    if socket_state == 'present':
        socket_path.touch()

    def interop_env(*, interactive=False):
        if failure == 'socket_lookup':
            raise OSError('private lookup error')
        return {} if socket_state == 'unset' else {'WSL_INTEROP': str(socket_path)}

    def run(command, *, timeout, **kwargs):
        if failure == 'timeout':
            assert timeout == probe._WINDOWS_PROCESS_TIMEOUT_SECONDS
            raise subprocess.TimeoutExpired(command, timeout)
        if failure == 'exit':
            raise subprocess.CalledProcessError(7, command, stderr='private stderr')
        assert failure == 'start'
        raise OSError('private start error')

    monkeypatch.setattr(wsl_anchor, 'interop_env', interop_env)
    monkeypatch.setattr(probe.subprocess, 'run', run)
    message, unavailable = probe.personal_browser_reason(wsl=True)
    assert message.startswith('ORRERY cannot check Windows Chrome from WSL.')
    assert unavailable is False
    assert [record.getMessage() for record in caplog.records] == [
        f'Windows Chrome check failed: {reason} (interop_socket={socket_state})'
    ]


def test_windows_chrome_retries_after_the_selected_socket_fails(monkeypatch):
    from dashboard import wsl_anchor

    choices = iter(("/fixture/broken_interop", "/fixture/working_interop"))
    monkeypatch.setattr(wsl_anchor, "_powershell", lambda: "powershell.exe")
    monkeypatch.setattr(wsl_anchor, "interop_env", lambda *, interactive=False: {"WSL_INTEROP": next(choices)})
    invalidated = []
    monkeypatch.setattr(wsl_anchor, "invalidate_interop", invalidated.append)
    calls = []

    def run(argv, *, env, timeout, **kwargs):
        calls.append(env["WSL_INTEROP"])
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(argv, timeout)
        return subprocess.CompletedProcess(argv, 0, "ready\n", "")

    monkeypatch.setattr(server.chrome_readiness.subprocess, "run", run)
    assert server.chrome_readiness.personal_browser_reason(wsl=True) == ("", False)
    assert calls == ["/fixture/broken_interop", "/fixture/working_interop"]
    assert invalidated == ["/fixture/broken_interop"]


@pytest.mark.parametrize(('installed_in', 'guidance'), [
    (None, 'Install Google Chrome'),
    ('system', 'Start Google Chrome'),
    ('user', 'Start Google Chrome'),
])
def test_mac_my_chrome_distinguishes_missing_and_stopped(monkeypatch, tmp_path, installed_in, guidance):
    probe = server.chrome_readiness
    applications = {'system': tmp_path / 'Applications', 'user': tmp_path / 'home/Applications'}
    monkeypatch.setattr(probe, '_MAC_APPLICATIONS', applications['system'])
    monkeypatch.setattr(probe.Path, 'home', lambda: tmp_path / 'home')
    monkeypatch.setattr(probe.subprocess, 'run', lambda *a, **k: types.SimpleNamespace(returncode=1))
    (applications['system'] / 'Brave Browser.app').mkdir(parents=True)
    if installed_in:
        executable = applications[installed_in] / 'Google Chrome.app/Contents/MacOS/Google Chrome'
        executable.parent.mkdir(parents=True)
        executable.touch()
        executable.chmod(0o700)

    reason, unavailable = probe.personal_browser_reason(wsl=False)
    assert guidance in reason
    assert 'chrome://inspect/#remote-debugging' in reason
    assert unavailable is True


@pytest.mark.parametrize(('marker', 'status', 'expected'), [
    (None, None, 'debugging'),
    ('12345\n', ConnectionRefusedError, 'debugging'),
    ('12345\n', TimeoutError, 'reply_timeout'),
    ('12345\n/devtools/browser/fixture\n', 404, 'approval'),
    ('12345\n/unexpected\n', 404, 'unknown'),
    ('12345\n', 200, 'ready'),
])
def test_mac_my_chrome_requires_a_devtools_reply(
        monkeypatch, tmp_path, marker, status, expected):
    probe = server.chrome_readiness
    monkeypatch.setattr(probe.Path, 'home', lambda: tmp_path)
    monkeypatch.setattr(probe.subprocess, 'run', lambda *a, **k: types.SimpleNamespace(returncode=0))
    if marker is not None:
        path = tmp_path / 'Library/Application Support/Google/Chrome/DevToolsActivePort'
        path.parent.mkdir(parents=True)
        path.write_text(marker)

    class Connection:
        def __init__(self, address, port, *, timeout):
            assert (address, port) == ('127.0.0.1', 12345)

        def request(self, method, path):
            assert (method, path) == ('GET', '/json/version')
            if isinstance(status, type):
                raise status

        def getresponse(self):
            return types.SimpleNamespace(status=status, read=lambda _: b'{"Browser":"Chrome/144","Protocol-Version":"1.3"}')

        def close(self):
            pass

    monkeypatch.setattr(probe.http.client, 'HTTPConnection', Connection)
    assert probe._mac_state() == expected


@pytest.mark.parametrize('status', ['ready', 'approval', 'reply_timeout'])
def test_wsl_my_chrome_probe_reports_the_devtools_reply(monkeypatch, status):
    probe = server.chrome_readiness

    def run(argv, **kwargs):
        assert '/json/version' in argv[-1] and 'TcpClient' not in argv[-1]
        return types.SimpleNamespace(stdout=status)

    monkeypatch.setattr(probe.subprocess, 'run', run)
    assert probe._windows_chrome_state('/fixture/powershell.exe', {}) == status


def test_spawn_catalog_marks_gemini_unavailable_before_launch(monkeypatch, tmp_path):
    cli = _executable(tmp_path / "agy", "#!/bin/sh\n")
    monkeypatch.setenv("AGENTSTACK_GEMINI_BIN", str(cli))
    monkeypatch.setattr(gemini_runtime, "_runtime_requirements", lambda base: ({}, "spawn adapter missing"))
    gemini = next(provider for provider in server.spawn_names_payload()["providers"]
                  if provider["id"] == "gemini")
    assert gemini["harnesses"] == [
        {"id": "antigravity", "available": False, "reason": "runtime_not_prepared"},
    ]


def test_argon_from_cli_uses_selected_effort_in_launch(gemini_env, monkeypatch):
    monkeypatch.setattr(gemini_runtime, "_discover_models", lambda: (
        "gemini-4-argon-medium", "gemini-4-argon-high", "gemini-4-argon-low"))
    model_list, error = gemini_runtime._gemini_models(server)
    assert error == "" and "gemini-4-argon-medium" in model_list
    result = server.do_spawn(_gemini_payload(
        gemini_env, model="gemini-4-argon-medium", effort="high", dry_run=True))
    assert result["ok"] is True
    assert result["model"] == "gemini-4-argon-high"
    assert result["argv"][result["argv"].index("--model") + 1] == "gemini-4-argon-high"


def test_unlisted_formal_gemini_model_is_rejected_before_launch(gemini_env, monkeypatch):
    monkeypatch.setattr(gemini_runtime, "_discover_models", lambda: ("gemini-4-neon-high",))
    result = server.do_spawn(_gemini_payload(
        gemini_env, model="gemini-future-99-high", effort="high", dry_run=True))
    assert result == {
        "ok": False,
        "error": "model not allowed for provider gemini: gemini-future-99-high",
    }
    assert gemini_env.launches.launched == [] and gemini_env.launches.mcp_calls == []


def test_spawn_catalog_honors_gemini_model_override(monkeypatch):
    monkeypatch.setenv("AGENTSTACK_GEMINI_MODELS", "gemini-test-a, gemini-test-b")
    gemini = next(
        provider for provider in server.spawn_names_payload()["providers"]
        if provider["id"] == "gemini"
    )
    assert gemini["models"] == ["gemini-test-a", "gemini-test-b"]
    assert gemini["default_model"] == "gemini-test-a"


def test_effort_policy_has_one_owner(monkeypatch, tmp_path):
    entrypoint = (ROOT / "dashboard" / "provider_server.py").read_text(encoding="utf-8")
    assert "effort_required" not in entrypoint
    assert "effort_default" not in entrypoint

    # Flipping the one declaration moves catalog, validation, and UI together.
    monkeypatch.setitem(gemini_runtime.CAPABILITIES, "effort_required", False)
    gemini = next(
        provider for provider in server.spawn_names_payload()["providers"]
        if provider["id"] == "gemini"
    )
    assert gemini["capabilities"]["effort_required"] is False
    assert gemini["effort_default"] == "high"
    result = server.do_spawn({
        "parent": "Parent", "task": "work", "dir": str(tmp_path),
        "provider": "gemini", "model": "gemini-4-neon-high",
    })
    assert result["ok"] is False
    assert result["error"].startswith("resources required for provider gemini. ")
    assert '"resources": "docs/notes.md,src"' in result["error"]


def test_direct_cli_launchers_keep_historical_high_effort_fallback():
    assert 'GEMINI_EFFORT="${AGENTSTACK_GEMINI_EFFORT:-high}"' in (
        ROOT / "bin" / "agent-start-gemini").read_text(encoding="utf-8")
    for path in (ROOT / "hooks" / "spawn_gemini_child.sh", ADAPTER):
        assert 'EFFORT="${AGENTSTACK_GEMINI_EFFORT:-high}"' in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("kernel", ["Darwin", "Linux"])
def test_direct_gemini_delegation_passes_tools_to_the_interactive_adapter(tmp_path, kernel):
    repo = _make_repo(tmp_path)
    home = tmp_path / "install"
    fake_bin = tmp_path / "bin"
    _executable(fake_bin / "agy", "#!/bin/sh\n")
    _executable(fake_bin / "tmux", "#!/bin/sh\n")
    _executable(fake_bin / "uname", f"#!/bin/sh\nprintf '%s\\n' {kernel}\n")
    hooks = home / "hooks"
    hooks.mkdir(parents=True)
    shutil.copy2(ROOT / "hooks" / "child_tools.py", hooks / "child_tools.py")
    for helper in ("agentstack-gemini-child-mail", "agentstack-gemini-stream", "agentstack-gemini-mcp"):
        _executable(home / "bin" / helper, "#!/bin/sh\n")
    _executable(home / "bin/agentstack-preregister-child", "#!/bin/sh\nprintf '%s\\n' FixtureAgent\n")
    adapter = hooks / "spawn_gemini_preregistered.sh"
    _executable(adapter, "#!/bin/sh\nprintf '%s\\n' \"$@\" > \"$FIXTURE_ADAPTER_ARGS\"\n")
    out = tmp_path / "adapter-args"
    env = {
        **{key: value for key, value in os.environ.items() if not key.startswith("AGENTSTACK_")},
        "HOME": str(tmp_path),
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "PARENT_AGENT": "FixtureParent",
        "AGENTSTACK_HOME": str(home),
        "AGENTSTACK_LABEL_PREFIX": "org.agentstack.test.gemini-adapter",
        "AGENTSTACK_HOOKS_DIR": str(hooks),
        "AGENTSTACK_RUNTIME_DIR": str(tmp_path / "runtime"),
        "AGENTSTACK_PROJECT_KEY": "/fixture-project",
        "AGENTSTACK_PYTHON": sys.executable,
        "FIXTURE_ADAPTER_ARGS": str(out),
    }
    result = _REAL_RUN(["/bin/bash", str(ROOT / "hooks/spawn_gemini_child.sh"),
                        "--resources", "src/**", "--tools", "browser-mode:temporary", "Fixture task", str(repo)],
                       env=env, text=True, capture_output=True, timeout=20)
    assert result.returncode == 0, result.stderr
    argv = out.read_text().splitlines()
    assert argv[argv.index("--tools") + 1] == "browser-mode:temporary"
    assert argv[-2:] == ["", str(repo.resolve())]


def test_gemini_spawn_requires_declared_resources(tmp_path):
    result = server.do_spawn({
        "parent": "Parent-Curie",
        "task": "inspect the dashboard",
        "dir": str(tmp_path),
        "provider": "gemini",
        "model": "gemini-4-neon-high",
        "effort": "high",
    })
    assert result["ok"] is False
    assert result["error"].startswith("resources required for provider gemini. ")
    assert '"resources": "docs/notes.md,src"' in result["error"]


def test_gemini_spawn_lists_both_missing_fields(tmp_path):
    result = server.do_spawn({"parent": "FixtureParent", "task": "inspect",
                              "dir": str(tmp_path), "provider": "gemini",
                              "model": "gemini-4-neon-high"})
    assert result["missing"] == ["effort", "resources"]
    assert "effort and resources required" in result["error"]


def test_gemini_spawn_requires_explicit_effort(tmp_path):
    result = server.do_spawn({
        "parent": "Parent-Curie",
        "task": "inspect the dashboard",
        "dir": str(tmp_path),
        "provider": "gemini",
        "model": "gemini-4-neon-high",
        "resources": "src/**",
    })
    assert result == {"ok": False, "error": "effort required for provider gemini"}


def test_gemini_spawn_rejects_standalone_on_unsupported_os_and_invalid_engine_options(tmp_path, monkeypatch):
    monkeypatch.setattr(gemini_runtime, "sys", types.SimpleNamespace(platform="freebsd"))
    common = {
        "parent": "Parent-Curie",
        "task": "inspect the dashboard",
        "dir": str(tmp_path),
        "provider": "gemini",
        "resources": "src/**",
    }
    # Standalone is rejected before the explicit-effort requirement.
    assert server.do_spawn({**common, "standalone": True}) == {
        "ok": False,
        "error": "standalone not supported for provider gemini",
    }
    assert server.do_spawn({**common, "standalone": "yes"}) == {
        "ok": False, "error": "standalone must be boolean",
    }
    bad_model = server.do_spawn({**common, "model": "foreign-not-allowed", "effort": "high"})
    assert bad_model["error"] == "model not allowed for provider gemini: foreign-not-allowed"
    bad_effort = server.do_spawn({**common, "effort": "max"})
    assert bad_effort["error"] == "effort not allowed for provider gemini: max"
    assert server.do_spawn({**common, "effort": "high", "parent": ""}) == {
        "ok": False, "error": "parent name invalid",
    }


def test_native_providers_keep_canonical_validation():
    for module in (server, canonical_server):
        assert module.do_spawn({"parent": "P", "task": "w", "provider": "claude",
                                "model": "claude-haiku-4-5-20251001", "effort": "high"}) == {
            "ok": False, "error": "effort not supported for model: claude-haiku-4-5-20251001",
        }
        assert module.do_spawn({"parent": "P", "task": "w", "provider": "codex",
                                "model": "gemini-4-neon-high"})["error"] == (
            "invalid Codex model ID; use sol / luna / astra / terra / gpt-<id>")
    result = canonical_server.do_spawn({"parent": "P", "task": "w", "provider": "gemini"})
    assert result["ok"] is False
    assert result["error"].startswith("provider not allowed: gemini. Use one of: claude, codex")


@pytest.mark.parametrize("provider", ["antigravity", "dsh", "hermes", "unknown"])
def test_provider_hint_reuses_configured_connections(monkeypatch, provider):
    calls = []

    def catalog():
        calls.append(True)
        return [{"id": "deepseek"}, {"id": "local-test"}]

    monkeypatch.setattr(server, "_spawn_catalog_providers", catalog)
    result = server.do_spawn({"parent": "P", "task": "w", "provider": provider})
    assert result["ok"] is False
    if provider in ("dsh", "hermes"):
        assert f"{provider} is a harness. Use one of: claude, codex, gemini, deepseek, strata" in result["error"]
        assert not calls
        return
    assert result["error"].startswith(
        f"provider not allowed: {provider}. Use one of: claude, codex, gemini, deepseek, strata, local-test.")
    assert calls == [True]
    if provider == "antigravity":
        assert '"provider": "gemini"' in result["error"]


# --------------------------------------------------------------------------- #
# Model collisions and platform precedence
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("override, provider", [
    ("gemini-test-a,claude-opus-5", "claude"),
    ("gpt-5.6-sol", "codex"),
])
def test_gemini_model_collision_fails_closed(monkeypatch, tmp_path, override, provider):
    monkeypatch.setenv("AGENTSTACK_GEMINI_MODELS", override)
    ids = [item["id"] for item in server.spawn_names_payload()["providers"]]
    assert "gemini" not in ids and {"claude", "codex"} <= set(ids)
    colliding = override.split(",")[-1]
    result = server.do_spawn({
        "parent": "Parent", "task": "work", "dir": str(tmp_path),
        "provider": "gemini", "model": colliding, "effort": "high", "resources": "src/**",
    })
    assert result == {
        "ok": False,
        "error": "provider gemini unavailable: model allow-list for provider gemini "
                 f"collides with provider {provider}: {colliding}",
    }


def test_gemini_rejects_future_gpt_namespace_even_when_allowlisted(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTSTACK_GEMINI_MODELS", "gpt-future-not-in-codex-catalog")
    ids = [item["id"] for item in server.spawn_names_payload()["providers"]]
    assert "gemini" not in ids
    result = server.do_spawn({
        "parent": "Parent", "task": "work", "dir": str(tmp_path),
        "provider": "gemini", "model": "gpt-future-not-in-codex-catalog",
        "effort": "high", "resources": "src/**",
    })
    assert result == {
        "ok": False,
        "error": "provider gemini unavailable: model allow-list for provider gemini "
                 "collides with provider codex: gpt-future-not-in-codex-catalog",
    }


def test_platform_unavailable_takes_precedence_for_gemini(monkeypatch):
    monkeypatch.setattr(
        server, "_spawn_unavailable_error",
        lambda: {"ok": False, "error": "unavailable on this platform"},
    )
    assert server.do_spawn({"provider": "gemini", "standalone": "bad"}) == {
        "ok": False, "error": "unavailable on this platform",
    }

    base = types.SimpleNamespace(
        spawn_names_payload=lambda: {"unavailable": "unavailable on this platform", "names": []},
    )
    gemini_runtime._install_catalog(base, gemini_runtime._Integration(base))
    assert base.spawn_names_payload() == {
        "unavailable": "unavailable on this platform", "names": [],
    }


# --------------------------------------------------------------------------- #
# Resource isolation
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("raw", [
    "/etc/passwd",
    "src/**,/tmp/**",
    "../outside/**",
    "src/../../outside",
    "~/secrets",
    "~root/.ssh",
    "src/\x00x",
    "src/**\n,tests/**",
    "src\\..\\x",
    ".git/config",
    "src/.GIT/hooks",
    "-rf",
    "./-rf",
    ".//--ttl=1",
    "src/**,./-rf",
    ".",
    "./",
])
def test_unsafe_resource_declarations_are_rejected(raw):
    with pytest.raises(ValueError):
        gemini_runtime.normalize_resources(raw)
    with pytest.raises(ValueError):
        gemini_runtime.normalize_resources(raw.split(","))


@pytest.mark.parametrize("item", [None, True, 1, {}, ["src/**"]])
def test_resource_arrays_require_strings(item):
    with pytest.raises(ValueError, match="elements must be strings"):
        gemini_runtime.normalize_resources(["src/**", item])


@pytest.mark.parametrize("raw", [[], [" ", ""], ["x" * 1025], [str(i) for i in range(65)]])
def test_resource_arrays_enforce_declaration_limits(raw):
    with pytest.raises(ValueError):
        gemini_runtime.normalize_resources(raw)


@pytest.mark.parametrize("raw", ["./-rf", ".//--ttl=1", "src/**,./-rf"])
def test_leading_dash_is_rejected_after_normalization_by_both_validators(tmp_path, raw):
    item = raw.split(",")[-1]
    with pytest.raises(ValueError, match=re.escape(f"resource must not start with '-': {item}")):
        gemini_runtime.normalize_resources(raw)
    result = _adapter_validator(raw, _make_repo(tmp_path))
    assert (result.returncode, result.stdout) == (2, "")
    assert result.stderr == f"spawn_gemini_preregistered.sh: unsafe resource declaration: {item}\n"


def test_resource_declarations_have_one_canonical_form():
    raw = " src/** , ./tests//unit/ ,src/**,docs/*.md"
    for resources in (raw, raw.split(",")):
        assert gemini_runtime.normalize_resources(resources) == "src/**,tests/unit,docs/*.md"
    with pytest.raises(ValueError, match="resources required"):
        gemini_runtime.normalize_resources(" , ")


def test_resource_boundary_rejects_symlink_escape_and_accepts_safe_globs(tmp_path):
    repo = _make_repo(tmp_path)
    check = gemini_runtime.resource_boundary_error
    for escaping in ("escape", "escape/**", "escape/secret.txt", "e*/**"):
        assert "escapes the repository root" in check(str(repo), escaping), escaping
    for safe in ("src/**", "tests/**,docs/*.md", "src/shared/**", "src/*",
                 "not-yet-created/**"):
        assert check(str(repo), safe) == "", safe


@pytest.mark.parametrize("resource", [".g*", "[.]git", "*", "**"])
def test_resource_boundary_rejects_globs_covering_source_git_metadata(tmp_path, resource):
    repo = _make_repo(tmp_path)
    assert gemini_runtime.resource_boundary_error(str(repo), resource) == (
        f"resource must not cover git metadata: {resource} (.git)"
    )


def test_resource_boundary_rejects_globs_covering_git_metadata_symlink(tmp_path):
    repo = _make_repo(tmp_path)
    git_dir = repo / ".git"
    git_store = repo / ".git-store"
    git_dir.rename(git_store)
    git_dir.symlink_to(git_store, target_is_directory=True)
    for resource in (".g*", "[.]git", "*", "**"):
        assert gemini_runtime.resource_boundary_error(str(repo), resource) == (
            f"resource must not cover git metadata: {resource} (.git)"
        )


# A tracked ``src/meta -> ../.git`` aliases Git metadata under names that never
# spell ``.git``; each resource reaches the alias through a different check.
_GIT_ALIAS_RESOURCES = ["src/meta", "src/meta/*", "src/*/HEAD", "src/**"]


def _git_alias_root(tmp_path: pathlib.Path, kind: str) -> pathlib.Path:
    """A checkout whose ``.git`` is a directory, a gitdir file, or a symlink.

    ``file`` is a real ``git worktree add`` checkout of the source repository;
    ``symlink`` renames the source ``.git`` to a store and links it back.
    """
    repo = _make_repo(tmp_path, {"src/meta": "../.git"}, root_escape=False)
    if kind == "file":
        worktree = tmp_path / "linked"
        _git("worktree", "add", "-q", str(worktree), cwd=repo)
        assert (worktree / ".git").is_file()
        assert (worktree / "src" / "meta").is_symlink()
        return worktree
    if kind == "symlink":
        (repo / ".git").rename(repo / ".git-store")
        (repo / ".git").symlink_to(".git-store", target_is_directory=True)
    return repo


def _adapter_validator(resources: str, root: pathlib.Path) -> subprocess.CompletedProcess:
    """Run the adapter's embedded resource validator exactly as the script does."""
    match = re.search(
        r"validate_resources\(\) \{\n[^\n]*<<'PY'\n(.*?)\nPY\n",
        ADAPTER.read_text(encoding="utf-8"), re.S,
    )
    assert match, "embedded validator not found"
    return _REAL_RUN([sys.executable, "-", resources, str(root), "true"], input=match.group(1),
                     text=True, capture_output=True, timeout=60, check=False)


@pytest.mark.parametrize("kind", ["directory", "file", "symlink"])
@pytest.mark.parametrize("resource", _GIT_ALIAS_RESOURCES)
def test_resource_boundary_rejects_symlink_aliases_of_git_metadata(tmp_path, kind, resource):
    root = _git_alias_root(tmp_path, kind)
    error = f"resource must not cover git metadata: {resource} (src/meta)"
    assert gemini_runtime.resource_boundary_error(str(root), resource) == error
    result = _adapter_validator(resource, root)
    assert result.returncode == 2, result.stdout
    assert result.stderr == f"spawn_gemini_preregistered.sh: {error}\n"


def test_git_alias_checks_keep_escape_precedence_and_safe_symlinks(tmp_path):
    repo = _make_repo(tmp_path, {
        "src/meta": "../.git",
        "src/hub": "../.github",
        "src/ignore": "../.gitignore",
        "src/loop": "../src",
        "src/dangling": "../.git-not-here",
    }, root_escape=False)
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / ".gitignore").write_text("*.pyc\n", encoding="utf-8")
    (repo / ".git" / "leak").symlink_to(tmp_path / "outside", target_is_directory=True)
    runtime = gemini_runtime.resource_boundary_error
    for resource in ("src/hub/**", "src/h*/workflows", "src/ignore", "src/loop/app.py",
                     "src/s*/**", "src/dangling/new", "not-yet-created/**",
                     "src/meta-new/**"):
        assert runtime(str(repo), resource) == "", resource
        result = _adapter_validator(resource, repo)
        assert (result.returncode, result.stderr) == (0, ""), resource
    # An outside symlink reached through the alias still reports the escape.
    resource = "src/meta/leak/*"
    assert runtime(str(repo), resource) == (
        f"resource escapes the repository root through a symlink: {resource}"
    )
    result = _adapter_validator(resource, repo)
    assert result.returncode == 2
    assert result.stderr == (
        f"spawn_gemini_preregistered.sh: resource escapes the worktree through a symlink: {resource}\n"
    )
    # The alias is still found below safe internal symlinks, whichever path reaches it.
    for resource in ("src/**", "src/loop/*/HEAD"):
        assert runtime(str(repo), resource).startswith(
            f"resource must not cover git metadata: {resource} ("), resource
        assert _adapter_validator(resource, repo).returncode == 2, resource


# Symlinks below the literal prefix and first wildcard level. Each escape is
# reached only through a deeper wildcard, ``**``, a matched directory, or an
# internal symlink; the checks used to stop at the first wildcard level.
_DEEP_ESCAPES = [
    ("src/**", {"src/sub/escape": "{outside}"}, "src/sub/escape"),
    ("*/x", {"a/x": "{outside}/x"}, "a/x"),
    ("src/*/*/x", {"src/a/b": "{outside}"}, "src/a/b"),
    ("src/**/*.py", {"src/deep/er/leak.py": "{outside}/x"}, "src/deep/er/leak.py"),
    ("src/*", {"src/sub/escape": "{outside}"}, "src/sub/escape"),
    ("src", {"src/sub/escape": "{outside}"}, "src/sub/escape"),
    ("src/**", {"docs/deep/escape": "{outside}"}, "src/shared/deep/escape"),
]


@pytest.mark.parametrize("resource, links, where", _DEEP_ESCAPES)
def test_resource_boundary_rejects_deep_symlink_escape(tmp_path, resource, links, where):
    repo = _make_repo(tmp_path, links, root_escape=False)
    assert gemini_runtime.resource_boundary_error(str(repo), resource) == (
        f"resource escapes the repository root through a symlink: {resource} ({where})"
    )


def test_resource_boundary_accepts_deep_internal_symlinks_and_cycles(tmp_path):
    repo = _make_repo(tmp_path, {
        "src/pkg/deep/docs": "../../../docs",
        "src/pkg/deep/loop": "../..",
        "src/pkg/self": ".",
        "src/pkg/dangling": "missing-inside",
        "tests/unit/fixture.py": "../test_app.py",
    })
    (repo / "src" / "pkg" / "deep" / "mod.py").write_text("x\n", encoding="utf-8")
    check = gemini_runtime.resource_boundary_error
    for safe in ("src/**", "src/**/*.py", "src/*/deep/**", "tests/**", "src",
                 "src/pkg/deep/docs/*.md", "src/pkg/*/loop/**"):
        assert check(str(repo), safe) == "", safe
    # An escape behind an internal link is still found, whichever path reaches it.
    (repo / "docs" / "leak").symlink_to(tmp_path / "outside")
    error = check(str(repo), "src/pkg/**")
    assert error.startswith("resource escapes the repository root through a symlink: src/pkg/** (")
    assert error.endswith("/leak)")


def test_resource_boundary_walk_is_bounded_and_fails_closed(tmp_path, monkeypatch):
    repo = _make_repo(tmp_path)
    for index in range(20):
        (repo / "src" / "wide" / f"f{index}").mkdir(parents=True)
    check = gemini_runtime.resource_boundary_error
    monkeypatch.setattr(gemini_runtime, "_MAX_BOUNDARY_ENTRIES", 10)
    assert check(str(repo), "src/**").startswith("resource covers too many paths")
    assert check(str(repo), "docs/*.md") == ""
    monkeypatch.undo()
    if os.geteuid() == 0:
        pytest.skip("root can read unreadable directories")
    locked = repo / "src" / "locked"
    locked.mkdir()
    locked.chmod(0)
    try:
        assert check(str(repo), "src/**") == (
            "could not verify the repository boundary for resource: src/** (src/locked)"
        )
        assert check(str(repo), "tests/**") == ""
    finally:
        locked.chmod(0o755)


# Default APFS is case- and normalization-insensitive: ``.GI?`` opens ``.git``
# and ``SR?`` opens ``src``.  Components are matched on names alone, so every
# case below holds on case-sensitive filesystems as well.
@pytest.mark.parametrize("resource, where", [
    (".GI?/config", ".git/config"),
    (".G*/config", ".git/config"),
    ("[.]GIT/HEAD", ".git/HEAD"),
    (".Gi[t]/objects/**", ".git/objects"),
    (".G?T", ".git"),
])
def test_case_variant_globs_cannot_cover_git_metadata(tmp_path, resource, where):
    repo = _make_repo(tmp_path, root_escape=False)
    error = f"resource must not cover git metadata: {resource} ({where})"
    assert gemini_runtime.resource_boundary_error(str(repo), resource) == error
    result = _adapter_validator(resource, repo)
    assert result.returncode == 2, result.stdout
    assert result.stderr == f"spawn_gemini_preregistered.sh: {error}\n"


def test_case_variant_globs_cover_linked_worktree_gitdir_file(tmp_path):
    repo = _make_repo(tmp_path, root_escape=False)
    worktree = tmp_path / "linked"
    _git("worktree", "add", "-q", str(worktree), cwd=repo)
    assert (worktree / ".git").is_file()
    for resource in (".G?T", ".g?T/**", "[.]Git"):
        error = f"resource must not cover git metadata: {resource} (.git)"
        assert gemini_runtime.resource_boundary_error(str(worktree), resource) == error
        result = _adapter_validator(resource, worktree)
        assert result.returncode == 2, resource
        assert result.stderr == f"spawn_gemini_preregistered.sh: {error}\n", resource


# Each escape is reachable only through a name the filesystem folds together:
# a case variant, a class that excludes one case (``[!s]`` admits ``S``), a
# character that folds to two (``ß`` opens ``ss``), or another normal form.
@pytest.mark.parametrize("resource, links, where", [
    ("SR?/**", {"src/sub/escape": "{outside}"}, "src/sub/escape"),
    ("[!s]RC/**", {"src/sub/escape": "{outside}"}, "src/sub/escape"),
    ("*/SUB/ESCAPE", {"src/sub/escape": "{outside}"}, "src/sub/escape"),
    ("docs/?/**", {"docs/ss/escape": "{outside}"}, "docs/ss/escape"),
    ("doc?/cafe\u0301/**", {"docs/caf\u00e9/escape": "{outside}"}, "docs/caf\u00e9/escape"),
])
def test_folded_globs_cannot_reach_symlink_escape(tmp_path, resource, links, where):
    repo = _make_repo(tmp_path, links, root_escape=False)
    error = f"{resource} ({where})"
    assert gemini_runtime.resource_boundary_error(str(repo), resource) == (
        f"resource escapes the repository root through a symlink: {error}"
    )
    result = _adapter_validator(resource, repo)
    assert result.returncode == 2, result.stdout
    assert result.stderr == (
        f"spawn_gemini_preregistered.sh: resource escapes the worktree through a symlink: {error}\n"
    )


def test_case_variant_globs_keep_safe_neighbours_allowed(tmp_path):
    repo = _make_repo(tmp_path, root_escape=False)
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / ".gitignore").write_text("*.pyc\n", encoding="utf-8")
    for resource in (".GI?HUB/**", ".GIT?*", ".GITHUB/**", "[.]GITHUB/*", "SR?/**",
                     "S[!r]C/*.PY", "DOC[S]/*.MD", "[A-Z]*/**", "TESTS/**"):
        assert gemini_runtime.resource_boundary_error(str(repo), resource) == "", resource
        result = _adapter_validator(resource, repo)
        assert (result.returncode, result.stderr) == (0, ""), resource


@pytest.mark.parametrize("resources, error", [
    ("/etc/**", "resource must be relative to the repository: /etc/**"),
    ("../outside/**", "resource must not contain parent traversal: ../outside/**"),
    ("escape/**", "resource escapes the repository root through a symlink: escape/**"),
    ("./-rf", "resource must not start with '-': ./-rf"),
    (".//--ttl=1", "resource must not start with '-': .//--ttl=1"),
    ("src/**,./-rf", "resource must not start with '-': ./-rf"),
    (".GI?/config", "resource must not cover git metadata: .GI?/config (.git/config)"),
    ("E?CAPE/**", "resource escapes the repository root through a symlink: E?CAPE/** (escape)"),
])
def test_unsafe_resources_fail_before_registration(gemini_env, resources, error):
    result = server.do_spawn(_gemini_payload(gemini_env, resources=resources))
    assert result["ok"] is False
    assert result["error"].startswith(f"{error}. ")
    assert "64 repository-relative paths that exclude .git" in result["error"]
    assert gemini_env.launches.mcp_calls == []
    assert gemini_env.launches.launched == []
    assert not list(gemini_env.runtime.glob("provider-gemini-task-*"))
    assert _git("worktree", "list", "--porcelain", cwd=gemini_env.repo).count("worktree ") == 1
    assert _git("branch", "--list", "exp/*", cwd=gemini_env.repo) == ""


# --------------------------------------------------------------------------- #
# Pre-registration preflight
# --------------------------------------------------------------------------- #
def test_preflight_failures_do_not_register_junk_identities(gemini_env, monkeypatch, tmp_path):
    checks = []
    monkeypatch.setattr(server, "_load_peer_snapshot_config", lambda: None)

    def attempt(label, **extra):
        result = server.do_spawn(_gemini_payload(gemini_env, **extra))
        checks.append((label, result.get("error", "")))
        assert gemini_env.launches.mcp_calls == [], label

    helper = gemini_env.home / "bin" / "agentstack-gemini-stream"
    helper.chmod(0o644)
    attempt("helper")
    helper.chmod(0o755)

    monkeypatch.setenv("AGENTSTACK_GEMINI_BIN", "agy-not-installed")
    attempt("agy")
    monkeypatch.delenv("AGENTSTACK_GEMINI_BIN")

    plain = tmp_path / "plain"
    plain.mkdir()
    attempt("git", dir=str(plain))
    attempt("base", worktree_base="no-such-rev")
    attempt("base-option", worktree_base="--output=/tmp/x")
    attempt("parent", parent="Missing")

    gemini_env.adapter.chmod(0o644)
    attempt("adapter")

    assert [label for label, error in checks if not error] == []
    errors = dict(checks)
    assert errors["helper"].startswith("Gemini provider helper is not installed")
    assert errors["agy"] == ("Antigravity CLI not found for provider gemini (expected agy). "
                             "See https://github.com/gyroid-eth/orrery/blob/master/docs/antigravity.md")
    assert errors["git"] == "provider gemini requires a git repository"
    assert errors["base"] == "could not resolve worktree base for provider gemini: no-such-rev"
    assert errors["base-option"].startswith("worktree base must not start with '-'")
    assert errors["parent"] == (
        "parent registration token unavailable for 'Missing'. For a parent on another machine, "
        "use name@peer (configured peer labels: none)"
    )
    assert errors["adapter"].startswith("spawn adapter missing for provider gemini")


# --------------------------------------------------------------------------- #
# Dispatch contract, identity, and task authority
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("parent", ["Parent", "Lead@peer-b"])
@pytest.mark.parametrize("resources", ["src/**, tests/**", ["src/**", " tests/**"]])
def test_gemini_spawn_dispatches_existing_preregistered_adapter(gemini_env, monkeypatch, parent, resources):
    if "@" in parent:
        monkeypatch.setattr(server, "_load_peer_snapshot_config", lambda: {
            "peers": {"peer-b": {"label": "peer-b"}},
        })
        monkeypatch.setattr(server, "_mtls_get_peer_agents", lambda *args: {
            "machine_label": "peer-b", "agents": [{"name": "Lead", "id": "87"}],
            "roster_observed": True, "roster_stale": False,
        })
        monkeypatch.setattr(server, "_mtls_get_peer_recipient", lambda *args: {"name": "Lead", "id": 87})
    result = server.do_spawn(_gemini_payload(gemini_env, parent=parent, resources=resources))

    assert result["ok"] is True
    assert result["provider"] == "gemini"
    assert result["model"] == "gemini-4-neon-medium"
    assert result["effort"] == "medium"
    assert result["worktree"] is True
    registration = gemini_env.launches.registrations["Sunny-Curie"]
    assert registration["program"] == "antigravity"
    assert registration["model"] == "gemini-4-neon-medium"
    # One task authority: the launcher's full-task handoff, not a task mail
    # asking the child to reply while the launcher also reports.
    parent_check = ["whois", "register_agent"] if parent == "Parent" else []
    assert [method for method, _ in gemini_env.launches.mcp_calls] == [
        *parent_check, "register_agent", "set_contact_policy",
    ]

    [(args, kwargs)] = gemini_env.launches.launched
    assert args[0] == str(gemini_env.adapter)
    assert args[1:4] == ["--pre-registered", "Sunny-Curie", "--child-token-file"]
    assert args[5:] == ["--model", "gemini-4-neon-medium", "--worktree",
                        "implement the requested change", str(gemini_env.repo)]
    env = kwargs["env"]
    assert env["PARENT_AGENT"] == parent
    assert env["AGENTSTACK_GEMINI_MODEL"] == "gemini-4-neon-medium"
    assert env["AGENTSTACK_GEMINI_EFFORT"] == "medium"
    assert env["AGENTSTACK_GEMINI_RESOURCES"] == "src/**,tests/**"
    assert env["AGENTSTACK_HOME"] == str(gemini_env.home)
    assert kwargs["start_new_session"] is True
    # The adapter consumed the handoff before exiting; nothing is left behind.
    assert not pathlib.Path(env["AGENTSTACK_GEMINI_TASK_FILE"]).exists()
    assert not list(gemini_env.runtime.glob("provider-gemini-*"))


def test_gemini_delegated_spawn_accepts_a_shared_non_git_workspace(gemini_env, monkeypatch):
    from hooks import child_tools
    monkeypatch.setattr(server, "_child_tools_module", lambda: child_tools)
    monkeypatch.setattr(child_tools.Path, "home", lambda: gemini_env.home)
    workspace = gemini_env.tmp / "shared folder"
    workspace.mkdir()
    request = _gemini_payload(gemini_env, dir=str(workspace), worktree=False)
    assert server.do_spawn({**request, "worktree_base": "HEAD"})["ok"] is False
    preview = server.do_spawn({**request, "dry_run": True})
    assert preview["ok"] and not preview["worktree"] and not preview["standalone"]
    assert "--no-worktree" in preview["argv"] and "--worktree" not in preview["argv"]
    result = server.do_spawn(request)
    assert result["ok"] and not result["worktree"] and not result["standalone"]
    [(args, kwargs)] = gemini_env.launches.launched
    assert "--no-worktree" in args and args[-1] == str(workspace)
    assert kwargs["env"]["PARENT_AGENT"] == "Parent"
    assert "AGENTSTACK_SPAWN_PHASE_FILE" not in kwargs["env"]


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_gemini_standalone_dispatches_without_git_parent_or_reservations(gemini_env, monkeypatch, platform):
    monkeypatch.setattr(gemini_runtime, "sys", types.SimpleNamespace(platform=platform))
    monkeypatch.setenv("PARENT_AGENT", "Unrelated")
    monkeypatch.setenv("AGENTSTACK_CHILD_SANDBOX", "on")
    monkeypatch.setenv("AGENTSTACK_GEMINI_STANDALONE_SANDBOX", "off")
    picked = gemini_env.tmp / "picked folder"
    picked.mkdir()
    payload = _gemini_payload(gemini_env, dir=str(picked), standalone=True)
    del payload["parent"], payload["resources"]

    preview = server.do_spawn(dict(payload, dry_run=True))
    assert preview["ok"] and preview["standalone"] and not preview["worktree"]
    assert "--standalone" in preview["argv"] and "--worktree" not in preview["argv"]
    assert preview["argv"][-1] == str(picked)
    assert not gemini_env.launches.mcp_calls

    result = server.do_spawn(payload)
    assert result["ok"] and result["standalone"] and not result["worktree"]
    assert [method for method, _ in gemini_env.launches.mcp_calls] == [
        "register_agent", "set_contact_policy"]
    [(args, kwargs)] = gemini_env.launches.launched
    assert args[5:] == ["--standalone", "--model", "gemini-4-neon-medium",
                        payload["task"], str(picked)]
    assert "PARENT_AGENT" not in kwargs["env"]
    assert kwargs["env"]["AGENTSTACK_CHILD_SANDBOX"] == "on"
    assert kwargs["env"]["AGENTSTACK_GEMINI_STANDALONE_SANDBOX"] == "off"
    assert kwargs["env"]["AGENTSTACK_GEMINI_RESOURCES"] == ""
    assert not list(picked.iterdir())
    assert server.do_spawn(dict(payload, worktree=True))["error"] == "provider gemini requires a git repository"
    assert server.do_spawn(dict(payload, resources="notes.md"))["error"] == "resources require a parent for provider gemini"


def test_native_spawn_still_sends_task_mail(gemini_env):
    result = server.do_spawn({"parent": "Parent", "name": "Zesty-Bohr", "task": "work",
                              "dir": str(gemini_env.repo)})
    assert result["ok"] is True and result["provider"] == "claude"
    assert [method for method, _ in gemini_env.launches.mcp_calls] == [
        "whois", "register_agent", "register_agent", "set_contact_policy", "send_message",
    ]


def _wait_for_state(name: str, state: str) -> dict:
    deadline = time.monotonic() + 5
    status = server.spawn_launch_status(name)
    while status.get("state") != state and time.monotonic() < deadline:
        time.sleep(0.02)
        status = server.spawn_launch_status(name)
    assert status.get("state") == state, status
    return status


def test_async_gemini_status_and_log_report_gemini_identity(gemini_env):
    release = gemini_env.launches.block(str(gemini_env.adapter))
    pending = server.do_spawn(_gemini_payload(gemini_env, name="Brisk-Hopper", **{"async": True}))

    assert pending["ok"] is True and pending["pending"] is True
    assert (pending["provider"], pending["model"], pending["effort"]) == (
        "gemini", "gemini-4-neon-medium", "medium")
    launching = server.spawn_launch_status("Brisk-Hopper")
    assert launching["state"] == "launching"
    task_file = pathlib.Path(
        gemini_env.launches.for_script(gemini_env.adapter)[0][1]["env"]["AGENTSTACK_GEMINI_TASK_FILE"])
    assert task_file.read_text(encoding="utf-8") == "implement the requested change"

    release.set()
    status = _wait_for_state("Brisk-Hopper", "ready")
    assert status["result"]["provider"] == "gemini"
    assert status["result"]["model"] == "gemini-4-neon-medium"
    assert status["result"]["effort"] == "medium"
    assert not task_file.exists()

    log = (gemini_env.tmp / "logs" / "spawn.log").read_text(encoding="utf-8")
    assert ("spawn child=Brisk-Hopper parent=Parent provider=gemini "
            "model=gemini-4-neon-medium effort=medium") in log
    assert "provider=claude" not in log


def test_public_payload_cannot_spoof_launch_identity(gemini_env, monkeypatch):
    monkeypatch.delenv("AGENTSTACK_GEMINI_TASK_FILE", raising=False)
    result = server.do_spawn({
        "parent": "Parent", "name": "Zesty-Bohr", "task": "work", "dir": str(gemini_env.repo),
        "provider": "claude", "model": "claude-sonnet-5",
        "program": "antigravity", "script": str(gemini_env.adapter),
        "launcher_env": {"AGENTSTACK_GEMINI_TASK_FILE": "/tmp/spoof"},
        "handoff_paths": [str(gemini_env.claude_launcher)],
        "spec": {"provider": "gemini"}, "provider_identity": "gemini",
    })
    assert result == {
        "ok": False, "error": "unknown spawn fields: handoff_paths, launcher_env, program, provider_identity, script, spec",
    }
    assert gemini_env.launches.launched == []
    assert gemini_env.launches.mcp_calls == []
    assert gemini_env.claude_launcher.exists()

    # A Claude request naming a Gemini model never borrows Gemini's program.
    assert server.do_spawn({
        "parent": "Parent", "task": "work", "provider": "claude",
        "model": "gemini-4-neon-high",
    }) == {"ok": False, "error": "model not allowed for provider claude: gemini-4-neon-high"}
    with pytest.raises(TypeError):
        server.spawn_with_launch_spec({"task": "work"}, {"provider": "gemini"})


# --------------------------------------------------------------------------- #
# Concurrency
# --------------------------------------------------------------------------- #
@pytest.fixture(autouse=True)
def _isolated_claude_catalog(monkeypatch, tmp_path):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-profile"))
    monkeypatch.delenv("AGENTSTACK_CLAUDE_MODELS", raising=False)


def test_concurrent_gemini_and_native_spawns_do_not_cross_contaminate(gemini_env, monkeypatch):
    # The fake launcher process below is the concurrency boundary; keep the
    # Codex thread's real CLI selection at its separately tested boundary.
    monkeypatch.setattr(server.codex_models, "resolve_launcher", lambda: server.codex_models.LauncherPolicy())
    launches = gemini_env.launches
    release = launches.block(str(gemini_env.adapter))
    results: dict[str, dict] = {}
    original_script = server.SPAWN_SCRIPT
    original_models = dict(server._SPAWN_MODELS)

    def spawn(key: str, payload: dict) -> threading.Thread:
        thread = threading.Thread(target=lambda: results.__setitem__(key, server.do_spawn(payload)))
        thread.start()
        return thread

    gemini = spawn("gemini", _gemini_payload(gemini_env))
    assert launches.started[str(gemini_env.adapter)].wait(timeout=5)
    # The Gemini launcher is waiting on readiness right now.
    assert server.SPAWN_SCRIPT == original_script
    assert server._SPAWN_MODELS == original_models

    native = [
        spawn("claude", {"parent": "Parent", "name": "Zesty-Bohr", "task": "claude work",
                         "dir": str(gemini_env.repo), "provider": "claude",
                         "model": "claude-opus-5"}),
        spawn("codex", {"parent": "Parent", "name": "Quiet-Noether", "task": "codex work",
                        "dir": str(gemini_env.repo), "provider": "codex",
                        "model": "gpt-5.6-sol", "effort": "high"}),
        spawn("borrowed", {"parent": "Parent", "task": "claude work", "provider": "claude",
                           "model": "gemini-4-neon-high"}),
    ]
    for thread in native:
        thread.join(timeout=5)
        assert not thread.is_alive(), "native spawn was serialized behind Gemini readiness"
    assert "gemini" not in results

    release.set()
    gemini.join(timeout=5)
    assert not gemini.is_alive()

    assert results["gemini"]["provider"] == "gemini"
    assert results["claude"]["provider"] == "claude"
    assert results["claude"]["model"] == "claude-opus-5"
    assert results["codex"]["provider"] == "codex"
    assert results["borrowed"] == {
        "ok": False, "error": "model not allowed for provider claude: gemini-4-neon-high",
    }
    registrations = launches.registrations
    assert registrations["Sunny-Curie"]["program"] == "antigravity"
    assert registrations["Zesty-Bohr"]["program"] == "claude-code"
    assert registrations["Quiet-Noether"]["program"] == "codex-cli"

    by_child = {args[2]: (args, kwargs) for args, kwargs in launches.launched}
    assert by_child["Sunny-Curie"][0][0] == str(gemini_env.adapter)
    for child, model in (("Zesty-Bohr", "claude-opus-5"), ("Quiet-Noether", "gpt-5.6-sol")):
        args, kwargs = by_child[child]
        assert args[0] == str(gemini_env.claude_launcher)
        assert args[args.index("--model") + 1] == model
        assert not any(key.startswith("AGENTSTACK_GEMINI_") for key in kwargs["env"])
    assert "--codex" in by_child["Quiet-Noether"][0]
    assert "--codex" not in by_child["Zesty-Bohr"][0]
    assert not hasattr(gemini_runtime, "_PATCH_LOCK")


@pytest.mark.parametrize("cleanup_confirmed", [False, True])
def test_readiness_timeout_signals_gemini_process_group_and_cleans_handoff(
        gemini_env, monkeypatch, cleanup_confirmed):
    signals = []
    now = 0.0

    class SlowProc:
        pid = 31337

        def wait(self, timeout=None):
            nonlocal now
            if signals:
                return -15
            assert timeout is not None
            now += timeout
            raise subprocess.TimeoutExpired("launcher", timeout)

        def terminate(self):
            signals.append(("terminate", None))

        def kill(self):
            signals.append(("kill", None))

    launched = []

    def popen(args, **kwargs):
        if os.path.basename(str(args[0])) == "git":
            return _REAL_POPEN(args, **kwargs)
        if marker := kwargs["env"].get("AGENTSTACK_SPAWN_PHASE_FILE"):
            pathlib.Path(marker).write_text("startup\n", encoding="ascii")
        launched.append((list(args), kwargs))
        return SlowProc()

    monkeypatch.setattr(server.time, "monotonic", lambda: now)
    monkeypatch.setattr(server.subprocess, "Popen", popen)
    monkeypatch.setattr(server.os, "killpg", lambda pid, signum: signals.append((pid, signum)))

    # Model the common cleanup verdict without touching installed services.
    monkeypatch.setattr(server, "_failed_spawn_cleanup", lambda *args: cleanup_confirmed)
    result = server.do_spawn(_gemini_payload(gemini_env))
    assert result["ok"] is False
    assert "did not finish readiness checks within 120s" in result["error"]
    assert now == server._SPAWN_READINESS_TIMEOUT_SECONDS
    assert signals == [(31337, signal.SIGTERM)]
    assert pathlib.Path(launched[0][1]["env"]["AGENTSTACK_GEMINI_TASK_FILE"]).exists() is (not cleanup_confirmed)
    if not cleanup_confirmed:
        assert result["cleanup_incomplete"] and result["cleanup_state"] == "unknown"

    signals.clear()
    server.do_spawn({"parent": "Parent", "name": "Zesty-Bohr", "task": "work",
                     "dir": str(gemini_env.repo), "worktree": False})
    assert signals == [("terminate", None)]


# --------------------------------------------------------------------------- #
# Capability-driven modal controls
# --------------------------------------------------------------------------- #
def _rendered_index() -> str:
    source = (ROOT / "dashboard" / "index.html").read_bytes()
    return server._render_dashboard_index(source).decode("utf-8")


def test_core_dashboard_has_capability_driven_resource_controls():
    source = (ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")
    assert 'id="spm-resources-row"' in source
    assert 'id="spm-resources"' in source
    assert "applySpawnProviderCapabilities(provider);" in source
    assert "const providerReady=spawnProviderRequirementsMet();" in source
    assert "resetSpawnProviderCapabilities();" in source
    helpers = re.search(
        r"/\* provider-capabilities:start \*/.*?/\* provider-capabilities:end \*/",
        source, re.DOTALL)
    assert helpers, "provider capability helpers missing"
    assert "gemini" not in helpers.group(0).lower()
    assert "antigravity" not in helpers.group(0).lower()


def test_provider_render_matches_canonical_render():
    source = (ROOT / "dashboard" / "index.html").read_bytes()
    assert server._render_dashboard_index(source) == canonical_server._render_dashboard_index(
        source, server.DASHBOARD_LANG, server.DASHBOARD_MURMUR)


def test_resources_row_precedes_advanced_controls():
    source = (ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")
    assert source.index('id="spm-resources-row"') < source.index(
        '<details class="spm-row full spm-advanced" id="spm-advanced">')


@pytest.mark.parametrize(
    ("wsl", "expected"),
    [
        pytest.param(False, {"language": "en", "murmur": None}, id="non-wsl"),
        pytest.param(True, {"language": "en", "murmur": None, "mobileServe": True}, id="wsl"),
    ],
)
def test_rendered_dashboard_keeps_server_language_defaults(monkeypatch, wsl, expected):
    source = (ROOT / "dashboard" / "index.html").read_bytes()
    monkeypatch.setattr(server, "_is_wsl", lambda: wsl)
    monkeypatch.setattr(server, "_dsh_enabled", lambda: False)
    monkeypatch.setattr(server, "DASHBOARD_MURMUR", "")
    rendered = server._render_dashboard_index(source, "en", server.DASHBOARD_MURMUR).decode("utf-8")
    defaults = re.search(r"const AGENTSTACK_SERVER_DEFAULTS=(\{.*?\});", rendered)
    assert defaults is not None
    assert json.loads(defaults.group(1)) == expected


_UI_FUNCTIONS = (
    "normalizeSpawnProviders", "spawnModelTone", "renderSpawnProviders",
    "selectSpawnProvider", "renderSpawnModels", "selectSpawnModel",
    "spawnSelectedModel", "spawnSelectedHarness", "renderSpawnHarnesses",
    "spawnDshApprovalMode", "renderSpawnDshApproval",
    "spawnEffortInfo", "resolveSpawnEffort", "spawnEffectiveEffort",
    "spawnModelEfforts", "renderSpawnEfforts", "paintSpawnEffortDefault", "renderSpawnEngineNote",
    "updateSpawnButton", "setSpawnDraftStatus", "setSpawnStat", "buildSpawnPayload",
)

_UI_HARNESS = r"""
let spmBrowserCatalog=null;
function renderSpawnBrowser() {}
function spawnBrowserBlocked() { return false; }
function spawnBrowserTools() { return {}; }
const els={};
function makeEl(id){
  const classes=new Set();
  return {id,value:'',checked:false,disabled:false,hidden:false,textContent:'',
    style:{},dataset:{},children:[],_html:'',listeners:{},attrs:{},
    classList:{toggle(c,on){if(on===undefined?!classes.has(c):on)classes.add(c);else classes.delete(c);},
      add(c){classes.add(c)},remove(c){classes.delete(c)},contains(c){return classes.has(c)}},
    setAttribute(k,v){this.attrs[k]=v;},
    addEventListener(type,callback){this.listeners[type]=callback;},
    dispatchEvent(event){this.listeners[event.type]?.(event);},focus(){},
    append(...children){this.children.push(...children);},
    replaceChildren(...children){this.children=[...children];this._html='';},
    get innerHTML(){return this._html},
    set innerHTML(v){this._html=v;this.children=[...v.matchAll(/data-(provider|model|harness)="([^"]*)"/g)]
      .map(m=>Object.assign(makeEl('button'),{dataset:{[m[1]]:m[2]},className:m[1]==='model'?'spm-model-chip':m[1]==='provider'?'spm-provider-tab':''}));},
    querySelectorAll(selector){
      const found=[],match=el=>selector.startsWith('.')?el.className?.split(' ').includes(selector.slice(1)):
        selector.startsWith('[data-')?Object.hasOwn(el.dataset,selector.slice(6,-1)):el.id===selector;
      const visit=el=>{for(const child of el.children){if(match(child))found.push(child);visit(child);}};
      visit(this);return found;
    },
    querySelector(selector){return this.querySelectorAll(selector)[0]||null;}};
}
const document={createElement:makeEl,createElementNS:(_namespace,tag)=>makeEl(tag)};
// Operate the extracted production slider; do not recreate its selection logic.
function chooseEffort(value){
  const input=SPM('spm-efforts').querySelector('.effort-range');
  if(!input)throw Error('effort slider unavailable');
  const levels=spawnModelEfforts(spmProviders.find(p=>p.id===spmSelectedProvider));
  const index=levels.indexOf(value);if(index<0)throw Error('effort is not offered');
  input.value=index;input.dispatchEvent({type:'input'});
}
function displayedEfforts(){
  const input=SPM('spm-efforts').querySelector('.effort-range'),values=[];
  if(input)for(let i=0;i<=Number(input.max);i++){
    input.value=i;input.dispatchEvent({type:'input'});values.push(spmSelectedEffort);
  }
  return values;
}
const SPM=id=>els[id]||(els[id]=makeEl(id));
const esc=s=>String(s);
let spmSelectedName='',spmSelectedProvider='',spmSelectedModel='';
let spmSelectedEffort='',spmProviders=[],spmSelectedHarness='';
let spmTerminalExplicit=false;
let spmBusy=false,spmReady=true,spmIdentityState='auto',spmSuggestedName='';
let spmDraftDir='/repo',spmDraftRestored=false;
const spmNameStatus=new Map();
const state=()=>({
  worktree:SPM('spm-worktree').checked,locked:SPM('spm-worktree').disabled,
  resourcesShown:SPM('spm-resources-row').style.display==='grid',
  resources:SPM('spm-resources').value,effort:spmSelectedEffort,
  launchDisabled:SPM('spm-spawn').disabled,status:SPM('spm-stat').textContent,
  statusError:SPM('spm-stat').classList.contains('err'),payload:buildSpawnPayload()});
const out={};
SPM('spm-parent').value='Parent';SPM('spm-task').value='work';SPM('spm-dir').value='/repo';
resetSpawnProviderCapabilities();
renderSpawnProviders(normalizeSpawnProviders(CATALOG));
out.initialClaude=state();
SPM('spm-parent').value='';
selectSpawnProvider('gemini');
chooseEffort('medium');
out.geminiStandalone=state();
selectSpawnProvider('claude');
SPM('spm-parent').value='Parent';
selectSpawnProvider('gemini');
out.geminiSelected=state();
SPM('spm-resources').value='src/**';SPM('spm-resources').oninput();
out.geminiResourcesOnly=state();
chooseEffort('medium');
out.geminiReady=state();
selectSpawnProvider('claude');
out.claudeAfterGemini=state();
selectSpawnProvider('gemini');
SPM('spm-resources').value='tests/**';chooseEffort('high');
selectSpawnModel('gemini-pro-orchestrator');
out.geminiFixed={...state(),effortHidden:SPM('spm-effort-row').hidden};
selectSpawnProvider('codex');
out.codexAfterGemini=state();
selectSpawnProvider('claude');
SPM('spm-worktree').checked=true;
selectSpawnProvider('gemini');
selectSpawnProvider('claude');
out.claudeChoiceRestored=state();
spmDraftRestored=true;
setSpawnDraftStatus(true);
selectSpawnProvider('gemini');
out.restoredGeminiMissing=state();
SPM('spm-resources').value='docs/**';SPM('spm-resources').oninput();
chooseEffort('medium');
out.restoredGeminiReady=state();
process.stdout.write(JSON.stringify(out));
"""


def _extract_ui_script(rendered: str) -> str:
    helpers = re.search(
        r"/\* provider-capabilities:start \*/.*?/\* provider-capabilities:end \*/",
        rendered, re.DOTALL)
    assert helpers, "provider capability helpers missing"
    picker = re.search(r"/\* Catalog-only model choices.*?\n\}\);", rendered, re.DOTALL)
    slider = re.search(r"window\.EffortSlider=\{.*?\n\};", rendered, re.DOTALL)
    assert picker and slider, "production picker and effort slider missing"
    parts = ["const window={};", picker.group(0), "const SpawnPicker=module.exports;",
             slider.group(0), "const EffortSlider=window.EffortSlider;", helpers.group(0)]
    for constant in ("SPM_MODEL_TONES", "SPM_EFFORT_HINTS"):
        match = re.search(rf"const {constant}=Object\.freeze\(\{{.*?\}}\);", rendered, re.DOTALL)
        assert match, constant
        parts.append(match.group(0))
    for name in _UI_FUNCTIONS:
        match = re.search(rf"\nfunction {name}\(.*?\)\{{.*?\n\}}", rendered, re.DOTALL)
        assert match, name
        parts.append(match.group(0))
    return "\n".join(parts)


def test_provider_switching_does_not_leak_capability_state(monkeypatch):
    monkeypatch.delenv("AGENTSTACK_GEMINI_MODELS", raising=False)
    monkeypatch.setattr(gemini_runtime, "sys", types.SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(gemini_runtime, "_gemini_cli", lambda: "/fixture/bin/agy")
    catalog = {"providers": [
        {"id": "claude", "label": "Claude", "program": "claude-code",
         "models": ["claude-sonnet-5"], "default_model": "claude-sonnet-5", "efforts": None},
        {"id": "codex", "label": "Codex", "program": "codex-cli",
         "models": ["gpt-5.6-sol"], "default_model": "gpt-5.6-sol",
         "efforts": ["low", "medium", "high", "xhigh"], "effort_default": "xhigh"},
        gemini_runtime._catalog_item([*gemini_runtime._DEFAULT_MODELS, "gemini-pro-orchestrator"]),
    ]}
    script = (f"const CATALOG={json.dumps(catalog)};\n"
              + _extract_ui_script(_rendered_index()) + "\n" + _UI_HARNESS)
    result = _REAL_RUN(["node", "-e", script], capture_output=True, text=True,
                       timeout=20, check=False)
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)

    base_payload = {"task": "work", "dir": "/repo", "role": "", "group": "", "parent": "Parent"}
    assert out["initialClaude"]["payload"] == {**base_payload, "provider": "claude",
                                               "model": "claude-sonnet-5"}
    standalone = out["geminiStandalone"]
    assert not standalone["worktree"] and not standalone["resourcesShown"]
    assert not standalone["locked"] and not standalone["launchDisabled"]
    assert standalone["payload"] == {
        "task": "work", "dir": "/repo", "role": "", "group": "", "standalone": True,
        "provider": "gemini", "model": "gemini-4-neon-high", "effort": "medium",
    }
    assert out["geminiSelected"] | {"payload": None} == {
        "worktree": False, "locked": False, "resourcesShown": True, "resources": "",
        "effort": "high", "launchDisabled": True,
        "status": "resources are required for this provider", "statusError": False,
        "payload": None,
    }
    assert out["geminiSelected"]["payload"]["effort"] == "high"
    assert out["geminiResourcesOnly"]["launchDisabled"] is False
    assert out["geminiResourcesOnly"]["status"] == "ready · review the launch manifest"
    assert out["geminiResourcesOnly"]["statusError"] is False
    assert out["geminiResourcesOnly"]["payload"] == {
        **base_payload, "provider": "gemini", "model": "gemini-4-neon-high",
        "effort": "high", "resources": "src/**", "worktree": False,
    }
    assert out["geminiReady"]["launchDisabled"] is False
    assert out["geminiReady"]["status"] == "ready · review the launch manifest"
    assert out["geminiReady"]["statusError"] is False
    assert out["geminiReady"]["payload"] == {
        **base_payload, "provider": "gemini", "model": "gemini-4-neon-high",
        "effort": "medium", "resources": "src/**", "worktree": False,
    }
    fixed = out["geminiFixed"]
    assert fixed["effortHidden"] and not fixed["launchDisabled"]
    assert fixed["payload"] == {
        **base_payload, "provider": "gemini", "model": "gemini-pro-orchestrator",
        "resources": "tests/**", "worktree": False,
    }
    for key, provider, model, effort in (
            ("claudeAfterGemini", "claude", "claude-sonnet-5", None),
            ("codexAfterGemini", "codex", "gpt-5.6-sol", "xhigh")):
        state = out[key]
        expected = {**base_payload, "provider": provider, "model": model}
        if effort:
            expected["effort"] = effort
        assert state["payload"] == expected, key
        assert (state["worktree"], state["locked"], state["resourcesShown"],
                state["resources"], state["launchDisabled"]) == (False, False, False, "", False), key
        assert state["status"] == "ready · review the launch manifest", key
        assert state["statusError"] is False, key
    assert out["claudeChoiceRestored"]["worktree"] is True
    assert out["claudeChoiceRestored"]["locked"] is False
    assert out["claudeChoiceRestored"]["payload"]["worktree"] is True
    assert out["restoredGeminiMissing"]["status"] == (
        "resources are required for this provider")
    assert out["restoredGeminiMissing"]["statusError"] is False
    assert out["restoredGeminiReady"]["status"] == "restored saved task draft · /repo"
    assert out["restoredGeminiReady"]["statusError"] is False


# --------------------------------------------------------------------------- #
# Render-marker drift and extension failure
# --------------------------------------------------------------------------- #
def test_marker_is_part_of_canonical_page_without_render_injection():
    source = (ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")
    rendered = server._render_dashboard_index(source.encode("utf-8")).decode("utf-8")
    canonical = canonical_server._render_dashboard_index(
        source.encode("utf-8"), server.DASHBOARD_LANG, server.DASHBOARD_MURMUR).decode("utf-8")
    assert rendered == canonical
    assert "spm-resources-row" in rendered
    assert "provider-capabilities" in rendered


def test_ui_marker_drift_disables_gemini_catalog_and_spawn(monkeypatch, tmp_path):
    source = (ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")
    drifted = tmp_path / "index.html"
    drifted.write_text(source.replace("/* provider-capabilities:start */", ""),
                       encoding="utf-8")
    monkeypatch.setattr(server, "INDEX_HTML", str(drifted))
    ids = [item["id"] for item in server.spawn_names_payload()["providers"]]
    assert ids == ["claude", "codex"]
    result = server.do_spawn({"parent": "Parent", "task": "work", "dir": str(tmp_path),
                              "provider": "gemini", "effort": "high", "resources": "src/**"})
    assert result == {
        "ok": False,
        "error": "provider gemini unavailable: dashboard core lacks provider capability controls",
    }


def test_broken_extension_keeps_canonical_dashboard_available(tmp_path):
    from _installed_client_payload import copy_client_library
    copy_client_library(tmp_path)
    dashboard = tmp_path / "dashboard"
    dashboard.mkdir()
    for name in ("provider_server.py", "server.py", "index.html"):
        (dashboard / name).write_bytes((ROOT / "dashboard" / name).read_bytes())
    (dashboard / "gemini_provider_runtime.py").write_text(
        "import module_that_is_not_installed\n", encoding="utf-8")
    probe = f"""
import importlib.util, json, sys
sys.path.insert(0, {str(ROOT)!r})
spec = importlib.util.spec_from_file_location("probe_provider_server", {str(dashboard / "provider_server.py")!r})
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
core = sys.modules["_orrery_provider_dashboard_core"]
print(json.dumps({{
    "failures": core._PROVIDER_EXTENSION_FAILURES,
    "gemini": core.do_spawn({{"parent": "P", "task": "w", "provider": "gemini"}}),
    "claude": core.do_spawn({{"parent": "P", "task": "w", "provider": "claude", "model": "claude-haiku-4-5-20251001", "effort": "x"}}),
}}))
"""
    result = _REAL_RUN([sys.executable, "-c", probe], capture_output=True, text=True,
                       timeout=60, check=False, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout.strip().splitlines()[-1])
    assert out["failures"] == ["gemini_provider_runtime.py"]
    assert out["gemini"]["ok"] is False
    assert out["gemini"]["error"].startswith("provider not allowed: gemini. Use one of: claude, codex")
    assert out["claude"] == {"ok": False, "error": "effort not supported for model: claude-haiku-4-5-20251001"}
    assert "optional dashboard provider extension disabled" in result.stderr


def test_provider_entrypoint_has_no_ambient_module_fallback():
    text = (ROOT / "dashboard" / "provider_server.py").read_text(encoding="utf-8")
    assert "ModuleNotFoundError" not in text
    assert "from gemini_provider_runtime import" not in text


# --------------------------------------------------------------------------- #
# Real adapter boundary and termination
# --------------------------------------------------------------------------- #
_FAKE_MAIL_HELPER = """import os, sys, time
with open(os.environ["FAKE_MAIL_LOG"], "a", encoding="utf-8") as log:
    log.write(sys.argv[1] + "\\n")
if sys.argv[1] == "reserve" and os.environ.get("FAKE_BLOCK_RESERVE"):
    open(os.environ["FAKE_BLOCK_RESERVE"], "w").close()
    time.sleep(30)
"""


def _adapter_run(tmp_path: pathlib.Path, resources: str, block_reserve: bool = False,
                 links: dict[str, str] | None = None, root_escape: bool = True,
                 effort: str = "medium"):
    repo = _make_repo(tmp_path, links, root_escape)
    home = tmp_path / "home"
    _executable(home / "bin" / "agentstack-gemini-child-mail", _FAKE_MAIL_HELPER)
    _executable(home / "bin" / "agentstack-gemini-stream", "#!/bin/sh\n")
    _executable(home / "bin" / "agentstack-gemini-mcp", "#!/bin/sh\n")
    fake_bin = tmp_path / "fake-bin"
    _executable(fake_bin / "agy", "#!/bin/sh\n")
    _executable(fake_bin / "tmux", "#!/bin/sh\n")
    _executable(fake_bin / "uname", "#!/bin/sh\nprintf 'FreeBSD\\n'\n")
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    token = runtime / "one-shot.token"
    token.write_text("child-token", encoding="utf-8")
    task = runtime / "task.txt"
    task.write_text("full task", encoding="utf-8")
    marker = tmp_path / "reserve-started"
    env = {
        **{key: value for key, value in os.environ.items()
           if not key.startswith("AGENTSTACK_")},
        "AGENTSTACK_MANAGED_AGENTS_FILE": str(runtime / "managed_agents.txt"),
        "AGENTSTACK_MAIL_ENV": str(tmp_path / "mail.env"),
        "AGENTSTACK_MCP_URL": "http://127.0.0.1:9/mcp",
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "AGENTSTACK_HOME": str(home),
        "AGENTSTACK_LABEL_PREFIX": "org.agentstack.test.gemini-adapter",
        "AGENTSTACK_HOOKS_DIR": str(tmp_path / "hooks"),
        "AGENTSTACK_RUNTIME_DIR": str(runtime),
        "AGENTSTACK_WORKTREE_ROOT": str(tmp_path / "worktrees"),
        "AGENTSTACK_PROJECT_KEY": "/project",
        "AGENTSTACK_PYTHON": sys.executable,
        "AGENTSTACK_GEMINI_RESOURCES": resources,
        "AGENTSTACK_GEMINI_TASK_FILE": str(task),
        "AGENTSTACK_GEMINI_EFFORT": effort,
        "PARENT_AGENT": "Parent",
        "FAKE_MAIL_LOG": str(tmp_path / "mail.log"),
    }
    if block_reserve:
        env["FAKE_BLOCK_RESERVE"] = str(marker)
    proc = _REAL_POPEN(
        ["/bin/bash", str(ADAPTER), "--pre-registered", "Child", "--child-token-file",
         str(token), "--model", "gemini-4-neon-high", "--worktree", "task", str(repo)],
        env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        start_new_session=True,
    )
    return types.SimpleNamespace(proc=proc, repo=repo, task=task, marker=marker,
                                 runtime=runtime, worktree=tmp_path / "worktrees" / "Child",
                                 mail_log=tmp_path / "mail.log")


def _mail_calls(run) -> list[str]:
    try:
        return run.mail_log.read_text(encoding="utf-8").split()
    except FileNotFoundError:
        return []


@pytest.mark.parametrize("delegated,isolation,child_sandbox,saved_sandbox,override,mode", [
    (False, False, "", "", "", None),
    (False, True, "", "on", "off", "accept-edits"),
    (True, False, "", "", "on", "accept-edits"),
    (False, False, "", "on", "", "auto"),
    (False, False, "on", "off", "", "auto"),
])
@pytest.mark.parametrize("kernel", ["Darwin", "Linux"])
@pytest.mark.parametrize("file_io", ["off", "on"])
def test_bash_adapter_separates_launch_configuration_from_the_selected_workspace(
        tmp_path, delegated, isolation, child_sandbox, saved_sandbox, override, mode, kernel, file_io):
    selected = _make_repo(tmp_path) if isolation else tmp_path / "vault"
    selected.mkdir(exist_ok=True)
    home = tmp_path / "install"
    hooks = home / "hooks"
    hooks.mkdir(parents=True)
    (home / "env.sh").write_text(
        f"export AGENTSTACK_CHILD_SANDBOX={child_sandbox}\n"
        f"export AGENTSTACK_GEMINI_STANDALONE_SANDBOX={saved_sandbox}\n")
    for filename in ("gemini_interactive.py", "child_resume.py", "child_tools.py", "screen_state.py"):
        shutil.copy2(ROOT / "hooks" / filename, hooks / filename)
    (home / "dashboard").mkdir()
    for filename in ("terminal_state.py", "question_screen.py"):
        shutil.copy2(ROOT / "dashboard" / filename, home / "dashboard" / filename)
    (home / "dashboard/agy_history.py").write_text(
        "GROUP='fixture-reader'\nHOOKS=('SessionStart',)\n"
        "if __name__=='__main__': print('fixture-launch')\n")
    _executable(hooks / "cleanup-child-agent.sh", "#!/bin/sh\nexit 0\n")
    for helper in ("agentstack-gemini-child-mail", "agentstack-gemini-stream", "agentstack-gemini-mcp"):
        _executable(home / "bin" / helper, "#!/bin/sh\nexit 99\n")
    if delegated:
        (selected / ".agents").mkdir()
        (selected / ".agents/hooks.json").write_text("{}")
        (home / "bin/lib").mkdir()
        for file in ("instruction_blocks.py", "harness_instructions.md"):
            shutil.copy2(ROOT / "bin/lib" / file, home / "bin/lib" / file)
        (home / "bin/agentstack-gemini-child-mail").write_text(
            "import os, sys\nfrom pathlib import Path\n"
            'Path(os.environ["FIXTURE_CAPTURE"] + ".reserve").write_text("\\n".join(sys.argv[1:]))\n'
            'sys.exit(sys.argv[1] != "reserve")\n')
    fake_bin = tmp_path / "commands"
    _executable(fake_bin / "uname", f"#!/bin/sh\nprintf '%s\\n' {kernel}\n")
    capture = tmp_path / "launch.json"
    _executable(fake_bin / "agy", f"#!{sys.executable}\n" + """
import json, os, sys, time
from pathlib import Path
args = sys.argv[1:]
added = Path(args[args.index("--add-dir") + 1])
assert (added / ".agents/hooks.json").is_file()
assert (added / ".agents/mcp_config.json").is_file()
assert (added / ".agents/rules/orrery-tool-refusals.md").is_file() == bool(os.getenv("PARENT_AGENT"))
Path(os.environ["FIXTURE_CAPTURE"]).write_text(json.dumps(
    {"cwd": os.getcwd(), "args": args, "parent": os.getenv("PARENT_AGENT"),
     "node": os.getenv("AGENTSTACK_DSH_NODE")}))
capture = Path(os.environ["FIXTURE_CAPTURE"])
submitted = capture.with_suffix(".trigger")
until = time.monotonic() + 8
while not submitted.is_file() and time.monotonic() < until:
    time.sleep(.05)
assert submitted.read_text() == os.environ["AGENTSTACK_AGY_FIRST_TASK_TRIGGER"]
staging = Path(os.environ["AGENTSTACK_AGY_FIRST_TASK_DIR"])
capture.with_suffix(".task").write_text((staging / "payload").read_text())
(staging / "acknowledged").touch()
time.sleep(.3)
""")
    _executable(fake_bin / "tmux", f"#!{sys.executable}\n" + """
import json, os, subprocess, sys
from pathlib import Path
args = sys.argv[1:]
identity = "FixtureAgy|$1|1000|123"
capture = Path(os.environ["FIXTURE_CAPTURE"])
opened = capture.with_suffix(".menu")
if args[0] == "display-message":
    print(identity)
elif args[0] == "capture-pane":
    if opened.exists():
        print("MCP Servers\\n✓ orrery-mail  Tools: send_message\\nKeyboard: ↑/↓ Navigate  enter Actions  esc Exit")
    else:
        print("? for shortcuts   Gemini Fixture · low")
elif args[0] == "submit-input":
    content = Path(args[2]).read_text()
    if content == "/mcp":
        opened.touch()
    else:
        assert not opened.exists()
        # Publish only after the complete trigger is written; agy polls for existence.
        pending = capture.with_suffix(".trigger.tmp")
        pending.write_text(content)
        pending.replace(capture.with_suffix(".trigger"))
elif args[0] == "send-keys":
    assert args[-1] == "Escape"
    opened.unlink()
elif args[0] == "new-session":
    workdir = args[args.index("-c") + 1]
    runner = args.index("/bin/bash")
    assert args[runner-2:runner] == ["-e", "AGENTSTACK_GEMINI_INTERACTIVE=1"]
    env = {**os.environ, "TMUX_PANE": "%1"}
    env.pop("AGENTSTACK_DSH_NODE", None)
    env.pop("AGENTSTACK_CHILD_SANDBOX", None)
    env["AGENTSTACK_GEMINI_STANDALONE_SANDBOX"] = "off"
    result = subprocess.run(args[runner:], cwd=workdir, env=env)
    assert result.returncode == 0
    status = Path(os.environ["AGENTSTACK_RUNTIME_DIR"]) / "child-agents/FixtureAgy.agy-status.json"
    status.write_text(json.dumps({"tmux": identity, "activity": "wait"}))
    status.chmod(0o600)
else:
    sys.exit(1)
""")
    consumer = home / "bin/lib/runtime_tmux_consumer.py"
    consumer.parent.mkdir(exist_ok=True)
    shutil.copy2(fake_bin / "tmux", consumer)
    runtime = tmp_path / "runtime"
    runtime.mkdir(mode=0o700)
    token = tmp_path / "handoff.token"
    token.write_text("synthetic-token")
    token.chmod(0o600)
    binding = pathlib.Path(str(token) + ".binding.json")
    binding.write_text(json.dumps({"agent_id":72, "agent_name":"FixtureAgy",
                                   "project_key":"/fixture", "program":"antigravity"}))
    binding.chmod(0o600)
    task = tmp_path / "task.txt"
    task.write_text("One canonical task.")
    file_io_args = [] if kernel == "Linux" and file_io == "on" else ["--tools", f"efficient-file-io:{file_io}"]
    result = _REAL_RUN(
        ["/bin/bash", str(ADAPTER), "--pre-registered", "FixtureAgy", "--child-token-file", str(token),
         *(["--no-worktree"] if delegated else ["--standalone"]),
         *(["--worktree"] if isolation else []), "--model", "gemini-fixture",
         *file_io_args,
         "preview", str(selected)],
        env={**os.environ, "HOME":str(tmp_path), "PATH":f"{fake_bin}:{os.environ['PATH']}",
             "AGENTSTACK_CHILD_DEFAULT_TOOLS":"efficient-file-io:on",
             "PARENT_AGENT":"FixtureParent" if delegated else "Unrelated",
             "AGENTSTACK_GEMINI_RESOURCES":"notes/fake.md" if delegated else "",
             "AGENTSTACK_CHILD_SANDBOX":"", "AGENTSTACK_GEMINI_STANDALONE_SANDBOX":override,
             "AGENTSTACK_HOME":str(home), "AGENTSTACK_HOOKS_DIR":str(hooks),
             "AGENTSTACK_LABEL_PREFIX":"org.agentstack.test.gemini-adapter",
             "AGENTSTACK_PYTHON":sys.executable, "AGENTSTACK_RUNTIME_DIR":str(runtime),
             "AGENTSTACK_DSH_NODE":str(tmp_path / "local node/bin/node"),
             "AGENTSTACK_WORKTREE_ROOT":str(tmp_path / "worktrees"), "AGENTSTACK_PROJECT_KEY":"/fixture",
             "AGENTSTACK_GEMINI_TASK_FILE":str(task), "FIXTURE_CAPTURE":str(capture)},
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    observed = json.loads(capture.read_text())
    launched_folder = tmp_path / "worktrees/FixtureAgy" if isolation else selected
    assert observed["cwd"] == str(launched_folder)
    assert observed["parent"] == ("FixtureParent" if delegated else None)
    assert observed["node"] == str(tmp_path / "local node/bin/node")
    argv = observed["args"]
    settings = json.loads(argv[argv.index("--settings") + 1])
    assert "-i" not in argv
    if mode is None:
        assert "--mode" not in argv
        assert "enableTerminalSandbox" not in settings
    else:
        assert argv[argv.index("--mode") + 1] == mode
        assert settings["enableTerminalSandbox"] is (mode == "auto")
    assert ("--sandbox" in argv) == (mode == "auto")
    assert ("command(*)" in settings["permissions"]["allow"]) == (mode == "accept-edits")
    delivered = capture.with_suffix(".task").read_text()
    assert delivered.count("One canonical task.") == 1
    assert ("reserve every target before running a script" in delivered) == (file_io == "on")
    if delegated:
        baseline = ("Use the native file edit tools and hold a file reservation for every edit. "
                    "After a resume, obtain any needed reservations again.\n")
        assert (baseline in delivered) == (file_io == "off")
        assert "a delegated Antigravity child of FixtureParent" in delivered
        assert str(selected / "notes/fake.md") in delivered
        assert (selected / ".agents/hooks.json").read_text() == "{}"
        assert not (selected / ".agents/mcp_config.json").exists()
        reservation = pathlib.Path(str(capture) + ".reserve").read_text().splitlines()
        assert reservation[0] == "reserve"
        assert reservation[reservation.index("--worktree") + 1] == str(selected)
        assert not (tmp_path / "worktrees").exists()
    else:
        assert "independent Antigravity agent" in delivered
        assert not any((directory / ".agents").exists() for directory in (selected, launched_folder))
    assert not list((runtime / "child-agents").glob("*.agy-config"))
    assert not token.exists() and not binding.exists() and not task.exists()


def test_adapter_rejects_absolute_resource_before_worktree(tmp_path):
    run = _adapter_run(tmp_path, "src/**,/etc/**")


@pytest.mark.parametrize("effort", ["medium", "xhigh"])
def test_adapter_rejects_absolute_resource_before_worktree(tmp_path, effort):
    run = _adapter_run(tmp_path, "src/**,/etc/**", effort=effort)
    _stdout, stderr = run.proc.communicate(timeout=30)
    assert run.proc.returncode == 2, stderr
    assert "unsafe resource declaration: /etc/**" in stderr
    assert not run.worktree.exists()
    assert _mail_calls(run) == []


@pytest.mark.parametrize("resources, item", [
    ("./-rf", "./-rf"),
    (".//--ttl=1", ".//--ttl=1"),
    ("src/**,./-rf", "./-rf"),
])
def test_adapter_rejects_normalized_leading_dash_before_worktree(tmp_path, resources, item):
    run = _adapter_run(tmp_path, resources)
    _stdout, stderr = run.proc.communicate(timeout=30)
    assert run.proc.returncode == 2, stderr
    assert stderr == f"spawn_gemini_preregistered.sh: unsafe resource declaration: {item}\n"
    assert _mail_calls(run) == []
    assert not run.worktree.exists()
    assert "exp/Child" not in _git("branch", "--list", cwd=run.repo)
    assert not (run.runtime / "agent_token_Child").exists()


@pytest.mark.parametrize("resource", [".G?T", ".g?T/**", "[.]GIT"])
def test_adapter_rejects_case_variant_globs_covering_worktree_gitdir_file(tmp_path, resource):
    run = _adapter_run(tmp_path, resource, root_escape=False)
    _stdout, stderr = run.proc.communicate(timeout=60)
    assert run.proc.returncode == 2, stderr
    assert f"resource must not cover git metadata: {resource} (.git)" in stderr
    assert _mail_calls(run) == ["retire"]
    assert not run.worktree.exists()
    assert "exp/Child" not in _git("branch", "--list", cwd=run.repo)
    assert not run.task.exists()
    assert not (run.runtime / "agent_token_Child").exists()


def test_adapter_rejects_worktree_symlink_escape_before_reservation(tmp_path):
    run = _adapter_run(tmp_path, "src/**,escape/**")
    _stdout, stderr = run.proc.communicate(timeout=60)
    assert run.proc.returncode == 2, stderr
    assert "resource escapes the worktree through a symlink: escape/**" in stderr
    assert _mail_calls(run) == ["retire"]
    assert not run.worktree.exists()
    assert "exp/Child" not in _git("branch", "--list", cwd=run.repo)
    assert not run.task.exists()
    assert not (run.runtime / "agent_token_Child").exists()


@pytest.mark.parametrize("resource", [".g*", "[.]git", "*", "**"])
def test_adapter_rejects_globs_covering_worktree_git_metadata(tmp_path, resource):
    run = _adapter_run(tmp_path, resource, root_escape=False)
    _stdout, stderr = run.proc.communicate(timeout=60)
    assert run.proc.returncode == 2, stderr
    assert f"resource must not cover git metadata: {resource} (.git)" in stderr
    assert _mail_calls(run) == ["retire"]
    assert not run.worktree.exists()
    assert not run.task.exists()
    assert not (run.runtime / "agent_token_Child").exists()


@pytest.mark.parametrize("resource", _GIT_ALIAS_RESOURCES)
def test_adapter_rejects_symlink_aliases_of_worktree_gitdir_file(tmp_path, resource):
    run = _adapter_run(tmp_path, resource, links={"src/meta": "../.git"}, root_escape=False)
    _stdout, stderr = run.proc.communicate(timeout=60)
    assert run.proc.returncode == 2, stderr
    assert f"resource must not cover git metadata: {resource} (src/meta)" in stderr
    assert _mail_calls(run) == ["retire"]
    assert not run.worktree.exists()
    assert "exp/Child" not in _git("branch", "--list", cwd=run.repo)
    assert not run.task.exists()
    assert not (run.runtime / "agent_token_Child").exists()


@pytest.mark.parametrize("resource, links, where", [
    ("src/**", {"src/sub/escape": "{outside}"}, "src/sub/escape"),
    ("*/x", {"a/x": "{outside}/x"}, "a/x"),
    ("src/**", {"docs/deep/escape": "{outside}"}, "src/shared/deep/escape"),
])
def test_adapter_rejects_deep_worktree_symlink_escape(tmp_path, resource, links, where):
    run = _adapter_run(tmp_path, resource, links=links, root_escape=False)
    _stdout, stderr = run.proc.communicate(timeout=60)
    assert run.proc.returncode == 2, stderr
    assert (
        f"resource escapes the worktree through a symlink: {resource} ({where})" in stderr
    )
    assert _mail_calls(run) == ["retire"]
    assert not run.worktree.exists()


def test_adapter_accepts_deep_internal_symlinks_and_reaches_reservation(tmp_path):
    run = _adapter_run(tmp_path, "src/**,tests/**/*.py,src/*/deep/**", block_reserve=True, links={
        "src/pkg/deep/docs": "../../../docs",
        "src/pkg/loop": "..",
        "tests/unit/fixture.py": "../test_app.py",
    })
    deadline = time.monotonic() + 60
    while not run.marker.exists() and run.proc.poll() is None and time.monotonic() < deadline:
        time.sleep(0.05)
    assert run.marker.exists(), run.proc.stderr.read() if run.proc.poll() is not None else ""
    os.killpg(run.proc.pid, signal.SIGTERM)
    _stdout, stderr = run.proc.communicate(timeout=30)
    assert "resource" not in stderr, stderr
    assert _mail_calls(run) == ["reserve", "retire"]
    assert not run.worktree.exists()


def test_adapter_termination_cleans_up_launch_artifacts(tmp_path):
    run = _adapter_run(tmp_path, "src/**", block_reserve=True)
    deadline = time.monotonic() + 60
    while not run.marker.exists() and run.proc.poll() is None and time.monotonic() < deadline:
        time.sleep(0.05)
    assert run.marker.exists(), run.proc.stderr.read() if run.proc.poll() is not None else ""
    os.killpg(run.proc.pid, signal.SIGTERM)
    _stdout, stderr = run.proc.communicate(timeout=30)
    assert run.proc.returncode == 143, stderr
    assert _mail_calls(run) == ["reserve", "retire"]
    assert not run.worktree.exists()
    assert not run.task.exists()
    assert not (run.runtime / "agent_token_Child").exists()


# --------------------------------------------------------------------------- #
# Packaging
# --------------------------------------------------------------------------- #
def test_service_runner_prefers_optional_provider_entrypoint(monkeypatch, tmp_path):
    core = tmp_path / "server.py"
    provider = tmp_path / "provider_server.py"
    core.write_text("# core\n", encoding="utf-8")
    monkeypatch.setattr(service_runner, "HERE", tmp_path)
    assert service_runner._default_server_path() == core
    provider.write_text("# provider\n", encoding="utf-8")
    assert service_runner._default_server_path() == provider


def test_provider_installer_ships_dashboard_extension():
    text = (ROOT / "scripts" / "install-gemini-provider.sh").read_text(encoding="utf-8")
    assert '"dashboard/provider_server.py"' in text
    assert '"dashboard/gemini_provider_runtime.py"' in text
    assert "service runner cannot load optional" in text


def test_gemini_dashboard_adapter_is_shell_parseable():
    result = _REAL_RUN(
        ["bash", "-n", str(ADAPTER)],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("selected", ["high", "medium", "low"])
@pytest.mark.parametrize("effort", ["low", "medium", "high"])
def test_gemini_selected_effort_reaches_registration_and_launcher(gemini_env, selected, effort):
    result = server.do_spawn(_gemini_payload(
        gemini_env, model=f"gemini-4-neon-{selected}", effort=effort))
    expected = f"gemini-4-neon-{effort}"
    assert result["ok"] is True
    assert (result["model"], result["effort"]) == (expected, effort)
    assert gemini_env.launches.registrations["Sunny-Curie"]["model"] == expected
    [(args, kwargs)] = gemini_env.launches.launched
    assert args[args.index("--model") + 1] == expected
    assert kwargs["env"]["AGENTSTACK_GEMINI_MODEL"] == expected
    assert kwargs["env"]["AGENTSTACK_GEMINI_EFFORT"] == effort


def test_gemini_effort_resolution_cannot_bypass_model_allowlist(gemini_env, monkeypatch):
    monkeypatch.setenv("AGENTSTACK_GEMINI_MODELS", "gemini-4-neon-high")
    result = server.do_spawn(_gemini_payload(gemini_env, effort="low"))
    assert result == {"ok": False, "error": (
        "model not allowed for provider gemini at effort low: gemini-4-neon-low")}
    assert not gemini_env.launches.mcp_calls
    assert not gemini_env.launches.launched


def test_gemini_xhigh_resolves_model_before_registration_and_adapter(gemini_env, monkeypatch):
    high = "gemini-4-neon-high"
    xhigh = "gemini-4-neon-xhigh"
    monkeypatch.setenv("AGENTSTACK_GEMINI_MODELS", high)
    payload = _gemini_payload(gemini_env, model=high, effort="xhigh")
    assert server.do_spawn(payload) == {"ok": False, "error": (
        f"model not allowed for provider gemini at effort xhigh: {xhigh}")}
    assert not gemini_env.launches.mcp_calls
    monkeypatch.setenv("AGENTSTACK_GEMINI_MODELS", f"{high},{xhigh}")
    result = server.do_spawn(payload)
    assert result["ok"] is True
    assert (result["model"], result["effort"]) == (xhigh, "xhigh")
    assert gemini_env.launches.registrations[result["child_name"]]["model"] == xhigh
    [(args, kwargs)] = gemini_env.launches.launched
    assert args[args.index("--model") + 1] == xhigh
    assert kwargs["env"]["AGENTSTACK_GEMINI_MODEL"] == xhigh
    assert kwargs["env"]["AGENTSTACK_GEMINI_EFFORT"] == "xhigh"


def test_gemini_unqualified_custom_model_is_preserved(gemini_env, monkeypatch):
    monkeypatch.setenv("AGENTSTACK_GEMINI_MODELS", "custom-model")
    result = server.do_spawn(_gemini_payload(gemini_env, model="custom-model", effort="low"))
    assert result["ok"] is True
    assert result["model"] == "custom-model"


def test_gemini_unsuffixed_model_rejects_xhigh_before_registration(gemini_env, monkeypatch):
    # The catalog offers xhigh only for families with a -xhigh variant.
    monkeypatch.setenv("AGENTSTACK_GEMINI_MODELS", "custom-model")
    assert server.do_spawn(_gemini_payload(gemini_env, model="custom-model", effort="xhigh")) == {
        "ok": False, "error": "effort not allowed for provider gemini: xhigh"}
    assert not gemini_env.launches.mcp_calls
    assert not gemini_env.launches.launched


def test_gemini_cli_order_model_source_and_dynamic_efforts(gemini_env, monkeypatch):
    from dashboard import mobile_projection
    discovered = (
        "gemini-5-argon-high", "gemini-5-argon-max", "gemini-5-argon-low", "gemini-4-neon-high")
    monkeypatch.setattr(server.codex_models, "resolve_launcher", lambda: server.codex_models.LauncherPolicy())
    monkeypatch.setattr(gemini_runtime, "_discover_models", lambda: discovered)
    monkeypatch.setattr(
        server,
        "_spawn_scientist_statuses",
        lambda _adjectives, scientists: {name: "unknown" for name in scientists},
    )
    provider = next(p for p in server.spawn_names_payload(models_only=True)["providers"] if p["id"] == "gemini")
    assert provider["model_source"] == "cli"
    assert provider["default_model"] == "gemini-5-argon-high"
    assert provider["models"][0] == "gemini-5-argon-high"
    assert provider["model_efforts"]["gemini-5-argon-high"] == ["low", "high", "max"]
    assert provider["efforts"] == ["low", "high", "max"]
    assert provider["effort_default"] == "high"

    # Poll helpers read in-memory cache with zero subprocess discovery calls.
    monkeypatch.setattr(
        gemini_runtime, "_discover_models",
        lambda: pytest.fail("model_efforts_for(discover=False) must not spawn discovery"),
    )
    monkeypatch.setattr(gemini_runtime, "_CLI_CATALOG_CACHE", (("fixture", 0, 0), 1e12, discovered))
    assert server._live_effort_levels("antigravity", "gemini-5-argon-high") == ("low", "high", "max")
    assert mobile_projection.effort_levels("antigravity", "gemini-5-argon-high") == ("low", "high", "max")
    assert gemini_runtime.model_efforts_for("gemini-unknown") == ("low", "high", "max")
    assert gemini_runtime.model_efforts_for(None) == ("low", "high", "max")

    # Empty cache falls back cleanly to _EFFORTS without spawning discovery.
    monkeypatch.setattr(gemini_runtime, "_CLI_CATALOG_CACHE", None)
    assert gemini_runtime.model_efforts_for("gemini-unknown") == gemini_runtime._EFFORTS
    assert gemini_runtime.model_efforts_for(None) == gemini_runtime._EFFORTS

    monkeypatch.setattr(gemini_runtime, "_discover_models", lambda: discovered)
    result = server.do_spawn(_gemini_payload(
        gemini_env, model="gemini-5-argon-high", effort="max", dry_run=True))
    assert result["ok"] is True
    assert result["model"] == "gemini-5-argon-max"
    assert result["effort"] == "max"


def test_gemini_shell_scripts_accept_dynamic_efforts_and_reject_unsafe(tmp_path):
    repo = _make_repo(tmp_path)
    home = tmp_path / "install"
    fake_bin = tmp_path / "bin"
    _executable(fake_bin / "agy", "#!/bin/sh\n")
    _executable(fake_bin / "tmux", "#!/bin/sh\n")
    hooks = home / "hooks"
    hooks.mkdir(parents=True)
    for helper in ("agentstack-gemini-child-mail", "agentstack-gemini-stream", "agentstack-gemini-mcp"):
        _executable(home / "bin" / helper, "#!/bin/sh\n")
    _executable(home / "bin/agentstack-preregister-child", "#!/bin/sh\nprintf '%s\\n' FixtureAgent\n")
    _executable(hooks / "spawn_gemini_preregistered.sh", "#!/bin/sh\nexit 0\n")
    base_env = {
        **{k: v for k, v in os.environ.items() if not k.startswith("AGENTSTACK_")},
        "HOME": str(tmp_path),
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "PARENT_AGENT": "FixtureParent",
        "AGENTSTACK_HOME": str(home),
        "AGENTSTACK_LABEL_PREFIX": "org.agentstack.test.gemini-adapter",
        "AGENTSTACK_HOOKS_DIR": str(hooks),
        "AGENTSTACK_RUNTIME_DIR": str(tmp_path / "runtime"),
        "AGENTSTACK_PROJECT_KEY": "/fixture-project",
        "AGENTSTACK_PYTHON": sys.executable,
    }
    child_script = ROOT / "hooks" / "spawn_gemini_child.sh"
    start_script = ROOT / "bin" / "agent-start-gemini"
    for good in ("xhigh", "max", "none"):
        r_child = _REAL_RUN(
            ["/bin/bash", str(child_script), "--effort", good, "--resources", "src/**", "task", str(repo)],
            env=base_env, text=True, capture_output=True, timeout=15)
        assert r_child.returncode == 0, f"spawn_gemini_child rejected {good}: {r_child.stderr}"
        r_start = _REAL_RUN(
            ["/bin/bash", str(start_script), "--dry-run", str(repo)],
            env={**base_env, "AGENTSTACK_GEMINI_EFFORT": good}, text=True, capture_output=True, timeout=15)
        assert r_start.returncode == 0, f"agent-start-gemini rejected {good}: {r_start.stderr}"
        prereg_dir = tmp_path / f"prereg-{good}"
        prereg_dir.mkdir()
        r_prereg = _adapter_run(prereg_dir, "src/**,/etc/**", effort=good)
        _out, err = r_prereg.proc.communicate(timeout=15)
        assert "invalid effort" not in err, f"spawn_gemini_preregistered rejected {good}: {err}"
    for bad in ("bad;rm", "HIGH", "a b", ""):
        r_child = _REAL_RUN(
            ["/bin/bash", str(child_script), "--effort", bad, "--resources", "src/**", "task", str(repo)],
            env=base_env, text=True, capture_output=True, timeout=15)
        assert r_child.returncode == 2, f"spawn_gemini_child accepted {bad!r}"
        if bad:
            r_start = _REAL_RUN(
                ["/bin/bash", str(start_script), "--dry-run", str(repo)],
                env={**base_env, "AGENTSTACK_GEMINI_EFFORT": bad}, text=True, capture_output=True, timeout=15)
            assert r_start.returncode != 0, f"agent-start-gemini accepted {bad!r}"
    prereg_bad_dir = tmp_path / "prereg-bad"
    prereg_bad_dir.mkdir()
    r_prereg_bad = _adapter_run(prereg_bad_dir, "src/**", effort="bad;rm")
    _out, err = r_prereg_bad.proc.communicate(timeout=15)
    assert r_prereg_bad.proc.returncode == 2 and "invalid effort" in err


@pytest.mark.parametrize("model", [
    "gemini-pro-orchestrator", "gemini-pro-orchestrator-argon", "gemini-pro-orchestrator-neon",
])
def test_gemini_orchestrator_launches_without_adjustable_effort(gemini_env, model):
    assert gemini_runtime._catalog_item([model])["model_efforts"] == {model: []}
    payload = _gemini_payload(gemini_env, model=model)
    assert server.do_spawn({**payload, "effort":"high"}) == {
        "ok": False, "error": f"effort is fixed for Gemini model: {model}"}
    assert not gemini_env.launches.launched
    payload.pop("effort")
    launched = server.do_spawn(payload)
    assert launched["ok"] and launched["model"] == model
    [(argv, kwargs)] = gemini_env.launches.launched
    assert argv[argv.index("--model") + 1] == model and "--effort" not in argv
    assert kwargs["env"]["AGENTSTACK_GEMINI_EFFORT"] == ""


def test_claude_configuration_error_and_missing_default_are_visible_and_block_launch():
    """Exercise the actual modal functions rather than only matching source text."""
    rendered = (ROOT / "dashboard/index.html").read_text()
    script = _extract_ui_script(rendered)
    submit = re.search(r"async function submitSpawn\(\)\{.*?\n\}", rendered, re.DOTALL)
    assert submit
    script += "\n" + submit.group(0)
    harness = _UI_HARNESS.split('const out={};', 1)[0]
    catalog = {"providers": [
        {"id": "claude", "label": "Claude", "models": [], "default_model": "",
         "model_error": "AGENTSTACK_CLAUDE_MODELS contains invalid model IDs"},
        {"id": "codex", "label": "Codex", "models": ["gpt-test-9"], "default_model": "gpt-test-9"},
    ]}
    scenarios = r'''
const out={};
renderSpawnProviders(normalizeSpawnProviders(CATALOG));
out.invalid={...state(),tabs:spmProviders.map(p=>p.id),html:SPM('spm-models').innerHTML};
selectSpawnProvider('codex');out.codex=state();
selectSpawnProvider('claude');out.invalidAgain=state();
CATALOG.providers[0]={id:'claude',label:'Claude',models:['claude-sonnet-5','claude-future-9'],default_model:''};
renderSpawnProviders(normalizeSpawnProviders(CATALOG));
out.noDefault=state();
selectSpawnModel('claude-future-9');out.chosen=state();
CATALOG.providers[0].models.reverse();
renderSpawnProviders(normalizeSpawnProviders(CATALOG));out.reordered=state();
CATALOG.providers[0].models.push('claude-opus-5-5');
CATALOG.providers[0].default_model='claude-opus-5-5';
renderSpawnProviders(normalizeSpawnProviders(CATALOG));out.fixedDefault=state();
CATALOG.providers[0].models=[];
CATALOG.providers[0].model_error='AGENTSTACK_CLAUDE_MODELS contains invalid model IDs';
renderSpawnProviders(normalizeSpawnProviders(CATALOG));
SPM('spm-task').value='work';SPM('spm-dir').value='/repo';
submitSpawn();out.submitStatus=SPM('spm-stat').textContent;
process.stdout.write(JSON.stringify(out));
'''
    result = subprocess.run(
        ["node", "-e", "const CATALOG=" + json.dumps(catalog) + ";\n" + script + harness + scenarios],
        text=True, capture_output=True, timeout=10, check=True,
    )
    cases = json.loads(result.stdout)
    assert cases["invalid"]["tabs"] == ["claude", "codex"]
    assert cases["invalid"]["payload"]["provider"] == "claude"
    assert cases["invalid"]["launchDisabled"] is True
    assert 'role="alert"' in cases["invalid"]["html"]
    assert "CONFIGURATION ERROR" in cases["invalid"]["html"]
    assert "AGENTSTACK_CLAUDE_MODELS" in cases["invalid"]["html"]
    assert cases["codex"]["launchDisabled"] is False
    assert "AGENTSTACK_CLAUDE_MODELS" not in cases["codex"]["status"]
    assert cases["invalidAgain"]["launchDisabled"] is True
    for case in ("noDefault", "reordered"):
        assert cases[case]["payload"]["model"] == ""
        assert cases[case]["launchDisabled"] is True
    assert cases["chosen"]["payload"]["model"] == "claude-future-9"
    assert cases["chosen"]["launchDisabled"] is False
    assert cases["fixedDefault"]["payload"]["model"] == "claude-opus-5-5"

    assert cases["submitStatus"] == "AGENTSTACK_CLAUDE_MODELS contains invalid model IDs"


@pytest.fixture(autouse=True)
def isolate_codex_discovery_cache(monkeypatch, tmp_path):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "isolated-codex-cache"))
    monkeypatch.delenv("AGENTSTACK_CODEX_MODELS", raising=False)


@pytest.mark.parametrize("provider", ["gemini", "claude"])
def test_non_codex_spawn_does_not_probe_a_codex_launcher(gemini_env, monkeypatch, provider):
    monkeypatch.setattr(server.codex_models, "resolve_launcher", lambda: pytest.fail("non-Codex spawn must not probe Codex"))
    payload = _gemini_payload(gemini_env) if provider == "gemini" else {
        "parent": "Parent", "name": "Sunny-Curie", "task": "work",
        "dir": str(gemini_env.repo), "provider": "claude", "model": "claude-opus-5-5",
    }
    assert server.do_spawn(payload)["ok"] is True


@pytest.mark.parametrize("headless", [False, True])
def test_cockpit_payload_launch_uses_headless_policy(monkeypatch, gemini_env, headless):
    monkeypatch.setenv("AGENTSTACK_AUTO_OPEN_CHILD", "1" if headless else "0")
    annotations = []
    def annotate(*args):
        annotations.append(args)
        return {"ok": True}
    monkeypatch.setattr(server, "_write_annotation", annotate)
    payload = {
        "provider": "claude", "model": "claude-sonnet-5", "effort": None,
        "dir": str(gemini_env.repo), "task": "check cockpit", "name": "Sunny-Curie",
        "parent": "Parent", "standalone": False, "headless": headless,
        "worktree": False, "worktree_base": "", "role": "review",
        "emoji": "🔎", "group": "release", "async": False,
    }
    assert len(payload) == 15
    result = server.do_spawn(payload)
    assert result["ok"] is True and result["provider"] == "claude"
    [(args, kwargs)] = gemini_env.launches.launched
    assert args[0] == str(gemini_env.claude_launcher)
    assert kwargs["env"]["AGENTSTACK_AUTO_OPEN_CHILD"] == ("0" if headless else "1")
    assert annotations == [("Sunny-Curie", "review", "release")]
