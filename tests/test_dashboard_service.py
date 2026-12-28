"""Dashboard service supervision, diagnostics, and bounded log coverage."""

from __future__ import annotations

import pytest

import json
import http.server
import os
import pathlib
import plistlib
import pty
import re
import shutil
import shlex
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from service_teardown import TEST_LABEL_PREFIX  # noqa: E402
from _installed_client_payload import runtime_contract_sources  # noqa: E402


ROOT = pathlib.Path(__file__).resolve().parent.parent
RUNNER = ROOT / "dashboard" / "service_runner.py"
PLIST_TEMPLATE = ROOT / "dashboard" / "agentdashboard.plist.template"
RUNTIME_CONTRACT_SOURCES = runtime_contract_sources()


class _DashboardVersionHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        if self.path != "/api/version":
            self.send_response(404)
            self.end_headers()
            return
        body = json.dumps(self.server.version_payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _start_dashboard_version_server():
    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), _DashboardVersionHandler
    )
    server.version_payload = {
        "name": "orrery-telemetry", "version": "test", "api": 1,
    }
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def _wait_for(path: pathlib.Path, needle: str, timeout: float = 10.0) -> str:
    deadline = time.monotonic() + timeout
    text = ""
    while time.monotonic() < deadline:
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            pass
        if needle in text:
            return text
        time.sleep(0.05)
    raise AssertionError(f"{needle!r} not found in {path}:\n{text}")


def _runner_env(tmp_path: pathlib.Path) -> dict[str, str]:
    env = os.environ.copy()
    runtime = tmp_path / "runtime"
    env.update({
        "AGENTSTACK_RUNTIME_DIR": str(runtime),
        "AGENTSTACK_DASHBOARD_LOG": str(runtime / "dashboard.log"),
        "AGENTSTACK_DASHBOARD_RUN_STATE": str(runtime / "dashboard-service.json"),
        "AGENTSTACK_DASHBOARD_LOG_MAX_BYTES": str(1024 * 1024),
        "AGENTSTACK_DASHBOARD_LOG_BACKUPS": "2",
        "AGENTSTACK_DASHBOARD_RESTART_DELAY": "0",
    })
    return env


def _root_owner_is_trusted() -> bool:
    # Some container/rootless hosts map the filesystem root to a uid other than
    # 0 or the current user. Mail's log-directory guard intentionally rejects
    # that ancestry, so these full-install fixtures cannot run there.
    return os.stat("/").st_uid in (0, os.getuid())


def _isolated_installer_repo(tmp_path: pathlib.Path) -> pathlib.Path:
    repo = tmp_path / "installer-repo"
    repo.mkdir()
    for directory in ("bin", "dashboard", "scripts", "hooks", "examples", "packages"):
        shutil.copytree(ROOT / directory, repo / directory)
    for name in ("VERSION", ".gitignore"):
        shutil.copy2(ROOT / name, repo / name)
    for name in RUNTIME_CONTRACT_SOURCES:
        destination = repo / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, destination)
    return repo


def _write_marker_dashboard(path: pathlib.Path, marker: str) -> None:
    path.write_text(
        """#!/usr/bin/env python3
import http.server
import json
import os
import pathlib

MARKER = %r
REVISION = pathlib.Path(__file__).resolve().parents[1] / "REVISION"
COMMIT = REVISION.read_text().strip() if REVISION.exists() else None

class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        body = json.dumps({"marker": MARKER, "commit": COMMIT}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

http.server.ThreadingHTTPServer(
    ("127.0.0.1", int(os.environ["AGENTSTACK_PORT"])), Handler
).serve_forever()
""" % marker,
        encoding="utf-8",
    )


def _wait_for_marker(port: int, marker: str, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/api/agents", timeout=0.5
            ) as response:
                payload = json.loads(response.read())
            if payload.get("marker") == marker:
                return payload
        except Exception as exc:  # The process may still be starting or replacing.
            last_error = exc
        time.sleep(0.05)
    raise AssertionError(
        f"dashboard marker {marker!r} did not appear on port {port}: {last_error}"
    )


def _pid_is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _wait_for_pid_exit(pid: int, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _pid_is_alive(pid):
            return
        time.sleep(0.05)
    raise AssertionError(f"process {pid} did not exit")


def _installer_upgrade_env(
    tmp_path: pathlib.Path,
    fake_bin: pathlib.Path,
    port: int,
) -> tuple[dict[str, str], pathlib.Path]:
    home = tmp_path / "home"
    install_dir = home / ".agentstack"
    project = tmp_path / "project"
    project.mkdir()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        mail_port = probe.getsockname()[1]
    # An agent-hosted test session carries its own AGENTSTACK_* settings; an
    # upgrade fixture must start from a clean install environment.
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("AGENTSTACK_")
    }
    env.update({
        "HOME": str(home),
        "CODEX_HOME": str(home / ".codex"),
        "PATH": f"{fake_bin}:{env['PATH']}",
        "AGENTSTACK_PYTHON": sys.executable,
        "AGENTSTACK_HOME": str(install_dir),
        "AGENTSTACK_LABEL_PREFIX": TEST_LABEL_PREFIX,
        "AGENTSTACK_MAIL_STATE_ROOT": str(install_dir / "mail"),
        "AGENTSTACK_MAIL_SERVICE_VENV": str(
            pathlib.Path(sys.executable).parent.parent
        ),
        "AGENTSTACK_MAIL_PACKAGE_SOURCE": str(ROOT / "packages" / "agentstack_mail"),
        "AGENTSTACK_MCP_URL": f"http://127.0.0.1:{mail_port}/mcp",
        "AGENTSTACK_PORT": str(port),
        "AGENTSTACK_PROJECT_KEY": str(project),
        "AGENTSTACK_TERMINAL": "none",
    })
    return env, install_dir


def _fake_python_39() -> str:
    return """#!/bin/sh
case "$2" in
  *"sys.version_info[:3]"*)
    echo 3.9.6
    exit 0
    ;;
  *"sys.version_info >= (3, 11)"*)
    exit 1
    ;;
esac
echo "fake Python 3.9 only supports version probes" >&2
exit 1
"""


def test_service_definitions_use_runner_runtime_log_and_restart_policy():
    with PLIST_TEMPLATE.open("rb") as handle:
        plist = plistlib.load(handle)
    assert plist["ProgramArguments"][1] == "__INSTALL_DIR__/service_runner.py"
    assert plist["KeepAlive"] is True
    assert plist["RunAtLoad"] is True
    assert plist["ThrottleInterval"] == 5
    assert plist["StandardOutPath"] == "__DASHBOARD_LOG__"
    assert plist["StandardErrorPath"] == "__DASHBOARD_LOG__"
    assert plist["EnvironmentVariables"]["AGENTSTACK_DASHBOARD_LOG"] == "__DASHBOARD_LOG__"
    assert plist["EnvironmentVariables"]["AGENTSTACK_LANG"] == "__LANG__"
    assert plist["EnvironmentVariables"]["AGENTSTACK_MURMUR"] == "__MURMUR__"
    assert plist["EnvironmentVariables"]["AGENTSTACK_SPAWN_DIRS"] == "__SPAWN_DIRS__"
    assert plist["EnvironmentVariables"]["AGENTSTACK_SPAWN_ROOTS"] == "__SPAWN_ROOTS__"
    assert plist["EnvironmentVariables"]["AGENTSTACK_WORKTREE_ROOT"] == "__WORKTREE_ROOT__"
    assert plist["EnvironmentVariables"]["AGENTSTACK_CODEX_CHILD_APPROVAL"] == "__CODEX_CHILD_APPROVAL__"
    assert plist["EnvironmentVariables"]["AGENTSTACK_CODEX_NETWORK"] == "__CODEX_NETWORK__"
    assert plist["EnvironmentVariables"]["AGENTSTACK_CHILD_DEFAULT_TOOLS"] == "__CHILD_DEFAULT_TOOLS__"
    assert plist["EnvironmentVariables"]["AGENTSTACK_CODEX_ADD_DIRS"] == "__CODEX_ADD_DIRS__"
    assert (
        plist["EnvironmentVariables"]["AGENTSTACK_CHILD_RESUME_RETENTION_DAYS"]
        == "__CHILD_RESUME_RETENTION_DAYS__"
    )
    # The dashboard's launchd PATH has no per-user Node prefix, so the installer
    # resolves codex in the operator's shell and hands the path to the service.
    assert plist["EnvironmentVariables"]["AGENTSTACK_CODEX_BIN"] == "__CODEX_BIN__"
    installer_text = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
    assert "--codex-bin)" in installer_text
    # Resolved to a codex that runs (tests/test_install_codex_bin.py covers the rules).
    assert 'CODEX_BIN_SETTING="$(find_usable_codex_bin)"' in installer_text
    assert installer_text.count('"AGENTSTACK_CODEX_BIN": "$CODEX_BIN_SETTING"') >= 3
    assert '__CODEX_BIN__ "$CODEX_BIN_SETTING"' in installer_text
    assert plist["EnvironmentVariables"]["AGENTSTACK_PORTRAITS_DIR"] == "__PORTRAITS_DIR__"
    assert plist["EnvironmentVariables"]["AGENTSTACK_CUSTOM_PORTRAITS"] == "__CUSTOM_PORTRAITS__"
    assert plist["EnvironmentVariables"]["AGENTSTACK_CLAUDE_MODELS"] == "__CLAUDE_MODELS__"
    assert "CLAUDE_CONFIG_DIR" not in plist["EnvironmentVariables"]
    assert plist["EnvironmentVariables"]["AGENTSTACK_CODEX_MODELS"] == "__CODEX_MODELS__"

    installer = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
    assert 'ExecStart=":{esc(python_bin)}" "{esc(os.path.join(dashboard_dir, "service_runner.py"))}"' in installer
    assert '"Restart=always"' in installer
    assert "AGENTSTACK_DASHBOARD_SELF_RESTART=1" in installer


