#!/usr/bin/env python3
"""Regression tests for fail-closed name availability and tmux name collisions.

Covers the 2026-07-24 tester report:
  - defect A, section 4.4: whois errors were read as "name is free"
  - defect B, section 5.4: a same-named tmux session was killed as "stale"

Runnable two ways (no third-party dependency required):
    python3 tests/test_name_availability.py
    pytest tests/test_name_availability.py
"""
from __future__ import annotations

import json
import os
import pathlib
import stat
import subprocess
import sys
import tempfile
from unittest import mock

_ROOT = pathlib.Path(__file__).resolve().parent.parent
_LIB = _ROOT / "bin" / "lib" / "agentstack-register.sh"

_FOUND = (
    '{"jsonrpc":"2.0","id":"1","result":{"content":[{"type":"text",'
    '"text":"{\\"id\\":323,\\"name\\":\\"Live-Bohr\\",\\"program\\":\\"claude-code\\"}"}]}}'
)


def _whois_error(code: str | None, message: str) -> str:
    result = {
        "isError": True,
        "content": [{"type": "text", "text": f"Error calling tool 'whois': {message}"}],
    }
    if code is not None:
        result["structuredContent"] = {"error": {"type": code}}
    return json.dumps({"jsonrpc": "2.0", "id": "1", "result": result})


_ORIGIN_MESSAGE = "The agent does not match the original Mail project."
_NOT_FOUND = _whois_error("NOT_FOUND", _ORIGIN_MESSAGE)
_SERVER_ERROR = _whois_error("DATABASE_ERROR", "internal server error")
# Mail versions before the typed error codes describe a free name only in the
# message text. Those replies must keep classifying the way they did then.
_LEGACY_NOT_FOUND = _whois_error(
    None, "Agent 'Free-Bohr' not found in project '/p'."
)
_LEGACY_AUTH_WALL = _whois_error(
    None,
    "whois requires registration_token for agent 'Live-Bohr', unless this MCP "
    "session has already authenticated as that agent.",
)


# A fixed system PATH, never the caller's: a tester's own bash or python
# earlier on PATH must not decide these results.
_SYSTEM_PATH = os.pathsep.join(("/usr/bin", "/bin"))


def _run_bash(script: str, env: dict[str, str] | None = None,
              check: bool = True) -> subprocess.CompletedProcess[str]:
    # Nothing is inherited from the caller. conftest.py drops AGENTSTACK_*
    # only under pytest; run directly, an installed tester's
    # AGENTSTACK_RUNTIME_MODE=global or client config turned every
    # classification into 'unknown', and HOME, AGENT_NAME, PATH and BASH_ENV
    # leak either way. An unstubbed call goes to a closed port, never to the
    # tester's live Mail. Only the test's overrides go in.
    with tempfile.TemporaryDirectory(prefix="orrery-name-availability-") as home:
        run_env = {
            "PATH": _SYSTEM_PATH,
            "HOME": home,
            "TMPDIR": home,
            "AGENTSTACK_PYTHON": sys.executable,
            "AGENTSTACK_MCP_URL": "http://127.0.0.1:1/mcp",
        }
        if env:
            run_env.update(env)
        return subprocess.run(
            ["/bin/bash", "--noprofile", "--norc", "-c", script],
            cwd=_ROOT,
            env=run_env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=check,
            timeout=60,
        )


# The stubbed response travels through the environment: embedding a JSON blob
# containing single quotes into a bash -c string is a quoting minefield.
_STUB = 'ags_mcp_call() { printf \'%s\' "$STUB_RESPONSE"; }; '


def _status(response: str) -> str:
    """Classify one stubbed whois response via the shipped helper."""
    script = (
        f'source "{_LIB}" >/dev/null 2>&1; '
        + _STUB +
        'ags_agent_name_status "/p" "Some-Bohr"'
    )
    return _run_bash(script, {"STUB_RESPONSE": response}).stdout.strip()


_SPAWN = _ROOT / "hooks" / "spawn_child.sh"


