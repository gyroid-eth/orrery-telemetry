"""Narrow, session-bound MCP proxy surface for Codex App agents.

This module deliberately implements a small stdio JSON-RPC server instead of a
generic ORRERY Mail passthrough. The first successful ``bootstrap`` fixes the
process to one Bridge-observed external ID. Project, agent name, and owner token
are then resolved from the private identity store for every allowlisted call.
"""

from __future__ import annotations

import json
import os
import re
import stat
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from agentstack_codex_app.agent_mail_client import (  # type: ignore
        AgentMailClient,
        AgentMailError,
        BEFORE_ID_ERROR,
        HttpJsonRpcTransport,
        INBOX_CURSOR_ERROR,
        INBOX_CURSOR_MAX,
        valid_inbox_cursor,
    )
    from agentstack_codex_app.hook_entry import (  # type: ignore
        read_matching_signal,
        runtime_dir_from_env,
        signal_project_slug,
    )
    from agentstack_codex_app.identity_store import (  # type: ignore
        IdentityStore,
        external_id_for,
    )
    from agentstack_codex_app.snapshot import SnapshotStore  # type: ignore
else:
    from .agent_mail_client import (
        AgentMailClient,
        AgentMailError,
        BEFORE_ID_ERROR,
        HttpJsonRpcTransport,
        INBOX_CURSOR_ERROR,
        INBOX_CURSOR_MAX,
        valid_inbox_cursor,
    )
    from .hook_entry import (
        read_matching_signal,
        runtime_dir_from_env,
        signal_project_slug,
    )
    from .identity_store import IdentityStore, external_id_for
    from .snapshot import SnapshotStore


SERVER_NAME = "agentstack"
SERVER_VERSION = "0.2.0"
DEFAULT_PROTOCOL_VERSION = "2025-06-18"
_AGENT_NAME = re.compile(r"[A-Za-z][A-Za-z0-9-]{0,127}")
_QUALIFIED_NAME = r"[A-Za-z][A-Za-z0-9_-]{0,127}@"
_PEER_MACHINE = r"(?!.*\.\.)[A-Za-z0-9][A-Za-z0-9_.-]{0,63}"
_PEER_ADDRESS = re.compile(rf"@{_QUALIFIED_NAME}{_PEER_MACHINE}")
# An address without the leading @ may use a legacy project qualifier.
_QUALIFIED_ADDRESS = re.compile(rf"{_QUALIFIED_NAME}[A-Za-z0-9][A-Za-z0-9_.-]{{0,127}}")
_PARENT_AGENT = re.compile(rf"(?:{_AGENT_NAME.pattern}|{_QUALIFIED_NAME}{_PEER_MACHINE})")
_IMPORTANCE = frozenset({"low", "normal", "high", "urgent"})
_WAKE = frozenset({"all", "to", "none"})


class ProxyError(RuntimeError):
    """Raised when a proxy request violates the session or tool boundary."""


@dataclass(frozen=True, slots=True)
class ProxyConfig:
    runtime_dir: Path
    endpoint: str
    bearer_token: str | None = None
    bootstrap_wait_seconds: float = 1.0
    # Direct binding (no Codex App Bridge). A launcher that already knows which
    # agent this process serves names it here; this is what gives a
    # tmux-spawned Claude Code child an authenticated connection of its own
    # without the child ever seeing its token.
    agent_name: str | None = None
    project_key: str | None = None
    token_file: Path | None = None
    program: str = "claude-code"
    # The ORRERY parent the launcher started this child for. Without it a
    # direct binding can only call itself a root, which a child told "your
    # parent is X" reads as an identity mismatch (WSL2 report, 2026-10-01).
    parent_agent: str | None = None
    # An explicit launcher statement that this direct binding has no parent.
    # Absence of a parent variable is never enough: a legacy or misconfigured
    # child would otherwise gain the wider surface.  Undecidable stays narrow.
    standalone: bool = False
    signals_dir: Path | None = None
    project_slug: str | None = None
    agentstack_home: Path | None = None

    @property
    def is_direct(self) -> bool:
        return bool(self.agent_name and self.project_key)

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "ProxyConfig":
        env = os.environ if environ is None else environ
        endpoint = (env.get("AGENTSTACK_MCP_URL") or "").strip()
        if not endpoint:
            raise ValueError("AGENTSTACK_MCP_URL must be configured")
        direct_agent = (env.get("AGENTSTACK_PROXY_AGENT_NAME") or "").strip() or None
        direct_project = (env.get("AGENTSTACK_PROJECT_KEY") or "").strip() or None
        token_file_value = (env.get("AGENTSTACK_PROXY_TOKEN_FILE") or "").strip()
        direct_token_file = (
            Path(token_file_value).expanduser() if token_file_value else None
        )
        direct_program = (env.get("AGENTSTACK_PROXY_PROGRAM") or "claude-code").strip()
        if direct_agent and not direct_project:
            raise ValueError(
                "AGENTSTACK_PROXY_AGENT_NAME requires AGENTSTACK_PROJECT_KEY"
            )
        direct_parent = (env.get("AGENTSTACK_PROXY_PARENT_AGENT") or "").strip() or None
        if direct_parent is not None:
            if not direct_agent:
                raise ValueError(
                    "AGENTSTACK_PROXY_PARENT_AGENT requires AGENTSTACK_PROXY_AGENT_NAME"
                )
            if _PARENT_AGENT.fullmatch(direct_parent) is None:
                raise ValueError(
                    "AGENTSTACK_PROXY_PARENT_AGENT is not a valid agent name"
                )
        standalone_value = (env.get("AGENTSTACK_PROXY_STANDALONE") or "").strip()
        if standalone_value not in {"", "0", "1"}:
            raise ValueError(
                "AGENTSTACK_PROXY_STANDALONE must be 0 or 1"
            )
        direct_standalone = standalone_value == "1"
        if direct_standalone and not direct_agent:
            raise ValueError(
                "AGENTSTACK_PROXY_STANDALONE requires AGENTSTACK_PROXY_AGENT_NAME"
            )
        # Either parent form wins over a marker carried in from a parent shell:
        # start the child narrow instead of failing to start its Mail proxy.
        if direct_parent is not None or (env.get("PARENT_AGENT") or "").strip():
            direct_standalone = False
        wait_value = (env.get("AGENTSTACK_CODEX_APP_BOOTSTRAP_WAIT") or "1").strip()
        try:
            wait_seconds = float(wait_value)
        except ValueError as exc:
            raise ValueError(
                "AGENTSTACK_CODEX_APP_BOOTSTRAP_WAIT must be numeric"
            ) from exc
        if not 0 <= wait_seconds <= 5:
            raise ValueError(
                "AGENTSTACK_CODEX_APP_BOOTSTRAP_WAIT must be between 0 and 5"
            )
        signals_value = (env.get("AGENTSTACK_SIGNALS_DIR") or "").strip()
        slug_value = (env.get("AGENTSTACK_PROJECT_SLUG") or "").strip() or None
        home_value = (env.get("AGENTSTACK_HOME") or "").strip()
        return cls(
            runtime_dir=runtime_dir_from_env(env),
            endpoint=endpoint,
            bearer_token=(env.get("MCP_AGENT_MAIL_TOKEN") or None),
            bootstrap_wait_seconds=wait_seconds,
            agent_name=direct_agent,
            project_key=direct_project,
            token_file=direct_token_file,
            program=direct_program,
            parent_agent=direct_parent,
            standalone=direct_standalone,
            signals_dir=Path(signals_value).expanduser() if signals_value else None,
            project_slug=slug_value,
            agentstack_home=Path(home_value).expanduser() if home_value else None,
        )


