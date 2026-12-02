"""Codex history-binding diagnostics in the core doctor."""

from __future__ import annotations

import json
import os
import pathlib
import shlex
import subprocess
import sys
from contextlib import nullcontext

import pytest


ROOT = pathlib.Path(__file__).resolve().parent.parent
DOCTOR = ROOT / "scripts" / "doctor.sh"
PLUGIN_ID = "agentstack-codex-app@agentstack-local"


def _doctor_functions(source, end):
    return (
        f'. {shlex.quote(str(ROOT / "hooks/codex-bin.sh"))}\n'
        'CHILD_SHELL=/bin/bash\n'
        'CODEX_CHILD_PATH_SETUP="$(codex_launch_path_setup)"\n'
        'CODEX_PROBE_RUNNER=codex_launch_runner\nCODEX_LAUNCHER_CONTEXT_READY=1\n'
        + source[source.index("codex_launcher_search_path() {"):source.index(end)]
    )


def _fake_commands(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    codex = fake_bin / "codex"
    codex.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys, time\n"
        "if sys.argv[1:] == ['--version']:\n"  # the doctor's runnability probe
        "    print('codex-cli 0.157.0')\n"
        "    raise SystemExit(0)\n"
        "if os.environ.get('AGENTSTACK_TEST_CODEX_LOG'):\n"
        "    with open(os.environ['AGENTSTACK_TEST_CODEX_LOG'], 'a') as log:\n"
        "        log.write(json.dumps({'args': sys.argv[1:], 'home': os.environ.get('CODEX_HOME')}) + '\\n')\n"
        "local = sys.argv[1:] == ['plugin', 'list', '--json', '--marketplace', 'agentstack-local']\n"
        "if local and os.environ.get('AGENTSTACK_TEST_NO_MARKETPLACE_FLAG'):\n"
        "    raise SystemExit(2)\n"
        "if local or sys.argv[1:] == ['plugin', 'list', '--json']:\n"
        "    time.sleep(float(os.environ.get('AGENTSTACK_TEST_CODEX_DELAY', '0')))\n"
        "    key = 'AGENTSTACK_TEST_LOCAL_PLUGIN_LIST'\n"
        "    print(os.environ[key] if local and key in os.environ else os.environ['AGENTSTACK_TEST_PLUGIN_LIST'])\n"
        "    raise SystemExit(int(os.environ.get('AGENTSTACK_TEST_CODEX_RC', '0')))\n"
        "raise SystemExit(2)\n",
        encoding="utf-8",
    )
    codex.chmod(0o755)
    tmux = fake_bin / "tmux"
    tmux.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    tmux.chmod(0o755)
    return fake_bin, codex


