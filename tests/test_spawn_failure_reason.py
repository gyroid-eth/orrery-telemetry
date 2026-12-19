"""The cause of a failed New agent launch reaches the screens and dashboard.log.

Only fixed codes, integers and fixed names leave the launcher; nothing a
launcher printed (paths, file names, credentials) is passed on.
"""

from __future__ import annotations

import json
import logging
import os
import pathlib
import shutil
import stat
import subprocess

import pytest

from dashboard import mobile_spawn, server, spawn_failure
from hooks import llm_secret_reader

ROOT = pathlib.Path(__file__).resolve().parents[1]
SPAWN = ROOT / "hooks" / "spawn_child.sh"
GEMINI = ROOT / "hooks" / "spawn_gemini_preregistered.sh"
RETAINED = ("; child registration 'FixtureCurie' remains because the dashboard server "
            "has no permission to delete it")
# Fictitious values that must never reach a screen or the log line.
PRIVATE = ("/home/fixture-user/private-folder/notes.md", "Authorization: Bearer fixture-short",
           '"api_key": "fixture-value"', "fixture-user@example.invalid", "x" * 64)


def _prelude() -> str:
    text = SPAWN.read_text(encoding="utf-8")
    start = text.index("CHILD_WORKSPACE_PRELUDE='") + len("CHILD_WORKSPACE_PRELUDE='")
    return text[start:text.index("'\n", start)]


def _function(name: str, path: pathlib.Path = SPAWN) -> str:
    text = path.read_text(encoding="utf-8")
    start = text.index(f"\n{name}() {{") + 1
    return text[start:text.index("\n}\n", start) + 3]


def _assert_private_absent(value):
    flat = repr(value)
    for secret in PRIVATE:
        assert secret not in flat
    for fragment in ("fixture-user", "private-folder", "fixture-short", "fixture-value", "notes.md"):
        assert fragment not in flat


@pytest.mark.parametrize(("error", "code", "stage", "status"), [
    ("agentstack: cannot resolve repository metadata for invocation target "
     "(spawn launcher exited with status 1)" + RETAINED, "git_metadata", "workspace", 1),
    ("agentstack: invocation target must be an existing directory (spawn launcher exited with status 1)",
     "workspace", "workspace", 1),
    ("spawn launcher did not finish readiness checks within 120s", "not_ready", "startup", None),
    ("spawn launcher exited with status 2" + RETAINED, "launcher_exit", "launcher", 2),
    ("spawn launcher exited before a live tmux session was created", "launcher_exit", "launcher", None),
    ("register_agent failed: " + PRIVATE[0], "registration", "registration", None),
    ("worktree checkout exited with status 128", "checkout", "checkout", 128),
    ("dir does not exist: " + PRIVATE[0], "launch_folder", "settings", None),
    ("unknown spawn fields: headles, typo", "request_rejected", "settings", None),
    ("Claude Code's first-run setup is not finished on this machine. " + PRIVATE[1], "cli_setup", "startup", None),
    ("free launcher text " + " ".join(PRIVATE), "launcher_exit", "launcher", None),
])
def test_errors_map_to_fixed_codes_without_their_text(error, code, stage, status):
    failure = spawn_failure.describe({"ok": False, "error": error, "detail": " ".join(PRIVATE),
                                      "registration_retained": True})
    assert (failure["code"], failure["stage"], failure.get("exit_status")) == (code, stage, status)
    assert failure["text"] == spawn_failure.public(failure)["text"]
    assert failure["registration_retained"] is True and failure["cleanup_incomplete"] is False
    _assert_private_absent(failure)


