from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agentstack_codex_app.identity_store import IdentityStore, build_binding
from agentstack_codex_app.mcp_server import (
    AgentStackProxy,
    ProxyConfig,
    ProxyError,
    StdioMcpServer,
    TOOL_DEFINITIONS,
    _dispatch,
)
from agentstack_codex_app.snapshot import SnapshotStore, runtime_record


class FakeAgentMail:
    def __init__(self):
        self.calls = []

    def _record(self, name, kwargs, result):
        self.calls.append((name, kwargs))
        return result

    def fetch_inbox(self, **kwargs):
        cursor = kwargs.get("since_id")
        rows = [{"id": 7, "subject": "Review"}] if cursor is None or cursor < 7 else []
        return self._record("fetch_inbox", kwargs, rows)

    def send_message(self, **kwargs):
        return self._record("send_message", kwargs, {"count": 1})

    def reply_message(self, **kwargs):
        return self._record(
            "reply_message", kwargs, {"id": 9, "reply_to": kwargs["message_id"]}
        )

    def acknowledge_message(self, **kwargs):
        return self._record(
            "acknowledge_message", kwargs, {"message_id": kwargs["message_id"]}
        )

    def reserve_files(self, **kwargs):
        return self._record("reserve_files", kwargs, {"granted": [], "conflicts": []})

    def renew_reservations(self, **kwargs):
        return self._record("renew_reservations", kwargs, {"renewed": 1})

    def release_reservations(self, **kwargs):
        return self._record("release_reservations", kwargs, {"released": 1})

    def whois(self, **kwargs):
        return self._record(
            "whois", kwargs, {"name": kwargs["agent_name"], "program": "claude-code"}
        )


def _save_identity(
    store: IdentityStore,
    *,
    session_id="session-example",
    agent_id=None,
    agent_name="Calm-Noether",
):
    binding = build_binding(
        session_id=session_id,
        agent_id=agent_id,
        agent_name=agent_name,
        project_key="/workspace/example",
    )
    store.save(binding)
    store.store_owner_token(binding["external_id"], "owner-secret")
    return binding


def _proxy(tmp_path):
    identities = IdentityStore(tmp_path / "identity")
    binding = _save_identity(identities)
    snapshots = SnapshotStore(tmp_path / "snapshot.json")
    snapshots.upsert(
        runtime_record(
            binding,
            {"model": "gpt-example", "cwd": "/workspace/example"},
            state="working",
        )
    )
    mail = FakeAgentMail()
    return AgentStackProxy(identities, snapshots, mail), mail


def test_absolute_candidate_keeps_separate_backend_from_default_proxy(tmp_path):
    from dataclasses import dataclass
    from agentstack_mail.reservation_paths import normalize_path, paths_overlap

    @dataclass(frozen=True)
    class FakeLease:
        owner: str
        path: object

    class FakeDispatch:
        def __init__(self):
            self.leases: list[FakeLease] = []

        def dispatch(self, operation, arguments):
            assert arguments["agent_name"] == "Calm-Noether"
            assert arguments["registration_token"] == "owner-secret"
            paths = [normalize_path(raw) for raw in arguments["paths"]]
            if operation == "reserve_files":
                granted = [FakeLease(arguments["agent_name"], path) for path in paths]
                self.leases.extend(granted)
                return granted
            if operation == "check_reservations":
                return all(
                    any(paths_overlap(lease.path, path) for lease in self.leases)
                    for path in paths
                )
            raise AssertionError(f"unexpected operation: {operation}")

    proxy, mail = _proxy(tmp_path)
    proxy.bootstrap("session-example")
    backend = FakeDispatch()
    candidate = proxy.candidate_reservations(
        "session-example", cwd=tmp_path, dispatch=backend.dispatch
    )
    granted = candidate.call("reserve_files", paths=["new.py"])
    assert granted[0].path.value == str(tmp_path / "new.py")
    assert candidate.call("check_reservations", paths=[str(tmp_path / "new.py")])
    assert not mail.calls
    proxy.reserve_files("session-example", [str(tmp_path / "new.py")])
    assert mail.calls[-1][1]["paths"] == [str(tmp_path / "new.py")]
    proxy.reserve_files("session-example", ["new.py"])
    assert mail.calls[-1][1]["paths"] == ["new.py"]
    other = proxy.candidate_reservations(
        "wrong-session", cwd=tmp_path, dispatch=backend.dispatch
    )
    with pytest.raises(ProxyError):
        other.call("reserve_files", paths=["new.py"])


