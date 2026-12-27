"""Compact published descriptions for the compatibility tools.

The upstream-derived docstrings in :mod:`agentstack_mail.app` run 500–3,000
bytes each; published verbatim, tools/list weighed 38 KB (~9,500 tokens) and
every agent session paid that before its first message. The docstrings stay in
the source as developer documentation; what MCP clients see is this table —
each entry keeps the caveats an agent actually needs at call time and nothing
else.

Two read tools (``search_messages``, ``summarize_thread``) are absent on
purpose: their descriptions are frozen by ``live-tools-list.json`` via
``test_actual_tool_schemas_match_the_frozen_live_contract`` and must publish
the fixture text unchanged.
"""

from __future__ import annotations

from types import MappingProxyType

from .show_files import DIRECT_DESCRIPTION

COMPACT_TOOL_DESCRIPTIONS = MappingProxyType(
    {
        "acknowledge_message": "Acknowledge a message with ack_required=true.",
        "ensure_project": "Get or create a project before registration. All agents must use the same absolute path as human_key.",
        "fetch_inbox": (
            "List mail without marking read/ack. since_id < ID < before_id. "
            "before_id pages by descending ID. unread_only filters unread mail. "
            "unacked_only filters pending ACK requests. Bodies only for incomplete notices."
        ),
        "fetch_summary": "Check unread and urgent counts with short previews.",
        "fetch_topic": "List recent messages tagged with a project topic.",
        "file_reservation_paths": (
            "Reserve project paths/globs before edits (exclusive=true, ttl_seconds >= 600). "
            "Check conflicts. Coordinate or wait for expiry."
        ),
        "health_check": "Check service and database readiness.",
        "show_files": DIRECT_DESCRIPTION,
        "send_sticker": "Non-sensitive question/answer sticker; also ask in chat. Stable request_id. Optional file: safe absolute path. Replies reach you; closing never answers. Answered elsewhere? Same request_id, close=true. 2-6 choices: end detail with Pick one: A | B or Pick any: A | B.",
        "spawn_peer_child": (
            "Launch a child on a paired peer. launch = /view/spawn selection + receipt; "
            "omit parent."
        ),
        "list_contacts": "List contacts and their policies.",
        "macro_contact_handshake": "Request contact and auto-accept where allowed.",
        "macro_file_reservation_cycle": "Reserve paths and check conflicts before edits (ttl_seconds >= 600).",
        "macro_start_session": "Ensure the project, register the agent and summarize its inbox.",
        "mark_message_read": "Mark a message as read.",
        "register_agent": (
            "Register or refresh this agent (program, model, task_description, "
            "last_active). Use env AGENT_NAME verbatim as name if set. "
            "Ignore format warnings in passthrough mode. Omit name to generate one. "
            "Pass registration_token if held. Keep the returned token for retire_agent."
        ),
        "release_file_reservations": (
            "Release file reservations you hold, by paths or all. Args: "
            "project_key, agent_name; optional paths."
        ),
        "renew_file_reservations": (
            "Extend the TTL of reservations you hold. Args: project_key, "
            "agent_name; optional paths, ttl_seconds."
        ),
        "reply_message": "Reply in the same thread to the original sender by default. Send a summary and paths, never whole files.",
        "request_contact": (
            "Ask another agent for contact permission (required when their "
            "policy is contacts_only). Args: project_key, requester, target."
        ),
        "respond_contact": (
            "Accept or decline a pending contact request. Args: project_key, "
            "agent_name, requester, accept."
        ),
        "retire_agent": (
            "Retire a finished agent by project_key and agent_name. Pass "
            "registration_token if held. Message history stays."
        ),
        "send_message": "Send Markdown to agents (to/cc/bcc). Share paths and a short summary, never whole files.",
        "set_contact_policy": (
            "Set an agent's inbound contact policy: open, contacts_only, or "
            "block_all. Args: project_key, agent_name, policy."
        ),
        "unretire_agent": (
            "Restore an agent that is alive but listed as retired (activity after "
            "retired_at) to receive mail again. Use project_key, agent_name and "
            "registration_token if held."
        ),
        "whois": (
            "Look up one agent's profile (program, model, task, last_active) "
            "by exact name. A 'not found' error is the normal signal that a "
            "name is free."
        ),
    }
)
