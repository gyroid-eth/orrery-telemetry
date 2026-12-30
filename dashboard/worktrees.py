"""Local, read-only Git observations. No work runs outside a view request."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import threading
import time

if __package__:
    from . import unpushed_work as work
    from .mobile_projection import provider_fields, HARNESS_ALIASES
else:
    import unpushed_work as work
    from mobile_projection import provider_fields, HARNESS_ALIASES

HEADER = "X-Orrery-Worktrees"
_TTL = 15
_MAX_REPOS = 12
_key = secrets.token_bytes(32)
_lock = threading.Lock()
_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="worktrees")
_cache = {}
_details = {}
_counts = {}
_errors = (OSError, ValueError, RuntimeError, subprocess.SubprocessError)


def _id(*parts):
    return hashlib.blake2s(repr(parts).encode(), key=_key, digest_size=16).hexdigest()


def _locate(path, roots):
    try:
        if path and Path(path).is_absolute() and work._boundary(Path(path), roots):
            resolved = Path(path).resolve(strict=True)
            if resolved != Path(path) or not resolved.is_dir() or re.search(r"[*?\[]", str(resolved)):
                return None, None
            place = work._locate(str(resolved), roots)
            if place and place.git_dir:
                marker = place.git_dir / "commondir"
                common = work._git_pointer(marker, "", roots) if os.path.lexists(marker) else place.git_dir
                return place, common
    except _errors:
        pass
    return None, None


def _scan(place, common, roots, deadline):
    git = work._git_reader(place, deadline)
    listing = git("worktree", "list", "--porcelain", "-z")
    refs, tracking = {}, {}
    default = ""
    for line in git("for-each-ref", "--format=%(refname)%00%(objectname)%00%(committerdate:unix)%00%(symref)",
                    "refs/heads/", "refs/remotes/origin/").splitlines():
        ref, sha, date, sym = line.decode().split("\0")
        if ref == "refs/remotes/origin/HEAD":
            default = sym.removeprefix("refs/remotes/origin/")
        elif ref.startswith("refs/remotes/origin/"):
            tracking[ref.removeprefix("refs/remotes/origin/")] = sha
        else:
            refs[ref.removeprefix("refs/heads/")] = (sha, int(date or 0))
    # Prefer local only when it includes the known origin tip.
    candidates = (refs.keys() | tracking.keys()) & {"main", "master"}
    base = default or (next(iter(candidates)) if len(candidates) == 1 else None)
    if base not in refs and base not in tracking:
        base = None
    base_sha = refs.get(base, (None,))[0]
    base_ref = "refs/heads/" + base if base else None
    remote = tracking.get(base)
    if remote and base_sha and remote != base_sha:
        try:
            git("merge-base", "--is-ancestor", remote, base_sha)
        except subprocess.CalledProcessError as exc:
            if exc.returncode != 1:
                raise
            base_sha = None
    if remote and not base_sha:
        base_ref = "refs/remotes/origin/" + base
        base = "origin/" + base
        base_sha = remote
    outside = None
    if base:
        try:
            outside = set(git("for-each-ref", "--no-merged=" + base_sha, "--format=%(refname:strip=2)",
                              "refs/heads/").decode().splitlines())
        except _errors:
            pass
    rows = {}
    for record in listing.split(b"\0\0"):
        if time.monotonic() >= deadline:
            raise TimeoutError
        fields = dict(field.partition(" ")[::2] for field in os.fsdecode(record).split("\0"))
        if "HEAD" not in fields or "prunable" in fields or "bare" in fields:
            continue
        folder = fields["worktree"]
        if not folder.isprintable() or work._boundary(Path(folder), roots) is None:
            continue
        item, actual = _locate(folder, roots)
        if actual != common or item.folder != Path(folder):
            continue
        branch = fields.get("branch", "").removeprefix("refs/heads/") or None
        head = fields["HEAD"]
        if branch and refs.get(branch, (None,))[0] != head:
            continue
        uid = _id(common, item.folder, branch)
        row = dict(id=uid, branch=branch, folder=item.folder.name, head=head[:10],
                   not_on_base=branch in outside if branch and outside is not None else None,
                   updated=refs[branch][1] if branch else 0)
        rows[uid] = (row, item, head)
    return dict(id=_id(common), name=common.parent.name, base=base), (base_ref, base_sha), rows


def _rank(agent):
    return {"ask": 0, "question": 0, "work": 1}.get(agent["state"], 2)


def _priority(row):
    rank = min(map(_rank, row["agents"]), default=3)
    return (rank, row["not_on_base"] is not True, -row["updated"], row["id"])


def _ordered(items, rows):
    # Preserve urgency, but show different tips first within each group.
    seen, first, rest = set(), [], []
    for t in sorted(items, key=_priority):
        group = _priority(t)[0]
        key = group, rows[t["id"]][2]
        (rest if key in seen else first).append(t)
        seen.add(key)
    return sorted(first + rest, key=lambda t: _priority(t)[0])


def _progress(git, base, head):
    if base == head:
        return 0, 0
    pair = base, head
    if pair not in _counts:
        behind, ahead = map(int, git("rev-list", "--left-right", "--count", base+"..."+head).split())
        if len(_counts) >= 256:
            _counts.pop(next(iter(_counts)))
        _counts[pair] = ahead, behind
    return _counts[pair]


def _checkout(place):
    # Only read HEAD for occupied folders. A branch switch can leave the
    # commit unchanged while invalidating a cached worktree association.
    try:
        file = place.git_dir / "HEAD"
        info = file.lstat()
        if stat.S_ISREG(info.st_mode) and info.st_size <= 4096:
            return file.read_text(encoding="utf-8").strip()
    except _errors:
        pass
    return None


def _source(place, common, managed):
    # A broad spawn root (e.g. home) may itself contain the managed root.
    return not managed or not (place.folder.is_relative_to(managed) or common.is_relative_to(managed))


def _occupied(roots, agents, deadline, managed=None):
    sources, active = {}, {}
    for agent in agents:
        if time.monotonic() >= deadline:
            raise TimeoutError
        place, common = _locate(agent["cwd"], roots)
        if place and len(sources) < _MAX_REPOS and _source(place, common, managed):
            sources[common] = place
        elif not place and managed:
            # A managed checkout can carry an agent, never introduce a repo.
            place, common = _locate(agent["cwd"], roots + (managed,))
        if place:
            provider, model, locality = provider_fields(agent)
            program = agent.get("program")
            active.setdefault((common, place), []).append(dict(
                name=agent["name"], revision=agent["session_action_revision"],
                provider=provider, model=model, locality=locality,
                program=program if program in HARNESS_ALIASES else "",
                harness_kind=agent.get("harness_kind") or program,
                state=agent.get("act_disp") or agent.get("act_state")))
    return sources, active


def _discover(scope, sources, patterns, deadline):
    roots, managed = scope
    seen = set(sources.values())
    # Reservation paths may name files, including deleted files or globs.
    for pattern in patterns:
        if len(sources) >= _MAX_REPOS or time.monotonic() >= deadline:
            break
        try:
            place = work._locate(pattern, roots)
            if place and place.git_dir and place not in seen:
                seen.add(place)
                checked, common = _locate(place.folder, roots)
                if checked == place and _source(place, common, managed):
                    sources.setdefault(common, place)
        except _errors:
            continue


def _list(scope, sources, active, deadline):
    roots, managed = scope
    result, pending, partial = [], [], False
    now = time.monotonic()
    for key in list(_cache):
        if _cache[key][0] <= now or key[0] != scope:
            del _cache[key]
    for common, place in sources.items():
        if time.monotonic() >= deadline:
            partial = True
            break
        key = (scope, common)
        if key not in _cache:
            try:
                checkouts = roots + (managed,) if managed else roots
                _cache[key] = now + _TTL, _scan(place, common, checkouts, deadline)
            except _errors:
                partial = True
                continue
        repo, (_, base), rows = _cache[key][1]
        items = []
        for row, item, head in rows.values():
            agents = active.get((common, item), [])
            if agents and _checkout(item) != ("ref: refs/heads/" + row["branch"] if row["branch"] else head):
                agents = []
                _cache[key] = now, _cache[key][1]
            items.append(dict(row, agents=sorted(agents, key=_rank)))
        trees = _ordered(items, rows)
        result.append(dict(repo, trees=trees))
        if base:
            pending.extend((t, place, base, rows[t["id"]][2])
                           for i, t in enumerate(trees[:12]) if i < 6 or t["agents"])
    # All repositories have a list before any revision walks. One shared budget.
    until = min(deadline, time.monotonic() + .3)
    for tree, place, base, head in pending:
        if time.monotonic() >= until:
            break
        try:
            tree["ahead"], tree["behind"] = _progress(work._git_reader(place, until), base, head)
        except _errors:
            continue
    return dict(repos=result, partial=partial)


def _detail(uid, allowed, agents, deadline):
    roots, managed = allowed
    checkouts = roots + (managed,) if managed else roots
    for (scope, common), (until, (_, (base_ref, base), rows)) in _cache.items():
        if allowed != scope or uid not in rows or time.monotonic() > until + _TTL:
            continue
        row, place, head = rows[uid]
        if _locate(place.folder, checkouts) != (place, common):
            break
        git = work._git_reader(place, deadline)
        revisions = ["HEAD"] + ([base_ref] if base else [])
        expected = [head] + ([base] if base else [])
        if git("rev-parse", *revisions).decode().splitlines() != expected:
            break
        pair = (base, head)
        details = dict(ahead=None, behind=None, equivalent=None, distinct=None)
        if base and (not row["branch"] or pair not in _details):
            try:
                ahead, behind = _progress(git, base, head)
                details.update(ahead=ahead, behind=behind)
                if row["branch"] and 0 < ahead <= 100 and behind:
                    patches = git("cherry", base, head).splitlines()
                    details.update(equivalent=sum(p.startswith(b"- ") for p in patches),
                                   distinct=sum(p.startswith(b"+ ") for p in patches))
                if row["branch"]:
                    if len(_details) >= 256:
                        _details.pop(next(iter(_details)))
                    _details[pair] = details
            except _errors:
                pass
        status = work._inspect(place, deadline)
        # Recheck the active checkout after potentially slow patch/status reads.
        _, active = _occupied(roots, agents(), deadline, managed)
        if _checkout(place) != ("ref: refs/heads/" + row["branch"] if row["branch"] else head):
            break
        return 200, dict(_details.get(pair, details) if row["branch"] else details,
                         dirty=status["uncommitted"], unpushed=status["unpushed"],
                         agents=active.get((common, place), []))
    return 404, {}


def read(path, allowed_roots, agents, *, managed=None, history=None):
    detail = re.fullmatch(r"/api/worktrees/detail\?id=([0-9a-f]{32})", path)
    if not detail and path != "/api/worktrees":
        return 400, {}
    roots = tuple(sorted(map(Path, allowed_roots), key=lambda p: -len(p.parts)))
    managed = Path(os.path.realpath(managed)) if managed and os.path.isdir(managed) else None
    # Only enumerate managed folders via Git's own list for an in-scope common dir.
    scope = roots, managed
    deadline = time.monotonic() + work.REQUEST_BUDGET
    if not _lock.acquire(timeout=work.GIT_TIMEOUT):
        return 503, {}

    # A roster refresh may outlast the Git budget. Do not queue another scan
    # behind that refresh or hold the HTTP handler until the roster recovers.
    def observe():
        try:
            if detail:
                return _detail(detail[1], scope, agents, deadline)
            sources, active = _occupied(roots, agents(), deadline, managed)
            if history and len(sources) < _MAX_REPOS:
                _discover(scope, sources, history(deadline), deadline)
            return 200, _list(scope, sources, active, deadline)
        finally:
            _lock.release()

    try:
        return _worker.submit(observe).result(timeout=max(0, deadline - time.monotonic()))
    except _errors:
        return 503, {}