def _child_status(response: str) -> str:
    """Classify one stubbed whois response on the direct-launch path.

    The real child_agent_name_status is extracted from spawn_child.sh and run
    against a stubbed transport, so the shared classification is exercised
    exactly as the launcher uses it.
    """
    text = _SPAWN.read_text(encoding="utf-8")
    start = text.index("child_agent_name_status() {")
    end = text.index("\nchild_agent_exists()", start)
    script = (
        f'source "{_LIB}" >/dev/null 2>&1; '
        'PROJECT_KEY=/p; '
        'call_mcp() { printf \'%s\' "$STUB_RESPONSE"; }; '
        + text[start:end]
        + '\nchild_agent_name_status "Some-Bohr"'
    )
    return _run_bash(script, {"STUB_RESPONSE": response}).stdout.strip()


def test_status_classifies_every_whois_outcome():
    assert _status(_FOUND) == "occupied"
    assert _status(_NOT_FOUND) == "available"
    assert _status(_whois_error("AGENT_ORIGIN_MISMATCH", _ORIGIN_MESSAGE)) == "occupied"
    assert _status(_whois_error("PERMISSION_ERROR", "registration token not found")) == "unknown"
    assert _status(_whois_error("PROJECT_NOT_FOUND", "project not found")) == "unknown"
    assert _status(_SERVER_ERROR) == "unknown"
    assert _status('{"jsonrpc":"2.0","id":"1","result":{"structuredContent":{}}}') == "unknown"
    assert _status('{"jsonrpc":"2.0","id":"1","error":{"code":-32603,"message":"NOT_FOUND"}}') == "unknown"
    assert _status("") == "unknown"


def test_status_keeps_the_legacy_wording_rules_for_older_mail():
    # No typed error: behave exactly as the launcher did before the codes.
    assert _status(_LEGACY_NOT_FOUND) == "available"
    assert _status(_LEGACY_AUTH_WALL) == "occupied"
    assert _status(_whois_error(None, "no such agent")) == "available"
    assert _status(_whois_error(None, "unknown agent")) == "available"
    assert _status(_whois_error(None, "does not exist")) == "available"
    assert _status(_whois_error(None, "already authenticated")) == "occupied"
    # The old origin-mismatch text cannot be told apart from the current one,
    # so it stays unknown instead of becoming a free name.
    assert _status(_whois_error(None, _ORIGIN_MESSAGE)) == "unknown"
    assert _status(_whois_error(None, "internal server error")) == "unknown"
    # Some old transports signal the failure with the text envelope alone.
    text_only = (
        '{"jsonrpc":"2.0","id":"1","result":{"content":[{"type":"text",'
        '"text":"Error calling tool \'whois\': Agent \'Free-Bohr\' not found '
        'in project \'/p\'."}]}}'
    )
    assert _status(text_only) == "available"


def test_caller_environment_does_not_reach_the_shell():
    # Run from inside an installed global-mode session, the same stubbed
    # reply must still classify the same way.
    caller = {
        "HOME": "/nonexistent/caller-home",
        "AGENT_NAME": "Caller-Bohr",
        "AGENTSTACK_RUNTIME_MODE": "global",
        "AGENTSTACK_CLIENT_CONFIG": "/nonexistent/client.json",
        "AGENTSTACK_GLOBAL_SERVER_CONFIG": "/nonexistent/server.json",
    }
    with mock.patch.dict(os.environ, caller):
        assert _status(_NOT_FOUND) == "available"
        seen = _run_bash('printf "%s|%s" "$HOME" "${AGENT_NAME-unset}"').stdout
    home, _, agent_name = seen.partition("|")
    assert home != caller["HOME"] and agent_name == "unset", seen


def test_typed_error_wins_over_the_legacy_text():
    # New Mail types the origin mismatch; the message text alone would read as
    # unknown, but the code says the name belongs to another project.
    assert _status(_whois_error("NOT_FOUND", "not found in project")) == "available"
    assert _status(_whois_error("AGENT_ORIGIN_MISMATCH", "not found")) == "occupied"
    assert _status(_whois_error("PROJECT_NOT_FOUND", "not found")) == "unknown"


