"""Optional GitHub metadata. Only active Worktrees list reads schedule work."""
from concurrent.futures import ThreadPoolExecutor
import json
import hashlib
import os
from pathlib import Path
import re
import subprocess
import threading
import time

_TTL = 900
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="worktree-prs")
_lock = threading.Lock()
_slots = {}
_oid = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")


def repository(url):
    match = re.fullmatch(r"(?:https://github\.com/|ssh://git@github\.com/|git@github\.com:)"
                         r"([A-Za-z0-9][A-Za-z0-9-]{0,38})/([A-Za-z0-9_.-]{1,104})/?", url)
    if not match:
        return None
    owner, name = match.groups()
    name = name.removesuffix(".git")
    if not name.strip(".") or len(name) > 100 or owner.endswith("-"):
        return None
    return f"github.com/{owner}/{name}".lower()


def digest(*fields):
    return hashlib.sha256(json.dumps(["v1", *fields], separators=(",", ":")).encode()).hexdigest()


def repository_key(url):
    """Never coalesce local paths, aliases, credentials or ambiguous transports."""
    github = repository(url)
    if github:
        return digest(github)
    match = re.fullmatch(r"(https://|ssh://git@|git@)([\w.-]+\.[a-zA-Z]{2,})(?::([0-9]+))?([:/])"
                         r"([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+)/?", url, re.ASCII)
    if not match:
        return None
    scheme, host, port, sep, path = match.groups()
    if (scheme == "git@") != (sep == ":") or (scheme == "git@" and port):
        return None
    path = path.removesuffix(".git")
    if any(not p.strip(".") for p in path.split("/")) or not re.fullmatch(r"[0-9a-zA-Z.-]+", host):
        return None
    if port and (len(port) > 5 or not 0 < int(port) <= 65535):
        return None
    suffix = ":"+port if port and port != ("443" if scheme == "https://" else "22") else ""
    if host.lower() == "github.com" and not suffix:
        return digest("github.com/"+path.lower()) if repository("https://github.com/"+path) else None
    return digest(host.lower()+suffix+"/"+path)


def _fetch(repo, base):
    raw = subprocess.run(
        ["gh", "pr", "list", "--repo", repo, "--base", base, "--state", "all", "--limit", "1000",
         "--json", "title,state,baseRefName,headRefOid,number"],
        cwd=Path(__file__).resolve().parent, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, timeout=15, check=True,
        env=dict(os.environ, GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1",
                 GH_NO_EXTENSION_UPDATE_NOTIFIER="1", GH_HOST="github.com"))
    rows = json.loads(raw.stdout)
    if not isinstance(rows, list) or len(rows) > 1000:
        raise ValueError
    indexed = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("baseRefName") != base:
            raise ValueError
        oid, state, title = row.get("headRefOid"), row.get("state"), row.get("title")
        if not isinstance(oid, str) or not _oid.fullmatch(oid) or state not in ("MERGED", "OPEN", "CLOSED"):
            raise ValueError
        if not isinstance(title, str) or not title.isprintable():
            raise ValueError
        number = row.get("number")
        if number is not None and (type(number) is not int or number <= 0):
            raise ValueError
        indexed.setdefault(oid, []).append((state, title.strip()[:160], number))
    return indexed, len(rows) < 1000


_objects = {}
_objects_versions = {}
_objects_rev = 0


def _fetch_objects(repo, oids):
    """Ask GitHub GraphQL which commit OIDs exist (same gh auth, no SSH/Keychain prompt)."""
    slug = repo.removeprefix("github.com/")
    owner, sep, name = slug.partition("/")
    if not sep or not owner or not name:
        return None
    batch = [oid for oid in oids if _oid.fullmatch(oid)][:100]
    if not batch:
        return None
    fields = " ".join(f'c{i}: object(oid: "{oid}") {{ oid }}' for i, oid in enumerate(batch))
    query = f'query {{ repository(owner: "{owner}", name: "{name}") {{ defaultBranchRef {{ name }} {fields} }} }}'
    env = dict(os.environ, GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1",
               GH_NO_EXTENSION_UPDATE_NOTIFIER="1", GH_HOST="github.com")
    raw = subprocess.run(
        ["gh", "api", "graphql", "-f", "query=" + query],
        cwd=Path(__file__).resolve().parent, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10, check=True, env=env).stdout
    data = (json.loads(raw).get("data") or {}).get("repository")
    if not isinstance(data, dict):
        return None
    default_name = (data.get("defaultBranchRef") or {}).get("name")
    if not isinstance(default_name, str) or not re.fullmatch(r"[\w.-]+(?:/[\w.-]+)*", default_name):
        default_name = None
    known = {oid: data.get(f"c{i}") is not None for i, oid in enumerate(batch)}
    return default_name, known, int(time.time())


