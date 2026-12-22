"""A pre-registered child gets a session index too.

The session index (`runtime/session_index/<agent_id>.json`) is what lets the
dashboard resume the exact transcript of an agent. It was written only by the
PostToolUse hook on register_agent, so a child that spawn_child.sh pre-registers
and that the SessionStart hook re-registers from the shell never had one, and
"resume" for a retired child fell back to guessing by name counts -- the
parent's transcript mentions the child as often as the child's own does (WSL2
Ubuntu, 2026-09-07: "会話ログが見つからず再開できません").
"""
from __future__ import annotations

import http.server
import json
import subprocess
import threading
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
HOOK = REPO_ROOT / "hooks" / "session-start-reminder.sh"
AGENT_ID = 77
CHILD = "CozyPlanck"


class _Mail(http.server.BaseHTTPRequestHandler):
    """Simulate a profile read and the effect of re-registering its name."""

    calls: list[str] = []
    echo_token = True
    profile: dict

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        req = json.loads(self.rfile.read(length) or b"{}")
        params = req.get("params") or {}
        name = params.get("name")
        args = params.get("arguments") or {}
        _Mail.calls.append(name)
        if name == "health_check":
            result = {"structuredContent": {"status": "ok"}}
        elif name == "whois" and _Mail.profile:
            assert args["include_recent_commits"] is False
            result = {"structuredContent": {"name": args["agent_name"], **_Mail.profile}}
        elif name == "ensure_project":
            result = {"structuredContent": {"id": 1}}
        elif name == "register_agent":
            _Mail.register_args.append(dict(args))
            _Mail.profile.update({key: args[key] for key in ("program", "model", "task_description")})
            result = {"structuredContent": {
                "id": AGENT_ID, "name": args.get("name"),
                "registration_token": args.get("registration_token", ""),
            }}
            if not _Mail.echo_token:
                del result["structuredContent"]["registration_token"]
        else:
            result = None
        body = json.dumps(
            {"jsonrpc": "2.0", "id": req.get("id"), "result": result}
            if result is not None else
            {"jsonrpc": "2.0", "id": req.get("id"),
             "error": {"code": -32601, "message": f"unknown tool {name!r}"}}
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        self.send_response(406)
        self.end_headers()

    def log_message(self, *_args: object) -> None:
        return


@pytest.fixture()
def mail() -> object:
    _Mail.calls = []
    _Mail.register_args = []
    _Mail.profile = {"program": "claude-code"}
    server = http.server.HTTPServer(("127.0.0.1", 0), _Mail)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        host, port = server.server_address[:2]
        yield f"http://{host}:{port}/mcp"
    finally:
        server.shutdown()
        server.server_close()


def _run_child_session_start(
    tmp_path: Path, mcp_url: str, *, with_transcript: bool = True, source: str = "startup",
    extra_env: dict | None = None, ancestry: tuple[tuple[str, str], ...] | None = None,
):
    runtime = tmp_path / "runtime"
    runtime.mkdir(exist_ok=True)
    # spawn_child.sh leaves the child's owner token here before the session starts.
    (runtime / f"agent_token_{CHILD}").write_text("tok-child\n", encoding="utf-8")
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    tmux = fake_bin / "tmux"
    tmux.write_text(f"#!/bin/bash\necho {CHILD}\n", encoding="utf-8")
    tmux.chmod(0o755)
    if ancestry is not None:
        ps = fake_bin / "ps"
        ps.write_text(
            "#!/usr/bin/env python3\n"
            "import os, sys\n"
            "if sys.argv[1:3] != ['-ww', '-p']:\n"
            "    os.execv('/bin/ps', ['/bin/ps', *sys.argv[1:]])\n"
            f"ancestry = {ancestry!r}\n"
            "pid = int(sys.argv[3])\n"
            "level = pid - 5000001 if pid >= 5000002 else 0\n"
            "if level >= len(ancestry):\n"
            "    raise SystemExit(1)\n"
            "comm, args = ancestry[level]\n"
            "if not comm:\n"
            "    raise SystemExit(1)\n"
            "parent = 5000002 + level if level + 1 < len(ancestry) else 1\n"
            "print(args if sys.argv[5] == 'args=' else f'{parent} {comm}')\n",
            encoding="utf-8",
        )
        ps.chmod(0o755)
    project = tmp_path / "project"
    project.mkdir()
    transcript = tmp_path / "claude" / "projects" / "-p" / "abc123.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text("{}\n", encoding="utf-8")
    payload = {"session_id": "sess-child-1", "hook_event_name": "SessionStart", "cwd": str(project), "source": source}
    if with_transcript:
        payload["transcript_path"] = str(transcript)
    env = {
        "PATH": f"{fake_bin}:/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(tmp_path / "home"),
        "AGENT_NAME": CHILD,
        "AGENTSTACK_RESERVED_IDENTITY": "1",
        "PROJECT_KEY": str(project),
        "AGENTSTACK_PROJECT_KEY": str(project),
        "AGENTSTACK_MCP_URL": mcp_url,
        "AGENTSTACK_MAIL_HTTP_BEARER_MODE": "disabled",
        "AGENTSTACK_RUNTIME_DIR": str(runtime),
        "AGENTSTACK_HOOKS_DIR": str(REPO_ROOT / "hooks"),
        "AGENTSTACK_REGISTER_LIB": str(REPO_ROOT / "bin" / "lib" / "agentstack-register.sh"),
        "CLAUDECODE": "1",
        "TMUX_PANE": "%42",
    }
    env.update(extra_env or {})
    (tmp_path / "home").mkdir()
    result = subprocess.run(
        ["/bin/bash", str(HOOK)], input=json.dumps(payload),
        capture_output=True, text=True, timeout=60, env=env,
    )
    assert result.returncode == 0, result.stderr
    return result, runtime, transcript


def test_shell_registration_keeps_the_model_the_parent_chose(mail: str, tmp_path: Path) -> None:
    """spawn_child.sh passes CLAUDE_CHILD_MODEL; the re-registration must not
    replace it with the program name. With "claude-code" as the model the
    dashboard derives no provider: no logo, and a chip reading CLAUDE-CODE
    (seen on WSL2, where no pane model is parsed to rescue it)."""
    _run_child_session_start(tmp_path, mail, extra_env={"CLAUDE_CHILD_MODEL": "claude-sonnet-5"})
    assert _Mail.register_args and _Mail.register_args[-1]["model"] == "claude-sonnet-5", _Mail.register_args


def test_shell_registration_without_a_handed_model_still_names_the_program(mail: str, tmp_path: Path) -> None:
    _run_child_session_start(tmp_path, mail)
    assert _Mail.register_args and _Mail.register_args[-1]["model"] == "claude-code", _Mail.register_args


@pytest.mark.parametrize("source", ["startup", "resume"])
def test_shell_registration_writes_the_session_index(mail: str, tmp_path: Path, source: str) -> None:
    result, runtime, transcript = _run_child_session_start(tmp_path, mail, source=source, ancestry=(
        ("/bin/sh", ""), ("claude", ""), ("/bin/zsh", ""), ("tmux: server", ""),
    ))
    assert "register_agent" in _Mail.calls, _Mail.calls
    assert "already registered" in result.stdout, result.stdout
    assert (runtime / f"agent_token_{CHILD}").read_bytes() == b"tok-child"
    record = json.loads((runtime / "session_index" / f"{AGENT_ID}.json").read_text(encoding="utf-8"))
    assert record["agent_name"] == CHILD
    assert record["session_id"] == "sess-child-1"
    assert record["transcript_path"] == str(transcript)
    assert record["schema_version"] == 2 and record["binding_kind"] == "self"
    assert record["registered_by"] == CHILD, "the child bound itself, not a parent"


def test_nested_claude_keeps_the_parent_token_and_session_index(mail: str, tmp_path: Path) -> None:
    index = tmp_path / "runtime" / "session_index" / f"{AGENT_ID}.json"
    index.parent.mkdir(parents=True)
    parent_record = b'{"session_id":"parent-session"}\n'
    index.write_bytes(parent_record)

    result, runtime, _ = _run_child_session_start(tmp_path, mail, with_transcript=False, ancestry=(
        ("/bin/bash", ""),
        ("2.1.300", "/home/example/.local/share/claude/versions/2.1.300 -p"),
        ("/bin/zsh", ""),
        ("/home/example/.local/share/claude/versions/2.1.299", ""),
    ))

    assert _Mail.calls == []
    assert (runtime / f"agent_token_{CHILD}").read_bytes() == b"tok-child\n"
    assert index.read_bytes() == parent_record
    assert result.stdout == ""


def test_claude_nested_in_agy_preserves_the_live_parent(mail: str, tmp_path: Path, monkeypatch) -> None:
    from dashboard import server

    parent = {"name": CHILD, "program": "antigravity", "model": "gemini-fixture",
              "task_description": "Parent task", "last_active": 0}
    _Mail.profile = parent.copy()
    index = tmp_path / "runtime" / "session_index" / f"{AGENT_ID}.json"
    index.parent.mkdir(parents=True)
    index.write_bytes(b'{"session_id":"parent-session"}\n')
    env_file = tmp_path / "claude.env"
    result, runtime, _ = _run_child_session_start(tmp_path, mail, ancestry=(
        ("/bin/sh", ""), ("claude", ""), ("/bin/zsh", ""), ("agy", ""),
    ), extra_env={"CLAUDE_ENV_FILE": str(env_file)})

    assert _Mail.calls == ["health_check", "whois"]
    assert _Mail.profile == parent
    assert (runtime / f"agent_token_{CHILD}").read_bytes() == b"tok-child\n"
    assert index.read_bytes() == b'{"session_id":"parent-session"}\n'
    assert not (runtime / "live-sessions").exists()
    assert not env_file.exists()
    assert result.stdout == ""

    pane = {"cmd": "agy", "title": "", "pane_pid": 123}
    tree = ({123: "agy"}, {})
    _, category, running, _ = server._tmux_row_state(CHILD, pane, _Mail.profile, tree)
    assert server._is_live_roster_row({"category": category, "running": running})

    monkeypatch.setattr(server, "_raw_graph", lambda: {"nodes": [_Mail.profile.copy()]})
    monkeypatch.setattr(server, "tmux_state", lambda: {CHILD: pane})
    monkeypatch.setattr(server, "_process_tree_snapshot", lambda: tree)
    for attr in ("_codex_app_runtimes", "_deliverables_index", "_annotations", "_name_substitutions", "_persistent_profiles"):
        monkeypatch.setattr(server, attr, dict)
    monkeypatch.setattr(server, "_agent_runtime", lambda *_: {})
    monkeypatch.setattr(server, "_provider_stall_view", lambda *_: None)
    graph = server.graph_payload(days=7, show_all=False)
    assert [(node["name"], node["state"]) for node in graph["nodes"]] == [(CHILD, "run")]


@pytest.mark.parametrize("source, echo_token", [("startup", False), ("startup", True), ("resume", True)])
def test_reserved_child_refreshes_owner_and_index(mail, tmp_path, monkeypatch, source, echo_token):
    monkeypatch.setattr(_Mail, "echo_token", echo_token)
    _, runtime, transcript = _run_child_session_start(
        tmp_path, mail, source=source,
        extra_env={"PARENT_AGENT": "Parent", "CLAUDE_CHILD_MCP_CONFIG": "fixture"})
    assert _Mail.calls.count("whois") == _Mail.calls.count("register_agent") == 1
    assert ("health_check" in _Mail.calls) == ("ensure_project" in _Mail.calls) == (source == "resume")
    assert _Mail.register_args[0]["registration_token"] == "tok-child"
    record = json.loads((runtime / "session_index" / f"{AGENT_ID}.json").read_text())
    assert record["transcript_path"] == str(transcript)


def test_child_stalled_profile_probe_returns_to_health_check(mail, tmp_path, monkeypatch):
    original = _Mail.do_POST
    disconnected = []

    def stall_first_request(self):
        if _Mail.calls:
            return original(self)
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        _Mail.calls.append(request["params"]["name"])
        # Bound even a regression to a few seconds. Only the client can
        # close first here: the server never sends a response.
        self.connection.settimeout(3)
        try:
            disconnected.append(self.connection.recv(1) == b"")
        except TimeoutError:
            disconnected.append(False)

    monkeypatch.setattr(_Mail, "do_POST", stall_first_request)
    _run_child_session_start(
        tmp_path, mail, extra_env={"PARENT_AGENT": "Parent", "CLAUDE_CHILD_MCP_CONFIG": "fixture"})
    assert disconnected == [True]
    assert _Mail.calls[:3] == ["whois", "health_check", "whois"]
    assert _Mail.calls.count("register_agent") == 1


def test_child_wrong_provider_never_touches_lease_or_registration(mail, tmp_path):
    _Mail.profile = {"program": "codex"}
    _, runtime, _ = _run_child_session_start(
        tmp_path, mail, extra_env={"PARENT_AGENT": "Parent", "CLAUDE_CHILD_MCP_CONFIG": "fixture"})
    assert _Mail.calls == ["whois"]
    assert not (runtime / "live-sessions").exists()


def test_child_unconfirmed_profile_keeps_liveness_diagnostic(mail, tmp_path):
    _Mail.profile = {}
    result, runtime, _ = _run_child_session_start(
        tmp_path, mail, extra_env={"PARENT_AGENT": "Parent", "CLAUDE_CHILD_MCP_CONFIG": "fixture"})
    assert "health_check" in _Mail.calls and "register_agent" not in _Mail.calls
    assert "provider を確認できなかった" in result.stdout
    assert not (runtime / "live-sessions").exists()


def test_unconfirmed_provider_skips_registration(mail: str, tmp_path: Path) -> None:
    _Mail.profile = {}
    result, runtime, _ = _run_child_session_start(tmp_path, mail)
    assert _Mail.calls == ["health_check", "whois"]
    assert "provider を確認できなかった" in result.stdout
    assert not (runtime / "session_index").exists()


def test_mail_disabled_skips_profile_lookup_and_registration(mail: str, tmp_path: Path) -> None:
    result, runtime, _ = _run_child_session_start(tmp_path, mail, source="resume",
                                                  extra_env={"AGENTSTACK_MAIL_DISABLED": "1"})
    assert _Mail.calls == []
    assert result.stdout == ""
    assert not (runtime / "session_index").exists()


def test_claude_nested_in_codex_skips_the_global_entry(mail: str, tmp_path: Path) -> None:
    result, runtime, _ = _run_child_session_start(tmp_path, mail, ancestry=(
        ("node", "node /opt/npm/node_modules/@anthropic-ai/claude-code/cli.js -p"),
        ("/bin/bash", ""), ("codex", ""),
    ), extra_env={"AGENTSTACK_CLIENT_CONFIG": str(tmp_path / "missing-client-config.json")})

    assert result.stdout == ""
    assert _Mail.calls == []
    assert (runtime / f"agent_token_{CHILD}").read_bytes() == b"tok-child\n"
    assert not (runtime / "session_index").exists()


def test_unavailable_ancestry_preserves_shell_registration(mail: str, tmp_path: Path) -> None:
    _, runtime, _ = _run_child_session_start(tmp_path, mail, ancestry=(("claude", ""), ("", "")))

    assert "register_agent" in _Mail.calls
    record = json.loads((runtime / "session_index" / f"{AGENT_ID}.json").read_text())
    assert record["session_id"] == "sess-child-1"


def test_the_index_is_exact_authority_for_the_dashboard(mail: str, tmp_path: Path, monkeypatch) -> None:
    _, runtime, transcript = _run_child_session_start(tmp_path, mail)
    import dashboard.server as server

    monkeypatch.setattr(server, "SESSION_INDEX_DIR", str(runtime / "session_index"))
    monkeypatch.setattr(server, "_agent_id_for_name", lambda name: AGENT_ID if name == CHILD else None)
    assert server._indexed_transcript(CHILD) == str(transcript)


def test_no_transcript_path_means_no_false_index(mail: str, tmp_path: Path) -> None:
    """The null case: a payload without a transcript writes a record that
    names no file, and the dashboard then falls back rather than resuming
    a path that does not exist."""
    _, runtime, _ = _run_child_session_start(tmp_path, mail, with_transcript=False)
    record = json.loads((runtime / "session_index" / f"{AGENT_ID}.json").read_text(encoding="utf-8"))
    assert record["transcript_path"] == ""


def _run_hijack_case(
    tmp_path: Path, mcp_url: str, *, agent_name: str = "AlphaCurie", source: str = "startup",
    tmux_pane: str = "%42", tmux_pane_pid: str = "5000099",
    ancestry: dict[int, tuple[int, str, str]], lease_pids: tuple[int, ...] = (),
):
    runtime = tmp_path / "runtime"
    runtime.mkdir(exist_ok=True)
    (runtime / f"agent_token_{agent_name}").write_text("tok-alpha\n", encoding="utf-8")
    index = runtime / "session_index" / f"{AGENT_ID}.json"
    index.parent.mkdir(parents=True, exist_ok=True)
    original_index = b'{"session_id":"real-agent-session","agent_name":"AlphaCurie"}\n'
    index.write_bytes(original_index)
    for lpid in lease_pids:
        holder = runtime / "live-sessions" / agent_name
        holder.mkdir(parents=True, exist_ok=True)
        (holder / str(lpid)).write_bytes(b"")
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir(exist_ok=True)
    tmux = fake_bin / "tmux"
    tmux.write_text(
        "#!/bin/bash\n"
        'for arg in "$@"; do\n'
        '  if [[ "$arg" == "#{pane_pid}" ]]; then\n'
        f'    [[ -n "{tmux_pane_pid}" ]] && echo "{tmux_pane_pid}"\n'
        "    exit 0\n"
        "  fi\n"
        "done\n"
        f"echo {agent_name}\n",
        encoding="utf-8",
    )
    tmux.chmod(0o755)
    ps = fake_bin / "ps"
    ps.write_text(
        "#!/usr/bin/env python3\n"
        "import os, sys\n"
        "if sys.argv[1:3] != ['-ww', '-p']:\n"
        "    os.execv('/bin/ps', ['/bin/ps', *sys.argv[1:]])\n"
        f"ancestry = {ancestry!r}\n"
        "pid = int(sys.argv[3])\n"
        "if pid not in ancestry:\n"
        "    raise SystemExit(1)\n"
        "parent, comm, args = ancestry[pid]\n"
        "print(args if sys.argv[5] == 'args=' else f'{parent} {comm}')\n",
        encoding="utf-8",
    )
    ps.chmod(0o755)
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    transcript = tmp_path / "external.jsonl"
    transcript.write_text("{}\n", encoding="utf-8")
    payload = {
        "session_id": "sess-external-1", "hook_event_name": "SessionStart",
        "cwd": str(project), "source": source, "transcript_path": str(transcript),
    }
    env = {
        "PATH": f"{fake_bin}:/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(tmp_path / "home"),
        "AGENT_NAME": agent_name,
        "PROJECT_KEY": str(project),
        "AGENTSTACK_PROJECT_KEY": str(project),
        "AGENTSTACK_MCP_URL": mcp_url,
        "AGENTSTACK_MAIL_HTTP_BEARER_MODE": "disabled",
        "AGENTSTACK_RUNTIME_DIR": str(runtime),
        "AGENTSTACK_HOOKS_DIR": str(REPO_ROOT / "hooks"),
        "AGENTSTACK_REGISTER_LIB": str(REPO_ROOT / "bin" / "lib" / "agentstack-register.sh"),
        "CLAUDECODE": "1",
    }
    if tmux_pane:
        env["TMUX_PANE"] = tmux_pane
    (tmp_path / "home").mkdir(exist_ok=True)
    # Patch the root PID key in fake ps to match the real parent PID of bash.
    ps_wrapper = fake_bin / "ps"
    ps_body = ps_wrapper.read_text(encoding="utf-8").replace(
        "pid = int(sys.argv[3])\n",
        "pid = int(sys.argv[3])\nroot = int(os.environ['FAKE_ROOT_PID'])\n"
        "if pid == root: pid = 5000001\n",
    )
    ps_wrapper.write_text(ps_body, encoding="utf-8")
    import os as _os
    env["FAKE_ROOT_PID"] = str(_os.getpid())
    result = subprocess.run(
        ["/bin/bash", str(HOOK)], input=json.dumps(payload),
        capture_output=True, text=True, timeout=60, env=env,
    )
    assert result.returncode == 0, result.stderr
    return result, runtime, index, original_index


@pytest.mark.parametrize("tmux_pane", ["%42", ""], ids=["with-tmux-pane", "agent-name-only"])
def test_external_app_inheriting_env_cannot_hijack_running_agent(mail: str, tmp_path: Path, tmux_pane: str) -> None:
    _Mail.profile = {"program": "claude-code"}
    ancestry = {
        5000001: (5000002, "claude", "/usr/local/bin/claude"),
        5000002: (1, "ExternalApp", "/Applications/ExternalApp"),
    }
    result, runtime, index, original = _run_hijack_case(
        tmp_path, mail, tmux_pane=tmux_pane, tmux_pane_pid="5000099", ancestry=ancestry,
    )
    assert _Mail.calls == []
    assert result.stdout == ""
    assert index.read_bytes() == original
    assert not (runtime / "live-sessions").exists()


def test_external_process_without_tmux_blocked_by_live_lease(mail: str, tmp_path: Path) -> None:
    _Mail.profile = {"program": "claude-code"}
    ancestry = {
        5000001: (5000002, "/bin/sh", "/bin/sh -c claude"),
        5000002: (5000003, "claude", "/usr/local/bin/claude"),
        5000003: (1, "ExternalApp", "/Applications/ExternalApp"),
    }
    sleeper = subprocess.Popen(["/bin/sleep", "30"])
    try:
        result, runtime, index, original = _run_hijack_case(
            tmp_path, mail, tmux_pane="", tmux_pane_pid="", ancestry=ancestry,
            lease_pids=(sleeper.pid,),
        )
    finally:
        sleeper.terminate()
        sleeper.wait(timeout=5)
    assert _Mail.calls == []
    assert result.stdout == ""
    assert index.read_bytes() == original
    assert sorted(p.name for p in (runtime / "live-sessions" / "AlphaCurie").iterdir()) == [str(sleeper.pid)]


def test_deep_nested_claude_in_same_pane_blocked_by_live_lease(mail: str, tmp_path: Path) -> None:
    _Mail.profile = {"program": "claude-code"}
    # Wrap >16 non-claude shells so is_nested_claude_session reaches its depth
    # cap; live-lease still rejects because the outer CLI PID is not cli_pid.
    ancestry = {5000001: (5000002, "claude", "/usr/local/bin/claude -p")}
    for i in range(2, 20):
        ancestry[5000000 + i] = (5000000 + i + 1, "bash", "/bin/bash")
    ancestry[5000020] = (5000099, "2.1.354", "/usr/local/share/claude/versions/2.1.354")
    ancestry[5000099] = (1, "tmux", "tmux")
    # Pass current PID as the live lease holder (not 5000001).
    # Note: ps maps real os.getpid() -> 5000001 in the hook, while
    # live-lease checks os.kill(lease_pid, 0) against a real live process.
    sleeper = subprocess.Popen(["/bin/sleep", "30"])
    try:
        result, runtime, index, original = _run_hijack_case(
            tmp_path, mail, tmux_pane="%42", tmux_pane_pid="5000099",
            ancestry=ancestry, lease_pids=(sleeper.pid,),
        )
    finally:
        sleeper.terminate()
        sleeper.wait(timeout=5)
    assert _Mail.calls == []
    assert result.stdout == ""
    assert index.read_bytes() == original


@pytest.mark.parametrize("source", ["startup", "resume", "clear", "compact"])
def test_legitimate_claude_under_pane_pid_binds_and_announces(mail: str, tmp_path: Path, source: str) -> None:
    _Mail.profile = {"program": "claude-code"}
    ancestry = {
        5000001: (5000002, "claude", "/usr/local/bin/claude"),
        5000002: (1, "tmux", "tmux"),
    }
    result, _runtime, index, _original = _run_hijack_case(
        tmp_path, mail, tmux_pane="%42", tmux_pane_pid="5000002",
        ancestry=ancestry, source=source,
    )
    assert "register_agent" in _Mail.calls
    assert "already registered" in result.stdout
    record = json.loads(index.read_text(encoding="utf-8"))
    assert record["session_id"] == "sess-external-1"
    assert record["agent_name"] == "AlphaCurie"


def test_legitimate_resume_outside_tmux_without_live_conflict_binds(mail: str, tmp_path: Path) -> None:
    _Mail.profile = {"program": "claude-code"}
    ancestry = {
        5000001: (5000002, "claude", "/usr/local/bin/claude --resume"),
        5000002: (1, "zsh", "-zsh"),
    }
    result, _runtime, index, _original = _run_hijack_case(
        tmp_path, mail, tmux_pane="", tmux_pane_pid="",
        ancestry=ancestry, source="resume",
    )
    assert "register_agent" in _Mail.calls
    assert "already registered" in result.stdout
    assert json.loads(index.read_text(encoding="utf-8"))["session_id"] == "sess-external-1"


def test_cross_session_agent_name_prefers_named_tmux_session_over_tmux_pane(mail: str, tmp_path: Path) -> None:
    _Mail.profile = {"program": "claude-code"}
    ancestry = {
        5000001: (5000002, "claude", "/usr/local/bin/claude"),
        5000002: (1, "tmux", "tmux"),
    }
    result, runtime, index, original = _run_hijack_case(
        tmp_path, mail, tmux_pane="%99", tmux_pane_pid="5000099", ancestry=ancestry,
    )
    # Override fake tmux so %99 matches our ancestor (5000002) while
    # =AlphaCurie: points to the real agent pane (5000099).
    tmux = tmp_path / "bin" / "tmux"
    tmux.write_text(
        "#!/bin/bash\n"
        'prev=""; target=""\n'
        'for arg in "$@"; do\n'
        '  if [[ "$prev" == "-t" ]]; then target="$arg"; fi\n'
        '  if [[ "$arg" == "#{pane_pid}" ]]; then\n'
        '    if [[ "$target" == "=AlphaCurie:" ]]; then echo 5000099; else echo 5000002; fi\n'
        "    exit 0\n"
        "  fi\n"
        '  prev="$arg"\n'
        "done\n"
        "echo AlphaCurie\n",
        encoding="utf-8",
    )
    tmux.chmod(0o755)
    # Re-run the hook with the overridden tmux target map.
    import os as _os
    project = tmp_path / "project"
    env = {
        "PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(tmp_path / "home"),
        "AGENT_NAME": "AlphaCurie",
        "TMUX_PANE": "%99",
        "PROJECT_KEY": str(project),
        "AGENTSTACK_PROJECT_KEY": str(project),
        "AGENTSTACK_MCP_URL": mail,
        "AGENTSTACK_MAIL_HTTP_BEARER_MODE": "disabled",
        "AGENTSTACK_RUNTIME_DIR": str(runtime),
        "AGENTSTACK_HOOKS_DIR": str(REPO_ROOT / "hooks"),
        "AGENTSTACK_REGISTER_LIB": str(REPO_ROOT / "bin" / "lib" / "agentstack-register.sh"),
        "CLAUDECODE": "1",
        "FAKE_ROOT_PID": str(_os.getpid()),
    }
    _Mail.calls.clear()
    payload = {"session_id": "sess-other-pane", "hook_event_name": "SessionStart",
               "cwd": str(project), "source": "startup"}
    result = subprocess.run(["/bin/bash", str(HOOK)], input=json.dumps(payload),
                            capture_output=True, text=True, timeout=60, env=env)
    assert result.returncode == 0
    assert _Mail.calls == []
    assert result.stdout == ""
    assert index.read_bytes() == original
