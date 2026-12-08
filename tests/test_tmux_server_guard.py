"""Feed shell text to the pre-tool adapters without running any of it."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from hooks import gemini_interactive


ROOT = Path(__file__).resolve().parents[1]
MESSAGE = "TMUX_KILL_SERVER_DENIED:"


def invoke(argv, payload, cwd):
    env = {"HOME": str(cwd), "PATH": os.defpath, "AGENTSTACK_HOME": str(ROOT),
           "AGENTSTACK_LABEL_PREFIX": "org.agentstack.test.tmux-guard",
           "AGENTSTACK_PYTHON": sys.executable}
    return subprocess.run(argv, input=json.dumps(payload), text=True, cwd=cwd,
                          env=env, capture_output=True, timeout=10)


@pytest.mark.parametrize("command", [
    "tmux kill-server",
    "TMUX_TMPDIR=/tmp/fixture tmux kill-server",
    "env -u TMUX TMUX_TMPDIR=/tmp/fixture /usr/bin/tmux kill-server",
    "command -- tmux kill-ser",
    "tmux -f -L kill-server",
    "tmux kill-server -L named",
    "tmux -L '' kill-server",
    r"tmux list-sessions \; kill-server",
    "tmux 'list-sessions;' kill-server",
    "tmux -L named kill-server; tmux kill-server",
    "bash -lc 'echo fixture; tmux kill-server'",
    "bash -o pipefail -c 'tmux kill-server'",
    'printf "%s" "$(tmux kill-server)"',
    "tmux >out kill-server",
    *[f"true{separator}tmux kill-server" for separator in (";", "&&", "||", "|", "\n")],
])
def test_tells_the_agent_to_use_a_named_socket(tmp_path, command):
    result = invoke(["/bin/bash", str(ROOT / "hooks/deny-llm-key-read.sh")],
                    {"tool_name": "Bash", "tool_input": {"command": command}}, tmp_path)
    assert result.returncode == 2, result.stderr
    assert result.stderr.startswith(MESSAGE)
    assert "tmux -L <name>" in result.stderr
    assert len(result.stderr.splitlines()) <= 2


@pytest.mark.parametrize("command", [
    "tmux -L named kill-server",
    "tmux -S /tmp/fixture.sock kill-server",
    "tmux -vvLnamed kill-server",
    "tmux -S/tmp/fixture.sock kill-server",
    "TMUX_TMPDIR=/tmp/fixture tmux -L named kill-server",
    r"tmux -L named list-sessions \; kill-server",
    "tmux list-sessions",
    "tmux kill-session -t fixture",
    "tmux display-message kill-server",
    'grep "tmux kill-server" guide.md',
    '''git commit -m "Document tmux" -m 'Examples:\ntmux kill-server' ''',
    "cat <<'EOF'\ntmux kill-server\nEOF",
    "printf '%s' ';' tmux kill-server",
    "# tmux kill-server\nprintf fixture",
])
def test_allows_explicit_sockets_and_noncommands(tmp_path, command):
    result = invoke(["/bin/bash", str(ROOT / "hooks/deny-llm-key-read.sh")],
                    {"tool_name": "Bash", "tool_input": {"command": command}}, tmp_path)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(("command", "denied"), [
    ("TMUX_TMPDIR=/tmp/fixture tmux kill-server", True),
    ("tmux -S /tmp/fixture.sock kill-server", False),
    ('git commit -m "tmux kill-server"', False),
])
def test_codex_runner_and_interactive_antigravity(tmp_path, monkeypatch, command, denied):
    plugin = ROOT / "integrations/codex_app/plugin"
    result = invoke(["/bin/bash", str(plugin / "scripts/run-key-read-guard.sh")],
                    {"tool_name": "exec_command", "tool_input": {"cmd": command}}, tmp_path)
    assert result.returncode == (2 if denied else 0), result.stderr
    assert (MESSAGE in result.stderr) is denied

    monkeypatch.delenv("TMUX", raising=False)
    real_run = subprocess.run

    def shell_only(argv, **kwargs):
        if Path(argv[1]).name == "check-agent-registered.sh":
            return subprocess.CompletedProcess(argv, 0)
        return real_run(argv, **kwargs)

    monkeypatch.setattr(gemini_interactive.subprocess, "run", shell_only)
    event = {"toolCall": {"name": "run_command", "args": {"CommandLine": command}}}
    verdict = gemini_interactive.guard(event, tmp_path.resolve(), runtime=tmp_path / "runtime")
    assert verdict["decision"] == ("deny" if denied else "allow")
    if denied:
        assert verdict["reason"].startswith(MESSAGE)
