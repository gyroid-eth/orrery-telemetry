"""The parentless-only Mail surface (26 Claude tools, no duplicate aliases).

A directly bound proxy is told by its launcher whether the session has no
parent.  Only that explicit ``standalone`` binding gets the wider surface; a
parented child keeps exactly the previous eleven tools.  Fixed caller
arguments come from one table, so every row can be checked in one loop.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agentstack_codex_app.identity_store import IdentityStore
from agentstack_codex_app.mcp_server import (
    AgentStackProxy,
    NARROW_TOOL_NAMES,
    ProxyError,
    StdioMcpServer,
    TOOL_DEFINITIONS,
    TOOL_TABLE,
    _dispatch,
)
from agentstack_codex_app.snapshot import SnapshotStore


SELF = "Calm-Noether"
PROJECT = "/workspace/example"
TOKEN = "owner-secret"


# The upstream signatures matter only in the arguments this file inspects.
_UPSTREAM_PROPS = {
    "acknowledge_message": ["project_key", "agent_name", "message_id", "format"],
    "ensure_project": ["human_key", "identity_mode", "format"],
    "fetch_inbox": ["project_key", "agent_name", "limit", "format"],
    "fetch_summary": ["project_key", "since_hours", "limit", "format"],
    "fetch_topic": ["project_key", "topic_name", "limit", "format"],
    "file_reservation_paths": ["project_key", "agent_name", "paths", "ttl_seconds"],
    "health_check": ["format"],
    "list_contacts": ["project_key", "agent_name", "format"],
    "macro_contact_handshake": [
        "project_key", "requester", "target", "agent_name", "to_agent", "format",
    ],
    "macro_file_reservation_cycle": [
        "project_key", "agent_name", "paths", "ttl_seconds", "auto_release", "format",
    ],
    "macro_start_session": [
        "human_key", "program", "model", "agent_name",
        "file_reservation_paths", "inbox_limit", "format",
    ],
    "mark_message_read": ["project_key", "agent_name", "message_id", "format"],
    "register_agent": [
        "project_key", "program", "model", "name", "registration_token",
        "existing_agent_id", "format",
    ],
    "release_file_reservations": ["project_key", "agent_name", "paths", "format"],
    "renew_file_reservations": ["project_key", "agent_name", "extend_seconds", "format"],
    "reply_message": ["project_key", "sender_name", "message_id", "body_md", "format"],
    "request_contact": ["project_key", "from_agent", "to_agent", "reason", "format"],
    "respond_contact": ["project_key", "to_agent", "from_agent", "accept", "format"],
    "retire_agent": ["project_key", "agent_name", "registration_token"],
    "search_messages": ["project_key", "query", "limit", "format"],
    "send_message": ["project_key", "sender_name", "to", "subject", "body_md", "format"],
    "set_contact_policy": ["project_key", "agent_name", "policy", "format"],
    "show_files": ["paths"],
    "summarize_thread": ["project_key", "thread_id", "include_examples", "format"],
    "unretire_agent": ["project_key", "agent_name", "registration_token"],
    "whois": ["project_key", "agent_name", "include_recent_commits", "format"],
}


class FullMail:
    """Records generic upstream calls and returns a token-bearing response."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def tool_schemas(self) -> dict:
        return {
            name: {
                "name": name,
                "description": name,
                "inputSchema": {
                    "type": "object",
                    "properties": {key: {} for key in properties},
                },
            }
            for name, properties in _UPSTREAM_PROPS.items()
        }

    def call_tool(self, name: str, arguments: dict) -> dict:
        self.calls.append((name, dict(arguments)))
        if name == "register_agent":
            return {"name": arguments.get("name"), "registration_token": TOKEN}
        return {"ok": True, "name": name}

    # The eleven narrow tools keep their existing concrete methods.
    def fetch_inbox(self, **kwargs):
        self.calls.append(("fetch_inbox", dict(kwargs)))
        return []

    def send_message(self, **kwargs):
        self.calls.append(("send_message", dict(kwargs)))
        return {"count": 1}

    def reply_message(self, **kwargs):
        self.calls.append(("reply_message", dict(kwargs)))
        return {"id": 1}

    def acknowledge_message(self, **kwargs):
        self.calls.append(("acknowledge_message", dict(kwargs)))
        return {"message_id": 1}

    def reserve_files(self, **kwargs):
        self.calls.append(("reserve_files", dict(kwargs)))
        return {"granted": []}

    def renew_reservations(self, **kwargs):
        self.calls.append(("renew_reservations", dict(kwargs)))
        return {"renewed": 0}

    def release_reservations(self, **kwargs):
        self.calls.append(("release_reservations", dict(kwargs)))
        return {"released": 0}

    def whois(self, **kwargs):
        self.calls.append(("whois", dict(kwargs)))
        return {"name": kwargs["agent_name"]}


