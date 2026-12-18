#!/usr/bin/env python3
"""Regression coverage for the Google Antigravity CLI integration."""
from __future__ import annotations

import json
import os
import pathlib
import shlex
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace

from dashboard import gemini_provider_runtime

from service_teardown import TEST_LABEL_PREFIX

_ROOT = pathlib.Path(__file__).resolve().parent.parent
_LAUNCHER = _ROOT / "bin" / "agent-start-gemini"
_BOOTSTRAP = _ROOT / "bin" / "agentstack-gemini-bootstrap"
_SETUP = _ROOT / "bin" / "agentstack-gemini-setup"
_MCP = _ROOT / "bin" / "agentstack-gemini-mcp"
_CHILD = _ROOT / "hooks" / "spawn_gemini_child.sh"
_PREREG_CHILD = _ROOT / "hooks" / "spawn_gemini_preregistered.sh"
_CHILD_MAIL = _ROOT / "bin" / "agentstack-gemini-child-mail"
_STREAM = _ROOT / "bin" / "agentstack-gemini-stream"


def _run_setup(
    config: pathlib.Path,
    *args: str,
    bearer_mode: str = "disabled",
    token: str = "",
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.update(
        {
            "AGENTSTACK_HOME": str(config.parent / "agentstack-home"),
            "AGENTSTACK_LABEL_PREFIX": "org.agentstack.test.gemini",
            "AGENTSTACK_GEMINI_MCP_CONFIG": str(config),
            "AGENTSTACK_MCP_URL": "http://127.0.0.1:18765/mcp",
            "AGENTSTACK_MAIL_HTTP_BEARER_MODE": bearer_mode,
            "MCP_AGENT_MAIL_TOKEN": token,
        }
    )
    return subprocess.run(
        ["bash", str(_SETUP), *args],
        cwd=_ROOT,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )


def test_gemini_shell_files_parse_with_bash() -> None:
    for path in (_LAUNCHER, _BOOTSTRAP, _SETUP, _MCP, _CHILD, _PREREG_CHILD):
        result = subprocess.run(
            ["bash", "-n", str(path)],
            cwd=_ROOT,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        assert result.returncode == 0, f"{path.name}: {result.stderr}"


def test_gemini_python_helpers_compile() -> None:
    for path in (_CHILD_MAIL, _STREAM):
        result = subprocess.run(
            [os.environ.get("PYTHON", "python3"), "-m", "py_compile", str(path)],
            cwd=_ROOT,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        assert result.returncode == 0, f"{path.name}: {result.stderr}"


def test_gemini_entrypoints_are_executable() -> None:
    for path in (
        _LAUNCHER,
        _BOOTSTRAP,
        _SETUP,
        _MCP,
        _CHILD,
        _PREREG_CHILD,
        _CHILD_MAIL,
        _STREAM,
    ):
        assert path.stat().st_mode & stat.S_IXUSR, path


def test_launcher_uses_current_antigravity_cli_contract() -> None:
    text = _LAUNCHER.read_text(encoding="utf-8")
    assert 'AGENTSTACK_GEMINI_BIN:-agy' in text
    assert 'AGENTSTACK_GEMINI_MODEL:-gemini-4-neon-high' in text
    assert 'AGENTSTACK_GEMINI_EFFORT:-high' in text
    assert '--model $(printf \'%q\' "$GEMINI_MODEL")' in text
    assert '--effort $(printf \'%q\' "$GEMINI_EFFORT")' in text
    assert "GEMINI_API_KEY" not in text
    assert "--dangerously-skip-permissions" not in text


def test_top_level_launcher_preserves_shell_after_interactive_exit() -> None:
    text = _LAUNCHER.read_text(encoding="utf-8")
    in_tmux = text.split(
        "# Already inside a real tmux pane:", 1
    )[1].split("\nfi\n\nGEMINI_CMD=", 1)[0]
    assert 'GEMINI_CMD="$(build_gemini_cmd)"' in in_tmux
    assert 'eval "$GEMINI_CMD"' in in_tmux
    assert 'eval "exec ' not in in_tmux

    # The launcher-created top-level tmux path must also leave a login shell
    # after the Antigravity REPL exits. In both paths the observable lifecycle
    # is therefore live agy -> shell husk (`finished`), not an implicit child-
    # style cleanup/session teardown.
    assert '; exec \\"\\$SHELL\\" -l"' in text


def _top_level_dry_run(home: pathlib.Path, *, cwd: pathlib.Path | None = None, **extra: str):
    work = cwd or (home / "work")
    work.mkdir(parents=True, exist_ok=True)
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("AGENTSTACK_") and key not in {"TMUX", "TMUX_PANE"}}
    env.update({
        "HOME": str(home), "AGENTSTACK_HOME": str(home / ".agentstack"),
        "AGENTSTACK_LABEL_PREFIX": TEST_LABEL_PREFIX,
        "AGENTSTACK_PYTHON": sys.executable, "AGENTSTACK_GEMINI_BIN": "agy-fixture",
        "AGENTSTACK_GEMINI_MODEL": "gemini-fixture", "AGENTSTACK_GEMINI_EFFORT": "high",
        **extra,
    })
    result = subprocess.run(["bash", str(_LAUNCHER), "--dry-run", str(work)],
                            cwd=home, env=env, text=True, capture_output=True, check=False)
    assert result.returncode == 0, result.stderr
    line = result.stdout.strip().splitlines()[-1]
    return shlex.split(line), result.stdout


def test_top_level_default_keeps_the_master_inherit_policy(tmp_path) -> None:
    native = tmp_path / ".gemini/antigravity-cli/settings.json"
    native.parent.mkdir(parents=True)
    native.write_text(json.dumps({
        "theme": "fixture-theme", "trustedWorkspaces": ["/fixture/other"],
        "permissions": {"allow": ["read_file(.)"]},
    }))
    argv, _ = _top_level_dry_run(tmp_path)
    assert "--mode" not in argv
    assert "--dangerously-skip-permissions" not in argv
    settings = json.loads(argv[argv.index("--settings") + 1])
    assert settings["statusLine"]["type"] == "command"
    assert settings["permissions"]["allow"] == ["read_file(.)"]
    assert "command(*)" not in settings["permissions"]["allow"]
    # Only the managed keys go in argv; the native file stays authoritative.
    assert "theme" not in settings and "trustedWorkspaces" not in settings
    assert argv[-4:] == ["--model", "gemini-fixture", "--effort", "high"]


def test_top_level_sandbox_selection_uses_the_new_agent_modes(tmp_path) -> None:
    argv, _ = _top_level_dry_run(tmp_path, AGENTSTACK_GEMINI_STANDALONE_SANDBOX="on")
    assert "--mode" not in argv
    assert "--sandbox" in argv
    settings = json.loads(argv[argv.index("--settings") + 1])
    assert settings["enableTerminalSandbox"] is True

    disabled, _ = _top_level_dry_run(tmp_path / "off",
                                     AGENTSTACK_GEMINI_STANDALONE_SANDBOX="off")
    assert disabled[disabled.index("--mode") + 1] == "accept-edits"
    assert "--sandbox" not in disabled
    settings = json.loads(disabled[disabled.index("--settings") + 1])
    assert "command(*)" in settings["permissions"]["allow"]

    inherited, _ = _top_level_dry_run(tmp_path / "inherit",
                                      AGENTSTACK_GEMINI_STANDALONE_SANDBOX="inherit")
    assert "--mode" not in inherited
    assert "--settings" in inherited

    child_only, _ = _top_level_dry_run(tmp_path / "child", AGENTSTACK_CHILD_SANDBOX="on")
    assert "--mode" not in child_only and "--sandbox" not in child_only


def test_top_level_approves_the_parentless_mail_tools(tmp_path) -> None:
    config = tmp_path / ".gemini" / "config" / "mcp_config.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"mcpServers": {"orrery-mail": {
        "command": str(_ROOT / "bin" / "agentstack-gemini-mcp"), "args": []}}}))
    argv, _ = _top_level_dry_run(tmp_path)
    settings = json.loads(argv[argv.index("--settings") + 1])
    for tool in (
        "bootstrap", "fetch_inbox", "send_message", "reply_message", "send_sticker",
        "acknowledge_message", "reserve_files", "renew_reservations",
        "release_reservations", "runtime_status", "show_files", "whois",
        "mark_message_read", "request_contact",
    ):
        assert f"mcp(orrery-mail/{tool})" in settings["permissions"]["allow"]
    # These ask first, as they do for a Claude top-level.
    for tool in ("macro_contact_handshake", "search_messages", "summarize_thread",
                 "retire_agent", "unretire_agent"):
        assert f"mcp(orrery-mail/{tool})" not in settings["permissions"]["allow"]


