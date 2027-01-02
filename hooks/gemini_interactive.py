"""Launch and observe a macOS Antigravity child using the common retained state."""

from __future__ import annotations

import argparse
from contextlib import ExitStack, contextmanager, nullcontext, suppress
import hashlib
import json
import math
import os
from pathlib import Path
import re
import runpy
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import uuid

if "child_resume" not in globals():
    if __package__:
        from . import child_resume
    else:
        import child_resume
if "child_tools" not in globals():
    if __package__:
        from . import child_tools
    else:
        import child_tools


PROGRAM = "antigravity"
TMUX_FORMAT = "#{session_name}|#{session_id}|#{session_created}|#{pid}"
TMUX_PANE_OWNER_FORMAT = "#{pane_id}|#{pane_pid}"
MCP_PREPARING = "@orrery-agy-mcp-preparing"
AGY_STEER_STATE = "@orrery-agy-steer-state"
AGY_STEER_CHECK_INTERVAL = .25
AGY_STEER_RENEW_NS = 2_500_000_000
AGY_STEER_OBSERVATION_NS = 5_000_000_000
# Unsupported versions get "v1:unsupported-version:<version>" in the same option. It
# lets the host name the refusal and never authorizes a key. Only plain
# version numbers are published, so the value stays one tmux argument.
AGY_STEER_VERSION = re.compile(r"[0-9]{1,4}(?:\.[0-9]{1,6}){1,3}")
AGY_SETTINGS_MAX_BYTES = 256 * 1024
STARTUP_TIMEOUT = 22
FIRST_TASK_TIMEOUT = 45
INPUT_RETRY_DELAY = 5
INPUT_RETRY_MARGIN = 8
# submit-input reports these only when it never pressed Enter.
INPUT_NOT_ENTERED = {"screen_changed_before_key", "draft_not_confirmed", "completion_unverified",
                     "completion_generation_unavailable"}
GUARD_HOOK_TIMEOUT = 10
# A write runs up to three checks serially. Leave time for the wrapper too.
GUARD_PRE_TOOL_TIMEOUT = 35
PREVIOUS_PRE_TOOL_TIMEOUT = 12
TOOL_REFUSAL_RULE = Path(".agents/rules/orrery-tool-refusals.md")
RULE_HEADER = b"---\ntrigger: always_on\n---\n\n<!-- ORRERY: tool refusal rule -->\n\n"
WRITE_TOOLS = {
    "write_to_file": ("Write", "TargetFile"),
    "replace_file_content": ("Edit", "TargetFile"),
    "multi_replace_file_content": ("Edit", "TargetFile"),
    "write_file": ("Write", "Path"),
    "edit_file": ("Edit", "Path"),
}
READ_TOOLS = {"view_file": "AbsolutePath", "read_file": "Path"}
PREVIOUS_GUARD_MATCHER = "view_file|write_to_file|replace_file_content|multi_replace_file_content|run_command"
GUARD_MATCHER = "|".join((*READ_TOOLS, *WRITE_TOOLS, "run_command"))
ACTIVITY = {"idle": "wait", "working": "work", "tool_use": "work",
            "reviewing": "ask"}
CONVERSATION_UUID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\Z")
# Keep in step with the session-bound proxy exposed to Codex children.
MAIL_TOOLS = ("bootstrap", "fetch_inbox", "send_message", "reply_message", "send_sticker",
              "acknowledge_message", "reserve_files", "renew_reservations",
              "release_reservations", "runtime_status", "show_files", "whois")
# Parentless launches get the wider Mail surface; children keep MAIL_TOOLS.
PARENTLESS_MAIL_TOOLS = MAIL_TOOLS + (
    "ensure_project", "register_agent", "macro_start_session", "fetch_summary",
    "fetch_topic", "health_check", "list_contacts", "macro_contact_handshake",
    "macro_file_reservation_cycle", "mark_message_read", "request_contact",
    "respond_contact", "retire_agent", "search_messages", "set_contact_policy",
    "summarize_thread", "unretire_agent",
)
# The same approval set as Codex/Claude: five stay exposed but prompt.
PARENTLESS_MAIL_APPROVED_TOOLS = child_resume.PARENTLESS_APPROVED_TOOLS


def _home():
    return Path(__file__).resolve().parents[1]


def history_helper():
    return _home() / "dashboard" / "agy_history.py"


def _terminal_state():
    root = _home()
    library = root / "bin" / "lib" / "terminal_state.py"
    return runpy.run_path(str(library if library.is_file() else root / "dashboard" / "terminal_state.py"))


if "_load_code" not in globals():
    def _load_code(path, loader):
        return loader(path)


def _history():
    return _load_code(history_helper(), _load_history)


def _load_history(path):
    # The optional Reader also runs as a CLI, so its sibling imports resolve
    # relative to dashboard/ when the launcher loads it in-process.
    sys.path.insert(0, str(path.parent))
    try:
        return runpy.run_path(str(path))
    finally:
        sys.path.pop(0)


def saved_conversation(runtime, name, registration):
    history = _history()
    binding = history["binding"](runtime, name, registration, None)
    return binding.get("history_session_id") if binding.get("history_binding") == "bound" else None


def _status_path(runtime, name):
    return child_resume._paths(runtime, name)[0].with_suffix(".agy-status.json")


def _startup_path(runtime, name):
    return _status_path(runtime, name).with_suffix(".startup")


def _startup_state(runtime, name, identity):
    try:
        state = child_resume._load_state(_startup_path(runtime, name))
    except (OSError, ValueError, child_resume.ResumeStateError):
        return {}
    return state if state.get("tmux") == identity else {}


def read_status(runtime, name, identity):
    try:
        record = child_resume._load_state(_status_path(runtime, name))
    except (OSError, ValueError, child_resume.ResumeStateError):
        return {}
    return record if record.get("tmux") == identity else {}


def _ready_status(runtime, args):
    startup = _startup_state(runtime, args.name, args.identity)
    if startup:
        if args.action == "ready" and startup.get("error"):
            print(startup["error"])
            return 2
        if not startup.get("ready"):
            if args.action == "ready" and startup.get("first_task") is True:
                return 3
            return 1
    activity = read_status(runtime, args.name, args.identity).get("activity")
    return 0 if activity == "wait" or (args.action == "ready" and activity) else 1


def _steer_pane(env):
    pane = env.get("TMUX_PANE", "")
    identity = env.get("AGENTSTACK_GEMINI_TMUX_IDENTITY", "")
    owner = re.fullmatch(r"(%[0-9]+)\|[1-9][0-9]*", env.get("AGENTSTACK_GEMINI_TMUX_PANE_OWNER", ""))
    connection = env.get("TMUX", "").rsplit(",", 2)
    if (not owner or owner[1] != pane
            or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*\|\$[0-9]+\|[0-9]+\|[0-9]+", identity)
            or len(connection) != 3 or not Path(connection[0]).is_absolute()
            or connection[1] != identity.rsplit("|", 1)[1]):
        return
    condition = f"#{{==:{TMUX_FORMAT}|{TMUX_PANE_OWNER_FORMAT},{identity}|{owner[0]}}}"
    return ["tmux", "-N", "-S", connection[0], "if-shell", "-F", "-t", pane, condition]


def _set_steer_proof(env, proof=None):
    """Update the option only on the pane still owned by this managed launch."""
    command = _steer_pane(env)
    if command is None:
        return
    pane = env["TMUX_PANE"]
    effect = (f"set-option -p -q -t {pane} {AGY_STEER_STATE} {proof}" if proof else
              f"set-option -p -u -q -t {pane} {AGY_STEER_STATE}")
    # A dead control socket may prevent withdrawal. The proof still expires
    # independently at the point where the host executes the effect.
    with suppress(OSError, subprocess.SubprocessError):
        subprocess.run([*command, effect], env=env, timeout=.4, check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _withdraw_steer_proof(env):
    _set_steer_proof(env)


def _steer_settings_signature(path):
    try:
        path.with_name("keybindings.json").lstat()
    except FileNotFoundError:
        pass
    else:
        raise ValueError("Antigravity keybindings are customized")
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Antigravity settings are not a regular file")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _unique_settings(pairs):
    result = {}
    keys = set()
    for key, value in pairs:
        # The provider's JSON parser can match field names case-insensitively.
        folded = key.casefold()
        if folded in keys:
            raise ValueError("Ambiguous Antigravity settings")
        keys.add(folded)
        result[key] = value
    return result


def _invalid_settings_constant(value):
    raise ValueError(f"Invalid JSON constant in Antigravity settings: {value}")


def _read_steer_mode(path, signature):
    settings = {}
    if signature is not None:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or (info.st_dev, info.st_ino) != signature[:2]:
                return None
            raw = source.read(AGY_SETTINGS_MAX_BYTES + 1)
            if len(raw) > AGY_SETTINGS_MAX_BYTES:
                return None
            settings = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_settings,
                                  parse_constant=_invalid_settings_constant)
    if (not isinstance(settings, dict) or signature != _steer_settings_signature(path)
            or any(key.casefold() in {"queuedmessages", "editormode"}
                   and key not in {"queuedMessages", "editorMode"} for key in settings)):
        return None
    mode = settings.get("queuedMessages", "queue")
    if mode in ("queue", "send-immediately") and settings.get("editorMode", "default") == "default":
        return mode
    return None


def _steer_settings(home, env):
    """Snapshot the documented launch settings for the two submit actions."""
    if _steer_pane(env) is None or any(env.get(key) for key in (
            "ANTIGRAVITY_APP_DATA_DIR", "ANTIGRAVITY_CONFIG_REL_DIR")):
        return None
    path = home / ".gemini/antigravity-cli/settings.json"
    with suppress(OSError, ValueError, RecursionError):
        signature = _steer_settings_signature(path)
        mode = _read_steer_mode(path, signature)
        if mode is not None:
            return path, signature, mode
    return None


@contextmanager
def _steer_observation(path):
    import fcntl

    # Recovery can unlink the observation without changing the launch lock.
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    lock = os.open(Path(path).with_name("steer.lock"), flags, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(lock).st_mode):
            raise OSError("Antigravity Steer lock is not a regular file")
        fcntl.flock(lock, fcntl.LOCK_EX)
        fd = os.open(path, flags, 0o600)
        with os.fdopen(fd, "r+b", buffering=0) as observation:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError("Antigravity Steer observation is not a regular file")
            yield observation
    finally:
        os.close(lock)


def _read_steer_observation(observation):
    observation.seek(0)
    match = re.fullmatch(rb"([01]):([0-9]{1,20})", observation.read(24))
    if match:
        return int(match[2]), match[1] == b"1"
    return None


def _write_steer_observation(observation, observed_ns, ready):
    data = f"{int(ready)}:{observed_ns}".encode("ascii")
    observation.seek(0)
    observation.truncate()
    if observation.write(data) != len(data):
        raise OSError("Incomplete Antigravity Steer observation write")


def _matches_steer_observation(path, observation, observed):
    opened = os.fstat(observation.fileno())
    current = os.stat(path, follow_symlinks=False)
    return ((opened.st_dev, opened.st_ino) == (current.st_dev, current.st_ino)
            and _read_steer_observation(observation) == observed)


