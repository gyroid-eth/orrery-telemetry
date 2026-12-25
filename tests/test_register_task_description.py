"""Registering again keeps the registered task_description.

A Claude child is pre-registered with its task. SessionStart (startup, resume,
/clear, compaction) and agentstack-reregister register the same identity again,
and Mail overwrites every profile field with what it is sent. These run the
real hook and helper against an isolated Mail server.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from test_peer_mail import _free_ports, _mcp_call, _wait_liveness

ROOT = Path(__file__).resolve().parents[1]
REGISTER_LIB = ROOT / "bin/lib/agentstack-register.sh"
TASK = 'Review PR #12: 日本語, "quotes", a=b and $HOME stay as they are'


@pytest.fixture(scope="module")
def mail(tmp_path_factory):
    root = tmp_path_factory.mktemp("mail")
    home = root / "home"
    home.mkdir()
    port = _free_ports(1)[0]
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "TMPDIR": str(root),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": f"{ROOT}:{ROOT / 'packages/agentstack_mail/src'}",
        "AGENTSTACK_MAIL_ENV_FILE": str(root / "missing.env"),
        "AGENTSTACK_MAIL_DATABASE_URL": f"sqlite+aiosqlite:///{root / 'storage.sqlite3'}",
        "AGENTSTACK_MAIL_STORAGE_ROOT": str(root / "archive"),
        "AGENTSTACK_MAIL_NOTIFICATIONS_ENABLED": "false",
        "AGENTSTACK_MAIL_AGENT_NAME_ENFORCEMENT_MODE": "passthrough",
        "AGENTSTACK_MAIL_MANAGED_LIVENESS": "1",
        "AGENTSTACK_LABEL_PREFIX": "org.agentstack.test.taskdescription",
    }
    with open(root / "server.log", "w", encoding="utf-8") as log:
        proc = subprocess.Popen(
            [sys.executable, "-m", "agentstack_mail.cli", "--host", "127.0.0.1", "--port", str(port)],
            env=env, stdout=log, stderr=subprocess.STDOUT)
    try:
        _wait_liveness(port, proc, log_path=root / "server.log")
        yield port
    finally:
        proc.terminate()
        proc.wait(timeout=30)


def call(port, tool, **arguments):
    ok, payload = _mcp_call(port, tool, arguments)
    assert ok, payload
    return payload


def preregister(port, tmp_path, name, task):
    project = str(tmp_path / "project")
    token = f"fixture-{name}"
    call(port, "ensure_project", human_key=project)
    call(port, "register_agent", project_key=project, program="claude-code", model="test-model",
         name=name, task_description=task, registration_token=token)
    return project, token


def child_env(port, tmp_path, project, name, token, **extra):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    return {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "AGENT_NAME": name,
        "AGENTSTACK_RESERVED_IDENTITY": "1",
        "CHILD_REGISTRATION_TOKEN": token,
        "AGENTSTACK_PROJECT_KEY": project,
        "AGENTSTACK_MCP_URL": f"http://127.0.0.1:{port}/mcp",
        "AGENTSTACK_MAIL_HTTP_BEARER_MODE": "disabled",
        "AGENTSTACK_RUNTIME_DIR": str(tmp_path / "runtime"),
        "AGENTSTACK_HOOKS_DIR": str(ROOT / "hooks"),
        "AGENTSTACK_REGISTER_LIB": str(REGISTER_LIB),
        "AGENTSTACK_PYTHON": sys.executable,
        **extra,
    }


def profile(port, project, name):
    return call(port, "whois", project_key=project, agent_name=name, include_recent_commits=False)


def run_hook(env, tmp_path, source):
    payload = {"session_id": "fixture-session", "hook_event_name": "SessionStart",
               "cwd": str(tmp_path), "source": source}
    result = subprocess.run(["/bin/bash", str(ROOT / "hooks/session-start-reminder.sh")],
                            input=json.dumps(payload), capture_output=True, text=True,
                            timeout=120, env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr


def run_reregister(env, tmp_path, name):
    result = subprocess.run(["/bin/bash", str(ROOT / "bin/agentstack-reregister"), name, "claude-code"],
                            capture_output=True, text=True, timeout=120, env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("way", ["startup", "child-startup", "resume", "clear", "compact", "reregister"])
def test_registering_again_keeps_the_task(mail, tmp_path, way):
    name = "Keep" + way.title().replace("-", "")
    project, token = preregister(mail, tmp_path, name, TASK)
    # A different model proves that the registration really happened again.
    env = child_env(mail, tmp_path, project, name, token, CLAUDE_CHILD_MODEL="second-model",
                    AGENTSTACK_REREGISTER_MODEL="second-model")
    if way == "reregister":
        run_reregister(env, tmp_path, name)
    elif way == "child-startup":  # A new child reads its profile once, before the health check.
        run_hook({**env, "PARENT_AGENT": "FixtureParent", "CLAUDE_CHILD_MCP_CONFIG": "/fixture/mcp.json"}, tmp_path, "startup")
    else:
        run_hook(env, tmp_path, way)
    after = profile(mail, project, name)
    assert after["model_raw"] == "second-model"
    assert after["task_description"] == TASK


def test_an_empty_task_still_gets_the_default(mail, tmp_path):
    project, token = preregister(mail, tmp_path, "EmptyTask", "")
    run_hook(child_env(mail, tmp_path, project, "EmptyTask", token), tmp_path, "startup")
    assert profile(mail, project, "EmptyTask")["task_description"] == f"Claude session in {tmp_path}"


def register_directly(env, tmp_path, project, name, mode, prelude=""):
    script = (f'source "{REGISTER_LIB}"\n{prelude}\n'
              f'ags_register_session "$1" claude-code test-model cc "$2" "$3" {mode} >/dev/null')
    result = subprocess.run(["/bin/bash", "-c", script, "_", project, str(tmp_path), name],
                            capture_output=True, text=True, timeout=120, env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr


def test_a_new_identity_gets_the_default(mail, tmp_path):
    project, _ = preregister(mail, tmp_path, "Bystander", TASK)
    env = child_env(mail, tmp_path, project, "Newcomer", "fixture-Newcomer")
    register_directly(env, tmp_path, project, "Newcomer", "reserved")
    assert profile(mail, project, "Newcomer")["task_description"] == f"Claude session in {tmp_path}"


OTHER = json.dumps({"result": {"structuredContent": {
    "name": "SomebodyElse", "program": "claude-code", "task_description": "their task"}}})


@pytest.mark.parametrize(("name", "whois"), [
    ("Mismatched", f"printf '%s' '{OTHER}'"),
    ("TimedOut", "return 28"),
    ("Garbled", "printf '%s' 'not json'"),
])
def test_an_unreadable_profile_neither_stops_nor_borrows(mail, tmp_path, name, whois):
    """Registration still happens, with the default and nobody else's task."""
    project, token = preregister(mail, tmp_path, name, TASK)
    env = child_env(mail, tmp_path, project, name, token)
    prelude = ('eval "real_$(declare -f ags_mcp_call_with_timeout)"\n'
               f"ags_mcp_call_with_timeout() {{ if [[ $2 == whois ]]; then {whois}; "
               'else real_ags_mcp_call_with_timeout "$@"; fi; }')
    register_directly(env, tmp_path, project, name, "reserved", prelude)
    after = profile(mail, project, name)
    assert after["model_raw"] == "test-model"
    assert after["task_description"] == f"Claude session in {tmp_path}"