@pytest.mark.parametrize(("prefix", "code"), [
    ("ego_public_profile_required:", "ego_profile_setup"),
    ("ego_profile_required:", "ego_profile_setup"),
    ("ego_profile_missing:", "ego_profile_setup"),
    ("ego lite needs ", "ego_profile_setup"),
    ("ego_not_running:", "browser_setup"),
    ("ego_timeout:", "browser_setup"),
    ("ego_shim_path:", "browser_setup"),
    ("On WSL2, ego lite ", "browser_setup"),
    ("ego lite on WSL2 ", "browser_setup"),
    ("Windows interop is unavailable for My Browser.", "browser_setup"),
    ("My Browser changed in Settings.", "browser_setup"),
    ("This My Browser choice has not been verified on this OS.", "browser_setup"),
    ("Start Microsoft Edge on Windows.", "browser_setup"),
    ("ORRERY cannot read Brave Browser's debugging status.", "browser_setup"),
    ("Choose a directory allowed by AGENTSTACK_SPAWN_ROOTS", "launch_folder"),
    ("This connection is available only in its configured workspaces.", "launch_folder"),
])
def test_setup_errors_report_a_fixed_settings_reason(prefix, code):
    failure = spawn_failure.describe({"error": prefix + " " + PRIVATE[0]})
    assert (failure["code"], failure["stage"]) == (code, "settings")
    assert spawn_failure.LOG_HINT not in failure["text"]
    _assert_private_absent(failure["text"])
    _assert_private_absent(spawn_failure.log_line("FixtureCurie", "claude", failure))


@pytest.mark.parametrize("error_code", ["launch_directory", "connection_workspace_not_allowed"])
def test_directory_error_code_survives_unrecognized_error_text(error_code):
    failure = spawn_failure.describe({"error_code": error_code, "error": PRIVATE[0]})
    assert (failure["code"], failure["stage"]) == ("launch_folder", "settings")
    assert spawn_failure.LOG_HINT not in failure["text"]
    _assert_private_absent(failure)
    assert spawn_failure.describe({"error_code": [error_code]})["code"] == "launcher_exit"


def test_unavailable_claude_cli_uses_its_fixed_name():
    failure = spawn_failure.describe({"error": "could not find the claude a child would run " + PRIVATE[0]})
    assert (failure["code"], failure["cli"], failure["stage"]) == ("cli_missing", "Claude", "startup")
    assert failure["text"] == "Claude could not be found on the computer."
    assert spawn_failure.describe({"error": "not_running"})["code"] == "browser_setup"


def test_launcher_line_is_validated_field_by_field():
    assert spawn_failure.parse_line("[launch-failure] code=early_exit cli=Claude seconds=2 exit=1") == {
        "code": "early_exit", "cli": "Claude", "seconds": 2, "exit_status": 1}
    assert spawn_failure.parse_line("[launch-failure] code=unknown cli=Claude") is None
    assert spawn_failure.parse_line("[launch-failure] code=early_exit cli=" + PRIVATE[0] +
                                    " exit=99999999 seconds=x text=" + PRIVATE[1]) == {"code": "early_exit"}
    assert spawn_failure.from_log("noise\n" + PRIVATE[0] + "\n[launch-failure] code=git_metadata exit=1\n") == {
        "code": "git_metadata", "exit_status": 1}
    failure = spawn_failure.describe({"ok": False, "error": "spawn launcher exited with status 1",
                                      "launch_failure": {"code": "early_exit", "cli": "Claude", "seconds": 2}})
    assert failure["text"] == ("Claude exited 2s after start, before it was ready (exit status 1). "
                               "Details are in dashboard/logs/spawn.log on the computer.")


def test_codex_browser_rejection_keeps_the_configuration_hint():
    failure = spawn_failure.describe({
        "error": "spawn launcher exited with status 1",
        "detail": "child_resume: tools.browser for a Codex child needs " + PRIVATE[0],
    })
    assert failure["code"] == "codex_browser_config"
    assert "chrome-devtools-mcp server in config.toml." in failure["text"]
    _assert_private_absent(failure)


def test_codex_model_migration_has_a_public_reason():
    fields = spawn_failure.from_log("[launch-failure] code=codex_model_migration cli=Codex")
    failure = spawn_failure.describe({"launch_failure": fields, "detail": PRIVATE[0]})
    assert failure["code"] == "codex_model_migration"
    assert failure["stage"] == "startup"
    assert "Choose another model" in failure["text"]
    _assert_private_absent(failure)


@pytest.mark.parametrize(("code", "hint"), [
    ("codex_hook_review", "review and approve the hooks"),
    ("codex_hook_status", "could not verify Codex hook approval"),
])
def test_codex_hook_preflight_guidance_is_public(code, hint):
    fields = spawn_failure.from_log(f"[launch-failure] code={code} cli=Codex")
    failure = spawn_failure.describe({"launch_failure": fields, "detail": PRIVATE[0]})
    assert failure["code"] == code and "/hooks" in failure["text"] and hint in failure["text"]
    _assert_private_absent(failure)


