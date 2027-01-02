"""The Gemini instruction block follows the Claude/Codex managed-install path."""
from __future__ import annotations

import json
import os
import pathlib
import re
import shlex
import shutil
import subprocess
import sys

import pytest

from service_teardown import TEST_LABEL_PREFIX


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
        "AGENTSTACK_LABEL_PREFIX": TEST_LABEL_PREFIX,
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
    assert before.count(b"`send_sticker`") == 1
    assert b"`send_sticker` once (non-sensitive)" in before
    # The wording released before the acknowledge line is updated in place.
    rule = b"When starting a task from Mail, call `acknowledge_message` once.\n\n"

    def before_the_rule(block):
        assert block.count(rule) == 1
        return block.replace(rule, b"").replace(
            " — act on it directly.".encode(),
            " — the whole message is there.\n  Act on it directly; a fetch is wasted.".encode())
    import runpy
    before_titles = runpy.run_path(str(ROOT / "bin/lib/instruction_blocks.py"))["before_task_titles"]
    prior = before_titles(before)
    assert prior != before
    target.write_bytes(prior)
    assert _run(home, env).returncode == 0
    assert target.read_bytes() == before
    earlier = before_the_rule(prior)
    target.write_bytes(earlier)
    assert _run(home, env).returncode == 0
    assert target.read_bytes() == before
    # The wording released before the `orrery-find` line is updated in place.
    line = b'Find past conversations: `"' + str(home).encode() + b'/bin/orrery-find" WORD`.\n\n'
    assert before.count(line) == 1
    earlier = (earlier.replace(line, b'').replace(b'change a file the person', b'change a file or image the person')
               .replace(b'loads\nnothing into your context.', b'does not\nread the file into your context.'))
    target.write_bytes(earlier)
    assert _run(home, env).returncode == 0
    assert target.read_bytes() == before
    prefix = earlier.replace(b'## Reading Notifications\n\n', b'## Reading Notifications\n\nA mail notification injected into your session comes in three shapes. Read\nthe shape before deciding whether to call `fetch_inbox`:\n\n')
    for prior in (b"", b'Decisions/actions require chat. Try available `send_sticker` (non-sensitive). Continue on failure.\n\n'):
        old = prefix[:prefix.index(b"## Asking the user")] + prior + prefix[prefix.index(b"## Showing Files"):]
        target.write_bytes(old)
        assert _run(home, env).returncode == 0
        assert target.read_bytes() == before
    # Both released wordings are updated in place.
    section = earlier[earlier.index(b"## Asking the user"):earlier.index(b"## Showing Files")]
    assert b'/bin/agentstack-sticker" --request-id=ID --question="TEXT"' in section
    for released in (b"When asking the user to choose or act, call `send_sticker` once if available "
                     b"(non-sensitive summary only). Always ask in chat, even on failure.",
                     b"For user decisions or actions, call `send_sticker` once if available "
                     b"(non-sensitive summary only). Always ask in chat, even on failure. "
                     b"Answered elsewhere? Reuse `request_id` with `close=true`."):
        target.write_bytes(earlier.replace(section, b"## Asking the user\n\n" + released + b"\n\n"))
        assert _run(home, env).returncode == 0
        assert target.read_bytes() == before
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
    target.write_bytes(before_the_rule(before_titles(instance_block.encode())))
    assert _run(home, env).returncode == 0
    assert target.read_text(encoding="utf-8") == instance_block

    # Uninstall removes only the managed entry and managed block.
    servers["keep-me"] = {"serverUrl": "https://example.invalid/mcp"}
    config.write_text(json.dumps({"mcpServers": servers, "other": {"preserved": True}}), encoding="utf-8")
    assert _run(home, env, "--uninstall").returncode == 0
    after = json.loads(config.read_text(encoding="utf-8"))
    assert after == {"mcpServers": {"keep-me": {"serverUrl": "https://example.invalid/mcp"}},
                     "other": {"preserved": True}}
    assert "managed: agentstack-gemini-setup" not in target.read_text(encoding="utf-8")


def test_check_mcp_rejects_missing_empty_and_foreign_entries(tmp_path):
    home = _installed_home(tmp_path)
    env = _env(tmp_path, home)
    config = tmp_path / "userhome" / ".gemini" / "config" / "mcp_config.json"
    assert _run(home, env, "--check-mcp").returncode != 0

    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")
    assert _run(home, env, "--check-mcp").returncode != 0

    config.write_text(json.dumps({"mcpServers": {"orrery-mail": {
        "serverUrl": "https://other.invalid/mcp",
        "headers": {"Authorization": "Bearer other"},
    }}}), encoding="utf-8")
    assert _run(home, env, "--check-mcp").returncode != 0

    config.write_text(json.dumps({"mcpServers": {"orrery-mail": {
        "command": str(home / "bin" / "agentstack-gemini-mcp"), "args": []}}}), encoding="utf-8")
    assert _run(home, env, "--check-mcp").returncode == 0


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