class AgentStackProxy:
    """One-process/one-binding implementation of the P2 tool allowlist."""

    def __init__(
        self,
        identities: IdentityStore,
        snapshots: SnapshotStore,
        agent_mail: AgentMailClient,
        *,
        bootstrap_wait_seconds: float = 1.0,
        poll_interval: float = 0.05,
        sleeper: Callable[[float], None] = time.sleep,
        signals_dir: Path | None = None,
        project_slug: str | None = None,
        agentstack_home: Path | None = None,
    ) -> None:
        self.identities = identities
        self.snapshots = snapshots
        self.agent_mail = agent_mail
        self.bootstrap_wait_seconds = bootstrap_wait_seconds
        self.poll_interval = poll_interval
        self.sleeper = sleeper
        self.signals_dir = signals_dir
        self.project_slug = project_slug
        self.agentstack_home = agentstack_home
        self._binding: dict[str, Any] | None = None
        self._owner_token: str | None = None
        self._tool_definitions_cache: list[dict[str, Any]] | None = None

    def bootstrap(
        self, session_id: str, agent_id: str | None = None
    ) -> dict[str, Any]:
        """Fix this MCP process to one Bridge-observed root or child binding."""

        external_id = external_id_for(session_id, agent_id)
        if self._binding is not None:
            if self._binding["external_id"] != external_id:
                raise ProxyError("MCP process is already bound to another runtime")
            return self.runtime_status(session_id, agent_id)

        deadline = time.monotonic() + self.bootstrap_wait_seconds
        binding = self.identities.resolve(external_id)
        while binding is None and time.monotonic() < deadline:
            self.sleeper(
                min(self.poll_interval, max(0.0, deadline - time.monotonic()))
            )
            binding = self.identities.resolve(external_id)
        if binding is None:
            raise ProxyError(
                "Bridge has not observed this runtime; identity is unavailable. "
                "Do not infer it from environment or terminal state"
            )

        if agent_id is not None:
            parent = self.identities.resolve(binding["parent_external_id"])
            if parent is None or parent["session_id"] != session_id:
                raise ProxyError("Bridge has not observed the parent lineage")

        owner_token = self.identities.load_owner_token(external_id)
        if owner_token is None:
            raise ProxyError("identity_auth_required")
        self._binding = binding
        self._owner_token = owner_token
        return self.runtime_status(session_id, agent_id)

    def fetch_inbox(
        self,
        session_id: str,
        *,
        agent_id: str | None = None,
        limit: int = 20,
        urgent_only: bool = False,
        include_bodies: bool = False,
        since_ts: str | None = None,
        topic: str | None = None,
        since_id: int | None = None,
        before_id: int | None = None,
        unread_only: bool = False,
        unacked_only: bool = False,
    ) -> list[dict[str, Any]]:
        binding, owner_token = self._resolve(session_id, agent_id)
        if not _is_integer(limit) or not 1 <= limit <= 100:
            raise ProxyError("limit must be between 1 and 100")
        _optional_text(since_ts, "since_ts", 128)
        _optional_text(topic, "topic", 64)
        if not valid_inbox_cursor(since_id):
            raise ProxyError(INBOX_CURSOR_ERROR)
        if not valid_inbox_cursor(before_id):
            raise ProxyError(BEFORE_ID_ERROR)
        messages = self.agent_mail.fetch_inbox(
            project_key=binding["project_key"],
            agent_name=binding["agent_name"],
            registration_token=owner_token,
            limit=limit,
            urgent_only=_boolean(urgent_only, "urgent_only"),
            include_bodies=_boolean(include_bodies, "include_bodies"),
            since_ts=since_ts,
            topic=topic,
            since_id=since_id,
            before_id=before_id,
            unread_only=_boolean(unread_only, "unread_only"),
            unacked_only=_boolean(unacked_only, "unacked_only"),
        )
        # Clear only per-message signals for messages actually returned to a
        # Codex App binding; tmux/direct children keep Mail's 10s grace window.
        if (
            self.signals_dir is not None
            and binding.get("surface") == "codex-app"
            and binding.get("program") == "codex-app"
        ):
            self._clear_returned_signals(binding, messages)
        return messages

    def _clear_returned_signals(
        self, binding: Mapping[str, Any], messages: Any
    ) -> None:
        if self.signals_dir is None or not isinstance(messages, list):
            return
        agent_name = binding["agent_name"]
        slug = signal_project_slug(
            binding["project_key"],
            slug_override=self.project_slug,
            agentstack_home=self.agentstack_home or (Path.home() / ".agentstack"),
        )
        per_message = self.signals_dir / "projects" / slug / "agents" / agent_name
        for item in messages:
            msg_id = item.get("id") if isinstance(item, Mapping) else None
            if type(msg_id) is not int or msg_id <= 0:
                continue
            path = per_message / f"{msg_id}.signal"
            matched = read_matching_signal(
                path,
                agent_name=agent_name,
                expected_project_slug=slug,
            )
            if matched is None:
                continue
            _metadata, payload = matched
            if (
                not isinstance(payload.get("message"), dict)
                or payload["message"].get("id") != msg_id
            ):
                continue
            try:
                path.unlink()
            except OSError:
                continue

    def send_message(
        self,
        session_id: str,
        *,
        to: list[str],
        subject: str,
        body_md: str,
        agent_id: str | None = None,
        cc: list[str] | None = None,
        bcc: list[str] | None = None,
        importance: str = "normal",
        ack_required: bool = False,
        thread_id: str | None = None,
        topic: str | None = None,
        wake: str | None = None,
        convert_images: bool | None = None,
    ) -> dict[str, Any]:
        binding, owner_token = self._resolve(session_id, agent_id)
        recipients = _agent_names(to, "to", required=True)
        carbon_copy = _agent_names(cc, "cc")
        blind_copy = _agent_names(bcc, "bcc")
        _required_text(subject, "subject", 500)
        _required_text(body_md, "body_md", 100_000)
        _optional_text(thread_id, "thread_id", 128)
        _optional_text(topic, "topic", 64)
        if importance not in _IMPORTANCE:
            raise ProxyError("importance must be low, normal, high, or urgent")
        if wake is not None and (not isinstance(wake, str) or wake not in _WAKE):
            raise ProxyError("wake must be all, to, or none")
        return self.agent_mail.send_message(
            project_key=binding["project_key"],
            agent_name=binding["agent_name"],
            registration_token=owner_token,
            to=recipients,
            subject=subject,
            body_md=body_md,
            cc=carbon_copy,
            bcc=blind_copy,
            importance=importance,
            ack_required=_boolean(ack_required, "ack_required"),
            thread_id=thread_id,
            topic=topic,
            wake=wake,
            convert_images=convert_images,
        )

    def reply_message(
        self,
        session_id: str,
        *,
        message_id: int,
        body_md: str,
        agent_id: str | None = None,
        to: list[str] | None = None,
        cc: list[str] | None = None,
        bcc: list[str] | None = None,
        subject_prefix: str = "Re:",
    ) -> dict[str, Any]:
        binding, owner_token = self._resolve(session_id, agent_id)
        _positive_ids([message_id], "message_id")
        _required_text(body_md, "body_md", 100_000)
        _required_text(subject_prefix, "subject_prefix", 64)
        recipients = _agent_names(to, "to")
        carbon_copy = _agent_names(cc, "cc")
        blind_copy = _agent_names(bcc, "bcc")
        return self.agent_mail.reply_message(
            project_key=binding["project_key"],
            agent_name=binding["agent_name"],
            registration_token=owner_token,
            message_id=message_id,
            body_md=body_md,
            to=recipients,
            cc=carbon_copy,
            bcc=blind_copy,
            subject_prefix=subject_prefix,
        )

    def acknowledge_message(
        self,
        session_id: str,
        message_id: int,
        *,
        agent_id: str | None = None,
    ) -> dict[str, Any]:
        binding, owner_token = self._resolve(session_id, agent_id)
        _positive_ids([message_id], "message_id")
        return self.agent_mail.acknowledge_message(
            project_key=binding["project_key"],
            agent_name=binding["agent_name"],
            registration_token=owner_token,
            message_id=message_id,
        )

    def reserve_files(
        self,
        session_id: str,
        paths: list[str],
        *,
        agent_id: str | None = None,
        ttl_seconds: int = 3600,
        exclusive: bool = True,
        reason: str | None = None,
    ) -> dict[str, Any]:
        binding, owner_token = self._resolve(session_id, agent_id)
        safe_paths = _reservation_paths(paths, required=True)
        if not _is_integer(ttl_seconds) or not 60 <= ttl_seconds <= 86_400:
            raise ProxyError("ttl_seconds must be between 60 and 86400")
        _optional_text(reason, "reason", 500)
        return self.agent_mail.reserve_files(
            project_key=binding["project_key"],
            agent_name=binding["agent_name"],
            registration_token=owner_token,
            paths=safe_paths,
            ttl_seconds=ttl_seconds,
            exclusive=_boolean(exclusive, "exclusive"),
            reason=reason or "",
        )

    def renew_reservations(
        self,
        session_id: str,
        *,
        agent_id: str | None = None,
        extend_seconds: int = 1800,
        paths: list[str] | None = None,
        file_reservation_ids: list[int] | None = None,
    ) -> dict[str, Any]:
        binding, owner_token = self._resolve(session_id, agent_id)
        if not _is_integer(extend_seconds) or not 60 <= extend_seconds <= 86_400:
            raise ProxyError("extend_seconds must be between 60 and 86400")
        safe_paths = _reservation_paths(paths)
        ids = _positive_ids(file_reservation_ids, "file_reservation_ids")
        return self.agent_mail.renew_reservations(
            project_key=binding["project_key"],
            agent_name=binding["agent_name"],
            registration_token=owner_token,
            extend_seconds=extend_seconds,
            paths=safe_paths or None,
            file_reservation_ids=ids or None,
        )

    def release_reservations(
        self,
        session_id: str,
        *,
        agent_id: str | None = None,
        paths: list[str] | None = None,
        file_reservation_ids: list[int] | None = None,
    ) -> dict[str, Any]:
        binding, owner_token = self._resolve(session_id, agent_id)
        safe_paths = _reservation_paths(paths)
        ids = _positive_ids(file_reservation_ids, "file_reservation_ids")
        return self.agent_mail.release_reservations(
            project_key=binding["project_key"],
            agent_name=binding["agent_name"],
            registration_token=owner_token,
            paths=safe_paths or None,
            file_reservation_ids=ids or None,
        )

    def whois(
        self,
        session_id: str,
        *,
        name: str,
        agent_id: str | None = None,
    ) -> dict[str, Any]:
        """Look up another agent's profile, e.g. to confirm a recipient name.

        Without this the child had no way to check a spelling before
        `send_message`, and the server's "unknown recipient" was the first and
        last thing it heard. The argument is `name`, not `agent_name`: the
        latter is reserved for the caller's own identity and rejected by
        `_dispatch` after bootstrap.
        """
        binding, owner_token = self._resolve(session_id, agent_id)
        target = _agent_names([name], "name", required=True)[0]
        return self.agent_mail.whois(
            project_key=binding["project_key"],
            agent_name=target,
            registration_token=owner_token,
        )

    def show_files(
        self, session_id: str, paths: list[str], *, agent_id: str | None = None
    ) -> dict[str, Any]:
        """Name files for the cockpit's History; nothing is sent, written or read.

        The recorded call itself is what the cockpit turns into preview chips,
        under its own checks (working folder, kind, size). This only tells the
        agent whether each path is there, so it can fix a typo at once.
        """
        binding = self._resolve(session_id, agent_id)[0]  # identity only; no token use
        # Only a Bridge-observed snapshot knows the agent's working folder.
        snapshot = self.snapshots.get(binding["external_id"])
        base = snapshot.get("cwd") if isinstance(snapshot, dict) else None
        return show_files_result(paths, base if isinstance(base, str) else None)

    def runtime_status(
        self, session_id: str, agent_id: str | None = None
    ) -> dict[str, Any]:
        binding, _ = self._resolve(session_id, agent_id)
        snapshot = self.snapshots.get(binding["external_id"])
        lineage = {
            "kind": "subagent" if binding["agent_id"] is not None else "root",
            "root_external_id": external_id_for(binding["session_id"]),
            "parent_external_id": binding["parent_external_id"],
        }
        if binding["surface"] == "direct":
            # A direct binding has no Codex App lineage; its parent is the
            # ORRERY agent the launcher named, or none for a standalone agent.
            parent_agent = binding.get("parent_agent")
            lineage["kind"] = "child" if parent_agent else "root"
            lineage["parent_agent"] = parent_agent
        return {
            "external_id": binding["external_id"],
            "surface": binding["surface"],
            "session_id": binding["session_id"],
            "agent_id": binding["agent_id"],
            "parent_external_id": binding["parent_external_id"],
            "agent_name": binding["agent_name"],
            "project_key": binding["project_key"],
            "program": binding["program"],
            # Only the Codex App Bridge writes snapshots. A launcher binding
            # never gets one, so "registering" would never change; say what is
            # known instead: the binding exists. Mail is not contacted here.
            "state": (
                snapshot["state"] if snapshot is not None
                else "bound" if binding["surface"] == "direct"
                else "registering"
            ),
            "last_seen_at": (
                snapshot["last_seen_at"]
                if snapshot is not None
                else binding["last_seen_at"]
            ),
            "lineage": lineage,
        }

    def bind_direct(
        self,
        *,
        agent_name: str,
        project_key: str,
        owner_token: str,
        program: str = "claude-code",
        parent_agent: str | None = None,
        standalone: bool = False,
    ) -> dict[str, Any]:
        """Bind this process to an agent the launcher already registered.

        The Codex App path discovers its binding through the Bridge daemon's
        identity store. A tmux-spawned child has no Bridge, but its parent
        pre-registered it and holds its owner token, so the launcher can state
        the binding outright. The token stays in this process; the agent on the
        other end of stdio never sees it.
        """

        if not agent_name or not project_key or not owner_token:
            raise ProxyError("direct binding needs agent_name, project_key and token")
        if parent_agent is not None and _PARENT_AGENT.fullmatch(parent_agent) is None:
            raise ProxyError("direct binding parent is not a valid agent name")
        if standalone and parent_agent is not None:
            raise ProxyError("a standalone binding cannot also have a parent")
        # external_id_for rejects colons, so the synthetic id uses a dash.
        session_id = f"direct-{agent_name}"
        self._binding = {
            "external_id": external_id_for(session_id),
            "surface": "direct",
            "session_id": session_id,
            "agent_id": None,
            "parent_external_id": None,
            "agent_name": agent_name,
            "project_key": project_key,
            "program": program,
            "last_seen_at": None,
            "parent_agent": parent_agent,
            "standalone": bool(standalone),
        }
        self._owner_token = owner_token
        return dict(self._binding)

    @property
    def bound_session_id(self) -> str | None:
        return None if self._binding is None else self._binding["session_id"]

    @property
    def bound_binding(self) -> dict[str, Any] | None:
        return None if self._binding is None else dict(self._binding)

    @property
    def parentless(self) -> bool:
        """True only when the launcher explicitly said there is no parent.

        Bridge mode is narrow: before ``bootstrap`` the process cannot tell a
        root from a subagent, so choosing the wide surface would expose it to
        children.  A direct binding states the answer, and an old or partial
        environment never counts as "standalone".
        """

        binding = self._binding
        return bool(
            binding is not None
            and binding.get("surface") == "direct"
            and binding.get("standalone") is True
            and not binding.get("parent_agent")
        )

    def tool_definitions(self) -> list[dict[str, Any]]:
        """The tools this binding exposes: the narrow or parentless surface."""

        if not self.parentless:
            return TOOL_DEFINITIONS
        if self._tool_definitions_cache is None:
            try:
                self._tool_definitions_cache = _full_tool_definitions(
                    self.agent_mail.tool_schemas()
                )
            except Exception:
                # No upstream schema means no reliable wider surface right now.
                # Do not cache the narrow fallback: Mail may be restarting, and
                # the next tools/list may succeed and expose the full surface.
                return TOOL_DEFINITIONS
        return self._tool_definitions_cache

    def call_upstream(
        self, spec: "ToolSpec", arguments: dict[str, Any]
    ) -> Any:
        """Inject this binding's identity into a table row and call upstream."""

        if self._binding is None or self._owner_token is None:
            raise ProxyError("call bootstrap before using coordination tools")
        values = {
            "$self": self._binding["agent_name"],
            "$project": self._binding["project_key"],
            "$token": self._owner_token,
        }
        for field, source in spec.fixed.items():
            expected = values[source]
            if field in arguments:
                supplied = arguments.pop(field)
                if supplied is not None and str(supplied) != str(expected):
                    raise ProxyError(
                        f"{field} does not match this connection's binding: "
                        f"this process serves {self._binding['agent_name']!r}"
                    )
            arguments[field] = expected
        for field in spec.denied:
            if field in arguments:
                raise ProxyError(
                    f"{field} is not available on a bound connection; the "
                    "proxy supplies the caller's identity"
                )
        return self.agent_mail.call_tool(spec.upstream, arguments)

    def _resolve(
        self, session_id: str, agent_id: str | None
    ) -> tuple[dict[str, Any], str]:
        if self._binding is None or self._owner_token is None:
            raise ProxyError("call bootstrap before using coordination tools")
        requested = external_id_for(
            session_id,
            self._binding["agent_id"] if agent_id is None else agent_id,
        )
        if requested != self._binding["external_id"]:
            raise ProxyError("requested runtime does not match the process binding")
        return self._binding, self._owner_token


