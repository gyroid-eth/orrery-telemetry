"""Owner-bound ORRERY Mail identity and fail-closed binding for OpenAI dots.

Only the operator CLI creates or retires the dedicated identity. Runtime calls
never register, recover, or read another mailbox. All state files are private
regular files, and every operation re-proves the binding before using Mail.
"""
from __future__ import annotations

import argparse
import fcntl
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import threading
import time
import uuid
from urllib.parse import urlsplit

from .model import DashboardError, MAX_JSON, ToolError

PROFILE_KIND = "orrery-dot-binding-v1"
CONNECTION_KIND = "orrery-mail-connection-v1"
CREATE_JOURNAL_KIND = "orrery-dot-create-v1"
CREATED_RECEIPT_KIND = "orrery-dot-created-v1"
PROGRAM = "orrery-dot"
PROGRAMS = {
    "orrery-dot": "Dedicated deterministic Mail identity for OpenAI dots",
    "orrery-muse": "Dedicated deterministic Mail identity for Meta Muse",
}
MODEL = "deterministic"
NAME = re.compile(r"[A-Za-z][A-Za-z0-9]{0,127}")
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
DEFAULT_LIMITS = {"per_minute": 5, "daily_count": 100, "message_bytes": 32768}
CEILING_LIMITS = {"per_minute": 10, "daily_count": 200, "message_bytes": 32768}
_PROFILE_REQUIRED = {"kind", "name", "agent_id", "project_key", "connection", "lock_path"}
_PROFILE_OPTIONAL = {"scope_policy", "send_limits", "program"}
_DASHBOARD_PATHS = frozenset({"/api/version", "/api/agents?days=30", "/api/peer-snapshot"})


class DotBindingError(ToolError):
    """Fixed, non-secret failure code at the binding boundary."""


def _private_dir(path: Path, code: str) -> None:
    try:
        info = path.lstat()
    except OSError:
        raise DotBindingError(code, "private directory is unavailable") from None
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077):
        raise DotBindingError(code, "directory must be owner-private (0700)")


def _read_private_text(path: Path, code: str, limit: int = 65536) -> str:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise DotBindingError(code, "private file is unavailable") from None
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_nlink != 1):
            raise DotBindingError(code, "file must be an owner-private regular file without links")
        chunks = bytearray()
        while len(chunks) <= limit:
            part = os.read(fd, min(65536, limit + 1 - len(chunks)))
            if not part:
                break
            chunks.extend(part)
        if len(chunks) > limit:
            raise DotBindingError(code, "private file is too large")
        return bytes(chunks).decode("utf-8")
    except UnicodeError:
        raise DotBindingError(code, "private file is not valid UTF-8") from None
    finally:
        os.close(fd)


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise DotBindingError("binding_invalid", "duplicate field in private profile")
        value[key] = item
    return value


def _read_private_json(path: Path, code: str) -> dict:
    try:
        value = json.loads(_read_private_text(path, code), object_pairs_hook=_unique_object)
    except DotBindingError:
        raise
    except (TypeError, ValueError):
        raise DotBindingError(code, "private profile is not valid JSON") from None
    if not isinstance(value, dict):
        raise DotBindingError(code, "private profile must be an object")
    return value


def _is_abs_string(value) -> bool:
    return isinstance(value, str) and bool(value) and Path(value).is_absolute()


def _string_list(value, *, allow_none: bool = True) -> list[str] | None:
    if value is None and allow_none:
        return None
    if not isinstance(value, list) or len(value) > 512:
        raise DotBindingError("binding_invalid", "scope policy lists must be bounded arrays")
    result = []
    for item in value:
        if (not isinstance(item, str) or not item or len(item) > 256
                or any(ord(c) < 32 or ord(c) == 127 for c in item)):
            raise DotBindingError("binding_invalid", "invalid scope policy entry")
        if item not in result:
            result.append(item)
    return result