def test_missing_keyring_item_gets_its_own_sentence():
    failure = spawn_failure.describe({
        "error": "spawn launcher exited with status 1",
        "detail": "launcher noise " + PRIVATE[0] + "\nHarness prepare failed: credential_item_missing\n",
    })
    assert failure["code"] == "credential_item_missing" and failure["stage"] == "settings"
    assert "keyring has no item" in failure["text"]
    _assert_private_absent(failure)


def test_locked_keyring_gets_unlock_guidance_not_a_private_script():
    failure = spawn_failure.describe({"error": "Error: " + llm_secret_reader.LOCKED_MESSAGE + " " + PRIVATE[0]})
    assert (failure["code"], failure["stage"]) == ("credential_keyring_locked", "settings")
    assert failure["text"] == llm_secret_reader.LOCKED_MESSAGE
    assert "Passwords and Keys" in failure["text"] and "unlock-keyring" not in failure["text"]
    _assert_private_absent(failure)


def test_public_rebuilds_text_and_drops_unknown_fields():
    record = spawn_failure.public({"code": "git_metadata", "stage": "launcher", "text": PRIVATE[0],
                                   "exit_status": 1, "cli": PRIVATE[2], "extra": PRIVATE[3]})
    assert record == {"code": "git_metadata", "exit_status": 1, "stage": "workspace",
                      "text": ("Git could not read the working folder's repository (exit status 1). "
                               "Check the Git installation on the computer."),
                      "log": spawn_failure.LOG_HINT, "registration_retained": False, "cleanup_incomplete": False}
    assert spawn_failure.public({"code": PRIVATE[0]})["code"] == "launcher_exit"
    assert spawn_failure.public({"code": []})["code"] == "launcher_exit"
    invalid = {"code": "git_metadata", "seconds": {"path": PRIVATE[0]}, "exit_status": PRIVATE[1],
               "cli": [PRIVATE[2]]}
    _assert_private_absent(spawn_failure.describe({"launch_failure": invalid}))


def test_log_line_has_no_free_text():
    line = spawn_failure.log_line(PRIVATE[0], PRIVATE[1], {"code": "early_exit", "cli": "Codex", "seconds": 3,
                                                           "registration_retained": True, "text": PRIVATE[2]})
    assert line == ("spawn failed: name=- provider=- stage=startup code=early_exit seconds=3 "
                    "registration=retained text=Codex exited 3s after start, before it was ready. "
                    "Details are in dashboard/logs/spawn.log on the computer.")


def test_helper_line_becomes_the_launcher_cause(tmp_path):
    log = tmp_path / "launch.log"
    log.write_text("=== spawn child=FixtureCurie ===\n"
                   "agentstack: cannot resolve repository metadata for invocation target\n"
                   "[launch-failure] code=git_metadata cli=Claude exit=1\n")
    assert server._spawn_log_tail_and_reason(log)[1] == (
        "agentstack: cannot resolve repository metadata for invocation target")
    assert server._spawn_log_failure(log) == {"launch_failure": {"code": "git_metadata", "cli": "Claude",
                                                                 "exit_status": 1}}
    assert server._spawn_log_failure(tmp_path / "missing.log") == {}
    log.write_text("previous launcher output\n" * 50000 + "[launch-failure] code=early_exit cli=Hermes exit=5\n")
    assert server._spawn_log_failure(log)["launch_failure"]["exit_status"] == 5
    log.write_text("Error: first\nagentstack: second\n")
    assert server._spawn_log_tail_and_reason(log)[1] == "Error: first"