class StdioMcpServer:
    """Small MCP stdio server with an explicit tool dispatch table."""

    def __init__(self, proxy: AgentStackProxy) -> None:
        self.proxy = proxy

    def serve_forever(self) -> None:
        for line in sys.stdin.buffer:
            try:
                request = json.loads(line)
            except json.JSONDecodeError:
                self._write(_rpc_error(None, -32700, "Parse error"))
                continue
            if not isinstance(request, dict):
                self._write(_rpc_error(None, -32600, "Invalid request"))
                continue
            response = self.handle(request)
            if response is not None:
                self._write(response)

    def handle(self, request: Mapping[str, Any]) -> dict[str, Any] | None:
        request_id = request.get("id")
        method = request.get("method")
        if not isinstance(method, str):
            return _rpc_error(request_id, -32600, "Invalid request")
        if method.startswith("notifications/"):
            return None
        if method == "initialize":
            params = request.get("params")
            requested = (
                params.get("protocolVersion")
                if isinstance(params, dict)
                else None
            )
            return _rpc_result(
                request_id,
                {
                    "protocolVersion": (
                        requested if isinstance(requested, str)
                        else DEFAULT_PROTOCOL_VERSION
                    ),
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {
                        "name": SERVER_NAME,
                        "version": SERVER_VERSION,
                    },
                },
            )
        if method == "ping":
            return _rpc_result(request_id, {})
        if method == "tools/list":
            return _rpc_result(request_id, {"tools": self.proxy.tool_definitions()})
        if method == "tools/call":
            params = request.get("params")
            if not isinstance(params, dict):
                return _rpc_error(request_id, -32602, "Invalid params")
            name = params.get("name")
            arguments = params.get("arguments", {})
            if not isinstance(name, str) or not isinstance(arguments, dict):
                return _rpc_error(request_id, -32602, "Invalid params")
            return _rpc_result(request_id, self._call_tool(name, arguments))
        return _rpc_error(request_id, -32601, "Method not found")

    def _call_tool(
        self, name: str, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        try:
            result = _dispatch(self.proxy, name, arguments)
        except (ProxyError, AgentMailError, TypeError, ValueError) as exc:
            return {
                "content": [{"type": "text", "text": str(exc)}],
                "isError": True,
            }
        except Exception:
            return {
                "content": [{"type": "text", "text": "internal proxy error"}],
                "isError": True,
            }
        result = _redact_secrets(result)
        structured = result if isinstance(result, dict) else {"result": result}
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(result, ensure_ascii=False, separators=(",", ":")),
                }
            ],
            "structuredContent": structured,
            "isError": False,
        }

    @staticmethod
    def _write(response: Mapping[str, Any]) -> None:
        sys.stdout.write(json.dumps(response, separators=(",", ":")) + "\n")
        sys.stdout.flush()