def test_bootstrap_binds_process_and_runtime_status_never_exposes_token(tmp_path):
    proxy, _ = _proxy(tmp_path)
    status = proxy.bootstrap("session-example")

    assert status["external_id"] == "codex:session-example"
    assert status["state"] == "working"
    assert status["lineage"] == {
        "kind": "root",
        "root_external_id": "codex:session-example",
        "parent_external_id": None,
    }
    assert "owner-secret" not in json.dumps(status)
    with pytest.raises(ProxyError, match="already bound"):
        proxy.bootstrap("other-session")


def test_bridge_binding_wins_over_misleading_shell_identity(tmp_path):
    config = ProxyConfig.from_env(
        {
            "AGENTSTACK_MCP_URL": "http://agent-mail.invalid/api/",
            "AGENTSTACK_RUNTIME_DIR": str(tmp_path),
            "AGENT_NAME": "CocoaPasteur",
            "TMUX": "/tmp/tmux/default,1,0",
            "TMUX_PANE": "%99",
        }
    )
    proxy, _ = _proxy(tmp_path)

    status = proxy.bootstrap("session-example")

    assert not config.is_direct
    assert status["agent_name"] == "Calm-Noether"
    assert "CocoaPasteur" not in json.dumps(status)


def test_missing_bridge_binding_stops_without_guessing_a_name(tmp_path):
    proxy = AgentStackProxy(
        IdentityStore(tmp_path / "identity"),
        SnapshotStore(tmp_path / "snapshot.json"),
        FakeAgentMail(),
        bootstrap_wait_seconds=0,
    )

    with pytest.raises(ProxyError, match="identity is unavailable") as failure:
        proxy.bootstrap("missing-session")

    assert proxy.bound_binding is None
    assert "agent" not in str(failure.value).lower()


def test_subagent_bootstrap_waits_for_bridge_observed_pair_and_parent(tmp_path):
    identities = IdentityStore(tmp_path / "identity")
    _save_identity(identities)
    snapshots = SnapshotStore(tmp_path / "snapshot.json")
    mail = FakeAgentMail()
    created = False

    def bridge_catches_up(_seconds):
        nonlocal created
        if not created:
            _save_identity(
                identities,
                agent_id="child-example",
                agent_name="Quiet-Curie",
            )
            created = True

    proxy = AgentStackProxy(
        identities,
        snapshots,
        mail,
        bootstrap_wait_seconds=0.2,
        sleeper=bridge_catches_up,
    )
    status = proxy.bootstrap("session-example", "child-example")
    assert status["parent_external_id"] == "codex:session-example"
    assert status["lineage"]["kind"] == "subagent"


def test_subagent_bootstrap_rejects_unobserved_agent_id(tmp_path):
    proxy, _ = _proxy(tmp_path)
    proxy.bootstrap_wait_seconds = 0
    with pytest.raises(ProxyError, match="has not observed"):
        proxy.bootstrap("session-example", "invented-child")


def test_allowlisted_tools_inject_bound_identity_and_owner_token(tmp_path):
    proxy, mail = _proxy(tmp_path)
    proxy.bootstrap("session-example")

    assert proxy.fetch_inbox("session-example", include_bodies=True)[0]["id"] == 7
    assert proxy.send_message(
        "session-example",
        to=["Quiet-Curie"],
        subject="Result",
        body_md="Done",
    ) == {"count": 1}
    proxy.acknowledge_message("session-example", 7)
    proxy.reserve_files("session-example", ["src/*.py"], reason="P2")
    proxy.renew_reservations("session-example", file_reservation_ids=[11])
    proxy.release_reservations("session-example")

    for _, arguments in mail.calls:
        assert arguments["project_key"] == "/workspace/example"
        assert arguments["agent_name"] == "Calm-Noether"
    send = next(args for name, args in mail.calls if name == "send_message")
    assert send["registration_token"] == "owner-secret"


def test_session_bound_surface_needs_no_caller_identity_after_bootstrap(tmp_path):
    proxy, mail = _proxy(tmp_path)
    proxy.bootstrap("session-example")

    status = _dispatch(proxy, "runtime_status", {})
    inbox = _dispatch(proxy, "fetch_inbox", {"include_bodies": True, "since_id": 0})
    sent = _dispatch(
        proxy,
        "send_message",
        {"to": ["Quiet-Curie"], "subject": "Result", "body_md": "Done"},
    )
    reserved = _dispatch(proxy, "reserve_files", {"paths": ["src/*.py"]})

    assert status["agent_name"] == "Calm-Noether"
    assert inbox[0]["id"] == 7
    assert next(args for name, args in mail.calls if name == "fetch_inbox")["since_id"] == 0
    assert sent == {"count": 1}
    assert reserved == {"granted": [], "conflicts": []}
    assert {arguments["agent_name"] for _, arguments in mail.calls} == {
        "Calm-Noether"
    }


