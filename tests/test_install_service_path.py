"""The service PATH must keep a Node-installed `codex` with its own runtime.

A Node wrapper resolves its platform package through the first `node` on PATH.
Under the service's minimal PATH that is a different Node than the one the
wrapper was installed under, so `codex app-server` dies and the dashboard
reports no Codex usage at all.
"""

from __future__ import annotations

import pathlib
import re
import shlex
import subprocess
import sys

import pytest


ROOT = pathlib.Path(__file__).resolve().parent.parent
INSTALLER = ROOT / "scripts" / "install.sh"
DEFAULT_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"


def _install_dashboard_only_payload(target):
    text = INSTALLER.read_text()
    body = text.split('install_payload() {', 1)[1].split('\n}\n', 1)[0]
    (target / 'bin').mkdir(parents=True, exist_ok=True)
    variables = {
        'TIER': 'tier0', 'DRY_RUN': 'false', 'REPO_ROOT': str(ROOT),
        'SCRIPT_DIR': str(ROOT / 'scripts'), 'INSTALL_DIR': str(target),
        'HOOKS_DIR': str(target / 'hooks'), 'DASHBOARD_DIR': str(target / 'dashboard'),
        'BIN_DIR': str(target / 'bin'),
        'MERGE_SETTINGS_SCRIPT': str(ROOT / 'scripts/lib/merge_settings.py'),
        'MERGE_CLAUDE_MCP_SCRIPT': str(ROOT / 'scripts/lib/merge_claude_mcp.py'),
        'RUNTIME_SCHEMA_SOURCE': str(ROOT / 'packages/agentstack_mail/src/agentstack_mail/schema_contract.py'),
        'RUNTIME_FIXTURE_SOURCE': str(ROOT / 'packages/agentstack_mail/fixtures/global-server-s2a.json'),
    }
    payload_lists = [
        re.search(rf'^{name}=\(\n.*?^\)', text, re.M | re.S).group()
        for name in ('RUNTIME_CLIENT_CONTRACT_SOURCES', 'RUNTIME_PUBLIC_ENTRY_SOURCES')
    ]
    script = '\n'.join(['set -e', *[key + '=' + shlex.quote(value) for key, value in variables.items()],
        *payload_lists,
        'plan() { :; }', 'copy_core_tree() { :; }',
        'install_payload() {' + body + '\n}', 'install_payload'])
    done = subprocess.run(['/bin/bash', '-c', script], cwd='/', stdin=subprocess.DEVNULL,
        env={'HOME': str(target.parent), 'PATH': '/usr/bin:/bin:/usr/sbin:/sbin'},
        text=True, capture_output=True, timeout=10)
    assert done.returncode == 0, done.stderr


def test_dashboard_only_payload_copies_and_updates_internal_reader(tmp_path):
    target = tmp_path / 'install'
    target.mkdir()
    private = target / 'private-config'
    private.write_bytes(b'keep configuration bytes')
    for _ in range(2):
        _install_dashboard_only_payload(target)
        assert (target / 'hooks/llm_secret_reader.py').read_bytes() == (ROOT / 'hooks/llm_secret_reader.py').read_bytes()
        assert (target / 'hooks/native_connections.py').read_bytes() == (ROOT / 'hooks/native_connections.py').read_bytes()
        assert private.read_bytes() == b'keep configuration bytes'
        if _ == 0:
            (target / 'hooks/llm_secret_reader.py').write_bytes(b'old installed reader')
            (target / 'hooks/native_connections.py').write_bytes(b'old installed connection rules')


def test_dashboard_only_installed_cutover_payload(tmp_path):
    target = tmp_path / 'install'
    _install_dashboard_only_payload(target)
    (target / 'env.sh').write_text('export AGENTSTACK_PORT=35123\n')
    probe = """
from pathlib import Path
from bin.lib import cutover_wrapper, scope_migrate

home = Path.cwd()
blocker = cutover_wrapper._payload_blocker(home)
assert not blocker, blocker
assert scope_migrate.read_settings(home)["AGENTSTACK_PORT"] == ("present-value", "35123")
"""
    result = subprocess.run(
        [sys.executable, '-B', '-c', probe], cwd=target,
        env={'HOME': str(tmp_path), 'PYTHONPATH': str(ROOT / 'packages/agentstack_mail/src')},
        text=True, capture_output=True, timeout=35,
    )
    assert result.returncode == 0, result.stderr


