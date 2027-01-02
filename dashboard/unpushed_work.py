"""Read a local agent's reserved worktrees once, when its card opens.

The launch directory can differ from the checkout where work remains. Use
reservation history, including released entries, and return display names only.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
import os
from pathlib import Path
import re
import stat
import subprocess
import time


HEADER = "X-Orrery-Unpushed-Work"
MAX_PLACES = 5
MAX_SHARED_NAMES = 3
GIT_TIMEOUT = 2.0
REQUEST_BUDGET = 5.0


@dataclass(frozen=True)
class _Place:
    folder: Path
    state: str
    git_dir: Path | None = None
    repository: str | None = None


def _boundary(path, roots):
    return next((root for root in roots if path.is_relative_to(root)), None)


def _git_pointer(file, prefix, roots):
    """A linked worktree's gitdir and commondir must also be in scope."""
    info = file.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > 4096:
        raise ValueError
    line = os.fsdecode(file.read_bytes()).rstrip("\r\n")
    if not line.startswith(prefix) or not line[len(prefix):]:
        raise ValueError
    target = Path(os.path.abspath(file.parent / line[len(prefix):]))
    if _boundary(target, roots) is None or target.resolve(strict=True) != target or not target.is_dir():
        raise ValueError
    return target


def _locate(pattern, roots):
    """Walk the literal part of a reservation without following links or expanding globs."""
    if not isinstance(pattern, str) or not pattern.isprintable():
        return None
    path = Path(pattern)
    if not path.is_absolute() or ".." in path.parts:
        return None
    glob = next((i for i, part in enumerate(path.parts) if re.search(r"[*?\[]", part)), None)
    if glob is not None:
        path = Path(*path.parts[:glob])
    boundary = _boundary(path, roots)
    if boundary is None:
        return None

    folder = boundary
    for part in path.relative_to(boundary).parts:
        child = folder / part
        leaf = child == path and glob is None
        try:
            mode = child.lstat().st_mode
        except FileNotFoundError:
            if leaf:  # the file itself need not exist
                break
            return _Place(child, "missing")
        if stat.S_ISLNK(mode):
            return None
        if stat.S_ISDIR(mode):
            folder = child
        elif leaf:
            break
        else:
            return None

    candidate = folder
    while True:
        marker = candidate / ".git"
        try:
            mode = marker.lstat().st_mode
        except FileNotFoundError:
            if candidate == boundary:
                return _Place(folder, "not_git")
            candidate = candidate.parent
            continue
        git_dir = marker if stat.S_ISDIR(mode) else _git_pointer(marker, "gitdir: ", roots)
        common = git_dir
        if os.path.lexists(git_dir / "commondir"):
            common = _git_pointer(git_dir / "commondir", "", roots)
        if (common / "objects").is_symlink() or os.path.lexists(common / "objects/info/alternates"):
            return None
        return _Place(candidate, "git", git_dir, common.parent.name if common.name == ".git" else None)


# The Antigravity launcher writes these into each worktree it creates.
_LAUNCHER_FILES = ("/.agents/.gitignore", "/.agents/hooks.json", "/.agents/mcp_config.json",
                   "/.agents/rules/orrery-tool-refusals.md")


def _uncommitted(git):
    # A status refresh can run a clean/process driver. A configured driver
    # such as Git LFS need not make unrelated checkouts unreadable.
    try:
        names = git("config", "--null", "--name-only", "--get-regexp", r"^filter\..*\.(clean|process)$")
    except subprocess.CalledProcessError as exc:
        if exc.returncode != 1:
            raise
        names = b""
    drivers = set()
    for name in filter(None, names.split(b"\0")):
        match = re.fullmatch(rb"filter\.([a-zA-Z0-9_.-]+)\.(clean|process)", name)
        if not match:
            return None
        drivers.add(match[1].decode("ascii"))
    if drivers and git("ls-files", "--", *(f":(top,attr:filter={driver})" for driver in sorted(drivers))):
        return None
    status = git("status", "--porcelain", "--untracked-files=normal", "--ignore-submodules=all")
    if not status:
        return False
    if any(not line.startswith(b"?? .agents/") for line in status.splitlines()):
        return True
    return bool(git("ls-files", "--others", "--exclude-standard",
                    *(f"--exclude={name}" for name in _LAUNCHER_FILES), "--", ".agents/"))


