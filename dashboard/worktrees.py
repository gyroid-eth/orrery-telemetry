"""Local, read-only Git observations. No work runs outside a view request."""
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from copy import deepcopy
import hashlib
import json
import tempfile
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import threading
import time

if __package__:
    from . import worktree_prs as prs
    from . import unpushed_work as work
    from .mobile_projection import provider_fields, HARNESS_ALIASES
else:
    import worktree_prs as prs
    import unpushed_work as work
    from mobile_projection import provider_fields, HARNESS_ALIASES

HEADER = "X-Orrery-Worktrees"
_TTL = 15
_MAX_REPOS = 12
_key = secrets.token_bytes(32)
_lock = threading.Lock()
_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="worktrees")
_cache = {}
_history_sources = {}
_export_sources = {}
_details = {}
_counts = {}
_errors = (OSError, ValueError, RuntimeError, subprocess.SubprocessError, ImportError)


def _id(*parts):
    return hashlib.blake2s(repr(parts).encode(), key=_key, digest_size=16).hexdigest()


_MAX_BYTES = 4 * 1024 * 1024
_MAX_ENTRIES = 4096
_invalid = re.compile(r"[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069\ud800-\udfff]")
_hex = re.compile("[a-f0-9]{32}")


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def parse_title(raw):
    body = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    if (not isinstance(body, dict) or set(body) != {"id", "revision", "title"}
            or not all(isinstance(v, str) for v in body.values())
            or not _hex.fullmatch(body["id"]) or not _hex.fullmatch(body["revision"])
            or _invalid.search(body["title"]) or len(body["title"].strip()) > 160):
        raise ValueError
    body["title"] = body["title"].strip()
    return body


def _entries(path):
    if path is None:
        return {}
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            data = stream.read(_MAX_BYTES + 1)
    except FileNotFoundError:
        return {}
    if len(data) > _MAX_BYTES:
        raise ValueError
    record = json.loads(data.decode(), object_pairs_hook=_unique)
    if (not isinstance(record, dict) or set(record) != {"version", "entries"}
            or type(record["version"]) is not int or record["version"] != 1):
        raise ValueError
    entries = record["entries"]
    if not isinstance(entries, dict) or len(entries) > _MAX_ENTRIES:
        raise ValueError
    for key, entry in entries.items():
        if (not re.fullmatch("[a-f0-9]{64}", key) or not isinstance(entry, dict)
                or set(entry) != {"title", "head"} or not isinstance(entry["head"], str)
                or not prs._oid.fullmatch(entry["head"]) or not isinstance(entry["title"], str)
                or not 0 < len(entry["title"].strip()) <= 160 or _invalid.search(entry["title"])):
            raise ValueError
    return entries


def _store(path, entries):
    global _settings_generation
    raw = json.dumps(dict(version=1, entries=entries), ensure_ascii=False).encode()
    if len(entries) > _MAX_ENTRIES or len(raw) > _MAX_BYTES:
        raise ValueError
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        try:
            out.write(raw)
            out.flush()
            out.close()
            with _admission:
                os.replace(out.name, path)
                _settings_generation += 1
        finally:
            Path(out.name).unlink(missing_ok=True)


def _words(branch):
    leaf = (branch or "").split("/")[-1]
    if not leaf or branch.startswith("exp/") or re.fullmatch(r"\d+|[a-fA-F0-9]{16,}", leaf):
        return ""
    if re.fullmatch(r"combined[-_]\d{8}", leaf):
        return "Combined work"
    words = re.sub(r"[-_]\d{8}$", "", leaf)
    words = re.sub(r"(?<=view)[-_][abAB]$|[-_]spawn$", "", words)
    products = {w.lower(): w for w in ("Codex", "Worktrees", "Mail", "ChatGPT")}
    parts = [products.get(w.lower(), w) for w in re.split("[-_]+", words) if w]
    result = " ".join(parts)
    return "Mail" if parts and parts[0] == "Mail" else result[:1].upper() + result[1:]


def _short(title, manual=False):
    text = title
    if not manual:
        text = re.sub(r"^[a-z]+(?:\([^)]*\))?!?:\s*", "", text)
        if text.isascii():
            text = " ".join(text.split()[:2])
        elif word := re.match(r"[A-Za-z0-9]+(?=\s*[^\x00-\x7f])", text):
            text = word[0]
        else:
            prefix = re.split("[とのをでに・ ]", text[:8], maxsplit=1)[0]
            if len(prefix) >= 3:
                text = prefix
    # The client does final grapheme segmentation for combined Unicode characters.
    limit = 20 if text.isascii() else 8
    return text if len(text) <= limit else text[:limit-1] + "…"


def _fields(row, meta, entries, snapshot, *, detail=False):
    state, pr = prs.classify(snapshot, meta["head"], meta["ancestor"])
    entry = (entries or {}).get(meta["key"])
    words = _words(row["branch"])
    source, title = next((s, t) for s, t in (
        ("base", meta["base"] if row["is_base"] and not row["branch"] else None),
        ("pr", pr), ("commit", meta.get("first")), ("branch", words or row["branch"]),
        ("latest", meta["latest"]), ("none", "Untitled")) if t)
    if entry:
        if detail:
            state["auto_title"] = title
        title, source = entry["title"], "manual"
        short = _short(title, True)
    elif row["is_base"]:
        short = meta["base"]
    elif not row["branch"] and source == "none":
        short = "Earlier version"
    else:
        short = _short(words or title, bool(words))
    return dict(state, id=row["id"], title=title, source=source, short=short,
                title_changed=bool(entry and entry["head"] != meta["head"]),
                revision=_id(row["id"], meta["head"], entry) if entries is not None else None)


def _first_subject(git, meta, base):
    if "first" not in meta and base and not meta["ancestor"]:
        subjects = git("log", "--no-merges", "--reverse", "--format=%s",
                       base + ".." + meta["head"]).decode(errors="replace").splitlines()
        meta["first"] = subjects[0][:512] if subjects else ""


