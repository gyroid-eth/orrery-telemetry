"""Read-only backfill of past worktree actors from Mail DB reservations and Git reflogs."""
from __future__ import annotations

from collections import OrderedDict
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
                     target_repo_key: str, cache: dict) -> tuple[Path, Path, str] | None:
    """Reuse worktree_actors._locate and unpushed_work._locate without duplicating gitdir checks."""
    loc = _actors._locate(static_dir, project, roots, None, cache)
    if not loc or loc["repo"] != target_repo_key:
        return None
    full = static_dir if Path(static_dir).is_absolute() else str(Path(project) / static_dir)
    place = wt.work._locate(full, roots)
    if not place or not place.git_dir:
        return None
    return place.folder, place.git_dir, loc["place"]


def _matches(pattern: str, rel_file: str) -> bool:
    if not pattern or not rel_file: return False
    if pattern == "**": return True
    if pattern.endswith("/"): return rel_file.startswith(pattern)
    if not _GLOB.search(pattern):
        return rel_file == pattern or rel_file.startswith(pattern + "/")
    if fnmatch.fnmatchcase(rel_file, pattern):
        return True
    if "**" in pattern:
        rx = re.escape(pattern).replace(r"\*\*/", "(?:.*/)?").replace(r"\*\*", ".*").replace(r"\*", "[^/]*").replace(r"\?", ".")
        return re.fullmatch(rx, rel_file) is not None
    return False


def _changed_files(common: Path, place, oids: list[str], deadline: float) -> tuple[dict[str, tuple[str, ...]], bool]:
    """Batch-fetch changed paths for shared-checkout and post-release disambiguation."""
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
    complete = len(missing) <= 256
    for start in range(0, min(len(missing), 256), 64):
        if time.monotonic() >= deadline - 0.05:
            complete = False
            break
        try:
            raw = history._git(place, deadline, "log", "--no-walk=unsorted", "--no-notes", "--name-only",
                               "--no-renames", "--root", "--format=%x00COMMIT:%H%x00", "-z", *missing[start:start + 64], "--")
        except wt._errors:
            complete = False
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
    return found, complete


def _reflog_stamp(git_dir: Path):
    try:
        st = os.lstat(git_dir / "logs" / "HEAD")
        return (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size) if stat.S_ISREG(st.st_mode) else None
    except OSError:
        return None


def _stamp(db_factory, project: str, deadline: float):
    with db_factory() as db:
        db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        row = db.execute(
            "SELECT COUNT(*), MAX(r.id), MAX(COALESCE(r.released_ts, '')) "
            "FROM file_reservations r JOIN projects p ON p.id=r.project_id WHERE p.human_key=?",
            (project,),
        ).fetchone()
        return tuple(row or ())


def _fetch_rows(db_factory, project: str, deadline: float):
    with db_factory() as db:
        db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        return db.execute(
            "SELECT r.agent_id, a.name, a.program, a.model, a.task_description, "
            "r.path_pattern, r.reason, r.created_ts, r.expires_ts, r.released_ts "
            "FROM file_reservations r JOIN projects p ON p.id=r.project_id "
            "JOIN agents a ON a.id=r.agent_id AND a.project_id=p.id "
            "WHERE p.human_key=? AND a.program!='peer-mail' ORDER BY r.id DESC LIMIT ?",
            (project, MAX_RESERVATIONS),
        ).fetchall()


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
    if post and files:
        # Post-release commits must match changed files of exactly one agent.
        owners = {r["agent_id"] for r in post for f in files if _matches(r["rel"], f)}
        if len(owners) == 1:
            aid = next(iter(owners))
            return next(r for r in post if r["agent_id"] == aid)
    return None


