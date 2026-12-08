"""Resume's Mail retirement check against real Mail in both scope modes.

In instance scope the Dashboard omits the canonical project key from Mail
calls, and Mail then answers with ``project_key: null``. The resume path has to
accept that answer for its own identity, and keep refusing any other one.
"""

from contextlib import closing
from pathlib import Path
import sqlite3

import pytest

from bin.lib.instance_scope import InstanceScope
from dashboard import server
from test_claude_resume_mail import NAME, TOKEN, child, resume  # noqa: F401
from test_reservation_conflict_http import call, mail  # noqa: F401

# Taken at import, before the resume fixture replaces them with fakes.
REAL_MCP_CALL = server._mcp_call
REAL_TOOL_PARAMETERS = server._mcp_tool_parameters


@pytest.fixture(params=["project", "instance"])
def scoped(request, mail, resume, monkeypatch):  # noqa: F811
    """One registered identity in a fixture-only Mail, in either scope mode."""
    runtime, registration, launches, _ = resume
    instance = request.param == "instance"
    project = registration["project_key"]
    call(mail, "ensure_project", human_key=project)
    registered = call(mail, "register_agent", project_key=project, name=NAME,
                      program="claude-code", model="fixture-model", registration_token=TOKEN)
    registration.update(agent_id=registered["id"], project_id=registered["project_id"])
    # Instance scope allows a single project, and the Mail fixture is shared
    # by the whole module: switch only for this case and undo it afterwards.
    if instance:
        with closing(sqlite3.connect(mail["db"])) as conn, conn:
            conn.execute("CREATE TABLE namespace_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            conn.execute("INSERT INTO namespace_metadata VALUES ('scope_mode', 'instance')")
    try:
        monkeypatch.setattr(server, "MCP_HTTP_URL", mail["url"])
        monkeypatch.setattr(server, "MAIL_HTTP_BEARER_MODE", "disabled")
        monkeypatch.setattr(server, "_mcp_tool_parameters", REAL_TOOL_PARAMETERS)
        scope = None
        if instance:
            scope = InstanceScope(project, frozenset(),
                                  call(mail, "health_check")["server_instance_id"])
        monkeypatch.setattr(server, "_INSTANCE_SCOPE", scope)
        answers = []

        def record(method, arguments, timeout=15):
            answer = REAL_MCP_CALL(method, arguments, timeout)
            if method in ("retire_agent", "unretire_agent"):
                answers.append((method, answer))
            return answer

        monkeypatch.setattr(server, "_mcp_call", record)
        yield runtime, registration, launches, answers, instance
    finally:
        with closing(sqlite3.connect(mail["db"])) as conn, conn:
            if instance:
                conn.execute("DROP TABLE namespace_metadata")
            conn.execute("DELETE FROM agents")
            conn.execute("DELETE FROM projects")


def retired_in(mail, registration):  # noqa: F811
    with closing(sqlite3.connect(mail["db"])) as conn:
        return conn.execute("SELECT retired_at FROM agents WHERE id = ?",
                            (registration["agent_id"],)).fetchone()[0] is not None


@pytest.mark.parametrize("is_child", [False, True])
def test_resume_unretires_and_launches(scoped, mail, is_child):  # noqa: F811
    runtime, registration, launches, answers, instance = scoped
    call(mail, "retire_agent", project_key=registration["project_key"], agent_name=NAME)
    if is_child:
        child(runtime, registration)

    result = server.do_resume(NAME)

    assert result["ok"], result
    assert len(launches) == 1
    assert not retired_in(mail, registration)
    method, answer = answers[-1]
    assert method == "unretire_agent"
    # The reason for the fix: this is what real Mail answers in each mode.
    assert answer["data"]["project_key"] == (None if instance else registration["project_key"])


def test_retirement_can_be_restored(scoped, mail):  # noqa: F811
    _, registration, _, _, _ = scoped

    server._set_claude_mail_retired(NAME, registration, retired=True)
    assert retired_in(mail, registration)
    server._set_claude_mail_retired(NAME, registration, retired=False)
    assert not retired_in(mail, registration)


OWN = "/fixture/project"
GOOD = {"status": "active", "agent_name": NAME, "project_key": OWN}


@pytest.mark.parametrize("instance,saved,change", [
    # Project scope never accepts a missing or null key.
    (False, OWN, {"project_key": None}),
    (False, OWN, {"project_key": "/another/project"}),
    # Instance scope: null is only expected when the canonical key was omitted.
    (True, OWN, {"project_key": "/another/project"}),
    (True, "/legacy/project", {"project_key": None}),
    (True, OWN, {"project_key": None, "agent_name": "GreenBohr"}),
    (True, OWN, {"project_key": None, "status": "retired"}),
    (False, OWN, {"agent_name": "GreenBohr"}),
    (True, OWN, "no-project-key"),
])
def test_another_identity_or_scope_is_refused(monkeypatch, instance, saved, change):
    scope = InstanceScope(OWN, frozenset({"/legacy/project"}), "fixture") if instance else None
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", scope)
    if change == "no-project-key":
        data = {key: value for key, value in GOOD.items() if key != "project_key"}
    else:
        data = {**GOOD, "project_key": saved, **change}
    monkeypatch.setattr(server, "_mcp_call", lambda *_: {"ok": True, "data": data})

    with pytest.raises(server._ResumeCapabilityError):
        server._set_claude_mail_retired(NAME, {"project_key": saved}, retired=False)
