#!/usr/bin/env python3
"""Private Claude/Codex child resume material and regenerated-home lifecycle.

The retained state contains an owner credential and is therefore deliberately
kept outside the dashboard API.  This module is shared by fresh child launches,
normal cleanup, dashboard resume, explicit purge, and expiry maintenance.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
import secrets
import fcntl
import hmac
import hashlib
import importlib.util
import json
import math
import os
import platform
from pathlib import Path
import re
import shutil
import stat
import tempfile
import runpy
import sys
import subprocess
from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
from typing import Any, Callable


SCHEMA_VERSION = 1
SAFE_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")
# The Mail proxy's agent-name rule (mcp_server._AGENT_NAME); it refuses to
# start with any other parent name.
PROXY_AGENT_NAME = re.compile(r"[A-Za-z][A-Za-z0-9-]{0,127}")
PROXY_PARENT_AGENT = re.compile(
    rf"(?:{PROXY_AGENT_NAME.pattern}|[A-Za-z][A-Za-z0-9_-]{{0,127}}@"
    r"(?!.*\.\.)[A-Za-z0-9][A-Za-z0-9_.-]{0,63})"
)
CODEX_PROGRAMS = {"codex", "codex-cli"}
CLAUDE_PROGRAMS = {"claude", "claude-code"}
HARNESS_PROGRAMS = {"dsh", "hermes"}
AGY_PROGRAMS = {"antigravity"}
MCP_PROFILES = {"inherit", "orrery-only"}
MAX_STATE_BYTES = 65536
MAX_TOKEN_BYTES = 4096
CHILD_PROXY_TOOLS = (
    "bootstrap", "fetch_inbox", "send_message", "reply_message", "send_sticker",
    "acknowledge_message", "reserve_files", "renew_reservations",
    "release_reservations", "runtime_status", "show_files", "whois",
)
# Added only for a standalone (no-parent) binding; children keep exactly
# CHILD_PROXY_TOOLS.
PARENTLESS_PROXY_TOOLS = CHILD_PROXY_TOOLS + (
    "ensure_project", "register_agent", "macro_start_session", "fetch_summary",
    "fetch_topic", "health_check", "list_contacts", "macro_contact_handshake",
    "macro_file_reservation_cycle", "mark_message_read", "request_contact",
    "respond_contact", "retire_agent", "search_messages", "set_contact_policy",
    "summarize_thread", "unretire_agent",
)
# These stay exposed to a parentless session but are not pre-approved: a Claude
# top-level is prompted for them too.  One list drives every approval surface.
PROMPTED_PARENTLESS_TOOLS = frozenset({
    "macro_contact_handshake", "search_messages", "summarize_thread",
    "retire_agent", "unretire_agent",
})
PARENTLESS_APPROVED_TOOLS = tuple(
    name for name in PARENTLESS_PROXY_TOOLS if name not in PROMPTED_PARENTLESS_TOOLS
)
CODEX_USER_HOOK_COPIES = ".orrery-user-hook-copies.json"
CODEX_PRODUCT_HOOK_STATE = ".orrery-product-hook-state.json"
CODEX_SOURCE_HOME_RECORD = ".orrery-source-home"
# Allow launch setup to reach tmux before a child can be treated as stopped.
CHILD_STARTUP_GRACE = timedelta(seconds=60)


def _provider(program: object) -> str | None:
    if isinstance(program, str):
        if program in CODEX_PROGRAMS:
            return "codex"
        if program in CLAUDE_PROGRAMS:
            return "claude"
        if program in HARNESS_PROGRAMS | AGY_PROGRAMS:
            return program
    return None


def _retained_shape(state: dict[str, Any]) -> bool:
    provider = _provider(state.get("program"))
    return (
        provider is not None
        and state.get("schema_version") == SCHEMA_VERSION
        and state.get("launch_origin") == "child"
        and state.get("provider") == provider
        and (
            provider != "codex"
            or (isinstance(state.get("codex_mcp_profile"), str)
                and state["codex_mcp_profile"] in MCP_PROFILES)
        )
    )


# What a person reads when a resume is refused for state a crash left behind.
NOT_ENDED_NORMALLY = (
    "This child did not end normally, so it was never retired. The dashboard "
    "repairs its resume state once it can confirm the child has stopped. "
    "Check for a running session if resume stays unavailable."
)
RESUME_NOT_FINISHED = (
    "A resume of this child started and did not finish. The dashboard clears "
    "this once it can confirm the child has stopped and the startup grace period "
    "has passed."
)


def require_retired(state: dict[str, Any]) -> None:
    """Refuse a child state a crash left running, saying so in plain words."""
    if state.get("retired_at") is None and state.get("resume_in_progress_at") is None:
        raise ResumeStateError("config_unrestorable", NOT_ENDED_NORMALLY)


class ResumeStateError(ValueError):
    """A stable fail-closed reason suitable for dashboard capability output."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# A request owns only its generation. Other resume requests fail closed while
# the selection is staged; a separate lock serializes dashboard jumps.
_TOOLS_CHANGE = ContextVar("child_tools_change", default="")


def tools_change_generation() -> str:
    return _TOOLS_CHANGE.get() or os.environ.get("AGENTSTACK_TOOLS_CHANGE_GENERATION", "")


@contextmanager
def owned_tools_change(generation: str):
    token = _TOOLS_CHANGE.set(generation)
    try:
        yield
    finally:
        _TOOLS_CHANGE.reset(token)


def _tools_journal(state_path: Path) -> Path:
    return state_path.with_name(f".{state_path.stem}.tools-change.json")


def _check_tools_change(state: dict, state_path: Path) -> None:
    pending = state.get("tools_change_generation")
    journal = _tools_journal(state_path)
    if os.path.lexists(journal):
        saved = json.loads(_read_private(journal, "tools change journal", 16384))
        pending = saved.get("generation") or "invalid"
    if pending and pending != tools_change_generation():
        label = pending if isinstance(pending, str) and re.fullmatch(r"[a-f0-9]{32}", pending) else "invalid"
        raise ResumeStateError("config_unrestorable", f"A tools change ({label}) is still pending; finish or roll back that generation first")


def tools_change_lock(runtime: Path, name: str):
    state, *_ = _paths(runtime, name)
    return _AgentLock(state.with_name(f".{name}.tools-change.lock"), exclusive=True)


def _tools_record_is_canonical(runtime: Path, name: str, record: Path) -> bool:
    state_path, *_ = _paths(runtime, name)
    return record.parent == state_path.parent and (record == tools_record_path(runtime, name) or
        re.fullmatch(re.escape(name) + r"\.claude-launch\.[A-Za-z0-9-]{8,128}\.json", record.name) is not None)


def _file_identity(path: Path) -> list[int] | None:
    try:
        info = path.lstat()
        return [info.st_dev, info.st_ino]
    except FileNotFoundError:
        return None


def native_approval(document):
    if document['program'] == 'dsh':
        return document.get('dsh_approval_mode', 'workspace-write')
    if document['program'] == 'hermes':
        return 'local' if document.get('child_sandbox') is False else 'inherit'
    raise ValueError('No native approval setting')


def _approval_input(runtime, state, sid):
    document = native_resume_input(runtime, state, approval_sid=sid)
    return Path(document['state_dir']) / 'input.json', document


def begin_tools_change(runtime: Path, name: str, validated: dict,
                       record: Path, candidate: dict, profile: str | None, *, adopt=False, restart=None) -> str:
    """Write intent before staging; recovery never reads generated config."""
    state_path, token_path, home, mcp, lock = _paths(runtime, name)
    if not _tools_record_is_canonical(runtime, name, record):
        raise ResumeStateError("invalid_identity", "Tools record is not canonical")
    raw_candidate = (json.dumps(candidate, separators=(",", ":"), sort_keys=True) + "\n").encode()
    if len(raw_candidate) > 4096:
        raise ResumeStateError("config_unrestorable", "The tools selection is too large")
    generation = secrets.token_hex(16)
    journal = _tools_journal(state_path)
    created = False
    try:
        with _AgentLock(lock, exclusive=True):
            if adopt:
                if any(os.path.lexists(path) for path in (
                        state_path, state_path.with_name(f".{name}.registration-pending.json"), _legacy_pending(state_path))):
                    raise ResumeStateError("identity_mismatch", "A newer managed launch has appeared")
                state = dict(validated)
                _validate_identity(state, agent_name=name)
                stored = _read_private(token_path, "standalone owner credential", MAX_TOKEN_BYTES).strip()
                if (not _retained_shape(state) or not state.get("permission_adoption")
                        or not hmac.compare_digest(stored, state.get("registration_token", "").encode())):
                    raise ResumeStateError("identity_mismatch", "The standalone owner changed")
            else:
                state = _load_state(state_path)
            if state != validated or state.get("tools_change_generation") or os.path.lexists(journal):
                raise ResumeStateError("config_unrestorable", "Child state changed before the tools change")
            old = _read_private(record, "tools selection", 4096).hex() if os.path.lexists(record) else None
            saved = {"generation": generation,
                     "identity": {key: state.get(key) for key in ("agent_id", "agent_name", "project_key", "program")},
                     "record": record.name, "old_record": old,
                     "old_profile": state.get("codex_mcp_profile"),
                     "new_profile": profile if profile is not None else state.get("codex_mcp_profile"),
                     "candidate_sha256": hashlib.sha256(raw_candidate).hexdigest(),
                     "generated": {path.name: _file_identity(path) for path in (home, mcp)},
                     "phase": "prepared"}
            if 'approval_mode' in candidate:
                mode = candidate['approval_mode']
                if mode not in ('workspace-write', 'auto-review', 'danger-full-access'):
                    raise ValueError('Invalid approval mode')
                sid = candidate['history_session_id']
                source, document = _approval_input(runtime, state, sid)
                if native_approval(document) != candidate['previous_approval']:
                    raise ValueError('Approval mode changed before restart')
                saved['approval_sid'] = sid
                saved['old_approval'] = document.get('dsh_approval_mode')
                document['dsh_approval_mode'] = mode
            if restart:
                if (state.get("standalone") is not True or state.get("parent_agent")
                        or state.get("launch_origin") != "child" or state.get("permission_adoption")):
                    raise ValueError("A managed standalone launch is required")
                sid = restart["sid"]
                choice = restart.get("choice")
                access = restart.get("access")
                if access:
                    saved["old_access"] = state.get("restart_access")
                    state["restart_access"] = dict(generation=generation, sid=sid, access=access, phase="authorized",
                        **{k: state[k] for k in ("agent_id","agent_name","project_key","program")})
                if choice and state.get("gemini_launch"):
                    plan = state["gemini_launch"]
                    saved["old_gemini"] = {k:plan[k] for k in ("model","effort") if k in plan}
                    plan.update(model=choice["model"], effort=choice["effort"])
                if state["program"] in HARNESS_PROGRAMS and (choice or access):
                    source = Path(state["harness_state_dir"]) / "input.json"
                    document = json.loads(_read_private(source, "native input", MAX_STATE_BYTES))
                    updates = {}
                    if choice:
                        updates.update(model=choice["model"], effort=choice["effort"])
                        if state["program"] == "dsh":
                            updates["model_switch"] = dict(id=secrets.token_hex(8), model=choice["model"],
                                                           **{"from":document["model"]})
                    if access:
                        key = "dsh_approval_mode" if state["program"] == "dsh" else "hermes_permission"
                        updates[key] = {"normal":"workspace-write","full":"danger-full-access",
                                        "auto-review":"auto-review"}[access]
                    if state["program"] == "hermes" and access:
                        updates["child_sandbox"] = access == "normal"
                    saved["native_keys"] = list(updates)
                    saved["old_native"] = {k:document[k] for k in updates if k in document}
                    document.update(updates)
                    if document.get("effort") is None:
                        document.pop("effort", None)
            if adopt:
                saved["adopted"] = True
            if len(json.dumps(saved).encode()) > 15000:
                raise ValueError("The restart journal would exceed its recovery limit")
            _atomic_json(journal, saved)
            created = True
            state["tools_change_generation"] = generation
            if profile is not None:
                state["codex_mcp_profile"] = profile
            _atomic_json(state_path, state)
            for path in (home, mcp):
                if saved["generated"][path.name] is not None:
                    os.replace(path, path.with_name(f".{path.name}.tools-{generation}"))
            _atomic_json(record, candidate)
            if 'old_approval' in saved or 'old_native' in saved:
                _atomic_json(source, document)
            saved["phase"] = "ready"
            _atomic_json(journal, saved)
    except Exception:
        if created:
            finish_tools_change(runtime, name, generation, commit=False)
        raise
    return generation


def defer_tools_confirmation(runtime: Path, name: str, generation: str, sid: str, identity: str) -> None:
    """Distinguish an unconfirmed live launch from a merely staged change."""
    state_path, _, _, _, lock = _paths(runtime, name)
    journal = _tools_journal(state_path)
    with _AgentLock(lock, exclusive=True):
        saved = json.loads(_read_private(journal, "tools change journal", 16384))
        if (saved.get("phase") != "ready" or saved.get("generation") != generation
                or _load_state(state_path).get("tools_change_generation") != generation):
            raise ResumeStateError("identity_mismatch", "Tools change no longer owns this child")
        saved["confirmation"] = {"sid": sid, "tmux": identity}
        _atomic_json(journal, saved)


def finish_tools_change(runtime: Path, name: str, generation: str, *, commit: bool,
                        confirmation: dict | None = None) -> None:
    """Persist the decision, then perform idempotent recovery of that decision.

    A durable commit cannot later be undone by a rollback retry. A journal left
    before the state marker, or after its removal, still owns the same identity.
    """
    state_path, _, home, mcp, lock = _paths(runtime, name)
    if not re.fullmatch(r"[a-f0-9]{32}", generation):
        raise ResumeStateError("invalid_identity", "Invalid tools change generation")
    journal = _tools_journal(state_path)
    with _AgentLock(lock, exclusive=True):
        saved = json.loads(_read_private(journal, "tools change journal", 16384))
        phase = saved.get("phase")
        if (saved.get("adopted") is True and saved.get("generation") == generation and not commit
                and phase in {"prepared", "rollback"} and not os.path.lexists(state_path)):
            journal.unlink()
            return
        state = _load_state(state_path)
        if confirmation is not None and (
                not commit or phase != "ready" or saved.get("confirmation") != confirmation
                or state.get("tools_change_generation") != generation):
            raise ResumeStateError("identity_mismatch", "Pending resume changed during confirmation")
        if (saved.get("generation") != generation or phase not in {"prepared", "ready", "rollback", "commit"}
                or state.get("tools_change_generation") not in (None, generation)
                or saved.get("identity") != {key: state.get(key) for key in ("agent_id", "agent_name", "project_key", "program")}):
            raise ResumeStateError("identity_mismatch", "Tools change generation no longer owns this child")
        record = state_path.with_name(saved["record"])
        if not _tools_record_is_canonical(runtime, name, record):
            raise ResumeStateError("invalid_identity", "Invalid tools change record")
        raw = _read_private(record, "tools selection", 4096) if os.path.lexists(record) else None
        old = bytes.fromhex(saved["old_record"]) if saved["old_record"] is not None else None
        candidate_matches = raw is not None and hashlib.sha256(raw).hexdigest() == saved["candidate_sha256"]
        if not candidate_matches and not (phase in {"prepared", "rollback"} and raw == old):
            raise ResumeStateError("identity_mismatch", "The staged tools selection has changed")
        # Once recorded, the decision is authoritative on every retry.
        if phase not in {"rollback", "commit"}:
            if commit and phase != "ready":
                raise ResumeStateError("config_unrestorable", "Tools change was not fully staged")
            phase = "commit" if commit else "rollback"
            if phase == "rollback" and (state.get("retired_at") is None or state.get("resume_in_progress_at") is not None):
                raise ResumeStateError("config_unrestorable", "Cannot roll back a child whose resume is running")
            saved["phase"] = phase
            _atomic_json(journal, saved)
        if phase == "rollback":
            if state.get("retired_at") is None or state.get("resume_in_progress_at") is not None:
                raise ResumeStateError("config_unrestorable", "Cannot roll back a child whose resume is running")
            # Validate every original before touching any generated path. An
            # absent backup can mean either not yet moved or already restored.
            for path in (home, mcp):
                backup = path.with_name(f".{path.name}.tools-{generation}")
                original = saved["generated"][path.name]
                witness = backup if os.path.lexists(backup) else path
                if original is not None and _file_identity(witness) != original:
                    raise ResumeStateError("identity_mismatch", "Original generated settings no longer match")
            if 'old_approval' in saved:
                source, document = _approval_input(runtime, state, saved['approval_sid'])
                if saved['old_approval'] is None:
                    document.pop('dsh_approval_mode', None)
                else:
                    document['dsh_approval_mode'] = saved['old_approval']
                _atomic_json(source, document)
            if old is None:
                record.unlink(missing_ok=True)
            elif raw != old:
                _atomic_bytes(record, old)
            for path in (home, mcp):
                backup = path.with_name(f".{path.name}.tools-{generation}")
                if os.path.lexists(backup):
                    _remove_exact(path)
                    os.replace(backup, path)
                elif saved["generated"][path.name] is None:
                    _remove_exact(path)
            if "old_access" in saved:
                state.pop("restart_access", None)
                if saved["old_access"]:
                    state["restart_access"] = saved["old_access"]
            if "old_gemini" in saved:
                for key in ("model", "effort"):
                    state["gemini_launch"].pop(key, None)
                state["gemini_launch"].update(saved["old_gemini"])
            if "old_native" in saved:
                source = Path(state["harness_state_dir"]) / "input.json"
                document = json.loads(_read_private(source, "native input", MAX_STATE_BYTES))
                for key in saved["native_keys"]:
                    document.pop(key, None)
                document.update(saved["old_native"])
                _atomic_json(source, document)
            if saved["old_profile"] is not None:
                state["codex_mcp_profile"] = saved["old_profile"]
        else:
            for path in (home, mcp):
                _remove_exact(path.with_name(f".{path.name}.tools-{generation}"))
            state.pop("spawn_tools", None)
            if "old_access" in saved:
                grant = state["restart_access"]
                if grant["generation"] != generation or grant["phase"] not in ("starting","bound"):
                    raise ValueError("Missing authorized launch")
                grant["phase"] = "bound"
        if phase == "rollback" and saved.get("adopted") is True:
            state_path.unlink()
        else:
            state.pop("tools_change_generation", None)
            _atomic_json(state_path, state)
        journal.unlink()

def _utc_now(now: datetime | None = None) -> datetime:
    value = now or datetime.now(timezone.utc)
    return value.astimezone(timezone.utc)


