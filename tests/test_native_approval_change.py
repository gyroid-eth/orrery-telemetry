"""Check review boundaries independently of a desktop or live agent."""
import pytest

from dashboard import server


def test_review_cannot_be_replayed_or_moved_to_another_session(monkeypatch):
    monkeypatch.setattr(server, "_APPROVAL_REVIEWS", {})
    state = dict(agent_id=7, program="dsh", project_key="fixture", harness_state_dir="fixture")
    document = dict(cwd="fixture")
    request = dict(history_session_id="fixture", previous_approval="workspace-write",
                   approval_mode="danger-full-access")
    for target in ("auto-review", "danger-full-access"):
        change = dict(request, approval_mode=target)
        assert not server._valid_permission_request(change)
        assert not server._valid_permission_request(dict(change, confirmed=1))
        assert server._valid_permission_request(dict(change, confirmed=True))
    request["confirmed"] = True
    for extra in [dict(adopt=True), dict(computer_use="off"), dict(review=True), dict(approval_mode="unknown")]:
        assert not server._valid_permission_request({**request, **extra})
    def review(name, check):
        return server._approval_review(name, state, document, request, check)
    request.update(review("Fixture", True))
    with pytest.raises(ValueError):
        review("Other", False)
    with pytest.raises(ValueError):
        review("Fixture", False)
    request = dict(history_session_id="fixture", approval_mode="workspace-write", previous_approval="danger-full-access")
    assert server._valid_permission_request(request)
    assert not server._valid_permission_request(dict(request, confirmed=True))
    request.update(review("Fixture", True))
    assert review("Fixture", False) == {}
    with pytest.raises(ValueError):
        review("Fixture", False)


def test_dsh_approval_panel_never_receives_exit_as_an_answer(monkeypatch):
    from pathlib import Path
    from _exit_terminal import ExitTerminal
    panel = (Path(__file__).parent / "fixtures/native_activity/dsh-approval-wide.txt").read_text()
    row = next(i for i, line in enumerate(panel.splitlines()) if "❯" in line)
    terminal = ExitTerminal(monkeypatch, server, "Fixture", editor="dsh", screen=(panel, row, 4))
    monkeypatch.setattr(server, "lookup_agent", lambda *args, **kw: dict(category="agent", program="dsh"))
    sessions = {"Fixture": dict(session_id="$41", created=17, server_pid=19)}
    result = server._do_exit("Fixture", sessions=sessions, verified_program="dsh")
    assert not result["ok"]
    assert not terminal.mutations