def _subjects(git, meta):
    _first_subject(git, meta, meta["remote"])
    if meta["latest"] is None:
        parents, _, subject = git("log", "-1", "--format=%P%x00%s", meta["head"]).partition(b"\0")
        meta["latest"] = "" if b" " in parents else subject.decode(errors="replace").strip()[:512]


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


def allowed_checkouts(listing, common, roots, deadline):
    """Yield only current, authorized physical checkouts from Git porcelain."""
    for record in listing.split(b"\0\0"):
        if time.monotonic() >= deadline:
            raise TimeoutError
        fields = dict(field.partition(" ")[::2] for field in os.fsdecode(record).split("\0"))
        if "HEAD" not in fields or "prunable" in fields or "bare" in fields:
            continue
        folder = fields.get("worktree", "")
        if not folder.isprintable() or work._boundary(Path(folder), roots) is None:
            continue
        item, actual = _locate(folder, roots)
        if actual == common and item.folder == Path(folder):
            branch = fields.get("branch", "").removeprefix("refs/heads/") or None
            yield item, branch, fields["HEAD"]


# Serialized by _lock. Cache Git output, never the authority to use a checkout.
_listings = OrderedDict()
_scan_marks = OrderedDict()


def _git_stamp(common, place, deadline):
    """Include nested loose refs (an overwrite need not touch the parent directory).
    Unsupported layouts, links or a changing/unreadable walk bypass the cache.
    """
    marks = []
    def visit(path, depth=0, *, linked=False):
        if depth > 40 or len(marks) >= 24000 or time.monotonic() >= deadline:
            raise ValueError
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return
        marks.append((str(path), info.st_dev, info.st_ino, info.st_size,
                      info.st_mtime_ns, info.st_ctime_ns))
        if stat.S_ISDIR(info.st_mode):
            with os.scandir(path) as children:
                for child in children:
                    if linked and depth == 1 and child.name not in (
                            "HEAD", "gitdir", "commondir", "locked", "refs", "config.worktree"):
                        continue
                    visit(child.path, depth+1, linked=linked)
        elif not stat.S_ISREG(info.st_mode):
            raise ValueError

    try:
        for name in ("HEAD", "config", "packed-refs", "refs", "reftable", "worktrees", "shallow", "config.worktree"):
            visit(common / name, linked=name == "worktrees")
        if place.git_dir != common:
            visit(place.git_dir / "HEAD")
        return _id(sorted(marks))
    except (OSError, ValueError):
        return None


def _git_inventory(place, common, deadline, scope, export, stamp):
    key = scope, export, common, place
    now = time.monotonic()
    old = _listings.get(key)
    if stamp and old and old[0] > now and old[1] == stamp:
        _listings.move_to_end(key)
        return old[2]
    git = work._git_reader(place, deadline)
    fmt = ("%(refname)%00%(objectname)%00%(objecttype)%00%(*objectname)%00%(*objecttype)%00"
           "%(creatordate:unix)%00%(symref)%00%(parent)%00%(subject)")
    refs = git("for-each-ref", "--format="+fmt)
    listing = git("worktree", "list", "--porcelain", "-z")
    if (stamp and len(refs)+len(listing) <= _MAX_BYTES
            and stamp == _git_stamp(common, place, deadline)):
        _listings[key] = now + 60, stamp, (refs, listing)
        _listings.move_to_end(key)
        while len(_listings) > 16:
            _listings.popitem(last=False)
    return refs, listing


def _inventory(place, common, deadline, scope):
    # _cache also backs detail and title edits. Never authorize them from raw Git data.
    roots, managed = scope
    checkouts = roots + (managed,) if managed else roots
    stamp = _git_stamp(common, place, deadline)
    until, old = _cache.get((scope, common), (0, None))
    if (stamp and until > time.monotonic() and _scan_marks.get((scope, common)) == (place, stamp)
            and all(_locate(item.folder, checkouts) == (item, common)
                    for _, item, _, _ in old[2].values())):
        return old
    scan = _scan(place, common, checkouts, deadline, scope, stamp)
    _scan_marks[scope, common] = place, stamp
    _scan_marks.move_to_end((scope, common))
    while len(_scan_marks) > 2 * _MAX_REPOS:
        _scan_marks.popitem(last=False)
    _cache[scope, common] = time.monotonic() + _TTL, scan
    return scan


def _scan(place, common, roots, deadline, scope, stamp):
    git = work._git_reader(place, deadline)
    raw, listing = _git_inventory(place, common, deadline, scope, False, stamp)
    refs, tracking = {}, {}
    default = ""
    for line in raw.rstrip(b"\n").split(b"\n"):
        if not line:
            continue
        ref, sha, _, _, _, date, sym, parents, subject = line.decode(errors="replace").split("\0", 8)
        if not ref.startswith(("refs/heads/", "refs/remotes/origin/")):
            continue
        if ref == "refs/remotes/origin/HEAD":
            default = sym.removeprefix("refs/remotes/origin/")
        elif ref.startswith("refs/remotes/origin/"):
            tracking[ref.removeprefix("refs/remotes/origin/")] = sha
        else:
            refs[ref.removeprefix("refs/heads/")] = (sha, int(date or 0), "" if " " in parents else subject[:512])
    # Prefer local only when it includes the known origin tip.
    candidates = (refs.keys() | tracking.keys()) & {"main", "master"}
    base = default or (next(iter(candidates)) if len(candidates) == 1 else None)
    if base not in refs and base not in tracking:
        base = None
    base_sha = refs.get(base, (None,))[0]
    base_ref = "refs/heads/" + base if base else None
    target = base
    remote = tracking.get(base)
    history, key, repo_key = set(), None, None
    if remote:
        try:
            history = set(git("rev-list", remote).decode().splitlines())
        except _errors:
            pass
        try:
            url = git("config", "--get-all", "remote.origin.url").decode().removesuffix("\n")
            repo_key = prs.repository_key(url)
            repo = prs.repository(url)
            if repo:
                key = scope, common, repo, target
        except _errors:
            pass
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
    for item, branch, head in allowed_checkouts(listing, common, roots, deadline):
        if branch and refs.get(branch, (None,))[0] != head:
            continue
        date, subject = refs[branch][1:] if branch else (0, None)
        uid, record = _row(common, item, branch, head, target, remote, base_sha, head in history,
                           branch in outside if branch and outside is not None else None, date, subject)
        rows[uid] = record
    repo_info = dict(id=_id(common), name=common.parent.name, base=base, repoKey=repo_key,
                     tracking=target, tip=prs.digest(repo_key, remote) if repo_key and remote else None)
    if base and base_sha != remote:
        repo_info["comparison_base"] = "local " + base
    return repo_info, (base_ref, base_sha), rows, key


