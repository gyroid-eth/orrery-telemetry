"""Initialize a brand-new ORRERY Mail database in instance scope.

A new installation starts with one namespace. An existing installation that
still uses project scope must not be changed by the installer: it keeps its
database and its connection profile, and the attended scope-migration tool
remains the only way to switch it.

The decision is deliberately read-only. The installer calls this module while
Mail is stopped, after the empty database has been bootstrapped and before the
service starts. A truly empty database is initialized in a single transaction;
a database that another process already populated is left alone. If an
initialization was interrupted, the next run fills in only the profile or the
protected-folder ledger that is still missing, then verifies the result with
the same readers the migration tool uses.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import tempfile
import unicodedata

# The apply module and the runtime readers share these exact constants. Keeping
# them here as literals avoids importing the Mail package before it is
# installed, and the self-verification below compares against the real DDL.
PUBLIC_INSTANCE_KEY = "/__orrery_global__"
NAMESPACE_METADATA_DDL = (
    "CREATE TABLE IF NOT EXISTS namespace_metadata "
    "(key TEXT PRIMARY KEY, value TEXT NOT NULL)"
)
PROFILE_KIND = "orrery-mail-connection-v1"
# These tables must exist for the database to be a current Mail schema.
CORE_TABLES = ("projects", "agents", "messages", "file_reservations", "window_identities")
# A single row in any business or history table is user data. The explicit
# list documents the current ORRERY Mail tables; the dynamic check below also
# covers any table a newer schema adds.
BUSINESS_TABLES = (
    "projects", "agents", "messages", "message_recipients", "file_reservations",
    "window_identities", "products", "product_project_links", "agent_links",
    "project_sibling_suggestions", "message_summaries",
    "enrollment_requests", "enrollment_audits",
)
# Rows in these tables describe the instance or the schema, not user work.
# ``mail_message_id_floor`` is a singleton allocator row; ``mail_instances``
# carries the instance identifier. The remaining names are accepted metadata
# spellings from newer or compatibility schemas.
METADATA_TABLES = frozenset({
    "alembic_version",
    "mail_instance_meta",
    "mail_instances",
    "mail_message_id_floor",
    "namespace_metadata",
    "server_instance",
    "server_metadata",
})
SLUG_RE = re.compile(r"[^a-z0-9]+")

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))


class ScopeError(ValueError):
    """A fresh-scope decision or write could not be completed safely."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def slugify(value: str) -> str:
    """Match agentstack_mail.utils.slugify without importing the package."""
    normalized = value.strip().lower()
    return SLUG_RE.sub("-", normalized).strip("-") or "project"


def _canonical_key(project_key: str) -> str:
    """Return the exact absolute project key the installer writes to env.sh.

    The value is deliberately not resolved through symlinks: ``env.sh``, the
    Mail database and the connection profile must all carry the same spelling,
    while the protected-folder ledger records the physical target separately.
    """
    if not isinstance(project_key, str) or not project_key.strip():
        return PUBLIC_INSTANCE_KEY
    if project_key != project_key.strip():
        raise ScopeError("FRESH_SCOPE_PROJECT_KEY_INVALID",
                         "The project key cannot have leading or trailing whitespace.")
    if any(unicodedata.category(char) == "Cc" for char in project_key):
        raise ScopeError("FRESH_SCOPE_PROJECT_KEY_INVALID",
                         "The project key cannot contain control characters.")
    if not os.path.isabs(project_key):
        raise ScopeError("FRESH_SCOPE_PROJECT_KEY_INVALID", "The project key must be an absolute path.")
    if os.path.normpath(project_key) == os.path.sep:
        raise ScopeError("FRESH_SCOPE_PROJECT_KEY_INVALID",
                         "The filesystem root cannot be the canonical project key.")
    return project_key


def _physical_root(raw: str) -> str:
    from bin.lib.protected_roots import valid_physical_path

    value = os.path.expanduser(raw)
    if not value or not os.path.isabs(value):
        raise ScopeError("FRESH_SCOPE_ROOT_INVALID",
                         f"Protected folder is not an absolute path: {raw!r}")
    try:
        resolved = os.path.realpath(value)
    except (OSError, RuntimeError) as exc:
        raise ScopeError("FRESH_SCOPE_ROOT_INVALID",
                         f"Protected folder could not be resolved: {raw!r}") from exc
    resolved = unicodedata.normalize("NFC", resolved)
    if not valid_physical_path(resolved):
        raise ScopeError("FRESH_SCOPE_ROOT_INVALID",
                         f"Protected folder is not a literal absolute path: {raw!r}")
    return resolved


