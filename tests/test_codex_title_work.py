"""A working Codex whose screen cannot be read is shown as working in every list (#1352).

Codex puts a spinner frame before its terminal title while a turn runs. The lists use it only
when the screen gives no answer. act_state, which decides sends, notices and exits, is unchanged.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from dashboard import server
from dashboard.mobile_projection import project_agents
from test_codex_0175_framed_composer import _NARROW_SPINNER, _persistent_screen
from test_codex_queue_footer_activity import _QUEUE, _WORK, _composer
from test_dashboard_work_activity import live_tmux_roster  # noqa: F401 - fixture
from test_network_core import node

FIXTURES = Path(__file__).parent / "fixtures"
# Turns in progress above a footer with a word this version does not know.
NEW_EFFORT = _WORK + "\n" + _QUEUE + _composer("GPT-6.1 Terra").replace(" max ", " unknown ")
NEW_STATE = _persistent_screen(_NARROW_SPINNER, "? for shortcuts", "∞ Resting")
IDLE = _composer()
QUESTION = """  Question 1/1 (1 unanswered)
  A synthetic question
  › 1. First              This is a synthetic option.
    2. None of the above  Optionally, add details in notes (tab)
  tab to add notes | enter to submit answer | esc to interrupt"""
APPROVAL = (FIXTURES / "native_activity" / "codex-wrapped-footer-36x40.txt").read_text()
TRUST = (FIXTURES / "codex-0.174-trust-frame.txt").read_text()


@pytest.fixture
def codex(monkeypatch, live_tmux_roster):  # noqa: F811
    """One registered Codex. Returns its `/api/agents` row and its `/api/graph` node."""
    session, = server.tmux_state().values()

    def read(screen, title="⠹ CopperFixture", process="codex", program="codex-cli", tree=True):
        live_tmux_roster["program"] = program
        pane = {"FixtureAgent": dict(session, cmd="zsh", title=title)}
        processes = ({61000: "zsh", 61010: process}, {61000: [61010]}) if tree else None
        monkeypatch.setattr(server, "tmux_state", lambda: pane)
        monkeypatch.setattr(server, "_process_tree_snapshot", lambda: processes)
        monkeypatch.setattr(server, "_runtime_screen", lambda _: screen)
        monkeypatch.setattr(server, "_rt_cache", {})
        monkeypatch.setattr(server, "_raw_graph", lambda **_: {"nodes": [
            {"name": "FixtureAgent", "program": program, "last_active": 0}]})
        monkeypatch.setattr(server, "_graph_keep", lambda *_: ({"FixtureAgent"}, 0, pane, {}, processes))
        row, = server.build_agents()
        graph_node, = server.graph_payload(4, True)["nodes"]
        return row, graph_node

    return read


def shown(row):
    """The state a list reads. An older Telemetry sends no act_disp."""
    return row.get("act_disp", row["act_state"])


def counts(agents, peers=None):
    """[working, waiting] of the header that the cockpit, the Dashboard and the phone share."""
    return node(f"const s=c.summarizeAgentCounts({json.dumps(agents)},{json.dumps(peers)});"
                "console.log(JSON.stringify([s.totalWorking,s.totalWaiting]))")


def phone(row):
    return project_agents({"agents": [server._mobile_roster_row(row)]})


@pytest.mark.parametrize("frame", "⠋⠹⠏")
@pytest.mark.parametrize("screen", [NEW_EFFORT, NEW_STATE], ids=["new-effort", "new-state"])
def test_a_turn_on_an_unreadable_screen_is_shown_as_working(codex, screen, frame):
    row, graph_node = codex(screen, title=frame + " CopperFixture")
    assert [counts([row]), counts([graph_node]), counts(phone(row))] == [[1, 0]] * 3
    assert row["act_state"] == graph_node["act_state"] == phone(row)[0]["act_state"] == "wait"


@pytest.mark.parametrize("state,change", [
    ("wait", dict(title="CopperFixture")), ("wait", dict(title="")), ("wait", dict(title="Read ⠹")),
    ("wait", dict(title="✳ CopperFixture")), ("wait", dict(title="⣿ CopperFixture")),
    ("wait", dict(tree=False)), (None, dict(process="zsh")),
    ("wait", dict(program="claude-code", process="claude")),
    ("wait", dict(screen=IDLE)), ("question", dict(screen=QUESTION)),
    ("ask", dict(screen=APPROVAL)), ("ask", dict(screen=TRUST)), (None, dict(screen=None)),
], ids=["no-frame", "no-title", "frame-inside", "claude-mark", "other-braille", "processes-unread", "codex-ended",
        "claude", "idle-screen", "question", "approval", "folder-trust", "screen-unread"])
def test_every_other_row_shows_its_act_state(codex, state, change):
    for row in codex(**{"screen": NEW_EFFORT, **change}):
        assert row["act_state"] == shown(row) == state


def test_a_turn_that_ended_abnormally_stays_stalled(codex, monkeypatch):
    monkeypatch.setattr(server, "_stalled_turn_fields", lambda *_: {"act_state": "stalled"})
    row, _ = codex(NEW_EFFORT)
    assert shown(row) == shown(phone(row)[0]) == "stalled"
    assert counts([row]) == counts(phone(row)) == [0, 1]


def test_a_node_shown_as_working_has_no_wait_label(codex, monkeypatch):
    monkeypatch.setattr(server.declared_waits, "current", lambda *_: {"FixtureAgent": {"reason": "Fixture CI run"}})
    assert ["declared_wait" in codex(screen)[1] for screen in (IDLE, NEW_EFFORT)] == [True, False]


@pytest.mark.parametrize("old,stale,state", [(False, False, "work"), (True, False, "wait"), (False, True, "unknown")],
                         ids=["current", "older-version", "stale"])
def test_a_row_from_another_machine(codex, old, stale, state):
    row, _ = codex(NEW_EFFORT)
    if old:
        row.pop("act_disp", None)
    machine = dict(id="m-b", slug="host-b", name="host-b", mail_instance_id="b", peer_id="host-b",
                   glyph="●", glyph_id="circle", pattern_id="dots")
    agent = server._format_peer_snapshot_agent(row, machine, is_local=False, directory_stale=stale)
    assert (agent["act_state"], shown(agent)) == ("unknown" if stale else "wait", state)
    peers = dict(configured=True, agents=[agent], machines=[
        dict(id="m-a", slug="host-a", name="host-a", isLocal=True), dict(machine, isLocal=False)])
    assert counts([], peers) == ([0, 0] if stale else [0, 1] if old else [1, 0])
    merged, = node(f"console.log(JSON.stringify(c.mergePeerSnapshot([],[],[],{json.dumps(peers)}).nodes))")
    assert (merged["act_state"], shown(merged)) == (agent["act_state"], state)
