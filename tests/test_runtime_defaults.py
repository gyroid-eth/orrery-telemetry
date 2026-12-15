"""Regression coverage for install-root runtime defaults and launcher guards."""

from __future__ import annotations

import json
import importlib.util
import hashlib
import os
import re
import pathlib
import shlex
import signal
import socket
import subprocess
import sys

import pytest
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _fake_systemd import DASHBOARD_BUSCTL, DASHBOARD_UNIT_SHOW, stub_dashboard_readiness
from service_teardown import (  # noqa: E402
    TEST_LABEL_PREFIX,
    stop_dashboard,
    stop_recorded_supervisor,
)


ROOT = pathlib.Path(__file__).resolve().parent.parent
_instruction_spec = importlib.util.spec_from_file_location(
    "runtime_defaults_instruction_blocks", ROOT / "bin/lib/instruction_blocks.py"
)
_instruction_blocks = importlib.util.module_from_spec(_instruction_spec)
_instruction_spec.loader.exec_module(_instruction_blocks)
INSTALL_STATE_SAMPLE = ROOT / "scripts" / "install-state.sample.json"
# Keep this literal list narrow: all other tracked bin entries must be copied.
SOURCE_ONLY_ENTRIES = frozenset({
    "bin/agentstack-daemon",  # Operator checkout only, see docs/daemon-agents.md.
    # The isolated migration harness owns fixture writers. Installed cutovers
    # use scripts/lib/scope_migrate_apply.py and the data and signal helpers.
    "bin/lib/scope_migrate_runner.py",
    "bin/lib/scope_migrate_supervised.py",
})


def _fake_systemctl(*, start_dashboard: bool = True) -> str:
    """Represent the user manager, with a real dashboard for lifecycle tests."""
    script = "#!/bin/sh\n" + DASHBOARD_UNIT_SHOW
    if not start_dashboard:
        return script + "exit 0\n"
    return script + """
case "$2" in
  show-environment|daemon-reload)
    exit 0
    ;;
  restart)
    case "$*" in
      *agentdashboard*) ;;
      *) exit 0 ;;
    esac
    nohup "$AGENTSTACK_TEST_PYTHON" \
      "$AGENTSTACK_HOME/dashboard/service_runner.py" >/dev/null 2>&1 &
    echo $! > "$AGENTSTACK_TEST_SERVICE_PID"
    # Wait for the runner to record itself. Returning before that leaves a pid
    # with no state, which the cleanup cannot tell apart from an unrelated
    # process -- and the weak "does the command line mention this home"
    # workaround that gap invited was worse than the gap.
    i=0
    while [ "$i" -lt 100 ]; do
      [ -f "$AGENTSTACK_HOME/runtime/dashboard-service.json" ] && break
      i=$((i + 1))
      sleep 0.05
    done
    # A wait without a postcondition is a hope. Failing here surfaces the
    # runner that never recorded itself instead of leaving a live process
    # nothing can identify.
    if [ ! -f "$AGENTSTACK_HOME/runtime/dashboard-service.json" ]; then
      echo "fake systemctl: runner did not record its state" >&2
      exit 1
    fi
    ;;
  disable)
    # Deliberately nothing. This used to `kill` whatever pid the file named --
    # the same unverified kill that was removed from every Python path, still
    # here in generated shell because the audit only counted one language.
    # Stopping is the fixture's job, through the checked path.
    :
    ;;
esac
exit 0
"""


def _stop_fake_dashboard(env: dict[str, str]) -> None:
    """Stop the fake system manager's dashboard and wait for its port.

    The pid comes from a file, so it goes through the same provenance rule as
    every other recorded pid: the install's own state has to name it. Reading a
    number and signalling it was the older behaviour here, and it survived two
    rounds of removing exactly that from everywhere else.
    """
    pidfile = pathlib.Path(env["AGENTSTACK_TEST_SERVICE_PID"])
    home = pathlib.Path(env["AGENTSTACK_HOME"]).parent
    stop_recorded_supervisor(pidfile, home)

    deadline = time.monotonic() + 5
    port = int(env["AGENTSTACK_PORT"])
    while time.monotonic() < deadline:
        with socket.socket() as probe:
            probe.settimeout(0.1)
            if probe.connect_ex(("127.0.0.1", port)) != 0:
                pidfile.unlink(missing_ok=True)
                return
        time.sleep(0.05)
    raise AssertionError(f"fake dashboard did not release port {port}")


def _as_production_label(value):
    """Read a test-run manifest as if it had used the production label.

    The sample records what a real install writes, so it names
    ``org.agentstack.agentdashboard``. Test installs must not use that label —
    launchd labels ignore ``HOME``, so a teardown would boot out a dashboard
    this machine actually depends on. Rename once here rather than at each
    comparison, so a new assertion cannot forget.
    """
    if isinstance(value, str):
        return value.replace(TEST_LABEL_PREFIX, "org.agentstack")
    if isinstance(value, list):
        return [_as_production_label(item) for item in value]
    if isinstance(value, dict):
        return {key: _as_production_label(item) for key, item in value.items()}
    return value


def _normalize_sample_paths(value, manifest):
    """Map an isolated manifest's dynamic roots to the sample's Alice paths."""
    install_dir = pathlib.Path(manifest["install_dir"])
    replacements = (
        (manifest["repo_root"], "/home/alice/src/claude-agent-stack"),
        (manifest["env"]["AGENTSTACK_PROJECT_KEY"], "/home/alice/project"),
        (str(install_dir.parent), "/home/alice"),
    )
    if isinstance(value, dict):
        return {
            key: _normalize_sample_paths(item, manifest)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_normalize_sample_paths(item, manifest) for item in value]
    if isinstance(value, str):
        # A fixture HOME can sit inside the repository when TMPDIR is local.
        for source, target in sorted(replacements, key=lambda pair: len(pair[0]), reverse=True):
            value = value.replace(source, target)
        marker = "/mail-service/renders/"
        if marker in value:
            prefix, rendered = value.split(marker, 1)
            if "/" in rendered:
                _render_id, suffix = rendered.split("/", 1)
                value = f"{prefix}{marker}<render>/{suffix}"
    return value