def validate_binding_profile(value: object) -> dict:
    if not isinstance(value, dict):
        raise DotBindingError("binding_invalid", "binding profile must be an object")
    if set(value) - (_PROFILE_REQUIRED | _PROFILE_OPTIONAL) or not _PROFILE_REQUIRED <= set(value):
        raise DotBindingError("binding_invalid", "binding profile has missing or unexpected fields")
    if value.get("kind") != PROFILE_KIND:
        raise DotBindingError("binding_invalid", "unsupported binding profile kind")
    name = value.get("name")
    if not isinstance(name, str) or NAME.fullmatch(name) is None:
        raise DotBindingError("binding_invalid", "name must be a canonical ASCII alphanumeric name")
    agent_id = value.get("agent_id")
    if type(agent_id) is not int or agent_id <= 0 or agent_id >= 2**63:
        raise DotBindingError("binding_invalid", "agent_id must be a positive integer")
    for key in ("project_key", "connection", "lock_path"):
        if not _is_abs_string(value.get(key)):
            raise DotBindingError("binding_invalid", f"{key} must be an absolute path")
    if "scope_policy" in value:
        policy = value["scope_policy"]
        if not isinstance(policy, dict) or set(policy) - {"allowed_recipients", "allowed_machines"}:
            raise DotBindingError("binding_invalid", "invalid scope policy")
        for key in ("allowed_recipients", "allowed_machines"):
            if key in policy:
                _string_list(policy[key])
    if "send_limits" in value:
        limits = value["send_limits"]
        if not isinstance(limits, dict) or set(limits) - set(DEFAULT_LIMITS):
            raise DotBindingError("binding_invalid", "invalid send limits")
        for key, item in limits.items():
            if type(item) is not int or item <= 0 or item > CEILING_LIMITS[key]:
                raise DotBindingError("binding_invalid", f"{key} exceeds the allowed ceiling")
    if "program" in value:
        if value["program"] not in PROGRAMS:
            raise DotBindingError("binding_invalid", "unsupported binding program")
    return value


def binding_program(profile: dict) -> str:
    program = profile.get("program", PROGRAM)
    return program if program in PROGRAMS else PROGRAM


def scope_policy(profile: dict) -> dict:
    policy = profile.get("scope_policy") or {}
    return {
        "allowed_recipients": policy.get("allowed_recipients"),
        "allowed_machines": policy.get("allowed_machines"),
    }


def send_limits(profile: dict) -> dict:
    limits = dict(DEFAULT_LIMITS)
    limits.update(profile.get("send_limits") or {})
    return limits


def _recipient_allowed(profile: dict, machine: str, name: str) -> bool:
    policy = scope_policy(profile)
    machines = policy["allowed_machines"]
    if machines is not None:
        if machine.lower() not in {entry.lower() for entry in machines}:
            return False
    recipients = recipient_policy_entries(profile)
    if recipients is None:
        return True
    return any(entry_name == name and entry_machine.lower() == machine.lower()
               for entry_name, entry_machine in recipients)


def _parse_recipient_entry(raw: str):
    entry = raw.strip()
    if "@" not in entry:
        return entry, "local"
    parts = entry.split("@")
    if entry.startswith("@"):
        if len(parts) != 3 or not parts[1] or not parts[2]:
            return None
        return parts[1], parts[2]
    if len(parts) != 2:
        return None
    return parts[0], parts[1]


def recipient_policy_entries(profile: dict):
    recipients = scope_policy(profile)["allowed_recipients"]
    if recipients is None:
        return None
    entries = []
    for raw in recipients:
        parsed = _parse_recipient_entry(raw)
        if parsed is not None:
            entries.append(parsed)
    return entries


def recipient_allowed(profile: dict, machine: str, name: str) -> bool:
    return _recipient_allowed(profile, machine, name)


def _check_profile_parent(path: Path) -> None:
    parent = path.parent
    if not parent.exists():
        parent.mkdir(mode=0o700, parents=True)
    _private_dir(parent, "binding_permissions")


