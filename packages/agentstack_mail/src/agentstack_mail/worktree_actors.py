"""Local observations of worktree reservations and visits. Neither proves authorship."""
from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import re
import stat
import tempfile
import threading
import time
from collections import OrderedDict
from pathlib import Path

LIMIT = 4 << 20
ROWS = 8192
DAY = 86400
FILE = "worktree-actors.json"
_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_MODEL = re.compile(r"[a-zA-Z0-9_.:+-]+(?:/[a-zA-Z0-9_.:+-]+)?")
_guard = threading.Lock()
_grants = OrderedDict()
_next_warning = 0


def _digest(*values):
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()


def repo_key(common):
    return _digest(os.path.realpath(common))


def _inside(path, roots):
    return any(path.is_relative_to(root) for root in roots)


def _physical(path):
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError
    for item in (*reversed(path.parents), path):
        if stat.S_ISLNK(item.lstat().st_mode):
            raise ValueError
    return path


def _read(path, limit=4096):
    _physical(path.parent)
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise ValueError
        data = f.read(limit + 1)
    if len(data) > limit:
        raise ValueError
    return data.decode().removesuffix("\n")


def _branch(name):
    return (isinstance(name, str) and 0 < len(name) <= 1024 and name.isprintable()
            and not re.search(r"[ ~^:?*\\\[]|\.\.|@\{|//|^[-.]|/\.|[./]$|\.lock(/|$)", name))


def _version(common, ref):
    try:
        try:
            value = _read(common / ref)
        except FileNotFoundError:
            packed = _read(common / "packed-refs", 2 << 20)
            value, = [s.split(" ", 1)[0] for s in packed.splitlines() if s.partition(" ")[2] == ref]
        return value if _SHA.fullmatch(value) else None
    except (OSError, ValueError):
        return None


def _checkout(directory, roots, managed):
    _physical(directory)
    while _inside(directory, roots) or (managed and directory.is_relative_to(managed)):
        marker = directory / ".git"
        try:
            mode = marker.lstat().st_mode
        except FileNotFoundError:
            if directory.parent == directory:
                return None
            directory = directory.parent
            continue
        git = common = marker
        if stat.S_ISREG(mode):
            prefix, _, target = _read(marker).partition(": ")
            if prefix != "gitdir" or not target or not target.isprintable():
                return None
            git = Path(os.path.abspath(directory / target))
            if not _inside(git, roots):
                return None
            _physical(git)
            common = git.parent.parent
            if (git.parent != common / "worktrees"
                    or _read(git / "commondir") not in ("../..", str(common))
                    or Path(os.path.abspath(git / _read(git / "gitdir"))) != marker):
                return None
        elif not stat.S_ISDIR(mode):
            return None
        if not _inside(common, roots) or common.name != ".git":
            return None
        info = _physical(git).stat()
        head = _read(git / "HEAD")
        branch = None
        if head.startswith("ref: refs/heads/"):
            branch = head[len("ref: refs/heads/"):]
            if not _branch(branch):
                return None
            sha = _version(common, head[5:])
            if sha != _version(common, head[5:]):
                sha = None
        elif _SHA.fullmatch(head):
            sha = head
        else:
            return None
        if head != _read(git / "HEAD"):
            return None
        place = _digest(str(git), info.st_dev, info.st_ino, getattr(info, "st_birthtime", None))
        return dict(repo=repo_key(common), place=place, branch=branch, head_sha=sha)


def _locate(raw, project, roots, managed, cache, visit=False):
    try:
        if not raw or not raw.isprintable() or any(c in raw for c in "*?[]"):
            return None
        path = Path(raw)
        if not path.is_absolute():
            if visit or not Path(project).is_absolute() or not _inside(Path(project), roots):
                return None
            path = Path(project) / path
        if ".." in path.parts or not (_inside(path, roots) or (managed and path.is_relative_to(managed))):
            return None
        directory = path
        if not visit:
            try:
                mode = path.lstat().st_mode
                if stat.S_ISLNK(mode):
                    return None
                if not stat.S_ISDIR(mode):
                    directory = path.parent
            except FileNotFoundError:
                directory = path.parent
        if directory not in cache:
            cache[directory] = _checkout(directory, roots, managed)
        return cache[directory]
    except (OSError, ValueError, RuntimeError):
        return None


def _row(location, project, agent_id, name, kind, ts, program, model, provider="", locality=""):
    if not project or not agent_id or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", name):
        raise ValueError
    def token(value):
        return value if isinstance(value, str) and len(value) <= 120 and _MODEL.fullmatch(value) else ""
    return dict(location, actor=_digest(project, agent_id), agent=name, kind=kind,
                first_ts=ts, last_ts=ts, program=token(program), model=token(model),
                provider=token(provider), locality="local" if locality == "local" else "")


