"""Read-only static checks shared by the migration plan and offline apply.

The module deliberately uses the Python standard library only. It is imported
both as ``bin.lib.scope_migrate_checks`` and, when the CLI runs the planner as
a plain script, as the top-level ``scope_migrate_checks`` module.
"""

from __future__ import annotations

from contextlib import contextmanager
from hashlib import file_digest
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys
from time import sleep
import unicodedata
from urllib.parse import urlsplit


BACKUPS = "scope-migration-backups"
SIDECARS = ("-wal", "-shm")
DATABASES = {"mail.sqlite3", "delivery.sqlite3"}
SHEBANG_LIMIT = 127
TOOL_DIRECTORIES = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin")
SYSTEM_TEMP_ROOTS = ("/tmp", "/private/tmp", "/var/tmp")
# Explicit operator overrides for nonstandard layouts (a Homebrew prefix the
# installer did not record) and for isolated test environments. When set, the
# list is authoritative and never silently falls back to the fixed directories.
TOOL_DIRS_ENV = "AGENTSTACK_SCOPE_TOOL_DIRS"

# The capability names that must be recorded by an installation before a
# checkout-independent cutover can be trusted. The value is the component the
# operator has to update; the fix is intentionally component-specific.
REQUIRED_CAPABILITIES = {
    "instance_origin_key_v1": (
        "ORRERY Mail",
        "Update ORRERY Mail (run install.sh for this checkout) so the Mail "
        "service records instance_origin_key_v1, then restart Mail.",
    ),
    "dashboard_instance_resume_v1": (
        "Dashboard",
        "Update the dashboard payload from this checkout and restart the "
        "dashboard service so it records dashboard_instance_resume_v1.",
    ),
    "cockpit_clean_env_v1": (
        "ORRERY Cockpit",
        "Update the ORRERY Cockpit app/sidecar from this checkout and restart "
        "it so it records cockpit_clean_env_v1.",
    ),
}

BRIDGE_CONDITIONS = (
    "install_dir",
    "signals_dir",
    "agent_mail_url",
    "project_key",
    "delivery_db",
    "mail_env",
    "bearer",
)
BRIDGE_MISMATCH_CODES = {
    "install_dir": "CUTOVER_BRIDGE_INSTALL_DIR_MISMATCH",
    "signals_dir": "CUTOVER_BRIDGE_SIGNALS_DIR_MISMATCH",
    "agent_mail_url": "CUTOVER_BRIDGE_MAIL_URL_MISMATCH",
    "project_key": "CUTOVER_BRIDGE_PROJECT_KEY_MISMATCH",
    "delivery_db": "CUTOVER_BRIDGE_DELIVERY_DB_MISMATCH",
    "mail_env": "CUTOVER_BRIDGE_MAIL_ENV_MISMATCH",
    "bearer": "CUTOVER_BRIDGE_BEARER_MISMATCH",
}
# Only stale endpoint/signal/env pointers are safe to rewrite automatically.
BRIDGE_AUTO_FIXABLE = {"agent_mail_url", "signals_dir", "mail_env"}
BRIDGE_ENV_BAD = {"present-empty", "duplicate", "invalid", "not-exported"}

TMUX_ABSENT = re.compile(
    r"(?:no server running on [^\r\n]+|error connecting to [^\r\n]+ "
    r"\(No such file or directory\))"
)


class CutoverError(ValueError):
    """The offline cutover could not proceed safely."""


class CheckError(CutoverError):
    """A read-only preflight check found a definite unsafe condition."""


# ---------------------------------------------------------------------------
# Physical-path and file readers
# ---------------------------------------------------------------------------

def physical(path) -> Path:
    path = Path(path)
    if not path.is_absolute() or path.resolve() != path:
        raise CutoverError("CUTOVER_PATH_NOT_PHYSICAL")
    return path


def directory(path, *, private=False) -> None:
    info = physical(path).lstat()
    mask = 0o077 if private else 0o022
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & mask:
        raise CutoverError("CUTOVER_DIRECTORY_UNSAFE")


@contextmanager
def regular(path, *, write=False):
    physical(path)
    flags = os.O_RDWR if write else os.O_RDONLY
    descriptor = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o022 or info.st_nlink != 1):
            raise CutoverError("CUTOVER_FILE_UNSAFE")
        yield stream, info


def read_record(path) -> dict:
    with regular(path) as (stream, _):
        data = json.load(stream)
    if not isinstance(data, dict):
        raise CutoverError("CUTOVER_RECORD_INVALID")
    return data


def may_be_absent(name: str) -> bool:
    return name in {"protected-roots.json", "delivery.sqlite3"} or name.endswith(SIDECARS)


def file_path(raw) -> Path:
    path = physical(raw)
    directory(path.parent)
    return path


def fingerprint(stream, info, path) -> dict:
    stream.seek(0)
    digest = file_digest(stream, "sha256").hexdigest()
    revision = path.stat()
    if any(getattr(info, field) != getattr(revision, field) for field in (
            "st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")):
        raise CutoverError("CUTOVER_SOURCE_CHANGED")
    return {"sha256": digest, "mode": stat.S_IMODE(info.st_mode)}


def installed_env_reader(home: Path):
    """Load the installed (or checkout) literal env.sh reader."""
    candidates = (home / "hooks/installed-env.py",
                  Path(__file__).resolve().parents[2] / "hooks/installed-env.py")
    for path in candidates:
        if path.is_file():
            spec = importlib.util.spec_from_file_location("_scope_installed_env", path)
            if spec is None or spec.loader is None:
                continue
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    raise CutoverError("CUTOVER_SETTINGS_READER_MISSING")


# ---------------------------------------------------------------------------
# Endpoint, installation source and signal checks
# ---------------------------------------------------------------------------

def endpoint(plan):
    url = urlsplit(plan["mail"]["mcp_url"])
    if (url.scheme != "http" or url.hostname not in {"localhost", "127.0.0.1", "::1"}
            or not url.port or url.username is not None or url.password is not None):
        raise CutoverError("CUTOVER_LOCAL_ENDPOINT_REQUIRED")
    return url


def source_paths(home, plan, state, *, project_keys=None):
    mail = file_path(plan["mail"]["db"])
    data = state.get("agent_mail") or {}
    deployment = read_record(file_path(plan["mail"]["deployment"]))
    service_env = file_path(deployment["service_env"])
    if (deployment.get("kind") != "orrery-mail-deployment-v1"
            or deployment.get("runtime_mode", "legacy") != "legacy"
            or deployment.get("state_root") != str(mail.parent)
            or deployment.get("mcp_url") != plan["mail"]["mcp_url"]
            or data.get("service_env") != str(service_env)):
        raise CutoverError("CUTOVER_DEPLOYMENT_MISMATCH")

    # The managed render is KEY=value data, unlike the installed export files.
    # Read only the storage and listener fields needed to bind these sources.
    names = {
        "AGENTSTACK_MAIL_DATABASE_URL", "AGENTSTACK_MAIL_STORAGE_ROOT",
        "AGENTSTACK_MAIL_NOTIFICATIONS_SIGNALS_DIR", "AGENTSTACK_MAIL_HTTP_PORT",
        "AGENTSTACK_MAIL_HTTP_HOST",
    }
    values = {}
    with regular(service_env) as (stream, _):
        for line in stream.read().decode().splitlines():
            name, _, value = line.partition("=")
            if name in names:
                if name in values:
                    raise CutoverError("CUTOVER_DEPLOYMENT_MISMATCH")
                values[name] = value
    url = endpoint(plan)
    if (values.get("AGENTSTACK_MAIL_DATABASE_URL") != f"sqlite+aiosqlite:///{mail}"
            or values.get("AGENTSTACK_MAIL_HTTP_PORT") != str(url.port)
            or values.get("AGENTSTACK_MAIL_HTTP_HOST") != url.hostname):
        raise CutoverError("CUTOVER_DEPLOYMENT_MISMATCH")
    archive = physical(values.get("AGENTSTACK_MAIL_STORAGE_ROOT", ""))
    signals = physical(values.get("AGENTSTACK_MAIL_NOTIFICATIONS_SIGNALS_DIR", ""))
    directory(archive)
    directory(signals.parent)

    result = {
        "mail.sqlite3": mail,
        "env.sh": file_path(home / "env.sh"),
        "install-state.json": file_path(home / "install-state.json"),
        "local.json": file_path(home / "connections/local.json"),
        "protected-roots.json": file_path(home / "protected-roots.json"),
        "mail-service.env": service_env,
        "mail-deployment.json": file_path(plan["mail"]["deployment"]),
    }
    bridge_root = home / "integrations/codex_app"
    if os.path.lexists(bridge_root):
        bridge = inspect_bridge(home, plan, state, project_keys=project_keys)
        if bridge is None:
            # An install-state.json that already names a runtime/service is a
            # real Bridge whose env.sh disappeared; that is a configuration
            # error, not "no Bridge installed".
            state_file = bridge_root / "install-state.json"
            try:
                bridge_state = read_record(state_file)
            except (OSError, ValueError, CutoverError):
                bridge_state = None
                if os.path.lexists(state_file):
                    raise CutoverError("CUTOVER_BRIDGE_MISMATCH") from None
            if bridge_state is not None and any(
                    key in bridge_state for key in ("runtime_dir", "service", "agent_mail_url")):
                raise CutoverError("CUTOVER_BRIDGE_MISMATCH")
        elif not bridge["ok"]:
            # Keep the historical single error code for the apply path; the
            # detailed conditions stay available to the read-only plan.
            raise CutoverError("CUTOVER_BRIDGE_MISMATCH")
        elif bridge["delivery"] is not None:
            result.update({
                "delivery.sqlite3": bridge["delivery"],
                "bridge-state.json": bridge["state_path"],
                "bridge.env.sh": bridge["env_path"],
            })
    for name in DATABASES:
        if name in result:
            for suffix in SIDECARS:
                result[name + suffix] = physical(str(result[name]) + suffix)
            if os.path.lexists(str(result[name]) + "-journal"):
                raise CutoverError("CUTOVER_SQLITE_JOURNAL_PRESENT")
    if len(set(result.values())) != len(result):
        raise CutoverError("CUTOVER_PATHS_OVERLAP")
    return result, archive, signals


def validate_sources(paths) -> None:
    for name, path in paths.items():
        try:
            with regular(path):
                pass
        except FileNotFoundError:
            if not may_be_absent(name):
                raise CutoverError("CUTOVER_REQUIRED_FILE_MISSING") from None


def installation_sources(home, plan=None):
    try:
        from bin.lib import scope_migrate as preflight
    except ImportError:  # Imported as a top-level module beside scope_migrate.py.
        import scope_migrate as preflight  # type: ignore[no-redef]

    state = read_record(file_path(home / "install-state.json"))
    if plan is None:
        with regular(home / "env.sh"):
            settings = preflight.read_settings(home)
        plan = {"mail": preflight.inspect_mail(home, settings, state, None, "auto", False)}
        project_keys = None
    else:
        project_keys = {project["human_key"] for project in plan["database"]["projects"]}
    return source_paths(home, plan, state, project_keys=project_keys)


def check_signals(signals) -> None:
    if not os.path.lexists(signals):
        return
    directory(signals)
    pending = [Path(signals)]
    while pending:
        for path in pending.pop().iterdir():
            if not stat.S_ISDIR(path.lstat().st_mode):
                raise CutoverError("CUTOVER_SIGNALS_PENDING")
            pending.append(path)