def _safe_roots(project_key: str, extra_roots: str) -> list[str]:
    """Return the physical paths the protected-folder ledger should contain."""
    candidates: list[str] = []
    canonical = _canonical_key(project_key)
    if canonical != PUBLIC_INSTANCE_KEY:
        candidates.append(canonical)
    if isinstance(extra_roots, str):
        candidates.extend(raw for raw in extra_roots.split(":") if raw)
    roots: list[str] = []
    for raw in candidates:
        resolved = _physical_root(raw)
        if resolved not in roots:
            roots.append(resolved)
    return roots


def _read_json_file(path: Path) -> dict | None:
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ScopeError("FRESH_SCOPE_PROFILE_UNREADABLE",
                         f"Cannot read {path.name} safely.") from exc
    try:
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not os.path.isfile(path) or info.st_size > 1 << 20:
                raise ScopeError("FRESH_SCOPE_PROFILE_UNREADABLE",
                                 f"{path.name} is not a readable private file.")
            raw = stream.read(1 << 20)
        value = json.loads(raw)
    except (OSError, ValueError) as exc:
        raise ScopeError("FRESH_SCOPE_PROFILE_UNREADABLE",
                         f"{path.name} is not valid JSON.") from exc
    if not isinstance(value, dict):
        raise ScopeError("FRESH_SCOPE_PROFILE_UNREADABLE",
                         f"{path.name} is not a JSON object.")
    return value


def _lexists(path: Path) -> bool:
    return os.path.lexists(path)


def _business_tables(tables: set[str]) -> list[str]:
    """Return the tables whose rows count as user work or history."""
    result = []
    for name in sorted(tables):
        lowered = name.lower()
        if lowered.startswith("sqlite_") or lowered in METADATA_TABLES:
            continue
        if "_fts" in lowered or lowered.startswith("fts_"):
            # FTS virtual and shadow tables are derived indexes, not data.
            continue
        result.append(name)
    return result


def _historical_use(connection: sqlite3.Connection, tables: set[str]) -> bool:
    """Detect a used database whose business rows were all deleted."""
    if "mail_message_id_floor" in tables:
        columns = [row[1] for row in connection.execute(
            "PRAGMA table_info(mail_message_id_floor)")]
        for column in columns:
            if column == "singleton":
                continue
            quoted = '"' + column.replace('"', '""') + '"'
            row = connection.execute(
                f"SELECT MAX({quoted}) FROM mail_message_id_floor").fetchone()
            value = row[0] if row else None
            if isinstance(value, (int, float)) and value > 0:
                return True
            if isinstance(value, str):
                try:
                    if int(value) > 0:
                        return True
                except ValueError:
                    pass
    if "sqlite_sequence" in tables:
        business = set(_business_tables(tables))
        for name, sequence in connection.execute(
                "SELECT name, seq FROM sqlite_sequence"):
            if name not in business or not isinstance(sequence, int) or sequence <= 0:
                continue
            quoted = '"' + name.replace('"', '""') + '"'
            current = connection.execute(
                f"SELECT COUNT(*) FROM {quoted}").fetchone()[0]
            if sequence > current:
                return True
    return False


def _open_snapshot(path: Path):
    """Open a private copy of the database and its WAL.

    SQLite may create or rewrite ``-shm`` when it opens a WAL database, even
    with ``mode=ro``. A read-only inspection must not touch the installed
    sidecars, so the source is copied first and only the copy is opened.
    """
    last_error = None
    for _attempt in range(2):
        directory = tempfile.TemporaryDirectory(prefix="orrery-fresh-scope-")
        target = Path(directory.name) / "mail.sqlite3"
        connection = None
        try:
            shutil.copyfile(path, target)
            wal = Path(str(path) + "-wal")
            if wal.is_file():
                shutil.copyfile(wal, Path(str(target) + "-wal"))
            connection = sqlite3.connect(str(target), timeout=5.0)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only=ON")
            check = connection.execute("PRAGMA quick_check").fetchone()
            if not check or check[0] != "ok":
                raise sqlite3.DatabaseError("The Mail database snapshot is inconsistent.")
            return connection, directory
        except (OSError, sqlite3.Error) as exc:
            last_error = exc
            if connection is not None:
                connection.close()
            directory.cleanup()
    raise last_error if last_error is not None else sqlite3.DatabaseError(
        "The Mail database snapshot could not be opened.")


