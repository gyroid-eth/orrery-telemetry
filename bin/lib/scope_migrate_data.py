"""Current-schema Mail/delivery transformation for the isolated PR5b runner."""

from __future__ import annotations

from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import unicodedata
from uuid import NAMESPACE_URL, uuid5

from agentstack_mail import namespace_plan
from agentstack_mail.namespace_plan import AgentRecord, WindowRecord, plan_windows
from agentstack_mail.namespace_state_io import StateMigrationError, tree_manifest
from agentstack_mail.namespace_transform import quoted, same_rows, timestamp
from agentstack_mail.reservation_paths import GLOB_MARKERS, VIRTUAL_PREFIXES, normalize_path, paths_overlap
from agentstack_mail.single_scope import SINGLE_SCOPE_KEY, ScopeError, legacy_attachment_archive_path


from .scope_migrate import plan_scope_agent_names


PROJECT_REFS = {
    "agents": ("project_id",),
    "messages": ("project_id",),
    "file_reservations": ("project_id",),
    "window_identities": ("project_id",),
    "message_summaries": ("project_id",),
    "agent_links": ("a_project_id", "b_project_id"),
    "product_project_links": ("project_id",),
    "project_sibling_suggestions": ("project_a_id", "project_b_id"),
}
DELIVERY_TABLE = "codex_app_delivery_state"
DELIVERY_META = "codex_app_delivery_metadata"
MAIL_META = "namespace_metadata"
ATTACHMENTS = "namespace_attachment_map"


@dataclass(frozen=True)
class ScopeReceipt:
    project_id: int
    mail_instance_id: str
    project_ids: dict[int, int]
    legacy_agent_ids: dict[str, dict[str, int]]
    renamed_agents: dict[int, str]
    window_uuids: dict[int, str]
    delivery_ids: dict[tuple[str, str, int], tuple[str, int, int]]
    removed_rows: dict[str, list[dict]]
    attachment_sha256: dict[str, str]


def _canonical(projects: dict, selected: int | None, as_of: datetime) -> dict:
    if not projects and selected is None:
        return {
            "id": 1, "slug": "orrery-global", "human_key": SINGLE_SCOPE_KEY,
            "created_at": as_of.isoformat(), "archived_at": None,
        }
    if len(projects) == 1 and selected is None:
        return next(iter(projects.values()))
    if type(selected) is not int or selected not in projects or projects[selected]["archived_at"]:
        raise StateMigrationError("CANONICAL_PROJECT_REQUIRED")
    return projects[selected]


def _names(agents: list[dict], projects: dict) -> tuple[dict[int, str], dict[int, str]]:
    original = [
        AgentRecord(row["id"], projects[row["project_id"]]["slug"], row["name"], bool(row["retired_at"]))
        for row in agents
    ]
    try:
        plan, proposals = plan_scope_agent_names(
            namespace_plan, original, {project["slug"]: project_id for project_id, project in projects.items()},
        )
    except namespace_plan.PlanningError as exc:
        raise StateMigrationError("AGENT_NAME_INVALID") from exc
    live = {record.agent_id for record in original if not record.retired}
    if any(live.intersection(group) for group in plan.conflicts):
        raise StateMigrationError("AGENT_NAME_COLLISION")
    if len(proposals) != len(plan.conflicts):
        raise StateMigrationError("AGENT_NAME_COLLISION_UNRESOLVED")
    renames = {agent_id: name for group in proposals.values() for agent_id, name in group.items()}
    return renames, dict(plan.names) | renames