def _row(common, item, branch, head, target, remote, base_sha, ancestor, outside=None, updated=0, subject=None):
    uid = _id(common, item.folder, branch)
    row = dict(id=uid, branch=branch, folder=item.folder.name, head=head[:10],
               not_on_base=outside,
               updated=updated)
    checkout = "ref: refs/heads/" + branch if branch else head
    identity = [str(common), str(item.git_dir), str(item.folder),
                "refs/heads/" + branch if branch else ["detached", head]]
    meta = dict(key=hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest(),
                head=head, checkout=checkout, base=target, remote=remote, ancestor=ancestor,
                latest=subject)
    row.update(is_base=head == (remote or base_sha), base_branch=branch == target and bool(branch))
    return uid, (row, item, head, meta)


# This table is independent of the search inventory and contains occupied places only.
_live = {}
_watch = {}
_active_scans = OrderedDict()


def _active_inventory(place, common, active, deadline, scope, watched, export):
    # _occupied already authorized this request's checkouts. Keep only Git
    # facts here, never people, grants, titles or the projected response.
    items = frozenset(item for owner, item in active if owner == common)
    key = scope, export, common, place, items
    stamp = _git_stamp(common, place, deadline)
    old = _active_scans.get(key)
    if stamp and old and old[0] > time.monotonic() and old[1] == stamp:
        _active_scans.move_to_end(key)
        watched.update(old[2])
        return old[3]
    files = set()
    scan = _active(place, common, active, deadline, scope, files)
    # Optional Git reads can degrade gracefully for this request only.
    complete = None not in files
    files.discard(None)
    watched.update(files)
    if (complete and stamp and len(scan[2]) == len(items)
            and stamp == _git_stamp(common, place, deadline)):
        _active_scans[key] = time.monotonic() + 60, stamp, files, scan
        _active_scans.move_to_end(key)
        while len(_active_scans) > 2 * _MAX_REPOS:
            _active_scans.popitem(last=False)
    return scan


def _active(place, common, active, deadline, scope, watched):
    git = work._git_reader(place, deadline)
    def optional(*args):
        try:
            return git(*args).decode().strip()
        except subprocess.CalledProcessError as exc:
            if exc.returncode != 1 and not (args[0] == "symbolic-ref" and exc.returncode == 128):
                watched.add(None)
            return ""

    watched.update(common / name for name in ("packed-refs", "config", "refs/remotes/origin/HEAD"))
    origin = "refs/remotes/origin/"
    symbolic = optional("symbolic-ref", "-q", origin+"HEAD")
    default = symbolic[len(origin):] if symbolic.startswith(origin) else ""
    bases = [default] if default else ["master", "main"]
    tips = {}
    # Resolve all possible base tips in one Git process.
    prefixes = ("refs/remotes/origin/", "refs/heads/")
    lines = git("for-each-ref", "--format=%(refname) %(objectname)",
                *(prefix + name for name in bases for prefix in prefixes))
    resolved = dict(line.split(" ", 1) for line in lines.decode(errors="replace").splitlines())
    for name in bases:
        for prefix in prefixes:
            ref = prefix + name
            watched.add(common / ref)
            sha = resolved.get(ref, "")
            if prs._oid.fullmatch(sha):
                tips.setdefault(name, {})[prefix] = sha
    base = next(iter(tips)) if len(tips) == 1 else None
    remote = tips.get(base, {}).get("refs/remotes/origin/")
    ref = ("refs/remotes/origin/" if remote else "refs/heads/") + base if base else None
    sha = remote or tips.get(base, {}).get("refs/heads/")
    url = optional("config", "--get-all", "remote.origin.url")
    repo_key, slug = prs.repository_key(url), prs.repository(url)
    key = (scope, common, slug, base) if slug and remote else None
    # Batch only occupied branch refs. Detached HEADs retain the individual check.
    occupied = [(item, _checkout(item)) for owner, item in active if owner == common]
    refs = [head[5:] for _, head in occupied if head and head.startswith("ref: refs/heads/")
            and not re.search(r"[\s*?\[\x00]", head[5:])]
    tips_by_ref = {}
    if len(refs) > 1:
        try:
            # Keep each ancestry result tied to the OID returned by that same call.
            fmt = "--format=%(refname) %(objectname) %(committerdate:unix)"
            for merged in ((True, False) if remote else (False,)):
                option = "--merged=" if merged else "--no-merged="
                lines = git("for-each-ref", fmt, *([option + remote] if remote else []), *refs)
                for line in lines.splitlines():
                    name, oid, date = line.split(b" ", 2)
                    if date.isdigit():
                        tips_by_ref[name] = (oid.decode(), date.decode(), merged)
        except _errors:
            tips_by_ref.clear()
    rows = {}
    for item, checkout in occupied:
        watched.add(item.git_dir / "HEAD")
        if not checkout:
            continue
        branch = checkout.removeprefix("ref: refs/heads/") if checkout.startswith("ref: refs/heads/") else None
        if branch:
            if branch.startswith("/") or ".." in branch.split("/"):
                continue
            watched.add(common / "refs/heads" / branch)
        batched = tips_by_ref.get(checkout[5:].encode()) if branch else None
        if batched:
            head, stamp, ancestor = batched
        else:
            try:
                tip = work._git_reader(item, deadline)("log", "-1", "--no-show-signature", "--format=%H:%ct", "HEAD")
                head, _, stamp = tip.decode().strip().partition(":")
                ancestor = head == remote
            except subprocess.CalledProcessError:
                continue
        if not prs._oid.fullmatch(head) or not branch and checkout != head:
            continue
        if remote and not ancestor and not batched:
            try:
                git("merge-base", "--is-ancestor", head, remote)
                ancestor = True
            except subprocess.CalledProcessError as exc:
                if exc.returncode != 1:
                    watched.add(None)
        uid, record = _row(common, item, branch, head, base, remote, sha, ancestor,
                           False if ancestor else None, int(stamp) if stamp.isdecimal() else 0)
        rows[uid] = record
    info = dict(id=_id(common), name=common.parent.name, base=("origin/"+base if remote else base),
                repoKey=repo_key, tracking=base, tip=prs.digest(repo_key or _id(common),remote) if remote else None)
    return info, (ref,sha), rows, key


