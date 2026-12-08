"""The Gemini instruction block follows the Claude/Codex managed-install path."""
from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import subprocess
import sys

import pytest


ROOT = pathlib.Path(__file__).resolve().parents[1]
SETUP = ROOT / "bin" / "agentstack-gemini-setup"
INTERACTIVE = ROOT / "hooks" / "gemini_interactive.py"
PROJECT = "/work/project-a"


def _installed_home(tmp_path: pathlib.Path) -> pathlib.Path:
    """A minimal installed layout holding the files the setup script uses."""
    home = tmp_path / "agentstack"
    (home / "bin" / "lib").mkdir(parents=True)
    (home / "hooks").mkdir()
    shutil.copy2(SETUP, home / "bin" / "agentstack-gemini-setup")
    shutil.copy2(INTERACTIVE, home / "hooks" / "gemini_interactive.py")
    for name in ("child_resume.py", "child_tools.py"):
        shutil.copy2(ROOT / "hooks" / name, home / "hooks" / name)
    for name in ("instruction_blocks.py", "harness_instructions.md",
                 "instruction_templates.json", "instruction_contract.json",
                 "instance_scope.py"):
        shutil.copy2(ROOT / "bin" / "lib" / name, home / "bin" / "lib" / name)
    (home / "codex").mkdir()
    shutil.copy2(ROOT / "codex" / "AGENTS.md", home / "codex" / "AGENTS.md")
    (home / "dashboard").mkdir()
    for path in (ROOT / "dashboard").glob("*.py"):
        shutil.copy2(path, home / "dashboard" / path.name)
    runner = home / "bin" / "agentstack-gemini-mcp"
    runner.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    runner.chmod(0o700)
    return home


def _env(tmp_path: pathlib.Path, home: pathlib.Path) -> dict[str, str]:
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(tmp_path / "userhome"),
        "AGENTSTACK_HOME": str(home),
        "AGENTSTACK_PROJECT_KEY": PROJECT,
        "AGENTSTACK_PYTHON": sys.executable,
    }
    (tmp_path / "userhome").mkdir(exist_ok=True)
    return env


def _run(home: pathlib.Path, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["/bin/bash", str(home / "bin" / "agentstack-gemini-setup"), *args],
        env=env, text=True, capture_output=True, check=False,
    )


def test_setup_writes_the_shared_block_and_keeps_other_servers(tmp_path):
    home = _installed_home(tmp_path)
    env = _env(tmp_path, home)
    config = tmp_path / "userhome" / ".gemini" / "config" / "mcp_config.json"
    config.parent.mkdir(parents=True)
    config.write_bytes(b"")  # the reported 0-byte file
    assert _run(home, env).returncode == 0

    servers = json.loads(config.read_text(encoding="utf-8"))["mcpServers"]
    assert servers["orrery-mail"] == {"command": str(home / "bin" / "agentstack-gemini-mcp"), "args": []}
    # agentstack-gemini-bootstrap gates a parentless launch on this check.
    assert _run(home, env, "--check").returncode == 0
    preview = _run(home, env, "--print-instructions")
    assert preview.returncode == 0 and "managed: agentstack-gemini-setup" in preview.stdout
    target = config.with_name("AGENTS.md")
    block = target.read_text(encoding="utf-8")
    assert "managed: agentstack-gemini-setup" in block
    assert "# Applicability" in block and PROJECT in block
    before = target.read_bytes()
    assert _run(home, env, "--check-instructions").returncode == 0
    assert _run(home, env).returncode == 0
    assert target.read_bytes() == before

    # Cutover: the known project block is replaced, not rejected.
    descriptor = home / "connections" / "local.json"
    descriptor.parent.mkdir(parents=True)
    descriptor.write_text(json.dumps({
        "scope_mode": "instance", "expected_server_instance_id": "fixture-mail",
        "canonical_project_key": PROJECT,
    }), encoding="utf-8")
    assert _run(home, env).returncode == 0
    instance_block = target.read_text(encoding="utf-8")
    assert "# Applicability" in instance_block and PROJECT not in instance_block
    assert _run(home, env, "--check-instructions").returncode == 0

    # Uninstall removes only the managed entry and managed block.
    servers["keep-me"] = {"serverUrl": "https://example.invalid/mcp"}
    config.write_text(json.dumps({"mcpServers": servers, "other": {"preserved": True}}), encoding="utf-8")
    assert _run(home, env, "--uninstall").returncode == 0
    after = json.loads(config.read_text(encoding="utf-8"))
    assert after == {"mcpServers": {"keep-me": {"serverUrl": "https://example.invalid/mcp"}},
                     "other": {"preserved": True}}
    assert "managed: agentstack-gemini-setup" not in target.read_text(encoding="utf-8")