# ---------------------------------------------------------------------------
# Bridge (Codex App) conditions
# ---------------------------------------------------------------------------

BRIDGE_ENV_NAMES = {
    "AGENTSTACK_MCP_URL",
    "AGENTSTACK_SIGNALS_DIR",
    "AGENTSTACK_MAIL_ENV", "AGENT_MAIL_ENV",
    "AGENTSTACK_PROJECT_KEY",
    "AGENTSTACK_CODEX_APP_DELIVERY_DB",
    "AGENTSTACK_MAIL_HTTP_BEARER_MODE",
    "AGENTSTACK_CODEX_APP_INSTALL_DIR",
}


def _bridge_env_assignments(path) -> dict[str, dict]:
    """Read the effective Bridge exports without letting a later line win."""
    values: dict[str, dict] = {}
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return {name: {"state": "invalid", "value": ""} for name in BRIDGE_ENV_NAMES}
    for line in lines:
        try:
            words = shlex.split(line, comments=True, posix=True)
        except ValueError:
            return {name: {"state": "invalid", "value": ""} for name in BRIDGE_ENV_NAMES}
        if not words:
            continue
        exported = words[0] == "export"
        if exported:
            words = words[1:]
        if len(words) != 1:
            continue
        token = words[0]
        name, separator, value = token.partition("=")
        if name not in BRIDGE_ENV_NAMES:
            continue
        if not exported:
            state = "not-exported"
        elif not value:
            state = "present-empty"
        else:
            state = "present-value"
        if name in values:
            state = "duplicate"
        values[name] = {"state": state, "value": value}
    return values


def _bridge_env_pick(assignments, names):
    """Pick one exported value, preserving empty/duplicate as errors."""
    seen = [name for name in names if name in assignments]
    if not seen:
        return "missing", ""
    states = [assignments[name]["state"] for name in seen]
    if any(state in BRIDGE_ENV_BAD for state in states):
        bad = next(state for state in states if state in BRIDGE_ENV_BAD)
        return bad, ""
    distinct = {assignments[name]["value"] for name in seen}
    if len(distinct) != 1:
        return "duplicate", ""
    return "present-value", assignments[seen[0]]["value"]


def _state_value(state, name: str) -> str:
    env = state.get("env") if isinstance(state, dict) else None
    if isinstance(env, dict):
        value = env.get(name)
        if isinstance(value, str) and value:
            return value
    return ""


def _bridge_expected(plan, state, settings=None):
    signals = ""
    mail_env = ""
    deployment = None
    mail_view = plan.get("mail", plan) if isinstance(plan, dict) else {}
    if mail_view and mail_view.get("deployment"):
        try:
            deployment = read_record(file_path(mail_view["deployment"]))
        except (OSError, ValueError, CutoverError):
            deployment = None
    if deployment is not None:
        mail_env = deployment.get("service_env") if isinstance(
            deployment.get("service_env"), str) else ""
        signals = _service_env_value(mail_env, "AGENTSTACK_MAIL_NOTIFICATIONS_SIGNALS_DIR")
    agent_mail = state.get("agent_mail") if isinstance(state.get("agent_mail"), dict) else {}
    if not signals:
        signals = (agent_mail.get("signals_dir")
                   if isinstance(agent_mail.get("signals_dir"), str) else "")
    if not signals:
        signals = _state_value(state, "AGENTSTACK_SIGNALS_DIR")
    if not mail_env:
        mail_env = _state_value(state, "AGENTSTACK_MAIL_ENV")
    mcp_url = mail_view.get("mcp_url", "") if mail_view else ""
    if not mcp_url:
        mcp_url = _state_value(state, "AGENTSTACK_MCP_URL")
    return {
        "agent_mail_url": mcp_url,
        "signals_dir": signals,
        "mail_env": mail_env,
        "deployment": deployment,
    }


def _mail_env_has_bearer_token(path) -> bool:
    """Match run-mcp.sh: split on ``=``, strip export/key/value quotes, last wins."""
    token = ""
    try:
        with open(path, "r", encoding="utf-8") as stream:
            for line in stream:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("export "):
                    line = line[len("export "):].lstrip()
                key, separator, value = line.partition("=")
                if not separator or key.strip() != "HTTP_BEARER_TOKEN":
                    continue
                token = value.strip().strip("'\"")
    except (OSError, UnicodeError):
        return False
    return bool(token.strip())


def _service_env_value(path, name: str) -> str:
    if not path:
        return ""
    try:
        with regular(path) as (stream, _):
            for line in stream.read().decode().splitlines():
                key, _, value = line.partition("=")
                if key == name:
                    return value
    except (OSError, ValueError, UnicodeError, CutoverError):
        return ""
    return ""


def inspect_bridge(home, plan, state, *, project_keys=None):
    """Return the seven bridge conditions without contacting the bridge.

    ``None`` means that no bridge env file is present, so the bridge is not part
    of this installation. The apply path uses ``ok`` to preserve the historical
    all-or-nothing ``CUTOVER_BRIDGE_MISMATCH`` error; the plan can show each
    condition and whether it is safe to auto-fix.
    """
    bridge_root = Path(home) / "integrations/codex_app"
    env_path = bridge_root / "env.sh"
    if not os.path.lexists(env_path):
        return None
    state_path = bridge_root / "install-state.json"
    try:
        bridge = read_record(state_path)
        with regular(env_path):
            pass
    except (OSError, ValueError, CutoverError):
        return {
            "ok": False,
            "state_path": state_path,
            "env_path": env_path,
            "delivery": None,
            "conditions": [{
                "condition": "record",
                "code": "CUTOVER_BRIDGE_RECORD_INVALID",
                "ok": False,
                "auto_fixable": False,
                "expected": "readable bridge install-state.json and env.sh",
                "actual": "",
                "message": "The Codex App bridge manifest or env.sh is unreadable or unsafe.",
                "fix": "Repair the bridge install-state.json and env.sh permissions/content, "
                       "then run the plan again.",
            }],
        }

    expected = _bridge_expected(plan, state)
    mail_view = plan.get("mail", plan) if isinstance(plan, dict) else {}
    assignments = _bridge_env_assignments(env_path)
    env_url_state, env_url = _bridge_env_pick(
        assignments, ("AGENTSTACK_MCP_URL",))
    env_signals_state, env_signals = _bridge_env_pick(
        assignments, ("AGENTSTACK_SIGNALS_DIR",))
    env_mail_env_state, env_mail_env = _bridge_env_pick(
        assignments, ("AGENTSTACK_MAIL_ENV",))
    deprecated_mail_env = "AGENT_MAIL_ENV" in assignments
    env_project_state, env_project = _bridge_env_pick(
        assignments, ("AGENTSTACK_PROJECT_KEY",))
    env_delivery_state, env_delivery = _bridge_env_pick(
        assignments, ("AGENTSTACK_CODEX_APP_DELIVERY_DB",))
    env_bearer_state, env_bearer = _bridge_env_pick(
        assignments, ("AGENTSTACK_MAIL_HTTP_BEARER_MODE",))
    if env_bearer_state == "missing":
        env_bearer = "auto"
    env_install_state, env_install = _bridge_env_pick(
        assignments, ("AGENTSTACK_CODEX_APP_INSTALL_DIR",))
    state_url = bridge.get("agent_mail_url")
    state_url = state_url if isinstance(state_url, str) else ""
    state_signals = bridge.get("signals_dir")
    state_signals = state_signals if isinstance(state_signals, str) else ""
    state_key = bridge.get("project_key")
    state_key = state_key if isinstance(state_key, str) else ""
    state_install = bridge.get("install_dir")
    state_install = state_install if isinstance(state_install, str) else ""
    state_mail_env = bridge.get("agent_mail_env")
    state_mail_env = state_mail_env if isinstance(state_mail_env, str) else ""
    runtime = bridge.get("runtime_dir")
    runtime = runtime if isinstance(runtime, str) and runtime else ""
    state_delivery = bridge.get("delivery_db")
    if not isinstance(state_delivery, str) or not state_delivery:
        state_delivery = bridge.get("delivery")
    if not isinstance(state_delivery, str):
        state_delivery = ""
    expected_delivery = state_delivery
    if not expected_delivery and runtime:
        candidate = Path(runtime) / "delivery.sqlite3"
        if candidate.is_file():
            expected_delivery = str(candidate)
    signals = expected["signals_dir"]
    mail_env = expected["mail_env"]
    mcp_url = expected["agent_mail_url"]
    conditions = []

    def add(condition, ok, *, expected_value="", actual_value="", auto_fixable=False,
            message="", fix=""):
        conditions.append({
            "condition": condition,
            "code": BRIDGE_MISMATCH_CODES[condition],
            "ok": bool(ok),
            "auto_fixable": bool(auto_fixable),
            "expected": expected_value,
            "actual": actual_value,
            "message": message,
            "fix": fix,
        })

    # A partially recorded manifest is common on older bridges. Missing state
    # fields are not evidence of a mismatch: fall back to the effective env.sh,
    # which is the runtime contract the Bridge actually uses. Any field that is
    # recorded must still agree with that effective environment.
    install_ok = (
        env_install_state not in {"present-empty", "duplicate", "invalid"}
        and bool(state_install or env_install)
        and (not state_install or state_install == str(bridge_root))
        and (not env_install or env_install == str(bridge_root))
    )
    add("install_dir", install_ok,
        expected_value=str(bridge_root), actual_value=state_install or env_install,
        message="The Codex App bridge records a different install directory.",
        fix="Re-run the Codex App bridge installer so install-state.json points "
            "at this installation.")

    chosen_signals = state_signals or env_signals
    env_signals_bad = env_signals_state in {"present-empty", "duplicate", "invalid"}
    if signals:
        signals_ok = (
            not env_signals_bad
            and (not state_signals or state_signals == signals)
            and (not env_signals or env_signals == signals)
            and bool(state_signals or env_signals)
        )
    else:
        signals_ok = (
            not env_signals_bad
            and bool(chosen_signals)
            and Path(chosen_signals).is_absolute()
            and (not state_signals or not env_signals or state_signals == env_signals)
        )
    add("signals_dir", signals_ok,
        expected_value=signals or "the effective Bridge env.sh",
        actual_value=chosen_signals,
        auto_fixable=True,
        message="The Codex App bridge watches a different signals directory than Mail writes.",
        fix="Rewrite the bridge endpoint/signals pointers to the running Mail values.")

    # The effective URL must be an exported, non-empty value. A missing export
    # cannot be satisfied by manifest data alone, which would hide a Bridge
    # still pointing at the old Mail endpoint.
    if mcp_url:
        url_ok = (
            env_url_state == "present-value"
            and env_url == mcp_url
            and (not state_url or state_url == mcp_url)
        )
    else:
        url_ok = (
            env_url_state == "present-value"
            and (not state_url or state_url == env_url)
        )
    add("agent_mail_url", url_ok,
        expected_value=mcp_url or "the effective Bridge env.sh",
        actual_value=state_url or env_url,
        auto_fixable=True,
        message="The Codex App bridge points at a different Mail URL than the configured endpoint.",
        fix="Rewrite the bridge Mail URL to the running Mail endpoint.")

    key = state_key or env_project
    key_ok = (
        env_project_state == "present-value"
        and bool(key)
        and (not state_key or state_key == env_project)
        and (project_keys is None or key in project_keys)
    )
    add("project_key", key_ok,
        expected_value="the Mail project key",
        actual_value=key,
        message="The Codex App bridge and its env.sh disagree on the project key.",
        fix="Restore the bridge project key from install-state.json or the Mail project list.")

    physical_delivery = (
        bool(env_delivery) and Path(env_delivery).is_absolute()
        and Path(env_delivery).absolute() == Path(os.path.realpath(env_delivery))
    )
    if env_delivery_state in BRIDGE_ENV_BAD or not physical_delivery:
        delivery_ok = False
    elif expected_delivery:
        delivery_ok = os.path.realpath(env_delivery) == os.path.realpath(expected_delivery)
    else:
        delivery_ok = False
        if physical_delivery:
            candidate = Path(os.path.realpath(env_delivery))
            allowed_roots = []
            if runtime:
                allowed_roots.append(Path(os.path.realpath(runtime)))
            mail_db = mail_view.get("db") if isinstance(mail_view, dict) else ""
            if isinstance(mail_db, str) and Path(mail_db).is_absolute():
                allowed_roots.append(Path(os.path.realpath(str(Path(mail_db).parent))))
            state_root = (expected.get("deployment") or {}).get("state_root") if isinstance(
                expected.get("deployment"), dict) else None
            if isinstance(state_root, str) and Path(state_root).is_absolute():
                allowed_roots.append(Path(os.path.realpath(state_root)))
            delivery_ok = (
                candidate.name == "delivery.sqlite3"
                and any(candidate.parent == root or root in candidate.parents
                        for root in allowed_roots)
            )
    add("delivery_db", delivery_ok,
        expected_value=expected_delivery or "the effective Bridge env.sh",
        actual_value=env_delivery,
        message="The Codex App bridge delivery database is not the one recorded for this bridge.",
        fix="Point AGENTSTACK_CODEX_APP_DELIVERY_DB at the Bridge runtime delivery database.")

    mail_token = (_service_env_value(mail_env, "AGENTSTACK_MAIL_HTTP_BEARER_TOKEN")
                  if mail_env else "")
    allow_local = _service_env_value(
        mail_env, "AGENTSTACK_MAIL_HTTP_ALLOW_LOCALHOST_UNAUTHENTICATED").lower()
    mail_requires_bearer = (
        bool(mail_env)
        and (bool(mail_token) or _mail_env_has_bearer_token(mail_env)
             or allow_local in {"false", "0", "no", "off"}
             or _service_env_value(mail_env, "AGENTSTACK_MAIL_HTTP_BEARER_MODE")
             in {"enabled"})
    )
    missing_canonical_requires_bearer = (
        env_mail_env_state == "missing" and mail_requires_bearer)
    canonical_client_token_ok = (
        env_mail_env_state == "present-value"
        and bool(env_mail_env)
        and Path(env_mail_env).is_file()
        and _mail_env_has_bearer_token(env_mail_env)
    )
    if env_mail_env_state in BRIDGE_ENV_BAD or missing_canonical_requires_bearer:
        mail_env_ok = False
    elif mail_requires_bearer and not canonical_client_token_ok:
        mail_env_ok = False
    elif mail_env:
        mail_env_ok = (
            (not state_mail_env or state_mail_env == mail_env)
            and (not env_mail_env or env_mail_env == mail_env)
        )
    else:
        mail_env_ok = (
            not state_mail_env or not env_mail_env or state_mail_env == env_mail_env
        )
    add("mail_env", mail_env_ok,
        expected_value=mail_env or "the effective Bridge env.sh",
        actual_value=state_mail_env or env_mail_env,
        auto_fixable=True,
        message="AGENTSTACK_MAIL_ENV in the bridge points at a different Mail env file.",
        fix="Rewrite AGENTSTACK_MAIL_ENV to the running Mail service.env path.")

    valid_bearer = env_bearer in {"auto", "enabled", "disabled"}
    if env_bearer_state in BRIDGE_ENV_BAD:
        valid_bearer = False
    if env_bearer == "disabled":
        # Disabled mode never reads a token, so a stale/missing Mail env is a
        # mail_env repair, not a separate manual bearer blocker.
        bearer_reference_ok = valid_bearer
    elif env_bearer == "enabled":
        bearer_reference_ok = (
            valid_bearer
            and bool(env_mail_env)
            and Path(env_mail_env).is_file()
            and _mail_env_has_bearer_token(env_mail_env)
        )
    else:
        bearer_reference_ok = valid_bearer and (
            not env_mail_env or Path(env_mail_env).is_file())
    if missing_canonical_requires_bearer:
        bearer_reference_ok = False
    if mail_requires_bearer and not canonical_client_token_ok:
        bearer_reference_ok = False
    add("bearer", bearer_reference_ok,
        expected_value="auto|enabled|disabled and a usable Mail env bearer reference",
        actual_value=env_bearer,
        message=("AGENTSTACK_MAIL_HTTP_BEARER_MODE is unsupported, or enabled mode "
                 "has no readable HTTP_BEARER_TOKEN."),
        fix="Use auto, enabled or disabled, and for enabled point AGENTSTACK_MAIL_ENV "
            "at a readable Mail env containing a non-empty HTTP_BEARER_TOKEN.")
    ok = all(item["ok"] for item in conditions)
    return {
        "ok": ok,
        "state_path": state_path,
        "env_path": env_path,
        "delivery": Path(env_delivery) if env_delivery else None,
        "conditions": conditions,
    }