def _proxy(tmp_path: Path, *, standalone: bool = True, parent: str | None = None):
    mail = FullMail()
    proxy = AgentStackProxy(
        IdentityStore(tmp_path / "identity"),
        SnapshotStore(tmp_path / "snapshot.json"),
        mail,
    )
    proxy.bind_direct(
        agent_name=SELF,
        project_key=PROJECT,
        owner_token=TOKEN,
        standalone=standalone,
        parent_agent=parent,
    )
    return proxy, mail


def _names(proxy: AgentStackProxy) -> list[str]:
    return [tool["name"] for tool in proxy.tool_definitions()]


def test_parentless_direct_binding_gets_the_claude_surface(tmp_path):
    proxy, _ = _proxy(tmp_path)

    names = _names(proxy)
    assert names == list(TOOL_TABLE)
    assert len(names) == 28
    assert set(NARROW_TOOL_NAMES) <= set(names)
    # The proxy's reservation names stay; the equivalent upstream names are
    # not exposed a second time.
    assert "reserve_files" in names
    assert "renew_reservations" in names
    assert "release_reservations" in names
    assert "file_reservation_paths" not in names
    assert "renew_file_reservations" not in names
    assert "release_file_reservations" not in names
    # Every parentless addition from Claude's list is present.
    assert {
        "ensure_project", "fetch_summary", "fetch_topic", "health_check",
        "list_contacts", "macro_contact_handshake",
        "macro_file_reservation_cycle", "macro_start_session",
        "mark_message_read", "register_agent", "request_contact",
        "respond_contact", "retire_agent", "search_messages",
        "set_contact_policy", "summarize_thread", "unretire_agent",
    } <= set(names)


def test_fixed_binding_arguments_are_hidden_from_the_upstream_schema(tmp_path):
    proxy, _ = _proxy(tmp_path)
    by_name = {tool["name"]: tool for tool in proxy.tool_definitions()}

    for name, spec in TOOL_TABLE.items():
        if spec.local is not None:
            continue
        properties = by_name[name]["inputSchema"]["properties"]
        for fixed in spec.fixed:
            assert fixed not in properties, (name, fixed)
        for denied in spec.denied:
            assert denied not in properties, (name, denied)
        assert "project_key" not in properties
        assert "registration_token" not in properties
        assert "sender_token" not in properties


def test_parented_child_keeps_exactly_the_eleven_tools(tmp_path):
    proxy, _ = _proxy(tmp_path, standalone=False, parent="Blue-Lake")

    assert _names(proxy) == [tool["name"] for tool in TOOL_DEFINITIONS]
    assert len(_names(proxy)) == 11
    with pytest.raises(ProxyError, match="allowlisted"):
        _dispatch(proxy, "ensure_project", {})
    with pytest.raises(ProxyError, match="allowlisted"):
        _dispatch(proxy, "register_agent", {"program": "codex", "model": "gpt"})


def test_a_failed_schema_fetch_is_retried_on_the_next_list(tmp_path):
    class FlakyMail(FullMail):
        def __init__(self):
            super().__init__()
            self.failed = False

        def tool_schemas(self):
            if not self.failed:
                self.failed = True
                raise RuntimeError("Mail is restarting")
            return super().tool_schemas()

    mail = FlakyMail()
    proxy = AgentStackProxy(
        IdentityStore(tmp_path / "identity"),
        SnapshotStore(tmp_path / "snapshot.json"),
        mail,
    )
    proxy.bind_direct(
        agent_name=SELF, project_key=PROJECT, owner_token=TOKEN, standalone=True,
    )
    assert len(proxy.tool_definitions()) == 11
    assert len(proxy.tool_definitions()) == 28


def test_standalone_flag_without_a_direct_binding_does_not_widen(tmp_path):
    proxy = AgentStackProxy(
        IdentityStore(tmp_path / "identity"),
        SnapshotStore(tmp_path / "snapshot.json"),
        FullMail(),
    )
    assert _names(proxy) == [tool["name"] for tool in TOOL_DEFINITIONS]


_MINIMAL = {
    "ensure_project": {},
    "register_agent": {"program": "codex", "model": "gpt-example"},
    "macro_start_session": {"program": "codex", "model": "gpt-example"},
    "fetch_summary": {},
    "fetch_topic": {"topic_name": "release"},
    "health_check": {},
    "list_contacts": {},
    "macro_contact_handshake": {"target": "Peer-Agent"},
    "macro_file_reservation_cycle": {"paths": ["src/a.py"]},
    "mark_message_read": {"message_id": 7},
    "request_contact": {"to_agent": "Peer-Agent"},
    "respond_contact": {"from_agent": "Peer-Agent", "accept": True},
    "retire_agent": {},
    "search_messages": {"query": "plan"},
    "set_contact_policy": {"policy": "open"},
    "summarize_thread": {"thread_id": "T-1"},
    "unretire_agent": {},
    "fetch_inbox": {"include_bodies": True},
    "send_message": {"to": ["Peer-Agent"], "subject": "s", "body_md": "b"},
    "reply_message": {"message_id": 1, "body_md": "b"},
    "acknowledge_message": {"message_id": 1},
    "reserve_files": {"paths": ["src/a.py"]},
    "renew_reservations": {},
    "release_reservations": {},
    "whois": {"name": "Peer-Agent"},
}