def test_mcp_and_instruction_updates_are_separate(tmp_path):
    home = _installed_home(tmp_path)
    env = _env(tmp_path, home)
    config = tmp_path / "userhome" / ".gemini" / "config" / "mcp_config.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"mcpServers": {"keep-me": {"command": "keep"}}}), encoding="utf-8")
    target = config.with_name("AGENTS.md")
    outside = "User notes\n"
    target.write_text(outside, encoding="utf-8")

    assert _run(home, env, "--mcp").returncode == 0
    assert target.read_text(encoding="utf-8") == outside
    assert json.loads(config.read_text(encoding="utf-8"))["mcpServers"]["orrery-mail"]["command"] == str(
        home / "bin" / "agentstack-gemini-mcp")
    assert _run(home, env, "--check-mcp").returncode == 0
    before = config.read_bytes()

    assert _run(home, env, "--instructions-only", "--assume-yes").returncode == 0
    assert config.read_bytes() == before
    assert target.read_text(encoding="utf-8").startswith(outside)
    assert "managed: agentstack-gemini-setup" in target.read_text(encoding="utf-8")
    # Without --assume-yes a non-interactive instruction update is refused.
    target.write_text(outside, encoding="utf-8")
    refused = _run(home, env, "--instructions-only")
    assert refused.returncode == 1
    assert target.read_text(encoding="utf-8") == outside


def test_setup_refuses_an_unknown_edited_block_but_keeps_mail_configured(tmp_path):
    home = _installed_home(tmp_path)
    env = _env(tmp_path, home)
    config = tmp_path / "userhome" / ".gemini" / "config" / "mcp_config.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"mcpServers": {"keep-me": {"command": "keep"}}}), encoding="utf-8")
    target = config.with_name("AGENTS.md")
    edited = ("<!-- >>> claude-agent-stack (managed: agentstack-gemini-setup) -->\n"
              "hand-written\n<!-- <<< claude-agent-stack -->\n")
    target.write_text(edited, encoding="utf-8")
    result = _run(home, env)
    assert result.returncode == 2
    assert "could not be updated" in result.stderr
    assert target.read_text(encoding="utf-8") == edited
    servers = json.loads(config.read_text(encoding="utf-8"))["mcpServers"]
    assert servers["orrery-mail"]["command"] == str(home / "bin" / "agentstack-gemini-mcp")
    assert servers["keep-me"] == {"command": "keep"}


def test_child_uses_the_global_file_and_writes_no_duplicate_rules(tmp_path):
    home = _installed_home(tmp_path)
    env = _env(tmp_path, home)
    assert _run(home, env).returncode == 0
    global_block = (tmp_path / "userhome" / ".gemini" / "config" / "AGENTS.md").read_text()
    assert "# Applicability" in global_block

    worktree = tmp_path / "worktree"
    worktree.mkdir()
    result = subprocess.run(
        [sys.executable, str(INTERACTIVE), "tool-refusal-rule", str(worktree)],
        cwd=ROOT, env={**env, "AGENTSTACK_HOME": str(ROOT)}, text=True,
        capture_output=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    rules = sorted(path.name for path in (worktree / ".agents" / "rules").iterdir())
    assert rules == ["orrery-tool-refusals.md"]
    for script in ("spawn_gemini_child.sh", "spawn_gemini_preregistered.sh"):
        assert ".agents/rules/orrery-instructions.md" not in (
            ROOT / "hooks" / script).read_text(encoding="utf-8")


def test_install_and_doctor_share_the_gemini_check():
    install = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
    doctor = (ROOT / "scripts" / "doctor.sh").read_text(encoding="utf-8")
    assert "GEMINI_SETUP_APPROVED" not in install
    assert "safe_merge_gemini_mcp" in install
    assert '"$BIN_DIR/agentstack-gemini-setup" --mcp' in install
    assert 'run_managed_setup "Gemini AGENTS.md" "agentstack-gemini-setup" --print-instructions --instructions-only' in install
    assert "agentstack-gemini-setup:--check-instructions" in install
    assert 'check_managed_block "Gemini AGENTS.md" agentstack-gemini-setup --check-instructions' in doctor

INSTALL = ROOT / "scripts" / "install.sh"


def _install_function(name: str) -> str:
    match = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", INSTALL.read_text(encoding="utf-8"),
                      re.DOTALL | re.MULTILINE)
    assert match, name
    return match.group(0)