def _dispatch(
    proxy: AgentStackProxy, name: str, arguments: Mapping[str, Any]
) -> Any:
    handlers: dict[str, Callable[..., Any]] = {
        "bootstrap": proxy.bootstrap,
        "fetch_inbox": proxy.fetch_inbox,
        "send_message": proxy.send_message,
        "reply_message": proxy.reply_message,
        "acknowledge_message": proxy.acknowledge_message,
        "reserve_files": proxy.reserve_files,
        "renew_reservations": proxy.renew_reservations,
        "release_reservations": proxy.release_reservations,
        "runtime_status": proxy.runtime_status,
        "show_files": proxy.show_files,
        "whois": proxy.whois,
    }
    handler = handlers.get(name)
    spec = TOOL_TABLE.get(name)
    if handler is None:
        # The wider surface exists only for an explicitly parentless direct
        # binding.  A child that asks for one of these names is refused exactly
        # as before.
        if spec is None or (name not in NARROW_TOOL_NAMES and not proxy.parentless):
            raise ProxyError("tool is not allowlisted")
        if spec.local is not None:
            raise ProxyError("tool is not allowlisted")
    call_arguments = dict(arguments)
    # A conversation first run against raw ORRERY Mail keeps calling these
    # tools the way raw Mail takes them after it is resumed on this proxy
    # (WSL2 report, 2026-10-01): whois names its target in `agent_name`, and
    # model-held credentials ride along. The target is not the caller, and the
    # proxy authenticates with its own token, so translate and drop first.
    if name == "whois" and "agent_name" in call_arguments:
        target = call_arguments.pop("agent_name")
        if "name" in call_arguments and call_arguments["name"] != target:
            raise ProxyError(
                "whois got two different agents to look up (name and agent_name)"
            )
        call_arguments["name"] = target
    if name == "whois":
        for option in _RAW_WHOIS_OPTIONS:
            call_arguments.pop(option, None)
    if handler is not None:
        for credential in _MODEL_SUPPLIED_CREDENTIALS:
            call_arguments.pop(credential, None)
    if name != "bootstrap" and proxy.bound_session_id is None:
        raise ProxyError(
            "call bootstrap before using coordination tools; runtime identity "
            "is unavailable"
        )
    binding = proxy.bound_binding
    if (
        name != "bootstrap"
        and binding is not None
        and binding.get("surface") != "direct"
    ):
        supplied_identity = {
            "session_id",
            "agent_id",
            "project_key",
            "agent_name",
            "sender_name",
        }.intersection(call_arguments)
        if supplied_identity:
            raise ProxyError(
                "caller-supplied runtime identity is not accepted after bootstrap"
            )
    # A directly bound process serves exactly one agent, so the caller does not
    # have to know (or be able to spoof) a session id.
    if "session_id" not in call_arguments and proxy.bound_session_id is not None:
        call_arguments["session_id"] = proxy.bound_session_id
    # It may also supply one, and a real child does: Codex passes its own thread
    # id, which can never equal the synthetic `direct-<name>` the launcher bound.
    # Comparing them made every coordination call fail with "requested runtime
    # does not match the process binding" — the caller was not asking for another
    # runtime, it was naming its own. A direct binding is pinned to one agent, so
    # that agent is the only answer; substitute it. Still refuse an id that names
    # a different direct binding, which is the one case that really is a request
    # to act as somebody else.
    elif proxy.bound_session_id is not None:
        pinned = proxy.bound_binding
        supplied_session = str(call_arguments["session_id"])
        if (
            pinned is not None
            and pinned.get("surface") == "direct"
            and supplied_session != str(proxy.bound_session_id)
        ):
            if supplied_session.startswith("direct-"):
                raise ProxyError(
                    "session_id names another agent's binding: "
                    f"this process serves {pinned['agent_name']!r}"
                )
            call_arguments["session_id"] = proxy.bound_session_id
    # The same holds for agent_id. A child that calls bootstrap (or any tool)
    # with its own name as agent_id built a subagent id that could never equal
    # the root binding, and got "MCP process is already bound to another
    # runtime"; the child then declined to report to its parent at all
    # (2026-09-25, 2 of ~10 Codex children). Its own name is not a request for
    # another runtime: drop it. A different name still is, and is refused.
    pinned = proxy.bound_binding
    if (
        pinned is not None
        and pinned.get("surface") == "direct"
        and "agent_id" in call_arguments
    ):
        supplied_agent = call_arguments["agent_id"]
        if supplied_agent is None or str(supplied_agent) == str(pinned["agent_name"]):
            call_arguments.pop("agent_id")
        else:
            raise ProxyError(
                "agent_id names another agent: "
                f"this process serves {pinned['agent_name']!r}"
            )
    # Agents are told (by CLAUDE.md / AGENTS.md and by habit) to call ORRERY Mail
    # with project_key and agent_name. The proxy takes those from its binding
    # instead, but rejecting the arguments outright turns documented usage into
    # "unexpected keyword argument" on a child's very first call. Accept them
    # when they agree with the binding, and refuse only a real mismatch — which
    # is someone trying to act as another agent or project.
    # Raw send_message names its sender in `sender_name`; it is the same claim.
    binding = proxy.bound_binding
    for field, bound_field in (
        ("project_key", "project_key"),
        ("agent_name", "agent_name"),
        ("sender_name", "agent_name"),
    ):
        if field not in call_arguments:
            continue
        supplied = call_arguments.pop(field)
        if supplied is None or binding is None:
            continue
        if str(supplied) != str(binding[bound_field]):
            raise ProxyError(
                f"{field} does not match this connection's binding: "
                f"this process serves {binding['agent_name']!r}"
            )
    # Anything else the schema does not list would reach the handler as
    # "unexpected keyword argument", which names neither the cause nor the fix.
    accepted = _accepted_arguments(name, proxy)
    if handler is None and spec is not None:
        # The advertised schema hides the binding arguments, but a caller that
        # repeats them still gets the table's check (below) rather than an
        # "unknown argument" that hides the real reason.
        accepted = accepted | set(spec.fixed) | set(spec.denied)
    unknown = sorted(set(call_arguments) - accepted - {"session_id", "agent_id"})
    if unknown:
        raise ProxyError(
            f"{name} on this ORRERY Mail connection does not accept "
            f"{', '.join(unknown)}; it accepts: "
            f"{', '.join(sorted(accepted)) or '(no arguments)'}"
        )
    if handler is None:
        # The table supplies the caller's name, project and token; the caller
        # only supplies the rest of the upstream signature.
        forwarded = {
            key: value
            for key, value in call_arguments.items()
            if key not in {"session_id", "agent_id"}
        }
        assert spec is not None
        return proxy.call_upstream(spec, forwarded)
    return handler(**call_arguments)