def test_print_entry_keeps_other_servers_secret_values_out_of_the_output(tmp_path):
    home = _installed_home(tmp_path)
    env = _env(tmp_path, home)
    config = tmp_path / "userhome" / ".gemini" / "config" / "mcp_config.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"mcpServers": {
        "orrery-mail": {"serverUrl": "https://old.invalid/mcp",
                        "headers": {"Authorization": "Bearer secret-old-mail"}},
        "github": {"env": {"GITHUB_TOKEN": "secret-github-value"}},
        "remote": {"headers": {"Authorization": "Bearer secret-remote-value"}},
    }}), encoding="utf-8")
    result = _run(home, env, "--print-entry")
    assert result.returncode == 0, result.stderr
    assert "secret-github-value" not in result.stdout
    assert "secret-remote-value" not in result.stdout
    assert "secret-old-mail" not in result.stdout
    rendered = json.loads(result.stdout)
    assert "github" in rendered["keptServers"] and "remote" in rendered["keptServers"]
    assert rendered["mcpServers"]["orrery-mail"] == {
        "command": str(home / "bin" / "agentstack-gemini-mcp"), "args": []}
    assert rendered["replacesExisting"] is True


def test_uninstall_leaves_another_installs_entry_guard_and_block(tmp_path):
    home = _installed_home(tmp_path)
    env = _env(tmp_path, home)
    config = tmp_path / "userhome" / ".gemini" / "config" / "mcp_config.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"mcpServers": {
        "orrery-mail": {"command": "/other/bin/agentstack-gemini-mcp", "args": []},
    }}), encoding="utf-8")
    hooks = config.with_name("hooks.json")
    hooks.write_text(json.dumps({
        "orrery-user-guard": {
            "PreToolUse": [{"hooks": [{"command": "/other/hooks/gemini_interactive.py user-guard"}]}],
        },
        "orrery-reader": {"SessionStart": [{"type": "command",
                                           "command": "/other/dashboard/agy_history.py hook",
                                           "timeout": 2}]},
        "orrery-decode-reader": {"SessionStart": [{"type": "command",
                                                   "command": "/other/dashboard/agy_history.py decode-hook reader SessionStart",
                                                   "timeout": 2}]},
    }), encoding="utf-8")
    agents = config.with_name("AGENTS.md")
    agents.write_text("<!-- >>> claude-agent-stack (managed: agentstack-gemini-setup) -->\n"
                      "other install\n<!-- <<< claude-agent-stack -->\n", encoding="utf-8")
    before = (config.read_bytes(), hooks.read_bytes(), agents.read_bytes())
    result = _run(home, env, "--uninstall")
    assert result.returncode == 0, result.stderr
    assert (config.read_bytes(), hooks.read_bytes(), agents.read_bytes()) == before
    assert "belongs to another install" in result.stdout
    assert "no managed" not in result.stdout


def test_unchanged_config_adds_no_backup(tmp_path):
    home = _installed_home(tmp_path)
    env = _env(tmp_path, home)
    config = tmp_path / "userhome" / ".gemini" / "config" / "mcp_config.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"mcpServers": {"keep-me": {"command": "keep"}}}), encoding="utf-8")
    assert _run(home, env, "--mcp").returncode == 0
    before = config.read_bytes()
    backups = set(config.parent.glob("mcp_config.json.bak.*"))
    assert _run(home, env, "--mcp").returncode == 0
    assert config.read_bytes() == before
    assert set(config.parent.glob("mcp_config.json.bak.*")) == backups


