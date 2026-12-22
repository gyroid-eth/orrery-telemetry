"""A resumed agent is told that its file reservations ended."""
from contextlib import closing
import http.client
import json
import subprocess

import pytest

from dashboard import server
from _dashboard_http_fixture import dashboard_http_fixture, install_offline_quotas
from test_mobile_relay import serving


@pytest.mark.parametrize("answer,marked", [
    ({"ok": True, "action": "resumed"}, True), ({"ok": False, "resume_confirmation_pending": True}, True),
    ({"ok": True, "action": "raised"}, False), ({"ok": True, "action": "validated"}, False), ({"ok": False}, False)])
def test_every_kind_of_resume_marks_the_next_notice(monkeypatch, answer, marked):
    calls = []
    monkeypatch.setattr(server, "do_jump", lambda *_a, **_k: {**answer})
    monkeypatch.setattr(server, "_tmux_run", lambda args, **_k: calls.append(args) or subprocess.CompletedProcess(args, 0, "", ""))
    install_offline_quotas(server, monkeypatch=monkeypatch)
    with serving(dashboard_http_fixture(server)) as port:
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=5)) as connection:
            connection.request("POST", "/api/jump", json.dumps({"session": "FirstAgent"}), {"Content-Type": "application/json"})
            connection.getresponse().read()
    assert (["set-option", "-t", "=FirstAgent:", "@orrery-resumed", "1"] in calls) is marked