def test_bootstrap_registers_antigravity_runtime_and_model() -> None:
    text = _BOOTSTRAP.read_text(encoding="utf-8")
    assert 'ags_register_session "$PROJECT_KEY" "antigravity" "$GEMINI_MODEL" "agy"' in text
    assert 'AGENTSTACK_GEMINI_MODEL:-gemini-4-neon-high' in text
    assert 'agentstack-gemini-setup" --check' in text


def test_dashboard_discovers_models_at_standard_user_cli_path(tmp_path, monkeypatch):
    local_bin = tmp_path / '.local' / 'bin'
    local_bin.mkdir(parents=True)
    agy = local_bin / 'agy'
    agy.write_text("#!/bin/sh\n"
                   "[ \"$1\" = models ] || exit 2\n"
                   "printf '%s\\t%s\\n' gemini-4-neon-high 'Gemini 4 Neon (High)' "
                   "gemini-4-argon-low 'Gemini 4 Argon (Low)' claude-sonnet-high 'Claude Sonnet (High)'\n")
    agy.chmod(0o755)
    monkeypatch.setenv('PATH', '/usr/bin:/bin')
    monkeypatch.delenv('AGENTSTACK_GEMINI_BIN', raising=False)
    monkeypatch.delenv('AGENTSTACK_GEMINI_MODELS', raising=False)
    monkeypatch.setattr(gemini_provider_runtime, '_CLI_CATALOG_CACHE', None)
    expanduser = os.path.expanduser
    monkeypatch.setattr(os.path, 'expanduser', lambda path:
                        str(local_bin) if path == '~/.local/bin' else expanduser(path))
    base = SimpleNamespace(_SPAWN_MODELS=(), _codex_models=lambda: ())
    models, error = gemini_provider_runtime._gemini_models(base)
    assert error == ''
    assert models == ['gemini-4-neon-high', 'gemini-4-argon-low']