def _windows(windows: list[dict], instance: str, as_of: datetime) -> dict[int, str]:
    groups = defaultdict(list)
    records = []
    for row in windows:
        expired = bool(row["expires_ts"] and timestamp(row["expires_ts"]) <= as_of)
        record = WindowRecord(row["id"], str(row["project_id"]), row["window_uuid"],
                              row["display_name"], expired=expired)
        groups[record.window_uuid].append(record)
        records.append(record)
    choices = {}
    for value, group in groups.items():
        if len(group) < 2:
            continue
        if any(not item.expired for item in group):
            raise StateMigrationError("WINDOW_MAPPING_REQUIRED")
        for record in sorted(group, key=lambda item: item.row_id):
            choices[record.row_id] = uuid5(
                NAMESPACE_URL, f"orrery:{instance}:window:{record.row_id}:{value}",
            ).hex
    plan = plan_windows(records, choices)
    if plan.unresolved:
        raise StateMigrationError("WINDOW_MAPPING_REQUIRED")
    return dict(plan.targets)


def _threads(messages: list[dict], projects: dict, canonical: int) -> dict[tuple[int, str], str]:
    groups = defaultdict(set)
    for row in messages:
        if row["thread_id"]:
            groups[row["thread_id"]].add(row["project_id"])
    targets, owners = {}, set()
    for thread, origins in groups.items():
        for origin in origins:
            target = thread
            if len(origins) > 1 and origin != canonical:
                target = f'{projects[origin]["slug"]}:{thread}'
            if target in owners or len(target) > 128:
                raise StateMigrationError("THREAD_MAPPING_COLLISION")
            owners.add(target)
            targets[origin, thread] = target
    return targets


def _lease_paths(leases: list[dict], projects: dict, fixture_root: Path, as_of: datetime) -> dict:
    active, paths = [], {}
    for row in leases:
        if row["released_ts"] is not None or timestamp(row["expires_ts"]) <= as_of:
            continue
        raw = row["path_pattern"]
        anchor = Path(projects[row["project_id"]]["human_key"])
        if not raw.startswith(VIRTUAL_PREFIXES):
            # Legacy wildmatch strips the leading slash and can interpret or
            # trim the remainder. Only migrate unambiguous literal paths.
            legacy = raw.lstrip("/")
            path = Path(raw)
            if (any(marker in raw for marker in GLOB_MARKERS + "\\")
                    or legacy != legacy.rstrip() or legacy != unicodedata.normalize("NFC", legacy)
                    or any(ord(char) < 32 or ord(char) == 127 for char in raw)
                    or legacy.startswith(("!", "#")) or raw.startswith("//")
                    or "/" not in legacy or path.as_posix() != raw or ".." in path.parts):
                raise StateMigrationError("ACTIVE_RESERVATION_PATTERN_UNSUPPORTED")
            if not path.is_absolute() and (
                not anchor.is_relative_to(fixture_root) or not anchor.is_dir()
                or anchor.resolve() != anchor
            ):
                raise StateMigrationError("LEASE_ANCHOR_UNKNOWN")
            target = (anchor / path).resolve()
            if not target.is_relative_to(fixture_root):
                raise StateMigrationError("LEASE_ANCHOR_UNKNOWN")
            # A nonexistent target can still represent a directory prefix
            # under legacy wildmatch, so preserve the lease by holding cutover.
            try:
                if not target.is_file():
                    raise StateMigrationError("ACTIVE_RESERVATION_PATTERN_UNSUPPORTED")
            except OSError as exc:
                raise StateMigrationError("ACTIVE_RESERVATION_PATTERN_UNSUPPORTED") from exc
        try:
            location = normalize_path(raw, anchor=anchor)
            for previous, path in active:
                if (previous["agent_id"] != row["agent_id"]
                        and (previous["exclusive"] or row["exclusive"]) and paths_overlap(path, location)):
                    raise StateMigrationError("ABSOLUTE_LEASE_COLLISION")
        except ValueError as exc:
            if isinstance(exc, StateMigrationError):
                raise
            raise StateMigrationError("LEASE_ANCHOR_UNKNOWN") from exc
        paths[row["id"]] = location.value
        active.append((row, location))
    return paths


