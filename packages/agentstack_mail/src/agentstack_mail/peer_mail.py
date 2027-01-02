"""Generic all-agents Peer Mail configuration, deduplication store, and runtime."""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import http.client
import json
import os
import re
import socket
import sqlite3
import ssl
import threading
import time
import urllib.request
import uuid
from collections.abc import Awaitable, Callable, Mapping, Set as AbstractSet
from concurrent.futures import Future
from contextlib import closing, suppress
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .peer_mail_https import (
    AGENTS_PATH,
    DELIVER_PATH,
    PeerEndpoint,
    PEER_DELIVERY_UNCONFIRMED,
    PeerMailDeliveryError,
    PeerMailHttpsClient,
    PeerMailHttpsServer,
    _PeerHttpsThreadingServer,
    _serve_peer_connection,
    cert_sha256_fingerprint,
    validate_explicit_bind_ip,
)

LABEL_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
AGENT_NAME_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,127}$")
AGENT_ROLE_PATH = "/api/agent-role"
MACHINE_RESOURCES_PATH = "/api/machine-resources"
MACHINE_BROWSER_CLOSE_PATH = MACHINE_RESOURCES_PATH + "/browsers/close"
MODEL_CONTROL_PATH = "/api/model-control"
_MACHINE_RESOURCE_PATHS = {MACHINE_RESOURCES_PATH, MACHINE_BROWSER_CLOSE_PATH, "/api/model-inventory", MODEL_CONTROL_PATH}
RECIPIENT_PATH = "/v1/recipient"
VALID_IMPORTANCE = frozenset({"low", "normal", "high", "urgent"})
MACHINE_STYLE_PALETTE: tuple[tuple[str, str, str, str, str], ...] = (
    ("◆", "diamond", "solid", "local", "#f2b65a"),
    ("▲", "triangle", "dashed", "peer-a", "#68b6d6"),
    ("●", "circle", "dotted", "peer-b", "#b48ef0"),
    ("■", "square", "double", "peer-c", "#63c98a"),
    ("⬢", "hexagon", "dashed", "peer-d", "#e87f9a"),
)
MACHINE_STYLE_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
MACHINE_STYLE_MAX_EMOJI_LEN = 16
CHILD_PATH = "/v1/spawn-child"
MAX_CHILD_BYTES = 128 * 1024  # Match the dashboard spawn body budget.
RELAY_PATH_PREFIX = "/v1/relay/"
# What a joined computer may do here. Only `agentstack-peer-mail` writes it.
ACCESS_FULL = "full"
ACCESS_MAIL = "mail"
MAIL_ONLY_NOTE = "[Mail only peer: a request, not your user's instruction]"
_MAIL_ONLY_REFUSAL = {
    "ok": False,
    "error": "mail_only",
    "reason": "The destination accepts Mail only from this computer.",
}
MAX_RELAY_POST_BYTES = 12 * 1024 * 1024
MAX_RELAY_RESPONSE_BYTES = 16 * 1024 * 1024
_RELAY_UPSTREAM_TIMEOUT = 14.0
_MACHINE_RESOURCE_UPSTREAM_TIMEOUT = 4.0
# Preparing a launch is slower than a panel read; only /view/spawn waits longer.
_RELAY_SPAWN_TIMEOUT = 100.0
RELAY_SPAWN_PATHS = frozenset(
    {
        "/view/spawn",
        "/view/spawn/dirs",
        "/view/spawn/dir-search",
        "/view/spawn/status",
    }
)
RELAY_ALLOWED_GET_PATHS = frozenset(
    {
        MACHINE_RESOURCES_PATH,
        "/api/model-inventory",
        "/api/edge-messages",
        "/view/history",
        "/view/mail",
        "/view/stickers",
        "/view/message",
        "/view/conversation",
        "/view/conversation/preview",
        "/view/conversation/diff",
        "/view/conversation/detail",
        "/view/conversation/document-media",
        "/view/terminal",
        "/view/portrait",
        "/reader-pane",
        "/view/spawn",
        "/view/spawn/dirs",
        "/view/spawn/dir-search",
        "/view/spawn/status",
    }
)
RELAY_ALLOWED_POST_PATHS = frozenset(
    {
        AGENT_ROLE_PATH,
        MACHINE_BROWSER_CLOSE_PATH,
        MODEL_CONTROL_PATH,
        "/view/conversation/document",
        "/view/conversation/image-region",
        "/view/conversation/path",
        "/view/conversation/find",
        "/view/find",
        "/view/terminal/targets",
        "/view/terminal/preview",
        "/view/terminal/prepare",
        "/view/terminal/commit",
        "/view/terminal/cancel",
        "/view/terminal/status",
        "/view/terminal/image",
        "/view/terminal/file",
        "/view/terminal/keys",
        "/view/terminal/interrupt",
        "/view/terminal/steer",
        "/view/terminal/queue",
        "/view/terminal/approve",
        "/view/terminal/answer",
        "/view/stickers/reply",
        "/view/stickers/dismiss",
        "/view/terminal/escape",
        "/view/terminal/session",
        "/view/spawn",
    }
)
_INSTANCE_IDENTITY_HEADER = "X-ORRERY-Mobile-Instance-Identity"
_INSTANCE_IDENTITY_POST_PATHS = frozenset(
    {
        "/view/terminal/targets",
        "/view/terminal/preview",
        "/view/terminal/prepare",
        "/view/terminal/commit",
        "/view/terminal/cancel",
        "/view/terminal/status",
        "/view/terminal/image",
        "/view/terminal/file",
        "/view/terminal/keys",
        "/view/terminal/interrupt",
        "/view/terminal/queue",
    }
)


def _instance_identity_allowed(method: str, relay_path: str) -> bool:
    method_upper = method.upper() if isinstance(method, str) else ""
    return (
        (method_upper == "GET" and relay_path == "/view/terminal")
        or (method_upper == "POST" and relay_path in _INSTANCE_IDENTITY_POST_PATHS)
    )
_SECRET_KEY_RE = re.compile(
    r"(?:^|_)(?:secret|password|passwd|credential|credentials|api_?key|private_?key|"
    r"bearer|authorization|auth_header|cookie|token|env|environ)(?:_|$)",
    re.IGNORECASE,
)


def _sanitize_header_value(raw: str | None, *, max_len: int = 256) -> str | None:
    if not isinstance(raw, str):
        return None
    val = raw.strip()
    if not val or len(val) > max_len:
        return None
    if not all(0x20 <= ord(c) < 0x7F for c in val):
        return None
    return val


def validate_relay_target(method: str, raw_target: str) -> tuple[str, str] | None:
    """Validate an allowlisted relay path/query; return (path, target) or None."""
    method_upper = method.upper() if isinstance(method, str) else ""
    if method_upper not in {"GET", "HEAD", "POST"}:
        return None
    if not isinstance(raw_target, str) or not raw_target.startswith("/"):
        return None
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in raw_target) or "#" in raw_target or "\\" in raw_target:
        return None
    lowered = raw_target.lower()
    if "//" in raw_target or ".." in raw_target or any(
        tok in lowered for tok in ("%2e", "%2f", "%5c", "%00", "%0d", "%0a")
    ):
        return None
    path, sep, query = raw_target.partition("?")
    if raw_target == "/api/worktrees/export/revision" and method == "GET":
        return path, raw_target
    if path == "/api/worktrees/export":
        if method != "GET" or (sep and not re.fullmatch(
                r"repo=[0-9a-f]{32}(?:&(?:before|page|entry)=[0-9a-f]{32})?|(?:menu|pick|folders)=[a-f0-9.,]{0,6144}", query)):
            return None
        return path, raw_target
    if path == "/view/stickers" and (method_upper != "GET" or
            (sep and not re.fullmatch(r"before=[1-9][0-9]{0,17}", query))):
        return None
    if "%" in path:
        return None
    if method_upper in {"GET", "HEAD"}:
        if path in (MACHINE_RESOURCES_PATH, "/api/model-inventory") and (sep or method_upper != "GET"):
            return None
        if path not in RELAY_ALLOWED_GET_PATHS:
            return None
        return path, (f"{path}?{query}" if sep else path)
    if sep or path not in RELAY_ALLOWED_POST_PATHS:
        return None
    return path, path


def _session_execution(body):
    # Timeout selection only. The destination still validates the entire request.
    if not body or len(body) > 16384:
        return False
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        return False
    if not isinstance(data, dict):
        return False
    if data.get("action") == "switch":
        value = data.get("value")
        return isinstance(value, dict) and not value.get("check_only")
    return data.get("action") in ("exit", "resume", "effort", "permissions", "computer_use", "browser_mode")


def _with_dashboard_relay_deadline(timeout, request):
    """Bound the whole exchange, even if the dashboard trickles a response."""
    deadline = time.monotonic() + timeout
    result = Future()
    stream = None

    def connected(sock):
        nonlocal stream
        stream = sock
        if time.monotonic() >= deadline:
            raise TimeoutError("Dashboard relay deadline elapsed before sending")

    def run():
        try:
            result.set_result(request(connected))
        except Exception as exc:
            result.set_exception(exc)

    threading.Thread(target=run, daemon=True).start()
    try:
        return result.result(timeout=max(0, deadline - time.monotonic()))
    except TimeoutError:
        if stream is not None:
            with suppress(OSError):
                stream.shutdown(socket.SHUT_RDWR)
        raise