def _codex_path_block() -> str:
    text = INSTALLER.read_text(encoding="utf-8")
    match = re.search(r'^if \[\[ -n "\$CODEX_BIN_SETTING" \]\]; then\n.*?^fi\n',
                      text, re.DOTALL | re.MULTILINE)
    assert match, "codex PATH block missing from the installer"
    return match.group(0)


def _resolve(codex_bin: str, path_value: str = DEFAULT_PATH) -> str:
    script = "\n".join([
        "set -euo pipefail",
        f'CODEX_BIN_SETTING={codex_bin!r}',
        f'PATH_VALUE={path_value!r}',
        _codex_path_block(),
        'printf "%s" "$PATH_VALUE"',
    ])
    result = subprocess.run(["/bin/bash", "-c", script], text=True, capture_output=True, check=False)
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_a_codex_outside_the_service_path_brings_its_directory_along(tmp_path):
    codex = tmp_path / "nodebrew" / "bin" / "codex"
    codex.parent.mkdir(parents=True)
    codex.write_text("#!/bin/sh\n", encoding="utf-8")

    resolved = _resolve(str(codex))

    assert resolved.split(":")[0] == str(codex.parent)
    assert resolved.endswith(DEFAULT_PATH)


def test_a_codex_already_on_the_service_path_does_not_repeat_it(tmp_path):
    resolved = _resolve("/usr/local/bin/codex")

    assert resolved == DEFAULT_PATH


def test_no_codex_leaves_the_service_path_alone():
    assert _resolve("") == DEFAULT_PATH


def _installer_function(name):
    text=INSTALLER.read_text()
    start=text.index(name+'() {')
    following=re.search(r'^\w+\(\) \{',text[start+len(name)+5:],re.M)
    block=text[start:] if following is None else text[start:start+len(name)+5+following.start()]
    return block[:block.rindex('\n}')+2]


@pytest.mark.parametrize("user_manager,linger,ready", [
    (True, "yes", True), (True, "no", True), (True, "", True), (False, "yes", True),
    (True, "yes", False),
])
def test_wsl_dashboard_requires_a_lingering_manager_and_http_readiness(tmp_path, user_manager, linger, ready):
    script = "\n".join([
        "set -eu",
        "PREFLIGHT_OS=Linux DRY_RUN=false LABEL=example.dashboard HOME=" + shlex.quote(str(tmp_path)),
        f"systemctl() {{ echo \"$*\" >&2; [[ \"$2\" != show-environment ]] || return {0 if user_manager else 1}; }}",
        "dashboard_under_wsl() { return 0; }",
        f"loginctl() {{ printf '%s\\n' {shlex.quote(linger)}; }}",
        'warn() { echo "$*" >&2; }',
        'require_systemd_dashboard_slot() { echo "check unit slot"; }',
        'systemd_dashboard_probe() { return 0; }',
        'stop_supervised_background() { echo "stop prior background"; }',
        'start_supervised_background() { echo "start background"; ACTIVE_SERVICE_KIND=nohup; }',
        'render_systemd_unit() { echo "render unit"; }',
        'remove_systemd_dashboard() { echo "remove owned unit"; }',
        f'verify_dashboard_service() {{ echo "check HTTP"; return {0 if ready else 1}; }}',
        _installer_function("detect_service_kind"),
        _installer_function("start_service"),
        'start_service "$(detect_service_kind)"',
        'echo "$ACTIVE_SERVICE_KIND"',
    ])
    result = subprocess.run(["/bin/bash", "-c", script], env={"PATH": "/usr/bin:/bin"},
                            cwd=tmp_path, capture_output=True, text=True, check=True)
    if user_manager and linger == "yes" and ready:
        assert result.stdout.splitlines() == ["check unit slot", "stop prior background", "render unit",
                                              "check HTTP", "systemd-user"]
        assert result.stderr.splitlines() == [
            "--user daemon-reload", "--user enable -- example.dashboard.service",
            "--user restart -- example.dashboard.service", "--user is-active --quiet -- example.dashboard.service",
        ]
    elif not ready:
        assert result.stdout.splitlines() == ["check unit slot", "stop prior background", "render unit",
                                              "check HTTP", "remove owned unit", "start background", "nohup"]
        assert "falling back" in result.stderr
    else:
        assert result.stdout.splitlines() == ["start background", "nohup"]
        assert ("enable-linger" in result.stderr) is user_manager