def test_uninstall_without_a_config_does_not_create_one(tmp_path):
    home = _installed_home(tmp_path)
    env = _env(tmp_path, home)
    target = tmp_path / "userhome" / ".gemini" / "config" / "mcp_config.json"
    assert _run(home, env, "--uninstall").returncode == 0
    assert not target.exists()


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
        cwd=ROOT, env={**env, "AGENTSTACK_HOME": str(ROOT),
                        "AGENTSTACK_LABEL_PREFIX": TEST_LABEL_PREFIX}, text=True,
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
    assert '"$setup" --print-entry' in install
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
                        already=False, answer=None, mcp_rc=0):
    binary = tmp_path / "bin"
    binary.mkdir()
    log = tmp_path / "calls"
    env_log = tmp_path / "env-calls"
    runner = binary / "agentstack-gemini-setup"
    runner.write_text(
        "#!/bin/sh\nprintf '%s\\n' \"$*\" >> \"$SETUP_LOG\"\n"
        "printf '%s|%s\\n' \"${AGENTSTACK_HOME:-}\" \"${AGENTSTACK_PYTHON:-}\" >> \"$ENV_LOG\"\n"
        "if [ \"$1\" = --check-mcp ]; then exit \"${CHECK_RC:-1}\"; fi\n"
        "if [ \"$1\" = --mcp ]; then exit \"${MCP_RC:-0}\"; fi\nexit 0\n",
        encoding="utf-8")
    runner.chmod(0o700)
    script = tmp_path / "run.sh"
    script.write_text("\n".join([
        "set -euo pipefail",
        "say() { printf 'say:%s\\n' \"$*\"; }",
        "warn() { printf 'warn:%s\\n' \"$*\" >&2; }",
        "print_gemini_mcp_registration_instructions() { printf 'guide:gemini\\n' >&2; }",
        "print_gemini_mcp_preview() { :; }",
        _install_function("confirm_mcp_merge"),
        _install_function("safe_merge_gemini_mcp"),
        f"GEMINI_MCP_CONFIG={str(tmp_path / 'gemini/config/mcp_config.json')!r}",
        f"GEMINI_HOOKS={str(tmp_path / 'gemini/config/hooks.json')!r}",
        f"BIN_DIR={str(binary)!r}",
        f"INSTALL_DIR={str(tmp_path / 'install')!r}",
        f"PYTHON_BIN={sys.executable!r}",
        "DRY_RUN=false; TIER=tier1; AGENTSTACK_RUNTIME_MODE=legacy",
        f"ASSUME_YES={assume}",
        f"CLAUDE_MCP_ALREADY_CONFIGURED={'true' if already else 'false'}",
        f"CLAUDE_MCP_ASKED={'true' if asked else 'false'}",
        f"CLAUDE_MCP_APPROVED={'true' if approved else 'false'}",
        "safe_merge_gemini_mcp",
    ]) + "\n", encoding="utf-8")
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "SETUP_LOG": str(log),
           "ENV_LOG": str(env_log), "CHECK_RC": str(check_rc), "MCP_RC": str(mcp_rc)}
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


def _run_pty(script: pathlib.Path, env: dict[str, str], answer: str):
    import pty
    master, slave = pty.openpty()
    process = subprocess.Popen(["/bin/bash", str(script)], stdin=slave,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, env=env)
    os.close(slave)
    os.write(master, (answer + "\n").encode())
    stdout, stderr = process.communicate(timeout=10)
    os.close(master)
    return subprocess.CompletedProcess(process.args, process.returncode, stdout, stderr)


def _run_report(tmp_path, *, mcp_rc):
    binary = tmp_path / "bin"
    binary.mkdir()
    for name in ("agentstack-codex-setup", "agentstack-claude-setup"):
        path = binary / name
        path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        path.chmod(0o700)
    gemini = binary / "agentstack-gemini-setup"
    gemini.write_text(
        "#!/bin/sh\nif [ \"$1\" = --check-mcp ]; then exit \"$MCP_RC\"; fi\n"
        "echo 'warn: Gemini AGENTS.md managed block differs'; exit 1\n", encoding="utf-8")
    gemini.chmod(0o700)
    script = tmp_path / "run.sh"
    script.write_text("\n".join([
        "set -euo pipefail",
        "say() { printf 'say:%s\\n' \"$*\"; }",
        _install_function("gemini_in_use"),
        _install_function("report_managed_instructions"),
        f"BIN_DIR={str(binary)!r}",
        f"INSTALL_DIR={str(tmp_path / 'install')!r}",
        f"PYTHON_BIN={sys.executable!r}",
        "PROJECT_KEY=/work/project-a",
        "report_managed_instructions",
    ]) + "\n", encoding="utf-8")
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "MCP_RC": str(mcp_rc)}
    return subprocess.run(["/bin/bash", str(script)], env=env, text=True,
                          capture_output=True, check=False)


def test_report_does_not_warn_about_gemini_when_it_is_not_configured(tmp_path):
    result = _run_report(tmp_path, mcp_rc=1)
    assert result.returncode == 0
    assert "Gemini" not in result.stdout
    assert "Managed instructions: current" in result.stdout


def test_report_includes_gemini_when_its_mcp_is_configured(tmp_path):
    result = _run_report(tmp_path, mcp_rc=0)
    assert result.returncode == 0
    assert "Gemini AGENTS.md" in result.stdout
    assert "managed instructions differ" in result.stdout


def _run_history_configure(tmp_path, home, hooks, mode):
    code = """
import json, pathlib, runpy, sys
home, target, mode = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), sys.argv[3]
sys.path.insert(0, str(home / 'dashboard'))
module = runpy.run_path(str(home / 'dashboard/agy_history.py'))
module['configure'](target, mode)
"""
    return subprocess.run([sys.executable, "-c", code, str(home), str(hooks), mode],
                          text=True, capture_output=True, check=False)