# ---------------------------------------------------------------------------
# Capability gate
# ---------------------------------------------------------------------------

def _capability_values(raw):
    if isinstance(raw, dict):
        return {str(key): value is True or value == 1 for key, value in raw.items()}
    if isinstance(raw, (list, tuple, set)):
        return {str(value): True for value in raw if isinstance(value, str)}
    return {}


def _component_capability_values(container, component):
    """Aggregate every component-owned record; any explicit false wins."""
    if not isinstance(container, dict):
        return False, {}
    present = False
    values = {}
    candidates = []
    for key in (f"{component}_capabilities", component):
        if key in container:
            candidates.append(container.get(key))
    components = container.get("components")
    if isinstance(components, dict) and component in components:
        candidates.append(components.get(component))
    for raw in candidates:
        present = True
        maps = []
        if isinstance(raw, dict):
            for key in ("installed_capabilities", "capabilities"):
                if key in raw:
                    maps.append(raw.get(key))
            if not maps:
                maps.append(raw)
        else:
            maps.append(raw)
        for mapping in maps:
            for name, value in _capability_values(mapping).items():
                values[name] = (values[name] and value) if name in values else value
    return present, values


def _capability_source(container):
    """Return (map_present, values). An empty map is present, not legacy-absent."""
    if not isinstance(container, dict):
        return False, {}
    present = False
    values = {}
    for key in ("installed_capabilities", "capabilities"):
        if key not in container:
            continue
        present = True
        raw = container.get(key)
        for name, value in _capability_values(raw).items():
            values[name] = (values[name] and value) if name in values else value
    return present, values


def _pid_alive(pid):
    """True only for a positive integer PID this process may signal-probe."""
    if type(pid) is not int or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except (OSError, ValueError):
        return False
    return True


def _process_table(*, uid=None):
    """This user's visible processes as (pid, uid, argv), or None if unreadable."""
    rows = _read_proc_processes()
    if rows is None:
        return _darwin_processes(uid=uid) if sys.platform == "darwin" else _ps_processes()
    return rows


