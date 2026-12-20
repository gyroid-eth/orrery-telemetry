"""Preflight and attended cutover for the project -> instance Mail migration."""

from __future__ import annotations

import argparse
import functools
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import re
import shlex
import socket
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import types
import unicodedata
from urllib.parse import urlsplit
from xml.parsers.expat import ExpatError

try:  # Imported as bin.lib.scope_migrate.
    from . import scope_migrate_checks as checks
    from . import sqlite_snapshot
except ImportError:  # Executed directly by bin/agentstack-scope-migrate.
    try:
        import scope_migrate_checks as checks  # type: ignore[no-redef]
    except ImportError:
        # A payload installed before the shared checks module existed can
        # still compute its read-only plan. The next install publishes the
        # module; until then the legacy inspection path below is used.
        checks = None  # type: ignore[assignment]
    import sqlite_snapshot  # type: ignore[no-redef]

# Reading the plan must not leave bytecode caches in the installation or repo.
sys.dont_write_bytecode = True

EXIT_READY = 0
EXIT_BLOCKED = 2
EXIT_UNKNOWN = 3

FLAG_KEEP_LEGACY = "--keep-legacy-project-protected"
MAIL_MODES = ("keep", "auto", "update")
UNSAFE_ROOT_CHARS = "*?[\\"


class SettingsError(ValueError):
    """An installed setting is unreadable or ambiguous; fail closed."""


class PlanUnavailable(ValueError):
    """A read-only input could not be inspected; report unknown, not ready."""


class PlannerUnavailable(PlanUnavailable):
    """The pure namespace planner could not be loaded."""


def _source_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _read_json(path: Path) -> dict | None:
    """Read a small JSON object, returning None when it is absent or unsafe."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError:
        return None
    try:
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > 1 << 20:
                return None
            raw = stream.read(1 << 20)
        value = json.loads(raw)
        return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None


def _installed_env_reader(home: Path):
    if checks is not None:
        return checks.installed_env_reader(home)
    candidates = (home / "hooks/installed-env.py",
                  _source_root() / "hooks/installed-env.py")
    for path in candidates:
        if path.is_file():
            spec = importlib.util.spec_from_file_location("_scope_installed_env", path)
            if spec is None or spec.loader is None:
                continue
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    raise PlanUnavailable("The installed-settings reader is missing.")


def _capability_gate(state: dict, deployment: dict | None, *, home=None) -> dict:
    if checks is not None:
        return checks.capability_gate(state, deployment, home=home)
    return {"declared": False, "complete": False, "checks": [], "missing": []}


def read_settings(home: Path) -> dict[str, tuple[str, str]]:
    """Read each setting as literal data; absence, empty and value differ."""
    env_path = home / "env.sh"
    names = (
        "AGENTSTACK_PROJECT_KEY", "AGENTSTACK_EXTRA_PROTECTED_ROOTS",
        "AGENTSTACK_PROTECTED_ROOTS", "AGENTSTACK_MAIL_DB",
        "AGENTSTACK_MAIL_DIR", "AGENTSTACK_MAIL_HOME", "AGENTSTACK_MCP_URL",
        "AGENTSTACK_PORT", "AGENTSTACK_RUNTIME_DIR", "AGENTSTACK_WORKTREE_ROOT",
        "AGENTSTACK_SPAWN_DIRS", "AGENTSTACK_LABEL_PREFIX",
        "AGENTSTACK_PERSISTENT_PROFILES_DIR",
    )
    result = {name: ("absent", "") for name in names}
    if not env_path.exists() and not env_path.is_symlink():
        return result
    if env_path.is_symlink() or not env_path.is_file():
        raise SettingsError("Installed env.sh must be a regular file, not a link.")
    reader = _installed_env_reader(home)
    try:
        for name in names:
            result[name] = reader.read_assignment(env_path, name)
    except (OSError, ValueError) as exc:
        raise SettingsError("Installed settings are unreadable or ambiguous.") from exc
    return result


def _setting(settings: dict, name: str) -> str:
    state, value = settings.get(name, ("absent", ""))
    return value if state == "present-value" else ""


def _split_roots(value: str) -> list[str]:
    # The installed format is colon-separated; a colon inside a path is not
    # supported and is rejected by _safe_root after splitting.
    return [raw for raw in value.split(":") if raw]


def _safe_root(raw: str) -> str | None:
    if not isinstance(raw, str) or not raw:
        return None
    value = os.path.expanduser(raw)
    if not os.path.isabs(value):
        return None
    if any(unicodedata.category(char) == "Cc" or char in UNSAFE_ROOT_CHARS for char in value):
        return None
    resolved = os.path.realpath(value)
    if resolved == os.path.sep or ":" in resolved:
        return None
    return resolved


def _git_head(path: Path) -> str:
    try:
        done = subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"],
                              capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


@functools.lru_cache(maxsize=1024)
def _git_worktree(path: Path) -> bool:
    if not path.is_dir():
        return False
    try:
        done = subprocess.run(["git", "-C", str(path), "rev-parse", "--is-inside-work-tree"],
                              capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0 and done.stdout.strip() == "true"


def _pid_alive(pid: int) -> bool:
    if type(pid) is not int or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except (OSError, ValueError):
        return False
    return True


def _read_pidfile(path: Path) -> tuple[int, str] | None:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return None
    try:
        pid = int(lines[0].split()[0])
    except (IndexError, ValueError):
        return None
    runner = lines[1].strip() if len(lines) > 1 else ""
    return pid, runner


def _writer_record(path: Path) -> tuple[bytes, list[int]]:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or info.st_mode & 0o022 or info.st_size > 4096):
            raise ValueError("unsafe writer record")
        data = stream.read(4097)
        after = os.fstat(stream.fileno())
    revision = [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
    if revision != [after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns]:
        raise ValueError("writer record changed while reading")
    return data, revision


def writer_authority(pidfile: Path, runner: Path, *, bridge: bool) -> dict | None:
    """Read the supported supervisor's live receipt without contacting its control path."""
    if not pidfile.is_absolute() or not runner.is_absolute():
        return None
    try:
        raw, revision = _writer_record(pidfile)
        lines = raw.decode().splitlines()
        pid = int(lines[0])
        if pid <= 1 or not _pid_alive(pid):
            return None
        authority = {"pid": pid, "pidfile": str(pidfile), "runner": str(runner), "record": revision}
        if bridge:
            if lines != [str(pid)]:
                return None
            saved, saved_revision = _writer_record(pidfile.with_name(pidfile.name + ".identity.json"))
            receipt = json.loads(saved)
            if (receipt.get("pid") != pid or receipt.get("uid") != os.getuid()
                    or receipt.get("command") != f"/bin/bash {runner}"
                    or not isinstance(receipt.get("start"), str) or not receipt["start"]):
                return None
            authority.update(identity_record=saved_revision, start=receipt["start"])
        elif lines != [str(pid), str(runner)]:
            return None
        return authority
    except (OSError, ValueError, IndexError, AttributeError):
        return None


def _load_planner_package(package: Path, package_name: str):
    if not (package / "namespace_plan.py").is_file():
        return None
    loaded = sys.modules.get(package_name)
    if loaded is None:
        loaded = types.ModuleType(package_name)
        loaded.__path__ = [str(package)]
        sys.modules[package_name] = loaded
    for name in ("utils", "namespace_plan"):
        module_name = f"{package_name}.{name}"
        if module_name in sys.modules:
            continue
        spec = importlib.util.spec_from_file_location(module_name, package / f"{name}.py")
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
    return sys.modules.get(f"{package_name}.namespace_plan")


def _load_planning(home: Path, state: dict, *, requires: str | None = None) -> types.ModuleType:
    """Load the pure planner bundled with the install, or from a checkout."""
    planner = _load_planner_package(home / "bin/lib/scope_namespace", "scope_namespace")
    if planner is not None and (requires is None or hasattr(planner, requires)):
        return planner
    roots = [_source_root()]
    repo_root = state.get("repo_root")
    if isinstance(repo_root, str) and repo_root:
        roots.append(Path(repo_root))
    for root in roots:
        package = root / "packages/agentstack_mail/src/agentstack_mail"
        planner = _load_planner_package(package, "agentstack_mail")
        if planner is not None and (requires is None or hasattr(planner, requires)):
            return planner
    raise PlannerUnavailable("The namespace planner is not available in this checkout.")


def _open_read_snapshot(path: Path, reader):
    """Run ``reader`` over a consistent copy so SQLite cannot touch sidecars."""
    return sqlite_snapshot.read_snapshot(path, reader)


def _table_names(connection) -> set[str]:
    rows = connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    return {row[0] for row in rows}


def _expired(value: object) -> bool:
    if value is None or value == "":
        return False
    from datetime import datetime, timezone

    text = str(value).strip().replace(" ", "T")
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return False
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment <= datetime.now(timezone.utc)


def _database_report(path: Path) -> dict:
    return {
        "path": str(path),
        "state": "absent",
        "scope_mode": "project",
        "instance_id": "",
        "projects": [],
        "agent_count": 0,
        "window_count": 0,
        "collisions": {"agent_names": [], "windows": []},
        "issues": [],
        "namespace_plan": "not-needed",
    }