def test_bound_inbox_accepts_maximum_cursor(tmp_path):
    proxy, mail = _proxy(tmp_path)
    proxy.bootstrap("session-example")
    maximum = 2**63 - 1
    assert _dispatch(proxy, "fetch_inbox", {"since_id": maximum}) == []
    assert mail.calls[-1][1]["since_id"] == maximum
    tool = next(definition for definition in TOOL_DEFINITIONS if definition["name"] == "fetch_inbox")
    assert tool["inputSchema"]["properties"]["since_id"]["maximum"] == maximum


@pytest.mark.parametrize("since_id", [-1, True, 1.0, "1", 2**63, 10**30])
def test_bound_inbox_rejects_invalid_cursors(tmp_path, since_id):
    proxy, mail = _proxy(tmp_path)
    proxy.bootstrap("session-example")
    with pytest.raises(ProxyError, match="since_id must be an integer between"):
        _dispatch(proxy, "fetch_inbox", {"since_id": since_id})
    assert all(name != "fetch_inbox" for name, _ in mail.calls)


def test_unbound_status_fails_closed_without_identity_candidates(tmp_path):
    proxy = AgentStackProxy(
        IdentityStore(tmp_path / "identity"),
        SnapshotStore(tmp_path / "snapshot.json"),
        FakeAgentMail(),
    )

    with pytest.raises(ProxyError, match="bootstrap") as failure:
        _dispatch(proxy, "runtime_status", {})

    assert "CocoaPasteur" not in str(failure.value)


def test_bridge_tools_reject_caller_supplied_identity_after_bootstrap(tmp_path):
    proxy, _ = _proxy(tmp_path)
    proxy.bootstrap("session-example")

    for supplied in (
        {"session_id": "session-example"},
        {"agent_id": None},
        {"project_key": "/workspace/example"},
        {"agent_name": "Calm-Noether"},
    ):
        with pytest.raises(ProxyError, match="caller-supplied runtime identity"):
            _dispatch(proxy, "fetch_inbox", supplied)


def test_proxy_rejects_cross_binding_and_unsafe_reservation_paths(tmp_path):
    proxy, _ = _proxy(tmp_path)
    proxy.bootstrap("session-example")
    with pytest.raises(ProxyError, match="does not match"):
        proxy.fetch_inbox("session-example", agent_id="invented-child")
    with pytest.raises(ProxyError, match="must not contain"):
        proxy.reserve_files("session-example", ["src/../private"])


@pytest.mark.parametrize("paths", [
    ["/workspace/project/src/new file.py"],
    ["/workspace/project/src/**/*.py"],
    ["src/new.py", "docs/**"],
    ["/other/worktree/file.py", "legacy/**"],
])
def test_reservation_lifecycle_preserves_paths_and_bound_namespace(tmp_path, paths):
    proxy, mail = _proxy(tmp_path)
    proxy.bootstrap("session-example")
    proxy.reserve_files("session-example", paths, ttl_seconds=900)
    proxy.renew_reservations("session-example", paths=paths)
    proxy.release_reservations("session-example", paths=paths)
    assert [name for name, _ in mail.calls] == [
        "reserve_files", "renew_reservations", "release_reservations",
    ]
    for _, arguments in mail.calls:
        assert arguments["paths"] == paths
        assert arguments["project_key"] == "/workspace/example"
        assert arguments["agent_name"] == "Calm-Noether"
        assert arguments["registration_token"] == "owner-secret"


@pytest.mark.parametrize("tool", ["reserve_files", "renew_reservations", "release_reservations"])
@pytest.mark.parametrize("paths", [
    ["src/../private"], ["/workspace/../private"], ["/workspace/**/../private"],
    ["/workspace/bad\x00path"], [""], [7], "file.py", ["x" * 1025], ["x"] * 101,
])
def test_reservation_lifecycle_rejects_invalid_paths_before_sending(tmp_path, tool, paths):
    proxy, mail = _proxy(tmp_path)
    proxy.bootstrap("session-example")
    with pytest.raises(ProxyError):
        getattr(proxy, tool)("session-example", paths=paths)
    assert not mail.calls


