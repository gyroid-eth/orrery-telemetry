"""Read-only SQLite snapshots that tolerate a concurrent WAL checkpoint.

The installer and the migration preflight inspect a Mail database while the
service may still be running. Opening the source directly can create or rewrite
``-shm``, and copying ``storage.sqlite3`` and ``storage.sqlite3-wal`` separately
can capture a checkpoint halfway through. This module copies the pair while
comparing their stat identity, retries when SQLite rejects the result, and falls
back to the SQLite Backup API on a read-only connection when a running WAL
cannot be copied consistently.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import urllib.parse

# A single inspection copies the database at most this many times before the
# Backup API fallback. A writer that checkpoints continuously can otherwise
# keep every copy inconsistent.
COPY_ATTEMPTS = 3


class _SnapshotChanged(Exception):
    """The source database changed while its bytes were being copied."""


def _signature(path: Path) -> tuple[int, int, int, int] | None:
    try:
        info = os.stat(path)
    except FileNotFoundError:
        return None
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def _sources(source: Path) -> tuple[Path, Path]:
    return source, Path(str(source) + "-wal")


def _copy_file(source: Path, target: Path) -> None:
    """Copy one file; tests replace this to inject a checkpoint race."""
    shutil.copyfile(source, target)


def _copy_snapshot(source: Path, target: Path) -> None:
    _copy_file(source, target)
    wal = Path(str(source) + "-wal")
    if wal.is_file():
        _copy_file(wal, Path(str(target) + "-wal"))


def _copy_consistent(source: Path, directory: Path) -> Path:
    """Copy the database and WAL only when neither changed during the copy."""
    target = directory / "mail.sqlite3"
    before = tuple(_signature(path) for path in _sources(source))
    _copy_snapshot(source, target)
    after = tuple(_signature(path) for path in _sources(source))
    if before != after:
        raise _SnapshotChanged("the Mail database changed while it was copied")
    return target


def _open_copy(target: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(str(target), timeout=5.0)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        check = connection.execute("PRAGMA quick_check").fetchone()
        if not check or check[0] != "ok":
            raise sqlite3.DatabaseError(
                "The Mail database snapshot is inconsistent.")
    except BaseException:
        connection.close()
        raise
    return connection


def _sidecar_exists(source: Path) -> bool:
    return any(path.exists() for path in (
        Path(str(source) + "-shm"), Path(str(source) + "-wal")))


def _read_with_backup(source: Path, reader):
    """Take a consistent snapshot through the Backup API on a read-only source.

    This is only used for a running WAL database, where copying the main file
    and the WAL separately cannot be made atomic. The temporary destination is
    read through the same quick_check as a file-copy snapshot.
    """
    directory = tempfile.TemporaryDirectory(prefix="orrery-sqlite-backup-")
    source_connection = None
    destination = None
    try:
        uri = f"file:{urllib.parse.quote(str(source))}?mode=ro"
        source_connection = sqlite3.connect(uri, uri=True, timeout=5.0)
        target = Path(directory.name) / "mail.sqlite3"
        destination = sqlite3.connect(str(target), timeout=5.0)
        source_connection.backup(destination)
        destination.close()
        destination = None
        connection = _open_copy(target)
        try:
            return reader(connection)
        finally:
            connection.close()
    finally:
        if destination is not None:
            destination.close()
        if source_connection is not None:
            source_connection.close()
        directory.cleanup()


def read_snapshot(source: Path | str, reader):
    """Call ``reader(connection)`` on a consistent copy of ``source``.

    The source's ``-wal`` and ``-shm`` are never opened directly by the copy
    path, so a stopped database gains no sidecars. ``reader`` is retried only
    for ``sqlite3.DatabaseError`` (corruption or an inconsistent copy);
    ``sqlite3.OperationalError`` and other errors that describe an unsupported
    schema propagate unchanged.
    """
    source = Path(source)
    last: BaseException | None = None
    changed = False
    for _attempt in range(COPY_ATTEMPTS):
        directory = tempfile.TemporaryDirectory(prefix="orrery-sqlite-snapshot-")
        connection = None
        try:
            target = _copy_consistent(source, Path(directory.name))
            connection = _open_copy(target)
        except (OSError, sqlite3.Error, _SnapshotChanged) as exc:
            if isinstance(exc, _SnapshotChanged):
                changed = True
            last = exc
            if connection is not None:
                connection.close()
            directory.cleanup()
            continue
        try:
            return reader(connection)
        except sqlite3.OperationalError:
            raise
        except sqlite3.DatabaseError as exc:
            last = exc
        finally:
            connection.close()
            directory.cleanup()
    if changed and _sidecar_exists(source):
        try:
            return _read_with_backup(source, reader)
        except (OSError, sqlite3.Error) as exc:
            last = exc
    if isinstance(last, (OSError, sqlite3.Error)):
        raise last
    raise sqlite3.DatabaseError(
        "The Mail database could not be snapshotted safely.") from last