def inspect_database(path: Path, home: Path, state: dict, *, offline: bool = False) -> dict:
    """Read project, agent and window rows without changing the database."""
    report = _database_report(path)
    if not path.exists():
        return report

    def read(connection) -> dict:
        result = _database_report(path)
        with connection:
            tables = _table_names(connection)
            if not {"projects", "agents"}.issubset(tables):
                raise PlanUnavailable("The Mail database has an unknown schema.")
            result["state"] = "readable"
            metadata = {}
            if "namespace_metadata" in tables:
                metadata = dict(connection.execute(
                    "SELECT key, value FROM namespace_metadata WHERE key IN "
                    "('scope_mode', 'legacy_project_keys_json', 'legacy_agent_ids_json')"))
            scope_mode = metadata.get("scope_mode", "project")
            result["scope_mode"] = scope_mode if isinstance(scope_mode, str) else "invalid"
            if "mail_instances" in tables:
                row = connection.execute(
                    "SELECT instance_id FROM mail_instances ORDER BY id LIMIT 1").fetchone()
                result["instance_id"] = str(row[0]) if row and row[0] else ""
            projects = connection.execute(
                "SELECT id, slug, human_key FROM projects ORDER BY id").fetchall()
            counts: dict[int, int] = {}
            for project_id, _slug, _key in projects:
                counts[project_id] = 0
            agents = connection.execute(
                "SELECT id, project_id, name, retired_at FROM agents ORDER BY id").fetchall()
            for _agent_id, project_id, _name, _retired in agents:
                counts[project_id] = counts.get(project_id, 0) + 1
            result["projects"] = [
                {"id": int(pid), "slug": str(slug), "human_key": str(key),
                 "agents": counts.get(pid, 0)}
                for pid, slug, key in projects
            ]
            result["agent_count"] = len(agents)
            windows = []
            if "window_identities" in tables:
                windows = connection.execute(
                    "SELECT id, project_id, window_uuid, display_name, expires_ts "
                    "FROM window_identities ORDER BY id").fetchall()
            result["window_count"] = len(windows)
            if scope_mode != "project":
                planner = _load_planning(home, state, requires="instance_scope_aliases")
                try:
                    aliases = planner.instance_scope_aliases(metadata, len(projects))
                except planner.PlanningError:
                    result["namespace_plan"] = "invalid-instance"
                    result["issues"].append(_issue(
                        "SCOPE_STATE_INVALID",
                        "Mail instance scope metadata or project layout is invalid.",
                        "Restore a verified database with valid scope metadata before continuing.", "blocked"))
                else:
                    result["namespace_plan"] = "already-instance"
                    result["legacy_project_keys"] = sorted(aliases)
                return result
            if len(projects) > 1:
                result["namespace_plan"] = "ready"
            _plan_names(agents, projects, result, home, state)
            _plan_windows(windows, projects, result, home, state)
            if offline:
                result["canonical_project_ids"] = [row[0] for row in connection.execute(
                    "SELECT id FROM projects WHERE archived_at IS NULL ORDER BY id")]
                reservations = connection.execute(
                    "SELECT expires_ts FROM file_reservations WHERE released_ts IS NULL")
                if any(not _expired(expiry) for expiry, in reservations):
                    result["issues"].append(_issue(
                        "ACTIVE_RESERVATIONS", "Unreleased file reservations are still active.",
                        "Release the reservations or wait for them to expire.", "blocked"))
        return result

    try:
        return _open_read_snapshot(path, read)
    except PlanUnavailable:
        raise
    except Exception as exc:  # sqlite3.Error, OSError, ValueError
        raise PlanUnavailable("The Mail database could not be read safely.") from exc


def plan_scope_agent_names(planner, records, project_ids):
    """Plan retired groups jointly for inspection and the database transformation."""
    plan = planner.plan_agent_names(records)
    by_id = {record.agent_id: record for record in records}
    # Plan retired groups together. Unrelated unresolved groups must not
    # invalidate otherwise usable names. If a proposal conflicts, remove its
    # entire group and recheck: restoring original names can expose another
    # conflict with the remaining proposals.
    proposals = {}
    for group in plan.conflicts:
        if any(not by_id[agent_id].retired for agent_id in group):
            continue
        rename = {
            agent_id: f"{by_id[agent_id].name}__retired_p{project_ids[by_id[agent_id].source]}"
            for agent_id in group
        }
        try:
            candidate = planner.plan_agent_names([by_id[agent_id] for agent_id in group], rename)
        except planner.PlanningError:
            continue
        if not candidate.conflicts:
            proposals[group] = rename
    while proposals:
        combined = {agent_id: name for rename in proposals.values()
                    for agent_id, name in rename.items()}
        try:
            second = planner.plan_agent_names(records, combined)
        except planner.PlanningError:
            proposals.clear()
            break
        conflicting_ids = {agent_id for group in second.conflicts for agent_id in group}
        rejected = [group for group in proposals if conflicting_ids.intersection(group)]
        if not rejected:
            break
        for group in rejected:
            del proposals[group]
    return plan, proposals


def _plan_names(agents, projects, report: dict, home: Path, state: dict) -> None:
    planner = _load_planning(home, state)
    slugs = {pid: str(slug) for pid, slug, _key in projects}
    records = [
        planner.AgentRecord(agent_id=int(agent_id), source=slugs.get(project_id, "unknown"),
                            name=str(name), retired=retired not in (None, ""))
        for agent_id, project_id, name, retired in agents
    ]
    project_ids = {str(slug): pid for pid, slug, _key in projects}
    try:
        plan, proposals = plan_scope_agent_names(planner, records, project_ids)
    except planner.PlanningError as exc:
        report["issues"].append(_issue(
            "AGENT_NAME_INVALID",
            f"An agent name cannot be used in the single namespace ({exc}).",
            "Rename the offending agent in its original project, then run the plan again.",
            "blocked"))
        report["namespace_plan"] = "blocked"
        return
    if not plan.conflicts:
        return
    retired = {record.agent_id: record.retired for record in records}
    names = {record.agent_id: record.name for record in records}
    sources = {record.agent_id: record.source for record in records}
    blocked = False
    for group in plan.conflicts:
        group_names = sorted({names[agent_id] for agent_id in group})
        group_projects = sorted({sources[agent_id] for agent_id in group})
        live = any(not retired[agent_id] for agent_id in group)
        entry = {
            "name": group_names[0] if len(group_names) == 1 else "/".join(group_names),
            "agent_ids": list(group),
            "projects": group_projects,
            "members": [
                {"agent_id": agent_id, "project": sources[agent_id],
                 "name": names[agent_id], "retired": retired[agent_id]}
                for agent_id in group
            ],
            "live": live,
        }
        if live:
            entry["resolution"] = "rename-or-retire-one"
            entry["live_agent_ids"] = [agent_id for agent_id in group if not retired[agent_id]]
            blocked = True
            report["collisions"]["agent_names"].append(entry)
            report["issues"].append(_issue(
                "AGENT_NAME_COLLISION",
                f"Agent name {entry['name']!r} has a live member in a collision involving projects "
                f"{', '.join(group_projects)}.",
                "Review the agent IDs in their original projects. Give the colliding identities "
                "distinct names, or retire all live members of the group with owner approval "
                "(retire_agent). Re-run the plan before cutover.",
                "blocked"))
            continue
        rename = proposals.get(group)
        if rename is None:
            blocked = True
            entry["resolution"] = "unresolved-retired-suffix"
            report["collisions"]["agent_names"].append(entry)
            report["issues"].append(_issue(
                "AGENT_NAME_COLLISION_UNRESOLVED",
                f"Retired agents share {entry['name']!r} in projects "
                f"{', '.join(group_projects)} and the generated suffix collides.",
                "Rename one retired agent, then run the plan again.",
                "blocked"))
        else:
            entry["resolution"] = "retired-suffix"
            entry["renames"] = {str(key): value for key, value in rename.items()}
            report["collisions"]["agent_names"].append(entry)
    report["namespace_plan"] = "blocked" if blocked else "ready"


def _plan_windows(windows, projects, report: dict, home: Path, state: dict) -> None:
    if not windows:
        return
    planner = _load_planning(home, state)
    slugs = {pid: str(slug) for pid, slug, _key in projects}
    records = [
        planner.WindowRecord(row_id=int(row_id), source=slugs.get(project_id, "unknown"),
                             window_uuid=str(uuid), display_name=str(name),
                             expired=_expired(expires_ts))
        for row_id, project_id, uuid, name, expires_ts in windows
    ]
    try:
        plan = planner.plan_windows(records)
    except planner.PlanningError:
        report["issues"].append(_issue(
            "WINDOW_MAPPING_REQUIRED",
            "A window identity cannot be mapped into the single namespace.",
            "Inspect window_identities, then retire or re-create the conflicting window.",
            "blocked"))
        report["namespace_plan"] = "blocked"
        return
    by_id = {record.row_id: record for record in records}
    groups: dict[str, list] = {}
    for record in records:
        groups.setdefault(record.window_uuid, []).append(record)
    for uuid, group in sorted(groups.items()):
        if len(group) < 2:
            continue
        live = any(not record.expired for record in group)
        entry = {
            "window_uuid": uuid,
            "projects": sorted({record.source for record in group}),
            "members": [
                {"row_id": record.row_id, "project": record.source,
                 "display_name": record.display_name, "expired": record.expired}
                for record in group
            ],
            "live": live,
            "resolution": "reassign-live-window" if live else "renumber-expired",
        }
        report["collisions"]["windows"].append(entry)
        if live:
            report["issues"].append(_issue(
                "WINDOW_MAPPING_REQUIRED",
                f"Window {uuid!r} is live in projects "
                f"{', '.join(entry['projects'])}.",
                "Close one of the live windows (or retire its agent), then run the plan again.",
                "blocked"))
    if plan.unresolved and any(not by_id[row_id].expired for row_id in plan.unresolved):
        report["namespace_plan"] = "blocked"


def _installed_setting(settings: dict, state: dict, name: str) -> tuple[str, str, str, str | None]:
    """Return state, value, source and the saved value if the records disagree."""
    env_state, env_value = settings.get(name, ("absent", ""))
    saved = state.get("env") if isinstance(state.get("env"), dict) else {}
    has_saved = isinstance(saved.get(name), str)
    if env_state == "absent":
        if not has_saved:
            return "absent", "", "none", None
        stored = saved[name]
        return (("present-empty" if stored == "" else "present-value"), stored,
                "install-state", None)
    if has_saved:
        stored = saved[name]
        expected = env_value if env_state == "present-value" else ""
        if stored != expected:
            return env_state, env_value, "conflict", stored
    return env_state, env_value, "env.sh", None


def _env_value(settings: dict, state: dict, name: str, default: str = "") -> str:
    value = _setting(settings, name)
    if value:
        return value
    saved = state.get("env")
    if isinstance(saved, dict) and isinstance(saved.get(name), str) and saved[name]:
        return saved[name]
    return default


def _port_open(url: str, timeout: float = 0.4) -> bool:
    try:
        parts = urlsplit(url)
        host = parts.hostname or "127.0.0.1"
        if host not in {"127.0.0.1", "localhost", "::1"}:
            return False
        port = parts.port or (443 if parts.scheme == "https" else 80)
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