def _aliases(projects: dict, agents: list[dict]) -> tuple[dict[str, int], dict[str, dict[str, int]]]:
    by_project = defaultdict(dict)
    for row in agents:
        names = by_project[row["project_id"]]
        key = row["name"].lower()
        if key in names:
            raise StateMigrationError("LEGACY_AGENT_ALIAS_COLLISION")
        names[key] = row["id"]
    aliases = {}
    for project_id, project in projects.items():
        for key in (project["human_key"], project["slug"]):
            if (not key or key != key.strip() or key == SINGLE_SCOPE_KEY
                    or aliases.get(key, project_id) != project_id):
                raise StateMigrationError("LEGACY_PROJECT_ALIAS_COLLISION")
            aliases[key] = project_id
    return aliases, {alias: dict(by_project[project_id]) for alias, project_id in aliases.items()}


def _delivery(rows: list[dict], mail: dict, aliases: dict, names: dict, canonical: dict,
              instance: str, merge: bool) -> tuple[list[dict], dict]:
    agents = {(row["project_id"], row["name"]): row["id"] for row in mail["agents"]}
    recipients = {(row["message_id"], row["agent_id"]) for row in mail["message_recipients"]}
    transformed, stable, keys = [], {}, set()
    for row in rows:
        project, old_name, message = row["project_key"], row["agent_name"], row["message_id"]
        agent = agents.get((aliases.get(project), old_name))
        if agent is None or (message, agent) not in recipients:
            raise StateMigrationError("DELIVERY_IDENTITY_MISMATCH")
        if not merge and project != canonical["human_key"]:
            raise StateMigrationError("DELIVERY_PROJECT_KEY_MISMATCH")
        new_name = names.get(agent, old_name)
        key = (canonical["human_key"], new_name, message)
        if key in keys:
            raise StateMigrationError("DELIVERY_MAPPING_COLLISION")
        keys.add(key)
        stable[project, old_name, message] = instance, agent, message
        transformed.append(dict(row, project_key=canonical["human_key"], agent_name=new_name))
    return transformed, stable


def _attachment_rows(messages: list[dict], projects: dict, archive: Path | None) -> list[dict]:
    result = {}
    files = tree_manifest(archive) if archive is not None else {}
    for message in messages:
        for item in json.loads(message["attachments"]):
            for field in ("path", "original_path"):
                path = item.get(field)
                if path is None:
                    continue
                slug = projects[message["project_id"]]["slug"]
                if not isinstance(path, str) or Path(slug).name != slug:
                    raise StateMigrationError("ATTACHMENT_PATH_INVALID")
                relative = path if path.startswith(f"projects/{slug}/") else f"projects/{slug}/{path}"
                try:
                    legacy_attachment_archive_path(path, f"archive/{relative}")
                except ScopeError as exc:
                    raise StateMigrationError("ATTACHMENT_PATH_INVALID") from exc
                if relative not in files:
                    raise StateMigrationError("ATTACHMENT_MISSING")
                result[message["id"], path] = {
                    "message_id": message["id"], "legacy_path": path,
                    "path": f"archive/{relative}", "sha256": files[relative]["sha256"],
                }
    return list(result.values())