def _run_doctor(tmp_path: pathlib.Path, plugin_list: dict) -> tuple[subprocess.CompletedProcess, pathlib.Path, pathlib.Path]:
    home = tmp_path / "home"
    install_dir = home / ".agentstack"
    codex_home = home / ".codex"
    project = home / "project"
    for directory in (install_dir, codex_home, project):
        directory.mkdir(parents=True, exist_ok=True)
    mail_db = install_dir / "mail.sqlite3"
    mail_db.touch()
    fake_bin, codex = _fake_commands(tmp_path)
    exports = {
        "AGENTSTACK_PYTHON": sys.executable,
        "AGENTSTACK_MAIL_DB": str(mail_db),
        "AGENTSTACK_MAIL_HTTP_BEARER_MODE": "disabled",
        "AGENTSTACK_MCP_URL": "http://127.0.0.1:9/mcp",
        "AGENTSTACK_PORT": "0",
        "AGENTSTACK_PROJECT_KEY": str(project),
        "AGENTSTACK_CODEX_BIN": str(codex),
    }
    (install_dir / "env.sh").write_text(
        "".join(f"export {key}={shlex.quote(value)}\n" for key, value in exports.items()),
        encoding="utf-8",
    )
    env = os.environ.copy()
    env.update(
        {
            "HOME": str(home),
            "CODEX_HOME": str(codex_home),
            "PATH": f"{fake_bin}:{env['PATH']}",
            "AGENTSTACK_TEST_PLUGIN_LIST": json.dumps(plugin_list),
        }
    )
    result = subprocess.run(
        ["/bin/bash", str(DOCTOR), "--install-dir", str(install_dir)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    return result, codex, codex_home


@pytest.mark.parametrize(
    ("plugin_list", "state_text"),
    [
        ({"installed": []}, "is not installed"),
        ({"installed": [{"pluginId": PLUGIN_ID, "enabled": False}]}, "installed but disabled"),
        ({"installed": [{"pluginId": PLUGIN_ID, "enabled": True}]}, "installed and enabled"),
    ],
)
def test_doctor_reports_launcher_paths_and_plugin_state(tmp_path, plugin_list, state_text):
    result, codex, codex_home = _run_doctor(tmp_path, plugin_list)
    output = result.stdout + result.stderr

    assert f"ok: Codex launcher binary {codex}" in output
    assert f"ok: Codex launcher CODEX_HOME {codex_home}" in output
    assert state_text in output
    assert "Codex apply_patch reservation guard" in output
    if state_text == "installed and enabled":
        assert "Codex lifecycle hook approval is unknown" in output
        assert "/hooks" in output
    else:
        assert "Claude-only use is unaffected" in output
        assert "warn: Codex history binding plugin" not in output
        assert "missing: Codex history binding plugin" not in output


# Exercise just the read-only diagnostic without unrelated missing-install
# errors obscuring whether this optional feature changes the doctor status.
def _probe(tmp_path, payload, *, returncode=0, delay=0, missing_binary=False, missing_home=False,
           local_payload=None, no_marketplace_flag=False, script_dir=None):
    fake_bin, codex = _fake_commands(tmp_path)
    codex_home = tmp_path / "custom codex home"
    if not missing_home:
        codex_home.mkdir()
        (codex_home / "config.toml").write_text("# user-owned; do not modify\n")
    log = tmp_path / "codex-calls.jsonl"
    source = DOCTOR.read_text()
    functions = _doctor_functions(source, '\nCODEX_HOME="')
    script = (
        "set -euo pipefail\n"
        + f"PYTHON_BIN={shlex.quote(sys.executable)}\n"
        + "status=0\n"
        + functions
        + '\nreport_codex_history_binding_prereqs "$1" "$2"\nexit "$status"\n'
    )
    env = dict(
        os.environ,
        HOME=str(tmp_path),
        AGENTSTACK_HOME=str(tmp_path / ".agentstack"),
        AGENTSTACK_TEST_PLUGIN_LIST=payload if isinstance(payload, str) else json.dumps(payload),
        AGENTSTACK_TEST_CODEX_RC=str(returncode),
        AGENTSTACK_TEST_CODEX_DELAY=str(delay),
        AGENTSTACK_TEST_CODEX_LOG=str(log),
    )
    if local_payload is not None:
        env["AGENTSTACK_TEST_LOCAL_PLUGIN_LIST"] = json.dumps(local_payload)
    if no_marketplace_flag:
        env["AGENTSTACK_TEST_NO_MARKETPLACE_FLAG"] = "1"
    if script_dir is not None:
        env["SCRIPT_DIR"] = str(script_dir)
    for key in ("AGENTSTACK_CODEX_BIN", "AGENTSTACK_RESERVED_IDENTITY"):
        env.pop(key, None)
    result = subprocess.run(
        ["/bin/bash", "-c", script, "doctor-probe", "" if missing_binary else str(codex), str(codex_home)],
        env=env,
        capture_output=True,
        text=True,
        timeout=12,
    )
    assert result.returncode == 0, result.stderr
    if not missing_home:
        assert (codex_home / "config.toml").read_text() == "# user-owned; do not modify\n"
    return result, log, codex_home


@pytest.mark.parametrize("payload", [
    "not json",
    {},
    [],
    {"installed": None},
    {"installed": [None]},
    {"installed": [{"id": PLUGIN_ID, "enabled": True}]},
    {"installed": [{"pluginId": PLUGIN_ID}]},
    {"installed": [{"pluginId": PLUGIN_ID, "enabled": "false"}]},
])
def test_unreadable_or_changed_registry_is_unknown_not_absent(tmp_path, payload):
    result, _, _ = _probe(tmp_path, payload)
    assert "plugin status is unknown" in result.stdout
    assert "is not installed" not in result.stdout
    assert "/hooks" in result.stdout


def test_failed_cli_cannot_claim_plugin_is_absent(tmp_path):
    result, _, _ = _probe(tmp_path, {"installed": []}, returncode=2)
    assert "plugin status is unknown" in result.stdout
    assert "is not installed" not in result.stdout


def test_stalled_cli_is_bounded_and_reports_unknown(tmp_path):
    result, log, _ = _probe(tmp_path, {"installed": []}, delay=10)
    assert "plugin status is unknown" in result.stdout
    # The stalled local query is not followed by a second wait.
    assert len(log.read_text().splitlines()) == 1


LOCAL_ARGS = ["plugin", "list", "--json", "--marketplace", "agentstack-local"]
FULL_ARGS = ["plugin", "list", "--json"]


def test_probe_uses_requested_home_and_only_lists_plugins(tmp_path):
    result, log, codex_home = _probe(tmp_path, {"installed": [{"pluginId": PLUGIN_ID, "enabled": True}]})
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    # Found in the local marketplace: the slow remote listing is not needed.
    assert calls == [{"args": LOCAL_ARGS, "home": str(codex_home)}]
    assert "installed and enabled" in result.stdout
    assert "hook approval is unknown" in result.stdout
    assert "new Codex process" in result.stdout


def test_absent_from_local_marketplace_is_confirmed_by_full_listing(tmp_path):
    custom = "agentstack-codex-app@custom-market"
    result, log, codex_home = _probe(
        tmp_path, {"installed": [{"pluginId": custom, "enabled": True}]},
        local_payload={"installed": []},
    )
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert calls == [{"args": LOCAL_ARGS, "home": str(codex_home)},
                     {"args": FULL_ARGS, "home": str(codex_home)}]
    assert f"installed and enabled ({custom})" in result.stdout
    assert "is not installed" not in result.stdout


def test_cli_without_marketplace_filter_falls_back_to_full_listing(tmp_path):
    result, log, _ = _probe(
        tmp_path, {"installed": [{"pluginId": PLUGIN_ID, "enabled": False}]}, no_marketplace_flag=True,
    )
    assert [json.loads(line)["args"] for line in log.read_text().splitlines()] == [LOCAL_ARGS, FULL_ARGS]
    assert "installed but disabled" in result.stdout


def _fake_reservation_diagnostic(tmp_path, exit_code=0):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "codex-reservation-status.py").write_text(
        "import os, sys\n"
        "print('ok: reservation probe', os.environ.get('AGENTSTACK_RESERVED_IDENTITY'),"
        " os.environ.get('AGENTSTACK_CODEX_BIN'))\n"
        "print('core probe', sys.argv[sys.argv.index('--core-home')+1])\n"
        f"raise SystemExit({exit_code})\n",
        encoding="utf-8",
    )
    return scripts


def test_reservation_diagnostic_runs_under_child_launch_context(tmp_path):
    # The app-server it starts must find the same node as a spawned child.
    scripts = _fake_reservation_diagnostic(tmp_path)
    enabled = {"installed": [{"pluginId": PLUGIN_ID, "enabled": True}]}
    result, _, _ = _probe(tmp_path, enabled, script_dir=scripts)
    codex = tmp_path / "fake-bin" / "codex"
    assert f"ok: reservation probe 1 {codex}" in result.stdout
    assert f"core probe {tmp_path / '.agentstack'}" in result.stdout


def test_failed_reservation_diagnostic_is_unknown_and_doctor_continues(tmp_path):
    scripts = _fake_reservation_diagnostic(tmp_path, exit_code=3)
    enabled = {"installed": [{"pluginId": PLUGIN_ID, "enabled": True}]}
    result, _, _ = _probe(tmp_path, enabled, script_dir=scripts)
    assert "reservation guard status is unknown" in result.stdout


@pytest.mark.parametrize("missing", ["binary", "home"])
def test_claude_only_or_missing_home_is_informational(tmp_path, missing):
    result, log, codex_home = _probe(
        tmp_path, {"installed": []}, missing_binary=missing == "binary", missing_home=missing == "home",
    )
    assert "Claude-only use is unaffected" in result.stdout
    assert not log.exists()
    if missing == "home":
        assert not codex_home.exists()


@pytest.mark.parametrize("explicit", [True, False])
def test_binary_resolution_matches_child_launcher(tmp_path, explicit):
    fake_bin, codex = _fake_commands(tmp_path)
    source = DOCTOR.read_text()
    functions = _doctor_functions(source, "report_codex_history_binding_prereqs() {")
    # An invalid configured path falls back to PATH, just as find_codex_bin does.
    configured = str(codex) if explicit else str(tmp_path / "removed-codex")
    result = subprocess.run(
        ["/bin/bash", "-c", "set -euo pipefail\n" + functions + "\nresolve_launcher_codex_bin"],
        env=dict(os.environ, HOME=str(tmp_path), AGENTSTACK_HOME=str(tmp_path / ".agentstack"), AGENTSTACK_CODEX_BIN=configured, PATH=f"{fake_bin}:{os.environ['PATH']}"),
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == str(codex)


# --- 2026-09-28: a codex that cannot run is a warning, not "ok" ---------------

def _report(tmp_path, codex, *, wsl=False, mount_root=None):
    source = DOCTOR.read_text()
    functions = _doctor_functions(source, '\nCODEX_HOME="')
    overrides = ""
    if wsl:
        overrides += "running_under_wsl() { return 0; }\n"
    if mount_root:
        overrides += f"WSL_WINDOWS_MOUNT_ROOT={shlex.quote(str(mount_root))}\n"
    overrides += "CODEX_VERSION_TIMEOUT_SECONDS=2\n"
    script = ("set -euo pipefail\n" + f"PYTHON_BIN={shlex.quote(sys.executable)}\n" + "status=0\n"
              + functions + "\n" + overrides
              + '\nreport_codex_history_binding_prereqs "$1" "$2"\nexit "$status"\n')
    home = tmp_path / "codex-home"
    home.mkdir(exist_ok=True)
    return subprocess.run(["/bin/bash", "-c", script, "doctor-probe", str(codex), str(home)],
                          env=dict(os.environ, HOME=str(tmp_path), AGENTSTACK_HOME=str(tmp_path / ".agentstack"), AGENTSTACK_TEST_PLUGIN_LIST="{}"),
                          capture_output=True, text=True, timeout=20)


def _script(path: pathlib.Path, body: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(0o755)
    return path


def test_codex_whose_version_fails_is_a_warning_with_a_fix(tmp_path):
    codex = _script(tmp_path / "bin" / "codex",
                    'echo "Error: Missing optional dependency @openai/codex-linux-x64" >&2\nexit 1\n')
    result = _report(tmp_path, codex)
    assert result.returncode == 0, result.stderr
    assert f"warn: Codex launcher binary {codex} cannot start Codex" in result.stdout
    assert "--version' exited with status 1 after" in result.stdout
    assert "Missing optional dependency @openai/codex-linux-x64" in result.stdout
    assert "within" not in result.stdout
    assert "hint: install Codex where this shell can run it" in result.stdout
    assert "ok: Codex launcher binary" not in result.stdout


def test_windows_codex_under_wsl_is_a_warning_naming_the_reason(tmp_path):
    mount = tmp_path / "mnt"
    codex = _script(mount / "c" / "Users" / "someone" / "AppData" / "Roaming" / "npm" / "codex", "exit 0\n")
    result = _report(tmp_path, codex, wsl=True, mount_root=mount)
    assert "cannot start Codex: it is a Windows install under" in result.stdout
    assert "ok: Codex launcher binary" not in result.stdout
    # Outside WSL the same path is an ordinary, runnable binary.
    result = _report(tmp_path, codex, wsl=False, mount_root=mount)
    assert f"ok: Codex launcher binary {codex}" in result.stdout


def test_codex_that_hangs_on_version_is_bounded(tmp_path):
    codex = _script(tmp_path / "bin" / "codex", "sleep 30\n")
    result = _report(tmp_path, codex)
    assert "did not finish within 2s and was stopped" in result.stdout


def test_codex_that_ignores_term_is_still_bounded(tmp_path):
    codex = tmp_path / "bin" / "codex"
    codex.parent.mkdir(parents=True)
    codex.write_text('#!/bin/bash\ntrap "" TERM\nwhile :; do sleep 0.1; done\n', encoding="utf-8")
    codex.chmod(0o755)
    result = _report(tmp_path, codex)  # subprocess timeout=20 would raise if unbounded
    assert "did not finish within 2s and was stopped" in result.stdout


@pytest.mark.parametrize(("output", "noted"), [
    ("codex-cli 0.153.4", True),
    ("codex-cli 0.157.0", True),
    ("codex-cli 0.158.0", True),
    ("codex-cli 0.159.0", False),
    ("codex-cli 0.159.1", False),
    ("codex-cli 1.0.0", False),
    ("codex-cli dev-build", False),
    ("", False),
])
def test_old_codex_cli_gets_an_update_note(tmp_path, output, noted):
    codex = _script(tmp_path / "bin" / "codex", f"echo {shlex.quote(output)}\n")
    result = _report(tmp_path, codex)
    assert result.returncode == 0, result.stderr
    assert f"ok: Codex launcher binary {codex}" in result.stdout
    assert ("npm install -g @openai/codex@latest" in result.stdout) is noted
    if noted:
        assert "0.159.0 or later" in result.stdout


def test_doctor_does_not_leave_a_stubborn_native_child_behind(tmp_path):
    from test_install_codex_bin import _alive, _wrapper_with_stubborn_native
    import time
    wrapper, pidfile = _wrapper_with_stubborn_native(tmp_path)
    try:
        result = _report(tmp_path, wrapper)
        assert "did not finish within 2s and was stopped" in result.stdout
        native_pid = int(pidfile.read_text())
        deadline = time.monotonic() + 3
        while _alive(native_pid) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert not _alive(native_pid), "native child survived the doctor probe"
    finally:
        if pidfile.exists():
            try:
                os.kill(int(pidfile.read_text()), 9)
            except (ProcessLookupError, ValueError):
                pass


@pytest.mark.parametrize("version, noted", [("0.158.0", True), ("0.159.1", False)])
def test_doctor_model_default_reports_fallback_from_selected_cli(tmp_path, version, noted):
    source = DOCTOR.read_text()
    function = source[source.index("report_codex_model_default() {"):source.index('\nCODEX_HOME="')]
    binary = _script(tmp_path / "bin" / "codex", f"echo 'codex-cli {version}'\n")
    script = f"set -euo pipefail\nPYTHON_BIN={shlex.quote(sys.executable)}\nCODEX_LAUNCHER_BIN={shlex.quote(str(binary))}\n" + function
    script += '\nreport_codex_model_default "$1" "$2"\n'
    # The catalog reads the installed env.sh separately from CODEX_HOME.
    result = subprocess.run(
        ["/bin/bash", "-c", script, "doctor-models", str(ROOT / "dashboard/codex_models.py"), str(tmp_path / "codex-home")],
        env={"HOME": str(tmp_path), "PATH": os.defpath},
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert ("starts from gpt-6-sol" in result.stdout) is noted
    if noted:
        assert "0.159.0 or later" in result.stdout


@pytest.mark.parametrize('state,expected', [('trusted', 'trusted'), ('untrusted', 'needs_review'),
                                          ('stale', 'needs_review'), ('disabled', 'disabled'),
                                          ('missing', 'missing'), ('broken', 'unknown')])
def test_read_only_reservation_guard_status(tmp_path, monkeypatch, capsys, state, expected):
    import importlib.util
    monkeypatch.syspath_prepend(str(ROOT / 'scripts'))
    spec = importlib.util.spec_from_file_location('reservation_status', ROOT / 'scripts/codex-reservation-status.py')
    diagnostic = importlib.util.module_from_spec(spec); spec.loader.exec_module(diagnostic)
    hook = {'key': 'fixture', 'pluginId': PLUGIN_ID, 'eventName': 'preToolUse',
            'matcher': '^apply_patch$', 'enabled': state != 'disabled',
            'trustStatus': 'trusted' if state == 'broken' else state, 'source': 'plugin', 'isManaged': False,
            'sourcePath': str(tmp_path / 'plugin/hooks/hooks.json'), 'handlerType': 'command',
            'command': '"$PLUGIN_ROOT/scripts/run-reservation-guard.sh"', 'async': False}
    class Server:
        def request(self, method, params):
            assert method == 'hooks/list' and params == {'cwds': [str(tmp_path)]}
            return {'data': [{'cwd': str(tmp_path), 'hooks': [] if state == 'missing' else [hook],
                              'errors': ['discovery failed'] if state == 'broken' else []}]}
    if state == 'broken':
        # Discovery rejects incomplete results. The CLI reports that as unknown.
        with pytest.raises(diagnostic.TrustUnavailable, match='hook discovery is incomplete'):
            diagnostic.plugin_hooks(Server(), tmp_path, PLUGIN_ID)
        monkeypatch.setattr(diagnostic, 'AppServer', lambda *args, **kwargs: nullcontext(Server()))
        monkeypatch.setattr(sys, 'argv', ['codex-reservation-status.py',
                            '--codex-binary', 'codex-fixture', '--codex-home', str(tmp_path),
                            '--cwd', str(tmp_path), '--plugin-id', PLUGIN_ID])
        diagnostic.main()
        output = capsys.readouterr()
        assert 'warn: Codex apply_patch reservation guard is unknown.' in output.out
        assert 'current hook definition is trusted' not in output.out
        assert not output.err
        hooks = None
    else:
        hooks = diagnostic.plugin_hooks(Server(), tmp_path, PLUGIN_ID)
    assert diagnostic.reservation_status(hooks, core_home=ROOT) == expected


@pytest.mark.parametrize('field,value', [('matcher', '^Bash$'), ('pluginId', 'other@local'),
                                         ('command', 'echo run-reservation-guard.sh'),
                                         ('async', True), ('source', 'user')])
def test_unrelated_or_changed_hook_cannot_claim_protection(tmp_path, monkeypatch, field, value):
    import importlib.util
    monkeypatch.syspath_prepend(str(ROOT / 'scripts'))
    spec = importlib.util.spec_from_file_location('reservation_status', ROOT / 'scripts/codex-reservation-status.py')
    diagnostic = importlib.util.module_from_spec(spec); spec.loader.exec_module(diagnostic)
    hook = dict(pluginId=PLUGIN_ID, eventName='preToolUse', matcher='^apply_patch$', enabled=True,
                trustStatus='trusted', source='plugin', isManaged=False,
                sourcePath=str(tmp_path / 'plugin/hooks/hooks.json'), handlerType='command',
                command='"$PLUGIN_ROOT/scripts/run-reservation-guard.sh"', **{'async': False})
    hook[field] = value
    class Server:
        def request(self, method, params):
            assert method == 'hooks/list'
            return {'data': [{'cwd': str(tmp_path), 'hooks': [hook], 'errors': []}]}
    hooks = diagnostic.plugin_hooks(Server(), tmp_path, PLUGIN_ID)
    assert diagnostic.reservation_status(hooks, core_home=ROOT) in {'unknown', 'missing'}


@pytest.mark.parametrize('missing', [
    'hooks/check-codex-file-reservation.py', 'hooks/codex_shell_targets.py',
    'bin/lib/global-client-loader.sh', 'bin/lib/protected_roots.py', None,
])
def test_trusted_metadata_cannot_hide_missing_core_files(tmp_path, monkeypatch, capsys, missing):
    import importlib.util
    monkeypatch.syspath_prepend(str(ROOT / 'scripts'))
    spec = importlib.util.spec_from_file_location('reservation_status', ROOT / 'scripts/codex-reservation-status.py')
    diagnostic = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(diagnostic)
    core = tmp_path / 'core'
    for filename in (
        'hooks/check-codex-file-reservation.py', 'hooks/check-file-reservation.sh',
        'hooks/codex_shell_targets.py', 'bin/lib/global-client-loader.sh', 'bin/lib/protected_roots.py',
    ):
        if filename != missing:
            path = core / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
    hook = dict(pluginId=PLUGIN_ID, eventName='preToolUse', matcher='^apply_patch$', enabled=True,
                trustStatus='trusted', source='plugin', isManaged=False,
                sourcePath=str(tmp_path / 'plugin/hooks/hooks.json'), handlerType='command',
                command='"$PLUGIN_ROOT/scripts/run-reservation-guard.sh"')
    shell = {**hook, 'matcher': '^(Bash|exec_command|shell_command|shell)$',
             'command': '"$PLUGIN_ROOT/scripts/run-shell-reservation-guard.sh"'}

    class Server:
        def request(self, method, params):
            assert method == 'hooks/list' and params == {'cwds': [str(tmp_path)]}
            return {'data': [{'cwd': str(tmp_path), 'hooks': [hook, shell], 'errors': []}]}

    monkeypatch.setattr(diagnostic, 'AppServer', lambda *args, **kwargs: nullcontext(Server()))
    monkeypatch.setattr(sys, 'argv', ['codex-reservation-status.py', '--codex-binary', 'codex-fixture',
                        '--codex-home', str(tmp_path), '--cwd', str(tmp_path), '--plugin-id', PLUGIN_ID,
                        '--core-home', str(core)])
    diagnostic.main()
    output = capsys.readouterr().out
    assert 'All 2 discovered ORRERY Codex hooks are trusted' in output
    inactive = 'inactive (core update required)'
    patch_state = inactive if missing and missing != 'hooks/codex_shell_targets.py' else 'enabled'
    shell_state = 'inactive (core update required)' if missing else 'enabled'
    assert f'Codex apply_patch reservation guard is {patch_state}' in output
    assert f'Codex managed shell reservation guard is {shell_state}' in output
