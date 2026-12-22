#!/usr/bin/env python3
"""Regression tests for child cleanup identity isolation."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "hooks" / "cleanup-child-agent.sh"


@contextmanager
def _arrange_child_state(tmp_path: Path, *, fail_method=None):
    hooks = tmp_path / "hooks"
    runtime = tmp_path / "runtime"
    state_dir = runtime / "child-agents"
    hooks.mkdir()
    state_dir.mkdir(parents=True)

    agent_name = "Other-Agent"
    (hooks / "resolve-agent-name.sh").write_text(
        f'RESOLVED_AGENT="{agent_name}"\n', encoding="utf-8"
    )
    state_file = state_dir / f"{agent_name}.json"
    state_file.write_text(
        json.dumps(
            {
                "project_key": "/test/project",
                "registration_token": "test-registration-token",
            }
        ),
        encoding="utf-8",
    )
    token_file = runtime / f"agent_token_{agent_name}"
    token_file.write_text("test-registration-token", encoding="utf-8")
    mcp_config = state_dir / f"{agent_name}.mcp.json"
    mcp_config.write_text("{}", encoding="utf-8")
    codex_home = state_dir / f"{agent_name}.codex-home"
    codex_home.mkdir()
    managed_file = runtime / "managed_agents.txt"
    managed_file.write_text(f"{agent_name}\n", encoding="utf-8")

    env = os.environ.copy()
    for inherited_name in (
        "AGENT_NAME",
        "PROJECT_KEY",
        "AGENTSTACK_PROJECT_KEY",
        "CHILD_REGISTRATION_TOKEN",
        "MCP_AGENT_MAIL_TOKEN",
        "AGENTSTACK_MAIL_ENV",
        "MCP_URL",
    ):
        env.pop(inherited_name, None)
    env.update(
        {
            "AGENTSTACK_HOOKS_DIR": str(hooks),
            "AGENTSTACK_RUNTIME_DIR": str(runtime),
            "AGENTSTACK_MANAGED_AGENTS_FILE": str(managed_file),
            "AGENTSTACK_MAIL_HTTP_BEARER_MODE": "disabled",
            "AGENTSTACK_MCP_URL": "http://127.0.0.1:1/mcp",
        }
    )
    guidance = [Path(str(mcp_config) + suffix) for suffix in (".system.md", ".subagent.json")]
    for path in guidance:
        path.write_text("fixture")
    artifacts = [state_file, token_file, mcp_config, *guidance, codex_home]
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            request=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            method=request['params']['name']
            if method == fail_method:
                result={'isError':True,'content':[{'type':'text','text':'synthetic failure'}]}
            elif method == 'release_file_reservations':
                result={'released':0}
            elif method == 'retire_agent':
                result={'status':'retired','agent_name':agent_name,'project_key':'/test/project'}
            elif method == 'whois':
                result={'name':agent_name,'retired_at':'2026-10-20T00:00:00Z'}
            else:
                raise AssertionError(method)
            body=json.dumps({'result':result}).encode()
            self.send_response(200);self.end_headers();self.wfile.write(body)
        def log_message(self,*args):pass
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    env['AGENTSTACK_MCP_URL']='http://127.0.0.1:'+str(server.server_port)+'/mcp'
    try:
        yield agent_name, env, artifacts
    finally:
        server.shutdown();server.server_close();thread.join(timeout=5)


def test_cleanup_rpc_failure_keeps_recovery_files(tmp_path: Path) -> None:
    # Routine transport/tool errors must not erase a still-owned identity.
    for method in ('release_file_reservations', 'retire_agent', 'whois'):
        case = tmp_path / method
        case.mkdir()
        with _arrange_child_state(case, fail_method=method) as (name, env, artifacts):
            result = subprocess.run(['/bin/bash', str(HOOK), name], cwd=ROOT, env=env,
                                    capture_output=True, text=True, timeout=30)
            assert result.returncode != 0
            assert all(path.exists() for path in artifacts)
            assert 'keeping private state' in result.stderr


def test_cleanup_without_explicit_identity_does_not_retire_resolved_agent(
    tmp_path: Path,
) -> None:
    """Ambient resolver state must never select another agent for cleanup."""
    with _arrange_child_state(tmp_path) as (agent_name, env, artifacts):
        result = subprocess.run(
            ["/bin/bash", str(HOOK)],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

        assert result.returncode == 0, result.stderr
        assert all(path.exists() for path in artifacts)
        managed_file = Path(env["AGENTSTACK_MANAGED_AGENTS_FILE"])
        assert managed_file.read_text(encoding="utf-8") == f"{agent_name}\n"


def test_cleanup_with_argument_still_cleans_named_child(tmp_path: Path) -> None:
    with _arrange_child_state(tmp_path) as (agent_name, env, artifacts):
        result = subprocess.run(
            ["/bin/bash", str(HOOK), agent_name],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

        assert result.returncode == 0, result.stderr
        assert not any(path.exists() for path in artifacts)


def test_cleanup_warns_before_deleting_real_codex_sessions(tmp_path: Path) -> None:
    with _arrange_child_state(tmp_path) as (agent_name, env, artifacts):
        sessions = artifacts[-1] / "sessions"
        sessions.mkdir()
        (sessions / "rollout.jsonl").write_text("legacy transcript\n", encoding="utf-8")
        result = subprocess.run(
            ["/bin/bash", str(HOOK), agent_name], cwd=ROOT, env=env,
            capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, result.stderr
        assert "WARNING: deleting unshared Codex sessions" in result.stderr
        assert str(sessions) in result.stderr and "conversation history may be lost" in result.stderr
        assert not artifacts[-1].exists()


def test_cleanup_keeps_symlinked_codex_sessions_without_warning(tmp_path: Path) -> None:
    with _arrange_child_state(tmp_path) as (agent_name, env, artifacts):
        shared = tmp_path / "source-codex" / "sessions"
        shared.mkdir(parents=True)
        transcript = shared / "rollout.jsonl"
        transcript.write_text("shared transcript\n", encoding="utf-8")
        (artifacts[-1] / "sessions").symlink_to(shared, target_is_directory=True)
        result = subprocess.run(
            ["/bin/bash", str(HOOK), agent_name], cwd=ROOT, env=env,
            capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, result.stderr
        assert "deleting unshared Codex sessions" not in result.stderr
        assert not artifacts[-1].exists()
        assert transcript.read_text() == "shared transcript\n"


def test_cleanup_with_entry_environment_still_cleans_child(tmp_path: Path) -> None:
    with _arrange_child_state(tmp_path) as (agent_name, env, artifacts):
        env["AGENT_NAME"] = agent_name
        result = subprocess.run(
            ["/bin/bash", str(HOOK)],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

        assert result.returncode == 0, result.stderr
        assert not any(path.exists() for path in artifacts)


def test_invalid_child_state_fails_loudly_without_partial_cleanup(
    tmp_path: Path,
) -> None:
    with _arrange_child_state(tmp_path) as (agent_name, env, artifacts):
        artifacts[0].write_text("{not-json", encoding="utf-8")
        result = subprocess.run(
            ["/bin/bash", str(HOOK), agent_name],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

        assert result.returncode != 0
        assert "could not read child state" in result.stderr
        assert all(path.exists() for path in artifacts)


def _main() -> int:
    failures = 0
    for name, function in sorted(globals().items()):
        if not name.startswith("test_") or not callable(function):
            continue
        with tempfile.TemporaryDirectory() as tmp:
            try:
                function(Path(tmp))
                print(f"PASS {name}")
            except AssertionError as exc:
                failures += 1
                print(f"FAIL {name}: {exc}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_main())
