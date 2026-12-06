"""Peer-Mail v1 wire framing, canonical JSON, envelope digest, and HMAC-SHA-256 signing."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
from dataclasses import dataclass
from typing import Any, Literal, Mapping

PROTOCOL_VERSION = 1

PATH_ADDRESS_CONFIRM = "/peer-mail/v1/address-confirm"
PATH_PUSH = "/peer-mail/v1/push"
PATH_RECEIPT = "/peer-mail/v1/receipt"
VALID_PATHS = frozenset({PATH_ADDRESS_CONFIRM, PATH_PUSH, PATH_RECEIPT})

VALID_DIRECTIONS = frozenset({"a_to_b", "b_to_a"})
VALID_IMPORTANCES = frozenset({"low", "normal", "high", "urgent"})
VALID_KINDS = frozenset({"to"})

HEADER_META = "Peer-Mail-Meta"
HEADER_SIGNATURE = "Peer-Mail-Signature"

DOMAIN_REQUEST: Literal["PM1-REQ"] = "PM1-REQ"
DOMAIN_RESPONSE: Literal["PM1-RES"] = "PM1-RES"

NONCE_WINDOW_SECONDS = 120
MAX_CONFIRMATION_TTL_SECONDS = 86_400
MAX_ENVELOPE_TTL_SECONDS = 86_400

ERROR_INVALID_REQUEST = "INVALID_REQUEST"
ERROR_NOT_AUTHORIZED = "NOT_AUTHORIZED"
ERROR_ADDRESS_UNCONFIRMED = "ADDRESS_UNCONFIRMED"
ERROR_NOT_OBSERVED = "NOT_OBSERVED"
ERROR_IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"
ERROR_REPLY_CONTEXT_MISMATCH = "REPLY_CONTEXT_MISMATCH"
ERROR_PUSH_EXPIRED = "PUSH_EXPIRED"
ERROR_QUERY_EXPIRED = "QUERY_EXPIRED"
ERROR_UNAVAILABLE = "UNAVAILABLE"

VALID_ERROR_CODES = frozenset(
    {
        ERROR_INVALID_REQUEST,
        ERROR_NOT_AUTHORIZED,
        ERROR_ADDRESS_UNCONFIRMED,
        ERROR_NOT_OBSERVED,
        ERROR_IDEMPOTENCY_CONFLICT,
        ERROR_REPLY_CONTEXT_MISMATCH,
        ERROR_PUSH_EXPIRED,
        ERROR_QUERY_EXPIRED,
        ERROR_UNAVAILABLE,
    }
)

_AGENT_ID_RE = re.compile(r"^[1-9][0-9]*$")
_NONCE_RE = re.compile(r"^[0-9a-f]{32}$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_B64URL_UNPADDED_RE = re.compile(r"^[A-Za-z0-9_-]+$")

_REQUEST_META_KEYS = frozenset(
    {
        "v",
        "peer_id",
        "direction",
        "source_instance_id",
        "target_instance_id",
        "key_id",
        "time",
        "nonce",
        "method",
        "path",
    }
)
_RESPONSE_META_KEYS = _REQUEST_META_KEYS | frozenset({"status", "request_sha256"})

_ADDRESS_CONFIRM_REQUEST_KEYS = frozenset({"v", "source_agent_id", "target_name", "kind"})
_ADDRESS_CONFIRM_RESPONSE_KEYS = _ADDRESS_CONFIRM_REQUEST_KEYS | frozenset(
    {"confirmation_id", "target_agent_id", "issued_at", "expires_at"}
)

_PUSH_ENVELOPE_KEYS = frozenset(
    {
        "v",
        "peer_id",
        "direction",
        "source_instance_id",
        "target_instance_id",
        "remote_delivery_id",
        "source_agent_id",
        "source_name",
        "target_agent_id",
        "target_name",
        "kind",
        "confirmation_id",
        "origin_instance_id",
        "origin_thread_id",
        "reply_to",
        "subject",
        "body_md",
        "created_at",
        "expires_at",
        "importance",
        "ack_required",
        "topic",
    }
)
_REPLY_TO_KEYS = frozenset({"source_instance_id", "remote_delivery_id"})

_RECEIPT_REQUEST_KEYS = frozenset({"v", "remote_delivery_id", "target_agent_id", "envelope_digest"})
_RECEIPT_BODY_KEYS = frozenset(
    {
        "v",
        "peer_id",
        "direction",
        "source_instance_id",
        "remote_delivery_id",
        "target_instance_id",
        "target_agent_id",
        "envelope_digest",
        "delivered_at",
        "expires_at",
    }
)
_ERROR_BODY_KEYS = frozenset({"v", "code"})


class PeerMailWireError(ValueError):
    """Base error for wire framing, canonicalization, or authentication failures."""

    def __init__(self, code: str, message: str, *, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


class WireFormatError(PeerMailWireError):
    """Raised when a wire payload violates canonical JSON or v1 schema rules."""

    def __init__(self, message: str) -> None:
        super().__init__(ERROR_INVALID_REQUEST, message, status=400)


class WireAuthError(PeerMailWireError):
    """Raised when signature, peer binding, clock window, or header authentication fails."""

    def __init__(self, message: str, *, code: str = ERROR_NOT_AUTHORIZED, status: int = 403) -> None:
        super().__init__(code, message, status=status)


@dataclass(frozen=True, slots=True)
class SignedWireMessage:
    headers: dict[str, str]
    meta: dict[str, Any]
    meta_bytes: bytes
    body: dict[str, Any]
    body_bytes: bytes
    signature: str
    body_sha256: str


@dataclass(frozen=True, slots=True)
class VerifiedRequest:
    meta: dict[str, Any]
    meta_bytes: bytes
    body: dict[str, Any]
    body_bytes: bytes
    body_sha256: str
    signature: str


@dataclass(frozen=True, slots=True)
class VerifiedResponse:
    status: int
    meta: dict[str, Any]
    meta_bytes: bytes
    body: dict[str, Any]
    body_bytes: bytes
    signature: str


def opposite_direction(direction: str) -> str:
    if direction == "a_to_b":
        return "b_to_a"
    if direction == "b_to_a":
        return "a_to_b"
    raise WireFormatError("direction must be 'a_to_b' or 'b_to_a'")


def generate_nonce() -> str:
    """Return a fresh 128-bit lowercase hex nonce."""
    return secrets.token_hex(16)


def _check_canonical_value(value: Any, *, path: str = "$") -> None:
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, int):
        return
    if isinstance(value, float):
        raise WireFormatError(f"{path}: floats are not permitted in v1 wire JSON")
    if isinstance(value, str):
        try:
            value.encode("utf-8", errors="strict")
        except UnicodeEncodeError as exc:
            raise WireFormatError(f"{path}: invalid Unicode string") from exc
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or not key.isascii():
                raise WireFormatError(f"{path}: JSON object keys must be ASCII strings")
            _check_canonical_value(item, path=f"{path}.{key}")
        return
    if isinstance(value, list):
        for idx, item in enumerate(value):
            _check_canonical_value(item, path=f"{path}[{idx}]")
        return
    raise WireFormatError(f"{path}: unsupported JSON value type {type(value).__name__}")


def _escape_json_string(value: str) -> str:
    out = ['"']
    for ch in value:
        code = ord(ch)
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            out.append("\\\\")
        elif ch == "\b":
            out.append("\\b")
        elif ch == "\f":
            out.append("\\f")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif code < 0x20:
            out.append(f"\\u{code:04x}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _serialize_canonical(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return _escape_json_string(value)
    if isinstance(value, dict):
        items = sorted(value.items(), key=lambda pair: pair[0])
        parts = [f"{_escape_json_string(k)}:{_serialize_canonical(v)}" for k, v in items]
        return "{" + ",".join(parts) + "}"
    if isinstance(value, list):
        return "[" + ",".join(_serialize_canonical(item) for item in value) + "]"
    raise WireFormatError(f"unsupported JSON value type {type(value).__name__}")


def canonical_json_bytes(value: Any) -> bytes:
    """Serialize a v1 wire JSON value into exact canonical UTF-8 bytes."""
    try:
        _check_canonical_value(value)
        encoded = _serialize_canonical(value)
        return encoded.encode("utf-8", errors="strict")
    except WireFormatError:
        raise
    except (TypeError, ValueError, RecursionError, MemoryError) as exc:
        raise WireFormatError(f"canonical JSON serialization failed: {type(exc).__name__}") from exc


def _no_duplicate_keys_hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise WireFormatError(f"duplicate JSON key: {key!r}")
        if not key.isascii():
            raise WireFormatError(f"non-ASCII JSON key: {key!r}")
        result[key] = value
    return result


def _reject_float(token: str) -> Any:
    raise WireFormatError(f"floating-point JSON numbers are not allowed: {token!r}")


def _reject_constant(token: str) -> Any:
    raise WireFormatError(f"non-standard JSON constant is not allowed: {token!r}")


def parse_canonical_json(raw: bytes) -> dict[str, Any]:
    """Decode strict canonical UTF-8 JSON object bytes, rejecting non-canonical encodings."""
    if not isinstance(raw, (bytes, bytearray)):
        raise WireFormatError("wire body must be bytes")
    raw_bytes = bytes(raw)
    if not raw_bytes:
        raise WireFormatError("wire JSON body is empty")
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        raise WireFormatError("UTF-8 BOM is not allowed in canonical wire JSON")
    try:
        text = raw_bytes.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise WireFormatError("wire payload is not valid UTF-8") from exc
    try:
        parsed = json.loads(
            text,
            object_pairs_hook=_no_duplicate_keys_hook,
            parse_float=_reject_float,
            parse_constant=_reject_constant,
        )
    except WireFormatError:
        raise
    except (json.JSONDecodeError, ValueError, TypeError, RecursionError, MemoryError) as exc:
        raise WireFormatError(f"invalid JSON payload: {type(exc).__name__}") from exc
    if not isinstance(parsed, dict):
        raise WireFormatError("wire JSON payload must be an object")
    canonical = canonical_json_bytes(parsed)
    if canonical != raw_bytes:
        raise WireFormatError("wire JSON bytes are not in canonical v1 form")
    return parsed


def encode_meta_header(meta: Mapping[str, Any]) -> str:
    """Encode canonical metadata JSON as unpadded base64url."""
    return base64.urlsafe_b64encode(canonical_json_bytes(dict(meta))).rstrip(b"=").decode("ascii")


def decode_meta_header(value: str) -> tuple[dict[str, Any], bytes]:
    """Decode and strictly validate an unpadded base64url Peer-Mail-Meta header."""
    if not isinstance(value, str) or not value or _B64URL_UNPADDED_RE.fullmatch(value) is None:
        raise WireFormatError("Peer-Mail-Meta must be unpadded base64url")
    if len(value) % 4 == 1:
        raise WireFormatError("Peer-Mail-Meta has invalid base64url length")
    padded = value + ("=" * ((4 - len(value) % 4) % 4))
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
    except (ValueError, TypeError, MemoryError) as exc:
        raise WireFormatError("Peer-Mail-Meta base64url decoding failed") from exc
    if base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii") != value:
        raise WireFormatError("Peer-Mail-Meta is not canonical unpadded base64url")
    meta = parse_canonical_json(raw)
    return meta, raw


def _require_exact_keys(obj: Mapping[str, Any], expected: frozenset[str], label: str) -> None:
    keys = frozenset(obj.keys())
    if keys != expected:
        missing = sorted(expected - keys)
        extra = sorted(keys - expected)
        raise WireFormatError(f"{label} keys mismatch (missing={missing}, extra={extra})")


def _require_version(obj: Mapping[str, Any], label: str) -> None:
    if type(obj.get("v")) is not int or obj["v"] != PROTOCOL_VERSION:
        raise WireFormatError(f"{label}.v must be integer {PROTOCOL_VERSION}")


def _require_non_empty_str(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value:
        raise WireFormatError(f"{field} must be a non-empty string")
    return value


def _require_agent_id(value: Any, field: str) -> str:
    if not isinstance(value, str) or _AGENT_ID_RE.fullmatch(value) is None:
        raise WireFormatError(f"{field} must be a positive decimal string without leading zeros")
    return value


def _require_unix_ts(value: Any, field: str) -> int:
    if type(value) is not int or value < 0:
        raise WireFormatError(f"{field} must be a non-negative integer UTC Unix timestamp")
    return value


def _require_nonce(value: Any, field: str) -> str:
    if not isinstance(value, str) or _NONCE_RE.fullmatch(value) is None:
        raise WireFormatError(f"{field} must be a 32-character lowercase hex nonce")
    return value


def _require_sha256_hex(value: Any, field: str) -> str:
    if not isinstance(value, str) or _SHA256_HEX_RE.fullmatch(value) is None:
        raise WireFormatError(f"{field} must be a 64-character lowercase hex SHA-256 digest")
    return value


def validate_request_meta(meta: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(meta, Mapping):
        raise WireFormatError("request_meta must be a JSON object")
    _require_exact_keys(meta, _REQUEST_META_KEYS, "request_meta")
    _require_version(meta, "request_meta")
    _require_non_empty_str(meta["peer_id"], "request_meta.peer_id")
    if not isinstance(meta["direction"], str) or meta["direction"] not in VALID_DIRECTIONS:
        raise WireFormatError("request_meta.direction must be 'a_to_b' or 'b_to_a'")
    _require_non_empty_str(meta["source_instance_id"], "request_meta.source_instance_id")
    _require_non_empty_str(meta["target_instance_id"], "request_meta.target_instance_id")
    _require_non_empty_str(meta["key_id"], "request_meta.key_id")
    _require_unix_ts(meta["time"], "request_meta.time")
    _require_nonce(meta["nonce"], "request_meta.nonce")
    if not isinstance(meta["method"], str) or meta["method"] != "POST":
        raise WireFormatError("request_meta.method must be 'POST'")
    if not isinstance(meta["path"], str) or meta["path"] not in VALID_PATHS:
        raise WireFormatError(f"request_meta.path is not a v1 peer-mail path: {meta['path']!r}")
    return dict(meta)


def validate_response_meta(meta: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(meta, Mapping):
        raise WireFormatError("response_meta must be a JSON object")
    _require_exact_keys(meta, _RESPONSE_META_KEYS, "response_meta")
    _require_version(meta, "response_meta")
    _require_non_empty_str(meta["peer_id"], "response_meta.peer_id")
    if not isinstance(meta["direction"], str) or meta["direction"] not in VALID_DIRECTIONS:
        raise WireFormatError("response_meta.direction must be 'a_to_b' or 'b_to_a'")
    _require_non_empty_str(meta["source_instance_id"], "response_meta.source_instance_id")
    _require_non_empty_str(meta["target_instance_id"], "response_meta.target_instance_id")
    _require_non_empty_str(meta["key_id"], "response_meta.key_id")
    _require_unix_ts(meta["time"], "response_meta.time")
    _require_nonce(meta["nonce"], "response_meta.nonce")
    if not isinstance(meta["method"], str) or meta["method"] != "POST":
        raise WireFormatError("response_meta.method must be 'POST'")
    if not isinstance(meta["path"], str) or meta["path"] not in VALID_PATHS:
        raise WireFormatError("response_meta.path is not a v1 peer-mail path")
    status = meta["status"]
    if type(status) is not int or not 100 <= status <= 599:
        raise WireFormatError("response_meta.status must be a valid HTTP status integer")
    _require_sha256_hex(meta["request_sha256"], "response_meta.request_sha256")
    return dict(meta)


def validate_address_confirm_request(body: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(body, Mapping):
        raise WireFormatError("address_confirm_request must be a JSON object")
    _require_exact_keys(body, _ADDRESS_CONFIRM_REQUEST_KEYS, "address_confirm_request")
    _require_version(body, "address_confirm_request")
    _require_agent_id(body["source_agent_id"], "source_agent_id")
    _require_non_empty_str(body["target_name"], "target_name")
    if not isinstance(body["kind"], str) or body["kind"] not in VALID_KINDS:
        raise WireFormatError("kind must be 'to'")
    return dict(body)


def validate_address_confirm_response(body: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(body, Mapping):
        raise WireFormatError("address_confirm_response must be a JSON object")
    _require_exact_keys(body, _ADDRESS_CONFIRM_RESPONSE_KEYS, "address_confirm_response")
    _require_version(body, "address_confirm_response")
    _require_agent_id(body["source_agent_id"], "source_agent_id")
    _require_non_empty_str(body["target_name"], "target_name")
    if not isinstance(body["kind"], str) or body["kind"] not in VALID_KINDS:
        raise WireFormatError("kind must be 'to'")
    _require_non_empty_str(body["confirmation_id"], "confirmation_id")
    _require_agent_id(body["target_agent_id"], "target_agent_id")
    issued_at = _require_unix_ts(body["issued_at"], "issued_at")
    expires_at = _require_unix_ts(body["expires_at"], "expires_at")
    if expires_at < issued_at or expires_at - issued_at > MAX_CONFIRMATION_TTL_SECONDS:
        raise WireFormatError("address confirmation expires_at exceeds 24h window")
    return dict(body)


def validate_push_envelope(body: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(body, Mapping):
        raise WireFormatError("push_envelope must be a JSON object")
    _require_exact_keys(body, _PUSH_ENVELOPE_KEYS, "push_envelope")
    _require_version(body, "push_envelope")
    _require_non_empty_str(body["peer_id"], "peer_id")
    if not isinstance(body["direction"], str) or body["direction"] not in VALID_DIRECTIONS:
        raise WireFormatError("direction must be 'a_to_b' or 'b_to_a'")
    _require_non_empty_str(body["source_instance_id"], "source_instance_id")
    _require_non_empty_str(body["target_instance_id"], "target_instance_id")
    _require_non_empty_str(body["remote_delivery_id"], "remote_delivery_id")
    _require_agent_id(body["source_agent_id"], "source_agent_id")
    _require_non_empty_str(body["source_name"], "source_name")
    _require_agent_id(body["target_agent_id"], "target_agent_id")
    _require_non_empty_str(body["target_name"], "target_name")
    if not isinstance(body["kind"], str) or body["kind"] not in VALID_KINDS:
        raise WireFormatError("kind must be 'to'")
    _require_non_empty_str(body["confirmation_id"], "confirmation_id")
    _require_non_empty_str(body["origin_instance_id"], "origin_instance_id")
    _require_non_empty_str(body["origin_thread_id"], "origin_thread_id")
    reply_to = body["reply_to"]
    if reply_to is not None:
        if not isinstance(reply_to, Mapping):
            raise WireFormatError("reply_to must be null or an object")
        _require_exact_keys(reply_to, _REPLY_TO_KEYS, "reply_to")
        _require_non_empty_str(reply_to["source_instance_id"], "reply_to.source_instance_id")
        _require_non_empty_str(reply_to["remote_delivery_id"], "reply_to.remote_delivery_id")
    if not isinstance(body["subject"], str) or not body["subject"]:
        raise WireFormatError("subject must be a non-empty string")
    if not isinstance(body["body_md"], str):
        raise WireFormatError("body_md must be a string")
    created_at = _require_unix_ts(body["created_at"], "created_at")
    expires_at = _require_unix_ts(body["expires_at"], "expires_at")
    if expires_at < created_at or expires_at - created_at > MAX_ENVELOPE_TTL_SECONDS:
        raise WireFormatError("envelope expires_at must be within [created_at, created_at + 86400]")
    if not isinstance(body["importance"], str) or body["importance"] not in VALID_IMPORTANCES:
        raise WireFormatError("importance must be one of low, normal, high, urgent")
    if type(body["ack_required"]) is not bool:
        raise WireFormatError("ack_required must be a boolean")
    topic = body["topic"]
    if topic is not None and (not isinstance(topic, str) or not topic):
        raise WireFormatError("topic must be null or a non-empty string")
    return dict(body)


def validate_receipt_request(body: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(body, Mapping):
        raise WireFormatError("receipt_request must be a JSON object")
    _require_exact_keys(body, _RECEIPT_REQUEST_KEYS, "receipt_request")
    _require_version(body, "receipt_request")
    _require_non_empty_str(body["remote_delivery_id"], "remote_delivery_id")
    _require_agent_id(body["target_agent_id"], "target_agent_id")
    _require_sha256_hex(body["envelope_digest"], "envelope_digest")
    return dict(body)


def validate_receipt_body(body: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(body, Mapping):
        raise WireFormatError("receipt must be a JSON object")
    _require_exact_keys(body, _RECEIPT_BODY_KEYS, "receipt")
    _require_version(body, "receipt")
    _require_non_empty_str(body["peer_id"], "peer_id")
    if not isinstance(body["direction"], str) or body["direction"] not in VALID_DIRECTIONS:
        raise WireFormatError("direction must be 'a_to_b' or 'b_to_a'")
    _require_non_empty_str(body["source_instance_id"], "source_instance_id")
    _require_non_empty_str(body["remote_delivery_id"], "remote_delivery_id")
    _require_non_empty_str(body["target_instance_id"], "target_instance_id")
    _require_agent_id(body["target_agent_id"], "target_agent_id")
    _require_sha256_hex(body["envelope_digest"], "envelope_digest")
    _require_unix_ts(body["delivered_at"], "delivered_at")
    _require_unix_ts(body["expires_at"], "expires_at")
    return dict(body)


def validate_error_body(body: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(body, Mapping):
        raise WireFormatError("error_response must be a JSON object")
    _require_exact_keys(body, _ERROR_BODY_KEYS, "error_response")
    _require_version(body, "error_response")
    code = body["code"]
    if not isinstance(code, str) or code not in VALID_ERROR_CODES:
        raise WireFormatError(f"unknown v1 error code: {code!r}")
    return dict(body)


def validate_request_body_for_path(path: str, body: Mapping[str, Any]) -> dict[str, Any]:
    if path == PATH_ADDRESS_CONFIRM:
        return validate_address_confirm_request(body)
    if path == PATH_PUSH:
        return validate_push_envelope(body)
    if path == PATH_RECEIPT:
        return validate_receipt_request(body)
    raise WireFormatError(f"unsupported path: {path!r}")


def validate_response_body_for_path(path: str, status: int, body: Mapping[str, Any]) -> dict[str, Any]:
    if status != 200:
        return validate_error_body(body)
    if path == PATH_ADDRESS_CONFIRM:
        return validate_address_confirm_response(body)
    if path in {PATH_PUSH, PATH_RECEIPT}:
        return validate_receipt_body(body)
    raise WireFormatError(f"unsupported path: {path!r}")


def envelope_digest(envelope: Mapping[str, Any]) -> str:
    """Compute the lowercase hex SHA-256 digest of a canonical push envelope."""
    validated = validate_push_envelope(envelope)
    return hashlib.sha256(canonical_json_bytes(validated)).hexdigest()


def compute_signature(
    key: bytes,
    domain: Literal["PM1-REQ", "PM1-RES"],
    meta_bytes: bytes,
    body_bytes: bytes,
) -> str:
    """Compute the HMAC-SHA-256 lowercase hex signature over domain || LF || meta || LF || body."""
    if not isinstance(key, (bytes, bytearray)) or not key:
        raise WireAuthError("HMAC key must be non-empty bytes")
    if domain not in {DOMAIN_REQUEST, DOMAIN_RESPONSE}:
        raise WireFormatError(f"invalid signature domain: {domain!r}")
    signing_input = domain.encode("ascii") + b"\n" + meta_bytes + b"\n" + body_bytes
    return hmac.new(bytes(key), signing_input, hashlib.sha256).hexdigest()


def _header_lookup(headers: Mapping[str, str], name: str) -> str | None:
    if not isinstance(headers, Mapping):
        raise WireAuthError("headers must be a mapping")
    target = name.lower()
    found: str | None = None
    for key, value in headers.items():
        if not isinstance(key, str):
            raise WireFormatError("HTTP header names must be strings")
        if key.lower() == target:
            if found is not None:
                raise WireFormatError(f"duplicate HTTP header: {name}")
            if not isinstance(value, str):
                raise WireFormatError(f"HTTP header {name} value must be a string")
            found = value
    return found


def sign_request(
    key: bytes,
    meta: Mapping[str, Any],
    body: Mapping[str, Any],
) -> SignedWireMessage:
    """Validate, canonicalize, and sign a v1 peer-mail request."""
    clean_meta = validate_request_meta(meta)
    clean_body = validate_request_body_for_path(clean_meta["path"], body)
    meta_bytes = canonical_json_bytes(clean_meta)
    body_bytes = canonical_json_bytes(clean_body)
    signature = compute_signature(key, DOMAIN_REQUEST, meta_bytes, body_bytes)
    meta_b64 = base64.urlsafe_b64encode(meta_bytes).rstrip(b"=").decode("ascii")
    return SignedWireMessage(
        headers={HEADER_META: meta_b64, HEADER_SIGNATURE: signature},
        meta=clean_meta,
        meta_bytes=meta_bytes,
        body=clean_body,
        body_bytes=body_bytes,
        signature=signature,
        body_sha256=hashlib.sha256(body_bytes).hexdigest(),
    )


def sign_response(
    key: bytes,
    request_meta: Mapping[str, Any],
    request_body_bytes: bytes,
    status: int,
    response_body: Mapping[str, Any],
) -> SignedWireMessage:
    """Validate, canonicalize, and sign a v1 peer-mail response bound to the request."""
    clean_req_meta = validate_request_meta(request_meta)
    request_sha256 = hashlib.sha256(bytes(request_body_bytes)).hexdigest()
    res_meta = {
        **clean_req_meta,
        "status": status,
        "request_sha256": request_sha256,
    }
    clean_res_meta = validate_response_meta(res_meta)
    clean_body = validate_response_body_for_path(clean_req_meta["path"], status, response_body)
    meta_bytes = canonical_json_bytes(clean_res_meta)
    body_bytes = canonical_json_bytes(clean_body)
    signature = compute_signature(key, DOMAIN_RESPONSE, meta_bytes, body_bytes)
    meta_b64 = base64.urlsafe_b64encode(meta_bytes).rstrip(b"=").decode("ascii")
    return SignedWireMessage(
        headers={HEADER_META: meta_b64, HEADER_SIGNATURE: signature},
        meta=clean_res_meta,
        meta_bytes=meta_bytes,
        body=clean_body,
        body_bytes=body_bytes,
        signature=signature,
        body_sha256=hashlib.sha256(body_bytes).hexdigest(),
    )


def parse_request_headers(
    headers: Mapping[str, str],
) -> tuple[dict[str, Any], bytes, str]:
    """Decode and validate request headers without verifying HMAC yet."""
    meta_header = _header_lookup(headers, HEADER_META)
    sig_header = _header_lookup(headers, HEADER_SIGNATURE)
    if meta_header is None or sig_header is None:
        raise WireAuthError("missing Peer-Mail authentication headers")
    if not isinstance(sig_header, str) or _SHA256_HEX_RE.fullmatch(sig_header) is None:
        raise WireAuthError("Peer-Mail-Signature must be 64 lowercase hex characters")
    meta, meta_bytes = decode_meta_header(meta_header)
    clean_meta = validate_request_meta(meta)
    return clean_meta, meta_bytes, sig_header


def verify_request_auth(
    key: bytes,
    headers: Mapping[str, str],
    body_bytes: bytes,
    *,
    expected_method: str = "POST",
    expected_path: str | None = None,
    now: int | None = None,
    expected_peer_id: str | None = None,
    expected_direction: str | None = None,
    expected_source_instance_id: str | None = None,
    expected_target_instance_id: str | None = None,
    expected_key_id: str | None = None,
    clock_skew_seconds: int = NONCE_WINDOW_SECONDS,
) -> tuple[dict[str, Any], bytes, str, bytes]:
    """Verify request headers, route binding, HMAC-SHA-256, and 120s window before body parsing."""
    if not isinstance(body_bytes, (bytes, bytearray)):
        raise WireAuthError("request body must be bytes")
    raw_body = bytes(body_bytes)
    meta, meta_bytes, signature = parse_request_headers(headers)

    if meta["method"] != expected_method:
        raise WireAuthError("request method mismatch")
    if expected_path is not None and meta["path"] != expected_path:
        raise WireAuthError("request path mismatch")
    if expected_peer_id is not None and meta["peer_id"] != expected_peer_id:
        raise WireAuthError("peer_id mismatch")
    if expected_direction is not None and meta["direction"] != expected_direction:
        raise WireAuthError("direction mismatch")
    if expected_source_instance_id is not None and meta["source_instance_id"] != expected_source_instance_id:
        raise WireAuthError("source_instance_id mismatch")
    if expected_target_instance_id is not None and meta["target_instance_id"] != expected_target_instance_id:
        raise WireAuthError("target_instance_id mismatch")
    if expected_key_id is not None and meta["key_id"] != expected_key_id:
        raise WireAuthError("key_id mismatch")

    expected_sig = compute_signature(key, DOMAIN_REQUEST, meta_bytes, raw_body)
    if not hmac.compare_digest(signature, expected_sig):
        raise WireAuthError("request HMAC verification failed")

    if now is not None and abs(now - meta["time"]) > clock_skew_seconds:
        raise WireAuthError("request timestamp outside allowed 120s window")

    return meta, meta_bytes, signature, raw_body


def verify_request(
    key: bytes,
    headers: Mapping[str, str],
    body_bytes: bytes,
    *,
    expected_method: str = "POST",
    expected_path: str | None = None,
    now: int | None = None,
    expected_peer_id: str | None = None,
    expected_direction: str | None = None,
    expected_source_instance_id: str | None = None,
    expected_target_instance_id: str | None = None,
    expected_key_id: str | None = None,
    clock_skew_seconds: int = NONCE_WINDOW_SECONDS,
) -> VerifiedRequest:
    """Verify request framing, HMAC signature, route binding, time window, and canonical body."""
    meta, meta_bytes, signature, raw_body = verify_request_auth(
        key,
        headers,
        body_bytes,
        expected_method=expected_method,
        expected_path=expected_path,
        now=now,
        expected_peer_id=expected_peer_id,
        expected_direction=expected_direction,
        expected_source_instance_id=expected_source_instance_id,
        expected_target_instance_id=expected_target_instance_id,
        expected_key_id=expected_key_id,
        clock_skew_seconds=clock_skew_seconds,
    )
    parsed_body = parse_canonical_json(raw_body)
    clean_body = validate_request_body_for_path(meta["path"], parsed_body)
    return VerifiedRequest(
        meta=meta,
        meta_bytes=meta_bytes,
        body=clean_body,
        body_bytes=raw_body,
        body_sha256=hashlib.sha256(raw_body).hexdigest(),
        signature=signature,
    )


def verify_response(
    key: bytes,
    expected_request_meta: Mapping[str, Any],
    expected_request_body_bytes: bytes,
    status: int,
    headers: Mapping[str, str],
    response_body_bytes: bytes,
) -> VerifiedResponse:
    """Verify a signed v1 peer-mail response against the original request."""
    clean_req_meta = validate_request_meta(expected_request_meta)
    meta_header = _header_lookup(headers, HEADER_META)
    sig_header = _header_lookup(headers, HEADER_SIGNATURE)
    if meta_header is None or sig_header is None:
        raise WireAuthError("missing Peer-Mail response authentication headers")
    if not isinstance(sig_header, str) or _SHA256_HEX_RE.fullmatch(sig_header) is None:
        raise WireAuthError("Peer-Mail-Signature must be 64 lowercase hex characters")
    res_meta, res_meta_bytes = decode_meta_header(meta_header)
    clean_res_meta = validate_response_meta(res_meta)
    raw_body = bytes(response_body_bytes)

    expected_sig = compute_signature(key, DOMAIN_RESPONSE, res_meta_bytes, raw_body)
    if not hmac.compare_digest(sig_header, expected_sig):
        raise WireAuthError("response HMAC verification failed")

    expected_request_sha256 = hashlib.sha256(bytes(expected_request_body_bytes)).hexdigest()
    for field in _REQUEST_META_KEYS:
        if clean_res_meta[field] != clean_req_meta[field]:
            raise WireAuthError(f"response metadata mismatch on {field}")
    if clean_res_meta["status"] != status:
        raise WireAuthError("response metadata status mismatch")
    if clean_res_meta["request_sha256"] != expected_request_sha256:
        raise WireAuthError("response request_sha256 mismatch")

    parsed_body = parse_canonical_json(raw_body)
    clean_body = validate_response_body_for_path(clean_req_meta["path"], status, parsed_body)
    return VerifiedResponse(
        status=status,
        meta=clean_res_meta,
        meta_bytes=res_meta_bytes,
        body=clean_body,
        body_bytes=raw_body,
        signature=sig_header,
    )