_SECRET_FIELDS = frozenset({
    "registration_token", "sender_token", "agent_token", "owner_token",
})


def _redact_secrets(value: Any) -> Any:
    """Never echo credentials, including from register_agent or a macro row."""

    if isinstance(value, Mapping):
        return {
            key: ("[redacted]" if key in _SECRET_FIELDS else _redact_secrets(item))
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_secrets(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_redact_secrets(item) for item in value)
    return value


# Raw ORRERY Mail arguments with no meaning on a bound connection.
_MODEL_SUPPLIED_CREDENTIALS = ("registration_token", "sender_token")
_RAW_WHOIS_OPTIONS = ("include_recent_commits", "commit_limit", "format")


def _accepted_arguments(name: str, proxy: AgentStackProxy) -> set[str]:
    for tool in proxy.tool_definitions():
        if tool["name"] == name:
            return set(tool["inputSchema"]["properties"])
    return set()


def _required_text(value: Any, field: str, maximum: int) -> str:
    if not isinstance(value, str) or not value or len(value) > maximum:
        raise ProxyError(f"{field} must be a bounded non-empty string")
    if "\x00" in value:
        raise ProxyError(f"{field} contains an invalid character")
    return value


def _optional_text(value: Any, field: str, maximum: int) -> str | None:
    if value is None:
        return None
    return _required_text(value, field, maximum)


def _agent_names(
    values: Any, field: str, *, required: bool = False
) -> list[str] | None:
    if values is None:
        if required:
            raise ProxyError(f"{field} is required")
        return None
    if not isinstance(values, list) or len(values) > 50:
        raise ProxyError(f"{field} must be a bounded list")
    if required and not values:
        raise ProxyError(f"{field} must not be empty")
    normalized: list[str] = []
    for value in values:
        if not isinstance(value, str):
            raise ProxyError(f"{field} contains an invalid agent name")
        if not (_AGENT_NAME.fullmatch(value) or _QUALIFIED_ADDRESS.fullmatch(value)
                or _PEER_ADDRESS.fullmatch(value)):
            raise ProxyError(f"{field} contains an invalid agent name")
        normalized.append(value)
    return normalized


def _reservation_paths(
    values: Any, *, required: bool = False
) -> list[str]:
    """Keep Mail patterns unchanged; managed callers supply physical absolute paths.

    Relative patterns remain available for legacy sessions. Neither the Mail
    namespace nor a protected root is a reliable cwd for converting them.
    """
    if values is None:
        if required:
            raise ProxyError("paths is required")
        return []
    if not isinstance(values, list) or len(values) > 100:
        raise ProxyError("paths must be a non-empty bounded list")
    if not values:
        if required:
            raise ProxyError("paths must be a non-empty bounded list")
        return []
    normalized: list[str] = []
    for value in values:
        _required_text(value, "path", 1024)
        if ".." in Path(value).parts:
            raise ProxyError("reservation paths must not contain '..' components")
        normalized.append(value)
    return normalized


# show_files: the cockpit's History turns the paths of this recorded call into
# preview chips. Keep the wording and the result identical to
# agentstack_mail/show_files.py (tests compare them). `base` is the agent's
# working folder only when the binding knows it (a Codex App snapshot); the
# proxy's own cwd is never used, so without a base relative paths are not
# checked here. Relative paths must stay inside the working folder.
SHOW_FILES_DESCRIPTION = (
    "Show files or images to the person in the ORRERY cockpit: each path becomes "
    "a chip in the conversation's History that opens a preview (Markdown is "
    "drawn, images are shown). Call it when you created or changed a file or "
    "image the person should look at (a report, a figure, a screenshot, a log), "
    "usually right before your final message. Use an absolute path for files "
    "outside your working folder. Nothing is sent or written, and the file is "
    "not read into your context."
)
_SHOW_FILES_NOTE = (
    "The cockpit uses the recorded call to show file chips. "
    "Previews check the file type, size, path and read permissions. checked:false means this connection does "
    "not know your working folder, so a relative path was not checked here; an absolute path is."
)
_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp"})
_READ_DENIED = "OS permissions do not allow reading this path."


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def show_files_result(values: Any, base: str | None = None) -> dict[str, Any]:
    """Check metadata and readability without opening files."""
    if not isinstance(values, list) or not 1 <= len(values) <= 8:
        raise ProxyError("paths must be a list of 1 to 8 paths")
    for value in values:
        _required_text(value, "path", 4096)
        if re.search(r"[\x00-\x1f\x7f]", value) or "://" in value or value.startswith("~"):
            raise ProxyError("paths must be plain file paths (no URL, ~ or control character)")
    root = os.path.normpath(base) if isinstance(base, str) and os.path.isabs(base) else None
    roots = {root, os.path.realpath(root)} if root else set()
    files: list[dict[str, Any]] = []
    for value in values:
        if os.path.isabs(value):
            target = os.path.normpath(value)
        elif root:
            target = os.path.normpath(os.path.join(root, value))
        else:
            files.append({"path": value, "checked": False})
            continue
        if not os.path.isabs(value) and not any(_inside(target, item) for item in roots):
            files.append({"path": value, "outside_working_folder": True})
            continue
        try:
            info = os.lstat(target)
        except PermissionError:
            files.append({"path": value, "reason": _READ_DENIED})
            continue
        except OSError:
            files.append({"path": value, "exists": False})
            continue
        regular = stat.S_ISREG(info.st_mode)
        kind = ("image" if os.path.splitext(target)[1].lower() in _IMAGE_SUFFIXES else "file") if regular else "other"
        item = {"path": value, "exists": True, "kind": kind, "bytes": info.st_size if regular else None}
        if regular and not os.access(target, os.R_OK):
            item["reason"] = _READ_DENIED
        files.append(item)
    return {
        "present": [item["path"] for item in files if item.get("kind") in {"file", "image"} and "reason" not in item],
        "files": files,
        "note": _SHOW_FILES_NOTE,
    }


def _positive_ids(values: Any, field: str) -> list[int]:
    if values is None:
        return []
    if _is_integer(values):
        values = [values]
    if not isinstance(values, list) or len(values) > 100:
        raise ProxyError(f"{field} must be a bounded integer list")
    if not all(_is_integer(value) and value > 0 for value in values):
        raise ProxyError(f"{field} must contain positive integers")
    return list(values)


def _boolean(value: Any, field: str) -> bool:
    if not isinstance(value, bool):
        raise ProxyError(f"{field} must be a boolean")
    return value


def _is_integer(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _rpc_result(request_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _rpc_error(
    request_id: Any, code: int, message: str
) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": code, "message": message},
    }


_SESSION = {
    "type": "string",
    "minLength": 1,
    "description": "Codex App session_id for this task.",
}
_AGENT = {
    "type": ["string", "null"],
    "minLength": 1,
    "description": "Subagent agent_id; omit for a root task.",
}


def _schema(
    properties: Mapping[str, Any], required: list[str]
) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": dict(properties),
        "required": required,
    }


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """One row of the proxy surface.

    ``fixed`` maps an upstream argument to a binding value (``$self``,
    ``$project``, ``$token``).  The same row drives the advertised schema (the
    argument is removed) and dispatch (it is checked or injected).  ``local``
    names the existing narrow handler; the other rows use ``upstream``.
    """

    name: str
    upstream: str
    fixed: Mapping[str, str] = field(default_factory=dict)
    denied: tuple[str, ...] = ()
    local: str | None = None
    self_arg: str | None = None


NARROW_TOOL_NAMES = frozenset({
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
})

# Keep the narrow entries first. The rest are parentless additions.
TOOL_TABLE: dict[str, ToolSpec] = {
    "bootstrap": ToolSpec("bootstrap", "", local="bootstrap"),
    "fetch_inbox": ToolSpec(
        "fetch_inbox", "fetch_inbox",
        {"project_key": "$project", "agent_name": "$self", "registration_token": "$token"},
        local="fetch_inbox", self_arg="agent_name",
    ),
    "send_message": ToolSpec(
        "send_message", "send_message",
        {"project_key": "$project", "sender_name": "$self", "sender_token": "$token"},
        local="send_message", self_arg="sender_name",
    ),
    "send_sticker": ToolSpec(
        "send_sticker", "send_sticker",
        {"project_key": "$project", "sender_name": "$self", "sender_token": "$token"},
        self_arg="sender_name",
    ),
    "spawn_peer_child": ToolSpec(
        "spawn_peer_child", "spawn_peer_child",
        {"project_key": "$project", "sender_name": "$self", "sender_token": "$token"},
        self_arg="sender_name",
    ),
    "reply_message": ToolSpec(
        "reply_message", "reply_message",
        {"project_key": "$project", "sender_name": "$self", "registration_token": "$token"},
        local="reply_message", self_arg="sender_name",
    ),
    "acknowledge_message": ToolSpec(
        "acknowledge_message", "acknowledge_message",
        {"project_key": "$project", "agent_name": "$self", "registration_token": "$token"},
        local="acknowledge_message", self_arg="agent_name",
    ),
    "reserve_files": ToolSpec(
        "reserve_files", "file_reservation_paths",
        {"project_key": "$project", "agent_name": "$self", "registration_token": "$token"},
        local="reserve_files", self_arg="agent_name",
    ),
    "renew_reservations": ToolSpec(
        "renew_reservations", "renew_file_reservations",
        {"project_key": "$project", "agent_name": "$self", "registration_token": "$token"},
        local="renew_reservations", self_arg="agent_name",
    ),
    "release_reservations": ToolSpec(
        "release_reservations", "release_file_reservations",
        {"project_key": "$project", "agent_name": "$self", "registration_token": "$token"},
        local="release_reservations", self_arg="agent_name",
    ),
    "runtime_status": ToolSpec("runtime_status", "", local="runtime_status"),
    "show_files": ToolSpec("show_files", "", local="show_files"),
    # whois names its target in agent_name; only project and token are fixed.
    "whois": ToolSpec(
        "whois", "whois",
        {"project_key": "$project", "registration_token": "$token"},
        local="whois",
    ),
    "ensure_project": ToolSpec(
        "ensure_project", "ensure_project", {"human_key": "$project"},
    ),
    "register_agent": ToolSpec(
        "register_agent", "register_agent",
        {"project_key": "$project", "name": "$self", "registration_token": "$token"},
        denied=("existing_agent_id",), self_arg="name",
    ),
    "macro_start_session": ToolSpec(
        "macro_start_session", "macro_start_session",
        {"human_key": "$project", "agent_name": "$self"}, self_arg="agent_name",
    ),
    "fetch_summary": ToolSpec(
        "fetch_summary", "fetch_summary", {"project_key": "$project"},
    ),
    "fetch_topic": ToolSpec(
        "fetch_topic", "fetch_topic", {"project_key": "$project"},
    ),
    "health_check": ToolSpec("health_check", "health_check"),
    "list_contacts": ToolSpec(
        "list_contacts", "list_contacts",
        {"project_key": "$project", "agent_name": "$self"}, self_arg="agent_name",
    ),
    "macro_contact_handshake": ToolSpec(
        "macro_contact_handshake", "macro_contact_handshake",
        {"project_key": "$project", "requester": "$self", "agent_name": "$self"},
        self_arg="requester",
    ),
    "macro_file_reservation_cycle": ToolSpec(
        "macro_file_reservation_cycle", "macro_file_reservation_cycle",
        {"project_key": "$project", "agent_name": "$self"}, self_arg="agent_name",
    ),
    "mark_message_read": ToolSpec(
        "mark_message_read", "mark_message_read",
        {"project_key": "$project", "agent_name": "$self"}, self_arg="agent_name",
    ),
    "request_contact": ToolSpec(
        "request_contact", "request_contact",
        {"project_key": "$project", "from_agent": "$self"}, self_arg="from_agent",
    ),
    "respond_contact": ToolSpec(
        "respond_contact", "respond_contact",
        {"project_key": "$project", "to_agent": "$self"}, self_arg="to_agent",
    ),
    "retire_agent": ToolSpec(
        "retire_agent", "retire_agent",
        {"project_key": "$project", "agent_name": "$self", "registration_token": "$token"},
        self_arg="agent_name",
    ),
    "search_messages": ToolSpec(
        "search_messages", "search_messages", {"project_key": "$project"},
    ),
    "set_contact_policy": ToolSpec(
        "set_contact_policy", "set_contact_policy",
        {"project_key": "$project", "agent_name": "$self"}, self_arg="agent_name",
    ),
    "summarize_thread": ToolSpec(
        "summarize_thread", "summarize_thread", {"project_key": "$project"},
    ),
    "unretire_agent": ToolSpec(
        "unretire_agent", "unretire_agent",
        {"project_key": "$project", "agent_name": "$self", "registration_token": "$token"},
        self_arg="agent_name",
    ),
}


def _full_tool_definitions(schemas: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The parentless catalog: local rows unchanged, upstream rows stripped.

    Fixed arguments are removed from both ``properties`` and ``required``
    because the proxy supplies them.  Upstream tools absent from the table are
    never published, and a table row whose schema is missing is omitted rather
    than guessed.
    """

    narrow = {tool["name"]: tool for tool in TOOL_DEFINITIONS}
    definitions: list[dict[str, Any]] = []
    for name, spec in TOOL_TABLE.items():
        if name in narrow:
            definitions.append(narrow[name])
            continue
        upstream = schemas.get(spec.upstream)
        if not isinstance(upstream, Mapping):
            continue
        schema = upstream.get("inputSchema")
        if not isinstance(schema, Mapping):
            continue
        hidden = set(spec.fixed) | set(spec.denied)
        properties = {
            key: value
            for key, value in (schema.get("properties") or {}).items()
            if key not in hidden
        }
        required = [
            key for key in (schema.get("required") or []) if key not in hidden
        ]
        definitions.append({
            "name": name,
            "description": upstream.get("description") or name,
            "inputSchema": {
                "type": "object",
                "additionalProperties": False,
                "properties": properties,
                "required": required,
            },
        })
    return definitions


TOOL_DEFINITIONS = [
    {
        "name": "bootstrap",
        "description": "Bind this MCP process to one Bridge-observed Codex runtime.",
        "inputSchema": _schema(
            {"session_id": _SESSION, "agent_id": _AGENT},
            ["session_id"],
        ),
    },
    {
        "name": "fetch_inbox",
        "description": (
            "Fetch this bound agent's inbox without exposing credentials. "
            "For descending ID order, start with before_id=9007199254740991, "
            "then pass the smallest ID received. Both ID bounds are exclusive. "
            "unread_only selects unread mail. unacked_only selects pending ACK requests. "
            "Both together require both conditions. read_ts and ack_ts are yours or null."
        ),
        "inputSchema": _schema(
            {
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "urgent_only": {"type": "boolean"},
                "include_bodies": {"type": "boolean"},
                "since_ts": {"type": ["string", "null"]},
                "since_id": {"type": ["integer", "null"], "minimum": 0, "maximum": INBOX_CURSOR_MAX},
                "before_id": {"type": ["integer", "null"], "minimum": 0, "maximum": INBOX_CURSOR_MAX},
                "unread_only": {"type": "boolean"},
                "unacked_only": {"type": "boolean"},
                "topic": {"type": ["string", "null"]},
            },
            [],
        ),
    },
    {
        "name": "spawn_peer_child",
        "description": "Launch a child as this bound agent on a configured peer. Use the ordinary /view/spawn catalog selection and receipt without a parent field.",
        "inputSchema": _schema(
            {"peer": {"type": "string"}, "launch": {"type": "object"}},
            ["peer", "launch"],
        ),
    },
    {
        "name": "send_message",
        "description": "Send an ORRERY Mail message as this bound agent.",
        "inputSchema": _schema(
            {
                "to": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                "cc": {"type": ["array", "null"], "items": {"type": "string"}},
                "bcc": {"type": ["array", "null"], "items": {"type": "string"}},
                "subject": {"type": "string", "minLength": 1},
                "body_md": {"type": "string", "minLength": 1},
                "importance": {"type": "string", "enum": sorted(_IMPORTANCE)},
                "ack_required": {"type": "boolean"},
                "thread_id": {"type": ["string", "null"]},
                "topic": {"type": ["string", "null"]},
                "wake": {"type": ["string", "null"], "enum": ["all", "to", "none", None]},
            },
            ["to", "subject", "body_md"],
        ),
    },
    {
        "name": "reply_message",
        "description": "Reply to an ORRERY Mail message as this bound agent.",
        "inputSchema": _schema(
            {
                "message_id": {"type": "integer", "minimum": 1},
                "body_md": {"type": "string", "minLength": 1},
                "to": {"type": ["array", "null"], "items": {"type": "string"}},
                "cc": {"type": ["array", "null"], "items": {"type": "string"}},
                "bcc": {"type": ["array", "null"], "items": {"type": "string"}},
                "subject_prefix": {"type": "string", "minLength": 1},
            },
            ["message_id", "body_md"],
        ),
    },
    {
        "name": "send_sticker",
        "description": "Non-sensitive question/answer sticker; also ask in chat. Stable request_id. Optional file: safe absolute path. Replies reach you; closing never answers. Answered elsewhere? Same request_id, close=true. 2-6 choices: end detail with Pick one: A | B or Pick any: A | B.",
        "inputSchema": _schema(
            {"request_id": {"type": "string", "pattern": "^[A-Za-z0-9_-]{1,48}$"},
             "question": {"type": "string", "minLength": 1, "maxLength": 120},
             "detail": {"type": "string", "minLength": 1, "maxLength": 240},
             "file": {"type": "string", "minLength": 1, "maxLength": 1024, "pattern": "^/[^/]"},
             "color": {"type": "string", "enum": ["coral", "blue", "gold", "mint"]},
             "close": {"type": "boolean", "default": False}},
            ["request_id", "question"],
        ),
    },
    {
        "name": "acknowledge_message",
        "description": "Acknowledge an inbox message for this bound agent.",
        "inputSchema": _schema(
            {
                "message_id": {"type": "integer", "minimum": 1},
            },
            ["message_id"],
        ),
    },
    {
        "name": "reserve_files",
        "description": (
            "Reserve files for this bound agent. First reservation reason: Task: "
            "<short goal in user's language>. Shared with peers. No paths or secrets. "
            "Managed workspace-v1 sessions "
            "must supply physical absolute paths (resolve symlinks first). "
            "Legacy relative paths and glob patterns are accepted unchanged; "
            "no cwd or project-key conversion is performed."
        ),
        "inputSchema": _schema(
            {
                "paths": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                "ttl_seconds": {"type": "integer", "minimum": 60, "maximum": 86400},
                "exclusive": {"type": "boolean"},
                "reason": {"type": "string"},
            },
            ["paths"],
        ),
    },
    {
        "name": "renew_reservations",
        "description": (
            "Renew selected reservations owned by this bound agent. Use the same "
            "physical absolute paths as acquisition in managed workspace-v1 "
            "sessions; legacy relative paths and globs are accepted unchanged."
        ),
        "inputSchema": _schema(
            {
                "extend_seconds": {
                    "type": "integer",
                    "minimum": 60,
                    "maximum": 86400,
                },
                "paths": {"type": ["array", "null"], "items": {"type": "string"}},
                "file_reservation_ids": {
                    "type": ["array", "null"],
                    "items": {"type": "integer", "minimum": 1},
                },
            },
            [],
        ),
    },
    {
        "name": "release_reservations",
        "description": (
            "Release selected or all reservations owned by this bound agent. "
            "Use the same physical absolute paths as acquisition in managed "
            "workspace-v1 sessions; legacy relative paths and globs are accepted unchanged."
        ),
        "inputSchema": _schema(
            {
                "paths": {"type": ["array", "null"], "items": {"type": "string"}},
                "file_reservation_ids": {
                    "type": ["array", "null"],
                    "items": {"type": "integer", "minimum": 1},
                },
            },
            [],
        ),
    },
    {
        "name": "runtime_status",
        "description": (
            "Return this process binding's authoritative runtime identity, state, "
            "and parent lineage. For a launcher-started agent, lineage.parent_agent "
            "is its ORRERY parent (null when standalone), and the state is "
            "\"bound\": the binding exists; ORRERY Mail is not contacted. Takes "
            "no caller-supplied identity."
        ),
        "inputSchema": _schema({}, []),
    },
    {
        "name": "show_files",
        "description": SHOW_FILES_DESCRIPTION,
        "inputSchema": _schema(
            {
                "paths": {
                    "type": "array",
                    "items": {"type": "string", "minLength": 1, "maxLength": 4096},
                    "minItems": 1,
                    "maxItems": 8,
                },
            },
            ["paths"],
        ),
    },
    {
        "name": "whois",
        "description": (
            "Look up one agent's profile by exact name, e.g. to confirm a "
            "recipient before send_message. Names are case-sensitive."
        ),
        "inputSchema": _schema(
            {"name": {"type": "string", "minLength": 1, "maxLength": 128}},
            ["name"],
        ),
    },
]


def serve() -> None:
    """Start the allowlisted MCP proxy over stdio."""

    config = ProxyConfig.from_env()
    identities = IdentityStore(config.runtime_dir / "identity")
    snapshots = SnapshotStore(config.runtime_dir / "snapshot.json")
    transport = HttpJsonRpcTransport(
        config.endpoint,
        bearer_token=config.bearer_token,
        retry_connection_refused=True,
    )
    proxy = AgentStackProxy(
        identities,
        snapshots,
        AgentMailClient(transport),
        bootstrap_wait_seconds=config.bootstrap_wait_seconds,
        signals_dir=getattr(config, "signals_dir", None),
        project_slug=getattr(config, "project_slug", None),
        agentstack_home=getattr(config, "agentstack_home", None),
    )
    if config.is_direct:
        proxy.bind_direct(
            agent_name=config.agent_name or "",
            project_key=config.project_key or "",
            owner_token=load_direct_owner_token(config),
            program=config.program,
            parent_agent=config.parent_agent,
            standalone=config.standalone,
        )
    StdioMcpServer(proxy).serve_forever()


def direct_token_path(config: ProxyConfig) -> Path:
    """Where a directly bound proxy reads its agent's owner token."""

    if config.token_file is not None:
        return config.token_file
    # Same layout the shell helpers write: ags_registration_token_file().
    key = re.sub(r"[^A-Za-z0-9_.-]", "_", config.agent_name or "")
    base = config.runtime_dir
    if base.name == "codex-app":
        base = base.parent
    return base / f"agent_token_{key}"


def load_direct_owner_token(config: ProxyConfig) -> str:
    path = direct_token_path(config)
    try:
        token = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ProxyError(
            f"cannot read the owner token for {config.agent_name} at {path}"
        ) from exc
    if not token:
        raise ProxyError(f"owner token file is empty: {path}")
    return token


if __name__ == "__main__":
    serve()