def _revision(scope, roster, watched, keys):
    def stamp(path):
        try:
            st = path.lstat()
            return st.st_ino, st.st_size, st.st_mtime_ns
        except OSError:
            return None
    people = [(_person(a), a.get("cwd"), a.get("grants")) for a in roster]
    return _id(scope, people, [(str(p),stamp(p)) for p in sorted(watched)],
               [(id(prs.lookup(k)), prs.objects_version(k)) for k in sorted(keys, key=str)])


def _rank(agent):
    return {"ask": 0, "question": 0, "work": 1}.get(agent["state"], 2)


def _priority(row):
    rank = min(map(_rank, row["agents"]), default=3)
    priority = min((a.get("reservation", 257) for a in row["agents"] if _rank(a)==rank), default=257)
    return (rank, priority, row["not_on_base"] is not True, -row["updated"], row["id"])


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


def _person(agent):
    provider, model, locality = provider_fields(agent)
    program = agent.get("program")
    role = (agent.get("role") or "").strip()
    instruction = agent.get("instruction") or {}
    updated = (agent.get("annot") or {}).get("role_updated_at") or 0
    subject = ""
    if not role or (agent.get("parent_agent") and (instruction.get("ts") or 0) > updated):
        raw = instruction.get("subject")
        if isinstance(raw, str):
            subject = re.sub(r"^(?:(?:#\d+|【#?\d+】|\[#?\d+\])[\s:：-]*)+", "",
                             _invalid.sub("", raw).strip())[:512]
            if re.match(r"^(?:re\s*[:：]|返信|了解|完了|受領|共有|公開可|要修正|講評結果|講評返答)", subject, re.I):
                subject = ""
    return dict(**({"waiting": (agent["open_stickers"] or {}).get("count")} if "open_stickers" in agent else {}),
                name=agent["name"], subject=subject, role=role, revision=agent["session_action_revision"],
                role_updated_at=updated, provider=provider, model=model, locality=locality,
                program=program if program in HARNESS_ALIASES else "",
                harness_kind=agent.get("harness_kind") or program,
                state=agent.get("act_disp") or agent.get("act_state"))


def _occupied(roots, agents, deadline, managed=None, *, include_cwd=False):
    sources, active = {}, {}
    for agent in agents:
        seen = set()
        for path, branch, head in [*agent.get("grants", ()), (agent.get("cwd"), None, None)]:
            if time.monotonic() >= deadline:
                break
            reserved = branch is not None or head is not None
            place, common = _locate(path, roots)
            if place and len(sources) < _MAX_REPOS and _source(place, common, managed):
                sources[common] = place
            elif not place and managed:
                place, common = _locate(path, roots + (managed,))
            if not place or place in seen or (seen and not reserved and not include_cwd):
                continue
            person = _person(agent)
            if reserved:
                if _checkout(place) != ("ref: refs/heads/" + branch if branch else head):
                    continue
                if task := agent.get("_tasks", {}).get(str(path)):
                    person["task"] = task
                person["reservation"] = len(seen) + 1
            active.setdefault((common, place), []).append(person)
            seen.add(place)
    return sources, active


def _personal(tree):
    return (tree["is_base"] or tree["base_branch"] or tree.get("not_on_base") is False
            or tree["merge"] in ("Merged", "Closed"))


def _activity_title(tree):
    if tree["agents"] and _personal(tree):
        person = tree["agents"][0]
        source, title = next((s, person[k]) for s, k in (
            ("mail", "subject"), ("role", "role"), ("name", "name")) if person.get(k))
        tree.update(title=title, short=_short(title, True), source=source)
    elif tree["source"] != "manual" and tree.get("updated"):
        # A newer role belongs to this person, never to the whole checkout.
        for person in tree["agents"]:
            if person.get("role") and person.get("role_updated_at", 0) > tree["updated"]:
                person["prefer_role"] = True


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