def test_setup_replaces_this_installs_stale_reader_hooks(tmp_path):
    home = _installed_home(tmp_path)
    env = _env(tmp_path, home)
    hooks = tmp_path / "userhome" / ".gemini" / "config" / "hooks.json"
    hooks.parent.mkdir(parents=True)
    stale = f"{sys.executable} {shlex.quote(str(home / 'dashboard/agy_history.py'))} hook"
    hooks.write_text(json.dumps({"orrery-reader": {
        "SessionStart": [{"type": "command", "command": stale, "timeout": 1}],
    }}), encoding="utf-8")
    result = _run(home, env)
    assert result.returncode == 0, result.stderr
    installed = json.loads(hooks.read_text(encoding="utf-8"))["orrery-reader"]
    assert installed["SessionStart"][0]["timeout"] == 2


def test_reader_hooks_from_this_install_are_replaced(tmp_path):
    home = _installed_home(tmp_path)
    hooks = tmp_path / "userhome" / ".gemini" / "config" / "hooks.json"
    hooks.parent.mkdir(parents=True)
    script = f"{sys.executable} {shlex.quote(str(home / 'dashboard/agy_history.py'))} hook"
    reader = {event: [{"type": "command", "command": script, "timeout": 1}]
              for event in ("SessionStart", "PreInvocation")}
    decode_script = f"{sys.executable} {shlex.quote(str(home / 'dashboard/agy_history.py'))} decode-hook reader SessionStart"
    decode = {"SessionStart": [{"type": "command", "command": decode_script, "timeout": 1}]}
    hooks.write_text(json.dumps({"orrery-reader": reader, "orrery-decode-reader": decode}),
                     encoding="utf-8")
    result = _run_history_configure(tmp_path, home, hooks, "install")
    assert result.returncode == 0, result.stderr
    installed = json.loads(hooks.read_text(encoding="utf-8"))
    assert installed["orrery-reader"]["SessionStart"][0]["timeout"] == 2


def test_reader_hooks_from_another_install_are_left_on_uninstall(tmp_path):
    home = _installed_home(tmp_path)
    hooks = tmp_path / "userhome" / ".gemini" / "config" / "hooks.json"
    hooks.parent.mkdir(parents=True)
    foreign = {"SessionStart": [{"type": "command",
                                  "command": "/other/dashboard/agy_history.py hook", "timeout": 2}]}
    hooks.write_text(json.dumps({"orrery-reader": foreign,
                                 "orrery-decode-reader": foreign}), encoding="utf-8")
    before = hooks.read_bytes()
    result = _run_history_configure(tmp_path, home, hooks, "uninstall")
    assert result.returncode == 0, result.stderr
    assert hooks.read_bytes() == before


def test_gemini_prompt_previews_the_entry_and_names_both_paths(tmp_path):
    binary = tmp_path / "bin"
    binary.mkdir()
    setup = binary / "agentstack-gemini-setup"
    setup.write_text("#!/bin/sh\nprintf '%s\\n' '{\"mcpServers\":{\"orrery-mail\":{\"command\":\"x\"}}}'\n",
                     encoding="utf-8")
    setup.chmod(0o700)
    hooks = tmp_path / "hooks.json"
    hooks.write_text(json.dumps({"orrery-user-guard": {}}), encoding="utf-8")
    claude = tmp_path / "claude.json"
    gemini = tmp_path / "gemini" / "mcp_config.json"
    script = tmp_path / "run.sh"
    script.write_text("\n".join([
        "set -euo pipefail",
        "warn() { printf 'warn:%s\\n' \"$*\" >&2; }",
        "print_gemini_mcp_registration_instructions() { :; }",
        _install_function("print_gemini_mcp_preview"),
        _install_function("confirm_mcp_merge"),
        f"BIN_DIR={str(binary)!r}",
        f"INSTALL_DIR={str(tmp_path / 'install')!r}",
        f"PYTHON_BIN={sys.executable!r}",
        f"GEMINI_HOOKS={str(hooks)!r}",
        "ASSUME_YES=0",
        f'confirm_mcp_merge "Claude and Gemini" "{claude} and {gemini}" print_gemini_mcp_registration_instructions print_gemini_mcp_preview',
    ]) + "\n", encoding="utf-8")
    result = _run_pty(script, {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)}, "no")
    assert result.returncode != 0
    assert '"orrery-mail"' in result.stderr
    assert "Gemini hooks groups: orrery-user-guard" in result.stderr
    assert str(claude) in result.stderr and str(gemini) in result.stderr