def write_binding_profile(
    path: Path | str,
    *,
    name: str,
    agent_id: int,
    project_key: str,
    connection: str,
    lock_path: str,
    scope_policy: dict | None = None,
    send_limits: dict | None = None,
    program: str | None = None,
) -> dict:
    path = Path(path)
    if not path.is_absolute():
        raise DotBindingError("binding_invalid", "binding profile path must be absolute")
    _check_profile_parent(path)
    if path.exists() or path.is_symlink():
        raise DotBindingError("binding_exists", "refusing to replace an existing binding profile")
    value = {
        "kind": PROFILE_KIND,
        "name": name,
        "agent_id": agent_id,
        "project_key": project_key,
        "connection": connection,
        "lock_path": lock_path,
    }
    if scope_policy is not None:
        value["scope_policy"] = scope_policy
    if send_limits is not None:
        value["send_limits"] = send_limits
    if program is not None:
        value["program"] = program
    validate_binding_profile(value)
    raw = (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.pending")
    from agentstack_mail import enrollment_cli as enroll

    enroll._write_exclusive(temporary, raw)
    try:
        if path.exists() or path.is_symlink():
            raise DotBindingError("binding_exists", "refusing to replace an existing binding profile")
        os.replace(temporary, path)
        os.chmod(path, 0o600)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
    return value


def load_binding(path: Path | str) -> dict:
    path = Path(path)
    if not path.is_absolute():
        raise DotBindingError("binding_invalid", "binding profile path must be absolute")
    _private_dir(path.parent, "binding_permissions")
    value = _read_private_json(path, "binding_permissions")
    return validate_binding_profile(value)


def load_connection(path: Path | str) -> dict:
    path = Path(path)
    if not path.is_absolute():
        raise DotBindingError("connection_invalid", "connection path must be absolute")
    _private_dir(path.parent, "connection_permissions")
    value = _read_private_json(path, "connection_permissions")
    if value.get("kind") != CONNECTION_KIND:
        raise DotBindingError("connection_invalid", "unsupported connection profile kind")
    if (value.get("runtime_mode") in {"fresh", "global"}
            or value.get("mode") in {"fresh", "global"}
            or value.get("scope_mode") in {"fresh", "global"}):
        raise DotBindingError("unsupported_scope_mode", "fresh and global modes are not supported")
    scope = value.get("scope_mode", "project")
    if scope not in {"project", "instance"}:
        raise DotBindingError("unsupported_scope_mode", "only legacy project and instance scopes are supported")
    instance = value.get("expected_server_instance_id")
    if not isinstance(instance, str):
        raise DotBindingError("connection_not_pinned", "connection instance is not pinned")
    canonical = False
    try:
        canonical = str(uuid.UUID(instance)) == instance
    except (ValueError, AttributeError):
        canonical = False
    if not canonical and re.fullmatch(r"[a-f0-9]{32}", instance) is None:
        raise DotBindingError("connection_not_pinned", "connection instance is not a valid pinned ID")
    url = urlsplit(value.get("mcp_url", ""))
    if (url.scheme != "http" or url.hostname not in {"127.0.0.1", "::1"}
            or url.username is not None or url.password is not None or url.fragment):
        raise DotBindingError("connection_not_local", "Mail endpoint must be literal loopback HTTP")
    if value.get("http_bearer_mode") != "disabled":
        raise DotBindingError("connection_bearer_unsupported", "bearer mode is not supported")
    for key in ("runtime_dir", "management_socket"):
        if not _is_abs_string(value.get(key)):
            raise DotBindingError("connection_invalid", f"{key} must be absolute")
    runtime_dir = Path(value["runtime_dir"])
    _private_dir(runtime_dir, "runtime_directory_unsafe")
    if scope == "instance":
        canonical = value.get("canonical_project_key")
        if not _is_abs_string(canonical):
            raise DotBindingError("connection_invalid", "instance connection has no canonical project key")
    return value


def validate_binding_against_connection(profile: dict, connection: dict) -> None:
    scope = connection.get("scope_mode", "project")
    if scope == "instance":
        if profile["project_key"] != connection.get("canonical_project_key"):
            raise DotBindingError("binding_invalid", "project_key must be the canonical instance project key")
    elif scope != "project":
        raise DotBindingError("unsupported_scope_mode", "only legacy project and instance scopes are supported")


def read_dashboard(dashboard, path: str) -> dict:
    """Read one allowlisted Dashboard route, never following redirects."""
    if path not in _DASHBOARD_PATHS:
        raise DashboardError("route not permitted")
    if isinstance(dashboard, str):
        parts = urlsplit(dashboard)
        if (parts.scheme != "http" or parts.hostname not in {"127.0.0.1", "::1"}
                or parts.port is None or parts.username or parts.password
                or parts.query or parts.fragment or parts.path not in {"", "/"}):
            raise DashboardError("dashboard must be a literal loopback HTTP address")
        host, port, timeout = parts.hostname, parts.port, 5.0
    elif hasattr(dashboard, "host") and hasattr(dashboard, "port"):
        host, port = dashboard.host, dashboard.port
        timeout = getattr(dashboard, "timeout", 5.0)
        if host not in {"127.0.0.1", "::1"}:
            raise DashboardError("dashboard must be a literal loopback HTTP address")
    elif hasattr(dashboard, "read"):
        try:
            payload = dashboard.read(path)
        except DashboardError:
            raise
        except Exception:
            raise DashboardError("dashboard read failed") from None
        if not isinstance(payload, dict):
            raise DashboardError("dashboard response is not an object")
        return payload
    else:
        raise DashboardError("dashboard reader is unavailable")
    connection = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        connection.request("GET", path, headers={
            "Accept": "application/json", "User-Agent": "orrery-mcp-dot"})
        response = connection.getresponse()
        raw = response.read(MAX_JSON + 1)
        if response.status != 200 or len(raw) > MAX_JSON:
            raise DashboardError("dashboard returned an unusable response")
        payload = json.loads(raw.decode("utf-8"))
        if not isinstance(payload, dict):
            raise DashboardError("dashboard response is not an object")
        return payload
    except DashboardError:
        raise
    except (OSError, http.client.HTTPException, UnicodeError, ValueError):
        raise DashboardError("dashboard read failed") from None
    finally:
        connection.close()


def _management_inspect(connection: dict, profile: dict) -> dict:
    from agentstack_mail import enrollment_cli as enroll
    from agentstack_mail.enrollment import PROTOCOL_VERSION

    socket_path = Path(connection["management_socket"])
    try:
        info = socket_path.lstat()
    except OSError:
        raise DotBindingError("mail_control_unavailable", "Mail management socket is unavailable") from None
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
        raise DotBindingError("mail_control_untrusted", "Mail management socket is not owned by this user")
    try:
        return enroll._request(
            socket_path,
            {
                "version": PROTOCOL_VERSION,
                "action": "inspect",
                "project_key": profile["project_key"],
                "agent_id": profile["agent_id"],
                "expected_name": profile["name"],
            },
            timeout=2,
        )
    except Exception:
        raise DotBindingError("mail_control_unavailable", "Mail management inspect failed") from None


def _read_token(connection: dict, name: str) -> str:
    path = Path(connection["runtime_dir"]) / f"agent_token_{name}"
    try:
        token = _read_private_text(path, "credential_unavailable", limit=4096).strip()
    except DotBindingError:
        raise
    if not 20 <= len(token) <= 64:
        raise DotBindingError("credential_unavailable", "owner credential is missing or malformed")
    return token


def _agent_client(connection: dict, *, client=None):
    if client is not None:
        return client
    from agentstack_codex_app.agent_mail_client import AgentMailClient, HttpJsonRpcTransport
    return AgentMailClient(HttpJsonRpcTransport(connection["mcp_url"], timeout=10, allow_redirects=False))


def init_dot_identity(connection_path, *, project_key, name, journal_path,
                      program: str = PROGRAM, client=None):
    """Operator-only creation: journal first, one register attempt, never retry."""
    if not NAME.fullmatch(name or "") or not _is_abs_string(project_key):
        raise DotBindingError("creation_arguments_invalid", "name or project key is invalid")
    if program not in PROGRAMS:
        raise DotBindingError("creation_arguments_invalid", "unsupported program")
    connection_path = Path(connection_path)
    connection = load_connection(connection_path)
    if connection.get("scope_mode", "project") == "instance" and project_key != connection.get("canonical_project_key"):
        raise DotBindingError("creation_arguments_invalid", "instance scope requires the canonical project key")
    client = _agent_client(connection, client=client)
    try:
        health = client._call_tool_object("health_check", {})
    except Exception:
        raise DotBindingError("mail_http_unavailable", "Mail health check failed") from None
    if (not isinstance(health, dict) or health.get("status") != "ok"
            or health.get("server_instance_id") != connection["expected_server_instance_id"]):
        raise DotBindingError("mail_http_instance_mismatch", "Mail health check identity mismatch")
    if "scope_mode" in health:
        if health.get("scope_mode") in {"fresh", "global"}:
            raise DotBindingError("unsupported_scope_mode", "fresh and global modes are not supported")
        if health.get("scope_mode") != connection.get("scope_mode", "project"):
            raise DotBindingError("scope_mode_mismatch", "connection and Mail scope disagree")
    journal_path = Path(journal_path)
    if not journal_path.is_absolute():
        raise DotBindingError("creation_journal_invalid", "journal path must be absolute")
    _private_dir(journal_path.parent, "creation_journal_invalid")
    if journal_path.exists() or journal_path.is_symlink():
        raise DotBindingError("creation_already_attempted", "a creation journal already exists")
    active = Path(connection["runtime_dir"]) / f"agent_token_{name}"
    if active.exists() or active.is_symlink():
        raise DotBindingError("creation_local_identity_exists", "local owner credential already exists")
    token = secrets.token_urlsafe(32)
    journal = {
        "kind": CREATE_JOURNAL_KIND,
        "name": name,
        "project_key": project_key,
        "server_instance_id": connection["expected_server_instance_id"],
        "registration_token": token,
        "outcome": "unknown",
    }
    from agentstack_mail import enrollment_cli as enroll

    enroll._write_exclusive(journal_path, (json.dumps(journal, sort_keys=True) + "\n").encode("utf-8"))
    try:
        result = client._call_tool_object(
            "register_agent",
            {
                "project_key": project_key,
                "name": name,
                "program": program,
                "model": MODEL,
                "task_description": PROGRAMS[program],
                "registration_token": token,
            },
        )
    except Exception:
        raise DotBindingError("creation_outcome_unknown", "registration outcome is unknown; keep the journal and do not retry") from None
    if (not isinstance(result, dict) or result.get("name") != name
            or type(result.get("id")) is not int or result["id"] <= 0
            or result.get("registration_token", token) != token):
        raise DotBindingError("creation_response_mismatch", "registration response did not match the request")
    enroll._write_exclusive(active, (token + "\n").encode("utf-8"))
    receipt = {
        "kind": CREATED_RECEIPT_KIND,
        "name": name,
        "agent_id": result["id"],
        "project_key": project_key,
        "server_instance_id": connection["expected_server_instance_id"],
    }
    enroll._atomic_bytes_write(
        journal_path,
        (json.dumps({**journal, "outcome": "accepted", "receipt": receipt}, sort_keys=True) + "\n").encode("utf-8"),
    )
    return receipt


class DotRuntime:
    """Bound owner client: inspect, health, Dashboard and generation checks."""

    def __init__(self, profile_path, profile, connection, token, client, lock_fd=None):
        self.profile_path = Path(profile_path)
        self.profile = profile
        self.connection = connection
        self._token = token
        self._initial_profile = dict(profile)
        self._initial_connection = dict(connection)
        self.client = client
        self._lock_fd = lock_fd
        self._generation = None
        self._closed = threading.Event()
        self._ops = threading.RLock()

    @classmethod
    def open(cls, profile_path, *, client=None):
        profile_path = Path(profile_path)
        profile = load_binding(profile_path)
        connection = load_connection(profile["connection"])
        validate_binding_against_connection(profile, connection)
        lock_path = Path(profile["lock_path"])
        _private_dir(lock_path.parent, "lock_directory_unsafe")
        try:
            fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        except OSError:
            raise DotBindingError("lock_directory_unsafe", "lock file cannot be opened safely") from None
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or info.st_nlink != 1):
                raise DotBindingError("lock_file_unsafe", "lock file is not owner-private")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise DotBindingError("binding_locked", "another dot runtime holds this binding") from None
            token = _read_token(connection, profile["name"])
            runtime = cls(profile_path, profile, connection, token,
                          _agent_client(connection, client=client), lock_fd=fd)
            runtime._verify_mail()
            return runtime
        except BaseException:
            try:
                os.close(fd)
            except OSError:
                pass
            raise

    def _active(self):
        if self._closed.is_set():
            raise DotBindingError("binding_closed", "dot binding is closed")

    def _reload_unchanged(self):
        try:
            if load_binding(self.profile_path) != self._initial_profile:
                raise DotBindingError("binding_changed", "binding profile changed")
            if load_connection(self.profile["connection"]) != self._initial_connection:
                raise DotBindingError("binding_changed", "connection profile changed")
        except DotBindingError:
            raise
        except Exception:
            raise DotBindingError("binding_changed", "binding profile could not be re-read") from None

    def _verify_mail(self, *, check_http_health: bool = True):
        self._active()
        self._reload_unchanged()
        inspected = _management_inspect(self.connection, self.profile)
        expected = {
            "ok": True,
            "server_instance_id": self.connection["expected_server_instance_id"],
            "project_key": self.profile["project_key"],
            "agent_id": self.profile["agent_id"],
            "name": self.profile["name"],
            "retired": False,
            "credential_fingerprint": _fingerprint(self._token),
        }
        if not isinstance(inspected, dict) or any(inspected.get(key) != value for key, value in expected.items()):
            raise DotBindingError("binding_mismatch", "Mail identity does not match the binding")
        if "credential_state" in inspected and inspected.get("credential_state") != "server-token":
            raise DotBindingError("binding_mismatch", "Mail credential state does not match the binding")
        generation = inspected.get("credential_generation")
        if type(generation) is not int or generation < 0:
            raise DotBindingError("credential_generation_invalid", "Mail credential generation is invalid")
        if self._generation is not None and self._generation != generation:
            raise DotBindingError("credential_generation_changed", "Mail credential generation changed")
        self._generation = generation
        if not check_http_health:
            return None
        try:
            health = self.client._call_tool_object("health_check", {})
        except Exception:
            raise DotBindingError("mail_http_unavailable", "Mail health check failed") from None
        if (not isinstance(health, dict) or health.get("status") != "ok"
                or health.get("server_instance_id") != expected["server_instance_id"]):
            raise DotBindingError("http_instance_mismatch", "Mail HTTP instance mismatch")
        if "scope_mode" in health:
            health_scope = health.get("scope_mode")
            if health_scope in {"fresh", "global"}:
                raise DotBindingError("unsupported_scope_mode", "fresh and global modes are not supported")
            if health_scope != self.connection.get("scope_mode", "project"):
                raise DotBindingError("scope_mode_mismatch", "Mail and connection scope disagree")
        return health

    def _verify_dashboard(self, dashboard):
        if dashboard is None:
            return None
        try:
            version = read_dashboard(dashboard, "/api/version")
        except DashboardError:
            raise DotBindingError("dashboard_unavailable", "Dashboard version could not be read") from None
        if not isinstance(version, dict) or version.get("name") != "orrery-telemetry" or type(version.get("api")) is not int:
            raise DotBindingError("dashboard_version_mismatch", "unrecognized Dashboard contract")
        if (version.get("runtime_mode") in {"fresh", "global"}
                or version.get("scope_mode") in {"fresh", "global"}):
            raise DotBindingError("unsupported_scope_mode", "fresh and global modes are not supported")
        scope = self.connection.get("scope_mode", "project")
        reported = version.get("scope_mode", scope)
        if reported != scope:
            raise DotBindingError("dashboard_version_mismatch", "Dashboard scope disagrees with the binding")
        if scope == "instance":
            if version.get("mail_instance_id") != self.connection["expected_server_instance_id"]:
                raise DotBindingError("dashboard_version_mismatch", "Dashboard Mail instance does not match")
            if "project_key" in version and version.get("project_key") not in (None, self.profile["project_key"]):
                raise DotBindingError("dashboard_version_mismatch", "Dashboard project does not match")
        else:
            if "project_key" in version and version.get("project_key") not in (None, self.profile["project_key"]):
                raise DotBindingError("dashboard_version_mismatch", "Dashboard project does not match")
            if "mail_instance_id" in version and version.get("mail_instance_id") != self.connection["expected_server_instance_id"]:
                raise DotBindingError("dashboard_version_mismatch", "Dashboard Mail instance does not match")
        return version

    def verify(self, *, dashboard=None, check_http_health: bool = True):
        with self._ops:
            health = self._verify_mail(check_http_health=check_http_health)
            version = self._verify_dashboard(dashboard)
            return {"health": health, "version": version, "binding": self.binding_summary()}

    def binding_summary(self) -> dict:
        return {
            "name": self.profile["name"],
            "agent_id": self.profile["agent_id"],
            "project_key": self.profile["project_key"],
            "scope_mode": self.connection.get("scope_mode", "project"),
            "server_instance_id": self.connection["expected_server_instance_id"],
        }

    def _call(self, func, *args, **kwargs):
        self._active()
        with self._ops:
            try:
                return func(*args, **kwargs)
            except DotBindingError:
                raise
            except Exception:
                raise DotBindingError("mail_operation_failed", "ORRERY Mail operation failed") from None

    def whois(self, name: str) -> dict:
        return self._call(
            self.client.whois, project_key=self.profile["project_key"],
            agent_name=name, registration_token=self._token,
        )

    def fetch_inbox(self, *, limit: int = 1000, include_bodies: bool = True, since_id: int | None = None) -> list:
        result = self._call(
            self.client.fetch_inbox, project_key=self.profile["project_key"],
            agent_name=self.profile["name"], registration_token=self._token,
            limit=limit, include_bodies=include_bodies, since_id=since_id,
        )
        if not isinstance(result, list):
            raise DotBindingError("mail_operation_failed", "fetch_inbox returned an unexpected result")
        return result

    def acknowledge_message(self, message_id: int) -> dict:
        return self._call(
            self.client.acknowledge_message, project_key=self.profile["project_key"],
            agent_name=self.profile["name"], message_id=message_id,
            registration_token=self._token,
        )

    def send_message(self, *, to: list[str], subject: str, body_md: str,
                     importance: str = "normal", thread_id: str | None = None) -> dict:
        kwargs = {
            "project_key": self.profile["project_key"],
            "agent_name": self.profile["name"],
            "registration_token": self._token,
            "to": to,
            "subject": subject,
            "body_md": body_md,
            "importance": importance,
            "convert_images": False,
        }
        if thread_id is not None:
            kwargs["thread_id"] = thread_id
        return self._call(self.client.send_message, **kwargs)

    def retire(self) -> dict:
        return self._call(
            self.client.retire_agent, project_key=self.profile["project_key"],
            agent_name=self.profile["name"], registration_token=self._token,
        )

    def close(self):
        if self._closed.is_set():
            return
        with self._ops:
            self._closed.set()
            if self._lock_fd is not None:
                try:
                    fcntl.flock(self._lock_fd, fcntl.LOCK_UN)
                except OSError:
                    pass
                try:
                    os.close(self._lock_fd)
                except OSError:
                    pass
                self._lock_fd = None


