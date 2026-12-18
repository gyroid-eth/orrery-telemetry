"""Every launch path states "no parent" explicitly; absence stays narrow.

The proxy's wider Mail surface is enabled by ``AGENTSTACK_PROXY_STANDALONE``
only.  These tests cover the config writers and the two resume paths, so a
parented child can never widen its tool list because a variable was missing.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parent.parent
HOOKS = ROOT / "hooks"
sys.path.insert(0, str(ROOT / "integrations/codex_app/src"))
sys.path.insert(0, str(HOOKS))


def _load(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)


def _runner(tmp_path: Path) -> Path:
    path = tmp_path / "run-mcp.sh"
    path.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def test_proxy_config_reads_only_an_explicit_standalone_marker(tmp_path):
    from agentstack_codex_app.mcp_server import ProxyConfig

    base = {
        "AGENTSTACK_MCP_URL": "http://127.0.0.1:9/mcp",
        "AGENTSTACK_PROXY_AGENT_NAME": "Calm-Noether",
        "AGENTSTACK_PROJECT_KEY": "/workspace/example",
        "AGENTSTACK_RUNTIME_DIR": str(tmp_path),
    }
    assert ProxyConfig.from_env(base).standalone is False
    assert ProxyConfig.from_env({**base, "AGENTSTACK_PROXY_STANDALONE": "1"}).standalone is True
    # A parent's shell mark is inherited by some wrappers even though they do
    # not pass the proxy's own parent field.  The marker must not widen them.
    assert ProxyConfig.from_env({
        **base, "AGENTSTACK_PROXY_STANDALONE": "1", "PARENT_AGENT": "Blue-Lake",
    }).standalone is False

    with pytest.raises(ValueError):
        ProxyConfig.from_env({**base, "AGENTSTACK_PROXY_STANDALONE": "yes"})
    with pytest.raises(ValueError):
        ProxyConfig.from_env({
            "AGENTSTACK_MCP_URL": "http://127.0.0.1:9/mcp",
            "AGENTSTACK_PROXY_STANDALONE": "1",
        })
    # A child's own config always carries the proxy parent.  The inherited
    # marker must start it narrow instead of raising before serve().
    assert ProxyConfig.from_env({
        **base,
        "AGENTSTACK_PROXY_STANDALONE": "1",
        "AGENTSTACK_PROXY_PARENT_AGENT": "Blue-Lake",
    }).standalone is False
    assert ProxyConfig.from_env({
        **base,
        "AGENTSTACK_PROXY_STANDALONE": "1",
        "AGENTSTACK_PROXY_PARENT_AGENT": "Blue-Lake",
        "PARENT_AGENT": "Blue-Lake",
    }).standalone is False


def test_claude_child_config_writes_the_marker_only_for_standalone(tmp_path):
    token = tmp_path / "token"
    _private(token, "owner-secret")
    runner = _runner(tmp_path)

    def config(standalone: str, parent: str) -> dict:
        out = tmp_path / f"mcp-{standalone}-{bool(parent)}.json"
        result = subprocess.run(
            [
                sys.executable, str(HOOKS / "child_tools.py"), "claude-config",
                "--spec", '{"base":"default","tools":{}}',
                "--cwd", str(tmp_path), "--out", str(out), "--runner", str(runner),
                "--child", "Calm-Noether", "--program", "claude-code",
                "--project-key", "/workspace/example", "--token-file", str(token),
                "--mcp-url", "http://127.0.0.1:9/mcp", "--mail-env", "",
                "--runtime-dir", str(tmp_path / "runtime"), "--bearer-mode", "disabled",
                "--parent-agent", parent, "--standalone", standalone,
            ],
            text=True, capture_output=True, check=False,
        )
        assert result.returncode == 0, result.stderr
        return json.loads(out.read_text(encoding="utf-8"))

    standalone = config("1", "")["mcpServers"]["orrery-mail"]["env"]
    assert standalone["AGENTSTACK_PROXY_STANDALONE"] == "1"
    assert "AGENTSTACK_PROXY_PARENT_AGENT" not in standalone

    child = config("0", "Blue-Lake")["mcpServers"]["orrery-mail"]["env"]
    assert "AGENTSTACK_PROXY_STANDALONE" not in child
    assert child["AGENTSTACK_PROXY_PARENT_AGENT"] == "Blue-Lake"

    result = subprocess.run(
        [
            sys.executable, str(HOOKS / "child_tools.py"), "claude-config",
            "--spec", '{"base":"default","tools":{}}', "--cwd", str(tmp_path),
            "--out", str(tmp_path / "bad.json"), "--runner", str(runner),
            "--child", "Calm-Noether", "--program", "claude-code",
            "--project-key", "/workspace/example", "--token-file", str(token),
            "--mcp-url", "http://127.0.0.1:9/mcp", "--mail-env", "",
            "--runtime-dir", str(tmp_path / "runtime"), "--bearer-mode", "disabled",
            "--parent-agent", "Blue-Lake", "--standalone", "1",
        ],
        text=True, capture_output=True, check=False,
    )
    assert result.returncode != 0


def test_codex_home_config_marks_standalone_and_keeps_child_approvals(tmp_path, monkeypatch):
    monkeypatch.setenv("AGS_REGISTERED_REGISTRATION_TOKEN", "owner-secret")
    child_resume = _load("child_resume", HOOKS / "child_resume.py")
    name = "Calm-Noether"
    source = tmp_path / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text("", encoding="utf-8")
    runner = _runner(tmp_path)

    def build(standalone: bool) -> dict:
        runtime = tmp_path / f"runtime-{standalone}"
        runtime.mkdir(mode=0o700)
        token = runtime / f"agent_token_{name}"
        _private(token, "owner-secret")
        home = child_resume.build_home(
            home=runtime / "child-agents" / f"{name}.codex-home",
            source=source, runner=runner, child=name, project_key="/workspace/example",
            token_file=token, mcp_url="http://127.0.0.1:9/mcp", mail_env="",
            runtime_dir=runtime, bearer_mode="disabled", python_bin="",
            mcp_profile="inherit", standalone=standalone,
        )
        return tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))

    standalone = build(True)["mcp_servers"]["orrery-mail"]
    assert standalone["env"]["AGENTSTACK_PROXY_STANDALONE"] == "1"
    tools = standalone["tools"]
    assert "ensure_project" in tools and "register_agent" in tools
    assert len(tools) == 24
    # Exposed by the proxy but prompt-only, as for a Claude top-level.
    assert not {
        "macro_contact_handshake", "search_messages", "summarize_thread",
        "retire_agent", "unretire_agent",
    } & set(tools)

    child = build(False)["mcp_servers"]["orrery-mail"]
    assert "AGENTSTACK_PROXY_STANDALONE" not in child["env"]
    assert set(child["tools"]) == {
        "bootstrap", "fetch_inbox", "send_message", "reply_message", "send_sticker",
        "acknowledge_message", "reserve_files", "renew_reservations",
        "release_reservations", "runtime_status", "show_files", "whois",
    }


def test_harness_resume_uses_parent_then_explicit_standalone(tmp_path):
    harness = _load("harness_child", HOOKS / "harness_child.py")
    runtime = tmp_path / "runtime"
    state = {
        "program": "dsh", "project_key": "/workspace/example",
        "parent_agent": "Blue-Lake",
    }
    standalone, env = harness.proxy_environment(runtime, "Calm-Noether", state)
    assert standalone is False
    assert env["AGENTSTACK_PROXY_PARENT_AGENT"] == "Blue-Lake"
    assert "AGENTSTACK_PROXY_STANDALONE" not in env

    state.pop("parent_agent")
    standalone, env = harness.proxy_environment(runtime, "Calm-Noether", state)
    assert standalone is False and "AGENTSTACK_PROXY_STANDALONE" not in env

    state["standalone"] = True
    standalone, env = harness.proxy_environment(runtime, "Calm-Noether", state)
    assert standalone is True
    assert env["AGENTSTACK_PROXY_STANDALONE"] == "1"


def test_resume_state_needs_an_explicit_standalone_flag(tmp_path, monkeypatch):
    child_resume = _load("child_resume", HOOKS / "child_resume.py")
    monkeypatch.setenv("AGENTSTACK_HOME", str(tmp_path / "isolated-home"))
    runtime = tmp_path / "runtime"
    runtime.mkdir(mode=0o700)
    name = "Calm-Noether"
    _private(runtime / "child-agents" / f"{name}.json", json.dumps({
        "agent_id": 73, "agent_name": name, "project_key": "/p",
        "program": "claude-code", "registration_token": "owner-secret",
    }))
    _private(runtime / f"agent_token_{name}", "owner-secret")

    state = child_resume.prepare_active_state(
        runtime, name, project_key="/p", program="claude-code",
        parent_agent="", standalone=None,
    )
    assert "standalone" not in state

    state = child_resume.prepare_active_state(
        runtime, name, project_key="/p", program="claude-code",
        parent_agent="", standalone=False,
    )
    assert state["standalone"] is False

    state = child_resume.prepare_active_state(
        runtime, name, project_key="/p", program="claude-code",
        parent_agent="", standalone=True,
    )
    assert state["standalone"] is True


def test_gemini_standalone_approval_list_is_wider_than_a_childs(tmp_path):
    gemini = _load("gemini_interactive", HOOKS / "gemini_interactive.py")
    assert len(gemini.MAIL_TOOLS) == 12
    assert len(gemini.PARENTLESS_MAIL_TOOLS) == 29
    assert len(gemini.PARENTLESS_MAIL_APPROVED_TOOLS) == 24
    assert set(gemini.MAIL_TOOLS) < set(gemini.PARENTLESS_MAIL_TOOLS)

    base = {"mcpServers": {"orrery-mail": {"command": "x", "args": []}}}
    child = json.loads(json.dumps(base))
    gemini._eager_managed_servers(child, {}, "off")
    assert len(child["mcpServers"]["orrery-mail"]["tools"]) == 12
    wide = json.loads(json.dumps(base))
    gemini._eager_managed_servers(wide, {}, "off", standalone=True)
    assert len(wide["mcpServers"]["orrery-mail"]["tools"]) == 24


def test_persistent_proxy_is_explicitly_parentless(tmp_path, monkeypatch):
    persistent = _load("agentstack_persistent", ROOT / "bin" / "agentstack-persistent")
    assert len(persistent.PARENTLESS_APPROVED_TOOLS) == 24
    assert "retire_agent" not in persistent.PARENTLESS_APPROVED_TOOLS
    assert "macro_contact_handshake" not in persistent.PARENTLESS_APPROVED_TOOLS
    runner = _runner(tmp_path)
    monkeypatch.setenv("AGENTSTACK_MCP_PROXY", str(runner))
    profile = {"name": "Calm-Noether", "provider": "claude-code", "project_key": "/workspace/example"}
    connection = {"mcp_url": "http://127.0.0.1:9/mcp", "mail_env": "", "http_bearer_mode": "disabled"}
    _, env = persistent._proxy_env(profile, connection, tmp_path / "runtime", tmp_path / "token")
    assert env["AGENTSTACK_PROXY_STANDALONE"] == "1"


def test_windows_child_launcher_scrubs_but_never_sets_the_marker():
    text = (ROOT / "scripts/windows/codex_launcher.py").read_text(encoding="utf-8")
    # It is scrubbed from an inherited environment, never written into the
    # child's proxy config: this launcher only starts parented children.
    assert "'AGENTSTACK_PROXY_STANDALONE'," in text
    assert "'AGENTSTACK_PROXY_STANDALONE':" not in text
