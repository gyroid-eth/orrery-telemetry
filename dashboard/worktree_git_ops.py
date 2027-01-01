"""Local Git evidence. Same-UID processes are trusted, as for visit records."""
import fcntl
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import threading
import time

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import worktree_actors as actors
except ImportError:
    if __name__ == "__main__":
        if sys.argv[1:] == ["--probe"]:
            sys.exit(1)
        os.execv(sys.argv[1], sys.argv[1:])
    from agentstack_mail import worktree_actors as actors

OPS = "worktree-git-ops.json"
BINDINGS = "worktree-git-bindings.json"
KINDS = {"commit": "committed", "merge": "merged", "am": "applied",
         "cherry-pick": "picked", "rebase": "rebased", "revert": "reverted"}
TTL = 120
_snapshot = None


def _path(runtime, name):
    root = actors._physical(Path(runtime))
    actors._private(root.stat(), directory=True)
    return root / name


def publish(runtime, current, roots, managed):
    """Reuse the dashboard's verified registration snapshot. No new polling."""
    global _snapshot
    rows = []
    for name, (project, aid, pane, _, program, model, provider, locality, _) in current.items():
        if not all(pane) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", name):
            continue
        row = actors._row({}, project, aid, name, "binding", 0, program, model, provider, locality)
        row["session"] = actors._digest(name, project, *map(str, pane))
        rows.append(row)
    scope = sorted({actors._digest(os.path.realpath(p)) for p in [*roots(), managed()] if p})
    now = int(time.time())
    snapshot = runtime, rows, scope
    if _snapshot and _snapshot[0] == snapshot and 0 <= now - _snapshot[1] < TTL // 2:
        return
    actors._save(_path(runtime, BINDINGS), [dict(r, scope=scope, published_at=now) for r in rows])
    _snapshot = snapshot, now


def _output(*args):
    return subprocess.check_output(args, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                   timeout=2, text=True).removesuffix("\n")


def identity(runtime):
    name = os.environ["AGENT_NAME"]
    project = os.environ["AGENTSTACK_PROJECT_KEY"]
    pane = os.environ["TMUX_PANE"]
    if not re.fullmatch(r"%\d+", pane) or not project:
        raise ValueError
    session, created, sid, server, pid = _output(
        "tmux", "display-message", "-p", "-t", pane,
        "#{session_name} #{session_created} #{session_id} #{pid} #{pane_pid}").split()
    if session != name:
        raise ValueError
    key = actors._digest(name, project, created, sid, server, pid)
    binding, = [r for r in actors._load(_path(runtime, BINDINGS)) if r["session"] == key]
    published = binding.pop("published_at")
    if type(published) is not int or not 0 <= time.time() - published < TTL:
        raise ValueError
    child = os.getppid()
    for _ in range(48):
        if child <= 1:
            break
        parent, started = _output("ps", "-p", str(child), "-o", "ppid=", "-o", "lstart=").strip().split(None, 1)
        if child == int(pid):
            binding["created"] = int(created)
            return binding, started
        child = int(parent)
    raise ValueError


def _command(args):
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in KINDS:
            return args[:i], arg
        if arg in ("-C", "-c", "--git-dir", "--work-tree"):
            i += 2
        elif arg.startswith(("-C", "-c", "--git-dir=", "--work-tree=", "--config-env=")) or arg in (
                "--no-pager", "-P", "--no-optional-locks"):
            i += 1
        else:
            break
    raise ValueError


def location(git, prefix, scope):
    # Validate the physical path for each -C, including chained relative changes.
    directory = Path.cwd()
    for i, arg in enumerate(prefix):
        if arg.startswith("-C"):
            target = prefix[i+1] if arg == "-C" else arg[2:]
            directory = actors._physical(Path(os.path.abspath(directory / target)))
    # No repository hooks, external filters, or revs supplied by the caller in probes.
    base = [git, *prefix, "-c", "core.hooksPath=/dev/null", "rev-parse"]
    top, common, gitdir = _output(*base, "--path-format=absolute", "--show-toplevel",
                                  "--git-common-dir", "--absolute-git-dir").splitlines()
    root = Path(top)
    roots = [p for path in (root, Path(common)) for p in (path, *path.parents)
             if actors._digest(str(p)) in scope]
    external = not actors._inside(root, roots)
    if external:
        # Grant only this checkout, never its parent. _checkout also checks
        # commondir, physical components and the forward .git pointer.
        admin = actors._physical(Path(gitdir))
        if (not actors._inside(Path(common), roots) or admin.parent != Path(common) / "worktrees"
                or not admin.is_dir() or actors._read(admin / "gitdir") != str(root / ".git")
                or actors._read(root / ".git") != "gitdir: " + str(admin)):
            raise ValueError
    row = actors._checkout(root, roots, root if external else None)
    if not row or row["repo"] != actors.repo_key(common):
        raise ValueError
    marker = root / ".git"
    expected = Path(os.path.abspath(root / actors._read(marker)[8:])) if marker.is_file() else marker
    if Path(gitdir) != expected:
        raise ValueError
    if row["head_sha"]:
        if _output(*base, "--verify", "HEAD") != row["head_sha"]:
            raise ValueError
    elif not row["branch"]:
        raise ValueError
    return row