def _read_database(path: Path) -> dict:
    report = {
        "state": "absent",
        "scope_mode": "project",
        "scope_mode_present": False,
        "instance_id": "",
        "projects": [],
        "counts": {name: 0 for name in BUSINESS_TABLES},
        "business_tables": [],
        "used": False,
        "tables": [],
        "metadata": {},
    }
    if not str(path).strip() or str(path) == "." or not path.exists():
        return report
    connection = None
    directory = None
    try:
        connection, directory = _open_snapshot(path)
        tables = {
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")
        }
        report["tables"] = sorted(tables)
        if not set(CORE_TABLES) <= tables:
            report["state"] = "unsupported"
            return report
        report["state"] = "readable"
        business_tables = _business_tables(tables)
        report["business_tables"] = business_tables
        for name in business_tables:
            report["counts"][name] = int(
                connection.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0])
        report["used"] = _historical_use(connection, tables)
        if "namespace_metadata" in tables:
            metadata = {}
            for key, value in connection.execute(
                    "SELECT key, value FROM namespace_metadata WHERE key IN "
                    "('scope_mode', 'legacy_project_keys_json', 'legacy_agent_ids_json')"):
                metadata[key] = value
            report["metadata"] = metadata
            report["scope_mode_present"] = "scope_mode" in metadata
        report["projects"] = [
            {"id": int(row[0]), "slug": str(row[1]), "human_key": str(row[2])}
            for row in connection.execute(
                "SELECT id, slug, human_key FROM projects ORDER BY id")
        ]
        if "mail_instances" in tables:
            row = connection.execute(
                "SELECT instance_id FROM mail_instances ORDER BY id LIMIT 1").fetchone()
            if row and row[0]:
                report["instance_id"] = str(row[0])
        metadata = report["metadata"]
        report["scope_mode"] = str(metadata.get("scope_mode", "project"))
    except (sqlite3.Error, OSError, ValueError) as exc:
        report["state"] = "unreadable"
        report["detail"] = type(exc).__name__
    finally:
        if connection is not None:
            connection.close()
        if directory is not None:
            directory.cleanup()
    return report


def _project_key_of(database: dict) -> str:
    projects = database.get("projects") or []
    return projects[0]["human_key"] if len(projects) == 1 else ""


def _decision(eligible: str, reason: str, database: dict, canonical: str,
              *, missing: tuple[str, ...] = ()) -> dict:
    return {
        "eligible": eligible,
        "reason": reason,
        "mail_db": "",
        "scope_mode": database.get("scope_mode", "project"),
        "scope_mode_present": bool(database.get("scope_mode_present")),
        "instance_id": database.get("instance_id", ""),
        "canonical_project_key": canonical,
        "project": _project_key_of(database),
        "counts": dict(database.get("counts") or {}),
        "business_tables": list(database.get("business_tables") or []),
        "used": bool(database.get("used")),
        "missing": list(missing),
    }


