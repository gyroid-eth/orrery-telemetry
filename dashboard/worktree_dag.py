"""Bounded, request-driven Git graph pages for the Worktrees view."""
from collections import OrderedDict, defaultdict
from dataclasses import dataclass, replace
import hashlib
import json
import os
import re
import stat
import threading
import time

if __package__:
    from . import worktrees as wt, worktree_history as history
else:
    import worktrees as wt
    import worktree_history as history

TIPS = 20
POINTS = 2000
FIRST_POINTS = 384
_walks = OrderedDict()
PROBES = 3
_pages = OrderedDict()
_details = OrderedDict()
_checks = OrderedDict()
_reflogs = OrderedDict()
_commit_keys = OrderedDict()
_remotes = OrderedDict()
_places = OrderedDict()
_guard = threading.Lock()
_REFLOG_TAIL = 128 * 1024
_MAX_COMMIT_LAG = 86400
_PLACE_WALK = 2000


@dataclass(frozen=True)
class Source:
    scope: tuple
    export: bool
    common: object
    place: object
    repo: dict
    key: object
    trees: dict
    pending: tuple = ()
    frontier: tuple = ()
    owners: tuple = ()
    inspect: tuple = ()
    reader: tuple = ()
    launches: tuple = ()


def _grant(source):
    if source.inspect or source.reader:
        # Avoid serializing the full checkout inventory once per merge.
        token = wt._id("detail", source.scope, source.export, source.common, source.place,
                       source.repo["id"], source.owners, source.inspect, source.reader)
        source = replace(source, trees={}, pending=(), frontier=(), launches=())
    else:
        token = wt._id("graph", source.scope, source.export, source.common, source.repo,
                       source.trees, source.pending, source.frontier, source.owners, source.launches)
    with _guard:
        table = _details if source.inspect or source.reader else _pages
        table[token] = time.monotonic() + 300, source
        table.move_to_end(token)
        while len(table) > (8192 if table is _details else 512):
            table.popitem(last=False)
    return token


def issue(scope, export, common, place, repo, key, trees, owners=(), launches=()):
    return _grant(Source(scope, export, common, place, repo, key, {t["id"]: t for t in trees},
                         owners=owners, launches=launches))


def resolve(scope, export, repo, token):
    with _guard:
        until, src = _pages.get(token) or _details.get(token, (0, None))
        if until > time.monotonic() and (src.scope, src.export, src.repo["id"]) == (scope, export, repo):
            return src


def inventory(src, roots, deadline, stamp):
    """One ref listing plus validated physical checkouts. No status, fetch or mutation."""
    common = src.common
    raw, listing = wt._git_inventory(src.place, common, deadline, src.scope, src.export, stamp)
    refs = {}
    for line in raw.decode(errors="replace").split("\n"):
        if not line:
            continue
        name, oid, kind, target, peeled, date, _ = line.split("\0", 6)
        if kind == "tag":
            kind, oid = peeled, target
        if kind == "commit" and history._SHA.fullmatch(oid):
            refs[name] = oid, int(date or 0)
    checkouts = []
    for item, branch, sha in wt.allowed_checkouts(listing, common, roots, deadline):
        if not history._SHA.fullmatch(sha):
            continue
        if branch and refs.get("refs/heads/"+branch, (None,))[0] != sha and sha.strip("0"):
            continue
        if wt._checkout(item) == ("ref: refs/heads/"+branch if branch else sha):
            checkouts.append((item, branch, sha))
    return refs, checkouts


def _probe(item, sha, branch, roots, common, deadline):
    if wt._locate(item.folder, roots) != (item, common):
        return None
    git = wt.work._git_reader(item, deadline)
    value = wt.work._uncommitted(git)
    if wt._checkout(item) != ("ref: refs/heads/"+branch if branch else sha):
        return None
    if sha.strip("0") and git("rev-parse", "HEAD").decode().strip() != sha:
        return None
    return value