def _run_gemini_consent(tmp_path, *, check_rc, assume=0, asked=False, approved=False,
                        already=False, answer=None):
    binary = tmp_path / "bin"
    binary.mkdir()
    log = tmp_path / "calls"
    runner = binary / "agentstack-gemini-setup"
    runner.write_text(
        "#!/bin/sh\nprintf '%s\\n' \"$*\" >> \"$SETUP_LOG\"\n"
        "if [ \"$1\" = --check-mcp ]; then exit \"${CHECK_RC:-1}\"; fi\nexit 0\n",
        encoding="utf-8")
    runner.chmod(0o700)
    script = tmp_path / "run.sh"
    script.write_text("\n".join([
        "set -euo pipefail",
        "say() { printf 'say:%s\\n' \"$*\"; }",
        "warn() { printf 'warn:%s\\n' \"$*\" >&2; }",
        "print_gemini_mcp_registration_instructions() { printf 'guide:gemini\\n' >&2; }",
        _install_function("confirm_mcp_merge"),
        _install_function("safe_merge_gemini_mcp"),
        f"GEMINI_MCP_CONFIG={str(tmp_path / 'gemini/config/mcp_config.json')!r}",
        f"BIN_DIR={str(binary)!r}",
        "DRY_RUN=false; TIER=tier1; AGENTSTACK_RUNTIME_MODE=legacy",
        f"ASSUME_YES={assume}",
        f"CLAUDE_MCP_ALREADY_CONFIGURED={'true' if already else 'false'}",
        f"CLAUDE_MCP_ASKED={'true' if asked else 'false'}",
        f"CLAUDE_MCP_APPROVED={'true' if approved else 'false'}",
        "safe_merge_gemini_mcp",
    ]) + "\n", encoding="utf-8")
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "SETUP_LOG": str(log),
           "CHECK_RC": str(check_rc)}
    if answer is None:
        result = subprocess.run(["/bin/bash", str(script)], stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, env=env, timeout=10)
        return result, log
    import pty
    master, slave = pty.openpty()
    process = subprocess.Popen(["/bin/bash", str(script)], stdin=slave,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, env=env)
    os.close(slave)
    os.write(master, (answer + "\n").encode())
    stdout, stderr = process.communicate(timeout=10)
    os.close(master)
    return subprocess.CompletedProcess(process.args, process.returncode, stdout, stderr), log


def _gemini_calls(log: pathlib.Path) -> list[str]:
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def test_new_gemini_is_not_written_without_consent_noninteractive(tmp_path):
    result, log = _run_gemini_consent(tmp_path, check_rc=1, asked=True, approved=False)
    assert result.returncode == 0
    assert not any(call == "--mcp" for call in _gemini_calls(log))
    assert not (tmp_path / "gemini/config/mcp_config.json").exists()
    assert "guide:gemini" in result.stderr


def test_new_gemini_reuses_the_single_new_install_answer(tmp_path):
    result, log = _run_gemini_consent(tmp_path, check_rc=1, asked=True, approved=True)
    assert result.returncode == 0
    assert "--mcp" in _gemini_calls(log)


def test_configured_gemini_updates_without_a_prompt(tmp_path):
    result, log = _run_gemini_consent(tmp_path, check_rc=0)
    assert result.returncode == 0
    assert "--mcp" in _gemini_calls(log)


def test_gemini_own_prompt_no_leaves_it_unwritten(tmp_path):
    result, log = _run_gemini_consent(tmp_path, check_rc=1, already=True, answer="no")
    assert result.returncode == 0
    assert "--mcp" not in _gemini_calls(log)
    assert not (tmp_path / "gemini/config/mcp_config.json").exists()


def test_gemini_own_prompt_yes_writes_it(tmp_path):
    result, log = _run_gemini_consent(tmp_path, check_rc=1, already=True, answer="yes")
    assert result.returncode == 0
    assert "--mcp" in _gemini_calls(log)


def test_gemini_assume_yes_applies_when_claude_was_configured(tmp_path):
    result, log = _run_gemini_consent(tmp_path, check_rc=1, assume=1, already=True)
    assert result.returncode == 0
    assert "--mcp" in _gemini_calls(log)