def test_stdio_server_lists_only_allowlisted_tools_and_rejects_passthrough(tmp_path):
    proxy, _ = _proxy(tmp_path)
    server = StdioMcpServer(proxy)
    listed = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    names = {tool["name"] for tool in listed["result"]["tools"]}
    assert names == {
        "bootstrap",
        "fetch_inbox",
        "send_message",
        "spawn_peer_child",
        "send_sticker",
        "reply_message",
        "acknowledge_message",
        "reserve_files",
        "renew_reservations",
        "release_reservations",
        "runtime_status",
        "show_files",
        "whois",
    }
    assert names == {tool["name"] for tool in TOOL_DEFINITIONS}

    response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "retire_agent", "arguments": {}},
        }
    )
    assert response["result"]["isError"] is True
    assert "allowlisted" in response["result"]["content"][0]["text"]


@pytest.mark.parametrize("management_name", ("inspect_enrollment", "claim_agent", "recover_agent", "agentstack_enroll"))
def test_operator_enrollment_is_absent_from_proxy_catalog_and_dispatch(tmp_path, management_name):
    proxy, _ = _proxy(tmp_path)
    server = StdioMcpServer(proxy)
    listed = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert management_name not in {tool["name"] for tool in listed["result"]["tools"]}

    response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": management_name, "arguments": {}},
        }
    )
    assert response["result"]["isError"] is True
    assert "allowlisted" in response["result"]["content"][0]["text"]


def test_only_bootstrap_accepts_caller_supplied_runtime_identity():
    by_name = {tool["name"]: tool for tool in TOOL_DEFINITIONS}

    assert by_name["bootstrap"]["inputSchema"]["required"] == ["session_id"]
    assert "session_id" in by_name["bootstrap"]["inputSchema"]["properties"]
    for name, tool in by_name.items():
        if name == "bootstrap":
            continue
        properties = tool["inputSchema"]["properties"]
        assert "session_id" not in properties, name
        assert "agent_id" not in properties, name


def test_mcp_server_script_runs_directly_without_plugin_root_env(tmp_path):
    runtime = tmp_path / "runtime"
    identities = IdentityStore(runtime / "identity")
    _save_identity(identities)
    script = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "agentstack_codex_app"
        / "mcp_server.py"
    )
    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18"},
        },
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "bootstrap",
                "arguments": {"session_id": "session-example"},
            },
        },
    ]
    environment = os.environ.copy()
    environment.pop("PLUGIN_ROOT", None)
    environment.pop("PLUGIN_DATA", None)
    environment["AGENTSTACK_CODEX_APP_RUNTIME_DIR"] = str(runtime)
    environment["AGENTSTACK_MCP_URL"] = "http://agent-mail.invalid/api/"
    result = subprocess.run(
        [sys.executable, str(script)],
        input="\n".join(json.dumps(item) for item in requests) + "\n",
        text=True,
        capture_output=True,
        env=environment,
        timeout=3,
    )
    assert result.returncode == 0
    responses = [json.loads(line) for line in result.stdout.splitlines()]
    assert responses[0]["result"]["serverInfo"]["name"] == "agentstack"
    assert len(responses[1]["result"]["tools"]) == 13
    status = responses[2]["result"]["structuredContent"]
    assert status["external_id"] == "codex:session-example"
    assert "owner-secret" not in result.stdout


def test_whois_lets_a_child_confirm_a_recipient_name(tmp_path):
    proxy, mail = _proxy(tmp_path)
    proxy.bootstrap("session-example")

    profile = _dispatch(proxy, "whois", {"name": "BraveFaraday"})

    assert profile["name"] == "BraveFaraday"
    name, kwargs = mail.calls[-1]
    assert name == "whois"
    assert kwargs["agent_name"] == "BraveFaraday"
    assert kwargs["project_key"] == "/workspace/example"
    # The owner token travels to the server, never back to the model.
    assert kwargs["registration_token"] == "owner-secret"
    assert "owner-secret" not in json.dumps(profile)
    with pytest.raises(ProxyError):
        _dispatch(proxy, "whois", {"name": ""})