def task_title(reason):
    """Only an explicit display label, never a free-form reason or launch prompt."""
    if not isinstance(reason, str):
        return ""
    match = re.fullmatch(r"Task: ([^\r\n]{1,72})", reason)
    if not match:
        return ""
    text = match[1].strip()
    if not text.isprintable() or re.search(
            r"[/\\@=]|[a-z]:|(?:key|token|secret|password|authorization|bearer)\b|"
            r"gh[pousr]_|github_pat_|\bsk-|[a-z0-9_+.-]{32,}", text, re.I):
        return ""
    return text


def _valid(row):
    return (isinstance(row, dict) and row.get("kind") in ("reserved", "visited")
            and ("task" not in row or (isinstance(row["task"], str) and row["task"]
                                      and task_title("Task: "+row["task"]) == row["task"]))
            and set(row) - {"end_sha", "task"} == {"repo", "place", "branch", "head_sha", "actor", "agent",
                                         "kind", "first_ts", "last_ts", "program", "model", "provider", "locality"}
            and all(isinstance(row[k], str) and re.fullmatch("[0-9a-f]{64}", row[k])
                    for k in ("repo", "place", "actor"))
            and all(type(row[k]) is int for k in ("first_ts", "last_ts"))
            and 0 <= row["first_ts"] <= row["last_ts"]
            and (row["branch"] is None or _branch(row["branch"]))
            and all(row.get(k) is None or (isinstance(row[k], str) and _SHA.fullmatch(row[k]))
                    for k in ("head_sha", "end_sha"))
            and all(isinstance(row[k], str) and len(row[k]) <= 128 and
                    (not row[k] or _MODEL.fullmatch(row[k])) for k in
                    ("agent", "program", "model", "provider", "locality")))


def _private(st, directory=False):
    if (st.st_uid != os.getuid() or st.st_mode & 0o077 or
            not (stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode) and st.st_nlink == 1)):
        raise ValueError


def _load(path):
    try:
        _private(path.lstat())
    except FileNotFoundError:
        return []
    try:
        doc = json.loads(_read(path, LIMIT))
    except (UnicodeError, json.JSONDecodeError):
        return None
    if isinstance(doc, dict) and doc.get("v", 1) != 1:
        raise ValueError
    return doc["rows"] if isinstance(doc, dict) and isinstance(doc.get("rows"), list) else None


def observations(runtime, generation=None):
    """Read without creating files. The caller filters expiry even on cache hits."""
    path = _physical(Path(runtime)) / FILE
    _private(path.parent.stat(), directory=True)
    st = path.lstat()
    _private(st)
    version = (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size)
    if version == generation:
        return version, None
    return version, [r for r in (_load(path) or [])[-ROWS:] if _valid(r)]


def _save(path, rows):
    if not rows:
        path.unlink(missing_ok=True)
        return
    encoded = []
    size = 20
    for row in sorted(rows, key=lambda r: (r["kind"] == "reserved", r["last_ts"]), reverse=True):
        data = json.dumps(row, separators=(",", ":")).encode()
        size += len(data) + 1
        if size > LIMIT or len(encoded) >= ROWS:
            break
        encoded.append(data)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(b'{"v":1,"rows":[' + b",".join(reversed(encoded)) + b"]}")
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def _update(runtime, now, change=None):
    path = _physical(Path(runtime)) / FILE
    _private(path.parent.stat(), directory=True)
    if change is None and not os.path.lexists(path):
        return
    fd = os.open(str(path) + ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "r+b") as lock:
        _private(os.fstat(fd))
        deadline = time.monotonic() + .05
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(.002)
        old = _load(path)
        rows = [r.copy() for r in old or () if _valid(r) and r["last_ts"] > now - 30 * DAY]
        if change:
            change(rows)
        if (rows != old or len(rows) > ROWS) and (old is not None or rows):
            _save(path, rows)


def _warning():
    global _next_warning
    if time.monotonic() >= _next_warning:
        logging.warning("Worktree observation unavailable")
        _next_warning = time.monotonic() + 60


def purge(runtime):
    try:
        _update(runtime, int(time.time()))
    except Exception:
        _warning()


def _append(rows, row, duplicate=False):
    for prior in reversed(rows):
        if all(prior[k] == row[k] for k in ("actor", "kind", "place")):
            if (prior["first_ts"] // DAY == row["first_ts"] // DAY and
                    prior.get("task") == row.get("task") and
                    all(prior[k] == v for k, v in row.items() if k not in ("first_ts", "last_ts"))):
                if not duplicate:
                    prior["last_ts"] = max(prior["last_ts"], row["last_ts"])
                return prior
            break
    rows.append(row)
    return row


