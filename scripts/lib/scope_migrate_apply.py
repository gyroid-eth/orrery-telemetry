"""Attended offline publication and recovery of a converted Mail database."""

from contextlib import ExitStack, contextmanager
import errno
from datetime import datetime, timezone
import fcntl
from hashlib import file_digest
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import stat
import sys
import tempfile

from agentstack_mail.namespace_state_io import StateMigrationError, connection

from bin.lib import instance_scope, protected_roots
from bin.lib import scope_migrate as preflight
from bin.lib import scope_migrate_checks as checks
from bin.lib.scope_migrate_data import transform_working_pair
from bin.lib.scope_migrate_signals import has_generation_bound_leases


CutoverError = checks.CutoverError

BACKUPS = checks.BACKUPS
SIDECARS = checks.SIDECARS
DATABASES = checks.DATABASES
CORE_FILES = {"mail.sqlite3", "mail.sqlite3-wal", "mail.sqlite3-shm", "env.sh",
              "install-state.json", "local.json", "protected-roots.json",
              "mail-service.env", "mail-deployment.json"}
BRIDGE_FILES = {"delivery.sqlite3", "delivery.sqlite3-wal", "delivery.sqlite3-shm",
                "bridge-state.json", "bridge.env.sh"}
# SQLite Unix VFS lock ranges. Lock the traditional pending/reserved/shared
# region and each WAL coordination byte without asking SQLite to open a source.
LOCK_RANGES = {"database": (0x40000000, 512), "shm": (120, 8)}
PHASES = {"publishing", "committed", "rolled-back"}

# Read-only static helpers live in one stdlib-only module so the plan and the
# offline apply cannot drift apart. The private names stay as aliases because
# the apply path's tests and recovery journal refer to them.
_physical = checks.physical
_directory = checks.directory
_read_record = checks.read_record
_may_be_absent = checks.may_be_absent
_file_path = checks.file_path
_endpoint = checks.endpoint
_source_paths = checks.source_paths
_validate_sources = checks.validate_sources
_installation_sources = checks.installation_sources
_check_signals = checks.check_signals