def _load_objects(key, batch):
    global _objects_rev
    try:
        result = _fetch_objects(key[-2], batch)
    except (OSError, ValueError, subprocess.SubprocessError, RecursionError):
        result = None
    now = time.monotonic()
    with _lock:
        entry = _objects.get(key)
        if not entry:
            return
        default_name, items, checked_at, inflight = entry
        for oid in batch:
            inflight.discard(oid)
        if result:
            d_name, known, ts = result
            for oid, exists in known.items():
                items[oid] = (now + _TTL, exists)
            default_name = d_name or default_name
            checked_at = ts
        else:
            # Cache failures for _TTL so missing/offline gh isn't respawned on every poll.
            for oid in batch:
                items[oid] = (now + _TTL, None)
        while len(items) > 2048:
            items.pop(next(iter(items)))
        _objects[key] = (default_name, items, checked_at, inflight)
        _objects_rev += 1
        _objects_versions[key] = _objects_rev


def objects_version(key):
    with _lock:
        return _objects_versions.get(key, 0)


def objects_lookup(key, oids):
    """Non-blocking lookup of whether GitHub holds each commit OID."""
    now = time.monotonic()
    valid = [oid for oid in dict.fromkeys(oids) if isinstance(oid, str) and _oid.fullmatch(oid)]
    with _lock:
        entry = _objects.get(key)
        if not entry:
            entry = (None, {}, 0, set())
            _objects[key] = entry
        default_name, items, checked_at, inflight = entry
        known, pending, missing = {}, set(), []
        for oid in valid:
            cached = items.get(oid)
            if cached and cached[0] > now:
                if cached[1] is not None:
                    known[oid] = cached[1]
            else:
                pending.add(oid)
                if oid not in inflight and len(missing) < 200:
                    missing.append(oid)
        for start in range(0, len(missing), 100):
            if len(inflight) >= 200:
                break
            chunk = missing[start:start + 100]
            inflight.update(chunk)
            _pool.submit(_load_objects, key, chunk)
        return default_name, known, checked_at, frozenset(pending)


def _load(key, slot):
    with _lock:
        if _slots.get(key) is not slot:
            return
    try:
        result = _fetch(*key[-2:])
    except (OSError, ValueError, subprocess.SubprocessError, RecursionError):
        result = None
    with _lock:
        if _slots.get(key) is slot:
            _slots[key] = (time.monotonic() + _TTL, result)


def snapshots(keys):
    """Take a view without waiting. Slot identity rejects obsolete completions."""
    now = time.monotonic()
    with _lock:
        for key in list(_slots):
            if key not in keys:
                del _slots[key]
        for key in keys:
            if key not in _slots or _slots[key][0] <= now:
                slot = (float("inf"), None)
                _slots[key] = slot
                _pool.submit(_load, key, slot)
        return {key: slot[1] for key, slot in _slots.items()}


def lookup(key):
    with _lock:
        expiry, value = _slots.get(key, (0, None))
        return value if expiry > time.monotonic() else None


def classify(snapshot, head, ancestor):
    rows, complete = snapshot or ({}, False)
    matches = rows.get(head, [])
    merge = "Merge unknown"
    if ancestor or any(match[0] == "MERGED" for match in matches):
        merge = "Merged"
    elif len(matches) == 1:
        merge = matches[0][0].capitalize()
    return dict(merge=merge, has_pr=bool(matches), no_pr=complete and not matches), (
        matches[0][1] if len(matches) == 1 else "")