def _read_private_text(path, limit=4096):
    """Read a small owner-controlled regular file without following links."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_size > limit):
                return None
            return stream.read(limit)
    except OSError:
        return None


_PYTHON_FLAG_LETTERS = frozenset("BEIOPSsuvbdiqRtx")


def _is_python_basename(value):
    return re.fullmatch(r"python(?:\d+(?:\.\d+)?t?)?", Path(value).name) is not None


def _is_macos_framework_python(value):
    # The python.org launcher execs the framework's app with this argv[0].
    path = Path(value)
    return (sys.platform == "darwin" and path.is_absolute()
            and path.parts[-4:] == ("Python.app", "Contents", "MacOS", "Python"))


def _python_executes_script(arguments, target):
    """True only when argv really runs ``target`` as a Python script.

    A path that only appears later in argv is data (for example the result of
    ``python -c '...' /path``), not the program. Options that consume a value
    are skipped with that value; an unknown option is never guessed.
    """
    if not arguments:
        return False
    first = arguments[0]
    if not isinstance(first, str) or not first:
        return False
    try:
        if _normalise_path(first) == target:
            return True
    except (OSError, ValueError):
        return False
    if not (_is_python_basename(first) or _is_macos_framework_python(first)):
        return False
    index = 1
    count = len(arguments)
    while index < count:
        argument = arguments[index]
        if not isinstance(argument, str):
            return False
        if argument == "--":
            index += 1
            break
        if argument.startswith("--"):
            if argument.startswith("--check-hash-based-pycs="):
                index += 1
                continue
            if argument == "--check-hash-based-pycs":
                index += 2
                continue
            return False
        if argument.startswith("-") and argument != "-":
            letters = argument[1:]
            if letters.startswith(("W", "X")):
                index += 2 if len(letters) == 1 else 1
                continue
            if any(letter in letters for letter in ("c", "m")):
                return False
            if letters and set(letters) <= _PYTHON_FLAG_LETTERS:
                index += 1
                continue
            return False
        break
    if index >= count:
        return False
    script = arguments[index]
    if not isinstance(script, str) or not script:
        return False
    try:
        return _normalise_path(script) == target
    except (OSError, ValueError):
        return False


def inspect_dashboard_runtime(home, state=None):
    """Read-only evidence that a Dashboard generation is running under ``home``.

    Only files and process tables are read. A symlinked or malformed service
    record is reported as a running generation with a state error so callers
    fail closed instead of treating the Dashboard as stopped. When the process
    table itself is unavailable the generation cannot be verified at all.
    """
    home = Path(home)
    report = {"running": False, "state": None, "state_error": False,
              "matched_supervisor": False, "process_unverified": False,
              "unmatched_process": False}
    state_path = home / "runtime/dashboard-service.json"
    dashboard_state = None
    if os.path.lexists(state_path):
        try:
            dashboard_state = read_record(state_path)
        except (OSError, ValueError, CutoverError):
            report["state_error"] = True
            report["running"] = True
    if dashboard_state is not None:
        report["state"] = dashboard_state

    rows = _process_table()
    if rows is None:
        # Without a process table, "no process" cannot be distinguished from
        # "cannot look". Never approve a supervisor PID and never call it stopped.
        report["process_unverified"] = True
        return report

    uid = os.getuid()
    runner = _normalise_path(home / "dashboard/service_runner.py")
    servers = {
        _normalise_path(home / "dashboard/server.py"),
        _normalise_path(home / "dashboard/provider_server.py"),
    }
    runner_pids = set()
    server_pids = set()
    for pid, process_uid, arguments in rows:
        if pid == os.getpid() or process_uid != uid:
            continue
        if _python_executes_script(arguments, runner):
            runner_pids.add(pid)
        elif any(_python_executes_script(arguments, script) for script in servers):
            server_pids.add(pid)

    supervisor = None
    if isinstance(dashboard_state, dict):
        candidate = dashboard_state.get("supervisor_pid")
        if type(candidate) is int:
            supervisor = candidate
    if _pid_alive(supervisor):
        report["running"] = True

    if supervisor in runner_pids and _pid_alive(supervisor):
        recorded_birth = dashboard_state.get("process_birth")
        live_birth = _process_birth_token(supervisor)
        if (isinstance(recorded_birth, str) and recorded_birth
                and isinstance(live_birth, str) and live_birth
                and recorded_birth == live_birth):
            report["matched_supervisor"] = True

    raw = _read_private_text(home / "runtime" / "dashboard.pid")
    if raw is not None:
        try:
            pid = int(raw.decode("utf-8", "strict").split()[0])
        except (IndexError, ValueError, UnicodeError):
            pid = None
        if _pid_alive(pid):
            report["running"] = True
            if not (report["matched_supervisor"] and pid == supervisor):
                report["unmatched_process"] = True

    if runner_pids:
        report["running"] = True
    for pid in runner_pids:
        if pid != supervisor:
            report["unmatched_process"] = True
    if server_pids:
        report["running"] = True
    for pid in server_pids:
        if _process_ppid(pid) != supervisor:
            report["unmatched_process"] = True
    return report


_COCKPIT_EXACT_BINARIES = frozenset({
    "orrery-cockpit",
    "orrery-cockpit-sidecar",
    "cockpit-sidecar",
})
_COCKPIT_SCRIPT_INTERPRETERS = frozenset({"node", "nodejs", "bun", "deno", "electron"})
_COCKPIT_APP_MARKERS = (
    ("ORRERY.app", "Contents", "MacOS"),
    ("ORRERY Cockpit.app", "Contents", "MacOS"),
)


def _is_cockpit_process(arguments):
    """True when argv executes an ORRERY Cockpit app/server/sidecar process."""
    if not arguments:
        return False
    first = arguments[0]
    if not isinstance(first, str) or not first:
        return False
    first_path = Path(first)
    first_name = first_path.name.lower()
    if first_name in _COCKPIT_EXACT_BINARIES:
        return True
    parts = first_path.parts
    for marker in _COCKPIT_APP_MARKERS:
        for idx in range(len(parts) - len(marker)):
            if parts[idx:idx + len(marker)] == marker:
                return True
    is_python = _is_python_basename(first) or _is_macos_framework_python(first)
    is_js = first_name in _COCKPIT_SCRIPT_INTERPRETERS
    if not (is_python or is_js):
        return False
    for arg in arguments[1:]:
        if not isinstance(arg, str) or not arg:
            continue
        if arg == "--":
            continue
        if arg.startswith("-"):
            if is_python and len(arg) > 1 and any(ch in arg[1:] for ch in ("c", "m")):
                return False
            if is_js and arg in {"-e", "--eval", "-p", "--print"}:
                return False
            continue
        norm = _normalise_path(arg)
        if not norm:
            return False
        arg_parts = Path(norm).parts
        if any(p in {"orrery-telemetry", ".agentstack"} for p in arg_parts):
            return False
        if arg_parts[-1] == "orrery_backend.py":
            return True
        lower_parts = tuple(p.lower() for p in arg_parts)
        if ("orrery" in lower_parts or "orrery-cockpit" in lower_parts) and (
            arg_parts[-1] in {"server.js", "server.mjs", "server.cjs", "cockpit.py"}
            or lower_parts[-2:] in {
                ("bridge", "server.py"),
                ("bridge", "runtime_target.py"),
                ("dist", "server.js"),
                ("dist", "server.mjs"),
                ("cockpit", "server.py"),
            }
        ):
            return True
        return False
    return False


def _is_cockpit_backend(arguments):
    """True when argv executes the Cockpit Python backend, not just its app."""
    if not _is_cockpit_process(arguments):
        return False
    return any(isinstance(arg, str) and Path(arg).name == "orrery_backend.py"
               for arg in arguments[1:])


def inspect_cockpit_runtime(home, state=None):
    """Read-only evidence that an ORRERY Cockpit generation is running."""
    home = Path(home)
    report = {"running": False, "state": None, "state_error": False,
              "process_unverified": False, "backend_running": False,
              "unmatched_backend": False}
    state_path = home / "runtime/cockpit-service.json"
    cockpit_state = None
    if os.path.lexists(state_path):
        try:
            cockpit_state = read_record(state_path)
        except (OSError, ValueError, CutoverError):
            report["state_error"] = True
            report["running"] = True
    recorded_pid = None
    if cockpit_state is not None:
        report["state"] = cockpit_state
        for key in ("pid", "supervisor_pid"):
            candidate = cockpit_state.get(key)
            if type(candidate) is int:
                if recorded_pid is None:
                    recorded_pid = candidate
                if _pid_alive(candidate):
                    report["running"] = True

    pid_path = home / "runtime/cockpit.pid"
    if os.path.lexists(pid_path):
        raw = _read_private_text(pid_path)
        if raw is None:
            report["state_error"] = True
            report["running"] = True
        else:
            try:
                pid = int(raw.decode("utf-8", "strict").split()[0])
            except (IndexError, ValueError, UnicodeError):
                pid = None
                report["state_error"] = True
                report["running"] = True
            if _pid_alive(pid):
                report["running"] = True

    rows = _process_table()
    if rows is None:
        report["process_unverified"] = True
        return report

    uid = os.getuid()
    backend_pids = set()
    for pid, process_uid, arguments in rows:
        if pid == os.getpid() or process_uid != uid:
            continue
        if _is_cockpit_process(arguments):
            report["running"] = True
        if _is_cockpit_backend(arguments):
            backend_pids.add(pid)
    if backend_pids:
        # A live backend is a generation, not merely a running process. Every
        # observed backend must be the exact pid the Cockpit record names.
        report["running"] = True
        report["backend_running"] = True
        if recorded_pid is None or any(pid != recorded_pid for pid in backend_pids):
            report["unmatched_backend"] = True
    return report


def capability_gate(state, deployment=None, *, home=None):
    """Check each component against its own recorded generation.

    Mail requires both the running deployment and the next-start install record.
    Dashboard and Cockpit are satisfied only by their own install/payload record;
    a Mail deployment map that happens to list those names is not evidence.

    When ``home`` is provided, a Dashboard that is currently running must also
    prove the capability in its own runtime payload, and Cockpit is only
    required when Cockpit is declared in the install/deployment records or
    detected as running. Without ``home`` the historical unit-test contract is
    preserved exactly.
    """
    install_present, install_values = _capability_source(state)
    deployment_present, deployment_values = _capability_source(deployment)
    component_present = any(
        _component_capability_values(state, component)[0]
        or _component_capability_values(deployment, component)[0]
        for component in ("dashboard", "cockpit"))
    declared = install_present or deployment_present or component_present
    empty_map = ((install_present and not install_values)
                 or (deployment_present and not deployment_values))
    checks = []
    for name, (component, fix) in REQUIRED_CAPABILITIES.items():
        install_value = install_values.get(name) if install_present else None
        deployment_value = deployment_values.get(name) if deployment_present else None
        explicit_false = install_value is False or deployment_value is False
        branch_reason = ""
        not_applicable = False
        if name == "instance_origin_key_v1":
            ok = (bool(declared) and install_value is True
                  and deployment_value is True and not explicit_false and not empty_map)
            source = "install-state.json + deployment.json"
        else:
            # A Mail deployment that lists Dashboard/Cockpit names does not
            # prove those components were updated. Their own install record is
            # the sufficient source; a present component record must also be true.
            component_key = ("dashboard" if name == "dashboard_instance_resume_v1"
                             else "cockpit")
            state_present, state_component = _component_capability_values(
                state, component_key)
            dep_present, dep_component = _component_capability_values(
                deployment, component_key)
            dep_false = (dep_present and name in dep_component
                         and dep_component[name] is False)
            state_false = (state_present and name in state_component
                           and state_component[name] is False)
            next_start = (state_present and state_component.get(name) is True
                          and install_value is True)
            if name == "dashboard_instance_resume_v1" and home is not None:
                runtime = inspect_dashboard_runtime(home, state)
                dash_present, dash_values = _capability_source(runtime["state"])
                dash_value = dash_values.get(name) if dash_present else None
                dash_false = (dash_present and name in dash_values
                              and dash_values[name] is False)
                if runtime["process_unverified"]:
                    # The process table cannot prove the generation. A live
                    # service record is not evidence, and absence is not proof
                    # that the Dashboard is stopped.
                    ok = False
                    branch_reason = "running-generation-unverified"
                elif runtime["running"] or runtime["state_error"]:
                    # A running generation must prove the capability itself and
                    # be tied to one exact process generation.
                    if (runtime["state_error"] or not runtime["matched_supervisor"]
                            or runtime["unmatched_process"]):
                        ok = False
                        branch_reason = "running-generation-unverified"
                    elif dash_false or dep_false:
                        ok = False
                        branch_reason = "explicit-false"
                    elif dash_value is not True:
                        ok = False
                        branch_reason = "running-generation-missing"
                    else:
                        ok = (bool(declared) and next_start and not explicit_false
                              and not empty_map)
                        source = "runtime/dashboard-service.json + install-state.json"
                else:
                    # The absence of a Dashboard generation was proven by the
                    # process table; only then does next-start evidence suffice.
                    ok = (bool(declared) and next_start and not explicit_false
                          and not empty_map and not dash_false and not dep_false)
                    source = "install-state.json"
                    if not ok and (dash_false or dep_false):
                        branch_reason = "explicit-false"
            elif name == "cockpit_clean_env_v1" and home is not None:
                cockpit_declared = (
                    state_present or dep_present
                    or install_value is not None or deployment_value is not None
                )
                runtime = inspect_cockpit_runtime(home, state)
                rt_present, rt_values = _capability_source(runtime["state"])
                rt_value = rt_values.get(name) if rt_present else None
                rt_false = (rt_present and name in rt_values
                            and rt_values[name] is False)
                component_ok = (
                    state_present and dep_present
                    and state_component.get(name) is True
                    and dep_component.get(name) is True
                )
                if empty_map:
                    ok = False
                    source = ""
                    branch_reason = "empty-map"
                elif explicit_false or state_false or dep_false or rt_false:
                    ok = False
                    source = ""
                    branch_reason = "explicit-false"
                elif runtime["process_unverified"]:
                    ok = False
                    source = ""
                    branch_reason = "running-generation-unverified"
                elif runtime["running"] or runtime["state_error"]:
                    if runtime["state_error"] or runtime["unmatched_backend"]:
                        ok = False
                        source = ""
                        branch_reason = "running-generation-unverified"
                    elif rt_value is True:
                        ok = bool(declared)
                        source = "runtime/cockpit-service.json"
                    elif runtime["backend_running"]:
                        # A running backend is only trusted when its own record
                        # proves the capability for that exact process.
                        ok = False
                        source = ""
                        branch_reason = "running-generation-missing"
                    elif component_ok and install_value is True:
                        ok = bool(declared)
                        source = "install-state.json"
                    else:
                        ok = False
                        source = ""
                        branch_reason = "running-generation-missing"
                elif cockpit_declared:
                    ok = (bool(declared) and install_value is True and component_ok
                          and deployment_value is not False)
                    source = "install-state.json"
                    if not ok and not component_ok:
                        branch_reason = "component-record-missing"
                else:
                    # Cockpit is neither configured/recorded nor running.
                    ok = bool(declared)
                    source = "not-installed"
                    not_applicable = ok
            else:
                component_ok = (
                    state_present and dep_present
                    and state_component.get(name) is True
                    and dep_component.get(name) is True
                )
                ok = (bool(declared) and install_value is True and component_ok
                      and deployment_value is not False and not empty_map)
                source = "install-state.json"
                if not ok and not component_ok:
                    branch_reason = "component-record-missing"
        if ok:
            reason = ""
        elif branch_reason:
            reason = branch_reason
        elif empty_map:
            reason = "empty-map"
        elif explicit_false:
            reason = "explicit-false"
        elif not declared:
            reason = "not-recorded"
        elif install_value is None:
            reason = "not-recorded"
        elif name == "instance_origin_key_v1" and deployment_value is None:
            reason = "running-generation-missing"
        elif install_value is not True:
            reason = "not-true"
        else:
            reason = "component-record-missing"
        checks.append({
            "code": f"CAPABILITY_{name.upper()}",
            "capability": name,
            "component": component,
            "ok": ok,
            "source": source if ok else "",
            "sources": {
                "install-state.json": install_value,
                "deployment.json": deployment_value,
            },
            "reason": reason,
            "message": (f"{component} is not installed or running; {name} is not required."
                        if not_applicable else
                        f"{component} does not record the {name} capability for the "
                        "required running and next-start generations."
                        if not ok else f"{component} records {name}."),
            "fix": "" if ok else fix,
        })
    missing = [check for check in checks if not check["ok"]]
    return {
        "declared": bool(declared),
        "complete": bool(declared) and not missing,
        "checks": checks,
        "missing": missing,
    }


def capability_issues(capabilities):
    issues = []
    for check in capabilities.get("missing", []):
        issues.append({
            "code": f"CAPABILITY_MISSING_{check['capability'].upper()}",
            "message": check["message"],
            "fix": check["fix"],
            "severity": "blocked",
            "component": check["component"],
            "capability": check["capability"],
        })
    return issues


# ---------------------------------------------------------------------------
# Python candidate and shebang validation
# ---------------------------------------------------------------------------

def shebang_safe(path) -> bool:
    """A shebang path must be absolute, control/space-free and < 127 bytes."""
    if not isinstance(path, (str, os.PathLike)) or not str(path):
        return False
    text = str(path)
    raw = os.fsencode(text)
    def unsafe(char):
        return (char.isspace() or ord(char) < 0x20 or ord(char) == 0x7F
                or unicodedata.category(char) in {"Cc", "Cf"})
    return (
        raw.startswith(b"/")
        and len(raw) < SHEBANG_LIMIT
        and not any(unsafe(char) for char in text)
    )


def inspect_python(path, *, uid=None):
    """Read-only stat validation of a candidate Python executable."""
    uid = os.getuid() if uid is None else uid
    result = {"path": str(path), "ok": False, "reason": ""}
    try:
        candidate = Path(path)
        if not candidate.is_absolute():
            result["reason"] = "CANDIDATE_PYTHON_NOT_ABSOLUTE"
            return result
        info = candidate.stat()
        if not stat.S_ISREG(info.st_mode):
            result["reason"] = "CANDIDATE_PYTHON_NOT_REGULAR"
            return result
        if info.st_uid not in (0, uid):
            result["reason"] = "CANDIDATE_PYTHON_WRONG_OWNER"
            return result
        if info.st_mode & 0o022:
            result["reason"] = "CANDIDATE_PYTHON_GROUP_WRITABLE"
            return result
        owner_execute = bool(info.st_mode & stat.S_IXUSR)
        if info.st_uid == uid:
            executable = owner_execute and os.access(candidate, os.X_OK)
        else:
            executable = os.access(candidate, os.X_OK)
        if not executable or not os.access(candidate, os.R_OK):
            result["reason"] = "CANDIDATE_PYTHON_NOT_EXECUTABLE"
            return result
    except OSError:
        result["reason"] = "CANDIDATE_PYTHON_MISSING"
        return result
    result["ok"] = True
    result["mode"] = stat.S_IMODE(info.st_mode)
    return result


def _unique_paths(paths):
    seen = set()
    result = []
    for raw in paths:
        if raw in seen:
            continue
        seen.add(raw)
        result.append(raw)
    return result


def bootstrap_pythons(state, deployment=None):
    """Python paths that may be embedded in a shebang (not a venv executable)."""
    paths = []
    containers = [state if isinstance(state, dict) else {},
                  deployment if isinstance(deployment, dict) else {}]
    for container in containers:
        for key in ("bootstrap_python", "python_bin", "python"):
            value = container.get(key)
            if isinstance(value, str) and value:
                paths.append(value)
        agent_mail = container.get("agent_mail")
        if isinstance(agent_mail, dict):
            for key in ("bootstrap_python", "python_bin"):
                value = agent_mail.get(key)
                if isinstance(value, str) and value:
                    paths.append(value)
    return _unique_paths(paths)


def candidate_venv_pythons(deployment=None):
    """Candidate venv interpreters: stat-validated, never a shebang target."""
    paths = []
    if isinstance(deployment, dict):
        venv = deployment.get("candidate_venv")
        if isinstance(venv, str) and venv:
            candidate = Path(venv) / "bin/python"
            # A deployment may record a candidate venv that has not been
            # provisioned yet; a missing optional venv is not a broken install.
            if candidate.exists():
                paths.append(str(candidate))
    return _unique_paths(paths)


def candidate_pythons(home, state, deployment=None):
    """All recorded Python paths, for callers that only need the inventory."""
    return _unique_paths([
        *bootstrap_pythons(state, deployment),
        *candidate_venv_pythons(deployment),
    ])


# ---------------------------------------------------------------------------
# Verified management tools
# ---------------------------------------------------------------------------

def _allowed_temp_root(path, info):
    """Fixed system temp roots, independent of the TMPDIR environment value."""
    try:
        resolved = Path(path).resolve()
    except OSError:
        return False
    for raw in SYSTEM_TEMP_ROOTS:
        try:
            candidate = Path(raw).resolve()
        except OSError:
            continue
        if (resolved == candidate and info.st_uid == 0
                and info.st_mode & stat.S_ISVTX):
            return True
    return False


def _ancestors_safe(start, uid):
    parent = Path(start)
    while True:
        try:
            info = parent.stat()
        except OSError:
            return False
        is_root = parent.parent == parent
        if not stat.S_ISDIR(info.st_mode):
            return False
        if not is_root and info.st_uid not in (0, uid):
            return False
        # Standard Homebrew directories (/opt/homebrew/bin, Cellar) use mode
        # 0775 owned by the current user or root. Reject world-writable
        # directories (0o002) except for fixed sticky system temp roots.
        if info.st_mode & 0o002 and not _allowed_temp_root(parent, info):
            return False
        if parent.parent == parent:
            return True
        parent = parent.parent


def _resolve_tool_path(path, uid, hops=0):
    """Resolve symlinks one hop at a time, validating every hop's parent."""
    if hops > 40:
        return None
    candidate = Path(path)
    if not candidate.is_absolute():
        return None
    parts = candidate.parts
    current = Path(parts[0])
    for index, part in enumerate(parts[1:], 1):
        if part == ".":
            continue
        if part == "..":
            try:
                info = current.stat()
            except OSError:
                return None
            if not stat.S_ISDIR(info.st_mode):
                return None
            current = current.parent
            if not _ancestors_safe(current, uid):
                return None
            continue
        nxt = current / part
        try:
            info = nxt.lstat()
        except OSError:
            return None
        if stat.S_ISLNK(info.st_mode):
            if not _ancestors_safe(current, uid):
                return None
            if info.st_uid not in (0, uid):
                return None
            try:
                parent_info = current.stat()
            except OSError:
                return None
            if not stat.S_ISDIR(parent_info.st_mode) or parent_info.st_mode & 0o002:
                return None
            try:
                target = Path(os.readlink(nxt))
            except OSError:
                return None
            if not target.is_absolute():
                target = current / target
            rest = parts[index + 1:]
            return _resolve_tool_path(str(target.joinpath(*rest)), uid, hops + 1)
        if not _ancestors_safe(current, uid):
            return None
        current = nxt
    return current