def test_failed_async_launch_is_recorded_once_with_its_cause(caplog, monkeypatch):
    monkeypatch.setattr(server, "_wsl_anchor_settle", lambda _name: None)
    name = "FixtureFailureCurie"
    server._spawn_launch_record(name, {"ok": True, "pending": True, "child_name": name, "provider": "claude"})
    with caplog.at_level(logging.WARNING):
        server._spawn_launch_record(name, {
            "ok": False, "child_name": name, "registration_retained": True,
            "error": "agentstack: cannot resolve repository metadata for invocation target "
                     "(spawn launcher exited with status 1)" + RETAINED.replace("FixtureCurie", name),
            "detail": " ".join(PRIVATE),
            "launch_failure": {"code": "git_metadata", "cli": "Claude", "exit_status": 1}})
    status = server.spawn_launch_status(name)
    assert status["state"] == "failed"
    assert status["failure"]["code"] == "git_metadata" and status["failure"]["stage"] == "workspace"
    assert status["failure"]["registration_retained"] is True
    _assert_private_absent(status["failure"])
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("spawn failed:")]
    assert len(lines) == 1 and lines[0].startswith(
        f"spawn failed: name={name} provider=claude stage=workspace code=git_metadata exit_status=1 "
        "registration=retained text=Git could not read")
    _assert_private_absent(lines)


@pytest.mark.parametrize("structured", ["current", "old-structured", "legacy"])
def test_phone_receipt_has_only_fixed_text_for_new_and_old_telemetry(structured):
    result = {"ok": False, "error": "agentstack: cannot resolve repository metadata for invocation target "
                                    "(spawn launcher exited with status 1); " + "; ".join(PRIVATE),
              "detail": " ".join(PRIVATE)}
    if structured == "current":
        result["failure"] = {"code": "git_metadata", "stage": "workspace", "exit_status": 1,
                             "text": " ".join(PRIVATE), "reason": PRIVATE[0]}
    elif structured == "old-structured":
        result["failure"] = {"stage": "workspace", "reason": " ".join(PRIVATE)}
    receipt = mobile_spawn.Receipt("a" * 32, 0.0)
    receipt.failed({"ok": True, "state": "failed", "result": result})
    public = receipt.public()
    assert public["failure_stage"] == "workspace"
    assert public["failure_text"] == (
        "Git could not read the working folder's repository (exit status 1). Check the Git installation on the computer.")
    _assert_private_absent(public)


SHELLS = [shell for shell in ("/bin/bash", shutil.which("zsh")) if shell]


def _run_prelude(shell, tmp_path, helper_body, *, note="file", work_dir=None):
    helper = SPAWN.with_name("project-context.sh")
    if helper_body is not None:
        helper = tmp_path / "helper.sh"
        helper.write_text(helper_body)
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path),
           "AGENTSTACK_LAUNCH_WORK_DIR": str(work_dir or tmp_path),
           "AGENTSTACK_LAUNCH_CONTEXT_HELPER": str(helper),
           "AGENTSTACK_LAUNCH_PROJECT_KEY": "fixture"}
    note_path = tmp_path / "child.launch-note"
    if note == "file":
        note_path.write_text("")
        env["AGENTSTACK_LAUNCH_SHELL_LOG"] = str(note_path)
    elif note == "missing":
        env["AGENTSTACK_LAUNCH_SHELL_LOG"] = str(tmp_path / "no-such-dir" / "child.launch-note")
    done = subprocess.run([shell, "-c", _prelude() + ' echo "ran:$FIXTURE"'],
                          env=env, capture_output=True, text=True, timeout=30)
    return done, note_path


@pytest.mark.parametrize("shell", SHELLS)
def test_prelude_success_is_unchanged_with_or_without_diagnostics(shell, tmp_path):
    body = "echo 'note: fixture warning' >&2; echo 'export FIXTURE=1'\n"
    outcomes = []
    for note in ("file", "missing", None):
        done, note_path = _run_prelude(shell, tmp_path, body, note=note)
        outcomes.append((done.returncode, done.stdout, done.stderr))
        if note == "file":
            assert note_path.read_text() == "stage=entered\n"
    assert outcomes[0] == outcomes[1] == outcomes[2] == (0, "ran:1\n", "note: fixture warning\n")
    assert not (tmp_path / "no-such-dir").exists()