def test_server_error_text_reaches_the_model_with_secrets_redacted():
    from agentstack_codex_app.agent_mail_client import (
        AgentMailError,
        _decode_tool_response,
    )

    unknown = {
        "result": {
            "isError": True,
            "content": [{"type": "text", "text": (
                "Error calling tool 'send_message': Unknown recipient "
                "'baravefaraday': looks like a Unix username.\nsecond line"
            )}],
        }
    }
    with pytest.raises(AgentMailError) as excinfo:
        _decode_tool_response(unknown)
    message = str(excinfo.value)
    # The reason is what lets the child correct the name instead of giving up.
    assert "Unknown recipient 'baravefaraday'" in message
    assert "second line" not in message

    token = "A" * 24 + "b8c9d0e1f2a3b4c5d6e7f8a9"
    leaky = {
        "result": {
            "isError": True,
            "content": [{"type": "text", "text": f"bad bearer {token} rejected"}],
        }
    }
    with pytest.raises(AgentMailError) as excinfo:
        _decode_tool_response(leaky)
    assert token not in str(excinfo.value)
    assert "[redacted]" in str(excinfo.value)

    empty = {"result": {"isError": True, "content": []}}
    with pytest.raises(AgentMailError, match="^ORRERY Mail tool call failed$"):
        _decode_tool_response(empty)


def test_show_files_checks_paths_locally_and_contacts_nothing(tmp_path, monkeypatch):
    proxy, mail = _proxy(tmp_path)
    work = tmp_path / "work"
    (work / "docs").mkdir(parents=True)
    (work / "docs/report.md").write_text("# secret body\n")
    (work / "figure.PNG").write_bytes(b"\x89PNG")
    (work / "link.md").symlink_to(work / "docs/report.md")
    outside = tmp_path / "elsewhere.md"
    outside.write_text("# external report")
    # The Bridge snapshot knows the agent's working folder; the proxy's cwd does not count.
    proxy.snapshots.upsert(runtime_record(
        build_binding(session_id="session-example", agent_id=None, agent_name="Calm-Noether",
                      project_key="/workspace/example"),
        {"model": "gpt-example", "cwd": str(work)}, state="working"))
    monkeypatch.chdir(tmp_path)
    proxy.bootstrap("session-example")

    result = _dispatch(proxy, "show_files", {"paths": [
        "docs/report.md", str(work / "figure.PNG"), "missing.md", "docs", "link.md", "../elsewhere.md", str(outside)]})

    assert result["present"] == ["docs/report.md", str(work / "figure.PNG"), str(outside)]
    by_path = {item["path"]: item for item in result["files"]}
    assert by_path["docs/report.md"] == {"path": "docs/report.md", "exists": True, "kind": "file", "bytes": 14}
    assert by_path[str(work / "figure.PNG")]["kind"] == "image"
    assert by_path["missing.md"] == {"path": "missing.md", "exists": False}
    assert by_path["docs"]["kind"] == "other"
    assert by_path["link.md"]["kind"] == "other"          # never followed
    assert by_path["../elsewhere.md"] == {"path": "../elsewhere.md", "outside_working_folder": True}
    assert "secret body" not in json.dumps(result)          # the content is not read
    assert mail.calls == []                                 # nothing reaches ORRERY Mail


def test_show_files_without_a_known_folder_leaves_relative_paths_to_the_cockpit(tmp_path, monkeypatch):
    identities = IdentityStore(tmp_path / "identity")
    _save_identity(identities)
    proxy = AgentStackProxy(identities, SnapshotStore(tmp_path / "snapshot.json"), FakeAgentMail())
    (tmp_path / "here.md").write_text("x")
    monkeypatch.chdir(tmp_path)                             # even where the file is
    proxy.bootstrap("session-example")
    result = _dispatch(proxy, "show_files", {"paths": ["here.md"]})
    assert result["files"] == [{"path": "here.md", "checked": False}]


def test_show_files_needs_bootstrap(tmp_path):
    proxy, mail = _proxy(tmp_path)
    with pytest.raises(ProxyError, match="bootstrap"):
        _dispatch(proxy, "show_files", {"paths": ["a.md"]})
    assert mail.calls == []


@pytest.mark.parametrize("paths", ([], ["a"] * 9, ["~/a.md"], ["https://example.com/a.png"], ["a\nb"], [7], "a.md"))
def test_show_files_refuses_unbounded_or_non_path_arguments(tmp_path, paths):
    proxy, mail = _proxy(tmp_path)
    proxy.bootstrap("session-example")
    with pytest.raises(ProxyError):
        _dispatch(proxy, "show_files", {"paths": paths})
    assert mail.calls == []