def _catalog(src, refs, checkouts, entries, snapshot, observations, deadline, roots):
    reserved = {r["branch"] for r in observations if r["kind"] == "reserved"}
    candidates = []
    for item, branch, sha in checkouts:
        uid = wt._id(src.common, item.folder, branch)
        tree = src.trees.get(uid, {})
        agents = tree.get("agents", []) if tree.get("head") == sha[:10] else []
        agents = [dict(a) for a in agents]
        if agents and not src.export:
            for agent in agents:
                owners = [o for o in src.owners if o[1] == agent["name"] and o[5] == agent.get("revision")]
                if len(owners) == 1:
                    agent.update(reader=_grant(replace(src, reader=owners[0])))
        date = refs.get("refs/heads/"+(branch or ""), (None, 0))[1]
        # Once a checkout has had a turn, leave room for unobserved paths.
        priority = (not agents, branch not in reserved, -date, uid)
        candidates.append((priority, uid, item, branch, sha, agents))
    candidates.sort()
    now = time.monotonic()

    def check_key(c):
        return src.scope, src.export, src.common, c[2], c[1], c[4], bool(c[5])

    due = [c for c in candidates if _checks.get(check_key(c), (0,))[0] <= now]
    # On a large initial page spend at most one status call. A rapid reopen
    # reuses that observation instead of probing the next idle checkout.
    first = not src.pending and not src.frontier and len(candidates) > 32
    last = max((_checks.get(check_key(c), (0, None, 0))[2] for c in candidates), default=0)
    if first and last > now-2:
        due = []
    elif first and not last:
        due = due[:1]
    elif len(due) > PROBES:
        oldest = min(due[PROBES-1:], key=lambda c: _checks.get(check_key(c), (0,))[0])
        due = due[:PROBES-1] + [oldest]
    probe = {c[1] for c in due}
    by_oid = defaultdict(list)
    for candidate in candidates:
        _, uid, item, branch, sha, agents = candidate
        key = check_key(candidate)
        expires, dirty, _ = _checks.get(key, (0, None, 0))
        if expires <= now:
            dirty = None
            if uid in probe and time.monotonic() < deadline - .15:
                try:
                    limit = min(deadline, now + .12) if first and not last else deadline
                    dirty = _probe(item, sha, branch, roots, src.common, limit)
                except wt._errors:
                    pass
                _checks[key] = now + (2 if dirty is None else 15 if agents else 120), dirty, now
                _checks.move_to_end(key)
        _, (row, _, _, meta) = wt._row(src.common, item, branch, sha, src.repo["tracking"], None, None, False)
        fields = wt._fields(row, meta, entries, snapshot)
        by_oid[sha].append(dict(id=uid, branch=branch, dirty=dirty, agents=agents,
                                title=fields["title"] if fields["source"] in ("manual","pr") else "",
                                revision=fields["revision"]))
        if fields["source"] == "manual":
            by_oid[sha][-1]["manual"] = True
    while len(_checks) > 4096:
        _checks.popitem(last=False)
    return by_oid


def _log(place, deadline, tips, limit=None):
    if not tips:
        return []
    # No path filtering, simplification or first-parent traversal. Never accept
    # a client-supplied revision. Keep ordinary commit bodies out of this walk.
    raw = history._git(place, deadline, "log", "--no-notes", "--date-order", "-z",
                       "--format=%H%x00%P%x00%ct%x00%s", "-"+str(limit or POINTS), *tips, "--")
    parts = raw.removesuffix("\0").split("\0") if raw else []
    nodes = []
    for i in range(0, len(parts), 4):
        oid, parents, ts, subject = parts[i:i+4]
        parents = parents.split()
        if not all(history._SHA.fullmatch(x) for x in [oid, *parents]):
            raise ValueError
        nodes.append(dict(oid=oid, parents=parents, at=int(ts), title=history._title(subject)))
    return nodes


def _pr_titles(place, deadline, nodes):
    # Never put bodies on the wire. A large commit body can exhaust the raw
    # byte budget, in which case the subject/branch is still usable.
    merges = [n["oid"] for n in nodes if len(n["parents"]) == 2 and history._PR.fullmatch(n["title"])]
    if not merges:
        return {}
    try:
        raw = history._git(place, deadline, "log", "--no-walk=unsorted", "--no-notes", "-z",
                           "--format=%H%x00%b", *merges, "--")
        parts = raw.removesuffix("\0").split("\0")
        return {oid: history._title(body.splitlines()[0]) for oid, body in zip(parts[::2], parts[1::2])
                if body.strip() and body.splitlines()[0].strip()}
    except wt._errors:
        return {}


def _people(rows, src):
    people = history._people(rows)[:32]
    grouped = defaultdict(list)
    for row in rows:
        grouped[wt._id(row["actor"])].append(row)
    for person in people:
        records = grouped[person["id"]]
        latest = max((r for r in records if r["kind"] == person["kind"]), key=lambda r: r["last_ts"])
        person["observations"] = [dict(kind=r["kind"], at=r["last_ts"], branch=r.get("branch"))
                                  for r in sorted(records, key=lambda r: -r["last_ts"])[:6]]
        person["observed"] = latest["last_ts"]
        person["role"] = latest.get("role", "")
        # An old name is never a key into the current Reader.
        owners = [o for o in src.owners if o[0] == latest["actor"] and o[1] == person["name"]
                  and o[2] <= latest["first_ts"]]
        if len(owners) == 1 and not src.export:
            person["reader"] = _grant(replace(src, reader=owners[0], inspect=()))
    return people