def _publish_steer_proof(env, path, observation, observed, proof):
    with suppress(OSError):
        if _matches_steer_observation(path, observation, observed):
            _set_steer_proof(env, proof)
            # If fallback unlinks after this check, its unset follows our set.
            if _matches_steer_observation(path, observation, observed):
                return True
    _withdraw_steer_proof(env)
    return False


def _revoke_failed_steer_observation(env, path, observed_ns, observation=None):
    try:
        if observation is not None:
            with suppress(OSError):
                _write_steer_observation(observation, observed_ns, False)
                return
        with suppress(OSError):
            # The publisher checks for this unlink after its tmux write.
            Path(path).unlink(missing_ok=True)
    finally:
        _withdraw_steer_proof(env)


def _supports_agy_steer(version):
    # Empty queues omit pending_input_count. Recheck that contract for each new minor.
    match = isinstance(version, str) and re.fullmatch(r"1\.([56])\.(0|[1-9][0-9]{0,5})", version)
    return bool(match) and (match[1] == "6" or int(match[2]) >= 21)


def _observe_steer_status(env, payload):
    path = env.get("AGENTSTACK_GEMINI_STEER_READY")
    if not path:
        # A managed pre-observer launch has neither marker. Do not confuse a
        # configured opt-out, a pending queue or a stale proof with this case.
        legacy = (env.get("AGENTSTACK_AGY_HISTORY_LAUNCH") and not env.get("AGENTSTACK_AGY_STEER_LAUNCH")
                  and payload.get("product") == "antigravity" and _supports_agy_steer(payload.get("version"))
                  and payload.get("agent_state") in ("working", "tool_use")
                  and not payload.get("pending_input_count") and not payload.get("tool_confirmation_pending")
                  and _steer_settings(Path.home(), env))
        _set_steer_proof(env, "v1:reopen" if legacy else None)
        return
    observed_ns = time.monotonic_ns()
    pending = payload.get("pending_input_count", 0)
    version = payload.get("version")
    antigravity = payload.get("product") == "antigravity"
    supported = antigravity and _supports_agy_steer(version)
    unsupported = (antigravity and not supported and isinstance(version, str)
                   and AGY_STEER_VERSION.fullmatch(version) is not None)
    ready = (supported
             and payload.get("agent_state") in ("working", "tool_use")
             and type(pending) is int and pending == 0
             and payload.get("tool_confirmation_pending", False) is False
             and "vim" not in payload)
    try:
        with _steer_observation(path) as observation:
            try:
                previous = _read_steer_observation(observation)
                if previous and previous[0] > observed_ns:
                    return
                _write_steer_observation(observation, observed_ns, ready)
            except OSError:
                _revoke_failed_steer_observation(env, path, observed_ns, observation)
                return
            if not ready:
                _set_steer_proof(env, f"v1:unsupported-version:{version}" if unsupported else None)
    except OSError:
        # Retry a failed open or lock for revocation only.
        with suppress(OSError), _steer_observation(path) as observation:
            _revoke_failed_steer_observation(env, path, observed_ns, observation)
            return
        _revoke_failed_steer_observation(env, path, observed_ns)


def _wait_for_agy(process, env, steer_settings):
    if steer_settings is None:
        return process.wait()
    path, signature, mode = steer_settings
    observation_path = env["AGENTSTACK_GEMINI_STEER_READY"]
    renew_at = 0
    try:
        while process.poll() is None:
            try:
                current_signature = _steer_settings_signature(path)
                if current_signature != signature:
                    # agy can normalize or atomically replace equivalent settings at startup.
                    # A different effective mode may already be live and requires a new launch.
                    if _read_steer_mode(path, current_signature) != mode:
                        break
                    signature = current_signature
                foreground = os.getpgid(process.pid) == os.tcgetpgrp(0)
                with _steer_observation(observation_path) as observation:
                    observed = _read_steer_observation(observation)
                    wall_ms = time.time_ns() // 1_000_000
                    now = time.monotonic_ns()
                    remaining_ms = 0
                    if observed and observed[1] and observed[0] <= now:
                        remaining_ms = (observed[0] + AGY_STEER_OBSERVATION_NS - now) // 1_000_000
                    if foreground and remaining_ms > 0:
                        if now >= renew_at:
                            # The wire proof must expire no later than the observation.
                            expiry = wall_ms + min(5000, remaining_ms)
                            proof = f"v1:{process.pid}:{mode}:defaults:0:{expiry}"
                            published = _publish_steer_proof(env, observation_path, observation, observed, proof)
                            renew_at = now + AGY_STEER_RENEW_NS if published else 0
                    elif renew_at:
                        _withdraw_steer_proof(env)
                        renew_at = 0
            except (OSError, ValueError, RecursionError):
                break
            with suppress(subprocess.TimeoutExpired):
                return process.wait(timeout=AGY_STEER_CHECK_INTERVAL)
    finally:
        _withdraw_steer_proof(env)
    return process.wait()


def _guard_events(python, *, user=False, matcher=GUARD_MATCHER, post=False,
                  pre_timeout=GUARD_PRE_TOOL_TIMEOUT):
    script = str(Path(__file__).resolve())
    writes = "|".join(WRITE_TOOLS)
    command = shlex.join([python, script, "user-guard" if user else "guard"])
    events = {"PreToolUse": [{"matcher": writes if user else matcher, "hooks": [
        {"type": "command", "command": command, "timeout": 12 if user else pre_timeout},
    ]}]}
    if post:
        command = shlex.join([python, script, "post-guard", *(["--user"] if user else [])])
        events["PostToolUse"] = [{"matcher": writes, "hooks": [
            {"type": "command", "command": command, "timeout": 12},
        ]}]
    return events


def _configured_hooks(python, *, suffix="", matcher=GUARD_MATCHER, post=None,
                      pre_timeout=GUARD_PRE_TOOL_TIMEOUT):
    if post is None:
        post = _instance_active()
    history = _history()
    reader = {"type": "command", "command": shlex.join([python, str(history_helper()), "hook"]),
              "timeout": 2}
    groups = {
        history["GROUP"] + suffix: {event: [reader] for event in history["HOOKS"]},
        "orrery-child" + suffix: _guard_events(
            python, matcher=matcher, post=post, pre_timeout=pre_timeout),
    }
    if "decode_hooks" in history:
        groups[history["DECODE_GROUP"] + suffix] = history["decode_hooks"](python, history_helper(), "managed")
    return groups


def _guard_config(cwd):
    path = cwd / ".agents" / "hooks.json"
    if path.parent.is_symlink():
        raise ValueError("Antigravity workspace configuration cannot be a symlink")
    return path


def write_headless_consent_hook(cwd):
    path = _guard_config(cwd)
    if path.exists() or path.is_symlink():
        raise ValueError("The worktree already has .agents/hooks.json")
    script = Path(__file__).resolve().with_name("macos_consent_guard.py")
    declaration = runpy.run_path(str(script))["antigravity_settings"]
    child_resume._atomic_json(path, declaration(sys.executable, script))


def write_tool_refusal_rule(cwd):
    _guard_config(cwd)
    path = cwd / TOOL_REFUSAL_RULE
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("Antigravity tool refusal rule cannot be a symlink")
    if path.exists():
        old = child_resume._read_private(path, "tool refusal rule", 64 * 1024)
        if not old.startswith(RULE_HEADER):
            raise ValueError("The worktree already has a tool refusal rule at the ORRERY path")
    renderer = runpy.run_path(str(_home() / "bin/lib/instruction_blocks.py"))
    child_resume._atomic_bytes(path, RULE_HEADER + renderer["tool_refusal_block"]())


def uses_launch_config(plan):
    # Older delegated plans have their managed files inside a worktree.
    return plan.get("standalone") is True or plan.get("worktree") is False


def validate_plan(plan, *, refresh_hooks=False):
    if not isinstance(plan, dict):
        raise ValueError("Antigravity child launch settings are missing")
    cwd = Path(plan["cwd"])
    info = cwd.stat()
    if (not cwd.is_absolute() or cwd.resolve() != cwd or not cwd.is_dir()
            or [info.st_dev, info.st_ino] != plan["workspace_file_id"]):
        raise ValueError("Antigravity child workspace was replaced or moved")
    if not all(os.path.isfile(plan[field]) and os.access(plan[field], os.X_OK)
               for field in ("binary", "python")):
        raise ValueError("The saved Antigravity CLI is unavailable")
    if not uses_launch_config(plan):
        path = _guard_config(cwd)
        if path.is_symlink():
            raise ValueError("Antigravity child reservation hook is unavailable")
        saved = child_resume._load_state(path)
        python = plan["python"]
        current = _configured_hooks(python)
        if saved != current:
            # An older exact declaration can lack the independent observer.
            key = _history().get("DECODE_GROUP")
            if key in current and key not in saved:
                saved = {**saved, key: current[key]}
            # Only upgrade declarations that a managed launcher wrote.
            if saved != current and saved not in (
                _configured_hooks(python, post=False),
                _configured_hooks(python, pre_timeout=PREVIOUS_PRE_TOOL_TIMEOUT),
                _configured_hooks(python, post=False, pre_timeout=PREVIOUS_PRE_TOOL_TIMEOUT),
                _configured_hooks(python, matcher=PREVIOUS_GUARD_MATCHER, post=False,
                                  pre_timeout=PREVIOUS_PRE_TOOL_TIMEOUT),
            ):
                raise ValueError("Antigravity child reservation hook is unavailable")
            if refresh_hooks:
                child_resume._atomic_json(path, current)
    return cwd


def launch_parent(state):
    parent = state.get("parent_agent")
    if state["gemini_launch"].get("standalone") is True and parent is None:
        return ""
    if (not state["gemini_launch"].get("standalone") and isinstance(parent, str)
            and child_resume.PROXY_PARENT_AGENT.fullmatch(parent)):
        return parent
    raise ValueError("Antigravity launch parent does not match its saved settings")


def prepare(runtime, name, project, parent, *, source, cwd, binary, model, effort,
            standalone=False, worktree=True, tools=(), full_access=False):
    cwd = cwd.resolve(strict=True)
    binary = shutil.which(binary)
    if not binary or not history_helper().is_file():
        raise ValueError("Antigravity CLI and Reader are required for a managed interactive child")
    if standalone == bool(parent):
        raise ValueError("Antigravity launch requires exactly one of standalone or a parent")
    info = cwd.stat()
    plan = {"cwd": str(cwd), "workspace_file_id": [info.st_dev, info.st_ino],
            "binary": os.path.abspath(binary), "python": sys.executable,
            "model": model, "effort": effort, "tools": list(tools)}
    if standalone:
        plan["standalone"] = True
    elif not worktree:
        plan["worktree"] = False
    selection = _tool_selection(plan)
    child_tools.check_ego_launch(selection, provider=PROGRAM, sandbox=ego_sandbox(standalone),
                                 standalone=standalone)
    path = None if uses_launch_config(plan) else _guard_config(cwd)
    if path is None:
        validate_launch_config(plan)
    else:
        if path.exists() or path.is_symlink():
            raise ValueError("The worktree already has .agents/hooks.json")
        hooks = _configured_hooks(plan["python"])
    generation = uuid.uuid4().hex
    child_resume.stage_registration(runtime, name, project_key=project, program=PROGRAM,
                                    generation=generation, source=source,
                                    binding=Path(str(source) + ".binding.json"))
    try:
        child_resume.prepare_active_state(runtime, name, project_key=project, program=PROGRAM,
                                          parent_agent=parent, generation=generation,
                                          gemini_launch=plan, standalone=standalone, full_access=full_access)
        if path is not None:
            child_resume._atomic_json(path, hooks)
        child_resume.finish_registration(runtime, name, generation=generation, rollback=False)
    except Exception:
        child_resume.finish_registration(runtime, name, generation=generation, rollback=True)
        if path is not None:
            path.unlink(missing_ok=True)
        raise
    return generation


