"""Stop fixture-owned writers and back up a Mail/delivery pair for PR5b.

The runner owns a disposable directory and the children it can stop. Each
child implements the fixture shutdown protocol: close its DB connections
and exit successfully after EOF on stdin. Consolidation uses separate
fixture copies so the verified backups remain available for a fresh retry.
"""

from __future__ import annotations

from contextlib import ExitStack, closing, contextmanager, nullcontext
import ctypes
from dataclasses import dataclass
from datetime import datetime
import fcntl
from hashlib import file_digest
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import struct
import subprocess
import sys
import tempfile
import time
from typing import Callable, Iterator, Literal

from agentstack_mail.namespace_plan import fingerprint, validate_roster
from agentstack_mail.namespace_state_io import atomic_json, database_manifest, tree_manifest
from agentstack_mail.single_scope import legacy_attachment_archive_path
from scripts.codex_plugin_ownership import process_identity

from .scope_migrate import cutover_admission, writer_authority
from .scope_migrate_data import ScopeReceipt, transform_working_pair
from .scope_migrate_signals import (
    has_generation_bound_leases, rebind_copied_signals, signal_tree, stage_pending_signals,
)
from .scope_migrate_supervised import SupervisedWriter, pause_supervised_writers


MAIL_WRITER = "mail-server"
DELIVERY_WRITER = "codex-app-bridge"
STOP_ORDER = (DELIVERY_WRITER, MAIL_WRITER)
BACKUP_NAMES = ("mail.sqlite3", "delivery.sqlite3")
CANDIDATE_RECORD = "candidate-publication.json"
PREPARE_SQLITE_TIMEOUT = 2.0
CandidateStatus = Literal["incomplete", "verified", "ambiguous"]


class BackupError(RuntimeError):
    """A stop or backup precondition failed inside the fixture."""


def _mail_process_arguments(pid: int) -> tuple[Path, tuple[str, ...]]:
    """Read argument boundaries from the OS. ps flattens paths containing spaces."""
    limit = 1024 * 1024
    if sys.platform.startswith("linux"):
        with Path(f"/proc/{pid}/cmdline").open("rb") as stream:
            data = stream.read(limit + 1)
        if len(data) > limit or not data.endswith(b"\0"):
            raise ValueError("Invalid Mail supervisor arguments")
        args = data[:-1].split(b"\0")
        executable = os.fsencode(os.readlink(f"/proc/{pid}/exe"))
    elif sys.platform == "darwin":
        # CTL_KERN / KERN_PROCARGS2 returns argc, the executable path,
        # NUL padding, and argc NUL-terminated arguments before the environment.
        libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
        sysctl = libc.sysctl
        mib = (ctypes.c_int * 3)(1, 49, pid)
        size = ctypes.c_size_t()
        if sysctl(mib, len(mib), None, ctypes.byref(size), None, 0) != 0:
            raise OSError(ctypes.get_errno(), "Cannot size Mail supervisor arguments")
        if not 4 < size.value <= limit:
            raise ValueError("Invalid Mail supervisor arguments")
        buffer = ctypes.create_string_buffer(size.value)
        if sysctl(mib, len(mib), buffer, ctypes.byref(size), None, 0) != 0:
            raise OSError(ctypes.get_errno(), "Cannot read Mail supervisor arguments")
        data = buffer.raw[:size.value]
        if len(data) <= 4:
            raise ValueError("Invalid Mail supervisor arguments")
        argc = struct.unpack_from("=i", data)[0]
        _, separator, rest = data[4:].partition(b"\0")
        if not separator or argc not in (2, 5):
            raise ValueError("Invalid Mail supervisor arguments")
        args = rest.lstrip(b"\0").split(b"\0", argc)
        if len(args) != argc + 1:
            raise ValueError("Invalid Mail supervisor arguments")
        args.pop()  # Discard the environment.
        # The path in KERN_PROCARGS2 comes from the user stack. Use the
        # kernel's executable vnode independently of those arguments.
        proc_pidpath = libc.proc_pidpath
        proc_pidpath.argtypes = (ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32)
        proc_pidpath.restype = ctypes.c_int
        image_buffer = ctypes.create_string_buffer(4096)  # PROC_PIDPATHINFO_MAXSIZE
        length = proc_pidpath(pid, image_buffer, len(image_buffer))
        if length <= 0:
            raise OSError(ctypes.get_errno(), "Cannot read Mail supervisor executable")
        if length >= len(image_buffer):
            raise ValueError("Invalid Mail supervisor executable")
        executable = image_buffer.raw[:length]
    else:
        raise ValueError("Mail supervisor argument inspection is unavailable")
    image = Path(os.fsdecode(executable))
    if not image.is_absolute():
        raise ValueError("Invalid Mail supervisor executable")
    return image.resolve(strict=True), tuple(os.fsdecode(arg) for arg in args)


def _mail_python_images(python: Path) -> set[Path]:
    images = {python}
    # A macOS framework Python launcher execs its bundled application binary.
    # Accept that exact binary from the same framework version.
    version = python.parent.parent
    if (sys.platform == "darwin" and python.parent.name == "bin"
            and version.parent.name == "Versions"
            and version.parent.parent.name in {"Python.framework", "Python3.framework"}):
        app = version / "Resources/Python.app/Contents/MacOS/Python"
        if app.is_file():
            images.add(app.resolve(strict=True))
    return images


@dataclass(frozen=True)
class BackupPreflight:
    mail: Path
    delivery: Path
    source_digest: str
    writers: tuple[str, ...]
    authorities: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class BackupPair:
    mail: Path
    delivery: Path
    source_digest: str
    stopped_writers: tuple[str, ...]
    sha256: tuple[str, str]


@dataclass(frozen=True)
class MigratedPair:
    mail: Path
    delivery: Path
    receipt: ScopeReceipt
    signals: Path | None


@dataclass(frozen=True)
class CutoverFiles:
    mail: Path
    delivery: Path
    archive: Path
    signals: Path


def _digest(paths: tuple[Path, Path]) -> str:
    return fingerprint([database_manifest(path) for path in paths])


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _journal_fields(items: list[tuple[str, object]]) -> dict:
    fields = dict(items)
    if len(fields) != len(items):
        raise ValueError("Duplicate attempt field")
    return fields


def _fsync(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _sqlite_backup(source: Path, target: Path) -> None:
    target.touch(mode=0o600, exist_ok=False)
    with (
        closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=0)) as original,
        closing(sqlite3.connect(target, timeout=0)) as copy,
    ):
        original.backup(copy)
        if copy.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
            raise BackupError("Could not produce a standalone SQLite backup")
        if copy.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise BackupError("SQLite backup failed quick_check")
    _fsync(target)