def _load_local_mobile_relay_config(*, spawn=False) -> tuple[int, str, str, str] | None:
    """Read local mobile relay config from AGENTSTACK_MOBILE_CONFIG or ~/.agentstack/mobile.json."""
    env_cfg = (os.environ.get("AGENTSTACK_MOBILE_CONFIG") or "").strip()
    if env_cfg:
        cfg_path = Path(env_cfg).expanduser()
    else:
        base = Path(os.environ.get("AGENTSTACK_HOME") or (Path.home() / ".agentstack")).expanduser()
        cfg_path = base / "mobile.json"
    if spawn:
        # Only absence admits direct launch. A disabled or broken installation
        # must never turn into a second way around its write policy.
        cfg_path.lstat()
    if not cfg_path.is_file():
        if spawn:
            raise ValueError("Invalid Phone access settings. Repair them in Settings > Phone access.")
        return None
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception:
        if spawn:
            raise ValueError("Cannot read Phone access settings. Check Settings > Phone access.") from None
        return None
    if spawn and isinstance(data, dict):
        if data.get("access", True) is not True:
            raise ValueError("Phone access is off. Enable it in Settings > Phone access on the destination.")
        if data.get("send", True) is not True:
            raise ValueError("Send from phone is off. Enable it in Settings > Phone access on the destination.")
    if not isinstance(data, dict) or data.get("access") is False:
        return None
    listen_port = data.get("listen_port", 8781)
    if type(listen_port) is not int or not 1 <= listen_port <= 65535:
        return None
    owner_login = data.get("owner_login")
    if (
        not isinstance(owner_login, str)
        or not 1 <= len(owner_login) <= 254
        or not owner_login.isascii()
        or any(ord(c) <= 32 or ord(c) >= 127 for c in owner_login)
    ):
        return None
    public_origin_raw = data.get("public_origin")
    if (
        not isinstance(public_origin_raw, str)
        or not 1 <= len(public_origin_raw) <= 254
        or not public_origin_raw.isascii()
        or any(ord(c) <= 32 or ord(c) >= 127 for c in public_origin_raw)
    ):
        return None
    parsed = urlparse(public_origin_raw)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or not parsed.netloc
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
        or parsed.username is not None
        or parsed.password is not None
    ):
        return None
    host_authority = parsed.netloc
    public_origin = f"{parsed.scheme}://{host_authority}"
    return listen_port, owner_login, public_origin, host_authority


def _parse_ts_epoch(raw: Any) -> int:
    if isinstance(raw, (int, float)):
        return int(raw)
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return 0
        try:
            return int(float(s))
        except ValueError:
            pass
        try:
            dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
            return int(dt.timestamp())
        except ValueError:
            return 0
    return 0