def test_old_user_guard_from_this_install_is_replaced(tmp_path):
    home = _installed_home(tmp_path)
    env = _env(tmp_path, home)
    descriptor = home / "connections" / "local.json"
    descriptor.parent.mkdir(parents=True)
    descriptor.write_text(json.dumps({"scope_mode": "instance",
                                      "expected_server_instance_id": "fixture-mail",
                                      "canonical_project_key": PROJECT}))
    hooks = tmp_path / "userhome" / ".gemini" / "config" / "hooks.json"
    hooks.parent.mkdir(parents=True)
    build = """
import json, pathlib, runpy, sys
home, target = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
sys.path.insert(0, str(home / 'hooks'))
module = runpy.run_path(str(home / 'hooks/gemini_interactive.py'))
data = module['_guard_events'](sys.executable, user=True, post=True)
data['PreToolUse'][0]['hooks'][0]['timeout'] = 1
target.write_text(json.dumps({'orrery-user-guard': data}), encoding='utf-8')
"""
    built = subprocess.run([sys.executable, "-c", build, str(home), str(hooks)],
                           env=env, text=True, capture_output=True, check=False)
    assert built.returncode == 0, built.stderr
    result = subprocess.run(
        [sys.executable, str(home / "hooks" / "gemini_interactive.py"),
         "configure-user-hooks-only", "install", str(hooks)],
        env=env, text=True, capture_output=True, check=False)
    assert result.returncode == 0, result.stderr
    installed = json.loads(hooks.read_text(encoding="utf-8"))["orrery-user-guard"]
    assert installed["PreToolUse"][0]["hooks"][0]["timeout"] == 12


def test_gemini_calls_pass_the_install_home_and_python(tmp_path):
    result, _ = _run_gemini_consent(tmp_path, check_rc=1, asked=True, approved=True)
    assert result.returncode == 0
    lines = (tmp_path / "env-calls").read_text(encoding="utf-8").splitlines()
    assert lines == [f"{tmp_path / 'install'}|{sys.executable}"] * len(lines)
    assert any(call == "--mcp" for call in _gemini_calls(tmp_path / "calls"))


def test_gemini_step_failure_does_not_abort_install(tmp_path):
    script = tmp_path / "run.sh"
    script.write_text("\n".join([
        "set -euo pipefail",
        "warn() { printf 'warn:%s\\n' \"$*\"; }",
        "safe_merge_gemini_mcp() { return 1; }",
        "run_managed_setup() { return 2; }",
        "AGENTSTACK_RUNTIME_MODE=legacy",
        "BIN_DIR=/bin",
        _install_function("configure_gemini_after_provider"),
        "configure_gemini_after_provider",
    ]) + "\n", encoding="utf-8")
    result = subprocess.run(["/bin/bash", str(script)], capture_output=True, text=True,
                            env={"PATH": "/usr/bin:/bin"}, timeout=10)
    assert result.returncode == 0
    assert "Gemini Mail MCP setup failed; install continues" in result.stdout
    assert "Gemini AGENTS.md setup failed; install continues" in result.stdout


def test_failed_first_time_mcp_write_is_not_reported_as_success(tmp_path):
    result, _ = _run_gemini_consent(tmp_path, check_rc=1, assume=1, mcp_rc=2)
    assert result.returncode != 0
    assert "assume-yes: registered" not in result.stdout


def test_managed_setup_failure_is_not_reported_as_applied(tmp_path):
    binary = tmp_path / "bin"
    binary.mkdir()
    runner = binary / "agentstack-gemini-setup"
    runner.write_text("#!/bin/sh\nif [ \"$1\" = --print-instructions ]; then exit 0; fi\nexit 2\n",
                      encoding="utf-8")
    runner.chmod(0o700)
    script = tmp_path / "run.sh"
    script.write_text("\n".join([
        "set -euo pipefail",
        "say() { printf 'say:%s\\n' \"$*\"; }",
        "warn() { printf 'warn:%s\\n' \"$*\" >&2; }",
        _install_function("run_managed_setup"),
        f"BIN_DIR={str(binary)!r}",
        f"INSTALL_DIR={str(tmp_path / 'install')!r}",
        f"REPO_ROOT={str(ROOT)!r}",
        "PYTHON_BIN=/usr/bin/python3",
        "ASSUME_YES=1",
        "DRY_RUN=false",
        "PROJECT_KEY=/work/project-a",
        "run_managed_setup 'Gemini AGENTS.md' agentstack-gemini-setup --print-instructions --instructions-only",
    ]) + "\n", encoding="utf-8")
    result = subprocess.run(["/bin/bash", str(script)], env={"PATH": "/usr/bin:/bin"},
                            text=True, capture_output=True, check=False, timeout=10)
    assert result.returncode != 0
    assert "applied Gemini AGENTS.md managed setup" not in result.stdout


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