def _reservation_task(node, records, operations):
    # A reservation describes a task, not authorship. Require one exact
    # parent -> released HEAD transition, never a tip or time-only match.
    if len(node["parents"]) != 1:
        return None
    matches = [r for r in records if r["kind"] == "reserved" and r.get("branch")
               and r.get("end_sha") == node["oid"] and r["head_sha"] == node["parents"][0]
               and r["first_ts"] <= node["at"] <= r["last_ts"]]
    if len({(r["actor"], r["place"], r["branch"]) for r in matches}) != 1:
        return None
    if any((r["actor"], r.get("place")) != (matches[0]["actor"], matches[0]["place"])
           for r in operations):
        return None
    # The first reservation carries the task. Tied, conflicting titles
    # cannot be ordered reliably at second resolution.
    dated = [(r["first_ts"], r["task"]) for r in matches if r.get("task")]
    if dated:
        first = min(dated)[0]
        titles = {title for at, title in dated if at == first}
        if len(titles) == 1:
            return titles.pop()


def _place_key(git_dir, st):
    return hashlib.sha256(json.dumps(
        [str(git_dir), st.st_dev, st.st_ino, getattr(st, "st_birthtime", None)]
    ).encode()).hexdigest()


def _reflog_events(git_dir):
    """Read a bounded tail of logs/HEAD without following symlinks. Cache by stat."""
    logs = git_dir / "logs"
    head = logs / "HEAD"
    try:
        for directory in (git_dir, logs):
            if not stat.S_ISDIR(os.lstat(directory).st_mode):
                return ()
        st = os.lstat(head)
        if not stat.S_ISREG(st.st_mode):
            return ()
        stamp = (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size)
        with _guard:
            cached = _reflogs.get(str(git_dir))
            if cached and cached[0] == stamp:
                _reflogs.move_to_end(str(git_dir))
                return cached[1]
        with os.fdopen(os.open(head, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
            fst = os.fstat(f.fileno())
            if not stat.S_ISREG(fst.st_mode):
                return ()
            truncated = fst.st_size > _REFLOG_TAIL
            if truncated:
                os.lseek(f.fileno(), -_REFLOG_TAIL, os.SEEK_END)
            raw = f.read(_REFLOG_TAIL)
    except OSError:
        return ()
    lines = raw.decode("utf-8", "replace").splitlines()
    if truncated and lines:
        lines = lines[1:]
    events = []
    for line in lines:
        meta, sep, action = line.partition("\t")
        if not sep:
            continue
        parts = meta.split()
        if len(parts) < 4 or not history._SHA.fullmatch(parts[0]) or not history._SHA.fullmatch(parts[1]):
            continue
        try:
            at = int(parts[-2])
        except ValueError:
            continue
        kind = "commit" if action.startswith("commit") else "boundary"
        events.append((parts[0], parts[1], at, kind))
    result = tuple(events)
    with _guard:
        _reflogs[str(git_dir)] = stamp, result
        _reflogs.move_to_end(str(git_dir))
        while len(_reflogs) > 256:
            _reflogs.popitem(last=False)
    return result


def _twin_keys(src, deadline, oids):
    """Map commit OIDs to immutable (author_ts, author_name, subject) in memory only."""
    found = {}
    missing = []
    with _guard:
        for oid in oids:
            if not oid or not history._SHA.fullmatch(oid):
                continue
            key = (src.common, oid)
            if key in _commit_keys:
                _commit_keys.move_to_end(key)
                value = _commit_keys[key]
                if value:
                    found[oid] = value
            else:
                missing.append(oid)
    for start in range(0, min(len(missing), 1024), 256):
        if time.monotonic() >= deadline - .05:
            break
        batch = missing[start:start + 256]
        try:
            raw = history._git(src.place, deadline, "log", "--no-walk=unsorted", "--ignore-missing",
                               "--no-notes", "-z", "--format=%H%x00%at%x00%an%x00%s", *batch, "--")
        except wt._errors:
            break
        parts = raw.removesuffix("\0").split("\0") if raw else []
        loaded = {oid: None for oid in batch}
        for i in range(0, len(parts) - 3, 4):
            oid, at, author, subject = parts[i:i + 4]
            if history._SHA.fullmatch(oid):
                value = (at, author, subject) if at and subject else None
                loaded[oid] = value
                if value:
                    found[oid] = value
        with _guard:
            for oid, value in loaded.items():
                key = (src.common, oid)
                _commit_keys[key] = value
                _commit_keys.move_to_end(key)
            while len(_commit_keys) > 4096:
                _commit_keys.popitem(last=False)
    return found


def _enrich_evidence(src, evidence, target_oids, deadline):
    """Infer next commits after reservations and cherry-pick twins. Returns (rows, suppressed_heads)."""
    reserved = [r for r in evidence if r.get("kind") == "reserved"]
    ops = [r for r in evidence if r.get("head_sha") and r.get("kind") in (
        "committed", "picked", "applied", "rebased", "reverted")]
    if not reserved and not ops:
        return evidence, set()
    suppressed = set()
    by_place = defaultdict(list)
    for r in reserved:
        if r.get("resolved"):
            continue
        if r.get("head_sha") and r.get("end_sha") and r["end_sha"] != r["head_sha"]:
            suppressed.add((r["actor"], r.get("place"), r["head_sha"]))
        if r.get("place"):
            by_place[r["place"]].append(r)

    inferred = defaultdict(list)
    if by_place and src.common is not None:
        git_dirs = [src.common]
        worktrees = src.common / "worktrees"
        try:
            if stat.S_ISDIR(os.lstat(worktrees).st_mode):
                with os.scandir(worktrees) as children:
                    for entry in children:
                        if entry.is_dir(follow_symlinks=False):
                            git_dirs.append(src.common / "worktrees" / entry.name)
        except OSError:
            pass
        for git_dir in git_dirs:
            try:
                st = os.lstat(git_dir)
                if not stat.S_ISDIR(st.st_mode):
                    continue
                place = _place_key(git_dir, st)
            except OSError:
                continue
            records = by_place.get(place)
            if not records:
                continue
            prev = 0
            chain = None
            for old_sha, new_sha, at, kind in _reflog_events(git_dir):
                if kind == "commit":
                    window = [r for r in records if r["first_ts"] <= at and r["last_ts"] > prev
                              and at - r["last_ts"] <= _MAX_COMMIT_LAG]
                    hits = [r for r in window if old_sha in (r["head_sha"], r.get("end_sha"))]
                    c_actor, c_rows, c_tip = chain or (None, (), None)
                    chained = [r for r in c_rows if r["first_ts"] <= at
                               and at - r["last_ts"] <= _MAX_COMMIT_LAG] if c_tip == old_sha else []
                    other = [r for r in window if r["actor"] != c_actor] if chained else []
                    chosen = None
                    if hits:
                        for r in hits:
                            if r["head_sha"] == old_sha:
                                suppressed.add((r["actor"], r.get("place"), old_sha))
                        if len({r["actor"] for r in hits}) == 1 and not (
                                chained and any(r["actor"] != c_actor for r in hits)):
                            chosen = hits
                    elif chained and not other:
                        chosen = chained
                    if chosen:
                        for r in chosen:
                            row = dict(r, head_sha=new_sha, last_ts=max(r["first_ts"], at))
                            row.pop("end_sha", None)
                            inferred[new_sha].append(row)
                        chain = (chosen[0]["actor"], chosen, new_sha)
                    else:
                        chain = None
                else:
                    chain = None
                prev = at

    # Seed twins ONLY from commits that actually progressed (end_sha != head_sha,
    # inferred next commits, and direct commit ops) — never from reservation head_sha.
    seeds = defaultdict(dict)
    for r in reserved:
        if r.get("resolved") and r.get("head_sha"):
            seeds[r["head_sha"]].setdefault(r["actor"], []).append(r)
        elif r.get("end_sha") and r["end_sha"] != r.get("head_sha"):
            seeds[r["end_sha"]].setdefault(r["actor"], []).append(r)
    for r in ops:
        seeds[r["head_sha"]].setdefault(r["actor"], []).append(r)
    for oid, rows in inferred.items():
        for r in rows:
            seeds[oid].setdefault(r["actor"], []).append(r)

    extra = [row for rows in inferred.values() for row in rows]
    known = set(seeds)
    need_twins = [oid for oid in target_oids if oid not in known]
    if need_twins and seeds and src.place is not None and src.common is not None and time.monotonic() < deadline - .1:
        unique_seeds = [oid for oid, actors_map in seeds.items() if len(actors_map) == 1]
        meta = _twin_keys(src, deadline, [*unique_seeds, *need_twins])
        by_twin = defaultdict(dict)
        for oid in unique_seeds:
            key = meta.get(oid)
            if not key:
                continue
            actor, rows = next(iter(seeds[oid].items()))
            by_twin[key].setdefault(actor, []).extend(rows)
        for oid in need_twins:
            key = meta.get(oid)
            if not key:
                continue
            actors_map = by_twin.get(key)
            if not actors_map or len(actors_map) != 1:
                continue
            author_ts = int(key[0]) if key[0].isdigit() else None
            for r in next(iter(actors_map.values())):
                last_ts = max(r["first_ts"], min(r["last_ts"], author_ts)) if author_ts is not None else r["last_ts"]
                row = dict(r, head_sha=oid, last_ts=last_ts)
                row.pop("end_sha", None)
                extra.append(row)
    return evidence + extra, suppressed


def _actors(nodes, evidence, src, operations, boxes, suppressed=()):
    """Keep direct observations separate from merged branch observations."""
    by_sha = defaultdict(list)
    for row in evidence:
        head = row.get("head_sha")
        end = row.get("end_sha")
        if head and not (row.get("kind") == "reserved" and (row["actor"], row.get("place"), head) in suppressed):
            by_sha[head].append(row)
        if end and end != head:
            by_sha[end].append(row)
    launches = {(name, revision): (actor, born) for name, revision, actor, born in src.launches}
    for n in nodes:
        matches = by_sha.get(n["oid"], ())
        if matches:
            n["actors"] = _people(matches, src)
            # A Mail ID can outlive a launch. Link only evidence from this launch,
            # independently of whether an archive Reader grant is available.
            for tree in boxes.get(n["oid"], ()):
                for agent in tree["agents"]:
                    launch = launches.get((agent["name"], agent.get("revision")))
                    if launch:
                        actor, born = launch
                        times = [r["first_ts"] for r in matches if r["actor"] == actor and r["agent"] == agent["name"]]
                        if times and min(times) >= born:
                            agent["actorId"] = wt._id(actor)
            if task := _reservation_task(n, matches, operations.get(n["oid"], ())):
                n["task"] = task


_differences = OrderedDict()


def _is_network_remote(url):
    return (bool(url) and not url.startswith(("/", "./", "../", "~", "file://"))
            and not re.match(r"^[A-Za-z]:[\\/]", url) and not url.endswith(".bundle"))


def _remote_info(src, deadline, stamp):
    """Return (mode: 'none'|'github'|'other', tuple_of_matching_remote_names)."""
    key = (src.common, stamp)
    if stamp:
        with _guard:
            cached = _remotes.get(key)
            if cached and cached[0] > time.monotonic():
                _remotes.move_to_end(key)
                return cached[1]
    net_remotes, parsed, github = set(), {}, set()
    try:
        raw = history._git(src.place, deadline, "config", "--get-regexp", r"^remote\.[^.]+\.url$")
    except wt._errors:
        raw = ""
    for line in raw.splitlines():
        name_key, _, url = line.partition(" ")
        parts = name_key.split(".")
        if len(parts) == 3 and parts[0] == "remote" and parts[2] == "url":
            url = url.strip()
            if not _is_network_remote(url):
                continue
            net_remotes.add(parts[1])
            rkey = wt.prs.repository_key(url)
            if rkey:
                parsed.setdefault(parts[1], set()).add(rkey)
                if wt.prs.repository(url):
                    github.add(rkey)
    if not net_remotes:
        result = ("none", ())
    else:
        origin_keys = parsed.get("origin", set())
        all_keys = set().union(*parsed.values()) if parsed else set()
        target = (next(iter(origin_keys)) if len(origin_keys) == 1
                  else next(iter(all_keys)) if len(all_keys) == 1 else None)
        if target:
            matching = tuple(sorted(name for name, keys in parsed.items() if keys == {target}))
            result = ("github" if target in github else "other", matching)
        else:
            # SSH alias or authenticated URL: still a remote, never assume all Local.
            matching = ("origin",) if "origin" in net_remotes else tuple(sorted(net_remotes))
            result = ("other", matching)
    if stamp:
        with _guard:
            _remotes[key] = time.monotonic() + 60, result
            _remotes.move_to_end(key)
            while len(_remotes) > 64:
                _remotes.popitem(last=False)
    return result


def _place_sets(src, deadline, stamp, master_tips, pushed_tips):
    """One bounded rev-list pair over merged (default, pushed) tip sets."""
    m_key = tuple(sorted(master_tips))
    p_key = tuple(sorted(pushed_tips))
    key = (src.common, stamp, m_key, p_key)
    if stamp:
        with _guard:
            cached = _places.get(key)
            if cached and cached[0] > time.monotonic():
                _places.move_to_end(key)
                return cached[1]
    all_tips = list(dict.fromkeys([*m_key, *p_key]))
    existing = set()
    if all_tips:
        try:
            raw = history._git(src.place, deadline, "log", "--no-walk=unsorted", "--ignore-missing",
                               "--no-notes", "--format=%H", *all_tips, "--")
            existing = {line for line in raw.splitlines() if history._SHA.fullmatch(line)}
        except wt._errors:
            existing = set()
    local_m = [t for t in m_key if t in existing]
    local_p = [t for t in p_key if t in existing]
    in_master, in_pushed, oldest_master_at = set(), set(), None
    if local_m:
        try:
            lines = history._git(src.place, deadline, "rev-list", f"--max-count={_PLACE_WALK}",
                                 *local_m, "--").splitlines()
            in_master = set(lines)
            if len(lines) >= _PLACE_WALK:
                ts = history._git(src.place, deadline, "log", "-1", "--no-notes",
                                  "--format=%ct", lines[-1], "--").strip()
                oldest_master_at = int(ts) if ts.isdigit() else 0
        except wt._errors:
            pass
    if local_p:
        try:
            in_pushed = set(history._git(src.place, deadline, "rev-list", f"--max-count={_PLACE_WALK}",
                                         *local_p, *(f"^{t}" for t in local_m), "--").splitlines())
        except wt._errors:
            pass
    result = (frozenset(in_master), frozenset(in_pushed), oldest_master_at)
    if stamp:
        with _guard:
            _places[key] = time.monotonic() + 60, result
            _places.move_to_end(key)
            while len(_places) > 32:
                _places.popitem(last=False)
    return result


def _place_context(src, refs, nodes, snapshot, deadline, stamp):
    """Unify remote refs and PR heads into 2 tip sets; probe unreached OIDs via GraphQL."""
    mode, matched = _remote_info(src, deadline, stamp)
    default_branch = src.repo.get("tracking") or None
    if mode == "none":
        return default_branch, None, "github", lambda oid, at: "local"
    place_host = "github" if mode == "github" else "remote"
    master_tips, pushed_tips = set(), set()
    for remote in matched:
        prefix = f"refs/remotes/{remote}/"
        for ref, (oid, _) in refs.items():
            if not ref.startswith(prefix) or not history._SHA.fullmatch(oid):
                continue
            name = ref[len(prefix):]
            if name != "HEAD":
                (master_tips if default_branch and name == default_branch else pushed_tips).add(oid)
    for oid, rows in ((snapshot or ({},))[0]).items():
        if not history._SHA.fullmatch(oid):
            continue
        if any(m[0] == "MERGED" for m in rows):
            master_tips.add(oid)
        elif any(m[0] in ("OPEN", "CLOSED") for m in rows):
            pushed_tips.add(oid)
    in_master, in_pushed, oldest_master_at = _place_sets(src, deadline, stamp, master_tips, pushed_tips)
    known, checked_at, pending = {}, None, frozenset()
    if mode == "github" and src.key:
        unreached = [n["oid"] for n in nodes if n["oid"].strip("0")
                     and n["oid"] not in in_master and n["oid"] not in in_pushed]
        d_name, known, ts, pending = wt.prs.objects_lookup(src.key, unreached)
        default_branch = d_name or default_branch
        checked_at = ts or None

    def classify(oid, at):
        if not oid.strip("0"):
            return "local"
        if oid in in_master:
            return "default"
        if oid in in_pushed:
            return "pushed"
        if oid in known:
            if not known[oid]:
                return "local"
            # Past the rev-list walk cap, we cannot tell default from unmerged pushed.
            if oldest_master_at is not None and at <= oldest_master_at:
                return "unknown"
            return "pushed"
        if oid in pending:
            return "pending"
        return "unknown"

    return default_branch, checked_at, place_host, classify


def _shallow(src, deadline):
    try:
        return history._git(src.place, deadline, "rev-parse", "--is-shallow-repository").strip() != "false"
    except wt._errors:
        return True  # An unknown boundary cannot prove ancestry.


def _inspect(src, evidence, deadline, stamp):
    oid, parents, at = src.inspect
    result = dict(oid=oid, parents=list(parents), at=at, title="", actors=[])
    try:
        if _shallow(src, deadline):
            return dict(result, limitation="shallow")
        actual = _log(src.place, deadline, [oid], 1)
        if not actual or tuple(actual[0]["parents"]) != parents:
            return dict(result, limitation="unavailable")
    except wt._errors:
        return dict(result, limitation="unavailable")
    included = set()
    for parent in parents[1:]:
        if time.monotonic() >= deadline:
            result["limitation"] = "timeout"
            break
        key = (src.scope, src.export, src.common, src.place, stamp, parents[0], parent, history._generation)
        try:
            expiry, commits = _differences.get(key, (0, ()))
            if not stamp or expiry <= time.monotonic():
                commits = tuple(history._git(src.place, deadline, "rev-list", "--max-count=513",
                                             parent, "^"+parents[0], "--").splitlines())
                if not all(history._SHA.fullmatch(c) for c in commits):
                    raise ValueError
                if stamp:
                    _differences[key] = time.monotonic()+30, commits
                    while len(_differences) > 64:
                        _differences.popitem(last=False)
            if len(commits) > 512:
                result["limitation"] = "limit"
            included.update(commits[:512])
        except TimeoutError:
            result["limitation"] = "timeout"
        except wt._errors:
            result["limitation"] = "unavailable"
    enriched, suppressed = _enrich_evidence(src, evidence, included, deadline)
    rows = [r for r in enriched if r["last_ts"] <= at and (
        (r.get("head_sha") in included and not (
            r.get("kind") == "reserved" and (r["actor"], r.get("place"), r["head_sha"]) in suppressed))
        or r.get("end_sha") in included)]
    result["actors"] = _people(rows, src)
    return result


def read(src, token, entries, runtime, deadline, *, git_actors=False, backfill=None):
    roots, managed = src.scope
    roots = roots + (managed,) if managed else roots
    if wt._locate(src.place.folder, roots) != (src.place, src.common):
        return 409, {}
    stamp = wt._git_stamp(src.common, src.place, deadline)
    if src.repo.get("repoKey"):
        git = wt.work._git_reader(src.place, deadline)
        url = git("config", "--get-all", "remote.origin.url").decode().removesuffix("\n")
        if wt.prs.repository_key(url) != src.repo["repoKey"]:
            return 409, {}
    snapshot = wt.prs.lookup(src.key) if src.key else None
    evidence = history._observations(runtime, src.common)[2] if runtime else []
    # Legacy validators reject the entire page for a new kind or extra field.
    if src.export and not git_actors:
        src = replace(src, launches=())
    by_commit = defaultdict(list)
    if runtime:
        if __package__:
            from . import worktree_git_ops
        else:
            import worktree_git_ops
        operations = worktree_git_ops.read(runtime, src.common)
        for op in operations:
            by_commit[op["head_sha"]].append(op)
        if not src.export or git_actors:
            evidence = operations + evidence
    if backfill is not None and (not src.export or git_actors):
        try:
            bf_rows = backfill(src.common, src.place, roots, deadline)
        except Exception:
            bf_rows = []
        if bf_rows:
            covered = {(r["actor"], r.get("place"), r.get("end_sha") or r.get("head_sha")) for r in evidence}
            evidence = evidence + [
                r for r in bf_rows
                if (r["actor"], r.get("place"), r.get("head_sha")) not in covered
            ]
    if src.inspect:
        return 200, dict(v=2, page=token, dag=[_inspect(src, evidence, deadline, stamp)],
                         root=None, base="HEAD", older=None, more=None)
    refs, checkouts = inventory(src, roots, deadline, stamp)
    boxes = _catalog(src, refs, checkouts, entries, snapshot, evidence, deadline, roots)
    names = defaultdict(list)
    dates = {}
    for ref, (oid, date) in refs.items():
        names[oid].append(re.sub(r"^refs/(heads/|remotes/)?", "", ref))
        dates[oid] = max(date, dates.get(oid, 0))
    tracking = src.repo["tracking"]
    current = wt._checkout(src.place) or ""
    base = ("refs/remotes/origin/"+tracking if tracking and "refs/remotes/origin/"+tracking in refs
            else "refs/heads/"+tracking if tracking else current.removeprefix("ref: "))
    root = refs.get(base, (current if history._SHA.fullmatch(current) else None,))[0]
    base_name = tracking or "HEAD"
    reserved = {r["branch"] for r in evidence if r["kind"] == "reserved" and r["branch"]}

    def order(oid):
        return (oid != root, not any(t["agents"] for t in boxes[oid]),
                not any(t["dirty"] for t in boxes[oid]), not reserved.intersection(names[oid]),
                not tracking or tracking not in names[oid], -dates.get(oid, 0), oid)

    cutoff = time.time() - 7 * 86400
    tips = sorted(set(names) | set(boxes) | ({root} if root else set()), key=order)
    if src.frontier:
        selected, remaining = list(src.frontier[:TIPS]), []
    elif src.pending:
        # Status probes may reorder the candidates between two user clicks.
        # Freeze the remaining tips, but never follow a deleted ref by name.
        valid = set(tips)
        pending = [oid for oid in src.pending if oid in valid]
        selected, remaining = pending[:TIPS], pending[TIPS:]
    else:
        selected = [oid for oid in tips if oid == root or dates.get(oid, 0) >= cutoff
                    or not oid.strip("0") or any(t["agents"] or t["dirty"] for t in boxes[oid])
                    or (tracking and tracking in names[oid])][:TIPS]
        remaining = [oid for oid in tips if oid not in selected]
    if src.frontier and not all(history._SHA.fullmatch(x) for x in selected):
        return 409, {}
    tips = [s for s in selected if s.strip("0")]
    titles = None
    if src.pending or src.frontier:
        shallow = not src.export and _shallow(src, deadline)
        nodes = _log(src.place, deadline, tips)
    else:
        # Never cache projection, dirty state, actors or grants. They are
        # recomputed below from this request's authorized checkouts and evidence.
        key = src.scope, src.export, src.common, src.place, stamp, token, tuple(tips)
        cached = _walks.get(key) if stamp else None
        if cached and cached[0] > time.monotonic():
            _walks.move_to_end(key)
            titles, shallow = cached[2:]
            nodes = [dict(n, parents=list(n["parents"])) for n in cached[1]]
        else:
            # The inventory stamp covers the Git shallow boundary file.
            shallow = not src.export and _shallow(src, deadline)
            nodes = _log(src.place, deadline, tips, min(POINTS, FIRST_POINTS))
            if stamp:
                # PR subjects come from the same immutable commits. Do not store bodies.
                titles = _pr_titles(src.place, deadline, nodes)
                frozen = tuple(dict(n, parents=tuple(n["parents"])) for n in nodes)
                _walks[key] = time.monotonic()+60, frozen, titles, shallow
                while len(_walks) > 24:
                    _walks.popitem(last=False)
    for sha in selected:
        if not sha.strip("0"):
            nodes.insert(0, dict(oid=sha, parents=[], title="First changes", at=int(time.time())))
    if not src.frontier:
        # Keep the connecting paths to older selected heads (notably dirty
        # checkouts). Git's date-order always lists descendants first.
        keep = set(selected)
        # Divergent old branches need their common fork too. Propagate
        # a bit per tip and retain the first intersections of their walks.
        origins = {oid: 1 << i for i, oid in enumerate(selected)}
        for n in nodes:
            mask = origins.get(n["oid"], 0)
            for parent in n["parents"]:
                other = origins.get(parent, 0)
                if other & ~mask and mask & ~other:
                    keep.add(parent)
                origins[parent] = other | mask
        for n in reversed(nodes):
            if n["at"] >= cutoff or any(p in keep for p in n["parents"]):
                keep.add(n["oid"])
        nodes = [n for n in nodes if n["oid"] in keep]

    enriched = []
    if evidence:
        enriched, suppressed = _enrich_evidence(src, evidence, [n["oid"] for n in nodes], deadline)
        _actors(nodes, enriched, src, by_commit, boxes, suppressed)
    if (not src.export or git_actors) and (exp_fn := getattr(backfill, "exp_merges", None)):
        if extra := exp_fn(src.common, src.place, nodes, deadline):
            _actors(nodes, extra, src, by_commit, boxes)
            enriched.extend(extra)
    enriched_tasks = defaultdict(set)
    for r in enriched:
        if r.get("task") and r.get("resolved") and r.get("head_sha"):
            enriched_tasks[r["head_sha"]].add(r["task"])
    if titles is None:
        titles = _pr_titles(src.place, deadline, nodes)
    default_branch, place_checked_at, place_host, classify_place = _place_context(
        src, refs, nodes, snapshot, deadline, stamp)
    costs = 0
    visible = []
    parent_ids = set()
    for n in nodes:
        oid = n["oid"]
        if names.get(oid):
            n["refs"] = names[oid][:64]
        if boxes.get(oid):
            ordered = sorted(boxes[oid], key=lambda t: (not (t["agents"] or t["dirty"]),
                                                         not t["dirty"], not t["agents"]))
            n["checkouts"] = ordered[:32]
            if len(ordered) > 32:
                n["moreCheckouts"] = len(ordered) - 32
        match = history._PR.fullmatch(n["title"]) if len(n["parents"]) == 2 else None
        if match and re.match(r"Merge pull request #[1-9][0-9]{0,9} ", n["title"]):
            n["branch"] = match[2]
            n["pr"] = int(n["title"].split("#")[1].split()[0])
            n["title"] = titles.get(oid, match[2])
        elif len(n["parents"]) == 2 and (branch := history._BRANCH.fullmatch(n["title"])):
            n["branch"] = branch[1]
        matched = (snapshot or ({},))[0].get(oid, [])
        if len(matched) == 1 and len(matched[0]) == 3 and matched[0][2]:
            n.update(pr=matched[0][2], state=matched[0][0], title=matched[0][1])
        n["place"] = classify_place(oid, n["at"])
        goals = {op["task"] for op in by_commit.get(oid, ()) if op.get("task")}
        if goals:
            n.pop("task", None)
            if len(goals) == 1:
                n["task"] = goals.pop()
        elif "task" not in n and len(n.get("actors") or ()) == 1:
            tset = enriched_tasks.get(oid)
            if tset and len(tset) == 1:
                n["task"] = next(iter(tset))
        if len(n["parents"]) > 1:
            n["inspect"] = _grant(replace(src, inspect=(oid, tuple(n["parents"]), n["at"])))
        size = len(json.dumps(n)) + 2
        if costs + size > 420000:
            break
        costs += size
        visible.append(n)
        parent_ids.update(n["parents"])
    found = {n["oid"] for n in visible}
    frontier = sorted((parent_ids | set(selected) | set(src.frontier[TIPS:])) - found)
    place_pending = any(n.get("place") == "pending" for n in visible)
    return 200, dict(v=2, page=token, dag=visible, root=root, base=base_name or "HEAD",
                     **({"defaultBranch": default_branch} if default_branch else {}),
                     **({"placeHost": place_host} if place_host == "remote" else {}),
                     **({"placePending": True} if place_pending else {}),
                     **({"placeCheckedAt": place_checked_at} if isinstance(place_checked_at, int) and place_checked_at > 0 else {}),
                     **({} if src.export else {"shallow": shallow}),
                     older=_grant(replace(src, frontier=tuple(frontier), pending=())) if frontier and found else None,
                     more=_grant(replace(src, pending=tuple(remaining))) if remaining else None)
