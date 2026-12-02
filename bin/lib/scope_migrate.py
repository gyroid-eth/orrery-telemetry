"""Read-only preflight for the one-time project -> instance Mail migration.

This is the PR5a planning entry point. It reads installed settings, the
protected-folder ledger, unit/pid/launch records and the Mail database in
read-only mode, then reports ``ready``, ``blocked`` or ``unknown``. It never
writes a file, opens a Mail database for writing, stops a writer or changes a
setting. PR5b and PR5c consume this plan; nothing here activates a scope.
"""

from __future__ import annotations

import argparse
import functools
import importlib.util
import json
import os
from pathlib import Path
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


def _load_planning(home: Path, state: dict) -> types.ModuleType:
    """Load the pure planner bundled with the install, or from a checkout."""
    planner = _load_planner_package(home / "bin/lib/scope_namespace", "scope_namespace")
    if planner is not None:
        return planner
    roots = [_source_root()]
    repo_root = state.get("repo_root")
    if isinstance(repo_root, str) and repo_root:
        roots.append(Path(repo_root))
    for root in roots:
        package = root / "packages/agentstack_mail/src/agentstack_mail"
        planner = _load_planner_package(package, "agentstack_mail")
        if planner is not None:
            return planner
    raise PlannerUnavailable("The namespace planner is not available in this checkout.")


def _copy_snapshot(source: Path, directory: Path) -> Path:
    """Copy the database and WAL bytes without opening SQLite on the source."""
    target = directory / "mail.sqlite3"
    shutil.copyfile(source, target)
    wal = Path(str(source) + "-wal")
    if wal.is_file():
        shutil.copyfile(wal, Path(str(target) + "-wal"))
    return target


def _open_read_snapshot(path: Path):
    """Open an isolated copy so SQLite cannot create or change -wal/-shm."""
    last = None
    for _attempt in range(2):
        directory = tempfile.TemporaryDirectory(prefix="agentstack-scope-")
        try:
            snapshot = _copy_snapshot(path, Path(directory.name))
            connection = sqlite3.connect(str(snapshot), timeout=5.0)
            connection.execute("PRAGMA query_only=ON")
            check = connection.execute("PRAGMA quick_check").fetchone()
            if not check or check[0] != "ok":
                connection.close()
                raise PlanUnavailable("The Mail database snapshot is not consistent.")
            return connection, directory
        except (OSError, sqlite3.Error, PlanUnavailable) as exc:
            directory.cleanup()
            last = exc
    raise PlanUnavailable("The Mail database could not be snapshotted safely.") from last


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