def load(db_factory, project: str, common: Path, place, roots: tuple[Path, ...],
         deadline: float, *, now: int | None = None) -> list[dict]:
    """Reconstruct confirmed reservation-backed actor rows for one repo."""
    if db_factory is None or not project:
        return []
    now_ts = int(time.time()) if now is None else now
    day_bucket, cutoff = now_ts // DAY, now_ts - WINDOW_DAYS * DAY
    repo_hash = _actors.repo_key(common)
    repo_key = (project, repo_hash)
    try:
        stamp = _stamp(db_factory, project, deadline)
    except (sqlite3.Error, OSError, ValueError, RuntimeError):
        return []

    # Fast path: 1-row DB stamp + cached logs/HEAD stat stamps avoid reading 2,048 rows.
    with _lock:
        cached = _cache.get(repo_key)
    if cached and cached[0] == stamp and cached[1] == day_bucket:
        c_stamps, c_dirs, c_rows = cached[2], cached[3], cached[4]
        if all(_reflog_stamp(gd) == c_stamps[ph] for ph, gd in c_dirs.items()):
            with _lock:
                _cache.move_to_end(repo_key)
            return [dict(r) for r in c_rows]

    try:
        raw_rows = _fetch_rows(db_factory, project, deadline)
    except (sqlite3.Error, OSError, ValueError, RuntimeError):
        return []
    if not raw_rows:
        with _lock:
            _cache[repo_key] = (stamp, day_bucket, {}, {}, [])
        return []

    loc_cache, by_place, complete = {}, {}, True
    for aid, name, program, model, desc, raw_pat, reason, created, expires, released in raw_rows:
        if time.monotonic() >= deadline - 0.05:
            complete = False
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
        resolved = _locate_checkout(static_dir, project, roots, repo_hash, loc_cache) if static_dir else None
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
        if complete:
            with _lock:
                _cache[repo_key] = (stamp, day_bucket, {}, {}, [])
        return []

    dag = _dag()
    reflog_stamps, git_dirs, events = {}, {}, {}
    for place_hash, (git_dir, _) in by_place.items():
        git_dirs[place_hash] = git_dir
        reflog_stamps[place_hash] = _reflog_stamp(git_dir)
        events[place_hash] = dag._reflog_events(git_dir) if reflog_stamps[place_hash] else ()

    pending, need_diff = [], set()
    for place_hash, (_, res_list) in by_place.items():
        last_boundary = 0
        for _, new_sha, at, kind in events[place_hash]:
            if kind != "commit":
                last_boundary = at
                continue
            if at < cutoff:
                continue
            active = [r for r in res_list if r["t_start"] <= at <= r["t_end"]]
            post = [] if active else [
                r for r in res_list
                if r["t_end"] < at <= r["t_end"] + POST_RELEASE_WINDOW and r["t_end"] >= last_boundary
            ]
            if not active and not post:
                continue
            if len({r["agent_id"] for r in active}) > 1 or post:
                need_diff.add(new_sha)
            pending.append((place_hash, new_sha, at, active, post))

    files_map, diff_complete = _changed_files(common, place, sorted(need_diff), deadline) if need_diff else ({}, True)
    complete = complete and diff_complete
    out_rows, seen = [], set()
    for place_hash, new_sha, at, active, post in pending:
        winner = _owner(active, post, files_map.get(new_sha))
        if not winner or (winner["agent_id"], new_sha) in seen:
            continue
        seen.add((winner["agent_id"], new_sha))
        pool = [r for r in (active or post) if r["agent_id"] == winner["agent_id"]]
        title = next((r["task"] for r in pool if r["explicit"] and r["task"]), "") or next((r["task"] for r in pool if r["task"]), "")
        loc = {"repo": repo_hash, "place": place_hash, "branch": None, "head_sha": new_sha}
        row = _actors._row(loc, project, winner["agent_id"], winner["agent"], "reserved", at, winner["program"], winner["model"])
        row["first_ts"] = min(winner["t_start"], at)
        row["resolved"] = True
        if title:
            row["task"] = title
        out_rows.append(row)

    if complete:
        with _lock:
            _cache[repo_key] = (stamp, day_bucket, reflog_stamps, git_dirs, out_rows)
            _cache.move_to_end(repo_key)
            while len(_cache) > 32:
                _cache.popitem(last=False)
    return [dict(r) for r in out_rows]


def exp_merges(db_factory, project: str, common: Path, place, nodes: list[dict], deadline: float) -> list[dict]:
    """Last-resort recovery for deleted exp/<Name> merges with unambiguous single-author side history."""
    cands = [(m[1], m[1][4:], n["parents"][0], n["parents"][1]) for n in nodes
             if len(n.get("parents") or ()) == 2 and (m := history._BRANCH.fullmatch(n.get("title") or ""))
             and m[1].startswith("exp/") and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", m[1][4:])]
    if not cands or not db_factory or not project or time.monotonic() >= deadline - 0.05:
        return []
    try:
        with db_factory() as db:
            db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
            roster = db.execute("SELECT a.id, a.name, a.program, a.model, a.task_description, a.inception_ts "
                                "FROM agents a JOIN projects p ON p.id=a.project_id "
                                "WHERE p.human_key=? AND a.program!='peer-mail'", (project,)).fetchall()
    except (sqlite3.Error, OSError, ValueError, RuntimeError):
        return []
    by_name = {r[1]: r for r in roster}
    attributed = {n["oid"]: {a["name"] for a in n.get("actors", ())} for n in nodes if n.get("actors")}
    repo_hash, out, seen = _actors.repo_key(common), [], set()
    for branch, name, p1, p2 in cands:
        if name not in by_name or time.monotonic() >= deadline - 0.05:
            continue
        aid, _, program, model, desc, inception = by_name[name]
        born, others = _epoch(inception), set(by_name) - {name}
        try:
            raw = history._git(place, deadline, "log", "--no-notes", "-z", "--format=%H%x00%ct%x00%an", "-n", "65", p2, "^" + p1, "--")
        except wt._errors:
            continue
        parts = raw.removesuffix("\0").split("\0") if raw else []
        side = [(parts[i], int(parts[i + 1]), parts[i + 2]) for i in range(0, len(parts) - 2, 3) if history._SHA.fullmatch(parts[i])]
        if not side or len(side) > 64 or len({a for _, _, a in side}) != 1 or side[0][2] in others:
            continue
        if any(ts < born or attributed.get(oid, set()) - {name} for oid, ts, _ in side):
            continue
        task = _title("", desc)
        for oid, ts, _ in side:
            if oid not in attributed and oid not in seen:
                seen.add(oid)
                row = _actors._row({"repo": repo_hash, "place": _actors._digest(repo_hash, branch), "branch": branch, "head_sha": oid},
                                   project, aid, name, "reserved", ts, program or "", model or "")
                out.append({**row, "resolved": True, **({"task": task} if task else {})})
    return out
