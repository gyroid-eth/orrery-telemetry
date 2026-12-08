"""Injectable ORRERY Mail client used by the Bridge and P2 MCP proxy.

The client exposes only the operations explicitly allowlisted by the Codex App
integration. Identity, project, and owner credentials are supplied by the
server-side binding; callers never provide them through the proxy tool surface.
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Mapping, Protocol


INBOX_CURSOR_MAX = 2**63 - 1
INBOX_CURSOR_ERROR = f"since_id must be an integer between 0 and {INBOX_CURSOR_MAX}"
# Delivery opens a short-lived connection for each observe/status/acquire and
# re-checks the active Mail instance before every one.  The wake loop does that
# several times per binding per tick, so reusing one successful health_check for
# a few seconds removes the HTTP storm without removing the scope guard.
INSTANCE_CACHE_SECONDS = 5.0


def valid_inbox_cursor(value: int | None) -> bool:
    return value is None or (type(value) is int and 0 <= value <= INBOX_CURSOR_MAX)


class AgentMailError(RuntimeError):
    """Raised when the ORRERY Mail transport or response is invalid."""


class AgentNotFoundError(AgentMailError):
    """Mail answered that the named agent does not exist in the project."""


# Mail sends a tool error's type only as text today, so this is the single
# place that reads its fixed not-found line (pinned by a native contract test).
# Replace it with the error type once Mail returns that in structuredContent.
_AGENT_NOT_FOUND = re.compile(r"Error calling tool 'whois': Agent '(?P<name>[^']*)' not found in project ")


def _agent_not_found(response: Mapping[str, Any], agent_name: str) -> bool:
    rpc = response.get("result")
    if response.get("error") or not isinstance(rpc, dict) or rpc.get("isError") is not True:
        return False
    content = rpc.get("content")
    first = content[0] if isinstance(content, list) and content else None
    text = first.get("text") if isinstance(first, dict) else None
    match = _AGENT_NOT_FOUND.match(text) if isinstance(text, str) else None
    return match is not None and match["name"] == agent_name


class JsonRpcTransport(Protocol):
    """Injectable JSON-RPC transport used by :class:`AgentMailClient`."""

    def __call__(self, payload: Mapping[str, Any]) -> Mapping[str, Any]: ...


@dataclass(frozen=True, slots=True)
class Registration:
    agent_name: str
    registration_token: str


class HttpJsonRpcTransport:
    """POST JSON-RPC to a configured ORRERY Mail HTTP endpoint."""

    def __init__(
        self,
        endpoint: str,
        *,
        bearer_token: str | None = None,
        timeout: float = 10.0,
        allow_redirects: bool = True,
    ) -> None:
        if not endpoint:
            raise ValueError("ORRERY Mail endpoint must be configured")
        self.endpoint = endpoint
        self.bearer_token = bearer_token
        self.timeout = timeout
        self.opener = urllib.request if allow_redirects else urllib.request.build_opener(_NoRedirect())

    def __call__(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Connection": "close",
        }
        if self.bearer_token:
            headers["Authorization"] = f"Bearer {self.bearer_token}"
        request = urllib.request.Request(
            self.endpoint,
            data=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with (self.opener.urlopen(request, timeout=self.timeout) if self.opener is urllib.request
                  else self.opener.open(request, timeout=self.timeout)) as response:
                body = json.loads(response.read())
        except (OSError, urllib.error.URLError, json.JSONDecodeError) as exc:
            raise AgentMailError("ORRERY Mail HTTP request failed") from exc
        if not isinstance(body, dict):
            raise AgentMailError("ORRERY Mail returned a non-object response")
        return body


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise AgentMailError("ORRERY Mail redirect rejected")


class AgentMailClient:
    """Perform the allowlisted Codex App operations through agent-mail."""

    # Builds disagree about whether a name-scoped tool takes an owner token.
    # The pinned upstream declares registration_token on fetch_inbox and the
    # reservation tools; older and locally-patched builds reject that same
    # argument outright. Sending it unconditionally breaks one, omitting it
    # breaks the other, and an error string is the wrong thing to branch on —
    # scripts/selftest.py already settled this by reading the schema the
    # server advertises. This does the same, once, and caches it.
    _TOKEN_PARAMS = ("registration_token", "sender_token", "agent_token")

    def __init__(self, transport: JsonRpcTransport) -> None:
        self.transport = transport
        self._request_id = 0
        self._tool_params: dict[str, frozenset[str]] | None = None
        self._instance_lock = threading.Lock()
        self._instance_id: str | None = None
        self._instance_at: float | None = None
        self._instance_cache_seconds = INSTANCE_CACHE_SECONDS

    def _advertised_parameters(self, tool_name: str) -> frozenset[str]:
        """Parameters the answering server says this tool accepts."""

        if self._tool_params is None:
            self._request_id += 1
            response = self.transport(
                {
                    "jsonrpc": "2.0",
                    "id": self._request_id,
                    "method": "tools/list",
                    "params": {},
                }
            )
            if response.get("error"):
                raise AgentMailError("ORRERY Mail tool schema discovery failed")
            result = response.get("result")
            tools = result.get("tools") if isinstance(result, dict) else None
            if not isinstance(tools, list):
                raise AgentMailError("ORRERY Mail tool schema discovery failed")
            params: dict[str, frozenset[str]] = {}
            for tool in tools:
                if not isinstance(tool, dict):
                    continue
                name = tool.get("name")
                schema = tool.get("inputSchema")
                properties = schema.get("properties") if isinstance(schema, dict) else None
                if isinstance(name, str) and isinstance(properties, dict):
                    params[name] = frozenset(properties)
            self._tool_params = params
        return self._tool_params.get(tool_name, frozenset())

    def _with_owner_token(
        self, tool_name: str, arguments: dict[str, Any], token: str | None
    ) -> dict[str, Any]:
        """Attach the owner token under whichever name this tool advertises.

        A server that does not advertise a token field on this tool is one that
        rejects it, so the argument is left off rather than guessed at.
        """

        if not token:
            return arguments
        allowed = self._advertised_parameters(tool_name)
        for field in self._TOKEN_PARAMS:
            if field in allowed:
                arguments[field] = token
                break
        return arguments

    def register_agent(
        self,
        *,
        project_key: str,
        model: str,
        registration_token: str,
        agent_name: str | None = None,
        task_description: str = "Codex App task",
    ) -> Registration:
        """Register a fresh or existing identity idempotently."""

        if not project_key or not registration_token:
            raise ValueError("project_key and registration_token are required")
        arguments: dict[str, Any] = {
            "project_key": project_key,
            "program": "codex-app",
            "model": model or "unknown",
            "task_description": task_description,
            "registration_token": registration_token,
        }
        if agent_name is not None:
            arguments["name"] = agent_name
        result = self._call_tool_object("register_agent", arguments)
        returned_name = result.get("name") or result.get("agent_name")
        if not isinstance(returned_name, str) or not returned_name:
            raise AgentMailError("register_agent response did not include an agent name")
        returned_token = result.get("registration_token")
        if returned_token is not None and returned_token != registration_token:
            raise AgentMailError("register_agent returned a conflicting owner token")
        return Registration(returned_name, registration_token)

    def fetch_inbox(
        self,
        *,
        project_key: str,
        agent_name: str,
        registration_token: str | None = None,
        limit: int = 20,
        urgent_only: bool = False,
        include_bodies: bool = False,
        since_ts: str | None = None,
        topic: str | None = None,
        since_id: int | None = None,
        peer_cursor: str | None = None,
        peer_message_ref: dict[str, Any] | None = None,
        mail_capability: str | None = None,
    ) -> list[dict[str, Any]] | dict[str, Any]:
        if not valid_inbox_cursor(since_id):
            raise AgentMailError(INBOX_CURSOR_ERROR)
        is_remote = peer_cursor is not None or peer_message_ref is not None or mail_capability is not None
        arguments: dict[str, Any] = {
            "project_key": project_key,
            "agent_name": agent_name,
            "limit": limit,
            "urgent_only": urgent_only,
            "include_bodies": include_bodies,
        }
        if is_remote:
            arguments["caller_agent_name"] = agent_name
            if registration_token:
                arguments["sender_token"] = registration_token
        else:
            self._with_owner_token("fetch_inbox", arguments, registration_token)
        _put_optional(arguments, "since_ts", since_ts)
        _put_optional(arguments, "topic", topic)
        _put_optional(arguments, "since_id", since_id)
        _put_optional(arguments, "peer_cursor", peer_cursor)
        _put_optional(arguments, "peer_message_ref", peer_message_ref)
        _put_optional(arguments, "mail_capability", mail_capability)
        value = self._call_tool("fetch_inbox", arguments)
        if is_remote:
            if isinstance(value, dict) and set(value) == {"result"} and isinstance(value["result"], dict):
                value = value["result"]
            if not isinstance(value, dict) or not isinstance(value.get("items"), list):
                raise AgentMailError("remote fetch_inbox returned an unexpected result")
            return dict(value)
        if isinstance(value, dict) and set(value) == {"result"}:
            value = value["result"]
        if not isinstance(value, list) or not all(
            isinstance(item, dict) for item in value
        ):
            raise AgentMailError("fetch_inbox returned an unexpected result")
        return [dict(item) for item in value]

    def send_message(
        self,
        *,
        project_key: str,
        agent_name: str,
        registration_token: str,
        to: list[str] | None,
        subject: str,
        body_md: str,
        cc: list[str] | None = None,
        bcc: list[str] | None = None,
        importance: str = "normal",
        ack_required: bool = False,
        thread_id: str | None = None,
        topic: str | None = None,
        peer_recipient_ref: dict[str, Any] | None = None,
        request_uuid: str | None = None,
        mail_capability: str | None = None,
    ) -> dict[str, Any]:
        is_remote = peer_recipient_ref is not None or request_uuid is not None or mail_capability is not None
        arguments: dict[str, Any] = {
            "project_key": project_key,
            "sender_name": agent_name,
            "sender_token": registration_token,
            "subject": subject,
            "body_md": body_md,
            "importance": importance,
            "ack_required": ack_required,
        }
        if is_remote:
            arguments["caller_agent_name"] = agent_name
        if to is not None:
            arguments["to"] = to
        _put_optional(arguments, "cc", cc)
        _put_optional(arguments, "bcc", bcc)
        _put_optional(arguments, "thread_id", thread_id)
        _put_optional(arguments, "topic", topic)
        _put_optional(arguments, "peer_recipient_ref", peer_recipient_ref)
        _put_optional(arguments, "request_uuid", request_uuid)
        _put_optional(arguments, "mail_capability", mail_capability)
        return self._call_tool_object("send_message", arguments)

    def reply_message(
        self,
        *,
        project_key: str,
        agent_name: str,
        registration_token: str,
        body_md: str,
        message_id: int | None = None,
        peer_message_ref: dict[str, Any] | None = None,
        to: list[str] | None = None,
        cc: list[str] | None = None,
        bcc: list[str] | None = None,
        subject_prefix: str = "Re:",
        request_uuid: str | None = None,
        mail_capability: str | None = None,
    ) -> dict[str, Any]:
        is_remote = peer_message_ref is not None or request_uuid is not None or mail_capability is not None
        arguments: dict[str, Any] = {
            "project_key": project_key,
            "sender_name": agent_name,
            "body_md": body_md,
            "subject_prefix": subject_prefix,
        }
        if is_remote:
            arguments["caller_agent_name"] = agent_name
            arguments["sender_token"] = registration_token
        else:
            self._with_owner_token("reply_message", arguments, registration_token)
        _put_optional(arguments, "message_id", message_id)
        _put_optional(arguments, "peer_message_ref", peer_message_ref)
        _put_optional(arguments, "to", to)
        _put_optional(arguments, "cc", cc)
        _put_optional(arguments, "bcc", bcc)
        _put_optional(arguments, "request_uuid", request_uuid)
        _put_optional(arguments, "mail_capability", mail_capability)
        return self._call_tool_object("reply_message", arguments)

    def acknowledge_message(
        self,
        *,
        project_key: str,
        agent_name: str,
        message_id: int,
        registration_token: str | None = None,
    ) -> dict[str, Any]:
        arguments: dict[str, Any] = {
            "project_key": project_key,
            "agent_name": agent_name,
            "message_id": message_id,
        }
        self._with_owner_token("acknowledge_message", arguments, registration_token)
        return self._call_tool_object("acknowledge_message", arguments)

    def reserve_files(
        self,
        *,
        project_key: str,
        agent_name: str,
        paths: list[str],
        ttl_seconds: int = 3600,
        exclusive: bool = True,
        reason: str = "",
        registration_token: str | None = None,
    ) -> dict[str, Any]:
        arguments: dict[str, Any] = {
            "project_key": project_key,
            "agent_name": agent_name,
            "paths": paths,
            "ttl_seconds": ttl_seconds,
            "exclusive": exclusive,
            "reason": reason,
        }
        self._with_owner_token("file_reservation_paths", arguments, registration_token)
        return self._call_tool_object("file_reservation_paths", arguments)

    def renew_reservations(
        self,
        *,
        project_key: str,
        agent_name: str,
        extend_seconds: int = 1800,
        paths: list[str] | None = None,
        file_reservation_ids: list[int] | None = None,
        registration_token: str | None = None,
    ) -> dict[str, Any]:
        arguments: dict[str, Any] = {
            "project_key": project_key,
            "agent_name": agent_name,
            "extend_seconds": extend_seconds,
        }
        self._with_owner_token("renew_file_reservations", arguments, registration_token)
        _put_optional(arguments, "paths", paths)
        _put_optional(arguments, "file_reservation_ids", file_reservation_ids)
        return self._call_tool_object("renew_file_reservations", arguments)

    def release_reservations(
        self,
        *,
        project_key: str,
        agent_name: str,
        paths: list[str] | None = None,
        file_reservation_ids: list[int] | None = None,
        registration_token: str | None = None,
    ) -> dict[str, Any]:
        arguments: dict[str, Any] = {
            "project_key": project_key,
            "agent_name": agent_name,
        }
        self._with_owner_token("release_file_reservations", arguments, registration_token)
        _put_optional(arguments, "paths", paths)
        _put_optional(arguments, "file_reservation_ids", file_reservation_ids)
        return self._call_tool_object("release_file_reservations", arguments)

    def retire_agent(
        self,
        *,
        project_key: str,
        agent_name: str,
        registration_token: str,
    ) -> dict[str, Any]:
        """Retire one Bridge-owned agent using its persisted owner token."""

        if not project_key or not agent_name or not registration_token:
            raise ValueError(
                "project_key, agent_name, and registration_token are required"
            )
        return self._call_tool_object(
            "retire_agent",
            {
                "project_key": project_key,
                "agent_name": agent_name,
                "registration_token": registration_token,
            },
        )

    def whois(
        self,
        *,
        project_key: str,
        agent_name: str,
        registration_token: str | None = None,
        caller_agent_name: str | None = None,
        mail_capability: str | None = None,
    ) -> dict[str, Any]:
        """Read one agent profile without archive commit history."""

        if not project_key or not agent_name:
            raise ValueError("project_key and agent_name are required")
        is_remote = caller_agent_name is not None or mail_capability is not None
        arguments: dict[str, Any] = {
            "project_key": project_key,
            "agent_name": agent_name,
            "include_recent_commits": False,
        }
        if is_remote:
            if registration_token:
                arguments["sender_token"] = registration_token
        else:
            self._with_owner_token("whois", arguments, registration_token)
        _put_optional(arguments, "caller_agent_name", caller_agent_name)
        _put_optional(arguments, "mail_capability", mail_capability)
        response = self._request_tool("whois", arguments)
        if _agent_not_found(response, agent_name):
            # Same redacted Mail line as any tool error, so callers keep the
            # name and "Did you mean" hint; only the type says "missing".
            raise AgentNotFoundError(_safe_error_text(response["result"]))
        profile = _decode_tool_response(response)
        if not isinstance(profile, dict):
            raise AgentMailError("whois returned a non-object result")
        returned_name = profile.get("name")
        is_remote = caller_agent_name is not None or mail_capability == "peer_mail_v1"
        if is_remote:
            if (
                profile.get("scope") != "remote"
                or profile.get("mail_capability") != "peer_mail_v1"
                or agent_name
                not in {
                    returned_name,
                    profile.get("address"),
                    profile.get("requested_address"),
                }
            ):
                raise AgentMailError("whois returned a mismatched remote peer identity")
        elif returned_name != agent_name:
            raise AgentMailError("whois returned a mismatched agent identity")
        return profile

    def supports_peer_mail_v1(self) -> bool:
        """Verify via health_check that the connected Mail server is in instance scope with peer_mail_v1."""
        try:
            health = self._call_tool_object("health_check", {})
        except Exception:
            return False
        capabilities = health.get("capabilities")
        return (
            health.get("status") == "ok"
            and health.get("scope_mode") == "instance"
            and health.get("mail_capability") == "peer_mail_v1"
            and isinstance(capabilities, dict)
            and capabilities.get("peer_mail_v1") is True
        )

    def _call_tool_object(
        self, tool_name: str, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        value = self._call_tool(tool_name, arguments)
        if not isinstance(value, dict):
            raise AgentMailError(f"{tool_name} returned a non-object result")
        return dict(value)

    def active_instance_id(self) -> str:
        now = time.monotonic()
        with self._instance_lock:
            if (
                self._instance_cache_seconds > 0
                and self._instance_id is not None
                and self._instance_at is not None
                and now - self._instance_at < self._instance_cache_seconds
            ):
                return self._instance_id
            health = self._call_tool_object("health_check", {})
            value = health.get("server_instance_id")
            capabilities = health.get("capabilities")
            if (health.get("status") != "ok" or health.get("scope_mode") != "instance"
                    or not isinstance(capabilities, dict) or capabilities.get("single_scope_v1") is not True
                    or not isinstance(value, str) or not value):
                raise AgentMailError("ORRERY Mail is not in active instance scope")
            self._instance_id = value
            self._instance_at = time.monotonic()
            return value

    def forget_active_instance(self) -> None:
        """Drop the cached success so the next check asks Mail again."""
        with self._instance_lock:
            self._instance_id = None
            self._instance_at = None

    def _call_tool(
        self, tool_name: str, arguments: Mapping[str, Any]
    ) -> Any:
        return _decode_tool_response(self._request_tool(tool_name, arguments))

    def _request_tool(
        self, tool_name: str, arguments: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        self._request_id += 1
        return self.transport(
            {
                "jsonrpc": "2.0",
                "id": self._request_id,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": dict(arguments)},
            }
        )

_ERROR_TEXT_LIMIT = 600
# Anything that looks like a credential is redacted before an upstream error
# reaches the model: bearer/registration tokens are long runs of URL-safe
# characters, hex digests likewise.
_SECRET_LIKE = re.compile(r"(?<![A-Za-z0-9_./-])[A-Za-z0-9_-]{32,}(?![A-Za-z0-9_./-])")


def _safe_error_text(rpc_result: Mapping[str, Any]) -> str:
    """The server's own error line, shortened and with secret-like runs redacted.

    Hiding the reason entirely (the previous behaviour, a fixed "tool call
    failed") left the model unable to act on plain validation errors — an
    unknown recipient was reported as an opaque failure and the child gave up
    instead of correcting the name (2026-09-07, WSL2 Codex child).
    """

    content = rpc_result.get("content")
    text = ""
    if isinstance(content, list):
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                candidate = part.get("text")
                if isinstance(candidate, str) and candidate.strip():
                    text = candidate.strip()
                    break
    if not text:
        return "ORRERY Mail tool call failed"
    text = _SECRET_LIKE.sub("[redacted]", text.splitlines()[0])
    if len(text) > _ERROR_TEXT_LIMIT:
        text = text[: _ERROR_TEXT_LIMIT - 1] + "…"
    return f"ORRERY Mail tool call failed: {text}"


def _decode_tool_response(response: Mapping[str, Any]) -> Any:
    """Decode safe result shapes; surface the server's error line, redacted."""

    if response.get("error"):
        raise AgentMailError("ORRERY Mail JSON-RPC call failed")
    rpc_result = response.get("result")
    if not isinstance(rpc_result, dict):
        raise AgentMailError("ORRERY Mail response is missing result")
    if rpc_result.get("isError") is True:
        raise AgentMailError(_safe_error_text(rpc_result))

    structured = rpc_result.get("structuredContent")
    if isinstance(structured, (dict, list)):
        return structured
    content = rpc_result.get("content")
    if isinstance(content, list):
        for part in content:
            if not isinstance(part, dict) or part.get("type") != "text":
                continue
            text = part.get("text")
            if not isinstance(text, str):
                continue
            try:
                decoded = json.loads(text)
            except json.JSONDecodeError:
                continue
            if isinstance(decoded, (dict, list)):
                return decoded
    raise AgentMailError("ORRERY Mail tool result has an unexpected shape")


def _put_optional(arguments: dict[str, Any], key: str, value: Any) -> None:
    if value is not None:
        arguments[key] = value