def inspect_database(path: Path, home: Path, state: dict) -> dict:
    """Read project, agent and window rows without changing the database."""
    report = {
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
    if not path.exists():
        return report
    connection = None
    snapshot_dir = None
    try:
        connection, snapshot_dir = _open_read_snapshot(path)
        with connection:
            tables = _table_names(connection)
            if not {"projects", "agents"}.issubset(tables):
                raise PlanUnavailable("The Mail database has an unknown schema.")
            report["state"] = "readable"
            scope_mode = "project"
            if "namespace_metadata" in tables:
                rows = connection.execute(
                    "SELECT key, value FROM namespace_metadata WHERE key='scope_mode'").fetchall()
                if rows and isinstance(rows[0][1], str):
                    scope_mode = rows[0][1]
            report["scope_mode"] = scope_mode
            if "mail_instances" in tables:
                row = connection.execute(
                    "SELECT instance_id FROM mail_instances ORDER BY id LIMIT 1").fetchone()
                report["instance_id"] = str(row[0]) if row and row[0] else ""
            projects = connection.execute(
                "SELECT id, slug, human_key FROM projects ORDER BY id").fetchall()
            counts: dict[int, int] = {}
            for project_id, _slug, _key in projects:
                counts[project_id] = 0
            agents = connection.execute(
                "SELECT id, project_id, name, retired_at FROM agents ORDER BY id").fetchall()
            for _agent_id, project_id, _name, _retired in agents:
                counts[project_id] = counts.get(project_id, 0) + 1
            report["projects"] = [
                {"id": int(pid), "slug": str(slug), "human_key": str(key),
                 "agents": counts.get(pid, 0)}
                for pid, slug, key in projects
            ]
            report["agent_count"] = len(agents)
            windows = []
            if "window_identities" in tables:
                windows = connection.execute(
                    "SELECT id, project_id, window_uuid, display_name, expires_ts "
                    "FROM window_identities ORDER BY id").fetchall()
            report["window_count"] = len(windows)
            if scope_mode == "instance":
                report["namespace_plan"] = "already-instance"
                return report
            if len(projects) < 2:
                return report
            report["namespace_plan"] = "ready"
            _plan_names(agents, projects, report, home, state)
            _plan_windows(windows, projects, report, home, state)
    except PlanUnavailable:
        raise
    except Exception as exc:  # sqlite3.Error, OSError, ValueError
        raise PlanUnavailable("The Mail database could not be read safely.") from exc
    finally:
        if connection is not None:
            connection.close()
        if snapshot_dir is not None:
            snapshot_dir.cleanup()
    return report


def _plan_names(agents, projects, report: dict, home: Path, state: dict) -> None:
    planner = _load_planning(home, state)
    slugs = {pid: str(slug) for pid, slug, _key in projects}
    records = [
        planner.AgentRecord(agent_id=int(agent_id), source=slugs.get(project_id, "unknown"),
                            name=str(name), retired=retired not in (None, ""))
        for agent_id, project_id, name, retired in agents
    ]
    try:
        plan = planner.plan_agent_names(records)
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
    project_ids = {str(slug): pid for pid, slug, _key in projects}
    by_id = {record.agent_id: record for record in records}
    # Plan retired groups together. Unrelated unresolved groups must not
    # invalidate otherwise usable names. If a proposal conflicts, remove its
    # entire group and recheck: restoring original names can expose another
    # conflict with the remaining proposals.
    proposals = {}
    for group in plan.conflicts:
        if any(not retired[agent_id] for agent_id in group):
            continue
        rename = {
            agent_id: f"{names[agent_id]}__retired_p{project_ids[sources[agent_id]]}"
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
            blocked = True
            report["collisions"]["agent_names"].append(entry)
            report["issues"].append(_issue(
                "AGENT_NAME_COLLISION",
                f"Agent name {entry['name']!r} is still live in projects "
                f"{', '.join(group_projects)}.",
                "Retire or rename one of those agents in its original project "
                "(retire_agent), then run the plan again.",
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


def _installed_setting(settings: dict, state: dict, name: str) -> tuple[str, str, str]:
    """Return (state, value, source) without silently preferring one file."""
    env_state, env_value = settings.get(name, ("absent", ""))
    saved = state.get("env") if isinstance(state.get("env"), dict) else {}
    has_saved = isinstance(saved.get(name), str)
    if env_state == "absent":
        if not has_saved:
            return "absent", "", "none"
        stored = saved[name]
        return (("present-empty" if stored == "" else "present-value"), stored,
                "install-state")
    if has_saved:
        stored = saved[name]
        expected = env_value if env_state == "present-value" else ""
        if stored != expected:
            return env_state, env_value, "conflict"
    return env_state, env_value, "env.sh"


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


def inspect_sessions(settings: dict) -> tuple[list[dict], list[str], list[dict]]:
    """Read live launch records without starting a tmux server."""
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
            capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        done = None
    if done is None or done.returncode != 0:
        notes.append("No tmux server answered; live harness and watcher sessions were not inspected.")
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


def inspect_writers(home: Path, settings: dict, state: dict, sessions: list[dict],
                    persistent: list[dict], issues: list[dict]) -> list[dict]:
    writers: dict[str, dict] = {}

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
            elif role == "agent-mail-autostart":
                identifier = "mail-autostart"
            elif role == "mail-watcher":
                identifier = "mail-watcher"
            else:
                identifier = "dashboard"
            writer_state = "configured"
            if kind == "nohup" and path:
                pid_info = _read_pidfile(Path(path))
                writer_state = "running" if pid_info and _pid_alive(pid_info[0]) else "stopped"
            add(identifier, kind, writer_state, path, role, "install record")

    prefix = _setting(settings, "AGENTSTACK_LABEL_PREFIX") or "org.agentstack"
    user_home = Path(os.path.expanduser("~"))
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
        add(path.stem, "systemd-user", "configured", str(path), "", "systemd user unit")

    manager = os.environ.get("AGENTSTACK_SCOPE_SERVICE_MANAGER")
    if manager not in {"launchd", "systemd"}:
        manager = "launchd" if sys.platform == "darwin" else "systemd"
    if manager == "launchd":
        command = ["launchctl", "list"]
    else:
        command = ["systemctl", "--user", "list-units", "--all", "--type=service",
                   "--type=timer", "--no-legend", "--no-pager"]
    if shutil.which(command[0]) is None:
        issues.append(_writer_issue(
            f"{command[0]} is not available, so installed service state is unknown."))
    else:
        try:
            listed = subprocess.run(command, capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            listed = None
        if listed is None or listed.returncode != 0:
            issues.append(_writer_issue(
                f"{command[0]} did not return the service list, so writer state is unknown."))
        else:
            for line in listed.stdout.splitlines():
                fields = line.split()
                if len(fields) < 3:
                    continue
                if manager == "launchd":
                    pid, label = fields[0], fields[2]
                    writer_state = "running" if pid.isdigit() else "stopped"
                else:
                    label, active = fields[0], fields[2]
                    label = label.removesuffix(".timer")
                    writer_state = "running" if active == "active" else "stopped"
                if label.startswith(prefix):
                    add(label, manager, writer_state, "", "", f"{command[0]} list")

    pidfile = Path(_env_value(settings, state, "AGENTSTACK_MAIL_DIR",
                              str(home / "mail-service"))) / "runtime/agentstack-mail.pid"
    pid_info = _read_pidfile(pidfile)
    if pid_info is not None:
        add("mail-server", "pidfile", "running" if _pid_alive(pid_info[0]) else "stopped",
            str(pidfile), "ORRERY Mail", "Mail pidfile")

    runtime = Path(_env_value(settings, state, "AGENTSTACK_RUNTIME_DIR",
                              str(home / "runtime")))
    watcher_pidfile = runtime / "mail-watcher.lock/watcher.pid"
    watcher = _read_pidfile(watcher_pidfile)
    if watcher is not None:
        add("mail-watcher", "pidfile", "running" if _pid_alive(watcher[0]) else "stopped",
            str(watcher_pidfile), "watcher", "watcher pidfile")

    for record in persistent:
        add(f"persistent-{record['name']}", f"{record['provider']}-persistent",
            "running" if record["running"] else "stopped",
            record["path"], "persistent agent", record["provider"])

    bridge_path = home / "integrations/codex_app/install-state.json"
    if bridge_path.exists() or bridge_path.is_symlink():
        bridge = _read_json(bridge_path)
        if bridge is None:
            issues.append(_writer_issue("The Codex App bridge record cannot be read."))
        else:
            add("codex-app-bridge", "integration", "configured",
                str(bridge_path), "Codex App bridge", "integration record")
    elif (home / "integrations/codex_app").is_dir():
        issues.append(_writer_issue(
            "The Codex App bridge directory exists without an install record."))

    for session in sessions:
        if session["name"] == "mail-watcher":
            add("mail-watcher", "tmux", "running", session["cwd"], "watcher", "tmux session")
            continue
        add(f"session-{session['name']}", "harness-session", "running",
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

    extra_state, extra_value, extra_source = _installed_setting(
        settings, state, "AGENTSTACK_EXTRA_PROTECTED_ROOTS")
    if extra_source in {"install-state", "conflict"}:
        issues.append(_issue(
            "PROTECTION_SETTINGS_INCOMPLETE" if extra_source == "install-state"
            else "PROTECTION_SETTINGS_CONFLICT",
            "AGENTSTACK_EXTRA_PROTECTED_ROOTS is not consistently recorded in env.sh "
            "and install-state.json.",
            "Write the same value to env.sh and install-state.json before migrating.",
            "blocked"))
    if extra_state != "absent":
        for raw in _split_roots(extra_value):
            root = _safe_root(raw)
            if root is None:
                issues.append({
                    "code": "PROTECTION_SETTINGS_INVALID",
                    "message": "An explicit extra protected root is not a literal absolute path.",
                    "fix": "Fix AGENTSTACK_EXTRA_PROTECTED_ROOTS in env.sh or pass a valid value.",
                    "severity": "blocked",
                })
                continue
            add(root, "extra", True)

    legacy_state, legacy_value, legacy_source = _installed_setting(
        settings, state, "AGENTSTACK_PROTECTED_ROOTS")
    if legacy_source in {"install-state", "conflict"}:
        issues.append(_issue(
            "PROTECTION_SETTINGS_INCOMPLETE" if legacy_source == "install-state"
            else "PROTECTION_SETTINGS_CONFLICT",
            "AGENTSTACK_PROTECTED_ROOTS is not consistently recorded in env.sh "
            "and install-state.json.",
            "Write the same value to env.sh and install-state.json before migrating.",
            "blocked"))
    if legacy_state != "absent":
        for raw in _split_roots(legacy_value):
            root = _safe_root(raw)
            if root is None:
                issues.append({
                    "code": "PROTECTION_SETTINGS_INVALID",
                    "message": "A saved legacy protected root is not a literal absolute path.",
                    "fix": "Fix AGENTSTACK_PROTECTED_ROOTS in env.sh before migrating.",
                    "severity": "blocked",
                })
                continue
            add(root, "legacy", True)

    project_state, project_key, project_source = _installed_setting(
        settings, state, "AGENTSTACK_PROJECT_KEY")
    if project_source in {"install-state", "conflict"}:
        issues.append(_issue(
            "PROTECTION_SETTINGS_INCOMPLETE" if project_source == "install-state"
            else "PROTECTION_SETTINGS_CONFLICT",
            "AGENTSTACK_PROJECT_KEY is not consistently recorded in env.sh "
            "and install-state.json.",
            "Write the same value to env.sh and install-state.json before migrating.",
            "blocked"))
    if project_key:
        root = _safe_root(project_key)
        if root is None:
            issues.append({
                "code": "PROTECTION_SETTINGS_INVALID",
                "message": "The installed project key is not a literal absolute folder.",
                "fix": "Set AGENTSTACK_PROJECT_KEY to an absolute folder before migrating.",
                "severity": "blocked",
            })
        else:
            git = _git_worktree(Path(root))
            add(root, "project-key", (not git) or keep_legacy)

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
        "extra_state": extra_state,
        "legacy_state": legacy_state,
        "issues": issues,
        "notes": notes,
    }


def _issue(code: str, message: str, fix: str, severity: str) -> dict:
    return {"code": code, "message": message, "fix": fix, "severity": severity}


def build_plan(home: Path, mail_db: str | None = None, mail_mode: str | None = None,
               keep_explicit: bool = False, keep_legacy: bool = False,
               fresh_mcp_url: str | None = None) -> dict:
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
        repo_root = state.get("repo_root")
        candidate = (_git_head(Path(repo_root)) if isinstance(repo_root, str) and repo_root
                     else _git_head(_source_root()))
        mail["candidate_source"] = candidate
        if candidate and mail.get("running_source"):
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
            database = inspect_database(db_path, home, state)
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

    if (known_install and settings and database.get("state") == "readable"
            and database.get("scope_mode") != "instance"
            and _installed_setting(settings, state, "AGENTSTACK_PROJECT_KEY")[0]
            in {"absent", "present-empty"}):
        issues.append(_issue(
            "PROTECTION_PROJECT_KEY_MISSING",
            "The installation has no project key to carry into protected folders.",
            "Set AGENTSTACK_PROJECT_KEY to an absolute project folder before migrating.",
            "blocked"))

    if known_install:
        sessions, session_notes, session_issues = inspect_sessions(settings)
        persistent, persistent_issues = inspect_persistent(settings)
        notes.extend(session_notes)
        issues.extend(session_issues)
        issues.extend(persistent_issues)
        writer_issues: list[dict] = []
        writers = inspect_writers(home, settings, state, sessions, persistent, writer_issues)
        issues.extend(writer_issues)
    else:
        sessions, persistent, writers = [], [], []
        notes.append("Fresh installation: existing terminal sessions are not part of this install.")
    protection = inspect_protection(home, settings, state, sessions, persistent, keep_legacy)
    issues.extend(protection.pop("issues", []))

    if not database["projects"] and not issues and not known_install:
        notes.append("No previous installation was found; a fresh install creates one project.")
    if database.get("scope_mode") == "instance":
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
        "reasons": issues,
        "notes": notes,
    }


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
    lines.append(f"  writers to stop: {len(plan['writers'])}")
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
    lines.append(f"  exit: {plan['exit_code']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="agentstack-scope-migrate",
        description="Read-only preflight for the project -> instance Mail migration.")
    parser.add_argument("--json", action="store_true", help="print the machine-readable plan")
    commands = parser.add_subparsers(dest="command", required=True)
    plan_parser = commands.add_parser("plan", help="inspect and print the migration plan")
    plan_parser.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    plan_parser.add_argument("--home", default=os.environ.get("AGENTSTACK_HOME")
                             or str(Path.home() / ".agentstack"))
    plan_parser.add_argument("--mail-db")
    plan_parser.add_argument("--fresh-mcp-url", help="resolved Mail endpoint for a fresh installation only")
    plan_parser.add_argument("--mail-mode", choices=MAIL_MODES)
    plan_parser.add_argument("--keep-explicit", action="store_true",
                             help="the caller explicitly asked to keep the running Mail")
    plan_parser.add_argument(FLAG_KEEP_LEGACY, action="store_true",
                             help="also carry Git project and session folders into protection")
    args = parser.parse_args(argv)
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
    if args.json:
        print(json.dumps(plan, indent=2, sort_keys=True, ensure_ascii=False))
    else:
        print(_human(plan))
    return plan["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