def _run_core_uninstall(tmp_path, *, present):
    install = tmp_path / "install"
    binary = install / "bin"
    binary.mkdir(parents=True)
    setup = binary / "agentstack-gemini-setup"
    setup.write_text("#!/bin/sh\nprintf '%s\\n' \"$*\" >> \"$UNINSTALL_LOG\"\nexit 0\n",
                     encoding="utf-8")
    setup.chmod(0o700)
    config = tmp_path / "home" / ".gemini" / "config"
    config.mkdir(parents=True)
    if present:
        (config / "mcp_config.json").write_text(
            json.dumps({"mcpServers": {"orrery-mail": {"command": "x"}}}), encoding="utf-8")
    (install / "install-state.json").write_text(json.dumps({
        "install_dir": str(install), "owned_files": [], "services": [],
        "owned_dirs": [], "retained_paths": [], "purge_paths": [],
        "instruction_receipts": [],
    }), encoding="utf-8")
    log = tmp_path / "uninstall.log"
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path / "home"),
           "AGENTSTACK_HOME": str(install), "UNINSTALL_LOG": str(log),
           "AGENTSTACK_LABEL_PREFIX": TEST_LABEL_PREFIX}
    result = subprocess.run(["/bin/bash", str(ROOT / "scripts" / "uninstall.sh"),
                             "--install-dir", str(install)],
                            env=env, text=True, capture_output=True, check=False)
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return result, calls


def test_core_uninstall_runs_the_gemini_cleanup_before_removing_files(tmp_path):
    result, calls = _run_core_uninstall(tmp_path, present=True)
    assert result.returncode == 0, result.stderr
    assert calls == ["--uninstall"]


def test_core_uninstall_does_not_run_gemini_cleanup_when_absent(tmp_path):
    result, calls = _run_core_uninstall(tmp_path, present=False)
    assert result.returncode == 0, result.stderr
    assert calls == []


def test_gemini_plan_is_readonly_and_apply_creates_new_file_without_touching_mcp(tmp_path):
    home = _installed_home(tmp_path)
    env = _env(tmp_path, home)
    userhome = tmp_path / "userhome"
    target = userhome / ".gemini" / "config" / "AGENTS.md"
    mcp = target.with_name("mcp_config.json")
    hooks = target.with_name("hooks.json")

    planned = _run(home, env, "--plan", "--json")
    assert planned.returncode == 0, planned.stderr
    assert not target.exists() and not mcp.exists() and not hooks.exists()

    doc = json.loads(planned.stdout)
    assert doc["schema_version"] == 2
    assert doc["action"] == "plan"
    assert doc["provider"] == "gemini"
    assert doc["target_path"] == str(target)
    assert re.fullmatch(r"[0-9a-f]{64}", doc["plan_id"])
    assert doc["apply_argv"] == [
        str(home / "bin" / "agentstack-gemini-setup"),
        "--apply",
        "--plan-id",
        doc["plan_id"],
    ]
    assert doc["findings"][0]["kind"] == "missing"

    applied = _run(home, env, "--apply", "--plan-id", doc["plan_id"], "--json")
    assert applied.returncode == 0, applied.stdout + applied.stderr
    applied_doc = json.loads(applied.stdout)
    assert applied_doc["stage"] == "complete"
    assert applied_doc["findings"][0]["kind"] == "current"
    assert target.is_file() and "managed: agentstack-gemini-setup" in target.read_text(encoding="utf-8")
    assert not mcp.exists() and not hooks.exists()