def _timestamp(value: datetime) -> str:
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_timestamp(value: object, label: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise ResumeStateError("config_unrestorable", f"{label} is missing")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ResumeStateError("config_unrestorable", f"{label} is invalid") from exc
    if parsed.tzinfo is None:
        raise ResumeStateError("config_unrestorable", f"{label} has no timezone")
    return parsed.astimezone(timezone.utc)


def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
    _atomic_bytes(path, (json.dumps(payload, separators=(",", ":"), sort_keys=True) + "\n").encode())


def _atomic_bytes(path: Path, raw: bytes, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path.parent, 0o700)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
        os.chmod(path, mode)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass



CODEX_CHILD_RULES = "orrery-child-shell-guard.rules"


def codex_child_exec_rules() -> bytes | None:
    if sys.platform == "darwin":
        return (
            'prefix_rule(pattern = [["screencapture", "/usr/sbin/screencapture", '
            '"osascript", "/usr/bin/osascript"]], decision = "forbidden", '
            'justification = "Use Cua Driver for the desktop or chrome MCP / CDP for the browser.")\n'
            'prefix_rule(pattern = [["security", "/usr/bin/security"], "find-generic-password"], '
            'decision = "forbidden", justification = "Keep model credentials out of the child shell. '
            'Use the managed launcher or auth runner.")\n'
        ).encode()
    if sys.platform == "linux" and "microsoft" in platform.release().lower():
        return (
            'prefix_rule(pattern = [["secret-tool", "/usr/bin/secret-tool"], ["lookup", "search"]], '
            'decision = "forbidden", justification = "Keep model credentials out of the child shell. '
            'Use the managed launcher or auth runner.")\n'
        ).encode()
    return None


def install_codex_child_exec_rules(
    home: Path, rules: bytes | None, inherited: Path | None = None, *, inherited_managed: bool = False
) -> None:
    directory = home / "rules"
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ValueError("the Codex child rules directory is unsafe")
    if inherited is not None and inherited.exists():
        for entry in inherited.iterdir():
            if entry.name == CODEX_CHILD_RULES:
                if inherited_managed:
                    continue
                raise ValueError("the source Codex home uses the reserved ORRERY child rule filename")
            (directory / entry.name).symlink_to(entry)
    if rules is None:
        return
    target = directory / CODEX_CHILD_RULES
    try:
        info = target.lstat()
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise ValueError("the ORRERY Codex child rule file is unsafe")
        if info.st_size == len(rules) and target.read_bytes() == rules:
            return
    _atomic_bytes(target, rules)


def _read_private(path: Path, label: str, limit: int, *, single_link: bool = False) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(path, flags)
    except FileNotFoundError as exc:
        raise ResumeStateError("credential_missing", f"{label} is missing") from exc
    except OSError as exc:
        raise ResumeStateError("credential_permission", f"{label} is unsafe") from exc
    try:
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or (single_link and info.st_nlink != 1)):
            raise ResumeStateError("credential_permission", f"{label} is unsafe")
        if stat.S_IMODE(info.st_mode) & 0o077:
            raise ResumeStateError(
                "credential_permission", f"{label} permissions must be 0600"
            )
        raw = os.read(descriptor, limit + 1)
    finally:
        os.close(descriptor)
    if len(raw) > limit:
        raise ResumeStateError("credential_missing", f"{label} is too large")
    return raw


def _load_state(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(_read_private(path, "child state", MAX_STATE_BYTES))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ResumeStateError(
            "config_unrestorable", "child state is invalid"
        ) from exc
    if not isinstance(value, dict):
        raise ResumeStateError("config_unrestorable", "child state is invalid")
    return value


def _paths(runtime_dir: Path, agent_name: str) -> tuple[Path, Path, Path, Path, Path]:
    if not SAFE_NAME.fullmatch(agent_name):
        raise ResumeStateError("invalid_identity", "child identity is unsafe")
    state_dir = runtime_dir / "child-agents"
    key = re.sub(r"[^A-Za-z0-9_.-]", "_", agent_name)
    return (
        state_dir / f"{agent_name}.json",
        runtime_dir / f"agent_token_{key}",
        state_dir / f"{agent_name}.codex-home",
        state_dir / f"{agent_name}.mcp.json",
        state_dir / f".{agent_name}.resume.lock",
    )


class _AgentLock:
    def __init__(self, path: Path, *, exclusive: bool):
        self.path = path
        self.exclusive = exclusive
        self.descriptor: int | None = None

    def __enter__(self):
        directory = None
        try:
            # Validate before creating anything; never repair existing permissions
            # or follow a replaced lock/directory into another identity's files.
            ancestor = self.path.parent
            while True:
                try:
                    info = ancestor.lstat()
                    break
                except FileNotFoundError:
                    ancestor = ancestor.parent
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) & 0o022):
                raise ResumeStateError("credential_permission", "child resume lock directory is unsafe")
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            directory = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            info = os.fstat(directory)
            if (info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o022):
                raise ResumeStateError("credential_permission", "child resume lock directory is unsafe")
            # Opening an existing private read-only lock also works with flock;
            # neither its contents nor its mode/mtime need to change.
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            try:
                self.descriptor = os.open(self.path.name, flags, dir_fd=directory)
            except FileNotFoundError:
                self.descriptor = os.open(
                    self.path.name, flags | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory
                )
            locked = os.fstat(self.descriptor)
            if (not stat.S_ISREG(locked.st_mode) or locked.st_uid != os.getuid()
                    or stat.S_IMODE(locked.st_mode) & 0o077 or locked.st_nlink != 1):
                raise ResumeStateError("credential_permission", "child resume lock is unsafe")
            fcntl.flock(
                self.descriptor, fcntl.LOCK_EX if self.exclusive else fcntl.LOCK_SH
            )
            current = os.stat(self.path.name, dir_fd=directory, follow_symlinks=False)
            current_directory = self.path.parent.lstat()
            if ((current.st_dev, current.st_ino) != (locked.st_dev, locked.st_ino)
                    or current.st_uid != os.getuid() or stat.S_IMODE(current.st_mode) & 0o077
                    or current.st_nlink != 1
                    or (current_directory.st_dev, current_directory.st_ino) != (info.st_dev, info.st_ino)
                    or current_directory.st_uid != os.getuid()
                    or stat.S_IMODE(current_directory.st_mode) & 0o022):
                raise ResumeStateError("credential_permission", "child resume lock changed during acquisition")
            return self
        except (OSError, ResumeStateError) as exc:
            if self.descriptor is not None:
                os.close(self.descriptor)
                self.descriptor = None
            if isinstance(exc, ResumeStateError):
                raise
            raise ResumeStateError("credential_permission", "child resume lock is unsafe or unavailable") from exc
        finally:
            if directory is not None:
                os.close(directory)

    def __exit__(self, *_args):
        if self.descriptor is not None:
            os.close(self.descriptor)


@lru_cache(maxsize=1)
def _scope_matcher():
    library = Path(__file__).resolve().parents[1] / "bin/lib/instance_scope.py"
    return runpy.run_path(str(library))["project_matches"]


def _same_project(saved: str, expected: str) -> bool:
    install = Path(os.environ.get('AGENTSTACK_HOME') or Path.home() / '.agentstack')
    if not os.path.lexists(install / 'connections/local.json'):
        return saved == expected
    try:
        return _scope_matcher()(saved, expected, install)
    except (OSError, ValueError):
        return False


def _validate_identity(
    state: dict[str, Any],
    *,
    agent_name: str,
    agent_id: int | None = None,
    project_key: str | None = None,
    program: str | None = None,
) -> None:
    actual_program = state.get("program")
    if (
        type(state.get("agent_id")) is not int
        or state["agent_id"] <= 0
        or state.get("agent_name") != agent_name
        or not isinstance(state.get("project_key"), str)
        or not state["project_key"]
        or not isinstance(actual_program, str)
        or _provider(actual_program) is None
        or (agent_id is not None and state["agent_id"] != agent_id)
        or (project_key is not None and not _same_project(state["project_key"], project_key))
        or (
            program is not None
            and (_provider(program) is None or _provider(program) != _provider(actual_program))
        )
    ):
        raise ResumeStateError(
            "identity_mismatch", "child state belongs to another registration"
        )


def full_access_bound(runtime: Path, state: dict, sid: str, *, native=None) -> bool:
    """Match the first self receipt of an explicit standalone launch, never a later session."""
    if "restart_access" in state:
        # A later decision supersedes the immutable initial receipt, including on downgrade.
        grant = state["restart_access"]
        pending = state.get("tools_change_generation")
        return bool(isinstance(grant, dict) and grant.get("access") == "full"
                    and state.get("standalone") is True and not state.get("parent_agent")
                    and state.get("launch_origin") == "child" and not state.get("permission_adoption")
                    and state.get("resume_mode") != "conversation_only"
                    and sid and grant.get("sid") == sid
                    and re.fullmatch("[0-9a-f]{32}", str(grant.get("generation")))
                    and (grant.get("phase") == "bound" or
                         grant.get("phase") in ("authorized","starting") and pending == grant["generation"]
                         and pending == tools_change_generation())
                    and all(state.get(k) and grant.get(k) == state[k]
                            for k in ("agent_name", "agent_id", "program", "project_key"))
                    and (state["program"] not in HARNESS_PROGRAMS or native
                         and native.get("resume_session_id") == sid
                         and native.get("backend_id") == state.get("harness_backend")
                         and native.get("state_dir") == state.get("harness_state_dir")
                         and native.get("dsh_approval_mode" if state["program"] == "dsh" else "hermes_permission")
                         == "danger-full-access"))
    saved = state.get("full_access")
    if (state.get("permission_adoption") or state.get("resume_mode") == "conversation_only"
            or not isinstance(saved, dict) or state.get("launch_origin") != "child"
            or state.get("standalone") is not True or state.get("parent_agent")
            or not isinstance(sid, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,255}", sid)
            or any(not state.get(k) or saved.get(k) != state[k]
                   for k in ("agent_name", "agent_id", "program", "project_key"))):
        return False
    generation = saved.get("generation")
    if not isinstance(generation, str) or not re.fullmatch(r"[0-9a-f]{32}", generation):
        return False
    folder = runtime / "child-agents"
    program = state["program"]
    if program in HARNESS_PROGRAMS:
        folder = folder / (state["agent_name"] + ".harness") / generation
        if (not native or native.get("state_dir") != str(folder)
                or native.get("resume_session_id") != sid
                or native.get("backend_id") != state.get("harness_backend")
                or native.get("dsh_approval_mode" if program == "dsh" else "hermes_permission")
                != "danger-full-access"):
            return False
        proof = folder / "full-access.sid"
    else:
        if program in CODEX_PROGRAMS and state.get("codex_standalone") is not True:
            return False
        proof = folder / f"full-access-{generation}.sid"
    try:
        return _read_private(proof, "initial conversation", 256, single_link=True) == sid.encode()
    except (OSError, ResumeStateError):
        return False


def _record_pane_launch(state, marker):
    state["pane_launch"] = dict(
        schema_version=1, launch_id=marker, binding_conflicted=False,
        **{key: state[key] for key in ("agent_id", "agent_name", "program", "project_key")},
    )


def prepare_active_state(
    runtime_dir: Path, agent_name: str, *, project_key: str, mcp_profile: str = "inherit",
    program: str | None = None, generation: str | None = None, parent_agent: str | None = None,
    codex_standalone: bool = False, gemini_launch: dict | None = None,
    standalone: bool | None = None, full_access: bool = False,
) -> dict[str, Any]:
    """Mark the child active. ``parent_agent`` records the launcher's parent
    (``""`` for a standalone launch clears it; ``None`` leaves it as is) so a
    later resume can hand it to the Mail proxy again."""
    state_path, token_path, _home, _mcp, lock_path = _paths(runtime_dir, agent_name)
    if mcp_profile not in MCP_PROFILES:
        raise ResumeStateError("config_unrestorable", "invalid Codex MCP profile")
    if parent_agent and not PROXY_PARENT_AGENT.fullmatch(parent_agent):
        raise ResumeStateError("invalid_identity", "The parent name cannot be given to the Mail proxy")
    with _AgentLock(lock_path, exclusive=True):
        if _legacy_pending(state_path).exists() or _legacy_pending(state_path).is_symlink():
            raise ResumeStateError("config_unrestorable", "Legacy child migration is still pending")
        pending = state_path.with_name(f".{agent_name}.registration-pending.json")
        if generation is not None or pending.exists() or pending.is_symlink():
            if not _registration_matches(pending, generation):
                raise ResumeStateError("identity_mismatch", "Child registration attempt has changed")
        state = _load_state(state_path)
        _check_tools_change(state, state_path)
        _validate_identity(state, agent_name=agent_name, project_key=project_key, program=program)
        state_token = state.get("registration_token")
        try:
            canonical = _read_private(
                token_path, "canonical child credential", MAX_TOKEN_BYTES
            ).decode("utf-8").strip()
        except UnicodeDecodeError as exc:
            raise ResumeStateError(
                "credential_missing", "canonical child credential is invalid"
            ) from exc
        if (
            not isinstance(state_token, str)
            or not state_token
            or len(state_token) > MAX_TOKEN_BYTES
            or not canonical
            or not hmac.compare_digest(
                canonical.encode("utf-8"), state_token.encode("utf-8")
            )
        ):
            raise ResumeStateError(
                "identity_mismatch",
                "child state and credential are from different registrations",
            )
        state.update(
            schema_version=SCHEMA_VERSION,
            launch_origin="child",
            provider=_provider(state["program"]),
            retired_at=None,
            resume_expires_at=None,
        )
        if state["provider"] == "codex":
            state["codex_mcp_profile"] = mcp_profile
            state["codex_standalone"] = codex_standalone
        else:
            state.pop("codex_mcp_profile", None)
        state.pop("resume_in_progress_at", None)
        if parent_agent:
            state["parent_agent"] = parent_agent
        elif parent_agent is not None:
            state.pop("parent_agent", None)
        # Only the launcher's explicit flag may widen a later resume.  An empty
        # parent name is not enough: spawn prints "" for a parent the proxy
        # rejects too, so inferring there would make a resume look standalone.
        if standalone is not None:
            state["standalone"] = bool(standalone)
        if generation is not None:
            state.pop("restart_access", None)
            state.pop("full_access", None)
        if state["program"] in CLAUDE_PROGRAMS or (generation and state["program"] in AGY_PROGRAMS | HARNESS_PROGRAMS):
            _record_pane_launch(state, generation or secrets.token_hex(16))
        if full_access:
            if not generation or standalone is not True or state.get("parent_agent"):
                raise ResumeStateError("identity_mismatch", "Full access requires a new standalone launch")
            state["full_access"] = dict(generation=generation, **{
                k: state[k] for k in ("agent_name", "agent_id", "program", "project_key")})
        if gemini_launch is not None:
            if state["provider"] != "antigravity":
                raise ResumeStateError("identity_mismatch", "Invalid Antigravity launch state")
            state["gemini_launch"] = gemini_launch
        _atomic_json(state_path, state)
        tombstone = runtime_dir / "child-resume-tombstones" / f"{state['agent_id']}.json"
        tombstone.unlink(missing_ok=True)
        return state



def _legacy_pending(state_path: Path) -> Path:
    return state_path.with_name(f".{state_path.stem}.legacy-migration.json")


def inspect_legacy_claude(
    runtime_dir: Path, agent_name: str, *, agent_id: int, project_key: str, program: str,
) -> dict[str, Any] | None:
    """Recognize only the old three-field Claude state, without writing a lock/file."""
    state_path, token_path, _home, mcp_path, _lock = _paths(runtime_dir, agent_name)
    raw = _read_private(state_path, "child state", MAX_STATE_BYTES)
    try:
        state = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ResumeStateError("config_unrestorable", "child state is invalid") from exc
    if not isinstance(state, dict) or set(state) != {"agent_name", "project_key", "registration_token"}:
        return None
    if (type(agent_id) is not int or agent_id <= 0 or _provider(program) != "claude"
            or state["agent_name"] != agent_name or not _same_project(state["project_key"], project_key)):
        raise ResumeStateError("identity_mismatch", "Legacy child identity does not match the registration")
    tombstone = runtime_dir / "child-resume-tombstones" / f"{agent_id}.json"
    if tombstone.exists() or tombstone.is_symlink():
        raise ResumeStateError("credential_missing", "Legacy child resume material was purged")
    pending = state_path.with_name(f".{agent_name}.registration-pending.json")
    if any(path.exists() or path.is_symlink() for path in (pending, _legacy_pending(state_path))):
        raise ResumeStateError("config_unrestorable", "Child registration or migration is still pending")
    token = state["registration_token"]
    try:
        canonical = _read_private(token_path, "canonical child credential", MAX_TOKEN_BYTES).decode("utf-8").strip()
    except UnicodeDecodeError as exc:
        raise ResumeStateError("credential_missing", "canonical child credential is invalid") from exc
    if not isinstance(token, str) or not token or len(token.encode()) > MAX_TOKEN_BYTES or not canonical:
        raise ResumeStateError("credential_missing", "Legacy child credential is unavailable")
    if not hmac.compare_digest(token.encode(), canonical.encode()):
        raise ResumeStateError("identity_mismatch", "Legacy child credential and state disagree")
    if mcp_path.exists() or mcp_path.is_symlink():
        _read_private(mcp_path, "legacy child MCP config", MAX_STATE_BYTES)
    return {**state, "_legacy_sha256": hashlib.sha256(raw).hexdigest()}


def begin_legacy_claude_migration(
    runtime_dir: Path, agent_name: str, *, registration: dict[str, Any],
    legacy: dict[str, Any], generation: str, retention_days: int, now: datetime | None = None,
) -> dict[str, Any]:
    """After remote owner authentication, snapshot and claim this legacy resume."""
    state_path, token_path, _home, mcp_path, lock_path = _paths(runtime_dir, agent_name)
    _validate_identity(registration, agent_name=agent_name, program="claude-code")
    if type(retention_days) is not int or retention_days <= 0:
        raise ResumeStateError("retention_expired", "Legacy child retention is disabled")
    if not re.fullmatch(r"[0-9a-f]{32}", generation):
        raise ResumeStateError("invalid_identity", "Invalid legacy migration generation")
    current = _utc_now(now)
    expires = current + timedelta(days=retention_days)
    with _AgentLock(lock_path, exclusive=True):
        checked = inspect_legacy_claude(runtime_dir, agent_name, agent_id=registration["agent_id"],
                                      project_key=registration["project_key"], program=registration["program"])
        if checked is None or checked != legacy:
            raise ResumeStateError("identity_mismatch", "Legacy child material changed during authentication")
        originals = {}
        for label, path in (("state", state_path), ("mcp", mcp_path)):
            originals[label] = None
            if path.exists() or path.is_symlink():
                raw = _read_private(path, label, MAX_STATE_BYTES)
                info = path.stat()
                originals[label] = {"raw": raw.hex(), "mode": stat.S_IMODE(info.st_mode),
                                    "mtime_ns": info.st_mtime_ns}
        identity = {key: registration[key] for key in ("agent_id", "agent_name", "project_key", "program", "project_id")}
        snapshot = {"generation": generation, "registration": identity,
                    "registration_token": checked["registration_token"], "originals": originals}
        pending = _legacy_pending(state_path)
        state = {**identity, "registration_token": checked["registration_token"],
                 "schema_version": SCHEMA_VERSION, "launch_origin": "child", "provider": "claude",
                 "retired_at": _timestamp(current), "resume_expires_at": _timestamp(expires),
                 "resume_in_progress_at": _timestamp(current), "legacy_migration_generation": generation}
        _record_pane_launch(state, generation)
        if len(json.dumps(state).encode()) > MAX_STATE_BYTES:
            raise ResumeStateError("config_unrestorable", "Migrated child state is too large")
        _atomic_json(pending, snapshot)
        try:
            _atomic_json(state_path, state)
        except Exception:
            _finish_legacy_claude_unlocked(runtime_dir, agent_name, generation=generation, rollback=True)
            raise
        return state