def _fingerprint(value: str) -> str:
    from agentstack_mail.enrollment import credential_fingerprint
    return credential_fingerprint(value)


def retire_dot_identity(profile_path, *, client=None, remove_files: bool = True) -> dict:
    profile_path = Path(profile_path)
    profile = load_binding(profile_path)
    connection = load_connection(profile["connection"])
    validate_binding_against_connection(profile, connection)
    token = _read_token(connection, profile["name"])
    client = _agent_client(connection, client=client)
    inspected = _management_inspect(connection, profile)
    expected_fields = {
        "ok": True,
        "server_instance_id": connection["expected_server_instance_id"],
        "project_key": profile["project_key"],
        "agent_id": profile["agent_id"],
        "name": profile["name"],
        "credential_fingerprint": _fingerprint(token),
    }
    if not isinstance(inspected, dict) or any(inspected.get(key) != value for key, value in expected_fields.items()):
        raise DotBindingError("binding_mismatch", "Mail identity does not match the binding before retire")
    if "credential_state" in inspected and inspected.get("credential_state") != "server-token":
        raise DotBindingError("binding_mismatch", "Mail credential state does not match the binding before retire")
    if inspected.get("retired") is True:
        status = "already_retired"
    else:
        try:
            result = client.retire_agent(
                project_key=profile["project_key"], agent_name=profile["name"], registration_token=token)
        except Exception:
            raise DotBindingError("mail_operation_failed", "retire request failed") from None
        if not isinstance(result, dict) or result.get("status") != "retired":
            raise DotBindingError("mail_operation_failed", "retire response was not confirmed")
        status = "retired"
    if remove_files:
        for target in (Path(connection["runtime_dir"]) / f"agent_token_{profile['name']}", profile_path):
            try:
                info = target.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISREG(info.st_mode):
                try:
                    target.unlink()
                except OSError:
                    pass
        lock_path = Path(profile["lock_path"])
        try:
            if stat.S_ISREG(lock_path.lstat().st_mode):
                lock_path.unlink()
        except OSError:
            pass
    return {"status": status, "name": profile["name"], "agent_id": profile["agent_id"]}