def _tracked_core_payload_files() -> list[str]:
    """Return only files the core installer copies, never ignored artifacts."""
    tracked = subprocess.run(
        [
            "git", "-C", str(ROOT), "ls-files", "-z",
            "VERSION", "hooks", "skills", "dashboard", "bin", "codex", "claude",
            "integrations/codex_app/plugin", "integrations/codex_app/src",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split("\0")
    return [path for path in tracked if path and path not in SOURCE_ONLY_ENTRIES]


def test_source_only_payload_exception_does_not_hide_unlisted_bin(monkeypatch):
    # An additional, unlisted command must still fail the installed-manifest
    # comparison if the installer does not copy it.
    paths = ["bin/agentstack-daemon", "bin/agentstack-unlisted", "bin/agentstack-enroll"]
    monkeypatch.setattr(
        subprocess, "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args[0], 0, stdout="\0".join(paths) + "\0"
        ),
    )
    expected = {f"/installed/{path}" for path in _tracked_core_payload_files()}
    actual = {"/installed/bin/agentstack-enroll"}
    assert expected - actual == {"/installed/bin/agentstack-unlisted"}


def test_scope_migration_payload_matches_installer():
    # The full manifest rehearsal needs a live dashboard and skips hosted CI.
    from _installed_client_payload import client_library_sources

    expected = {p for p in _tracked_core_payload_files() if p.startswith("bin/lib/scope_migrate")}
    copied = {p for p in client_library_sources() if p.startswith("bin/lib/scope_migrate")}
    assert expected == copied


def _expected_owned_dirs(install_dir: pathlib.Path) -> list[str]:
    directories = {
        install_dir,
        *(install_dir / rel for rel in (
            "hooks", "skills", "dashboard", "bin", "runtime", "backups"
        )),
    }
    for relative in _tracked_core_payload_files():
        parent = (install_dir / relative).parent
        while True:
            directories.add(parent)
            if parent == install_dir:
                break
            parent = parent.parent
    return sorted(str(path) for path in directories)


def _clean_env(home: pathlib.Path) -> dict[str, str]:
    env = os.environ.copy()
    env["HOME"] = str(home)
    env["CODEX_HOME"] = str(home / ".codex")
    env.pop("AGENTSTACK_RUNTIME_DIR", None)
    env.pop("AGENTSTACK_MANAGED_AGENTS_FILE", None)
    env.pop("AGENTSTACK_MAIL_ENV", None)
    env.pop("AGENTSTACK_SIGNALS_DIR", None)
    env.pop("AGENTSTACK_MAIL_PROVIDER", None)
    # The identity of whoever runs the suite is not part of the fixture. The
    # session-index writer reads the caller's identity to decide whether a
    # registration is the caller's own, so an ambient AGENT_NAME from the
    # developer's shell silently turns these payloads into somebody else's
    # registration and the writer correctly declines to record them.
    for ambient in (
        "AGENT_NAME",
        "AGENTSTACK_REGISTERING_AGENT",
        "AGENTSTACK_REGISTERING_SOURCE",
        "AGENTSTACK_SESSION_ID",
        "TMUX",
        "TMUX_PANE",
    ):
        env.pop(ambient, None)
    return env


def test_runtime_fallbacks_live_under_install_root(tmp_path):
    env = _clean_env(tmp_path)
    register = ROOT / "bin" / "lib" / "agentstack-register.sh"
    result = subprocess.run(
        ["bash", "-c", f'source "{register}"; ags_registration_runtime_dir'],
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    assert result.stdout.strip() == str(tmp_path / ".agentstack" / "runtime")

    result = subprocess.run(
        [
            "python3",
            "-c",
            "from dashboard.server import ANNOT_PATH; print(ANNOT_PATH)",
        ],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    assert result.stdout.strip() == str(
        tmp_path / ".agentstack" / "runtime" / "annotations.json"
    )

    result = subprocess.run(
        [
            "python3",
            "-c",
            "from dashboard.server import RUNTIME_DIR; print(RUNTIME_DIR)",
        ],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    assert result.stdout.strip() == str(tmp_path / ".agentstack" / "runtime")


def test_session_index_writer_uses_install_root_runtime(tmp_path):
    env = _clean_env(tmp_path)
    payload = {
        "session_id": "session-1",
        "tool_response": {"id": 42, "name": "WiseFaraday"},
    }
    subprocess.run(
        ["python3", str(ROOT / "hooks" / "record-session-index.py")],
        env=env,
        input=json.dumps(payload),
        text=True,
        check=True,
    )
    record = tmp_path / ".agentstack" / "runtime" / "session_index" / "42.json"
    assert json.loads(record.read_text(encoding="utf-8"))["agent_name"] == "WiseFaraday"
    assert not (tmp_path / ".claude" / "runtime").exists()


def test_runtime_code_has_no_legacy_claude_fallback():
    roots = ("hooks", "bin", "scripts", "dashboard", "integrations", "claude", "codex")
    offenders = []
    # Only tracked files: dashboard/logs/*.log and other gitignored runtime
    # output live under these roots once the dashboard has run, and they
    # legitimately contain historical paths.
    tracked = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "-z", ".env.example", *roots],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split("\0")
    paths = [ROOT / rel for rel in tracked if rel]
    for path in paths:
        if path == ROOT / "bin/lib/instruction_templates.json":
            # Historical bytes establish provenance. Instance templates ship
            # as current instructions, so check their contents as well.
            catalog = json.loads(path.read_text(encoding="utf-8"))
            assert isinstance(catalog, list) and catalog
            for item in catalog:
                assert item["provider"] in {"claude", "codex"}
                if "base_template_id" in item:
                    assert set(item) == {"provider", "template_id", "renderer_id",
                                         "base_template_id", "instance_template_id", "coordination"}
                    assert item["renderer_id"] == "literal-v3"
                    project, instance = _instruction_blocks._archived_coordination_templates(catalog, item)
                    assert project["template_id"] == item["template_id"]
                    assert instance["template_id"] == item["instance_template_id"]
                    continue
                base_fields = {"provider", "template_id", "renderer_id", "template"}
                assert isinstance(item["template"], str)
                assert hashlib.sha256(item["template"].encode()).hexdigest() == item["template_id"]
                if "scope_mode" in item:
                    assert set(item) == base_fields | {"scope_mode"}
                    assert item["scope_mode"] == "instance"
                    assert item["renderer_id"] == "literal-v2"
                    assert "project_key" not in item["template"]
                    assert "__AGENTSTACK_PROJECT_KEY__" not in item["template"]
                    if ".claude/runtime" in item["template"] or ".claude/managed_agents.txt" in item["template"]:
                        offenders.append(str(path.relative_to(ROOT)))
                else:
                    assert set(item) == base_fields
                    assert item["renderer_id"] in {"legacy-sed-v1", "literal-v2", "literal-v3"}
            continue
        if path.is_file() and path.suffix not in {".png", ".pyc"}:
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            if ".claude/runtime" in text or ".claude/managed_agents.txt" in text:
                offenders.append(str(path.relative_to(ROOT)))
    assert offenders == []


def test_user_facing_runtime_defaults_target_orrery_mail():
    expected = "http://127.0.0.1:18765/mcp"
    defaults = {
        "bin/agent-start": 'AGENTSTACK_MCP_URL:-http://127.0.0.1:18765/mcp',
        "bin/agentstack-codex-bootstrap": (
            'AGENTSTACK_MCP_URL:-http://127.0.0.1:18765/mcp'
        ),
        "bin/agentstack-await-reply": f'DEFAULT_URL = "{expected}"',
        "integrations/codex_app/env.sh.sample": (
            f'export AGENTSTACK_MCP_URL="{expected}"'
        ),
    }
    for relative, marker in defaults.items():
        text = (ROOT / relative).read_text(encoding="utf-8")
        assert marker in text, relative


def test_existing_tmux_launch_paths_export_claudecode_guard():
    for relative in ("bin/agent-start", "bin/agent-start-codex"):
        text = (ROOT / relative).read_text(encoding="utf-8")
        branch = text[text.index('if [[ -n "${TMUX:-}" ]]'):]
        branch = branch[:branch.index("\nfi\n")]
        assert "export CLAUDECODE=1" in branch, relative


def test_tcc_guard_accepts_documented_colon_separated_paths(tmp_path):
    env = _clean_env(tmp_path)
    protected = tmp_path / "Folder With Spaces"
    env["AGENTSTACK_TCC_DIRS"] = f"{tmp_path / 'Desktop'}:{protected}"
    register = ROOT / "bin" / "lib" / "agentstack-register.sh"
    result = subprocess.run(
        [
            "bash",
            "-c",
            f'source "{register}"; ags_tcc_dir_is_protected "$1"',
            "tcc-test",
            str(protected / "project"),
        ],
        env=env,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr


def test_tcc_guard_keeps_legacy_whitespace_list_compatibility(tmp_path):
    env = _clean_env(tmp_path)
    protected = tmp_path / "Documents"
    env["AGENTSTACK_TCC_DIRS"] = f"{tmp_path / 'Desktop'} {protected}"
    register = ROOT / "bin" / "lib" / "agentstack-register.sh"
    result = subprocess.run(
        [
            "bash",
            "-c",
            f'source "{register}"; ags_tcc_dir_is_protected "$1"',
            "tcc-test",
            str(protected / "project"),
        ],
        env=env,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr


def test_install_tier_options_are_mutually_exclusive(tmp_path):
    env = _clean_env(tmp_path)
    installer = ROOT / "scripts" / "install.sh"
    for args in (
        ["--dashboard-only", "--scoped"],
        ["--scoped", "--dashboard-only"],
    ):
        result = subprocess.run(
            ["bash", str(installer), *args, "--dry-run"],
            cwd=ROOT,
            env=env,
            text=True,
            capture_output=True,
        )
        assert result.returncode == 2
        assert "mutually exclusive" in result.stderr
        assert not (tmp_path / ".agentstack").exists()


def test_install_help_keeps_assume_yes_inside_approval_boundary():
    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "install.sh"), "--help"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
    )

    assert "-y, --assume-yes" in result.stdout
    assert "is not --force" in result.stdout
    assert "agent or automation must not add it" in result.stdout
    assert "AGENTSTACK_ASSUME_YES=1" in result.stdout


def test_noninteractive_assume_yes_is_explicit_audited_approval(tmp_path):
    home = tmp_path / "home"
    env = _clean_env(home)
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    for name, body in {
        "systemctl": _fake_systemctl(start_dashboard=False),
        "busctl": DASHBOARD_BUSCTL,
        "tmux": "#!/bin/sh\nexit 0\n",
        "uname": "#!/bin/sh\necho Linux\n",
        "uv": "#!/bin/sh\nexit 0\n",
    }.items():
        command = fake_bin / name
        command.write_text(body, encoding="utf-8")
        command.chmod(0o755)

    install_dir = home / ".agentstack"
    project = tmp_path / "project"
    project.mkdir()
    mail_dir = install_dir / "mail"
    settings = home / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    original_settings = '{"permissions":{"allow":["User(existing)"]}}\n'
    settings.write_text(original_settings, encoding="utf-8")
    claude_json = home / ".claude.json"
    original_claude_json = {
        "mcpServers": {"user-owned": {"command": "user-command"}},
        "projects": {str(project): {"trusted": True}},
    }
    claude_json.write_text(json.dumps(original_claude_json), encoding="utf-8")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        mail_port = probe.getsockname()[1]
    env.update({
        "PATH": f"{fake_bin}:{env['PATH']}",
        "AGENTSTACK_PYTHON": stub_dashboard_readiness(fake_bin),
        "AGENTSTACK_HOME": str(install_dir),
        "AGENTSTACK_LABEL_PREFIX": TEST_LABEL_PREFIX,
        "AGENTSTACK_MAIL_STATE_ROOT": str(mail_dir),
        "AGENTSTACK_MAIL_SERVICE_VENV": str(pathlib.Path(sys.executable).parent.parent),
        "AGENTSTACK_MCP_URL": f"http://127.0.0.1:{mail_port}/mcp",
        "AGENTSTACK_PORT": str(port),
        "AGENTSTACK_PROJECT_KEY": str(project),
        "AGENTSTACK_CLAUDE_JSON": str(claude_json),
        "AGENTSTACK_TERMINAL": "none",
        "AGENTSTACK_TEST_PYTHON": sys.executable,
        "AGENTSTACK_TEST_SERVICE_PID": str(tmp_path / "dashboard-service.pid"),
    })
    command = ["bash", str(ROOT / "scripts" / "install.sh")]

    without_approval = subprocess.run(
        command,
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    try:
        assert "non-interactive shell; skipping Tier1 user-settings merge" in (
            without_approval.stderr
        )
        assert "non-interactive shell; skipping Claude and Gemini MCP user-config merge" in (
            without_approval.stderr
        )
        assert "agentstack-merge-claude-mcp" in without_approval.stderr
        assert "non-interactive shell; skipping Codex AGENTS.md managed setup" in (
            without_approval.stderr
        )
        assert "non-interactive shell; skipping Claude CLAUDE.md managed setup" in (
            without_approval.stderr
        )
        assert settings.read_text(encoding="utf-8") == original_settings
        assert json.loads(claude_json.read_text()) == original_claude_json
        assert not (home / ".codex" / "AGENTS.md").exists()
        claude_target = _instruction_blocks.Engine("claude", env=env).target
        assert not claude_target.exists()
        assert not (project / "CLAUDE.md").exists()
    finally:
        _stop_fake_dashboard(env)

    env["AGENTSTACK_ASSUME_YES"] = "1"
    from_environment = subprocess.run(
        command,
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    try:
        assert f"assume-yes: applied Tier1 settings merge to {settings}" in (
            from_environment.stdout
        )
        assert f"assume-yes: registered orrery-mail in {claude_json}" in (
            from_environment.stdout
        )
        assert "installer-test-bearer" not in (
            from_environment.stdout + from_environment.stderr
        )
        assert "assume-yes: applied Codex AGENTS.md managed setup" in (
            from_environment.stdout
        )
        assert "assume-yes: applied Claude CLAUDE.md managed setup" in (
            from_environment.stdout
        )
        assert settings.read_text(encoding="utf-8") != original_settings
        claude_servers = json.loads(claude_json.read_text())["mcpServers"]
        assert claude_servers["user-owned"] == {"command": "user-command"}
        assert claude_servers["orrery-mail"] == {
            "type": "http",
            "url": f"http://127.0.0.1:{mail_port}/mcp",
        }
        assert "<!-- >>> claude-agent-stack" in (
            home / ".codex" / "AGENTS.md"
        ).read_text(encoding="utf-8")
        assert "<!-- >>> claude-agent-stack" in claude_target.read_text(encoding="utf-8")
        assert not (project / "CLAUDE.md").exists()
        assert any((install_dir / "backups").iterdir())
    finally:
        _stop_fake_dashboard(env)

    # The explicit flag wins over even a malformed environment value.
    settings.write_text(original_settings, encoding="utf-8")
    claude_json.write_text(json.dumps(original_claude_json), encoding="utf-8")
    (home / ".codex" / "AGENTS.md").unlink()
    claude_target.unlink()
    env["AGENTSTACK_ASSUME_YES"] = "not-a-boolean"
    from_flag = subprocess.run(
        [*command, "--assume-yes"],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    try:
        assert f"assume-yes: applied Tier1 settings merge to {settings}" in (
            from_flag.stdout
        )
        assert f"assume-yes: registered orrery-mail in {claude_json}" in (
            from_flag.stdout
        )
        assert "<!-- >>> claude-agent-stack" in (
            home / ".codex" / "AGENTS.md"
        ).read_text(encoding="utf-8")
        assert "<!-- >>> claude-agent-stack" in claude_target.read_text(encoding="utf-8")
        assert not (project / "CLAUDE.md").exists()
    finally:
        _stop_fake_dashboard(env)

    uninstalled = subprocess.run(
        [
            "bash",
            str(install_dir / "bin" / "agentstack-uninstall"),
            "--install-dir",
            str(install_dir),
        ],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    assert "orrery-mail" in uninstalled.stdout
    assert json.loads(claude_json.read_text()) == original_claude_json


@pytest.mark.parametrize("preexisting", [False, True])
def test_uninstall_recovers_settings_after_reinstall(tmp_path, preexisting):
    home = tmp_path / "home"
    install_dir = home / ".agentstack"
    project = tmp_path / "project"
    project.mkdir()
    settings = home / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    original = {}
    if preexisting:
        template = json.loads(
            (ROOT / "hooks" / "settings.template.json").read_text(encoding="utf-8")
            .replace("__AGENTSTACK_HOOKS_DIR__", str(install_dir / "hooks"))
        )
        original = {
            "hooks": {"SessionStart": [template["hooks"]["SessionStart"][0]]},
            "permissions": {
                "allow": ["mcp__orrery-mail__register_agent", "Bash(git status:*)"],
                "deny": ["mcp__orrery-mail__hard_delete_agent", "Bash(rm:*)"],
                "additionalDirectories": [str(install_dir / "skills"), str(project)],
            },
        }
    settings.write_text(json.dumps(original), encoding="utf-8")

    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    for name, body in {
        "systemctl": _fake_systemctl(start_dashboard=False),
        "busctl": DASHBOARD_BUSCTL,
        "tmux": "#!/bin/sh\nexit 0\n",
        "uname": "#!/bin/sh\necho Linux\n",
        "uv": "#!/bin/sh\nexit 1\n",
    }.items():
        command = fake_bin / name
        command.write_text(body, encoding="utf-8")
        command.chmod(0o755)
    with socket.socket() as dashboard, socket.socket() as mail:
        dashboard.bind(("127.0.0.1", 0))
        mail.bind(("127.0.0.1", 0))
        port = dashboard.getsockname()[1]
        mail_port = mail.getsockname()[1]
    env = {
        "HOME": str(home),
        "CODEX_HOME": str(home / ".codex"),
        "PATH": os.pathsep.join((str(fake_bin), str(pathlib.Path(sys.executable).parent), os.defpath)),
        "PYTHONDONTWRITEBYTECODE": "1",
        "AGENTSTACK_HOME": str(install_dir),
        "AGENTSTACK_LABEL_PREFIX": TEST_LABEL_PREFIX,
        "AGENTSTACK_MAIL_STATE_ROOT": str(install_dir / "mail"),
        "AGENTSTACK_MAIL_SERVICE_VENV": str(pathlib.Path(sys.executable).parent.parent),
        "AGENTSTACK_MCP_URL": f"http://127.0.0.1:{mail_port}/mcp",
        "AGENTSTACK_PORT": str(port),
        "AGENTSTACK_PROJECT_KEY": str(project),
        "AGENTSTACK_PYTHON": stub_dashboard_readiness(fake_bin),
        "AGENTSTACK_TERMINAL": "none",
    }

    def run(*command):
        done = subprocess.run(
            ["bash", *map(str, command)], cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
            text=True, capture_output=True, timeout=120, umask=0o077,
        )
        assert done.returncode == 0, done.stdout + done.stderr
        return done.stdout

    manifest = install_dir / "install-state.json"
    install = (ROOT / "scripts" / "install.sh", "--assume-yes")
    run(*install)
    first = json.loads(manifest.read_text())["settings_merge"]
    assert first["changed"] and first["added_entries"]
    assert all(first["permissions"]["added"].values())
    installed = settings.read_bytes()

    run(*install)
    second = json.loads(manifest.read_text())["settings_merge"]
    assert not second["changed"]
    assert not second["added_entries"]
    assert not any(second["permissions"]["added"].values())
    assert settings.read_bytes() == installed

    if preexisting:
        alternate = settings.with_name("other-settings.json")
        alternate_original = {"theme": "dark"}
        alternate.write_text(json.dumps(alternate_original), encoding="utf-8")
        env["AGENTSTACK_CLAUDE_SETTINGS"] = str(alternate)
        run(*install)
        alternate_installed = json.loads(alternate.read_text())
        assert alternate_installed["hooks"] == json.loads(installed)["hooks"]
        assert settings.read_bytes() == installed

    uninstall = (install_dir / "bin" / "agentstack-uninstall", "--install-dir", install_dir)
    preview = run(*uninstall, "--dry-run")
    assert f"{settings.resolve()} (proposed)" in preview
    assert settings.read_bytes() == installed
    assert not (install_dir / "runtime" / "settings-remove-result.json").exists()
    if preexisting:
        assert f"{alternate.resolve()} (proposed)" in preview
        assert json.loads(alternate.read_text()) == alternate_installed

    # The manifest must carry the ownership even without the runtime result.
    (install_dir / "runtime" / "settings-merge-result.json").unlink()
    run(*uninstall)
    assert json.loads(settings.read_text()) == original

    if preexisting:
        assert json.loads(alternate.read_text()) == alternate_original
        run(*install)
        assert json.loads(alternate.read_text()) == alternate_installed
        run(*uninstall)
        assert json.loads(alternate.read_text()) == alternate_original


@pytest.fixture(autouse=True)
def _stop_any_dashboard_this_module_started(tmp_path):
    """Every install in this module leaves a supervised dashboard running.

    One test had no teardown at all, and four of its dashboards were still
    serving on this machine days later. Per-test cleanup is the kind of thing
    a new test forgets, so it belongs to the module.

    It acts only on evidence that a process exists right now. `install-state.json`
    is not that: it says an install happened, and survives the process it
    describes. Asking for a process inventory on that basis errored in a
    sandbox where listing processes is unavailable, for tests that had nothing
    to clean up.
    """
    yield
    failures = []

    # Native-only installs also leave an ORRERY Mail supervisor. The product
    # controller understands its two-line identity marker and refuses to act
    # unless it matches this test installation's rendered runner.
    for home in (tmp_path / "home", tmp_path):
        mailctl = home / ".agentstack" / "bin" / "agentstack-mailctl"
        if not mailctl.is_file():
            continue
        stopped = subprocess.run(
            [str(mailctl), "stop"],
            env={**os.environ, "HOME": str(home)},
            text=True,
            capture_output=True,
            check=False,
        )
        if stopped.returncode not in (0, 3):
            failures.append(
                f"{mailctl}: {stopped.stdout.strip()} {stopped.stderr.strip()}"
            )

    # After an uninstall there is no controller left to ask, but the runner it
    # started can still be alive: its pidfile survives under mail-service/runtime.
    # Ten of these were found running on one machine after a single full run.
    # Stop it with the controller's provenance rule (the pid must still be the
    # recorded runner) and report it, because a runner alive here means the
    # uninstaller did not stop it, which is a product defect, not test dirt.
    for home in (tmp_path / "home", tmp_path):
        pidfile = home / ".agentstack" / "mail-service" / "runtime" / "agentstack-mail.pid"
        if not pidfile.is_file():
            continue
        lines = pidfile.read_text(encoding="utf-8").splitlines()
        try:
            pid = int(lines[0].split()[0])
        except (IndexError, ValueError):
            continue
        runner = lines[1].strip() if len(lines) > 1 else ""
        if not runner:
            continue
        deadline = time.monotonic() + 5.0
        while True:
            # A controller may return before its runner exits. Positive PID
            # absence needs no process inventory, which a sandbox can forbid.
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            except PermissionError:
                failures.append(f"cannot establish ownership of Mail runner pid {pid}")
                break
            if time.monotonic() < deadline:
                time.sleep(0.2)
                continue
            try:
                inspected = subprocess.run(
                    ["ps", "-ww", "-o", "command=", "-p", str(pid)],
                    capture_output=True, text=True, check=False,
                )
            except OSError as exc:
                failures.append(f"cannot inspect recorded Mail runner pid {pid}: {exc}")
                break
            if inspected.returncode or inspected.stderr.strip():
                failures.append(f"cannot inspect recorded Mail runner pid {pid}")
                break
            if not inspected.stdout.strip():
                # An empty inventory is not proof that a formerly live PID
                # exited. Confirm absence with the kernel before accepting it.
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    break
                except PermissionError:
                    pass
                failures.append(f"cannot inspect recorded Mail runner pid {pid}")
                break
            if runner in inspected.stdout:
                os.kill(pid, signal.SIGTERM)
                failures.append(
                    f"ORRERY Mail runner pid {pid} was still running after the test "
                    f"(recorded in {pidfile}); the uninstall or teardown left it behind"
                )
            break

    # The fake system manager used by this module records its pid here rather
    # than in the install's runtime directory.
    harness_pidfile = tmp_path / "dashboard-service.pid"
    home_with_install = tmp_path / "home"
    if harness_pidfile.is_file():
        try:
            _stop_pid_recorded_by_the_harness(harness_pidfile, home_with_install)
        except Exception as exc:  # noqa: BLE001 - reported below, not hidden
            failures.append(f"{harness_pidfile}: {exc}")

    for home in (tmp_path / "home", tmp_path):
        if not (home / ".agentstack" / "runtime" / "dashboard.pid").is_file():
            continue
        try:
            # Every installer rehearsal in this module uses a Linux uname
            # stub and a fake system manager; it cannot create launchd jobs.
            stop_dashboard(home, appear_timeout=0.1, launchd=False)
        except Exception as exc:  # noqa: BLE001 - reported below, not hidden
            failures.append(f"{home}: {exc}")

    # Swallowing this made a failed cleanup indistinguishable from a clean one,
    # which is the state that let leaks accumulate unnoticed. pytest reports a
    # teardown error separately, so the test's own verdict still stands.
    assert not failures, "dashboard teardown failed: " + "; ".join(failures)


def _stop_pid_recorded_by_the_harness(pidfile: pathlib.Path, home: pathlib.Path) -> None:
    """Stop the fake system manager's service, with the same provenance rule.

    This helper started life as a plain "kill whatever pid is in the file",
    which is the behaviour that had just been removed from the shared teardown
    -- the unsafe kill had moved rather than gone. The fake systemd starts the
    real service_runner.py, so the install's own state names it, and the same
    check applies.
    """
    stop_recorded_supervisor(pidfile, home)


@pytest.mark.skipif(
    os.environ.get("GITHUB_ACTIONS") == "true",
    reason="starts a real dashboard/service process; fails only on GitHub-hosted runners (no interactive user session), cause not isolated yet — run 33846626836",
)
def test_isolated_installer_migrates_annotations_and_matches_manifest_sample(tmp_path):
    env = _clean_env(tmp_path / "home")
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    for name, body in {
        "systemctl": _fake_systemctl(),
        "busctl": DASHBOARD_BUSCTL,
        "tmux": "#!/bin/sh\nexit 0\n",
        "uname": "#!/bin/sh\necho Linux\n",
        "uv": "#!/bin/sh\nexit 0\n",
    }.items():
        command = fake_bin / name
        command.write_text(body, encoding="utf-8")
        command.chmod(0o755)

    home = pathlib.Path(env["HOME"])
    install_dir = home / ".agentstack"
    # Pin the codex the installer records. Left to PATH it resolves whatever
    # this machine has, and the manifest then differs per developer.
    codex_bin = home / ".local" / "bin" / "codex"
    codex_bin.parent.mkdir(parents=True)
    codex_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    codex_bin.chmod(0o755)
    user_skill = home / ".claude" / "skills" / "user-owned" / "SKILL.md"
    user_skill.parent.mkdir(parents=True)
    user_skill.write_text("---\nname: user-owned\n---\n", encoding="utf-8")
    legacy_path = install_dir / "dashboard" / "annotations.json"
    legacy_path.parent.mkdir(parents=True)
    legacy_log = install_dir / "dashboard" / "dashboard.log"
    legacy_log.write_text("legacy dashboard crash\n", encoding="utf-8")
    legacy_data = {
        "WiseFaraday": {"role": "legacy", "group": "runtime"}
    }
    legacy_path.write_text(json.dumps(legacy_data), encoding="utf-8")
    mail_dir = install_dir / "mail"
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        mail_port = probe.getsockname()[1]
    project_dir = home / "project"
    project_dir.mkdir(parents=True)
    worktree_root = home / "durable-worktrees"
    codex_child_overlay = home / "codex-child-overlay.toml"
    codex_child_overlay.write_text(
        '[mcp_servers.browser]\ndefault_tools_approval_mode = "approve"\n',
        encoding="utf-8",
    )
    env.update({
        "PATH": f"{fake_bin}:{env['PATH']}",
        "AGENTSTACK_HOME": str(install_dir),
        "AGENTSTACK_MAIL_STATE_ROOT": str(mail_dir),
        "AGENTSTACK_MAIL_SERVICE_VENV": str(pathlib.Path(sys.executable).parent.parent),
        "AGENTSTACK_PORT": str(port),
        "AGENTSTACK_LABEL_PREFIX": TEST_LABEL_PREFIX,
        "AGENTSTACK_PROJECT_KEY": str(project_dir),
        "AGENTSTACK_PROTECTED_ROOTS": str(project_dir),
        "AGENTSTACK_DELIVERABLE_ROOTS": "",
        "AGENTSTACK_LANG": "ja",
        "AGENTSTACK_MURMUR": "off",
        "AGENTSTACK_SPAWN_DIRS": f"~/code:{project_dir}",
        "AGENTSTACK_SPAWN_ROOTS": str(project_dir),
        "AGENTSTACK_WORKTREE_ROOT": str(worktree_root),
        "AGENTSTACK_PORTRAITS_DIR": "~/faces",
        "AGENTSTACK_CUSTOM_PORTRAITS": f"{project_dir}/faces.json",
        "AGENTSTACK_CLAUDE_MODELS": "claude-sonnet-5,claude-opus-5-5",
        "AGENTSTACK_CODEX_MODELS": "gpt-5.6-sol,gpt-5.6-luna",
        "AGENTSTACK_CODEX_DEFAULT_MODEL": "gpt-5.6-sol",
        "AGENTSTACK_CODEX_DEFAULT_EFFORT": "high",
        "AGENTSTACK_CODEX_BIN": str(codex_bin),
        "AGENTSTACK_CODEX_CHILD_CONFIG_OVERLAY": str(codex_child_overlay),
        "AGENTSTACK_CHILD_RESUME_RETENTION_DAYS": "45",
        "AGENTSTACK_AUTO_OPEN_CHILD": "1",
        "AGENTSTACK_MCP_URL": f"http://127.0.0.1:{mail_port}/mcp",
        "AGENTSTACK_TERMINAL": "auto",
        "AGENTSTACK_TEST_PYTHON": sys.executable,
        "AGENTSTACK_TEST_SERVICE_PID": str(tmp_path / "dashboard-service.pid"),
    })

    install_command = ["bash", str(ROOT / "scripts" / "install.sh")]
    install_result = subprocess.run(
        install_command,
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    assert "dashboard healthy:" in install_result.stdout
    assert f"Verify operation: {install_dir}/bin/agentstack-selftest" in (
        install_result.stdout
    )
    installed_selftest = install_dir / "bin" / "agentstack-selftest"
    assert installed_selftest.read_bytes() == (
        ROOT / "scripts" / "selftest.py"
    ).read_bytes()
    assert os.access(installed_selftest, os.X_OK)

    runtime_path = install_dir / "runtime" / "annotations.json"
    runtime_log = install_dir / "runtime" / "dashboard.log"
    assert json.loads(runtime_path.read_text(encoding="utf-8")) == legacy_data
    assert runtime_log.read_text(encoding="utf-8").startswith(
        "legacy dashboard crash\n"
    )
    assert not legacy_path.exists()
    assert not legacy_log.exists()

    # Reinstall must keep every old operational log out of the payload tree,
    # even when the canonical and first legacy migration targets already exist.
    _stop_fake_dashboard(env)
    legacy_log.write_text("second legacy dashboard crash\n", encoding="utf-8")
    # Reinstall with no new value must preserve the model setting.
    env.pop("AGENTSTACK_CLAUDE_MODELS")
    subprocess.run(
        install_command,
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    runtime_legacy_log = install_dir / "runtime" / "dashboard.legacy.log"
    assert runtime_legacy_log.read_text(encoding="utf-8").startswith(
        "second legacy dashboard crash\n"
    )
    assert not legacy_log.exists()

    _stop_fake_dashboard(env)
    legacy_log.write_text("third legacy dashboard crash\n", encoding="utf-8")
    subprocess.run(
        install_command,
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    runtime_legacy_log_1 = install_dir / "runtime" / "dashboard.legacy.1.log"
    assert runtime_legacy_log_1.read_text(encoding="utf-8").startswith(
        "third legacy dashboard crash\n"
    )
    assert not legacy_log.exists()

    manifest = _as_production_label(
        json.loads((install_dir / "install-state.json").read_text(encoding="utf-8"))
    )
    assert str(install_dir / "runtime") in manifest["retained_paths"]
    assert str(install_dir / "runtime") in manifest["purge_paths"]
    assert str(install_dir / "profiles") in manifest["retained_paths"]
    assert str(install_dir / "profiles") in manifest["purge_paths"]
    assert str(install_dir / "connections") in manifest["retained_paths"]
    assert str(install_dir / "connections") in manifest["purge_paths"]
    assert str(legacy_path) not in manifest["owned_files"]
    expected_payload_files = {
        str(install_dir / relative)
        for relative in _tracked_core_payload_files()
    }
    assert expected_payload_files <= set(manifest["owned_files"])
    for relative in SOURCE_ONLY_ENTRIES:
        assert not (install_dir / relative).exists()
        assert str(install_dir / relative) not in manifest["owned_files"]
    assert str(install_dir / "VERSION") in manifest["owned_files"]
    assert str(installed_selftest) in manifest["owned_files"]
    assert str(
        install_dir / "integrations/codex_app/plugin/scripts/run-mcp.sh"
    ) in manifest["owned_files"]
    assert str(
        install_dir / "integrations/codex_app/src/agentstack_codex_app/mcp_server.py"
    ) in manifest["owned_files"]
    expected_skill_links = []
    bundled_skills = sorted(path.parent.name for path in (ROOT / "skills").glob("*/SKILL.md"))
    for prefix in (".claude/skills", ".codex/skills"):
        for name in bundled_skills:
            link = home / prefix / name
            parent, info = link.parent.stat(), link.lstat()
            expected_skill_links.append({
                "path": str(link), "target": str(install_dir / "skills" / name),
                "parent_id": [parent.st_dev, parent.st_ino],
                "link_id": [info.st_dev, info.st_ino, info.st_ctime_ns],
            })
    for name in bundled_skills:
        skill = home / ".gemini/config/skills" / name / "SKILL.md"
        assert not skill.parent.is_symlink() and not skill.is_symlink()
        assert skill.is_file() and skill.read_bytes() == (install_dir / "skills" / name / "SKILL.md").read_bytes()
        if name == "delegate":
            assert "POST /api/spawn" in skill.read_text()
    assert manifest["skill_links"] == expected_skill_links
    for record in expected_skill_links:
        link = pathlib.Path(record["path"])
        assert link.is_symlink()
        assert link.resolve() == pathlib.Path(record["target"])
        assert record["path"] in manifest["owned_files"]
    assert set(_expected_owned_dirs(install_dir)) <= set(manifest["owned_dirs"])
    systemd_unit = (
        home
        / ".config"
        / "systemd"
        / "user"
        / f"{TEST_LABEL_PREFIX}.agentdashboard.service"
    ).read_text(encoding="utf-8")
    exec_start = next(
        line for line in systemd_unit.splitlines() if line.startswith("ExecStart=")
    )
    python_arg, runner_arg = shlex.split(exec_start.removeprefix("ExecStart="))
    assert runner_arg == str(install_dir / "dashboard" / "service_runner.py")
    # The unit must hand the installer-selected interpreter to dashboard children,
    # mirroring the launchd plist (PR #29); otherwise providers spawned from the
    # service fall back to whatever python3 is first on PATH.
    unit_python = python_arg.removeprefix(":")
    assert f'Environment="AGENTSTACK_PYTHON={unit_python}"' in systemd_unit
    assert manifest["services"][0]["interpreter"] == unit_python
    assert "Restart=always" in systemd_unit
    assert (
        f'Environment="AGENTSTACK_DASHBOARD_LOG={install_dir}/runtime/dashboard.log"'
        in systemd_unit
    )
    assert (
        f'Environment="AGENTSTACK_PERSISTENT_PROFILES_DIR={install_dir}/profiles"'
        in systemd_unit
    )
    assert 'Environment="AGENTSTACK_LANG=ja"' in systemd_unit
    assert 'Environment="AGENTSTACK_MURMUR=off"' in systemd_unit
    assert f'Environment="AGENTSTACK_SPAWN_DIRS=~/code:{project_dir}"' in systemd_unit
    assert f'Environment="AGENTSTACK_SPAWN_ROOTS={project_dir}"' in systemd_unit
    assert f'Environment="AGENTSTACK_WORKTREE_ROOT={worktree_root}"' in systemd_unit
    assert 'Environment="AGENTSTACK_PORTRAITS_DIR=~/faces"' in systemd_unit
    assert 'Environment="AGENTSTACK_CLAUDE_MODELS=claude-sonnet-5,claude-opus-5-5"' in systemd_unit
    assert 'Environment="AGENTSTACK_CODEX_MODELS=gpt-5.6-sol,gpt-5.6-luna"' in systemd_unit
    assert 'Environment="AGENTSTACK_CODEX_DEFAULT_MODEL=gpt-5.6-sol"' in systemd_unit
    assert 'Environment="AGENTSTACK_CODEX_DEFAULT_EFFORT=high"' in systemd_unit
    assert (
        f'Environment="AGENTSTACK_CODEX_CHILD_CONFIG_OVERLAY={codex_child_overlay}"'
        in systemd_unit
    )
    assert 'Environment="AGENTSTACK_CHILD_RESUME_RETENTION_DAYS=45"' in systemd_unit
    assert 'Environment="AGENTSTACK_AUTO_OPEN_CHILD=1"' in systemd_unit
    generated_env = (install_dir / "env.sh").read_text(encoding="utf-8")
    assert f"export AGENTSTACK_PERSISTENT_PROFILES_DIR={install_dir}/profiles" in generated_env
    assert "export AGENTSTACK_LANG=ja" in generated_env
    assert "export AGENTSTACK_MURMUR=off" in generated_env
    assert f"export AGENTSTACK_SPAWN_DIRS='~/code:{project_dir}'" in generated_env
    assert f"export AGENTSTACK_SPAWN_ROOTS={project_dir}" in generated_env
    assert f"export AGENTSTACK_WORKTREE_ROOT={worktree_root}" in generated_env
    assert (
        f"export AGENTSTACK_CODEX_CHILD_CONFIG_OVERLAY={codex_child_overlay}"
        in generated_env
    )
    assert "export AGENTSTACK_CHILD_RESUME_RETENTION_DAYS=45" in generated_env
    assert "export AGENTSTACK_AUTO_OPEN_CHILD=1" in generated_env
    assert "export AGENTSTACK_CLAUDE_MODELS=claude-sonnet-5,claude-opus-5-5" in generated_env
    assert manifest["env"]["AGENTSTACK_SPAWN_DIRS"] == f"~/code:{project_dir}"
    assert manifest["env"]["AGENTSTACK_WORKTREE_ROOT"] == str(worktree_root)
    assert "export AGENTSTACK_PORTRAITS_DIR='~/faces'" in generated_env
    assert manifest["env"]["AGENTSTACK_CUSTOM_PORTRAITS"] == f"{project_dir}/faces.json"
    assert manifest["env"]["AGENTSTACK_CLAUDE_MODELS"] == "claude-sonnet-5,claude-opus-5-5"
    assert manifest["env"]["AGENTSTACK_CODEX_MODELS"] == "gpt-5.6-sol,gpt-5.6-luna"
    assert manifest["env"]["AGENTSTACK_CODEX_DEFAULT_MODEL"] == "gpt-5.6-sol"
    assert manifest["env"]["AGENTSTACK_CODEX_DEFAULT_EFFORT"] == "high"
    assert "export AGENTSTACK_CODEX_DEFAULT_MODEL=gpt-5.6-sol" in generated_env
    assert "export AGENTSTACK_CODEX_DEFAULT_EFFORT=high" in generated_env
    assert manifest["env"]["AGENTSTACK_CODEX_CHILD_CONFIG_OVERLAY"] == str(
        codex_child_overlay
    )
    assert manifest["env"]["AGENTSTACK_CHILD_RESUME_RETENTION_DAYS"] == "45"
    assert manifest["env"]["AGENTSTACK_AUTO_OPEN_CHILD"] == "1"
    fixture_enroll = (
        pathlib.Path(sys.executable).parent.parent.resolve()
        / "bin"
        / "agentstack-enroll"
    )
    assert manifest["env"]["AGENTSTACK_MAIL_ENROLL_BIN"] == str(fixture_enroll)
    assert manifest["agent_mail"]["enroll_bin"] == str(fixture_enroll)

    sample = json.loads(INSTALL_STATE_SAMPLE.read_text(encoding="utf-8"))
    assert set(sample) == set(manifest)
    assert manifest["components"] == sample["components"]
    assert _normalize_sample_paths(manifest["integrations"], manifest) == sample["integrations"]
    # The explicit development venv cannot prove the origin of the Mail build.
    assert manifest["installed_capabilities"] == {
        **sample["installed_capabilities"], "instance_origin_key_v1": False,
    }
    assert set(sample["env"]) == set(manifest["env"])
    assert set(sample["agent_mail"]) == set(manifest["agent_mail"])
    assert set(sample["agent_mail"]["requested_name_honoring"]) == set(
        manifest["agent_mail"]["requested_name_honoring"]
    )

    # Read again unrenamed: `manifest` above has already had the test prefix
    # projected onto the production one, and this assertion is about the branch
    # the fixture actually exercised -- a scoped prefix pinning its own label.
    raw_manifest = json.loads(
        (install_dir / "install-state.json").read_text(encoding="utf-8")
    )
    assert raw_manifest["env"]["AGENTSTACK_MAIL_LAUNCHD_LABEL"] == (
        f"{TEST_LABEL_PREFIX}.mail-service"
    )

    normalized_env = _normalize_sample_paths(manifest["env"], manifest)
    # The sample depicts a default install, which deliberately writes nothing
    # here so the controller keeps its historical label. Renaming the test
    # prefix would otherwise invent a combination no install produces.
    normalized_env["AGENTSTACK_MAIL_LAUNCHD_LABEL"] = ""
    normalized_env["AGENTSTACK_PORT"] = "8770"
    normalized_env["AGENTSTACK_MCP_URL"] = "http://127.0.0.1:18765/mcp"
    normalized_env["AGENTSTACK_LANG"] = ""
    normalized_env["AGENTSTACK_MURMUR"] = ""
    normalized_env["AGENTSTACK_SPAWN_DIRS"] = ""
    normalized_env["AGENTSTACK_SPAWN_ROOTS"] = ""
    normalized_env["AGENTSTACK_WORKTREE_ROOT"] = sample["env"][
        "AGENTSTACK_WORKTREE_ROOT"
    ]
    normalized_env["AGENTSTACK_PORTRAITS_DIR"] = ""
    normalized_env["AGENTSTACK_CUSTOM_PORTRAITS"] = ""
    normalized_env["AGENTSTACK_CLAUDE_MODELS"] = ""
    normalized_env["AGENTSTACK_CODEX_MODELS"] = ""
    normalized_env["AGENTSTACK_CODEX_DEFAULT_MODEL"] = ""
    normalized_env["AGENTSTACK_CODEX_DEFAULT_EFFORT"] = ""
    normalized_env["AGENTSTACK_CODEX_CHILD_CONFIG_OVERLAY"] = ""
    normalized_env["AGENTSTACK_AUTO_OPEN_CHILD"] = sample["env"]["AGENTSTACK_AUTO_OPEN_CHILD"]
    normalized_env["AGENTSTACK_CHILD_RESUME_RETENTION_DAYS"] = sample["env"][
        "AGENTSTACK_CHILD_RESUME_RETENTION_DAYS"
    ]
    # This isolated fixture pins the repository's development venv. The public
    # sample depicts the normal immutable candidate selected by an unpinned
    # install, so normalize only this deployment-derived executable path.
    normalized_env["AGENTSTACK_MAIL_ENROLL_BIN"] = sample["env"][
        "AGENTSTACK_MAIL_ENROLL_BIN"
    ]
    assert normalized_env == sample["env"]
    for key in ("retained_paths", "purge_paths", "notes"):
        assert _normalize_sample_paths(manifest[key], manifest) == sample[key]
    sample_skill_links = _normalize_sample_paths(manifest["skill_links"], manifest)
    for record in sample_skill_links:
        record.update(parent_id=[0, 0], link_id=[0, 0, 0])
    assert sample_skill_links == sample["skill_links"]
    copies = _normalize_sample_paths(manifest["skill_copies"], manifest)
    for record in copies:
        record.update(parent_id=[0, 0], dir_id=[0, 0], file_id=[0, 0, 0])
    assert copies == sample["skill_copies"]
    services = _normalize_sample_paths(manifest["services"], manifest)
    services[0]["interpreter"] = "/usr/bin/python3"
    assert services == sample["services"]
    normalized_expected_dirs = _normalize_sample_paths(
        _expected_owned_dirs(install_dir), manifest
    )
    assert normalized_expected_dirs == sample["owned_dirs"]

    normalized_owned = set(_normalize_sample_paths(manifest["owned_files"], manifest))
    sample_owned = set(sample["owned_files"])
    # This non-interactive, unapproved run does not perform Tier1 user merges.
    sample_owned.remove("/home/alice/.agentstack/runtime/settings-merge-result.json")
    sample_owned.remove("/home/alice/.agentstack/runtime/claude-mcp-merge-result.json")
    assert sample_owned <= normalized_owned

    token_path = install_dir / "runtime" / "agent_token_WiseFaraday"
    token_path.write_text("retained-token\n", encoding="utf-8")
    # Fresh instance setup keeps its protected folders alongside the profile.
    ledger = install_dir / "protected-roots.json"
    ledger_before = ledger.read_bytes()

    subprocess.run(
        [
            "bash",
            str(install_dir / "bin" / "agentstack-uninstall"),
            "--install-dir",
            str(install_dir),
        ],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    _stop_fake_dashboard(env)
    assert json.loads(runtime_path.read_text(encoding="utf-8")) == legacy_data
    assert token_path.read_text(encoding="utf-8") == "retained-token\n"
    assert ledger.read_bytes() == ledger_before
    remaining = {
        str(path.relative_to(install_dir))
        for path in install_dir.rglob("*")
    }
    assert {
        "runtime",
        "runtime/annotations.json",
        "runtime/agent_token_WiseFaraday",
        "runtime/dashboard.log",
        "runtime/dashboard.legacy.log",
        "runtime/dashboard.legacy.1.log",
        "mail",
        "mail/storage.sqlite3",
        "mail-service",
        "mail-service/runtime",
        "profiles",
        "connections",
        "connections/local.json",
    } <= remaining
    retained_dirs = {"runtime", "mail", "mail-service", "profiles", "connections"}
    assert {path for path in remaining if path.split("/", 1)[0] not in retained_dirs} == {
        "protected-roots.json", "protected-roots.lock",
    }
    assert not (install_dir / "VERSION").exists()
    assert not (install_dir / "integrations").exists()
    assert not (home / ".claude" / "skills" / "delegate").exists()
    assert not (home / ".claude" / "skills" / "log").exists()
    assert not (home / ".codex" / "skills" / "delegate").is_symlink()
    assert not (home / ".codex" / "skills" / "log").is_symlink()
    claude_remaining = {
        str(path.relative_to(home / ".claude"))
        for path in (home / ".claude").rglob("*")
    }
    assert claude_remaining == {
        "skills", "skills/user-owned", "skills/user-owned/SKILL.md"
    }


def test_install_state_sample_settings_merge_matches_generator(tmp_path):
    sample = json.loads(INSTALL_STATE_SAMPLE.read_text(encoding="utf-8"))
    home = (tmp_path / "home").resolve()
    settings_path = home / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text("{}\n", encoding="utf-8")
    result_path = tmp_path / "settings-merge-result.json"
    install_dir = home / ".agentstack"
    subprocess.run(
        [
            "python3",
            str(ROOT / "scripts" / "lib" / "merge_settings.py"),
            "--settings",
            str(settings_path),
            "--template",
            str(ROOT / "hooks" / "settings.template.json"),
            "--hooks-dir",
            str(install_dir / "hooks"),
            "--bin-dir",
            str(install_dir / "bin"),
            "--skills-dir",
            str(install_dir / "skills"),
            "--backup-dir",
            str(install_dir / "backups"),
            "--result-json",
            str(result_path),
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
    )
    generated = json.loads(result_path.read_text(encoding="utf-8"))
    generated = _normalize_sample_paths(
        generated,
        {
            "install_dir": str(install_dir),
            "repo_root": str(ROOT),
            "env": {"AGENTSTACK_PROJECT_KEY": str(tmp_path / "project")},
        },
    )
    generated["before_sha256"] = "example-before-sha256"
    generated["after_sha256"] = "example-after-sha256"
    generated["backup"] = sample["settings_merge"]["backup"]

    assert generated == sample["settings_merge"]
    assert sample["backups"] == [
        sample["settings_merge"]["backup"],
        sample["claude_mcp_merge"]["backup"],
    ]
    assert sample["settings_backups"] == [sample["settings_merge"]["backup"]]


@pytest.mark.skipif(
    os.environ.get("GITHUB_ACTIONS") == "true",
    reason="starts a real dashboard/service process; fails only on GitHub-hosted runners (no interactive user session), cause not isolated yet — run 33846626836",
)
def test_installer_preserves_conflicting_user_skill(tmp_path):
    env = _clean_env(tmp_path / "home")
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    for name, body in {
        "systemctl": _fake_systemctl(),
        "busctl": DASHBOARD_BUSCTL,
        "tmux": "#!/bin/sh\nexit 0\n",
        "uname": "#!/bin/sh\necho Linux\n",
        "uv": "#!/bin/sh\nexit 0\n",
    }.items():
        command = fake_bin / name
        command.write_text(body, encoding="utf-8")
        command.chmod(0o755)

    home = pathlib.Path(env["HOME"])
    install_dir = home / ".agentstack"
    user_delegate = home / ".claude" / "skills" / "delegate" / "SKILL.md"
    user_delegate.parent.mkdir(parents=True)
    original = "---\nname: delegate\n---\n\nUser-owned delegate.\n"
    user_delegate.write_text(original, encoding="utf-8")
    mail_dir = install_dir / "mail"
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        mail_port = probe.getsockname()[1]
    project_dir = home / "project"
    project_dir.mkdir(parents=True)
    env.update({
        "PATH": f"{fake_bin}:{env['PATH']}",
        "AGENTSTACK_HOME": str(install_dir),
        "AGENTSTACK_LABEL_PREFIX": TEST_LABEL_PREFIX,
        "AGENTSTACK_MAIL_STATE_ROOT": str(mail_dir),
        "AGENTSTACK_MAIL_SERVICE_VENV": str(pathlib.Path(sys.executable).parent.parent),
        "AGENTSTACK_PORT": str(port),
        "AGENTSTACK_PROJECT_KEY": str(project_dir),
        "AGENTSTACK_MCP_URL": f"http://127.0.0.1:{mail_port}/mcp",
        "AGENTSTACK_TERMINAL": "none",
        "AGENTSTACK_TEST_PYTHON": sys.executable,
        "AGENTSTACK_TEST_SERVICE_PID": str(tmp_path / "dashboard-service.pid"),
    })

    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "install.sh")],
        cwd=ROOT, env=env, text=True, capture_output=True, check=True,
    )
    assert "dashboard healthy:" in result.stdout
    assert "already exists; leaving it untouched" in result.stderr
    assert user_delegate.read_text(encoding="utf-8") == original
    assert not user_delegate.parent.is_symlink()
    manifest = json.loads((install_dir / "install-state.json").read_text(encoding="utf-8"))
    assert all(record["path"] != str(user_delegate.parent) for record in manifest["skill_links"])
    log_link = home / ".claude" / "skills" / "log"
    assert log_link.is_symlink()
    user_log = home / ".claude" / "skills" / "user-log"
    user_log.mkdir()
    log_link.unlink()
    log_link.symlink_to(user_log, target_is_directory=True)

    uninstall = subprocess.run(
        [
            "bash", str(install_dir / "bin" / "agentstack-uninstall"),
            "--install-dir", str(install_dir),
        ],
        cwd=ROOT, env=env, text=True, capture_output=True, check=True,
    )
    _stop_fake_dashboard(env)
    assert user_delegate.read_text(encoding="utf-8") == original
    assert "kept retargeted skill link" in uninstall.stderr
    assert log_link.is_symlink()
    assert log_link.resolve() == user_log


def test_codex_app_installer_uses_native_mail_env(tmp_path):
    env = _clean_env(tmp_path)
    installer = ROOT / "scripts" / "install-codex-app-integration.sh"
    result = subprocess.run(
        [
            "bash",
            str(installer),
            "--dry-run",
            "--no-service",
            "--no-plugin",
            "--project-key",
            str(tmp_path / "project"),
            "--agent-mail-url",
            "http://127.0.0.1:8765/api/",
        ],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    expected = tmp_path / ".agentstack" / "mail" / ".env"
    assert f"bearer reference does not exist yet: {expected}" in result.stderr
    sample = (ROOT / "integrations" / "codex_app" / "env.sh.sample").read_text(
        encoding="utf-8"
    )
    assert 'AGENTSTACK_MAIL_ENV="$HOME/.agentstack/mail/.env"' in sample
    assert 'AGENTSTACK_SIGNALS_DIR="$HOME/.agentstack/mail/signals"' in sample


def test_an_explicit_mail_label_is_not_overwritten_by_the_derived_one(tmp_path):
    """Portable, so CI catches it: an operator's label must survive install.

    The explicit branch was covered only by a macOS test that drives real
    launchd, plus a count of occurrences in the source. Neither runs on the
    Linux CI where this could silently regress to the derived value.
    """
    env = _clean_env(tmp_path / "home")
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    for name, body in {
        "systemctl": _fake_systemctl(start_dashboard=False),
        "busctl": DASHBOARD_BUSCTL,
        "tmux": "#!/bin/sh\nexit 0\n",
        "uname": "#!/bin/sh\necho Linux\n",
        "uv": "#!/bin/sh\nexit 0\n",
    }.items():
        command = fake_bin / name
        command.write_text(body, encoding="utf-8")
        command.chmod(0o755)

    home = pathlib.Path(env["HOME"])
    install_dir = home / ".agentstack"
    mail_dir = install_dir / "mail"
    project_dir = home / "project"
    project_dir.mkdir(parents=True)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        mail_port = probe.getsockname()[1]

    explicit = f"{TEST_LABEL_PREFIX}.chosen-by-the-operator"
    env.update({
        "PATH": f"{fake_bin}:{env['PATH']}",
        "AGENTSTACK_PYTHON": stub_dashboard_readiness(fake_bin),
        "AGENTSTACK_HOME": str(install_dir),
        "AGENTSTACK_LABEL_PREFIX": TEST_LABEL_PREFIX,
        "AGENTSTACK_MAIL_LAUNCHD_LABEL": explicit,
        "AGENTSTACK_MAIL_STATE_ROOT": str(mail_dir),
        "AGENTSTACK_MAIL_SERVICE_VENV": str(pathlib.Path(sys.executable).parent.parent),
        "AGENTSTACK_PORT": str(port),
        "AGENTSTACK_PROJECT_KEY": str(project_dir),
        "AGENTSTACK_MCP_URL": f"http://127.0.0.1:{mail_port}/mcp",
        "AGENTSTACK_TERMINAL": "none",
        "AGENTSTACK_TEST_PYTHON": sys.executable,
        "AGENTSTACK_TEST_SERVICE_PID": str(tmp_path / "dashboard-service.pid"),
    })

    # A successful install leaves a supervised dashboard running, so the
    # assertions live inside a cleanup block: three earlier runs of this test
    # left three dashboards serving on this machine, which nothing noticed
    # because the teardown check only looked at the mail port.
    try:
        subprocess.run(
            ["bash", str(ROOT / "scripts" / "install.sh")],
            cwd=ROOT, env=env, text=True, capture_output=True, check=True,
        )

        env_sh = (install_dir / "env.sh").read_text(encoding="utf-8")
        assert f"AGENTSTACK_MAIL_LAUNCHD_LABEL={explicit}" in env_sh.replace('"', ""), env_sh
        manifest = json.loads((install_dir / "install-state.json").read_text(encoding="utf-8"))
        assert manifest["env"]["AGENTSTACK_MAIL_LAUNCHD_LABEL"] == explicit
    finally:
        # The module fixture stops what this install started; doing it here as
        # well would clean the same artifact twice.
        pass
