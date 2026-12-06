"""Peer-Mail v1 wire endpoint handling, outbound delivery, and shared tool service."""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Protocol

from .peer_mail_store import (
    AuthenticatedPeerContext,
    PeerMailStore,
    PeerMailStoreError,
    compute_reply_request_args_digest,
    compute_send_request_args_digest,
    validate_opaque_ref_object,
    validate_request_uuid,
)
from .peer_mail_wire import (
    ERROR_ADDRESS_UNCONFIRMED,
    ERROR_INVALID_REQUEST,
    ERROR_NOT_AUTHORIZED,
    ERROR_UNAVAILABLE,
    MAX_CONFIRMATION_TTL_SECONDS,
    PATH_ADDRESS_CONFIRM,
    PATH_PUSH,
    PATH_RECEIPT,
    PROTOCOL_VERSION,
    PeerMailWireError,
    WireAuthError,
    WireFormatError,
    canonical_json_bytes,
    generate_nonce,
    opposite_direction,
    parse_canonical_json,
    parse_request_headers,
    sign_request,
    sign_response,
    validate_address_confirm_response,
    validate_receipt_body,
    validate_request_body_for_path,
    verify_request_auth,
    verify_response,
)

MAIL_CAPABILITY_PEER_V1 = "peer_mail_v1"


@dataclass(frozen=True, slots=True)
class WireHttpResponse:
    status: int
    headers: dict[str, str]
    body_bytes: bytes
    body: dict[str, Any]
    authenticated_principal: str | None = None
    signed: bool = False


class PeerWireTransport(Protocol):
    """Transport delivering signed v1 wire POST requests to a remote peer."""

    def post(
        self,
        *,
        peer_id: str,
        remote_instance_id: str,
        path: str,
        headers: Mapping[str, str],
        body_bytes: bytes,
    ) -> WireHttpResponse: ...


