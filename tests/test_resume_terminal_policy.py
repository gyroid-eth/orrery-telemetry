"""Resume can create detached tmux without an OS window (issue #138)."""
from __future__ import annotations

import json
from http.server import ThreadingHTTPServer
import threading
from types import SimpleNamespace
import urllib.error
import urllib.request

import pytest
from dashboard import server
from test_claude_resume_mail import resume, tmux_resume, NAME
from test_codex_resume_flags import SESSION_ID, policy_env, _seed_child_identity, _invoke_resume_entry


@pytest.mark.parametrize("setting,explicit,opens", [(None, None, True), ("1", None, True),
    ("0", None, False), ("0", True, True), ("1", False, False)])
def test_claude_resume_terminal_preference_preserves_mail_order(tmux_resume, monkeypatch, setting, explicit, opens):
    _, _, calls, sessions, state = tmux_resume
    sessions.clear()
    state['expect_husk'] = False
    monkeypatch.delenv("AGENTSTACK_AUTO_OPEN_CHILD", raising=False)
    if setting is not None:
        monkeypatch.setenv("AGENTSTACK_AUTO_OPEN_CHILD", setting)
    result = server.do_resume(NAME, open_terminal=explicit)
    assert result["ok"], result
    assert bool(state['windows']) is opens
    prepared = state['commands'][0]
    assert prepared[:4] == ['env', '-u', 'TMUX', '-u']
    assert 'new-session' in prepared and '-d' in prepared and '-A' not in prepared
    assert '--resume' in prepared[-1] and 'wait-for' in prepared[-1]
    assert state['started'] and sessions == {'$2': NAME}
    assert [method for method, _ in calls] == ['register_agent', 'unretire_agent']
    if not opens:
        assert result['terminal'] == 'detached'


def test_detached_failure_cancels_child_resume_marker(resume, monkeypatch):
    from test_claude_resume_mail import child
    from hooks import child_resume
    runtime, registration, windows, _ = resume
    child(runtime, registration)
    monkeypatch.setenv("AGENTSTACK_AUTO_OPEN_CHILD", "0")
    monkeypatch.setattr(server, "_launch_claude_resume_tmux", lambda *a, **k: {"ok": False, "error": "duplicate session"})
    result = server.do_resume(NAME)
    assert not result["ok"] and "duplicate session" in result["error"]
    assert not windows
    assert child_resume.inspect_retained(runtime, NAME, agent_id=73, project_key=registration["project_key"], program="claude-code")


@pytest.mark.parametrize("setting,explicit,opens", [("0", None, False), ("1", None, True), ("0", True, True), ("1", False, False)])
def test_codex_resume_uses_the_same_terminal_preference(policy_env, monkeypatch, setting, explicit, opens):
    tmp_path, project = policy_env
    runtime = tmp_path / "runtime"
    _seed_child_identity(runtime, project)
    # Set up the existing receipt/home/bootstrap fixture without launching it.
    captured = []
    original = server._launch_resume_tmux
    monkeypatch.setattr(server, "_launch_resume_tmux", lambda args, **kw: captured.append(args) or {"ok": True})
    _invoke_resume_entry(monkeypatch, tmp_path, project, runtime)
    monkeypatch.setattr(server, "_launch_resume_tmux", original)
    windows, detached = [], []
    monkeypatch.setattr(server, "_open_terminal_tmux", lambda argv, **kw: windows.append(argv) or {"ok": True, "adapter": "fixture"})
    real_run = server.subprocess.run
    def run(argv, **kw):
        if argv[0] == "env" or argv[:2] == ['tmux', 'new-session']:
            detached.append(argv)
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return real_run(argv, **kw)
    monkeypatch.setattr(server.subprocess, "run", run)
    from _legacy_dashboard_transport import install_legacy_transport
    install_legacy_transport(monkeypatch, tmp_path, server, run, sessions={})
    monkeypatch.setenv("AGENTSTACK_AUTO_OPEN_CHILD", setting)
    result = server._do_resume_codex("BoundCodex", open_terminal=explicit)
    assert result["ok"], result
    assert bool(windows) is opens and bool(detached) is not opens
    if not opens:
        assert "-d" in detached[0] and "-A" not in detached[0]
        assert "source " in detached[0][-1] and "codex resume" in detached[0][-1]


@pytest.mark.parametrize("body,status,preference", [({"session": NAME}, 200, None),
    ({"session": NAME, "open": False}, 200, False), ({"session": NAME, "open": True}, 200, True),
    ({"session": NAME, "open": "false"}, 400, None), ({"session": NAME, "open": 0}, 400, None),
    ({"session": NAME, "open": None}, 400, None)])
def test_jump_http_open_is_strict_boolean(monkeypatch, body, status, preference):
    calls = []
    monkeypatch.setattr(server, "do_jump", lambda name, **kw: calls.append((name, kw)) or {"ok": True})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        request = urllib.request.Request(f"http://127.0.0.1:{httpd.server_port}/api/jump",
            data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}, method="POST")
        try:
            response = urllib.request.urlopen(request, timeout=5)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            assert response.status == status
        if status == 200:
            assert calls == [(NAME, {} if "open" not in body else {"open_terminal": preference})]
        else:
            assert not calls
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


@pytest.mark.parametrize("setting", ["0", "1"])
def test_claude_resume_does_not_carry_observer_policy_for_update(
    tmux_resume, monkeypatch, setting,
):
    _, _, _, sessions, state = tmux_resume
    sessions.clear()
    state['expect_husk'] = False
    monkeypatch.setenv("AGENTSTACK_AUTO_OPEN_CHILD", setting)
    result = server.do_resume(NAME, open_terminal=False)
    assert result["ok"], result
    rendered = repr(state['commands'])
    assert "AGENTSTACK_AUTO_OPEN_CHILD=" not in rendered
    assert "unset AGENTSTACK_AUTO_OPEN_CHILD" in rendered