@pytest.mark.parametrize("shell", SHELLS)
def test_prelude_failure_keeps_stderr_and_runs_helper_once(shell, tmp_path):
    message = "agentstack: " + " ".join(PRIVATE) + "a" * 8192
    body = f"echo ran >> invocations; printf '%s\\n' '{message}' >&2; exit 3\n"
    done, note_path = _run_prelude(shell, tmp_path, body)
    assert done.returncode == 3 and "ran:" not in done.stdout
    assert done.stderr == message + "\n"
    assert note_path.read_text() == "stage=entered\nstage=workspace exit=3\n"
    assert (tmp_path / "invocations").read_text() == "ran\n"
    done, _ = _run_prelude(shell, tmp_path, body, note="missing")
    assert (done.returncode, done.stderr) == (3, message + "\n")


def test_prelude_records_the_workspace_helpers_git_failure(tmp_path):
    (tmp_path / ".git").write_text("gitdir: absent\n")
    done, note = _run_prelude("/bin/bash", tmp_path, None)
    assert done.returncode == 1
    assert "cannot resolve repository metadata for invocation target" in done.stderr
    lines = note.read_text().splitlines()
    assert lines[:2] == ["stage=entered", "kind=git_metadata"]
    assert lines[2].startswith("git_query=show-toplevel git_exit=128 error=")
    assert lines[3:] == ["stage=workspace exit=1"]


def _failing_git(tmp_path, monkeypatch, query, *, persistent=False):
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    git = tmp_path / "git"
    git.write_text(f"""#!/bin/sh
echo "$4" >> "$HOME/calls"
if [ "$4" = "--{query}" ] && {{ [ "{persistent}" = True ] || [ ! -f "$HOME/failed" ]; }}; then
    touch "$HOME/failed"
    printf 'partial output: %s' "$PWD"
    echo "fatal: Resource temporarily unavailable: $PWD/{PRIVATE[0]}" >&2
    exit 128
fi
echo "warning: $PWD" >&2
exec "{shutil.which('git')}" "$@"
""")
    git.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("HOME", str(tmp_path))
    return repo


@pytest.mark.parametrize("query", ["show-toplevel", "git-common-dir"])
def test_git_metadata_retries_both_reads_after_one_failure(tmp_path, monkeypatch, query):
    repo = _failing_git(tmp_path, monkeypatch, query)
    nested = repo / "nested"
    nested.mkdir()
    done = subprocess.run(["/bin/bash", str(SPAWN.with_name("project-context.sh")),
                           "resolve-invocation-context", str(nested), "fixture"],
                          capture_output=True, text=True, timeout=5)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {
        "project_key": "fixture", "work_dir": str(nested.resolve()),
        "worktree_root": str(repo.resolve()), "repository_key": str(repo.resolve()),
        "protected_roots": [str(nested.resolve())],
    }
    assert done.stderr == ""
    assert (tmp_path / "calls").read_text().splitlines() == ["--show-toplevel", "--git-common-dir"] * 2


def test_git_metadata_persistent_failure_keeps_only_safe_diagnostics(tmp_path, monkeypatch):
    repo = _failing_git(tmp_path, monkeypatch, "git-common-dir", persistent=True)
    done, note = _run_prelude("/bin/bash", tmp_path, None, work_dir=repo)
    assert done.returncode == 1 and not done.stdout
    assert (tmp_path / "calls").read_text().splitlines() == ["--show-toplevel", "--git-common-dir"] * 3
    detail = "git_query=git-common-dir git_exit=128 error=resource"
    assert detail in note.read_text().splitlines()
    assert str(repo) not in done.stderr + note.read_text()
    _assert_private_absent(done.stderr + note.read_text())
    assert _early_exit(tmp_path, note.read_text()) == [
        "[launch-failure] code=git_metadata cli=Claude seconds=2 exit=1"]
    assert detail in (tmp_path / "incidents.log").read_text()


@pytest.mark.parametrize("shell", SHELLS)
def test_prelude_notes_a_missing_working_folder(shell, tmp_path):
    done, note_path = _run_prelude(shell, tmp_path, "echo 'export FIXTURE=3'\n", work_dir=tmp_path / "missing")
    assert done.returncode != 0 and "ran:" not in done.stdout
    assert note_path.read_text() == f"stage=entered\nstage=cd exit={done.returncode}\n"