def _cli() -> int:
    parser = argparse.ArgumentParser(description="Owner-bound ORRERY Mail identity for OpenAI dots")
    sub = parser.add_subparsers(dest="cmd", required=True)
    init = sub.add_parser("init", help="create the dedicated Mail identity")
    init.add_argument("--connection", required=True)
    init.add_argument("--project-key", required=True)
    init.add_argument("--name", required=True)
    init.add_argument("--journal", required=True)
    init.add_argument("--profile")
    init.add_argument("--lock-path")
    init.add_argument("--program", default=PROGRAM, choices=sorted(PROGRAMS))
    check = sub.add_parser("check", help="verify the binding without secrets")
    check.add_argument("--profile", required=True)
    check.add_argument("--dashboard")
    retire = sub.add_parser("retire", help="retire the dedicated Mail identity")
    retire.add_argument("--profile", required=True)
    args = parser.parse_args()
    try:
        if args.cmd == "init":
            receipt = init_dot_identity(
                args.connection, project_key=args.project_key, name=args.name,
                journal_path=args.journal, program=args.program)
            if args.profile:
                profile_path = Path(args.profile)
                lock_path = args.lock_path or str(profile_path.with_suffix(profile_path.suffix + ".lock"))
                write_binding_profile(
                    profile_path, name=args.name, agent_id=receipt["agent_id"],
                    project_key=args.project_key, connection=str(Path(args.connection)),
                    lock_path=lock_path,
                    program=args.program if args.program != PROGRAM else None)
            print(json.dumps(receipt, sort_keys=True, ensure_ascii=False))
            return 0
        if args.cmd == "check":
            runtime = DotRuntime.open(args.profile)
            try:
                result = runtime.verify(dashboard=args.dashboard) if args.dashboard else runtime.verify()
            finally:
                runtime.close()
            print(json.dumps(result, sort_keys=True, ensure_ascii=False))
            return 0
        result = retire_dot_identity(args.profile)
        print(json.dumps(result, sort_keys=True, ensure_ascii=False))
        return 0
    except (DotBindingError, DashboardError, OSError) as exc:
        code = getattr(exc, "code", "dot_binding_error")
        print(json.dumps({"error": {"code": code}}, sort_keys=True), file=sys.stderr)
        return 2


def main(argv=None):
    if argv is None:
        return _cli()
    saved = sys.argv
    sys.argv = [saved[0] if saved else "dot_binding", *argv]
    try:
        return _cli()
    finally:
        sys.argv = saved


if __name__ == "__main__":
    sys.exit(main())