def test_delegated_child_uses_worktree_stream_input_and_preregistered_identity() -> None:
    text = _CHILD.read_text(encoding="utf-8")
    assert '"$PREREGISTER" --project-key "$PROJECT_KEY" --program antigravity' in text
    assert 'git -C "$SOURCE_REPO" worktree add -b "$BRANCH_NAME" "$WORKTREE_DIR" "$BASE_REV"' in text
    assert '--input-format stream-json --output-format stream-json' in text
    assert 'cat $(printf \'%q\' "$TASK_EVENT_FILE")' in text
    assert "--dangerously-skip-permissions" not in text
    assert 'MCP_WRAPPER="$AGENTSTACK_HOME_DIR/bin/agentstack-gemini-mcp"' in text
    assert '"command": os.environ["AGS_GEMINI_MCP_COMMAND"]' in text
    assert '"orrery-mail"' in text
    assert "AGENTSTACK_PROXY_TOKEN_FILE" not in text
    assert "AGS_GEMINI_TOKEN_FILE" not in text
    assert "AGS_GEMINI_PROXY_RUNNER" not in text


def test_gemini_children_share_the_persistent_worktree_default() -> None:
    expected = (
        '${AGENTSTACK_WORKTREE_ROOT:-${AGENTSTACK_HOME_DIR:-$HOME/.agentstack}'
        '/worktrees}'
    )
    for path in (_CHILD, _PREREG_CHILD):
        text = path.read_text(encoding="utf-8")
        assert f'WORKTREE_ROOT="{expected}"' in text
        assert "AGENTSTACK_WORKTREE_ROOT:-/tmp/cc-worktrees" not in text


def test_both_child_routes_hide_owner_token_path_from_workspace_mcp_config() -> None:
    for path in (_CHILD, _PREREG_CHILD):
        text = path.read_text(encoding="utf-8")
        assert 'MCP_WRAPPER="$AGENTSTACK_HOME_DIR/bin/agentstack-gemini-mcp"' in text
        assert 'AGS_GEMINI_MCP_COMMAND="$MCP_WRAPPER"' in text
        assert '"command": os.environ["AGS_GEMINI_MCP_COMMAND"]' in text
        assert "AGENTSTACK_PROXY_TOKEN_FILE" not in text
        assert "AGS_GEMINI_TOKEN_FILE" not in text


def test_delegated_child_lifecycle_is_launcher_owned() -> None:
    text = _CHILD.read_text(encoding="utf-8")
    assert 'mail_helper reserve --project-key "$PROJECT_KEY"' in text
    assert '$(printf \'%q\' "$MAIL_HELPER") report --project-key' in text
    assert '$(printf \'%q\' "$MAIL_HELPER") release --project-key' in text
    assert '$(printf \'%q\' "$MAIL_HELPER") retire --project-key' in text
    assert 'rm -f $(printf \'%q\' "$TASK_EVENT_FILE") $(printf \'%q\' "$TOKEN_FILE")' in text
    helper = _CHILD_MAIL.read_text(encoding="utf-8")
    assert 'registration_token=token' in helper
    assert 'subject_state = "complete" if status == "SUCCESS" else "incomplete"' in helper
    assert 'subject=f"Gemini child {subject_state}: {args.agent_name}"' in helper
    assert 'importance="normal" if status == "SUCCESS" else "high"' in helper
    assert 'path.stat().st_mode & 0o777' in helper
    assert 'if mode & 0o077:' in helper