def _finish_legacy_claude_unlocked(runtime_dir: Path, agent_name: str, *, generation: str, rollback: bool,
                                   before_finish: Callable[[], None] | None = None) -> bool:
    state_path, token_path, _home, mcp_path, _lock = _paths(runtime_dir, agent_name)
    pending = _legacy_pending(state_path)
    if not pending.exists() and not pending.is_symlink():
        return False
    snapshot = json.loads(_read_private(pending, "legacy migration undo record", MAX_STATE_BYTES * 6))
    if snapshot.get("generation") != generation:
        return False
    registration = snapshot["registration"]
    _validate_identity(registration, agent_name=agent_name, program="claude-code")
    tombstone = runtime_dir / "child-resume-tombstones" / f"{registration['agent_id']}.json"
    registration_pending = state_path.with_name(f".{agent_name}.registration-pending.json")
    if any(path.exists() or path.is_symlink() for path in (tombstone, registration_pending)):
        return False
    raw = _read_private(state_path, "child state", MAX_STATE_BYTES)
    state = json.loads(raw)
    original = snapshot["originals"]["state"]
    if state.get("legacy_migration_generation") != generation and raw.hex() != original["raw"]:
        return False
    canonical = _read_private(token_path, "canonical child credential", MAX_TOKEN_BYTES).decode("utf-8").strip()
    if not hmac.compare_digest(canonical.encode(), snapshot["registration_token"].encode()):
        return False
    # Keep the claim locked while compensating remote Mail, before allowing a retry.
    if before_finish is not None:
        before_finish()
    if rollback:
        for label, path in (("state", state_path), ("mcp", mcp_path)):
            saved = snapshot["originals"][label]
            if saved is None:
                _remove_exact(path)
            else:
                _atomic_bytes(path, bytes.fromhex(saved["raw"]), saved["mode"])
                os.utime(path, ns=(path.stat().st_atime_ns, saved["mtime_ns"]))
    else:
        if state.get("legacy_migration_generation") != generation:
            return False
        state.pop("legacy_migration_generation")
        _atomic_json(state_path, state)
    pending.unlink()
    return True


def finish_legacy_claude_migration(runtime_dir: Path, agent_name: str, *, generation: str, rollback: bool,
                                  before_finish: Callable[[], None] | None = None) -> bool:
    """Touch only this migration's material; a purge or newer generation wins."""
    *_unused, lock_path = _paths(runtime_dir, agent_name)
    with _AgentLock(lock_path, exclusive=True):
        return _finish_legacy_claude_unlocked(runtime_dir, agent_name, generation=generation, rollback=rollback,
                                              before_finish=before_finish)

def stage_registration(
    runtime_dir: Path, agent_name: str, *, project_key: str, program: str, generation: str,
    source: Path | None = None, binding: Path | None = None, legacy_agent_id: int | None = None,
) -> Path:
    """Validate a preregistration before changing files; retain a private undo record.

    ``legacy_agent_id`` names the owner ORRERY Mail confirmed for a Claude child
    that still has the three-field state of an earlier version. Only then is
    that state accepted, and it is rewritten with the confirmed identity; the
    undo record keeps the original bytes, so a failed start restores them.
    """
    state_path, token_path, _home, _mcp, lock_path = _paths(runtime_dir, agent_name)
    pending = state_path.with_name(f".{agent_name}.registration-pending.json")
    if not re.fullmatch(r"[0-9a-f]{32}", generation):
        raise ResumeStateError("invalid_identity", "Invalid child registration generation")
    with _AgentLock(lock_path, exclusive=True):
        if any(path.exists() or path.is_symlink() for path in (pending, _legacy_pending(state_path))):
            raise ResumeStateError("config_unrestorable", "A child registration change is already pending")
        if _provider(program) is None or (source is not None and binding is None):
            raise ResumeStateError("identity_mismatch", "Formal child registration metadata is required")
        if legacy_agent_id is not None:
            if source is not None:
                raise ResumeStateError("identity_mismatch", "A legacy child is launched from its own state")
            legacy = inspect_legacy_claude(runtime_dir, agent_name, agent_id=legacy_agent_id,
                                           project_key=project_key, program=program)
            if legacy is None:
                raise ResumeStateError("identity_mismatch", "Child state is not the legacy Claude shape")
            state = {"agent_id": legacy_agent_id, "agent_name": agent_name, "project_key": project_key,
                     "program": program, "registration_token": legacy["registration_token"]}
        else:
            state = _load_state(binding if source is not None and binding is not None else state_path)
        _validate_identity(state, agent_name=agent_name, project_key=project_key, program=program)
        if source is not None:
            token = _read_private(source, "token handoff", MAX_TOKEN_BYTES).decode("utf-8").strip()
            state = {key: state[key] for key in ("agent_id", "agent_name", "project_key", "program")}
            state["registration_token"] = token
        else:
            token = state.get("registration_token")
            if token_path.exists() or token_path.is_symlink():
                canonical = _read_private(token_path, "canonical credential", MAX_TOKEN_BYTES).decode("utf-8").strip()
                if not isinstance(token, str) or not hmac.compare_digest(canonical.encode(), token.encode()):
                    raise ResumeStateError("identity_mismatch", "Child credential and state disagree")
        if not isinstance(token, str) or not token or len(token.encode()) > MAX_TOKEN_BYTES:
            raise ResumeStateError("credential_missing", "Child credential is invalid")
        tombstone = runtime_dir / "child-resume-tombstones" / f"{state['agent_id']}.json"
        originals = {}
        for label, path, limit in (("token", token_path, MAX_TOKEN_BYTES),
                                   ("state", state_path, MAX_STATE_BYTES),
                                   ("tombstone", tombstone, MAX_STATE_BYTES)):
            originals[label] = None
            if path.exists() or path.is_symlink():
                originals[label] = {"raw": _read_private(path, label, limit).hex(),
                                    "mode": stat.S_IMODE(path.stat().st_mode)}
        _atomic_json(pending, {"agent_id": state["agent_id"], "generation": generation, "originals": originals})
        try:
            _atomic_bytes(token_path, token.encode())
            _atomic_json(state_path, state)
        except Exception:
            _finish_registration_unlocked(runtime_dir, agent_name, generation=generation, rollback=True)
            raise
    return token_path


def _registration_matches(pending: Path, generation: str | None) -> bool:
    if generation is None or not re.fullmatch(r"[0-9a-f]{32}", generation):
        return False
    if not pending.exists() and not pending.is_symlink():
        return False
    snapshot = json.loads(_read_private(pending, "registration undo record", MAX_STATE_BYTES * 6))
    return snapshot.get("generation") == generation


def _finish_registration_unlocked(runtime_dir: Path, agent_name: str, *, generation: str,
                                  rollback: bool, spawn_tools: dict | None = None) -> bool:
    state_path, token_path, _home, _mcp, _lock = _paths(runtime_dir, agent_name)
    pending = state_path.with_name(f".{agent_name}.registration-pending.json")
    if not _registration_matches(pending, generation):
        return False
    snapshot = json.loads(_read_private(pending, "registration undo record", MAX_STATE_BYTES * 6))
    if type(snapshot.get("agent_id")) is not int or snapshot["agent_id"] <= 0:
        raise ResumeStateError("config_unrestorable", "Invalid registration undo record")
    if rollback:
        tombstone = runtime_dir / "child-resume-tombstones" / f"{snapshot['agent_id']}.json"
        for label, path in (("token", token_path), ("state", state_path), ("tombstone", tombstone)):
            original = snapshot["originals"][label]
            if original is None:
                path.unlink(missing_ok=True)
            else:
                _atomic_bytes(path, bytes.fromhex(original["raw"]), original["mode"])
    elif spawn_tools is not None:
        try:
            state = _load_state(state_path)
            _validate_identity(state, agent_name=agent_name, agent_id=snapshot["agent_id"])
            state["spawn_tools"] = spawn_tools
            _atomic_json(state_path, state)
        except (OSError, ResumeStateError):
            print("Warning: could not record the delegated launch tools", file=os.sys.stderr)
    pending.unlink()
    return True


def finish_registration(runtime_dir: Path, agent_name: str, *, generation: str, rollback: bool,
                        spawn_tools: dict | None = None) -> bool:
    """Restore the pre-launch files on failure, or discard the undo record on success."""
    *_paths_unused, lock_path = _paths(runtime_dir, agent_name)
    with _AgentLock(lock_path, exclusive=True):
        return _finish_registration_unlocked(runtime_dir, agent_name, generation=generation,
                                             rollback=rollback, spawn_tools=spawn_tools)


def mark_retired(
    runtime_dir: Path,
    agent_name: str,
    *,
    retention_days: int,
    now: datetime | None = None,
    codex_work_dir: Path | None = None,
    codex_runner: Path | None = None,
) -> bool:
    """Retain modern children, or preserve known legacy material without migration."""

    if retention_days < 0:
        raise ValueError("retention days must be a non-negative integer")
    if retention_days == 0:
        return False
    state_path, token_path, _home, _mcp, lock_path = _paths(runtime_dir, agent_name)
    with _AgentLock(lock_path, exclusive=True):
        try:
            state = _load_state(state_path)
        except ResumeStateError:
            # Existing unsafe/unreadable material is not permission to delete
            # its credential. The cleanup caller already preserves on error.
            if state_path.exists() or state_path.is_symlink():
                raise
            return False
        if set(state) == {"agent_name", "project_key", "registration_token"}:
            if (state["agent_name"] != agent_name or not isinstance(state["project_key"], str)
                    or not state["project_key"].strip()):
                raise ResumeStateError("identity_mismatch", "Legacy cleanup identity is invalid")
            pending = state_path.with_name(f".{agent_name}.registration-pending.json")
            if any(path.exists() or path.is_symlink() for path in (pending, _legacy_pending(state_path))):
                raise ResumeStateError("config_unrestorable", "Legacy cleanup has a pending registration/migration")
            try:
                canonical = _read_private(token_path, "canonical child credential", MAX_TOKEN_BYTES).decode("utf-8").strip()
            except UnicodeDecodeError as exc:
                raise ResumeStateError("credential_missing", "canonical child credential is invalid") from exc
            token = state["registration_token"]
            if not isinstance(token, str) or not token or not canonical:
                raise ResumeStateError("credential_missing", "Legacy cleanup credential is unavailable")
            if not hmac.compare_digest(token.encode(), canonical.encode()):
                raise ResumeStateError("identity_mismatch", "Legacy cleanup credential and state disagree")
            # No ID/provider/timestamps are guessed here. Explicit resume
            # authenticates the formal owner before migrating these same bytes.
            return True
        try:
            _validate_identity(state, agent_name=agent_name)
        except ResumeStateError:
            return False
        if not _retained_shape(state):
            return False
        state_token = state.get("registration_token")
        try:
            canonical = _read_private(
                token_path, "canonical child credential", MAX_TOKEN_BYTES
            ).decode("utf-8").strip()
        except (ResumeStateError, UnicodeDecodeError):
            return False
        if (
            not isinstance(state_token, str)
            or not state_token
            or not hmac.compare_digest(
                canonical.encode("utf-8"), state_token.encode("utf-8")
            )
        ):
            return False
        if state.get("provider") == "codex" and not state.get("retired_at"):
            state.pop("codex_workspace_trust", None)
        if state.get("provider") == "codex" and codex_work_dir and codex_runner:
            config = _checked_home_config(runtime_dir, agent_name, state["project_key"], codex_runner,
                                          active=False)
            if config is not None:
                state.pop("codex_workspace_trust", None)
                workspace = _codex_workspace(codex_work_dir)
                decisions = config.get("projects", {})
                if workspace and isinstance(decisions, dict):
                    trust = {"workspace": workspace}
                    entry = decisions.get(workspace["path"], decisions.get(os.fspath(codex_work_dir)))
                    if isinstance(entry, dict) and entry.get("trust_level") == "trusted":
                        trust["cwd"] = True
                    repo = _codex_linked_repo(Path(workspace["path"]))
                    entry = decisions.get(repo["path"]) if repo else None
                    if isinstance(entry, dict) and entry.get("trust_level") == "trusted":
                        trust["repo"] = repo
                    if "cwd" in trust or "repo" in trust:
                        state["codex_workspace_trust"] = trust
        retired = _utc_now(now)
        state["retired_at"] = _timestamp(retired)
        state.pop("pane_launch", None)
        state["resume_expires_at"] = _timestamp(
            retired + timedelta(days=retention_days)
        )
        state.pop("resume_in_progress_at", None)
        _atomic_json(state_path, state)
        os.chmod(token_path, 0o600)
        return True


def begin_resume(
    runtime_dir: Path,
    agent_name: str,
    *,
    agent_id: int,
    project_key: str,
    program: str,
    mcp_profile: str = "inherit",
    now: datetime | None = None,
) -> str | None:
    """Protect a validated retained credential from expiry while the resumed child runs."""

    state_path, token_path, _home, _mcp, lock_path = _paths(runtime_dir, agent_name)
    with _AgentLock(lock_path, exclusive=True):
        pending = state_path.with_name(f".{agent_name}.registration-pending.json")
        if any(path.exists() or path.is_symlink() for path in (pending, _legacy_pending(state_path))):
            raise ResumeStateError("config_unrestorable", "Child preregistration is still pending")
        state = _load_state(state_path)
        _check_tools_change(state, state_path)
        _validate_identity(
            state,
            agent_name=agent_name,
            agent_id=agent_id,
            project_key=project_key,
            program=program,
        )
        if (
            not _retained_shape(state)
            or (state.get("provider") == "codex" and (
                state.get("codex_mcp_profile") != mcp_profile
                or mcp_profile not in MCP_PROFILES
            ))
            or state.get("resume_in_progress_at") is not None
        ):
            raise ResumeStateError(
                "config_unrestorable", "child resume state is not ready"
            )
        _parse_timestamp(state.get("retired_at"), "retired_at")
        expires_at = _parse_timestamp(state.get("resume_expires_at"), "resume_expires_at")
        current = _utc_now(now)
        if current >= expires_at:
            raise ResumeStateError(
                "retention_expired", "child resume retention has expired"
            )
        state_token = state.get("registration_token")
        try:
            canonical = _read_private(
                token_path, "canonical child credential", MAX_TOKEN_BYTES
            ).decode("utf-8").strip()
        except UnicodeDecodeError as exc:
            raise ResumeStateError(
                "credential_missing", "canonical child credential is invalid"
            ) from exc
        if not isinstance(state_token, str) or not state_token or not canonical:
            raise ResumeStateError(
                "credential_missing", "retained child credential is unavailable"
            )
        if not hmac.compare_digest(
            canonical.encode("utf-8"), state_token.encode("utf-8")
        ):
            raise ResumeStateError(
                "identity_mismatch",
                "child state and credential are from different registrations",
            )
        grant = state.get("restart_access")
        if grant and grant.get("phase") != "bound":
            if (grant.get("phase") != "authorized" or not tools_change_generation()
                    or grant.get("generation") != tools_change_generation()
                    or state.get("tools_change_generation") != grant["generation"]):
                raise ResumeStateError("identity_mismatch", "Restart authorization already used")
            grant["phase"] = "starting"
        state["resume_in_progress_at"] = _timestamp(current)
        marker = None
        if program in CLAUDE_PROGRAMS | AGY_PROGRAMS | HARNESS_PROGRAMS:
            marker = secrets.token_hex(16)
            _record_pane_launch(state, marker)
        _atomic_json(state_path, state)
        return marker


def cancel_resume(
    runtime_dir: Path,
    agent_name: str,
    *,
    agent_id: int,
    project_key: str,
) -> None:
    """Restore the retained state when bootstrap fails before CLI exec."""

    state_path, _token, _home, _mcp, lock_path = _paths(runtime_dir, agent_name)
    with _AgentLock(lock_path, exclusive=True):
        state = _load_state(state_path)
        _validate_identity(
            state,
            agent_name=agent_name,
            agent_id=agent_id,
            project_key=project_key,
        )
        state.pop("resume_in_progress_at", None)
        state.pop("pane_launch", None)
        _atomic_json(state_path, state)


def _native_connection_rules():
    path = Path(__file__).with_name("native_connections.py")
    info = path.stat()
    version = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    return _load_native_connection_rules(str(path), version)


@lru_cache(maxsize=4)
def _load_native_connection_rules(path, version):
    spec = importlib.util.spec_from_file_location("_resume_connection_rules", path)
    if spec is None or spec.loader is None:
        raise OSError("native_connections.py is unavailable")
    module = importlib.util.module_from_spec(spec)
    # The file version can change while timestamp-based bytecode stays valid.
    source = spec.loader.get_data(path)
    exec(compile(source, path, "exec", dont_inherit=True), module.__dict__)
    return module


# What belongs to one model on one server. The new choice brings its own.
_MODEL_ROUTE_KEYS = ("effort", "url_index", "server_url", "url_key",
                     "server_context", "server_output", "server_input_modalities")


def set_launch_model(runtime: Path, name: str, model: str, *, effort: str | None = None,
                     connection: dict | None = None) -> dict[str, Any] | None:
    """Rewrite a stopped child's saved launch, and return the arguments that put it back.

    Claude and Codex take the model as a flag instead, so nothing is saved for them.
    """
    state_path, _token, _home, _mcp, lock = _paths(runtime, name)
    with _AgentLock(lock, exclusive=True):
        state = _load_state(state_path)
        if state.get("program") in HARNESS_PROGRAMS:
            native_resume_input(runtime, state)  # Refuse anything but this child's own configuration.
            source = Path(state["harness_state_dir"]) / "input.json"
            saved = json.loads(_read_private(source, "native input", MAX_STATE_BYTES))
            document = {key: value for key, value in saved.items() if key not in _MODEL_ROUTE_KEYS}
            document.update(connection or {}, model=model, **({"effort": effort} if effort else {}))
            if state["program"] == "dsh":  # Its log names the old model until a request carries the new one.
                document["model_switch"] = {"id": secrets.token_hex(8), "model": model, "from": saved.get("model")}
            _atomic_json(source, document)
            return {"model": saved["model"], "connection": {key: saved[key] for key in _MODEL_ROUTE_KEYS if key in saved}}
        if state.get("gemini_launch"):
            saved = state["gemini_launch"]
            state["gemini_launch"] = {**saved, "model": model, "effort": effort}
            _atomic_json(state_path, state)
            return {"model": saved["model"], "effort": saved.get("effort")}
    return None


def native_resume_input(runtime_dir: Path, state: dict[str, Any], *, approval_sid: str | None = None) -> dict[str, Any]:
    """Read this child's own native ID and configuration, never a latest ID.

    The caller first authenticates retained identity/expiry with inspect_retained.
    Callback metadata is separate from the shared credential-bearing child file.
    """
    name, harness = state.get('agent_name'), state.get('program')
    try:
        connections = _native_connection_rules()
        kind_args = {'kind': state['harness_backend_kind']} if 'harness_backend_kind' in state else {}
        kind = connections.connection_kind(state.get('harness_backend'), **kind_args)
    except ValueError:
        raise ResumeStateError('identity_mismatch', 'Native connection identity is invalid') from None
    if (not isinstance(name, str) or not SAFE_NAME.fullmatch(name)
            or harness not in HARNESS_PROGRAMS or state.get('harness') != harness):
        raise ResumeStateError('identity_mismatch', 'Native child identity is invalid')
    runtime_dir = runtime_dir.resolve()
    owned = runtime_dir / 'child-agents' / (name + '.harness')
    raw_directory = state.get('harness_state_dir')
    if not isinstance(raw_directory, str):
        raise ResumeStateError('config_unrestorable', 'Native configuration is unavailable')
    directory = Path(raw_directory)
    if (not directory.is_absolute() or directory.is_symlink() or owned.is_symlink()
            or not directory.is_dir() or not owned.is_dir()
            or (directory != owned and directory.parent != owned)):
        raise ResumeStateError('identity_mismatch', 'Native configuration belongs to another child')
    try:
        event = json.loads(_read_private(directory / 'native-session.json', 'native session', 16384))
        document = json.loads(_read_private(directory / 'input.json', 'native input', MAX_STATE_BYTES))
    except ResumeStateError as exc:
        if exc.code == 'credential_missing':
            raise ResumeStateError('no_history', 'This child has no recorded native session') from None
        raise
    except (UnicodeError, ValueError):
        raise ResumeStateError('config_unrestorable', 'Native resume metadata is invalid') from None
    if not isinstance(event, dict) or not isinstance(document, dict):
        raise ResumeStateError('config_unrestorable', 'Native resume metadata is invalid')
    session_id = event.get('native_session_id')
    if (event.get('harness') != harness or event.get('agent_name', name) != name
            or not isinstance(session_id, str)
            or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,255}', session_id)):
        raise ResumeStateError('identity_mismatch', 'Native session identity is invalid')
    _parse_timestamp(event.get('created_at'), 'native session creation')
    if (document.get('agent_name') != name or document.get('program') != harness
            or document.get('backend_id') != state['harness_backend']
            or document.get('backend_kind', kind) != kind
            or not _same_project(document.get('project_key'), state.get('project_key'))
            or document.get('state_dir') != str(directory)
            or document.get('runtime_dir') != str(runtime_dir)
            or document.get('resume_session_id', session_id) != session_id):
        raise ResumeStateError('identity_mismatch', 'Native input belongs to another child')
    cwd = document.get('cwd')
    if not isinstance(cwd, str) or not Path(cwd).is_absolute() or not Path(cwd).is_dir():
        raise ResumeStateError('cwd_missing', 'Native working directory is unavailable')
    # A transaction patches the exact verified input, without adding derived
    # resume fields or materializing a missing legacy approval setting.
    original = document.copy() if approval_sid is not None else None
    if 'dsh_approval_mode' in document or harness == 'dsh':
        try:
            if harness != 'dsh':
                raise ValueError('invalid_dsh_approval_mode')
            document['dsh_approval_mode'] = connections.validate_dsh_approval_mode(
                document.get('dsh_approval_mode', connections.DSH_DEFAULT_APPROVAL_MODE))
        except ValueError:
            raise ResumeStateError('config_unrestorable', 'The saved dsh approval mode is invalid') from None
    if original is not None:
        if harness != 'dsh' or session_id != approval_sid:
            raise ValueError('The dsh conversation changed')
        return original
    document.update(backend_kind=kind, resume_session_id=session_id)
    if (state.get('full_access') or state.get('restart_access')) and not full_access_bound(runtime_dir, state, session_id, native=document):
        # Do not replay the explicit launch override against another native ID.
        if document.get('dsh_approval_mode') == 'danger-full-access':
            document['dsh_approval_mode'] = connections.DSH_DEFAULT_APPROVAL_MODE
        if document.get('hermes_permission') == 'danger-full-access':
            document.pop('hermes_permission')
            document.pop('child_sandbox', None)
    return document