def _tool_selection(plan):
    return child_tools.normalize(tools=child_tools.parse_cli(plan.get("tools", [])))


def permission_selection(runtime, state, conversation):
    plan = state["gemini_launch"]
    return child_resume.permission_selection(runtime, state, conversation,
        workspace=plan["cwd"], workspace_file_id=plan["workspace_file_id"])


def validate_launch_config(plan):
    child_tools.agy_validate_selection(_tool_selection(plan), cwd=plan["cwd"])


def _configure_launch_directory(directory, plan, mcp, *, allow_leftover_dir=False):
    try:
        info = directory.lstat()
    except FileNotFoundError:
        info = None
    if info is not None:
        if stat.S_ISLNK(info.st_mode):
            raise ValueError("Antigravity launch configuration is a symlink; refusing to follow it")
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("Antigravity launch configuration is not a directory")
        if not allow_leftover_dir:
            raise FileExistsError(f"Antigravity launch configuration already exists: {directory}")
        if info.st_uid != os.getuid():
            raise PermissionError("Antigravity launch configuration is owned by another user")
        # Only a resume may rebuild a stopped launch's leftover directory; a
        # first spawn keeps failing on the same name as before.
        shutil.rmtree(directory)
    directory.mkdir(mode=0o700)
    try:
        child_resume._atomic_json(directory / ".agents" / "mcp_config.json", mcp)
        hooks = _configured_hooks(plan["python"], suffix=f"-{uuid.uuid4().hex}")
        child_resume._atomic_json(directory / ".agents" / "hooks.json", hooks)
        if not plan.get("standalone"):
            write_tool_refusal_rule(directory)
    except BaseException:
        shutil.rmtree(directory)
        raise


def _delegated_mcp_path(cwd):
    path = _guard_config(cwd).with_name("mcp_config.json")
    if path.exists() or path.is_symlink():
        raise ValueError("The worktree already has .agents/mcp_config.json")
    return path


def _mail_server():
    return {"command": str(_home() / "bin" / "agentstack-gemini-mcp"), "args": []}


def _workspace_mcp_snapshot(runtime, state, cwd, *, shared_browsers=None):
    """Only replace the configuration written by this managed workspace."""
    path = _guard_config(cwd).with_name("mcp_config.json")
    raw = child_resume._read_private(path, "Antigravity workspace MCP", child_resume.MAX_STATE_BYTES)
    plan = state["gemini_launch"]
    hashes = plan.get("workspace_mcp_hashes")
    changed = "Antigravity's workspace MCP configuration changed outside its launcher"
    if hashes is not None:
        if isinstance(hashes, list) and hashlib.sha256(raw).hexdigest() in hashes:
            return path, raw
        raise ValueError(changed)
    # Earlier launches recorded the relay generation and used a fixed Mail
    # / Chrome configuration. Accept only those managed server definitions.
    legacy = json.loads(raw)
    servers = legacy.get("mcpServers") if isinstance(legacy, dict) else None
    if isinstance(servers, dict) and set(legacy) == {"mcpServers"}:
        expected = {"orrery-mail": _mail_server()}
        tools = _tool_selection(plan)["tools"]
        if tools.get("browser_mode") in ("temporary", "personal"):
            name, definition = child_tools.browser_mcp_for_tools(tools, shared=shared_browsers)
            expected[name] = definition
        screen = servers.get(child_tools.SCREEN_SERVER)
        generation = plan.get("screen_generation")
        if generation and isinstance(screen, dict):
            policy = child_tools._screen_state()
            target = dict(project=state["project_key"], runtime=policy["launch_runtime"](runtime),
                          agent=state["agent_name"], generation=generation)
            binding = policy["binding_path"](policy["Store"](runtime), target)
            if (screen.get("args") == ["-I", "-m", "agentstack_mail.screen_mcp"]
                    and screen.get("enabledTools") == list(policy["TOOLS"])
                    and isinstance(screen.get("env"), dict)
                    and screen["env"].get("AGENTSTACK_SCREEN_BINDING_FILE") == str(binding)
                    and set(screen) == {"args", "enabledTools", "command", "env"}
                    and isinstance(screen.get("command"), str) and Path(screen["command"]).is_absolute()):
                expected[child_tools.SCREEN_SERVER] = screen
        if servers == expected:
            return path, raw
    raise ValueError(changed)


def validate_permission_selection(runtime, state, spec, *, allow_cached=False):
    plan = state["gemini_launch"]
    cwd = validate_plan(plan)
    private_config = uses_launch_config(plan)
    child_tools.agy_validate_selection(spec, cwd=cwd if private_config else None)
    mode = spec["tools"].get("browser_mode")
    if mode in ("temporary", "personal"):
        child_tools.browser_mcp_for_tools(spec["tools"])
    if not private_config:
        _workspace_mcp_snapshot(runtime, state, cwd)
    child_tools.check_screen_relay(spec, allow_cached=allow_cached)


def _eager_tools(definition, names):
    return {**definition, "tools": {tool: {"eager": True} for tool in names}}


def _browser_tool_names(selection, name, definition):
    tools, _ = child_tools._approval(selection, name, definition, browser_server=name)
    return tools


def _eager_browser_tools(names, screen_mode):
    if screen_mode not in ("view", "control"):
        return names
    # Keep Chrome's basic navigation and inspection available as direct
    # calls. Additional tools are still discoverable through Antigravity's
    # lazy loading and keep the same approvals.
    core = {"new_page", "list_pages", "select_page", "navigate_page",
            "take_snapshot", "evaluate_script"}
    return [name for name in names if name in core]


def _eager_managed_servers(config, selection, screen_mode, *, standalone=False):
    """Register tools we own up front, keeping provider permission rules separate."""
    servers = config["mcpServers"]
    tools = PARENTLESS_MAIL_APPROVED_TOOLS if standalone else MAIL_TOOLS
    servers["orrery-mail"] = _eager_tools(servers["orrery-mail"], tools)
    if chrome := servers.get("chrome-devtools"):
        names = _eager_browser_tools(_browser_tool_names(selection, "chrome-devtools", chrome), screen_mode)
        if names:
            servers["chrome-devtools"] = _eager_tools(chrome, names)
    if screen_mode in ("view", "control"):
        policy = child_tools._screen_state()
        names = policy["VIEW_TOOLS"] if screen_mode == "view" else policy["TOOLS"]
        servers[child_tools.SCREEN_SERVER] = _eager_tools(servers[child_tools.SCREEN_SERVER], names)


def _matches_managed_mcp(home, cwd, config_dir, name, definition, eager_names):
    """Check that no inherited server can shadow an approved managed server."""
    configs = [("global", home / ".gemini" / "config" / "mcp_config.json"),
               ("workspace", Path(cwd) / ".agents" / "mcp_config.json")]
    if config_dir is not None:
        configs.append(("launch", config_dir / ".agents" / "mcp_config.json"))
    found = False
    for scope, path in configs:
        try:
            servers = child_tools._agy_inherited_servers(path, scope)
        except (OSError, child_tools.ToolsError):
            return False
        if name not in servers:
            continue
        entry = servers[name]
        if isinstance(entry, dict) and entry.get("disabled") is True:
            continue
        # A same-named inherited server can take precedence in Antigravity.
        if entry not in (definition, _eager_tools(definition, eager_names)):
            return False
        found = True
    return found


def _managed_browser_approval_rules(home, cwd, config_dir, selection, screen_mode):
    mode = selection["tools"].get("browser_mode")
    if mode not in ("temporary", "personal"):
        return []
    name, definition = child_tools.browser_mcp_for_tools(selection["tools"])
    tools = _browser_tool_names(selection, name, definition)
    eager = _eager_browser_tools(tools, screen_mode)
    if not _matches_managed_mcp(home, cwd, config_dir, name, definition, eager):
        return []
    return [f"mcp({name}/{tool})" for tool in tools]


def _prompt_with_mcp_tools(prompt, *, managed_mail, parent, browser_mode):
    instructions = []
    if managed_mail:
        recipient = parent or "<recipient agent name>"
        if "@" in recipient and not recipient.startswith("@"):
            recipient = f"@{recipient}"
        arguments = json.dumps({"to": [recipient], "subject": "<subject>", "body_md": "<message>"})
        instructions.append(
            "For ORRERY Mail, use the registered `orrery-mail` MCP tool `send_message` "
            f"with arguments {arguments}. "
            "The bound Mail server supplies your identity. Antigravity's built-in `send_message` "
            "is for its own subagents."
        )
    if browser_mode in ("temporary", "personal"):
        instructions.append(
            "For browser work requested in the task, use the registered `chrome-devtools` MCP tools. "
            'To open a page, use `new_page` with arguments {"url": "<requested URL>"}.'
        )
    return "\n\n".join([*instructions, prompt])


def terminal_settings(home, sandbox: bool | None, *, managed_child=False):
    try:
        configured = json.loads((home / ".gemini/antigravity-cli/settings.json").read_text())
    except (OSError, ValueError):
        configured = {}
    if not isinstance(configured, dict):
        configured = {}
    permissions = configured.get("permissions") or {}
    if not isinstance(permissions, dict):
        permissions = {}
    if sandbox is False:
        # Auto requires the terminal sandbox. Allow shell commands in
        # accept-edits mode while preserving higher-priority deny and ask rules.
        grants = ["command(*)"]
        if managed_child and all("execute_url(*)" not in permissions.get(key, ()) for key in ("deny", "ask")):
            grants.append("execute_url(*)")
        allow = list(dict.fromkeys([*permissions.get("allow", ()), *grants]))
        permissions = {**permissions, "allow": allow}
    settings = {"showFeedbackSurvey": False}
    if sandbox is not None:
        settings["enableTerminalSandbox"] = sandbox
    elif "enableTerminalSandbox" in configured:
        settings["enableTerminalSandbox"] = configured["enableTerminalSandbox"]
    settings["permissions"] = permissions
    return settings


def terminal_mode(sandbox: bool | None):
    if sandbox is None:
        return []
    return ["--mode", "auto", "--sandbox"] if sandbox else ["--mode", "accept-edits"]


def _terminal_sandbox(standalone):
    sandbox = os.environ.get("AGENTSTACK_CHILD_SANDBOX") == "on"
    if standalone and not sandbox:
        sandbox = {"on": True, "off": False}.get(os.environ.get("AGENTSTACK_GEMINI_STANDALONE_SANDBOX"))
    return sandbox


def top_level_sandbox():
    """The top-level only reads its own standalone setting, never a child one."""
    return {"on": True, "off": False}.get(os.environ.get("AGENTSTACK_GEMINI_STANDALONE_SANDBOX"))