def inspect_mail(home: Path, settings: dict, state: dict, db_override: str | None,
                 mode: str, explicit: bool, fresh_mcp_url: str | None = None) -> dict:
    agent_mail = state.get("agent_mail") if isinstance(state.get("agent_mail"), dict) else {}
    service_root = Path(_env_value(settings, state, "AGENTSTACK_MAIL_DIR",
                                   str(home / "mail-service")))
    mail_home = Path(_env_value(settings, state, "AGENTSTACK_MAIL_HOME",
                                str(agent_mail.get("state_root") or home / "mail")))
    configured_db = Path(db_override or _env_value(
        settings, state, "AGENTSTACK_MAIL_DB", str(mail_home / "storage.sqlite3")))
    mcp_url = fresh_mcp_url or _env_value(settings, state, "AGENTSTACK_MCP_URL",
                                         "http://127.0.0.1:18765/mcp")
    pidfile = service_root / "runtime/agentstack-mail.pid"
    pid_info = _read_pidfile(pidfile)
    deployment_path: Path | None = None
    if pid_info is not None and pid_info[1]:
        deployment_path = Path(pid_info[1]).parent / "deployment.json"
    elif isinstance(agent_mail.get("deployment_metadata"), str) and agent_mail["deployment_metadata"]:
        deployment_path = Path(agent_mail["deployment_metadata"])
    elif isinstance(agent_mail.get("service_env"), str) and agent_mail["service_env"]:
        deployment_path = Path(agent_mail["service_env"]).parent / "deployment.json"
    deployment = _read_json(deployment_path) if deployment_path else None
    managed = (agent_mail.get("deployment_identified") is True
               or deployment is not None or pid_info is not None)
    running = bool(pid_info and _pid_alive(pid_info[0]))
    reachable = _port_open(mcp_url)
    if managed:
        mail_state = "managed"
    elif reachable:
        mail_state = "external"
    else:
        mail_state = "absent"
    report = {
        "state": mail_state,
        "mode": mode,
        "mode_explicit": bool(explicit),
        "managed": managed,
        "running": running,
        "reachable": reachable,
        "running_source": "",
        "candidate_source": "",
        "switch_required": None,
        "mcp_url": mcp_url,
        "service_root": str(service_root),
        "db": str(configured_db),
        "pidfile": str(pidfile),
        "deployment": str(deployment_path) if deployment_path else "",
        "db_state": "absent",
        "db_mismatch": False,
        "issues": [],
    }
    report["db_state"] = "readable" if configured_db.exists() else "absent"
    if deployment is not None:
        source = deployment.get("source_id")
        if isinstance(source, str):
            report["running_source"] = source
        state_root = deployment.get("state_root")
        if isinstance(state_root, str) and state_root and Path(state_root).is_absolute():
            if Path(state_root).resolve() != configured_db.parent.resolve():
                report["db_mismatch"] = True
    if pid_info is not None and not report["running_source"]:
        runner = Path(pid_info[1]) if pid_info[1] else None
        if runner is not None:
            report["running_source"] = runner.parent.name.rsplit("-", 1)[0]
    if managed and pid_info is None and deployment is None:
        report["issues"].append({
            "code": "MAIL_STATE_UNVERIFIED",
            "message": ("The install record says Mail is managed, but its pidfile "
                        "and deployment record are unreadable."),
            "fix": ("Run agentstack-mailctl status and re-run the plan; do not "
                    "switch while the Mail state is unknown."),
            "severity": "unknown",
        })
    if managed and running and not reachable:
        report["issues"].append({
            "code": "MAIL_UNREACHABLE",
            "message": f"The managed Mail process is alive but {mcp_url} does not answer.",
            "fix": "Start or repair the running Mail build, then re-run the plan.",
            "severity": "unknown",
        })
    if managed and not running and reachable:
        report["issues"].append({
            "code": "MAIL_STATE_UNVERIFIED",
            "message": ("The Mail pidfile is not running, but the endpoint answers; "
                        "another process may own it."),
            "fix": "Run agentstack-mailctl status and stop the unexpected listener before migrating.",
            "severity": "unknown",
        })
    return report


def _harness_for(name: str, command: str) -> str:
    label = f"{Path(command).name} {name}".lower()
    if "claude" in label:
        return "claude"
    if "codex" in label:
        return "codex"
    if "dsh" in label:
        return "dsh"
    if "hermes" in label:
        return "hermes"
    if "agy" in label or "antigravity" in label or "gemini" in label:
        return "antigravity"
    return "other"


def _writer_issue(message: str) -> dict:
    return _issue(
        "WRITER_STATE_UNVERIFIED", message,
        "Start or repair that writer, or make its record readable, then run the plan again.",
        "unknown")


_CHILD_MCP_PROXY_DIRS = frozenset({"plugin", "src", "schemas"})


def _is_child_mcp_proxy_only_dir(bridge_dir: Path, *,
                                 bridge_units_present: bool = False) -> bool:
    """True when ``integrations/codex_app`` holds only the core child MCP proxy.

    ``install.sh`` copies ``plugin``, ``src``, and ``schemas`` (including
    ``plugin/scripts/run-mcp.sh``) into ``integrations/codex_app`` for core
    child authentication without installing the optional Codex App bridge
    daemon or writing ``integrations/codex_app/install-state.json``. Fail
    closed on symlinks, world-writable or foreign-owned paths, empty
    directories, unexpected entries, or any bridge service unit.
    """
    if bridge_units_present:
        return False
    uid = os.getuid()
    try:
        info = bridge_dir.lstat()
    except OSError:
        return False
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != uid
            or info.st_mode & 0o002):
        return False
    try:
        entries = list(bridge_dir.iterdir())
    except OSError:
        return False
    if not entries:
        return False
    for entry in entries:
        if entry.name not in _CHILD_MCP_PROXY_DIRS:
            return False
        try:
            child_info = entry.lstat()
        except OSError:
            return False
        if (not stat.S_ISDIR(child_info.st_mode) or child_info.st_uid != uid
                or child_info.st_mode & 0o002):
            return False
    proxy_script = bridge_dir / "plugin" / "scripts" / "run-mcp.sh"
    try:
        script_info = proxy_script.lstat()
    except OSError:
        return False
    if (not stat.S_ISREG(script_info.st_mode) or script_info.st_uid != uid
            or script_info.st_mode & 0o002):
        return False
    return True


def inspect_sessions(settings: dict, *, offline: bool = False,
                     state: dict | None = None,
                     tmux_base: str | None = None) -> tuple[list[dict], list[str], list[dict]]:
    """Read live launch records without starting or trusting an inherited server.

    Every managed socket is inspected explicitly. A single malformed row, an
    unsafe socket, an unconfirmed UTF-8 locale, or a failed decode fails closed
    instead of silently reporting fewer writers. A confirmed absence of every
    managed socket is zero panes, not an error, and never invokes tmux.
    """
    if checks is None:
        return _legacy_inspect_sessions(settings, offline=offline)
    sessions: list[dict] = []
    notes: list[str] = []
    issues: list[dict] = []
    sockets, socket_issues = checks.managed_tmux_sockets(base=tmux_base)
    if socket_issues:
        return sessions, notes, socket_issues
    if not sockets:
        return sessions, notes, issues
    tool = checks.tool_report("tmux", state=state)
    tmux = tool["path"] or None
    if tmux is None:
        if tool.get("reason") == "RESOLVED_TOOL_UNSAFE":
            if tool.get("missing"):
                notes.append("The recorded tmux path is missing; live harness and watcher "
                             "sessions were not inspected.")
                issues.append(_writer_issue(
                    "The tmux path recorded in install-state.json is missing, "
                    "so live sessions are unknown."))
            else:
                notes.append("The recorded tmux path is unsafe; live harness and watcher "
                             "sessions were not inspected.")
                issues.append(_writer_issue(
                    "The tmux path recorded in install-state.json no longer passes "
                    "ownership/mode checks, so live sessions are unknown."))
        else:
            notes.append("tmux is not installed; live harness and watcher sessions "
                         "were not inspected.")
            issues.append(_writer_issue(
                "tmux is not installed, so live harness and watcher sessions are unknown."))
        return sessions, notes, issues
    try:
        env = checks.tmux_environment()
    except checks.CutoverError:
        notes.append("No confirmed UTF-8 locale is available; live sessions were not inspected.")
        issues.append(_writer_issue(
            "No UTF-8 locale could be confirmed for tmux, so live sessions are unknown."))
        return sessions, notes, issues
    format_string = ("#{pane_id}\t#{session_name}\t#{pane_current_command}\t"
                     "#{pane_current_path}")
    rows: list[tuple[str, str, str, str, str]] = []
    for socket_path in sockets:
        command = [tmux, "-S", str(socket_path), "list-panes", "-a", "-F", format_string]
        try:
            done = subprocess.run(command, capture_output=True, timeout=5, env=env)
        except (OSError, subprocess.SubprocessError):
            done = None
        if done is None:
            notes.append("No tmux server answered; live harness and watcher "
                         "sessions were not inspected.")
            issues.append(_writer_issue(
                "No tmux server answered, so live harness and watcher sessions are unknown."))
            return sessions, notes, issues
        try:
            stdout = done.stdout.decode("utf-8", "strict")
            stderr = done.stderr.decode("utf-8", "strict")
        except UnicodeDecodeError:
            issues.append(_writer_issue(
                "tmux output was not valid UTF-8, so live harness and watcher sessions "
                "cannot be verified."))
            return sessions, notes, issues
        if done.returncode != 0:
            if checks.TMUX_ABSENT.fullmatch(stderr.strip()):
                continue
            notes.append("No tmux server answered; live harness and watcher "
                         "sessions were not inspected.")
            issues.append(_writer_issue(
                "No tmux server answered, so live harness and watcher sessions are unknown."))
            return sessions, notes, issues
        parsed, detail = checks.parse_tmux_rows(stdout, expected_columns=4)
        if detail:
            issues.append(_writer_issue(
                "tmux returned a malformed pane list, so live harness and watcher "
                "sessions cannot be verified."))
            return sessions, notes, issues
        for pane_id, name, command_name, cwd in parsed:
            rows.append((str(socket_path), pane_id, name, command_name, cwd))
    seen = set()
    for index, (socket_path, pane_id, name, command_name, cwd) in enumerate(rows):
        identity = pane_id or f"row-{index}"
        key = (socket_path, identity)
        if key in seen:
            continue
        seen.add(key)
        root = _safe_root(cwd)
        sessions.append({
            "name": name,
            "harness": "watcher" if name == "mail-watcher" else _harness_for(name, command_name),
            "command": command_name,
            "cwd": root or "",
            "raw_cwd": cwd,
            "protectable": root is not None,
            "socket": socket_path,
            "pane_id": identity,
            "source": "tmux",
            "running": True,
        })
    return sessions, notes, issues