def permission_selection(runtime_dir: Path, state: dict, history_session_id: str, **launch_binding) -> dict | None:
    """Read the staged or committed change for this owner and launch."""
    record = tools_record_path(runtime_dir, state['agent_name'])
    if not os.path.lexists(record):
        return None
    saved = json.loads(_read_private(record, 'saved tools selection', 4096))
    if (not isinstance(saved, dict) or saved.get('version') != 1
            or saved.get('agent_id') != state['agent_id']
            or saved.get('history_session_id') != history_session_id
            or any(saved.get(key) != value for key, value in launch_binding.items())
            or not isinstance(saved.get('selection'), dict)):
        raise ResumeStateError('identity_mismatch', 'The saved tools selection belongs to a different launch')
    return saved


def native_tools_selection(runtime_dir: Path, state: dict, document: dict) -> dict:
    record = permission_selection(runtime_dir, state, document['resume_session_id'], state_dir=document['state_dir'])
    if record is not None:
        return record['selection']
    selection = document.get('tools', {'base': 'default', 'tools': {}})
    if not isinstance(selection, dict):
        raise ResumeStateError('config_unrestorable', 'The saved native tools selection is invalid')
    return selection


def verified_codex_permission_adoption(runtime_dir: Path, registration: dict, sid: str, profile: str) -> bool:
    """Prove that the current tools transaction owns the move to a child profile."""
    generation = tools_change_generation()
    if not generation:
        return False
    name = registration["agent_name"]
    state = inspect_retained(runtime_dir, name, agent_id=registration["agent_id"],
                             project_key=registration["project_key"], program=registration["program"], allow_active=True)
    state_path = _paths(runtime_dir, name)[0]
    journal = json.loads(_read_private(_tools_journal(state_path), "tools change journal", 16384))
    return (state.get("permission_adoption") == sid and state.get("codex_standalone") is True
            and not state.get("parent_agent") and state.get("codex_mcp_profile") == profile
            and state.get("tools_change_generation") == generation and journal.get("generation") == generation
            and journal.get("phase") == "ready" and journal.get("adopted") is True)


def inspect_retained(
    runtime_dir: Path,
    agent_name: str,
    *,
    agent_id: int,
    project_key: str,
    program: str,
    now: datetime | None = None,
    allow_active: bool = False,
) -> dict[str, Any]:
    """Verify saved state and credentials, including an active launch during preflight."""
    state_path, token_path, _home, _mcp, lock_path = _paths(runtime_dir, agent_name)
    if not state_path.exists():
        tombstone_path = runtime_dir / "child-resume-tombstones" / f"{agent_id}.json"
        if tombstone_path.exists():
            try:
                tombstone = json.loads(
                    _read_private(tombstone_path, "child resume tombstone", 16384)
                )
            except (ResumeStateError, UnicodeDecodeError, json.JSONDecodeError):
                tombstone = None
            if (
                isinstance(tombstone, dict)
                and tombstone.get("agent_id") == agent_id
                and tombstone.get("agent_name") == agent_name
                and _same_project(tombstone.get("project_key"), project_key)
                and tombstone.get("reason") in {"purged", "retention_expired"}
            ):
                raise ResumeStateError(tombstone["reason"], "resume material removed")
        raise ResumeStateError(
            "credential_missing", "retained child state is unavailable"
        )
    with _AgentLock(lock_path, exclusive=False):
        pending = state_path.with_name(f".{agent_name}.registration-pending.json")
        if any(path.exists() or path.is_symlink() for path in (pending, _legacy_pending(state_path))):
            raise ResumeStateError("config_unrestorable", "Child preregistration is still pending")
        state = _load_state(state_path)
        _check_tools_change(state, state_path)
        _validate_identity(
            state,
            agent_name=agent_name,
            agent_id=agent_id,
            project_key=project_key,
            program=program,
        )
        if (
            not _retained_shape(state)
        ):
            raise ResumeStateError(
                "config_unrestorable", "child resume state is incomplete"
            )
        resumed = state.get("resume_in_progress_at") is not None
        active = state.get("retired_at") is None or resumed
        if not (allow_active and active):
            if resumed:
                raise ResumeStateError("config_unrestorable", RESUME_NOT_FINISHED)
            require_retired(state)
            _parse_timestamp(state.get("retired_at"), "retired_at")
            expires_at = _parse_timestamp(state.get("resume_expires_at"), "resume_expires_at")
            if _utc_now(now) >= expires_at:
                raise ResumeStateError("retention_expired", "child resume retention has expired")
        state_token = state.get("registration_token")
        try:
            canonical = _read_private(
                token_path, "canonical child credential", MAX_TOKEN_BYTES
            ).decode("utf-8").strip()
        except UnicodeDecodeError as exc:
            raise ResumeStateError(
                "credential_missing", "canonical child credential is invalid"
            ) from exc
        if not isinstance(state_token, str) or not state_token or not canonical:
            raise ResumeStateError(
                "credential_missing", "retained child credential is unavailable"
            )
        if not hmac.compare_digest(
            canonical.encode("utf-8"), state_token.encode("utf-8")
        ):
            raise ResumeStateError(
                "identity_mismatch",
                "child state and credential are from different registrations",
            )
        return state



def resume_eligibility(
    runtime_dir: Path,
    agent_name: str,
    *,
    agent_id: int,
    project_key: str,
    program: str,
    now: datetime | None = None,
) -> str:
    """Read-only: may a session reopened outside the dashboard unretire itself?

    The dashboard's resume unretires only retained material within its period
    or an owner token without child state. A terminal resume uses the same
    terms. Legacy three-field state is left for the dashboard's authenticated
    migration, and a tombstone keeps a purged or expired identity retired.
    """

    state_path, token_path, _home, _mcp, _lock = _paths(runtime_dir, agent_name)
    if state_path.exists() or state_path.is_symlink():
        state = _load_state(state_path)
        if set(state) == {"agent_name", "project_key", "registration_token"}:
            raise ResumeStateError("config_unrestorable", "legacy child state needs the dashboard's migration")
        inspect_retained(runtime_dir, agent_name, agent_id=agent_id, project_key=project_key,
                         program=program, now=now)
        return "retained"
    pending = state_path.with_name(f".{agent_name}.registration-pending.json")
    if any(path.exists() or path.is_symlink() for path in (pending, _legacy_pending(state_path))):
        raise ResumeStateError("config_unrestorable", "Child registration or migration is pending")
    try:
        inspect_retained(runtime_dir, agent_name, agent_id=agent_id, project_key=project_key, program=program, now=now)
    except ResumeStateError as exc:
        if exc.code != "credential_missing":
            raise
    try:
        token = _read_private(token_path, "owner credential", MAX_TOKEN_BYTES).decode("utf-8").strip()
    except UnicodeDecodeError as exc:
        raise ResumeStateError("credential_missing", "owner credential is invalid") from exc
    if not token:
        raise ResumeStateError("credential_missing", "owner credential is empty")
    return "token_only"

def _remove_exact(path: Path) -> None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode):
        shutil.rmtree(path)
    else:
        path.unlink()


def purge_one(
    runtime_dir: Path,
    agent_name: str,
    *,
    reason: str,
    now: datetime | None = None,
    is_live: Callable[[str], bool | None] | None = None,
    boot: float | None = None,
) -> bool:
    if reason not in {"purged", "retention_expired"}:
        raise ValueError("invalid purge reason")
    state_path, token_path, home_path, mcp_path, lock_path = _paths(
        runtime_dir, agent_name
    )
    with _AgentLock(lock_path, exclusive=True):
        if not any(
            path.exists() or path.is_symlink()
            for path in (state_path, token_path, home_path, mcp_path)
        ):
            return False
        state: dict[str, Any] | None
        try:
            state = _load_state(state_path)
            _validate_identity(state, agent_name=agent_name)
        except ResumeStateError:
            state = None
        if (
            state is None
            or state.get("schema_version") != SCHEMA_VERSION
            or state.get("launch_origin") != "child"
            or state.get("provider") != _provider(state.get("program"))
            or state.get("resume_in_progress_at") is not None
            or state.get("tools_change_generation") is not None
            or os.path.lexists(_tools_journal(state_path))
        ):
            return False
        if reason == "retention_expired":
            try:
                expires = _parse_timestamp(
                    state.get("resume_expires_at"), "resume_expires_at"
                )
            except ResumeStateError:
                return False
            if _utc_now(now) < expires:
                return False
        if is_live is not None and (
            is_live(agent_name) is not False or child_process_live(agent_name) is not False
        ):
            return False
        with _LeaseLock(runtime_dir) if is_live is not None else nullcontext():
            # SessionStart can write a lease while the tmux/process probes run.
            if is_live is not None and live_lease(runtime_dir, agent_name, boot=boot):
                return False
            tombstone = {
                "schema_version": SCHEMA_VERSION,
                "reason": reason,
                "purged_at": _timestamp(_utc_now()),
                "provider": state["provider"],
                "agent_id": state["agent_id"],
                "agent_name": agent_name,
                "project_key": state["project_key"],
            }
            _atomic_json(
                runtime_dir
                / "child-resume-tombstones"
                / f"{state['agent_id']}.json",
                tombstone,
            )
            pending_path = state_path.with_name(f".{agent_name}.registration-pending.json")
            tools_path = tools_record_path(runtime_dir, agent_name)
            for path in (home_path, mcp_path, token_path, state_path, pending_path, _legacy_pending(state_path),
                         tools_path):
                _remove_exact(path)
        return True


def discard_generated(runtime_dir: Path, agent_name: str) -> None:
    """Remove only rebuildable child config/runtime, preserving credentials."""

    _state, _token, home_path, mcp_path, lock_path = _paths(
        runtime_dir, agent_name
    )
    with _AgentLock(lock_path, exclusive=True):
        _remove_exact(home_path)
        _remove_exact(mcp_path)