def _early_exit(tmp_path, note_text, *, cli="Claude"):
    note = tmp_path / "child.launch-note"
    if note_text is not None:
        note.write_text(note_text)
    functions = "".join(_function(name) for name in (
        "spawn_note", "launch_failure", "discard_child_shell_log", "report_child_early_exit"))
    script = (functions + f'SPAWN_INCIDENT_LOG="{tmp_path}/incidents.log"\n'
              f'CHILD_SHELL_LOG="{note}"\nreport_child_early_exit {cli} 2\n')
    done = subprocess.run(["/bin/bash", "-c", script], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    assert not note.exists()
    _assert_private_absent(done.stderr)
    return [line for line in done.stderr.splitlines() if line.startswith("[launch-failure] ")]


def test_early_exit_uses_the_note_and_ignores_anything_else(tmp_path):
    assert _early_exit(tmp_path, "stage=entered\nkind=git_metadata\nstage=workspace exit=1\n") == [
        "[launch-failure] code=git_metadata cli=Claude seconds=2 exit=1"]
    _early_exit(tmp_path, f"kind=git_metadata\ngit_query=show-toplevel git_exit=128 error={PRIVATE[0]}\n"
                          "stage=workspace exit=1\n")
    assert not (tmp_path / "incidents.log").exists()
    assert _early_exit(tmp_path, "stage=cd exit=1\n", cli="Codex") == [
        "[launch-failure] code=cd_failed cli=Codex seconds=2 exit=1"]
    assert _early_exit(tmp_path, " ".join(PRIVATE) + "\n" + "y" * 4096) == [
        "[launch-failure] code=early_exit cli=Claude seconds=2"]
    assert _early_exit(tmp_path, None) == ["[launch-failure] code=early_exit cli=Claude seconds=2"]
    assert _early_exit(tmp_path, "", cli="Codex") == ["[launch-failure] code=login_exit cli=Codex seconds=2"]


def test_note_file_is_private_and_optional(tmp_path):
    script = (_function("append_child_workspace_environment") +
              f'umask 022; TMUX_ENV_ARGS=(); CHILD_NAME=FixtureCurie; CHILD_STATE_DIR="{tmp_path}"\n'
              'WORK_DIR=/w; PROJECT_KEY=k; PROJECT_CONTEXT_HELPER=/h\n'
              'append_child_workspace_environment; printf "%s\\n" "$CHILD_SHELL_LOG" "${TMUX_ENV_ARGS[@]}"\n'
              f'CHILD_STATE_DIR="{tmp_path}/missing"; TMUX_ENV_ARGS=()\n'
              'append_child_workspace_environment; printf "[%s]\\n" "$CHILD_SHELL_LOG"\n')
    done = subprocess.run(["/bin/bash", "-c", script], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    lines = done.stdout.splitlines()
    note = pathlib.Path(lines[0])
    assert note.parent == tmp_path and note.name.startswith("FixtureCurie.launch-note.")
    assert stat.S_IMODE(note.stat().st_mode) == 0o600 and note.read_text() == ""
    assert f"AGENTSTACK_LAUNCH_SHELL_LOG={note}" in lines
    assert lines[-1] == "[]"


@pytest.mark.parametrize("identity_found", [False, True])
def test_antigravity_runner_sends_the_workspace_failure_to_the_starter(tmp_path, identity_found):
    note = tmp_path / "runner.launch-note"
    note.touch()
    (tmp_path / ".git").write_text("gitdir: absent\n")
    runner = tmp_path / "runner.sh"
    template = GEMINI.read_text()
    prelude = template[template.index('cat > "$RUNNER_FILE" <<EOF'):template.index("\ngit_excludes_file=")]
    render = ('RUNNER_FILE="$1"; LAUNCH_NOTE="$2"; WORKSPACE_DIR="$3"; PROJECT_CONTEXT_HELPER="$4"\n'
              + prelude + "\nEOF\n")
    subprocess.run(["/bin/bash", "-c", render, "--", str(runner), str(note), str(tmp_path),
                    str(SPAWN.with_name("project-context.sh"))], check=True, timeout=30)
    started = subprocess.run(["/bin/bash", str(runner)], capture_output=True, text=True, timeout=30)
    assert started.returncode == 1
    assert "cannot resolve repository metadata for invocation target" in started.stderr
    lines = note.read_text().splitlines()
    assert lines[0] == "kind=git_metadata"
    assert lines[1].startswith("git_query=show-toplevel git_exit=128 error=")
    assert lines[2:] == ["stage=workspace exit=1"]
    start = template.index('if [[ "$INTERACTIVE" == 1 ]]; then\n  identity=')
    readiness = template[start:template.index('\nmkdir -p "$(dirname "$MANAGED_FILE")"', start)]
    script = r"""set -eu
LAUNCH_NOTE="$1"
INTERACTIVE=1
CHILD_NAME=FixtureCurie
RUNTIME_DIR=/fixture
PYTHON_BIN=not_ready
INTERACTIVE_HELPER=/fixture/helper
PROG=fixture
not_ready() { return 1; }
tmux() {
  case "$1" in
    display-message)
      if [[ "$2" == "-p" && "$IDENTITY_FOUND" == true ]]; then
        printf 'FixtureCurie|$1|1|2\n'
      else
        return 7
      fi ;;
    has-session) return 1 ;;
    *) return 9 ;;
  esac
}
""" + _function("report_start_failure", GEMINI) + readiness
    done = subprocess.run(["/bin/bash", "-c", script, "--", str(note)],
                          env={**os.environ, "IDENTITY_FOUND": str(identity_found).lower()},
                          capture_output=True, text=True, timeout=30)
    assert done.returncode == (1 if identity_found else 7)
    assert [line for line in done.stderr.splitlines() if line.startswith("[launch-failure] ")] == [
        "[launch-failure] code=git_metadata cli=Antigravity exit=1"]


def test_antigravity_mcp_failure_reaches_public_code():
    template = GEMINI.read_text()
    start = template.index('if [[ "$INTERACTIVE" == 1 ]]; then\n  identity=')
    readiness = template[start:template.index('\nmkdir -p "$(dirname "$MANAGED_FILE")"', start)]
    script = """
LAUNCH_NOTE='' INTERACTIVE=1 CHILD_NAME=FixtureChild RUNTIME_DIR=/fixture
PYTHON_BIN=check_ready INTERACTIVE_HELPER=fixture PROG=fixture
tmux() { echo fixture; }
check_ready() { echo 'Antigravity MCP tools did not become ready (orrery-mail). stop=deadline'; return 2; }
""" + _function("report_start_failure", GEMINI) + readiness
    done = subprocess.run(["/bin/bash", "-eu", "-c", script], capture_output=True, text=True, timeout=5)
    assert done.returncode == 1
    assert spawn_failure.from_log(done.stderr) == {"code": "mcp_not_ready", "cli": "Antigravity"}


@pytest.mark.parametrize("provider,program,parent", [
    ("claude", "claude-code", "FixtureParent"),
    ("codex", "codex", "FixtureParent@peer"),
    ("deepseek", "dsh", "FixtureParent"),
    ("deepseek", "hermes", "FixtureParent@peer"),
    ("gemini", "antigravity", "FixtureParent"),
    ("gemini", "antigravity", ""),
    ("gemini", "antigravity", "WorkerUnavailable"),
])
def test_async_failure_delivery(monkeypatch, tmp_path, provider, program, parent):
    from types import SimpleNamespace
    name = "FixtureChild"
    calls = []
    code = "mcp_not_ready" if program == "antigravity" else "early_exit"

    def mail(method, args, *, require_sender_token=False):
        if method == "send_message":
            assert require_sender_token
            assert server.spawn_launch_status(name)["state"] == "failed"
            calls.append(args)
            if program == "hermes":
                raise TimeoutError(PRIVATE[0])
            return {"ok": True, "data": {"count": 1, "verified_sender": True}}
        registration = {"name": name, "id": 42, "registration_token": "fixture-token"}
        if method == "register_agent" and "@" in parent:
            assert args["peer_parent"] == f"{parent}#17"
            registration["peer_parent"] = args["peer_parent"]
        return {"ok": True, "data": registration}

    def launch(*args, stdout, **kwargs):
        stdout.write((PRIVATE[0] + f"\n[launch-failure] code={code}\n").encode())
        return SimpleNamespace(wait=lambda timeout: 1)

    def cleanup(*args):
        if program == "dsh":
            raise OSError("cleanup failed")
        return True

    def worker(target, **kwargs):
        if parent == "WorkerUnavailable":
            raise RuntimeError("no thread")
        return SimpleNamespace(start=target)

    monkeypatch.setattr(server, "_SPAWN_LAUNCHES", {})
    monkeypatch.setattr(server, "_project_key", lambda: "/fixture")
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(server, "HERE", str(tmp_path))
    monkeypatch.setattr(server, "_spawn_name_status", lambda _: "available")
    monkeypatch.setattr(server, "_verify_local_spawn_parent", lambda *args: ("fixture-parent-token", ""))
    monkeypatch.setattr(server, "_resolve_peer_spawn_parent", lambda *args: ((parent, 17), None))
    monkeypatch.setattr(server, "_mcp_call", mail)
    monkeypatch.setattr(server, "_tmux_run", lambda *a, **k: SimpleNamespace(
        returncode=1, stderr="can't find session: FixtureChild"))
    monkeypatch.setattr(server, "_failed_spawn_cleanup", cleanup)
    monkeypatch.setattr(server.subprocess, "Popen", launch)
    monkeypatch.setattr(server.threading, "Thread", worker)
    spec = server.SpawnLaunchSpec(provider, program, "fixture-model", str(SPAWN), task_mail=False)
    result = server.spawn_with_launch_spec(
        {"parent": parent, "standalone": not parent, "name": name, "task": "work",
         "dir": str(tmp_path), "async": True}, spec)
    if parent == "WorkerUnavailable":
        assert not result["ok"] and result["parent_notice"] == "sent"
    else:
        assert result.get("pending"), result
    _, notice = server._recent_spawn_failures()[name, 42]
    assert notice["spawn_failure"]["code"] == code
    assert code in notice["live"]
    _assert_private_absent(str(notice))
    if parent:
        message, = calls
        assert message["sender_token"] == "fixture-token" and message["sender_name"] == name
        assert message["to"] == ["@" + parent if "@" in parent else parent] and message["wake"] == "to"
        assert code in message["subject"]
        if program == "dsh":
            assert "Cleanup is unconfirmed" in message["body_md"]
        _assert_private_absent(message["body_md"])
        assert notice["parent_notice"] == ("unconfirmed" if program == "hermes" else "sent")
    else:
        assert not calls and notice["parent_notice"] is None
    server._spawn_launch_record(name, {"ok": True, "pending": True})
    assert not server._recent_spawn_failures()


@pytest.mark.parametrize("schema", [None, {"sender_name", "to"}])
def test_failure_mail_requires_advertised_sender_token(monkeypatch, schema):
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
    monkeypatch.setattr(server, "_mcp_tool_parameters", lambda method: schema)
    monkeypatch.setattr(server, "_mcp_jsonrpc", lambda *args: pytest.fail("unauthenticated send"))
    assert server._notify_spawn_failure("/fixture", "FixtureChild", "token", "FixtureParent", {}) == "unconfirmed"


@pytest.mark.parametrize("data,expected", [
    ({"count": 1}, "unconfirmed"),
    ({"count": 1, "verified_sender": False}, "unconfirmed"),
    ({"count": 1, "verified_sender": True, "errors": ["rejected"]}, "unconfirmed"),
    ({"count": 0, "verified_sender": True}, "unconfirmed"),
    ({"count": 1, "verified_sender": True}, "sent"),
])
def test_trust_cancellation_mail_requires_verified_delivery(monkeypatch, data, expected):
    calls = []
    def rpc(method, params, timeout):
        calls.append(params["arguments"])
        return {"ok": True, "result": {"structuredContent": data}}
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
    monkeypatch.setattr(server, "_mcp_tool_parameters", lambda method: {"sender_token", "body_md"})
    monkeypatch.setattr(server, "_mcp_jsonrpc", rpc)
    cause = spawn_failure.from_log("[launch-failure] code=codex_trust_aborted cli=Codex")
    assert server._notify_spawn_failure("/fixture", "FixtureChild", "token", "FixtureParent", cause) == expected
    message, = calls
    assert message["sender_token"] == "token"
    assert "wait for Codex folder trust ended" in message["body_md"]
    assert "cancelled the launch" in message["body_md"]