def _verified_tool_path(path, uid):
    resolved = _resolve_tool_path(path, uid)
    if resolved is None:
        return None
    try:
        info = resolved.stat()
    except OSError:
        return None
    if not (
        stat.S_ISREG(info.st_mode)
        and info.st_uid in (0, uid)
        and info.st_mode & 0o022 == 0
        and bool(info.st_mode & 0o111)
        and _ancestors_safe(resolved.parent, uid)
    ):
        return None
    return resolved


def _tool_ok(path, uid):
    return _verified_tool_path(path, uid) is not None


def tool_path_ok(path, *, uid=None):
    """True when a tool path passes the same ownership/mode checks."""
    return _tool_ok(path, os.getuid() if uid is None else uid)


def _tool_directory_ok(path, uid):
    try:
        info = Path(path).stat()
    except OSError:
        return False
    return (
        stat.S_ISDIR(info.st_mode)
        and info.st_uid in (0, uid)
        and info.st_mode & 0o002 == 0
    )


def _recorded_tool_entry(name, state=None):
    """Return (present, value); a present key with an invalid value stays present."""
    if not isinstance(state, dict):
        return False, None
    raw = state.get("resolved_tools")
    if isinstance(raw, dict):
        if name not in raw:
            return False, None
        return True, raw.get(name)
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict) and item.get("name") == name:
                return True, item.get("path")
        return False, None
    return False, None


def _recorded_raw_tool(name, state=None):
    present, value = _recorded_tool_entry(name, state)
    if not present or not isinstance(value, str) or not value:
        return None
    return value


def _recorded_tool_resolution(name, value, *, uid, search_dirs=None):
    """Return ``(resolved, missing)`` for one recorded tool path.

    A recorded path that still exists but fails verification fails closed. A
    missing absolute path with the tool's own name is treated as moved (for
    example a Homebrew Cellar directory removed by an upgrade) and re-resolved
    through the same verified search rules.
    """
    resolved = _verified_tool_path(value, uid)
    if resolved is not None:
        return resolved, False
    missing = (bool(value) and Path(value).is_absolute()
               and Path(value).name == name and not os.path.lexists(value))
    if not missing:
        return None, False
    return _search_verified_tool(name, uid=uid, search_dirs=search_dirs), True


def recorded_tool(name, state=None, *, uid=None):
    """The verified physical path recorded in install-state.json, or None."""
    uid = os.getuid() if uid is None else uid
    value = _recorded_raw_tool(name, state)
    if not value:
        return None
    resolved, _missing = _recorded_tool_resolution(name, value, uid=uid)
    return str(resolved) if resolved is not None else None


def _configured_tool_directories(environ=None):
    """An explicit operator/test search list, or None when it is not set.

    When the variable is present it is authoritative: an empty or unusable
    value does not silently fall back to the fixed system directories.
    """
    source = os.environ if environ is None else environ
    raw = source.get(TOOL_DIRS_ENV)
    if raw is None:
        return None
    uid = os.getuid()
    directories = []
    for part in raw.split(os.pathsep):
        if not part:
            continue
        candidate = Path(part)
        if not candidate.is_absolute() or not _tool_directory_ok(candidate, uid):
            continue
        directories.append(str(candidate))
    return directories


def _search_verified_tool(name, *, uid, search_dirs=None):
    if search_dirs is None:
        configured = _configured_tool_directories()
        directories = TOOL_DIRECTORIES if configured is None else configured
        explicit = configured is not None
    else:
        directories = search_dirs
        explicit = True
    for base in directories:
        candidate = str(Path(base) / name)
        resolved = _verified_tool_path(candidate, uid)
        if resolved is not None:
            return resolved
    if explicit:
        return None
    candidate = shutil.which(name)
    return _verified_tool_path(candidate, uid) if candidate else None