def _list(scope, sources, active, deadline, entries, roster, export, inventory, runtime, picking=False):
    watched = {Path(runtime) / p for p in ("worktree-titles.json","worktree-actors.json","worktree-git-ops.json")} if runtime else set()
    if runtime and not export:
        watched.add(Path(runtime)/"worktree-repos.json")
    table = _cache if inventory else {} if export else _live
    if not inventory and not export:
        table.clear()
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
        if not inventory:
            try:
                table[key] = now + 300, _active_inventory(place, common, active, deadline, scope, watched, export)
            except _errors:
                partial = True
            continue
        try:
            _inventory(place, common, deadline, scope)
        except _errors:
            _cache.pop(key, None)
            partial = True
    scans = [(place, common, table[scope, common][1]) for common, place in sources.items()
             if (scope, common) in table]
    keys = {scan[3] for _, _, scan in scans if scan[3]}
    snapshots = {k: prs.lookup(k) for k in keys} if not inventory else prs.snapshots(keys)
    issued = {}
    # A default peer catalog uses scoped export IDs. Reuse them only for selection.
    if export and not picking:
        _export_ids.clear()
    for place, common, (repo, (_, base), rows, pr_key) in scans:
        if export:
            if picking:
                repo = dict(repo, choice=repo["id"])
            repo = dict(repo, id=_id("export", scope, common, repo["repoKey"], repo["tracking"], repo["tip"]))
            if not picking:
                _export_ids[scope, common] = repo["id"]
        key = scope, common
        snapshot = snapshots.get(pr_key)
        items = []
        for row, item, head, meta in rows.values():
            agents = active.get((common, item), [])
            if agents and _checkout(item) != ("ref: refs/heads/" + row["branch"] if row["branch"] else head):
                agents = []
                table[key] = now, table[key][1]
            tree = dict(row, dirty=None, agents=sorted(agents, key=_rank))
            tree.update(_fields(row, meta, entries, snapshot))
            if (agents and not inventory and "first" not in meta and not _personal(tree)
                    and tree["source"] not in ("manual", "pr")):
                try:
                    _first_subject(work._git_reader(item, deadline), meta, base)
                    tree.update(_fields(row, meta, entries, snapshot))
                except _errors:
                    pass  # Keep the branch label when Git runs out of time.
            items.append(tree)
        trees = _ordered(items, rows)
        meta = next((item[3] for item in rows.values()), {})
        if not inventory and repo["base"] and repo["base"].startswith("origin/"):
            meta = dict(base=repo["tracking"], remote=base)
        if meta.get("remote"):
            issued[repo["id"]] = now, (scope, common, place, meta["base"], meta["remote"],
                                       pr_key[2].split("/")[1] if pr_key else None, repo["repoKey"])
        result.append(dict(repo, trees=trees, history_available=repo["id"] in issued))
        if not inventory:
            result[-1]["dag"] = _dag().issue(scope, export, common, place, repo, pr_key, trees, owners=tuple(
                a["_owner"] for a in roster if a.get("_owner") and not export), launches=tuple(
                (a["name"], a["session_action_revision"], a["_actor"], a["created"])
                for a in roster if a.get("_actor")))
        if inventory and base:
            pending.extend((t, place, base, rows[t["id"]][3], snapshot)
                           for i, t in enumerate(trees[:12]) if i < 6 or t["agents"])
    global _history_sources, _export_sources
    if export:
        _export_sources = issued
    elif not inventory:
        _history_sources = issued
    # All repositories have a list before any revision walks. One shared budget.
    until = min(deadline, time.monotonic() + .3)
    for tree, place, base, meta, snapshot in pending:
        if time.monotonic() >= until:
            break
        try:
            git = work._git_reader(place, until)
            tree["ahead"], tree["behind"] = _progress(git, base, meta["head"])
            if (tree["agents"] and not tree["branch"] and not tree["is_base"]
                    and tree["merge"] not in ("Merged", "Closed") and meta["remote"]):
                if "related" not in meta:
                    try:
                        common = git("merge-base", meta["remote"], meta["head"]).decode().strip()
                        meta["related"] = bool(prs._oid.fullmatch(common))
                    except subprocess.CalledProcessError as exc:
                        if exc.returncode != 1:
                            raise
                        meta["related"] = False
                tree["related"] = meta["related"]
            _subjects(git, meta)
            tree.update(_fields(tree, meta, entries, snapshot))
        except _errors:
            continue
    placed = set()
    for repo in result:
        for tree in repo["trees"]:
            _activity_title(tree)
            placed.update(a["name"] for a in tree["agents"])
    unassigned = [_person(a) for a in roster if a["name"] not in placed]
    if not inventory:
        _watch[export] = scope, watched, keys, now
    return dict(v=2, revision=_revision(scope, roster, watched, keys), repos=result, unassigned=sorted(unassigned, key=_rank),
                partial=partial, can_edit=entries is not None, titles_unavailable=entries is None)


def _resolve(uid, allowed, deadline, *, editing=False):
    roots, managed = allowed
    checkouts = roots + (managed,) if managed else roots
    for (scope, common), (until, (_, (base_ref, base), rows, key)) in [*_live.items(), *_cache.items()]:
        if allowed != scope or uid not in rows:
            continue
        if time.monotonic() > until + (0 if editing else _TTL):
            continue
        row, place, head, meta = rows[uid]
        if _locate(place.folder, checkouts) != (place, common):
            return
        git = work._git_reader(place, deadline)
        revisions = ["HEAD"] + ([base_ref] if base else [])
        expected = [head] + ([base] if base else [])
        if git("rev-parse", *revisions).decode().splitlines() != expected or _checkout(place) != meta["checkout"]:
            return
        return row, place, head, meta, git, base, common, key