def test_explicit_detached_jump_bypasses_terminal_adapter_and_rechecks_material(tmux_resume, monkeypatch):
    _, _, calls, sessions, state = tmux_resume
    sessions.clear()
    state['expect_husk'] = False
    monkeypatch.setenv("AGENTSTACK_AUTO_OPEN_CHILD", "1")
    monkeypatch.setattr(server, "_terminal_adapter", lambda: "none")
    result = server.do_jump(NAME, open_terminal=False)
    assert result["ok"], result
    assert state['started'] and not state['windows']
    assert [method for method, _ in calls] == ["register_agent", "unretire_agent"]


@pytest.mark.parametrize("change", ["conversation", "terminal", "new_launch", None])
def test_jump_checks_the_confirmed_target_at_the_http_boundary(monkeypatch, tmp_path, change):
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(server, "FRESH_MODE", False)
    monkeypatch.setattr(server, "GLOBAL_MODE", False)
    monkeypatch.setattr(server, "_agent_program", lambda _: "codex")
    husk = {"session_id": "$13", "server_pid": 500, "created": 100, "pane_pid": 501}
    stopped = change == "new_launch"
    category = "gone" if stopped else "finished"
    sessions = {} if stopped else {NAME: husk}
    births = {501: "fixture start time"}
    tree = ({501: "zsh"}, {})
    revision = server._action_launch_revision(server._action_launch_fields(husk, "codex", tree), births)
    assert revision
    proof = dict(program="codex", category=category, history_session_id=SESSION_ID,
                 session_action_revision=None if stopped else revision)
    history = SESSION_ID

    def capability(*args, **kwargs):
        # The request already contains the selection Cockpit verified. Change
        # the same-name target while Dashboard examines the provider.
        nonlocal history
        if change == "conversation":
            history = "replacement-conversation"
        if change in ("terminal", "new_launch"):
            sessions[NAME] = {**husk, "session_id": "$14"}
        return "ready"

    monkeypatch.setattr(server, "tmux_state", lambda: dict(sessions))
    monkeypatch.setattr(server, "_process_tree_snapshot", lambda **_: tree)
    monkeypatch.setattr(server, "_action_process_births", lambda _: births)
    monkeypatch.setattr(server, "lookup_agent",
                        lambda *a, **k: dict(name=NAME, program="codex", category=category, running=False))
    monkeypatch.setattr(server, "_history_binding_fields",
                        lambda *a, **k: dict(history_binding="bound", history_session_id=history))
    monkeypatch.setattr(server, "_resume_capability", capability)
    launches = []
    monkeypatch.setattr(server, "do_resume", lambda name, **kw: launches.append((name, kw)) or {"ok": True})
    monkeypatch.setattr(server, "_tmux_run", lambda *a, **k: pytest.fail("Jump must not kill by name"))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        request = urllib.request.Request(f"http://127.0.0.1:{httpd.server_port}/api/jump",
            data=json.dumps(dict(session=NAME, open=False, resume_expected=proof)).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        try:
            response = urllib.request.urlopen(request, timeout=5)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            result = json.load(response)
        if change is None:
            assert result["ok"]
            assert launches == [(NAME, dict(open_terminal=False, replace_husk=True,
                                            confirmed_resume=proof, confirmed_husk="$13|100|500"))]
        else:
            assert not result["ok"] and "changed" in result["error"]
            assert not launches
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def test_confirmed_codex_resume_pins_the_rollout_and_uses_gated_husk_replacement(policy_env, monkeypatch):
    tmp_path, project = policy_env
    runtime = tmp_path / "runtime"
    _seed_child_identity(runtime, project)
    monkeypatch.setattr(server, "_launch_resume_tmux", lambda *a, **k: {"ok": True})
    _invoke_resume_entry(monkeypatch, tmp_path, project, runtime)
    launches = []
    monkeypatch.setattr(server, "_launch_claude_resume_tmux",
                        lambda argv, **kw: launches.append((argv, kw)) or {"ok": True, "adapter": "detached"})
    monkeypatch.setattr(server, "_launch_resume_tmux", lambda *a, **k: pytest.fail("The verified husk must be staged"))
    options = dict(open_terminal=False, confirmed_husk="$13|100|500")
    assert not server._do_resume_codex("BoundCodex", confirmed_history="different-conversation", **options)["ok"]
    assert not launches
    result = server._do_resume_codex("BoundCodex", confirmed_history=SESSION_ID, **options)
    assert result["ok"] and result["action"] == "resumed", result
    (_, launch), = launches
    assert launch["replace_husk"] and launch["expected_husk"] == "$13|100|500"
    assert not launch["include_identity"] and launch["open_terminal"] is False


def test_staged_replacement_leaves_a_same_name_terminal_alone(monkeypatch):
    calls = []

    def tmux(argv, **_):
        calls.append(argv[0])
        assert argv[0] == "list-sessions"
        return SimpleNamespace(returncode=0, stdout=f"{NAME}\t$14\n")

    monkeypatch.setattr(server, "_tmux_run", tmux)
    result = server._launch_claude_resume_tmux(
        ["tmux", "new-session", "-A", "-s", NAME, "fixture-cli"], title=NAME,
        open_terminal=False, replace_husk=True, expected_husk="$13|100|500")
    assert not result["ok"] and "original terminal changed" in result["error"]
    assert calls == ["list-sessions"]