def resolve_tool(name, *, state=None, uid=None, search_dirs=None):
    """Resolve one management tool to a verified absolute path.

    Priority: an explicitly recorded ``resolved_tools`` path, then an explicit
    search list (``search_dirs`` or ``AGENTSTACK_SCOPE_TOOL_DIRS``), then the
    fixed Homebrew/standard directories, then a verified ``PATH`` candidate.
    An existing recorded path that fails verification fails closed; it is a
    sign that install-state.json was corrupted or tampered with, so it never
    falls through to another path. A recorded path that is simply missing is
    re-resolved through the same verified search rules.
    """
    uid = os.getuid() if uid is None else uid
    present, recorded_value = _recorded_tool_entry(name, state)
    if present:
        if not isinstance(recorded_value, str) or not recorded_value:
            return None
        resolved, _missing = _recorded_tool_resolution(
            name, recorded_value, uid=uid, search_dirs=search_dirs)
        return str(resolved) if resolved is not None else None
    resolved = _search_verified_tool(name, uid=uid, search_dirs=search_dirs)
    return str(resolved) if resolved is not None else None


def _platform_inapplicable_tool(name):
    """True when ``name`` is a platform-manager tool this OS never uses."""
    if sys.platform != "darwin":
        return name == "launchctl"
    return name in {"systemctl", "systemd-run"}


def tool_report(name, *, state=None, uid=None, search_dirs=None):
    uid = os.getuid() if uid is None else uid
    present, recorded = _recorded_tool_entry(name, state)
    if present:
        if recorded is None and _platform_inapplicable_tool(name):
            # A recorded null is the installer's own "not present" marker for a
            # manager this platform does not use; it is not an unsafe path.
            return {"name": name, "path": "", "ok": True, "not_applicable": True,
                    "reason": "TOOL_NOT_APPLICABLE", "recorded": ""}
        resolved = None
        missing = False
        if isinstance(recorded, str) and recorded:
            resolved, missing = _recorded_tool_resolution(
                name, recorded, uid=uid, search_dirs=search_dirs)
        if resolved is not None:
            report = {"name": name, "path": str(resolved), "ok": True}
            if missing:
                report["rebound_from"] = recorded
            return report
        report = {"name": name, "path": "", "ok": False,
                  "reason": "RESOLVED_TOOL_UNSAFE",
                  "recorded": recorded if isinstance(recorded, str) else ""}
        if missing:
            report["missing"] = True
        return report
    path = resolve_tool(name, state=state, uid=uid, search_dirs=search_dirs)
    result = {"name": name, "path": path or "", "ok": path is not None}
    if path is None:
        result["reason"] = "TOOL_NOT_FOUND"
    return result


# ---------------------------------------------------------------------------
# tmux observation
# ---------------------------------------------------------------------------

def _locale_available():
    command = shutil.which("locale")
    if command is None:
        for candidate in ("/usr/bin/locale", "/bin/locale"):
            if os.access(candidate, os.X_OK):
                command = candidate
                break
    if command is None:
        return None
    try:
        done = subprocess.run([command, "-a"], capture_output=True, text=True, timeout=2)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    return {line.strip().lower().replace("-", "").replace("_", "").replace(".", "")
            for line in done.stdout.splitlines() if line.strip()}


def utf8_locale():
    """A locale confirmed by ``locale -a``; None means it cannot be proven."""
    preferred = (("en_US.UTF-8", "C.UTF-8") if sys.platform == "darwin"
                 else ("C.UTF-8", "en_US.UTF-8"))
    available = _locale_available()
    if not available:
        return None
    for name in preferred:
        if name.lower().replace("-", "").replace("_", "").replace(".", "") in available:
            return name
    for name in ("UTF-8", "utf8"):
        if name.lower().replace("-", "").replace("_", "").replace(".", "") in available:
            return name
    return None


def tmux_environment(environ=None, *, locale=None):
    """The minimal tmux client environment: no inherited session or tab hazards."""
    locale = utf8_locale() if locale is None else locale
    if locale is None:
        raise CutoverError("TMUX_LOCALE_UNVERIFIED")
    source = os.environ if environ is None else environ
    env = {key: value for key, value in source.items()
           if key not in {"TMUX", "TMUX_PANE", "LC_ALL", "LANGUAGE"}}
    env["LC_CTYPE"] = locale
    env["LC_MESSAGES"] = "C"
    return env


def _tmux_socket_issue(path, reason):
    return {
        "code": "WRITER_STATE_UNVERIFIED",
        "message": f"The tmux endpoint {path} cannot be trusted ({reason}).",
        "fix": ("Repair the ownership or permissions of the tmux socket directory, or stop "
                "the unmanaged tmux server, then run the plan again."),
        "severity": "unknown",
    }


def managed_tmux_sockets(environ=None, *, base=None):
    """Enumerate this UID's managed tmux endpoints with ownership/mode checks.

    The inherited ``TMUX`` value is deliberately ignored: it may name a dead or
    substituted socket. Only the product-owned global directory and the legacy
    per-UID default server are inspected. ``base`` is an in-process test seam
    for the otherwise fixed temporary directory.
    """
    source = os.environ if environ is None else environ
    uid = os.getuid()
    sockets = []
    issues = []

    def check_directory(path: Path):
        try:
            info = path.lstat()
        except FileNotFoundError:
            return False
        except OSError:
            issues.append(_tmux_socket_issue(path, "directory unreadable"))
            return False
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != uid
                or info.st_mode & 0o077
                or info.st_mode & (stat.S_IRUSR | stat.S_IXUSR)
                != (stat.S_IRUSR | stat.S_IXUSR)):
            issues.append(_tmux_socket_issue(
                path, "unsafe directory mode or owner, or not readable/searchable"))
            return False
        return True

    def check_socket(path: Path):
        try:
            info = path.lstat()
        except FileNotFoundError:
            return
        except OSError:
            issues.append(_tmux_socket_issue(path, "socket unreadable"))
            return
        if (not stat.S_ISSOCK(info.st_mode) or info.st_uid != uid
                or info.st_mode & 0o007 or info.st_mode & 0o600 != 0o600):
            issues.append(_tmux_socket_issue(path, "unsafe socket mode or owner"))
            return
        sockets.append(path)

    # The product root is fixed. Tests that need a different root pass the
    # explicit ``base`` argument; no inherited environment value can remove the
    # fixed /tmp/orrery-tmux-<uid> observation contract.
    roots = [Path(base).resolve()] if base is not None else [Path("/tmp").resolve()]
    seen = set()
    for temp_root in roots:
        global_dir = temp_root / f"orrery-tmux-{uid}"
        if not check_directory(global_dir):
            continue
        try:
            entries = sorted(
                global_dir / name for name in os.listdir(global_dir)
                if name.endswith(".sock")
            )
        except OSError:
            issues.append(_tmux_socket_issue(global_dir, "directory cannot be listed"))
            continue
        for entry in entries:
            check_socket(entry)
    legacy_root = (Path(base).resolve() if base is not None
                   else Path(source.get("TMUX_TMPDIR") or "/tmp").resolve())
    legacy_dir = legacy_root / f"tmux-{uid}"
    if check_directory(legacy_dir):
        check_socket(legacy_dir / "default")
    return list(dict.fromkeys(sockets)), issues


def parse_tmux_rows(output: str, *, expected_columns: int | None = None):
    """Parse pane rows; only a truly empty string means zero panes.

    ``expected_columns`` makes the caller's format contract strict. The
    production observer passes 4; a 3-column row in that stream is a truncated
    row, not a legacy success. Tests that intentionally parse 3 columns pass
    ``expected_columns=3`` (or omit it for the compatibility parser).
    Whitespace-only output is not an empty server.
    """
    if output == "":
        return [], ""
    if not output.strip():
        return [], "blank"
    rows = []
    for line in output.splitlines():
        columns = line.split("\t")
        if expected_columns is not None and len(columns) != expected_columns:
            return [], "malformed"
        if len(columns) == 3:
            pane_id, name, command, cwd = "", columns[0], columns[1], columns[2]
        elif len(columns) == 4:
            pane_id, name, command, cwd = columns
        else:
            return [], "malformed"
        if not all((name, command, cwd)):
            return [], "malformed"
        if expected_columns == 4 and not re.fullmatch(r"%\d+", pane_id):
            return [], "malformed"
        rows.append((pane_id, name, command, cwd))
    if not rows:
        return [], "empty"
    return rows, ""


# ---------------------------------------------------------------------------
# Legacy Mail restart-loop detection
# ---------------------------------------------------------------------------

SHELL_BASENAMES = {"sh", "bash", "dash", "zsh", "ksh", "mksh"}


def _read_proc_arguments(pid):
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return None
    if not raw:
        return None
    if not raw.endswith(b"\0"):
        return None
    return [part.decode("utf-8", "surrogateescape") for part in raw[:-1].split(b"\0")]


def _darwin_arguments(pid):
    import ctypes
    import struct

    limit = 1024 * 1024
    try:
        libc = ctypes.CDLL("/usr/lib/libSystem.dylib", use_errno=True)
        sysctl = libc.sysctl
        mib = (ctypes.c_int * 3)(1, 49, pid)  # CTL_KERN, KERN_PROCARGS2
        size = ctypes.c_size_t()
        if sysctl(mib, len(mib), None, ctypes.byref(size), None, 0) != 0:
            return None
        if not 4 < size.value <= limit:
            return None
        buffer = ctypes.create_string_buffer(size.value)
        if sysctl(mib, len(mib), buffer, ctypes.byref(size), None, 0) != 0:
            return None
        data = buffer.raw[:size.value]
        argc = struct.unpack_from("=i", data)[0]
        if argc <= 0 or argc > 4096:
            return None
        _, separator, rest = data[4:].partition(b"\0")
        if not separator:
            return None
        parts = rest.lstrip(b"\0").split(b"\0", argc)
        if len(parts) < argc:
            return None
        return [part.decode("utf-8", "surrogateescape") for part in parts[:argc]]
    except (OSError, ValueError, OverflowError):
        return None


def _read_proc_processes():
    proc = Path("/proc")
    if not proc.is_dir():
        return None
    rows = []
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            uid = entry.stat().st_uid
        except OSError:
            continue
        arguments = _read_proc_arguments(int(entry.name))
        if arguments:
            rows.append((int(entry.name), uid, arguments))
    return rows