def test_show_files_description_says_when_to_use_it():
    tool = next(tool for tool in TOOL_DEFINITIONS if tool["name"] == "show_files")
    text = tool["description"]
    for phrase in ("cockpit", "History", "preview", "created or changed", "image",
                   "right before your final message", "outside your working folder", "absolute path",
                   "Nothing is sent or written"):
        assert phrase in text, phrase
    assert tool["inputSchema"]["required"] == ["paths"]
    assert tool["inputSchema"]["properties"]["paths"]["maxItems"] == 8


def test_send_message_forwards_wake_and_rejects_invalid_values(tmp_path):
    from agentstack_codex_app.agent_mail_client import AgentMailClient

    proxy, mail = _proxy(tmp_path)
    proxy.bootstrap("session-example")

    for mode in ("to", "none", "all"):
        _dispatch(
            proxy,
            "send_message",
            {"to": ["Quiet-Curie"], "subject": "Hi", "body_md": "Body", "wake": mode},
        )
        assert mail.calls[-1] == ("send_message", {**mail.calls[-1][1], "wake": mode})

    with pytest.raises(ProxyError, match="wake must be all, to, or none"):
        _dispatch(
            proxy,
            "send_message",
            {"to": ["Quiet-Curie"], "subject": "Hi", "body_md": "Body", "wake": "quiet"},
        )

    sent_payloads = []

    def transport(payload):
        sent_payloads.append(payload)
        return {"jsonrpc": "2.0", "id": payload["id"], "result": {"structuredContent": {"count": 1}}}

    client = AgentMailClient(transport)
    client.send_message(
        project_key="/workspace/example",
        agent_name="Calm-Noether",
        registration_token="owner-secret",
        to=["Quiet-Curie"],
        subject="Hi",
        body_md="Body",
        wake="to",
    )
    assert sent_payloads[-1]["params"]["arguments"]["wake"] == "to"
    client.send_message(
        project_key="/workspace/example",
        agent_name="Calm-Noether",
        registration_token="owner-secret",
        to=["Quiet-Curie"],
        subject="Hi",
        body_md="Body",
    )
    assert "wake" not in sent_payloads[-1]["params"]["arguments"]


def test_reply_message_injects_binding_and_supports_peer_recipients(tmp_path):
    proxy, mail = _proxy(tmp_path)
    proxy.bootstrap("session-example")

    default_reply = _dispatch(
        proxy, "reply_message", {"message_id": 7, "body_md": "Got it"}
    )
    peer_reply = _dispatch(
        proxy,
        "reply_message",
        {
            "message_id": 7,
            "body_md": "Cross-host reply",
            "to": ["PeerAgent@peer-host"],
            "cc": ["Quiet-Curie"],
            "subject_prefix": "RE:",
        },
    )

    assert default_reply == {"id": 9, "reply_to": 7}
    assert peer_reply == {"id": 9, "reply_to": 7}
    assert mail.calls == [
        (
            "reply_message",
            {
                "project_key": "/workspace/example",
                "agent_name": "Calm-Noether",
                "registration_token": "owner-secret",
                "message_id": 7,
                "body_md": "Got it",
                "to": None,
                "cc": None,
                "bcc": None,
                "subject_prefix": "Re:",
            },
        ),
        (
            "reply_message",
            {
                "project_key": "/workspace/example",
                "agent_name": "Calm-Noether",
                "registration_token": "owner-secret",
                "message_id": 7,
                "body_md": "Cross-host reply",
                "to": ["PeerAgent@peer-host"],
                "cc": ["Quiet-Curie"],
                "bcc": None,
                "subject_prefix": "RE:",
            },
        ),
    ]


@pytest.mark.parametrize(
    "arguments",
    [
        {"message_id": 0, "body_md": "ok"},
        {"message_id": -3, "body_md": "ok"},
        {"message_id": True, "body_md": "ok"},
        {"message_id": "7", "body_md": "ok"},
        {"message_id": 7, "body_md": ""},
        {"message_id": 7, "body_md": "ok", "subject_prefix": ""},
        {"message_id": 7, "body_md": "ok", "to": ["bad name!"]},
        {"message_id": 7, "body_md": "ok", "cc": ["missing-host@"]},
        {"message_id": 7, "body_md": "ok", "bcc": [123]},
    ],
)
def test_reply_message_rejects_invalid_arguments(tmp_path, arguments):
    proxy, mail = _proxy(tmp_path)
    proxy.bootstrap("session-example")
    with pytest.raises(ProxyError):
        _dispatch(proxy, "reply_message", arguments)
    assert mail.calls == []