def test_direct_launch_picker_uses_the_shared_classification():
    # The direct-launch picker used to ignore result.isError, so a tool error
    # with no top-level JSON-RPC error read as a free name.
    assert _child_status(_FOUND) == "occupied"
    assert _child_status(_NOT_FOUND) == "available"
    assert _child_status(_LEGACY_NOT_FOUND) == "available"
    assert _child_status(_whois_error("AGENT_ORIGIN_MISMATCH", _ORIGIN_MESSAGE)) == "occupied"
    assert _child_status(_LEGACY_AUTH_WALL) == "occupied"
    assert _child_status(_whois_error(None, _ORIGIN_MESSAGE)) == "unknown"
    assert _child_status(_whois_error("PERMISSION_ERROR", "authentication failed")) == "unknown"
    assert _child_status(_SERVER_ERROR) == "unknown"
    assert _child_status("") == "unknown"


def test_direct_launch_picker_no_longer_has_its_own_error_rule():
    text = _SPAWN.read_text(encoding="utf-8")
    start = text.index("child_agent_name_status() {")
    end = text.index("\nchild_agent_exists()", start)
    block = text[start:end]
    assert "ags_classify_agent_name_response" in block
    assert "mcp_response_has_error" not in block
    assert "grep -qiE" not in block


def test_status_checks_normalized_name_after_exact_miss():
    with tempfile.TemporaryDirectory() as tmp:
        call_log = pathlib.Path(tmp) / "call.log"
        script = (
            f'source "{_LIB}" >/dev/null 2>&1; '
            'ags_mcp_call() { printf \'%s\\n\' "$*" >> "$CALL_LOG"; '
            'case "$*" in *agent_name=Brave-Hubble*) '
            'printf \'%s\' "$NOT_FOUND_RESPONSE" ;; *) '
            'printf \'%s\' "$FOUND_RESPONSE" ;; esac; }; '
            'ags_agent_name_status "/p" "Brave-Hubble"'
        )
        result = _run_bash(
            script,
            {
                "CALL_LOG": str(call_log),
                "NOT_FOUND_RESPONSE": _NOT_FOUND,
                "FOUND_RESPONSE": _FOUND,
            },
        )

        assert result.stdout.strip() == "occupied"
        assert call_log.read_text(encoding="utf-8").splitlines() == [
            "whois project_key=/p agent_name=Brave-Hubble include_recent_commits=false format=json",
            "whois project_key=/p agent_name=BraveHubble include_recent_commits=false format=json",
        ]


def test_status_prefers_exact_legacy_name_before_normalized_fallback():
    with tempfile.TemporaryDirectory() as tmp:
        call_log = pathlib.Path(tmp) / "call.log"
        script = (
            f'source "{_LIB}" >/dev/null 2>&1; '
            'ags_mcp_call() { printf \'%s\\n\' "$*" >> "$CALL_LOG"; '
            'printf \'%s\' "$STUB_RESPONSE"; }; '
            'ags_agent_name_status "/p" "Zesty-Einstein"'
        )
        result = _run_bash(
            script,
            {"CALL_LOG": str(call_log), "STUB_RESPONSE": _FOUND},
        )

        assert result.stdout.strip() == "occupied"
        assert call_log.read_text(encoding="utf-8").strip() == (
            "whois project_key=/p agent_name=Zesty-Einstein include_recent_commits=false format=json"
        )


def test_picker_refuses_to_hand_out_an_unverifiable_name():
    """Repeated 'unknown' must abort instead of claiming a possibly-live name."""
    script = (
        f'source "{_LIB}" >/dev/null 2>&1; '
        + _STUB +
        'ags_pick_available_agent_name "/p" "" && echo UNEXPECTED_SUCCESS'
    )
    result = _run_bash(
        script,
        {"STUB_RESPONSE": _SERVER_ERROR, "AGENTSTACK_NAME_UNKNOWN_LIMIT": "3"},
        check=False,
    )
    assert result.returncode != 0, result.stdout
    assert "UNEXPECTED_SUCCESS" not in result.stdout
    assert "refusing to pick a name" in result.stderr

    # A preferred name that cannot be verified is likewise not claimed.
    preferred = (
        f'source "{_LIB}" >/dev/null 2>&1; '
        + _STUB +
        'ags_pick_available_agent_name "/p" "" "Live-Bohr" && echo UNEXPECTED_SUCCESS'
    )
    result = _run_bash(preferred, {"STUB_RESPONSE": _SERVER_ERROR}, check=False)
    assert result.returncode != 0
    assert "Live-Bohr" not in result.stdout
    assert "refusing to claim it" in result.stderr


