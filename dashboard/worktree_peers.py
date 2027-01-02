"""Read-only worktree projections. No remote reference is a local action token."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, wait
from copy import deepcopy
import json
import re
import threading
import time

if __package__:
    from . import worktrees as wt
else:
    import worktrees as wt

EXPORT = "/api/worktrees/export"
PEERS = "/api/worktrees/peers"
HEADER = "X-Orrery-Worktrees-Export"
ACTORS = "X-Orrery-Worktree-Actors"
_KINDS = "visited|reserved|committed|merged|picked|applied|rebased|reverted"
LIMIT = 512 * 1024
_PARAMS = r"(?:\?repo=([a-f0-9]{32})(?:&(before|page|entry)=([a-f0-9]{32}))?)?"
_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="worktree-peer")
_lock = threading.Lock()
_refs = OrderedDict()
_versions = OrderedDict()
_inflight = {}


def local_path(path):
    if path == EXPORT+"/revision":
        return "/api/worktrees/revision"
    if re.fullmatch(EXPORT + _PARAMS, path):
        return path.replace(EXPORT, "/api/worktrees/history") if "?" in path else "/api/worktrees"


def _string(value, pattern):
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError
    return value


def _id(value):
    return _string(value, "[0-9a-f]{32}")


def _key(value):
    return _string(value, "[0-9a-f]{64}")


def _text(value):
    if not value:
        return ""
    if not isinstance(value, str):
        raise ValueError
    if (not value.isprintable() or len(value) > 512 or
            re.search(r"[/\\@]|[a-z]:|(?:key|token|secret|password|authorization|bearer)\b|"
                      r"gh[pousr]_|github_pat_|\bsk-|[a-z0-9_+=.-]{40,}", value, re.I)):
        return ""
    return value


def _branch(value):
    if value and isinstance(value, str) and len(value) <= 160 and all(
            re.fullmatch(r"[\w-][\w.-]*", part) and _text(part) and ".." not in part
            for part in value.split("/")):
        return value
    return None


def _rows(rows, maximum):
    if not isinstance(rows, list) or len(rows) > maximum or any(not isinstance(r, dict) for r in rows):
        raise ValueError
    return rows


def _person(row, tasks=False, *, graph=False):
    agent = dict(name=_string(row["name"], r"[A-Za-z0-9_-]{1,128}"))
    for field in ("program", "provider", "locality", "harness_kind"):
        value = row.get(field)
        if value and _text(value) and re.fullmatch(r"[\w.-]{1,40}", value):
            agent[field] = value
    if "kind" in row:
        kinds = _KINDS if graph else "visited|reserved"
        if type(row.get("observed")) is int and 0 < row["observed"] < 2**40:
            agent.update(observed=row["observed"], role=_text(row.get("role")))
        if row.get("observations"):
            agent["observations"] = [dict(kind=_string(o["kind"], kinds), at=o["at"],
                                          branch=_branch(o.get("branch")))
                                     for o in _rows(row["observations"], 6)
                                     if type(o.get("at")) is int and 0 < o["at"] < 2**40]
        agent.update(id=_id(row["id"]), kind=_string(row["kind"], kinds))
    else:
        if graph and "actorId" in row:
            agent["actorId"] = _id(row["actorId"])
        if tasks:
            if "waiting" in row and (row["waiting"] is None or
                                     type(row["waiting"]) is int and 0 <= row["waiting"] < 2**31):
                agent["waiting"] = row["waiting"]
            if row.get("task"):
                agent["task"] = _text(row["task"])
        state = row.get("state")
        agent.update(role=_text(row.get("role")), state=state if state in ("ask","question","work") else "wait")
        if row.get("prefer_role") is True and agent["role"]:
            agent["prefer_role"] = True
        if "reservation" in row:
            if type(row["reservation"]) is not int or not 1 <= row["reservation"] <= 256:
                raise ValueError
            agent["reservation"] = row["reservation"]
    return agent


def _event(row, child=False):
    result = dict(id=_id(row["id"]), eventKey=_key(row["eventKey"]))
    for field in ("parentKey", "baseKey"):
        if row.get(field):
            result[field] = _key(row[field])
    if type(row.get("pr")) is int and 0 < row["pr"] < 10**10:
        result["pr"] = row["pr"]
    if "kind" in row:
        result.update(kind=_string(row["kind"], "merge|single|root"), title=_text(row["title"]))
    for field in ("at", "fork_at", "bundle_count"):
        if field in row:
            n = row[field]
            if type(n) is not int or not 0 <= n <= (32 if field == "bundle_count" else 253402300799):
                raise ValueError
            result[field] = n
    if "summary_complete" in row:
        result["summary_complete"] = row["summary_complete"] is True
    if row.get("external"):
        result["external"] = _string(row["external"], "@[a-zA-Z0-9-]{1,39}")
    if "actors" in row:
        result["actors"] = [_person(p) for p in _rows(row["actors"], 128)]
        if any("kind" not in a for a in result["actors"]):
            raise ValueError
    if not child and "children" in row:
        result["children"] = [_event(c, True) for c in _rows(row["children"], 32)]
    return result


def _repo(row):
    return dict(**({"choice": _id(row["choice"])} if row.get("choice") else {}),
                **({"dag": _id(row["dag"])} if row.get("dag") else {}),
                id=_id(row["id"]), repoKey=_key(row["repoKey"]) if row.get("repoKey") else None,
                name=_text(row["name"]), tracking=_branch(row.get("tracking")),
                tip=_key(row["tip"]) if row.get("tip") else None, history_available=row["history_available"] is True)


def _checkout(row, tasks):
    agents = [_person(a, tasks) for a in _rows(row["agents"], 128)]
    if not agents or any("state" not in a for a in agents):
        raise ValueError
    out = dict(id=_id(row["id"]), repo=_id(row["repo"]) if row.get("repo") else None,
               title=_text(row["title"]), branch=_branch(row.get("branch")), agents=agents)
    if row.get("source") in ("mail", "role", "name"):
        out["source"] = row["source"]
        for agent, original in zip(agents, row["agents"]):
            if subject := _text(original.get("subject")):
                agent["subject"] = subject
    return out


def _graph(data, tasks):
    """No local action IDs, path fields, author addresses, bodies or raw URLs."""
    def oid(value):
        return _string(value, r"(?:[0-9a-f]{40}|[0-9a-f]{64})")

    result = dict(page=_id(data["page"]), base=_branch(data.get("base")) or "HEAD",
                  root=oid(data["root"]) if data.get("root") else None, dag=[])
    if _branch(data.get("defaultBranch")):
        result["defaultBranch"] = data["defaultBranch"]
    if data.get("placeHost") in ("github", "remote"):
        result["placeHost"] = data["placeHost"]
    if data.get("placePending") is True:
        result["placePending"] = True
    if type(data.get("placeCheckedAt")) is int and 0 < data["placeCheckedAt"] < 2**40:
        result["placeCheckedAt"] = data["placeCheckedAt"]
    for key in ("older", "more"):
        result[key] = _id(data[key]) if data.get(key) else None
    for n in _rows(data["dag"], 2000):
        if not isinstance(n["parents"], list) or type(n["at"]) is not int or not 0 <= n["at"] < 2**40:
            raise ValueError
        row = dict(oid=oid(n["oid"]), parents=[oid(p) for p in n["parents"]],
                   at=n["at"], title=_text(n["title"]))
        if n.get("place") in ("local", "pushed", "default", "unknown", "pending"):
            row["place"] = n["place"]
        if tasks and n.get("task"):
            row["task"] = _text(n["task"])
        if "refs" in n:
            if not isinstance(n["refs"], list) or len(n["refs"]) > 64:
                raise ValueError
            row["refs"] = [ref for ref in n["refs"] if _branch(ref)]
        if n.get("branch") and _branch(n["branch"]):
            row["branch"] = n["branch"]
        if type(n.get("pr")) is int and 0 < n["pr"] < 10**10:
            row["pr"] = n["pr"]
            if n.get("state") in ("OPEN", "MERGED", "CLOSED"):
                row["state"] = n["state"]
        if "inspect" in n:
            row["inspect"] = _id(n["inspect"])
        if n.get("limitation") in ("shallow", "limit", "unavailable", "timeout"):
            row["limitation"] = n["limitation"]
        if "actors" in n:
            row["actors"] = [_person(a, graph=True) for a in _rows(n["actors"], 32)]
        if "checkouts" in n:
            if type(n.get("moreCheckouts")) is int and 0 < n["moreCheckouts"] < 2**31:
                row["moreCheckouts"] = n["moreCheckouts"]
            row["checkouts"] = []
            for t in _rows(n["checkouts"], 32):
                row["checkouts"].append(dict(
                    id=wt._id("graph", t["id"]) if "revision" in t else _id(t["id"]),
                    branch=_branch(t.get("branch")), title=_text(t.get("title")),
                    dirty=t["dirty"] if type(t.get("dirty")) is bool else None,
                    agents=[_person(a, tasks, graph=True) for a in _rows(t["agents"], 128)]))
                if tasks and t.get("manual") is True:
                    row["checkouts"][-1]["manual"] = True
        result["dag"].append(row)
    return result


def project(data, *, tasks=False):
    """Construct the wire schema by allowlist. Reapply it at the receiving edge."""
    if "revision" in data and "repos" not in data:
        return dict(v=2, revision=_id(data["revision"]))
    out = dict(v=2, partial=data.get("partial") is True)
    if "repos" in data:
        out["revision"] = _id(data.get("revision") or wt._id(data["repos"]))
        repos = _rows(data["repos"], 12)
        out["repos"] = [_repo(r) for r in repos]
        if "activities" in data:
            out["activities"] = [_checkout(t, tasks) for t in _rows(data["activities"], 128)]
        else:
            active = [dict(t, repo=r["id"]) for r in repos for t in r["trees"] if t["agents"]]
            active.extend(dict(id=wt._id(a["revision"], a["name"]), agents=[a], source="role", title=a.get("subject") or a["role"] or a["name"])
                          for a in data["unassigned"] if wt._rank(a) < 2 or (tasks and a.get("waiting")))
            active.sort(key=lambda t: min(map(wt._rank, t["agents"])))
            out["activities"] = [_checkout(dict(t,id=wt._id("activity",t["id"])), tasks) for t in active[:128]]
            out["partial"] |= len(active) > 128
    elif "dag" in data:
        out.update(_graph(data, tasks))
    elif "events" in data:
        out.update(page=_id(data["page"]), events=[_event(e) for e in _rows(data["events"], 40)])
        if "repo" in data:
            out.update(repo=_id(data["repo"]), next=_id(data["next"]) if data.get("next") else None)
    else:
        out.update(_event(data))
    if len(json.dumps(out)) > LIMIT:
        raise ValueError
    return out


def _suffix(kind, prefs):
    return "?"+kind+"="+",".join(k+"."+("" if r.get("hidden") else r["folder"]) for k,r in prefs.items())


def _project_picker(data):
    if "folders" in data:
        return dict(more=data["more"] is True, folders=[
            dict(name=_text(r["name"]), folder=_string(r["folder"], r"[a-f0-9]{32,384}"),
                 key=_id(r["key"]) if r["key"] else "", reason=_string(r["reason"], "folder|outside|"))
            for r in _rows(data["folders"], 48) if _text(r["name"])])
    return dict(rows=[dict(name=_text(r["name"]), id=_id(r["id"]), key=_id(r["key"]),
                           manual=r["manual"] is True, count=int(r["count"]))
                      for r in _rows(data["rows"], 12) if _text(r["name"])],
                counts={_id(k):int(v) for k,v in data["counts"].items()})


def picker_read(suffix, scope, read, export, *, tasks=False):
    if not re.fullmatch(r"\?(menu|pick|folders)=[a-f0-9.,]{0,6144}", suffix):
        raise ValueError
    kind, value = suffix[1:].split("=")
    if kind == "folders":
        token, offset, query = value.split(".")
        data = wt.browse(scope, token, int(offset), bytes.fromhex(query).decode())
    else:
        prefs = {}
        for pair in filter(None, value.split(",")):
            key, route = pair.split(".")
            prefs[_id(key)] = dict(hidden=not route, folder=route)
        status, data = read(prefs, kind == "menu")
        if status != 200:
            return status, {}
        if kind == "pick":
            return status, project(data, tasks=tasks)
    return 200, _project_picker(data) if export else data


_pick_lock = threading.Lock()


def pick(body, runtime, scope, read, cfg, timed, relay):
    """Use the title POST guard; even for a peer, only write local preferences."""
    try:
        machine = body.get("machine", "")
        owner = "local"
        if machine:
            peer = (cfg or {}).get("peers", {}).get(machine)
            if not peer:
                return 409, dict(error="Unavailable")
            if peer.get("mail_only") is not False:
                return 403, {}
            owner = _key(peer["cert_sha256"])

        def query(suffix):
            if not machine:
                return picker_read(suffix, scope, read, False)
            result = _fetch(cfg, machine, suffix, time.monotonic()+2, timed, relay)
            if not isinstance(result, dict):
                return 409, dict(error="Needs update" if result=="unsupported" else "Unavailable")
            return 200, result

        action = body["repos"]
        if action not in ("list", "folders", "add", "hide", "restore"):
            return 400, {}
        if action == "folders":
            folder = _string(body.get("folder",""), r"(?:[a-f0-9]{32}){0,11}")
            offset = int(body.get("offset", 0))
            if not 0 <= offset < 12000:
                raise ValueError
            return query(f"?folders={folder}.{offset}."+body.get("query","")[:128].encode().hex())
        before = wt.preferences(runtime)
        prefs = before.get(owner, {})
        status, data = query(_suffix("menu", prefs))
        if status != 200:
            return status, data
        rows = {r["key"]:r for r in data["rows"]}
        hidden = {k:dict(key=k, name=r["name"], hidden=True, count=data["counts"].get(k, 0))
                  for k,r in prefs.items() if r.get("hidden")}
        if action == "list":
            # Include full peers even when they have no visible repos yet.
            machines = [name for name, p in (cfg or {}).get("peers", {}).items()
                        if not machine and p.get("mail_only") is False and _text(name)]
            return 200, dict(rows=[*rows.values(), *hidden.values()], machines=machines)
        key = _id(body["key"])
        changed = dict(prefs)
        if action == "hide" and key in rows:
            changed[key] = dict(prefs.get(key, {}), name=rows[key]["name"], hidden=True)
        elif action in ("restore", "add"):
            if key in rows:
                return 409, dict(error="Already shown")
            if len(rows) >= 12:
                return 409, dict(error="12 repos · Hide one first")
            if action == "restore" and key in hidden:
                if prefs[key].get("folder"):
                    changed[key] = dict(prefs[key], hidden=False)
                else:
                    del changed[key]
            elif action == "add":
                changed[key] = dict(folder=_string(body["folder"], r"(?:[a-f0-9]{32}){1,12}"))
            else:
                return 400, {}
            status, check = query(_suffix("menu", changed))
            row = next((r for r in check.get("rows", []) if r["key"] == key), None)
            if status != 200:
                return status, check
            if not row and key in changed:
                return 409, dict(error="Folder unavailable")
            if key in changed:
                changed[key]["name"] = row["name"]
        else:
            return 400, {}
        if len(_suffix("pick", changed)) > 6100:
            return 409, dict(error="Selection full")
        with _pick_lock:
            if before != wt.preferences(runtime):
                return 409, {}
            path = wt.Path(runtime)/"worktree-repos.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            before[owner] = changed
            wt._store(path, before)
        return 200, dict(ok=True, id=row["id"] if action == "add" else None)
    except (KeyError, ValueError, TypeError, OSError, AttributeError, OverflowError):
        return 400, {}


def _fetch(cfg, name, suffix, deadline, timed, relay):
    timeout = min(3.0 if suffix.startswith('?repo=') else 1.5, deadline-time.monotonic())
    if timeout <= 0:
        return "unavailable"
    try:
        headers = {"X-Orrery-Worktree-Tasks": "1"}
        if "&page=" in suffix:
            headers[ACTORS] = "1"
        status, mime, raw, *_ = timed(timeout, lambda connected: relay(
            cfg, cfg["peers"][name], "GET", EXPORT+suffix, EXPORT, headers, None, timeout, connected=connected))
        if status in (400, 404, 405) and suffix.startswith(("?menu=", "?folders=")):
            return "unsupported"
        if status != 200 or len(raw) > LIMIT or mime.partition(";")[0] != "application/json":
            return {403:"refused", 404:"unsupported", 409:"expired"}.get(status, "unavailable")
        data = json.loads(raw)
        if suffix.startswith(("?folders=", "?menu=")):
            return _project_picker(data) if "folders" in data or "rows" in data else "unsupported"
        if data.get("v") == 1:
            return "unsupported"
        if type(data.get("v")) is not int or data["v"] != 2 or project(data, tasks=True) != data:
            return "unavailable"
        if suffix == "/revision":
            return data if set(data) == {"v","revision"} else "unavailable"
        if not suffix or suffix.startswith("?pick="):
            if "repos" not in data or any(r["repo"] and r["repo"] not in {x["id"] for x in data["repos"]}
                                          for r in data["activities"]):
                return "unavailable"
        elif "&entry=" in suffix:
            if data.get("id") != suffix.split("&entry=")[1]:
                return "unavailable"
        elif "&page=" in suffix:
            if data.get("page") != suffix.split("&page=")[1] or "repo" in data:
                return "unavailable"
        else:
            rows = data["events"]
            if (data.get("repo") != suffix[6:38] or not rows or
                    any("at" not in e or "kind" not in e for e in rows) or
                    any(a.get("parentKey") != b["eventKey"] for a,b in zip(rows, rows[1:]))):
                return "unavailable"
        return data
    except ConnectionRefusedError:
        return "offline"
    except Exception:
        return "unavailable"


def _issue(scope, kind, repo, targets, keys=()):
    if not targets:
        return None
    token = wt._id(scope, kind, repo, sorted(targets.items()), keys)
    with _lock:
        _refs[token] = time.monotonic()+300, scope, kind, repo, targets, keys
        _refs.move_to_end(token)
        if len(_refs) > 4096:
            _refs.popitem(last=False)
    return token


def _catalog(scope, answers):
    groups, activities = {}, []
    partial = False
    for name, data in answers.items():
        ids = {}
        for r in data["repos"]:
            key = (r["repoKey"], r["tracking"]) if r["repoKey"] and r["tracking"] else (name, r["id"])
            group = groups.setdefault(key, dict(r, sources={}, graphs={}))
            group.pop("dag", None)
            group.pop("choice", None)
            group.setdefault("choices", {})[name] = r.get("choice", r["id"])
            if r.get("dag"):
                group["graphs"][name] = (r["id"], "dag", r["dag"])
            group["history_available"] |= r["history_available"]
            group["sources"][name] = (r["id"], r["tip"], None)
            ids[r["id"]] = group
        for t in data["activities"]:
            activities.append(dict(t, machine=name, id=wt._id(name,t["id"]), repo=ids.get(t["repo"])))
        partial |= data["partial"]
    for group in groups.values():
        sources = group.pop("sources")
        group.update(id=_issue(scope, "repo", None, sources), machines=list(sources),
                     tips={name:item[1] for name,item in sources.items()})
        graphs = group.pop("graphs")
        if graphs:
            group["graphs"] = {name: _issue(scope, "page", group["id"], {name: target})
                               for name, target in graphs.items()}
    for t in activities:
        t["repo"] = t["repo"]["id"] if t["repo"] else None
    activities.sort(key=lambda t: min(map(wt._rank, t["agents"])))
    return dict(repos=list(groups.values()), activities=activities[:128], partial=partial or len(activities)>128)


def _union(rows):
    result = {}
    for machine, row in rows:
        for actor in row.get("actors", []):
            key = machine, actor["id"]
            if key not in result or actor["kind"] == "reserved":
                result[key] = dict(actor, machine=machine, id=wt._id(*key))
    return list(result.values())


def _history(scope, repo, action, targets, answers, selected=(), states=None):
    # Keep distinct lineages separate. Only extend a chain on a proven first-parent link.
    chains, evidence, refs, pages, cursors = [], {}, {}, {}, {}
    partial = False
    for name, data in answers.items():
        rid, tip, token = targets[name][:3]
        partial |= data["partial"]
        if action == "entry":
            if data["id"] != token:
                raise ValueError
            rows = [data]
        else:
            if action == "page" and data["page"] != token:
                raise ValueError
            rows = data["events"]
            if action != "page":
                if rid != data["repo"] or (not token and tip and (not rows or rows[0]["eventKey"] != tip)):
                    raise ValueError
                if any(a.get("parentKey") != b["eventKey"] for a,b in zip(rows, rows[1:])):
                    raise ValueError
                if len(targets[name]) == 4:
                    rows = rows[targets[name][3]:]
                    if not rows:
                        raise ValueError
                chains.append((name, [e["eventKey"] for e in rows]))
                pages[name] = rid, tip, data["page"]
                if data.get("next"):
                    cursors[name] = rid, tip, data["next"]
        for row in rows:
            if action == "page" and row["eventKey"] not in selected:
                continue
            evidence.setdefault(row["eventKey"], []).append((name,row))
            refs.setdefault(row["eventKey"], {})[name] = rid, tip, row["id"]
    events = []
    for key, rows in evidence.items():
        event = dict(rows[0][1])
        event["id"] = _issue(scope, "entry", repo, refs[key])
        if "actors" in event or any("actors" in r for _,r in rows):
            event["actors"] = _union(rows)
        if action == "entry":
            event.pop("v",None)
            for child in event.get("children", []):
                child["id"] = wt._id(repo, child["eventKey"])
                child["actors"] = _union((n,c) for n,r in rows for c in r.get("children",[])
                                         if c["eventKey"] == child["eventKey"])
        events.append(event)
    if action == "entry":
        return events[0]
    if action == "page":
        events.sort(key=lambda e: selected.index(e["eventKey"]))
        return dict(repo=repo, events=events, partial=partial)

    by_key = {e["eventKey"]: e for e in events}
    # Follow only verified parent links. Do not cross a page boundary when
    # the next page can supply additional evidence for that same parent.
    blocked = {by_key[keys[-1]].get("parentKey") for name, keys in chains if name in cursors}
    parents = {e.get("parentKey") for e in events}
    tracks, ordered = [], {}
    for name, keys in chains:
        key = keys[0]
        if key in parents or key in ordered:
            continue
        track = []
        while key in by_key and key not in blocked and key not in track and len(track) < 40:
            track.append(key)
            ordered[key] = by_key[key]
            key = by_key[key].get("parentKey")
        if track:
            tracks.append(dict(machine=name, keys=track, repo=_issue(scope,"repo",None,{
                name:(targets[name][0],targets[name][1],None)})))

    # Fit the envelope before issuing continuation references. A partial
    # source page is replayed with a prefix offset, never advanced wholesale.
    visible = list(ordered)[:40]
    while visible:
        shown = set(visible)
        result = dict(repo=repo, events=[ordered[k] for k in visible], partial=partial,
                      alternates=[dict(machine=t["machine"], repo=t["repo"]) for t in tracks
                                  if t["keys"][0] not in shown],
                      tracks=[dict(t, keys=[k for k in t["keys"] if k in shown])
                              for t in tracks if t["keys"][0] in shown])
        if len(json.dumps(dict(result, v=2, status=states or {}, page="0"*32, next="0"*32))) <= LIMIT:
            break
        visible.pop()
    else:
        raise ValueError
    for name, keys in chains:
        used = next((i for i,k in enumerate(keys) if k not in shown), len(keys))
        if used < len(keys):
            source = targets[name]
            offset = source[3] if len(source) == 4 else 0
            cursors[name] = (*source[:3], offset + used)
        if not used:
            del pages[name]
    result.update(page=_issue(scope, "page", repo, pages, tuple(visible)),
                  next=_issue(scope, "before", repo, cursors))
    return result


def collect(path, config, scope, timed, relay, runtime=None):
    version = path == PEERS+"/revision"
    query = re.fullmatch(PEERS+_PARAMS, PEERS if version else path)
    if not query:
        return 400, {}
    repo, action, token = query.groups()
    cfg = config()
    choices = wt.preferences(runtime)
    generation = wt._id(scope, cfg, choices) if choices else wt._id(scope, cfg)
    with _lock:
        for key, item in list(_refs.items()):
            if item[0] <= time.monotonic() or item[1] != generation:
                del _refs[key]
        if repo:
            ref = _refs.get(token or repo)
            if not ref or ref[2:4] != (action or "repo", repo if action else None):
                return 409, {}
            targets = ref[4]
        else:
            targets = {name: (None,None,None) for name,p in (cfg or {}).get("peers",{}).items()
                       if p.get("mail_only") is False and _text(name)}
    deadline = time.monotonic() + (3.5 if repo else 1.8)
    jobs = {}
    shared = {}
    for name, source in targets.items():
        rid, _, cursor = source[:3]
        suffix = "?repo="+rid if rid else "/revision" if version else ""
        if not rid and not version:
            prefs = choices.get(cfg["peers"][name].get("cert_sha256"))
            if prefs:
                suffix = _suffix("pick", prefs)
        if action and cursor:
            suffix += "&"+action+"="+cursor
        if action == "page" and source[1] == "dag":
            # Coalesce only overlapping reads of the same authorized grant.
            # Only the exporting host can validate its Git stamp on a later read.
            key = generation, name, token, suffix
            with _lock:
                job = _inflight.get(key)
                if job is None or job.done():
                    job = _pool.submit(_fetch, cfg, name, suffix, deadline, timed, relay)
                    if len(_inflight) < 64:
                        _inflight[key] = job
                jobs[name] = job
                shared[name] = key
            continue
        if not version:
            jobs[name] = _pool.submit(_fetch, cfg, name, suffix, deadline, timed, relay)
            continue
        # Concurrent viewers can share a probe, never the content or a prior permission scope.
        with _lock:
            key = generation, name
            until, job = _versions.get(key, (0, None))
            if until <= time.monotonic() or job.cancelled():
                job = _pool.submit(_fetch, cfg, name, suffix, deadline, timed, relay)
                _versions[key] = deadline, job
                _versions.move_to_end(key)
                if len(_versions) > 128:
                    _versions.popitem(last=False)
            jobs[name] = job
    wait(jobs.values(), timeout=max(0,deadline-time.monotonic()))
    with _lock:
        for name, key in shared.items():
            if _inflight.get(key) is jobs[name]:
                del _inflight[key]
    if jobs and cfg != config():
        return 409, {}
    answers, states = {}, {}
    for name in sorted(jobs):
        job = jobs[name]
        if not job.done():
            if not version and name not in shared:
                job.cancel()
            states[name] = "unavailable"
        else:
            result = job.result()
            if isinstance(result, dict):
                answers[name] = deepcopy(result) if name in shared else result
            else:
                states[name] = result
    if repo and action in (None, "before"):
        for name, data in list(answers.items()):
            tip = targets[name][1]
            if not targets[name][2] and tip and data["events"][0]["eventKey"] != tip:
                del answers[name]
                states[name] = "expired"
    if repo and not answers and "expired" in states.values():
        return 409, {}
    if repo and not answers:
        return 503, {}
    try:
        revision = wt._id(generation, states, [(k,d.get("revision")) for k,d in answers.items()])
        if version:
            return 200, dict(v=2, revision=revision, status=states)
        if action == "page" and len(targets) == 1 and next(iter(targets.values()))[1] == "dag":
            name, graph = next(iter(answers.items()))
            if "dag" not in graph:
                return 503, {}
            result = dict(graph, machine=name)
            for node in result["dag"]:
                if node.get("inspect"):
                    node["inspect"] = _issue(generation, "page", repo,
                                              {name: (targets[name][0], "dag", node["inspect"])})
            for field in ("older", "more"):
                if graph[field]:
                    result[field] = _issue(generation, "page", repo,
                                           {name: (targets[name][0], "dag", graph[field])})
        else:
            result = (_history(generation, repo, action, targets, answers, ref[5], states) if repo and answers else
                      _catalog(generation, answers))
        if not repo:
            result["revision"] = revision
        if action == "page":
            result["page"] = token
        result.update(v=2, status=states, partial=bool(states) or result.get("partial", False))
        if len(json.dumps(result)) > LIMIT:
            result["partial"] = True
            # Large summaries remain accessible individually via their entry IDs.
            if action == "page" and "events" in result:
                for row in sorted(result["events"], key=lambda r: len(json.dumps(r)), reverse=True):
                    row.pop("actors", None)
                    row["summary_complete"] = False
                    if len(json.dumps(result)) <= LIMIT:
                        break
            for field in ("activities","actors","children","repos"):
                if field not in result:
                    continue
                while result[field] and len(json.dumps(result)) > LIMIT:
                    result[field] = result[field][:len(result[field])//2]
            if len(json.dumps(result)) > LIMIT:
                return 503, {}
        return 200, result
    except (KeyError, TypeError, ValueError):
        return 503, {}