def test_core_copy_distributes_the_standalone_authority_parser(tmp_path):
    source = (ROOT / "scripts/install.sh").read_text()
    block = source[source.index("GEMINI_RUNTIME_FILES=("):source.index("\n# The child MCP proxy")]
    staged = tmp_path / "source"
    staged.mkdir()
    module = ROOT / "dashboard/legacy_http_admission.py"
    shutil.copy2(module, staged)
    (staged / "provider_server.py").write_text("# Gemini entry point fixture")
    for folder in (staged, staged / "providers"):
        cache = folder / "__pycache__"
        cache.mkdir(parents=True)
        (cache / "module.cpython-312.pyc.123").write_bytes(b"temporary")
    (staged / "providers/parser.py").write_text("pass")
    installed = tmp_path / "installed"
    result = subprocess.run(["/bin/bash", "-euc", 'DRY_RUN=false\nplan() { :; }\n' + block +
                             '\ncopy_core_tree "$1" "$2" dashboard\n', "fixture", str(staged), str(installed)],
                            env={"HOME": str(tmp_path), "PATH": os.environ["PATH"]},
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert (installed / module.name).read_bytes() == module.read_bytes()
    assert not (installed / "provider_server.py").exists()
    assert (installed / "providers/parser.py").read_text() == "pass"
    assert not list(installed.rglob("__pycache__"))
    result = subprocess.run([sys.executable, "-c", 'import runpy,sys; print(runpy.run_path(sys.argv[1])["configured_origins"](sys.argv[2]))',
                             str(installed / module.name), "https://dashboard.example"],
                            capture_output=True, text=True, check=True)
    assert "dashboard.example" in result.stdout


@pytest.mark.parametrize("writer", ["installer", "controller", "systemd"])
def test_dashboard_origins_survive_each_service_writer(tmp_path, writer):
    from test_install_launchd_placeholders import _render
    value = "http://dashboard.example:19878 https://dashboard.example"
    output = _render(tmp_path, writer, "legacy", "", {"DASHBOARD_ALLOWED_ORIGINS_SETTING": value})
    if writer == "systemd":
        values = dict(re.findall(r'^Environment="([^=]+)=(.*)"$', output.read_text(), re.MULTILINE))
    else:
        values = plistlib.loads(output.read_bytes())["EnvironmentVariables"]
    assert values["AGENTSTACK_DASHBOARD_ALLOWED_ORIGINS"] == value


def test_dashboard_origins_reach_foreground_and_background_environment(tmp_path):
    stack = tmp_path / "stack"
    dashboard = stack / "dashboard"
    dashboard.mkdir(parents=True)
    shutil.copytree(ROOT / "bin/lib", stack / "bin/lib")
    shutil.copy2(ROOT / "dashboard/agentctl.sh", dashboard)
    value = "https://dashboard.example http://dashboard.example:19878"
    env_file = stack / "env.sh"
    env_file.write_text("export AGENTSTACK_DASHBOARD_ALLOWED_ORIGINS=" + shlex.quote(value) + "\n")
    (dashboard / "server.py").write_text('import os; print(os.environ["AGENTSTACK_DASHBOARD_ALLOWED_ORIGINS"])')
    env = {"HOME": str(tmp_path / "home"), "PATH": os.environ["PATH"],
           "AGENTSTACK_ENV_FILE": str(env_file), "AGENTSTACK_PYTHON": sys.executable}
    result = subprocess.run(["/bin/bash", str(dashboard / "agentctl.sh"), "fg"],
                            env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == value
    source = (ROOT / "dashboard/agentctl.sh").read_text()
    start = source.index("export_background_env() {")
    function = source[start:source.index("\nstart_background() {", start)]
    variables = set(re.findall(r'\$([A-Z][A-Z_0-9]*)', function))
    env.update({name: "" for name in variables})
    env["DASHBOARD_ALLOWED_ORIGINS_SETTING"] = value
    result = subprocess.run(["/bin/bash", "-euc", function +
                             '\nexport_background_env\nexec "$1" -c \'import os; print(os.environ["AGENTSTACK_DASHBOARD_ALLOWED_ORIGINS"])\'',
                             "fixture", sys.executable], env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == value


def test_launchd_install_explicitly_kickstarts_before_checking_health(
    tmp_path,
):
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    for name, body in {
        "tmux": "#!/bin/sh\nexit 0\n",
        "uname": "#!/bin/sh\necho Darwin\n",
        "uv": "#!/bin/sh\nexit 0\n",
        # A Linux CI host has no macOS launchctl; the dry-run only probes it.
        "launchctl": "#!/bin/sh\nexit 0\n",
    }.items():
        command = fake_bin / name
        command.write_text(body, encoding="utf-8")
        command.chmod(0o755)

    home = tmp_path / "home"
    project = tmp_path / "project"
    project.mkdir()
    env = os.environ.copy()
    env.update({
        "HOME": str(home),
        "PATH": f"{fake_bin}:{env['PATH']}",
        "AGENTSTACK_TERMINAL": "none",
        # Hermetic: nothing listens on port 1, so the installer plans a fresh
        # provision instead of detecting whatever mail server runs on this host.
        "AGENTSTACK_MCP_URL": "http://127.0.0.1:1/mcp",
    })
    result = subprocess.run(
        [
            "bash", str(ROOT / "scripts" / "install.sh"),
            "--dashboard-only", "--dry-run",
            "--install-dir", str(home / ".agentstack"),
            "--project-key", str(project),
            "--port", "18952",
            "--label-prefix", "org.agentstack.order-test",
        ],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    lines = result.stdout.splitlines()
    dashboard_lines = [
        line for line in lines if "org.agentstack.order-test.agentdashboard" in line
    ]
    enable = next(i for i, line in enumerate(dashboard_lines) if " enable " in line)
    bootout = next(i for i, line in enumerate(dashboard_lines) if " bootout " in line)
    wait = next(i for i, line in enumerate(dashboard_lines) if "wait for launchctl unload" in line)
    bootstrap = next(i for i, line in enumerate(dashboard_lines) if " bootstrap " in line)
    kickstart = next(i for i, line in enumerate(dashboard_lines) if " kickstart " in line)
    assert enable < bootout < wait < bootstrap < kickstart


def test_agentctl_restart_reinstalls_selected_launchd_environment(tmp_path):
    from test_install_launchd_placeholders import PLACEHOLDER

    stack = tmp_path / "stack"
    dashboard = stack / "dashboard"
    dashboard.mkdir(parents=True)
    shutil.copytree(ROOT / "bin/lib", stack / "bin/lib")
    shutil.copy2(ROOT / "scripts/lib/launchd_helpers.sh", stack / "bin/lib")
    for name in ("agentctl.sh", "agentdashboard.plist.template"):
        shutil.copy2(ROOT / "dashboard" / name, dashboard / name)
    env_file = stack / "env.sh"

    def select(origins):
        env_file.write_text(
            "export AGENTSTACK_DASHBOARD_ALLOWED_ORIGINS=" + shlex.quote(origins) + "\n"
        )

    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    state = tmp_path / "loaded-environment.json"
    calls = tmp_path / "launchctl-calls.jsonl"
    stub = fake_bin / "launchctl.py"
    # launchd caches the environment at bootstrap. Reading the plist at
    # kickstart would incorrectly let a render-only repair pass this test.
    stub.write_text(r"""from pathlib import Path
import json, os, plistlib, sys
state = Path(os.environ['TEST_LAUNCHCTL_STATE'])
calls = Path(os.environ['TEST_LAUNCHCTL_CALLS'])
op = sys.argv[1]
if op == 'print':
    _, uid, label = sys.argv[2].split('/')
    if state.exists():
        sys.exit(0)
    print(f'Could not find service "{label}" in domain for user gui: {uid}', file=sys.stderr)
    sys.exit(113)
record = {'op': op}
if op == 'bootout':
    state.unlink(missing_ok=True)
elif op == 'bootstrap':
    environment = plistlib.loads(Path(sys.argv[3]).read_bytes())['EnvironmentVariables']
    state.write_text(json.dumps(environment))
elif op == 'kickstart':
    record['environment'] = json.loads(state.read_text())
elif op != 'enable':
    raise SystemExit(99)
with calls.open('a') as stream:
    stream.write(json.dumps(record) + '\n')
""")
    launchctl = fake_bin / "launchctl"
    launchctl.write_text("#!/bin/sh\nexec " + shlex.join([sys.executable, str(stub)]) + ' "$@"\n')
    launchctl.chmod(0o755)
    uname = fake_bin / "uname"
    uname.write_text("#!/bin/sh\necho Darwin\n")
    uname.chmod(0o755)
    env = {
        "PATH": str(fake_bin) + os.pathsep + os.environ["PATH"],
        "HOME": str(tmp_path / "home"),
        "AGENTSTACK_HOME": str(stack),
        "AGENTSTACK_ENV_FILE": str(env_file),
        "AGENTSTACK_PYTHON": sys.executable,
        "AGENTSTACK_LABEL_PREFIX": TEST_LABEL_PREFIX + ".restart",
        "AGENTSTACK_RUNTIME_DIR": str(tmp_path / "runtime"),
        "AGENTSTACK_PORT": "19878",
        "TEST_LAUNCHCTL_STATE": str(state),
        "TEST_LAUNCHCTL_CALLS": str(calls),
    }

    def run(action):
        result = subprocess.run(
            ["/bin/bash", str(dashboard / "agentctl.sh"), action],
            env=env, capture_output=True, text=True, timeout=30,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert "launchd mode" in result.stdout

    select("http://old.example:19878")
    run("start")
    assert json.loads(state.read_text())["AGENTSTACK_DASHBOARD_ALLOWED_ORIGINS"] == "http://old.example:19878"
    calls.write_text("")
    select("https://dashboard.example http://dashboard.example:19878")
    run("restart")
    events = [json.loads(row) for row in calls.read_text().splitlines()]
    environment = events[-1]["environment"]
    assert environment["AGENTSTACK_DASHBOARD_ALLOWED_ORIGINS"] == "https://dashboard.example http://dashboard.example:19878"
    assert [event["op"] for event in events] == [
        "enable", "bootout", "bootstrap", "kickstart",
    ]
    plist = (pathlib.Path(env["HOME"]) / "Library/LaunchAgents" /
             (env["AGENTSTACK_LABEL_PREFIX"] + ".agentdashboard.plist"))
    assert not PLACEHOLDER.findall(plist.read_text()), "unexpanded restart placeholders"


@pytest.mark.parametrize("mode", ["owned", "foreign-fragment", "foreign-exec", "no-http"])
def test_agentctl_uses_installed_systemd_dashboard_unit(tmp_path, mode):
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    for name, body in {
        "uname": "echo Linux",
        "launchctl": "exit 1",
        "curl": "echo 200",
        "systemctl": """
if [ "$2" = show ] && [ "$3" = --all ]; then
  printf 'LoadState=loaded\nFragmentPath=%s\nMainPID=101\n' "$TEST_FRAGMENT"
else
  echo "$*" >> "$SYSTEMCTL_LOG"
fi
""",
        "busctl": """
if [ "$3" = call ]; then
  printf '%s\n' '{"type":"o","data":["/fixture/unit"]}'
else
  printf '%s\n' "$TEST_EXEC_START"
fi
""",
        "python": 'if [ "$2" = ready ]; then exit "$TEST_READY"; fi\n'
                  + "exec " + shlex.quote(sys.executable) + ' "$@"',
    }.items():
        command = fake_bin / name
        command.write_text(f"#!/bin/sh\n{body}\n")
        command.chmod(0o755)
    label_prefix = TEST_LABEL_PREFIX + ".systemd"
    label = f"{label_prefix}.agentdashboard.service"
    unit = tmp_path / ".config" / "systemd" / "user" / label
    unit.parent.mkdir(parents=True)
    unit.touch()
    log = tmp_path / "systemctl.log"
    python = fake_bin / "python"
    runner = ROOT / "dashboard/service_runner.py"
    fragment = unit
    if mode == "foreign-fragment":
        fragment = tmp_path / "different.config" / label
    if mode == "foreign-exec":
        runner = tmp_path / "Foreign Dashboard" / "service_runner.py"
    env = {
        "HOME": str(tmp_path), "AGENTSTACK_HOME": str(tmp_path),
        "AGENTSTACK_ENV_FILE": str(tmp_path / "env.sh"),
        "AGENTSTACK_LABEL_PREFIX": label_prefix, "AGENTSTACK_PORT": "19878",
        "PATH": f"{fake_bin}:/usr/bin:/bin", "SYSTEMCTL_LOG": str(log),
        "AGENTSTACK_PYTHON": str(python), "TEST_FRAGMENT": str(fragment),
        "TEST_READY": "1" if mode == "no-http" else "0",
        "TEST_EXEC_START": json.dumps({"type": "a(sasbttttuii)", "data": [
            [str(python), [str(python), str(runner)], False, 0, 0, 0, 0, 0, 0, 0],
        ]}),
    }
    if mode in ("foreign-fragment", "foreign-exec"):
        for action in ("start", "restart", "stop", "uninstall"):
            result = subprocess.run(["/bin/bash", str(ROOT / "dashboard/agentctl.sh"), action],
                                    env=env, cwd=tmp_path, capture_output=True, text=True)
            assert result.returncode == 1
            assert "refusing to operate on the unverified systemd dashboard" in result.stderr
        stack = tmp_path / "installed"
        stack.mkdir()
        manifest = stack / "install-state.json"
        manifest.write_text(json.dumps({
            "install_dir": str(stack), "owned_files": [str(unit)],
            "services": [{"kind": "systemd-user", "unit": label, "path": str(unit),
                          "interpreter": str(python)}],
        }))
        # The manifest-based uninstaller must apply the same check as agentctl.
        uninstall = subprocess.run(["/bin/bash", str(ROOT / "scripts/uninstall.sh"), "--install-dir", str(stack)],
                                   env=env, cwd=tmp_path, capture_output=True, text=True)
        assert uninstall.returncode == 1
        assert "refusing to uninstall the unverified systemd dashboard" in uninstall.stderr
        assert manifest.exists()
        assert unit.exists() and not log.exists()
        return
    if mode == "no-http":
        for action in ("start", "restart"):
            result = subprocess.run(["/bin/bash", str(ROOT / "dashboard/agentctl.sh"), action],
                                    env=env, cwd=tmp_path, capture_output=True, text=True)
            assert result.returncode == 1
            assert "started" not in result.stdout
        return
    for action in ("start", "status", "restart", "stop", "uninstall"):
        result = subprocess.run(["/bin/bash", str(ROOT / "dashboard/agentctl.sh"), action],
                                env=env, cwd=tmp_path, capture_output=True, text=True, check=True)
        if action == "status":
            assert "service mode: systemd-user" in result.stdout
    assert log.read_text().splitlines() == [
        f"--user start -- {label}", f"--user is-active --quiet -- {label}",
        f"--user show -p ActiveState -p MainPID -- {label}", f"--user restart -- {label}",
        f"--user is-active --quiet -- {label}", f"--user stop -- {label}",
        f"--user disable --now -- {label}",
        "--user daemon-reload",
    ]
    assert not unit.exists()


def test_agentctl_stop_with_systemd_unit_also_stops_live_background(tmp_path):
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    log = tmp_path / "systemctl.log"
    label_prefix = TEST_LABEL_PREFIX + ".stop-both"
    label = f"{label_prefix}.agentdashboard.service"
    unit = tmp_path / ".config" / "systemd" / "user" / label
    unit.parent.mkdir(parents=True)
    unit.touch()
    python = fake_bin / "python"
    runner = ROOT / "dashboard" / "service_runner.py"
    for name, body in {
        "uname": "echo Linux",
        "launchctl": "exit 1",
        "curl": "echo 200",
        "systemctl": """
if [ "$2" = show ] && [ "$3" = --all ]; then
  printf 'LoadState=loaded\nFragmentPath=%s\nMainPID=101\n' "$TEST_FRAGMENT"
else
  echo "$*" >> "$SYSTEMCTL_LOG"
fi
""",
        "busctl": """
if [ "$3" = call ]; then
  printf '%s\n' '{"type":"o","data":["/fixture/unit"]}'
else
  printf '%s\n' "$TEST_EXEC_START"
fi
""",
        "python": 'if [ "$2" = ready ]; then exit 0; fi\n'
                  + "exec " + shlex.quote(sys.executable) + ' "$@"',
    }.items():
        command = fake_bin / name
        command.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        command.chmod(0o755)

    runtime = tmp_path / "runtime"
    runtime.mkdir()
    process = subprocess.Popen(["/bin/sleep", "60"])
    reaper = threading.Thread(target=process.wait, daemon=True)
    reaper.start()
    pidfile = runtime / "dashboard.pid"
    pidfile.write_text(f"{process.pid}\n", encoding="utf-8")
    env = {
        "HOME": str(tmp_path), "AGENTSTACK_HOME": str(tmp_path),
        "AGENTSTACK_ENV_FILE": str(tmp_path / "env.sh"),
        "AGENTSTACK_LABEL_PREFIX": label_prefix, "AGENTSTACK_PORT": "19878",
        "AGENTSTACK_RUNTIME_DIR": str(runtime),
        "PATH": f"{fake_bin}:/usr/bin:/bin", "SYSTEMCTL_LOG": str(log),
        "AGENTSTACK_PYTHON": str(python), "TEST_FRAGMENT": str(unit),
        "TEST_EXEC_START": json.dumps({"type": "a(sasbttttuii)", "data": [
            [str(python), [str(python), str(runner)], False, 0, 0, 0, 0, 0, 0, 0],
        ]}),
    }
    try:
        result = subprocess.run(
            ["/bin/bash", str(ROOT / "dashboard/agentctl.sh"), "stop"],
            env=env, cwd=tmp_path, capture_output=True, text=True, timeout=30,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        reaper.join(timeout=2)
        assert not reaper.is_alive()
        assert process.returncode is not None
        assert not pidfile.exists()
        assert f"--user stop -- {label}" in log.read_text(encoding="utf-8").splitlines()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


@pytest.mark.parametrize("blocked", ["", "before-bootstrap", "before-background"])
def test_agentctl_enables_then_waits_for_bootout_before_bootstrap(tmp_path, blocked):
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    log = tmp_path / "launchctl.log"
    enabled = tmp_path / "enabled"
    pending = tmp_path / "pending-unload"
    count = tmp_path / "print-count"
    for name, body in {
        "uname": "#!/bin/sh\necho Darwin\n",
        "launchctl": """#!/bin/sh
echo "$1" >> "$AGENTSTACK_TEST_LAUNCHCTL_LOG"
case "$1" in
  enable)
    touch "$AGENTSTACK_TEST_ENABLED"
    ;;
  bootout)
    touch "$AGENTSTACK_TEST_PENDING"
    echo 0 > "$AGENTSTACK_TEST_PRINT_COUNT"
    ;;
  print)
    case "$2" in gui/*/*) ;; *) exit 90 ;; esac
    if [ "$AGENTSTACK_TEST_BLOCKED" = before-bootstrap ] ||
       [ -f "$AGENTSTACK_TEST_LAUNCHCTL_LOG.failed-bootstrap" ]; then
      exit 125
    fi
    if [ -f "$AGENTSTACK_TEST_PENDING" ]; then
      current=$(cat "$AGENTSTACK_TEST_PRINT_COUNT")
      if [ "$current" -lt 2 ]; then
        echo $((current + 1)) > "$AGENTSTACK_TEST_PRINT_COUNT"
        exit 0
      fi
      rm -f "$AGENTSTACK_TEST_PENDING"
    fi
    domain="${2%/*}"
    printf 'Could not find service "%s" in domain for user gui: %s\\n' "${2##*/}" "${domain#gui/}" >&2
    exit 113
    ;;
  bootstrap)
    [ -f "$AGENTSTACK_TEST_ENABLED" ] || exit 5
    [ ! -f "$AGENTSTACK_TEST_PENDING" ] || exit 5
    if [ "$AGENTSTACK_TEST_BLOCKED" = before-background ]; then
      touch "$AGENTSTACK_TEST_LAUNCHCTL_LOG.failed-bootstrap"
      exit 125
    fi
    ;;
esac
exit 0
""",
    }.items():
        command = fake_bin / name
        command.write_text(body, encoding="utf-8")
        command.chmod(0o755)

    home = tmp_path / "home"
    plist = home / "Library/LaunchAgents/org.agentstack.test.order.agentdashboard.plist"
    plist.parent.mkdir(parents=True)
    plist.write_text("OLD")
    env = os.environ.copy()
    env.update(
        {
            "HOME": str(home),
            "PATH": f"{fake_bin}:{env['PATH']}",
            "AGENTSTACK_ENV_FILE": str(tmp_path / "missing-env.sh"),
            "AGENTSTACK_LABEL_PREFIX": "org.agentstack.test.order",
            "AGENTSTACK_RUNTIME_DIR": str(tmp_path / "runtime"),
            "AGENTSTACK_TEST_LAUNCHCTL_LOG": str(log),
            "AGENTSTACK_TEST_ENABLED": str(enabled),
            "AGENTSTACK_TEST_PENDING": str(pending),
            "AGENTSTACK_TEST_PRINT_COUNT": str(count),
            "AGENTSTACK_TEST_BLOCKED": blocked,
        }
    )
    result = subprocess.run(
        ["/bin/bash", str(ROOT / "dashboard" / "agentctl.sh"), "start"],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    calls = log.read_text(encoding="utf-8").splitlines()
    assert calls[0:2] == ["enable", "bootout"], calls
    if blocked:
        assert result.returncode != 0
        assert "could not confirm dashboard job" in result.stderr
        assert "supervised-background" not in result.stdout + result.stderr
        assert plist.exists()
        assert not list(plist.parent.glob("*.staging.*"))
        if blocked == "before-bootstrap":
            assert "bootstrap" not in calls
            assert plist.read_text() == "OLD"
        else:
            assert "bootstrap" in calls
        return
    assert result.returncode == 0, result.stdout + result.stderr
    assert "started in launchd mode" in result.stdout
    bootstrap = calls.index("bootstrap")
    polls = [i for i, call in enumerate(calls) if call == "print"]
    assert len(polls) >= 3 and max(polls) < bootstrap, calls


@pytest.mark.skipif(
    os.environ.get("GITHUB_ACTIONS") == "true",
    reason="starts a real dashboard/service process; fails only on GitHub-hosted runners (no interactive user session), cause not isolated yet — run 33846626836",
)
@pytest.mark.skipif(
    not _root_owner_is_trusted(),
    reason="filesystem root has a remapped uid; Mail log safety rejects this host",
)
def test_launchd_in_place_upgrade_replaces_its_own_listener_with_new_code(
    tmp_path,
):
    repo = _isolated_installer_repo(tmp_path)
    _write_marker_dashboard(repo / "dashboard" / "server.py", "new-launchd")
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    new_pidfile = tmp_path / "new-launchd.pid"
    for name, body in {
        "tmux": "#!/bin/sh\nexit 0\n",
        "uname": "#!/bin/sh\necho Darwin\n",
        "uv": "#!/bin/sh\nexit 0\n",
        "launchctl": """#!/bin/sh
case "$*" in
  *agentdashboard*) ;;
  *org.agentstack.mobile-relay)
    case "$1" in
      print)
        printf '    path = %s\n    state = running\n' "$TEST_MOBILE_PLIST"
        exit 0
        ;;
      kickstart)
        [ "$2" = -k ] &&
          grep -Fq /local_model_makers.js "$AGENTSTACK_HOME/dashboard/mobile_relay.py" &&
          printf 'restarted\n' > "$TEST_MOBILE_RESTART"
        exit $?
        ;;
      *) exit 9 ;;
    esac
    ;;
  *)
    if [ "$1" = print ]; then
      case "$2" in
        gui/*/*)             # not the dashboard: Mail's individual lookup
          domain="${2%/*}"
          printf 'Could not find service "%s" in domain for user gui: %s\\n' "${2##*/}" "${domain#gui/}" >&2
          exit 113
          ;;
        gui/*) : ;;          # dashboard's domain listing
        *) exit 1 ;;
      esac
    else
      # Mail's bootout/bootstrap/enable must not fall into the Dashboard
      # registration block below and start a second dashboard process.
      exit 0
    fi
    ;;
esac
case "$1" in
  print)
    case "$2" in
      */*/*)
        if [ -f "$AGENTSTACK_TEST_LOADED_MARKER" ]; then
          printf '    path = %s\n    program = %s\n    pid = %s\n' \
            "$HOME/Library/LaunchAgents/org.agentstack.test.agentdashboard.plist" \
            "$AGENTSTACK_HOME/dashboard/service_runner.py" "$AGENTSTACK_TEST_OLD_PID"
          exit 0
        fi
        domain="${2%/*}"
        printf 'Could not find service "%s" in domain for user gui: %s\\n' "${2##*/}" "${domain#gui/}" >&2
        exit 113
        ;;
      *)
        printf 'gui/%s = {\n  services = {\n' "$(id -u)"
        if [ -f "$AGENTSTACK_TEST_LOADED_MARKER" ]; then
          printf '    123        0    org.agentstack.test.agentdashboard\n'
        fi
        printf '  }\n}\n'
        exit 0
        ;;
    esac
    ;;
  bootout)
    if kill -0 "$AGENTSTACK_TEST_OLD_PID" 2>/dev/null; then
      kill "$AGENTSTACK_TEST_OLD_PID" 2>/dev/null || true
      attempts=0
      while kill -0 "$AGENTSTACK_TEST_OLD_PID" 2>/dev/null && [ "$attempts" -lt 50 ]; do
        sleep 0.1
        attempts=$((attempts + 1))
      done
    fi
    rm -f "$AGENTSTACK_TEST_LOADED_MARKER"
    ;;
  bootstrap)
    nohup "$AGENTSTACK_PYTHON" \
      "$AGENTSTACK_HOME/dashboard/service_runner.py" >/dev/null 2>&1 &
    echo $! > "$AGENTSTACK_TEST_NEW_PIDFILE"
    ;;
esac
exit 0
""",
    }.items():
        command = fake_bin / name
        command.write_text(body, encoding="utf-8")
        command.chmod(0o755)

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env, install_dir = _installer_upgrade_env(tmp_path, fake_bin, port)
    mobile_restart = tmp_path / "mobile-restart"
    if sys.platform == "darwin":
        config = install_dir / "mobile.json"
        relay = install_dir / "dashboard/mobile_relay.py"
        relay.parent.mkdir(parents=True)
        relay.write_text("# Previous relay, without the new route\n")
        config.write_text('{"access":true}\n')
        config.chmod(0o600)
        mobile_plist = pathlib.Path(env["HOME"]) / "Library/LaunchAgents/org.agentstack.mobile-relay.plist"
        mobile_plist.parent.mkdir(parents=True)
        mobile_plist.write_bytes(plistlib.dumps({
            "Label": "org.agentstack.mobile-relay",
            "ProgramArguments": [sys.executable, str(relay), "--config", str(config)],
        }))
        env.update(AGENTSTACK_LAUNCHCTL=str(fake_bin / "launchctl"),
                   TEST_MOBILE_PLIST=str(mobile_plist), TEST_MOBILE_RESTART=str(mobile_restart))
    old_server = tmp_path / "old-dashboard.py"
    _write_marker_dashboard(old_server, "old-launchd")
    env["AGENTSTACK_CHILD_DEFAULT_TOOLS"] = "browser,screen:read:windows-mcp"
    old_process = subprocess.Popen(
        [sys.executable, str(old_server)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    loaded_marker = tmp_path / "launchd-loaded"
    loaded_marker.touch()
    env.update({
        "AGENTSTACK_TEST_OLD_PID": str(old_process.pid),
        "AGENTSTACK_TEST_NEW_PIDFILE": str(new_pidfile),
        "AGENTSTACK_TEST_LOADED_MARKER": str(loaded_marker),
    })
    try:
        _wait_for_marker(port, "old-launchd")
        result = subprocess.run(
            [
                "bash",
                str(repo / "scripts" / "install.sh"),
                "--dashboard-only",
            ],
            cwd=repo,
            env=env,
            text=True,
            capture_output=True,
            check=True,
        )
        assert old_process.wait(timeout=5) == -signal.SIGTERM
        _wait_for_marker(port, "new-launchd")
        new_pid = int(new_pidfile.read_text(encoding="utf-8").strip())
        assert new_pid != old_process.pid
        assert _pid_is_alive(new_pid)
        assert "managed dashboard owns port" in result.stdout
        assert "replacing it during this install" in result.stdout
        if sys.platform == "darwin":
            assert mobile_restart.read_text() == "restarted\n"
            assert "Restarted the mobile relay" in result.stdout
            assert config.read_text() == '{"access":true}\n'
        manifest = json.loads(
            (install_dir / "install-state.json").read_text(encoding="utf-8")
        )
        assert manifest["services"][0]["kind"] == "launchd"
        assert manifest["env"]["AGENTSTACK_CHILD_DEFAULT_TOOLS"] == "browser,screen:read:windows-mcp"
        with open(manifest["services"][0]["path"], "rb") as handle:
            installed_plist = plistlib.load(handle)
        assert installed_plist["EnvironmentVariables"]["AGENTSTACK_CHILD_DEFAULT_TOOLS"] == \
            "browser,screen:read:windows-mcp"
    finally:
        mailctl = install_dir / "bin" / "agentstack-mailctl"
        if mailctl.exists():
            subprocess.run(
                [str(mailctl), "stop"],
                env=env, text=True, capture_output=True, check=False,
            )
        if new_pidfile.exists():
            try:
                os.kill(int(new_pidfile.read_text().strip()), signal.SIGTERM)
            except ProcessLookupError:
                pass
        if _pid_is_alive(old_process.pid):
            old_process.terminate()
        old_process.wait(timeout=5)


def test_installer_still_rejects_an_unmanaged_listener(tmp_path):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    listener = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import socket,sys,time; "
                "s=socket.socket(); s.bind(('127.0.0.1',int(sys.argv[1]))); "
                "s.listen(); time.sleep(30)"
            ),
            str(port),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                break
        time.sleep(0.05)
    else:
        raise AssertionError("foreign listener did not start")

    install_dir = tmp_path / "home" / ".agentstack"
    env = os.environ.copy()
    env.update({
        "HOME": str(tmp_path / "home"),
        "AGENTSTACK_PYTHON": sys.executable,
        "AGENTSTACK_PORT": str(port),
        "AGENTSTACK_LABEL_PREFIX": "org.agentstack.foreign-listener-test",
        "AGENTSTACK_PROJECT_KEY": str(tmp_path / "project"),
        "AGENTSTACK_TERMINAL": "none",
    })
    try:
        result = subprocess.run(
            [
                "bash",
                str(ROOT / "scripts" / "install.sh"),
                "--assume-yes",
                "--dashboard-only",
                "--install-dir",
                str(install_dir),
            ],
            cwd=ROOT,
            env=env,
            text=True,
            capture_output=True,
        )
        assert result.returncode == 1
        assert f"port {port} is already in use" in result.stderr
        assert "managed dashboard owns port" not in result.stdout
        assert not install_dir.exists()
    finally:
        listener.terminate()
        listener.wait(timeout=5)


@pytest.mark.skipif(
    os.environ.get("GITHUB_ACTIONS") == "true",
    reason="starts a real dashboard/service process; fails only on GitHub-hosted runners (no interactive user session), cause not isolated yet — run 33846626836",
)
@pytest.mark.skipif(
    not _root_owner_is_trusted(),
    reason="filesystem root has a remapped uid; Mail log safety rejects this host",
)
def test_supervised_in_place_upgrade_stops_old_pid_and_runs_new_code(tmp_path):
    repo = _isolated_installer_repo(tmp_path)
    _write_marker_dashboard(repo / "dashboard" / "server.py", "supervised-v1")
    git = ["git", "-C", str(repo), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid"]
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "supervised-v1"]):
        subprocess.run([*git, *args], check=True)
    commit = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    for name, body in {
        "tmux": "#!/bin/sh\nexit 0\n",
        "uname": "#!/bin/sh\necho Darwin\n",
        "uv": "#!/bin/sh\nexit 0\n",
        "launchctl": """#!/bin/sh
case "$1" in
  print)
    case "$2" in
      */*/*)
        domain="${2%/*}"
        printf 'Could not find service "%s" in domain for user gui: %s\\n' "${2##*/}" "${domain#gui/}" >&2
        exit 113
        ;;
      *)
        printf 'gui/%s = {\n  services = {\n  }\n}\n' "$(id -u)"
        exit 0
        ;;
    esac
    ;;
  bootstrap) exit 125 ;;
esac
exit 0
""",
    }.items():
        command = fake_bin / name
        command.write_text(body, encoding="utf-8")
        command.chmod(0o755)

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env, install_dir = _installer_upgrade_env(tmp_path, fake_bin, port)
    command = [
        "bash",
        str(repo / "scripts" / "install.sh"),
        "--dashboard-only",
    ]
    first = subprocess.run(
        command,
        cwd=repo,
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    pidfile = install_dir / "runtime" / "dashboard.pid"
    old_pid = int(pidfile.read_text(encoding="utf-8").strip())
    try:
        assert "falling back to supervised background mode" in first.stderr
        # The checkout carries the optional Gemini dashboard extension; a core
        # install must neither ship it nor let the runner start through it.
        assert (repo / "dashboard" / "provider_server.py").is_file()
        assert not (install_dir / "dashboard" / "provider_server.py").exists()
        assert not (install_dir / "dashboard" / "gemini_provider_runtime.py").exists()
        state = json.loads(
            (install_dir / "runtime" / "dashboard-service.json").read_text(encoding="utf-8"))
        assert state["server_path"] == str(install_dir / "dashboard" / "server.py")
        # The dashboard finds the installed commit when it starts.
        assert _wait_for_marker(port, "supervised-v1")["commit"] == commit
        _write_marker_dashboard(repo / "dashboard" / "server.py", "supervised-v2")
        second = subprocess.run(
            command,
            cwd=repo,
            env=env,
            text=True,
            capture_output=True,
            check=True,
        )
        new_pid = int(pidfile.read_text(encoding="utf-8").strip())
        assert new_pid != old_pid
        _wait_for_pid_exit(old_pid)
        assert _pid_is_alive(new_pid)
        # An edited checkout is not that commit any more.
        assert _wait_for_marker(port, "supervised-v2")["commit"] is None
        assert "managed dashboard owns port" in second.stdout
        assert "stopping supervised background dashboard" in second.stdout
    finally:
        subprocess.run(
            [str(install_dir / "bin" / "agentstack-mailctl"), "stop"],
            env=env, text=True, capture_output=True, check=False,
        )
        if pidfile.exists():
            try:
                os.kill(int(pidfile.read_text().strip()), signal.SIGTERM)
            except ProcessLookupError:
                pass


def test_doctor_rejects_loaded_but_not_running_launchd_job(tmp_path):
    home = tmp_path / "home"
    install_dir = home / ".agentstack"
    runtime = install_dir / "runtime"
    database = tmp_path / "storage.sqlite3"
    project = tmp_path / "project"
    fake_bin = tmp_path / "fake-bin"
    version_server, version_thread = _start_dashboard_version_server()
    for directory in (
        install_dir / "dashboard",
        install_dir / "hooks",
        runtime,
        project,
        fake_bin,
    ):
        directory.mkdir(parents=True, exist_ok=True)
    for path in (
        install_dir / "dashboard" / "server.py",
        install_dir / "dashboard" / "service_runner.py",
        install_dir / "hooks" / "spawn_child.sh",
        runtime / "dashboard.log",
        database,
    ):
        path.touch()
    (install_dir / "hooks" / "spawn_child.sh").chmod(0o755)
    (install_dir / "env.sh").write_text(
        f"export AGENTSTACK_PYTHON={sys.executable}\n"
        f"export AGENTSTACK_MAIL_DB={database}\n"
        f"export AGENTSTACK_RUNTIME_DIR={runtime}\n"
        f"export AGENTSTACK_DASHBOARD_LOG={runtime / 'dashboard.log'}\n"
        f"export AGENTSTACK_PORT={version_server.server_port}\n"
        f"export AGENTSTACK_PROJECT_KEY={project}\n",
        encoding="utf-8",
    )
    (install_dir / "install-state.json").write_text(
        json.dumps({
            "services": [{
                "kind": "launchd",
                "label": "org.agentstack.test-dashboard",
                "path": str(home / "Library" / "LaunchAgents" / "test.plist"),
            }],
        }),
        encoding="utf-8",
    )
    for name, body in {
        "launchctl": (
            "#!/bin/sh\n"
            "printf '%s\\n' '{' '    state = not running' '}'\n"
        ),
        "tmux": "#!/bin/sh\nexit 1\n",
        "uv": "#!/bin/sh\nexit 0\n",
    }.items():
        command = fake_bin / name
        command.write_text(body, encoding="utf-8")
        command.chmod(0o755)
    env = os.environ.copy()
    env.update({
        "HOME": str(home),
        "PATH": f"{fake_bin}:{env['PATH']}",
    })

    try:
        result = subprocess.run(
            [
                "bash",
                str(ROOT / "scripts" / "doctor.sh"),
                "--install-dir",
                str(install_dir),
            ],
            env=env,
            text=True,
            capture_output=True,
        )

        assert result.returncode == 1
        assert "dashboard endpoint serving" in result.stdout
        assert "launchd job is loaded but not running" in result.stdout
        assert "actual mode is unmanaged-background" in result.stdout
        assert "ok: dashboard service mode launchd" not in result.stdout

        (fake_bin / "launchctl").write_text(
            "#!/bin/sh\nexit 1\n",
            encoding="utf-8",
        )
        unmanaged = subprocess.run(
            [
                "bash",
                str(ROOT / "scripts" / "doctor.sh"),
                "--install-dir",
                str(install_dir),
            ],
            env=env,
            text=True,
            capture_output=True,
        )
        assert unmanaged.returncode == 1  # manager drift remains actionable
        assert "dashboard endpoint serving" in unmanaged.stdout
        assert "is not loaded" in unmanaged.stdout
        assert "actual mode is unmanaged-background" in unmanaged.stdout
        assert "dashboard endpoint is not serving" not in unmanaged.stdout

        (fake_bin / "launchctl").write_text(
            "#!/bin/sh\nprintf '%s\\n' '{' '    state = running' '    pid = 4321' '}'\n",
            encoding="utf-8",
        )
        version_server.version_payload = {
            "name": "some-other-service", "version": "test", "api": 1,
        }
        wrong_endpoint = subprocess.run(
            [
                "bash",
                str(ROOT / "scripts" / "doctor.sh"),
                "--install-dir",
                str(install_dir),
            ],
            env=env,
            text=True,
            capture_output=True,
        )
        assert wrong_endpoint.returncode == 1
        assert "dashboard endpoint is not serving" in wrong_endpoint.stdout
        assert (
            "service manager is running but the dashboard endpoint is unavailable"
            in wrong_endpoint.stdout
        )

        version_server.version_payload = {
            "name": "orrery-telemetry", "version": "test", "api": 1,
        }
        running = subprocess.run(
            [
                "bash",
                str(ROOT / "scripts" / "doctor.sh"),
                "--install-dir",
                str(install_dir),
            ],
            env=env,
            text=True,
            capture_output=True,
        )
        # This fixture isolates dashboard supervision and intentionally does
        # not start ORRERY Mail, so doctor remains non-zero for that separate
        # service while still reporting the dashboard state precisely.
        assert running.returncode == 1
        assert "dashboard endpoint serving" in running.stdout
        assert "dashboard service mode launchd" in running.stdout
        assert "running" in running.stdout

        # 2026-09-30: the API generation went to 2; doctor only asks whether
        # the port serves ORRERY Telemetry, so any generation 1+ is serving.
        for api, serving in ((2, True), (3, True), (0, False), ("1", False), (None, False)):
            payload = {"name": "orrery-telemetry", "version": "test"}
            if api is not None:
                payload["api"] = api
            version_server.version_payload = payload
            report = subprocess.run(
                ["bash", str(ROOT / "scripts" / "doctor.sh"), "--install-dir", str(install_dir)],
                env=env, text=True, capture_output=True,
            )
            assert ("dashboard endpoint serving" in report.stdout) is serving, (api, report.stdout)
            assert ("dashboard endpoint is not serving" in report.stdout) is not serving, api
    finally:
        version_server.shutdown()
        version_thread.join()


def test_installer_rejects_explicit_python_39_before_writing(tmp_path):
    python39 = tmp_path / "usr" / "bin" / "python3"
    python39.parent.mkdir(parents=True)
    python39.write_text(_fake_python_39(), encoding="utf-8")
    python39.chmod(0o755)
    install_dir = tmp_path / "install"
    env = os.environ.copy()
    env["AGENTSTACK_PYTHON"] = str(python39)

    result = subprocess.run(
        [
            "bash", str(ROOT / "scripts" / "install.sh"),
            "--assume-yes", "--dashboard-only", "--dry-run",
            "--install-dir", str(install_dir),
            "--project-key", str(tmp_path),
        ],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
    )

    assert result.returncode == 1
    assert "AGENTSTACK_PYTHON must be Python 3.11 or newer" in result.stderr
    assert "found 3.9.6" in result.stderr
    assert str(python39) in result.stderr
    assert not install_dir.exists()


def test_installer_skips_old_path_python_for_versioned_candidate(tmp_path):
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    python39 = fake_bin / "python3"
    python39.write_text(_fake_python_39(), encoding="utf-8")
    python39.chmod(0o755)
    (fake_bin / "python3.11").symlink_to(sys.executable)
    for name in ("tmux", "uv"):
        command = fake_bin / name
        command.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        command.chmod(0o755)

    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("AGENTSTACK_")
    }
    env.update({
        "HOME": str(home),
        "PATH": f"{fake_bin}:/usr/bin:/bin",
        "AGENTSTACK_LABEL_PREFIX": TEST_LABEL_PREFIX,
    })
    # Hermetic: nothing listens on port 1, so the installer plans a fresh
    # provision instead of detecting whatever mail server runs on this host.
    env["AGENTSTACK_MCP_URL"] = "http://127.0.0.1:1/mcp"
    result = subprocess.run(
        [
            "bash", str(ROOT / "scripts" / "install.sh"),
            "--dashboard-only", "--dry-run",
            "--install-dir", str(tmp_path / "install"),
            "--project-key", str(tmp_path),
        ],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr

    python_lines = [
        line for line in result.stdout.splitlines() if line.startswith("python: ")
    ]
    assert len(python_lines) == 1
    # The contract is that the too-old `python3` sitting first on PATH is
    # rejected and something new enough is chosen instead. Asserting *which*
    # interpreter wins bakes in the maintainer's machine: here /usr/bin/python3
    # is 3.9, so the stub beside it was the only remaining candidate, while a
    # Linux CI runner also has /usr/bin/python3.12 and legitimately picks that.
    # Both obey the rule; only one satisfied the old assertion, and the test
    # had been failing on every CI run because of it.
    chosen = python_lines[0][len("python: "):]
    assert not chosen.startswith(f"{fake_bin / 'python3'} "), (
        f"installer selected the 3.9 stub it was supposed to skip: {chosen}"
    )
    version = re.search(r"\((\d+)\.(\d+)", chosen)
    assert version, f"no version reported in {chosen!r}"
    assert (int(version.group(1)), int(version.group(2))) >= (3, 11), chosen


@pytest.mark.skipif(
    os.environ.get("GITHUB_ACTIONS") == "true",
    reason="starts a real dashboard/service process; fails only on GitHub-hosted runners (no interactive user session), cause not isolated yet — run 33846626836",
)
@pytest.mark.skipif(
    not _root_owner_is_trusted(),
    reason="filesystem root has a remapped uid; Mail log safety rejects this host",
)
def test_macos_launchd_bootstrap_failure_falls_back_and_finishes_install(tmp_path):
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    launchctl_log = tmp_path / "launchctl.log"
    commands = {
        "tmux": "#!/bin/sh\nexit 0\n",
        "uname": "#!/bin/sh\necho Darwin\n",
        "uv": "#!/bin/sh\nexit 0\n",
        "launchctl": """#!/bin/sh
echo "$*" >> "$AGENTSTACK_TEST_LAUNCHCTL_LOG"
case "$1" in
  bootstrap)
    echo "Bootstrap failed: 125: Domain does not support specified action" >&2
    exit 125
    ;;
  print)
    case "$2" in
      */*/*)
        domain="${2%/*}"
        printf 'Could not find service "%s" in domain for user gui: %s\\n' "${2##*/}" "${domain#gui/}" >&2
        exit 113
        ;;
      *)
        printf 'gui/%s = {\n  services = {\n  }\n}\n' "$(id -u)"
        exit 0
        ;;
    esac
    ;;
esac
exit 0
""",
    }
    for name, body in commands.items():
        command = fake_bin / name
        command.write_text(body, encoding="utf-8")
        command.chmod(0o755)

    home = tmp_path / "home"
    install_dir = home / ".agentstack"
    project = tmp_path / "project"
    project.mkdir()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        mail_port = probe.getsockname()[1]
    env = os.environ.copy()
    env.update({
        "HOME": str(home),
        "CODEX_HOME": str(home / ".codex"),
        "PATH": f"{fake_bin}:{env['PATH']}",
        "AGENTSTACK_PYTHON": sys.executable,
        "AGENTSTACK_HOME": str(install_dir),
        "AGENTSTACK_LABEL_PREFIX": TEST_LABEL_PREFIX,
        "AGENTSTACK_MAIL_STATE_ROOT": str(install_dir / "mail"),
        "AGENTSTACK_MAIL_SERVICE_VENV": str(pathlib.Path(sys.executable).parent.parent),
        "AGENTSTACK_PORT": str(port),
        "AGENTSTACK_PROJECT_KEY": str(project),
        "AGENTSTACK_MCP_URL": f"http://127.0.0.1:{mail_port}/mcp",
        "AGENTSTACK_TERMINAL": "none",
        "AGENTSTACK_TEST_LAUNCHCTL_LOG": str(launchctl_log),
    })

    master_fd, slave_fd = pty.openpty()
    process = subprocess.Popen(
        ["bash", str(ROOT / "scripts" / "install.sh")],
        cwd=ROOT,
        env=env,
        stdin=slave_fd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    os.close(slave_fd)
    try:
        os.write(master_fd, b"yes\nyes\nyes\nyes\n")
        stdout, stderr = process.communicate(timeout=60)
    finally:
        os.close(master_fd)
    assert process.returncode == 0, stderr
    result = subprocess.CompletedProcess(process.args, process.returncode, stdout, stderr)
    try:
        manifest = json.loads(
            (install_dir / "install-state.json").read_text(encoding="utf-8")
        )
        assert manifest["services"] == [
            {
                "kind": "nohup",
                "pidfile": str(install_dir / "runtime" / "dashboard.pid"),
            },
            {
                "kind": "nohup",
                "pidfile": str(
                    install_dir / "mail-service/runtime/agentstack-mail.pid"
                ),
                "role": "ORRERY Mail",
            },
        ]
        assert "launchd could not bootstrap" in result.stderr
        assert "Service mode: supervised background" in result.stdout
        assert "dashboard healthy:" in result.stdout
        assert "bootstrap gui/" in launchctl_log.read_text(encoding="utf-8")
        assert not list((home / "Library" / "LaunchAgents").glob("*.plist"))
        assert "<!-- >>> claude-agent-stack (managed: agentstack-codex-setup) -->" in (
            home / ".codex" / "AGENTS.md"
        ).read_text(encoding="utf-8")
        claude_target = home / ".claude" / "CLAUDE.md"
        assert "<!-- >>> claude-agent-stack (managed: agentstack-claude-setup) -->" in claude_target.read_text(encoding="utf-8")
        assert not (project / "CLAUDE.md").exists()

        status = subprocess.run(
            ["bash", str(install_dir / "dashboard" / "agentctl.sh"), "status"],
            env=env,
            text=True,
            capture_output=True,
            check=True,
        )
        assert "service mode: supervised-background" in status.stdout
        assert "http 200" in status.stdout

        restart = subprocess.run(
            ["bash", str(install_dir / "dashboard" / "agentctl.sh"), "restart"],
            env=env,
            text=True,
            capture_output=True,
            check=True,
        )
        assert "started in supervised-background mode" in restart.stdout
        restarted_status = subprocess.run(
            ["bash", str(install_dir / "dashboard" / "agentctl.sh"), "status"],
            env=env,
            text=True,
            capture_output=True,
            check=True,
        )
        assert "service mode: supervised-background" in restarted_status.stdout

        doctor = subprocess.run(
            ["bash", str(install_dir / "bin" / "agentstack-doctor"),
             "--install-dir", str(install_dir)],
            env=env,
            text=True,
            capture_output=True,
        )
        assert "dashboard service mode supervised-background (pid " in doctor.stdout

        installer = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
        main = installer[installer.index("main() {"):]
        assert main.index("safe_managed_doc_setups") < main.index("start_service")
        assert main.index("start_service") < main.index("write_manifest")
    finally:
        subprocess.run(
            [str(install_dir / "bin" / "agentstack-mailctl"), "stop"],
            env=env,
            text=True,
            capture_output=True,
        )
        subprocess.run(
            ["bash", str(install_dir / "dashboard" / "agentctl.sh"), "stop"],
            env=env,
            text=True,
            capture_output=True,
        )


# Foreign and unreadable listener adoption is covered by test_install_mail_probe.py.


@pytest.mark.skipif(
    os.environ.get("GITHUB_ACTIONS") == "true",
    reason="starts a real dashboard/service process; fails only on GitHub-hosted runners (no interactive user session), cause not isolated yet — run 33846626836",
)
def test_mail_watcher_process_drives_health_and_agents_without_launchd(tmp_path):
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    tmux = fake_bin / "tmux"
    tmux.write_text(
        """#!/bin/sh
case "$1" in
  list-sessions)
    printf 'mail-watcher\\0371700000000\\0371700000100\\n'
    ;;
  list-panes)
    printf 'mail-watcher\\03711\\037bash\\037mail-watcher\\n'
    ;;
esac
""",
        encoding="utf-8",
    )
    tmux.chmod(0o755)
    launchctl = fake_bin / "launchctl"
    launchctl.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    launchctl.chmod(0o755)

    watcher_script = tmp_path / "watch_agent_mail_signals.sh"
    watcher_script.write_text(
        "#!/bin/sh\n"
        'while :; do : > "$AGENTSTACK_MAIL_WATCHER_HEARTBEAT"; sleep 1; done\n',
        encoding="utf-8",
    )
    watcher_script.chmod(0o755)
    heartbeat = tmp_path / "watcher-heartbeat"
    watcher_env = os.environ.copy()
    watcher_env["AGENTSTACK_MAIL_WATCHER_HEARTBEAT"] = str(heartbeat)
    watcher = subprocess.Popen([str(watcher_script)], env=watcher_env)

    pidfile = tmp_path / "watcher.pid"
    pidfile.write_text(f"{watcher.pid}\n", encoding="utf-8")
    database = tmp_path / "storage.sqlite3"
    database.touch()
    runtime = tmp_path / "runtime"
    signals = tmp_path / "signals"
    project = tmp_path / "project"
    runtime.mkdir()
    signals.mkdir()
    project.mkdir()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    test_home = tmp_path / "home"
    test_home.mkdir()
    install_home = test_home / ".agentstack"
    env = os.environ.copy()
    env.pop("TMUX", None)
    env.pop("TMUX_TMPDIR", None)
    env.update({
        "HOME": str(test_home),
        "AGENTSTACK_HOME": str(install_home),
        "AGENTSTACK_HOOKS_DIR": str(install_home / "hooks"),
        "AGENTSTACK_LABEL_PREFIX": TEST_LABEL_PREFIX,
        "PATH": f"{fake_bin}:{env['PATH']}",
        "AGENTSTACK_PORT": str(port),
        "AGENTSTACK_MAIL_DB": str(database),
        "AGENTSTACK_PROJECT_KEY": str(project),
        "AGENTSTACK_RUNTIME_DIR": str(runtime),
        "AGENTSTACK_SIGNALS_DIR": str(signals),
        "AGENTSTACK_MAIL_WATCHER_PIDFILE": str(pidfile),
        "AGENTSTACK_MAIL_WATCHER_HEARTBEAT": str(heartbeat),
        "AGENTSTACK_TERMINAL": "none",
    })
    dashboard = subprocess.Popen(
        [sys.executable, str(ROOT / "dashboard" / "server.py")],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    def get_json(path: str, timeout: float = 10.0) -> dict:
        deadline = time.monotonic() + timeout
        last_error = None
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}{path}",
                    timeout=1,
                ) as response:
                    return json.loads(response.read())
            except Exception as exc:  # server startup race
                last_error = exc
                time.sleep(0.05)
        raise AssertionError(f"dashboard endpoint did not start: {last_error}")

    try:
        health = get_json("/api/mail-watcher-health")
        assert health["watcher_running"] is True
        assert health["watcher_mode"] == "pidfile"
        assert health["watcher_pid"] == watcher.pid
        assert health["status"] == "green"

        agents = get_json("/api/agents")["agents"]
        watcher_card = next(row for row in agents if row["name"] == "mail-watcher")
        assert watcher_card["category"] == "infra"
        assert watcher_card["running"] is True
        assert watcher_card["live"] == "watcher: pidfile"

        watcher.terminate()
        watcher.wait(timeout=5)
        time.sleep(5.1)
        stale = get_json("/api/mail-watcher-health")
        assert stale["watcher_running"] is False
        assert stale["status"] == "red"
    finally:
        if watcher.poll() is None:
            watcher.terminate()
            watcher.wait(timeout=5)
        dashboard.terminate()
        dashboard.wait(timeout=10)


def test_mail_watcher_publishes_pidfile_and_live_heartbeat(tmp_path):
    watcher_lock = tmp_path / "watcher.lock"
    pidfile = watcher_lock / "watcher.pid"
    heartbeat = watcher_lock / "heartbeat"
    env = os.environ.copy()
    env.update({
        "AGENTSTACK_MAIL_HOME": str(tmp_path / "mail-home"),
        "AGENTSTACK_SIGNALS_DIR": str(tmp_path / "signals"),
        "AGENTSTACK_RUNTIME_DIR": str(tmp_path / "runtime"),
        "AGENTSTACK_MAIL_WATCHER_LOCK_DIR": str(watcher_lock),
    })
    watcher = subprocess.Popen(
        ["bash", str(ROOT / "hooks" / "watch_agent_mail_signals.sh")],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        _wait_for(pidfile, str(watcher.pid))
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not heartbeat.exists():
            time.sleep(0.05)
        assert heartbeat.exists()
        first_mtime = heartbeat.stat().st_mtime_ns
        while (
            time.monotonic() < deadline
            and heartbeat.stat().st_mtime_ns == first_mtime
        ):
            time.sleep(0.1)
        assert heartbeat.stat().st_mtime_ns > first_mtime
    finally:
        watcher.terminate()
        watcher.wait(timeout=10)

    assert not pidfile.exists()
    assert not heartbeat.exists()


def test_runner_records_sigkill_and_self_restarts_for_nohup(tmp_path):
    child = tmp_path / "crash_then_wait.py"
    counter = tmp_path / "attempts.txt"
    child.write_text(
        """import os
import pathlib
import signal
import time

counter = pathlib.Path(os.environ["DASHBOARD_TEST_COUNTER"])
try:
    attempt = int(counter.read_text()) + 1
except FileNotFoundError:
    attempt = 1
counter.write_text(str(attempt))
print(f"attempt={attempt}", flush=True)
if attempt == 1:
    os.kill(os.getpid(), signal.SIGKILL)
while True:
    time.sleep(1)
""",
        encoding="utf-8",
    )
    env = _runner_env(tmp_path)
    env["AGENTSTACK_DASHBOARD_SELF_RESTART"] = "1"
    env["DASHBOARD_TEST_COUNTER"] = str(counter)
    state_path = pathlib.Path(env["AGENTSTACK_DASHBOARD_RUN_STATE"])
    state_path.parent.mkdir(parents=True)
    state_path.write_text(json.dumps({"supervisor_pid": 999, "started_at": "old"}), encoding="utf-8")
    log_path = pathlib.Path(env["AGENTSTACK_DASHBOARD_LOG"])

    runner = subprocess.Popen([sys.executable, str(RUNNER), str(child)], env=env)
    try:
        text = _wait_for(log_path, "server | attempt=2")
        assert "unclean supervisor exit detected" in text
        assert "dashboard server exited" in text
        assert "signal=SIGKILL(9)" in text
        assert "restarting dashboard server in 0 seconds" in text
    finally:
        runner.send_signal(signal.SIGTERM)
        runner.wait(timeout=10)

    assert runner.returncode == 0
    assert not state_path.exists()
    text = log_path.read_text(encoding="utf-8")
    assert "supervisor received signal=SIGTERM(15)" in text
    assert "dashboard supervisor stopped after requested signal" in text


def test_runner_re_resolves_implicit_provider_path_after_provider_disappears(tmp_path):
    dashboard = tmp_path / "dashboard"
    dashboard.mkdir()
    core = dashboard / "server.py"
    core.write_text(
        """import pathlib
import time

print('core-fallback', flush=True)
pathlib.Path(__file__).with_name('core-ready').write_text('ready')
while True:
    time.sleep(1)
""",
        encoding="utf-8",
    )
    provider = dashboard / "provider_server.py"
    provider.write_text(
        """import pathlib

print('provider-start', flush=True)
pathlib.Path(__file__).unlink()
raise SystemExit(1)
""",
        encoding="utf-8",
    )
    runner_script = dashboard / "service_runner.py"
    shutil.copy2(RUNNER, runner_script)

    env = _runner_env(tmp_path)
    env["AGENTSTACK_DASHBOARD_SELF_RESTART"] = "1"
    log_path = pathlib.Path(env["AGENTSTACK_DASHBOARD_LOG"])
    runner = subprocess.Popen(
        [sys.executable, str(runner_script)],
        cwd=dashboard.parent,
        env=env,
    )
    try:
        text = _wait_for(log_path, "server | core-fallback")
        assert "server | provider-start" in text
        assert f"path={core}" in text
        assert not provider.exists()
    finally:
        runner.send_signal(signal.SIGTERM)
        runner.wait(timeout=10)

    assert runner.returncode == 0


def test_runner_rotates_logs_and_leaves_restart_to_service_manager(tmp_path):
    child = tmp_path / "noisy_failure.py"
    child.write_text(
        """for number in range(100):
    print(f"line-{number:03d}-" + "x" * 180, flush=True)
raise RuntimeError("controlled dashboard crash")
""",
        encoding="utf-8",
    )
    env = _runner_env(tmp_path)
    env["AGENTSTACK_DASHBOARD_LOG_MAX_BYTES"] = "1024"
    env["AGENTSTACK_DASHBOARD_LOG_BACKUPS"] = "2"
    log_path = pathlib.Path(env["AGENTSTACK_DASHBOARD_LOG"])

    result = subprocess.run(
        [sys.executable, str(RUNNER), str(child)],
        env=env,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 1
    logs = sorted(log_path.parent.glob("dashboard.log*"))
    assert [path.name for path in logs] == [
        "dashboard.log", "dashboard.log.1", "dashboard.log.2"
    ]
    assert all(path.stat().st_size <= 1400 for path in logs)
    combined = "\n".join(path.read_text(encoding="utf-8") for path in logs)
    assert "controlled dashboard crash" in combined
    assert "exit_code=1" in combined
    assert "leaving restart to the service manager" in combined


def test_supervised_child_exits_if_runner_is_sigkilled(tmp_path):
    child = tmp_path / "watch_supervisor.py"
    child.write_text(
        """import signal
import time
from dashboard.server import _start_supervisor_watchdog

_start_supervisor_watchdog()
print("watchdog-ready", flush=True)
while True:
    time.sleep(1)
""",
        encoding="utf-8",
    )
    env = _runner_env(tmp_path)
    env["PYTHONPATH"] = str(ROOT)
    log_path = pathlib.Path(env["AGENTSTACK_DASHBOARD_LOG"])
    runner = subprocess.Popen([sys.executable, str(RUNNER), str(child)], env=env)
    child_pid = 0
    try:
        text = _wait_for(log_path, "server | watchdog-ready")
        matches = re.findall(r"dashboard server started child_pid=(\d+)", text)
        assert matches
        child_pid = int(matches[-1])
        os.kill(runner.pid, signal.SIGKILL)
        runner.wait(timeout=5)

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                os.kill(child_pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        else:
            raise AssertionError(f"supervised child survived runner SIGKILL: {child_pid}")
    finally:
        if runner.poll() is None:
            runner.kill()
            runner.wait(timeout=5)
        if child_pid:
            try:
                os.kill(child_pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    state = pathlib.Path(env["AGENTSTACK_DASHBOARD_RUN_STATE"])
    assert state.exists(), "SIGKILL must leave a marker for the next service-manager restart"


@pytest.mark.parametrize("missing", RUNTIME_CONTRACT_SOURCES)
def test_installer_refuses_missing_runtime_contract_before_writing(tmp_path, missing):
    repo = _isolated_installer_repo(tmp_path)
    (repo / missing).unlink()
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    for name, body in {
        "tmux": "#!/bin/sh\nexit 0\n",
        "uname": "#!/bin/sh\necho Linux\n",
        "uv": "#!/bin/sh\nexit 0\n",
    }.items():
        path = fake_bin / name
        path.write_text(body)
        path.chmod(0o755)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env, install_dir = _installer_upgrade_env(tmp_path, fake_bin, port)
    result = subprocess.run(
        ["bash", str(repo / "scripts/install.sh"), "--dashboard-only", "--dry-run"],
        env=env, cwd=repo, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode != 0, result.stdout + result.stderr
    assert f"missing runtime client contract: {missing}" in result.stderr
    assert not install_dir.exists()


def test_runtime_contract_sources_survive_source_archive():
    import io
    import tarfile

    archive = subprocess.check_output(
        ["git", "archive", "--format=tar", "HEAD", "--", *RUNTIME_CONTRACT_SOURCES],
        cwd=ROOT,
    )
    with tarfile.open(fileobj=io.BytesIO(archive)) as source:
        for name in RUNTIME_CONTRACT_SOURCES:
            assert source.extractfile(name).read() == (ROOT / name).read_bytes()
