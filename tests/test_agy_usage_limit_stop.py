"""An Antigravity child at its usage-limit menu is still listed as stopped, and its parent is told."""
import json
import time
from datetime import datetime, timezone

import pytest

from dashboard import server
from dashboard.mobile_projection import project_agent
from test_agent_lookup import PROJECT, _db, _session
from test_agy_choice_on_card import SCREENS

NAME = "FixtureAgy"


@pytest.fixture
def roster(tmp_path, monkeypatch):
    database = tmp_path / "storage.sqlite3"
    _db(database, [(NAME, "antigravity", "2026-10-02T00:00:00", None)])
    session = {**_session("agy"), "tmux_pid": 7, "server_pid": 7, "pane_pid": 8}
    status = tmp_path / f"child-agents/{NAME}.agy-status.json"
    status.parent.mkdir(mode=0o700)
    record = tmp_path / "transcript.jsonl"
    screen = {}
    for name, value in {
        "DB_PATH": str(database), "RUNTIME_DIR": str(tmp_path),
        "_project_key": lambda: PROJECT, "tmux_state": lambda: {NAME: session},
        "_display_tmux_identity": lambda: None, "_process_tree_snapshot": lambda: None,
        "_codex_app_runtimes": lambda: {}, "_deliverables_index": lambda: {}, "_persistent_profiles": lambda: {},
        "_tmux_row_state": lambda *_: ("antigravity", "agent", True, None),
        "_roster_tmux_observations": lambda *_: (dict(screen), {}),
        "_card_child_state": lambda *_: {"gemini_launch": {"standalone": True}},
        "_history_binding_fields": lambda *_, **__: {
            "history_binding": "bound", "transcript_path": str(record), "history_session_id": "fixture"},
        "_resume_registration": lambda *_: {"agent_id": 1, "project_key": PROJECT},
        "_rt_cache": {}, "_provider_captures": {}, "_human_wait_captures": {},
    }.items():
        monkeypatch.setattr(server, name, value)

    def read(shown, activity, last):
        screen[NAME] = SCREENS[shown]
        status.write_text(json.dumps({"tmux": f"{NAME}|$1|100|7", "activity": activity}))
        status.chmod(0o600)
        at = datetime.fromtimestamp(time.time() - 5, timezone.utc).isoformat()
        record.write_text("".join(json.dumps({**row, "created_at": at}) + "\n" for row in [
            {"type": "USER_INPUT", "status": "DONE"}, last]))
        [row] = [row for row in server.build_agents(defer_history=True) if row["name"] == NAME]
        return row, server._stalled_turn_samples()
    return read


LIMIT = {"type": "PLANNER_RESPONSE", "status": "ERROR", "error": "RESOURCE_EXHAUSTED (code 429): quota limit reached"}
DONE = {"type": "PLANNER_RESPONSE", "status": "DONE"}


@pytest.mark.parametrize("activity", ["work", "wait"])
def test_a_turn_the_limit_ended_is_a_stop_at_the_menu(roster, activity):
    row, mails = roster("quota", activity, LIMIT)
    assert (row["act_state"], row["stall_reason_code"]) == ("stalled", "usage_limit")
    assert [mail["reason_code"] for mail in mails] == ["usage_limit"]


@pytest.mark.parametrize("activity", ["work", "wait"])
@pytest.mark.parametrize("last", [
    {"type": "USER_INPUT", "status": "DONE"}, {"type": "GENERIC", "status": "DONE"}, DONE], ids=["asked", "tool", "done"])
def test_the_menu_gives_the_reason_when_no_failure_is_recorded(roster, activity, last):
    row, mails = roster("quota", activity, last)
    assert (row["act_state"], row["stall_reason_code"], mails) == ("ask", "usage_limit", [])
    assert project_agent(row)["usage_limit"] is True


def test_the_menu_keeps_a_recorded_reason(roster):
    error = {"type": "PLANNER_RESPONSE", "status": "ERROR", "error": "UNAVAILABLE (code 503): the service is overloaded"}
    row, mails = roster("quota", "wait", error)
    assert (row["act_state"], row["stall_reason_code"]) == ("stalled", "api_error")
    assert [mail["reason_code"] for mail in mails] == ["api_error"]


@pytest.mark.parametrize("shown, last, state", [
    ("quota", DONE, "ask"),  # The record does not show a stop: the menu is what is known.
    ("question", LIMIT, "question"), ("agy-mcp-approval", LIMIT, "ask"),
])
def test_other_menus_are_not_a_stop(roster, shown, last, state):
    row, mails = roster(shown, "wait", last)
    assert (row["act_state"], mails) == (state, [])