def _merge_mail(original: dict, projects: dict, canonical: int, names: dict, windows: dict,
                leases: dict) -> tuple[dict, dict[str, list[dict]]]:
    expected = {table: [dict(row) for row in rows] for table, rows in original.items()}
    threads = _threads(original["messages"], projects, canonical)
    agent_names = {(row["project_id"], row["name"]): names[row["id"]] for row in original["agents"]}
    for row in expected["agents"]:
        row["name"] = names[row["id"]]
    for row in expected["window_identities"]:
        row["window_uuid"] = windows[row["id"]]
        row["display_name"] = agent_names.get((row["project_id"], row["display_name"]), row["display_name"])
    for row in expected["messages"]:
        row["thread_id"] = threads.get((row["project_id"], row["thread_id"]), row["thread_id"])
    for row in expected.get("message_summaries", []):
        labels = json.loads(row["source_thread_ids"])
        mapped = [threads.get((row["project_id"], label), label) for label in labels]
        if mapped != labels:
            row["source_thread_ids"] = json.dumps(mapped)
    for row in expected["file_reservations"]:
        row["path_pattern"] = leases.get(row["id"], row["path_pattern"])

    removed = {"projects": [row for row in original["projects"] if row["id"] != canonical]}
    expected["projects"] = [projects[canonical]]
    if "project_sibling_suggestions" in expected:
        removed["project_sibling_suggestions"] = original["project_sibling_suggestions"]
        expected["project_sibling_suggestions"] = []
    if "product_project_links" in expected:
        links, duplicate = {}, []
        for row in sorted(expected["product_project_links"],
                          key=lambda item: (item["project_id"] != canonical, item["id"])):
            if row["product_id"] in links:
                duplicate.append(row)
            else:
                links[row["product_id"]] = row
        removed["product_project_links"] = duplicate
        expected["product_project_links"] = list(links.values())
    for table, columns in PROJECT_REFS.items():
        for row in expected.get(table, []):
            row.update(dict.fromkeys(columns, canonical))
    return expected, removed


def _inventory(db: sqlite3.Connection, schema: str) -> dict[str, list[dict]]:
    names = db.execute(
        f"SELECT name FROM {schema}.sqlite_master WHERE type='table' "
        "AND name NOT LIKE 'sqlite_%' AND name NOT LIKE 'fts_messages%' ORDER BY name"
    )
    return {name: _rows(db, schema, name) for (name,) in names}


def _rows(db: sqlite3.Connection, schema: str, table: str) -> list[dict]:
    return [dict(row) for row in db.execute(f"SELECT * FROM {schema}.{quoted(table)}")]


def _schema(db: sqlite3.Connection, schema: str) -> dict:
    return {
        (row["type"], row["name"]): (row["tbl_name"], row["sql"])
        for row in db.execute(f"SELECT type,name,tbl_name,sql FROM {schema}.sqlite_master")
    }


def _check_project_refs(db: sqlite3.Connection, tables: dict) -> None:
    for table in tables:
        refs = {row["from"] for row in db.execute(f"PRAGMA main.foreign_key_list({quoted(table)})")
                if row["table"] == "projects"}
        if refs != set(PROJECT_REFS.get(table, ())):
            raise StateMigrationError("UNSUPPORTED_PROJECT_FOREIGN_KEY")


def _insert(db: sqlite3.Connection, schema: str, table: str, row: dict) -> None:
    columns = ",".join(map(quoted, row))
    placeholders = ",".join("?" for _ in row)
    db.execute(f"INSERT INTO {schema}.{quoted(table)} ({columns}) VALUES ({placeholders})",
               tuple(row.values()))


def _apply_mail(db: sqlite3.Connection, original: dict, expected: dict) -> None:
    for table in (*PROJECT_REFS, "projects"):
        before = {row["id"]: row for row in original.get(table, [])}
        after = {row["id"]: row for row in expected.get(table, [])}
        # Delete duplicate links and self-pairs before changing their project keys.
        for key in before.keys() - after.keys():
            db.execute(f"DELETE FROM {quoted(table)} WHERE id=?", (key,))
        retained = before.keys() & after.keys()
        if table == "agents":
            # A retired rename appends a suffix. Move the holder of a longer
            # name first so a shorter name can acquire it under SQLite UNIQUE.
            retained = sorted(retained, key=lambda key: len(before[key]["name"]), reverse=True)
        for key in retained:
            changes = {column: value for column, value in after[key].items()
                       if value != before[key][column]}
            if changes:
                assignments = ",".join(f"{quoted(column)}=?" for column in changes)
                db.execute(f"UPDATE {quoted(table)} SET {assignments} WHERE id=?",
                           (*changes.values(), key))
        for key in after.keys() - before.keys():
            _insert(db, "main", table, after[key])