def top_level_mode():
    setting = os.environ.get("AGENTSTACK_GEMINI_STANDALONE_SANDBOX")
    if setting == "off":
        return ["--mode", "accept-edits"]
    if setting == "on":
        return ["--sandbox"]
    return []


def ego_sandbox(standalone):
    return {True: "on", False: "off", None: "inherit"}[_terminal_sandbox(standalone)]


def _git_metadata_read_rules(cwd, explicit):
    """Allow reading only the workspace's own .git entry when not explicitly restricted."""
    base = Path(cwd)
    dotgit = base / ".git"
    target = str(dotgit)
    if not target.isprintable() or any(ch in target for ch in "()*?[\r\n"):
        return []
    try:
        if dotgit.is_symlink() or not dotgit.exists():
            return []
    except OSError:
        return []
    rule = f"read_file({target})"
    blocked = {"read_file(*)", "read_file(.)", "read_file(.git)", "read_file(.git/**)",
               f"read_file({base})", rule, f"read_file({target}/**)"}
    return [] if explicit & blocked else [rule]


def command(plan, cwd, *, prompt=None, conversation=None, config_dir=None, screen_mode=None, parent=None,
            selection=None, steer_mode=None, full_access=False):
    if (prompt is None) == (conversation is None):
        raise ValueError("Provide the first task or an existing conversation")
    standalone = plan.get("standalone") is True
    if full_access and (not standalone or parent):
        raise ValueError("Full access requires standalone")
    sandbox = False if full_access else _terminal_sandbox(standalone)
    home = Path.home()
    if selection is None:
        selection = _tool_selection(plan)
    if screen_mode is None:
        screen_mode = child_tools.screen_mode(selection)
    browser_rules = _managed_browser_approval_rules(home, cwd, config_dir, selection, screen_mode)
    settings = terminal_settings(home, sandbox, managed_child=not standalone)
    if steer_mode is not None:
        # Pass the observed delivery setting to agy itself so the launch uses
        # the same mode as the proof, even if settings.json changes at exec.
        settings.update(queuedMessages=steer_mode, editorMode="default")
    settings["trustedWorkspaces"] = [str(cwd)]
    settings["statusLine"] = {
        "type": "command",
        "command": shlex.join([plan["python"], str(Path(__file__).resolve()), "status"]),
    }
    permissions = settings["permissions"]
    screen_permissions = []
    if screen_mode in ("view", "control"):
        screen_policy = child_tools._screen_state()
        screen_tools = screen_policy["VIEW_TOOLS"] if screen_mode == "view" else screen_policy["TOOLS"]
        screen_permissions = [f"mcp({child_tools.SCREEN_SERVER}/{tool})" for tool in screen_tools]
    mail_tools = PARENTLESS_MAIL_APPROVED_TOOLS if standalone else MAIL_TOOLS
    mail_rules = ([f"mcp(orrery-mail/{tool})" for tool in mail_tools]
                  if _matches_managed_mcp(home, cwd, config_dir, "orrery-mail", _mail_server(), mail_tools) else [])
    if plan.get("worktree") is False and not mail_rules:
        raise ValueError("The shared Antigravity workspace has a conflicting orrery-mail MCP server")
    explicit = set(permissions.get("deny", ())) | set(permissions.get("ask", ()))
    managed_rules = mail_rules + screen_permissions
    if standalone:
        managed_rules = [rule for rule in managed_rules if rule not in explicit]
    managed_rules.extend(rule for rule in browser_rules if rule not in explicit)
    managed_rules.extend(_git_metadata_read_rules(cwd, explicit))
    settings["permissions"] = {**permissions, "allow": list(dict.fromkeys(
        [*permissions.get("allow", ()), *managed_rules]
    ))}
    if prompt is not None:
        prompt = _prompt_with_mcp_tools(prompt, managed_mail=bool(mail_rules), parent=parent,
                                        browser_mode=selection["tools"].get("browser_mode"))
        if selection["tools"].get("browser_mode") == "ego" and child_tools.ego_on_wsl():
            prompt += "\n\n" + child_tools.prompt_text(selection, PROGRAM, standalone=standalone)
    extra = []
    if config_dir is not None:
        settings["trustedWorkspaces"].append(str(config_dir))
        extra = ["--add-dir", str(config_dir)]
    model = ["--model", plan["model"]] if plan.get("model") else []
    effort = ["--effort", plan["effort"]] if plan.get("effort") else []
    mode = ["--dangerously-skip-permissions"] if full_access else terminal_mode(sandbox)
    return [plan["binary"], *mode, *extra, "--settings",
            json.dumps(settings, separators=(",", ":")), *model, *effort,
            *(["--conversation", conversation] if conversation else ["-i", prompt])]


def top_level_argv(binary, cwd, model, effort):
    """The argv for a parentless Antigravity session launched from a shell.

    It always passes the same managed Mail approvals and status line as the
    Dashboard's parentless launch. Only the standalone ``off`` selection adds
    ``--mode accept-edits`` (and ``command(*)``); ``on`` adds ``--sandbox``
    without a mode. It never reads a child sandbox setting and does not add
    trustedWorkspaces.
    """
    sandbox = top_level_sandbox()
    home = Path.home()
    settings = terminal_settings(home, sandbox)
    settings["statusLine"] = {
        "type": "command",
        "command": shlex.join([sys.executable, str(Path(__file__).resolve()), "status"]),
    }
    permissions = settings["permissions"]
    if not isinstance(permissions, dict):
        permissions = {}
    mail_rules = ([f"mcp(orrery-mail/{tool})" for tool in PARENTLESS_MAIL_APPROVED_TOOLS]
                  if _matches_managed_mcp(home, cwd, None, "orrery-mail", _mail_server(),
                                          PARENTLESS_MAIL_APPROVED_TOOLS) else [])
    explicit = set(permissions.get("deny", ())) | set(permissions.get("ask", ()))
    git_rules = _git_metadata_read_rules(cwd, explicit)
    settings["permissions"] = {**permissions, "allow": list(dict.fromkeys([
        *permissions.get("allow", ()), *(rule for rule in mail_rules if rule not in explicit), *git_rules,
    ]))}
    arguments = [binary, *top_level_mode(), "--settings",
                 json.dumps(settings, separators=(",", ":"))]
    if model:
        arguments += ["--model", model]
    if effort:
        arguments += ["--effort", effort]
    return arguments


def _mcp_menu(rows):
    # Layout and capitalization vary by CLI version. Keep both the menu title
    # and its navigation/exit controls mandatory before allowing Escape.
    return (any(" ".join(row.split()).casefold() == "mcp servers" for row in rows)
            and any(re.fullmatch(r"keyboard:\s*↑/?↓\s+navigate\s+.*?\besc\s+exit", row, re.I)
                    for row in rows))


def _ready_mcp_servers(rows):
    if not _mcp_menu(rows):
        return set()
    return {
        match[1] for row in rows
        if (match := re.match(r"^(?:>\s+)?✓\s+(\S+)\s+Tools:\s+\S", row, re.I))
    }


def _deliver_first_task(process, pane, identity, task_file, menu_file, receipt, servers, deadline):
    resume = task_file is None
    stage = "opening"
    waiting_on = servers
    started = time.monotonic()
    menu_after = None
    capture_errors = 0
    menu_visible = False
    mail_state = "unseen"
    quota_limit = _terminal_state()["agy_quota_limit"]
    next_confirm_capture = 0.0
    inputs = []
    retry_at = math.inf

    def check_quota(capture):
        if capture.returncode != 0:
            return
        quota = quota_limit(capture.stdout)
        if quota is not None:
            reset = quota["reset"]
            detail = f" (resets {reset})" if reset else ""
            raise ValueError(f"Antigravity CLI quota limit reached{detail}.")

    def tmux(*args):
        command = ([sys.executable, str(_home() / "bin/lib/runtime_tmux_consumer.py")]
                   if args[0] in {"submit-input", "send-keys"} else ["tmux"])
        limit = 20 if args[0] == "submit-input" else 8
        return subprocess.run([*command, *args], capture_output=True, encoding="utf-8",
                              timeout=max(0.1, min(limit, deadline - time.monotonic())))

    def submit_input(path, *options):
        nonlocal retry_at
        try:
            result = tmux("submit-input", pane, str(path), *options)
        except subprocess.TimeoutExpired:
            # The next look at the pane decides whether our text is still there.
            result = subprocess.CompletedProcess(path, 4, "", "timed_out")
        reason = result.stderr.strip().rpartition("\n")[2] if result.returncode else "accepted"
        if not re.fullmatch(r"[A-Za-z_-]{1,64}", reason):
            reason = f"exit_{result.returncode}"
        if inputs[-1:] != [reason]:
            inputs.append(reason)
        # An Enter that was sent may still be waiting in a slow CLI.
        retry_at = time.monotonic() + (0 if reason in INPUT_NOT_ENTERED else INPUT_RETRY_DELAY)
        return result.returncode

    def may_retry():
        # Leave time for the helper to finish and for the CLI to answer.
        return retry_at <= time.monotonic() < deadline - INPUT_RETRY_MARGIN

    def same_pane():
        reply = tmux("display-message", "-p", "-t", pane, TMUX_FORMAT)
        return reply.returncode == 0 and reply.stdout.strip() == identity

    while process.poll() is None and time.monotonic() < deadline:
        if stage == "confirming":
            if receipt.is_file():
                return
            now = time.monotonic()
            if now >= next_confirm_capture:
                check_quota(tmux("capture-pane", "-p", "-t", pane))
                next_confirm_capture = now + 1.0
            if may_retry() and same_pane() and not receipt.is_file():
                # This presses Enter only if our exact text is still in the
                # editor. It never pastes the task a second time.
                submit_input(task_file, "--retry-pending")
            time.sleep(0.15)
            continue
        if not same_pane():
            raise ValueError("The Antigravity pane changed before its first task")
        capture = tmux("capture-pane", "-p", "-t", pane)
        capture_errors += int(capture.returncode != 0)
        check_quota(capture)
        rows = {row.strip() for row in capture.stdout.splitlines()}
        menu_visible = _mcp_menu(rows)
        if stage == "opening" and menu_visible:
            stage = "waiting"
        if stage == "waiting":
            waiting_on = servers - _ready_mcp_servers(rows)
            if menu_visible:
                if menu_after is None:
                    menu_after = round(time.monotonic() - started, 1)
                if "orrery-mail" not in waiting_on:
                    mail_state = "ready"
                elif any("orrery-mail" in row.split() for row in rows):
                    mail_state = "listed_without_ready_tools"
                else:
                    mail_state = "missing"
            if not waiting_on and same_pane():
                if tmux("send-keys", "-t", pane, "Escape").returncode:
                    raise ValueError("Antigravity's MCP manager could not be closed")
                stage = "submitting"
                if not resume:
                    continue  # Recheck the pane now; poll normally if the menu is still open.
        if stage == "opening" or stage == "waiting" and not menu_visible and may_retry():
            # A second attempt finds our /mcp still in the editor and only
            # presses Enter. submit-input checks the actual editor and refuses
            # while agy is restoring its UI or while an operator has a draft.
            result = submit_input(menu_file, *(("--prepare-agy-mcp",) if resume else ()))
            if result not in (0, 3, 4):
                raise ValueError("Antigravity's MCP manager could not be opened safely")
            # A native menu can be visible even when an older input helper
            # cannot confirm that Enter opened it.
            if result in (0, 4):
                stage = "waiting"
                if not resume:
                    continue  # The menu may already show all required tools.
        elif stage == "submitting" and not capture.returncode and not menu_visible:
            if resume:
                return
            result = submit_input(task_file)
            if result in (0, 4):
                if receipt.is_file():
                    return
                stage = "confirming"
            elif result != 3:
                raise ValueError("Antigravity did not confirm submission of its first task")
        time.sleep(0.15)
    tried = ",".join(inputs[-4:]) or "none"
    if stage == "waiting" and waiting_on:
        names = ", ".join(sorted(waiting_on))
        stop = "deadline" if process.poll() is None else "process_exit"
        elapsed = time.monotonic() - started
        raise ValueError(f"Antigravity MCP tools did not become ready ({names}). Check /mcp and try again. "
                         f"stop={stop} elapsed_s={elapsed:.1f} menu_after_s={menu_after} "
                         f"menu_visible={menu_visible} last_menu_mail={mail_state} "
                         f"capture_errors={capture_errors} input={tried}")
    if stage == "confirming":
        if receipt.is_file():
            return
        raise ValueError("Antigravity did not acknowledge its first task in PreInvocation. "
                         f"input={tried}")
    if resume:
        raise ValueError("Antigravity did not open its MCP manager after resuming. "
                         f"input={tried}")
    raise ValueError("Antigravity did not accept its first task. Check CLI sign-in and workspace trust. "
                     f"input={tried}")