def _detail(uid, allowed, agents, deadline, entries):
    resolved = _resolve(uid, allowed, deadline)
    if resolved:
        row, place, head, meta, git, base, common, key = resolved
        roots, managed = allowed
        meta = meta.copy()
        _subjects(git, meta)
        fields = _fields(row, meta, entries, prs.lookup(key), detail=True)
        merged = fields["merge"] == "Merged"
        pair = (base, head, merged)
        details = dict(ahead=None, behind=None, equivalent=None, distinct=None)
        if base and (not row["branch"] or pair not in _details):
            try:
                ahead, behind = _progress(git, base, head)
                details.update(ahead=ahead, behind=behind)
                if not merged and row["branch"] and 0 < ahead <= 100 and behind:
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
        if not _resolve(uid, allowed, deadline):
            return 404, {}
        people = sorted(active.get((common, place), []), key=_rank)
        tree = dict(row, **fields)
        tree["agents"] = people
        _activity_title(tree)
        for k in ("title", "source", "short"):
            fields[k] = tree[k]
        progress = dict(_details.get(pair, details) if row["branch"] else details)
        if merged:
            progress.pop("equivalent")
            progress.pop("distinct")
        return 200, dict(progress, dirty=status["uncommitted"], unpushed=status["unpushed"],
                         agents=people, **fields)
    return 404, {}


def _scope(allowed_roots, managed):
    roots = tuple(sorted(map(Path, allowed_roots), key=lambda p: -len(p.parts)))
    return roots, Path(os.path.realpath(managed)) if managed and os.path.isdir(managed) else None