def _identity(row):
    return tuple(row[k] for k in ("actor", "place", "branch", "head_sha", "first_ts", "program", "model"))


def reservations(runtime, roots, managed, project, agent_id, name, program, model, entries, release=False, reason=""):
    """Only actual grants can start an observation. Release joins by process-local ID."""
    try:
        now = int(time.time())
        cache, batch = {}, {}
        for rid, raw in entries:
            loc = _locate(raw, project, roots, managed, cache)
            if rid and loc:
                batch.setdefault(tuple(loc.values()), (loc, []))[1].append((runtime, project, agent_id, rid))
        if not batch:
            return
        updates = {}

        def change(rows):
            for loc, keys in batch.values():
                row = _row(loc, project, agent_id, name, "reserved", now, program, model)
                if release:
                    starts = {_grants[k] for k in keys if k in _grants}
                    for saved in rows:
                        if saved["kind"] == "reserved" and _identity(saved) in starts and all(
                                saved[k] == row[k] for k in ("actor", "place", "repo", "branch")):
                            if loc["branch"] is None and loc["head_sha"] != saved["head_sha"]:
                                continue
                            saved["last_ts"] = max(now, saved["last_ts"])
                            if loc["head_sha"]:
                                saved["end_sha"] = loc["head_sha"]
                else:
                    if title := task_title(reason):
                        row["task"] = title
                    saved = _append(rows, row, duplicate=all(k in _grants for k in keys))
                    updates.update(dict.fromkeys(keys, _identity(saved)))

        if not _guard.acquire(timeout=.05):
            _warning()
            return
        try:
            _update(runtime, now, change)
            for _, keys in batch.values():
                for key in keys:
                    _grants.pop(key, None)
            _grants.update(updates)
            while len(_grants) > 4096:
                _grants.popitem(last=False)
        finally:
            _guard.release()
    except Exception:
        _warning()


class Visits:
    """One monitor's bounded snapshot. No filesystem checks on an unchanged tick."""

    def __init__(self):
        self.active = {}
        self.last = 0
        self.snapshot = None

    def sample(self, runtime, roots, managed, current):
        now = int(time.time())
        if self.last // DAY == now // DAY and self.snapshot == current:
            self.last = now
            return
        self.snapshot = None
        changed = {}
        ended = []
        for name, (key, row, retry) in list(self.active.items()):
            if current.get(name) != key or self.last // DAY != now // DAY:
                if row:
                    ended.append(dict(row, last_ts=self.last))
                del self.active[name]
        self.last = now
        for name, key in current.items():
            if len(changed) + len(self.active) >= 4096 and name not in self.active:
                break
            previous = self.active.get(name)
            if previous and (previous[1] or now < previous[2]):
                continue
            changed[name] = key
        if not changed and not ended:
            return
        started = {}
        if changed:
            allowed = tuple(map(Path, roots()))
            extra = Path(os.path.realpath(managed()))
            cache = {}
            for name, key in changed.items():
                project, aid, _, cwd, program, model, provider, locality, _ = key
                self.active[name] = (key, None, now + 60)
                loc = _locate(cwd, project, allowed, extra, cache, visit=True)
                if loc:
                    started[name] = _row(loc, project, aid, name, "visited", now,
                                         program, model, provider, locality)
        if started or ended:
            def change(rows):
                for row in ended:
                    _append(rows, row)
                rows.extend(started.values())
            _update(runtime, now, change)
            for name, row in started.items():
                self.active[name] = (changed[name], row, 0)
        if len(self.active) == len(current) and all(v[1] for v in self.active.values()):
            self.snapshot = current.copy()


def match_history(rows, repo, branch, previous, merged, unique, *, base=None, single=False):
    """One verified merge window. unique contains only unambiguous P1..P2 revisions.

    For a single-parent change supply just its own SHA. Never guess branch names.
    """
    if previous >= merged:
        return []
    candidates = [r for r in rows if r["repo"] == repo and previous < r["first_ts"]
                  <= r["last_ts"] <= merged and (not branch or r["branch"] in (branch, None))]
    exact = [r for r in candidates if (r["head_sha"] and r["head_sha"] in unique)
             or (r["branch"] is not None and r.get("end_sha") and r["end_sha"] in unique)]
    if single or not branch or not base or any(r["kind"] == "reserved" for r in exact):
        return exact
    named = [r for r in candidates if r["branch"] == branch]
    if len({r["place"] for r in named}) != 1:
        return exact
    # An exact visit does not supersede a reservation made before editing.
    reserved = [r for r in named if r["kind"] == "reserved" and r["head_sha"] == base
                and r.get("end_sha", base) == base]
    return reserved + exact


def match_bundle(rows, repo, merges):
    """Internal merges in first-parent order, excluding the outer integrator."""
    return [match_history(rows, repo, **merge) for merge in merges]