def test_workspace_mcp_config_uses_child_local_git_exclude() -> None:
    for path in (_CHILD, _PREREG_CHILD):
        text = path.read_text(encoding="utf-8")
        assert "GIT_EXCLUDES_FILE" in text
        assert "core.excludesFile" in text
        assert ".agents/mcp_config.json" in text
        assert "rev-parse --git-path info/exclude" not in text


def _expected_session_bound_entry(config: pathlib.Path) -> dict:
    return {
        "command": str(config.parent / "agentstack-home" / "bin" / "agentstack-gemini-mcp"),
        "args": [],
    }


def test_mcp_setup_preserves_unrelated_servers() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        config = pathlib.Path(tmp) / "mcp_config.json"
        config.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "keep-me": {
                            "serverUrl": "https://example.invalid/mcp"
                        }
                    },
                    "other": {"preserved": True},
                }
            ),
            encoding="utf-8",
        )
        result = _run_setup(config, "--print")
        assert result.returncode == 0, result.stderr
        rendered = json.loads(result.stdout)
        assert rendered["other"] == {"preserved": True}
        assert rendered["mcpServers"]["keep-me"] == {
            "serverUrl": "https://example.invalid/mcp"
        }
        assert rendered["mcpServers"]["orrery-mail"] == _expected_session_bound_entry(config)


def test_mcp_setup_accepts_an_empty_config_and_uninstall_keeps_other_servers(tmp_path):
    config = tmp_path / "mcp_config.json"
    config.write_bytes(b"")
    command = pathlib.Path(_expected_session_bound_entry(config)["command"])
    command.parent.mkdir(parents=True)
    command.write_text("#!/bin/sh\nexit 0\n")
    command.chmod(0o700)
    keep = {"serverUrl": "https://example.invalid/mcp"}
    result = _run_setup(config)
    assert result.returncode == 0, result.stderr
    rendered = json.loads(config.read_text(encoding="utf-8"))
    assert rendered["mcpServers"]["orrery-mail"] == _expected_session_bound_entry(config)

    rendered["mcpServers"]["keep-me"] = keep
    rendered["other"] = {"preserved": True}
    config.write_text(json.dumps(rendered), encoding="utf-8")
    uninstalled = _run_setup(config, "--uninstall")
    assert uninstalled.returncode == 0, uninstalled.stderr
    after = json.loads(config.read_text(encoding="utf-8"))
    assert after == {"mcpServers": {"keep-me": keep}, "other": {"preserved": True}}


def test_mcp_setup_check_reports_availability_without_writing(tmp_path):
    config = tmp_path / 'mcp_config.json'
    entry = _expected_session_bound_entry(config)
    command = pathlib.Path(entry['command'])
    command.parent.mkdir(parents=True)
    command.write_text('#!/bin/sh\nexit 1\n')
    command.chmod(0o700)
    missing = _run_setup(config, '--check')
    assert missing.returncode != 0
    assert 'Re-run the ORRERY installer (tier1)' in missing.stderr
    assert 'scripts/install-gemini-provider.sh --configure-mcp' in missing.stderr
    assert '--dry-run --configure-mcp' not in missing.stderr
    assert not config.exists()

    config.write_text(json.dumps({'mcpServers': {'orrery-mail': dict(entry, disabled=True)}}))
    before = config.read_bytes()
    assert _run_setup(config, '--check').returncode != 0
    assert config.read_bytes() == before

    assert _run_setup(config).returncode == 0
    before = config.read_bytes()
    result = _run_setup(config, '--check')
    assert result.returncode == 0, result.stderr
    assert 'is configured' in result.stdout
    assert config.read_bytes() == before


def test_mcp_setup_never_persists_mail_bearer_or_owner_token() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        config = pathlib.Path(tmp) / "mcp_config.json"
        result = _run_setup(
            config,
            "--print",
            bearer_mode="enabled",
            token="secret-for-test",
        )
        assert result.returncode == 0, result.stderr
        entry = json.loads(result.stdout)["mcpServers"]["orrery-mail"]
        assert entry == _expected_session_bound_entry(config)
        assert "secret-for-test" not in result.stdout
        assert "Authorization" not in result.stdout


def test_mcp_setup_uninstall_removes_only_owned_orrery_entry() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        config = pathlib.Path(tmp) / "mcp_config.json"
        config.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "orrery-mail": _expected_session_bound_entry(config),
                        "keep-me": {"serverUrl": "https://example.invalid/mcp"},
                    }
                }
            ),
            encoding="utf-8",
        )
        result = _run_setup(config, "--uninstall")
        assert result.returncode == 0, result.stderr
        rendered = json.loads(config.read_text(encoding="utf-8"))
        assert "orrery-mail" not in rendered["mcpServers"]
        assert rendered["mcpServers"]["keep-me"] == {
            "serverUrl": "https://example.invalid/mcp"
        }


if __name__ == "__main__":
    import pytest

    raise SystemExit(pytest.main([__file__]))