def inspect(mail_db: Path | str, home: Path | str, project_key: str = "",
            *, update_mail: bool = False) -> dict:
    """Return the safe action for this database without changing anything."""
    mail_db = Path(mail_db)
    home = Path(home)
    canonical = _canonical_key(project_key)
    database = _read_database(mail_db)
    decision = _decision("project", "database-missing", database, canonical)
    decision["mail_db"] = str(mail_db)
    # Existing users are never part of this path. A prior install record or an
    # update run is enough to leave everything as it is, even when the database
    # happens to be empty.
    if update_mail:
        decision["reason"] = "update-mail"
        return decision
    if _lexists(home / "install-state.json"):
        decision["reason"] = "existing-install-state"
        return decision
    if database["state"] != "readable":
        decision["reason"] = f"database-{database['state']}"
        return decision

    try:
        profile = _read_json_file(home / "connections" / "local.json")
    except ScopeError:
        decision["eligible"] = "invalid-instance"
        decision["reason"] = "connection-profile-unreadable"
        return decision
    project_profile = profile is not None and profile.get("scope_mode", "project") == "project"

    scope_mode = database["scope_mode"]
    if scope_mode == "project":
        if database.get("scope_mode_present"):
            # An explicit project marker is a deliberate legacy decision. Never
            # convert it, even when the database happens to be empty.
            if profile is not None and profile.get("scope_mode", "project") != "project":
                decision["eligible"] = "invalid-instance"
                decision["reason"] = "instance-profile-on-project-database"
            else:
                decision["reason"] = "explicit-project-scope"
            return decision
        if project_profile:
            decision["reason"] = "project-connection-profile"
            return decision
        if profile is not None:
            # A profile that already says instance while the database does not
            # is an inconsistency no installer write can repair safely.
            decision["eligible"] = "invalid-instance"
            decision["reason"] = "instance-profile-on-project-database"
            return decision
        if database.get("used"):
            decision["reason"] = "existing-project-history"
            return decision
        if any(database["counts"].get(name, 0) for name in database["business_tables"]):
            decision["reason"] = "existing-project-data"
            return decision
        if not database["instance_id"]:
            decision["reason"] = "mail-instance-missing"
            return decision
        decision["eligible"] = "initialize"
        decision["reason"] = "empty-project-database"
        return decision
    if scope_mode != "instance":
        if project_profile:
            decision["reason"] = "project-connection-profile"
        else:
            decision["reason"] = "unknown-scope-mode"
        return decision

    # From here the database already declares instance scope. Never write a
    # project profile over it, and never ignore a disagreement.
    if database["counts"]["projects"] != 1:
        decision["eligible"] = "invalid-instance"
        decision["reason"] = "instance-project-layout-invalid"
        return decision
    db_project = _project_key_of(database)
    missing: list[str] = []
    if profile is None:
        missing.append("connections/local.json")
    else:
        mode = profile.get("scope_mode")
        if mode == "project":
            decision["eligible"] = "invalid-instance"
            decision["reason"] = "project-profile-on-instance-database"
            return decision
        if mode != "instance":
            decision["eligible"] = "invalid-instance"
            decision["reason"] = "connection-profile-scope-unknown"
            return decision
        if (profile.get("expected_server_instance_id") != database["instance_id"]
                or profile.get("canonical_project_key") != db_project):
            decision["eligible"] = "invalid-instance"
            decision["reason"] = "connection-profile-mismatch"
            return decision
    ledger = home / "protected-roots.json"
    if not _lexists(ledger):
        missing.append("protected-roots.json")
    else:
        try:
            value = _read_json_file(ledger)
        except ScopeError:
            decision["eligible"] = "invalid-instance"
            decision["reason"] = "protected-roots-unreadable"
            return decision
        if (value is None or value.get("state") != "active"
                or value.get("schema_version") != 1
                or not isinstance(value.get("roots"), list)):
            decision["eligible"] = "invalid-instance"
            decision["reason"] = "protected-roots-invalid"
            return decision
    if not missing:
        decision["eligible"] = "already-instance"
        decision["reason"] = "verified-instance-scope"
        return decision
    if database.get("used") or any(database["counts"].get(name, 0)
                                   for name in database["business_tables"] if name != "projects"):
        decision["eligible"] = "invalid-instance"
        decision["reason"] = "instance-data-without-complete-profile"
        return decision
    metadata = database["metadata"]
    if (metadata.get("legacy_project_keys_json", "[]") != "[]"
            or metadata.get("legacy_agent_ids_json", "{}") != "{}"):
        decision["eligible"] = "invalid-instance"
        decision["reason"] = "instance-legacy-metadata-present"
        return decision
    if db_project not in {canonical, PUBLIC_INSTANCE_KEY}:
        if _same_directory(canonical, db_project):
            # The caller used another spelling of the saved directory (for
            # example a symlink target) while the profile was not written yet.
            canonical = db_project
            decision["canonical_project_key"] = canonical
        else:
            decision["eligible"] = "invalid-instance"
            decision["reason"] = "instance-project-key-mismatch"
            return decision
    decision["eligible"] = "resume-incomplete"
    decision["reason"] = "missing-" + "-and-".join(path.replace("/", "-") for path in missing)
    decision["missing"] = missing
    return decision


def _timestamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")


