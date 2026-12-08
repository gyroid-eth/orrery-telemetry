"""Bind a managed interactive agy launch to its official hook transcript."""
from __future__ import annotations

from datetime import datetime, timezone
from contextlib import contextmanager, suppress
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

try:
    from . import decode_rate, decode_sidecar
    from .dsh_history import _read, same_registered_project, unbound
except ImportError:  # Installed dashboard or CLI entry point.
    import decode_rate
    import decode_sidecar
    from dsh_history import _read, same_registered_project, unbound


PROGRAMS = frozenset({"agy", "antigravity", "antigravity-cli", "antigravity-agent"})
NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,95}\Z")
UUID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\Z")
LAUNCH = re.compile(r"[a-f0-9]{32}\Z")
TRANSCRIPTS = frozenset({"transcript.jsonl", "transcript_full.jsonl"})
STATUS_TRANSCRIPTS = ("transcript_full.jsonl", "transcript.jsonl")
GROUP = "orrery-reader"
HOOKS = ("SessionStart", "PreInvocation")
FIRST_TASK_LIMIT = 2 * 1024 * 1024
DECODE_GROUP = "orrery-decode"
DECODE_READER_GROUP = DECODE_GROUP + "-reader"
DECODE_EVENTS = ("PreInvocation", "PostInvocation", "Stop")
DECODE_TRANSCRIPT_BYTES = 64 * 1024
DECODE_FLUSH_SECONDS = 0.15
DECODE_PENDING = "pending.json"
DECODE_INVOCATION_LIMIT = 64


def decode_hooks(python, script, mode):
    return {event: [{"type": "command", "command": shlex.join(
        [python, str(script), "decode-hook", mode, event]), "timeout": 2}]
        for event in DECODE_EVENTS}


def decode_directory(runtime, name, nonce):
    if not isinstance(nonce, str) or not LAUNCH.fullmatch(nonce):
        raise ValueError("invalid decode launch")
    return _index(runtime, name).with_name(f"{name}-{nonce}.decode")


def _decode_binding(runtime, name, nonce, identity, sid):
    index = _index(runtime, name)
    launch = _read(index)
    tmux = f'{name}|{launch["session_id"]}|{launch["created"]}|{launch["tmux_pid"]}'
    if launch.get("launch_id") != nonce or launch.get("agent_name") != name or identity != tmux:
        return None
    path = _receipt(index, launch)
    try:
        receipt = _read(path)
    except FileNotFoundError:
        receipt = _read(_resume_proof(path))
    if (receipt.get("conversation_id") != sid
            or any(receipt.get(key) != value for key, value in launch.items())):
        return None
    return launch, _transcript(launch["home"], sid, receipt["transcript_path"])


@contextmanager
def _decode_transcript(path):
    with decode_sidecar.open_directory(path.parent) as directory:
        with decode_sidecar.open_owned_regular(directory, path.name) as fd:
            yield fd, os.fstat(fd)


def _cursor_anchor(fd, offset):
    size = min(offset, 256)
    data = os.pread(fd, size, offset - size)
    if len(data) != size or (data and not data.endswith(b"\n")):
        raise ValueError("incomplete decode transcript cursor")
    return hashlib.sha256(data).hexdigest()


def _decode_cursor(path):
    try:
        with _decode_transcript(path) as (fd, info):
            return [info.st_dev, info.st_ino, info.st_size, _cursor_anchor(fd, info.st_size)]
    except FileNotFoundError:
        # A first invocation can precede the initial transcript flush.
        return [None, None, 0, None]


def _new_decode_rows(path, cursor):
    device, inode, offset, anchor = cursor
    with _decode_transcript(path) as (fd, info):
        available = info.st_size - offset
        if (not 0 <= available <= DECODE_TRANSCRIPT_BYTES
                or (inode is not None and ((info.st_dev, info.st_ino) != (device, inode)
                                           or _cursor_anchor(fd, offset) != anchor))):
            raise ValueError("decode transcript changed")
        data = os.pread(fd, available, offset)
    if len(data) != available or (data and not data.endswith(b"\n")):
        return None
    return [json.loads(line) for line in data.splitlines() if line.strip()]


