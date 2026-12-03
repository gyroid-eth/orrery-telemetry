from __future__ import annotations

import json
from pathlib import Path
import re

import pytest


ROOT = Path(__file__).resolve().parent.parent
HOOKS = ROOT / "integrations" / "codex_app" / "plugin" / "hooks" / "hooks.json"
PLUGIN = ROOT / "integrations" / "codex_app" / "plugin"


def test_plugin_hooks_wire_every_p1_telemetry_event():
    payload = json.loads(HOOKS.read_text(encoding="utf-8"))
    hooks = payload["hooks"]
    assert set(hooks) == {
        "PreToolUse",
        "SessionStart",
        "SubagentStart",
        "UserPromptSubmit",
        "PostToolUse",
        "Stop",
        "SubagentStop",
    }
    for event, groups in hooks.items():
        assert len(groups) == (3 if event == "PreToolUse" else 1)
        handler = groups[0]["hooks"][0]
        assert handler["type"] == "command"
        assert handler["async"] is False
        # SessionStart gives the recorder time to bind; interactive hooks keep the 1-second budget.
        expected_timeout = 30 if event == "PreToolUse" else 5 if event == "SessionStart" else 1
        assert handler["timeoutSec"] == expected_timeout
        if event == "PreToolUse":
            assert groups[0]["matcher"] == "^apply_patch$"
            assert handler["command"] == '"$PLUGIN_ROOT/scripts/run-reservation-guard.sh"'
            assert handler["timeout"] == 30
        else:
            assert handler["command"] == '"$PLUGIN_ROOT/scripts/run-hook.sh"'


@pytest.mark.parametrize(("runner", "timeout"), [
    ("run-shell-reservation-guard.sh", 30),
    ("run-key-read-guard.sh", 5),
])
def test_plugin_shell_hooks_are_synchronous_and_scoped(runner, timeout):
    groups = json.loads(HOOKS.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    command = f'"$PLUGIN_ROOT/scripts/{runner}"'
    group, = [group for group in groups if any(hook["command"] == command for hook in group["hooks"])]
    assert group["matcher"] == "^(Bash|exec_command|shell_command|shell)$"
    for name in ("Bash", "exec_command", "shell_command", "shell"):
        assert re.fullmatch(group["matcher"], name), name
    for name in ("apply_patch", "mcp__fixture__shell"):
        assert re.fullmatch(group["matcher"], name) is None, name
    assert group["hooks"] == [{"type": "command", "command": command, "async": False,
                               "timeoutSec": timeout, "timeout": timeout}]
    assert (PLUGIN / "scripts" / runner).stat().st_mode & 0o111


def test_plugin_hooks_do_not_wire_cold_wake():
    text = HOOKS.read_text(encoding="utf-8").lower()
    assert "wake.py" not in text
    assert "resume" not in text


def test_hook_runner_keeps_cli_recorder_separate_from_desktop_bridge():
    runner = (PLUGIN / "scripts" / "run-hook.sh").read_text(encoding="utf-8")
    assert '$PLUGIN_ROOT/scripts/record-codex-session-index.py' in runner
    assert "AGENTSTACK_HOOKS_DIR" not in runner
    assert 'AGENTSTACK_CODEX_LAUNCH_BINDING' not in runner
    assert 'agentstack_codex_app/hook_entry.py' in runner


def test_plugin_manifest_wires_relative_stdio_mcp_server():
    manifest = json.loads(
        (PLUGIN / ".codex-plugin" / "plugin.json").read_text(encoding="utf-8")
    )
    assert manifest["mcpServers"] == "./.mcp.json"

    config = json.loads((PLUGIN / ".mcp.json").read_text(encoding="utf-8"))
    assert set(config["mcpServers"]) == {"agentstack"}
    server = config["mcpServers"]["agentstack"]
    assert server == {
        "command": "/bin/bash",
        "args": ["scripts/run-mcp.sh"],
        "cwd": ".",
    }
    assert "PLUGIN_ROOT" not in json.dumps(config)
    assert "PLUGIN_DATA" not in json.dumps(config)
    for runner in (
        "run-hook.sh",
        "record-codex-session-index.py",
        "run-mcp.sh",
    ):
        path = PLUGIN / "scripts" / runner
        assert path.is_file()
        assert path.stat().st_mode & 0o111
