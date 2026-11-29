"""A confirmed session action must reach only the launch the user saw."""
import asyncio
from types import SimpleNamespace

import pytest

from agentstack_mail.fresh_targets import Targets
from agentstack_mail.storage_origin_contract import B1Error
from dashboard import server


SESSION = "FixtureTuring"
PANE = dict(session_id="$4", server_pid="52", created=1200, pane_pid=82)
TREE = ({82: "zsh", 95: "codex", 96: "codex"}, {82: [95]})
BIRTHS = {82: "pane start", 95: "provider start", 96: "next start"}


@pytest.mark.parametrize("replace", ["tmux", "provider", "reused_pid", "after_admission"])
def test_legacy_exit_refuses_a_replacement_without_typing(monkeypatch, replace):
    expected = server._action_launch_revision(server._action_launch_fields(PANE, "codex", TREE), BIRTHS)
    current = dict(PANE, session_id="$5") if replace == "tmux" else PANE
    tree = (TREE[0], {82: [96]}) if replace == "provider" else TREE
    births = BIRTHS.copy()
    if replace == "reused_pid":
        births[95] = "changed birth"
    effects = []
    checks = 0

    def current_sessions():
        nonlocal checks
        checks += 1
        return {SESSION: dict(PANE, session_id="$5") if replace == "after_admission" and checks > 2 else current}

    def submit(_command, admitted, _pane, **options):
        if admitted():
            effects.append("send")
        return "The session changed", False

    monkeypatch.setattr(server, "tmux_state", current_sessions)
    monkeypatch.setattr(server, "_process_tree_snapshot", lambda **_: tree)
    monkeypatch.setattr(server, "_action_process_births", lambda pids: {pid: births[pid] for pid in pids})
    monkeypatch.setattr(server, "_agent_program", lambda name: "codex")
    monkeypatch.setattr(server, "lookup_agent", lambda name: dict(category="agent", program="codex"))
    monkeypatch.setattr(server, "_tmux", lambda args: f"{SESSION}|1200|52|%7")
    monkeypatch.setattr(server, "_tmux_run", lambda *a, **kw: SimpleNamespace(stdout="codex"))
    monkeypatch.setitem(server._MODE_API, "runtime_tmux_api", lambda: {"submit_terminal_exit": submit})

    assert server.do_exit(SESSION, expected_start=expected)["ok"] is False
    assert effects == []


def test_stopped_permission_request_does_not_match_a_new_tmux_session(monkeypatch):
    monkeypatch.setattr(server, "tmux_state", lambda: {SESSION:PANE})
    assert not server._expected_action_launch(SESSION, "stopped", "codex", allow_stopped=True)


@pytest.mark.parametrize("ended", [False, True])
def test_fresh_exit_refuses_another_launch_of_the_same_mail_agent(ended):
    target = Targets.__new__(Targets)
    row = dict(session=SESSION, mail_instance_id="1"*32, mail_agent_id=7)
    effects = []

    async def current(query):
        assert query == row
        return SimpleNamespace(signature="b"*64, ended=object() if ended else None)

    target.select = current
    target.pane = lambda *_: effects.append("pane")
    target.cleanup = lambda *_a, **_kw: effects.append("cleanup")
    with pytest.raises(B1Error, match="FRESH_TMUX_TARGET_CHANGED"):
        asyncio.run(target.exit(row, expected_start="a"*64))
    assert effects == []