def save(raw, roots, managed, runtime):
    try:
        body = parse_title(raw)
    except (ValueError, RecursionError):
        return 400, {}
    try:
        import fcntl
        path = Path(runtime) / "worktree-titles.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        with _lock:
            fd = os.open(str(path) + ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            with os.fdopen(fd, "r+b") as lock:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    return 503, {}
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                entries = _entries(path)
                scope = _scope(roots, managed)
                uid = body["id"]
                if not any(k[0] == scope and uid in v[1][2] for k, v in [*_live.items(), *_cache.items()]):
                    return 404, {}
                resolved = _resolve(uid, scope, time.monotonic() + work.GIT_TIMEOUT, editing=True)
                if not resolved:
                    for key, (_, scan) in list(_cache.items()):
                        if key[0] == scope and uid in scan[2]:
                            del _cache[key]
                    return 409, {}
                row, _, head, meta, _, _, _, key = resolved
                saved = entries.get(meta["key"])
                if body["revision"] != _id(uid, head, saved):
                    return 409, {}
                if body["title"]:
                    entries[meta["key"]] = dict(title=body["title"], head=head)
                else:
                    entries.pop(meta["key"], None)
                _store(path, entries)
                return 200, _fields(row, meta, entries, prs.lookup(key), detail=True)
    except _errors:
        return 503, {}


def _dag():
    if __package__:
        from . import worktree_dag
    else:
        import worktree_dag
    return worktree_dag


# Only the viewing dashboard stores preferences. Owner queries contain opaque
# directory components, never a path supplied by the browser or another PC.
def _tag(path):
    return hashlib.blake2s(os.fsencode(path), digest_size=16).hexdigest()


def _children(scope, parent):
    roots, managed = scope
    if parent is None:
        return list(roots)
    if (parent.resolve(strict=True) != parent or not work._boundary(parent, roots)
            or managed and parent.is_relative_to(managed)):
        raise ValueError
    with os.scandir(parent) as entries:
        return sorted((Path(e.path) for e in entries if not e.name.startswith(".")
                       and e.name.isprintable() and e.is_dir(follow_symlinks=False)
                       and (not managed or not Path(e.path).is_relative_to(managed))),
                      key=lambda p: p.name.casefold())


_routes = OrderedDict()


def _folder(scope, token, cache):
    # Cache spelling only. Both browsing and addition revalidate physical boundaries.
    cached = _routes.get((scope, token))
    if cached:
        return cached
    parent = None
    if not re.fullmatch(r"(?:[0-9a-f]{32}){0,12}", token):
        raise ValueError
    for i in range(0, len(token), 32):
        if parent not in cache:
            cache[parent] = {_tag(p): p for p in _children(scope, parent)}
        if token[i:i+32] not in cache[parent]:
            raise ValueError
        parent = cache[parent][token[i:i+32]]
    if parent:
        _routes[scope, token] = parent
        if len(_routes) > 256:
            _routes.popitem(last=False)
    return parent


def _candidate(scope, folder):
    place, common = _locate(folder, scope[0])
    if not place or not common or place.folder != folder or not _source(place, common, scope[1]):
        return None, None
    if not (common/"objects").is_dir() or not (place.git_dir/"HEAD").is_file() or (place.git_dir/"HEAD").is_symlink():
        return None, None
    return place, common


def browse(scope, token, offset, query):
    parent = _folder(scope, token, {})
    if parent:
        prefixes = dict.fromkeys(_children(scope, parent), token)
    else:
        # One level across all roots. Keep root repositories selectable too.
        prefixes = {}
        for root in scope[0]:
            try:
                children = _children(scope, root)
            except (OSError, ValueError):
                continue
            if os.path.lexists(root/".git"):
                prefixes[root] = ""
            prefixes.update(dict.fromkeys(children, _tag(root)))
    needle = query.casefold()
    # Group before pagination. Prefer the main checkout even if a linked one sorts first.
    repos, folders = {}, []
    for p in prefixes:
        if needle not in p.name.casefold():
            continue
        marker = p/".git"
        if not os.path.lexists(marker):
            folders.append((p, "", "folder"))
            continue
        _, common = _candidate(scope, p)
        if not common:
            folders.append((p, "", "outside"))
        elif common not in repos or marker == common:
            repos[common] = (p, _tag(common), "")
    items = sorted(repos.values(), key=lambda row: row[0].name.casefold()) + folders
    rows = [dict(name="~" if p == Path.home() else p.name, folder=prefixes[p]+_tag(p), key=key, reason=reason)
            for p, key, reason in items[offset:offset+48]]
    return dict(folders=rows, more=len(items)>offset+48)


def preferences(runtime):
    path = Path(runtime)/"worktree-repos.json" if runtime else None
    if not path or not path.exists():
        return {}
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        return json.loads(f.read(_MAX_BYTES+1))["entries"]


_export_ids = {}


def _selected(scope, sources, active, prefs, menu, export):
    cache, rows, added = {}, [], {}
    for key, row in prefs.items():
        if row.get("folder") and not row.get("hidden"):
            try:
                place, common = _candidate(scope, _folder(scope, row["folder"], cache))
                if common and _tag(common) == key:
                    added[common] = place
            except (KeyError, OSError, ValueError):
                continue
    for common, place in list(sources.items()):
        if prefs.get(_tag(common), {}).get("hidden"):
            del sources[common]
    if added:
        ordered = {**added, **sources}
        sources.clear()
        sources.update(list(ordered.items())[:_MAX_REPOS])
    if menu:
        for common in sources:
            key = _tag(common)
            uid = _export_ids.get((scope, common)) if export and not prefs else None
            rows.append(dict(key=key, id=uid or _id(common), name=common.parent.name, manual=common in added,
                             count=sum(len(v) for (c, _), v in active.items() if c == common)))
        return dict(rows=rows, counts={k:sum(len(v) for (c, _), v in active.items() if _tag(c)==k)
                                      for k, r in prefs.items() if r.get("hidden")})


_inflight = {}
_admission = threading.Lock()
_settings_generation = 0
_roster_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wt-roster")
_roster_lock = threading.Lock()
_roster_flight = {}
_roster_cache = {}
_ROSTER_WAIT = 0.8
_ROSTER_FRESH = 15
_ROSTER_TTL = 60


def _roster_snapshot(scope, agents, wait=_ROSTER_WAIT):
    """Non-blocking display roster shared across local and peer views (never used for actions).

    Fast PCs always fetch a fresh roster; only a slow fetch (>= _ROSTER_WAIT) reuses its
    completed result for _ROSTER_FRESH seconds so subsequent polls don't re-enter partial mode.
    """
    key = (scope, id(agents))
    now = time.monotonic()
    done_cb = None
    with _roster_lock:
        cached = _roster_cache.get(key)
        if cached and cached[2] and now - cached[0] <= _ROSTER_FRESH:
            return cached[1], False
        flight = _roster_flight.get(key)
        if flight is None:
            started = time.monotonic()
            flight = _roster_pool.submit(lambda: list(agents()))
            _roster_flight[key] = flight
            def done_cb(f, k=key, t0=started):
                with _roster_lock:
                    if _roster_flight.get(k) is f:
                        del _roster_flight[k]
                    if not f.cancelled() and f.exception() is None:
                        done = time.monotonic()
                        _roster_cache[k] = (done, f.result(), done - t0 >= wait)
    if done_cb is not None:
        # Attach outside _roster_lock: Future calls callbacks inline when already done.
        flight.add_done_callback(done_cb)
    try:
        return flight.result(timeout=wait), False
    except TimeoutError:
        with _roster_lock:
            cached = _roster_cache.get(key)
        if cached and time.monotonic() - cached[0] <= _ROSTER_TTL:
            return cached[1], True
        return [], True


def read(path, allowed_roots, agents, *, managed=None, history=None, runtime=None, export=False,
         picks=None, menu=False, git_actors=False, backfill=None):
    if picks is not None or menu or path not in ("/api/worktrees", "/api/worktrees/revision"):
        return _read(path, allowed_roots, agents, managed=managed, history=history, runtime=runtime,
                     export=export, picks=picks, menu=menu, git_actors=git_actors, backfill=backfill)
    # Share only overlapping identical displays. Action checks and picker
    # transactions never join a display, nor can they reuse a completed one.
    roots = tuple(allowed_roots)
    with _admission:
        generation = _settings_generation
        key = path, export, roots, managed, runtime, id(agents), id(history), generation
        pending = _inflight.get(key)
        if pending is None:
            _inflight[key] = flight = Future()
    if pending is not None:
        try:
            return deepcopy(pending.result(timeout=work.REQUEST_BUDGET))
        except TimeoutError:
            return 503, {}
    try:
        result = _read(path, roots, agents, managed=managed, history=history, runtime=runtime, export=export)
        # A preference write can land between selecting rows and stamping
        # files. Never let that earlier list carry the new revision.
        with _admission:
            superseded = generation != _settings_generation
        if superseded and "revision" in result[1]:
            result[1]["revision"] = _id("superseded", generation, result[1]["revision"])
    except BaseException as error:
        flight.set_exception(error)
        raise
    finally:
        with _admission:
            del _inflight[key]
    flight.set_result(result)
    return result[0], result[1].copy()  # The local HTTP handler adds machine.


def _read(path, allowed_roots, agents, *, managed=None, history=None, runtime=None, export=False,
          picks=None, menu=False, git_actors=False, backfill=None):
    if export and path == "/api/worktrees/inventory":
        return 400, {}
    page = re.fullmatch(r"/api/worktrees/history\?repo=([0-9a-f]{32})&page=([0-9a-f]{32})", path)
    dag = page and _dag().resolve(_scope(allowed_roots, managed), export, *page.groups())
    if not dag and path.startswith("/api/worktrees/history"):
        if __package__:
            from . import worktree_history
        else:
            import worktree_history
        if export and path.partition("repo=")[2][:32] not in _export_sources:
            return 409, {}
        return worktree_history.read(path, _scope(allowed_roots, managed), runtime,
                                     _export_sources if export else _history_sources)
    detail = re.fullmatch(r"/api/worktrees/detail\?id=([0-9a-f]{32})", path)
    if not dag and not detail and path not in ("/api/worktrees","/api/worktrees/revision","/api/worktrees/inventory"):
        return 400, {}
    scope = _scope(allowed_roots, managed)
    deadline = time.monotonic() + work.REQUEST_BUDGET
    roots, managed = scope
    revision = path.endswith("/revision")
    roster = None
    roster_partial = False
    if revision:
        with _lock:
            old, watched, keys, created = _watch.get(export, (None, None, None, 0))
        if old != scope or time.monotonic() - created >= 240:
            return 200, dict(v=2, revision=_id("expired", scope))
        # Fetch roster outside _lock so slow tmux/ps refreshes cannot block /history or /detail.
        try:
            roster = list(getattr(agents, "revision", agents)())
        except _errors:
            return 503, {}
        with _lock:
            old, watched, keys, created = _watch.get(export, (None, None, None, 0))
            if old != scope or time.monotonic() - created >= 240:
                return 200, dict(v=2, revision=_id("expired", scope))
            return 200, dict(v=2, revision=_revision(scope, roster, watched, keys))
    if not dag and not detail:
        try:
            if path == "/api/worktrees" and picks is None and not menu:
                roster, roster_partial = _roster_snapshot(scope, agents)
            else:
                roster = list(agents())
        except _errors:
            return 503, {}
        if time.monotonic() >= deadline:
            return 503, {}
    if not _lock.acquire(timeout=work.GIT_TIMEOUT):
        return 503, {}

    # A roster refresh may outlast the Git budget. Do not queue another scan
    # behind that refresh or hold the HTTP handler until the roster recovers.
    def observe():
        try:
            try:
                entries = _entries(Path(runtime) / "worktree-titles.json" if runtime else None)
            except _errors:
                entries = None
            if dag and dag.reader:
                if export or not hasattr(agents, "reader"):
                    return 403, {}
                return agents.reader(dag.reader)
            if dag:
                return _dag().read(dag, page[2], entries, runtime, deadline,
                                   git_actors=git_actors, backfill=backfill)
            if detail:
                return _detail(detail[1], scope, agents, deadline, entries)
            rows = roster
            if roster_partial:
                # Stale roster is display-only: never grant actions or assert stale live state.
                rows = [dict(a, session_action_revision="", grants=(), act_state="", act_disp="") for a in rows]
            elif not export and hasattr(agents, "owner") and path == "/api/worktrees":
                rows = [dict(a, _owner=agents.owner(a)) for a in rows]
            sources, active = _occupied(roots, rows, deadline, managed)
            if history and len(sources) < _MAX_REPOS:
                _discover(scope, sources, history(deadline), deadline)
            prefs = picks
            if prefs is None and not export:
                prefs = preferences(runtime).get("local", {})
            if prefs or menu:
                listing = _selected(scope, sources, active, prefs or {}, menu, export)
                if menu:
                    return 200, listing
            result = _list(scope, sources, active, deadline, entries, rows, export,
                           path.endswith("/inventory"), runtime, bool(picks))
            if roster_partial:
                result["partial"] = True
            return 200, result
        finally:
            _lock.release()

    try:
        return _worker.submit(observe).result(timeout=max(0, deadline - time.monotonic()))
    except _errors:
        return 503, {}

def _launch_repo_id(common):
    info = common.stat()
    return _id(common, info.st_dev, info.st_ino)


def _launch_owners(roots, agents, deadline, managed):
    # A valid reservation elsewhere does not make the current checkout vacant.
    _, active = _occupied(roots, agents(), deadline, managed, include_cwd=True)
    if time.monotonic() >= deadline:
        raise TimeoutError
    return active


def launch_choices(path, allowed, managed, agents, runtime, create):
    """No discovery or PR refresh. Never grant launch rights via the managed root."""
    scope = _scope(allowed, managed)
    roots, extra = scope
    place, common = _locate(path, roots)
    if not place or not common:
        return {}
    deadline = time.monotonic() + work.REQUEST_BUDGET
    if not _lock.acquire(timeout=work.GIT_TIMEOUT):
        return {}
    try:
        if (scope, common) not in _cache and len(_cache) >= 2 * _MAX_REPOS:
            del _cache[min(_cache, key=lambda k: _cache[k][0])]
        repo, (_, tip), rows, key = _inventory(place, common, deadline, scope)
    finally:
        _lock.release()
    snapshot = prs.lookup(key) if key else None
    entries = _entries(Path(runtime) / "worktree-titles.json")
    active = _launch_owners(roots, agents, deadline, extra)
    choices = []
    for row, item, sha, meta in rows.values():
        if not work._boundary(item.folder, roots) or not sha.strip("0"):
            continue
        people = active.get((common, item), [])
        fields = _fields(row, meta, entries, snapshot)
        merged = fields["merge"] == "Merged" or row["not_on_base"] is False
        choices.append(dict(path=str(item.folder), branch=row["branch"] or "", sha=sha,
                            title=fields["title"], updated=row["updated"], merged=merged,
                            people=[{k: a[k] for k in ("name","revision","provider","program","harness_kind","locality")}
                                    for a in people]))
    if not choices:
        return {}
    return dict(repo=_launch_repo_id(common), choices=choices, create=create, now=int(time.time()),
                source=str(place.folder), base=repo["base"], tip=tip)


def verify_launch(path, allowed, managed, agents, choice):
    """Check just this physical checkout. A named branch may advance in place."""
    roots, extra = _scope(allowed, managed)
    item, common = _locate(path, roots)
    if not common or not item or str(item.folder) != path or _launch_repo_id(common) != choice["repo"]:
        raise ValueError
    deadline = time.monotonic() + work.REQUEST_BUDGET
    git = work._git_reader(item, deadline)
    if choice["mode"] == "create":
        if git("cat-file", "-t", choice["sha"]).strip() != b"commit":
            raise ValueError
        return []
    branch = choice["branch"]
    if _checkout(item) != ("ref: refs/heads/" + branch if branch else choice["sha"]):
        raise ValueError
    git("rev-parse", "--verify", "HEAD^{commit}")
    people = _launch_owners(roots, agents, deadline, extra).get((common, item), [])
    return [a["name"] for a in people if a["name"] + ":" + a["revision"] not in choice["owners"]]