def _apply_delivery(db: sqlite3.Connection, original: list[dict], expected: list[dict]) -> None:
    changed = [(old, new) for old, new in zip(original, expected, strict=True) if old != new]
    for old, _ in changed:
        db.execute(f"DELETE FROM delivery.{DELIVERY_TABLE} "
                   "WHERE project_key=? AND agent_name=? AND message_id=?",
                   (old["project_key"], old["agent_name"], old["message_id"]))
    for _, new in changed:
        _insert(db, "delivery", DELIVERY_TABLE, new)


def _checked(db: sqlite3.Connection, schema: str) -> None:
    if (db.execute(f"PRAGMA {schema}.quick_check").fetchall()[0][0] != "ok"
            or db.execute(f"PRAGMA {schema}.foreign_key_check").fetchone() is not None):
        raise StateMigrationError("DATABASE_INTEGRITY_CHECK_FAILED")


def _check_fts(db: sqlite3.Connection, expected: list[dict]) -> None:
    try:
        db.execute("INSERT INTO fts_messages(fts_messages) VALUES('integrity-check')")
        indexed = [tuple(row) for row in db.execute("SELECT rowid,message_id,subject,body FROM fts_messages")]
    except sqlite3.DatabaseError as exc:
        raise StateMigrationError("FTS_INTEGRITY_CHECK_FAILED") from exc
    actual = [(row["id"], row["id"], row["subject"], row["body_md"]) for row in expected]
    if sorted(indexed) != sorted(actual):
        raise StateMigrationError("FTS_ROWS_MISMATCH")


def _verify(db: sqlite3.Connection, schema: str, original_schema: dict, expected: dict) -> None:
    current_schema = _schema(db, schema)
    if any(current_schema.get(key) != value for key, value in original_schema.items()):
        raise StateMigrationError("EXISTING_SCHEMA_CHANGED")
    _checked(db, schema)
    current = _inventory(db, schema)
    if current.keys() != expected.keys() or any(
        not same_rows(current[table], rows) for table, rows in expected.items()
    ):
        raise StateMigrationError("MIGRATED_ROWS_MISMATCH")