def _darwin_process_states():
    try:
        done = subprocess.run(["/bin/ps", "-axo", "pid=,uid=,state="],
                              capture_output=True, text=True, timeout=5,
                              env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"})
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    states = {}
    for line in done.stdout.splitlines():
        parts = line.split()
        if len(parts) != 3 or not parts[0].isdigit() or not parts[1].isdigit():
            return None
        states[int(parts[0])] = (int(parts[1]), parts[2])
    return states or None


def _darwin_processes(*, uid=None):
    states = _darwin_process_states()
    if states is None:
        return None
    uid = os.getuid() if uid is None else uid
    rows = {pid: _darwin_arguments(pid)
            for pid, (owner, state) in states.items()
            if owner == uid and not state.startswith("Z")}
    pending = [pid for pid, arguments in rows.items() if arguments is None]
    for delay in (0.05, 0.1, 0.2):
        if not pending:
            break
        sleep(delay)
        current = _darwin_process_states()
        if current is None:
            break

        # Retry only failed reads for PIDs still alive under the original UID.
        remaining = []
        for pid in pending:
            latest = current.get(pid)
            if latest is None or latest[1].startswith("Z"):
                del rows[pid]
                continue
            if latest[0] != uid:
                continue
            arguments = _darwin_arguments(pid)
            if arguments is None:
                remaining.append(pid)
            else:
                rows[pid] = arguments
        pending = remaining
    return [(pid, uid, arguments) for pid, arguments in rows.items()]


def _ps_command():
    return "/bin/ps" if sys.platform == "darwin" else shutil.which("ps")


def _ps_processes():
    command = _ps_command()
    if command is None:
        return None
    try:
        done = subprocess.run([command, "-axo", "pid=,uid=,command="],
                              capture_output=True, text=True, timeout=5,
                              env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"})
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    rows = []
    for line in done.stdout.splitlines():
        parts = line.split(None, 2)
        if len(parts) != 3 or not parts[0].isdigit() or not parts[1].isdigit():
            continue
        try:
            arguments = shlex.split(parts[2])
        except ValueError:
            arguments = None
        rows.append((int(parts[0]), int(parts[1]), arguments))
    return rows


def _loop_script(arguments):
    """The script path only when argv[0] is the script or a shell interpreter.

    A Python process that merely has "sh" and the script path as data
    arguments is not a shell execution. Shell options are skipped before the
    first non-option script argument.
    """
    if not arguments:
        return ""
    argv = list(arguments)
    if len(argv) == 1 and " " in argv[0]:
        try:
            argv = shlex.split(argv[0])
        except ValueError:
            return ""
    if not argv:
        return ""
    if argv[0].startswith("/") and argv[0].endswith("/run-agentstack-mail.sh"):
        return argv[0]
    if Path(argv[0]).name not in SHELL_BASENAMES:
        return ""
    for argument in argv[1:]:
        if argument.startswith("-"):
            if "c" in argument[1:]:
                # sh -c <string> is a command string, not a script file.
                return ""
            continue
        return argument if (argument.startswith("/")
                            and argument.endswith("/run-agentstack-mail.sh")) else ""
    return ""


def _process_birth_epoch(pid):
    """Best-effort process start time; None means it cannot be proven."""
    stat_path = Path(f"/proc/{pid}/stat")
    try:
        raw = stat_path.read_text(encoding="utf-8")
        fields = raw.rsplit(") ", 1)[1].split()
        start_ticks = int(fields[19])
        btime = None
        for line in Path("/proc/stat").read_text(encoding="utf-8").splitlines():
            if line.startswith("btime "):
                btime = int(line.split()[1])
                break
        if btime is None:
            return None
        return btime + start_ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError, AttributeError):
        pass
    command = _ps_command()
    if command is None:
        return None
    try:
        done = subprocess.run([command, "-p", str(pid), "-o", "lstart="],
                              capture_output=True, text=True, timeout=3,
                              env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"})
        if done.returncode != 0 or not done.stdout.strip():
            return None
        import datetime
        return datetime.datetime.strptime(
            done.stdout.strip(), "%a %b %d %H:%M:%S %Y").timestamp()
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _normalise_path(path):
    try:
        return os.path.normpath(str(Path(path).absolute()))
    except (OSError, ValueError):
        return ""


def _process_birth_token(pid):
    """Canonical observed birth token for this process, or None."""
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        fields = raw.rsplit(") ", 1)[1].split()
        return f"linux:{fields[19]}"
    except (OSError, ValueError, IndexError):
        pass
    command = _ps_command()
    if command is None:
        return None
    try:
        done = subprocess.run([command, "-p", str(pid), "-o", "lstart="],
                              capture_output=True, text=True, timeout=3,
                              env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"})
        value = done.stdout.strip()
        return f"darwin:{value}" if done.returncode == 0 and value else None
    except (OSError, subprocess.SubprocessError):
        return None


def _birth_not_before(child, parent):
    """True when child's observed birth is at/after the supervisor's."""
    try:
        if str(child).startswith("linux:") and str(parent).startswith("linux:"):
            return int(str(child).split(":", 1)[1]) >= int(str(parent).split(":", 1)[1])
    except ValueError:
        return False
    return True


def _process_arguments(pid):
    arguments = _read_proc_arguments(pid)
    if arguments is None and sys.platform == "darwin":
        arguments = _darwin_arguments(pid)
    if arguments is None:
        arguments = next((row[2] for row in (_ps_processes() or [])
                          if row[0] == pid), None)
    return arguments


def _is_log_runner_supervisor(pid, runner, uid):
    if not isinstance(pid, int) or pid <= 0:
        return None
    arguments = _process_arguments(pid)
    if not arguments or _process_uid(pid) != uid:
        return None
    python = Path(str(arguments[0])).name if arguments else ""
    if not (python.startswith("python") or python.endswith("python3")
            or _is_macos_framework_python(str(arguments[0]))):
        return None
    if len(arguments) < 5:
        return None
    script = Path(str(arguments[1]))
    if script.name != "mail_log_runner.py" or not script.is_absolute():
        return None
    if str(arguments[3]) not in {"/bin/bash", "bash"}:
        return None
    if str(arguments[4]) != str(runner):
        return None
    return _process_birth_token(pid)


def _process_uid(pid):
    try:
        return Path(f"/proc/{pid}").stat().st_uid
    except OSError:
        pass
    command = _ps_command()
    if command is None:
        return None
    try:
        done = subprocess.run([command, "-p", str(pid), "-o", "uid="],
                              capture_output=True, text=True, timeout=3,
                              env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"})
        value = done.stdout.strip()
        return int(value) if done.returncode == 0 and value.isdigit() else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _process_ppid(pid):
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        return int(raw.rsplit(") ", 1)[1].split()[1])
    except (OSError, ValueError, IndexError):
        pass
    command = _ps_command()
    if command is None:
        return None
    try:
        done = subprocess.run([command, "-p", str(pid), "-o", "ppid="],
                              capture_output=True, text=True, timeout=3,
                              env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"})
        value = done.stdout.strip()
        return int(value) if done.returncode == 0 and value.isdigit() else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def legacy_mail_loops(home, *, current_runners=(), current_pids=(), uid=None,
                      current_birth=None, current_supervisor_pid=None,
                      processes=None):
    """Find old ``run-agentstack-mail.sh`` loops owned by this UID and install.

    Detection does not depend on the Mail port: a loop that is not listening is
    exactly the condition the port-only check missed. Only a process that
    executes the script directly or through a shell is considered; a process
    that merely mentions the filename as data is ignored. Only scripts below
    this installation are considered, so another installation's healthy Mail is
    never reported.
    """
    uid = os.getuid() if uid is None else uid
    home = Path(home)
    home_prefix = _normalise_path(home)
    if not home_prefix:
        return {"verified": False, "loops": []}
    current = {_normalise_path(path) for path in current_runners if isinstance(path, str)}
    current_pids = {pid for pid in current_pids if type(pid) is int}
    rows = _process_table(uid=uid) if processes is None else processes
    if rows is None:
        return {"verified": False, "loops": []}
    loops = []
    seen = set()
    unverified = False
    for pid, process_uid, arguments in rows:
        if pid == os.getpid() or process_uid != uid:
            continue
        if arguments is None:
            unverified = True
            continue
        script = _loop_script(arguments)
        if not script:
            continue
        script = _normalise_path(script)
        if not (script == home_prefix or script.startswith(home_prefix + os.sep)):
            continue
        parent = _process_ppid(pid)
        observed_birth = _process_birth_token(pid)
        # Standard layout: mail_log_runner.py supervisor -> child shell runner.
        supervisor_pid = current_supervisor_pid
        supervisor_birth = None
        if supervisor_pid is None and current_pids:
            for candidate in current_pids:
                if _is_log_runner_supervisor(candidate, script, uid):
                    supervisor_pid = candidate
                    supervisor_birth = _process_birth_token(candidate)
                    break
        if supervisor_pid is not None and script in current:
            supervisor_birth = supervisor_birth or _is_log_runner_supervisor(
                int(supervisor_pid), script, uid)
            if (supervisor_birth is not None and parent == int(supervisor_pid)
                    and observed_birth is not None
                    and _birth_not_before(observed_birth, supervisor_birth)):
                # A child of the verified log-runner supervisor is current.
                continue
        if script in current and current_pids and pid in current_pids:
            # Direct pidfile authority needs a recorded birth and supervisor.
            if (current_birth is not None and observed_birth is not None
                    and str(current_birth) == str(observed_birth)
                    and current_supervisor_pid is not None
                    and parent == int(current_supervisor_pid)):
                continue
        if (pid, script) in seen:
            continue
        seen.add((pid, script))
        loops.append({"pid": pid, "path": script, "listening": None})
    return {"verified": not unverified, "loops": loops}


# ---------------------------------------------------------------------------
# Aggregated read-only preflight
# ---------------------------------------------------------------------------

def _preflight_issue(code, message, fix, severity):
    return {"code": code, "message": message, "fix": fix, "severity": severity}


def preflight_report(home, state, settings, mail, database, protected, *, offline=False):
    """Collect the read-only preflight checks without changing any state.

    The report returns both a detailed ``checks`` ledger and the subset of
    issues that must influence the plan result. Legacy installations that do
    not record a capability map or a bridge env remain compatible: an absent
    record is reported as skipped, not as a mismatch.
    """
    home = Path(home)
    checks = []
    issues = []

    def add(code, ok, *, message, fix="", severity="blocked", auto_fixable=False,
            component="", **extra):
        item = {
            "code": code,
            "ok": bool(ok),
            "severity": "" if ok else severity,
            "message": message,
            "fix": "" if ok else fix,
            "auto_fixable": bool(auto_fixable),
            "component": component,
        }
        item.update(extra)
        checks.append(item)
        if not ok:
            issue = _preflight_issue(code, message, fix, severity)
            issue.update({key: value for key, value in item.items()
                          if key not in {"code", "ok", "severity", "message", "fix"}})
            issues.append(issue)
        return item

    deployment = None
    if mail.get("deployment"):
        try:
            deployment = read_record(file_path(mail["deployment"]))
        except (OSError, ValueError, CutoverError):
            deployment = None

    # Install directory itself must remain owner-controlled (group/other write
    # is unsafe for a directory holding the Mail database and env.sh).
    try:
        directory(home)
        add("PREFLIGHT_INSTALL_DIRECTORY", True,
            message="The installation directory is owner-controlled.")
    except (OSError, ValueError, CutoverError):
        add("PREFLIGHT_INSTALL_DIRECTORY", False,
            message="The installation directory is missing, linked or group/other writable.",
            fix="Make the installation directory a physical, owner-controlled directory.",
            severity="unknown")

    # signals directory: the 0775/umask-0002 defect must be visible in plan.
    signals = ""
    if deployment:
        signals = _service_env_value(deployment.get("service_env"),
                                     "AGENTSTACK_MAIL_NOTIFICATIONS_SIGNALS_DIR")
    if not signals and isinstance(state.get("agent_mail"), dict):
        candidate = state["agent_mail"].get("signals_dir")
        if isinstance(candidate, str):
            signals = candidate
    if signals:
        try:
            if not os.path.lexists(signals):
                add("PREFLIGHT_SIGNALS_DIRECTORY", True,
                    message="The signals directory does not exist yet.")
            else:
                directory(signals)
                add("PREFLIGHT_SIGNALS_DIRECTORY", True,
                    message="The signals directory is not group/other writable.")
        except (OSError, ValueError, CutoverError):
            try:
                mode = stat.S_IMODE(Path(signals).lstat().st_mode)
            except OSError:
                mode = None
            add("PREFLIGHT_SIGNALS_DIRECTORY", False,
                message=f"The signals directory {signals} is group/other writable.",
                fix="Recreate the signals directory with mode 0700 (owner-only).",
                component="Mail", mode=mode)

    # Bridge conditions: only a bridge that actually has an env.sh participates.
    plan_view = {"mail": mail, "database": database, "protected": protected}
    project_keys = {project["human_key"] for project in database.get("projects", [])
                    if isinstance(project, dict) and isinstance(project.get("human_key"), str)}
    project_keys.update(key for key in database.get("legacy_project_keys", [])
                        if isinstance(key, str))
    try:
        bridge = inspect_bridge(home, plan_view, state,
                                project_keys=project_keys or None)
    except (OSError, ValueError, CutoverError):
        bridge = None
    if bridge is None:
        bridge_state = None
        state_file = home / "integrations/codex_app/install-state.json"
        if os.path.lexists(state_file):
            try:
                bridge_state = read_record(state_file)
            except (OSError, ValueError, CutoverError):
                bridge_state = {}
        configured = isinstance(bridge_state, dict) and any(
            key in bridge_state for key in ("agent_mail_url", "project_key", "signals_dir",
                                            "runtime_dir", "service"))
        if configured:
            add("PREFLIGHT_BRIDGE_ENV_MISSING", False,
                message="The Codex App bridge manifest exists but its env.sh is missing.",
                fix="Restore the bridge env.sh from the installer or reinstall the bridge.",
                component="Codex App bridge")
        else:
            add("PREFLIGHT_BRIDGE", True,
                message="No Codex App bridge env.sh is installed.",
                component="Codex App bridge")
    else:
        for condition in bridge["conditions"]:
            add(condition["code"], condition["ok"],
                message=condition["message"],
                fix=condition["fix"],
                auto_fixable=condition["auto_fixable"],
                component="Codex App bridge",
                condition=condition["condition"])

    # Capability gate: absent metadata is legacy, not a hard failure.
    capabilities = capability_gate(state, deployment, home=home)
    if not capabilities["declared"]:
        add("PREFLIGHT_CAPABILITIES", True,
            message="No capability map is recorded; using the checkout build gate.",
            component="installation")
    else:
        for check in capabilities["checks"]:
            code = (check["code"] if check["ok"]
                    else f"CAPABILITY_MISSING_{check['capability'].upper()}")
            add(code, check["ok"], message=check["message"],
                fix=check["fix"], component=check["component"],
                capability=check["capability"])

    # Bootstrap and candidate-venv Python are different contracts: only the
    # bootstrap path is embedded in a shebang, while a venv interpreter is a
    # normal executable target. Never execute either one here.
    bootstrap_paths = bootstrap_pythons(state, deployment)
    venv_paths = candidate_venv_pythons(deployment)
    python_paths = _unique_paths([*bootstrap_paths, *venv_paths])
    if python_paths:
        for path in python_paths:
            result = inspect_python(path)
            add("PREFLIGHT_PYTHON", result["ok"],
                message=(f"The recorded Python {path} is safe to execute."
                         if result["ok"] else
                         f"The recorded Python {path} is not a safe executable "
                         f"({result['reason']})."),
                fix="Point the Python record at an owner-controlled, "
                    "non-group-writable executable.",
                component="Mail", path=path, reason=result["reason"])
        for path in bootstrap_paths:
            if shebang_safe(path):
                add("BOOTSTRAP_PATH_SHEBANG_SAFE", True,
                    message=f"The bootstrap Python {path} is safe in a shebang.",
                    component="Mail", path=path)
            else:
                add("BOOTSTRAP_PATH_NOT_SHEBANG_SAFE", False,
                    message=(f"The bootstrap Python {path} cannot be used in a shebang "
                             "(absolute ASCII, no whitespace/control characters, < 127 bytes)."),
                    fix="Install the bootstrap Python at a whitespace-free ASCII absolute "
                        "path shorter than 127 bytes.",
                    component="Mail", path=path)
    else:
        add("PREFLIGHT_PYTHON", True,
            message="No candidate Python is recorded yet.")

    # Only explicitly recorded tools are checked here; an unrecorded system
    # tool is not evidence of a broken installation.
    recorded_tools = state.get("resolved_tools")
    tool_names = []
    tools = {}
    invalid_tool_map = False
    if isinstance(recorded_tools, dict):
        tool_names = sorted(str(name) for name in recorded_tools)
    elif isinstance(recorded_tools, list):
        tool_names = sorted({item["name"] for item in recorded_tools
                             if isinstance(item, dict) and isinstance(item.get("name"), str)})
    elif recorded_tools is not None:
        add("PREFLIGHT_TOOL", False,
            message="resolved_tools is not a mapping or list.",
            fix="Re-run the installer so resolved_tools is recorded as a tool map.",
            component="installation")
        invalid_tool_map = True
        tool_names = []
    if tool_names:
        tools = {}
        for name in tool_names:
            report = tool_report(name, state=state)
            tools[name] = report
            if report["ok"] and report.get("not_applicable"):
                message = f"{name} is not applicable on this platform."
            elif report["ok"]:
                if report.get("rebound_from"):
                    message = (f"The recorded {name} path {report['rebound_from']} is gone; "
                               f"{name} now resolves to the verified {report['path']}.")
                else:
                    message = f"{name} resolves to the verified {report['path']}."
            elif report.get("missing"):
                message = (f"The recorded {name} path is missing (probably upgraded), "
                           "and no verified replacement was found.")
            else:
                message = (f"The recorded {name} path no longer passes "
                           "ownership/mode checks.")
            add("PREFLIGHT_TOOL", report["ok"],
                message=message,
                fix=f"Re-run the installer so {name} is recorded from a trusted absolute path.",
                component="installation", tool=name)
    elif not invalid_tool_map:
        tools = {}
        add("PREFLIGHT_TOOL", True,
            message="No management tool paths are recorded yet.")

    # An old runner loop under this install is unsafe even without the port.
    pidfile = mail.get("pidfile")
    current_runners = []
    pidfile_runner = ""
    current_pids = []
    current_birth = None
    current_supervisor_pid = None
    if pidfile:
        try:
            lines = Path(pidfile).read_text(encoding="utf-8").splitlines()
            if lines and lines[0].strip().isdigit():
                current_pids.append(int(lines[0].strip()))
            if len(lines) > 1 and lines[1].strip():
                pidfile_runner = lines[1].strip()
                current_runners.append(pidfile_runner)
        except (OSError, UnicodeError):
            pass
    agent_mail = state.get("agent_mail")
    recorded_runners = []
    install_deployment = None
    if isinstance(agent_mail, dict):
        if isinstance(agent_mail.get("runner"), str):
            recorded_runners.append(agent_mail["runner"])
        for key in ("service_env",):
            value = agent_mail.get(key)
            if isinstance(value, str) and value:
                recorded_runners.append(str(Path(value).parent / "run-agentstack-mail.sh"))
        metadata = agent_mail.get("deployment_metadata")
        if isinstance(metadata, str) and metadata:
            try:
                install_deployment = read_record(Path(metadata))
            except (OSError, ValueError, CutoverError):
                install_deployment = None
            recorded_runners.append(str(Path(metadata).parent / "run-agentstack-mail.sh"))
            if isinstance(install_deployment, dict) and isinstance(
                    install_deployment.get("service_env"), str):
                recorded_runners.append(str(Path(install_deployment["service_env"]).parent
                                             / "run-agentstack-mail.sh"))
    deployment_mismatch = False
    if recorded_runners:
        unique_runners = list(dict.fromkeys(_normalise_path(path) for path in recorded_runners))
        if len(unique_runners) > 1:
            deployment_mismatch = True
        if pidfile_runner and _normalise_path(pidfile_runner) not in unique_runners:
            deployment_mismatch = True
        if deployment_mismatch:
            add("CUTOVER_DEPLOYMENT_MISMATCH", False,
                message="install-state / pidfile / supervised runner point at different renders.",
                fix="Reconcile the Mail deployment record and the running supervisor before migrating.",
                component="Mail")
            current_runners = []
        else:
            current_runners = recorded_runners
    elif isinstance(deployment, dict) and isinstance(deployment.get("service_env"), str):
        # Old installations without an agent_mail deployment record may only
        # have the observation-time deployment.json.
        current_runners = [str(Path(deployment["service_env"]).parent
                               / "run-agentstack-mail.sh")]
    for container in (agent_mail, state, deployment):
        if not isinstance(container, dict):
            continue
        if current_birth is None:
            for key in ("runner_birth", "process_birth", "birth",
                        "runner_process_birth", "process_start"):
                value = container.get(key)
                if isinstance(value, (str, int)) and str(value):
                    current_birth = value
                    break
        if current_supervisor_pid is None:
            for key in ("supervisor_pid", "runner_supervisor_pid", "parent_pid"):
                value = container.get(key)
                if type(value) is int:
                    current_supervisor_pid = value
                    break
    if (current_supervisor_pid is None and current_pids and current_runners):
        for candidate in current_pids:
            if _is_log_runner_supervisor(candidate, current_runners[0], os.getuid()):
                current_supervisor_pid = candidate
                break
    loops = legacy_mail_loops(home, current_runners=current_runners,
                               current_pids=current_pids,
                               current_birth=current_birth,
                               current_supervisor_pid=current_supervisor_pid)
    if not loops["verified"]:
        add("PREFLIGHT_LEGACY_MAIL_LOOP", False,
            message="The process table cannot be inspected, so an old Mail "
                    "restart loop is unknown.",
            fix="Run the plan on a host where /proc or ps can list this user's processes.",
            severity="unknown", component="Mail")
    elif loops["loops"]:
        pids = ", ".join(str(item["pid"]) for item in loops["loops"])
        add("PREFLIGHT_LEGACY_MAIL_LOOP", False,
            message=f"An old run-agentstack-mail.sh restart loop is still running (pid {pids}).",
            fix="Stop the old runner loop and disable its trigger before switching Mail.",
            component="Mail", pids=[item["pid"] for item in loops["loops"]])
    else:
        add("PREFLIGHT_LEGACY_MAIL_LOOP", True,
            message="No old run-agentstack-mail.sh loop is running.")

    blocked = [item for item in checks if not item["ok"] and item["severity"] != "unknown"]
    unknown = [item for item in checks if not item["ok"] and item["severity"] == "unknown"]
    result = "blocked" if blocked else "unknown" if unknown else "ready"
    return {
        "result": result,
        "checks": checks,
        "issues": issues,
        "capabilities": capabilities,
        "tools": tools,
    }


# ---------------------------------------------------------------------------
# Compatibility aliases
# ---------------------------------------------------------------------------
# The apply path historically used private names. Keep both spellings so a
# caller can import the shared helpers without depending on the move.

_physical = physical
_directory = directory
_regular = regular
_read_record = read_record
_may_be_absent = may_be_absent
_file_path = file_path
_source_paths = source_paths
_installation_sources = installation_sources
_validate_sources = validate_sources
_check_signals = check_signals
bridge_conditions = inspect_bridge
check_capabilities = capability_gate
tool_path = resolve_tool
tmux_sockets = managed_tmux_sockets
legacy_mail_restart_loops = legacy_mail_loops
shebang_path_safe = shebang_safe
inspect_candidate_python = inspect_python


def bridge_mismatches(home, plan, state, *, project_keys=None):
    """Return only the failed bridge conditions, each with its own reason code."""
    bridge = inspect_bridge(home, plan, state, project_keys=project_keys)
    if bridge is None:
        return []
    return [dict(item) for item in bridge["conditions"] if not item["ok"]]