def test_picker_still_returns_a_name_when_the_server_answers():
    """Fail-closed must not brick the normal path: 'not found' means free."""
    script = (
        f'source "{_LIB}" >/dev/null 2>&1; '
        + _STUB +
        'ags_pick_available_agent_name "/p" ""'
    )
    name = _run_bash(script, {"STUB_RESPONSE": _NOT_FOUND}).stdout.strip()
    adjective, separator, scientist = name.partition("-")
    assert separator == "-" and adjective.isalpha() and scientist.isalpha(), name


def _tmux_stub(tmpdir: pathlib.Path, *, collision: bool) -> pathlib.Path:
    """A fake tmux that logs calls and fails rename-session on collision."""
    log = tmpdir / "tmux.log"
    stub = tmpdir / "tmux"
    stub.write_text(
        "#!/bin/bash\n"
        f'echo "$@" >> "{log}"\n'
        'case "$1" in\n'
        '  display-message)\n'
        '    case "$*" in *"#{start_time}"*) echo "1|1|%9|/tmp/fake-tmux" ;;\n'
        '    *) echo "pending-4242" ;; esac ;;\n'
        f'  rename-session) exit {1 if collision else 0} ;;\n'
        f'  has-session) exit {0 if collision else 1} ;;\n'
        "  *) exit 0 ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    return log


def test_tmux_name_collision_never_kills_the_existing_session():
    hook = _ROOT / "hooks" / "set-ghostty-title.sh"
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = pathlib.Path(tmp)
        log = _tmux_stub(tmpdir, collision=True)
        runtime = tmpdir / "runtime"
        result = _run_bash(
            f'"{hook}" Live-Bohr',
            {
                "PATH": f"{tmpdir}{os.pathsep}{_SYSTEM_PATH}",
                "TMUX": "/tmp/fake-tmux,1,0",
                "TMUX_PANE": "%9",
                "AGENTSTACK_RUNTIME_DIR": str(runtime),
                "AGENTSTACK_MANAGED_AGENTS_FILE": str(tmpdir / "managed.txt"),
                "AGENTSTACK_TERMINAL": "none",
            },
            check=False,
        )
        calls = log.read_text(encoding="utf-8") if log.exists() else ""

        # The whole point: the live session keeping the name survives.
        assert "kill-session" not in calls, calls
        # And the collision is not reported as a successful identity claim.
        assert result.returncode != 0, result.stdout
        assert "already exists" in result.stderr
        # Identity metadata must not be published for an unfinalized name.
        assert not list(runtime.rglob("agent_name__9"))


def test_successful_rename_still_records_identity():
    hook = _ROOT / "hooks" / "set-ghostty-title.sh"
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = pathlib.Path(tmp)
        log = _tmux_stub(tmpdir, collision=False)
        runtime = tmpdir / "runtime"
        result = _run_bash(
            f'"{hook}" Fresh-Bohr',
            {
                "PATH": f"{tmpdir}{os.pathsep}{_SYSTEM_PATH}",
                "TMUX": "/tmp/fake-tmux,1,0",
                "TMUX_PANE": "%9",
                "AGENTSTACK_RUNTIME_DIR": str(runtime),
                "AGENTSTACK_MANAGED_AGENTS_FILE": str(tmpdir / "managed.txt"),
                "AGENTSTACK_TERMINAL": "none",
            },
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert "rename-session Fresh-Bohr" in log.read_text(encoding="utf-8")
        record, = runtime.rglob("agent_name__9")
        assert json.loads(record.read_text(encoding="utf-8")) == {"server": [1, 1], "name": "Fresh-Bohr"}


def _main() -> int:
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except AssertionError as exc:
                failures += 1
                print(f"FAIL {name}: {exc}")
    print("\n" + ("ALL PASSED" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_main())