def _legacy_inspect_sessions(settings: dict, *, offline: bool = False
                             ) -> tuple[list[dict], list[str], list[dict]]:
    """The pre-shared-module observation path for old installed payloads."""
    sessions: list[dict] = []
    notes: list[str] = []
    issues: list[dict] = []
    tmux = shutil.which("tmux")
    if tmux is None:
        notes.append("tmux is not installed; live harness and watcher sessions were not inspected.")
        issues.append(_writer_issue(
            "tmux is not installed, so live harness and watcher sessions are unknown."))
        return sessions, notes, issues
    try:
        done = subprocess.run(
            [tmux, "list-panes", "-a", "-F",
             "#{session_name}\t#{pane_current_command}\t#{pane_current_path}"],
            capture_output=True, text=True, timeout=5,
            # UTF-8 keeps the TABs; the C part keeps tmux's errors in English.
            **({"env": dict(os.environ, LC_ALL="C.UTF-8")} if offline else {}))
    except (OSError, subprocess.SubprocessError):
        done = None
    if done is None or done.returncode != 0:
        if offline and done is not None and re.fullmatch(
                r"(?:no server running on [^\r\n]+|error connecting to [^\r\n]+ "
                r"\(No such file or directory\))",
                done.stderr.strip()):
            return sessions, notes, issues
        notes.append("No tmux server answered; live harness and watcher "
                     "sessions were not inspected.")
        issues.append(_writer_issue(
            "No tmux server answered, so live harness and watcher sessions are unknown."))
        return sessions, notes, issues
    for line in done.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        name, command, cwd = parts[0], parts[1], parts[2]
        root = _safe_root(cwd)
        if root is None:
            if name == "mail-watcher":
                sessions.append({"name": name, "harness": "watcher", "command": command,
                                 "cwd": "", "source": "tmux", "running": True})
            continue
        sessions.append({
            "name": name,
            "harness": "watcher" if name == "mail-watcher" else _harness_for(name, command),
            "command": command,
            "cwd": root,
            "source": "tmux",
            "running": True,
        })
    return sessions, notes, issues


def inspect_persistent(settings: dict) -> tuple[list[dict], list[dict]]:
    profiles = Path(_setting(settings, "AGENTSTACK_PERSISTENT_PROFILES_DIR")
                    or Path(os.path.expanduser("~")) / ".agentstack/profiles")
    runtime = Path(_setting(settings, "AGENTSTACK_RUNTIME_DIR")
                   or Path(os.path.expanduser("~")) / ".agentstack/runtime")
    records: list[dict] = []
    issues: list[dict] = []
    directory = runtime / "persistent"
    # A broken or inaccessible path is not evidence of an absent writer.
    # Inspect ancestors as well, since lstat below a dangling link can return
    # ENOENT even though the broken ancestor exists.
    for candidate in (*reversed(directory.parents), directory):
        try:
            candidate.lstat()
        except FileNotFoundError:
            return records, issues
        except OSError:
            issues.append(_writer_issue("The persistent-agent directory cannot be inspected."))
            return records, issues
        try:
            if not stat.S_ISDIR(candidate.stat().st_mode):
                issues.append(_writer_issue("The persistent-agent location is not a directory."))
                return records, issues
        except OSError:
            issues.append(_writer_issue("The persistent-agent directory cannot be inspected."))
            return records, issues
    try:
        paths = sorted(path for path in directory.iterdir() if path.name.endswith(".json"))
    except OSError:
        issues.append(_writer_issue("The persistent-agent directory cannot be listed."))
        return records, issues
    for path in paths:
        value = _read_json(path)
        if value is None:
            issues.append(_writer_issue(f"Persistent record {path.name} cannot be read."))
            continue
        name = str(value.get("name") or path.stem)
        pid = value.get("pid")
        provider = value.get("provider") if isinstance(value.get("provider"), str) else "other"
        profile_path = value.get("profile_path")
        if not (isinstance(profile_path, str) and profile_path and Path(profile_path).is_absolute()):
            profile_path = str(profiles / f"{name}.json")
        profile = _read_json(Path(profile_path))
        workdir = ""
        if profile is None:
            issues.append(_writer_issue(f"Persistent profile for {name} cannot be read."))
        else:
            for key in ("working_directory", "work_dir", "cwd"):
                if isinstance(profile.get(key), str) and profile[key]:
                    workdir = profile[key]
                    break
        root = _safe_root(workdir) if workdir else ""
        if root and not Path(root).is_dir():
            issues.append(_issue(
                "PROTECTION_SOURCE_MISSING",
                f"Persistent agent {name} points at a missing or non-directory folder {root}.",
                "Fix the persistent profile or stop the agent, then run the plan again.",
                "unknown"))
        records.append({
            "name": name,
            "provider": provider,
            "pid": pid if type(pid) is int else None,
            "running": _pid_alive(pid) if type(pid) is int else False,
            "working_directory": root or "",
            "profile_path": profile_path,
            "path": str(path),
        })
    return records, issues


def _read_unit_manager(command: list[str], *, state: dict | None = None) -> str:
    binary = (checks.tool_report(command[0], state=state)["path"]
              if checks is not None else shutil.which(command[0])) or ""
    if not binary:
        raise ValueError("the manager executable is not verified")
    result = subprocess.run([binary, *command[1:]], capture_output=True, text=True, timeout=5)
    if result.returncode:
        raise ValueError("the manager did not return the unit details")
    return result.stdout


def _recorded_unit(record: dict, user_home: Path) -> tuple[str, Path]:
    launchd = record.get("kind") == "launchd"
    name = record.get("label" if launchd else "unit")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_.@-]+", name):
        raise ValueError("the install record has no valid unit name")
    directory = "Library/LaunchAgents" if launchd else ".config/systemd/user"
    path = user_home / directory / (name + ".plist" if launchd else name)
    if str(path) != record.get("path"):
        raise ValueError("the install record names a different unit path")
    return name, path


def _launchd_supervision(record, home, user_home, loaded, *, bridge, state=None):
    name, path = _recorded_unit(record, user_home)
    raw, revision = _writer_record(path)
    definition = plistlib.loads(raw)
    args = (["/bin/bash", str(home / "integrations/codex_app/bin/run-bridge")] if bridge else
            [str(home / "bin/agentstack-mailctl"), "start"])
    if (not isinstance(definition, dict) or definition.get("Label") != name
            or definition.get("ProgramArguments") != args
            or definition.get("Program", args[0]) != args[0]
            or definition.get("RunAtLoad") is not True or definition.get("KeepAlive") is not bridge):
        raise ValueError("the launchd file differs from the installer definition")
    policy = {"run_at_load": True, "keep_alive": bridge}
    unit = {"name": name, "path": str(path), "file_policy": policy}
    if not bridge:
        interval = definition.get("StartInterval")
        environment = definition.get("EnvironmentVariables")
        if (type(interval) is not int or interval <= 0 or definition.get("AbandonProcessGroup") is not True
                or not isinstance(environment, dict)
                or environment.keys() != {"HOME", "AGENTSTACK_HOME", "AGENTSTACK_MAILCTL_SWEEP", "PATH"}
                or environment.get("AGENTSTACK_HOME") != str(home)
                or environment.get("HOME") != str(user_home) or environment.get("AGENTSTACK_MAILCTL_SWEEP") != "1"):
            raise ValueError("the Mail activation policy differs from the installer definition")
        policy.update(start_interval_seconds=interval, abandon_process_group=True)
    if name in loaded:
        target = f"gui/{os.getuid()}/{name}"
        output = _read_unit_manager(["launchctl", "print", target], state=state)
        # launchctl includes nested blocks with their own properties.
        indents = re.findall(r"^[ \t]+(?=\S)", output, re.M)
        if not indents:
            raise ValueError("the loaded launchd job has no readable properties")
        indent = re.escape(min(indents, key=len))
        match = re.search(rf"\n{indent}arguments = \{{\n(.*?)\n{indent}\}}", output, re.S)
        arguments = [line.strip() for line in match[1].splitlines()] if match else []
        paths = re.findall(rf"^{indent}path = (.+)$", output, re.M)
        programs = re.findall(rf"^{indent}program = (.+)$", output, re.M)
        pids = re.findall(rf"^{indent}pid = (.*)$", output, re.M)
        listed_pid = loaded[name]
        if (not output.startswith(f"{target} = {{") or paths != [str(path)] or arguments != args
                or (programs and programs != [args[0]])
                or (listed_pid != "-" and (not listed_pid.isdecimal() or int(listed_pid) <= 1))
                or len(pids) > 1 or any(not pid.isdecimal() or int(pid) <= 1 for pid in pids)
                # The short-lived Mail sweep can exit between list and print.
                or (bridge and pids != ([] if listed_pid == "-" else [listed_pid]))
                or _writer_record(path)[1] != revision):
            raise ValueError("the loaded launchd job differs from the recorded path, arguments or PID")
        unit.update(manager_state="running" if pids else "loaded", pid=int(pids[0]) if pids else None)
    return [unit]


def _systemd_unit_fields(raw: bytes, section: str = "") -> dict[str, list[str]]:
    fields: dict[str, list[str]] = {}
    current = ""
    for line in raw.decode().splitlines():
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1]
        elif current == section and line and not line.startswith(("#", ";")):
            key, value = line.split("=", 1)
            fields.setdefault(key.strip(), []).append(value.strip())
    return fields


def _systemd_mail_supervision(record, home, user_home, loaded, *, state=None):
    name, timer = _recorded_unit(record, user_home)
    if not name.endswith(".timer"):
        raise ValueError("the Mail activation record does not name a timer")
    service = timer.with_suffix(".service")
    timer_raw, timer_revision = _writer_record(timer)
    service_raw, service_revision = _writer_record(service)
    timing = _systemd_unit_fields(timer_raw, "Timer")
    definition = _systemd_unit_fields(service_raw, "Service")
    if (timing.get("Unit") != [service.name] or len(timing.get("OnBootSec", [])) != 1
            or len(timing.get("OnUnitActiveSec", [])) != 1
            or timing.keys() - {"Unit", "OnBootSec", "OnUnitActiveSec", "AccuracySec"}):
        raise ValueError("the Mail timer does not target its recorded oneshot service")
    arguments = [shlex.split(value) for value in definition.get("ExecStart", [])]
    env = [shlex.split(value) for value in definition.get("Environment", [])]
    expected_env = {f"HOME={user_home}", f"AGENTSTACK_HOME={home}", "AGENTSTACK_MAILCTL_SWEEP=1"}
    assignments = [items[0] for items in env if len(items) == 1]
    path_values = [value for value in assignments if value.startswith("PATH=")]
    if (arguments != [[str(home / "bin/agentstack-mailctl"), "start"]]
            or definition.get("Type") != ["oneshot"] or definition.get("KillMode") != ["process"]
            or definition.get("Restart", ["no"]) != ["no"]
            or definition.get("RemainAfterExit", ["no"]) != ["no"]
            # An old unit has no UMask; the current installer writes 0077 so the
            # server cannot inherit a group-writable login umask. Anything else
            # is a modified unit, not an accepted installer definition.
            or definition.get("UMask", ["0077"]) != ["0077"]
            or len(env) != 4 or len(assignments) != 4 or len(path_values) != 1
            or set(assignments) - set(path_values) != expected_env
            or definition.keys() - {"Type", "KillMode", "Restart", "RemainAfterExit", "UMask",
                                    "Environment", "ExecStart", "StandardOutput", "StandardError"}):
        raise ValueError("the Mail oneshot service differs from the installer definition")
    units = [
        {"name": name, "path": str(timer), "triggers": service.name, "file_policy": {
            "on_boot": timing["OnBootSec"][0], "on_unit_active": timing["OnUnitActiveSec"][0],
        }},
        {"name": service.name, "path": str(service), "file_policy": {"type": "oneshot", "kill_mode": "process"}},
    ]
    if name in loaded or service.name in loaded:
        properties = "Id,LoadState,ActiveState,FragmentPath,DropInPaths,NeedDaemonReload,UnitFileState,Triggers"
        for unit, path, revision in zip(units, (timer, service), (timer_revision, service_revision), strict=True):
            output = _read_unit_manager(
                ["systemctl", "--user", "show", "--all", "--no-pager",
                 f"--property={properties}", "--", unit["name"]], state=state)
            fields = _systemd_unit_fields(output.encode())
            active = fields.get("ActiveState", [])
            enabled = fields.get("UnitFileState", [])
            listed_state = loaded.get(unit["name"])
            oneshot_states = {"inactive", "activating", "active", "deactivating"}
            # The oneshot can finish between list-units and show. Its definition
            # and timer target still have to match both observations.
            state_changed = listed_state is not None and active != [listed_state] and (
                path == timer or listed_state not in oneshot_states or not set(active) <= oneshot_states
            )
            if (fields.get("Id") != [unit["name"]] or fields.get("LoadState") != ["loaded"]
                    or fields.get("FragmentPath") != [str(path)] or fields.get("DropInPaths") != [""]
                    or fields.get("NeedDaemonReload") != ["no"] or len(active) != 1 or len(enabled) != 1
                    or state_changed
                    or (path == timer and fields.get("Triggers") != [service.name])
                    or _writer_record(path)[1] != revision):
                raise ValueError("the loaded systemd unit differs from the recorded file or timer target")
            unit.update(manager_state=active[0], unit_file_state=enabled[0])
    return units