def _run_first_task(argv, *, env, runtime, name, identity, servers, steer_settings=None):
    startup = _startup_path(runtime, name)
    state = {"tmux": identity, "first_task": True}
    child_resume._atomic_json(startup, state)
    try:
        with tempfile.TemporaryDirectory(prefix="agy-first-task-", dir=runtime.resolve()) as directory:
            folder = Path(directory)
            menu, task, receipt = (folder / filename for filename in ("menu", "task", "acknowledged"))
            trigger = "Begin the ORRERY task " + uuid.uuid4().hex[:12]
            menu.write_text("/mcp", encoding="utf-8")
            task.write_text(trigger, encoding="utf-8")
            child_resume._atomic_bytes(folder / "payload", argv[-1].encode("utf-8"))
            env = {**env, "AGENTSTACK_AGY_FIRST_TASK_DIR": directory,
                   "AGENTSTACK_AGY_FIRST_TASK_TRIGGER": trigger}
            process = subprocess.Popen(argv[:-2], env=env)
            try:
                _deliver_first_task(process, env["TMUX_PANE"], identity, task, menu, receipt, set(servers),
                                    time.monotonic() + FIRST_TASK_TIMEOUT)
            except BaseException:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                raise
        startup.unlink()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        message = str(error) if isinstance(error, ValueError) else "Antigravity's MCP startup check could not run"
        child_resume._atomic_json(startup, {**state, "error": message})
        raise ValueError(message) from error
    return _wait_for_agy(process, env, steer_settings)


def _run_managed_resume(argv, *, env, runtime, name, identity, servers, previous_history, steer_settings=None):
    startup = _startup_path(runtime, name)
    pane = env["TMUX_PANE"]
    state = {"tmux": identity, "conversation": argv[-1],
             "generation": child_resume.tools_change_generation()}
    child_resume._atomic_json(startup, state)
    process = None
    prepared = False
    mcp_ready = False
    try:
        try:
            subprocess.run(["tmux", "set-option", "-p", "-t", pane, MCP_PREPARING, "1"],
                           check=True, timeout=5)
            process = subprocess.Popen(argv, env=env)
            with tempfile.TemporaryDirectory(prefix="agy-resume-", dir=runtime.resolve()) as directory:
                menu = Path(directory) / "menu"
                menu.write_text("/mcp", encoding="utf-8")
                _deliver_first_task(process, pane, identity, None, menu, None, set(servers),
                                    time.monotonic() + STARTUP_TIMEOUT)
            _history()["confirm_resume"](runtime, name, env["AGENTSTACK_AGY_HISTORY_LAUNCH"],
                                         argv[-1], previous_history)
            prepared = True
        finally:
            try:
                subprocess.run(["tmux", "set-option", "-pu", "-t", pane, MCP_PREPARING],
                               check=True, timeout=5)
            except (OSError, subprocess.SubprocessError) as error:
                message = "Antigravity's MCP preparation flag could not be cleared"
                if prepared:
                    raise ValueError(message) from error
                print(message, file=sys.stderr)
        child_resume._atomic_json(startup, {**state, "ready": True})
        mcp_ready = True
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        if process is None:
            raise
        message = str(error) if isinstance(error, ValueError) else "Antigravity's MCP resume check could not run"
        child_resume._atomic_json(startup, {**state, "error": message})
        print(message, file=sys.stderr)
    finally:
        try:
            # Keep the original conversation open for manual inspection on failure.
            if process is not None:
                result = _wait_for_agy(process, env, steer_settings if mcp_ready else None)
        finally:
            startup.unlink(missing_ok=True)
    return result


@contextmanager
def _ego_shim(spec, runtime, *, standalone, managed_resume):
    if spec["tools"].get("browser_mode") != "ego" or not child_tools.ego_on_wsl():
        yield None
        return

    def terminate(signum, _frame):
        with suppress(OSError, child_tools.ToolsError):
            child_tools.discard_ego_shim(shim)
        signal.signal(signum, previous[signum])
        os.kill(os.getpid(), signum)

    shim = None
    previous = {signum: signal.getsignal(signum) for signum in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)}
    watched = {signum for signum, handler in previous.items() if handler != signal.SIG_IGN}
    # Publish the cleanup handlers before a pending signal can see a live shim.
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, watched)
    try:
        try:
            shim = child_tools.prepare_ego_shim(
                spec, runtime, provider=PROGRAM, sandbox=ego_sandbox(standalone),
                standalone=standalone, managed_resume=managed_resume)
            for signum in watched:
                signal.signal(signum, terminate)
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)
        yield shim
    finally:
        mask = signal.pthread_sigmask(signal.SIG_BLOCK, watched)
        try:
            with suppress(OSError, child_tools.ToolsError):
                child_tools.discard_ego_shim(shim)
        finally:
            for signum in watched:
                signal.signal(signum, previous[signum])
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)


def run(runtime, name, task_file=None, conversation=None, *, full_access=False):
    path, token, _child_home, _mcp, _lock = child_resume._paths(runtime, name)
    state = child_resume._load_state(path)
    project = os.environ["AGENTSTACK_PROJECT_KEY"]
    child_resume._validate_identity(state, agent_name=name, project_key=project, program=PROGRAM)
    child_resume._check_tools_change(state, path)
    canonical = child_resume._read_private(token, "canonical credential", child_resume.MAX_TOKEN_BYTES)
    if canonical.decode().strip() != state["registration_token"]:
        raise ValueError("Antigravity child identity changed")
    plan = state["gemini_launch"]
    cwd = validate_plan(plan, refresh_hooks=True)
    observation = subprocess.check_output(
        ["tmux", "display-message", "-p", "-t", os.environ["TMUX_PANE"], f"{TMUX_FORMAT}\t{TMUX_PANE_OWNER_FORMAT}"],
        # A C-locale client gets the TAB back as "_".
        text=True, timeout=5, env={**os.environ, "LC_ALL": "C.UTF-8"}).strip()
    identity, _, pane_owner = observation.partition("\t")
    if identity.split("|", 1)[0] != name:
        raise ValueError("Antigravity child is in a different tmux session")

    prompt = None
    if task_file:
        event = json.loads(child_resume._read_private(task_file, "first task", 1024 * 1024))
        prompt = event["message"]["content"]
        task_file.unlink()
    if conversation is not None:
        if not re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", conversation):
            raise ValueError("The saved Antigravity conversation ID is invalid")
        if not state.get("resume_in_progress_at"):
            raise ValueError("Antigravity resume was not prepared")
        # Never trust a CLI override on resume. Recover only the original status receipt.
        full_access = child_resume.full_access_bound(runtime, state, conversation)

    env = dict(child_tools.ego_launch_environment(os.environ, keep_interop=True),
               AGENT_NAME=name, AGENTSTACK_RESERVED_IDENTITY="1",
               AGENTSTACK_GEMINI_TMUX_IDENTITY=identity, AGENTSTACK_GEMINI_TMUX_PANE_OWNER=pane_owner,
               AGENTSTACK_GEMINI_DECODE_MODE="managed")
    env.pop("AGENTSTACK_GEMINI_STEER_READY", None)
    env.pop("AGENTSTACK_ACCESS_GENERATION", None)
    if full_access and not conversation and state.get("full_access"):
        env["AGENTSTACK_ACCESS_GENERATION"] = state["full_access"]["generation"]
    _withdraw_steer_proof(env)
    parent = launch_parent(state)
    if parent:
        env["PARENT_AGENT"] = parent
        env.pop("AGENTSTACK_PROXY_STANDALONE", None)
    else:
        env.pop("PARENT_AGENT", None)
        env.pop("AGENTSTACK_PROXY_PARENT_AGENT", None)
        if plan.get("standalone") is True:
            env["AGENTSTACK_PROXY_STANDALONE"] = "1"
        else:
            env.pop("AGENTSTACK_PROXY_STANDALONE", None)
    private_config = uses_launch_config(plan)
    if conversation and not private_config:
        excludes = runtime / f"gemini-git-excludes-{name}"
        child_resume._atomic_bytes(excludes, (f".agents/mcp_config.json\n.agents/hooks.json\n{TOOL_REFUSAL_RULE}\n").encode())
        count = env.get("GIT_CONFIG_COUNT", "0")
        index = int(count) if count.isdecimal() else 0
        env[f"GIT_CONFIG_KEY_{index}"] = "core.excludesFile"
        env[f"GIT_CONFIG_VALUE_{index}"] = str(excludes)
        env["GIT_CONFIG_COUNT"] = str(index + 1)

    os.chdir(cwd)
    status_path = _status_path(runtime, name)
    status_path.unlink(missing_ok=True)
    config_dir = workspace_mcp = written_mcp = mcp = None
    ego_cleanup = ExitStack()
    try:
        if not private_config:
            write_tool_refusal_rule(cwd)
        changed = permission_selection(runtime, state, conversation) if conversation else None
        spec = changed["selection"] if changed else _tool_selection(plan)
        standalone = plan.get("standalone") is True
        ego_shim = ego_cleanup.enter_context(_ego_shim(
            spec, runtime, standalone=standalone, managed_resume=conversation is not None))
        env = child_tools.ego_launch_environment(env, ego_shim,
                                                keep_interop=child_tools.needs_windows_interop(spec))
        screen_mode = "off"
        if conversation and not private_config:
            if changed:
                workspace_mcp = _workspace_mcp_snapshot(runtime, state, cwd)
            else:
                # Older delegated sessions may use project-owned MCP files.
                # Only rebuild a configuration whose managed origin is verified.
                with suppress(OSError, ValueError):
                    workspace_mcp = _workspace_mcp_snapshot(runtime, state, cwd)
        if private_config or conversation is None or changed or workspace_mcp:
            mcp_path = (workspace_mcp[0] if workspace_mcp else
                        None if private_config else _delegated_mcp_path(cwd))
            change_screen = changed and changed.get("computer_use_changed") and child_resume.tools_change_generation()
            generation = uuid.uuid4().hex
            mcp, screen_mode = child_tools.agy_launch_config(
                _mail_server()["command"], spec, runtime=str(runtime), project=project, child=name,
                mail_env=os.environ.get("AGENTSTACK_MAIL_ENV", str(_home() / "mail" / ".env")),
                generation=generation, cwd=cwd if private_config else None,
                resume_from=(plan.get("screen_generation") or "") if conversation and not change_screen else None,
            )
            _eager_managed_servers(mcp, spec, screen_mode, standalone=standalone)
            if private_config:
                directory = path.with_suffix(".agy-config")
                _configure_launch_directory(directory, plan, mcp,
                                            allow_leftover_dir=conversation is not None)
                config_dir = directory
            else:
                child_resume._atomic_json(mcp_path, mcp)
                written_mcp = mcp_path.read_bytes()
                snapshots = [workspace_mcp[1], written_mcp] if workspace_mcp else [written_mcp]
                plan = {**plan, "workspace_mcp_hashes": [hashlib.sha256(raw).hexdigest() for raw in snapshots]}
            plan = {**plan, "screen_generation": generation if screen_mode is not None else None,
                    "screen_launch_mode": screen_mode or "off", "screen_tmux": identity}
        if screen_mode is not None or conversation or written_mcp:
            child_resume.prepare_active_state(runtime, name, project_key=project, program=PROGRAM,
                                              gemini_launch=plan)
        previous_history = None
        if conversation and mcp is not None:
            registration = dict(agent_id=state["agent_id"], project_key=project, program=PROGRAM)
            previous_history = _history()["binding"](runtime, name, registration)
            if previous_history.get("history_session_id") != conversation:
                raise ValueError("Antigravity's saved conversation changed before resume")
        env["AGENTSTACK_AGY_HISTORY_LAUNCH"] = subprocess.check_output(
            [sys.executable, str(history_helper()), "prepare", str(state["agent_id"]), identity],
            env=env, text=True, timeout=5).strip()
        if _instance_active():
            env["AGENTSTACK_GEMINI_LAUNCH_HOOK"] = "1"
        env["AGENTSTACK_AGY_STEER_LAUNCH"] = "1"
        steer_settings = _steer_settings(Path.home(), env)
        with (tempfile.TemporaryDirectory(prefix="agy-steer-", dir=runtime.resolve())
              if steer_settings else nullcontext()) as observation_dir:
            if observation_dir:
                env["AGENTSTACK_GEMINI_STEER_READY"] = str(Path(observation_dir) / "ready")
            argv = command(plan, cwd, prompt=prompt, conversation=conversation, config_dir=config_dir,
                           screen_mode=screen_mode, parent=parent, selection=spec, full_access=full_access,
                           steer_mode=steer_settings[2] if steer_settings else None)
            if prompt is not None:
                return _run_first_task(argv, env=env, runtime=runtime, name=name, identity=identity,
                                       servers=mcp["mcpServers"], steer_settings=steer_settings)
            if previous_history is not None:
                return _run_managed_resume(argv, env=env, runtime=runtime, name=name, identity=identity,
                                           servers=mcp["mcpServers"], previous_history=previous_history,
                                           steer_settings=steer_settings)
            if steer_settings:
                with subprocess.Popen(argv, env=env) as process:
                    return _wait_for_agy(process, env, steer_settings)
            return subprocess.run(argv, env=env).returncode
    finally:
        _withdraw_steer_proof(env)
        try:
            if workspace_mcp and written_mcp is not None:
                mcp_path, previous = workspace_mcp
                if not mcp_path.is_symlink() and mcp_path.is_file() and mcp_path.read_bytes() == written_mcp:
                    child_resume._atomic_bytes(mcp_path, previous)
        finally:
            if config_dir is not None:
                shutil.rmtree(config_dir, ignore_errors=True)
            ego_cleanup.close()
            env = child_tools.ego_launch_environment(env)
            status_path.unlink(missing_ok=True)
            if private_config and config_dir is None:
                env["AGENTSTACK_PRESERVE_AGY_CONFIG"] = "1"
            subprocess.run(["/bin/bash", str(_home() / "hooks" / "cleanup-child-agent.sh"), name],
                           env=env, check=False)