def _fsync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def _installation_lock(home):
    _directory(home)
    fd = os.open(home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise CutoverError("CUTOVER_IN_PROGRESS") from None
        yield
    finally:
        os.close(fd)


@contextmanager
def _regular(path, *, write=False):
    with checks.regular(path, write=write) as pair:
        yield pair


def _fingerprint(stream, info, path):
    stream.seek(0)
    digest = file_digest(stream, "sha256").hexdigest()
    revision = path.stat()
    if any(getattr(info, field) != getattr(revision, field) for field in (
            "st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")):
        raise CutoverError("CUTOVER_SOURCE_CHANGED")
    return {"sha256": digest, "mode": stat.S_IMODE(info.st_mode)}


def _snapshot(path, copy=None, *, locked=None):
    try:
        if locked is not None:
            stream = locked.stream_at(path)
            if stream is not None:
                return _fingerprint(stream, os.fstat(stream.fileno()), path)
        with _regular(path) as (source, info):
            if copy is not None:
                fd = os.open(copy, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as target:
                    shutil.copyfileobj(source, target)
                    target.flush()
                    os.fsync(target.fileno())
            return _fingerprint(source, info, path)
    except FileNotFoundError:
        if os.path.lexists(path) or copy is not None and copy.exists():
            raise
        return None


def _write(path, *, source=None, payload=None, mode=0o600, pending=None,
           locked=None, region=None):
    if pending is None:
        fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        pending = Path(temporary)
    else:
        fd = os.open(pending, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with ExitStack() as temporary:
            target = temporary.enter_context(os.fdopen(fd, "w+b"))
            if region is not None:
                # POSIX record locks disappear when this process closes any
                # descriptor for the inode, so transfer ownership before rename.
                locked.hold(target, region)
                locked.stack.enter_context(temporary.pop_all())
            if source is None:
                target.write(payload)
            else:
                with _regular(source) as (original, _):
                    shutil.copyfileobj(original, target)
            target.flush()
            os.fchmod(target.fileno(), mode)
            os.fsync(target.fileno())
        os.replace(pending, path)
        _fsync_directory(path.parent)
    finally:
        pending.unlink(missing_ok=True)


def _json_bytes(value):
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()


def _manifest(backup, record):
    _write(backup / "manifest.json", payload=_json_bytes(record))


def _read_record(path):
    return checks.read_record(path)


def _may_be_absent(name):
    return checks.may_be_absent(name)


def _lock_region(name):
    if name in DATABASES:
        return "database"
    if name.endswith("-shm"):
        return "shm"
    return None


def _snapshot_record_valid(item):
    return (
        isinstance(item, dict) and set(item) == {"mode", "sha256"}
        and isinstance(item["sha256"], str) and len(item["sha256"]) == 64
        and all(char in "0123456789abcdef" for char in item["sha256"])
        and type(item["mode"]) is int and 0 <= item["mode"] <= 0o7777
        and item["mode"] & 0o022 == 0
    )


def _validate_manifest(home, record):
    files = record.get("files")
    if (type(record.get("schema_version")) is not int or record["schema_version"] != 1
            or record.get("home") != str(home)
            or not isinstance(record.get("phase"), str) or record["phase"] not in PHASES
            or not isinstance(files, dict) or files.keys() not in (CORE_FILES, CORE_FILES | BRIDGE_FILES)):
        raise CutoverError("CUTOVER_MANIFEST_INVALID")
    for name, item in files.items():
        if (not isinstance(item, dict) or set(item) != {"path", "original", "candidate"}
                or not isinstance(item["path"], str) or not Path(item["path"]).is_absolute()):
            raise CutoverError("CUTOVER_MANIFEST_INVALID")
        original, candidate = item["original"], item["candidate"]
        if not (_snapshot_record_valid(original) or original is None and _may_be_absent(name)):
            raise CutoverError("CUTOVER_MANIFEST_INVALID")
        if name == "delivery.sqlite3" and original is None:
            valid_candidate = candidate is None
        elif name in DATABASES or name in {"local.json", "protected-roots.json"}:
            valid_candidate = _snapshot_record_valid(candidate)
        elif name.endswith(SIDECARS):
            valid_candidate = candidate is None
        else:
            valid_candidate = candidate == original
        if not valid_candidate:
            raise CutoverError("CUTOVER_MANIFEST_INVALID")


def _backup_records(home):
    parent = home / BACKUPS
    if not os.path.lexists(parent):
        return {}
    _directory(parent, private=True)
    records = {}
    for backup in parent.glob("run-*"):
        _directory(backup, private=True)
        if os.path.lexists(backup / "manifest.json"):
            record = _read_record(backup / "manifest.json")
            _validate_manifest(home, record)
            records[backup] = record
    return records


def _endpoint(plan):
    return checks.endpoint(plan)


def _check_endpoint_stopped(plan):
    url = _endpoint(plan)
    hosts = ("127.0.0.1", "::1") if url.hostname == "localhost" else (url.hostname,)
    for host in hosts:
        family = socket.AF_INET6 if host == "::1" else socket.AF_INET
        try:
            with socket.socket(family, socket.SOCK_STREAM) as probe:
                probe.settimeout(0.4)
                probe.connect((host, url.port))
        except OSError as error:
            if error.errno == errno.ECONNREFUSED or (
                    family == socket.AF_INET6
                    and error.errno in {errno.EAFNOSUPPORT, errno.EADDRNOTAVAIL}):
                continue
            raise CutoverError("CUTOVER_ENDPOINT_UNVERIFIED") from error
        raise CutoverError("PLAN_BLOCKED (ACTIVE_WRITER)")


def _source_paths(home, plan, state, *, project_keys=None):
    return checks.source_paths(home, plan, state, project_keys=project_keys)


def _validate_sources(paths):
    return checks.validate_sources(paths)


def _installation_sources(home, plan=None):
    return checks.installation_sources(home, plan)


class SQLiteLocks:
    def __init__(self, stack):
        self.stack = stack
        self.streams = {}

    def hold(self, stream, region):
        fd = stream.fileno()
        start, length = LOCK_RANGES[region]
        try:
            fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB, length, start)
        except OSError as error:
            raise CutoverError("CUTOVER_SQLITE_BUSY_OR_UNVERIFIED") from error
        info = os.fstat(fd)
        self.streams[info.st_dev, info.st_ino] = stream

    def stream_at(self, path):
        info = _physical(path).stat()
        return self.streams.get((info.st_dev, info.st_ino))


@contextmanager
def _database_locks(paths):
    with ExitStack() as stack:
        locked = SQLiteLocks(stack)
        for name, path in paths.items():
            region = _lock_region(name)
            if region == "database":
                if os.path.lexists(str(path) + "-journal"):
                    raise CutoverError("CUTOVER_SQLITE_JOURNAL_PRESENT")
            if region is None:
                continue
            try:
                stream, _ = stack.enter_context(_regular(path, write=True))
                locked.hold(stream, region)
            except FileNotFoundError:
                if region != "shm" and name != "delivery.sqlite3":
                    raise
            except OSError as error:
                raise CutoverError("CUTOVER_SQLITE_BUSY_OR_UNVERIFIED") from error
        yield locked


def _check_signals(signals):
    return checks.check_signals(signals)


def _verify_originals(backup, files):
    for name, item in files.items():
        original = item["original"]
        saved = _snapshot(backup / name)
        expected = {"sha256": original["sha256"], "mode": 0o600} if original else None
        if saved != expected:
            raise CutoverError("CUTOVER_BACKUP_HASH_MISMATCH")


def _verify_current(files, *, staged=False, mixed=False, locked=None, restoring=False):
    for name, item in files.items():
        allowed = [item["candidate"]] if staged else [item["original"]]
        if mixed:
            allowed.append(item["candidate"])
        current = _snapshot(Path(item["path"]), locked=locked)
        if (restoring and name == "delivery.sqlite3"
                and item["original"] is None and item["candidate"] is None):
            # Recovery restores absence even if a delivery DB appeared later.
            # The snapshot still verifies that any stray file is safe to remove.
            continue
        if current not in allowed:
            raise CutoverError("CUTOVER_SOURCE_CHANGED")


def _phase(backup, record, phase):
    _manifest(backup, {**record, "phase": phase})


def _pending(path, backup):
    return path.with_name(f".{path.name}.{backup.name}.pending")


def _restore(backup, record, locked, signals):
    files = record["files"]
    _check_signals(signals)
    _verify_originals(backup, files)
    _verify_current(files, mixed=True, locked=locked, restoring=True)
    for name in sorted(files, key=lambda name: (not name.startswith(tuple(DATABASES)), name)):
        item = files[name]
        path = _file_path(item["path"])
        original = item["original"]
        pending = _pending(path, backup)
        if os.path.lexists(pending):
            _snapshot(pending)
            pending.unlink()
            _fsync_directory(path.parent)
        if _snapshot(path, locked=locked) == original:
            continue
        if original is None:
            path.unlink()
            _fsync_directory(path.parent)
        else:
            _write(path, source=backup / name, mode=original["mode"], pending=pending,
                   locked=locked, region=_lock_region(name))
    _verify_current(files, locked=locked)
    _phase(backup, record, "rolled-back")


def _copy_database(backup, stage, name):
    target = stage / name
    shutil.copyfile(backup / name, target)
    if (backup / (name + "-wal")).exists():
        shutil.copyfile(backup / (name + "-wal"), stage / (name + "-wal"))
    return target


def _stage(home, backup, stage, plan, files, archive, canonical_id):
    mail = _copy_database(backup, stage, "mail.sqlite3")
    has_delivery = "delivery.sqlite3" in files and files["delivery.sqlite3"]["original"] is not None
    if has_delivery:
        delivery = _copy_database(backup, stage, "delivery.sqlite3")
        if has_generation_bound_leases(delivery):
            raise CutoverError("CUTOVER_DELIVERY_LEASES_PENDING")
    else:
        # The shared converter always attaches a delivery participant. A
        # missing delivery DB uses an empty, disposable participant.
        delivery = stage / "unused-delivery.sqlite3"
        with connection(delivery, write=True) as db:
            db.execute("CREATE TABLE codex_app_delivery_state "
                       "(project_key TEXT, agent_name TEXT, message_id INTEGER)")
    receipt = transform_working_pair(mail, delivery, home, archive, canonical_id, datetime.now(timezone.utc))
    projects = {project["id"]: project["human_key"] for project in plan["database"]["projects"]}
    canonical = projects[receipt.project_id]
    aliases = sorted(receipt.legacy_agent_ids.keys() - {canonical})
    settings = preflight.read_settings(home)
    _, old_key = settings["AGENTSTACK_PROJECT_KEY"]
    if old_key not in {canonical, *aliases} or not Path(canonical).is_absolute():
        raise CutoverError("CUTOVER_PROJECT_KEY_MISMATCH")

    # Preserve the enrollment connection and any operator fields. The DB scope
    # marker and these descriptor fields are the runtime switches.
    descriptor = _read_record(backup / "local.json")
    if (descriptor.get("kind") != "orrery-mail-connection-v1"
            or descriptor.get("scope_mode", "project") != "project"
            or descriptor.get("mail_env") != files["mail-service.env"]["path"]
            or descriptor.get("mcp_url") != plan["mail"]["mcp_url"]
            or descriptor.get("expected_server_instance_id", receipt.mail_instance_id) != receipt.mail_instance_id):
        raise CutoverError("CUTOVER_DESCRIPTOR_MISMATCH")
    descriptor.update(scope_mode="instance", canonical_project_key=canonical, legacy_project_keys=aliases,
                      expected_server_instance_id=receipt.mail_instance_id)
    keep = plan["protected"]["keep"]
    if any(not protected_roots.valid_physical_path(path) or str(Path(path).resolve()) != path for path in keep):
        raise CutoverError("CUTOVER_PROTECTED_PATH_INVALID")
    roots = {"schema_version": 1, "state": "active",
             "roots": [{"path": path, "shared_id": None} for path in keep]}
    stage.joinpath("connections").mkdir(mode=0o700)
    _write(stage / "connections/local.json", payload=_json_bytes(descriptor))
    _write(stage / "protected-roots.json", payload=_json_bytes(roots))
    _verify_scope(stage, mail, plan, planner_home=home)
    candidates = {"mail.sqlite3": mail}
    if has_delivery:
        candidates["delivery.sqlite3"] = delivery
    candidates.update({"local.json": stage / "connections/local.json",
                       "protected-roots.json": stage / "protected-roots.json"})
    for name, candidate in candidates.items():
        snapshot = _snapshot(candidate)
        if name.endswith(".sqlite3"):
            snapshot["mode"] = files[name]["original"]["mode"]
        files[name]["candidate"] = snapshot
    for name in files.keys() - candidates.keys():
        if name.endswith(SIDECARS):
            files[name]["candidate"] = None
    return candidates


def _verify_scope(home, mail, plan, *, planner_home=None):
    database = preflight.inspect_database(mail, planner_home or home, {})
    descriptor = instance_scope.read_scope(home)
    ledger = protected_roots.read_ledger(home / "protected-roots.json")
    if (database["namespace_plan"] != "already-instance" or descriptor is None
            or descriptor.mail_instance_id != database["instance_id"]
            or descriptor.canonical_project_key != database["projects"][0]["human_key"]
            or descriptor.internal_keys != {
                descriptor.canonical_project_key, *database["legacy_project_keys"]}
            or ledger["state"] != "active"
            or (plan is not None and ([entry["path"] for entry in ledger["roots"]] != plan["protected"]["keep"]
                    or not {p["human_key"] for p in plan["database"]["projects"]} <= descriptor.internal_keys))):
        raise CutoverError("CUTOVER_VERIFICATION_FAILED")


def _publish(backup, files, candidates, locked):
    # Remove sidecars while they still refer to the old database. The staged
    # databases already include committed WAL frames and use DELETE journaling.
    for name, item in files.items():
        if name.endswith(SIDECARS) and item["original"] is not None:
            path = Path(item["path"])
            path.unlink()
            _fsync_directory(path.parent)
    for name, source in candidates.items():
        item = files[name]
        path = Path(item["path"])
        _write(path, source=source, mode=item["candidate"]["mode"], pending=_pending(path, backup),
               locked=locked, region=_lock_region(name))


def _offline_plan(home, keep_legacy=False, tmux_base=None):
    return preflight.build_plan(home, mail_mode="auto", keep_legacy=keep_legacy,
                                offline=True, tmux_base=tmux_base)


def _admit(plan):
    decision = preflight.cutover_admission(plan, offline=True)
    if decision["result"] != "ready":
        reasons = ", ".join(sorted({item["code"] for item in plan["reasons"]}))
        raise CutoverError(f"{decision['reason']}" + (f" ({reasons})" if reasons else ""))


def rehearse(home, keep_legacy=False, canonical_id=None, tmux_base=None):
    """Stage disposable copies through the same path as apply; never write live files."""
    paths, archive, signals = _installation_sources(home)
    _validate_sources(paths)
    plan = _offline_plan(home, keep_legacy, tmux_base)
    if "ACTIVE_RESERVATIONS" in {item["code"] for item in plan["reasons"]}:
        raise CutoverError("PLAN_BLOCKED (ACTIVE_RESERVATIONS)")
    parent = home / BACKUPS
    if os.path.lexists(parent):
        _directory(parent, private=True)
    _check_signals(signals)
    eligible = plan["database"]["canonical_project_ids"]
    if canonical_id is None and len(plan["database"]["projects"]) == 1:
        canonical_id = eligible[0]
    if canonical_id not in eligible:
        raise CutoverError("CANONICAL_PROJECT_REQUIRED")
    with tempfile.TemporaryDirectory(prefix="rehearse-") as temporary:
        backup = Path(temporary).resolve()
        stage = backup / "stage"
        stage.mkdir(mode=0o700)
        files = {}
        for name, path in paths.items():
            original = _snapshot(path, backup / name)
            if original is None and not _may_be_absent(name):
                raise CutoverError("CUTOVER_REQUIRED_FILE_MISSING")
            files[name] = {"path": str(path), "original": original, "candidate": original}
        _verify_originals(backup, files)
        _stage(home, backup, stage, plan, files, archive, canonical_id)
    return "CUTOVER_REHEARSED"


def apply(home, keep_legacy=False, canonical_id=None, tmux_base=None):
    with _installation_lock(home):
        records = _backup_records(home)
        for backup, record in records.items():
            if record["phase"] == "publishing":
                raise CutoverError(f"CUTOVER_RECOVERY_REQUIRED ({backup})")
        paths, archive, signals = _installation_sources(home)
        _validate_sources(paths)
        # An already-migrated install can verify its no-op while services are
        # running. The preflight reads a disposable copy in both cases.
        plan = preflight.build_plan(home, mail_mode="auto", tmux_base=tmux_base)
        if preflight.cutover_admission(plan)["reason"] == "ALREADY_INSTANCE":
            _verify_scope(home, Path(plan["database"]["path"]), None)
            return "ALREADY_INSTANCE"
        plan = _offline_plan(home, keep_legacy, tmux_base)
        _admit(plan)
        eligible = plan["database"]["canonical_project_ids"]
        if canonical_id is None and len(plan["database"]["projects"]) == 1 and eligible:
            canonical_id = eligible[0]
        if canonical_id not in eligible:
            raise CutoverError("CANONICAL_PROJECT_REQUIRED")
        _check_endpoint_stopped(plan)
        if _installation_sources(home, plan) != (paths, archive, signals):
            raise CutoverError("CUTOVER_PLAN_CHANGED")
        _check_signals(signals)
        # Detect unregistered local SQLite writers before creating backups.
        _validate_sources(paths)
        with _database_locks(paths):
            pass
        parent = home / BACKUPS
        parent.mkdir(mode=0o700, exist_ok=True)
        _directory(parent, private=True)
        _fsync_directory(home)
        backup = Path(tempfile.mkdtemp(prefix="run-", dir=parent))
        _fsync_directory(parent)
        files = {}
        for name, path in paths.items():
            original = _snapshot(path, backup / name)
            if original is None and not _may_be_absent(name):
                raise CutoverError("CUTOVER_REQUIRED_FILE_MISSING")
            files[name] = {"path": str(path), "original": original, "candidate": original}
        _verify_originals(backup, files)
        with tempfile.TemporaryDirectory(prefix="working-", dir=backup) as working:
            candidates = _stage(home, backup, Path(working), plan, files, archive, canonical_id)
            current = _offline_plan(home, keep_legacy, tmux_base)
            _admit(current)
            if current["database"] != plan["database"] or current["protected"] != plan["protected"]:
                raise CutoverError("CUTOVER_PLAN_CHANGED")
            if _installation_sources(home, current) != (paths, archive, signals):
                raise CutoverError("CUTOVER_PLAN_CHANGED")
            _check_signals(signals)
            _check_endpoint_stopped(current)
            record = {"schema_version": 1, "home": str(home), "phase": "publishing", "files": files}
            _validate_manifest(home, record)
            with _database_locks(paths) as locked:
                _verify_current(files, locked=locked)
                _manifest(backup, record)
                try:
                    _publish(backup, files, candidates, locked)
                    _verify_current(files, staged=True, locked=locked)
                    # The verified hash binds the installed DB to this
                    # candidate. Opening the installed inode in this process
                    # would drop its POSIX lock when the verifier closes it.
                    _verify_scope(home, candidates["mail.sqlite3"], plan)
                    _phase(backup, record, "committed")
                except (Exception, KeyboardInterrupt) as error:
                    try:
                        _phase(backup, record, "publishing")
                        _restore(backup, record, locked, signals)
                    except (Exception, KeyboardInterrupt):
                        raise CutoverError(f"CUTOVER_RECOVERY_REQUIRED ({backup})") from None
                    detail = str(error) if isinstance(error, CutoverError) else type(error).__name__
                    raise CutoverError(f"CUTOVER_ROLLED_BACK: {detail} ({backup})") from None
        return f"CUTOVER_COMPLETE ({backup})"


def rollback(home, backup, tmux_base=None):
    backup = _physical(backup)
    with _installation_lock(home):
        records = _backup_records(home)
        record = records.get(backup)
        if record is None or any(path != backup and item["phase"] == "publishing"
                                 for path, item in records.items()):
            raise CutoverError("CUTOVER_BACKUP_NOT_SELECTED")
        if record["phase"] == "rolled-back":
            return "ALREADY_ROLLED_BACK"
        paths, _, signals = _installation_sources(home)
        files = record["files"]
        if {name: str(path) for name, path in paths.items()} != {
                name: item["path"] for name, item in files.items()}:
            raise CutoverError("CUTOVER_MANIFEST_INVALID")
        _validate_sources(paths)
        _check_signals(signals)
        plan = _offline_plan(home, tmux_base=tmux_base)
        _check_endpoint_stopped(plan)
        if (plan["mail"]["state"] != "managed" or not plan["mail"]["deployment"]
                or any(item["code"] in {"ACTIVE_WRITER", "WRITER_STATE_UNVERIFIED", "MAIL_STATE_UNVERIFIED"}
                       for item in plan["reasons"])):
            raise CutoverError("CUTOVER_WRITERS_NOT_VERIFIED_STOPPED")
        if paths.get("mail.sqlite3") != Path(plan["mail"]["db"]):
            raise CutoverError("CUTOVER_DEPLOYMENT_MISMATCH")
        # Refuse post-cutover changes before publishing a rollback journal.
        _verify_originals(backup, files)
        with _database_locks(paths) as locked:
            _verify_current(files, mixed=record["phase"] == "publishing",
                            staged=record["phase"] == "committed", locked=locked, restoring=True)
            _check_signals(signals)
            _phase(backup, record, "publishing")
            _restore(backup, record, locked, signals)
        return "CUTOVER_ROLLED_BACK"


def run(args):
    try:
        home = _physical(Path(args.home).expanduser().absolute())
        if args.command == "apply":
            result = apply(home, args.keep_legacy_project_protected,
                           args.canonical_project_id)
        elif args.command == "rehearse":
            result = rehearse(home, args.keep_legacy_project_protected, args.canonical_project_id)
        else:
            result = rollback(home, args.backup.expanduser())
    except (CutoverError, StateMigrationError) as error:
        print(str(error), file=sys.stderr)
        return preflight.EXIT_BLOCKED
    except (OSError, ValueError, KeyError, sqlite3.Error, ImportError) as error:
        print(f"CUTOVER_UNVERIFIED ({type(error).__name__})", file=sys.stderr)
        return preflight.EXIT_UNKNOWN
    except KeyboardInterrupt:
        print("CUTOVER_INTERRUPTED", file=sys.stderr)
        return 130
    print(result)
    return preflight.EXIT_READY
