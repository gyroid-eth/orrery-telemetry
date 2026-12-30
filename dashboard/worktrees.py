"""Local, read-only Git observations. No work runs outside a view request."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import re
import secrets
import subprocess
import threading
import time

if __package__:
    from . import unpushed_work as work
else:
    import unpushed_work as work

HEADER = "X-Orrery-Worktrees"
_TTL = 15
_key = secrets.token_bytes(32)
_lock = threading.Lock()
_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="worktrees")
_cache = {}
_details = {}
_errors = (OSError, ValueError, RuntimeError, subprocess.SubprocessError)


def _id(*parts):
    return hashlib.blake2s(repr(parts).encode(), key=_key, digest_size=16).hexdigest()


def _locate(path, roots):
    try:
        if path and Path(path).is_absolute() and work._boundary(Path(path), roots):
            resolved = Path(path).resolve(strict=True)
            if not resolved.is_dir() or re.search(r"[*?\[]", str(resolved)):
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
    refs = {}
    default = ""
    for line in git("for-each-ref", "--format=%(refname)%00%(objectname)%00%(committerdate:unix)%00%(symref)",
                    "refs/heads/", "refs/remotes/origin/HEAD").splitlines():
        ref, sha, date, sym = line.decode().split("\0")
        if ref == "refs/remotes/origin/HEAD":
            default = sym.removeprefix("refs/remotes/origin/")
        else:
            refs[ref.removeprefix("refs/heads/")] = (sha, int(date or 0))
    # Compare against the local default branch. Do not guess between two candidates.
    candidates = refs.keys() & {"main", "master"}
    base = default if default in refs else (next(iter(candidates)) if not default and len(candidates) == 1 else None)
    base_sha = refs[base][0] if base else None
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
    return dict(id=_id(common), name=common.parent.name, base=base), base_sha, rows


def _priority(row):
    agents = row["agents"]
    return (not any(a["state"] == "ask" for a in agents), not agents,
            row["not_on_base"] is not True, -row["updated"], row["id"])


def _list(roots, agents, sessions, deadline):
    sources, active = {}, {}
    for agent in agents:
        if time.monotonic() >= deadline:
            raise TimeoutError
        name = agent["name"]
        session = sessions.get(name, {})
        if (not agent.get("running") or not agent.get("created") or agent["created"] != session.get("created")
                or agent.get("surface") != "tmux" or not agent.get("mail_linked") or agent.get("retired_but_alive")):
            continue
        place, common = _locate(session.get("cwd"), roots)
        if place:
            sources[common] = place
            active.setdefault(place.folder, []).append(dict(name=name, created=agent["created"],
                                                            state=agent.get("act_disp") or agent.get("act_state")))
    result, partial = [], False
    now = time.monotonic()
    for key in list(_cache):
        if _cache[key][0] <= now or key[0] != roots:
            del _cache[key]
    for common, place in sources.items():
        if time.monotonic() >= deadline:
            partial = True
            break
        key = (roots, common)
        if key not in _cache:
            try:
                _cache[key] = now + _TTL, _scan(place, common, roots, deadline)
            except _errors:
                partial = True
                continue
        repo, _, rows = _cache[key][1]
        items = [dict(row, agents=active.get(item.folder, [])) for row, item, _ in rows.values()]
        result.append(dict(repo, trees=sorted(items, key=_priority)))
    return dict(repos=result, partial=partial)


def _detail(uid, roots, deadline):
    for (scope, common), (until, (repo, base, rows)) in _cache.items():
        if roots != scope or uid not in rows or time.monotonic() > until + _TTL:
            continue
        row, place, head = rows[uid]
        if _locate(place.folder, roots) != (place, common):
            break
        git = work._git_reader(place, deadline)
        revisions = ["HEAD"] + (["refs/heads/" + repo["base"]] if base else [])
        expected = [head] + ([base] if base else [])
        if git("rev-parse", *revisions).decode().splitlines() != expected:
            break
        if git("rev-parse", "--symbolic-full-name", "HEAD").decode().strip() != (
                "refs/heads/" + row["branch"] if row["branch"] else "HEAD"):
            break
        pair = (base, head)
        details = dict(ahead=None, behind=None, equivalent=None, distinct=None)
        if base and row["branch"] and pair not in _details:
            try:
                behind, ahead = map(int, git("rev-list", "--left-right", "--count", base+"..."+head).split())
                details.update(ahead=ahead, behind=behind)
                if 0 < ahead <= 100 and behind:
                    patches = git("cherry", base, head).splitlines()
                    details.update(equivalent=sum(p.startswith(b"- ") for p in patches),
                                   distinct=sum(p.startswith(b"+ ") for p in patches))
                if len(_details) >= 256:
                    _details.pop(next(iter(_details)))
                _details[pair] = details
            except _errors:
                pass
        status = work._inspect(place, deadline)
        return 200, dict(_details.get(pair, details) if row["branch"] else details,
                         dirty=status["uncommitted"], unpushed=status["unpushed"])
    return 404, {}


def read(path, allowed_roots, agents, sessions):
    detail = re.fullmatch(r"/api/worktrees/detail\?id=([0-9a-f]{32})", path)
    if not detail and path != "/api/worktrees":
        return 400, {}
    roots = tuple(sorted(map(Path, allowed_roots), key=lambda p: -len(p.parts)))
    deadline = time.monotonic() + work.REQUEST_BUDGET
    if not _lock.acquire(timeout=work.GIT_TIMEOUT):
        return 503, {}

    # A roster refresh may outlast the Git budget. Do not queue another scan
    # behind that refresh or hold the HTTP handler until the roster recovers.
    def observe():
        try:
            if detail:
                return _detail(detail[1], roots, deadline)
            rows = agents()
            if time.monotonic() >= deadline:
                raise TimeoutError
            return 200, _list(roots, rows, sessions(), deadline)
        finally:
            _lock.release()

    try:
        return _worker.submit(observe).result(timeout=max(0, deadline - time.monotonic()))
    except _errors:
        return 503, {}