def _planner_start(value):
    if type(value) in (int, float) and 0 < value <= 253402300799:
        return value
    if isinstance(value, str) and len(value) <= 40:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is not None:
            return stamp.timestamp()
    return None


def _completed_planner(path, pending, final_steps, at):
    deadline = time.monotonic() + DECODE_FLUSH_SECONDS
    while True:
        try:
            rows = _new_decode_rows(path, pending["cursor"])
        except FileNotFoundError:
            rows = None
        if rows is not None:
            planners = []
            for row in rows:
                if not isinstance(row, dict) or row.get("type") == "ERROR_MESSAGE":
                    return None
                if row.get("type") == "PLANNER_RESPONSE":
                    planners.append(row)
            if len(planners) > 1:
                return None
            if planners:
                row = planners[0]
                status = row.get("status")
                if status not in ("ACTIVE", "DONE"):
                    return None
                if status == "DONE":
                    index = row.get("step_index")
                    invocation = row.get("invocation_num")
                    started = _planner_start(row.get("created_at"))
                    if (started is None or not math.floor(pending["wall"]) <= started <= at
                            or (invocation is not None and (
                                type(invocation) is not int or invocation != pending["invocation"]))
                            or (index is not None and (type(index) is not int or index < pending["steps"]
                                or (final_steps > pending["steps"] and index >= final_steps)))):
                        return None
                    return row.get("output_tokens")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        time.sleep(min(0.02, remaining))


def observe_decode(runtime, name, nonce, identity, payload, event, *, tick, at):
    """Observe a managed invocation using only its bound transcript and numeric evidence."""
    if (not isinstance(payload, dict) or payload.get("hookEventName") != event or event not in DECODE_EVENTS
            or payload.get("parentConversationId")):
        return
    sid = payload.get("conversationId")
    if not isinstance(sid, str) or not UUID.fullmatch(sid):
        return
    bound = _decode_binding(runtime, name, nonce, identity, sid)
    if bound is None:
        return
    launch, transcript = bound
    workspaces = payload.get("workspacePaths")
    if not isinstance(workspaces, list) or launch["workspace"] not in workspaces:
        return
    path = decode_directory(runtime, name, nonce)
    with suppress(FileNotFoundError), decode_sidecar.open_directory(
            path, create=event == "PreInvocation") as directory:
        with decode_sidecar.try_lock(directory, ".invocation.lock"):
            try:
                pending = decode_sidecar.read_private_json(directory, DECODE_PENDING)
            except FileNotFoundError:
                pending = None
            if event == "Stop":
                if pending and pending.get("session") == sid:
                    os.unlink(DECODE_PENDING, dir_fd=directory)
                return
            invocation, steps = payload.get("invocationNum"), payload.get("initialNumSteps")
            if any(type(value) is not int or not 0 <= value < 2**53 for value in (invocation, steps)):
                return
            if not pending or pending.get("session") != sid:
                pending = {}
            overlaps = pending.get("overlap")
            if "overlap" in pending and (overlaps is None or "seen" not in pending):
                # A legacy overlap may have already forgotten completed IDs.
                return
            seen = pending.get("seen", [])
            active = pending.get("invocation")
            if active is not None and "seen" not in pending:
                seen = [active]
            state = dict(session=sid, seen=seen)
            if event == "PreInvocation":
                if invocation in seen or len(seen) >= DECODE_INVOCATION_LIMIT:
                    # A replayed Post cannot disambiguate a reused ID. Wait for Stop.
                    state["overlap"] = None
                else:
                    state["seen"] = [*seen, invocation]
                    if overlaps is not None:
                        state["overlap"] = [*overlaps, invocation]
                    elif active is not None:
                        state["overlap"] = [active, invocation]
                    else:
                        state["invocation"] = invocation
                        try:
                            state.update(steps=steps, file=transcript.name, cursor=_decode_cursor(transcript),
                                         tick=tick, wall=at)
                        except (OSError, ValueError):
                            # Even an invocation with no usable cursor can overlap a later one.
                            pass
                decode_sidecar.write_private_json(directory, DECODE_PENDING, state)
                return
            if overlaps is not None:
                if invocation in overlaps:
                    remaining = [other for other in overlaps if other != invocation]
                    if remaining:
                        state["overlap"] = remaining
                    decode_sidecar.write_private_json(directory, DECODE_PENDING, state)
                return
            if active != invocation:
                return
            # Retain previously seen IDs even if every invocation has finished.
            decode_sidecar.write_private_json(directory, DECODE_PENDING, state)
            if pending.get("tick") is None:
                return
            seconds = tick - pending["tick"]
            if (not 0.5 <= seconds <= 600 or at < pending["wall"] or steps < pending["steps"]
                    or transcript.name != pending["file"]):
                return
            tokens = _completed_planner(transcript, pending, steps, at)
            if tokens is None:
                return
            request = f"{invocation}:{pending['steps']}:{pending['cursor']}:{transcript.name}"

            def current(_):
                return _decode_binding(runtime, name, nonce, identity, sid) == bound

            decode_sidecar.publish_request(path, session_id=sid, launch_id=nonce, request_id=request,
                                           tokens=tokens, seconds=seconds, at=at, estimated=True, fence=current)