def test_gemini_plan_apply_enforces_cas_and_consent_on_existing_file(tmp_path):
    import runpy

    home = _installed_home(tmp_path)
    env = _env(tmp_path, home)
    target = tmp_path / "userhome" / ".gemini" / "config" / "AGENTS.md"
    target.parent.mkdir(parents=True)
    renderer = runpy.run_path(str(home / "bin" / "lib" / "instruction_blocks.py"))
    catalog = json.loads((home / "bin" / "lib" / "instruction_templates.json").read_bytes())
    old_codex = next(
        item for item in catalog
        if item["provider"] == "codex"
        and item.get("renderer_id") == "literal-v3"
        and isinstance(item.get("template"), str)
    )
    old_block = renderer["render"](
        "gemini", old_codex["template"].encode(), str(home), PROJECT,
    ).decode("utf-8")
    prefix, suffix = "# personal header\n", "\n# personal footer\n"
    initial = prefix + old_block + suffix
    target.write_text(initial, encoding="utf-8")

    # --check-instructions reports a runnable 1-line command even when differing.
    checked = _run(home, env, "--check-instructions")
    assert checked.returncode == 1
    assert "--instructions-only" in checked.stdout
    checked_json = _run(home, env, "--check-instructions", "--json")
    assert checked_json.returncode == 1
    assert json.loads(checked_json.stdout)["findings"][0]["kind"] == "legacy"

    planned = _run(home, env, "--plan", "--json")
    assert planned.returncode == 0, planned.stderr
    plan_doc = json.loads(planned.stdout)
    assert plan_doc["findings"][0]["kind"] == "legacy"
    plan_id = plan_doc["plan_id"]

    # Non-interactive --apply without --assume-yes refuses before touching existing file.
    no_consent = _run(home, env, "--apply", "--plan-id", plan_id, "--json")
    assert no_consent.returncode == 2
    assert json.loads(no_consent.stdout)["reason"] == "ARGUMENTS_INVALID"
    assert target.read_text(encoding="utf-8") == initial

    # Wrong plan_id is rejected even with --assume-yes.
    wrong = _run(home, env, "--apply", "--plan-id", "0" * 64, "--assume-yes", "--json")
    assert wrong.returncode == 2
    assert json.loads(wrong.stdout)["reason"] == "INSTRUCTION_PLAN_CHANGED"
    assert target.read_text(encoding="utf-8") == initial

    # Concurrent file modification invalidates the old plan_id.
    edited = initial + "# concurrent note\n"
    target.write_text(edited, encoding="utf-8")
    stale = _run(home, env, "--apply", "--plan-id", plan_id, "--assume-yes", "--json")
    assert stale.returncode == 2
    assert json.loads(stale.stdout)["reason"] == "INSTRUCTION_PLAN_CHANGED"
    assert target.read_text(encoding="utf-8") == edited

    # Re-plan and confirm via interactive terminal or explicit --assume-yes.
    fresh_plan = json.loads(_run(home, env, "--plan", "--json").stdout)
    fresh_id = fresh_plan["plan_id"]

    script = tmp_path / "pty_apply.sh"
    script.write_text(
        f"exec /bin/bash {shlex.quote(str(home / 'bin' / 'agentstack-gemini-setup'))} "
        f"--apply --plan-id {shlex.quote(fresh_id)}\n",
        encoding="utf-8",
    )
    declined = _run_pty(script, env, "no")
    assert declined.returncode == 1
    assert target.read_text(encoding="utf-8") == edited

    accepted = _run_pty(script, env, "yes")
    assert accepted.returncode == 0, accepted.stderr
    updated = target.read_text(encoding="utf-8")
    assert updated.startswith(prefix)
    assert suffix + "# concurrent note\n" in updated
    assert _run(home, env, "--check-instructions").returncode == 0


def test_gemini_plan_refuses_unknown_edited_and_malformed_blocks(tmp_path):
    home = _installed_home(tmp_path)
    env = _env(tmp_path, home)
    target = tmp_path / "userhome" / ".gemini" / "config" / "AGENTS.md"
    target.parent.mkdir(parents=True)

    edited = ("<!-- >>> claude-agent-stack (managed: agentstack-gemini-setup) -->\n"
              "hand-written\n<!-- <<< claude-agent-stack -->\n")
    target.write_text(edited, encoding="utf-8")
    res = _run(home, env, "--plan", "--json")
    assert res.returncode == 2
    assert json.loads(res.stdout)["reason"] == "INSTRUCTION_PLAN_CHANGED"
    assert target.read_text(encoding="utf-8") == edited

    malformed = "<!-- >>> claude-agent-stack (managed: agentstack-gemini-setup) -->\nunclosed\n"
    target.write_text(malformed, encoding="utf-8")
    res = _run(home, env, "--plan", "--json")
    assert res.returncode == 2
    assert json.loads(res.stdout)["reason"] == "INSTRUCTION_DETECTION_UNKNOWN"


def test_gemini_explicit_project_key_wins_over_env_sh(tmp_path):
    home = _installed_home(tmp_path)
    (home / "env.sh").write_text("export AGENTSTACK_PROJECT_KEY=/work/old-project\n", encoding="utf-8")
    env = _env(tmp_path, home)
    res = _run(home, env, "--print-instructions")
    assert res.returncode == 0, res.stderr
    assert PROJECT in res.stdout and "/work/old-project" not in res.stdout


def test_report_lists_pending_harnesses_and_next_command_when_instructions_differ(tmp_path):
    result = _run_report(tmp_path, mcp_rc=0)
    assert result.returncode == 0
    assert "Pending instruction updates (Gemini;" in result.stdout
    assert "agentstack-gemini-setup --instructions-only" in result.stdout
    assert "--plan --json" in result.stdout and "--apply --plan-id" in result.stdout
    assert "Without a terminal" in result.stdout and "--apply --assume-yes --plan-id" in result.stdout