def _status_context(window):
    if not isinstance(window, dict):
        return {}
    size = window.get("context_window_size")
    if type(size) is not int or size <= 0:
        return {}
    context = {"ctx_window_tokens": size}
    used = window.get("used_percentage")
    if isinstance(window.get("current_usage"), dict) and type(used) in (int, float) and 0 <= used <= 100:
        context["ctx_used"] = int(used + 0.5)
    return context


def _idle_screen(env, footer):
    """Bind idle to a single visible task list. Never persist the transcript."""
    target = _steer_pane(env)
    if not target:
        return None
    pane = env["TMUX_PANE"]
    stamp = ["display-message", "-p", "-t", pane,
             TMUX_FORMAT + "|" + TMUX_PANE_OWNER_FORMAT
             + "|#{pane_width}|#{pane_height}|#{cursor_y}|#{cursor_x}|#{pane_in_mode}|#{pane_dead}"]
    try:
        result = subprocess.run([*target[:4], *stamp, ";", "capture-pane", "-e", "-p", "-t", pane,
                                 ";", *stamp], capture_output=True, text=True, timeout=.3)
        first, *rows, last = result.stdout.splitlines()
        launch, width, height, cursor, column, mode, dead = first.rsplit("|", 6)
        y = int(cursor)
        if (result.returncode or first != last or len(rows) != int(height) or not 0 < y < len(rows)
                or (column, mode, dead) != ("2", "0", "0")
                or launch != env["AGENTSTACK_GEMINI_TMUX_IDENTITY"] + "|" + env["AGENTSTACK_GEMINI_TMUX_PANE_OWNER"]):
            return None
        plain = [re.sub(r"\x1b\[[0-9;:]*m", "", line) for line in rows]
        tail = [line.strip() for line in plain[y+1:] if line.strip()]
        if (plain[y] not in (">", "> ") or len(tail) < 4 or tail[-1] != footer
                or not all(re.fullmatch(r"[─━]{8,}", line) for line in (plain[y-1].strip(), tail[0], tail[-2]))
                or not all(re.fullmatch(r"● \[(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d\] \S.* running", line)
                           for line in tail[1:-2])):
            return None
        rows[y] = ">"
        return hashlib.sha256("\n".join([width, cursor, *rows]).encode()).hexdigest()
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def status(runtime, name, payload):
    if not os.environ.get("AGENTSTACK_AGY_HISTORY_LAUNCH"):
        return
    model = payload.get("model") or {}
    label = model.get("display_name") or model.get("id") or ""
    effort = model.get("effort") or ""
    mode = payload.get("cycle_mode") or ""
    details = [value for value in (mode, label, effort)
               if isinstance(value, str) and value and all(c.isprintable() for c in value)]
    identity = os.environ["AGENTSTACK_GEMINI_TMUX_IDENTITY"]
    old = read_status(runtime, name, identity)
    pending = payload.get("tool_confirmation_pending") is True
    activity = "ask" if pending else ACTIVITY.get(payload.get("agent_state"))
    owner = os.environ.get("AGENTSTACK_GEMINI_TMUX_PANE_OWNER")
    queued = payload.get("pending_input_count", 0)
    idle = (owner and activity == "wait" and type(queued) is int and queued == 0
            and payload.get("tool_confirmation_pending", False) is False)
    if not idle and old.get("idle_screen"):
        old.pop("idle_screen")
        child_resume._atomic_json(_status_path(runtime, name), old)
    _observe_steer_status(os.environ, payload)
    record = {"tmux": identity,
              "activity": activity,
              "tool_confirmation_pending": pending,
              "model_id": str(model.get("id") or "")[:128], "effort": str(effort)[:20],
              "conversation": old.get("conversation"),
              "conversation_source": old.get("conversation_source"),
              "conversation_transcript": old.get("conversation_transcript"),
              **_status_context(payload.get("context_window"))}
    sid = payload.get("conversation_id") or payload.get("session_id")
    if idle:
        # Sample before the history helper can block. An unchanged callback
        # must not bless a new screen while a turn is starting.
        record.update(pane_owner=owner, idle_footer=" · ".join(details))
        if isinstance(sid, str) and CONVERSATION_UUID.fullmatch(sid):
            record["idle_conversation"] = hashlib.sha256(sid.encode()).hexdigest()
        unchanged = record == {k: v for k, v in old.items() if k not in ("idle_screen", "idle_miss")}
        proof, miss = old.get("idle_screen"), old.get("idle_miss")
        if unchanged and isinstance(proof, str) and re.fullmatch("[0-9a-f]{64}", proof):
            record["idle_screen"] = proof
        elif unchanged and type(miss) is float and 0 <= time.monotonic() - miss < 1:
            record["idle_miss"] = miss
        else:
            # The callback can precede the footer redraw. Retry only on a later idle callback.
            proof = _idle_screen(os.environ, record["idle_footer"])
            if proof:
                record["idle_screen"] = proof
            else:
                record["idle_miss"] = time.monotonic()
    transcript = payload.get("transcript_path")
    transcript = transcript if isinstance(transcript, str) else ""
    workspace = payload.get("workspace")
    workspace = workspace if isinstance(workspace, dict) else {}
    workspace_paths = []
    for value in (payload.get("cwd"), workspace.get("current_dir"), workspace.get("project_dir")):
        if not isinstance(value, str) or not value:
            continue
        candidates = [value]
        try:
            expanded = str(Path(value).expanduser())
            candidates.append(expanded)
            candidates.append(str(Path(expanded).resolve()))
        except OSError:
            pass
        for candidate in candidates:
            if candidate not in workspace_paths:
                workspace_paths.append(candidate)
    if isinstance(sid, str) and sid and CONVERSATION_UUID.fullmatch(sid):
        if transcript:
            try:
                path = Path(transcript).expanduser()
                transcript_ready = path.is_file()
                if (not transcript_ready
                        and path.name in ("transcript.jsonl", "transcript_full.jsonl")
                        and len(path.parent.parts) >= 6
                        and path.parent.parts[-6:] == (
                            ".gemini", "antigravity", "brain", sid, ".system_generated", "logs"
                        )):
                    # agy 1.5.21 statusLine reports .gemini/antigravity/brain/<sid>/...
                    # while writing transcripts under .gemini/antigravity-cli/brain/<sid>/...
                    cli_dir = (path.parents[5] / "antigravity-cli" / "brain" / sid
                               / ".system_generated" / "logs")
                    transcript_ready = any(
                        (cli_dir / fname).is_file()
                        for fname in ("transcript_full.jsonl", "transcript.jsonl")
                    )
            except OSError:
                transcript_ready = False
        else:
            # agy 1.5.21 may also omit transcript_path from StatusLineData; the
            # authoritative helper probes the two official files itself.
            transcript_ready = True
        if (transcript_ready
                and (sid != old.get("conversation")
                     or old.get("conversation_source") != "status"
                     or (transcript and transcript != old.get("conversation_transcript")))):
            # The top-level statusLine is authoritative for the active conversation.
            # A resumed conversation can paint its status before it invokes the model;
            # the Reader validates the same native ID, path, workspace and launch nonce.
            binding = {"conversationId": sid, "workspacePaths": workspace_paths}
            if transcript:
                binding["transcriptPath"] = transcript
            try:
                saved = subprocess.run([sys.executable, str(history_helper()), "status"],
                               input=json.dumps(binding), text=True, stdout=subprocess.DEVNULL,
                               timeout=2, check=False)
            except (OSError, subprocess.SubprocessError):
                saved = None
            if saved is not None and saved.returncode == 0:
                record["conversation"] = sid
                record["conversation_source"] = "status"
                generation = os.environ.get("AGENTSTACK_ACCESS_GENERATION", "")
                if re.fullmatch(r"[0-9a-f]{32}", generation):
                    proof = runtime / "child-agents" / f"full-access-{generation}.sid"
                    try:
                        with os.fdopen(os.open(proof, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as out:
                            out.write(sid.encode())
                    except OSError:
                        pass
                record["conversation_transcript"] = (
                    transcript if transcript
                    else old.get("conversation_transcript") if sid == old.get("conversation")
                    else None
                )
    if record != old and (not idle or read_status(runtime, name, identity) == old):
        child_resume._atomic_json(_status_path(runtime, name), record)
    print(" · ".join(details))


def _workspace_protected_roots(cwd, runtime, *, external):
    install = Path(os.environ.get("AGENTSTACK_HOME") or _home()).resolve()
    if external:
        return runtime.resolve(), install
    worktrees = Path(os.environ.get("AGENTSTACK_WORKTREE_ROOT") or install / "worktrees").resolve()
    # An explicitly selected managed worktree can live under the installation.
    if cwd != worktrees and cwd.is_relative_to(worktrees) and not install.is_relative_to(worktrees):
        return (runtime.resolve(),)
    return runtime.resolve(), install


def _protected_ancestor(path, roots):
    # A case-insensitive volume may preserve the caller's spelling in resolve().
    # Missing descendants still inherit the identity of an existing directory.
    identities = []
    for root in roots:
        try:
            identities.append(root.stat())
        except FileNotFoundError:
            continue
    for ancestor in (path, *path.parents):
        try:
            metadata = ancestor.stat()
        except FileNotFoundError:
            continue
        if any(os.path.samestat(metadata, identity) for identity in identities):
            return True
    return False


def _own_scratch(path, conversation):
    """True inside the temporary folder Antigravity gives this conversation.

    Only the brain folder is followed through links: a linked conversation or
    scratch folder resolves elsewhere and stays outside.
    """
    if not isinstance(conversation, str) or not CONVERSATION_UUID.fullmatch(conversation):
        return False
    brain = (Path.home() / ".gemini/antigravity-cli/brain").resolve()
    return brain / conversation / "scratch" in path.parents


def _instance_active():
    install = Path(os.environ.get("AGENTSTACK_HOME") or _home())
    if not os.path.lexists(install / "connections/local.json"):
        return False
    read_scope = _load_code(str(_home() / "bin/lib/instance_scope.py"), runpy.run_path)["read_scope"]
    return read_scope(install) is not None


def _managed_hook_is_loaded(runtime, name, cwd):
    nonce = os.environ.get("AGENTSTACK_AGY_HISTORY_LAUNCH")
    if os.environ.get("AGENTSTACK_GEMINI_LAUNCH_HOOK") != "1" or not nonce or not name:
        return False
    history = _history()
    try:
        launch = history["_read"](history["_index"](runtime, name))
        state_path = child_resume._paths(runtime, name)[0]
        state = child_resume._load_state(state_path)
        child_resume._validate_identity(state, agent_name=name, agent_id=launch["agent_id"],
                                        project_key=launch["project_key"], program=PROGRAM)
        if (launch["launch_id"] != nonce or launch["agent_name"] != name
                or Path(launch["workspace"]) != cwd):
            return False
        plan = state["gemini_launch"]
        if validate_plan(plan) != cwd:
            return False
        config_dir = state_path.with_suffix(".agy-config") if uses_launch_config(plan) else cwd
        groups = history["_read"](_guard_config(config_dir))
        expected = (
            _guard_events(plan["python"], post=True),
            _guard_events(plan["python"], post=True, pre_timeout=PREVIOUS_PRE_TOOL_TIMEOUT),
        )
        return any(re.fullmatch(r"orrery-child(?:-[a-f0-9]{32})?", group) and events in expected
                   for group, events in groups.items())
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _guard_uses_this_install(entry):
    """An older managed command from this install may be upgraded in place."""
    if not isinstance(entry, dict):
        return False
    own = Path(__file__).resolve()
    for matchers in entry.values():
        if not isinstance(matchers, list):
            continue
        for matcher in matchers:
            if not isinstance(matcher, dict):
                continue
            for hook in matcher.get("hooks", ()):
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


def configure_user_hooks(path, mode):
    if mode == "install" and not _instance_active():
        return
    history = _history()
    key = "orrery-user-guard"
    expected = _guard_events(sys.executable, user=True, post=True)
    try:
        data = history["_read"](path)
    except FileNotFoundError:
        data = {}
    if mode == "install" and key in data and data[key] != expected:
        if not _guard_uses_this_install(data[key]):
            raise ValueError("existing ORRERY user guard differs from the managed declaration")
    if mode == "install" and data.get(key) != expected:
        path.parent.mkdir(parents=True, exist_ok=True)
        data[key] = expected
        child_resume._atomic_json(path, data)
    elif mode == "uninstall" and key in data and _guard_uses_this_install(data[key]):
        del data[key]
        child_resume._atomic_json(path, data)


def _user_instruction_source():
    install = Path(os.environ.get("AGENTSTACK_HOME") or _home())
    renderer = runpy.run_path(str(_home() / "bin/lib/instruction_blocks.py"))
    shared = (_home() / "codex/AGENTS.md").read_bytes()
    return install, renderer, shared


def user_instructions_block():
    """The same managed instructions that Claude and Codex receive.

    Antigravity reads ~/.gemini/config/AGENTS.md for every session, including
    children, so this global file is the single delivery channel; no second
    copy is written into a child workspace.
    """
    install, renderer, shared = _user_instruction_source()
    instance = _instance_active()
    project = "" if instance else os.environ.get("AGENTSTACK_PROJECT_KEY", "")
    return renderer, renderer["render"]("gemini", shared, str(install), project, instance=instance)


def _user_instruction_alternatives():
    """Blocks this installer wrote before, so a scope switch or template update can be replaced."""
    install, renderer, shared = _user_instruction_source()
    projects = {os.environ.get("AGENTSTACK_PROJECT_KEY", ""),
                os.environ.get("AGENTSTACK_LEGACY_PROJECT_KEY", "")}
    sources = {shared, *renderer["previous_sticker_templates"](shared)}
    try:
        catalog = json.loads((_home() / "bin/lib/instruction_templates.json").read_bytes())
    except (OSError, ValueError):
        catalog = []
    for item in catalog:
        if item.get("provider") == "codex" and isinstance(item.get("template"), str):
            sources.add(item["template"].encode())
    blocks = set()
    sources |= {renderer[before](source) for source in sources
                for before in ("before_task_titles", "before_acknowledge_rule", "before_find_guidance")}
    for template in sources:
        for instance in (False, True):
            for project in projects:
                try:
                    block = renderer["render"]("gemini", template, str(install),
                                               "" if instance else project, instance=instance)
                    blocks.add(block)
                    if instance:
                        blocks.add(block.replace(
                            f'"{install}/bin/agentstack-protected-roots" status --json --check-path "<file>"'.encode(),
                            b'agentstack-protected-roots status --json --check-path <file>'))
                except Exception:
                    continue
    return blocks


def user_instructions_state(path):
    renderer, block = user_instructions_block()
    try:
        _, original = renderer["snapshot"](path)
    except FileNotFoundError:
        return "missing"
    except Exception:
        return "differs"
    data = original or b""
    try:
        span = renderer["parse"](data)
    except Exception:
        return "differs"
    if not span:
        return "missing"
    if span[2] != "gemini":
        return "differs"
    return "current" if data[span[0]:span[1]] == block else "differs"


def check_user_instructions(path):
    try:
        state = user_instructions_state(path)
    except Exception as exc:
        print(f"warn: Gemini AGENTS.md managed block could not be checked: {exc}")
        return 1
    if state == "current":
        print(f"ok: Gemini AGENTS.md managed block in {path}; matches the installed template")
        return 0
    if state == "missing":
        print(f"warn: Gemini AGENTS.md managed block not found in {path}; add it with: "
              f"AGENTSTACK_HOME={shlex.quote(str(_home()))} "
              f"{(Path(__file__).resolve().parents[1] / 'bin/agentstack-gemini-setup').as_posix()}")
    else:
        print(f"warn: Gemini AGENTS.md managed block in {path} differs from the installed template; "
              "update it with the same agentstack-gemini-setup command")
    return 1


def _write_user_instructions_atomic(renderer, install, entry, original, updated):
    target = Path(entry["resolved_path"])
    entry["before_sha256"] = renderer["sha"](original) if original is not None else None
    backup = None
    if original is not None and renderer["_drvfs_metadata"](target, target.lstat()) is not None:
        parent = install / "runtime/instruction-backups"
        renderer["private_dir"](parent)
        with tempfile.NamedTemporaryFile(dir=parent, prefix="agy-", delete=False) as saved:
            saved.write(original)
            saved.flush()
            os.fsync(saved.fileno())
            backup = saved.name
    renderer["atomic"](target, updated, entry=entry, backup=backup)


def configure_user_instructions(path, mode):
    if mode == "uninstall" and not path.is_file():
        return
    install = Path(os.environ.get("AGENTSTACK_HOME") or _home())
    renderer, block = user_instructions_block()
    entry, original = renderer["snapshot"](path)
    original_bytes = original or b""
    span = renderer["parse"](original_bytes)
    if mode == "uninstall" and (not span or span[2] != "gemini"):
        return
    if span and original_bytes[span[0]:span[1]] != block:
        if original_bytes[span[0]:span[1]] not in _user_instruction_alternatives():
            raise ValueError("existing Antigravity instruction block differs from the managed declaration")
    if mode == "install":
        updated = renderer["replace_block"](original_bytes, block)
    elif span:
        updated = original_bytes[:span[0]] + original_bytes[span[1]:]
    else:
        return
    if updated == original_bytes:
        return
    _write_user_instructions_atomic(renderer, install, entry, original, updated)


def _hook_document(event, cwd, mode, inputs, *, reservation_target=None):
    document = {"tool_name": mode, "tool_input": inputs, "cwd": str(cwd),
                "session_id": event.get("conversationId", "")}
    if reservation_target is not None:
        document.update(reservation_target=reservation_target, error=event.get("error"),
                        tool_use_id=str(event.get("stepIdx", "")))
    return json.dumps(document)


def _run_guard_hooks(checks, payload, cwd, *, overwrite=None):
    for hook in checks:
        interpreter = sys.executable if hook.endswith(".py") else "/bin/bash"
        try:
            result = subprocess.run([interpreter, str(_home() / "hooks" / hook)],
                                    input=payload, text=True, capture_output=True,
                                    cwd=cwd, timeout=GUARD_HOOK_TIMEOUT)
        except subprocess.TimeoutExpired:
            return {"decision": "deny", "reason": f"ORRERY hook timed out ({hook})"}
        if result.returncode:
            reason = getattr(result, "stderr", "").strip()
            if hook == "deny-llm-key-read.py" and reason.startswith((
                    "MACOS_CONSENT_DENIED:", "TMUX_KILL_SERVER_DENIED:")):
                return {"decision": "deny", "reason": reason}
            return {"decision": "deny", "reason": f"ORRERY blocked this action ({hook})"}
    return {"decision": "allow", **({"overwrite": overwrite} if overwrite else {})}


def user_guard(event, cwd, *, post=False):
    tool = event["toolCall"]
    if tool["name"] not in WRITE_TOOLS or (post and event.get("error") not in (None, "", False)):
        return {"decision": "allow"}
    mode, path_key = WRITE_TOOLS[tool["name"]]
    target = tool["args"][path_key]
    payload = _hook_document(event, cwd, mode, {"file_path": target}, reservation_target=target)
    hook = "release-file-reservation.sh" if post else "check-file-reservation.sh"
    return _run_guard_hooks([hook], payload, cwd)


def guard(event, cwd, *, runtime, instance=False, standalone=False, worktree=True, post=False, parented=True):
    tool = event["toolCall"]
    name, args = tool["name"], tool["args"]
    inputs = {}
    overwrite = None
    reservation_target = None
    shared = not standalone and worktree is False and not _terminal_sandbox(False)

    def blocked_location(path, *, edit=False, scratch=False):
        inside = path.is_relative_to(cwd)
        external = (shared or scratch) and not inside
        if not inside and not (standalone or shared or scratch):
            return True
        roots = _workspace_protected_roots(cwd, runtime, external=external)
        if any(path.is_relative_to(root) for root in roots):
            return True
        if external and _protected_ancestor(path, roots):
            return True
        parts = path.relative_to(cwd).parts if inside else path.parts
        if (edit or external) and any(part.casefold() == ".git" for part in parts):
            return True
        if edit and external:
            folded = Path(str(path).casefold())
            return any(folded.match(pattern) for pattern in (
                ".agents/hooks.json", ".agents/mcp_config.json", str(TOOL_REFUSAL_RULE)))
        return False

    if post and (name not in WRITE_TOOLS or event.get("error") not in (None, "", False)):
        return {"decision": "allow"}
    if name in WRITE_TOOLS:
        mode, path_key = WRITE_TOOLS[name]
        target = (cwd / Path(args[path_key])).resolve()
        # A parented child in a worktree may also keep temporary files where Antigravity tells it to.
        scratch = (parented and worktree is not False and not args.get("ArtifactMetadata")
                   and _own_scratch(target, event.get("conversationId")))
        if not post and (args.get("IsArtifact") or (instance and args.get("ArtifactMetadata"))
                or blocked_location(target, edit=True, scratch=scratch)
                or target == (cwd / TOOL_REFUSAL_RULE).resolve()
                or target in {(cwd / ".agents" / filename).resolve()
                              for filename in ("hooks.json", "mcp_config.json")}):
            reason = "Edit files only in the child worktree"
            if worktree is not False and not target.is_relative_to(cwd) and not (standalone or shared):
                reason += ". To edit this folder, ask your parent to relaunch you with worktree: false."
            return {"decision": "deny", "reason": reason}
        inputs["file_path"] = str(target)
        if instance:
            reservation_target = args[path_key]
    elif name == "run_command":
        workdir = (cwd / Path(args.get("Cwd") or cwd)).resolve()
        if blocked_location(workdir):
            reason = "Run the command inside the child worktree"
            if worktree is not False and not workdir.is_relative_to(cwd) and not (standalone or shared):
                reason += ". To work in this folder, ask your parent to relaunch you with worktree: false."
            return {"decision": "deny", "reason": reason}
        if args.get("BypassSandbox") and os.environ.get("AGENTSTACK_CHILD_SANDBOX") == "on":
            return {"decision": "deny", "reason": "Use a sandboxed command inside the child worktree"}
        inputs["command"] = args["CommandLine"]
        cwd = workdir
        overwrite = {"Cwd": str(cwd)}
        mode = "Bash"
    elif name in READ_TOOLS:
        mode = "Read"
        inputs["file_path"] = str((cwd / Path(args[READ_TOOLS[name]])).resolve())
    else:
        return {"decision": "deny", "reason": "ORRERY could not identify the tool"}
    payload = _hook_document(event, cwd, mode, inputs, reservation_target=reservation_target)
    checks = ["deny-llm-key-read.py"]
    if mode != "Read":
        checks.append("check-agent-registered.sh")
    if name in WRITE_TOOLS:
        checks.append("check-file-reservation.sh")
    if post:
        checks = ["release-file-reservation.sh"]
    return _run_guard_hooks(checks, payload, cwd, overwrite=overwrite)


def main():
    parser = argparse.ArgumentParser()
    actions = parser.add_subparsers(dest="action", required=True)
    setup = actions.add_parser("prepare")
    setup.add_argument("source", type=Path)
    setup.add_argument("cwd", type=Path)
    setup.add_argument("binary")
    setup.add_argument("model")
    setup.add_argument("effort")
    setup.add_argument("--standalone", action="store_true")
    setup.add_argument("--full-access", action="store_true")
    setup.add_argument("--no-worktree", action="store_true")
    setup.add_argument("--tools", action="append", default=[])
    launch = actions.add_parser("run")
    launch.add_argument("--full-access", action="store_true")
    group = launch.add_mutually_exclusive_group(required=True)
    group.add_argument("--task-file", type=Path)
    group.add_argument("--conversation")
    actions.add_parser("status")
    actions.add_parser("guard")
    actions.add_parser("user-guard")
    post = actions.add_parser("post-guard")
    post.add_argument("--user", action="store_true")
    for name in ("configure-user-hooks", "configure-user-instructions",
                 "configure-user-hooks-only"):
        user_hooks = actions.add_parser(name)
        user_hooks.add_argument("mode", choices=("install", "uninstall"))
        user_hooks.add_argument("path", type=Path)
    actions.add_parser("print-user-instructions")
    check_instructions = actions.add_parser("check-user-instructions")
    check_instructions.add_argument("path", type=Path)
    headless = actions.add_parser("exec-headless")
    headless.add_argument("binary")
    headless.add_argument("arguments", nargs=argparse.REMAINDER)
    top = actions.add_parser("top-level")
    top.add_argument("--binary", required=True)
    top.add_argument("--cwd", type=Path, required=True)
    top.add_argument("--model", default="")
    top.add_argument("--effort", default="")
    consent = actions.add_parser("consent-hook")
    consent.add_argument("cwd", type=Path)
    rule = actions.add_parser("tool-refusal-rule")
    rule.add_argument("cwd", type=Path)
    for action in ("ready", "wake-ready"):
        ready = actions.add_parser(action)
        ready.add_argument("name")
        ready.add_argument("identity")
        ready.add_argument("--wait", type=float, default=0)
    args = parser.parse_args()
    if args.action in ("configure-user-hooks", "configure-user-instructions",
                       "configure-user-hooks-only"):
        path = args.path.expanduser().absolute()
        try:
            if args.action != "configure-user-hooks-only":
                configure_user_instructions(path.with_name("AGENTS.md"), args.mode)
            if args.action != "configure-user-instructions":
                configure_user_hooks(path, args.mode)
        except Exception as exc:
            print(f"agentstack-gemini-setup: {exc}", file=sys.stderr)
            return 2
        return 0
    if args.action == "print-user-instructions":
        sys.stdout.buffer.write(user_instructions_block()[1])
        return 0
    if args.action == "check-user-instructions":
        return check_user_instructions(args.path.expanduser().absolute())
    if args.action == "consent-hook":
        write_headless_consent_hook(args.cwd.resolve(strict=True))
        return 0
    if args.action == "tool-refusal-rule":
        write_tool_refusal_rule(args.cwd.resolve(strict=True))
        return 0
    if args.action == "top-level":
        print(shlex.join(top_level_argv(args.binary, args.cwd, args.model, args.effort)))
        return 0
    if args.action == "exec-headless":
        sandbox = os.environ.get("AGENTSTACK_CHILD_SANDBOX") == "on"
        settings = json.dumps(terminal_settings(Path.home(), sandbox), separators=(",", ":"))
        env = child_tools.ego_launch_environment(os.environ)
        os.execvpe(args.binary, [args.binary, *terminal_mode(sandbox), "--settings", settings, *args.arguments], env)
    runtime = Path(os.environ.get("AGENTSTACK_RUNTIME_DIR") or _home() / "runtime")
    if args.action in {"ready", "wake-ready"}:
        deadline = time.monotonic() + args.wait
        while (answer := _ready_status(runtime, args)) in (1, 3) and time.monotonic() < deadline:
            time.sleep(0.1)
        return answer
    name = os.environ.get("AGENT_NAME")
    if args.action == "prepare":
        generation = prepare(runtime, name, os.environ["AGENTSTACK_PROJECT_KEY"], os.environ.get("PARENT_AGENT", ""),
                source=args.source, cwd=args.cwd, binary=args.binary, model=args.model, effort=args.effort,
                standalone=args.standalone, worktree=not args.no_worktree, tools=args.tools, full_access=args.full_access)
        print(generation)
    elif args.action == "run":
        return run(runtime, name, args.task_file, args.conversation, full_access=args.full_access)
    elif args.action == "status":
        try:
            payload = json.loads(sys.stdin.buffer.read(256 * 1024))
            if not isinstance(payload, dict):
                raise ValueError("Invalid Antigravity status payload")
        except (ValueError, OSError):
            if os.environ.get("AGENTSTACK_AGY_HISTORY_LAUNCH"):
                _observe_steer_status(os.environ, {})
            return 1
        status(runtime, name, payload)
    else:
        try:
            post = args.action == "post-guard"
            user = args.action == "user-guard" or (post and args.user)
            active = _instance_active()
            if (user or post) and not active:
                print(json.dumps({"decision": "allow"}))
                return 0
            event = json.loads(sys.stdin.buffer.read(1024 * 1024))
            if user:
                cwd = Path(event.get("cwd") or Path.cwd()).resolve(strict=True)
                if _managed_hook_is_loaded(runtime, name, cwd):
                    decision = {"decision": "allow"}
                else:
                    decision = user_guard(event, cwd, post=post)
            else:
                state = child_resume._load_state(child_resume._paths(runtime, name)[0])
                child_resume._validate_identity(state, agent_name=name, program=PROGRAM,
                                                project_key=os.environ["AGENTSTACK_PROJECT_KEY"])
                plan = state["gemini_launch"]
                decision = guard(event, Path(plan["cwd"]), runtime=runtime, post=post,
                                 worktree=plan.get("worktree"), parented=plan.get("standalone") is not True,
                                 instance=active, standalone=active and plan.get("standalone") is True)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError):
            decision = {"decision": "deny", "reason": "ORRERY could not check the child worktree"}
        print(json.dumps(decision))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except child_tools.ToolsError as error:
        sys.exit(f"Error: {error}")
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
        sys.exit(f"Antigravity child: {error}")