def _decode_hook(mode, event):
    """Bound observer wall time independently of the native hook timeout."""
    output = {"decision": "stop"} if event == "Stop" else {}
    if os.environ.get("AGENTSTACK_GEMINI_DECODE_MODE") == mode:
        try:
            tick, at = time.monotonic(), time.time()
            payload = sys.stdin.buffer.read(256 * 1024 + 1)
            if len(payload) <= 256 * 1024:
                subprocess.run([sys.executable, __file__, "decode-worker", event, str(tick), str(at)],
                               input=payload, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               check=False, timeout=0.75)
        except (OSError, subprocess.SubprocessError):
            pass
    print(json.dumps(output))


def _atomic_json(path, data):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix="." + path.name + "-", delete=False) as temporary:
        temp_path = Path(temporary.name)
        try:
            json.dump(data, temporary, ensure_ascii=False, indent=2)
            temporary.write("\n")
            temporary.flush()
            os.fsync(temporary.fileno())
            os.replace(temp_path, path)
        finally:
            temp_path.unlink(missing_ok=True)


def _index(runtime, name):
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ValueError("invalid agent name")
    return Path(runtime) / "agy-history" / f"{name}.json"


def _receipt(index, launch):
    nonce = launch.get("launch_id")
    if not isinstance(nonce, str) or not LAUNCH.fullmatch(nonce):
        raise ValueError("invalid launch")
    return index.with_name(f"{index.stem}-{nonce}.json")


def _resume_proof(path):
    return path.with_suffix(".resume.json")


def confirm_resume(runtime, name, nonce, sid, previous):
    """Carry the verified transcript into the new launch after native MCP is ready."""
    index = _index(runtime, name)
    launch = _read(index)
    if (launch.get("launch_id") != nonce or previous.get("history_binding") != "bound"
            or previous.get("history_session_id") != sid
            or previous.get("history_workspace") != launch.get("workspace")):
        raise ValueError("Antigravity's resume no longer matches its saved conversation")
    transcript = _transcript(launch["home"], sid, previous["transcript_path"])
    if not _read(transcript, metadata=False).st_size:
        raise ValueError("Antigravity's saved transcript is empty")
    path = _receipt(index, launch)
    with _receipt_lock(path):
        if _read(index) != launch:
            raise ValueError("Antigravity's launch changed before MCP became ready")
        try:
            receipt = _read(path)
        except FileNotFoundError:
            receipt = None
        if receipt is not None and receipt.get("conversation_id") != sid:
            raise ValueError("Antigravity restored a different conversation")
        _atomic_json(_resume_proof(path), dict(
            launch, conversation_id=sid, transcript_path=str(transcript),
            received_at=datetime.now(timezone.utc).isoformat(),
        ))