def test_installer_refuses_a_foreign_label_before_stopping_or_rendering(tmp_path):
    script = "\n".join([
        "set -eu",
        "PREFLIGHT_OS=Linux DRY_RUN=false LABEL=example.dashboard",
        'die() { echo "$*" >&2; exit 1; }',
        'systemd_dashboard_probe() { return 2; }',
        'stop_supervised_background() { echo "stop prior background"; }',
        'render_systemd_unit() { echo "render unit"; }',
        _installer_function("require_systemd_dashboard_slot"),
        _installer_function("start_service"),
        'start_service systemd-user',
    ])
    result = subprocess.run(["/bin/bash", "-c", script], env={"PATH": "/usr/bin:/bin"},
                            cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 1
    assert "refusing to replace the unverified systemd dashboard" in result.stderr
    assert not result.stdout


def test_wsl_dashboard_unit_keeps_distro_and_anchor_setting(tmp_path):
    import sys

    windows_bin = tmp_path / "windows-bin"
    windows_bin.mkdir()
    terminal = windows_bin / "wt.exe"
    terminal.write_text("#!/bin/sh\n")
    terminal.chmod(0o755)
    python = tmp_path / "Python Tools" / "python3"
    python.parent.mkdir()
    python.symlink_to(sys.executable)
    dashboard = tmp_path / "Dashboard Files"
    _fresh_render(tmp_path, "render_systemd_unit",
                  commands="export WSL_DISTRO_NAME=ExampleDistro WSL_INTEROP=/run/WSL/123_interop\nrender_systemd_unit\n",
                  overrides={"AGENTSTACK_RUNTIME_MODE": "legacy", "WSL_ANCHOR_SETTING": "0",
                             "PYTHON_BIN": str(python), "DASHBOARD_DIR": str(dashboard),
                             "PATH": f"{windows_bin}:/usr/bin:/bin"})
    unit = (tmp_path / ".config/systemd/user/org.orrery.test.normal.dashboard.service").read_text()
    assert 'Environment="WSL_DISTRO_NAME=ExampleDistro"' in unit
    assert 'Environment="AGENTSTACK_WSL_ANCHOR=0"' in unit
    assert f'Environment="PATH=/usr/bin:/bin:{windows_bin}"' in unit
    assert "WSL_INTEROP" not in unit
    assert "WantedBy=default.target" in unit
    assert "KillMode=process" in unit
    assert f'ExecStart=":{python}" "{dashboard / "service_runner.py"}"' in unit


def _fresh_render(tmp_path,*functions,commands='',overrides=None):
    import json,os,sys
    body='\n'.join(_installer_function(name) for name in functions)
    target=tmp_path/'installed';target.mkdir(exist_ok=True)
    for rel in ('runtime','dashboard','bin','hooks','mail/renders/run','candidate/bin'):(target/rel).mkdir(parents=True,exist_ok=True)
    values={key:'' for key in re.findall(r'\$(?:\{)?([A-Z][A-Z_0-9]*)',body)}
    values.update(HOME=str(tmp_path),PATH=os.environ['PATH'],PYTHON_BIN=sys.executable,DRY_RUN='false',
        INSTALL_DIR=str(target),REPO_ROOT=str(ROOT),SCRIPT_DIR=str(ROOT/'scripts'),BIN_DIR=str(target/'bin'),
        HOOKS_DIR=str(target/'hooks'),DASHBOARD_DIR=str(target/'dashboard'),RUNTIME_DIR=str(target/'runtime'),
        ENV_FILE=str(target/'env.sh'),MANIFEST=str(target/'manifest.json'),TIER='tier0',
        LABEL_PREFIX='org.orrery.test.normal',LABEL='org.orrery.test.normal.dashboard',PORT='19877',
        AGENTSTACK_RUNTIME_MODE='legacy',NATIVE_MAIL_RUNNER=str(target/'mail/renders/run/run-agentstack-mail.sh'),
        NATIVE_MAIL_ENV=str(target/'mail/renders/run/service.env'),NATIVE_MAIL_DEPLOYMENT=str(target/'mail/renders/run/deployment.json'),
        NATIVE_MAIL_VENV=str(target/'candidate'),NATIVE_MAIL_STATE_ROOT=str(tmp_path/'root'),
        NATIVE_MAIL_SERVICE_ROOT=str(target/'mail'),NATIVE_MAIL_SOURCE_ID='fixture',MCP_URL='http://127.0.0.1:19876/mcp',
        PATH_VALUE='/usr/bin:/bin',AGENT_MAIL_NAME_CAPABILITY_JSON='{}',MAIL_ENV=str(target/'mail/renders/run/service.env'),
        MAIL_DIR=str(target/'mail'),SKILLS_DIR=str(target/'skills'),CONNECTIONS_DIR=str(target/'connections'),
        PERSISTENT_PROFILES_DIR=str(target/'profiles'),CLAUDE_JSON=str(tmp_path/'.claude.json'),
        CLAUDE_SKILLS_DIR=str(tmp_path/'.claude/skills'),CODEX_SKILLS_DIR=str(tmp_path/'.codex/skills'),
        GEMINI_SKILLS_DIR=str(tmp_path/'.gemini/config/skills'),
        SAFE_MERGE_RESULT_FILE=str(target/'runtime/settings-merge-result.json'),
        MCP_MERGE_RESULT_FILE=str(target/'runtime/claude-mcp-merge-result.json'),
        NATIVE_MAIL_DEPLOYMENT_IDENTIFIED='true',NATIVE_MAIL_ENROLL_AVAILABLE='false',
        NATIVE_MAIL_AUTOSTART_MANAGED_BY_INSTALL='false')
    values.update(overrides or {})
    script='set -eu\n'+'\n'.join(k+'='+shlex.quote(v) for k,v in values.items())+'\n'
    script+='plan() { :; }\n'+body+'\n'+commands
    done=subprocess.run(['/bin/bash','-c',script],cwd=tmp_path,env={'HOME':str(tmp_path),'PATH':os.environ['PATH'],
        'PYTHONPATH':os.environ.get('PYTHONPATH','')},capture_output=True,text=True,timeout=20)
    assert done.returncode==0,done.stderr
    return target,values


@pytest.mark.parametrize("writer", ["write_native_mail_env"])
@pytest.mark.parametrize("existing", [False, True])
def test_mail_render_directory_is_private_under_group_writable_umask(tmp_path, writer, existing):
    import os
    import sys

    from scripts.lib import scope_migrate_apply as cutover

    render = tmp_path.resolve() / "mail-service/renders/build-render"
    if existing:
        render.mkdir(parents=True)
        render.chmod(0o775)
    values = {
        "DRY_RUN": "false", "PYTHON_BIN": sys.executable,
        "NATIVE_MAIL_ENV": str(render / "service.env"),
        "NATIVE_MAIL_SERVICE_ROOT": str(render.parent.parent),
        "NATIVE_MAIL_STATE_ROOT": str(tmp_path / "mail-state"),
        "NATIVE_MAIL_MANAGEMENT_SOCKET": str(tmp_path / "mail.sock"),
        "NATIVE_MAIL_RUNNER": str(render / "run-agentstack-mail.sh"),
    }
    script = "\n".join([
        "set -eu", "umask 0002",
        *[key + "=" + shlex.quote(value) for key, value in values.items()],
        "plan() { :; }", "mcp_local_server_parts() { printf '127.0.0.1|19876|/mcp'; }",
        "render_native_mail_runner() { :; }",
        _installer_function("emit_native_mail_env"), _installer_function(writer), writer,
    ])
    done = subprocess.run(["/bin/bash", "-c", script], cwd=tmp_path,
                          env={"PATH": os.environ["PATH"]},
                          capture_output=True, text=True, timeout=10)
    assert done.returncode == 0, done.stderr
    assert render.stat().st_mode & 0o777 == 0o700
    assert (render / "service.env").stat().st_mode & 0o777 == 0o600
    cutover._directory(render, private=True)

