"""Versioned identity and isolation contract for the extracted service."""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType

CONTRACT_VERSION = 1

RUNTIME_REQUIRED_TOOLS = frozenset(
    {
        "acknowledge_message",
        "ensure_project",
        "fetch_inbox",
        "file_reservation_paths",
        "health_check",
        "register_agent",
        "release_file_reservations",
        "renew_file_reservations",
        "retire_agent",
        "send_message",
        "set_contact_policy",
        "whois",
    }
)

MODEL_COMPATIBILITY_TOOLS = frozenset(
    {
        "acknowledge_message",
        "ensure_project",
        "fetch_inbox",
        "fetch_summary",
        "fetch_topic",
        "file_reservation_paths",
        "health_check",
        "list_contacts",
        "macro_contact_handshake",
        "macro_file_reservation_cycle",
        "macro_start_session",
        "mark_message_read",
        "register_agent",
        "release_file_reservations",
        "renew_file_reservations",
        "reply_message",
        "request_contact",
        "respond_contact",
        "search_messages",
        "send_message",
        "set_contact_policy",
        "summarize_thread",
        "whois",
    }
)

# Published after the cutover, deliberately kept out of the two sets above.
#
# Those sets record what the frozen predecessor exposed; growing either one
# would claim this tool was part of that surface, which it was not. This set
# says the true thing instead: the surface gained a tool, on a date, for a
# reason, and the ledger of intentional differences carries the rest.
#
# unretire_agent is here because retirement had become one-way in practice. A
# session ending outside tmux could resolve an unrelated live agent's name and
# retire it (two agents lost that way on 2026-08-27), and nothing on the
# published surface could undo it: register_agent does not clear retired_at,
# and the tool that does was excluded as "not in the predecessor". Recovery
# meant editing the database by hand, which is the worst tool to reach for
# during an incident.
POST_CUTOVER_PUBLISHED_TOOLS = frozenset({"unretire_agent"})

COMPATIBILITY_TOOLS = (
    RUNTIME_REQUIRED_TOOLS | MODEL_COMPATIBILITY_TOOLS | POST_CUTOVER_PUBLISHED_TOOLS
)

# Local presentation tools also available over direct loopback HTTP. They
# have no predecessor Mail operation or candidate namespace dispatch.
DIRECT_LOCAL_TOOLS = frozenset({"show_files"})
PEER_TOOLS = frozenset({"send_sticker", "spawn_peer_child"})
PUBLISHED_TOOLS = COMPATIBILITY_TOOLS | DIRECT_LOCAL_TOOLS | PEER_TOOLS

# The recorded live fixture describes the predecessor. Project mode still
# needs the key at execution time, even though the published shape allows None.
OPTIONAL_SCOPE_ARGUMENTS = MappingProxyType({
    tool: "human_key" if tool in {"ensure_project", "macro_start_session"} else "project_key"
    for tool in COMPATIBILITY_TOOLS - {"health_check"}
})
SCOPE_ARGUMENT_DESCRIPTION = "Required in project mode."
INBOX_CURSOR_MAX = 2**63 - 1


def published_input_schema(tool: str, legacy_schema: dict) -> dict:
    """Apply the published scope and inbox cursor arguments to the live capture."""
    argument = OPTIONAL_SCOPE_ARGUMENTS.get(tool)
    if argument is None:
        return legacy_schema
    properties = legacy_schema["properties"]
    required = [key for key in legacy_schema["required"] if key != argument]
    schema = {
        **legacy_schema,
        "properties": {
            **properties,
            argument: {
                "anyOf": [properties[argument], {"type": "null"}],
                "default": None,
                "description": SCOPE_ARGUMENT_DESCRIPTION,
            },
        },
    }
    if required:
        schema["required"] = required
    else:
        schema.pop("required")
    if tool == "fetch_inbox":
        for cursor in ("since_id", "before_id"):
            schema["properties"][cursor] = {
                "anyOf": [
                    {"type": "integer", "minimum": 0, "maximum": INBOX_CURSOR_MAX},
                    {"type": "null"},
                ],
                "default": None,
            }
        for flag in ("unread_only", "unacked_only"):
            schema["properties"][flag] = {"type": "boolean", "default": False}
    if tool in {"send_message", "reply_message"}:
        schema["properties"]["wake"] = {
            "anyOf": [{"type": "string"}, {"type": "null"}],
            "default": None,
        }
    return schema

LOCAL_ONLY_TOOLS = frozenset(
    {
        "bootstrap",
        "reserve_files",
        "renew_reservations",
        "release_reservations",
        "runtime_status",
    }
)

NON_COMPATIBILITY_UPSTREAM_TOOLS = frozenset(
    {
        "archive_project",
        "create_agent_identity",
        "deregister_agent",
        "expire_window",
        "force_release_file_reservation",
        "hard_delete_agent",
        "hard_delete_project",
        "install_precommit_guard",
        "list_window_identities",
        "macro_prepare_thread",
        "purge_old_messages",
        "rename_window",
        "summarize_recent",
        "unarchive_project",
        "uninstall_precommit_guard",
    }
)

POLICY_EXCLUDED_UPSTREAM_TOOLS = frozenset(
    {
        "create_agent_identity",
        "hard_delete_agent",
        "hard_delete_project",
        "purge_old_messages",
    }
)

SERVICE_IDENTITY = MappingProxyType(
    {
        # What humans see (MCP serverInfo.name, banners). Distribution and
        # Python package names remain agentstack-mail, while every MCP client
        # registration uses the product key orrery-mail.
        "display_name": "ORRERY Mail",
        "distribution": "agentstack-mail",
        "python_package": "agentstack_mail",
        "cli": "agentstack-mail",
        "mcp_provider_identity": "orrery-mail",
        "claude_client_key": "orrery-mail",
        "codex_client_key": "orrery-mail",
        "client_key_policy": "fixed",
        "launchd_label": "org.orrery.mail",
        "systemd_unit": "agentstack-mail.service",
        "environment_prefix": "AGENTSTACK_MAIL_",
    }
)


@dataclass(frozen=True, slots=True)
class IsolationDefaults:
    """Defaults that cannot collide with a stock or existing AgentMail service."""

    host: str = "127.0.0.1"
    port: int = 18765
    mcp_path: str = "/mcp"
    api_path: str = "/api/"
    home: str = "~/.agentstack/mail"
    database: str = "~/.agentstack/mail/storage.sqlite3"
    archive: str = "~/.agentstack/mail/archive"
    signals: str = "~/.agentstack/mail/signals"

    @property
    def mcp_url(self) -> str:
        return f"http://{self.host}:{self.port}{self.mcp_path}"

    @property
    def api_url(self) -> str:
        return f"http://{self.host}:{self.port}{self.api_path}"


ISOLATION_DEFAULTS = IsolationDefaults()

# The legacy values are test data only. Production code must not fall back to
# them when an AgentStack-specific value is absent.
LEGACY_COLLISION_VALUES = MappingProxyType(
    {
        "python_package": "mcp_agent_mail",
        "mcp_provider_identity": "mcp-agent-mail",
        "port": 8765,
        "database": "./storage.sqlite3",
        "archive": "~/.mcp_agent_mail_git_mailbox_repo",
        "signals": "~/.mcp_agent_mail/signals",
    }
)
