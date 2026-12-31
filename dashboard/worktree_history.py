"""Local first-parent history. Only the history worker touches snapshots or evidence."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import os
import re
import selectors
import secrets
import subprocess
import threading
import time

if __package__:
    from . import worktrees as wt
else:
    import worktrees as wt

_QUERY = re.compile(r"/api/worktrees/history\?repo=([a-f0-9]{32})(?:&(before|page|entry)=([a-f0-9]{32}))?")
_SHA = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")
_PR = re.compile(r"Merge pull request #[0-9]+ from ([A-Za-z0-9][A-Za-z0-9-]{0,38})/(\S+)")
_BRANCH = re.compile(r"Merge branch '([^']+)'(?: into \S+)?")
_MAX_RAW = 2 << 20
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="history")
_pending = {}
_gate = threading.Lock()
_snapshots = OrderedDict()
_generation = None
_index = {}


def _git(place, until, *args):
    """Bound output while reading, including when a commit has an oversized body."""
    end = min(until, time.monotonic() + 2)
    if end <= time.monotonic():
        raise TimeoutError
    env = dict(PATH=os.environ.get("PATH", os.defpath), LC_ALL="C", GIT_OPTIONAL_LOCKS="0",
               GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1", GIT_ALLOW_PROTOCOL="",
               GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    cmd = ["git", "--no-pager", "-C", str(place.folder), f"--git-dir={place.git_dir}",
           f"--work-tree={place.folder}", "-c", "core.fsmonitor=false", "-c", "log.showSignature=false", *args]
    buf = bytearray()
    with subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as proc, selectors.DefaultSelector() as poll:
        try:
            poll.register(proc.stdout, selectors.EVENT_READ)
            while True:
                if time.monotonic() >= end or not poll.select(end - time.monotonic()):
                    raise TimeoutError
                chunk = os.read(proc.stdout.fileno(), min(65536, _MAX_RAW + 1 - len(buf)))
                if not chunk:
                    break
                buf.extend(chunk)
                if len(buf) > _MAX_RAW:
                    raise ValueError
            code = proc.wait(timeout=end - time.monotonic())
            if code and not (code == 1 and args[0] == "merge-base" and not buf):
                raise subprocess.CalledProcessError(code, ["git", args[0]])
        finally:
            if proc.poll() is None:
                proc.kill()
    return buf.decode("utf-8", "replace")


def _stamp(ts):
    dt = datetime.fromtimestamp(ts).astimezone()
    return dict(day=dt.date().isoformat(), at=ts, clock=dt.strftime("%H:%M"), zone=dt.tzname())


def _title(text):
    text = wt._invalid.sub("", text[:1024]).strip()
    text = re.sub(r"(?:\S+@\S+\.\S+|(?<!\w)(?:/|[A-Za-z]:\\)\S+|\b[0-9a-fA-F]{40,64}\b)", "…", text)
    return text[:512] or "Untitled"


def _log(git, revision, count, *, children=False, titles=True):
    fields = "%H%x00%P%x00%ct%x00%s" + ("%x00%b" if titles else "")
    flags = ["--merges"] if children else []
    raw = git("log", "--first-parent", "--no-notes", "-z", f"--format={fields}",
              f"--max-count={count}", *flags, revision, "--")
    if not raw:
        return []
    parts = raw.removesuffix("\0").split("\0")
    step = 5 if titles else 4
    result = []
    for i in range(0, len(parts), step):
        sha, parents, ts, subject, *body = parts[i:i+step]
        parents = parents.split()
        if not all(_SHA.fullmatch(s) for s in [sha, *parents]):
            raise ValueError
        pr = _PR.fullmatch(subject) if len(parents) == 2 else None
        branch = _BRANCH.fullmatch(subject)
        title = next((s for s in body[0].splitlines() if s.strip()), subject) if pr and body else subject
        number = re.search(r"#([1-9][0-9]{0,9}) ", subject) if pr else None
        if len(parents) == 1:
            number = re.search(r" \(#([1-9][0-9]{0,9})\)\Z", subject)
        result.append(dict(pr=int(number[1]) if number else None, sha=sha, parents=parents, ts=int(ts), title=_title(title) if titles else "",
                           branch=pr[2] if pr else branch[1] if branch else None, owner=pr[1] if pr else None))
    return result


def _observations(runtime, common):
    global _generation, _index
    try:
        try:
            import worktree_actors as actors
        except ImportError:
            from agentstack_mail import worktree_actors as actors
        version, rows = actors.observations(runtime, _generation)
        if rows is not None:
            index = {}
            for row in rows:
                index.setdefault(row["repo"], []).append(row)
            _generation, _index = version, index
        key = actors.repo_key(common)
        cutoff = time.time() - 30 * actors.DAY
        return actors, key, [r for r in _index.get(key, ()) if r["last_ts"] > cutoff]
    except (ImportError, OSError, ValueError, TypeError, RuntimeError, AttributeError):
        return None, None, []


def _people(rows):
    people = {}
    for r in sorted(rows, key=lambda r: {"reserved": 1, "visited": 2}.get(r["kind"], 0)):
        uid = wt._id(r["actor"])
        people.setdefault(uid, dict(id=uid, name=r["agent"], kind=r["kind"], program=r["program"],
                                   harness_kind=wt.HARNESS_ALIASES.get(r["program"]),
                                   provider=r["provider"], model=r["model"], locality=r["locality"]))
    return list(people.values())


class Snapshot:
    def __init__(self, source):
        self.scope, self.common, self.place, self.base, self.tip, self.owner, *keys = source
        self.repo_key = keys[0] if keys else None
        self.pages = OrderedDict()
        self.salt = secrets.token_hex(16)
        self.previous = None
        self.touched = time.monotonic()

    def uid(self, sha):
        return wt._id(self.salt, sha)

    def identity(self, row):
        key = self.repo_key or wt._id(self.common)
        return dict(eventKey=wt.prs.digest(key, row["sha"]),
                    parentKey=wt.prs.digest(key, row["parents"][0]) if row["parents"] else None)

    def event(self, row):
        n = len(row["parents"])
        return dict(id=self.uid(row["sha"]), pr=row.get("pr"), kind="merge" if n >= 2 else "single" if n else "root",
                    title=row["title"], **self.identity(row), **_stamp(row["ts"]))

    def listing(self, git, start, repo):
        if start in self.pages:
            self.pages.move_to_end(start)
            return self.pages[start][0]
        rows = _log(git, start, 41)
        if not rows or rows[0]["sha"] != start:
            raise ValueError
        day = datetime.fromtimestamp(rows[0]["ts"]).date()
        if start == self.tip and 0 <= (datetime.now().date()-day).days < 7:
            day = datetime.now().date()
        for i, row in enumerate(rows):
            if i == 40 or (day - datetime.fromtimestamp(row["ts"]).date()).days >= 7:
                rows = rows[:i]
                break
        events = [self.event(r) for r in rows]
        cursor = rows[-1]["parents"][0] if rows[-1]["parents"] else None
        data = dict(repo=repo, base=self.base, zone=events[0]["zone"], page=secrets.token_hex(16),
                    next=secrets.token_hex(16) if cursor else None, events=events, partial=False)
        self.pages[start] = data, rows, cursor
        if len(self.pages) > 8:
            self.pages.popitem(last=False)
        return data

    def evidence(self, git, row, context, base=None):
        actors, key, rows = context
        p = row["parents"]
        branch, owner = row["branch"], row["owner"]
        external = None
        check = (owner and self.owner and owner.lower() != self.owner and not owner.endswith("-"))
        unique = {row["sha"]}
        previous = 0
        if len(p) == 2:
            if not rows and not check:
                return [], None
            lines = git("log", "--no-notes", "--format=%H%x00%an", "-1001", p[0]+".."+p[1], "--").splitlines()
            unique = {line.partition("\0")[0] for line in lines}
            if (check and 0 < len(lines) <= 1000 and
                    all(line.partition("\0")[2] == owner for line in lines)):
                external = "@" + owner
            if not unique:
                return [], external
            if branch and rows:
                # Only local branches can inherit a pre-edit reservation at the fork.
                if owner and owner.lower() != self.owner:
                    base = None
                # Identify the previous same-name merge by ancestry, never by title similarity.
                if self.previous is None:
                    prior = {}
                    log = git("log", "--topo-order", "--merges", "--format=%H%x00%ct%x00%s", "-2049", self.tip, "--")
                    for line in log.splitlines():
                        sha, stamp, subject = line.split("\0", 2)
                        pr, local = _PR.fullmatch(subject), _BRANCH.fullmatch(subject)
                        if pr or local:
                            source = (pr[1].lower(), pr[2]) if pr else (self.owner, local[1])
                            prior.setdefault(source, []).append((sha, int(stamp)))
                    self.previous = prior
                history = self.previous.get((owner.lower() if owner else self.owner, branch), [])
                try:
                    position = history.index((row["sha"], row["ts"]))
                except ValueError:
                    return [], external
                if position and history[position-1][1] <= row["ts"]:
                    return [], external
                if position + 1 < len(history):
                    previous = history[position+1][1]
        if not rows or len(p) > 2:
            return [], external
        return actors.match_history(rows, key, branch if len(p) == 2 else None, previous, row["ts"],
                                    unique, base=base, single=len(p) < 2), external

    def supplement(self, git, row, context, expand):
        result = dict(id=self.uid(row["sha"]), summary_complete=True, bundle_count=0, **self.identity(row))
        p = row["parents"]
        if len(p) != 2:
            matched, _ = self.evidence(git, row, context)
            return dict(result, actors=_people(matched))
        children = _log(git, p[0]+".."+p[1], 33, children=True, titles=expand)
        if len(children) > 32:
            return dict(id=result["id"], summary_complete=False, **self.identity(row))
        if len(children) >= 2:
            evidence, inside = [], []
            for child in reversed(children):
                found = self.supplement_child(git, child, context, expand)
                evidence.extend(found.pop("matches"))
                if expand:
                    inside.append(dict(self.event(child), **found))
            result.update(actors=_people(evidence), bundle_count=len(children))
            if expand:
                result["children"] = inside
        else:
            result.update(self.supplement_child(git, row, context, True))
            result.pop("matches")
            return result
        result.update(self.fork(git, p))
        result.pop("shared", None)
        return result

    def fork(self, git, parents):
        forks = git("merge-base", "--all", *parents).splitlines()
        if len(forks) != 1 or not _SHA.fullmatch(forks[0]):
            return {}
        ts = int(git("show", "--no-patch", "--no-notes", "--format=%ct", forks[0], "--"))
        return dict(base_event=self.uid(forks[0]), baseKey=wt.prs.digest(self.repo_key or wt._id(self.common), forks[0]),
                    fork_at=ts, fork_day=_stamp(ts)["day"],
                    fork_clock=_stamp(ts)["clock"], shared=forks[0])

    def supplement_child(self, git, row, context, detail):
        if len(row["parents"]) != 2:
            return dict(matches=[], actors=[])
        fork = self.fork(git, row["parents"]) if detail or context[2] else {}
        matches, external = self.evidence(git, row, context, fork.pop("shared", None))
        return dict(fork, matches=matches, actors=_people(matches), external=external)

    def request(self, repo, action, token, runtime, deadline):
        def git(*args):
            return _git(self.place, until, *args)

        until = deadline
        if not action:
            return 200, self.listing(git, self.tip, repo)
        for start, (page, rows, cursor) in list(self.pages.items()):
            if action == "before":
                if token == page["next"]:
                    return 200, self.listing(git, cursor, repo)
                continue
            if action == "entry":
                rows = [r for r in rows if self.uid(r["sha"]) == token]
                if not rows:
                    continue
            elif token != page["page"]:
                continue
            self.pages.move_to_end(start)
            if action == "page":
                until = min(deadline, time.monotonic() + .85)
            context = _observations(runtime, self.common)
            if action == "entry":
                return 200, self.supplement(git, rows[0], context, True)
            events = []
            for row in rows:
                try:
                    if time.monotonic() >= until:
                        raise TimeoutError
                    extra = self.supplement(git, row, context, False)
                except wt._errors:
                    extra = dict(id=self.uid(row["sha"]), summary_complete=False)
                events.append(dict(extra, **self.identity(row)))
            return 200, dict(page=token, events=events, partial=any(not r["summary_complete"] for r in events))
        return 409, {}


def _serve(query, scope, runtime, issued, deadline):
    repo, action, token = query
    now = time.monotonic()
    source = issued[1] if issued and now - issued[0] < 300 else None
    for rid in list(_snapshots):
        if now - _snapshots[rid].touched >= 300:
            del _snapshots[rid]
    snap = _snapshots.get(repo)
    if (source and source[0] != scope) or (snap and snap.scope != scope):
        return 403, {}
    if not snap and (not source or action):
        return (409 if action or issued else 404), {}
    if source and (not snap or (snap.base, snap.tip, snap.owner, snap.repo_key) != source[3:]):
        if action:
            return 409, {}
        snap = Snapshot(source)
    roots, managed = scope
    place = source[2] if source else snap.place
    checked, common = wt._locate(place.folder, roots)
    if checked != place or common != snap.common or not wt._source(place, common, managed):
        return 403, {}
    snap.place = place
    if not _SHA.fullmatch(snap.tip) or not snap.base:
        return 409, {}
    ref = "refs/remotes/origin/" + snap.base

    def current():
        try:
            if snap.repo_key:
                url = _git(place, deadline, "config", "--get-all", "remote.origin.url").removesuffix("\n")
                if wt.prs.repository_key(url) != snap.repo_key:
                    return False
            return _git(place, deadline, "rev-parse", "--verify", "--quiet", "--end-of-options", ref).strip() == snap.tip
        except subprocess.CalledProcessError:
            return False

    if not current():
        return 409, {}
    _snapshots[repo] = snap
    _snapshots.move_to_end(repo)
    if len(_snapshots) > 12:
        _snapshots.popitem(last=False)
    snap.touched = now
    code, data = snap.request(repo, action, token, runtime, deadline)
    if not current():
        return 409, {}
    if time.monotonic() >= deadline:
        return 503, {}
    if len(json.dumps(data)) > 512 * 1024:
        return 503, {}
    return code, data


def read(path, scope, runtime, sources):
    match = _QUERY.fullmatch(path)
    if not match:
        return 400, {}
    query = match.groups()
    issued = sources.get(query[0])
    key = scope, runtime, query, issued
    deadline = time.monotonic() + 5
    try:
        with _gate:
            job = _pending.get(key)
            if not job:
                if len(_pending) >= 8:
                    return 503, {}
                job = _pool.submit(_serve, query, scope, runtime, issued, deadline)
                _pending[key] = job
        return job.result(timeout=max(0, deadline-time.monotonic()))
    except (TimeoutError, OverflowError, *wt._errors):
        return 503, {}
    finally:
        with _gate:
            for item in [k for k, job in _pending.items() if job.done()]:
                del _pending[item]
