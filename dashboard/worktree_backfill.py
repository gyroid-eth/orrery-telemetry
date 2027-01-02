"""Read-only backfill of past worktree actors from Mail DB reservations and Git reflogs."""
from __future__ import annotations

from collections import OrderedDict, defaultdict
from datetime import datetime, timezone
import fnmatch
import os
from pathlib import Path
import re
import sqlite3
import stat
import threading
import time

if __package__:
    from . import worktree_history as history, worktrees as wt
else:
    import worktree_history as history, worktrees as wt
try:
    import worktree_actors as _actors
except ImportError:
    from agentstack_mail import worktree_actors as _actors

DAY, WINDOW_DAYS, MAX_RESERVATIONS, POST_RELEASE_WINDOW = 86400, 30, 2048, 86400
_GLOB = re.compile(r"[*?\[]")
_lock, _cache, _diff_files = threading.Lock(), OrderedDict(), OrderedDict()


def _dag():
    if __package__:
        from . import worktree_dag
        return worktree_dag
    import worktree_dag
    return worktree_dag


def _epoch(value) -> int:
    if not isinstance(value, str) or not value:
        return 0
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return 0
    return int((dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp())


def _title(reason: str, desc: str = "") -> str:
    if t := _actors.task_title(reason):
        return t
    text = desc.strip() if isinstance(desc, str) else ""
    return _actors.task_title("Task: " + text) if text and "\n" not in text and "\r" not in text and len(text) <= 72 else ""


def _static_prefix(pattern: str) -> str:
    m = _GLOB.search(pattern)
    if not m:
        return pattern
    slash = pattern.rfind("/", 0, m.start())
    return (pattern[:slash] or ("/" if pattern.startswith("/") else "")) if slash >= 0 else ""


def _locate_checkout(static_dir: str, project: str, roots: tuple[Path, ...],
                     target_common: Path, cache: dict) -> tuple[Path, Path, str] | None:
    """Validate via worktree_actors._locate, then return (root, git_dir, place_key)."""
    loc = _actors._locate(static_dir, project, roots, None, cache)
    if not loc or loc["repo"] != _actors.repo_key(target_common):
        return None
    cur = Path(static_dir) if Path(static_dir).is_absolute() else Path(project) / static_dir
    while not os.path.lexists(cur) and cur.parent != cur:
        cur = cur.parent
    if not os.path.lexists(cur):
        return None
    cur = cur if stat.S_ISDIR(cur.lstat().st_mode) else cur.parent
    while _actors._inside(cur, roots):
        marker = cur / ".git"
        if os.path.lexists(marker):
            mode = marker.lstat().st_mode
            if stat.S_ISDIR(mode):
                return cur, marker, loc["place"]
            prefix, _, target = _actors._read(marker).partition(": ") if stat.S_ISREG(mode) else ("", "", "")
            return (cur, Path(os.path.abspath(cur / target)), loc["place"]) if prefix == "gitdir" and target else None
        if cur.parent == cur:
            break
        cur = cur.parent
    return None


def _matches(pattern: str, rel_file: str) -> bool:
    if not pattern or not rel_file:
        return False
    if pattern == "**":
        return True
    if pattern.endswith("/"):
        return rel_file.startswith(pattern)
    if not _GLOB.search(pattern):
        return rel_file == pattern or rel_file.startswith(pattern + "/")
    if fnmatch.fnmatchcase(rel_file, pattern):
        return True
    if "**" in pattern:
        rx = re.escape(pattern).replace(r"\*\*/", "(?:.*/)?").replace(r"\*\*", ".*").replace(r"\*", "[^/]*").replace(r"\?", ".")
        return re.fullmatch(rx, rel_file) is not None
    return False


def _changed_files(common: Path, place, oids: list[str], deadline: float) -> dict[str, tuple[str, ...]]:
    """Batch-fetch changed paths for shared-checkout disambiguation only."""
    found, missing, prefix = {}, [], str(common)
    with _lock:
        for oid in oids:
            if not history._SHA.fullmatch(oid):
                continue
            if (cached := _diff_files.get((prefix, oid))) is not None:
                _diff_files.move_to_end((prefix, oid))
                found[oid] = cached
            else:
                missing.append(oid)
    for start in range(0, min(len(missing), 256), 64):
        if time.monotonic() >= deadline - 0.05:
            break
        try:
            raw = history._git(place, deadline, "log", "--no-walk=unsorted", "--no-notes", "--name-only",
                               "--no-renames", "--root", "--format=%x00COMMIT:%H%x00", "-z", *missing[start:start + 64], "--")
        except wt._errors:
            break
        cur, nl, buckets = None, False, {}
        for tok in raw.split("\0"):
            if not tok:
                continue
            if tok.startswith("COMMIT:") and history._SHA.fullmatch(tok[7:]):
                cur, nl = tok[7:], True
                buckets.setdefault(cur, [])
            elif cur is not None:
                tok, nl = (tok.removeprefix("\n"), False) if nl else (tok, False)
                if tok:
                    buckets[cur].append(tok)
        with _lock:
            for oid, files in buckets.items():
                found[oid] = _diff_files[(prefix, oid)] = tuple(files)
                _diff_files.move_to_end((prefix, oid))
            while len(_diff_files) > 2048:
                _diff_files.popitem(last=False)
    return found


def _fetch(db_factory, project: str, deadline: float):
    try:
        with db_factory() as db:
            db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
            stamp = db.execute(
                "SELECT COUNT(*), MAX(r.id), MAX(COALESCE(r.released_ts, '')) "
                "FROM file_reservations r JOIN projects p ON p.id=r.project_id WHERE p.human_key=?",
                (project,),
            ).fetchone()
            rows = db.execute(
                "SELECT r.agent_id, a.name, a.program, a.model, a.task_description, "
                "r.path_pattern, r.reason, r.created_ts, r.expires_ts, r.released_ts "
                "FROM file_reservations r JOIN projects p ON p.id=r.project_id "
                "JOIN agents a ON a.id=r.agent_id AND a.project_id=p.id "
                "WHERE p.human_key=? AND a.program!='peer-mail' ORDER BY r.id DESC LIMIT ?",
                (project, MAX_RESERVATIONS),
            ).fetchall()
            return tuple(stamp or ()), rows
    except (sqlite3.Error, OSError, ValueError, RuntimeError):
        return None, []


def _owner(active: list[dict], post: list[dict], files: tuple[str, ...] | None) -> dict | None:
    if active:
        if len({r["agent_id"] for r in active}) == 1:
            return active[0]
        if not files:
            return None
        matched = set()
        for path in files:
            owners = {r["agent_id"] for r in active if _matches(r["rel"], path)}
            if not owners:
                return None
            matched.update(owners)
        return next((r for r in active if r["agent_id"] == next(iter(matched))), None) if len(matched) == 1 else None
    return post[0] if post and len({r["agent_id"] for r in post}) == 1 else None


def load(db_factory, project: str, common: Path, place, roots: tuple[Path, ...],
         deadline: float, *, now: int | None = None) -> tuple[list[dict], dict[str, str], dict]:
    """Reconstruct reservation-backed actor rows for one repo. Returns (rows, tasks, stats)."""
    t0 = time.perf_counter()
    now_ts = int(time.time()) if now is None else now
    cutoff = now_ts - WINDOW_DAYS * DAY
    stats = {"matched": 0, "cache_hit": False, "db_ms": 0.0}
    if db_factory is None or not project:
        return [], {}, stats
    stamp, raw_rows = _fetch(db_factory, project, deadline)
    stats["db_ms"] = round((time.perf_counter() - t0) * 1000, 2)
    if stamp is None or not raw_rows:
        return [], {}, stats

    repo_hash, loc_cache, by_place = _actors.repo_key(common), {}, {}
    for aid, name, program, model, desc, raw_pat, reason, created, expires, released in raw_rows:
        if time.monotonic() >= deadline - 0.05:
            break
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", name or ""):
            continue
        t_start, t_exp, t_rel = _epoch(created), _epoch(expires), _epoch(released) if released else 0
        t_end = (min(t_rel, t_exp) if t_exp else t_rel) if t_rel else (min(t_exp, now_ts) if t_exp else t_start)
        pat = (raw_pat or "").strip()
        if t_start <= 0 or t_end < cutoff or t_end < t_start or not pat or not pat.isprintable() or "\x00" in pat:
            continue
        if "\\" in pat and not pat.startswith("/"):
            pat = pat.replace("\\", "/")
        static_dir = _static_prefix(pat)
        resolved = _locate_checkout(static_dir, project, roots, common, loc_cache) if static_dir else None
        if not resolved:
            continue
        root, git_dir, place_hash = resolved
        full = os.path.abspath(Path(pat) if Path(pat).is_absolute() else Path(project) / pat)
        base = str(root)
        rel = "**" if full == base else full[len(base) + 1:] if full.startswith(base + "/") else ""
        if not rel:
            continue
        explicit = _actors.task_title(reason)
        by_place.setdefault(place_hash, (git_dir, []))[1].append({
            "agent_id": aid, "agent": name, "program": program or "", "model": model or "",
            "task": explicit or _title("", desc), "explicit": bool(explicit),
            "t_start": t_start, "t_end": t_end, "rel": rel,
        })
    if not by_place:
        return [], {}, stats

    dag, reflog_stamps, events = _dag(), {}, {}
    for place_hash, (git_dir, _) in by_place.items():
        try:
            st = os.lstat(git_dir / "logs" / "HEAD")
            reflog_stamps[place_hash] = (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size) if stat.S_ISREG(st.st_mode) else None
        except OSError:
            reflog_stamps[place_hash] = None
        events[place_hash] = dag._reflog_events(git_dir) if reflog_stamps[place_hash] else ()

    cache_key = (project, repo_hash, stamp, tuple(sorted(reflog_stamps.items())))
    with _lock:
        if cache_key in _cache:
            _cache.move_to_end(cache_key)
            stats["cache_hit"] = True
            return (*_cache[cache_key], stats)

    pending, need_diff = [], set()
    for place_hash, (_, res_list) in by_place.items():
        last_boundary = 0
        for old_sha, new_sha, at, kind in events[place_hash]:
            if kind != "commit":
                last_boundary = at
                continue
            if at < cutoff:
                continue
            active = [r for r in res_list if r["t_start"] <= at <= r["t_end"]]
            post = []
            if not active:
                post = [r for r in res_list if r["t_end"] < at <= r["t_end"] + POST_RELEASE_WINDOW and r["t_end"] >= last_boundary]
                if post:
                    latest = max(post, key=lambda x: x["t_end"])
                    post = [r for r in post if r["t_end"] == latest["t_end"] or r["agent_id"] == latest["agent_id"]]
            if not active and not post:
                continue
            if len({r["agent_id"] for r in active}) > 1:
                need_diff.add(new_sha)
            pending.append((place_hash, old_sha, new_sha, at, active, post))

    files_map = _changed_files(common, place, sorted(need_diff), deadline) if need_diff else {}
    out_rows, tasks_by_oid, seen = [], defaultdict(set), set()
    for place_hash, old_sha, new_sha, at, active, post in pending:
        winner = _owner(active, post, files_map.get(new_sha))
        if not winner or (winner["agent_id"], new_sha) in seen:
            continue
        seen.add((winner["agent_id"], new_sha))
        pool = [r for r in (active or post) if r["agent_id"] == winner["agent_id"]]
        title = next((r["task"] for r in pool if r["explicit"] and r["task"]), "") or next((r["task"] for r in pool if r["task"]), "")
        progressed = bool(old_sha and old_sha != new_sha and old_sha.strip("0"))
        loc = {"repo": repo_hash, "place": place_hash, "branch": None, "head_sha": old_sha if progressed else new_sha}
        row = _actors._row(loc, project, winner["agent_id"], winner["agent"], "reserved", at, winner["program"], winner["model"])
        # Clamp last_ts to commit time so next-commit inference cannot bleed across sibling commits.
        # end_sha != head_sha seeds cherry-pick/rebase twin matching.
        row["first_ts"] = min(winner["t_start"], at)
        if progressed:
            row["end_sha"] = new_sha
        if title:
            row["task"] = title
            tasks_by_oid[new_sha].add(title)
        out_rows.append(row)
        stats["matched"] += 1

    task_map = {oid: next(iter(ts)) for oid, ts in tasks_by_oid.items() if len(ts) == 1}
    with _lock:
        _cache[cache_key] = (out_rows, task_map)
        _cache.move_to_end(cache_key)
        while len(_cache) > 32:
            _cache.popitem(last=False)
    return out_rows, task_map, stats