@contextmanager
def _receipt_lock(path):
    import fcntl  # The receipt writer is POSIX-only; keep Windows imports of the dashboard safe.
    descriptor = os.open(path.with_suffix(".lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def prepare(runtime, home, name, agent_id, project_key, workspace, tmux):
    target, session_id, created, pid = tmux.split("|")
    if (name != target or not re.fullmatch(r"\$[0-9]+", session_id)
            or int(created) <= 0 or int(pid) <= 0 or int(agent_id) <= 0 or not project_key):
        raise ValueError("invalid session identity")
    index = _index(runtime, name)
    index.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = index.parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("invalid history directory")
    launch_id = uuid4().hex
    _atomic_json(index, dict(
        schema=1, agent_name=name, agent_id=int(agent_id), project_key=project_key,
        launch_id=launch_id, session_id=session_id, created=int(created), tmux_pid=int(pid),
        home=str(Path(home).resolve()), workspace=str(Path(workspace).resolve()),
    ))
    return launch_id


def _transcript(home, sid, value):
    if not isinstance(sid, str) or not UUID.fullmatch(sid):
        raise ValueError("invalid conversation UUID")
    if not isinstance(value, str):
        raise ValueError("unexpected transcript path")
    path = Path(value).expanduser()
    expected_dir = Path(home) / ".gemini/antigravity-cli/brain" / sid / ".system_generated/logs"
    if path.parent != expected_dir or path.name not in TRANSCRIPTS:
        raise ValueError("unexpected transcript path")
    return path


def _resolve_status_transcript(home, sid, value):
    """Resolve the statusLine's optional transcript path to a readable file.

    ``agy 1.5.21`` either omits ``transcript_path`` from StatusLineData or
    reports the IDE sibling directory (``.gemini/antigravity/brain/<sid>/...``)
    while writing transcripts under ``.gemini/antigravity-cli/brain/<sid>/...``.
    An explicit CLI path keeps its existing validation; an omitted path or the
    exact IDE sibling path may only resolve to the two official CLI transcript
    files for this conversation.
    """
    if not isinstance(sid, str) or not UUID.fullmatch(sid):
        if value not in (None, ""):
            raise ValueError("invalid conversation UUID")
        return None
    folder = Path(home) / ".gemini/antigravity-cli/brain" / sid / ".system_generated/logs"
    if value not in (None, ""):
        if not isinstance(value, str):
            raise ValueError("unexpected transcript path")
        path = Path(value).expanduser()
        if path.parent == folder and path.name in TRANSCRIPTS:
            return path if _read(path, metadata=False).st_size else None
        sibling = Path(home) / ".gemini/antigravity/brain" / sid / ".system_generated/logs"
        if path.parent != sibling or path.name not in TRANSCRIPTS:
            raise ValueError("unexpected transcript path")
    for name in STATUS_TRANSCRIPTS:
        candidate = folder / name
        try:
            if _read(candidate, metadata=False).st_size:
                return candidate
        except (OSError, ValueError):
            continue
    return None


def record(runtime, name, nonce, payload, *, authoritative=False):
    """Record this launch's conversation receipt.

    ``authoritative`` is the top-level TUI statusLine, which knows the active
    top-level conversation. Generic SessionStart/PreInvocation hooks can also
    fire for subagents, so they may never replace or poison a status binding.
    Returns True only when this receipt now binds ``conversationId``.
    """
    if not nonce or not isinstance(payload, dict):
        return False
    if (not authoritative and isinstance(payload.get("parentConversationId"), str)
            and payload.get("parentConversationId")):
        # An explicit subagent callback is not evidence about the top-level
        # conversation, even before any statusLine binding exists.
        return False
    index = _index(runtime, name)
    launch = _read(index)
    if launch.get("launch_id") != nonce:
        return False
    workspaces = payload.get("workspacePaths")
    if not isinstance(workspaces, list) or launch["workspace"] not in workspaces:
        return False
    sid = payload.get("conversationId")
    if authoritative:
        transcript = _resolve_status_transcript(launch["home"], sid, payload.get("transcriptPath"))
        if transcript is None:
            return False
    else:
        transcript = _transcript(launch["home"], sid, payload.get("transcriptPath"))
    path = _receipt(index, launch)
    with _receipt_lock(path):
        try:
            existing = _read(path)
        except FileNotFoundError:
            existing = None
        if existing is not None:
            if existing.get("conflicted") is True:
                if not authoritative:
                    return False
            elif existing.get("source") == "status":
                if not authoritative:
                    # A subagent's hook can carry another UUID. It is not
                    # evidence against the top-level status binding.
                    return existing.get("conversation_id") == sid
                if (existing.get("conversation_id") == sid
                        and existing.get("transcript_path") == str(transcript)):
                    return True
            elif not authoritative:
                if existing.get("conversation_id") != sid:
                    # No statusLine has bound this launch yet: preserve the
                    # fail-closed hook-only conflict behavior.
                    _atomic_json(path, dict(conflicted=True))
                    return False
                return True
        if not authoritative and existing is None:
            try:
                resume = _read(_resume_proof(path))
            except FileNotFoundError:
                resume = None
            if resume is not None and resume.get("conversation_id") != sid:
                _atomic_json(path, dict(conflicted=True))
                return False
        evidence = dict(launch, conversation_id=sid, transcript_path=str(transcript),
                        received_at=datetime.now(timezone.utc).isoformat(),
                        source="status" if authoritative else "hook")
        _atomic_json(path, evidence)
        return True


def binding(runtime, name, registration, session=None, *, include_decode=False):
    if not registration or registration.get("program") not in PROGRAMS:
        return unbound("registration_missing")
    try:
        index = _index(runtime, name)
        launch = _read(index)
        if (launch.get("schema") != 1 or launch.get("agent_name") != name
                or launch.get("agent_id") != registration.get("agent_id")
                or not same_registered_project(launch.get("project_key"), registration.get("project_key"))):
            return unbound("identity_mismatch")
        if session is not None and any(launch.get(k) != session.get(k)
                                       for k in ("session_id", "created", "tmux_pid")):
            return dict(unbound("receipt_predates_session"), history_binding="stale")
        path = _receipt(index, launch)
        try:
            receipt = _read(path)
        except FileNotFoundError:
            proof = _resume_proof(path)
            receipt = _read(proof)
            if path.exists():
                receipt = _read(path)
            else:
                path = proof
        if receipt.get("conflicted") is True:
            return unbound("session_conflict")
        if any(receipt.get(key) != value for key, value in launch.items()):
            return unbound("launch_mismatch")
        sid = receipt["conversation_id"]
        transcript = _transcript(launch["home"], sid, receipt["transcript_path"])
        info = _read(transcript, metadata=False)
        if not info.st_size:
            return unbound("receipt_unavailable")
        timestamp = receipt["received_at"]
        when = datetime.fromisoformat(timestamp)
        if when.tzinfo is None or when.timestamp() < launch["created"]:
            return unbound("invalid_receipt")
        result = dict(history_binding="bound", history_binding_reason="",
                      history_binding_reason_code="bound", transcript_path=str(transcript),
                      history_session_id=sid, history_receipt_ts=timestamp,
                      history_workspace=launch["workspace"])
        if include_decode and session is not None:
            nonce = launch["launch_id"]
            sample = decode_rate.request_sidecar(decode_directory(runtime, name, nonce), sid, nonce)
            if sample is not None:
                result["_decode_sample"] = sample
        if _read(index) != launch or _read(path) != receipt:
            return unbound("launch_mismatch")
        return result
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        return unbound("receipt_unavailable")


def resume_workspace(runtime, name, registration, conversation, *, session=None):
    index = _index(runtime, name)
    launch = _read(index)
    receipt = binding(runtime, name, registration, session)
    if (receipt.get("history_binding") != "bound" or receipt.get("history_session_id") != conversation
            or _read(index) != launch):
        raise ValueError("Antigravity's original workspace and conversation could not be verified")
    cwd = Path(launch["workspace"])
    if not cwd.is_absolute() or cwd.resolve(strict=True) != cwd or not cwd.is_dir():
        raise ValueError("Antigravity's original workspace is unavailable")
    return cwd


def _group_uses_this_install(group):
    """An older managed command from this install may be upgraded in place."""
    if not isinstance(group, dict):
        return False
    own = Path(__file__).resolve()
    for matchers in group.values():
        if not isinstance(matchers, list):
            continue
        for matcher in matchers:
            if not isinstance(matcher, dict):
                continue
            hooks = list(matcher.get("hooks", ()))
            if "command" in matcher:
                hooks.append(matcher)
            for hook in hooks:
                command = hook.get("command") if isinstance(hook, dict) else None
                if not isinstance(command, str):
                    continue
                for token in shlex.split(command):
                    try:
                        if Path(token).resolve() == own:
                            return True
                    except (OSError, ValueError):
                        continue
    return False


def configure(path, mode):
    """Modify the owned hook groups in the existing provider config."""
    command = shlex.join([sys.executable, str(Path(__file__).resolve()), "hook"])
    expected = {event: [{"type": "command", "command": command, "timeout": 2}] for event in HOOKS}
    observer = decode_hooks(sys.executable, Path(__file__).resolve(), "reader")
    try:
        config = _read(path)
    except FileNotFoundError:
        if mode == "uninstall":
            return
        config = {}
    current = config.get(GROUP)
    decode_current = config.get(DECODE_READER_GROUP)
    if (mode == "install" and GROUP in config and current != expected
            and not _group_uses_this_install(current)):
        # Honor edited or disabled rules. Setup only owns its exact group.
        raise ValueError("existing ORRERY Reader hook group differs from the managed group")
    if (mode == "install" and DECODE_READER_GROUP in config and decode_current != observer
            and not _group_uses_this_install(decode_current)):
        raise ValueError("existing ORRERY decode hook group differs from the managed group")
    if mode == "install":
        if current != expected or decode_current != observer:
            path.parent.mkdir(parents=True, exist_ok=True)
            config[GROUP] = expected
            config[DECODE_READER_GROUP] = observer
            _atomic_json(path, config)
    elif mode == "uninstall":
        changed = False
        if current is not None and _group_uses_this_install(current):
            config.pop(GROUP, None)
            changed = True
        if decode_current is not None and _group_uses_this_install(decode_current):
            config.pop(DECODE_READER_GROUP, None)
            changed = True
        if changed:
            _atomic_json(path, config)


def first_task(runtime, name, nonce, payload, environment):
    trigger = environment.get("AGENTSTACK_AGY_FIRST_TASK_TRIGGER")
    spool = environment.get("AGENTSTACK_AGY_FIRST_TASK_DIR")
    if (not trigger or not spool or not isinstance(payload, dict)
            or payload.get("lastUserInput") != trigger or payload.get("invocationNum") != 0):
        return None
    launch = _read(_index(runtime, name))
    workspaces = payload.get("workspacePaths")
    if (launch.get("launch_id") != nonce or not isinstance(workspaces, list)
            or launch["workspace"] not in workspaces):
        raise ValueError("Antigravity first task does not match this launch")
    folder = Path(spool)
    info = folder.lstat()
    if (folder.parent != runtime or not folder.name.startswith("agy-first-task-")
            or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise ValueError("Antigravity first task directory is not private")
    # Only one invocation can consume the original path.
    claimed = folder / "claimed"
    try:
        (folder / "payload").replace(claimed)
    except FileNotFoundError:
        return None
    descriptor = os.open(claimed, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as source:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Antigravity first task is not a private file")
        content = source.read(FIRST_TASK_LIMIT + 1)
    if not content or len(content) > FIRST_TASK_LIMIT:
        raise ValueError("Antigravity first task has an invalid size")
    return {"injectSteps": [{"userMessage": content.decode("utf-8")}]}, folder / "acknowledged"


def main():
    command = sys.argv[1]
    if command == "configure":
        configure(Path(sys.argv[3]).expanduser().absolute(), sys.argv[2])
        return
    if command == "decode-hook":
        _decode_hook(*sys.argv[2:])
        return
    if command == "decode-worker":
        try:
            nonce = os.environ["AGENTSTACK_AGY_HISTORY_LAUNCH"]
            identity = os.environ["AGENTSTACK_GEMINI_TMUX_IDENTITY"]
            runtime = Path(os.environ.get("AGENTSTACK_RUNTIME_DIR") or
                           Path.home() / ".agentstack/runtime").resolve()
            event, tick, at = sys.argv[2:]
            payload = json.loads(sys.stdin.buffer.read(256 * 1024 + 1))
            observe_decode(runtime, os.environ["AGENT_NAME"], nonce, identity, payload, event,
                           tick=float(tick), at=float(at))
        except Exception:
            pass  # The observer has no authority over the invocation.
        return
    runtime = Path(os.environ.get("AGENTSTACK_RUNTIME_DIR") or Path.home() / ".agentstack/runtime").resolve()
    name = os.environ.get("AGENT_NAME")
    if command == "prepare":
        print(prepare(runtime, Path.home(), name, sys.argv[2], os.environ.get("AGENTSTACK_PROJECT_KEY", ""),
                      Path.cwd(), sys.argv[3]))
    elif command == "status":
        nonce = os.environ.get("AGENTSTACK_AGY_HISTORY_LAUNCH")
        if not nonce:
            raise SystemExit(1)
        try:
            payload = json.loads(sys.stdin.buffer.read(256 * 1024 + 1))
            saved = record(runtime, name, nonce, payload, authoritative=True)
        except (OSError, ValueError, KeyError, TypeError):
            raise SystemExit(1) from None
        if not saved:
            raise SystemExit(1)
        print("{}")
    elif command == "hook":
        nonce = os.environ.get("AGENTSTACK_AGY_HISTORY_LAUNCH")
        if not nonce:
            print("{}")
            return
        try:
            payload = json.loads(sys.stdin.buffer.read(256 * 1024 + 1))
        except (OSError, ValueError, TypeError):
            print("{}")
            return
        try:
            record(runtime, name, nonce, payload)
        except (OSError, ValueError, KeyError, TypeError):
            pass  # Reader availability must not interrupt the model invocation.
        try:
            pending = first_task(runtime, name, nonce, payload, os.environ)
        except (OSError, ValueError, KeyError, TypeError):
            print(json.dumps({"terminationBehavior": "terminate", "injectSteps": [
                {"errorMessage": {"userMessage": "ORRERY could not verify Antigravity's first task."}}
            ]}))
            return
        if pending is None:
            print("{}")
            return
        output, receipt = pending
        print(json.dumps(output, ensure_ascii=False), flush=True)
        receipt.touch(mode=0o600, exist_ok=False)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        sys.exit(f"Antigravity Reader: {error}")
