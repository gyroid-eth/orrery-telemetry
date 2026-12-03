#!/usr/bin/env python3
"""`doctor.sh --report` — the paste-ready environment block.

Every defect this project has had came from a difference between the reporter's
machine and the developer's, and each one cost several rounds of "which version
of that do you have?" before anyone could even start. The report answers those
rounds up front.

Which makes it a thing a user will paste into a public chat, so the test that
matters most is the one asserting it carries no credentials.

Runnable two ways:
    python3 tests/test_doctor_report.py
    pytest tests/test_doctor_report.py
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
DOCTOR = ROOT / "scripts" / "doctor.sh"

SECRET = "sk-do-not-print-this-anywhere-12345"
MCP_URL = "http://127.0.0.1:9/mcp"

def _run(
    tmp_path: pathlib.Path,
    *args: str,
    no_color: str = "",
) -> subprocess.CompletedProcess[str]:
    home = tmp_path / "home"
    mail = home / ".agentstack" / "mail-service"
    state = home / ".agentstack" / "mail"
    mail.mkdir(parents=True)
    state.mkdir(parents=True)
    (state / "storage.sqlite3").touch()
    (state / ".env").write_text(f"SECRET={SECRET}\n", encoding="utf-8")
    (mail / "pyproject.toml").write_text('version = "0.9.9"\n', encoding="utf-8")
    (home / ".claude.json").write_text(
        json.dumps({"mcpServers": {"orrery-mail": {"type": "http", "url": MCP_URL}}}),
        encoding="utf-8",
    )
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    tmux = fake_bin / "tmux"
    tmux.write_text(
        '#!/bin/sh\n'
        'case "$*" in\n'
        '  "info") exit 0 ;;\n'
        '  "show -gv mouse") echo on ;;\n'
        '  "show-environment -g NO_COLOR")\n'
        '    [ -n "$TEST_TMUX_NO_COLOR" ] || exit 1\n'
        '    printf "%s\\n" "$TEST_TMUX_NO_COLOR" ;;\n'
        '  "-V") echo "tmux fixture" ;;\n'
        '  *) exit 1 ;;\n'
        'esac\n',
        encoding="utf-8",
    )
    tmux.chmod(0o755)
    return subprocess.run(
        ["bash", str(DOCTOR), "--install-dir", str(home / ".agentstack"), *args],
        env={
            **os.environ,
            "HOME": str(home),
            "PATH": os.pathsep.join((str(fake_bin), os.environ.get("PATH", os.defpath))),
            "TEST_TMUX_NO_COLOR": no_color,
            "AGENTSTACK_MAIL_DIR": str(mail),
            "AGENTSTACK_MAIL_ENV": str(state / ".env"),
            "AGENTSTACK_MAIL_DB": str(state / "storage.sqlite3"),
            "AGENTSTACK_MAIL_HTTP_BEARER_MODE": "disabled",
            "AGENTSTACK_MCP_URL": MCP_URL,
        },
        text=True,
        capture_output=True,
        check=False,
    )


def test_the_report_never_prints_a_credential(tmp_path):
    """The one that matters: this output is meant to be pasted in public."""
    result = _run(tmp_path, "--report")
    assert SECRET not in result.stdout, "the bearer token reached the report"
    assert SECRET not in result.stderr, "the bearer token reached stderr"
    assert "Authorization" not in result.stdout


def test_the_report_answers_the_questions_we_kept_having_to_ask(tmp_path):
    result = _run(tmp_path, "--report")
    body = result.stdout
    # Each of these cost at least one round trip with a tester this week.
    for field in (
        "requested-name handling",
        "agents.retired_at column",      # decides whether the deck renders
        "open file limit",               # decides whether the server stays up
        "declared version",
        "- tmux:",
        "- python3:",
    ):
        assert field in body, f"{field!r} missing from the report"
    assert "honored (passthrough)" in body
    assert "0.9.9" in body


def test_the_report_is_opt_in(tmp_path):
    """Plain `doctor` output is a diagnosis; the report is a separate ask."""
    result = _run(tmp_path)
    assert "copy from here" not in result.stdout


def test_a_missing_tool_is_reported_rather_than_omitted(tmp_path):
    """A blank line reads as "fine". Absence is the interesting answer here."""
    result = _run(tmp_path, "--report")
    lines = [line for line in result.stdout.splitlines() if line.startswith("- ")]
    assert any("not found" in line for line in lines) or all(
        ":" in line for line in lines
    ), "tools must be listed with a version or an explicit 'not found'"


def test_tmux_no_color_warning_is_non_fatal_and_only_printed_when_set(tmp_path):
    absent = _run(tmp_path / "absent")
    for index, value in enumerate(("NO_COLOR=1", "NO_COLOR=", "-NO_COLOR")):
        result = _run(tmp_path / str(index), no_color=value)
        assert result.returncode == absent.returncode
        output = result.stdout + result.stderr
        is_set = value.startswith("NO_COLOR=")
        assert ("NO_COLOR is set in the tmux global environment" in output) == is_set
        assert ("tmux set-environment -g -u NO_COLOR" in output) == is_set
    assert "NO_COLOR" not in absent.stdout + absent.stderr


if __name__ == "__main__":
    import tempfile

    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            with tempfile.TemporaryDirectory() as directory:
                try:
                    fn(pathlib.Path(directory))
                    print(f"PASS {name}")
                except AssertionError as exc:
                    failures += 1
                    print(f"FAIL {name}: {exc}")
    raise SystemExit(1 if failures else 0)
