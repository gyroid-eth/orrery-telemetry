"""Local protected-folder ledger. Creating it does not enable reservation hooks."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import unicodedata

# The installer puts the same stdlib-only normalizer next to this CLI. A
# checkout uses its source directly, even when an older Mail is installed.
source = Path(__file__).resolve().parent
if not (source / "reservation_paths.py").is_file():
    source = source.parents[1] / "packages/agentstack_mail/src/agentstack_mail"
sys.path.insert(0, str(source))
from reservation_paths import ReservationError, matches_stored_directory, normalize_path, same_filesystem_path


class LedgerError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _unescape_mountinfo(value: str) -> str:
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), value)


def verified_drives(mountinfo: str) -> dict[str, str]:
    mounts: dict[str, set[str]] = {}
    for line in mountinfo.splitlines():
        before, separator, after = line.partition(" - ")
        fields, filesystem = before.split(), after.split()
        if not separator or len(fields) < 6 or len(filesystem) < 3 or fields[3] != "/":
            continue
        kind, source, options = map(_unescape_mountinfo, filesystem[:3])
        if kind == "9p" and "aname=drvfs" in options:
            drive_path = re.search(r"(?:^|;)path=([A-Za-z]:\\)(?:;|,|$)", options)
            if drive_path:
                source = drive_path.group(1)
        elif kind != "drvfs":
            continue
        if re.fullmatch(r"[A-Za-z]:[\\/]?", source):
            mount = _unescape_mountinfo(fields[4])
            mounts.setdefault(source[0].lower(), set()).add(mount)
    return {drive: next(iter(paths)) for drive, paths in mounts.items() if len(paths) == 1}


def valid_physical_path(path: str, *, allow_root: bool = False) -> bool:
    physical = Path(path)
    return (
        physical.is_absolute()
        and (allow_root or physical.parent != physical)
        and os.path.normpath(path) == path
        and not any(unicodedata.category(char) == "Cc" or char in "*?[\\" for char in path)
    )


def normalize_folder(path: str, *, must_exist: bool, check_only: bool = False) -> str:
    drive_path = bool(re.match(r"^[A-Za-z]:[\\/]", path))
    if (
        not path or any(char in path for char in "*?[")
        or any(unicodedata.category(char) == "Cc" for char in path)
        or ("\\" in path and not drive_path)
    ):
        raise LedgerError("INVALID_PATH", "Use a literal absolute filesystem path.")
    if not drive_path and not Path(path).is_absolute():
        raise LedgerError("INVALID_PATH", "Use an absolute filesystem path.")
    drives = {}
    if drive_path:
        try:
            drives = verified_drives(Path("/proc/self/mountinfo").read_text(encoding="utf-8"))
        except OSError:
            pass
    try:
        normalized = Path(normalize_path(path, wsl_drives=drives).value)
    except ReservationError as exc:
        raise LedgerError(str(exc), "The filesystem path could not be normalized safely.") from exc
    if normalized == normalized.parent and not check_only:
        raise LedgerError("ROOT_NOT_ALLOWED", "The filesystem root cannot be protected.")
    if not valid_physical_path(str(normalized), allow_root=check_only):
        raise LedgerError("INVALID_PATH", "The resolved path must be a literal absolute filesystem path.")
    if must_exist and not normalized.is_dir():
        raise LedgerError("NOT_A_DIRECTORY", "The normalized path is not an existing directory.")
    return str(normalized)


def read_ledger(path: Path) -> dict:
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {"schema_version": 1, "state": "unmigrated", "roots": []}
    with os.fdopen(descriptor, encoding="utf-8") as stream:
        metadata = os.fstat(stream.fileno())
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid() or metadata.st_mode & 0o077:
            raise LedgerError("PROTECTED_ROOTS_STATE_INVALID", "The ledger must be a private regular file.")
        data = json.load(stream)
    if (
        not isinstance(data, dict)
        or set(data) != {"schema_version", "state", "roots"}
        or type(data["schema_version"]) is not int or data["schema_version"] != 1
        or data["state"] != "active"
        or not isinstance(data["roots"], list)
        or any(
            not isinstance(entry, dict) or set(entry) != {"path", "shared_id"}
            or entry["shared_id"] is not None or not isinstance(entry["path"], str)
            or not valid_physical_path(entry["path"])
            for entry in data["roots"]
        )
        or len({entry["path"] for entry in data["roots"]}) != len(data["roots"])
    ):
        raise LedgerError("PROTECTED_ROOTS_STATE_INVALID", "The ledger is invalid or migration is in progress.")
    return data


@contextmanager
def writer_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(
        path.with_suffix(".lock"), os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600,
    )
    with os.fdopen(descriptor, "wb") as lock:
        if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
            raise LedgerError("PROTECTED_ROOTS_STATE_INVALID", "The ledger lock is not a regular file.")
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def save_ledger(path: Path, data: dict) -> None:
    descriptor, temporary = tempfile.mkstemp(prefix=".protected-roots.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(data, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def ledger_path_matches(path: Path, stored: Path) -> bool:
    return path == stored or matches_stored_directory(path, stored)


def physical_spelling(root: Path, suffix: tuple[str, ...]) -> Path:
    """Use directory-entry spelling for existing components and keep a missing suffix."""
    for index, name in enumerate(suffix):
        try:
            metadata = (root / name).lstat()
        except FileNotFoundError:
            return root.joinpath(*suffix[index:])
        wanted = unicodedata.normalize("NFC", name).casefold()
        alias = None
        try:
            with os.scandir(root) as entries:
                for entry in entries:
                    if entry.name == name:
                        alias = name
                        break
                    if (unicodedata.normalize("NFC", entry.name).casefold() == wanted
                            and os.path.samestat(entry.stat(follow_symlinks=False), metadata)):
                        alias = entry.name
        except PermissionError:
            # lstat already verified this component in a search-only directory.
            alias = name
        if alias is None:
            raise ReservationError("PATH_ANCHOR_UNKNOWN")
        root /= alias
    return root


def protected_path_match(path: Path, roots: list[dict]) -> tuple[str | None, str | None]:
    # The first matching ancestor is the most specific root. A missing leaf
    # still inherits the identity of its existing parent directory.
    for ancestor in (path, *path.parents):
        for entry in roots:
            root = Path(entry["path"])
            if ledger_path_matches(ancestor, root):
                suffix = path.relative_to(ancestor).parts
                return str(root), str(physical_spelling(root, suffix))
    return None, None


def execute(args, home: Path) -> dict:
    path = home / "protected-roots.json"
    if args.action in {"list", "status"}:
        data = read_ledger(path)
        if args.action == "status" and args.check_path is not None:
            key = normalize_folder(args.check_path, must_exist=False, check_only=True)
            data["match"], data["reservation_key"] = protected_path_match(Path(key), data["roots"])
        return data

    adding = args.action == "add"
    key = normalize_folder(args.path, must_exist=True) if adding else args.path
    broad = adding and any(same_filesystem_path(Path(key), root) for root in (Path.home(), home, Path("/tmp")))
    with writer_lock(path):
        data = read_ledger(path)
        roots = data["roots"]
        if not adding and any(entry["path"] == key for entry in roots):
            # Keep an exact-name removal available for a stale or replaced root.
            unmatched = [entry for entry in roots if entry["path"] != key]
        else:
            if not adding:
                key = normalize_folder(key, must_exist=False)
            unmatched = [entry for entry in roots if not ledger_path_matches(Path(key), Path(entry["path"]))]
        exists = len(unmatched) != len(roots)
        changed = exists if args.action == "remove" else not exists
        if changed:
            roots = unmatched if args.action == "remove" else [*roots, {"path": key, "shared_id": None}]
            data = {"schema_version": 1, "state": "active", "roots": roots}
            save_ledger(path, data)
    return {
        **data, "input_path": args.path, "normalized_path": key, "changed": changed,
        "warnings": ["BROAD_ROOT"] if broad else [],
    }


def main() -> int:
    parser = argparse.ArgumentParser(prog="agentstack-protected-roots", description=__doc__)
    parser.add_argument("--json", action="store_true")
    subparsers = parser.add_subparsers(dest="action", required=True)
    for action in ("list", "status", "add", "remove"):
        command = subparsers.add_parser(action)
        command.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
        if action == "status":
            command.add_argument("--check-path")
        elif action in {"add", "remove"}:
            command.add_argument("path")
    args = parser.parse_args()
    home = Path(os.environ.get("AGENTSTACK_HOME") or Path.home() / ".agentstack").expanduser()
    try:
        data = execute(args, home)
    except (OSError, ValueError) as exc:
        code = exc.code if isinstance(exc, LedgerError) else str(exc) if isinstance(exc, ReservationError) else "PROTECTED_ROOTS_STATE_INVALID"
        message = str(exc) if isinstance(exc, LedgerError) else "The ledger could not be read or written safely."
        error = {"ok": False, "error": {"code": code, "message": message}}
        print(json.dumps(error) if args.json else f"{code}: {message}", file=sys.stdout if args.json else sys.stderr)
        return 2
    if args.json:
        print(json.dumps({"ok": True, **data}, ensure_ascii=False))
    else:
        print(data["state"])
        if "normalized_path" in data:
            print(f"Input: {data['input_path']}")
            print(f"Protected path: {data['normalized_path']}")
        for entry in data["roots"]:
            print(entry["path"])
        for warning in data.get("warnings", []):
            print(f"{warning}: This entry covers the entire subtree shown above.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