def _initialize_database(mail_db: Path, canonical: str) -> str:
    """Create the canonical project and the instance marker atomically."""
    slug = slugify(canonical)
    connection = sqlite3.connect(str(mail_db), timeout=10.0)
    try:
        connection.isolation_level = None
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("BEGIN IMMEDIATE")
        try:
            # Re-check every business table inside the write transaction: the
            # read-only decision is only a snapshot, and a row that appeared
            # since then must keep this database in project scope.
            tables = {
                row[0] for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")
            }
            if not set(CORE_TABLES) <= tables:
                raise ScopeError("FRESH_SCOPE_DATABASE_CHANGED",
                                 "The Mail database no longer has the expected schema.")
            for name in _business_tables(tables):
                if connection.execute(
                        f"SELECT COUNT(*) FROM {name}").fetchone()[0] != 0:
                    raise ScopeError("FRESH_SCOPE_DATABASE_CHANGED",
                                     "The Mail database gained rows before initialization.")
            if _historical_use(connection, tables):
                raise ScopeError("FRESH_SCOPE_DATABASE_CHANGED",
                                 "The Mail database was already used before initialization.")
            if "namespace_metadata" in tables and connection.execute(
                    "SELECT 1 FROM namespace_metadata WHERE key='scope_mode'").fetchone():
                raise ScopeError("FRESH_SCOPE_DATABASE_CHANGED",
                                 "The Mail database already declares its scope.")
            connection.execute(
                "INSERT INTO projects(slug, human_key, created_at, archived_at) "
                "VALUES (?, ?, ?, NULL)",
                (slug, canonical, _timestamp()))
            connection.execute(NAMESPACE_METADATA_DDL)
            for key, value in (
                ("scope_mode", "instance"),
                ("legacy_project_keys_json", "[]"),
                ("legacy_agent_ids_json", "{}"),
            ):
                connection.execute(
                    "INSERT INTO namespace_metadata(key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (key, value))
            check = [row[0] for row in connection.execute("PRAGMA integrity_check")]
            if check != ["ok"]:
                raise ScopeError("FRESH_SCOPE_INTEGRITY_FAILED",
                                 "The initialized Mail database failed its integrity check.")
            row = connection.execute(
                "SELECT instance_id FROM mail_instances ORDER BY id LIMIT 1").fetchone()
            if not row or not row[0]:
                raise ScopeError("FRESH_SCOPE_INSTANCE_MISSING",
                                 "The Mail database has no instance identifier.")
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
    finally:
        connection.close()
    return str(row[0])


def _atomic_write(path: Path, payload: bytes, mode: int = 0o600) -> None:
    path.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
    parent_info = os.lstat(path.parent)
    if not os.path.isdir(path.parent) or os.path.islink(path.parent):
        raise ScopeError("FRESH_SCOPE_WRITE_UNSAFE", f"Unsafe directory: {path.parent}")
    if parent_info.st_uid != os.getuid():
        raise ScopeError("FRESH_SCOPE_WRITE_UNSAFE", f"Directory is not owned by this user: {path.parent}")
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
        os.chmod(path, mode)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _profile_payload(base: dict, canonical: str, instance_id: str) -> bytes:
    profile = {
        "kind": PROFILE_KIND,
        "management_socket": base.get("management_socket", ""),
        "runtime_dir": base.get("runtime_dir", ""),
        "mcp_url": base.get("mcp_url", ""),
        "mail_env": base.get("mail_env", ""),
        "http_bearer_mode": base.get("http_bearer_mode", "disabled"),
        "scope_mode": "instance",
        "canonical_project_key": canonical,
        "legacy_project_keys": [],
        "expected_server_instance_id": instance_id,
    }
    return (json.dumps(profile, sort_keys=True, separators=(",", ":")) + "\n").encode()


def _ledger_payload(entries: list[dict]) -> bytes:
    value = {
        "schema_version": 1,
        "state": "active",
        "roots": entries,
    }
    # scope_migrate_apply._json_bytes() is the format the attended cutover
    # writes; keep both files byte-compatible so a later plan sees one shape.
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()


def _existing_ledger(path: Path) -> list[dict] | None:
    """Read an existing ledger before initialization rewrites anything."""
    if not _lexists(path):
        return None
    from bin.lib import protected_roots

    try:
        ledger = protected_roots.read_ledger(path)
    except (OSError, ValueError) as exc:
        raise ScopeError("FRESH_SCOPE_LEDGER_INVALID",
                         "The existing protected-folder ledger cannot be preserved safely.") from exc
    return [dict(entry) for entry in ledger["roots"]]


def _merged_ledger(existing: list[dict] | None, desired: list[str]) -> list[dict]:
    entries = [dict(entry) for entry in existing or []]
    known = {entry["path"] for entry in entries}
    for path in desired:
        if path not in known:
            entries.append({"path": path, "shared_id": None})
            known.add(path)
    return entries


def _verify_scope(home: Path, mail_db: Path, *, require_ledger: bool = True) -> dict:
    """Apply the attended cutover's descriptor checks to this installation."""
    from bin.lib import instance_scope, protected_roots
    from bin.lib import scope_migrate

    home = Path(home)
    try:
        database = scope_migrate.inspect_database(Path(mail_db), home, {})
        descriptor = instance_scope.read_scope(home)
        ledger = (protected_roots.read_ledger(home / "protected-roots.json")
                  if require_ledger else None)
    except (OSError, ValueError) as exc:
        raise ScopeError("FRESH_SCOPE_VERIFICATION_FAILED",
                         f"The initialized scope could not be verified: {exc}") from exc
    projects = database.get("projects") or []
    legacy_keys = set(database.get("legacy_project_keys") or [])
    if (database.get("state") != "readable"
            or database.get("namespace_plan") != "already-instance"
            or descriptor is None
            or len(projects) != 1
            or descriptor.mail_instance_id != database.get("instance_id")
            or descriptor.canonical_project_key != projects[0]["human_key"]
            or descriptor.internal_keys != {
                descriptor.canonical_project_key, *legacy_keys}
            or (require_ledger and ledger.get("state") != "active")):
        raise ScopeError("FRESH_SCOPE_VERIFICATION_FAILED",
                         "The initialized Mail scope did not pass its own verification.")
    return database


def verify(home: Path, mail_db: Path) -> dict:
    """Re-read the result with the migration tool's own readers."""
    return _verify_scope(home, mail_db, require_ledger=True)


def verify_install_scope(home: Path | str, mail_db: Path | str) -> dict:
    """Check an existing installation without writing any file."""
    home = Path(home)
    mail_db = Path(mail_db)
    database = _read_database(mail_db)
    if database["state"] == "absent":
        try:
            profile = _read_json_file(home / "connections" / "local.json")
        except ScopeError as exc:
            raise ScopeError("FRESH_SCOPE_INCONSISTENT_INSTANCE",
                             "The connection profile cannot be read while the Mail database is missing.") from exc
        if profile is not None and profile.get("scope_mode", "project") != "project":
            raise ScopeError("FRESH_SCOPE_INCONSISTENT_INSTANCE",
                             "The connection profile is instance scoped but the Mail database is missing.")
        return {"state": "absent", "checked": False}
    if database["state"] != "readable":
        # An unknown or non-SQLite external listener is a normal reuse case
        # when the installation has not adopted instance scope yet. Only a
        # profile that already claims instance scope makes the unreadable
        # database a hard error.
        try:
            profile = _read_json_file(home / "connections" / "local.json")
        except ScopeError as exc:
            raise ScopeError(
                "FRESH_SCOPE_INCONSISTENT_INSTANCE",
                "The unreadable Mail database has an unreadable connection profile.") from exc
        scope = "project" if profile is None else profile.get("scope_mode", "project")
        if scope == "project":
            return {"state": database["state"], "checked": False}
        if scope == "instance":
            raise ScopeError("FRESH_SCOPE_DATABASE_UNREADABLE",
                             f"The Mail database cannot be read safely ({database['state']}).")
        raise ScopeError("FRESH_SCOPE_INCONSISTENT_INSTANCE",
                         "The unreadable Mail database has an unknown connection profile scope.")
    if database["scope_mode"] not in {"project", "instance"}:
        raise ScopeError("FRESH_SCOPE_INCONSISTENT_INSTANCE",
                         "The Mail database has an unknown scope marker.")
    if database["scope_mode"] == "project":
        try:
            profile = _read_json_file(home / "connections" / "local.json")
        except ScopeError as exc:
            raise ScopeError("FRESH_SCOPE_INCONSISTENT_INSTANCE",
                             "The project-scope Mail database has an unreadable connection profile.") from exc
        if profile is not None and profile.get("scope_mode", "project") != "project":
            raise ScopeError("FRESH_SCOPE_INCONSISTENT_INSTANCE",
                             "The project-scope Mail database has an instance connection profile.")
        return {"state": "project", "checked": False}
    verify(home, mail_db)
    return {"state": "instance", "checked": True}


def _same_directory(left: str, right: str) -> bool:
    try:
        return os.path.realpath(left) == os.path.realpath(right)
    except (OSError, RuntimeError):
        return False


def _empty_instance_project_key(mail_db: Path, project_key: str) -> str:
    """Recover the saved key from an interrupted, still-empty instance DB."""
    database = _read_database(mail_db)
    if (database["state"] != "readable"
            or database["scope_mode"] != "instance"
            or database["counts"].get("projects") != 1
            or database.get("used")):
        return project_key
    projects = database.get("projects") or []
    if len(projects) != 1:
        return project_key
    if any(database["counts"].get(name, 0)
           for name in database["business_tables"] if name != "projects"):
        return project_key
    saved = projects[0]["human_key"]
    value = _canonical_key(project_key)
    if _same_directory(value, saved):
        return saved
    raise ScopeError(
        "FRESH_SCOPE_PROJECT_KEY_MISMATCH",
        "The project key points at a different directory than the incomplete Mail instance.")


def align_project_key(home: Path | str, project_key: str,
                      mail_db: Path | str | None = None) -> str:
    """Return the spelling shared by env.sh, the database and the profile.

    An existing instance descriptor is authoritative. A different spelling of
    the same physical directory (for example a symlink and its target) is
    replaced by the recorded canonical spelling. If the profile was never
    written, an interrupted empty instance database still carries the saved
    spelling of the project. A different directory is an error: it would make
    the Bridge resolve outside the active instance.
    """
    home = Path(home)
    descriptor = home / "connections" / "local.json"
    if not _lexists(descriptor):
        if mail_db is None:
            return project_key
        return _empty_instance_project_key(Path(mail_db), project_key)
    try:
        profile = _read_json_file(descriptor)
    except ScopeError:
        return project_key
    if profile is None or profile.get("scope_mode", "project") != "instance":
        return project_key
    value = _canonical_key(project_key)
    canonical = profile.get("canonical_project_key")
    legacy = profile.get("legacy_project_keys", [])
    if (not isinstance(canonical, str) or not canonical
            or not isinstance(legacy, list)
            or not all(isinstance(item, str) for item in legacy)):
        return value
    if value in {canonical, *legacy}:
        return value
    if _same_directory(value, canonical):
        return canonical
    raise ScopeError(
        "FRESH_SCOPE_PROJECT_KEY_MISMATCH",
        "The project key points at a different directory than the active Mail instance.")


def initialize(home: Path | str, mail_db: Path | str, project_key: str = "",
               *, extra_roots: str = "", profile_base: dict | None = None,
               update_mail: bool = False, dry_run: bool = False) -> dict:
    """Inspect, then initialize or resume the fresh instance scope."""
    home = Path(home)
    mail_db = Path(mail_db)
    decision = inspect(mail_db, home, project_key, update_mail=update_mail)
    eligible = decision["eligible"]
    if eligible == "project":
        if decision["reason"] == "database-absent":
            if dry_run:
                # Report a profile that contradicts the missing database even
                # though a dry run creates nothing.
                verify_install_scope(home, mail_db)
                return decision
            raise ScopeError("FRESH_SCOPE_DATABASE_MISSING",
                             "The fresh Mail database does not exist; refusing to create it here.")
        if dry_run and decision["reason"] in {"existing-install-state", "update-mail"}:
            # The installer leaves these installations alone, but a profile
            # that disagrees with the database must fail in a dry run too.
            verify_install_scope(home, mail_db)
        return decision
    if eligible == "already-instance":
        # Reuse is not a waiver: the database and the local state must still
        # satisfy the same descriptor and ledger checks as a fresh cutover.
        verify(home, mail_db)
        return decision
    if eligible == "invalid-instance":
        raise ScopeError(
            "FRESH_SCOPE_INCONSISTENT_INSTANCE",
            f"The Mail database already uses instance scope but its local state cannot be "
            f"repaired safely ({decision['reason']}). No project profile was written.")

    profile_path = home / "connections" / "local.json"
    ledger_path = home / "protected-roots.json"
    if eligible == "resume-incomplete" and _lexists(profile_path):
        # A profile that survived an interruption must already agree with the
        # database before the missing ledger (or anything else) is repaired.
        _verify_scope(home, mail_db, require_ledger=False)
    if dry_run:
        # A dry run validates exactly what the real run would: the desired
        # roots and the existing ledger are read-only, and the database is
        # never opened for writing here or by _existing_ledger().
        _safe_roots(project_key, extra_roots)
        _existing_ledger(ledger_path)
        return decision
    # Resolve the desired roots before any file changes.
    desired_roots = _safe_roots(project_key, extra_roots)

    canonical = decision["canonical_project_key"]
    if eligible == "resume-incomplete":
        canonical = decision["project"] or canonical

    from bin.lib import protected_roots

    instance_id = decision["instance_id"]
    # Hold the ledger lock across validation, the database commit and the
    # merged replacement. A bad ledger must stop the run before the database is
    # rewritten, and a concurrent ``agentstack-protected-roots add`` must not
    # lose its root between the read and the write.
    with protected_roots.writer_lock(ledger_path):
        latest_ledger = _existing_ledger(ledger_path)
        if eligible == "initialize":
            instance_id = _initialize_database(mail_db, decision["canonical_project_key"])
            decision["instance_id"] = instance_id
        if not instance_id:
            raise ScopeError("FRESH_SCOPE_INSTANCE_MISSING",
                             "The Mail database has no instance identifier.")
        _atomic_write(ledger_path,
                      _ledger_payload(_merged_ledger(latest_ledger, desired_roots)))
    if eligible == "initialize" or not _lexists(profile_path):
        _atomic_write(profile_path, _profile_payload(profile_base or {}, canonical, instance_id))

    verify(home, mail_db)
    decision["canonical_project_key"] = canonical
    decision["reason"] = ("initialized-instance-scope" if eligible == "initialize"
                          else "resumed-instance-scope")
    return decision


def _parse(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="fresh_instance_scope",
        description="Initialize a fresh ORRERY Mail database in instance scope.")
    parser.add_argument("--home", required=True)
    parser.add_argument("--mail-db", required=True)
    parser.add_argument("--project-key", default="")
    parser.add_argument("--extra-protected-roots", default="")
    parser.add_argument("--mcp-url", default="")
    parser.add_argument("--mail-env", default="")
    parser.add_argument("--management-socket", default="")
    parser.add_argument("--runtime-dir", default="")
    parser.add_argument("--http-bearer-mode", default="disabled")
    parser.add_argument("--update-mail", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--inspect-only", action="store_true",
                        help="print the read-only eligible action and exit zero")
    parser.add_argument("--verify-only", action="store_true",
                        help="check an existing instance database and local profile only")
    parser.add_argument("--align-project-key", action="store_true",
                        help="print the project-key spelling required by an existing instance profile")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse(argv)
    home = Path(args.home).expanduser()
    mail_db = Path(args.mail_db).expanduser()
    if args.inspect_only:
        # A read-only preview for the installer's own progress message. Any
        # inspection failure is reported as "project" so the caller keeps the
        # conservative wording instead of promising an initialization.
        try:
            print(inspect(mail_db, home, args.project_key,
                          update_mail=args.update_mail)["eligible"])
        except (ScopeError, OSError, sqlite3.Error, ValueError):
            print("project")
        return 0
    if args.align_project_key:
        try:
            print(align_project_key(home, args.project_key, mail_db))
        except ScopeError as exc:
            print(f"{exc.code}: {exc}", file=sys.stderr)
            return 1
        except (OSError, sqlite3.Error, ValueError) as exc:
            print(f"FRESH_SCOPE_UNVERIFIED: {type(exc).__name__}", file=sys.stderr)
            return 1
        return 0
    if args.verify_only:
        try:
            result = verify_install_scope(home, mail_db)
        except ScopeError as exc:
            print(f"{exc.code}: {exc}", file=sys.stderr)
            return 1
        except (OSError, sqlite3.Error, ValueError) as exc:
            print(f"FRESH_SCOPE_UNVERIFIED: {type(exc).__name__}", file=sys.stderr)
            return 1
        if result["checked"]:
            print("fresh-scope: instance database and local profile are consistent")
        else:
            print("fresh-scope: no instance database to verify")
        return 0
    profile_base = {
        "mcp_url": args.mcp_url,
        "mail_env": args.mail_env,
        "management_socket": args.management_socket,
        "runtime_dir": args.runtime_dir,
        "http_bearer_mode": args.http_bearer_mode,
    }
    try:
        decision = initialize(
            home, mail_db, args.project_key, extra_roots=args.extra_protected_roots,
            profile_base=profile_base, update_mail=args.update_mail, dry_run=args.dry_run)
    except ScopeError as exc:
        print(f"{exc.code}: {exc}", file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error, ValueError) as exc:
        print(f"FRESH_SCOPE_UNVERIFIED: {type(exc).__name__}", file=sys.stderr)
        return 1
    prefix = "fresh-scope (dry-run)" if args.dry_run else "fresh-scope"
    if decision["eligible"] == "project":
        if args.dry_run and decision["reason"] == "database-absent":
            print(f"{prefix}: would initialize instance scope for the new Mail database")
        else:
            print(f"{prefix}: keep project scope ({decision['reason']})")
    elif decision["eligible"] == "already-instance":
        print(f"{prefix}: keep the completed instance scope")
    elif decision["eligible"] == "resume-incomplete":
        print(f"{prefix}: resume the interrupted instance scope "
              f"(missing {', '.join(decision['missing'])})")
    elif decision["eligible"] == "initialize":
        verb = "would initialize" if args.dry_run else "initialized"
        print(f"{prefix}: {verb} instance scope for the new Mail database")
    elif decision["eligible"] == "invalid-instance":
        # initialize() raises before returning; keep the branch explicit.
        print(f"FRESH_SCOPE_INCONSISTENT_INSTANCE: {decision['reason']}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