def _legacy_gemini_file(tmp_path, home):
    import runpy

    target = tmp_path / "userhome" / ".gemini" / "config" / "AGENTS.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    renderer = runpy.run_path(str(home / "bin" / "lib" / "instruction_blocks.py"))
    catalog = json.loads((home / "bin" / "lib" / "instruction_templates.json").read_bytes())
    old_codex = next(
        item for item in catalog
        if item["provider"] == "codex"
        and item.get("renderer_id") == "literal-v3"
        and isinstance(item.get("template"), str)
    )
    old_block = renderer["render"](
        "gemini", old_codex["template"].encode(), str(home), PROJECT,
    ).decode("utf-8")
    initial = "# personal header\n" + old_block + "\n# personal footer\n"
    target.write_text(initial, encoding="utf-8")
    return target, initial


@pytest.mark.parametrize("race", ["content", "symlink", "template"])
def test_gemini_apply_refuses_changes_made_while_waiting_for_confirmation(tmp_path, race):
    import pty
    import select
    import time

    home = _installed_home(tmp_path)
    env = _env(tmp_path, home)
    target, initial = _legacy_gemini_file(tmp_path, home)
    plan_id = json.loads(_run(home, env, "--plan", "--json").stdout)["plan_id"]

    other = tmp_path / "userhome" / "other.md"
    other.write_text("keep unrelated file untouched\n", encoding="utf-8")

    master, slave = pty.openpty()
    process = subprocess.Popen(
        ["/bin/bash", str(home / "bin" / "agentstack-gemini-setup"),
         "--apply", "--plan-id", plan_id],
        stdin=slave, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
    )
    os.close(slave)
    seen = b""
    deadline = time.monotonic() + 10
    while b"Type yes to continue:" not in seen and time.monotonic() < deadline:
        ready, _, _ = select.select([process.stderr], [], [], 0.2)
        if ready:
            seen += os.read(process.stderr.fileno(), 4096)
    assert b"Type yes to continue:" in seen, seen

    if race == "content":
        target.write_text(initial + "# edited while waiting\n", encoding="utf-8")
    elif race == "symlink":
        target.unlink()
        target.symlink_to(other)
    else:
        template = home / "codex" / "AGENTS.md"
        template.write_text(template.read_text(encoding="utf-8") + "\n# template changed\n",
                            encoding="utf-8")

    os.write(master, b"yes\n")
    stdout, stderr = process.communicate(timeout=10)
    os.close(master)
    combined = (seen + stderr + stdout).decode("utf-8", errors="replace")
    assert process.returncode == 2
    assert "INSTRUCTION_PLAN_CHANGED" in combined
    assert other.read_text(encoding="utf-8") == "keep unrelated file untouched\n"
    if race == "content":
        assert target.read_text(encoding="utf-8") == initial + "# edited while waiting\n"
    elif race == "template":
        assert target.read_text(encoding="utf-8") == initial


def test_gemini_apply_refuses_complete_if_post_write_verification_fails(tmp_path):
    home = _installed_home(tmp_path)
    env = _env(tmp_path, home)
    target, initial = _legacy_gemini_file(tmp_path, home)
    plan_id = json.loads(_run(home, env, "--plan", "--json").stdout)["plan_id"]

    # Inject a faulty instruction_blocks wrapper whose atomic() leaves the old file intact.
    blocks = home / "bin" / "lib" / "instruction_blocks.py"
    blocks.write_text(
        blocks.read_text(encoding="utf-8")
        + "\n_orig_atomic = atomic\ndef atomic(*a, **kw):\n    return None\n",
        encoding="utf-8",
    )
    res = _run(home, env, "--apply", "--plan-id", plan_id, "--assume-yes", "--json")
    assert res.returncode == 2
    doc = json.loads(res.stdout)
    assert doc["reason"] == "INSTRUCTION_PLAN_CHANGED"
    assert doc.get("stage") != "complete"
    assert target.read_text(encoding="utf-8") == initial


@pytest.mark.parametrize("args", [
    ("--plan", "--uninstall", "--instructions-only"),
    ("--apply", "--uninstall", "--instructions-only"),
    ("--plan", "--apply"),
    ("--plan", "--instructions-only"),
    ("--apply", "--instructions-only"),
    ("--plan", "--mcp"),
    ("--apply", "--mcp"),
])
def test_gemini_setup_rejects_mixed_modes(tmp_path, args):
    home = _installed_home(tmp_path)
    env = _env(tmp_path, home)
    assert _run(home, env).returncode == 0
    target = tmp_path / "userhome" / ".gemini" / "config" / "AGENTS.md"
    before = target.read_bytes()

    res = _run(home, env, *args)
    assert res.returncode != 0
    assert "cannot be combined" in res.stderr
    assert target.read_bytes() == before
