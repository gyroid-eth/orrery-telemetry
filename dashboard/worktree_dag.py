"""Bounded, request-driven Git graph pages for the Worktrees view."""
from collections import OrderedDict, defaultdict
from dataclasses import dataclass, replace
import json
import re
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
_checks = OrderedDict()
_guard = threading.Lock()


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


def _grant(source):
    token = wt._id("graph", source.scope, source.export, source.common, source.repo,
                   source.trees, source.pending, source.frontier)
    with _guard:
        _pages[token] = time.monotonic() + 300, source
        _pages.move_to_end(token)
        while len(_pages) > 512:
            _pages.popitem(last=False)
    return token


def issue(scope, export, common, place, repo, key, trees):
    return _grant(Source(scope, export, common, place, repo, key, {t["id"]: t for t in trees}))


def resolve(scope, export, repo, token):
    with _guard:
        until, src = _pages.get(token, (0, None))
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


def _actors(nodes, evidence):
    """Match exact observed revisions, including on compressed merge arms."""
    by_sha = defaultdict(list)
    for row in evidence:
        for oid in {row["head_sha"], row.get("end_sha")}:
            if oid:
                by_sha[oid].append(row)
    points = {n["oid"]: n for n in nodes}
    def ancestors(start, stop):
        pending, seen = [start], set()
        while pending:
            k = pending.pop()
            if k in seen or k in stop:
                continue
            seen.add(k)
            if k in points:
                pending.extend(points[k]["parents"])
        return seen

    for n in nodes:
        matches = [r for r in by_sha[n["oid"]] if r.get("end_sha") == n["oid"]
                   or r["first_ts"] <= n["at"] <= r["last_ts"]]
        if len(n["parents"]) == 2:
            first, second = n["parents"]
            # Only attach people from the second parent's unique commits.
            main = ancestors(first, set())
            unique = ancestors(second, main)
            if all(k in points for k in unique):
                matches = [r for k in unique for r in by_sha[k] if r["last_ts"] <= n["at"]]
            else:
                matches = []
        if matches:
            n["actors"] = history._people(matches)[:8]


def read(src, token, entries, runtime, deadline):
    roots, managed = src.scope
    roots = roots + (managed,) if managed else roots
    if wt._locate(src.place.folder, roots) != (src.place, src.common):
        return 409, {}
    stamp = wt._git_stamp(src.common, src.place, deadline)
    refs, checkouts = inventory(src, roots, deadline, stamp)
    if src.repo.get("repoKey"):
        git = wt.work._git_reader(src.place, deadline)
        url = git("config", "--get-all", "remote.origin.url").decode().removesuffix("\n")
        if wt.prs.repository_key(url) != src.repo["repoKey"]:
            return 409, {}
    snapshot = wt.prs.lookup(src.key) if src.key else None
    evidence = history._observations(runtime, src.common)[2] if runtime else []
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
        nodes = _log(src.place, deadline, tips)
    else:
        # Never cache projection, dirty state, actors or grants. They are
        # recomputed below from this request's authorized checkouts and evidence.
        key = src.scope, src.export, src.common, src.place, stamp, token, tuple(tips)
        cached = _walks.get(key) if stamp else None
        if cached and cached[0] > time.monotonic():
            _walks.move_to_end(key)
            titles = cached[2]
            nodes = [dict(n, parents=list(n["parents"])) for n in cached[1]]
        else:
            nodes = _log(src.place, deadline, tips, min(POINTS, FIRST_POINTS))
            if stamp:
                # PR subjects come from the same immutable commits. Do not store bodies.
                titles = _pr_titles(src.place, deadline, nodes)
                frozen = tuple(dict(n, parents=tuple(n["parents"])) for n in nodes)
                _walks[key] = time.monotonic()+60, frozen, titles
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
    if evidence:
        _actors(nodes, evidence)
    if titles is None:
        titles = _pr_titles(src.place, deadline, nodes)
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
        size = len(json.dumps(n)) + 2
        if costs + size > 420000:
            break
        costs += size
        visible.append(n)
        parent_ids.update(n["parents"])
    found = {n["oid"] for n in visible}
    frontier = sorted((parent_ids | set(selected) | set(src.frontier[TIPS:])) - found)
    return 200, dict(v=2, page=token, dag=visible, root=root, base=base_name or "HEAD",
                     older=_grant(replace(src, frontier=tuple(frontier), pending=())) if frontier and found else None,
                     more=_grant(replace(src, pending=tuple(remaining))) if remaining else None)
