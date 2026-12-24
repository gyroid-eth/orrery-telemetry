"""An Antigravity child stopped at a menu on its pane says so in the roster.

The status file that agy writes reports its turn, and not every menu it draws.
The screens are recorded ones.
"""
import json

import pytest

from dashboard import server
from test_human_wait import AGY_QUESTION_NARROW, FIXTURES, NATIVE_WAITS

SESSION = {"created": 100, "session_id": "$3", "tmux_pid": 7, "pane_pid": 8, "server_pid": 7}
SCREENS = {case["id"]: case["active"] for case in NATIVE_WAITS["cases"] + NATIVE_WAITS["negative"] if case["program"] == "agy"}
SCREENS.update(question=AGY_QUESTION_NARROW["36"], quota=(FIXTURES / "agy-quota-limit-pane.txt").read_text())


@pytest.fixture
def act_state(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(server, "_card_child_state", lambda *_args: {"gemini_launch": {"standalone": True}})
    for cache in ("_rt_cache", "_provider_captures", "_human_wait_captures"):
        monkeypatch.setattr(server, cache, {})
    status = tmp_path / "child-agents/FixtureAgy.agy-status.json"
    status.parent.mkdir(mode=0o700)

    def read(screen, activity, session=SESSION, screens=True):
        status.write_text(json.dumps({"tmux": "FixtureAgy|$3|100|7", "activity": activity}))
        status.chmod(0o600)
        runtime = server._roster_runtime("FixtureAgy", session, "antigravity", {"FixtureAgy": screen} if screens else {})
        row = {"name": "FixtureAgy", "program": "antigravity", "running": True}
        return server._agent_card_fields(row, session, runtime, {"project_key": "/fixture"}, {})["act_state"]
    return read


@pytest.mark.parametrize("activity", ["work", "wait"])
@pytest.mark.parametrize("screen, shown", [
    ("question", "question"), ("quota", "ask"), ("agy-login", "ask"), ("agy-mcp-approval", "ask"), ("agy-url-approval", "ask")])
def test_a_menu_on_the_pane_is_shown_over_the_status_file(act_state, screen, shown, activity):
    assert act_state(SCREENS[screen], activity) == shown


@pytest.mark.parametrize("activity", ["work", "wait"])
def test_without_a_menu_the_status_file_is_shown(act_state, activity):
    assert act_state(SCREENS["agy-idle"], activity) == activity


def test_a_menu_of_an_earlier_session_is_not_shown(act_state, monkeypatch):
    assert act_state(SCREENS["question"], "work") == "question"
    monkeypatch.setattr(server, "_runtime_screen", lambda *_args: SCREENS["agy-idle"])
    assert act_state(None, "wait", {**SESSION, "created": 200}, screens=False) != "question"
