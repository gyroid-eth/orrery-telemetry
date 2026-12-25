"""Fast, fail-open Codex lifecycle hook entry point.

The hook forwards only versioned, allowlisted lifecycle metadata to the local
Bridge socket. If the Bridge is unavailable, the same sanitized event is
appended to a private spool. Prompt text and tool input/output never cross this
boundary.
"""

from __future__ import annotations

import json
import os
import re
import socket
import stat
import sys
from pathlib import Path
from typing import Any, Mapping


CODEX_DESKTOP_ORIGINATOR = "Codex Desktop"
EVENT_NAMES = frozenset(
    {
        "SessionStart",
        "SubagentStart",
        "UserPromptSubmit",
        "PostToolUse",
        "Stop",
        "SubagentStop",
    }
)
EVENT_FIELDS = frozenset(
    {
        "schema_version",
        "session_id",
        "agent_id",
        "cwd",
        "model",
        "hook_event_name",
        "turn_id",
    }
)
MAX_EVENT_BYTES = 64 * 1024
MAX_SESSION_META_BYTES = 256 * 1024


class HookEventError(ValueError):
    """Raised for an unsupported or malformed hook payload."""


def runtime_dir_from_env(environ: Mapping[str, str] | None = None) -> Path:
    """Resolve writable state without depending on plugin-only variables."""

    env = os.environ if environ is None else environ
    explicit = (env.get("AGENTSTACK_CODEX_APP_RUNTIME_DIR") or "").strip()
    if explicit:
        return Path(explicit).expanduser()
    base = (env.get("AGENTSTACK_RUNTIME_DIR") or "").strip()
    if base:
        return Path(base).expanduser() / "codex-app"
    return Path("~/.agentstack/runtime/codex-app").expanduser()