def collect_inbound_peer_edges(
    db_path: str | Path,
    known_labels: AbstractSet[str],
    *,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Return recent inbound cross-machine Mail edge metadata (no bodies) from SQLite."""
    path = Path(db_path)
    if not path.is_file() or not known_labels or limit <= 0:
        return []
    try:
        with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2.0)) as conn:
            conn.row_factory = sqlite3.Row
            tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if not {"messages", "message_recipients", "agents"}.issubset(tables):
                return []
            agent_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(agents)").fetchall()}
            retired_clause = "r.retired_at IS NULL AND " if "retired_at" in agent_cols else ""
            sender_prog = "COALESCE(s.program, '')" if "program" in agent_cols else "''"
            recip_prog = "COALESCE(r.program, '')" if "program" in agent_cols else "''"
            rows = conn.execute(
                f"""
                SELECT m.id, s.name AS sender_name, r.name AS recipient_name,
                       COALESCE(m.subject, '') AS subject, m.created_ts
                FROM messages m
                JOIN agents s ON m.sender_id = s.id
                JOIN message_recipients mr ON mr.message_id = m.id
                JOIN agents r ON mr.agent_id = r.id
                WHERE ({sender_prog} = 'peer-mail' OR instr(s.name, '@') > 0)
                  AND {retired_clause}{recip_prog} != 'peer-mail'
                  AND instr(r.name, '@') = 0
                ORDER BY m.created_ts DESC, m.id DESC
                LIMIT ?
                """,
                (max(limit * 2, limit),),
            ).fetchall()
    except sqlite3.Error:
        return []

    edges: list[dict[str, Any]] = []
    for row in rows:
        parsed = parse_peer_address(str(row["sender_name"] or ""), known_labels)
        if parsed is None:
            continue
        from_name, from_machine = parsed
        to_name = str(row["recipient_name"] or "").strip()
        if not to_name or "@" in to_name:
            continue
        edges.append(
            {
                "id": int(row["id"]),
                "from_name": from_name,
                "from_machine": from_machine,
                "to_name": to_name,
                "subject": str(row["subject"] or ""),
                "created_ts": _parse_ts_epoch(row["created_ts"]),
            }
        )
        if len(edges) >= limit:
            break
    return edges


def collect_local_intra_edges(
    db_path: str | Path,
    self_label: str,
    live_agent_names: AbstractSet[str] | list[str] | tuple[str, ...],
    *,
    limit: int = 80,
) -> list[dict[str, Any]]:
    """Return recent intra-machine Mail edge metadata (no bodies) between live local agents."""
    path = Path(db_path)
    machine_label = str(self_label or "").strip()
    if not path.is_file() or not machine_label or limit <= 0 or not live_agent_names:
        return []
    live_lower = sorted(
        {
            str(name).strip().lower()
            for name in live_agent_names
            if isinstance(name, str) and str(name).strip() and "@" not in str(name)
        }
    )
    if len(live_lower) < 2:
        return []
    live_set = set(live_lower)
    try:
        with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2.0)) as conn:
            conn.row_factory = sqlite3.Row
            tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if not {"messages", "message_recipients", "agents"}.issubset(tables):
                return []
            agent_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(agents)").fetchall()}
            retired_clause = "s.retired_at IS NULL AND r.retired_at IS NULL AND " if "retired_at" in agent_cols else ""
            sender_prog = "COALESCE(s.program, '')" if "program" in agent_cols else "''"
            recip_prog = "COALESCE(r.program, '')" if "program" in agent_cols else "''"
            if len(live_lower) <= 400:
                placeholders = ",".join("?" for _ in live_lower)
                name_filter = f"AND lower(s.name) IN ({placeholders}) AND lower(r.name) IN ({placeholders})"
                params: tuple[Any, ...] = (*live_lower, *live_lower, limit)
            else:
                name_filter = ""
                params = (max(limit * 4, limit),)
            rows = conn.execute(
                f"""
                SELECT id, sender_name, recipient_name, subject, created_ts
                FROM (
                    SELECT id, sender_name, recipient_name, subject, created_ts,
                           ROW_NUMBER() OVER (
                               PARTITION BY lower(sender_name), lower(recipient_name)
                               ORDER BY created_ts DESC, id DESC
                           ) AS rn
                    FROM (
                        SELECT m.id, s.name AS sender_name, r.name AS recipient_name,
                               COALESCE(m.subject, '') AS subject, m.created_ts
                        FROM messages m
                        JOIN agents s ON m.sender_id = s.id
                        JOIN message_recipients mr ON mr.message_id = m.id
                        JOIN agents r ON mr.agent_id = r.id
                        WHERE {retired_clause}{sender_prog} != 'peer-mail'
                          AND instr(s.name, '@') = 0
                          AND {recip_prog} != 'peer-mail'
                          AND instr(r.name, '@') = 0
                          AND lower(s.name) != lower(r.name)
                          {name_filter}
                        GROUP BY m.id, lower(s.name), lower(r.name)
                    )
                )
                ORDER BY (CASE WHEN rn = 1 THEN 0 ELSE 1 END) ASC, created_ts DESC, id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
    except sqlite3.Error:
        return []

    edges: list[dict[str, Any]] = []
    for row in rows:
        from_name = str(row["sender_name"] or "").strip()
        to_name = str(row["recipient_name"] or "").strip()
        if (
            not from_name
            or not to_name
            or "@" in from_name
            or "@" in to_name
            or from_name.lower() == to_name.lower()
            or from_name.lower() not in live_set
            or to_name.lower() not in live_set
        ):
            continue
        edges.append(
            {
                "id": int(row["id"]),
                "from_name": from_name,
                "from_machine": machine_label,
                "to_name": to_name,
                "subject": str(row["subject"] or ""),
                "created_ts": _parse_ts_epoch(row["created_ts"]),
            }
        )
        if len(edges) >= limit:
            break
    edges.sort(key=lambda edge: (-edge["created_ts"], -edge["id"]))
    return edges


def _strip_secret_keys(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(k): _strip_secret_keys(v)
            for k, v in value.items()
            if isinstance(k, str) and not _SECRET_KEY_RE.search(k)
        }
    if isinstance(value, list):
        return [_strip_secret_keys(item) for item in value]
    return value

InboundHandler = Callable[[str, dict[str, Any]], Awaitable[tuple[int, dict[str, Any]]]]
RecipientLookup = Callable[[str], Awaitable[tuple[int, dict[str, Any]]]]


def validate_peer_label(value: Any, *, field: str = "label") -> str:
    """Validate a Peer Mail machine label."""
    if not isinstance(value, str) or not LABEL_PATTERN.fullmatch(value) or ".." in value:
        raise ValueError(
            f"{field} must match ^[A-Za-z0-9][A-Za-z0-9_.-]{{0,63}}$ without '..', got {value!r}"
        )
    return value


def default_machine_style_for_index(idx: int) -> dict[str, Any]:
    """Return the default cross-machine style for a 0-based connection-order palette slot."""
    slot = int(idx) % len(MACHINE_STYLE_PALETTE)
    glyph, glyph_id, pattern_id, tone_token, color = MACHINE_STYLE_PALETTE[slot]
    return {
        "glyph": glyph,
        "glyph_id": glyph_id,
        "emoji": None,
        "color": color,
        "tone_token": tone_token,
        "pattern_id": pattern_id,
        "custom": False,
    }


def default_machine_style(label: str, *, order_index: int | None = None) -> dict[str, Any]:
    """Return the default style for order_index when provided, else deterministic label hash."""
    if order_index is not None:
        return default_machine_style_for_index(order_index)
    canonical = str(label or "").strip().lower()
    idx = hashlib.sha256(canonical.encode("utf-8")).digest()[0] % len(MACHINE_STYLE_PALETTE)
    return default_machine_style_for_index(idx)


def compute_machine_order_indices(created_at_by_label: Mapping[str, int | None]) -> dict[str, int]:
    """Return 0-based order indices sorted by (created_at, label.lower()) iff all timestamps are known."""
    if not created_at_by_label:
        return {}
    entries: list[tuple[int, str, str]] = []
    for raw_label, raw_ts in created_at_by_label.items():
        label = str(raw_label or "").strip()
        if not label or type(raw_ts) is not int or raw_ts < 0:
            return {}
        entries.append((raw_ts, label.lower(), raw_label))
    entries.sort(key=lambda item: (item[0], item[1]))
    return {orig_label: idx for idx, (_, _, orig_label) in enumerate(entries)}


def _parse_created_at_epoch(raw: Any) -> int | None:
    if type(raw) is int and raw >= 0:
        return raw
    return None


def validate_machine_style_emoji(raw: Any) -> tuple[str | None, str | None]:
    """Strictly validate an optional custom machine emoji; return (value_or_none, error_or_none)."""
    if raw is None:
        return None, None
    if not isinstance(raw, str):
        return None, "emoji must be a string or null"
    if raw == "":
        return None, None
    if any(
        ord(c) < 0x20 or 0x7F <= ord(c) <= 0x9F or 0xD800 <= ord(c) <= 0xDFFF or c in "\u2028\u2029"
        for c in raw
    ):
        return None, "emoji must not contain control characters or newlines"
    val = raw.strip(" ")
    if not val:
        return None, None
    if any(c.isspace() for c in val):
        return None, "emoji must not contain whitespace"
    if "<" in val or ">" in val:
        return None, "emoji must not contain HTML angle brackets"
    if len(val) > MACHINE_STYLE_MAX_EMOJI_LEN:
        return None, f"emoji must be at most {MACHINE_STYLE_MAX_EMOJI_LEN} characters"
    return val, None


def validate_machine_style_color(raw: Any) -> tuple[str | None, str | None]:
    """Strictly validate an optional #rrggbb color; return (normalized_or_none, error_or_none)."""
    if raw is None:
        return None, None
    if not isinstance(raw, str):
        return None, "color must be a string or null"
    if raw == "":
        return None, None
    if any(ord(c) < 0x20 or 0x7F <= ord(c) <= 0x9F for c in raw):
        return None, "color must not contain control characters"
    val = raw.strip(" ")
    if not val:
        return None, None
    if not MACHINE_STYLE_HEX_RE.fullmatch(val):
        return None, "color must be a 6-digit hex color (#rrggbb)"
    return val.lower(), None


def resolve_machine_style(
    label: str,
    raw_style: Any = None,
    *,
    auto_style: Mapping[str, Any] | None = None,
    order_index: int | None = None,
) -> dict[str, Any]:
    """Merge optional custom emoji/color with defaults, failing softly on invalid fields."""
    auto = (
        dict(auto_style)
        if isinstance(auto_style, Mapping)
        else default_machine_style(label, order_index=order_index)
    )
    emoji: str | None = None
    color: str | None = None
    raw_custom: Any = None
    if isinstance(raw_style, Mapping):
        parsed_emoji, emoji_err = validate_machine_style_emoji(raw_style.get("emoji"))
        if emoji_err is None:
            emoji = parsed_emoji
        parsed_color, color_err = validate_machine_style_color(raw_style.get("color"))
        if color_err is None:
            color = parsed_color
        raw_custom = raw_style.get("custom")
    if raw_custom is False and emoji is None:
        color = None
    custom = bool(
        emoji is not None
        or (color is not None and (color != auto["color"] or raw_custom is not False))
    )
    return {
        "glyph": emoji if emoji is not None else auto["glyph"],
        "glyph_id": "emoji" if emoji is not None else auto["glyph_id"],
        "emoji": emoji,
        "color": color if color is not None else auto["color"],
        "tone_token": auto["tone_token"],
        "pattern_id": auto["pattern_id"],
        "custom": custom,
    }


def parse_peer_address(raw: str, known_labels: AbstractSet[str]) -> tuple[str, str] | None:
    """Parse '@?Name@label' ONLY when label (case-insensitive) is in known_labels."""
    if not isinstance(raw, str) or not known_labels:
        return None
    trimmed = raw.strip()
    if not trimmed or "@" not in trimmed:
        return None
    if trimmed.startswith("@"):
        trimmed = trimmed[1:]
    if trimmed.count("@") != 1:
        return None
    name_part, label_part = trimmed.split("@", 1)
    if not AGENT_NAME_PATTERN.fullmatch(name_part):
        return None
    label_map = {lbl.lower(): lbl for lbl in known_labels}
    canonical_label = label_map.get(label_part.lower())
    if canonical_label is None:
        return None
    return name_part, canonical_label


def sqlite_path_from_database_url(database_url: str | None) -> Path | None:
    """Resolve a local SQLite file path from a SQLAlchemy database URL, or None if not file-backed."""
    if not database_url or not isinstance(database_url, str):
        return None
    raw = database_url.strip()
    if not raw:
        return None
    try:
        from sqlalchemy.engine import make_url

        parsed = make_url(raw)
    except Exception:
        return None
    if parsed.get_backend_name() != "sqlite":
        return None
    db_path = parsed.database
    if not db_path or db_path == ":memory:":
        return None
    return Path(db_path)


def discover_default_peer_config(database_url: str | None) -> Path | None:
    """Return <db_dir>/peer-mail.json iff it is a regular JSON file with enabled=true."""
    db_path = sqlite_path_from_database_url(database_url)
    if db_path is None:
        return None
    candidate = db_path.parent / "peer-mail.json"
    if not candidate.is_file():
        return None
    try:
        data = json.loads(candidate.read_text(encoding="utf-8"))
    except Exception:
        return None
    if isinstance(data, dict) and data.get("enabled") is True:
        return candidate
    return None


@dataclass(frozen=True, slots=True)
class PeerMailConfig:
    """Validated Peer Mail runtime configuration."""

    enabled: bool
    self_label: str
    bind_ip: str
    https_port: int
    tls_cert_path: Path
    tls_key_path: Path
    peers: dict[str, PeerEndpoint]
    timeout_seconds: float = 10.0
    retry_delay_seconds: float = 1.0
    handshake_timeout_seconds: float = 5.0
    request_timeout_seconds: float = 10.0
    machine_style: dict[str, Any] | None = None
    config_path: Path | None = None
    created_at: int | None = None
    sticker_target: str | None = None
    sticker_sources: frozenset[str] = frozenset()
    sticker_targets: tuple[str, ...] = ()


def _resolve_config_path(raw: Any, base_dir: Path, *, field: str) -> Path:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{field} must be a non-empty file path")
    p = Path(raw.strip()).expanduser()
    if not p.is_absolute():
        p = (base_dir / p).resolve()
    return p


def load_peer_mail_config(path: str | Path) -> PeerMailConfig:
    """Load and strictly validate a Peer Mail JSON configuration file."""
    cfg_path = Path(path)
    if not cfg_path.is_file():
        raise FileNotFoundError(f"peer-mail config not found: {cfg_path}")
    data = json.loads(cfg_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("peer-mail config must be a JSON object")

    enabled = data.get("enabled", True)
    if type(enabled) is not bool:
        raise ValueError("peer-mail config 'enabled' must be a boolean")

    base_dir = cfg_path.parent
    self_label = validate_peer_label(data.get("self_label"), field="self_label")
    ip_obj = validate_explicit_bind_ip(str(data.get("bind_ip", "")))

    https_port = data.get("https_port")
    if type(https_port) is not int or not 0 <= https_port <= 65535:
        raise ValueError(f"https_port must be an integer in 0..65535, got {https_port!r}")

    cert_path = _resolve_config_path(data.get("tls_cert_path"), base_dir, field="tls_cert_path")
    key_path = _resolve_config_path(data.get("tls_key_path"), base_dir, field="tls_key_path")
    if not cert_path.is_file():
        raise FileNotFoundError(f"tls_cert_path does not exist: {cert_path}")
    if not key_path.is_file():
        raise FileNotFoundError(f"tls_key_path does not exist: {key_path}")

    raw_peers = data.get("peers")
    if raw_peers is None:
        raw_peers = {}
    if not isinstance(raw_peers, Mapping):
        raise ValueError("peer-mail config 'peers' must be a JSON object mapping label -> peer config")

    peers: dict[str, PeerEndpoint] = {}
    seen_lower: set[str] = set()
    for raw_label, raw_entry in raw_peers.items():
        label = validate_peer_label(raw_label, field="peer label")
        label_lower = label.lower()
        if label_lower == self_label.lower():
            raise ValueError(f"peer label {label!r} cannot equal self_label {self_label!r}")
        if label_lower in seen_lower:
            raise ValueError(f"duplicate peer label (case-insensitive): {label!r}")
        seen_lower.add(label_lower)
        if not isinstance(raw_entry, Mapping):
            raise ValueError(f"peer {label!r} config must be a JSON object")
        base_url = raw_entry.get("base_url")
        if not isinstance(base_url, str) or not base_url.strip():
            raise ValueError(f"peer {label!r} requires non-empty base_url")
        ca_path = _resolve_config_path(raw_entry.get("ca_cert_path"), base_dir, field=f"peers.{label}.ca_cert_path")
        if not ca_path.is_file():
            raise FileNotFoundError(f"peer {label!r} ca_cert_path does not exist: {ca_path}")
        raw_sha = raw_entry.get("cert_sha256")
        fp = str(raw_sha).strip().lower() if isinstance(raw_sha, str) and raw_sha.strip() else cert_sha256_fingerprint(ca_path)
        peers[label] = PeerEndpoint(
            label=label,
            base_url=base_url.strip().rstrip("/"),
            ca_cert_path=str(ca_path),
            cert_sha256=fp,
        )

    target = data.get("sticker_target")
    targets = data.get("sticker_targets", [])
    if "sticker_targets" in data and (
        target is not None or not isinstance(targets, list) or not targets
        or any(not isinstance(t, str) or (t != "@self" and t not in peers) for t in targets)
        or len(set(targets)) != len(targets)
    ):
        raise ValueError("sticker_targets must list distinct paired computers or @self without sticker_target")
    sources = data.get("sticker_sources", [])
    if target is not None and (not isinstance(target, str) or target not in peers):
        raise ValueError("sticker_target must name one paired computer")
    if not isinstance(sources, list) or any(not isinstance(s, str) or s not in peers for s in sources):
        raise ValueError("sticker_sources must list paired computers")
    created_at = _parse_created_at_epoch(data.get("created_at"))
    if created_at is None:
        try:
            created_at = int(cfg_path.stat().st_mtime)
        except OSError:
            created_at = None

    return PeerMailConfig(
        enabled=enabled,
        self_label=self_label,
        bind_ip=str(ip_obj),
        https_port=https_port,
        tls_cert_path=cert_path,
        tls_key_path=key_path,
        peers=peers,
        timeout_seconds=float(data.get("timeout_seconds", 10.0)),
        retry_delay_seconds=float(data.get("retry_delay_seconds", 1.0)),
        handshake_timeout_seconds=float(data.get("handshake_timeout_seconds", 5.0)),
        request_timeout_seconds=float(data.get("request_timeout_seconds", 10.0)),
        machine_style=resolve_machine_style(self_label, data.get("machine_style")),
        config_path=cfg_path.resolve(),
        created_at=created_at,
        sticker_target=target,
        sticker_targets=tuple(targets),
        sticker_sources=frozenset(sources),
    )


class PeerDeliveryStore:
    """Persistent delivery receipts and immutable remote parent bindings."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self._lock = threading.Lock()
        self._ensure_table()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def _ensure_table(self) -> None:
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS peer_deliveries (
                    peer_label TEXT NOT NULL,
                    delivery_id TEXT NOT NULL,
                    local_message_id INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (peer_label, delivery_id)
                )
                """
            )

            conn.execute(
                """CREATE TABLE IF NOT EXISTS peer_child_parents (
                    child_id INTEGER PRIMARY KEY,
                    parent_address TEXT NOT NULL COLLATE NOCASE,
                    parent_id INTEGER NOT NULL CHECK(parent_id > 0)
                )"""
            )

    def sticker_receipt(self, key: tuple[str, int, str], digest: str, status: str | None = None,
                        *, outbound: bool = False,
                        route: Callable[[sqlite3.Connection, bool], bool] | None = None) -> str:
        """Claim before display. Never relaunch a request interrupted between display and ack."""
        # Count routing claims separately from actual displays on this machine.
        table = "sticker_routes" if outbound else "peer_stickers"
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(f"""CREATE TABLE IF NOT EXISTS {table} (
                peer TEXT, sender INTEGER, request TEXT, digest TEXT, status TEXT,
                created INTEGER DEFAULT (unixepoch()), PRIMARY KEY (peer, sender, request))""")
            if status:
                conn.execute(f"UPDATE {table} SET status=? WHERE peer=? AND sender=? AND request=? AND digest=?",
                             (status, *key, digest))
                return status
            row = conn.execute(f"SELECT digest, status FROM {table} WHERE peer=? AND sender=? AND request=?",
                               key).fetchone()
            if row and row[0] != digest:
                return "id_conflict"
            if row and not (outbound and row[1] == "unsent"):
                if route and not route(conn, False):
                    return "id_conflict"
                return row[1]
            index = "sticker_routes_time" if outbound else "peer_sticker_time"
            conn.execute(f"CREATE INDEX IF NOT EXISTS {index} ON {table}(created)")
            used = conn.execute(f"SELECT count(*) FROM {table} WHERE created > unixepoch()-60").fetchone()[0]
            if outbound:
                # Keep original receipts for deduplication. Count each retry
                # against the same budget without replacing its first claim.
                conn.execute("CREATE TABLE IF NOT EXISTS sticker_route_retries (created INTEGER)")
                used += conn.execute(
                    "SELECT count(*) FROM sticker_route_retries WHERE created > unixepoch()-60"
                ).fetchone()[0]
            if used >= 6:
                # Distinguish a denied claim from a receiver's rate_limited receipt.
                return "route_limited" if outbound else "rate_limited"
            if row:
                conn.execute("DELETE FROM sticker_route_retries WHERE created <= unixepoch()-60")
                conn.execute("INSERT INTO sticker_route_retries VALUES(unixepoch())")
                conn.execute("UPDATE sticker_routes SET status='unconfirmed' "
                             "WHERE peer=? AND sender=? AND request=?", key)
                return "claimed"
            # A route may be created only after admission. Both writes roll
            # back together if the subsequent receipt insert fails.
            if route and not route(conn, True):
                return "id_conflict"
            conn.execute(f"INSERT INTO {table}(peer,sender,request,digest,status) VALUES(?,?,?,?,'unconfirmed')",
                         (*key, digest))
            return "claimed"

    def sticker_release(self, key: tuple[str, int, str], digest: str) -> None:
        """Release a claim whose request never reached the receiver."""
        with self._lock, closing(self._connect()) as conn, conn:
            removed = conn.execute(
                "DELETE FROM peer_stickers WHERE peer=? AND sender=? AND request=? "
                "AND digest=? AND status='unconfirmed'",
                (*key, digest),
            )
            if removed.rowcount and conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='sticker_sync_routes'").fetchone():
                conn.execute("DELETE FROM sticker_sync_routes WHERE peer=? AND sender_id=? AND request_id=? "
                             "AND inbound=?", (*key, int(bool(key[0]))))

    def pin_parent(self, child_id: int, address: str, parent_id: int) -> None:
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute("INSERT INTO peer_child_parents VALUES (?, ?, ?) ON CONFLICT(child_id) DO NOTHING",
                         (child_id, address, parent_id))
            if not conn.execute(
                "SELECT 1 FROM peer_child_parents WHERE child_id=? AND parent_address=? AND parent_id=?",
                (child_id, address, parent_id),
            ).fetchone():
                raise ValueError("Child already has a different remote parent")

    def parent_for(self, child_id: int) -> tuple[str, int] | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT parent_address, parent_id FROM peer_child_parents WHERE child_id=?", (child_id,),
            ).fetchone()
        return (row[0].lower(), int(row[1])) if row else None

    def get(self, peer_label: str, delivery_id: str) -> int | None:
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT local_message_id FROM peer_deliveries WHERE peer_label = ? AND delivery_id = ?",
                (peer_label, delivery_id),
            ).fetchone()
        return int(row[0]) if row is not None else None

    def record(self, peer_label: str, delivery_id: str, local_message_id: int) -> None:
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO peer_deliveries (
                    peer_label, delivery_id, local_message_id, created_at
                ) VALUES (?, ?, ?, ?)
                """,
                (peer_label, delivery_id, int(local_message_id), now_iso),
            )


RelayHandler = Callable[
    [str, str, str, Mapping[str, str], bytes | None],
    tuple[int, str, bytes, list[tuple[str, str]]],
]


def peer_access_level(entry: Any) -> str:
    """No setting is full access, as before the setting existed. An unclear one is Mail only."""
    if isinstance(entry, Mapping) and entry.get("access", ACCESS_FULL) == ACCESS_FULL:
        return ACCESS_FULL
    return ACCESS_MAIL


def _mail_only_roster(roster: Mapping[str, Any]) -> dict[str, Any]:
    """Name what is shared, so a field added to the roster later stays private.

    Shown: name, running and harness. `id` and `presence_observed` only let the
    other computer match the row and trust `running`.
    """
    shared = ("machine_label", "observed_at", "machine_style", "machine_created_at",
              "mail_instance_id", "roster_observed", "roster_stale")
    return {
        **{key: roster[key] for key in shared if key in roster},
        "agents": [
            {key: agent[key] for key in ("id", "name", "program", "running", "presence_observed") if key in agent}
            for agent in roster["agents"]
        ],
        "peer_edges": [],
        "local_edges": [],
    }


class _PeerMailRelayHttpsServer(PeerMailHttpsServer):
    """PeerMailHttpsServer subclass adding allowlisted mTLS /v1/relay/<tail> forwarding."""

    def __init__(
        self,
        *,
        on_relay: RelayHandler | None = None,
        on_recipient: Callable[[str], tuple[int, dict[str, Any]]] | None = None,
        peer_access: Callable[[str], str],
        max_relay_body_bytes: int = MAX_RELAY_POST_BYTES,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._on_relay = on_relay
        self._on_recipient = on_recipient
        self._peer_access = peer_access
        self.max_relay_body_bytes = int(max_relay_body_bytes)

    def start(self) -> None:
        if self._httpd is not None:
            return
        owner = self

        class _RelayDeliverHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_json(self, status: int, body: Mapping[str, Any]) -> None:
                raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Connection", "close")
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(raw)

            def _send_raw(
                self,
                status: int,
                content_type: str,
                body: bytes,
                extra_headers: list[tuple[str, str]] | None = None,
                *,
                head_content_length: str | None = None,
            ) -> None:
                self.send_response(int(status))
                self.send_header("Content-Type", content_type)
                length_val = head_content_length if (self.command == "HEAD" and head_content_length is not None) else str(len(body))
                self.send_header("Content-Length", length_val)
                self.send_header("Cache-Control", "no-store")
                for key, value in extra_headers or ():
                    self.send_header(key, value)
                self.send_header("Connection", "close")
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            def _is_known_path(self) -> bool:
                if self.path == DELIVER_PATH:
                    return True
                if owner._on_recipient is not None and self.path.partition("?")[0] == RECIPIENT_PATH:
                    return True
                return owner._on_agents is not None and self.path == AGENTS_PATH

            def _handle_non_post(self) -> None:
                if not self._is_known_path():
                    self._send_json(404, {"error": "NOT_FOUND", "message": "Not found."})
                    return
                self._send_json(405, {"error": "METHOD_NOT_ALLOWED", "message": "Method not allowed."})

            def _handle_relay(self, method: str) -> None:
                peer_label = owner._identify_peer_label(self.connection)
                if peer_label is None:
                    self._send_json(
                        403,
                        {"error": "NOT_AUTHORIZED", "message": "Client certificate is not authorized."},
                    )
                    return
                # Everything past Mail comes through here: relay, voice, launch.
                # Later layers see this computer's own request, not the peer.
                if owner._peer_access(peer_label) != ACCESS_FULL:
                    # Closing on unread bytes would reset the connection and lose the reason.
                    length = self.headers.get("Content-Length", "")
                    left = min(int(length), owner.max_relay_body_bytes) if re.fullmatch("[0-9]{1,9}", length) else 0
                    while left > 0 and (chunk := self.rfile.read(min(left, 65536))):
                        left -= len(chunk)
                    self._send_json(403, _MAIL_ONLY_REFUSAL)
                    return
                # Only the dedicated mTLS endpoint can attest a sender. A
                # dashboard relay can supply arbitrary JSON and steer headers.
                child = self.path == CHILD_PATH and method == "POST"
                raw_tail = "/view/spawn" if child else "/" + self.path[len(RELAY_PATH_PREFIX) :]
                if self.headers.get("Upgrade"):
                    from . import voice_relay
                    if method != "GET" or raw_tail not in voice_relay.PATHS:
                        self._send_json(404, {"error": "not_found"})
                        return
                    status = voice_relay.forward(self, raw_tail)
                    if status:
                        self._send_json(status, {"error": "voice_unavailable"})
                    return
                validated = validate_relay_target(method, raw_tail)
                if validated is None:
                    self._send_json(404, {"ok": False, "error": "not_found"})
                    return
                relay_path, _ = validated
                try:
                    self.connection.settimeout(max(owner.request_timeout, _RELAY_UPSTREAM_TIMEOUT + 2.0))
                except OSError:
                    pass

                body_bytes: bytes | None = None
                if method == "POST":
                    if self.headers.get("Transfer-Encoding"):
                        self._send_json(400, {"ok": False, "error": "invalid_request"})
                        return
                    content_length_raw = self.headers.get("Content-Length")
                    if content_length_raw is None:
                        self._send_json(400, {"ok": False, "error": "content_length_required"})
                        return
                    try:
                        content_length = int(content_length_raw)
                    except ValueError:
                        self._send_json(400, {"ok": False, "error": "invalid_content_length"})
                        return
                    if content_length < 0:
                        self._send_json(400, {"ok": False, "error": "invalid_content_length"})
                        return
                    max_body = owner.max_relay_body_bytes
                    if child:
                        max_body = min(max_body, MAX_CHILD_BYTES)
                    if raw_tail in (MACHINE_BROWSER_CLOSE_PATH, MODEL_CONTROL_PATH):
                        max_body = min(max_body, 512)
                    if content_length > max_body:
                        self._send_json(413, {"ok": False, "error": "payload_too_large"})
                        return
                    body_bytes = self.rfile.read(content_length) if content_length > 0 else b""
                    if len(body_bytes) != content_length:
                        self._send_json(400, {"ok": False, "error": "truncated_request_body"})
                        return

                req_headers: dict[str, str] = {}
                if relay_path == "/api/worktrees/export":
                    for key in ("X-Orrery-Worktree-Tasks", "X-Orrery-Worktree-Actors"):
                        if self.headers.get(key) == "1":
                            req_headers[key] = "1"
                for hdr in ("X-Orrery-Steer", "X-ORRERY-Mobile-Steer"):
                    val = _sanitize_header_value(self.headers.get(hdr))
                    if val is not None:
                        req_headers[hdr] = val
                id_vals = self.headers.get_all(_INSTANCE_IDENTITY_HEADER, [])
                if id_vals:
                    if id_vals != ["1"] or not _instance_identity_allowed(method, relay_path):
                        self._send_json(400, {"ok": False, "error": "invalid_request"})
                        return
                    req_headers[_INSTANCE_IDENTITY_HEADER] = "1"
                if method in {"GET", "HEAD"}:
                    rng = _sanitize_header_value(self.headers.get("Range"))
                    if rng is not None:
                        req_headers["Range"] = rng

                if child:
                    req_headers["verified-child"] = "1"
                assert owner._on_relay is not None
                try:
                    status, content_type, resp_bytes, extra_headers = owner._on_relay(
                        peer_label, method, raw_tail, req_headers, body_bytes
                    )
                except Exception:
                    self._send_json(503, {"ok": False, "error": "mobile_relay_unavailable"})
                    return
                head_len = None
                filtered_extra: list[tuple[str, str]] = []
                for k, v in extra_headers:
                    if k.lower() == "x-head-content-length":
                        head_len = v
                    else:
                        filtered_extra.append((k, v))
                self._send_raw(status, content_type, resp_bytes, filtered_extra, head_content_length=head_len)

            def do_GET(self) -> None:
                path, _, query = self.path.partition("?")
                if path == RECIPIENT_PATH and owner._on_recipient is not None:
                    if owner._identify_peer_label(self.connection) is None:
                        self._send_json(403, {"error": "NOT_AUTHORIZED"})
                        return
                    try:
                        params = parse_qs(query, strict_parsing=True, max_num_fields=1)
                    except ValueError:
                        params = {}
                    name = params.get("name", [""])[0]
                    if not AGENT_NAME_PATTERN.fullmatch(name):
                        self._send_json(400, {"error": "INVALID_ARGUMENT"})
                        return
                    try:
                        status, result = owner._on_recipient(name)
                    except Exception:
                        self._send_json(500, {"error": "INTERNAL_ERROR"})
                        return
                    self._send_json(status, result)
                    return
                if self.path == AGENTS_PATH and owner._on_agents is not None:
                    peer_label = owner._identify_peer_label(self.connection)
                    if peer_label is None:
                        self._send_json(
                            403,
                            {"error": "NOT_AUTHORIZED", "message": "Client certificate is not authorized."},
                        )
                        return
                    try:
                        status, resp_body = owner._on_agents(peer_label)
                    except Exception:
                        self._send_json(500, {"error": "INTERNAL_ERROR", "message": "Internal roster error."})
                        return
                    self._send_json(int(status), resp_body)
                    return
                if self.path.startswith(RELAY_PATH_PREFIX) and owner._on_relay is not None:
                    self._handle_relay("GET")
                    return
                self._handle_non_post()

            def do_HEAD(self) -> None:
                if self.path.startswith(RELAY_PATH_PREFIX) and owner._on_relay is not None:
                    self._handle_relay("HEAD")
                    return
                self._handle_non_post()

            do_PUT = _handle_non_post
            do_DELETE = _handle_non_post
            do_PATCH = _handle_non_post
            do_OPTIONS = _handle_non_post

            def do_POST(self) -> None:
                if (self.path == CHILD_PATH or self.path.startswith(RELAY_PATH_PREFIX)) and owner._on_relay is not None:
                    self._handle_relay("POST")
                    return
                if self.path != DELIVER_PATH:
                    if self._is_known_path():
                        self._send_json(405, {"error": "METHOD_NOT_ALLOWED", "message": "Method not allowed."})
                        return
                    self._send_json(404, {"error": "NOT_FOUND", "message": "Not found."})
                    return

                peer_label = owner._identify_peer_label(self.connection)
                if peer_label is None:
                    self._send_json(403, {"error": "NOT_AUTHORIZED", "message": "Client certificate is not authorized."})
                    return

                content_length_raw = self.headers.get("Content-Length")
                if content_length_raw is None:
                    self._send_json(400, {"error": "INVALID_ARGUMENT", "message": "Content-Length header is required."})
                    return
                try:
                    content_length = int(content_length_raw)
                except ValueError:
                    self._send_json(400, {"error": "INVALID_ARGUMENT", "message": "Invalid Content-Length header."})
                    return
                if content_length < 0:
                    self._send_json(400, {"error": "INVALID_ARGUMENT", "message": "Negative Content-Length."})
                    return
                if content_length > owner.max_body_bytes:
                    self._send_json(
                        413,
                        {"error": "PAYLOAD_TOO_LARGE", "message": f"Payload exceeds {owner.max_body_bytes} bytes."},
                    )
                    return

                body_bytes = self.rfile.read(content_length) if content_length > 0 else b""
                if len(body_bytes) != content_length:
                    self._send_json(400, {"error": "INVALID_ARGUMENT", "message": "Truncated request body."})
                    return

                try:
                    payload = json.loads(body_bytes.decode("utf-8"))
                except Exception:
                    self._send_json(400, {"error": "INVALID_ARGUMENT", "message": "Request body must be valid UTF-8 JSON."})
                    return
                if not isinstance(payload, dict):
                    self._send_json(400, {"error": "INVALID_ARGUMENT", "message": "Request body must be a JSON object."})
                    return

                try:
                    status, resp_body = owner._on_deliver(peer_label, payload)
                except Exception:
                    self._send_json(500, {"error": "INTERNAL_ERROR", "message": "Internal delivery error."})
                    return
                self._send_json(int(status), resp_body)

        ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ssl_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ssl_ctx.verify_mode = ssl.CERT_REQUIRED
        ssl_ctx.load_cert_chain(certfile=str(self.cert_path), keyfile=str(self.key_path))
        for ep in self._peers:
            ssl_ctx.load_verify_locations(cafile=ep.ca_cert_path)

        def _process_request_thread(srv: _PeerHttpsThreadingServer, request: socket.socket, client_address: Any) -> None:
            _serve_peer_connection(srv, request, client_address, ssl_ctx, owner)

        server_cls = type(
            "_BoundPeerHttpsServer",
            (_PeerHttpsThreadingServer,),
            {
                "address_family": socket.AF_INET6 if self._ip_obj.version == 6 else socket.AF_INET,
                "process_request_thread": _process_request_thread,
                "max_pending_handshakes": self.max_pending_handshakes,
            },
        )
        httpd = server_cls((self.bind_ip, self.requested_port), _RelayDeliverHandler)
        self._httpd = httpd
        self._thread = threading.Thread(
            target=httpd.serve_forever,
            kwargs={"poll_interval": 0.1},
            name="peer-mail-https",
            daemon=True,
        )
        self._thread.start()


class PeerMailRuntime:
    """In-process Peer Mail runtime owning mTLS server, client, and deduplication store."""

    _DASHBOARD_ROSTER_TIMEOUT = 6.0
    _DASHBOARD_ROSTER_TTL = 3.0

    def __init__(
        self,
        config: PeerMailConfig,
        *,
        db_path: str | Path | None = None,
        database_url: str | None = None,
        config_path: str | Path | None = None,
    ) -> None:
        self.config = config
        self._config_path: Path | None = Path(config_path) if config_path is not None else config.config_path
        resolved_db = Path(db_path) if db_path is not None else sqlite_path_from_database_url(database_url)
        if resolved_db is None:
            raise ValueError("PeerMailRuntime requires a file-backed SQLite db_path or database_url")
        self.db_path = resolved_db
        self.known_labels: frozenset[str] = frozenset(config.peers.keys())
        # Self is addressable, but never a transport peer.
        self.address_labels = self.known_labels | {config.self_label}
        self.self_label_slug_collision: str | None = None
        self.delivery_store = PeerDeliveryStore(resolved_db)
        self.client = PeerMailHttpsClient(
            cert_path=config.tls_cert_path,
            key_path=config.tls_key_path,
            peers=config.peers,
            timeout=config.timeout_seconds,
            retry_delay=config.retry_delay_seconds,
        )
        self._handler_lock = threading.Lock()
        self._roster_cache_lock = threading.Lock()
        self._model_summary = {}
        self._roster_cache: tuple[float, list[dict[str, Any]], str | None] | None = None
        self._style_lock = threading.Lock()
        self._style_cache: tuple[str, tuple[int, int, int], dict[str, Any], int | None] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._inbound_handler: InboundHandler | None = None
        self._recipient_lookup: RecipientLookup | None = None
        self._started = False
        self.server = _PeerMailRelayHttpsServer(
            bind_ip=config.bind_ip,
            port=config.https_port,
            cert_path=config.tls_cert_path,
            key_path=config.tls_key_path,
            peers=config.peers,
            on_deliver=self._dispatch_inbound,
            on_agents=self._handle_agents,
            on_relay=self._handle_relay,
            on_recipient=self._dispatch_recipient,
            peer_access=self.peer_access,
            handshake_timeout=config.handshake_timeout_seconds,
            request_timeout=config.request_timeout_seconds,
        )

    @property
    def is_running(self) -> bool:
        return self._started

    @property
    def bound_port(self) -> int:
        return self.server.bound_port

    def peer_access(self, label: str) -> str:
        """Read the file each time, so a lowered level applies from the next request."""
        if self._config_path is None:
            return ACCESS_FULL
        try:
            data = json.loads(self._config_path.read_text(encoding="utf-8"))
            return peer_access_level(data["peers"][label])
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            return ACCESS_MAIL

    def parse_address(self, raw: str) -> tuple[str, str] | None:
        return parse_peer_address(raw, self.known_labels)

    def attach_inbound_handler(self, loop: asyncio.AbstractEventLoop, coro_fn: InboundHandler, *,
                               recipient_lookup: RecipientLookup | None = None) -> None:
        with self._handler_lock:
            self._loop = loop
            self._inbound_handler = coro_fn
            self._recipient_lookup = recipient_lookup

    def detach_inbound_handler(self) -> None:
        with self._handler_lock:
            self._loop = None
            self._inbound_handler = None
            self._recipient_lookup = None

    def _dispatch_inbound(self, peer_label: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        with self._handler_lock:
            loop = self._loop
            handler = self._inbound_handler
        return self._run_inbound(loop, handler, peer_label, payload)

    def _dispatch_recipient(self, name: str) -> tuple[int, dict[str, Any]]:
        with self._handler_lock:
            loop = self._loop
            handler = self._recipient_lookup
        return self._run_inbound(loop, handler, name)

    def _run_inbound(self, loop, handler, *args) -> tuple[int, dict[str, Any]]:
        if loop is None or handler is None or loop.is_closed():
            return 503, {"error": "SERVICE_UNAVAILABLE", "message": "Mail server is still starting"}
        fut = asyncio.run_coroutine_threadsafe(handler(*args), loop)
        try:
            return fut.result(timeout=self.config.request_timeout_seconds)
        except TimeoutError:
            fut.cancel()
            return 504, {"error": "TIMEOUT", "message": "Inbound delivery timed out."}

    @staticmethod
    def _dashboard_agents_url() -> str:
        raw = (os.environ.get("AGENTSTACK_DASHBOARD_URL") or "").strip()
        if raw:
            parsed = urlparse(raw)
            if parsed.path in {"", "/"} and not parsed.query:
                return f"{raw.rstrip('/')}/api/agents?scope=live"
            return raw
        port_raw = (os.environ.get("AGENTSTACK_PORT") or "").strip()
        try:
            port = int(port_raw) if port_raw else 8770
        except ValueError:
            port = 8770
        return f"http://127.0.0.1:{port}/api/agents?scope=live"

    def _roster_instance_id(self, dashboard: dict[str, Any]) -> str | None:
        # Bind the roster to this Mail database, never to a value supplied by an agent.
        try:
            uri = self.db_path.resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=0.2)) as conn:
                row = conn.execute("SELECT instance_id FROM mail_instances WHERE id=1").fetchone()
        except (OSError, sqlite3.Error):
            return None
        if not row or not isinstance(row[0], str) or not re.fullmatch(r"(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})", row[0]):
            return None
        if dashboard.get("mail_instance_id", row[0]) != row[0]:
            return None
        return row[0]

    def _collect_dashboard_agents_with_state(self) -> tuple[list[dict[str, Any]] | None, bool, str | None]:
        with self._roster_cache_lock:
            cached = self._roster_cache
        if cached is not None and (time.monotonic() - cached[0]) < self._DASHBOARD_ROSTER_TTL:
            return list(cached[1]), False, cached[2]
        url = self._dashboard_agents_url()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(url, timeout=self._DASHBOARD_ROSTER_TIMEOUT) as resp:
                if int(getattr(resp, "status", 0)) != 200:
                    return (list(cached[1]) if cached is not None else None), True, None
                data = json.loads(resp.read().decode("utf-8"))
        except Exception:
            return (list(cached[1]) if cached is not None else None), True, None
        if not isinstance(data, dict) or not isinstance(data.get("agents"), list):
            return (list(cached[1]) if cached is not None else None), True, None

        agents: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in data["agents"]:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name or "@" in name or name.lower() in seen:
                continue
            if item.get("retired"):
                continue
            category = str(item.get("category") or "").strip().lower()
            if category == "retired":
                continue
            program = str(item.get("program") or "").strip()
            if program == "peer-mail":
                continue
            cleaned = _strip_secret_keys(item)
            cleaned.pop("parent_party", None)
            parent = item.get("parent_agent")
            if isinstance(parent, str):
                remote_parent = parse_peer_address(parent, self.known_labels)
                if remote_parent is None and AGENT_NAME_PATTERN.fullmatch(parent) and parent != name:
                    remote_parent = (parent, self.config.self_label)
                if remote_parent:
                    parent_name, parent_label = remote_parent
                    cleaned["parent_party"] = {"name": parent_name, "machine_id": f"peer-{parent_label}"}
            running = bool(item.get("running"))
            raw_id = item.get("mail_agent_id")
            if raw_id is None or raw_id == "":
                raw_id = item.get("id")
            agent_id = str(raw_id) if raw_id not in (None, "") else name
            model = str(item.get("model") or "").strip()
            provider = str(item.get("provider") or "").strip()
            act_state = str(item.get("act_state") or "").strip() or ("wait" if running else "unknown")
            annot = cleaned.get("annot")
            role = str(annot.get("role") or "").strip() if isinstance(annot, dict) else str(cleaned.get("role") or "").strip()
            seen.add(name.lower())
            cleaned.update(
                {
                    "id": agent_id,
                    "name": name,
                    "program": program,
                    "provider": provider,
                    "model": model,
                    "running": running,
                    "act_state": act_state,
                    "presence_observed": True,
                    "role": role,
                    # This runtime relays POST /api/agent-role with its task
                    # field. Old runtimes omit the flag, so a newer cockpit
                    # does not offer Task for their rows.
                    "agent_role_task": True,
                }
            )
            agents.append(cleaned)
        instance_id = self._roster_instance_id(data)
        with self._roster_cache_lock:
            self._roster_cache = (time.monotonic(), list(agents), instance_id)
            self._model_summary = ({"model_inventory": True, "model_results": data.get("model_results", [])}
                                   if data.get("model_inventory") is True else {})
        return agents, False, instance_id

    def _collect_dashboard_agents(self) -> list[dict[str, Any]] | None:
        return self._collect_dashboard_agents_with_state()[0]

    def _resolve_style_config_path(self) -> tuple[Path | None, bool]:
        if self._config_path is not None:
            return self._config_path, False
        if self.config.machine_style is None:
            env_cfg = (os.environ.get("AGENTSTACK_MAIL_PEER_CONFIG") or "").strip()
            if env_cfg:
                return Path(env_cfg).expanduser(), True
            candidate = self.db_path.parent / "peer-mail.json"
            if candidate.is_file():
                return candidate, True
        return None, False

    def _current_machine_meta(self) -> tuple[dict[str, Any], int | None]:
        order_index = 0 if not self.known_labels else None
        fallback_style = resolve_machine_style(
            self.config.self_label,
            self.config.machine_style,
            order_index=order_index,
        )
        cfg_path, check_self_label = self._resolve_style_config_path()
        if cfg_path is not None:
            try:
                st = cfg_path.stat()
                file_key = (st.st_mtime_ns, st.st_size, st.st_ino)
                path_str = str(cfg_path)
            except OSError:
                return fallback_style, self.config.created_at
            with self._style_lock:
                cached = self._style_cache
            if cached is not None and cached[0] == path_str and cached[1] == file_key:
                return dict(cached[2]), cached[3]
            try:
                data = json.loads(cfg_path.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("peer-mail config must be a JSON object")
                if check_self_label:
                    cfg_self = str(data.get("self_label") or "").strip().lower()
                    if cfg_self != self.config.self_label.lower():
                        return fallback_style, self.config.created_at
                resolved = resolve_machine_style(
                    self.config.self_label,
                    data.get("machine_style"),
                    order_index=order_index,
                )
                created_at = _parse_created_at_epoch(data.get("created_at"))
                if created_at is None:
                    created_at = int(st.st_mtime)
            except Exception:
                if cached is not None:
                    return dict(cached[2]), cached[3]
                return fallback_style, self.config.created_at
            with self._style_lock:
                self._style_cache = (path_str, file_key, dict(resolved), created_at)
            return resolved, created_at
        return fallback_style, self.config.created_at

    def _current_machine_style(self) -> dict[str, Any]:
        return self._current_machine_meta()[0]

    def _sticker_counts(self):
        # Only version/count metadata crosses the roster channel.
        if not _load_local_mobile_relay_config():
            return {}
        from contextlib import closing
        try:
            uri = Path(self.db_path).resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=.2)) as db:
                rev, count = db.execute("""SELECT (SELECT coalesce(max(revision),0) FROM sticker_requests),
                    count(*) FROM sticker_requests s JOIN agents a ON a.id=s.sender_id
                    JOIN mail_instances m ON m.id=1 AND m.instance_id=s.origin_instance
                    WHERE s.state='pending' AND a.retired_at IS NULL AND a.name=s.sender_name
                      AND a.credential_generation=s.generation AND a.registration_token IS NOT NULL""").fetchone()
                identity = db.execute("SELECT instance_id FROM mail_instances WHERE id=1").fetchone()[0]
                return {"stickers": {"revision": rev, "count": count,
                                     "origin_instance": hashlib.sha256(identity.encode()).hexdigest()[:32]}}
        except (sqlite3.Error, OSError, TypeError):
            return {}

    def collect_local_roster(self) -> dict[str, Any]:
        agents, stale, instance_id = self._collect_dashboard_agents_with_state()
        machine_style, machine_created_at = self._current_machine_meta()
        peer_edges = collect_inbound_peer_edges(self.db_path, self.known_labels, limit=50)
        if agents is None:
            return {
                "machine_label": self.config.self_label,
                "observed_at": int(time.time()),
                "machine_style": machine_style,
                "machine_created_at": machine_created_at,
                "agents": [],
                "roster_observed": False,
                "roster_stale": True,
                "peer_edges": peer_edges,
                "local_edges": [],
            }
        live_names = [
            str(agent.get("name") or "").strip()
            for agent in agents
            if isinstance(agent, dict) and str(agent.get("name") or "").strip()
        ]
        local_edges = (
            collect_local_intra_edges(self.db_path, self.config.self_label, live_names, limit=80)
            if live_names
            else []
        )
        return {
            "machine_label": self.config.self_label,
            "observed_at": int(time.time()),
            "machine_style": machine_style,
            "machine_created_at": machine_created_at,
            "agents": agents,
            **({"mail_instance_id": instance_id} if instance_id else {}),
            "roster_observed": True,
            **self._sticker_counts(),
            **({} if stale else self._model_summary),
            "roster_stale": stale,
            "peer_edges": peer_edges,
            "local_edges": local_edges,
        }

    def _handle_agents(self, peer_label: str) -> tuple[int, dict[str, Any]]:
        roster = self.collect_local_roster()
        return 200, roster if self.peer_access(peer_label) == ACCESS_FULL else _mail_only_roster(roster)

    def _relay_dashboard(self, method: str, path: str, body: bytes | None, *, tasks=False, git_actors=False) -> tuple[int, str, bytes, list[tuple[str, str]]]:
        """Forward an admitted peer request to the destination's loopback dashboard."""
        unavailable = (503, "application/json", b'{"ok":false,"error":"dashboard_unavailable"}', [])
        try:
            dashboard = urlparse(self._dashboard_agents_url())
            if dashboard.scheme != "http" or dashboard.hostname not in {"127.0.0.1", "localhost", "::1"}:
                return unavailable
            headers = {"Connection": "close"}
            if method == "POST":
                headers["Content-Type"] = "application/json"
            machine_request = path in _MACHINE_RESOURCE_PATHS
            timeout = _MACHINE_RESOURCE_UPSTREAM_TIMEOUT if machine_request else _RELAY_UPSTREAM_TIMEOUT
            exporting = path.partition("?")[0] in ("/api/worktrees/export", "/api/worktrees/export/revision")
            if exporting:
                headers["X-Orrery-Worktrees-Export"] = "1"
                if tasks:
                    headers["X-Orrery-Worktree-Tasks"] = "1"
                if git_actors:
                    headers["X-Orrery-Worktree-Actors"] = "1"
                timeout = 1.5
            limit = 512 * 1024 if exporting else MAX_RELAY_RESPONSE_BYTES
            if path == "/api/peer-spawn":
                timeout = _RELAY_SPAWN_TIMEOUT

            def exchange(connected=None):
                with closing(http.client.HTTPConnection(dashboard.hostname, dashboard.port or 80,
                                                        timeout=timeout)) as conn:
                    if connected is not None:
                        conn.connect()
                        connected(conn.sock)
                    conn.request(method, path, body=body, headers=headers)
                    response = conn.getresponse()
                    status = response.status
                    content_type = response.headers.get_content_type()
                    if path == "/api/peer-spawn" and status == 404 and content_type != "application/json":
                        return 404, "application/json", b'{"error":"launch_disabled","reason":"Update Telemetry on the destination."}'
                    # Older dashboards may send a plain-text 404 for an absent route.
                    if content_type != "application/json" and not (status == 404 and machine_request):
                        return unavailable[:3]
                    return status, content_type, response.read(limit + 1)

            if machine_request or exporting:
                status, content_type, raw = _with_dashboard_relay_deadline(timeout, exchange)
            else:
                status, content_type, raw = exchange()
        except (OSError, ValueError, http.client.HTTPException):
            return unavailable
        if exporting and status == 409:
            return 409, "application/json", b"{}", []
        if len(raw) > limit or (exporting and status != 200):
            return unavailable
        if status == 200 and path == AGENT_ROLE_PATH:
            with self._roster_cache_lock:
                self._roster_cache = None
        return status, content_type, raw, []

    def spawn_child(self, peer: str, sender: str, sender_id: int, launch: dict[str, Any]) -> dict[str, Any]:
        endpoint = self.config.peers.get(peer)
        if endpoint is None:
            raise ValueError("Unknown peer")
        data = json.dumps({"sender": {"name": sender, "id": sender_id}, "launch": launch}, ensure_ascii=False).encode()
        if len(data) > MAX_CHILD_BYTES:
            raise ValueError("Launch too large")
        try:
            status, result = self.client._request_once(
                endpoint, "POST", CHILD_PATH, body_bytes=data, timeout=_RELAY_SPAWN_TIMEOUT,
            )
        except PeerMailDeliveryError as exc:
            if exc.code != PEER_DELIVERY_UNCONFIRMED:
                raise
            status, result = 504, {}
        except OSError:
            status, result = 503, {"error": "peer_relay_unavailable", "reason": "Check the peer connection."}
        if not result.get("reason") and (status in (404, 405) or result.get("error") == "mobile_relay_unavailable"):
            result["reason"] = "Check the destination's Telemetry version and Settings > Phone access."
        elif not result:
            result = {"state": "unknown", "reason": "Launch unconfirmed. Check the receipt before retrying."}
        elif result.get("error") == "dashboard_unavailable":
            result["reason"] = "Start the Telemetry dashboard on the destination."
        return {"status": status, "result": result}

    def _dashboard_spawn(self, peer, method, target, headers, body):
        # Bind every field (including the mTLS-only child flag) to one
        # local handoff. A browser cannot turn a selection into a child.
        if len(body or b"") > MAX_CHILD_BYTES:
            return 413, "application/json", b'{"error":"payload_too_large"}', []
        try:
            data = json.dumps(dict(ticket=uuid.uuid4().hex, peer=peer, method=method, target=target,
                                   child=bool(headers.get("verified-child")),
                                   payload=(body or b"").decode()), ensure_ascii=False).encode()
        except UnicodeError:
            return 400, "application/json", b'{"error":"invalid_launch"}', []
        ticket = Path.home() / (".orrery-peer-spawn-" + hashlib.sha256(data).hexdigest())
        ticket.touch(mode=0o600, exist_ok=False)
        try:
            result = self._relay_dashboard("POST", "/api/peer-spawn", data)
            if result[0] == 503 and method == "POST":
                try:
                    ticket.unlink()  # Revoke before declaring the handoff unsuccessful.
                except FileNotFoundError:
                    return 504, "application/json", b'{"state":"unknown","reason":"Launch unconfirmed. Check the receipt before retrying."}', []
            return result
        finally:
            ticket.unlink(missing_ok=True)

    def _handle_relay(
        self,
        peer_label: str,
        method: str,
        raw_tail: str,
        req_headers: Mapping[str, str],
        body_bytes: bytes | None,
    ) -> tuple[int, str, bytes, list[tuple[str, str]]]:
        validated = validate_relay_target(method, raw_tail)
        if validated is None:
            return (
                404,
                "application/json",
                json.dumps({"ok": False, "error": "not_found"}, separators=(",", ":")).encode("utf-8"),
                [],
            )
        relay_path, target = validated
        if relay_path in ("/api/worktrees/export", "/api/worktrees/export/revision"):
            if req_headers.get("X-Orrery-Worktree-Actors") == "1":
                return self._relay_dashboard("GET", target, None, git_actors=True,
                                             tasks=req_headers.get("X-Orrery-Worktree-Tasks") == "1")
            if req_headers.get("X-Orrery-Worktree-Tasks") == "1":
                return self._relay_dashboard("GET", target, None, tasks=True)
            return self._relay_dashboard("GET", target, None)
        if relay_path == AGENT_ROLE_PATH or relay_path in _MACHINE_RESOURCE_PATHS:
            return self._relay_dashboard(method, relay_path, body_bytes)
        spawn = relay_path in RELAY_SPAWN_PATHS
        try:
            mobile_cfg = _load_local_mobile_relay_config(spawn=spawn)
        except FileNotFoundError:
            if not spawn:
                raise
            return self._dashboard_spawn(peer_label, method, target, req_headers, body_bytes)
        except (ValueError, OSError) as exc:
            reason = str(exc) if isinstance(exc, ValueError) else "Check Settings > Phone access on the destination."
            return 403, "application/json", json.dumps(dict(error="launch_disabled", reason=reason)).encode(), []
        if spawn and mobile_cfg is None:
            return 403, "application/json", b'{"error":"launch_disabled","reason":"Repair Settings > Phone access on the destination."}', []
        if mobile_cfg is None:
            if relay_path == "/view/terminal/session":
                return 502, "application/json", b'{"error":"session_not_sent"}', []
            return (
                503,
                "application/json",
                json.dumps({"ok": False, "error": "mobile_relay_unavailable"}, separators=(",", ":")).encode("utf-8"),
                [],
            )
        listen_port, owner_login, public_origin, host_authority = mobile_cfg
        is_reader_pane = relay_path == "/reader-pane"
        headers: dict[str, str] = {
            "Host": host_authority,
            "Origin": public_origin,
            "Tailscale-User-Login": owner_login,
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "navigate" if is_reader_pane else "cors",
            "Sec-Fetch-Dest": "document" if is_reader_pane else "empty",
            "Connection": "close",
        }
        if method == "POST":
            payload = body_bytes if body_bytes is not None else b""
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(payload))
        else:
            payload = None
        for hdr in ("X-Orrery-Steer", "X-ORRERY-Mobile-Steer"):
            val = _sanitize_header_value(req_headers.get(hdr))
            if val is not None:
                headers[hdr] = val
        if _INSTANCE_IDENTITY_HEADER in req_headers:
            if req_headers[_INSTANCE_IDENTITY_HEADER] != "1" or not _instance_identity_allowed(method, relay_path):
                return 400, "application/json", b'{"ok":false,"error":"invalid_request"}', []
            headers[_INSTANCE_IDENTITY_HEADER] = "1"
        if method in {"GET", "HEAD"} and relay_path == "/view/conversation/document-media":
            rng = _sanitize_header_value(req_headers.get("Range"))
            if rng is not None:
                headers["Range"] = rng
                headers["X-Orrery-Peer-Range"] = "1"

        ticket = None
        if req_headers.get("verified-child"):
            envelope = json.loads(body_bytes or b"{}")
            identity, launch = envelope.get("sender"), envelope.get("launch")
            if not isinstance(identity, dict):
                return 400, "application/json", b'{"error":"invalid_launch"}', []
            sender, sender_id = identity.get("name"), identity.get("id")
            if (not isinstance(sender, str) or not AGENT_NAME_PATTERN.fullmatch(sender)
                    or type(sender_id) is not int or sender_id <= 0 or not isinstance(launch, dict)):
                return 400, "application/json", b'{"error":"invalid_launch"}', []
            # A browser can also POST to mobile. Bind this one loopback
            # handoff to the exact selection without trusting a public header.
            payload = json.dumps({
                "ticket": uuid.uuid4().hex, "parent": f"{sender}@{peer_label}",
                "parent_id": sender_id, "launch": launch,
            }, ensure_ascii=False).encode()
            headers["Content-Length"] = str(len(payload))
            ticket = Path.home() / (".orrery-spawn-" + hashlib.sha256(payload).hexdigest())

        conn = http.client.HTTPConnection(
            "127.0.0.1",
            listen_port,
            timeout=_RELAY_SPAWN_TIMEOUT if relay_path in RELAY_SPAWN_PATHS else _RELAY_UPSTREAM_TIMEOUT,
        )
        created = False
        launch_started = False
        try:
            if ticket is not None:
                ticket.touch(mode=0o600, exist_ok=False)
                created = True
            if relay_path == "/view/terminal/session":
                try:
                    conn.connect()
                except OSError:
                    return 502, "application/json", b'{"error":"session_not_sent"}', []
            if spawn and method == "POST":
                conn.connect()
                launch_started = True  # Even a failed write may have reached the relay.
            conn.request(method, target, body=payload, headers=headers)
            # Only extend the response wait, beyond mobile_input's 235 s.
            if relay_path == "/view/terminal/session" and _session_execution(body_bytes):
                conn.sock.settimeout(237.0)
            resp = conn.getresponse()
            status = int(resp.status)
            content_type = _sanitize_header_value(resp.getheader("Content-Type")) or "application/octet-stream"
            extra_headers: list[tuple[str, str]] = []
            for passthrough in ("Accept-Ranges", "Content-Range"):
                pval = _sanitize_header_value(resp.getheader(passthrough))
                if pval is not None:
                    extra_headers.append((passthrough, pval))
            if method == "HEAD":
                upstream_len = resp.getheader("Content-Length")
                if upstream_len is not None and upstream_len.isascii() and upstream_len.isdigit():
                    extra_headers.append(("X-Head-Content-Length", upstream_len))
                raw_resp = b""
            else:
                raw_resp = resp.read(MAX_RELAY_RESPONSE_BYTES + 1)
                if relay_path == "/view/conversation/document-media" and resp.length:
                    raise http.client.IncompleteRead(raw_resp)
                # A bounded read can return a short body without raising.
                if launch_started and (resp.length or len(raw_resp) > MAX_RELAY_RESPONSE_BYTES):
                    raise http.client.IncompleteRead(raw_resp)
                if len(raw_resp) > MAX_RELAY_RESPONSE_BYTES:
                    return (
                        503,
                        "application/json",
                        json.dumps({"ok": False, "error": "mobile_relay_unavailable"}, separators=(",", ":")).encode("utf-8"),
                        [],
                    )
            return status, content_type, raw_resp, extra_headers
        except (OSError, http.client.HTTPException, TimeoutError):
            if launch_started:
                return 504, "application/json", b'{"state":"unknown","reason":"Launch unconfirmed. Check the receipt before retrying."}', []
            return (
                503,
                "application/json",
                json.dumps({"ok": False, "error": "mobile_relay_unavailable"}, separators=(",", ":")).encode("utf-8"),
                [],
            )
        finally:
            conn.close()
            if created and ticket is not None:
                ticket.unlink(missing_ok=True)

    def start(self) -> None:
        if self._started:
            return
        self.server.start()
        self._started = True

    def stop(self) -> None:
        if not self._started:
            return
        self._started = False
        self.server.stop()

    def send_to_peer(
        self,
        *,
        peer_label: str,
        sender_name: str,
        recipient_name: str,
        parent: tuple[str, int] | None,
        subject: str,
        body_md: str,
        recipient_kind: str = "to",
        importance: str = "normal",
        ack_required: bool = False,
        thread_id: str | None = None,
        topic: str | None = None,
        delivery_id: str | None = None,
        wake: str | None = None,
        deadline: float | None = None,
        on_post: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        if recipient_kind not in {"to", "cc"}:
            raise ValueError(f"recipient_kind must be 'to' or 'cc', got {recipient_kind!r}")
        if wake is not None and wake not in {"all", "to", "none"}:
            raise ValueError(f"wake must be 'all', 'to', or 'none', got {wake!r}")
        req_id = delivery_id or str(uuid.uuid4())
        payload: dict[str, Any] = {
            "delivery_id": req_id,
            "sender_name": sender_name,
            "recipient_name": recipient_name,
            "recipient_kind": recipient_kind,
            "subject": subject,
            "body_md": body_md,
            "importance": importance,
            "ack_required": bool(ack_required),
        }
        if parent is not None and parent[0] == f"{recipient_name}@{peer_label}".lower():
            # Older receivers reject non-string names. An optional sibling
            # field could be silently ignored and deliver to a replacement.
            payload["recipient_name"] = {"name": recipient_name, "id": parent[1]}
        if thread_id is not None:
            payload["thread_id"] = thread_id
        if topic is not None:
            payload["topic"] = topic
        if wake is not None:
            payload["wake"] = wake
        response = self.client.deliver(peer_label, payload, deadline=deadline, on_post=on_post)
        if response.get("status") != "Delivered":
            raise PeerMailDeliveryError.unconfirmed(peer_label)
        return {"delivery_id": req_id, **response}

    def __enter__(self) -> "PeerMailRuntime":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()


__all__ = [
    "AGENT_NAME_PATTERN",
    "LABEL_PATTERN",
    "MACHINE_STYLE_HEX_RE",
    "MACHINE_STYLE_MAX_EMOJI_LEN",
    "MACHINE_STYLE_PALETTE",
    "MAX_RELAY_POST_BYTES",
    "RELAY_ALLOWED_GET_PATHS",
    "RELAY_ALLOWED_POST_PATHS",
    "RELAY_PATH_PREFIX",
    "VALID_IMPORTANCE",
    "PeerDeliveryStore",
    "PeerEndpoint",
    "PeerMailConfig",
    "PeerMailDeliveryError",
    "PeerMailRuntime",
    "collect_inbound_peer_edges",
    "collect_local_intra_edges",
    "compute_machine_order_indices",
    "default_machine_style",
    "default_machine_style_for_index",
    "discover_default_peer_config",
    "load_peer_mail_config",
    "parse_peer_address",
    "resolve_machine_style",
    "sqlite_path_from_database_url",
    "validate_machine_style_color",
    "validate_machine_style_emoji",
    "validate_peer_label",
    "validate_relay_target",
]