def _read_data_versions(connections: list[sqlite3.Connection], paths: tuple[Path, Path]) -> list:
    versions = []
    for db, path in zip(connections, paths):
        try:
            versions.append(db.execute("PRAGMA data_version").fetchone())
        except sqlite3.OperationalError as exc:
            message = str(exc).lower()
            if "locked" in message or "busy" in message:
                raise BackupError(
                    f"SQLite source is busy while preparing the planner result: {path.name}"
                ) from exc
            raise
    return versions


def _lock_sqlite_source(guard: ExitStack, path: Path) -> None:
    connection = guard.enter_context(closing(sqlite3.connect(
        path.as_uri() + "?mode=rw", uri=True, timeout=0,
    )))
    try:
        connection.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError:
        raise BackupError(f"Could not acquire fixture write lock for {path.name}") from None


class _IsolatedBackupRunner:
    def __init__(self, root: Path):
        self._root = root
        self._writers: dict[str, subprocess.Popen[bytes]] = {}
        self._supervised: dict[str, SupervisedWriter] = {}
        self._supervised_active = False
        self._paused_journal: tuple[Path, dict] | None = None
        self._preflight: BackupPreflight | None = None
        self._backup: BackupPair | None = None

    @property
    def root(self) -> Path:
        return self._root

    def start_writer(self, identifier: str, command: list[str]) -> subprocess.Popen[bytes]:
        """Launch an isolated fixture child that acknowledges stop by exiting."""
        if self._supervised or identifier in self._writers or self._preflight is not None:
            raise BackupError("Cannot change the fixture writer roster")
        environment = {
            "PATH": os.defpath,
            "HOME": str(self.root),
            "AGENTSTACK_HOME": str(self.root),
            "TMPDIR": str(self.root),
        }
        process = subprocess.Popen(command, cwd=self.root, env=environment, stdin=subprocess.PIPE)
        self._writers[identifier] = process
        return process

    def register_supervised_writer(self, identifier: str, writer: SupervisedWriter) -> None:
        """Bind controllers for the two fixture-owned services. No service discovery."""
        if (self._writers or self._preflight is not None or identifier in self._supervised
                or identifier not in (MAIL_WRITER, DELIVERY_WRITER)):
            raise BackupError("Cannot change the fixture writer roster")
        self._supervised[identifier] = writer

    def _cleanup(self) -> None:
        for process in self._writers.values():
            if process.poll() is None:
                process.kill()
            process.wait()
            if process.stdin is not None:
                process.stdin.close()

    def _validate_file(self, path: Path) -> None:
        if not path.is_relative_to(self.root) or path.resolve(strict=True) != path:
            raise BackupError("Files must be inside the physical fixture directory")
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise BackupError("Files must be regular files without hard links")

    def _validate_database(self, path: Path) -> None:
        self._validate_file(path)
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = path.with_name(path.name + suffix)
            if os.path.lexists(sidecar):
                self._validate_file(sidecar)

    def _validate_sources(self, paths: tuple[Path, Path]) -> None:
        for path in paths:
            self._validate_database(path)
        if paths[0].samefile(paths[1]):
            raise BackupError("Mail and delivery must be different SQLite files")

    def _mail_logger_paths(self, writer: SupervisedWriter) -> tuple[Path, Path, Path]:
        python = writer.mail_python or Path(sys.executable)
        helper = Path(__file__).resolve().with_name("mail_log_runner.py")
        log = writer.mail_log or writer.pidfile.with_name("agentstack-mail.log")
        if not python.is_absolute() or not log.is_absolute():
            raise ValueError("Mail logger paths must be absolute")
        log = log.resolve()
        if not log.is_relative_to(self.root) or log == self.root:
            raise ValueError("Mail log must be inside the physical fixture directory")
        return python.resolve(strict=True), helper.resolve(strict=True), log

    def _mail_supervisor_matches(self, writer: SupervisedWriter, image: Path, argv: tuple[str, ...]) -> bool:
        runner = os.fspath(writer.runner)
        if len(argv) == 2:
            return (argv[0] in ("/bin/bash", "bash") and argv[1] == runner
                    and image == Path("/bin/bash").resolve(strict=True))
        if len(argv) != 5 or argv[3:] != ("/bin/bash", runner):
            return False
        python_arg = argv[0]
        helper, log = map(Path, argv[1:3])
        if not helper.is_absolute() or not log.is_absolute():
            return False
        expected_python, expected_helper, expected_log = self._mail_logger_paths(writer)
        images = _mail_python_images(expected_python)
        if image not in images:
            return False
        if "/" in python_arg:
            python = Path(python_arg)
            if not python.is_absolute() or python.resolve(strict=True) not in images:
                return False
        elif (not re.fullmatch(r"python(?:3(?:\.[0-9]+)?)?", python_arg)
              and python_arg not in {expected_python.name, Path(writer.mail_python or sys.executable).name}):
            return False
        return helper.resolve(strict=True) == expected_helper and log.resolve() == expected_log

    def _supervised_authority(self, name: str, writer: SupervisedWriter | None = None) -> tuple[dict, str]:
        writer = self._supervised[name] if writer is None else writer
        if writer.pidfile is None or writer.runner is None:
            raise BackupError(f"Missing isolated supervisor authority: {name}")
        bridge = name == DELIVERY_WRITER
        try:
            self._validate_file(writer.pidfile)
            self._validate_file(writer.runner)
            if bridge:
                self._validate_file(writer.pidfile.with_name(writer.pidfile.name + ".identity.json"))
            authority = writer_authority(writer.pidfile, writer.runner, bridge=bridge)
            if authority is None or authority["pid"] != writer.pid():
                raise BackupError(f"Supervisor ownership is unresolved: {name}")
            pid = authority["pid"]
            process = process_identity(pid)
            if process is None or process["uid"] != os.getuid():
                raise ValueError("Supervisor process is missing or owned by another user")
            if bridge:
                commands = {f"/bin/bash {writer.runner}", f"bash {writer.runner}"}
                if process["command"] not in commands or process["start"] != authority["start"]:
                    raise ValueError("Bridge supervisor process changed")
            elif (not self._mail_supervisor_matches(writer, *_mail_process_arguments(pid))
                    or process_identity(pid) != process):
                raise ValueError("Mail supervisor process changed")
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            raise BackupError(f"Supervisor ownership is unresolved: {name}") from exc
        return authority, process["start"]

    def _supervised_authorities(self) -> dict[str, tuple[dict, str]]:
        authorities = {name: self._supervised_authority(name) for name in self._supervised}
        if len({authority["pid"] for authority, _ in authorities.values()}) != len(authorities):
            raise BackupError("Isolated supervisor authorities must have distinct process IDs")
        return authorities

    def prepare(
        self, read_plan: Callable[[], dict], mail_path: Path, delivery: Path | None = None,
    ) -> BackupPreflight | None:
        """Bind a ready PR5a plan to the fixture DBs. None means no migration."""
        if self._supervised_active:
            raise BackupError("Cannot plan while fixture writers are paused")
        self._preflight = None
        paths = None if delivery is None else (mail_path, delivery)
        with ExitStack() as readers:
            if paths is not None:
                self._validate_sources(paths)
                connections = [
                    readers.enter_context(closing(sqlite3.connect(
                        path.as_uri() + "?mode=ro", uri=True, timeout=PREPARE_SQLITE_TIMEOUT,
                    ))) for path in paths
                ]
                before = _read_data_versions(connections, paths)
                digest = _digest(paths)
            else:
                connections, before, digest = [], [], ""
            plan = read_plan()
            after = _read_data_versions(connections, paths) if paths is not None else []

        if plan.get("schema_version") != 1 or plan.get("result") != "ready":
            raise BackupError("A ready PR5a plan is required")
        database = plan["database"]
        if (
            database.get("state") == "readable"
            and database.get("scope_mode") == "instance"
            and database.get("namespace_plan") == "already-instance"
        ):
            return None
        if before != after:
            raise BackupError("SQLite source changed while preparing the planner result")

        mail = plan["mail"]
        if (
            cutover_admission(plan)["result"] != "ready"
            or database.get("path") != str(mail_path) or mail.get("db") != str(mail_path)
        ):
            raise BackupError("A ready managed project-scope plan in auto mode is required")
        if paths is None:
            raise BackupError("A project-scope plan requires an isolated delivery database")

        records = plan["writers"]
        validate_roster([record["id"] for record in records])
        if any(record["state"] not in {"running", "configured", "stopped"} for record in records):
            raise BackupError("Planner reported an unknown writer state")
        writers = tuple(sorted(record["id"] for record in records if record["state"] != "stopped"))
        owned = self._supervised or self._writers
        if set(writers) != owned.keys() or not {MAIL_WRITER, DELIVERY_WRITER} <= set(writers):
            raise BackupError("Planner writer roster does not match the isolated children")

        authorities = ()
        if self._supervised:
            if {record["id"] for record in records} != owned.keys():
                raise BackupError("Planner writer roster contains unresolved supervisors")
            observed = {record["id"]: record.get("authority") for record in records if record["id"] in writers}
            owned_authorities = self._supervised_authorities()
            if observed != {name: authority for name, (authority, _) in owned_authorities.items()}:
                raise BackupError("Planner writer ownership does not match the isolated supervisors")
            authorities = tuple((name, fingerprint(authority)) for name, authority in sorted(owned_authorities.items()))

        self._preflight = BackupPreflight(*paths, digest, writers, authorities)
        return self._preflight

    def _stop(self, writers: tuple[str, ...], timeout: float) -> None:
        deadline = time.monotonic() + timeout
        for identifier in writers:
            process = self._writers[identifier]
            assert process.stdin is not None
            process.stdin.close()
        for identifier in writers:
            process = self._writers[identifier]
            try:
                status = process.wait(timeout=max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                raise BackupError(f"Fixture writer did not stop in time: {identifier}") from None
            if status != 0:
                raise BackupError(f"Fixture writer did not exit cleanly: {identifier}")

    def stop_and_backup(self, preflight: BackupPreflight, *, stop_timeout: float = 5) -> BackupPair:
        """Quiesce the fixture and publish a verified pair in a single directory."""
        self._require_preflight(preflight)
        if self._supervised:
            raise BackupError("Supervised writers require a recovery boundary")
        if not math.isfinite(stop_timeout) or stop_timeout <= 0:
            raise BackupError("Writer stop timeout must be positive and finite")
        destination = self.root / "backup"
        if os.path.lexists(destination):
            raise BackupError("Backup already exists")

        sources = (preflight.mail, preflight.delivery)
        self._validate_sources(sources)
        self._stop(preflight.writers, stop_timeout)
        return self._backup_stopped(preflight, destination)

    def _require_preflight(self, preflight: BackupPreflight) -> None:
        if self._preflight is None or preflight is not self._preflight:
            raise BackupError("Runner requires its own current preflight")

    @contextmanager
    def _supervised_lock(self) -> Iterator[None]:
        if self.root.resolve(strict=True) != self.root:
            raise BackupError("Supervisor recovery requires the physical fixture directory")
        descriptor = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(descriptor)
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise BackupError("Supervisor recovery requires a private fixture directory")
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise BackupError("Another coordinator holds the fixture directory") from None
            yield
        finally:
            os.close(descriptor)

    def _last_attempt(self) -> tuple[int, Path | None, dict]:
        try:
            attempts = []
            for path in self.root.glob("writer-attempt-*.json"):
                suffix = path.stem.removeprefix("writer-attempt-")
                number = int(suffix)
                if number <= 0 or str(number) != suffix:
                    raise ValueError("Invalid attempt number")
                attempts.append((number, path))
            if not attempts:
                return 0, None, {}
            number, path = max(attempts)
            state = self._read_private_record(path)
            if (type(state.get("schema_version")) is not int
                    or state["schema_version"] not in (1, 2) or not isinstance(state.get("phase"), str)):
                raise ValueError("Invalid attempt record")
        except (OSError, ValueError) as exc:
            raise BackupError("Cannot read the fixture attempt record") from exc
        return number, path, state

    def _read_private_record(self, path: Path) -> dict:
        self._validate_file(path)
        info = path.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Attempt record is not private")
        state = json.loads(path.read_bytes(), object_pairs_hook=_journal_fields)
        if not isinstance(state, dict):
            raise ValueError("Invalid attempt record")
        return state

    def _launch_binding(self, name: str, writer: SupervisedWriter | None = None) -> dict:
        writer = self._supervised[name] if writer is None else writer
        pidfile, runner = writer.pidfile, writer.runner
        if (pidfile is None or runner is None or not pidfile.parent.is_relative_to(self.root)
                or pidfile.parent.resolve(strict=True) != pidfile.parent):
            raise BackupError(f"Missing isolated supervisor binding: {name}")
        files = {}
        for path in (runner, *writer.launch_files):
            self._validate_file(path)
            files[str(path)] = _sha256(path)
        binding = {"pidfile": str(pidfile), "runner": str(runner), "files": files}
        if name == MAIL_WRITER and (writer.mail_python is not None or writer.mail_log is not None):
            binding["mail_logger"] = list(map(str, self._mail_logger_paths(writer)))
        return binding

    def _recovery_pid(
        self, name: str, record: dict, pinned: dict, *, allow_incomplete_stop: bool = False,
    ) -> int | None:
        binding = self._launch_binding(name)
        if (binding != {key: pinned.get(key) for key in binding}
                or binding.get("mail_logger") != pinned.get("mail_logger")):
            raise BackupError(f"Recorded supervisor binding changed: {name}")
        pidfile = Path(binding["pidfile"])
        receipts = (pidfile, pidfile.with_name(pidfile.name + ".identity.json"))
        if os.path.lexists(pidfile):
            current = self._supervised_authority(name)
            if record.get("restart_requested"):
                if (record.get("restored_pid") == current[0]["pid"]
                        and record.get("restored_authority") == fingerprint(current)):
                    return current[0]["pid"]
            elif (not record["stop_requested"] or (allow_incomplete_stop and not record["stopped"])) and (
                fingerprint(current) == pinned["original"]
            ):
                return current[0]["pid"]
        elif (record["stop_requested"] and not record.get("restart_requested")
              and not any(os.path.lexists(path) for path in receipts)
              and self._supervised[name].pid() is None
              and process_identity(record["original_pid"]) is None):
            return None
        raise BackupError(f"Cannot prove the recorded supervisor is stopped or unchanged: {name}")

    def _source_file(self, path: Path) -> dict:
        self._validate_file(path)
        info = path.stat()
        return {"path": str(path), "device": info.st_dev, "inode": info.st_ino}

    def _verify_prepublish_pair(self, backup: Path, state: dict, pids: dict[str, int | None]) -> None:
        sources, hashes, digest = state.get("sources"), state.get("backup_sha256"), state.get("source_digest")
        if (not isinstance(sources, list) or len(sources) != 2
                or any(not isinstance(source, dict) or not isinstance(source.get("path"), str)
                       or type(source.get("device")) is not int or type(source.get("inode")) is not int
                       for source in sources)
                or sources[0]["path"] == sources[1]["path"]):
            raise BackupError("Invalid prepublication source record")
        if (state.get("backup") != backup.name or not isinstance(hashes, list) or len(hashes) != 2
                or any(not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value)
                       for value in (*hashes, digest))):
            raise BackupError("Invalid prepublication backup record")
        try:
            info = backup.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise BackupError("Verified backup must be a private directory")
            copies = (backup / BACKUP_NAMES[0], backup / BACKUP_NAMES[1])
            self._check_backup(BackupPair(*copies, digest, STOP_ORDER, tuple(hashes)))
            manifests = [database_manifest(path) for path in copies]
            if fingerprint(manifests) != digest:
                raise BackupError("Verified backup does not match the recorded source digest")
            with ExitStack() as guard:
                stopped_sources = []
                for source, manifest, name in zip(sources, manifests, (MAIL_WRITER, DELIVERY_WRITER), strict=True):
                    path = Path(source["path"])
                    if path.is_relative_to(backup) or self._source_file(path) != source:
                        raise BackupError("Recorded SQLite source identity changed")
                    # A writer already restored by recovery may have committed new data.
                    if pids[name] is None:
                        self._validate_database(path)
                        _lock_sqlite_source(guard, path)
                        stopped_sources.append((path, manifest))
                if any(database_manifest(path) != manifest for path, manifest in stopped_sources):
                    raise BackupError("SQLite source changed after backup")
        except (OSError, ValueError, sqlite3.Error) as exc:
            raise BackupError("Cannot verify the prepublication backup and original sources") from exc

    def recover_supervised_attempt(self) -> bool:
        """Restore old fixture controls after a coordinator exits without switching sources."""
        with self._supervised_lock():
            number, journal, state = self._last_attempt()
            if journal is None or state.get("phase") == "restored":
                return False
            phase = state["phase"]
            backup = self.root / f"backup-{number}"
            if (phase not in {"prepared", "stopping", "stopped", "backed_up", "publishing", "prepublish_restoring"}
                    or (phase in {"prepared", "stopping"} and os.path.lexists(backup))):
                raise BackupError("Attempt is outside the isolated stop recovery boundary")
            records, bindings = state.get("writers"), state.get("bindings")
            if (state.get("schema_version") != 2 or set(self._supervised) != set(STOP_ORDER)
                    or not isinstance(records, dict) or records.keys() != self._supervised.keys()
                    or not isinstance(bindings, dict) or bindings.keys() != records.keys()):
                raise BackupError("Attempt does not bind both isolated supervisor controls")
            for name in STOP_ORDER:
                record, binding = records[name], bindings[name]
                if (not isinstance(record, dict) or type(record.get("original_pid")) is not int
                        or record["original_pid"] <= 1 or type(record.get("stop_requested")) is not bool
                        or type(record.get("stopped")) is not bool
                        or type(record.get("restart_requested", False)) is not bool
                        or ((record["stopped"] or record.get("restart_requested")) and not record["stop_requested"])
                        or not isinstance(binding, dict) or not isinstance(binding.get("original"), str)):
                    raise BackupError("Invalid recorded supervisor state")
            if (records[MAIL_WRITER]["stop_requested"] and not records[DELIVERY_WRITER]["stopped"]
                    or records[MAIL_WRITER]["original_pid"] == records[DELIVERY_WRITER]["original_pid"]):
                raise BackupError("Invalid recorded supervisor order")
            self._restore_supervised_writers(journal, backup, state)
            state.pop("recovery_failure", None)
            state.setdefault("interrupted_phase", phase)
            state.update(phase="restored", failure="CoordinatorInterrupted")
            atomic_json(journal, state)
            self._preflight = None
            return True

    def _restore_supervised_writers(
        self, journal: Path, backup: Path, state: dict, *, allow_incomplete_stop: bool = False,
    ) -> None:
        phase, records, bindings = state["phase"], state["writers"], state["bindings"]
        if phase == "cutover":
            raise BackupError("Cutover requires its own recovery path")
        published_stop = phase == "stopped" and os.path.lexists(backup)
        has_backup = published_stop or phase in {"backed_up", "publishing", "prepublish_restoring"}
        if self._candidate_status(state) == "ambiguous" or os.path.lexists(self.root / CANDIDATE_RECORD):
            raise BackupError("Attempt is outside the isolated stop recovery boundary: ambiguous candidate")
        if has_backup:
            self._verify_prepublish_stops(phase, state, records, bindings)

        def current_pid(name):
            return self._recovery_pid(name, records[name], bindings[name], allow_incomplete_stop=allow_incomplete_stop)

        pids = {name: current_pid(name) for name in STOP_ORDER}
        if has_backup:
            self._verify_prepublish_pair(backup, state, pids)
        if has_backup and phase != "prepublish_restoring":
            state.update(phase="prepublish_restoring", interrupted_phase=phase)
            atomic_json(journal, state)

        for name in reversed(STOP_ORDER):
            writer, record = self._supervised[name], records[name]
            if current_pid(name) is None:
                record["restart_requested"] = True
                atomic_json(journal, state)
                launched = writer.start()
                if type(launched) is not int or launched <= 1 or launched == record["original_pid"]:
                    raise BackupError(f"Cannot prove who started the supervisor: {name}")
                authority = self._supervised_authority(name)
                if authority[0]["pid"] != launched:
                    raise BackupError(f"Launched supervisor does not match its recorded authority: {name}")
                # Record the controller's own launch before any later check can be interrupted.
                record.update(restored_pid=launched, restored_authority=fingerprint(authority))
                atomic_json(journal, state)
            writer.health()
            pid = current_pid(name)
            if pid is None:
                raise BackupError(f"Cannot verify restored supervisor: {name}")
            if "restored_pid" not in record:
                record["restored_pid"] = pid
                atomic_json(journal, state)

    def _verify_prepublish_stops(self, phase: str, state: dict, records: dict, bindings: dict) -> None:
        initial_phases = {"stopped", "backed_up", "publishing"}
        initially_paused = phase in initial_phases
        if (phase == "prepublish_restoring" and state.get("interrupted_phase") not in initial_phases
                or initially_paused and "interrupted_phase" in state):
            raise BackupError("Invalid prepublication recovery phase")
        for name in STOP_ORDER:
            record, binding = records[name], bindings[name]
            original, restored = record["original_pid"], record.get("restored_pid")
            if (not record["stopped"] or original != binding.get("original_pid")
                    or initially_paused and ("restart_requested" in record or "restored_pid" in record)
                    or ("restored_pid" in record) != ("restored_authority" in record)
                    or "restored_pid" in record and (
                        type(restored) is not int or restored <= 1 or restored == original
                        or not record.get("restart_requested")
                        or not isinstance(record["restored_authority"], str)
                        or not re.fullmatch(r"[0-9a-f]{64}", record["restored_authority"])
                    )):
                raise BackupError("Invalid prepublication stop record")
        if records[DELIVERY_WRITER].get("restart_requested") and "restored_pid" not in records[MAIL_WRITER]:
            raise BackupError("Invalid prepublication restart order")

    @contextmanager
    def supervised_attempt(self, preflight: BackupPreflight) -> Iterator[BackupPair]:
        """Back up a fresh paused pair, with rollback until cutover takes ownership."""
        with self._supervised_lock(), self._paused_attempt(preflight) as pair:
            yield pair

    @contextmanager
    def _paused_attempt(self, preflight: BackupPreflight) -> Iterator[BackupPair]:
        self._require_preflight(preflight)
        if not self._supervised:
            raise BackupError("No supervised fixture writers registered")
        if os.path.lexists(self.root / "migrated"):
            raise BackupError("Migrated already exists")
        self._validate_sources((preflight.mail, preflight.delivery))
        expected = dict(preflight.authorities)
        current = self._supervised_authorities()
        if expected != {name: fingerprint(authority) for name, authority in current.items()}:
            raise BackupError("Isolated supervisor ownership changed after planning")

        def verify(name: str) -> None:
            if fingerprint(self._supervised_authority(name)) != expected[name]:
                raise BackupError(f"Isolated supervisor ownership changed after planning: {name}")

        previous, journal, state = self._last_attempt()
        if journal is not None and state.get("phase") != "restored":
            raise BackupError("An earlier supervisor attempt still needs recovery")
        if self._candidate_status(state) == "ambiguous" or os.path.lexists(self.root / CANDIDATE_RECORD):
            raise BackupError("An earlier candidate is ambiguous")
        attempt = previous + 1
        self._preflight = None
        journal = self.root / f"writer-attempt-{attempt}.json"
        destination = self.root / f"backup-{attempt}"
        pids = {name: authority["pid"] for name, (authority, _) in current.items()}
        bindings = {name: dict(self._launch_binding(name), original=fingerprint(authority), original_pid=pids[name])
                    for name, authority in current.items()}
        sources = (preflight.mail, preflight.delivery)
        def restore(state: dict) -> bool:
            if state["phase"] == "cutover" and state["cutover"].get("owner") == "candidate":
                return False
            # The stopping callback has returned to us. Its original writer may still be running.
            self._restore_supervised_writers(journal, destination, state, allow_incomplete_stop=True)
            return True

        self._supervised_active = True
        try:
            with pause_supervised_writers(
                journal, self._supervised, STOP_ORDER, preflight.source_digest,
                expected_pids=pids, verify=verify, bindings=bindings, restore=restore,
            ) as state:
                source_files = [self._source_file(path) for path in sources]

                def record_backup(hashes: tuple[str, str]) -> None:
                    if source_files != [self._source_file(path) for path in sources]:
                        raise BackupError("SQLite source identity changed during backup")
                    state.update(backup=destination.name, backup_sha256=list(hashes), sources=source_files)
                    atomic_json(journal, state)

                pair = self._backup_stopped(preflight, destination, record=record_backup)
                state["phase"] = "backed_up"
                atomic_json(journal, state)
                self._paused_journal = (journal, state)
                yield pair
        finally:
            self._paused_journal = None
            self._supervised_active = False

    def _backup_stopped(
        self, preflight: BackupPreflight, destination: Path,
        *, record: Callable[[tuple[str, str]], None] | None = None,
    ) -> BackupPair:
        sources = (preflight.mail, preflight.delivery)
        self._validate_sources(sources)
        with ExitStack() as guard:
            # Hold both reserved write locks throughout verification and publication.
            # Backup reads via separate connections and includes committed WAL pages.
            for path in sources:
                _lock_sqlite_source(guard, path)
            if _digest(sources) != preflight.source_digest:
                raise BackupError("SQLite source changed after preflight")
            with self._stage_result(destination) as staged:
                copies = (staged / BACKUP_NAMES[0], staged / BACKUP_NAMES[1])
                for source, target in zip(sources, copies, strict=True):
                    _sqlite_backup(source, target)
                if _digest(copies) != preflight.source_digest:
                    raise BackupError("SQLite backup pair does not match the source digest")
                hashes = (_sha256(copies[0]), _sha256(copies[1]))
                if record is not None:
                    # Any published pair must already have its hashes and source
                    # identity in the journal, even during the stopped phase.
                    record(hashes)

        self._backup = BackupPair(
            destination / BACKUP_NAMES[0], destination / BACKUP_NAMES[1],
            preflight.source_digest, preflight.writers, hashes,
        )
        return self._backup

    def _check_backup(self, pair: BackupPair) -> None:
        self._validate_sources((pair.mail, pair.delivery))
        for path, expected in zip((pair.mail, pair.delivery), pair.sha256, strict=True):
            if (_sha256(path) != expected or any(
                os.path.lexists(path.with_name(path.name + suffix))
                for suffix in ("-wal", "-shm", "-journal")
            )):
                raise BackupError("Verified backup pair changed")

    def candidate_status(self) -> CandidateStatus:
        """Verify the durable candidate evidence without restoring any writers."""
        with self._supervised_lock():
            try:
                _, journal, state = self._last_attempt()
                standalone = self._standalone_candidate_record()
                if journal is not None and standalone:
                    return "ambiguous"
                return self._candidate_status(state if journal is not None else standalone)
            except (BackupError, OSError, ValueError):
                return "ambiguous"

    def _stage_cutover(self, record: dict) -> CutoverFiles:
        verified = self.root / "migrated"
        target = self.root / "activated"
        artifacts = record["artifacts"]
        with self._stage_result(target) as staged:
            for name, destination in zip(BACKUP_NAMES, ("storage.sqlite3", "delivery.sqlite3"), strict=True):
                path = staged / destination
                shutil.copyfile(verified / name, path)
                path.chmod(0o600)
                if _sha256(path) != artifacts["database_sha256"][name]:
                    raise BackupError("Cutover database differs from the verified candidate")
                _fsync(path)
            signals = staged / "signals"
            original_signals = verified / "signals"
            expected_signals = artifacts["signals"]
            expected_directories = artifacts.get("signal_directories")
            check_directories = self._has_signal_directory_manifest(artifacts, staged / "delivery.sqlite3")
            if expected_signals is None:
                if expected_directories is not None or os.path.lexists(original_signals):
                    raise BackupError("Cutover signals differ from the verified candidate")
                signals.mkdir(mode=0o700)
            else:
                original_tree = signal_tree(original_signals)
                if (original_tree.files != expected_signals
                        or check_directories and original_tree.directory_manifest() != expected_directories):
                    raise BackupError("Cutover signals differ from the verified candidate")
                shutil.copytree(original_signals, signals, symlinks=True)
                signals.chmod(0o700)
                copied_tree = signal_tree(signals)
                if (copied_tree.files != expected_signals
                        or copied_tree.directories.keys() != original_tree.directories.keys()
                        or original_tree != signal_tree(original_signals)):
                    raise BackupError("Cutover signals differ from the verified candidate")
                for path in copied_tree.files:
                    _fsync(signals / path)
                for path in sorted(copied_tree.directories, key=lambda path: len(path.parts), reverse=True):
                    _fsync(signals / path)
                rebind_copied_signals(staged / "storage.sqlite3", staged / "delivery.sqlite3",
                                      original_tree, copied_tree)
                _fsync(staged / "delivery.sqlite3")
            archive = staged / "archive"
            if record["archive"] is None:
                archive.mkdir(mode=0o700)
            else:
                original = self.root / self._candidate_relative_path(record["archive"])
                expected_archive = tree_manifest(original)
                shutil.copytree(original, archive, symlinks=True)
                archive.chmod(0o700)
                if tree_manifest(archive) != expected_archive:
                    raise BackupError("Cutover archive changed during copying")
            self._check_candidate_attachments(archive, record["attachment_sha256"])
        return self._cutover_files()

    def _cutover_files(self) -> CutoverFiles:
        directory = self.root / "activated"
        return CutoverFiles(directory / "storage.sqlite3", directory / "delivery.sqlite3",
                            directory / "archive", directory / "signals")

    def _cutover_file_identities(self, files: CutoverFiles) -> dict:
        self._validate_sources((files.mail, files.delivery))
        return {
            "directory": self._candidate_directory_identity(files.mail.parent),
            "mail": self._source_file(files.mail),
            "delivery": self._source_file(files.delivery),
            "archive": self._candidate_directory_identity(files.archive),
            "signals": self._candidate_directory_identity(files.signals),
        }

    @staticmethod
    def _cutover_writer_stopped(writer: SupervisedWriter) -> bool:
        pidfile = writer.pidfile
        return (writer.pid() is None and pidfile is not None and not os.path.lexists(pidfile)
                and not os.path.lexists(pidfile.with_name(pidfile.name + ".identity.json")))

    def _require_original_writers_stopped(self, state: dict) -> None:
        self._verify_prepublish_stops("publishing", state, state["writers"], state["bindings"])
        for name in STOP_ORDER:
            if self._recovery_pid(name, state["writers"][name], state["bindings"][name]) is not None:
                raise BackupError(f"Original fixture writer is running during cutover: {name}")

    def _cutover_bindings(self, writers: dict[str, SupervisedWriter], state: dict) -> dict:
        if set(writers) != set(STOP_ORDER) or set(self._supervised) != set(STOP_ORDER):
            raise BackupError("Cutover requires both private replacement controllers")
        bindings = {name: self._launch_binding(name, writers[name]) for name in STOP_ORDER}
        previous = state["bindings"].values()
        if (any(len({binding[key] for binding in bindings.values()}) != len(STOP_ORDER)
                for key in ("pidfile", "runner"))
                or any(binding["pidfile"] == old["pidfile"] or binding["runner"] == old["runner"]
                       for binding in bindings.values() for old in previous)):
            raise BackupError("Replacement controllers must be distinct")
        return bindings

    def _cutover_writer_running(self, name: str, writer: SupervisedWriter, record: dict | None) -> bool:
        stopped = self._cutover_writer_stopped(writer)
        if record is None and stopped:
            return False
        if (not isinstance(record, dict) or type(record.get("pid")) is not int or record["pid"] <= 1
                or not isinstance(record.get("authority"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", record["authority"])):
            raise BackupError(f"Cannot prove who started the replacement: {name}")
        if stopped:
            if process_identity(record["pid"]) is None:
                return False
            raise BackupError(f"Replacement PID still exists without its receipt: {name}")
        current = self._supervised_authority(name, writer)
        if current[0]["pid"] != record["pid"] or fingerprint(current) != record["authority"]:
            raise BackupError(f"Replacement authority changed: {name}")
        return True

    def _cutover_launch_intent(self, name: str, writer: SupervisedWriter, cutover: dict) -> dict:
        binding = self._launch_binding(name, writer)
        if binding != cutover["bindings"][name]:
            raise BackupError(f"Replacement controller changed before launch: {name}")
        return {
            "launch": fingerprint(binding),
            "receipt_directory": self._candidate_directory_identity(Path(binding["pidfile"]).parent),
        }

    def _recover_cutover_launch(self, name: str, writer: SupervisedWriter, cutover: dict, record: dict) -> dict:
        if (record != self._cutover_launch_intent(name, writer, cutover)
                or self._cutover_writer_stopped(writer)):
            # An absent receipt can also mean the controller is still starting.
            raise BackupError(f"Cannot prove who started the replacement: {name}")
        current = self._supervised_authority(name, writer)
        return {"pid": current[0]["pid"], "authority": fingerprint(current)}

    def _run_cutover(self, journal: Path, state: dict, writers: dict[str, SupervisedWriter]) -> None:
        cutover = state["cutover"]
        owned = cutover.get("writers")
        if (not isinstance(owned, dict) or owned.keys() - writers.keys()
                or (DELIVERY_WRITER in owned and MAIL_WRITER not in owned)):
            raise BackupError("Invalid replacement startup record")
        self._require_original_writers_stopped(state)
        recovered = {name: self._recover_cutover_launch(name, writers[name], cutover, record)
                     for name, record in owned.items() if isinstance(record, dict) and "launch" in record}
        running = {name: self._cutover_writer_running(name, writers[name], recovered.get(name, owned.get(name)))
                   for name in reversed(STOP_ORDER)}
        if running[DELIVERY_WRITER] and not running[MAIL_WRITER]:
            raise BackupError("Replacement Bridge is running without its recorded Mail")
        owned.update(recovered)
        cutover["status"] = "starting"
        atomic_json(journal, state)
        for name in reversed(STOP_ORDER):
            writer = writers[name]
            self._require_original_writers_stopped(state)
            intent = self._cutover_launch_intent(name, writer, cutover)
            if not self._cutover_writer_running(name, writer, owned.get(name)):
                owned[name] = intent
                atomic_json(journal, state)
                launched = writer.start()
                if type(launched) is not int or launched <= 1:
                    raise BackupError(f"Cannot prove the replacement launch: {name}")
                current = self._supervised_authority(name, writer)
                if current[0]["pid"] != launched:
                    raise BackupError(f"Replacement PID does not match its authority: {name}")
                owned[name] = {"pid": launched, "authority": fingerprint(current)}
                atomic_json(journal, state)
                try:
                    writer.health()
                except Exception:
                    if self._cutover_writer_running(name, writer, owned[name]):
                        writer.stop()
                        if self._cutover_writer_running(name, writer, owned[name]):
                            raise BackupError(f"Replacement is still running: {name}")
                    raise
            else:
                writer.health()
            if not self._cutover_writer_running(name, writer, owned[name]):
                raise BackupError(f"Replacement stopped during startup: {name}")
        cutover["status"] = "active"
        atomic_json(journal, state)

    @contextmanager
    def activated_candidate(
        self, configure: Callable[[CutoverFiles], dict[str, SupervisedWriter]],
    ) -> Iterator[CutoverFiles]:
        """Transfer fixture writes to the candidate before starting its controllers.

        The factory configures stopped controllers with private PID receipts.
        Each publishes its receipt before taking writes and returns its own PID.
        Health checks readiness. The caller owns fixture shutdown.
        """
        if self._paused_journal is None:
            raise BackupError("Candidate activation requires a paused fixture attempt")
        journal, state = self._paused_journal
        if state["phase"] != "publishing" or self._candidate_status(state) != "verified":
            raise BackupError("Candidate activation requires a verified publication")
        self._require_original_writers_stopped(state)
        self._verify_prepublish_pair(self.root / state["backup"], state, dict.fromkeys(STOP_ORDER))
        files = self._stage_cutover(state["candidate"])
        writers = configure(files)
        if any(
            writer.pid() is not None or (writer.pidfile is not None and not self._cutover_writer_stopped(writer))
            for writer in writers.values()
        ):
            state.update(phase="cutover", cutover={"status": "unproven"})
            atomic_json(journal, state)
            raise BackupError("Replacement controllers must be stopped during configuration")
        bindings = self._cutover_bindings(writers, state)
        cutover = {"owner": "candidate", "status": "starting", "writers": {},
                   "files": self._cutover_file_identities(files), "bindings": bindings}
        # A listening Mail can already accept a write before its health check
        # returns. Commit ownership before any candidate start can run.
        state.update(phase="cutover", cutover=cutover)
        atomic_json(journal, state)
        self._run_cutover(journal, state, writers)
        yield files

    def resume_cutover(self, writers: dict[str, SupervisedWriter]) -> CutoverFiles:
        """Resume from the durable write owner and reuse any proven supervisors."""
        with self._supervised_lock():
            _, journal, state = self._last_attempt()
            cutover = state.get("cutover")
            if (journal is None or state.get("phase") != "cutover" or not isinstance(cutover, dict)
                    or cutover.get("owner") != "candidate"):
                raise BackupError("No candidate-owned cutover to resume")
            try:
                files = self._cutover_files()
                if self._cutover_file_identities(files) != cutover["files"]:
                    raise BackupError("Recorded writable cutover files changed")
                if self._cutover_bindings(writers, state) != cutover["bindings"]:
                    raise BackupError("Recorded replacement controllers changed")
            except (KeyError, OSError, ValueError) as exc:
                raise BackupError("Cannot verify or resume the candidate-owned cutover") from exc
            self._run_cutover(journal, state, writers)
            return files

    def _standalone_candidate_record(self) -> dict:
        path = self.root / CANDIDATE_RECORD
        if not os.path.lexists(path):
            return {}
        state = self._read_private_record(path)
        if (type(state.get("schema_version")) is not int or state["schema_version"] != 1
                or state.get("phase") != "publishing"):
            raise BackupError("Invalid standalone candidate record")
        return state

    def _candidate_status(self, state: dict) -> CandidateStatus:
        destination = self.root / "migrated"
        published = os.path.lexists(destination)
        if "candidate" not in state:
            if published or "publishing" in (state.get("phase"), state.get("interrupted_phase")):
                return "ambiguous"
            return "incomplete"
        record = state["candidate"]
        try:
            if (state["phase"] not in {"publishing", "prepublish_restoring", "restored", "cutover"}
                    or state.get("interrupted_phase", "publishing") != "publishing"
                    or not isinstance(record["staged"], str)
                    or not re.fullmatch(r"\.migrated-[a-z0-9_]+/pair", record["staged"])):
                return "ambiguous"
            staged = self.root / record["staged"]
            if published == os.path.lexists(staged):
                return "ambiguous"
            directory = destination if published else staged
            if self._candidate_directory_identity(directory) != record["directory"]:
                return "ambiguous"
            expected = record["artifacts"]
            artifacts = self._candidate_artifacts(directory)
            if "signal_directories" not in expected:
                del artifacts["signal_directories"]
            if artifacts != expected:
                return "ambiguous"
            self._has_signal_directory_manifest(expected, directory / BACKUP_NAMES[1])
            archive_path = record["archive"]
            archive = None if archive_path is None else self.root / self._candidate_relative_path(archive_path)
            self._check_candidate_attachments(archive, record["attachment_sha256"])
        except (BackupError, KeyError, OSError, TypeError, ValueError, sqlite3.DatabaseError):
            return "ambiguous"
        return "verified" if published else "incomplete"

    @staticmethod
    def _candidate_relative_path(value: str) -> Path:
        path = Path(value)
        if path.is_absolute() or ".." in path.parts or path.as_posix() != value:
            raise BackupError("Invalid candidate resource path")
        return path

    def _candidate_directory_identity(self, directory: Path) -> list[int]:
        info = directory.lstat()
        if (not directory.is_relative_to(self.root) or directory.resolve(strict=True) != directory
                or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise BackupError("Candidate must be in a private physical fixture directory")
        return [info.st_dev, info.st_ino]

    def _candidate_artifacts(self, directory: Path) -> dict:
        entries = {path.name for path in directory.iterdir()}
        names = set(BACKUP_NAMES)
        signals = directory / "signals"
        if entries not in (names, names | {"signals"}):
            raise BackupError("Unexpected candidate contents")
        copies = tuple(directory / name for name in BACKUP_NAMES)
        self._validate_sources(copies)
        tree = signal_tree(signals) if "signals" in entries else None
        return {
            "database_sha256": {path.name: _sha256(path) for path in copies},
            "signals": tree.files if tree is not None else None,
            "signal_directories": tree.directory_manifest() if tree is not None else None,
        }

    @staticmethod
    def _has_signal_directory_manifest(artifacts: dict, delivery: Path) -> bool:
        if "signal_directories" in artifacts:
            return True
        # A file-only record cannot prove the empty directories needed to
        # reconcile a consumed lease in the copied signal tree.
        if artifacts["signals"] is not None and has_generation_bound_leases(delivery):
            raise BackupError("Candidate signals lack a directory manifest for bound leases")
        return False

    def _check_candidate_attachments(self, archive: Path | None, hashes: dict) -> None:
        if not isinstance(hashes, dict) or (archive is None and hashes):
            raise BackupError("Invalid candidate attachment record")
        if archive is None:
            return
        if not archive.is_dir() or archive.resolve(strict=True) != archive:
            raise BackupError("Candidate attachment archive changed")
        for relative, expected in hashes.items():
            attachment = archive / legacy_attachment_archive_path(relative, f"archive/{relative}")
            self._validate_file(attachment)
            if _sha256(attachment) != expected:
                raise BackupError("Verified candidate attachment changed")

    def migrate_backup(self, pair: BackupPair, *, as_of: datetime,
                       canonical_project_id: int | None = None, archive: Path | None = None,
                       signals: Path | None = None) -> MigratedPair:
        """Consolidate a validated disposable copy and publish it after all checks pass."""
        if self._supervised and not self._supervised_active:
            raise BackupError("Fixture writers must stay paused during migration")
        if self._backup is None or pair is not self._backup:
            raise BackupError("Runner requires its own verified backup pair")
        for name, path in (("Archive", archive), ("Signals", signals)):
            if path is not None and (
                not path.is_relative_to(self.root) or not path.is_dir() or path.resolve() != path
            ):
                raise BackupError(f"{name} must be inside the physical fixture directory")

        def record(staged: Path) -> None:
            self._record_candidate_publication(staged, pair, archive, receipt.attachment_sha256)

        # A supervised attempt already owns this lock through writer restoration.
        with (nullcontext() if self._supervised_active else self._supervised_lock()):
            if self._paused_journal is not None:
                _, state = self._paused_journal
            else:
                if self._last_attempt()[1] is not None:
                    raise BackupError("An earlier supervisor attempt needs recovery")
                state = self._standalone_candidate_record()
            if self._candidate_status(state) == "ambiguous":
                raise BackupError("An earlier candidate needs recovery")
            self._check_backup(pair)
            destination = self.root / "migrated"
            with self._stage_result(destination, before_publish=record) as staged:
                copies = (staged / BACKUP_NAMES[0], staged / BACKUP_NAMES[1])
                _sqlite_backup(pair.mail, copies[0])
                _sqlite_backup(pair.delivery, copies[1])
                if _digest(copies) != pair.source_digest:
                    raise BackupError("Migration working copies do not match the verified backup")
                receipt = transform_working_pair(*copies, self.root, archive, canonical_project_id, as_of)
                if signals is not None:
                    stage_pending_signals(pair.mail, pair.delivery, signals, *copies, receipt, staged / "signals")
                for path in copies:
                    _fsync(path)
                self._check_backup(pair)
        return MigratedPair(
            destination / BACKUP_NAMES[0], destination / BACKUP_NAMES[1], receipt,
            destination / "signals" if signals is not None else None,
        )

    def _record_candidate_publication(
        self, staged: Path, pair: BackupPair, archive: Path | None, hashes: dict[str, str],
    ) -> None:
        self._check_candidate_attachments(archive, hashes)
        artifacts = self._candidate_artifacts(staged)
        if artifacts["signals"] is not None:
            signals = staged / "signals"
            for path in sorted(signals.rglob("*"), key=lambda path: len(path.parts), reverse=True):
                if path.is_dir():
                    _fsync(path)
            _fsync(signals)
        candidate = {
            "staged": staged.relative_to(self.root).as_posix(),
            "directory": self._candidate_directory_identity(staged),
            "artifacts": artifacts,
            "archive": archive.relative_to(self.root).as_posix() if archive is not None else None,
            "attachment_sha256": hashes,
        }
        if self._paused_journal is not None:
            journal, state = self._paused_journal
        else:
            journal = self.root / CANDIDATE_RECORD
            state = {"schema_version": 1, "source_digest": pair.source_digest,
                     "backup": pair.mail.parent.name, "backup_sha256": pair.sha256}
        state.update(phase="publishing", candidate=candidate)
        atomic_json(journal, state)

    @contextmanager
    def _stage_result(self, destination: Path, *, before_publish: Callable[[Path], None] | None = None) -> Iterator[Path]:
        if os.path.lexists(destination):
            raise BackupError(f"{destination.name.capitalize()} already exists")
        temporary = Path(tempfile.mkdtemp(prefix=f".{destination.name}-", dir=self.root))
        keep = False
        try:
            staged = temporary / "pair"
            staged.mkdir(mode=0o700)
            yield staged
            if os.path.lexists(destination):
                raise BackupError(f"{destination.name.capitalize()} already exists")
            _fsync(staged)
            _fsync(temporary)
            if before_publish is not None:
                # An interrupted receipt write may already have reached the directory.
                keep = True
                before_publish(staged)
            staged.rename(destination)
            try:
                _fsync(temporary)
                _fsync(self.root)
            except OSError:
                destination.rename(staged)
                raise
            keep = False
        finally:
            if not keep:
                shutil.rmtree(temporary)


@contextmanager
def isolated_backup_runner() -> Iterator[_IsolatedBackupRunner]:
    """Allocate a private workspace and reap any surviving fixture children."""
    base = Path(tempfile.gettempdir()).resolve()
    # Leave space in the 100-byte portable Unix socket limit for the generated
    # fixture name and sockets in nested handoff directories.
    if len(os.fsencode(base)) > 56 and Path("/tmp").is_dir():
        base = Path("/tmp").resolve()
    with tempfile.TemporaryDirectory(prefix="sm-", dir=base) as temporary:
        runner = _IsolatedBackupRunner(Path(temporary).resolve())
        try:
            yield runner
        finally:
            runner._cleanup()