class PeerMailServiceError(RuntimeError):
    """High-level service error surfaced to MCP tools."""

    def __init__(self, code: str, message: str, *, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


def parse_peer_address(address: str) -> tuple[str, str] | None:
    """Parse 'Name@machine' or '@Name@machine' into (name, machine_label), returning None otherwise."""
    if not isinstance(address, str):
        return None
    stripped = address.strip()
    if not stripped or stripped.startswith("project:"):
        return None
    if stripped.startswith("@"):
        stripped = stripped[1:]
    if not stripped or stripped.count("@") != 1:
        return None
    target_name, remote_label = stripped.split("@", 1)
    target_name = target_name.strip()
    remote_label = remote_label.strip()
    if not target_name or not remote_label or "/" in remote_label or "\\" in remote_label:
        return None
    if any(ch.isspace() for ch in target_name) or any(ch.isspace() for ch in remote_label):
        return None
    return target_name, remote_label


class PeerMailService:
    """Coordinates Peer-Mail v1 wire endpoints, outbound client calls, and shared MCP tool semantics."""

    def __init__(
        self,
        store: PeerMailStore,
        *,
        transport: PeerWireTransport | None = None,
        clock: Callable[[], int] | None = None,
        local_principal: str | None = None,
        confirmation_ttl_seconds: int = MAX_CONFIRMATION_TTL_SECONDS,
        on_remote_ingested: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.store = store
        self.transport = transport
        self._clock = clock or (lambda: int(time.time()))
        self.local_principal = local_principal
        self.confirmation_ttl_seconds = min(max(1, int(confirmation_ttl_seconds)), MAX_CONFIRMATION_TTL_SECONDS)
        self.on_remote_ingested = on_remote_ingested
        self._confirmation_cache: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        self.before_address_confirm_commit: Callable[[], None] | None = None
        self.before_ingest_commit: Callable[[], None] | None = None
        self.before_receipt_commit: Callable[[], None] | None = None
        self.before_attempt_commit: Callable[[], None] | None = None
        self.before_outbox_enqueue_commit: Callable[[], None] | None = None

    def now(self) -> int:
        return int(self._clock())

    def _effective_clock(self, now: int | None) -> Callable[[], int]:
        if now is not None:
            fixed = int(now)
            return lambda: fixed
        return self._clock

    def clear_confirmation_cache(self) -> None:
        self._confirmation_cache.clear()

    def is_remote_address(self, address: str) -> bool:
        parsed = parse_peer_address(address)
        if parsed is None:
            return False
        _, label = parsed
        return self.store.get_outbound_link_by_label(label) is not None

    # ------------------------------------------------------------------
    # Receiver-side wire endpoint entry point
    # ------------------------------------------------------------------

    def handle_wire_request(
        self,
        *,
        method: str,
        path: str,
        headers: Mapping[str, str],
        body_bytes: bytes,
        remote_principal: str,
        now: int | None = None,
    ) -> WireHttpResponse:
        """Process one incoming v1 wire request (/address-confirm, /push, /receipt)."""
        active_clock = self._effective_clock(now)

        def _unauthenticated_reject() -> WireHttpResponse:
            err_body = {"v": PROTOCOL_VERSION, "code": ERROR_NOT_AUTHORIZED}
            return WireHttpResponse(
                status=403,
                headers={},
                body_bytes=canonical_json_bytes(err_body),
                body=err_body,
                authenticated_principal=self.local_principal,
                signed=False,
            )

        try:
            meta, _meta_bytes, _sig = parse_request_headers(headers)
        except (PeerMailWireError, TypeError, ValueError, RecursionError, MemoryError):
            return _unauthenticated_reject()

        if not isinstance(remote_principal, str) or not isinstance(method, str) or not isinstance(path, str):
            return _unauthenticated_reject()

        link = self.store.get_peer_link(meta["peer_id"], meta["direction"])
        if (
            link is None
            or link["role"] != "inbound"
            or link["remote_principal"] != remote_principal
            or link["remote_instance_id"] != meta["source_instance_id"]
            or link["local_instance_id"] != meta["target_instance_id"]
            or link["current_key_id"] != meta["key_id"]
        ):
            return _unauthenticated_reject()

        key = bytes.fromhex(str(link["current_key_hex"]))
        pre_auth_ts = int(active_clock())
        try:
            verified_meta, _verified_meta_bytes, _verified_sig, raw_body = verify_request_auth(
                key,
                headers,
                body_bytes,
                expected_method=method,
                expected_path=path,
                now=pre_auth_ts,
                expected_peer_id=str(link["peer_id"]),
                expected_direction=str(link["direction"]),
                expected_source_instance_id=str(link["remote_instance_id"]),
                expected_target_instance_id=str(link["local_instance_id"]),
                expected_key_id=str(link["current_key_id"]),
            )
        except (WireAuthError, WireFormatError, TypeError, ValueError, RecursionError, MemoryError):
            return _unauthenticated_reject()

        auth_ctx = AuthenticatedPeerContext(
            peer_id=verified_meta["peer_id"],
            direction=verified_meta["direction"],
            source_instance_id=verified_meta["source_instance_id"],
            target_instance_id=verified_meta["target_instance_id"],
            key_id=verified_meta["key_id"],
            auth_version=int(link["auth_version"]),
            remote_principal=remote_principal,
            request_time=int(verified_meta["time"]),
            nonce=str(verified_meta["nonce"]),
        )

        # Authenticated request: parse and validate canonical body. Even if body is malformed
        # or exceeds parser limits (RecursionError/MemoryError), burn the nonce durably and
        # return signed 400 INVALID_REQUEST.
        try:
            parsed_body = parse_canonical_json(raw_body)
            clean_body = validate_request_body_for_path(verified_meta["path"], parsed_body)
        except (WireFormatError, TypeError, ValueError, RecursionError, MemoryError):
            try:
                self.store.consume_authenticated_nonce(auth_ctx, clock=active_clock)
            except PeerMailStoreError as exc:
                return self._signed_error(key, verified_meta, raw_body, exc.status, exc.code)
            return self._signed_error(key, verified_meta, raw_body, 400, ERROR_INVALID_REQUEST)

        try:
            if path == PATH_ADDRESS_CONFIRM:
                response_body = self.store.issue_address_confirmation(
                    auth_ctx,
                    source_agent_id=clean_body["source_agent_id"],
                    target_name=clean_body["target_name"],
                    kind=clean_body["kind"],
                    ttl_seconds=self.confirmation_ttl_seconds,
                    clock=active_clock,
                    before_commit_point=self.before_address_confirm_commit,
                )
            elif path == PATH_PUSH:
                response_body = self.store.ingest_remote_message(
                    auth_ctx,
                    clean_body,
                    clock=active_clock,
                    before_commit_point=self.before_ingest_commit,
                )
                if self.on_remote_ingested is not None:
                    try:
                        self.on_remote_ingested(response_body)
                    except Exception as exc:
                        logging.getLogger(__name__).warning(
                            "post-commit peer wake callback failed (ingest receipt preserved): %s",
                            exc,
                        )
            elif path == PATH_RECEIPT:
                response_body = self.store.query_receipt(
                    auth_ctx,
                    remote_delivery_id=clean_body["remote_delivery_id"],
                    target_agent_id=clean_body["target_agent_id"],
                    envelope_digest_hex=clean_body["envelope_digest"],
                    clock=active_clock,
                    before_commit_point=self.before_receipt_commit,
                )
            else:
                return self._signed_error(key, verified_meta, raw_body, 400, ERROR_INVALID_REQUEST)
        except PeerMailStoreError as exc:
            return self._signed_error(key, verified_meta, raw_body, exc.status, exc.code)
        except Exception:
            return self._signed_error(key, verified_meta, raw_body, 503, ERROR_UNAVAILABLE)

        signed = sign_response(key, verified_meta, raw_body, 200, response_body)
        return WireHttpResponse(
            status=200,
            headers=signed.headers,
            body_bytes=signed.body_bytes,
            body=signed.body,
            authenticated_principal=self.local_principal,
            signed=True,
        )

    def _signed_error(
        self,
        key: bytes,
        req_meta: Mapping[str, Any],
        req_body_bytes: bytes,
        status: int,
        code: str,
    ) -> WireHttpResponse:
        err_body = {"v": PROTOCOL_VERSION, "code": code}
        signed = sign_response(key, req_meta, req_body_bytes, status, err_body)
        return WireHttpResponse(
            status=status,
            headers=signed.headers,
            body_bytes=signed.body_bytes,
            body=signed.body,
            authenticated_principal=self.local_principal,
            signed=True,
        )

    # ------------------------------------------------------------------
    # Sender-side wire client helpers
    # ------------------------------------------------------------------

    def _require_transport(self) -> PeerWireTransport:
        if self.transport is None:
            raise PeerMailServiceError(ERROR_UNAVAILABLE, "peer wire transport is not configured", status=503)
        return self.transport

    def _send_signed_wire(
        self,
        link: Mapping[str, Any],
        *,
        path: str,
        body: Mapping[str, Any],
        now: int | None = None,
    ) -> tuple[int, dict[str, Any]]:
        ts = self.now() if now is None else int(now)
        key = bytes.fromhex(str(link["current_key_hex"]))
        req_meta = {
            "v": PROTOCOL_VERSION,
            "peer_id": str(link["peer_id"]),
            "direction": str(link["direction"]),
            "source_instance_id": str(link["local_instance_id"]),
            "target_instance_id": str(link["remote_instance_id"]),
            "key_id": str(link["current_key_id"]),
            "time": ts,
            "nonce": generate_nonce(),
            "method": "POST",
            "path": path,
        }
        signed_req = sign_request(key, req_meta, body)
        raw_resp = self._require_transport().post(
            peer_id=str(link["peer_id"]),
            remote_instance_id=str(link["remote_instance_id"]),
            path=path,
            headers=signed_req.headers,
            body_bytes=signed_req.body_bytes,
        )
        if raw_resp.authenticated_principal != str(link["remote_principal"]):
            raise PeerMailServiceError(
                ERROR_NOT_AUTHORIZED,
                "remote HTTPS peer principal mismatch",
                status=403,
            )
        if raw_resp.status == 503 and not raw_resp.signed:
            raise PeerMailServiceError(
                ERROR_UNAVAILABLE,
                "remote peer ingress is temporarily unavailable (503)",
                status=503,
            )
        try:
            verified = verify_response(
                key,
                signed_req.meta,
                signed_req.body_bytes,
                raw_resp.status,
                raw_resp.headers,
                raw_resp.body_bytes,
            )
        except PeerMailWireError as exc:
            raise PeerMailServiceError(exc.code, str(exc), status=exc.status) from exc
        return verified.status, verified.body

    def confirm_remote_address(
        self,
        *,
        link: Mapping[str, Any],
        source_agent_id: int,
        target_name: str,
        expected_target_agent_id: str | None = None,
        use_cache: bool = True,
        now: int | None = None,
    ) -> dict[str, Any]:
        """Confirm a fixed remote recipient via /peer-mail/v1/address-confirm and verify response."""
        ts = self.now() if now is None else int(now)
        cache_key = (
            str(link["peer_id"]),
            str(link["direction"]),
            str(source_agent_id),
            target_name,
        )
        if use_cache:
            cached = self._confirmation_cache.get(cache_key)
            if cached is not None and ts < int(cached["expires_at"]):
                if expected_target_agent_id is None or cached["target_agent_id"] == expected_target_agent_id:
                    return dict(cached)

        req_body = {
            "v": PROTOCOL_VERSION,
            "source_agent_id": str(source_agent_id),
            "target_name": target_name,
            "kind": "to",
        }
        status, resp_body = self._send_signed_wire(
            link,
            path=PATH_ADDRESS_CONFIRM,
            body=req_body,
            now=ts,
        )
        if status != 200:
            code = str(resp_body.get("code", ERROR_NOT_AUTHORIZED))
            raise PeerMailServiceError(code, f"address-confirm failed with {code}", status=status)
        validated = validate_address_confirm_response(resp_body)
        if (
            validated["source_agent_id"] != str(source_agent_id)
            or validated["target_name"] != target_name
            or validated["kind"] != "to"
        ):
            raise PeerMailServiceError(
                ERROR_ADDRESS_UNCONFIRMED,
                "address-confirm response did not match request fields",
                status=403,
            )
        if expected_target_agent_id is not None and validated["target_agent_id"] != expected_target_agent_id:
            raise PeerMailServiceError(
                ERROR_NOT_AUTHORIZED,
                "confirmed target_agent_id does not match original fixed sender identity",
                status=403,
            )
        self._confirmation_cache[cache_key] = dict(validated)
        return validated

    # ------------------------------------------------------------------
    # Shared MCP tool operations (direct server + bound proxy)
    # ------------------------------------------------------------------

    def remote_whois(
        self,
        *,
        caller_agent_id: int,
        address: str,
        now: int | None = None,
    ) -> dict[str, Any]:
        """Resolve a remote 'Name@machine' or '@Name@machine' recipient and issue an opaque object peer_recipient_ref."""
        parsed = parse_peer_address(address)
        if parsed is None:
            raise PeerMailServiceError(ERROR_INVALID_REQUEST, f"invalid remote address: {address!r}", status=400)
        target_name, remote_label = parsed
        link = self.store.get_outbound_link_by_label(remote_label)
        if link is None or link["status"] != "active":
            raise PeerMailServiceError(
                ERROR_NOT_AUTHORIZED,
                f"no active outbound peer link for machine {remote_label!r}",
                status=403,
            )
        conf = self.confirm_remote_address(
            link=link,
            source_agent_id=caller_agent_id,
            target_name=target_name,
            use_cache=False,
            now=now,
        )
        peer_recipient_ref = self.store.issue_recipient_ref(
            owner_agent_id=caller_agent_id,
            peer_id=str(link["peer_id"]),
            direction=str(link["direction"]),
            remote_label=remote_label,
            remote_instance_id=str(link["remote_instance_id"]),
            target_agent_id=str(conf["target_agent_id"]),
            target_name=str(conf["target_name"]),
            confirmation_id=str(conf["confirmation_id"]),
            issued_at=int(conf["issued_at"]),
            expires_at=int(conf["expires_at"]),
        )
        canonical_addr = f"@{conf['target_name']}@{remote_label}"
        # Deliberately omit internal confirmation_id from public MCP whois output.
        return {
            "mail_capability": MAIL_CAPABILITY_PEER_V1,
            "scope": "remote",
            "name": canonical_addr,
            "address": canonical_addr,
            "requested_address": address.strip(),
            "target_name": conf["target_name"],
            "peer_label": remote_label,
            "peer_id": str(link["peer_id"]),
            "direction": str(link["direction"]),
            "target_instance_id": str(link["remote_instance_id"]),
            "target_agent_id": conf["target_agent_id"],
            "peer_recipient_ref": peer_recipient_ref,
            "issued_at": conf["issued_at"],
            "expires_at": conf["expires_at"],
            "reachable": True,
        }

    def send_remote_message(
        self,
        *,
        sender_agent_id: int,
        to: list[str] | None = None,
        peer_recipient_ref: Mapping[str, Any] | None = None,
        subject: str,
        body_md: str,
        cc: list[str] | None = None,
        bcc: list[str] | None = None,
        attachment_paths: list[str] | None = None,
        thread_id: str | None = None,
        importance: str = "normal",
        ack_required: bool = False,
        topic: str | None = None,
        request_uuid: str | None = None,
        now: int | None = None,
    ) -> dict[str, Any]:
        """Validate strict v1 single-recipient Markdown send, check required request_uuid idempotency first, and push."""
        if cc:
            raise PeerMailServiceError(ERROR_INVALID_REQUEST, "peer_mail_v1 does not allow cc recipients", status=400)
        if bcc:
            raise PeerMailServiceError(ERROR_INVALID_REQUEST, "peer_mail_v1 does not allow bcc recipients", status=400)
        if attachment_paths:
            raise PeerMailServiceError(ERROR_INVALID_REQUEST, "peer_mail_v1 allows Markdown only (no attachments)", status=400)
        if thread_id is not None:
            raise PeerMailServiceError(
                ERROR_INVALID_REQUEST,
                "peer_mail_v1 forbids arbitrary thread_id on send_message; use reply_message to reply",
                status=400,
            )

        clean_request_uuid = validate_request_uuid(request_uuid)
        active_clock = self._effective_clock(now)

        clean_ref: dict[str, Any] | None = None
        parsed_to_arg: tuple[str, str] | None = None
        if peer_recipient_ref is not None:
            clean_ref = validate_opaque_ref_object(peer_recipient_ref, field="peer_recipient_ref")
            if to:
                if not isinstance(to, list) or len(to) != 1:
                    raise PeerMailServiceError(
                        ERROR_INVALID_REQUEST,
                        "peer_mail_v1 send_message requires a single remote recipient",
                        status=400,
                    )
                parsed_to_arg = parse_peer_address(to[0])
                if parsed_to_arg is None:
                    raise PeerMailServiceError(ERROR_INVALID_REQUEST, f"invalid remote recipient: {to[0]!r}", status=400)
        else:
            if not isinstance(to, list) or len(to) != 1:
                raise PeerMailServiceError(
                    ERROR_INVALID_REQUEST,
                    "peer_mail_v1 send_message requires exactly one remote recipient in 'to' (no mixed or multi-recipient sends)",
                    status=400,
                )
            parsed_to_arg = parse_peer_address(to[0])
            if parsed_to_arg is None:
                raise PeerMailServiceError(ERROR_INVALID_REQUEST, f"invalid remote recipient: {to[0]!r}", status=400)

        req_args_digest = compute_send_request_args_digest(
            to=to,
            peer_recipient_ref=clean_ref,
            subject=subject,
            body_md=body_md,
            importance=importance,
            ack_required=ack_required,
            topic=topic,
        )

        # Step 1: Check (sender_agent_id, request_uuid) idempotency by raw request_args_digest
        # BEFORE alias resolution, current link lookup, ref expiry check, or address-confirm.
        existing = self.store.lookup_outbox_by_request_uuid(
            source_agent_id=sender_agent_id,
            request_uuid=clean_request_uuid,
            request_args_digest=req_args_digest,
        )
        if existing is not None:
            return self._return_or_dispatch_existing_outbox(existing, clock=active_clock)

        # Step 2: Brand-new send.
        if clean_ref is not None:
            # Resolve issued recipient ref directly to its fixed (peer_id, direction) — NEVER re-resolve alias!
            resolved_ref = self.store.resolve_issued_recipient_ref(
                owner_agent_id=sender_agent_id,
                peer_recipient_ref=clean_ref,
                clock=active_clock,
            )
            if parsed_to_arg is not None and parsed_to_arg != (
                str(resolved_ref["target_name"]),
                str(resolved_ref["remote_label"]),
            ):
                raise PeerMailServiceError(
                    ERROR_INVALID_REQUEST,
                    "to recipient does not match peer_recipient_ref",
                    status=400,
                )
            link = self.store.get_outbound_link_by_peer(str(resolved_ref["peer_id"]), str(resolved_ref["direction"]))
            if link is None or link["status"] != "active":
                raise PeerMailServiceError(
                    ERROR_NOT_AUTHORIZED,
                    f"no active outbound peer link for fixed route {resolved_ref['peer_id']}/{resolved_ref['direction']}",
                    status=403,
                )
            remote_label = str(link["remote_label"])
            conf_id = str(resolved_ref["confirmation_id"])
            conf_target_agent_id = str(resolved_ref["target_agent_id"])
            conf_target_name = str(resolved_ref["target_name"])
            conf_expires_at = int(resolved_ref["expires_at"])
        else:
            assert parsed_to_arg is not None
            target_name, remote_label = parsed_to_arg
            link = self.store.get_outbound_link_by_label(remote_label)
            if link is None or link["status"] != "active":
                raise PeerMailServiceError(
                    ERROR_NOT_AUTHORIZED,
                    f"no active outbound peer link for machine {remote_label!r}",
                    status=403,
                )
            conf = self.confirm_remote_address(
                link=link,
                source_agent_id=sender_agent_id,
                target_name=target_name,
                use_cache=True,
                now=int(active_clock()),
            )
            conf_id = str(conf["confirmation_id"])
            conf_target_agent_id = str(conf["target_agent_id"])
            conf_target_name = str(conf["target_name"])
            conf_expires_at = int(conf["expires_at"])

        outbox = self.store.enqueue_outbox_message(
            operation_kind="send",
            request_uuid=clean_request_uuid,
            request_args_digest=req_args_digest,
            peer_id=str(link["peer_id"]),
            direction=str(link["direction"]),
            source_agent_id=sender_agent_id,
            target_agent_id=conf_target_agent_id,
            target_name=conf_target_name,
            confirmation_id=conf_id,
            confirmation_expires_at=conf_expires_at,
            origin_instance_id=str(link["local_instance_id"]),
            origin_thread_id=str(uuid.uuid4()),
            reply_to=None,
            subject=subject,
            body_md=body_md,
            importance=importance,
            ack_required=ack_required,
            topic=topic,
            clock=active_clock,
            before_commit_point=self.before_outbox_enqueue_commit,
        )
        # Always dispatch using the persisted outbox row's fixed route (never the pre-resolved link).
        return self._dispatch_outbox(outbox, clock=active_clock)

    def reply_remote_message(
        self,
        *,
        sender_agent_id: int,
        peer_message_ref: Mapping[str, Any],
        body_md: str,
        to: list[str] | None = None,
        cc: list[str] | None = None,
        bcc: list[str] | None = None,
        subject_prefix: str = "Re:",
        request_uuid: str | None = None,
        now: int | None = None,
    ) -> dict[str, Any]:
        """Reply to an ingested remote message using DB-issued opaque peer_message_ref and immutable sender identity."""
        if cc:
            raise PeerMailServiceError(ERROR_INVALID_REQUEST, "peer_mail_v1 reply_message does not allow cc", status=400)
        if bcc:
            raise PeerMailServiceError(ERROR_INVALID_REQUEST, "peer_mail_v1 reply_message does not allow bcc", status=400)

        clean_request_uuid = validate_request_uuid(request_uuid)
        clean_msg_ref = validate_opaque_ref_object(peer_message_ref, field="peer_message_ref")
        active_clock = self._effective_clock(now)

        req_args_digest = compute_reply_request_args_digest(
            peer_message_ref=clean_msg_ref,
            body_md=body_md,
            to=to,
            subject_prefix=subject_prefix,
        )

        # Check (sender_agent_id, request_uuid) idempotency by raw request_args_digest
        # BEFORE message lookup, active link check, or address-confirm!
        existing = self.store.lookup_outbox_by_request_uuid(
            source_agent_id=sender_agent_id,
            request_uuid=clean_request_uuid,
            request_args_digest=req_args_digest,
        )
        if existing is not None:
            return self._return_or_dispatch_existing_outbox(existing, clock=active_clock)

        original = self.store.get_remote_message_for_agent(
            target_agent_id=sender_agent_id,
            peer_message_ref=clean_msg_ref,
            include_body=False,
        )
        reverse_dir = opposite_direction(str(original["direction"]))
        link = self.store.get_outbound_link_by_peer(str(original["peer_id"]), reverse_dir)
        remote_label = (
            str(link["remote_label"])
            if link is not None
            else str(original.get("peer_label") or original["source_instance_id"])
        )
        immutable_target_name = str(original["source_name"])
        immutable_target_agent_id = str(original["source_agent_id"])

        if to is not None:
            if not isinstance(to, list) or len(to) != 1:
                raise PeerMailServiceError(
                    ERROR_INVALID_REQUEST,
                    "peer_mail_v1 reply_message must target the single original sender",
                    status=400,
                )
            parsed_to = parse_peer_address(to[0])
            if parsed_to != (immutable_target_name, remote_label):
                raise PeerMailServiceError(
                    ERROR_INVALID_REQUEST,
                    f"peer_mail_v1 reply_message must target original sender '@{immutable_target_name}@{remote_label}'",
                    status=400,
                )

        prefix_clean = (subject_prefix or "").strip()
        base_subject = str(original["subject"])
        if prefix_clean and base_subject.lower().startswith(prefix_clean.lower()):
            reply_subject = base_subject
        else:
            reply_subject = f"{prefix_clean} {base_subject}".strip()

        reply_to_obj = {
            "source_instance_id": str(original["source_instance_id"]),
            "remote_delivery_id": str(original["remote_delivery_id"]),
        }

        if link is None or link["status"] != "active":
            raise PeerMailServiceError(
                ERROR_NOT_AUTHORIZED,
                "active reverse outbound peer link is not available for reply",
                status=403,
            )

        # Always confirm against immutable authoritative source_name and verify source_agent_id.
        conf = self.confirm_remote_address(
            link=link,
            source_agent_id=sender_agent_id,
            target_name=immutable_target_name,
            expected_target_agent_id=immutable_target_agent_id,
            use_cache=False,
            now=int(active_clock()),
        )

        outbox = self.store.enqueue_outbox_message(
            operation_kind="reply",
            request_uuid=clean_request_uuid,
            request_args_digest=req_args_digest,
            peer_id=str(link["peer_id"]),
            direction=str(link["direction"]),
            source_agent_id=sender_agent_id,
            target_agent_id=immutable_target_agent_id,
            target_name=immutable_target_name,
            confirmation_id=str(conf["confirmation_id"]),
            confirmation_expires_at=int(conf["expires_at"]),
            origin_instance_id=str(original["thread_key"]["origin_instance_id"]),
            origin_thread_id=str(original["thread_key"]["origin_thread_id"]),
            reply_to=reply_to_obj,
            subject=reply_subject,
            body_md=body_md,
            importance=str(original["importance"]),
            ack_required=bool(original["ack_required"]),
            topic=original["topic"],
            clock=active_clock,
            before_commit_point=self.before_outbox_enqueue_commit,
        )
        return self._dispatch_outbox(outbox, clock=active_clock)

    def _label_for_outbox(self, outbox: Mapping[str, Any]) -> str:
        link = self.store.get_outbound_link_by_peer(str(outbox["peer_id"]), str(outbox["direction"]))
        return str(link["remote_label"]) if link is not None else str(outbox["target_instance_id"])

    def _return_or_dispatch_existing_outbox(
        self,
        existing: Mapping[str, Any],
        *,
        clock: Callable[[], int],
    ) -> dict[str, Any]:
        """Idempotently return saved delivery state without re-sending terminal or Delivery unknown records."""
        status = str(existing["status"])
        if status in {"Delivered", "Failed", "Expired", "Delivery unknown"}:
            return self._delivery_result_from_outbox(existing, remote_label=self._label_for_outbox(existing))
        return self._dispatch_outbox(existing, clock=clock)

    def _dispatch_outbox(
        self,
        outbox: Mapping[str, Any],
        *,
        clock: Callable[[], int],
    ) -> dict[str, Any]:
        outbox_id = int(outbox["id"])
        status = str(outbox["status"])
        if status in {"Delivered", "Failed", "Expired", "Delivery unknown"}:
            return self._delivery_result_from_outbox(outbox, remote_label=self._label_for_outbox(outbox))

        # Confirm transport availability BEFORE claiming an initial attempt.
        # When transport is absent or unreachable, keep the outbox row unattempted
        # (status='Queued', attempt_count=0) and return the saved delivery key + current state.
        can_deliver = getattr(self.transport, "can_deliver", None) if self.transport is not None else None
        if self.transport is None or (
            callable(can_deliver)
            and not can_deliver(
                peer_id=str(outbox["peer_id"]),
                remote_instance_id=str(outbox["target_instance_id"]),
            )
        ):
            latest = self.store.get_outbox_message(outbox_id) or outbox
            return self._delivery_result_from_outbox(latest, remote_label=self._label_for_outbox(latest))

        # Atomically claim the single initial attempt (status='Queued' & attempt_count=0)
        # inside BEGIN IMMEDIATE. If another caller/worker already transitioned the row
        # (Failed/Expired/Delivered/Delivery unknown), return saved state with 0 network I/O.
        claimed, current = self.store.claim_initial_delivery_attempt(
            outbox_id,
            clock=clock,
            before_commit_point=self.before_attempt_commit,
        )
        if not claimed:
            return self._delivery_result_from_outbox(current, remote_label=self._label_for_outbox(current))

        # Strictly resolve and verify the outbound link from the persisted outbox row's fixed route.
        link = self.store.get_outbound_link_by_peer(str(current["peer_id"]), str(current["direction"]))
        if (
            link is None
            or link["status"] != "active"
            or str(link["local_instance_id"]) != str(current["source_instance_id"])
            or str(link["remote_instance_id"]) != str(current["target_instance_id"])
        ):
            raise PeerMailServiceError(
                ERROR_NOT_AUTHORIZED,
                f"active outbound peer link matching outbox fixed route {current['peer_id']}/{current['direction']} not found",
                status=403,
            )
        remote_label = str(link["remote_label"])

        resp_status, resp_body = self._send_signed_wire(
            link,
            path=PATH_PUSH,
            body=current["envelope"],
            now=int(clock()),
        )
        if resp_status != 200:
            code = str(resp_body.get("code", ERROR_UNAVAILABLE))
            raise PeerMailServiceError(code, f"remote push failed with {code}", status=resp_status)
        receipt = validate_receipt_body(resp_body)
        confirmed = self.store.confirm_outbox_delivered(outbox_id, receipt, clock=clock)
        return self._delivery_result_from_outbox(confirmed, remote_label=remote_label)

    def query_outbox_receipt(self, outbox_id: int, *, now: int | None = None) -> dict[str, Any]:
        """Reconcile an outbox delivery via /peer-mail/v1/receipt without modifying receiver ledgers."""
        outbox = self.store.get_outbox_message(outbox_id)
        if outbox is None:
            raise PeerMailServiceError(ERROR_INVALID_REQUEST, "outbox record not found", status=404)
        link = self.store.get_outbound_link_by_peer(str(outbox["peer_id"]), str(outbox["direction"]))
        if link is None or link["status"] != "active":
            raise PeerMailServiceError(ERROR_NOT_AUTHORIZED, "active outbound peer link not found", status=403)
        active_clock = self._effective_clock(now)
        req_body = {
            "v": PROTOCOL_VERSION,
            "remote_delivery_id": str(outbox["remote_delivery_id"]),
            "target_agent_id": str(outbox["target_agent_id"]),
            "envelope_digest": str(outbox["envelope_digest"]),
        }
        status, resp_body = self._send_signed_wire(
            link,
            path=PATH_RECEIPT,
            body=req_body,
            now=int(active_clock()),
        )
        if status != 200:
            code = str(resp_body.get("code", ERROR_UNAVAILABLE))
            raise PeerMailServiceError(code, f"receipt query returned {code}", status=status)
        receipt = validate_receipt_body(resp_body)
        confirmed = self.store.confirm_outbox_delivered(outbox_id, receipt, clock=active_clock)
        return self._delivery_result_from_outbox(confirmed, remote_label=str(link["remote_label"]))

    @staticmethod
    def _delivery_result_from_outbox(outbox: Mapping[str, Any], *, remote_label: str) -> dict[str, Any]:
        delivery_key = {
            "source_instance_id": str(outbox["source_instance_id"]),
            "remote_delivery_id": str(outbox["remote_delivery_id"]),
        }
        attempt_count = int(outbox.get("attempt_count", 0))
        payload = {
            "mail_capability": MAIL_CAPABILITY_PEER_V1,
            "scope": "remote",
            "operation_kind": str(outbox.get("operation_kind", "send")),
            "outbox_id": int(outbox["id"]),
            "request_uuid": str(outbox["request_uuid"]),
            "delivery_key": delivery_key,
            "remote_delivery_id": str(outbox["remote_delivery_id"]),
            "peer_id": str(outbox["peer_id"]),
            "direction": str(outbox["direction"]),
            "from": str(outbox["source_name"]),
            "to": [f"@{outbox['target_name']}@{remote_label}"],
            "target_agent_id": str(outbox["target_agent_id"]),
            "subject": str(outbox["subject"]),
            "thread_id": str(outbox["origin_thread_id"]),
            "thread_key": {
                "origin_instance_id": str(outbox["origin_instance_id"]),
                "origin_thread_id": str(outbox["origin_thread_id"]),
            },
            "reply_to": (
                {
                    "source_instance_id": str(outbox["reply_to_source_instance_id"]),
                    "remote_delivery_id": str(outbox["reply_to_remote_delivery_id"]),
                }
                if outbox.get("reply_to_remote_delivery_id")
                else None
            ),
            "envelope_digest": str(outbox["envelope_digest"]),
            "status": str(outbox["status"]),
            "attempt_count": attempt_count,
            "receipt": outbox.get("receipt"),
        }
        return {
            "mail_capability": MAIL_CAPABILITY_PEER_V1,
            "scope": "remote",
            "deliveries": [{"project": remote_label, "payload": payload}],
            "count": 1,
            "payload": payload,
            "request_uuid": payload["request_uuid"],
            "delivery_key": delivery_key,
            "remote_delivery_id": payload["remote_delivery_id"],
            "status": payload["status"],
            "attempt_count": attempt_count,
            "thread_key": payload["thread_key"],
            "receipt": payload["receipt"],
        }

    def fetch_remote_inbox(
        self,
        *,
        target_agent_id: int,
        peer_cursor: str | None = None,
        limit: int = 20,
        include_bodies: bool = False,
    ) -> dict[str, Any]:
        page = self.store.list_remote_inbox(
            target_agent_id=target_agent_id,
            peer_cursor=peer_cursor,
            limit=limit,
            include_bodies=include_bodies,
        )
        page["scope"] = "remote"
        page["mail_capability"] = MAIL_CAPABILITY_PEER_V1
        return page

    def read_remote_message(
        self,
        *,
        target_agent_id: int,
        peer_message_ref: Mapping[str, Any],
        include_bodies: bool = False,
    ) -> dict[str, Any]:
        if include_bodies is not True:
            raise PeerMailServiceError(
                ERROR_INVALID_REQUEST,
                "single-item remote message read requires include_bodies=True",
                status=400,
            )
        msg = self.store.get_remote_message_for_agent(
            target_agent_id=target_agent_id,
            peer_message_ref=peer_message_ref,
            include_body=True,
        )
        return {
            "mail_capability": MAIL_CAPABILITY_PEER_V1,
            "scope": "remote",
            "items": [msg],
            "item": msg,
            "peer_cursor": None,
            "next_peer_cursor": None,
            "has_more": False,
        }


class InMemoryPeerTransport:
    """In-process transport routing signed wire requests directly between PeerMailService instances."""

    def __init__(self) -> None:
        self._peers: dict[str, tuple[PeerMailService, str]] = {}
        self.history: list[dict[str, Any]] = []
        self.drop_next_push_response: bool = False
        self.fail_address_confirm: bool = False
        self.tamper_response_hook: Callable[[str, WireHttpResponse], WireHttpResponse] | None = None

    def register(self, instance_id: str, service: PeerMailService, *, caller_principal_seen_by_target: str) -> None:
        self._peers[instance_id] = (service, caller_principal_seen_by_target)

    def can_deliver(self, *, peer_id: str, remote_instance_id: str) -> bool:
        del peer_id
        return remote_instance_id in self._peers

    def post(
        self,
        *,
        peer_id: str,
        remote_instance_id: str,
        path: str,
        headers: Mapping[str, str],
        body_bytes: bytes,
    ) -> WireHttpResponse:
        if path == PATH_ADDRESS_CONFIRM and self.fail_address_confirm:
            raise PeerMailServiceError(ERROR_UNAVAILABLE, "simulated address-confirm outage", status=503)
        entry = self._peers.get(remote_instance_id)
        if entry is None:
            raise PeerMailServiceError(ERROR_UNAVAILABLE, f"unknown remote instance {remote_instance_id!r}", status=503)
        target_service, caller_principal = entry
        response = target_service.handle_wire_request(
            method="POST",
            path=path,
            headers=headers,
            body_bytes=body_bytes,
            remote_principal=caller_principal,
        )
        self.history.append(
            {
                "peer_id": peer_id,
                "remote_instance_id": remote_instance_id,
                "path": path,
                "status": response.status,
            }
        )
        if self.tamper_response_hook is not None:
            response = self.tamper_response_hook(path, response)
        if path == PATH_PUSH and self.drop_next_push_response:
            self.drop_next_push_response = False
            raise PeerMailServiceError(ERROR_UNAVAILABLE, "simulated transport response loss after push", status=503)
        return response