def socket_path_from_env(environ: Mapping[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    explicit = (env.get("AGENTSTACK_CODEX_APP_SOCKET") or "").strip()
    return Path(explicit).expanduser() if explicit else runtime_dir_from_env(env) / "bridge.sock"


def spool_path_from_env(environ: Mapping[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    explicit = (env.get("AGENTSTACK_CODEX_APP_SPOOL") or "").strip()
    return Path(explicit).expanduser() if explicit else runtime_dir_from_env(env) / "hook-events.jsonl"


def project_slug(value: str) -> str:
    """Normalize a project key into its Mail signal directory slug."""
    slug = re.sub(r"[^a-z0-9]+", "-", str(value).strip().lower()).strip("-")
    return slug or "project"


def signal_project_slug(
    project_key: str,
    *,
    slug_override: str | None = None,
    canonical_project_key: str | None = None,
    agentstack_home: str | os.PathLike[str] | None = None,
) -> str:
    """Resolve the signal directory slug shared by daemon, wake, and proxy."""
    if slug_override:
        return slug_override
    target = project_key
    if canonical_project_key:
        target = canonical_project_key
    elif agentstack_home is not None:
        local_json = Path(agentstack_home).expanduser() / "connections" / "local.json"
        try:
            info = local_json.lstat()
            if stat.S_ISREG(info.st_mode):
                scope = json.loads(local_json.read_text(encoding="utf-8"))
                if isinstance(scope, dict) and scope.get("scope_mode") == "instance":
                    canonical = scope.get("canonical_project_key")
                    legacy = scope.get("legacy_project_keys") or []
                    if isinstance(canonical, str) and canonical and isinstance(legacy, list):
                        keys = {canonical, *(k for k in legacy if isinstance(k, str) and k)}
                        if project_key in keys:
                            target = canonical
        except (OSError, ValueError, json.JSONDecodeError):
            pass
    return project_slug(target)


def read_matching_signal(
    path: Path,
    *,
    agent_name: str,
    expected_project_slug: str,
    max_bytes: int = 16 * 1024,
) -> tuple[os.stat_result, dict[str, Any]] | None:
    """Return (lstat, payload) for a bounded, non-symlink signal matching owner."""
    try:
        metadata = path.lstat()
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
            return None
        if metadata.st_size > max_bytes:
            return None
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError, json.JSONDecodeError):
        return None
    if (
        not isinstance(payload, dict)
        or payload.get("agent") != agent_name
        or payload.get("project") != expected_project_slug
    ):
        return None
    return metadata, payload


def normalize_event(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Drop all non-schema hook fields and validate identity metadata."""

    event = {
        "schema_version": 1,
        "session_id": payload.get("session_id"),
        "agent_id": payload.get("agent_id"),
        "cwd": payload.get("cwd"),
        "model": payload.get("model"),
        "hook_event_name": payload.get("hook_event_name"),
        "turn_id": payload.get("turn_id"),
    }
    return validate_event(event)


def is_codex_desktop_payload(
    payload: Mapping[str, Any],
    *,
    codex_home: str | os.PathLike[str] | None = None,
) -> bool:
    """Accept only hook payloads backed by a Codex Desktop transcript."""

    session_id = payload.get("session_id")
    transcript = payload.get("transcript_path")
    if not isinstance(session_id, str) or not session_id:
        return False
    if not isinstance(transcript, str) or not transcript:
        return False
    sessions_root = (
        Path(codex_home).expanduser()
        if codex_home is not None
        else Path(os.environ.get("CODEX_HOME") or "~/.codex").expanduser()
    ) / "sessions"
    return transcript_is_codex_desktop(
        transcript,
        session_id,
        sessions_root=sessions_root,
    )


def transcript_is_codex_desktop(
    transcript_path: str | os.PathLike[str],
    session_id: str,
    *,
    sessions_root: str | os.PathLike[str],
) -> bool:
    """Verify one bounded rollout's immutable session metadata."""

    try:
        root = Path(sessions_root).expanduser().resolve(strict=True)
        path = Path(transcript_path).expanduser()
        if not path.is_absolute():
            return False
        metadata = path.lstat()
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
            return False
        resolved = path.resolve(strict=True)
        resolved.relative_to(root)
        with resolved.open("rb") as handle:
            raw = handle.readline(MAX_SESSION_META_BYTES + 1)
        if len(raw) > MAX_SESSION_META_BYTES:
            return False
        envelope = json.loads(raw)
    except (
        FileNotFoundError,
        OSError,
        ValueError,
        json.JSONDecodeError,
        UnicodeDecodeError,
    ):
        return False
    if not isinstance(envelope, dict) or envelope.get("type") != "session_meta":
        return False
    session_meta = envelope.get("payload")
    if not isinstance(session_meta, dict):
        return False
    observed_id = session_meta.get("id") or session_meta.get("session_id")
    return (
        observed_id == session_id
        and session_meta.get("originator") == CODEX_DESKTOP_ORIGINATOR
    )


def session_has_codex_desktop_transcript(
    session_id: str,
    *,
    sessions_root: str | os.PathLike[str],
    allow_compressed: bool = False,
) -> bool:
    """Return whether a durable Codex Desktop rollout exists for a session."""

    if not isinstance(session_id, str) or not session_id:
        return False
    try:
        root = Path(sessions_root).expanduser().resolve(strict=True)
    except (FileNotFoundError, OSError):
        return False
    try:
        candidates = root.rglob("rollout-*.jsonl")
        for candidate in candidates:
            if session_id not in candidate.name:
                continue
            if transcript_is_codex_desktop(
                candidate,
                session_id,
                sessions_root=root,
            ):
                return True
        if allow_compressed:
            # Codex 0.180 compresses older rollouts to .jsonl.zst. Without an
            # external zstd dependency, treat a matching regular file inside
            # sessions_root as retained so existing bindings are not retired.
            for candidate in root.rglob("rollout-*.jsonl.zst"):
                if session_id not in candidate.name:
                    continue
                try:
                    metadata = candidate.lstat()
                    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(
                        metadata.st_mode
                    ):
                        continue
                    candidate.resolve(strict=True).relative_to(root)
                    return True
                except (FileNotFoundError, OSError, ValueError):
                    continue
    except OSError:
        return False
    return False


def validate_event(event: Mapping[str, Any]) -> dict[str, Any]:
    """Validate runtime-event-v1 without importing optional dependencies."""

    if set(event) != EVENT_FIELDS or event.get("schema_version") != 1:
        raise HookEventError("invalid runtime event envelope")
    normalized = dict(event)
    _require_text(normalized, "session_id", 1024)
    _require_text(normalized, "cwd", 4096)
    if not Path(normalized["cwd"]).is_absolute():
        raise HookEventError("cwd must be absolute")
    for field in ("agent_id", "model", "turn_id"):
        if normalized[field] is not None:
            _require_text(normalized, field, 1024)
    hook_name = normalized["hook_event_name"]
    if hook_name not in EVENT_NAMES:
        raise HookEventError("unsupported hook event")
    if hook_name in {"SubagentStart", "SubagentStop"} and normalized["agent_id"] is None:
        raise HookEventError("subagent event requires agent_id")
    encoded = json.dumps(normalized, separators=(",", ":")).encode("utf-8")
    if len(encoded) > MAX_EVENT_BYTES:
        raise HookEventError("runtime event is too large")
    return normalized


def forward_event(
    event: Mapping[str, Any],
    socket_path: str | os.PathLike[str],
    *,
    timeout: float = 0.15,
) -> bool:
    """Forward one event and return whether the Bridge accepted it."""

    response = forward_event_response(event, socket_path, timeout=timeout)
    return response is not None and response.get("ok") is True


def forward_event_response(
    event: Mapping[str, Any],
    socket_path: str | os.PathLike[str],
    *,
    timeout: float = 0.15,
) -> dict[str, Any] | None:
    """Forward one event and return the Bridge's sanitized response."""

    payload = json.dumps(validate_event(event), separators=(",", ":")).encode("utf-8") + b"\n"
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(timeout)
            connection.connect(os.fspath(socket_path))
            connection.sendall(payload)
            response = _recv_line(connection, MAX_EVENT_BYTES)
    except (OSError, TimeoutError):
        return None
    try:
        decoded = json.loads(response)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    return decoded if isinstance(decoded, dict) else None


def append_spool(event: Mapping[str, Any], path: str | os.PathLike[str]) -> None:
    """Atomically append one sanitized event to a private JSONL spool."""

    payload = json.dumps(validate_event(event), separators=(",", ":")) + "\n"
    spool_path = Path(path).expanduser()
    spool_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(spool_path.parent, 0o700)
    descriptor = os.open(
        spool_path,
        os.O_APPEND | os.O_CREAT | os.O_WRONLY,
        0o600,
    )
    try:
        os.fchmod(descriptor, 0o600)
        os.write(descriptor, payload.encode("utf-8"))
    finally:
        os.close(descriptor)


def handle_payload(
    payload: Mapping[str, Any],
    *,
    socket_path: str | os.PathLike[str] | None = None,
    spool_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any] | None:
    """Sanitize and deliver a hook payload, spooling on Bridge failure."""

    event = normalize_event(payload)
    target_socket = Path(socket_path) if socket_path is not None else socket_path_from_env()
    response = forward_event_response(event, target_socket)
    if response is not None and response.get("ok") is True:
        return response
    target_spool = Path(spool_path) if spool_path is not None else spool_path_from_env()
    append_spool(event, target_spool)
    return None


def hook_output(
    event: Mapping[str, Any], response: Mapping[str, Any] | None
) -> dict[str, Any] | None:
    """Build sanitized model context for bootstrap or pending mail."""

    hook_name = event.get("hook_event_name")
    if hook_name in {"SessionStart", "SubagentStart"} and response is not None:
        if response.get("ok") is not True:
            return None
        session_id = json.dumps(event.get("session_id"), ensure_ascii=True)
        agent_id = json.dumps(event.get("agent_id"), ensure_ascii=True)
        return {
            "hookSpecificOutput": {
                "hookEventName": hook_name,
                "additionalContext": (
                    "AgentStack Codex App identity bootstrap: call "
                    f"agentstack.bootstrap with session_id={session_id} and "
                    f"agent_id={agent_id} before other agentstack tools. The "
                    "returned process binding is the only authoritative identity "
                    "for the life of the task. Do not infer identity from "
                    "AGENT_NAME, TMUX, TMUX_PANE, or pane titles. If bootstrap "
                    "fails, identity is unknown; stop coordination instead of "
                    "falling back."
                ),
            }
        }
    if hook_name not in {"PostToolUse", "UserPromptSubmit"} or response is None:
        return None
    pending = response.get("pending")
    if not isinstance(pending, dict):
        return None
    count = pending.get("count")
    agent_name = pending.get("agent_name")
    project_key = pending.get("project_key")
    if (
        not isinstance(count, int)
        or count < 1
        or not isinstance(agent_name, str)
        or not isinstance(project_key, str)
    ):
        return None
    noun = "message" if count == 1 else "messages"
    context = (
        f"AgentStack has {count} pending {noun} for {agent_name} in "
        f"{project_key}. Unless the user says otherwise, also check them "
        "with agentstack.fetch_inbox."
    )
    return {
        "hookSpecificOutput": {
            "hookEventName": hook_name,
            "additionalContext": context,
        },
        "systemMessage": f"AgentStack: {count} pending {noun} for {agent_name}.",
    }


def _drain_stdin() -> None:
    """Read and discard the rest of stdin.

    run-hook.sh pipes the payload in under `set -o pipefail`; leaving part of
    it unread kills the writer with SIGPIPE and Codex reports the hook failed
    with exit 141 (seen at the 162nd seminar while digest-paper ran: a
    PostToolUse payload carries the tool's output and can be megabytes).
    """
    try:
        while sys.stdin.buffer.read(1 << 16):
            pass
    except (OSError, ValueError):
        pass


def main() -> int:
    """Read one hook payload from stdin and fail open for the Codex task."""

    if os.environ.get("AGENTSTACK_RESERVED_IDENTITY") == "1":
        # The launcher already bound Mail for this CLI and its subagents.
        _drain_stdin()
        return 0

    try:
        raw = sys.stdin.buffer.read(MAX_EVENT_BYTES + 1)
        if len(raw) > MAX_EVENT_BYTES:
            _drain_stdin()
            return 0
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            return 0
        if not is_codex_desktop_payload(payload):
            return 0
        event = normalize_event(payload)
        response = handle_payload(
            event,
            socket_path=socket_path_from_env(),
            spool_path=spool_path_from_env(),
        )
        output = hook_output(event, response)
        if output is not None:
            sys.stdout.write(json.dumps(output, separators=(",", ":")) + "\n")
            sys.stdout.flush()
    except (HookEventError, OSError, json.JSONDecodeError, RuntimeError):
        # Lifecycle telemetry must never prevent the user's Codex turn.
        return 0
    return 0


def _recv_line(connection: socket.socket, limit: int) -> str:
    chunks = bytearray()
    while len(chunks) <= limit:
        block = connection.recv(min(4096, limit + 1 - len(chunks)))
        if not block:
            break
        chunks.extend(block)
        if b"\n" in block:
            break
    if len(chunks) > limit:
        raise OSError("Bridge response too large")
    return bytes(chunks).split(b"\n", 1)[0].decode("utf-8")


def _require_text(payload: Mapping[str, Any], field: str, maximum: int) -> None:
    value = payload.get(field)
    if not isinstance(value, str) or not value or len(value) > maximum:
        raise HookEventError(f"{field} must be a bounded non-empty string")


if __name__ == "__main__":
    raise SystemExit(main())