@pytest.mark.parametrize("name", list(TOOL_TABLE))
def test_every_table_row_uses_the_bound_name_or_refuses_another(tmp_path, name):
    """The table is the contract: no row may act as a caller-named agent."""
    spec = TOOL_TABLE[name]
    if spec.self_arg is None:
        pytest.skip("this tool does not name the caller")
    proxy, mail = _proxy(tmp_path)
    arguments = dict(_MINIMAL.get(name, {}))
    arguments[spec.self_arg] = "Other-Agent"

    try:
        result = _dispatch(proxy, name, arguments)
    except (ProxyError, TypeError, ValueError):
        return
    # A tool that accepts the call must still have used the binding's name.
    assert mail.calls, name
    upstream = mail.calls[-1][1]
    if "$self" in spec.fixed.values():
        assert SELF in upstream.values(), (name, upstream)
        assert "Other-Agent" not in upstream.values(), (name, upstream)
    assert result is not None


def test_register_agent_uses_the_binding_and_rejects_another_name(tmp_path):
    proxy, mail = _proxy(tmp_path)

    _dispatch(proxy, "register_agent", {"program": "codex", "model": "gpt-example"})
    assert mail.calls[-1][1]["name"] == SELF
    assert mail.calls[-1][1]["registration_token"] == TOKEN

    with pytest.raises(ProxyError, match="name"):
        _dispatch(proxy, "register_agent", {
            "program": "codex", "model": "gpt-example", "name": "Other-Agent",
        })


def test_a_supplied_owner_token_cannot_replace_the_binding_token(tmp_path):
    proxy, _ = _proxy(tmp_path)
    with pytest.raises(ProxyError, match="registration_token"):
        _dispatch(proxy, "register_agent", {
            "program": "codex", "model": "gpt-example",
            "registration_token": "another-token",
        })


def test_register_agent_never_returns_the_owner_token(tmp_path):
    proxy, _ = _proxy(tmp_path)
    server = StdioMcpServer(proxy)
    response = server.handle({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "register_agent",
            "arguments": {"program": "codex", "model": "gpt-example"},
        },
    })
    text = json.dumps(response)
    assert TOKEN not in text
    assert "[redacted]" in text


def test_ensure_project_and_macro_start_session_pin_the_project(tmp_path):
    proxy, mail = _proxy(tmp_path)
    _dispatch(proxy, "ensure_project", {"human_key": PROJECT})
    assert mail.calls[-1] == ("ensure_project", {"human_key": PROJECT})

    with pytest.raises(ProxyError, match="human_key"):
        _dispatch(proxy, "ensure_project", {"human_key": "/other/project"})

    with pytest.raises(ProxyError, match="human_key"):
        _dispatch(proxy, "macro_start_session", {
            "program": "codex", "model": "gpt-example",
            "human_key": "/other/project",
        })
    with pytest.raises(ProxyError, match="agent_name"):
        _dispatch(proxy, "macro_start_session", {
            "program": "codex", "model": "gpt-example",
            "agent_name": "Other-Agent",
        })


def test_retire_and_unretire_only_accept_the_bound_agent(tmp_path):
    proxy, mail = _proxy(tmp_path)
    for name in ("retire_agent", "unretire_agent"):
        _dispatch(proxy, name, {})
        assert mail.calls[-1][1]["agent_name"] == SELF
        assert mail.calls[-1][1]["registration_token"] == TOKEN
        with pytest.raises(ProxyError, match="agent_name"):
            _dispatch(proxy, name, {"agent_name": "Other-Agent"})


def test_contact_tools_fix_only_the_callers_side(tmp_path):
    proxy, mail = _proxy(tmp_path)

    _dispatch(proxy, "request_contact", {"to_agent": "Peer-Agent"})
    assert mail.calls[-1][1]["from_agent"] == SELF
    assert mail.calls[-1][1]["to_agent"] == "Peer-Agent"

    _dispatch(proxy, "respond_contact", {"from_agent": "Peer-Agent", "accept": True})
    assert mail.calls[-1][1]["to_agent"] == SELF
    assert mail.calls[-1][1]["from_agent"] == "Peer-Agent"

    with pytest.raises(ProxyError, match="from_agent"):
        _dispatch(proxy, "request_contact", {
            "from_agent": "Other-Agent", "to_agent": "Peer-Agent",
        })


def test_whois_still_names_its_target_not_the_caller(tmp_path):
    proxy, mail = _proxy(tmp_path)
    _dispatch(proxy, "whois", {"name": "Peer-Agent"})
    assert mail.calls[-1][1]["agent_name"] == "Peer-Agent"