def purge_expired(
    runtime_dir: Path, *, now: datetime | None = None,
    tmux_run: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> list[str]:
    removed: list[str] = []
    state_dir = runtime_dir / "child-agents"
    try:
        candidates = tuple(state_dir.glob("*.json"))
    except OSError:
        return removed
    current = _utc_now(now)
    boot = boot_time() or 0.0

    def is_live(name: str) -> bool | None:
        return child_session_live(runtime_dir, name, boot=boot, tmux_run=tmux_run)

    for path in candidates:
        name = path.stem
        if not SAFE_NAME.fullmatch(name):
            continue
        try:
            state = _load_state(path)
            if state.get("launch_origin") != "child":
                continue
            if state.get("resume_in_progress_at") is not None:
                continue
            expires = _parse_timestamp(
                state.get("resume_expires_at"), "resume_expires_at"
            )
            if current < expires:
                continue
            # Same lock order as dashboard resume and stopped-child recovery.
            with tools_change_lock(runtime_dir, name):
                if purge_one(runtime_dir, name, reason="retention_expired", now=current,
                             is_live=is_live, boot=boot):
                    removed.append(name)
        except ResumeStateError:
            continue
    return removed


def _toml():
    """tomllib, imported where TOML is read: the lease and recovery commands
    must also run under an older python3 (3.9 on macOS), where it is absent."""
    import tomllib

    return tomllib


def boot_time() -> float | None:
    """When this machine last booted (epoch seconds), or None if unknown."""
    try:
        for line in Path("/proc/stat").read_text(encoding="ascii").splitlines():
            if line.startswith("btime "):
                return float(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    try:
        import subprocess

        raw = subprocess.run(["sysctl", "-n", "kern.boottime"], capture_output=True,
                             text=True, timeout=5, check=False).stdout
        match = re.search(r"sec = (\d+)", raw)
        return float(match.group(1)) if match else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def tmux_session_names(
    *, tmux_run: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> set[str] | None:
    """Every live tmux session name, or None when that cannot be measured.

    One listing can answer a whole recovery pass.  Recovery used to list the
    sessions once per child state, which turned 1,180 retained children into a
    burst of 1,180 tmux processes every 30 seconds on the dashboard host.
    """
    if tmux_run is None:
        def tmux_run(args, **kwargs):
            return subprocess.run(["tmux", *args], **kwargs)

    try:
        listed = tmux_run(['list-sessions', '-F', '#{session_name}'],
                          capture_output=True, text=True, timeout=2)
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return None
    if listed.returncode == 0:
        return set((listed.stdout or "").splitlines())
    reason = (listed.stderr or "").lower()
    # Only these mean "no such session". Any other failure, such as a server
    # socket this user cannot open ("error connecting … (permission denied)"),
    # says nothing about the sessions and must not be read as "gone".
    gone = (reason.strip() == "no sessions" or "can't find session" in reason or "no server running" in reason
            or ("error connecting" in reason and "no such file or directory" in reason))
    return set() if gone else None


def child_session_live(
    runtime_dir: Path, name: str, *, boot: float | None,
    tmux_run: Callable[..., subprocess.CompletedProcess[str]] | None = None,
    sessions: set[str] | None = None,
) -> bool | None:
    """Check the current tmux server and live leases. None means unknown.

    Absence is read from the session list, not from has-session: the tmux
    consumer refuses a has-session on a missing target (TMUX_TARGET_UNAVAILABLE)
    instead of returning tmux's "can't find session", which read as "cannot
    tell" and left every child a reboot stopped unresumable.

    `sessions` lets one recovery pass share a single `list-sessions`.  A
    caller that already knows the listing must pass it; omitting it keeps the
    single-child behaviour.
    """
    if tmux_run is None:
        def tmux_run(args, **kwargs):
            return subprocess.run(["tmux", *args], **kwargs)

    if sessions is None:
        sessions = tmux_session_names(tmux_run=tmux_run)
        if sessions is None:
            return None
    if name not in sessions:
        return live_lease(runtime_dir, name, boot=boot)
    # Listed: a session of that name exists, and only admission can say
    # whether it is this child's. Any refusal stays "cannot tell", unless a new
    # list shows that the session closed in between.
    try:
        done = tmux_run(['has-session', '-t', f'={name}'], capture_output=True, text=True, timeout=2)
        if done.returncode == 0:
            return True
    except (OSError, RuntimeError, subprocess.SubprocessError):
        pass
    sessions = tmux_session_names(tmux_run=tmux_run)
    return live_lease(runtime_dir, name, boot=boot) if sessions is not None and name not in sessions else None


def child_process_live(agent_name: str) -> bool | None:
    """Look for this child's terminal-attached process independently of tmux."""
    uid = str(os.getuid()) if os.name == "posix" else ""
    marker = f"AGENT_NAME={agent_name}".encode("ascii")
    darwin = sys.platform == "darwin"
    if darwin:
        command = ["/bin/ps", "-Eww", "-x", "-U", uid, "-o", "pid=,stat=,tty=,command="]
    elif sys.platform.startswith("linux"):
        command = ["ps", "-U", uid, "-o", "pid=,stat=,tty="]
    else:
        return None
    try:
        result = subprocess.run(command, capture_output=True, timeout=2,
                                env={"PATH": os.defpath, "LC_ALL": "C", "AGENTSTACK_PS_PROBE": "1"})
        if result.returncode or result.stderr or not result.stdout.strip():
            return None
        if darwin and b"AGENTSTACK_PS_PROBE=1" not in result.stdout.split():
            return None
        for line in result.stdout.splitlines():
            fields = line.split(None, 3)
            if len(fields) != (4 if darwin else 3) or not fields[0].isdigit():
                return None
            pid, status, tty = fields[:3]
            # Detached apps can inherit AGENT_NAME and outlive the child.
            if status.startswith(b"Z") or tty in {b"??", b"?"}:
                continue
            try:
                if darwin:
                    command_line = fields[3]
                    if command_line.startswith(b"(") and command_line.endswith(b")"):
                        # Darwin ps uses (comm) if it cannot read the arguments.
                        os.kill(int(pid), 0)
                        return None
                    if marker in command_line.split():
                        return True
                elif marker in (Path("/proc") / pid.decode("ascii") / "environ").read_bytes().split(b"\0"):
                    return True
            except (FileNotFoundError, ProcessLookupError):
                continue  # the process exited after ps listed it
        return False
    except (OSError, subprocess.SubprocessError):
        return None


def _read_recovery_candidate(
    path: Path, *, boot: float | None, written_before: float
) -> tuple[dict[str, Any], bool] | None:
    modified = path.lstat().st_mtime
    if modified >= written_before:
        return None
    state = _load_state(path)
    if not _retained_shape(state):
        return None
    before_boot = boot is not None and modified < boot
    resume_started = state.get("resume_in_progress_at")
    if state.get("retired_at") is None:
        return (state, before_boot) if resume_started is None else None
    if resume_started is None:
        return None
    if not before_boot:
        if _parse_timestamp(resume_started, "resume_in_progress_at").timestamp() >= written_before:
            return None
    return state, before_boot


def recover_after_reboot(
    runtime_dir: Path,
    *,
    is_live: Callable[[str], bool | None],
    retention_days: int,
    boot: float | None = None,
    now: datetime | None = None,
    is_live_now: Callable[[str], bool | None] | None = None,
) -> list[tuple[str, str]]:
    """Recover children whose state predates the last boot."""
    if retention_days <= 0:
        return []
    boot = boot_time() if boot is None else boot
    if boot is None:
        return []
    return _recover_stopped_children(runtime_dir, is_live=is_live, retention_days=retention_days,
                                     boot=boot, written_before=boot, now=_utc_now(now),
                                     is_live_now=is_live_now)


def recover_stopped_children(
    runtime_dir: Path,
    *,
    is_live: Callable[[str], bool | None],
    retention_days: int,
    boot: float | None,
    now: datetime | None = None,
    is_live_now: Callable[[str], bool | None] | None = None,
) -> list[tuple[str, str]]:
    """Recover children stopped before boot or past the startup grace period."""
    if retention_days <= 0:
        return []
    current = _utc_now(now)
    written_before = (current - CHILD_STARTUP_GRACE).timestamp()
    if boot is not None:
        written_before = max(boot, written_before)
    return _recover_stopped_children(runtime_dir, is_live=is_live, retention_days=retention_days,
                                     boot=boot, written_before=written_before, now=current,
                                     is_live_now=is_live_now)


def _recover_stopped_children(
    runtime_dir: Path,
    *,
    is_live: Callable[[str], bool | None],
    retention_days: int,
    boot: float | None,
    written_before: float,
    now: datetime,
    is_live_now: Callable[[str], bool | None] | None = None,
) -> list[tuple[str, str]]:
    """Repair stale state only when the evidence confirms the child has stopped."""
    fresh_live = is_live if is_live_now is None else is_live_now
    recovered: list[tuple[str, str]] = []
    try:
        candidates = tuple((runtime_dir / "child-agents").glob("*.json"))
    except OSError:
        return recovered
    for path in candidates:
        name = path.stem
        if not SAFE_NAME.fullmatch(name):
            continue
        state_path, token_path, _home, _mcp, lock_path = _paths(runtime_dir, name)
        try:
            # Limit tmux probes to children that look interrupted.
            if _read_recovery_candidate(state_path, boot=boot, written_before=written_before) is None:
                continue
            if is_live(name) is not False:
                continue
            # A dashboard jump can stage tmux under a temporary name before
            # publishing the child's name. Use the same lock as that jump.
            with tools_change_lock(runtime_dir, name), _AgentLock(lock_path, exclusive=True):
                candidate = _read_recovery_candidate(state_path, boot=boot, written_before=written_before)
                if candidate is None:
                    continue
                state, before_boot = candidate
                pending = state_path.with_name(f".{name}.registration-pending.json")
                if any(os.path.lexists(item) for item in (
                    pending, _legacy_pending(state_path), _tools_journal(state_path),
                )):
                    continue
                _validate_identity(state, agent_name=name)
                canonical = _read_private(token_path, "canonical child credential",
                                          MAX_TOKEN_BYTES).decode("utf-8").strip()
                token = state.get("registration_token")
                if (not isinstance(token, str) or not token or not canonical
                        or not hmac.compare_digest(canonical.encode("utf-8"), token.encode("utf-8"))):
                    continue
                if state.get("retired_at") is None:
                    state["retired_at"] = _timestamp(now)
                    state.pop("pane_launch", None)
                    state["resume_expires_at"] = _timestamp(now + timedelta(days=retention_days))
                    outcome = "retired"
                else:
                    _parse_timestamp(state.get("retired_at"), "retired_at")
                    _parse_timestamp(state.get("resume_expires_at"), "resume_expires_at")
                    state.pop("resume_in_progress_at")
                    state.pop("pane_launch", None)
                    outcome = "resume_cleared"
                # A session may have started while this waited for the child's
                # lock: look again (tmux and leases) before taking the lease lock.
                # The pass-wide snapshot is only a pre-filter; this check must
                # read the live state again or a resumed child is retired.
                if fresh_live(name) is not False:
                    continue
                # A different tmux server can still host this child without a lease.
                if not before_boot and child_process_live(name) is not False:
                    continue
                # Then only the leases again, and the write, under the lease lock
                # every lease writer takes: no lease can appear in between.
                with _LeaseLock(runtime_dir):
                    if live_lease(runtime_dir, name, boot=boot):
                        continue
                    _atomic_json(state_path, state)
                    os.chmod(token_path, 0o600)
                recovered.append((name, outcome))
        except (ResumeStateError, OSError, UnicodeDecodeError):
            continue
    return recovered


def _lease_alive(lease: Path, boot: float | None) -> bool:
    """A live-session lease names a running process only if it was written since
    this machine booted and that PID is alive. Before a boot, the PID may now
    belong to an unrelated process (a reboot reuses PIDs)."""
    if not lease.name.isdigit():
        return False
    try:
        if boot is not None and lease.stat().st_mtime < boot:
            return False
        os.kill(int(lease.name), 0)
        return True
    except PermissionError:
        return True
    except (OSError, ValueError):
        return False


class _LeaseLock:
    """Serialize lease writes and pruning with recovery and expiry's last check.

    Holders work on local files. Run tmux and process probes outside the lock.
    A waiter that has waited `warn_after` seconds says so once on stderr and
    keeps waiting.
    """

    def __init__(self, runtime_dir: Path, *, warn_after: float = 10.0) -> None:
        self.root = runtime_dir / "live-sessions"
        self.warn_after = warn_after
        self.descriptor: int | None = None

    def __enter__(self) -> "_LeaseLock":
        import sys as _sys
        import time as _time

        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.descriptor = os.open(self.root / ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        started, warned = _time.monotonic(), False
        while True:
            try:
                fcntl.flock(self.descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except BlockingIOError:
                if not warned and _time.monotonic() - started >= self.warn_after:
                    print(f"child_resume: still waiting for {self.root / '.lock'}", file=_sys.stderr)
                    warned = True
                _time.sleep(0.02)

    def __exit__(self, *_exc: object) -> None:
        if self.descriptor is not None:
            os.close(self.descriptor)
            self.descriptor = None


def write_lease(runtime_dir: Path, agent_name: str, pid: int) -> None:
    """Record that `pid` (a provider CLI) runs `agent_name`, under the lease lock."""
    if not SAFE_NAME.fullmatch(agent_name) or pid <= 1:
        raise ResumeStateError("invalid_identity", "lease name or PID is not valid")
    with _LeaseLock(runtime_dir) as lock:
        holder = lock.root / agent_name
        holder.mkdir(mode=0o700, exist_ok=True)
        (holder / str(pid)).write_bytes(b"")


def prune_leases(runtime_dir: Path, *, boot: float | None = None) -> None:
    """Drop leases whose process has ended or that predate the last boot."""
    boot = boot_time() if boot is None else boot
    root = runtime_dir / "live-sessions"
    if not root.is_dir():
        return
    with _LeaseLock(runtime_dir):
        try:
            holders = [path for path in root.iterdir() if path.is_dir()]
        except OSError:
            return
        for holder in holders:
            try:
                for lease in holder.iterdir():
                    if lease.name.isdigit() and not _lease_alive(lease, boot):
                        lease.unlink(missing_ok=True)
                holder.rmdir()
            except OSError:
                continue


def live_lease(runtime_dir: Path, agent_name: str, *, exclude_pid: int | None = None,
               boot: float | None = None) -> bool:
    """Is a session of this identity alive, by its leases (not counting exclude_pid)?"""
    boot = boot_time() if boot is None else boot
    holder = runtime_dir / "live-sessions" / agent_name
    try:
        leases = list(holder.iterdir()) if holder.is_dir() else []
    except OSError:
        return True  # cannot tell: say yes, as identity_live_elsewhere does
    return any(lease.name != str(exclude_pid) and _lease_alive(lease, boot) for lease in leases)


def _looks_like_agent_mail(name: str) -> bool:
    normalized = name.replace("-", "").replace("_", "").replace('"', "").lower()
    return normalized in {"agentmail", "mcpagentmail", "agentstackmail", "orrerymail"}


def _toml_string(value: str) -> str:
    encoded = json.dumps(value, ensure_ascii=False)
    return "".join(
        "\\u" + format(ord(char), "04x") if 0x7F <= ord(char) <= 0x9F else char
        for char in encoded
    )


def _toml_key(value: str) -> str:
    return value if re.fullmatch(r"[A-Za-z0-9_]+", value) else _toml_string(value)


def _toml_value(value: Any) -> str:
    if isinstance(value, str):
        return _toml_string(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isnan(value):
            return "nan"
        if math.isinf(value):
            return "-inf" if value < 0 else "inf"
        return repr(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{ " + ", ".join(
            _toml_key(key) + " = " + _toml_value(item)
            for key, item in sorted(value.items())
        ) + " }"
    raise TypeError("unsupported TOML value: " + type(value).__name__)


def _emit_toml(config: dict[str, Any]) -> str:
    output: list[str] = []

    def emit_table(path: tuple[str, ...], table: dict[str, Any], kind: str | None):
        scalars = [
            (key, value)
            for key, value in table.items()
            if not isinstance(value, dict)
            and not (
                isinstance(value, list)
                and value
                and all(isinstance(item, dict) for item in value)
            )
        ]
        children = [(key, value) for key, value in table.items() if isinstance(value, dict)]
        arrays = [
            (key, value)
            for key, value in table.items()
            if isinstance(value, list)
            and value
            and all(isinstance(item, dict) for item in value)
        ]
        dotted = ".".join(_toml_key(part) for part in path)
        if kind == "table":
            output.append("[" + dotted + "]")
        elif kind == "array":
            output.append("[[" + dotted + "]]" )
        for key, value in sorted(scalars):
            output.append(_toml_key(key) + " = " + _toml_value(value))
        for key, value in sorted(children):
            if output and output[-1] != "":
                output.append("")
            emit_table(path + (key,), value, "table")
        for key, items in sorted(arrays):
            for item in items:
                if output and output[-1] != "":
                    output.append("")
                emit_table(path + (key,), item, "array")

    emit_table((), config, None)
    return "\n".join(output) + "\n"


def _deep_merge(base: dict[str, Any], overlay: dict[str, Any]) -> None:
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _deep_merge(base[key], value)
        else:
            base[key] = value


def _drop_protected_overlay_tables(overlay: dict[str, Any]) -> None:
    servers = overlay.get("mcp_servers")
    if servers is not None and not isinstance(servers, dict):
        print(
            "[child-resume] warning: ignored protected Codex child config overlay key mcp_servers",
            file=os.sys.stderr,
        )
        del overlay["mcp_servers"]
    elif isinstance(servers, dict):
        for name in list(servers):
            if name == "agentstack" or _looks_like_agent_mail(name):
                print(
                    "[child-resume] warning: ignored protected Codex child config overlay key "
                    + ".".join(("mcp_servers", _toml_key(name))),
                    file=os.sys.stderr,
                )
                del servers[name]
    plugins = overlay.get("plugins")
    if plugins is not None and not isinstance(plugins, dict):
        del overlay["plugins"]
    elif isinstance(plugins, dict):
        for plugin_id, plugin in plugins.items():
            if not isinstance(plugin, dict):
                plugins[plugin_id] = {}
                continue
            plugin_servers = plugin.get("mcp_servers")
            if plugin_servers is not None and not isinstance(plugin_servers, dict):
                del plugin["mcp_servers"]
            elif isinstance(plugin_servers, dict):
                if "agentstack" in plugin_servers:
                    print(
                        "[child-resume] warning: ignored protected Codex child config overlay key "
                        + ".".join(
                            (
                                "plugins",
                                _toml_key(plugin_id),
                                "mcp_servers",
                                "agentstack",
                            )
                        ),
                        file=os.sys.stderr,
                    )
                    del plugin_servers["agentstack"]


def _child_tools():
    """hooks/child_tools.py next to this file (the dashboard loads us by path)."""
    import importlib.util

    path = Path(__file__).resolve().parent / "child_tools.py"
    spec = importlib.util.spec_from_file_location("agentstack_child_tools", path)
    if spec is None or spec.loader is None:
        raise ValueError("child_tools.py is unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def tools_record_path(runtime_dir: Path, agent_name: str) -> Path:
    """The persistent base/tools selection for this generated agent."""
    state_path = _paths(runtime_dir, agent_name)[0]
    return state_path.with_name(f"{agent_name}.tools.json")


def _plugin_name(header: str) -> str:
    match = re.match(r'^plugins\.(?:"([^"]+)"|([A-Za-z0-9_-]+))', header)
    return (match.group(1) or match.group(2)) if match else ""


def _git_dir_of(directory: Path) -> Path | None:
    """The git directory a checkout's `.git` names (a directory or a gitdir: file)."""
    marker = directory / ".git"
    try:
        if marker.is_dir():
            return marker.resolve()
        if marker.is_file():
            text = marker.read_text(encoding="utf-8").strip()
            if text.startswith("gitdir:"):
                gitdir = Path(text[len("gitdir:"):].strip())
                return (gitdir if gitdir.is_absolute() else directory / gitdir).resolve()
    except (OSError, UnicodeError):
        return None
    return None


def _linked_worktree(work_dir: Path) -> tuple[Path, Path] | None:
    """(worktree root, shared git directory) when work_dir is in a linked worktree.

    Read from files only (the worktree's `.git` and its `commondir`), never by
    running git, so no GIT_* variable or repository config takes part. A main
    checkout and a submodule are not linked worktrees.
    """
    for directory in (work_dir, *work_dir.parents):
        marker = directory / ".git"
        if marker.is_dir():
            return None
        if not marker.is_file():
            continue
        gitdir = _git_dir_of(directory)
        if gitdir is None or gitdir.parent.name != "worktrees" or not gitdir.is_dir():
            return None
        # Only metadata git itself wrote for this very checkout counts: its
        # commondir names the shared directory, and its gitdir points back at
        # this `.git` (review of #174). A `.git` file merely naming some
        # repository's worktrees/ directory borrows nothing.
        try:
            pointer = (gitdir / "commondir").read_text(encoding="utf-8").strip()
            back = (gitdir / "gitdir").read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError):
            return None
        if not pointer or not back:
            return None
        back_path = Path(back) if Path(back).is_absolute() else gitdir / back
        try:
            if back_path.resolve() != marker.resolve():
                return None
            common = (gitdir / pointer).resolve()
        except OSError:
            return None
        # The metadata must live under worktrees/ of the very git directory
        # its commondir names: metadata kept in another repository cannot lend
        # itself a trusted repository's identity (re-check of #174).
        try:
            if not common.is_dir() or common != gitdir.parent.parent.resolve():
                return None
        except OSError:
            return None
        return directory, common
    return None


def _source_checkout(key_path: str, common: Path) -> Path | None:
    """The checkout above key_path whose `.git` names the shared git directory."""
    path = Path(key_path)
    if not path.is_absolute():
        return None
    for directory in path.parents:
        gitdir = _git_dir_of(directory)
        if gitdir is not None:
            return directory if gitdir == common else None
    return None


def _worktree_hook_trust(config_text: str, work_dir: Path | None) -> list[str]:
    """Config lines carrying a checkout's hook trust to its linked worktree.

    Codex keys hook trust by the hooks.json path, so the project hooks a user
    already trusted in a checkout wait for review again in its worktree, and do
    not run meanwhile (a Codex child stopped on "4 hooks need review" for 4.5
    minutes, 2026-10-01). The trust is a hash of the hook's content, which Codex
    checks again: copying it re-trusts only hooks that are identical to the ones
    the user trusted. The source checkout is the one whose `.git` names the same
    git directory as the worktree (also when it is kept elsewhere, as for the
    vault). Nothing the user has not trusted is added, an entry the user already
    has for the worktree path is kept, and only this child's config.toml is
    written.
    """
    if work_dir is None:
        return []
    found = _linked_worktree(work_dir)
    if found is None:
        return []
    worktree, common = found
    try:
        state = _toml().loads(config_text).get("hooks", {}).get("state", {})
    except _toml().TOMLDecodeError:
        return []
    if not isinstance(state, dict):
        return []
    roots = {os.fspath(worktree)}
    try:
        roots.add(os.fspath(worktree.resolve()))
    except OSError:
        pass
    # One checkout can be trusted under more than one path (its real path and
    # a symlink to it): every candidate for a worktree key is gathered first,
    # each key is written once, and a key whose candidates disagree is left to
    # Codex's own review rather than picked by order (review of #174).
    carried: dict[str, set[tuple[str | None, bool]]] = {}
    for key, entry in state.items():
        trusted = entry.get("trusted_hash") if isinstance(entry, dict) else None
        parts = key.rsplit(":", 3)
        disabled = isinstance(entry, dict) and entry.get("enabled") is False
        if (not isinstance(trusted, str) and not disabled) or len(parts) != 4:
            continue
        if not isinstance(trusted, str):
            trusted = None
        source = _source_checkout(parts[0], common)
        if source is None:
            continue
        relative = key[len(os.fspath(source)):]
        for root in sorted(roots):
            new_key = root + relative
            if new_key not in state:
                carried.setdefault(new_key, set()).add((trusted, disabled))
    lines: list[str] = []
    for new_key in sorted(carried):
        hashes = carried[new_key]
        if len(hashes) != 1:
            continue
        trusted, disabled = next(iter(hashes))
        lines.extend(["", "[hooks.state." + _toml_string(new_key) + "]"])
        if isinstance(trusted, str):
            lines.append("trusted_hash = " + _toml_string(trusted))
        if disabled:
            lines.append("enabled = false")
    if lines:
        lines[0:0] = ["", "# Written by spawn_child.sh: hook trust the user gave to this",
                      "# worktree's source checkout, for the same hooks here."]
    return lines


def _checked_home_config(
    runtime: Path, name: str, project_key: str, runner: Path, *, active: bool,
    standalone_token: bytes | None = None,
) -> dict | None:
    """Read the generated config only after confirming its private owner binding."""
    try:
        physical_runtime = runtime.resolve(strict=True)
        if active and runtime.absolute() != physical_runtime:
            return None
        state_path, token_path, home, _mcp, lock = _paths(physical_runtime, name)
        config_path = home / "config.toml"
        standalone = standalone_token is not None
        paths = (physical_runtime, state_path.parent, home, token_path, config_path, lock)
        if not standalone:
            paths += (state_path,)
        before = {}
        for path in paths:
            info = path.lstat()
            directory = path in paths[:3]
            if (not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
                    or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) & (0o022 if directory and path != home else 0o077)
                    or (not directory and info.st_nlink != 1)):
                return None
            before[path] = info
        if standalone:
            if active or os.path.lexists(state_path) or not hmac.compare_digest(
                _read_private(token_path, "standalone owner credential", MAX_TOKEN_BYTES),
                standalone_token,
            ):
                return None
            if os.path.lexists(home / CODEX_USER_HOOK_COPIES):
                record = _read_user_hook_copy_record(home)
                if (record is None or record.get("standalone", True) is not True
                        or record.get("home", os.fspath(home)) != os.fspath(home)):
                    return None
        else:
            state = _load_state(state_path)
            _validate_identity(state, agent_name=name, project_key=project_key, program="codex")
            if not _retained_shape(state):
                return None
            if active and (state.get("retired_at") is not None
                           or state.get("resume_in_progress_at") is not None
                           or state.get("tools_change_generation")
                           or any(os.path.lexists(path) for path in (
                               _tools_journal(state_path), _legacy_pending(state_path),
                               state_path.with_name(f".{name}.registration-pending.json")))):
                return None
        config = _toml().loads(_read_private(config_path, "hook approval config", 1024 * 1024).decode("utf-8"))
        servers = config.get("mcp_servers", {})
        if not isinstance(servers, dict):
            return None
        expected = {"AGENTSTACK_PROXY_AGENT_NAME": name, "AGENTSTACK_PROXY_PROGRAM": "codex",
                    "AGENTSTACK_PROJECT_KEY": project_key}
        runtime_bindings = [(os.fspath(runtime), os.fspath(_paths(runtime, name)[1]))]
        if not active:
            runtime_bindings.append((os.fspath(physical_runtime), os.fspath(token_path)))
        for alias in ("orrery-mail", "agentstack"):
            proxy = servers.get(alias)
            env = proxy.get("env") if isinstance(proxy, dict) else None
            if (not isinstance(proxy, dict) or proxy.get("enabled") is False
                    or proxy.get("command") != os.fspath(runner)
                    or not isinstance(env, dict)
                    or standalone and "AGENTSTACK_PROXY_PARENT_AGENT" in env
                    or any(env.get(k) != v for k, v in expected.items())
                    or (env.get("AGENTSTACK_RUNTIME_DIR"), env.get("AGENTSTACK_PROXY_TOKEN_FILE")) not in runtime_bindings):
                return None
        for path, original in before.items():
            current = path.lstat()
            if any(getattr(current, k) != getattr(original, k) for k in (
                "st_dev", "st_ino", "st_mode", "st_uid", "st_nlink", "st_size", "st_mtime_ns", "st_ctime_ns"
            )):
                return None
        return config if runtime.resolve(strict=True) == physical_runtime else None
    except (OSError, ValueError, RuntimeError):
        return None


def _hook_state(config: dict) -> dict | None:
    hooks = config.get("hooks", {})
    state = hooks.get("state", {}) if isinstance(hooks, dict) else None
    return state if isinstance(state, dict) else None


def _parse_hook_state(text: str) -> dict:
    state = _toml().loads(text).get("hooks", {}).get("state", {})
    return state if isinstance(state, dict) else {}


def _hook_state_at(path: Path) -> dict:
    try:
        return _parse_hook_state(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _approval(entry: object) -> dict | None:
    if not isinstance(entry, dict) or entry.get("enabled") is False:
        return None
    if not isinstance(entry.get("trusted_hash"), str):
        return None
    return {key: entry[key] for key in ("trusted_hash", "trusted_content_hash", "enabled")
            if key in entry}


def _written_hooks(home: Path) -> dict:
    """Decisions our launcher wrote into this child, by digest."""
    written = {}
    for name in (CODEX_PRODUCT_HOOK_STATE, CODEX_USER_HOOK_COPIES):
        try:
            entries = json.loads((home / name).read_text(encoding="utf-8")).get("entries", {})
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(entries, dict):
            written.update(entries)
    return written


def _source_home(home: Path, explicit: Path | None = None) -> Path | None:
    """The user home a child was built from, or the one it would use now."""
    candidates = [explicit] if explicit is not None else []
    try:
        recorded = (home / CODEX_SOURCE_HOME_RECORD).read_text(encoding="utf-8").strip()
    except OSError:
        recorded = ""
    candidates += [Path(recorded) if recorded else None, os.environ.get("CODEX_HOME"),
                   Path.home() / ".codex"]
    for candidate in candidates:
        if candidate and Path(candidate) != home and (Path(candidate) / "config.toml").is_file():
            return Path(candidate)
    return None


def _approved_hooks_from_home(home: Path) -> dict[str, dict]:
    """Human approvals in a child's config, excluding decisions we wrote or
    merely copied from the home it was built from."""
    state = _hook_state_at(home / "config.toml")
    if not state:
        return {}
    source = _source_home(home)
    inherited = _hook_state_at(source / "config.toml") if source else {}
    written = _written_hooks(home)
    result = {}
    for key, entry in state.items():
        approval = _approval(entry)
        if approval is None:
            continue
        if written.get(key) == _hook_decision_digest(approval):
            continue
        # A decision already in the home this child was built from is that
        # home's approval, not a new decision made in this child.
        if _approval(inherited.get(key)) == approval:
            continue
        result[key] = approval
    return result


_HOOK_TABLE = re.compile(
    r"""^\s*\[hooks\.state\.("(?:[^"\\]|\\.)*"|'[^']*')\]\s*(?:#.*)?\r?\n?$""")


def _table_key(line: str) -> str | None:
    match = _HOOK_TABLE.match(line)
    if match is None:
        return None
    try:
        return next(iter(_toml().loads("[hooks.state." + match.group(1) + "]")["hooks"]["state"]))
    except (ValueError, KeyError, StopIteration):
        return None


_HOOK_HASH_LINE = re.compile(
    r"""^(\s*)trusted_hash\s*=\s*("[^"]*"|'[^']*')(\s*(?:#.*)?)(\r?\n)?$""")
_HOOK_CONTENT_HASH_LINE = re.compile(
    r"""^(\s*)trusted_content_hash\s*=\s*("[^"]*"|'[^']*')(\s*(?:#.*)?)(\r?\n)?$""")


def _replaced_hash_line(line: str, pattern: re.Pattern[str], name: str, value: str) -> str:
    match = pattern.match(line)
    assert match is not None
    return (match.group(1) + name + " = " + _toml_string(value)
            + match.group(3) + (match.group(4) or ""))


def _apply_hook_updates(text: str, existing: dict, updates: dict[str, dict]) -> str:
    """Append new tables and replace the hash lines in existing ones.

    The definition and content hash are written together, so an approval with
    a composite currentHash cannot leave a stale content hash behind."""
    lines = text.splitlines(keepends=True)
    headers = [(index, _table_key(line)) for index, line in enumerate(lines)]
    headers = [(index, key) for index, key in headers if key is not None]
    replacements: dict[int, str] = {}
    removals: set[int] = set()
    insertions: dict[int, list[str]] = {}
    for position, (start, key) in enumerate(headers):
        if key not in updates:
            continue
        end = headers[position + 1][0] if position + 1 < len(headers) else len(lines)
        entry = updates[key]
        hash_index = None
        content_index = None
        for index in range(start + 1, end):
            if hash_index is None and _HOOK_HASH_LINE.match(lines[index]):
                hash_index = index
            elif content_index is None and _HOOK_CONTENT_HASH_LINE.match(lines[index]):
                content_index = index
        if hash_index is not None:
            replacements[hash_index] = _replaced_hash_line(
                lines[hash_index], _HOOK_HASH_LINE, "trusted_hash",
                entry["trusted_hash"])
        if "trusted_content_hash" not in entry:
            if content_index is not None:
                removals.add(content_index)
            continue
        content = _toml_string(entry["trusted_content_hash"])
        if content_index is not None:
            replacements[content_index] = _replaced_hash_line(
                lines[content_index], _HOOK_CONTENT_HASH_LINE,
                "trusted_content_hash", entry["trusted_content_hash"])
            continue
        anchor = hash_index if hash_index is not None else start
        match = _HOOK_HASH_LINE.match(lines[anchor]) if hash_index is not None else None
        indent = match.group(1) if match is not None else ""
        ending = (match.group(4) if match is not None else None) or "\n"
        inserted = indent + "trusted_content_hash = " + content + ending
        if not lines[anchor].endswith(("\n", "\r")):
            # Keep the anchor and the new line separate without adding a
            # trailing newline the user's file did not have.
            replacements[anchor] = replacements.get(anchor, lines[anchor]) + ending
            inserted = inserted[:-len(ending)]
        insertions.setdefault(anchor, []).append(inserted)
    output = []
    for index, line in enumerate(lines):
        if index not in removals:
            output.append(replacements.get(index, line))
        output.extend(insertions.get(index, []))
    result = "".join(output)
    additions = [key for key in updates if key not in existing]
    if additions:
        if result and not result.endswith(("\n", "\r")):
            result += "\n"
        if result and not result.endswith(("\n\n", "\r\n\r\n")):
            result += "\n"
        for key in additions:
            entry = updates[key]
            result += ("[hooks.state." + _toml_string(key) + "]\n"
                       "trusted_hash = " + _toml_string(entry["trusted_hash"]) + "\n")
            if "trusted_content_hash" in entry:
                result += ("trusted_content_hash = "
                           + _toml_string(entry["trusted_content_hash"]) + "\n")
            if entry.get("enabled") is True:
                result += "enabled = true\n"
            result += "\n"
    return result


@contextmanager
def _hook_approval_lock(config: Path):
    lock = config.with_name("." + config.name + ".orrery-hook-approvals.lock")
    with lock.open("a", encoding="utf-8") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def _write_user_hook_config(config: Path, text: str) -> None:
    mode = stat.S_IMODE(config.stat().st_mode)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=config.parent,
                                     prefix="." + config.name + ".", delete=False) as stream:
        stream.write(text)
        temporary = stream.name
    os.chmod(temporary, mode)
    os.replace(temporary, config)


def _current_hook_hashes(home: Path, cwd: Path) -> dict[str, tuple[str, str | None]]:
    """The hash Codex reports now for every hook it can list.

    One `hooks/list` snapshot answers every key. An empty result means the
    current hashes could not be observed; callers must then write nothing.
    """
    try:
        hooks = _observed_local_hook_trust(home, cwd)
    except (OSError, ValueError, TypeError, AttributeError, KeyError, RuntimeError):
        return {}
    current: dict[str, tuple[str, str | None]] = {}
    for hook in hooks:
        if not isinstance(hook, dict):
            continue
        key = hook.get("key")
        current_hash = hook.get("currentHash")
        if not isinstance(key, str) or not isinstance(current_hash, str):
            continue
        definition, separator, content = current_hash.partition("/")
        if (re.fullmatch(r"sha256:[0-9a-f]{64}", definition) is None
                or (separator and re.fullmatch(r"sha256:[0-9a-f]{64}", content) is None)):
            continue
        current[key] = (definition, content if separator else None)
    return current


def _carry_hook_approvals(
    user_home: Path, homes: list[Path], *, cwd: Path | None = None
) -> int:
    """Copy human approvals only, and only while they are still current.

    A stale approval (an old child's leftover home) must not replace the
    user's newer `/hooks` approval: the launcher refuses to start on a stale
    hash, so an old hash is not harmless here. A candidate is written only
    when both its definition and content hash match Codex's currentHash, and
    nothing is written when the current hash cannot be observed.
    New tables are appended and an existing table changes only its hash
    lines, so comments and every other table stay unchanged."""
    config_path = user_home / "config.toml"
    if not config_path.is_file():
        return 0
    candidates: dict[str, set[tuple[str, str | None]]] = {}
    for home in homes:
        for key, entry in _approved_hooks_from_home(home).items():
            candidates.setdefault(key, set()).add(
                (entry["trusted_hash"], entry.get("trusted_content_hash")))
    if not candidates:
        return 0
    observed = _current_hook_hashes(user_home, cwd or user_home)
    if not observed:
        return 0
    with _hook_approval_lock(config_path):
        text = config_path.read_text(encoding="utf-8")
        existing = _parse_hook_state(text)
        updates = {}
        for key, options in candidates.items():
            if len(options) != 1:
                continue
            trusted_hash, content_hash = next(iter(options))
            current_hashes = observed.get(key)
            if current_hashes is None:
                continue
            definition, current_content = current_hashes
            if trusted_hash != definition:
                continue
            # The content hash is part of the approval when Codex reports it;
            # a candidate that omits or differs from it is not current.
            if current_content is not None and content_hash != current_content:
                continue
            if current_content is None and content_hash is not None:
                continue
            current = existing.get(key)
            if (isinstance(current, dict) and current.get("trusted_hash") == trusted_hash
                    and current.get("trusted_content_hash") == content_hash):
                continue
            entry = {"trusted_hash": trusted_hash}
            if content_hash is not None:
                entry["trusted_content_hash"] = content_hash
            updates[key] = entry
        if not updates:
            return 0
        updated = _apply_hook_updates(text, existing, updates)
        state = _parse_hook_state(updated)
        if any(state.get(key, {}).get("trusted_hash") != entry["trusted_hash"]
               or state.get(key, {}).get("trusted_content_hash")
               != entry.get("trusted_content_hash")
               for key, entry in updates.items()):
            raise ValueError("hook approval update did not apply")
        _write_user_hook_config(config_path, updated)
    return len(updates)


def carry_child_hook_approvals(
    runtime_dir: Path, agent_name: str, *, user_home: Path | None = None
) -> int:
    """Carry one child's human approvals, for cleanup before its home is removed."""
    home = _paths(runtime_dir, agent_name)[2]
    target = _source_home(home, user_home)
    return _carry_hook_approvals(target, [home]) if target is not None else 0


def carry_sibling_hook_approvals(
    runtime_dir: Path, user_home: Path, *, exclude: str | set[str] = "",
    cwd: Path | None = None,
) -> int:
    """Carry approvals from existing children before a new one is built."""
    excluded = {exclude} if isinstance(exclude, str) else set(exclude)
    try:
        homes = [
            entry for entry in sorted((runtime_dir / "child-agents").iterdir())
            if entry.name.endswith(".codex-home") and not entry.name.startswith(".")
            and entry.name[:-len(".codex-home")] not in excluded and entry.is_dir()
        ]
    except OSError:
        return 0
    return _carry_hook_approvals(user_home, homes, cwd=cwd)


def _checked_home_hook_state(
    runtime: Path, name: str, project_key: str, runner: Path, *, active: bool
) -> dict[str, dict] | None:
    config = _checked_home_config(runtime, name, project_key, runner, active=active)
    approvals = _hook_state(config) if config is not None else None
    if approvals is None:
        return None
    result = {}
    hash_fields = ("trusted_hash", "trusted_content_hash")
    for key, entry in approvals.items():
        if (not isinstance(entry, dict) or ("enabled" in entry and type(entry["enabled"]) is not bool)
                or any(field in entry and (not isinstance(entry[field], str)
                       or re.fullmatch(r"sha256:[0-9a-f]{64}", entry[field]) is None) for field in hash_fields)):
            return None
        if "trusted_hash" in entry or entry.get("enabled") is False:
            result[key] = {k: entry[k] for k in (*hash_fields, "enabled") if k in entry}
    return result


def _codex_workspace(path: Path) -> dict | None:
    try:
        if path.is_absolute():
            resolved = path.resolve(strict=True)
            info = resolved.stat()
            if stat.S_ISDIR(info.st_mode):
                return {"path": os.fspath(resolved), "file_id": [info.st_dev, info.st_ino]}
    except (OSError, RuntimeError):
        pass
    return None


def _codex_linked_repo(work_dir: Path) -> dict | None:
    linked = _linked_worktree(work_dir)
    if linked and linked[1].name == ".git":
        common = _codex_workspace(linked[1])
        root = _codex_workspace(linked[1].parent)
        if common and root:
            return {**root, "git_file_id": common["file_id"]}
    return None


def _restore_codex_workspace_trust(config: dict, work_dir: Path | None, retained: dict | None) -> None:
    if work_dir is None or not isinstance(retained, dict):
        return
    workspace = _codex_workspace(work_dir)
    if workspace is None or workspace != retained.get("workspace", retained):
        return
    projects = config.setdefault("projects", {})
    if not isinstance(projects, dict):
        return
    restored_path = Path(workspace["path"])
    repo = _codex_linked_repo(restored_path)
    revoked_keys = [work_dir, restored_path, *restored_path.parents]
    if repo:
        repo_path = Path(repo["path"])
        revoked_keys.extend((repo_path, *repo_path.parents))
    for path in revoked_keys:
        entry = projects.get(os.fspath(path))
        if isinstance(entry, dict) and entry.get("trust_level") == "untrusted":
            return
    approved = [workspace["path"]] if workspace == retained or retained.get("cwd") is True else []
    if repo and retained.get("repo") == repo:
        approved.append(repo["path"])
    for key in approved:
        entry = projects.setdefault(key, {})
        if isinstance(entry, dict):
            entry.setdefault("trust_level", "trusted")


def _inherit_parent_hook_trust(
    text: str, runtime: Path, parent: str, child: str, project_key: str, runner: Path,
    *, user_hook_paths: set[str],
) -> str:
    """Carry existing human decisions only; unavailable parents add no trust."""
    if not parent or parent == child or not PROXY_AGENT_NAME.fullmatch(parent):
        return text
    descriptor = None
    try:
        _state, _token, _home, _mcp, lock = _paths(runtime, parent)
        # The child lock is already held. Never create/repair a parent lock or
        # wait for it: another child can be generating that very parent's home.
        descriptor = os.open(lock, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
        locked = os.fstat(descriptor)
        current = lock.lstat()
        if ((locked.st_dev, locked.st_ino) != (current.st_dev, current.st_ino)
                or not stat.S_ISREG(locked.st_mode) or locked.st_uid != os.getuid()
                or stat.S_IMODE(locked.st_mode) & 0o077 or locked.st_nlink != 1):
            return text
        approvals = _checked_home_hook_state(runtime, parent, project_key, runner, active=True)
        if not approvals or (lock.lstat().st_dev, lock.lstat().st_ino) != (locked.st_dev, locked.st_ino):
            return text
        child_home = _paths(runtime, child)[2]
        own = _checked_home_hook_state(runtime, child, project_key, runner, active=False) if os.path.lexists(child_home) else {}
        if own is None:
            return text
        config = _toml().loads(text)
        hooks = config.setdefault("hooks", {})
        if not isinstance(hooks, dict) or not isinstance(hooks.get("state", {}), dict):
            return text
        target = hooks.setdefault("state", {})
        for key, entry in approvals.items():
            # User hook aliases are evaluated against the current source home.
            if key.rsplit(":", 3)[0] in user_hook_paths:
                continue
            if entry.get("enabled") is False or "trusted_hash" not in entry:
                continue
            existing = target.get(key, {})
            if not isinstance(existing, dict) or existing.get("enabled") is False:
                continue
            target[key] = own[key] if own.get(key, {}).get("enabled") is False else entry
        return _emit_toml(config)
    except (OSError, ValueError, UnicodeError):
        return text
    finally:
        if descriptor is not None:
            os.close(descriptor)



def _observed_local_hook_trust(home: Path, cwd: Path) -> list[dict]:
    api = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/codex_plugin_trust.py"))
    binary = os.environ.get("AGENTSTACK_CODEX_BIN") or shutil.which("codex")
    if not binary:
        return []
    with api["AppServer"](binary, home, cwd, timeout=5) as server:
        reply = server.request("hooks/list", {"cwds": [str(cwd)]})
    data = reply.get("data")
    if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0].get("hooks"), list):
        return []
    return data[0]["hooks"]


def _prefer_current_user_plugin_trust(config: dict, source: Path, work_dir: Path | None) -> None:
    """Use the operator's current ORRERY approval for this same plugin cache."""
    home = Path.home() / ".codex"
    local_plugins = home / "plugins"
    try:
        if (source / "plugins").resolve(strict=True) != local_plugins.resolve(strict=True):
            return
        local = _toml().loads(_read_private(home / "config.toml", "user hook approval", 1024 * 1024).decode())
        declared = local.get("hooks", {}).get("state", {})
        plugins = config.get("plugins", {})
        current = config.get("hooks", {}).get("state", {})
        if not isinstance(declared, dict) or not isinstance(current, dict) or not isinstance(plugins, dict):
            return
        hash_fields = ("trusted_hash", "trusted_content_hash")
        candidates = {}
        for key, approval in declared.items():
            plugin = key.split(":", 1)[0]
            existing = current.get(key, {})
            if (not plugin.startswith("agentstack-codex-app@") or not plugins.get(plugin, {}).get("enabled")
                    or not isinstance(existing, dict) or existing.get("enabled") is False
                    or not isinstance(approval, dict) or approval.get("enabled") is False
                    or "trusted_hash" not in approval):
                continue
            hashes = {field: approval[field] for field in hash_fields if field in approval}
            if not all(isinstance(value, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", value)
                       for value in hashes.values()):
                continue
            if all(existing.get(field) == approval.get(field) for field in hash_fields):
                continue
            candidates[key] = (plugin, hashes)
        if not candidates:
            return
        for hook in _observed_local_hook_trust(home, (work_dir or source).resolve()):
            key = hook.get("key")
            if key not in candidates or hook.get("trustStatus") != "trusted" or hook.get("enabled") is not True:
                continue
            plugin, hashes = candidates[key]
            observed = hook.get("currentHash")
            if not isinstance(observed, str):
                continue
            definition, _, content = observed.partition("/")
            path = hook.get("sourcePath")
            if (hook.get("pluginId") == plugin and hashes["trusted_hash"] == definition
                    and hashes.get("trusted_content_hash", content) == content and isinstance(path, str)
                    and Path(path).resolve().is_relative_to(local_plugins.resolve())):
                target = config.setdefault("hooks", {}).setdefault("state", {})
                target[key] = {**hashes, "enabled": True}
    except (OSError, ValueError, TypeError, AttributeError, KeyError, RuntimeError):
        # Let Codex assess its existing approval when no current proof is available.
        return


def _linked_user_hook_paths(linked_hooks: Path) -> set[str]:
    try:
        if not linked_hooks.is_file():
            return set()
        source = linked_hooks.readlink()
        if not source.is_absolute():
            source = linked_hooks.parent / source
        # Codex canonicalizes its home separately from the hook manifest.
        return {
            os.fspath(source),
            os.fspath(source.parent.resolve(strict=True) / source.name),
            os.fspath(linked_hooks.resolve(strict=True)),
        }
    except (OSError, RuntimeError):
        return set()


def _looks_like_generated_codex_home(home: Path) -> bool:
    return ((home.parent.name == "child-agents" and home.name.endswith(".codex-home"))
            or os.path.lexists(home / CODEX_USER_HOOK_COPIES))


def _verified_generated_hook_link(home: Path) -> tuple[Path, Path] | None:
    if home.parent.name != "child-agents" or not home.name.endswith(".codex-home"):
        return None
    for directory, unsafe_mode in ((home, 0o077), (home.parent, 0o022), (home.parent.parent, 0o022)):
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & unsafe_mode:
            return None
    record = _read_user_hook_copy_record(home)
    if record is None or record.get("home") != os.fspath(home):
        return None
    link = (home / "hooks.json").readlink()
    if not link.is_absolute():
        link = home / link
    # Resolve the source directory, leaving the operator's manifest link intact.
    target = link.parent.resolve(strict=True) / link.name
    if link.name != "hooks.json" or record.get("source") != os.fspath(target):
        return None
    return link, target


def _generated_hook_source(source: Path) -> tuple[set[str], Path | None] | None:
    """Find the non-generated source of a managed home's hooks link.

    A generated config is a snapshot, not current evidence of the operator's
    approval. Follow only the generated homes' own hooks links; never infer an
    operator home from a manifest's ultimate target.
    """
    aliases: set[str] = set()
    try:
        current = source / "hooks.json"
        if not (_looks_like_generated_codex_home(source)
                or _looks_like_generated_codex_home(source.resolve(strict=True))):
            return None
        seen: set[Path] = set()
        for _ in range(40):
            current = Path(os.path.abspath(current))
            parent = current.parent.resolve(strict=True)
            aliases.update((os.fspath(current), os.fspath(parent / current.name)))
            if parent in seen:
                return aliases, None
            seen.add(parent)
            if not (_looks_like_generated_codex_home(current.parent)
                    or _looks_like_generated_codex_home(parent)):
                try:
                    aliases.add(os.fspath(current.resolve(strict=True)))
                except (OSError, RuntimeError):
                    pass
                return aliases, parent
            if current.name != "hooks.json":
                return aliases, None
            verified = _verified_generated_hook_link(parent)
            if verified is None:
                return aliases, None
            link, current = verified
            aliases.add(os.fspath(link))
        return aliases, None
    except (OSError, RuntimeError):
        return aliases, None


def _matches_hook_manifest_path(key: str, paths: set[str]) -> bool:
    name = key.rsplit(":", 3)[0]
    if name in paths:
        return True
    path = Path(name)
    if not path.is_absolute():
        return False
    try:
        # The destination or its manifest may not exist during a rebuild.
        if os.fspath(path.parent.resolve() / path.name) in paths:
            return True
        return os.fspath(path.resolve(strict=True)) in paths
    except (OSError, RuntimeError, ValueError):
        return False


def _refresh_generated_user_hook_state(config: dict, paths: set[str],
                                       source_home: Path | None) -> None:
    state = _hook_state(config)
    if state is None:
        return
    for key in list(state):
        if _matches_hook_manifest_path(key, paths):
            del state[key]
    if source_home is None:
        return
    try:
        current = _toml().loads(_read_private(source_home / "config.toml", "user hook approval", 1024 * 1024).decode())
        current_state = _hook_state(current)
        if current_state is not None:
            for key, entry in current_state.items():
                if key.rsplit(":", 3)[0] in paths:
                    state[key] = entry
    except (OSError, ValueError, UnicodeError):
        pass  # Unavailable current approval must never revive a stale grant.


def _hook_decision_digest(entry: dict) -> str:
    # Codex can write the default enabled value explicitly when saving config.
    decision = {key: entry[key] for key in ("trusted_hash", "trusted_content_hash") if key in entry}
    decision["enabled"] = entry.get("enabled", True)
    return hashlib.sha256(_toml_value(decision).encode()).hexdigest()


def _read_user_hook_copy_record(home: Path) -> dict | None:
    try:
        raw = _read_private(home / CODEX_USER_HOOK_COPIES, "user hook copy record", 1024 * 1024,
                            single_link=True)
        record = json.loads(raw)
        if not isinstance(record, dict) or type(record.get("version")) is not int or record["version"] != 1:
            return None
        copies = record.get("entries")
        if isinstance(copies, dict) and all(
            isinstance(key, str) and (value is None or
                isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value))
            for key, value in copies.items()
        ):
            return record
    except (OSError, ValueError):
        pass
    return None


def _previous_user_hook_copies(home: Path) -> dict[str, str | None] | None:
    record = _read_user_hook_copy_record(home)
    return record["entries"] if record is not None else None


def _discovered_user_hook_keys(manifest: Path, target: str) -> set[str]:
    """Record manifest entries even when the source has not approved them."""
    try:
        with manifest.open("rb") as stream:
            raw = stream.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            return set()
        data = json.loads(raw)
        hooks = data.get("hooks") if isinstance(data, dict) else None
        if not isinstance(hooks, dict):
            return set()
        result = set()
        for event, groups in hooks.items():
            if not isinstance(event, str) or not re.fullmatch(r"[A-Z][A-Za-z0-9]*", event) or not isinstance(groups, list):
                continue
            event_name = re.sub(r"(?<!^)(?=[A-Z])", "_", event).lower()
            for group_index, group in enumerate(groups):
                handlers = group.get("hooks") if isinstance(group, dict) else None
                if not isinstance(handlers, list):
                    continue
                for handler_index, handler in enumerate(handlers):
                    if isinstance(handler, dict) and handler.get("type") == "command" and isinstance(handler.get("command"), str):
                        result.add(f"{target}:{event_name}:{group_index}:{handler_index}")
        return result
    except (OSError, ValueError, UnicodeError, RecursionError):
        return set()


def _child_user_hook_decisions(state: dict, child_paths: set[str], target: str) -> dict[str, dict]:
    decisions: dict[str, dict] = {}
    for key, entry in state.items():
        parts = key.rsplit(":", 3)
        if len(parts) != 4 or parts[0] not in child_paths or not isinstance(entry, dict):
            continue
        target_key = ":".join((target, *parts[1:]))
        # An explicit disable on either spelling must beat a stale approval.
        existing = decisions.get(target_key)
        if existing is not None and existing.get("enabled") is False:
            continue
        decision = entry if entry.get("enabled") is False else state.get(target_key, entry)
        if isinstance(decision, dict):
            decisions[target_key] = decision
    return decisions


def _rekey_user_hook_state(
    config: dict, source_paths: set[str], target: str, home: Path, previous: dict | None,
    discovered: set[str], *, standalone: bool = False,
) -> dict[str, str | None]:
    """Carry decisions to the path Codex opens and record the automatic copies."""
    state = _hook_state(config)
    if state is None:
        return {}

    child_paths = {target, os.fspath(home.absolute() / "hooks.json")}
    decisions = _child_user_hook_decisions(state, child_paths, target) if source_paths else {}
    preserved_baselines = {}
    if previous is not None:
        previous_copies = _previous_user_hook_copies(home)
        previous_decisions = _child_user_hook_decisions(_hook_state(previous) or {}, child_paths, target)
        for key, entry in previous_decisions.items():
            local_disable = entry.get("enabled") is False
            if (standalone or not source_paths) and not local_disable:
                continue
            if previous_copies is None or key not in previous_copies:
                # Older homes have no proof that a grant came from child review.
                if not local_disable and "trusted_hash" in entry:
                    continue
                if local_disable:
                    source_entry = decisions.get(key, {})
                    if ("trusted_hash" not in entry or
                            source_entry.get("trusted_hash") != entry["trusted_hash"]):
                        entry = {"enabled": False}
            elif previous_copies.get(key) == _hook_decision_digest(entry):
                continue  # Re-evaluate copies using today's source decisions.
            else:
                # Retain the last known automatic baseline across later builds;
                # a changed decision remains distinguishable from an auto-copy.
                preserved_baselines[key] = previous_copies[key]
            if local_disable:
                # In particular, do not record a legacy or newly discovered
                # local disable as an automatic copy of the source decision.
                preserved_baselines[key] = None
            if decisions.get(key, {}).get("enabled") is not False:
                decisions[key] = {"enabled": False} if standalone or not source_paths else entry

    carried: dict[str, dict | None] = {}
    for key, entry in state.items():
        parts = key.rsplit(":", 3)
        if len(parts) != 4 or parts[0] not in source_paths or not isinstance(entry, dict):
            continue
        new_key = ":".join((target, *parts[1:]))
        # Compare all aliases before selecting a decision that can be copied.
        current = carried.setdefault(new_key, entry)
        if current != entry:
            carried[new_key] = ({"enabled": False} if entry.get("enabled") is False
                                or (current is not None and current.get("enabled") is False) else None)
    copies = dict(preserved_baselines)
    for key, entry in carried.items():
        if entry is None or decisions.get(key, {}).get("enabled") is False:
            continue
        # An operator's current disable applies to the shared hook even
        # when the child previously approved it independently.
        disabled = entry.get("enabled") is False
        if not disabled and (key in decisions or key in state):
            continue
        if disabled or isinstance(entry.get("trusted_hash"), str):
            decisions[key] = entry
            copies[key] = _hook_decision_digest(entry)
    if decisions:
        target_state = config.setdefault("hooks", {}).setdefault("state", {})
        for key, entry in decisions.items():
            if isinstance(target_state.get(key, {}), dict):
                target_state[key] = entry
    # A null baseline records that no automatic decision was applied. This
    # differs from having no record of the discovered hook at all.
    for key in discovered:
        if key not in copies:
            entry = state.get(key)
            copies[key] = _hook_decision_digest(entry) if isinstance(entry, dict) else None
    return copies


def _adopt_archived_sessions(home: Path, source: Path) -> None:
    """Move archives one file at a time, or stop without changing them."""
    archived = home / "archived_sessions"
    destination = source / "archived_sessions"
    try:
        home_real = home.resolve()
        destination_real = destination.resolve()
    except (OSError, RuntimeError) as exc:
        raise ValueError(
            f"could not resolve the shared Codex archive path {destination}: {exc}"
        ) from exc
    if destination_real == home_real or home_real in destination_real.parents:
        raise ValueError(
            "the shared Codex archive path resolves inside the generated home: "
            f"{destination}"
        )
    try:
        info = archived.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        return
    with os.scandir(archived) as scan:
        entries = list(scan)
    if not entries:
        return
    try:
        destination.mkdir(mode=0o700, exist_ok=True)
    except OSError as exc:
        raise ValueError(
            f"could not create the shared Codex archive directory {destination}: {exc}"
        ) from exc
    if not destination.is_dir():
        raise ValueError(
            f"the shared Codex archive path is not a directory: {destination}"
        )
    for entry in entries:
        target = destination / entry.name
        try:
            os.link(entry.path, target)
        except OSError as exc:
            raise ValueError(
                f"could not move archived Codex session {entry.name!r} to "
                f"{destination}: {exc}"
            ) from exc
        try:
            os.unlink(entry.path)
        except OSError as exc:
            raise ValueError(
                f"could not remove archived Codex session {entry.name!r} after "
                f"linking it to {destination}: {exc}"
            ) from exc


def _state_marks_standalone(runtime_dir: Path, child: str) -> bool:
    """The explicit flag spawn persisted before building this child's home."""

    path = runtime_dir / "child-agents" / f"{child}.json"
    try:
        state = json.loads(_read_private(path, "child state", MAX_STATE_BYTES))
    except (OSError, ValueError, UnicodeDecodeError):
        return False
    return isinstance(state, dict) and state.get("standalone") is True


def _build_home_unlocked(
    *,
    home: Path,
    source: Path,
    runner: Path,
    child: str,
    project_key: str,
    token_file: Path,
    mcp_url: str,
    mail_env: str,
    runtime_dir: Path,
    bearer_mode: str,
    python_bin: str,
    mcp_profile: str,
    overlay_setting: str = "",
    parent_agent: str = "",
    work_dir: Path | None = None,
    screen_generation: str = "",
    workspace_trust: dict | None = None,
    standalone: bool = False,
) -> Path:
    if not SAFE_NAME.fullmatch(child) or mcp_profile not in MCP_PROFILES:
        raise ValueError("invalid child identity or MCP profile")
    if parent_agent and not PROXY_PARENT_AGENT.fullmatch(parent_agent):
        raise ValueError("the parent agent name cannot be given to the Mail proxy")
    # A spawn's explicit standalone flag is in its child state; reading it does
    # not turn this into a top-level build (which has no child state).
    standalone_binding = standalone or _state_marks_standalone(runtime_dir, child)
    # Child launches must apply the selected tools on both spawn and resume.
    # Standalone launches keep the user's tool settings.
    tools = None if standalone else _child_tools()
    tools_spec = None
    if tools is not None:
        record = tools_record_path(runtime_dir, child)
        if record.exists() or record.is_symlink():
            try:
                tools_spec = tools.read_codex_record(os.fspath(record))
            except tools.ToolsError as exc:
                raise ValueError(str(exc)) from exc
    if tools_spec is not None and tools_spec["base"] == "mail-only" and mcp_profile != "orrery-only":
        raise ValueError("the tools record says mail-only but the MCP profile is " + mcp_profile)
    if not source.is_dir() or not runner.is_file() or not os.access(runner, os.X_OK):
        raise ValueError("current Codex home or MCP proxy is unavailable")
    saved_token = _read_private(token_file, "canonical registration credential", MAX_TOKEN_BYTES)
    if standalone:
        registered_token = os.environ.get("AGS_REGISTERED_REGISTRATION_TOKEN")
        if not registered_token or not hmac.compare_digest(saved_token, os.fsencode(registered_token)):
            raise ValueError("saved owner credential does not match the Codex registration")
    if home.resolve() == source.resolve():
        raise ValueError("generated and source Codex homes must differ")
    # Before this child copies the user's config, keep approvals a human gave
    # in a living sibling: child A's approval must reach child B without A
    # having to end first. This only edits the user's config, never the child's.
    if not _looks_like_generated_codex_home(source):
        try:
            carry_sibling_hook_approvals(
                runtime_dir, source,
                exclude={child, parent_agent} if parent_agent else {child},
                cwd=work_dir or source)
        except Exception as exc:  # A failed carry must never stop a child launch.
            print("child_resume: warning: could not carry sibling Codex hook approvals: "
                  + str(exc), file=os.sys.stderr)

    # A user who only runs Codex through children may have no history yet.
    # Create shared storage before listing the source, otherwise Codex writes
    # real data into the disposable child home and cleanup removes it (#123).
    # Archived rollouts follow the same rule: if the shared home has no
    # archived_sessions, Codex stores them in CODEX_HOME and a rebuild would
    # discard them (#857).
    _adopt_archived_sessions(home, source)
    (source / "sessions").mkdir(mode=0o700, exist_ok=True)
    archive_linked = True
    try:
        (source / "archived_sessions").mkdir(mode=0o700, exist_ok=True)
        if not (source / "archived_sessions").is_dir():
            raise NotADirectoryError(
                f"not a directory: {source / 'archived_sessions'}"
            )
    except OSError as exc:
        archive_linked = False
        print(
            "child_resume: warning: could not create the shared Codex archive "
            f"directory {source / 'archived_sessions'}: {exc}; "
            "continuing without an archive link",
            file=os.sys.stderr,
        )
    for name in ("history.jsonl", "session_index.jsonl"):
        try:
            fd = os.open(source / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            # Existing records (including read-only files and symlinks) belong
            # to the user. Do not open them or change their metadata.
            continue
        else:
            os.close(fd)

    home.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(home.parent, 0o700)
    temporary = Path(tempfile.mkdtemp(prefix=f".{child}.codex-home.", dir=home.parent))
    try:
        os.chmod(temporary, 0o700)
        sandbox_metadata = {".git", ".agents", ".codex", CODEX_USER_HOOK_COPIES,
                            CODEX_PRODUCT_HOOK_STATE, CODEX_SOURCE_HOME_RECORD}
        rules = None if standalone else codex_child_exec_rules()
        managed_source = (_looks_like_generated_codex_home(source)
                          or _looks_like_generated_codex_home(source.resolve(strict=True)))
        inherited_rules = source / "rules"
        inherited_guard = managed_source and os.path.lexists(inherited_rules / CODEX_CHILD_RULES)
        if rules is not None or (standalone and inherited_guard):
            sandbox_metadata.add("rules")
            install_codex_child_exec_rules(temporary, rules, inherited=inherited_rules,
                                           inherited_managed=managed_source)
        for entry in source.iterdir():
            if entry.name == "config.toml" or entry.name in sandbox_metadata:
                continue
            if entry.name == "archived_sessions" and not archive_linked:
                continue
            os.symlink(entry, temporary / entry.name)

        lines: list[str] = []
        skipping = False
        claimed: list[str] = []
        plugin_ids: list[str] = []
        config_source = source / "config.toml"
        text = config_source.read_text(encoding="utf-8") if config_source.exists() else ""
        try:
            initial_hook_state = _hook_state(_toml().loads(text)) or {}
        except (_toml().TOMLDecodeError, ValueError):
            initial_hook_state = {}
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("["):
                header = stripped.strip("[]").strip()
                server = ""
                if header.startswith("mcp_servers."):
                    server = header[len("mcp_servers.") :].split(".")[0]
                name = server.strip('"')
                plugin_id = _plugin_name(header)
                if plugin_id.startswith("agentstack-codex-app@"):
                    if plugin_id not in plugin_ids:
                        plugin_ids.append(plugin_id)
                    plugin_prefix = "plugins." + _toml_string(plugin_id)
                    skipping = header.startswith(plugin_prefix + ".mcp_servers.agentstack")
                else:
                    skipping = False
                if name and (_looks_like_agent_mail(name) or name == "agentstack"):
                    skipping = True
                if skipping and name and name not in claimed:
                    claimed.append(name)
            if not skipping:
                lines.append(line)
        if not claimed:
            claimed = ["orrery-mail"]
        elif "orrery-mail" not in claimed:
            claimed.append("orrery-mail")
        if "agentstack" not in claimed:
            claimed.append("agentstack")

        lines.append("")
        if standalone:
            lines.append("# ORRERY Mail uses a local proxy bound to this agent's registration.")
        else:
            lines.extend([
                "# Written by spawn_child.sh: this child talks to ORRERY Mail through the",
                "# local proxy, which authenticates every call with the child's own token.",
            ])
        for plugin_id in plugin_ids:
            lines.extend(
                [
                    "",
                    "[plugins." + _toml_string(plugin_id) + ".mcp_servers.agentstack]",
                    "enabled = false",
                ]
            )
        proxy_tools = PARENTLESS_APPROVED_TOOLS if standalone_binding else CHILD_PROXY_TOOLS
        for name in claimed:
            key = "mcp_servers." + _toml_string(name)
            lines.extend(
                [
                    "",
                    "[" + key + "]",
                    "command = " + _toml_string(os.fspath(runner)),
                    "args = []",
                    "",
                    "[" + key + ".env]",
                    "AGENTSTACK_PROXY_AGENT_NAME = " + _toml_string(child),
                    "AGENTSTACK_PROXY_TOKEN_FILE = " + _toml_string(os.fspath(token_file)),
                    "AGENTSTACK_PROXY_PROGRAM = " + _toml_string("codex"),
                    "AGENTSTACK_PROJECT_KEY = " + _toml_string(project_key),
                    "AGENTSTACK_MCP_URL = " + _toml_string(mcp_url),
                    "AGENTSTACK_MAIL_ENV = " + _toml_string(mail_env),
                    "AGENTSTACK_MAIL_HTTP_BEARER_MODE = " + _toml_string(bearer_mode),
                    "AGENTSTACK_RUNTIME_DIR = " + _toml_string(os.fspath(runtime_dir)),
                ]
            )
            # The proxy reports this as lineage.parent_agent (standalone: none).
            if parent_agent:
                lines.append("AGENTSTACK_PROXY_PARENT_AGENT = " + _toml_string(parent_agent))
            if standalone_binding:
                lines.append('AGENTSTACK_PROXY_STANDALONE = "1"')
            if python_bin:
                lines.append("AGENTSTACK_PYTHON = " + _toml_string(python_bin))
            lines.append(
                "AGENTSTACK_CODEX_APP_RUNTIME_DIR = "
                + _toml_string(os.fspath(home / "proxy-runtime"))
            )
            for tool_name in proxy_tools:
                lines.extend(
                    [
                        "",
                        "[" + key + ".tools." + _toml_string(tool_name) + "]",
                        'approval_mode = "approve"',
                    ]
                )
        config_text = "\n".join(lines) + "\n"
        if overlay_setting.strip():
            try:
                overlay = _toml().loads(
                    Path(overlay_setting).read_text(encoding="utf-8")
                )
                config = _toml().loads(config_text)
                _drop_protected_overlay_tables(overlay)
                _deep_merge(config, overlay)
                candidate = _emit_toml(config)
                _toml().loads(candidate)
                config_text = candidate
            except Exception as exc:
                print(
                    "[child-resume] warning: could not apply Codex child config overlay "
                    + _toml_string(overlay_setting)
                    + ": "
                    + str(exc)
                    + "; continuing without it",
                    file=os.sys.stderr,
                )
        # Interpret final operator disable decisions before carrying approvals
        # or giving the same checkout's hooks their worktree path.
        source_paths = _linked_user_hook_paths(temporary / "hooks.json")
        generated_source = _generated_hook_source(source) if managed_source else None
        aliases, source_home = generated_source or (set(), None)
        if source_paths:
            source_paths.update(aliases)
        # Resolve the destination directory while retaining the lexical alias.
        hook_target = os.fspath(home.parent.resolve(strict=True) / home.name / "hooks.json")
        user_hook_paths = source_paths | aliases | {hook_target, os.fspath(home.absolute() / "hooks.json")}
        config_text = _inherit_parent_hook_trust(config_text, runtime_dir, parent_agent,
                                                 child, project_key, runner, user_hook_paths=user_hook_paths)
        config = _toml().loads(config_text)
        if generated_source is not None:
            _refresh_generated_user_hook_state(config, user_hook_paths, source_home if source_paths else None)
        _prefer_current_user_plugin_trust(config, source, work_dir)
        previous = None
        if home.exists():
            previous = _checked_home_config(
                runtime_dir, child, project_key, runner, active=False,
                standalone_token=saved_token if standalone else None,
            )
        copies = {}
        if source_paths or previous is not None:
            discovered = _discovered_user_hook_keys(temporary / "hooks.json", hook_target) if source_paths else set()
            copies = _rekey_user_hook_state(config, source_paths, hook_target, home, previous,
                                            discovered, standalone=standalone)
        if source_paths or copies:
            _atomic_json(temporary / CODEX_USER_HOOK_COPIES, {
                "version": 1, "entries": copies, "standalone": standalone,
                "home": os.fspath(Path(hook_target).parent),
                "source": os.fspath(source.resolve(strict=True) / "hooks.json"),
            })
        if config != _toml().loads(config_text):
            config_text = _emit_toml(config)
        carried = _worktree_hook_trust(config_text, work_dir)
        if carried:
            config_text += "\n".join(carried) + "\n"
        if mcp_profile == "orrery-only":
            config = _toml().loads(config_text)
            for name, server in config.get("mcp_servers", {}).items():
                if name == "agentstack" or _looks_like_agent_mail(name):
                    continue
                if isinstance(server, dict):
                    server["enabled"] = False
            for plugin_id, plugin in config.get("plugins", {}).items():
                if plugin_id.startswith("agentstack-codex-app@"):
                    continue
                if isinstance(plugin, dict):
                    plugin["enabled"] = False
            config_text = _emit_toml(config)
        config = _toml().loads(config_text)
        _restore_codex_workspace_trust(config, work_dir, workspace_trust)
        if tools is not None:
            try:
                selection = tools_spec or tools.normalize()
                managed_screen = tools.screen_definition(
                    selection, runtime_dir, project_key, child, screen_generation,
                    mail_env=mail_env,
                )
                tools.codex_apply(config, selection, managed_screen=managed_screen)
            except tools.ToolsError as exc:
                raise ValueError(str(exc)) from exc
        if _toml().loads(config_text) != config:
            config_text = _emit_toml(config)
            _toml().loads(config_text)
        product_hook_state = {}
        for key, entry in (_hook_state(config) or {}).items():
            if initial_hook_state.get(key) != entry and (approval := _approval(entry)):
                product_hook_state[key] = _hook_decision_digest(approval)
        if product_hook_state:
            _atomic_json(temporary / CODEX_PRODUCT_HOOK_STATE,
                         {"version": 1, "entries": product_hook_state})
        _atomic_bytes(temporary / CODEX_SOURCE_HOME_RECORD,
                      (os.fspath(source.resolve()) + "\n").encode())
        target = temporary / "config.toml"
        target.write_text(config_text, encoding="utf-8")
        os.chmod(target, 0o600)

        _remove_exact(home)
        os.replace(temporary, home)
        return home
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)


def _recorded_parent(state_path: Path) -> str:
    """The parent a launcher recorded for this child, or "" if none."""
    try:
        state = _load_state(state_path)
    except (ResumeStateError, OSError):
        return ""
    parent = state.get("parent_agent")
    if parent is None:
        return ""
    if not isinstance(parent, str) or not PROXY_PARENT_AGENT.fullmatch(parent):
        raise ValueError("the recorded parent name cannot be given to the Mail proxy")
    return parent


def build_home(
    *,
    home: Path,
    source: Path,
    runner: Path,
    child: str,
    project_key: str,
    token_file: Path,
    mcp_url: str,
    mail_env: str,
    runtime_dir: Path,
    bearer_mode: str,
    python_bin: str,
    mcp_profile: str,
    overlay_setting: str = "",
    parent_agent: str = "",
    work_dir: Path | None = None,
    screen_generation: str = "",
    standalone: bool = False,
) -> Path:
    """Build the canonical generated Codex home while holding its runtime lock."""

    _state, _token, expected_home, _mcp, lock_path = _paths(
        runtime_dir, child
    )
    if home.absolute() != expected_home.absolute():
        raise ValueError("generated Codex home is not canonical for this child")
    with _AgentLock(lock_path, exclusive=True):
        workspace_trust = None
        if standalone and os.path.lexists(_state):
            raise ValueError("the standalone Codex name already has child state")
        if _state.exists():
            state = _load_state(_state)
            _check_tools_change(state, _state)
            if (state.get("agent_name") == child and _same_project(state.get("project_key"), project_key)
                    and state.get("provider") == "codex" and state.get("retired_at")
                    and _retained_shape(state)):
                workspace_trust = state.get("codex_workspace_trust")
        if not standalone and not parent_agent:
            # A resume rebuilds the home without being told the parent; the
            # launcher recorded it in the child's state.
            parent_agent = _recorded_parent(_state)
        return _build_home_unlocked(
            home=home,
            source=source,
            runner=runner,
            child=child,
            project_key=project_key,
            token_file=token_file,
            mcp_url=mcp_url,
            mail_env=mail_env,
            runtime_dir=runtime_dir,
            bearer_mode=bearer_mode,
            python_bin=python_bin,
            mcp_profile=mcp_profile,
            overlay_setting=overlay_setting,
            parent_agent=parent_agent,
            work_dir=work_dir,
            screen_generation=screen_generation,
            workspace_trust=workspace_trust,
            standalone=standalone,
        )


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    recovery = sub.add_parser("rollback-tools-change")
    recovery.add_argument("--runtime-dir", required=True)
    recovery.add_argument("--agent-name", required=True)
    recovery.add_argument("--generation", required=True)
    active = sub.add_parser("prepare-active")
    active.add_argument("--runtime-dir", required=True)
    active.add_argument("--agent-name", required=True)
    active.add_argument("--project-key", required=True)
    active.add_argument("--mcp-profile", choices=sorted(MCP_PROFILES), default="inherit")
    active.add_argument("--codex-standalone", choices=("true", "false"), default="false")
    active.add_argument("--program", choices=sorted(CODEX_PROGRAMS | CLAUDE_PROGRAMS | HARNESS_PROGRAMS))
    active.add_argument("--generation")
    active.add_argument("--print-pane-launch-id", action="store_true")
    active.add_argument("--parent-agent")
    active.add_argument("--standalone", choices=("0", "1"))
    active.add_argument("--full-access", action="store_true")
    stage = sub.add_parser("stage-registration")
    stage.add_argument("--runtime-dir", required=True)
    stage.add_argument("--agent-name", required=True)
    stage.add_argument("--project-key", required=True)
    stage.add_argument("--program", required=True, choices=sorted(CODEX_PROGRAMS | CLAUDE_PROGRAMS | HARNESS_PROGRAMS))
    stage.add_argument("--generation", required=True)
    stage.add_argument("--source")
    stage.add_argument("--binding")
    stage.add_argument("--legacy-agent-id", type=int)
    stage.add_argument("--activate", action="store_true")
    stage.add_argument("--full-access", action="store_true")
    stage.add_argument("--parent-agent")
    stage.add_argument("--standalone", choices=("0", "1"))
    stage.add_argument("--mcp-profile", choices=sorted(MCP_PROFILES), default="inherit")
    finish = sub.add_parser("finish-registration")
    finish.add_argument("--runtime-dir", required=True)
    finish.add_argument("--agent-name", required=True)
    finish.add_argument("--generation", required=True)
    finish.add_argument("--rollback", action="store_true")
    finish.add_argument("--spawn-tools", type=json.loads)
    finish.add_argument("--spawn-chrome", action="store_true")
    legacy_finish = sub.add_parser("finish-legacy-migration")
    legacy_finish.add_argument("--runtime-dir", required=True)
    legacy_finish.add_argument("--agent-name", required=True)
    legacy_finish.add_argument("--generation", required=True)
    legacy_finish.add_argument("--rollback", action="store_true")
    eligibility = sub.add_parser("resume-eligibility")
    eligibility.add_argument("--runtime-dir", required=True)
    eligibility.add_argument("--agent-name", required=True)
    eligibility.add_argument("--agent-id", type=int, required=True)
    eligibility.add_argument("--project-key", required=True)
    eligibility.add_argument("--program", required=True)
    retired = sub.add_parser("mark-retired")
    retired.add_argument("--runtime-dir", required=True)
    retired.add_argument("--agent-name", required=True)
    retired.add_argument("--retention-days", type=int, required=True)
    retired.add_argument("--codex-work-dir", type=Path)
    retired.add_argument("--codex-runner", type=Path)
    begin = sub.add_parser("begin-resume")
    begin.add_argument("--runtime-dir", required=True)
    begin.add_argument("--agent-name", required=True)
    begin.add_argument("--agent-id", type=int, required=True)
    begin.add_argument("--project-key", required=True)
    begin.add_argument("--program", required=True)
    begin.add_argument("--mcp-profile", choices=sorted(MCP_PROFILES), default="inherit")
    cancel = sub.add_parser("cancel-resume")
    cancel.add_argument("--runtime-dir", required=True)
    cancel.add_argument("--agent-name", required=True)
    cancel.add_argument("--agent-id", type=int, required=True)
    cancel.add_argument("--project-key", required=True)
    purge = sub.add_parser("purge")
    purge.add_argument("--runtime-dir", required=True)
    purge.add_argument("--expired", action="store_true")
    purge.add_argument("agent_name", nargs="?")
    prune = sub.add_parser("prune-leases")
    prune.add_argument("--runtime-dir", required=True)
    write = sub.add_parser("write-lease")
    write.add_argument("--runtime-dir", required=True)
    write.add_argument("--agent-name", required=True)
    write.add_argument("--pid", type=int, required=True)
    lease = sub.add_parser("live-lease")
    lease.add_argument("--runtime-dir", required=True)
    lease.add_argument("--agent-name", required=True)
    lease.add_argument("--exclude-pid", type=int, default=None)
    discard = sub.add_parser("discard-generated")
    discard.add_argument("--runtime-dir", required=True)
    discard.add_argument("--agent-name", required=True)
    carry = sub.add_parser("carry-hook-approvals")
    carry.add_argument("--runtime-dir", required=True)
    carry.add_argument("--agent-name")
    carry.add_argument("--user-home", type=Path)
    build = sub.add_parser("build-home")
    for name in (
        "runtime-dir",
        "home",
        "source",
        "runner",
        "child",
        "project-key",
        "token-file",
        "mcp-url",
        "mail-env",
        "bearer-mode",
        "mcp-profile",
    ):
        build.add_argument("--" + name, required=True)
    build.add_argument("--python-bin", default="")
    build.add_argument("--overlay", default="")
    build.add_argument("--parent-agent", default="")
    build.add_argument("--work-dir", default="")
    build.add_argument("--standalone", action="store_true")
    build.add_argument("--screen-generation", default="")
    args = parser.parse_args()
    try:
        runtime = Path(getattr(args, "runtime_dir", "")).expanduser()
        if args.command == "rollback-tools-change":
            with tools_change_lock(Path(args.runtime_dir), args.agent_name):
                finish_tools_change(Path(args.runtime_dir), args.agent_name, args.generation, commit=False)
        elif args.command == "prepare-active":
            state = prepare_active_state(
                runtime,
                args.agent_name,
                project_key=args.project_key,
                mcp_profile=args.mcp_profile,
                program=args.program, generation=args.generation,
                parent_agent=args.parent_agent,
                codex_standalone=args.codex_standalone == "true",
                standalone=None if args.standalone is None else args.standalone == "1", full_access=args.full_access,
            )
            if args.print_pane_launch_id:
                print(state["pane_launch"]["launch_id"])
        elif args.command == "stage-registration":
            if args.activate and (args.standalone is None or args.parent_agent is None):
                parser.error("activation requires standalone and parent-agent")
            if bool(args.source) != bool(args.binding):
                parser.error("source and binding must be supplied together")
            path = stage_registration(
                runtime, args.agent_name, project_key=args.project_key, program=args.program,
                generation=args.generation, source=Path(args.source) if args.source else None,
                binding=Path(args.binding) if args.binding else None, legacy_agent_id=args.legacy_agent_id)
            if args.activate:
                # Restore the original files even when invoked without the launcher's EXIT trap.
                try:
                    prepare_active_state(
                        runtime, args.agent_name, project_key=args.project_key, program=args.program,
                        generation=args.generation, parent_agent=args.parent_agent,
                        mcp_profile=args.mcp_profile, codex_standalone=args.standalone == "1",
                        standalone=args.standalone == "1", full_access=args.full_access)
                except BaseException:
                    finish_registration(runtime, args.agent_name, generation=args.generation, rollback=True)
                    raise
            print(path)
        elif args.command == "finish-registration":
            spawn_tools = args.spawn_tools
            if spawn_tools is not None:
                spawn_tools["claude_chrome"] = args.spawn_chrome
            if not finish_registration(runtime, args.agent_name, generation=args.generation,
                                       rollback=args.rollback, spawn_tools=spawn_tools):
                print("child_resume: registration attempt is no longer pending; nothing changed", file=os.sys.stderr)
                return 3
        elif args.command == "finish-legacy-migration":
            if not finish_legacy_claude_migration(runtime, args.agent_name, generation=args.generation, rollback=args.rollback):
                print("child_resume: legacy migration is no longer pending; nothing changed", file=os.sys.stderr)
                return 3
        elif args.command == "resume-eligibility":
            print(resume_eligibility(runtime, args.agent_name, agent_id=args.agent_id,
                                     project_key=args.project_key, program=args.program))
        elif args.command == "prune-leases":
            prune_leases(runtime)
        elif args.command == "write-lease":
            # SessionStart also sweeps stale leases. A failed sweep must
            # not prevent recording the live CLI under the lease lock.
            try:
                prune_leases(runtime)
            except OSError:
                pass
            write_lease(runtime, args.agent_name, args.pid)
        elif args.command == "live-lease":
            if not SAFE_NAME.fullmatch(args.agent_name):
                return 2
            return 0 if live_lease(runtime, args.agent_name, exclude_pid=args.exclude_pid) else 1
        elif args.command == "mark-retired":
            print(
                "retained"
                if mark_retired(
                    runtime,
                    args.agent_name,
                    retention_days=args.retention_days,
                    codex_work_dir=args.codex_work_dir,
                    codex_runner=args.codex_runner,
                )
                else "delete"
            )
        elif args.command == "begin-resume":
            begin_resume(
                runtime,
                args.agent_name,
                agent_id=args.agent_id,
                project_key=args.project_key,
                program=args.program,
                mcp_profile=args.mcp_profile,
            )
        elif args.command == "cancel-resume":
            cancel_resume(
                runtime,
                args.agent_name,
                agent_id=args.agent_id,
                project_key=args.project_key,
            )
        elif args.command == "purge":
            if args.expired:
                if args.agent_name:
                    parser.error("agent_name cannot be used with --expired")
                for name in purge_expired(runtime):
                    print(name)
            else:
                if not args.agent_name:
                    parser.error("agent_name is required without --expired")
                if not purge_one(runtime, args.agent_name, reason="purged"):
                    raise ResumeStateError(
                        "credential_missing",
                        "no retained child resume material matched this identity",
                    )
                print(args.agent_name)
        elif args.command == "discard-generated":
            discard_generated(runtime, args.agent_name)
        elif args.command == "carry-hook-approvals":
            try:
                explicit = args.user_home.expanduser() if args.user_home else None
                if args.agent_name:
                    count = carry_child_hook_approvals(
                        runtime, args.agent_name, user_home=explicit)
                else:
                    home = explicit or Path(os.environ.get(
                        "CODEX_HOME", Path.home() / ".codex")).expanduser()
                    count = carry_sibling_hook_approvals(runtime, home)
                print(count)
            except Exception as exc:  # cleanup and launch log one line and continue.
                print("child_resume: warning: could not carry Codex hook approvals: "
                      + str(exc), file=os.sys.stderr)
                return 0
        elif args.command == "build-home":
            home = build_home(
                home=Path(args.home).expanduser(),
                source=Path(args.source).expanduser(),
                runner=Path(args.runner).expanduser(),
                child=args.child,
                project_key=args.project_key,
                token_file=Path(args.token_file).expanduser(),
                mcp_url=args.mcp_url,
                mail_env=args.mail_env,
                runtime_dir=runtime,
                bearer_mode=args.bearer_mode,
                python_bin=args.python_bin,
                mcp_profile=args.mcp_profile,
                overlay_setting=args.overlay,
                parent_agent=args.parent_agent,
                work_dir=Path(args.work_dir).expanduser() if args.work_dir else None,
                screen_generation=args.screen_generation,
                standalone=args.standalone,
            )
            print(home)
    except (OSError, ValueError, ResumeStateError) as exc:
        print(f"child_resume: {exc}", file=os.sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