def _metadata(db: sqlite3.Connection, schema: str, table: str, original: dict, values: dict) -> list[dict]:
    db.execute(f"CREATE TABLE IF NOT EXISTS {schema}.{quoted(table)} "
               "(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    expected = {row["key"]: row["value"] for row in original.get(table, [])}
    expected.update(values)
    db.executemany(f"INSERT INTO {schema}.{quoted(table)} VALUES (?,?) "
                   "ON CONFLICT(key) DO UPDATE SET value=excluded.value", values.items())
    return [{"key": key, "value": value} for key, value in expected.items()]


def _transform(db: sqlite3.Connection, root: Path, archive: Path | None, canonical_id: int | None,
               as_of: datetime) -> ScopeReceipt:
    tables, delivery = _inventory(db, "main"), _inventory(db, "delivery")
    mail_schema, delivery_schema = _schema(db, "main"), _schema(db, "delivery")
    required = {"projects", "mail_instances", "agents", "messages", "message_recipients",
                "window_identities", "file_reservations"}
    if not required <= tables.keys() or DELIVERY_TABLE not in delivery:
        raise StateMigrationError("UNSUPPORTED_CURRENT_SCHEMA")
    _check_project_refs(db, tables)
    instance_rows = tables["mail_instances"]
    if len(instance_rows) != 1 or not instance_rows[0]["instance_id"]:
        raise StateMigrationError("MAIL_INSTANCE_REQUIRED")
    instance = instance_rows[0]["instance_id"]
    mode = {row["key"]: row["value"] for row in tables.get(MAIL_META, [])}.get("scope_mode", "project")
    if mode != "project" or ATTACHMENTS in tables:
        raise StateMigrationError("SOURCE_SCOPE_INCOMPATIBLE")
    old_delivery_meta = {row["key"]: row["value"] for row in delivery.get(DELIVERY_META, [])}
    if old_delivery_meta.get("expected_mail_instance_id", instance) != instance:
        raise StateMigrationError("DELIVERY_MAIL_INSTANCE_MISMATCH")
    _checked(db, "main")
    _checked(db, "delivery")
    _check_fts(db, tables["messages"])

    projects = {row["id"]: row for row in tables["projects"]}
    canonical = _canonical(projects, canonical_id, as_of)
    aliases, legacy_agents = _aliases(projects, tables["agents"])
    merge = len(projects) > 1
    attachments = _attachment_rows(tables["messages"], projects, archive)
    renames, names, windows, removed = {}, {}, {}, {}
    leases = _lease_paths(tables["file_reservations"], projects, root, as_of)
    if merge:
        renames, names = _names(tables["agents"], projects)
        windows = _windows(tables["window_identities"], instance, as_of)
        expected, removed = _merge_mail(tables, projects, canonical["id"], names, windows, leases)
    else:
        expected = dict(tables, projects=[canonical], file_reservations=[
            dict(row, path_pattern=leases.get(row["id"], row["path_pattern"]))
            for row in tables["file_reservations"]
        ])
        legacy_agents = {}
    expected_delivery, stable_ids = _delivery(
        delivery[DELIVERY_TABLE], tables, aliases, names, canonical, instance, merge,
    )

    _apply_mail(db, tables, expected)
    _apply_delivery(db, delivery[DELIVERY_TABLE], expected_delivery)
    expected[MAIL_META] = _metadata(db, "main", MAIL_META, tables, {
        "scope_mode": "instance",
        "legacy_project_keys_json": json.dumps(sorted(legacy_agents)),
        "legacy_agent_ids_json": json.dumps(legacy_agents, sort_keys=True),
    })
    delivery[DELIVERY_META] = _metadata(db, "delivery", DELIVERY_META, delivery, {
        "expected_mail_instance_id": instance,
    })
    delivery[DELIVERY_TABLE] = expected_delivery
    if merge:
        db.execute(f"CREATE TABLE {ATTACHMENTS} (message_id INTEGER NOT NULL REFERENCES messages(id),"
                   "legacy_path TEXT NOT NULL, path TEXT NOT NULL, sha256 TEXT NOT NULL,"
                   "PRIMARY KEY(message_id, legacy_path))")
        for row in attachments:
            _insert(db, "main", ATTACHMENTS, row)
        expected[ATTACHMENTS] = attachments

    _verify(db, "main", mail_schema, expected)
    _verify(db, "delivery", delivery_schema, delivery)
    _check_fts(db, expected["messages"])
    if not same_rows(attachments, _attachment_rows(tables["messages"], projects, archive)):
        raise StateMigrationError("ATTACHMENT_CONTENT_CHANGED")
    return ScopeReceipt(canonical["id"], instance, dict.fromkeys(projects, canonical["id"]),
                        legacy_agents, renames, windows, stable_ids, removed,
                        {row["path"].removeprefix("archive/"): row["sha256"] for row in attachments})


def transform_working_pair(mail: Path, delivery: Path, root: Path, archive: Path | None,
                           canonical_id: int | None, as_of: datetime) -> ScopeReceipt:
    if as_of.utcoffset() is None:
        raise ValueError("The fixture migration time must include a timezone")
    with closing(sqlite3.connect(mail, timeout=0)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("ATTACH DATABASE ? AS delivery", (str(delivery),))
        # SQLite uses a super-journal for an atomic commit across two attached files
        # when both use rollback journaling and the main DB is file-backed.
        for schema in ("main", "delivery"):
            if db.execute(f"PRAGMA {schema}.journal_mode=DELETE").fetchone()[0] != "delete":
                raise StateMigrationError("WORKING_COPY_JOURNAL_MODE")
            db.execute(f"PRAGMA {schema}.synchronous=FULL")
        db.execute("BEGIN IMMEDIATE")
        with db:
            return _transform(db, root, archive, canonical_id, as_of.astimezone(timezone.utc))