def inspect_writers(home: Path, settings: dict, state: dict, sessions: list[dict],
                    persistent: list[dict], issues: list[dict], *, offline: bool = False) -> list[dict]:
    writers: dict[str, dict] = {}
    mail_services: list[tuple[str, str]] = []
    autostart_records: list[dict] = []

    def add(identifier: str, kind: str, writer_state: str, path: str = "",
            role: str = "", detail: str = "") -> None:
        existing = writers.get(identifier)
        if existing is not None:
            if writer_state == "running":
                existing["state"] = "running"
            if path and not existing["path"]:
                existing["path"] = path
            return
        writers[identifier] = {
            "id": identifier, "kind": kind, "state": writer_state,
            "path": path, "role": role, "detail": detail,
        }

    prefix = _setting(settings, "AGENTSTACK_LABEL_PREFIX") or "org.agentstack"
    services = state.get("services")
    if isinstance(services, list):
        for service in services:
            if not isinstance(service, dict):
                continue
            role = service.get("role") if isinstance(service.get("role"), str) else ""
            path = next((service[key] for key in ("path", "pidfile", "unit")
                         if isinstance(service.get(key), str) and service[key]), "")
            kind = service.get("kind") if isinstance(service.get("kind"), str) else "service"
            if role == "ORRERY Mail":
                identifier = "mail-server"
                mail_services.append((kind, path))
            elif role == "agent-mail-autostart":
                identifier = "mail-autostart"
                autostart_records.append(service)
            elif role == "mail-watcher":
                identifier = "mail-watcher"
            else:
                identifier = "dashboard"
            writer_state = "configured"
            if kind == "nohup" and path:
                pid_info = _read_pidfile(Path(path))
                writer_state = "running" if pid_info and _pid_alive(pid_info[0]) else "stopped"
                if offline and pid_info is None and os.path.lexists(path):
                    issues.append(_writer_issue(f"{identifier} has an unreadable PID record."))
            add(identifier, kind, writer_state, path, role, "install record")

    user_home = Path(os.path.expanduser("~"))
    bridge_path = home / "integrations/codex_app/install-state.json"
    bridge = _read_json(bridge_path)
    bridge_launchd = bridge.get("launchd") if bridge else None
    bridge_label = bridge_launchd.get("label") if isinstance(bridge_launchd, dict) else None
    known_units = {bridge_label} if isinstance(bridge_label, str) else set()
    for record in autostart_records:
        for key in ("label", "unit"):
            name = record.get(key)
            if isinstance(name, str):
                known_units.add(name)
                if name.endswith(".timer"):
                    known_units.add(name.removesuffix(".timer") + ".service")
    try:
        launchd_units = sorted((user_home / "Library/LaunchAgents").glob(f"{prefix}*.plist"))
    except OSError:
        launchd_units = []
    for path in launchd_units:
        add(path.stem, "launchd", "configured", str(path), "", "LaunchAgents file")
    try:
        systemd_units = sorted([
            *((user_home / ".config/systemd/user").glob(f"{prefix}*.service")),
            *((user_home / ".config/systemd/user").glob(f"{prefix}*.timer")),
        ])
    except OSError:
        systemd_units = []
    for path in systemd_units:
        add(path.name, "systemd-user", "configured", str(path), "", "systemd user unit")

    manager = os.environ.get("AGENTSTACK_SCOPE_SERVICE_MANAGER")
    if offline or manager not in {"launchd", "systemd"}:
        manager = "launchd" if sys.platform == "darwin" else "systemd"
    if manager == "launchd":
        command = ["launchctl", "list"]
    else:
        command = ["systemctl", "--user", "list-units", "--all", "--type=service,timer",
                   "--no-legend", "--no-pager", "--full", "--plain"]
    loaded = {}
    manager_tool = checks.tool_report(command[0], state=state) if checks is not None else {}
    manager_binary = manager_tool.get("path") or (
        shutil.which(command[0]) if checks is None else "") or ""
    if not manager_binary:
        issues.append(_writer_issue(
            f"{command[0]} is not available or is not verified, so installed service "
            "state is unknown."))
    else:
        try:
            listed = subprocess.run([manager_binary, *command[1:]],
                                    capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            listed = None
        if listed is None or listed.returncode != 0:
            issues.append(_writer_issue(
                f"{command[0]} did not return the service list, so writer state is unknown."))
        else:
            for line in listed.stdout.splitlines():
                fields = line.split()
                if fields[:1] == ["●"]:
                    fields = fields[1:]
                if len(fields) < 3:
                    continue
                if manager == "launchd":
                    pid, label = fields[0], fields[2]
                    writer_state = "running" if pid.isdigit() else "stopped"
                    manager_value = pid
                else:
                    label, active = fields[0], fields[2]
                    writer_state = "stopped"
                    if active == "active":
                        writer_state = "configured" if label.endswith(".timer") else "running"
                    manager_value = active
                if label.startswith(prefix) or label in known_units:
                    if offline and (manager == "launchd" or manager_value not in {"inactive", "failed"}):
                        issues.append(_issue(
                            "ACTIVE_WRITER", f"Writer unit {label} can still run.",
                            "Unload the job or stop the systemd unit and its triggers.", "blocked"))
                    loaded[label] = manager_value
                    kind = "launchd" if manager == "launchd" else "systemd-user"
                    add(label, kind, writer_state, "", "", f"{command[0]} list")

    # Once agentctl registers the launchd/systemd job, the install nohup
    # record and <prefix>.agentdashboard name one dashboard service. Keep a
    # live nohup process visible so it is stopped too; otherwise the managed
    # job wins and the cutover starts it once.
    dashboard_jobs = [
        name for name in (f"{prefix}.agentdashboard", f"{prefix}.agentdashboard.service")
        if name in writers
    ]
    dashboard_record = writers.get("dashboard")
    if dashboard_record is not None and dashboard_jobs:
        job = next((writers[name] for name in dashboard_jobs
                    if writers[name].get("kind") == dashboard_record.get("kind")),
                   writers[dashboard_jobs[0]])
        record_kind = dashboard_record.get("kind")
        if ((record_kind in {"nohup", "pidfile"}
             and dashboard_record.get("state") != "running")
                or (record_kind in {"launchd", "systemd-user"}
                    and job.get("kind") == record_kind)):
            del writers["dashboard"]

    def reconcile(identifier, record, *, is_bridge=False):
        writer = writers[identifier]
        kind = record.get("kind")
        active_manager = "launchd" if kind == "launchd" else "systemd"
        observations = loaded if manager == active_manager else {}
        lookup = record.get("label" if kind == "launchd" else "unit")
        names = {lookup} if isinstance(lookup, str) else set()
        if kind == "systemd-user" and isinstance(lookup, str) and lookup.endswith(".timer"):
            names.add(lookup.removesuffix(".timer") + ".service")
        try:
            if kind == "launchd":
                units = _launchd_supervision(record, home, user_home, observations,
                                             bridge=is_bridge, state=state)
            elif kind == "systemd-user" and not is_bridge:
                units = _systemd_mail_supervision(record, home, user_home, observations,
                                                 state=state)
            else:
                raise ValueError("the recorded supervisor kind is unsupported")
        except (OSError, ValueError, ExpatError, subprocess.SubprocessError) as exc:
            reason = str(exc) if type(exc) is ValueError else "the unit definition or manager is unreadable"
            # A configured file alone is not evidence about a loaded writer.
            writer["supervision"] = {"status": "unverified", "reason": reason, "units": []}
            if not names.isdisjoint(observations):
                issues.append(_writer_issue(f"{identifier}: {reason}."))
            return
        matched = any("manager_state" in unit for unit in units)
        writer["supervision"] = {"status": "matched" if matched else "configured", "units": units}
        writer.update(kind=kind, path=record["path"])
        if is_bridge and matched:
            writer["state"] = "running" if units[0]["pid"] else "stopped"
        for unit in units:
            observed = writers.get(unit["name"])
            if observed is not None and observed["kind"] == kind and unit["name"] != identifier:
                del writers[unit["name"]]

    if len(autostart_records) == 1:
        reconcile("mail-autostart", autostart_records[0])
    elif autostart_records:
        issues.append(_writer_issue("mail-autostart has conflicting install records."))

    pidfile = Path(_env_value(settings, state, "AGENTSTACK_MAIL_DIR",
                              str(home / "mail-service"))) / "runtime/agentstack-mail.pid"
    pid_info = _read_pidfile(pidfile)
    if offline and pid_info is None and os.path.lexists(pidfile):
        issues.append(_writer_issue("Mail has an unreadable PID record."))
    if pid_info is not None:
        add("mail-server", "pidfile", "running" if _pid_alive(pid_info[0]) else "stopped",
            str(pidfile), "ORRERY Mail", "Mail pidfile")
        if (not mail_services or mail_services == [("nohup", str(pidfile))]) and pid_info[1]:
            authority = writer_authority(pidfile, Path(pid_info[1]), bridge=False)
            if authority is not None:
                writers["mail-server"]["authority"] = authority

    runtime = Path(_env_value(settings, state, "AGENTSTACK_RUNTIME_DIR",
                              str(home / "runtime")))
    watcher_pidfile = runtime / "mail-watcher.lock/watcher.pid"
    watcher = _read_pidfile(watcher_pidfile)
    if offline and watcher is None and os.path.lexists(watcher_pidfile):
        issues.append(_writer_issue("The Mail watcher has an unreadable PID record."))
    if watcher is not None:
        add("mail-watcher", "pidfile", "running" if _pid_alive(watcher[0]) else "stopped",
            str(watcher_pidfile), "watcher", "watcher pidfile")

    for record in persistent:
        add(f"persistent-{record['name']}", f"{record['provider']}-persistent",
            "running" if record["running"] else "stopped",
            record["path"], "persistent agent", record["provider"])

    if bridge_path.exists() or bridge_path.is_symlink():
        if bridge is None:
            issues.append(_writer_issue("The Codex App bridge record cannot be read."))
        else:
            add("codex-app-bridge", "integration", "configured",
                str(bridge_path), "Codex App bridge", "integration record")
            service = bridge.get("service")
            runtime_dir = bridge.get("runtime_dir")
            installed_bridge = (bridge.get("tool") == "agentstack-codex-app"
                                and bridge.get("install_dir") == str(bridge_path.parent))
            supervisor = (Path(runtime_dir) / "bridge-supervisor.pid"
                          if isinstance(runtime_dir, str) and Path(runtime_dir).is_absolute() else None)
            if (isinstance(service, dict) and service.get("kind") == "launchd"):
                if (installed_bridge and isinstance(bridge_launchd, dict) and bridge_launchd.get("enabled") is True
                        and all(service.get(key) == bridge_launchd.get(key) for key in ("label", "path"))):
                    reconcile("codex-app-bridge", service, is_bridge=True)
                else:
                    issues.append(_writer_issue("codex-app-bridge has conflicting launchd install records."))
                if supervisor is not None and any(os.path.lexists(path) for path in (
                    supervisor, supervisor.with_name(supervisor.name + ".identity.json"),
                )):
                    add("codex-app-bridge-background", "pidfile", "configured", str(supervisor),
                        "Codex App bridge", "unreconciled background supervisor record")
                    issues.append(_writer_issue("codex-app-bridge has a background receipt alongside launchd."))
            elif (installed_bridge
                    and isinstance(service, dict) and service.get("kind") == "nohup"
                    and supervisor is not None):
                if service.get("pidfile") == str(supervisor):
                    if manager == "launchd" and isinstance(bridge_label, str) and bridge_label in loaded:
                        issues.append(_writer_issue("codex-app-bridge has a loaded launchd job alongside nohup."))
                    else:
                        authority = writer_authority(supervisor, bridge_path.parent / "bin/run-bridge", bridge=True)
                        if authority is not None:
                            writers["codex-app-bridge"].update(state="running", authority=authority)
                        elif offline and (os.path.lexists(supervisor)
                                          or os.path.lexists(supervisor.with_name(supervisor.name + ".identity.json"))):
                            issues.append(_writer_issue("The Codex App background supervisor is unverified."))
                elif offline:
                    issues.append(_writer_issue("The Codex App background supervisor record is inconsistent."))
            elif (installed_bridge and isinstance(service, dict) and service.get("kind") == "disabled"
                    and supervisor is not None
                    and not service.get("pidfile") and not service.get("process_identity")
                    and not (isinstance(bridge_launchd, dict) and bridge_launchd.get("enabled"))
                    and (bridge_label is None or isinstance(bridge_label, str) and bridge_label not in loaded)
                    and not any(os.path.lexists(path) for path in (
                        supervisor, supervisor.with_name(supervisor.name + ".identity.json"),
                    ))):
                writers["codex-app-bridge"]["state"] = "stopped"
            elif offline:
                issues.append(_writer_issue("The configured Codex App supervisor is unverified."))
    elif (home / "integrations/codex_app").is_dir() or (home / "integrations/codex_app").is_symlink():
        bridge_units_present = any(
            name.endswith(".codex-app-bridge") or name.endswith(".codex-app-bridge.service")
            for name in (
                *loaded.keys(),
                *(path.stem for path in launchd_units),
                *(path.name for path in systemd_units),
            )
        )
        if not _is_child_mcp_proxy_only_dir(
                home / "integrations/codex_app",
                bridge_units_present=bridge_units_present):
            issues.append(_writer_issue(
                "The Codex App bridge directory exists without an install record."))

    identifiers: dict[str, int] = {}

    def unique_identifier(session: dict) -> str:
        base = ("mail-watcher" if session["name"] == "mail-watcher"
                else f"session-{session['name']}")
        identifiers[base] = identifiers.get(base, 0) + 1
        if identifiers[base] == 1:
            return base
        socket_key = hashlib.sha256(
            str(session.get("socket", "")).encode("utf-8", "surrogateescape")
        ).hexdigest()[:8]
        return f"{base}-{socket_key}-{session.get('pane_id') or identifiers[base]}"

    for session in sessions:
        if session["name"] == "mail-watcher":
            add(unique_identifier(session), "tmux", "running",
                session["cwd"], "watcher", "tmux session")
            continue
        add(unique_identifier(session), "harness-session", "running",
            session["cwd"], session["harness"], "tmux pane")

    return sorted(writers.values(), key=lambda item: (item["id"], item["path"]))


def _ledger_module(home: Path):
    candidates = (home / "bin/lib/protected_roots.py",
                  _source_root() / "bin/lib/protected_roots.py")
    for path in candidates:
        if not path.is_file():
            continue
        helper_path = path.with_name("reservation_paths.py")
        if not helper_path.is_file():
            helper_path = (path.resolve().parents[2]
                           / "packages/agentstack_mail/src/agentstack_mail/reservation_paths.py")
        if not helper_path.is_file():
            continue
        spec = importlib.util.spec_from_file_location("_scope_protected_roots", path)
        helper_spec = importlib.util.spec_from_file_location("reservation_paths", helper_path)
        if spec is None or spec.loader is None or helper_spec is None or helper_spec.loader is None:
            continue
        module = importlib.util.module_from_spec(spec)
        helper = importlib.util.module_from_spec(helper_spec)
        # Bind the reader's absolute import to the matching installed or source file.
        previous = sys.modules.get(helper_spec.name)
        search_path = sys.path[:]
        sys.modules[helper_spec.name] = helper
        try:
            helper_spec.loader.exec_module(helper)
            spec.loader.exec_module(module)
        finally:
            sys.path[:] = search_path
            if previous is None:
                sys.modules.pop(helper_spec.name, None)
            else:
                sys.modules[helper_spec.name] = previous
        return module
    return None


def inspect_protection(home: Path, settings: dict, state: dict, sessions: list[dict],
                       persistent: list[dict], keep_legacy: bool) -> dict:
    entries: dict[str, dict] = {}
    issues: list[dict] = []
    notes: list[str] = []

    def add(path: str | None, source: str, default_keep: bool) -> None:
        if not path:
            return
        entry = entries.get(path)
        if entry is None:
            entries[path] = {
                "path": path, "sources": [source], "git": _git_worktree(Path(path)),
                "default_keep": default_keep, "is_dir": Path(path).is_dir(),
                "missing": not Path(path).exists(),
            }
            return
        if source not in entry["sources"]:
            entry["sources"].append(source)
        entry["default_keep"] = entry["default_keep"] or default_keep

    setting_states: dict[str, str] = {}
    for name, category in (
        ("AGENTSTACK_EXTRA_PROTECTED_ROOTS", "extra"),
        ("AGENTSTACK_PROTECTED_ROOTS", "legacy"),
        ("AGENTSTACK_PROJECT_KEY", "project-key"),
    ):
        setting_state, value, source, conflicting_value = _installed_setting(settings, state, name)
        setting_states[category] = setting_state
        if source in {"install-state", "conflict"}:
            issues.append(_issue(
                "PROTECTION_SETTINGS_INCOMPLETE" if source == "install-state"
                else "PROTECTION_SETTINGS_CONFLICT",
                f"{name} is not consistently recorded in env.sh and install-state.json.",
                "Write the same value to env.sh and install-state.json before migrating.",
                "blocked"))
        primary_file = "install-state.json" if source == "install-state" else "env.sh"
        values = [(value, primary_file)]
        if conflicting_value is not None:
            values.append((conflicting_value, "install-state.json"))
        for recorded, filename in values:
            if not recorded:
                continue
            raw_roots = [recorded] if category == "project-key" else _split_roots(recorded)
            for raw in raw_roots:
                root = _safe_root(raw)
                if root is None:
                    issues.append(_issue(
                        "PROTECTION_SETTINGS_INVALID",
                        f"{name} in {filename} contains a root that is not a literal absolute path.",
                        f"Set {name} in {filename} to a literal absolute path before migrating.",
                        "blocked"))
                    continue
                # Carry both sides of a conflict, including Git project keys.
                keep = (conflicting_value is not None or category != "project-key"
                        or keep_legacy or not _git_worktree(Path(root)))
                add(root, category, keep)
                if conflicting_value is not None:
                    add(root, f"{category}:{filename}", keep)

    ledger: list[dict] = []
    ledger_path = home / "protected-roots.json"
    module = _ledger_module(home)
    if module is None:
        if ledger_path.exists():
            issues.append({
                "code": "PROTECTED_ROOTS_STATE_INVALID",
                "message": "The protected-folder ledger exists but its reader is missing.",
                "fix": "Reinstall Telemetry before migrating so the ledger can be validated.",
                "severity": "blocked",
            })
    else:
        try:
            ledger = module.read_ledger(ledger_path).get("roots", [])
        except (OSError, ValueError) as exc:
            issues.append({
                "code": "PROTECTED_ROOTS_STATE_INVALID",
                "message": f"The protected-folder ledger cannot be used: {exc}.",
                "fix": "Repair or remove protected-roots.json explicitly; the plan will not overwrite it.",
                "severity": "blocked",
            })
    for entry in ledger:
        path = entry.get("path") if isinstance(entry, dict) else None
        if isinstance(path, str):
            add(path, "ledger", True)

    for session in sessions:
        if session["cwd"]:
            add(session["cwd"], f"session-{session['harness']}",
                (not _git_worktree(Path(session["cwd"]))) or keep_legacy)
    for record in persistent:
        if record["working_directory"]:
            add(record["working_directory"], "persistent",
                (not _git_worktree(Path(record["working_directory"]))) or keep_legacy)

    for entry in entries.values():
        if entry["is_dir"] or not entry["default_keep"]:
            continue
        sources = set(entry["sources"])
        if sources & {"extra", "legacy", "ledger", "project-key"}:
            severity = "blocked"
        else:
            severity = "unknown"
        state = "is not a directory" if entry["missing"] is False else "is missing or not mounted"
        issues.append(_issue(
            "PROTECTION_SOURCE_MISSING",
            f"Protected folder {entry['path']} {state}.",
            "Reconnect it, or remove the entry explicitly before migrating.",
            severity))
    current = sorted(entries.values(), key=lambda item: item["path"])
    keep = [entry["path"] for entry in current if entry["default_keep"]]
    ledger_paths = {entry.get("path") for entry in ledger if isinstance(entry, dict)}
    return {
        "current": current,
        "keep": keep,
        "add": [path for path in keep if path not in ledger_paths],
        "drop": [entry["path"] for entry in current if not entry["default_keep"]],
        "ledger": sorted(path for path in ledger_paths if isinstance(path, str)),
        "extra_state": setting_states["extra"],
        "legacy_state": setting_states["legacy"],
        "issues": issues,
        "notes": notes,
    }


def _issue(code: str, message: str, fix: str, severity: str) -> dict:
    return {"code": code, "message": message, "fix": fix, "severity": severity}


# Cutover capabilities only. A database that already reports instance scope
# has nothing to cut over, so a missing component generation is a note, not a
# reason to block. Runtime findings such as a legacy Mail loop, unsafe
# directories or a deployment mismatch still block even for instance scope.
_INSTANCE_SCOPE_NOTE_CODES = frozenset({
    "CAPABILITY_MISSING_INSTANCE_ORIGIN_KEY_V1",
    "CAPABILITY_MISSING_DASHBOARD_INSTANCE_RESUME_V1",
    "CAPABILITY_MISSING_COCKPIT_CLEAN_ENV_V1",
})


def _migration_only(issue: dict) -> bool:
    return issue.get("code") in _INSTANCE_SCOPE_NOTE_CODES


def build_plan(home: Path, mail_db: str | None = None, mail_mode: str | None = None,
               keep_explicit: bool = False, keep_legacy: bool = False,
               fresh_mcp_url: str | None = None, *, offline: bool = False,
               tmux_base: str | None = None) -> dict:
    home = home.expanduser().resolve()
    issues: list[dict] = []
    notes: list[str] = []
    state_path = home / "install-state.json"
    state: dict = {}
    if state_path.exists() or state_path.is_symlink():
        state = _read_json(state_path) or {}
        if not state:
            issues.append(_issue(
                "INSTALL_STATE_INVALID",
                "install-state.json exists but cannot be read as a private JSON object.",
                "Repair or restore install-state.json before migrating.", "unknown"))
    known_install = bool(state) or (home / "env.sh").exists()
    try:
        settings = read_settings(home)
    except (PlanUnavailable, SettingsError) as exc:
        issues.append(_issue(
            "PROTECTION_SETTINGS_INVALID",
            str(exc) or "Installed settings could not be read safely.",
            "Reinstall or repair env.sh; the plan will not treat an unreadable file as empty.",
            "blocked"))
        settings = {}
    env_mode = os.environ.get("AGENTSTACK_MAIL_UPDATE", "")
    mode = mail_mode or (env_mode if env_mode in MAIL_MODES else "keep")
    explicit = bool((keep_explicit or (mail_mode is None and env_mode in MAIL_MODES))
                    and mode == "keep")
    if mode not in MAIL_MODES:
        issues.append(_issue(
            "MAIL_MODE_INVALID", f"Unknown Mail update mode {mode!r}.",
            "Use keep, auto or update.", "blocked"))


    if settings:
        # An existing installation must be inspected at its installed endpoint.
        # Only a genuinely fresh target uses the installer's resolved endpoint.
        mail = inspect_mail(home, settings, state, mail_db, mode, explicit,
                            fresh_mcp_url if not known_install else None)
        deployment_record = (_read_json(Path(mail["deployment"]))
                             if mail.get("deployment") else None)
        capabilities = _capability_gate(state, deployment_record, home=home)
        repo_root = state.get("repo_root")
        candidate = (_git_head(Path(repo_root)) if isinstance(repo_root, str) and repo_root
                     else _git_head(_source_root()))
        running_mail_capability = False
        if checks is not None and isinstance(deployment_record, dict):
            _, deployment_values = checks._capability_source(deployment_record)
            running_mail_capability = deployment_values.get("instance_origin_key_v1") is True
        installed_capability_build = False
        if (not candidate and capabilities["complete"] and running_mail_capability
                and mail["state"] == "managed" and deployment_record is not None):
            # No checkout and no git: the installed components themselves carry
            # the capability version. This is the checkout-independent gate.
            candidate = "installed-capabilities"
            installed_capability_build = True
            notes.append("Build identity was verified from installed capabilities, not from git.")
        mail["candidate_source"] = candidate
        if installed_capability_build:
            mail["switch_required"] = False
        elif candidate and mail.get("running_source"):
            mail["switch_required"] = mail["running_source"] != candidate
        if (mail["state"] in {"managed", "external"}
                and mail.get("switch_required") is None):
            issues.append(_issue(
                "MAIL_BUILD_UNKNOWN",
                "The running Mail build or this checkout's build cannot be identified.",
                "Make the deployment record readable, then run the plan again.",
                "unknown"))
        db_path = Path(mail["db"])
        if mail["state"] == "external":
            issues.append(_issue(
                "MAIL_EXTERNAL",
                "Mail is listening but this installation does not manage it.",
                "Stop the external Mail yourself and re-run the plan, or keep the current Mail build.",
                "blocked"))
        if (mode == "keep" and explicit and mail["state"] in {"managed", "external"}
                and mail.get("switch_required") is not False):
            issues.append(_issue(
                "MAIL_KEEP_EXPLICIT",
                "Mail was explicitly kept for this run, so it cannot be switched to the new build.",
                "Re-run without the explicit keep (--mail auto) once you accept the short Mail stop.",
                "blocked"))
        elif mode == "keep" and mail.get("switch_required") is False:
            notes.append("Mail already runs this checkout's build; no Mail switch is needed.")
        if mail["db_mismatch"]:
            issues.append(_issue(
                "MAIL_DB_MISMATCH",
                "The running Mail opened a different database than the configured one.",
                "Point AGENTSTACK_MAIL_DB at the database the running Mail uses, then re-run.",
                "blocked"))
        if not db_path.exists():
            if mail["state"] == "managed":
                issues.append(_issue(
                    "MAIL_DB_MISSING",
                    f"The configured Mail database {db_path} does not exist.",
                    "Restore the database or correct AGENTSTACK_MAIL_DB, then re-run.",
                    "unknown"))
        try:
            database = inspect_database(db_path, home, state, **({"offline": True} if offline else {}))
        except PlanUnavailable as exc:
            database = {
                "path": str(db_path), "state": "unreadable", "scope_mode": "project",
                "instance_id": "", "projects": [], "agent_count": 0, "window_count": 0,
                "collisions": {"agent_names": [], "windows": []}, "issues": [],
                "namespace_plan": "unknown",
            }
            code = ("NAMESPACE_PLAN_UNAVAILABLE" if isinstance(exc, PlannerUnavailable)
                    else "MAIL_DB_UNREADABLE")
            issues.append(_issue(code, str(exc),
                                 "Check that the database and its WAL are readable, then re-run.",
                                 "unknown"))
        issues.extend(database.get("issues", []))
        issues.extend(mail.pop("issues", []))
    else:
        mail = {
            "state": "unknown", "mode": mode, "mode_explicit": explicit,
            "managed": False, "running": False, "reachable": False,
            "running_source": "", "candidate_source": "", "switch_required": None,
            "mcp_url": "",
            "service_root": "", "db": str(mail_db or ""), "pidfile": "",
            "deployment": "", "db_state": "unknown", "db_mismatch": False,
        }
        database = {
            "path": str(mail_db or ""), "state": "unknown", "scope_mode": "project",
            "instance_id": "", "projects": [], "agent_count": 0, "window_count": 0,
            "collisions": {"agent_names": [], "windows": []}, "issues": [],
            "namespace_plan": "unknown",
        }

    already_instance = database["namespace_plan"] == "already-instance"
    if (known_install and settings and database["state"] == "readable"
            and not already_instance
            and _installed_setting(settings, state, "AGENTSTACK_PROJECT_KEY")[0]
            in {"absent", "present-empty"}):
        issues.append(_issue(
            "PROTECTION_PROJECT_KEY_MISSING",
            "The installation has no project key to carry into protected folders.",
            "Set AGENTSTACK_PROJECT_KEY to an absolute project folder before migrating.",
            "blocked"))

    if known_install:
        offline_options = {"offline": True} if offline else {}
        sessions, session_notes, session_issues = inspect_sessions(
            settings, state=state, tmux_base=tmux_base, **offline_options)
        persistent, persistent_issues = inspect_persistent(settings)
        notes.extend(session_notes)
        writer_issues: list[dict] = []
        writers = inspect_writers(home, settings, state, sessions, persistent, writer_issues,
                                  **offline_options)
        for issue in session_issues + persistent_issues + writer_issues:
            if already_instance and not offline and issue["code"] == "WRITER_STATE_UNVERIFIED":
                notes.append(f"{issue['code']}: {issue['message']}")
            else:
                issues.append(issue)
    else:
        sessions, persistent, writers = [], [], []
        notes.append("Fresh installation: existing terminal sessions are not part of this install.")
    if offline and (mail["running"] or mail["reachable"] or any(
            writer["state"] == "running" for writer in writers)):
        issues.append(_issue(
            "ACTIVE_WRITER", "Mail or a writer is still running.",
            "Keep all writers stopped throughout the cutover.", "blocked"))
    protection = inspect_protection(home, settings, state, sessions, persistent, keep_legacy)
    for issue in protection.pop("issues"):
        if already_instance and issue["code"] in {
            "PROTECTION_SETTINGS_INCOMPLETE", "PROTECTION_SETTINGS_CONFLICT",
        }:
            notes.append(f"{issue['code']}: {issue['message']}")
        else:
            issues.append(issue)

    if known_install and checks is not None:
        preflight_checks = checks.preflight_report(
            home, state, settings, mail, database, protection, offline=offline)
        migration_not_needed = already_instance and not offline
        for issue in preflight_checks["issues"]:
            if already_instance and issue["severity"] == "unknown":
                notes.append(f"{issue['code']}: {issue['message']}")
            elif migration_not_needed and _migration_only(issue):
                notes.append(f"{issue['code']}: {issue['message']}")
            else:
                issues.append(issue)
        for check in (preflight_checks.get("capabilities") or {}).get("checks") or []:
            if check.get("ok") and check.get("source") == "not-installed":
                notes.append(
                    f"CAPABILITY_MISSING_{check['capability'].upper()}: {check['message']}"
                )
        if migration_not_needed:
            # Keep the nested report consistent with the plan: only findings
            # that still apply to an already-instance database can block it,
            # and the nested issue list must match that result.
            remaining = [
                item for item in preflight_checks["issues"]
                if item["severity"] != "unknown" and not _migration_only(item)
            ]
            preflight_checks["issues"] = remaining
            preflight_checks["result"] = (
                "blocked" if remaining else "ready")
    else:
        preflight_checks = {
            "result": "ready", "checks": [], "issues": [],
            "capabilities": _capability_gate(state, None, home=home), "tools": {},
        }

    if not database["projects"] and not issues and not known_install:
        notes.append("No previous installation was found; a fresh install creates one project.")
    if already_instance:
        notes.append("Mail already reports scope_mode=instance; no migration is pending.")

    blocked = [item for item in issues if item.get("severity") != "unknown"]
    unknown = [item for item in issues if item.get("severity") == "unknown"]
    result = "blocked" if blocked else "unknown" if unknown else "ready"
    exit_code = EXIT_BLOCKED if blocked else EXIT_UNKNOWN if unknown else EXIT_READY
    return {
        "schema_version": 1,
        "result": result,
        "exit_code": exit_code,
        "home": str(home),
        "fresh_install": not known_install,
        "mail": mail,
        "database": database,
        "protected": protection,
        "writers": writers,
        "sessions": sessions,
        "persistent": persistent,
        "preflight_checks": preflight_checks,
        "reasons": issues,
        "notes": notes,
    }


def cutover_admission(plan: dict, *, offline: bool = False) -> dict:
    """Read-only decision shared by the updater preflight and the isolated runner."""
    def decision(result, reason, exit_code):
        return {"result": result, "reason": reason, "exit_code": exit_code}

    if plan.get("schema_version") != 1:
        return decision("unknown", "PLAN_SCHEMA_UNKNOWN", EXIT_UNKNOWN)
    preflight = plan.get("preflight_checks") or {}
    if preflight.get("result") == "blocked" and plan.get("result") != "blocked":
        return decision("blocked", "PREFLIGHT_BLOCKED", EXIT_BLOCKED)
    database, mail = plan.get("database", {}), plan.get("mail", {})
    if database.get("namespace_plan") == "invalid-instance":
        return decision("blocked", "SCOPE_STATE_INVALID", EXIT_BLOCKED)
    if plan.get("result") == "blocked":
        return decision("blocked", "PLAN_BLOCKED", EXIT_BLOCKED)
    if plan.get("result") != "ready":
        return decision("unknown", "PLAN_UNKNOWN", EXIT_UNKNOWN)
    if (database.get("state") == "readable" and database.get("scope_mode") == "instance"
            and database.get("namespace_plan") == "already-instance"):
        return decision("not-needed", "ALREADY_INSTANCE", EXIT_READY)
    if plan.get("fresh_install") is True:
        if database.get("state") == "absent" and mail.get("state") == "absent":
            return decision("not-needed", "FRESH_INSTALL", EXIT_READY)
        return decision("unknown", "EXISTING_MAIL_WITHOUT_INSTALL_RECORD", EXIT_UNKNOWN)
    if mail.get("mode") != "auto":
        return decision("blocked", "MAIL_AUTO_REQUIRED", EXIT_BLOCKED)
    expected_reachability = not offline
    if (plan.get("fresh_install") is not False or database.get("state") != "readable"
            or database.get("scope_mode") != "project" or mail.get("state") != "managed"
            or mail.get("reachable") is not expected_reachability or mail.get("db_mismatch") is not False
            or not database.get("path") or database["path"] != mail.get("db")):
        return decision("unknown", "MANAGED_PROJECT_SCOPE_REQUIRED", EXIT_UNKNOWN)
    return decision("ready", "MANAGED_PROJECT_SCOPE", EXIT_READY)


def _human(plan: dict) -> str:
    mail, database, protected = plan["mail"], plan["database"], plan["protected"]
    lines = [f"scope-migration: {plan['result']}"]
    lines.append(f"  home: {plan['home']}")
    mode = mail.get("mode", "keep")
    explicit = "explicit" if mail.get("mode_explicit") else "default"
    if mail.get("state") == "absent":
        lines.append(f"  mail: absent mode={mode} ({explicit})")
    else:
        running = mail.get("running_source") or "unknown"
        lines.append(f"  mail: {mail.get('state')} running={running} "
                     f"target={mail.get('candidate_source') or 'unknown'} "
                     f"reachable={str(mail.get('reachable')).lower()} mode={mode} ({explicit})")
    scope = database.get("scope_mode", "project")
    lines.append(f"  database: {database.get('state')} projects={len(database.get('projects', []))} "
                 f"scope={scope}")
    for project in database.get("projects", []):
        lines.append(f"    - project {project['slug']} ({project['agents']} agent(s))")
    writers_label = "observed writers" if database.get("namespace_plan") == "already-instance" else "writers to stop"
    lines.append(f"  {writers_label}: {len(plan['writers'])}")
    for writer in plan["writers"]:
        detail = f" {writer['path']}" if writer.get("path") else ""
        lines.append(f"    - {writer['id']} [{writer['kind']}/{writer['state']}]{detail}")
    lines.append(f"  harness sessions: {len(plan['sessions'])}")
    for session in plan["sessions"]:
        lines.append(f"    - {session['harness']} {session['name']} -> {session['cwd']}")
    if plan["persistent"]:
        lines.append(f"  persistent agents: {len(plan['persistent'])}")
        for record in plan["persistent"]:
            lines.append(f"    - {record['name']} ({record['provider']}, "
                         f"{'running' if record['running'] else 'stopped'})")
    lines.append(f"  protected folders: keep={len(protected.get('keep', []))} "
                 f"add={len(protected.get('add', []))} drop={len(protected.get('drop', []))} "
                 f"extra={protected.get('extra_state', 'absent')} "
                 f"legacy={protected.get('legacy_state', 'absent')}")
    for path in protected.get("keep", []):
        lines.append(f"    - keep {path}")
    for path in protected.get("drop", []):
        lines.append(f"    - drop {path} (pass {FLAG_KEEP_LEGACY} to keep it)")
    if plan["reasons"]:
        lines.append("  reasons:")
        for reason in plan["reasons"]:
            lines.append(f"    - {reason['code']}: {reason['message']}")
            if reason.get("fix"):
                lines.append(f"      fix: {reason['fix']}")
    if plan["notes"]:
        lines.append("  notes:")
        for note in plan["notes"]:
            lines.append(f"    - {note}")
    if "cutover" in plan:
        admission = plan["cutover"]
        lines.append(f"  cutover admission: {admission['result']} ({admission['reason']})")
    lines.append(f"  exit: {plan['exit_code']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="agentstack-scope-migrate",
        description="Plan or perform an attended project -> instance Mail migration.")
    parser.add_argument("--json", action="store_true", help="print the machine-readable plan")
    commands = parser.add_subparsers(dest="command", required=True)
    plan_parser = commands.add_parser("plan", help="inspect and print the migration plan")
    plan_parser.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    plan_parser.add_argument("--home", default=os.environ.get("AGENTSTACK_HOME")
                             or str(Path.home() / ".agentstack"))
    plan_parser.add_argument("--mail-db")
    plan_parser.add_argument("--fresh-mcp-url", help="resolved Mail endpoint for a fresh installation only")
    plan_parser.add_argument("--mail-mode", choices=MAIL_MODES)
    plan_parser.add_argument("--for-cutover", action="store_true",
                             help="return the updater's strict cutover-admission status")
    plan_parser.add_argument("--keep-explicit", action="store_true",
                             help="the caller explicitly asked to keep the running Mail")
    plan_parser.add_argument(FLAG_KEEP_LEGACY, action="store_true",
                             help="also carry Git project and session folders into protection")
    for command in ("apply", "rollback"):
        action = commands.add_parser(command, help=f"{command} an offline cutover from a source checkout")
        action.add_argument("--home", required=True, help="the installed Telemetry directory")
        action.add_argument("--writers-stopped", action="store_true", required=True,
                            help="confirm the operator has stopped all writers and disabled their triggers")
        if command == "apply":
            action.add_argument("--canonical-project-id", type=int,
                                help="the surviving unarchived project ID (required for multiple projects)")
            action.add_argument(FLAG_KEEP_LEGACY, action="store_true",
                                help="also carry the legacy Git project folder into protection")
        else:
            action.add_argument("--backup", type=Path, required=True,
                                help="path to the private backup reported by apply")
    rehearse_parser = commands.add_parser("rehearse", help="stage disposable copies without stopping services")
    rehearse_parser.add_argument("--home", required=True, help="the installed Telemetry directory")
    rehearse_parser.add_argument("--canonical-project-id", type=int)
    rehearse_parser.add_argument(FLAG_KEEP_LEGACY, action="store_true")
    args = parser.parse_args(argv)
    if args.command != "plan":
        root = _source_root()
        if not (root / "scripts/lib/scope_migrate_apply.py").is_file():
            print("CUTOVER_SOURCE_REQUIRED: run this command from the matching source checkout.", file=sys.stderr)
            return EXIT_BLOCKED
        sys.path[:0] = [str(root), str(root / "packages/agentstack_mail/src")]
        try:
            from scripts.lib.scope_migrate_apply import run
        except ImportError:
            print("CUTOVER_DEPENDENCIES_REQUIRED: use the checkout's Mail-capable Python environment.",
                  file=sys.stderr)
            return EXIT_UNKNOWN

        return run(args)
    try:
        plan = build_plan(Path(args.home), args.mail_db, args.mail_mode,
                          args.keep_explicit, getattr(args, "keep_legacy_project_protected"),
                          args.fresh_mcp_url)
    except Exception as exc:  # fail closed: a crash is never evidence of ready
        plan = {
            "schema_version": 1, "result": "unknown", "exit_code": EXIT_UNKNOWN,
            "home": args.home, "fresh_install": False,
            "mail": {"state": "unknown", "mode": args.mail_mode or "keep",
                     "mode_explicit": bool(args.keep_explicit), "running_source": "",
                     "reachable": False, "db": args.mail_db or ""},
            "database": {"state": "unknown", "scope_mode": "project", "projects": [],
                         "collisions": {"agent_names": [], "windows": []}},
            "protected": {"keep": [], "add": [], "drop": [], "current": [], "ledger": []},
            "writers": [], "sessions": [], "persistent": [],
            "reasons": [_issue("INTERNAL_ERROR", f"The plan could not be computed ({type(exc).__name__}).",
                               "Run the plan again with --json and report the failure.", "unknown")],
            "notes": [],
        }
    plan["cutover"] = cutover_admission(plan)
    if args.json:
        print(json.dumps(plan, indent=2, sort_keys=True, ensure_ascii=False))
    else:
        print(_human(plan))
    return plan["cutover"]["exit_code"] if args.for_cutover else plan["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