def _git_reader(place, deadline):
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="",
               GIT_TERMINAL_PROMPT="0", LC_ALL="C")

    def git(*args):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        done = subprocess.run(
            ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false",
             "-C", str(place.folder), f"--git-dir={place.git_dir}", f"--work-tree={place.folder}", *args],
            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            check=True, timeout=min(GIT_TIMEOUT, remaining))
        if done.stderr and not done.stdout:
            # Git skips a folder it cannot read with a warning and exit 0, so
            # an empty answer means unknown. Never pass on the path it names.
            raise OSError
        return done.stdout
    return git


def _inspect(place, deadline):
    row = {"folder": place.folder.name, "state": place.state, "unpushed": None, "uncommitted": None}
    if place.git_dir is None:
        return row
    git = _git_reader(place, deadline)

    try:
        if not git("remote").strip():
            row["state"] = "no_remote"
        elif not git("for-each-ref", "--count=1", "--format=%(objectname)", "refs/remotes/").strip():
            row["state"] = "no_remote_refs"
        else:
            row["unpushed"] = int(git("rev-list", "--count", "HEAD", "--not", "--remotes"))
    except (OSError, ValueError, subprocess.SubprocessError):
        row["state"] = "unavailable"
    try:
        row["uncommitted"] = _uncommitted(git)
    except (OSError, subprocess.SubprocessError):
        pass  # The commit count is still useful.
    return row


def _shared(db, agent_id, project_id, place, locate):
    if place.git_dir is None:
        return []
    root = str(place.folder)
    names = {}
    for name, pattern in db.execute(
            "SELECT a.name, r.path_pattern FROM file_reservations r JOIN agents a ON a.id = r.agent_id "
            "WHERE r.project_id = ? AND a.project_id = r.project_id AND r.agent_id != ? "
            "AND a.program != 'peer-mail' AND (r.path_pattern = ? OR instr(r.path_pattern, ?) = 1) "
            "GROUP BY a.name, r.path_pattern ORDER BY MAX(r.id) DESC",
            (project_id, agent_id, root, root + os.sep)):
        if name not in names and locate(pattern) == place:
            names[name] = True
    return list(names)


def collect(open_mail, project, name, allowed_roots):
    """Resolve the owner and its reservations in one read-only Mail snapshot."""
    deadline = time.monotonic() + REQUEST_BUDGET
    roots = sorted(map(Path, allowed_roots), key=lambda root: len(root.parts), reverse=True)

    @lru_cache(maxsize=512)
    def locate(pattern):
        if time.monotonic() >= deadline:
            raise TimeoutError
        try:
            return _locate(pattern, roots)
        except (OSError, RuntimeError, ValueError):
            return None

    with open_mail() as db:
        if not db.in_transaction:
            db.execute("BEGIN")
        db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        # A name shared across projects does not identify a unique roster row.
        owners = db.execute(
            "SELECT a.id, a.project_id, p.human_key, a.program FROM agents a "
            "JOIN projects p ON p.id = a.project_id WHERE a.name = ? COLLATE BINARY LIMIT 2", (name,)
        ).fetchall()
        if len(owners) != 1:
            return None
        agent_id, project_id, key, program = owners[0]
        if not project or key != project or program == "peer-mail":
            return None
        places = {}
        unchecked = False
        for (pattern,) in db.execute(
                "SELECT path_pattern FROM file_reservations WHERE project_id = ? AND agent_id = ? "
                "GROUP BY path_pattern ORDER BY MAX(id) DESC", (project_id, agent_id)):
            place = locate(pattern)
            if place is not None and place.folder.name:
                places[place] = True
            else:
                unchecked = True
        shown = list(places)[:MAX_PLACES]
        shared = [_shared(db, agent_id, project_id, place, locate) for place in shown]

    # Do not hold the Mail snapshot open while waiting for Git.
    rows = []
    folders = [place.folder.name for place in shown]
    for place, names in zip(shown, shared):
        row = _inspect(place, deadline)
        row["repository"] = place.repository if folders.count(row["folder"]) > 1 else None
        row["shared_with"] = names[:MAX_SHARED_NAMES]
        row["shared_more"] = len(names) - len(row["shared_with"])
        rows.append(row)
    return {"ok": True, "name": name, "known": bool(rows), "source": "file_reservations",
            "places": rows, "more": len(places) - len(rows), "unchecked": unchecked,
            "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