def read(runtime, common):
    try:
        key = actors.repo_key(common)
        return [r for r in _rows(_path(runtime, OPS)) if r["repo"] == key]
    except Exception:
        return []


def _rows(path):
    cutoff = time.time() - 90 * actors.DAY
    rows = []
    for row in actors._load(path):
        row.pop("role", None)  # Strip pre-release free text before any rewrite.
        check = dict(row, kind="reserved")
        if (row["kind"] in KINDS.values()
                and actors._valid(check) and row["head_sha"] and row["last_ts"] > cutoff):
            rows.append(row)
    return rows


def save(runtime, records):
    path = _path(runtime, OPS)
    fd = os.open(str(path)+".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "r+b") as lock:
        actors._private(os.fstat(fd))
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        unique = {}
        for row in [*_rows(path), *records]:
            unique.setdefault((row["repo"], row["head_sha"], row["actor"], row["kind"]), row)
        actors._save(path, list(unique.values()))


def _trace(stream, updates):
    # Consume Git's own ref transactions in memory. Never persist trace text.
    with stream:
        for line in stream:
            match = re.search(rb'\s\d+: HEAD ([a-f0-9]{40,64}) -> ([a-f0-9]{40,64}) .*? "(.*?)[:"]', line)
            if match and len(updates) <= 1024:
                updates.append(tuple(x.decode("ascii", "replace") for x in match.groups()))


def record(runtime, binding, before, after, op, updates):
    if {**before, "head_sha": after["head_sha"]} != after or not after["head_sha"]:
        return
    old = before["head_sha"] or "0"*len(after["head_sha"])
    if old == after["head_sha"] or not updates or len(updates) > 1024:
        return
    rows = []
    now = int(time.time())
    for previous, oid, action in updates:
        if previous != old:
            return
        old = oid
        if op == "rebase" and not action.startswith(("rebase (pick", "rebase (continue", "rebase (squash", "rebase (fixup")):
            continue
        if op != "rebase" and not action.startswith((op, "commit")):
            return
        kind = "merged" if action.startswith("commit (merge)") else KINDS[op]
        rows.append(dict(before, branch=None, actor=binding["actor"], agent=binding["agent"],
                         kind=kind, first_ts=now, last_ts=now, head_sha=oid,
                         program=binding["program"], model=binding["model"],
                         provider=binding["provider"], locality=binding["locality"]))
    if old == after["head_sha"] and rows:
        # Bind the goal only to a verified ref transaction starting at the
        # reserved HEAD, in this actor generation and physical checkout.
        try:
            _, observations = actors.observations(runtime)
            titles = {r["task"] for r in observations if r.get("task") and r["kind"] == "reserved"
                      and r["actor"] == binding["actor"] and r["agent"] == binding["agent"]
                      and binding["created"] <= r["first_ts"] <= now
                      and now - r["first_ts"] <= 86400
                      and all(r[k] == before[k] for k in ("repo", "place", "branch", "head_sha"))
                      and r.get("end_sha", before["head_sha"]) == before["head_sha"]}
            if len(titles) == 1:
                rows[-1]["task"] = titles.pop()
        except Exception:
            pass  # A damaged optional reservation must not drop a verified operation.
        save(runtime, rows)


def main(argv):
    git = argv[0]
    try:
        prefix, op = _command(argv[1:])
        if any(k in os.environ for k in ("GIT_TRACE_REFS", "GIT_REFLOG_ACTION", "GIT_COMMON_DIR")):
            raise ValueError
        runtime = os.environ.get("AGENTSTACK_RUNTIME_DIR") or Path(__file__).resolve().parents[1] / "runtime"
        binding, started = identity(runtime)
        before = location(git, prefix, binding["scope"])
        reader, writer = os.pipe()
        if writer > 9:
            raise ValueError
        updates = []
        worker = threading.Thread(target=_trace, args=(os.fdopen(reader, "rb"), updates), daemon=True)
        worker.start()
        os.set_inheritable(writer, True)
    except Exception:
        os.execv(git, argv)
    # Install handlers before Popen so a signal during launch is not lost.
    # No exception after this point can reach the exec fallback above.
    proc = None
    interrupted = False
    pending = None

    def forward(signum, frame):
        nonlocal interrupted, pending
        interrupted = True
        if proc is None:
            pending = signum
        else:
            proc.send_signal(signum)

    for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(sig, forward)
    proc = subprocess.Popen(argv, close_fds=False, env=dict(os.environ, GIT_TRACE_REFS=str(writer)))
    os.close(writer)
    if pending is not None:
        proc.send_signal(pending)
    code = proc.wait()
    if not code and not interrupted:
        try:
            worker.join(.5)
            if not worker.is_alive() and identity(runtime) == (binding, started):
                record(runtime, binding, before, location(git, prefix, binding["scope"]), op, updates)
        except Exception:
            pass
    return code if code >= 0 else 128-code


if __name__ == "__main__":
    if sys.argv[1:] == ["--probe"]:
        print("ready")
    else:
        sys.exit(main(sys.argv[1:]))
