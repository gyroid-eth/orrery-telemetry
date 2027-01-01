"""The mail watcher's recovery scan, and what it may treat as a delivered signal.

On Linux, inotifywait adds recursive watches itself: a signal
written into a recipient folder that was just created can be missed
(inotify(7), "Limitations and caveats"). Linux keeps its two-second recovery
scan for that first message. The watcher leaves the recipient directory in
place so subsequent atomic renames can be picked up by the existing watch.

The end-to-end cases run the real hooks/watch_agent_mail_signals.sh against a
fake `uname` (so either OS path runs on any CI host), a fake event backend that
writes signals and prints the events it chooses, and a fake delivery helper.
Nothing touches a real Mail server, tmux or runtime. Other cases use real
inotifywait or fswatch to cover the recovery race and delivery after an atomic rename.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time

import pytest

from dashboard import mail_signals

ROOT = pathlib.Path(__file__).resolve().parents[1]
WATCHER = ROOT / "hooks" / "watch_agent_mail_signals.sh"
# A 2-second scan delivers in 2-3 seconds; the old 30-second scan took ~30.
# The bound leaves room for a loaded runner while still failing the old
# behaviour by a wide margin.
FAST_ENOUGH = 8.0


def _executable(path: pathlib.Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def _fake_uname(bin_dir: pathlib.Path, system: str) -> None:
    _executable(bin_dir / "uname", f"#!/bin/sh\necho {system}\n")


# --- the scan interval --------------------------------------------------------

def _scan_interval(tmp_path: pathlib.Path, system: str, override: str | None = None) -> str:
    source = WATCHER.read_text(encoding="utf-8")
    start = source.index('WATCH_PLATFORM="$(uname -s 2>/dev/null || true)"')
    end = source.index("RETRY_COOLDOWN=30", start)
    bin_dir = tmp_path / f"bin-{system}"
    bin_dir.mkdir(exist_ok=True)
    _fake_uname(bin_dir, system)
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin"}
    if override is not None:
        env["AGENTSTACK_MAIL_WATCHER_SCAN_INTERVAL"] = override
    result = subprocess.run(
        ["/bin/bash", "-c", "set -euo pipefail\n" + source[start:end] + 'printf "%s" "$SCAN_INTERVAL"\n'],
        env=env, capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_linux_scans_every_two_seconds_and_macos_keeps_thirty(tmp_path):
    assert _scan_interval(tmp_path, "Linux") == "2"
    assert _scan_interval(tmp_path, "Darwin") == "30"


@pytest.mark.parametrize(("system", "has_inotify", "expected"), [
    ("Linux", True, "inotifywait"),
    ("Linux", False, ""),
    ("Darwin", True, "fswatch"),
])
def test_backend_selection_with_fswatch_always_available(tmp_path, system, has_inotify, expected):
    source = WATCHER.read_text(encoding="utf-8")
    start = source.index('watch_backend=""')
    end = source.index('if [[ -n "$watch_backend" ]]; then', start)
    _executable(tmp_path / "fswatch", "#!/bin/sh\nexit 0\n")
    if has_inotify:
        _executable(tmp_path / "inotifywait", "#!/bin/sh\nexit 0\n")
    result = subprocess.run(
        ["/bin/bash", "-c", source[start:end] + 'printf "%s" "$watch_backend"\n'],
        env={"PATH": str(tmp_path), "WATCH_PLATFORM": system}, check=True, capture_output=True, text=True,
    )
    assert result.stdout == expected


@pytest.mark.parametrize(("override", "expected"), [
    ("5", "5"), ("08", "8"), ("0", "2"), ("abc", "2"), ("", "2"), ("-3", "2"),
])
def test_the_scan_interval_override_accepts_only_positive_whole_seconds(tmp_path, override, expected):
    assert _scan_interval(tmp_path, "Linux", override) == expected


def test_the_retry_cooldown_is_not_shortened_with_the_scan():
    assert re.search(r"^RETRY_COOLDOWN=30\b", WATCHER.read_text(encoding="utf-8"), re.M)


# --- the watcher, end to end ---------------------------------------------------

# The fake backend creates the signal the scenario describes and prints the
# events a racy inotify backend would. It never exits by itself.
FAKE_EVENT_BACKEND = r'''#!/usr/bin/env python3
import json, os, pathlib, sys, time
root = pathlib.Path(os.environ["AGENTSTACK_SIGNALS_DIR"])
out = pathlib.Path(os.environ["PROBE_ROOT"])
scenario = os.environ["PROBE_SCENARIO"]
linux = pathlib.Path(sys.argv[0]).name == "inotifywait"
agents = root / "projects" / "p" / "agents"
recipient = agents / "ProbeAgent"
target = recipient / "777.signal"
payload = json.dumps({"message": {"id": 777, "from": "ProbeSender",
                                  "subject": "probe subject", "importance": "normal"}})
def emit(path):
    print(str(path), end="\0" if linux else "\n", flush=True)
def written():
    (out / "written.json").write_text(json.dumps({"at": time.monotonic()}))
time.sleep(0.3)
if scenario == "new-recipient":          # the folder event only, as on WSL
    recipient.mkdir(parents=True); target.write_text(payload); written(); emit(recipient)
elif scenario == "new-hierarchy":        # a new project: only its top folder is reported
    target.parent.mkdir(parents=True); target.write_text(payload); written(); emit(root / "projects" / "p")
elif scenario == "late-file":            # the folder is reported before the file exists
    recipient.mkdir(parents=True); emit(recipient); time.sleep(0.6); target.write_text(payload); written()
elif scenario == "burst":                # the same message reported again and again
    recipient.mkdir(parents=True); target.write_text(payload); written()
    for _ in range(8):
        emit(recipient); emit(target)
elif scenario == "partial-json":         # a reader catches the write half done
    recipient.mkdir(parents=True); target.write_text('{"message": {"id": 777, "fr'); emit(target)
    time.sleep(1.0); target.write_text(payload); written(); emit(target)
elif scenario in {"Renamed", "MovedTo"}:
    recipient.mkdir(parents=True)
    tmp = recipient / ".777.signal.fixture.tmp"
    tmp.write_text(payload)
    tmp.replace(target)
    written()
    flag, name = ("-e", "moved_to") if linux else ("--event", scenario)
    if (flag, name) in zip(sys.argv, sys.argv[1:]):
        emit(target)
time.sleep(120)
'''

# Stands in for the persistent headless delivery helper: records what it was
# handed and reports success, so the watcher marks success and removes the file.
FAKE_DELIVER = r'''#!/usr/bin/env python3
import json, os, pathlib, sys, time
args = sys.argv[1:]
signal_file = pathlib.Path(args[args.index("--signal-file") + 1])
try:
    subject = json.loads(signal_file.read_text())["message"]["subject"]
except Exception as exc:
    subject = f"unreadable: {exc}"
with (pathlib.Path(os.environ["PROBE_ROOT"]) / "deliveries.jsonl").open("a") as fh:
    fh.write(json.dumps({"at": time.monotonic(), "subject": subject}) + "\n")
'''


def _start_watcher(folder: pathlib.Path, system: str, *, event_tool: str | None = None, scenario: str = "",
                   scan_interval: int | None = None):
    bin_dir = folder / "bin"
    bin_dir.mkdir()
    signals_dir = folder / "signals"
    (signals_dir / "projects").mkdir(parents=True, exist_ok=True)
    _fake_uname(bin_dir, system)
    backend = "inotifywait" if system == "Linux" else "fswatch"
    if event_tool is None:
        _executable(bin_dir / backend, FAKE_EVENT_BACKEND)
    else:
        os.symlink(event_tool, bin_dir / backend)
    _executable(bin_dir / "deliver", FAKE_DELIVER)
    _executable(bin_dir / "tmux", "#!/bin/sh\nexit 91\n")
    env = {
        **os.environ,
        "HOME": str(folder / "home"),
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "AGENTSTACK_SIGNALS_DIR": str(signals_dir),
        "AGENTSTACK_RUNTIME_DIR": str(folder / "runtime"),
        "AGENTSTACK_MAIL_WATCHER_LOCK_DIR": str(folder / "lock"),
        "AGENTSTACK_MAIL_WATCHER_PIDFILE": str(folder / "lock" / "pid"),
        "AGENTSTACK_MAIL_WATCHER_HEARTBEAT": str(folder / "lock" / "heartbeat"),
        "AGENTSTACK_PERSISTENT_DELIVER": str(bin_dir / "deliver"),
        "PROBE_ROOT": str(folder),
        "PROBE_SCENARIO": scenario,
    }
    env.pop("AGENTSTACK_MAIL_WATCHER_SCAN_INTERVAL", None)
    if scan_interval is not None:
        env["AGENTSTACK_MAIL_WATCHER_SCAN_INTERVAL"] = str(scan_interval)
    log = (folder / "watcher.log").open("w")
    process = subprocess.Popen(["/bin/bash", str(WATCHER)], env=env, stdout=log,
                               stderr=subprocess.STDOUT, start_new_session=True)
    return process, log, signals_dir


def _stop(process, log) -> None:
    alive = process.poll() is None
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    process.wait()
    log.close()
    # The watcher runs until it is stopped; exiting on its own is a failure.
    assert alive, "the watcher exited by itself"


def _deliveries(folder: pathlib.Path, wait: float, *, count: int = 1) -> list[dict]:
    path = folder / "deliveries.jsonl"
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if path.exists() and path.read_text().count("\n") >= count:
            break
        time.sleep(0.05)
    time.sleep(1.5)  # let any duplicate arrive before counting
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


@pytest.mark.parametrize("scenario", ["new-recipient", "new-hierarchy", "late-file", "burst"])
def test_linux_delivers_a_signal_its_file_event_never_reported_within_seconds(tmp_path, scenario):
    process, log, _ = _start_watcher(tmp_path, "Linux", scenario=scenario)
    try:
        delivered = _deliveries(tmp_path, wait=15)
    finally:
        _stop(process, log)
    assert len(delivered) == 1, (tmp_path / "watcher.log").read_text()
    written = json.loads((tmp_path / "written.json").read_text())["at"]
    latency = delivered[0]["at"] - written
    print(f"{scenario}: delivered {latency:.2f}s after the write")
    assert latency < FAST_ENOUGH, delivered
    assert delivered[0]["subject"] == "probe subject"
    state = json.loads((tmp_path / "runtime" / "notify-state.json").read_text())
    assert state["ProbeAgent:777"]["last_result"] == "success"


def test_a_half_written_signal_is_left_for_the_next_scan_not_delivered_empty(tmp_path):
    process, log, _ = _start_watcher(tmp_path, "Linux", scenario="partial-json")
    try:
        delivered = _deliveries(tmp_path, wait=15)
    finally:
        _stop(process, log)
    assert [d["subject"] for d in delivered] == ["probe subject"], (tmp_path / "watcher.log").read_text()


@pytest.mark.parametrize(("system", "event"), [("Darwin", "Renamed"), ("Linux", "MovedTo")])
def test_the_watcher_subscribes_to_atomic_rename_events(tmp_path, system, event):
    process, log, _ = _start_watcher(tmp_path, system, scenario=event, scan_interval=60)
    try:
        delivered = _deliveries(tmp_path, wait=5)
    finally:
        _stop(process, log)
    assert [d["subject"] for d in delivered] == ["probe subject"], (tmp_path / "watcher.log").read_text()


def test_macos_still_waits_for_its_thirty_second_scan(tmp_path):
    # The same folder-only event on macOS is not picked up within a few
    # seconds: its behaviour is unchanged by this fix.
    process, log, signals_dir = _start_watcher(tmp_path, "Darwin", scenario="new-recipient")
    try:
        delivered = _deliveries(tmp_path, wait=5)
        assert delivered == []
        assert (signals_dir / "projects" / "p" / "agents" / "ProbeAgent" / "777.signal").exists()
    finally:
        _stop(process, log)
    assert "recovery scan every 30s" in (tmp_path / "watcher.log").read_text()


# --- the lease gap -------------------------------------------------------------

def test_repeated_generic_submit_failure_becomes_stalled(tmp_path, monkeypatch):
    state = tmp_path / "state.json"
    script = _function(WATCHER.read_text(encoding="utf-8"), "state_mark_result") + """
log() { :; }
state_mark_result ProbeAgent 777 "$1" watcher "$2"
"""
    signal = mail_signals.Signal(state, "ProbeAgent", tmp_path.stat(), "777")
    monkeypatch.setattr(mail_signals, "session_names", lambda: {"ProbeAgent"})

    def attempt(result):
        subprocess.run(["bash", "-ec", script, "test", result, result if result != "success" else ""],
                       env=dict(os.environ, STATE_FILE=str(state)), check=True)
        return mail_signals.counts([], str(tmp_path), time.time(), signals=[signal],
                                   notification_state=json.loads(state.read_text()))["stalled_recipients"]

    assert attempt("submit_failed") == []
    assert attempt("submit_failed") == []
    assert attempt("submit_failed") == ["ProbeAgent"]
    assert attempt("success") == []


def _function(source: str, name: str) -> str:
    match = re.search(rf"^{re.escape(name)}\(\) \{{\n.*?^\}}\n", source, re.M | re.S)
    assert match, name
    return match.group(0)


@pytest.fixture
def agy_backend(tmp_path, monkeypatch):
    # Exercise the real watcher and wake-ready with an isolated status file.
    # Only the pane adapter, event source and headless-owner check are fixtures.
    hooks = tmp_path / "fixture/hooks"
    hooks.mkdir(parents=True)
    for name in ("gemini_interactive.py", "notification_key.py"):
        (hooks / name).symlink_to(WATCHER.with_name(name))
    shutil.copy(WATCHER, hooks / WATCHER.name)
    lib = hooks.parent / "bin/lib"
    lib.mkdir(parents=True)
    (lib / "legacy-tmux-consumer.sh").write_text(r"""
ags_legacy_tmux_available() { return 0; }
tmux() {
    case "$1" in
        mail-preflight)
            [[ ${PROBE_SCENARIO:-} != absent ]] || return 1
            local agy=1
            if [[ ${PROBE_SCENARIO:-} == replaced ]]; then agy=0; fi
            printf '0|%s|300|$1|ProbeAgent|1700000000|%%1|400\n>\n● background running\n' "$agy" ;;
        list-sessions) echo OtherAgent ;;
        display-message)
            # A confirmation appeared between preflight and submission.
            if [[ -f "$STATE_DIR/ask" ]]; then
                mv "$STATE_DIR/ask" "$STATE_DIR/child-agents/ProbeAgent.agy-status.json"
            fi
            echo 'ProbeAgent|$1|1700000000|300' ;;
        submit-input) cat "$3" >> "$STATE_DIR/sent"; echo >> "$STATE_DIR/sent" ;;
        show-options|set-option) : ;;
        *) return 1 ;;
    esac
}
""")
    monkeypatch.setitem(globals(), "WATCHER", hooks / WATCHER.name)
    monkeypatch.setitem(globals(), "FAKE_DELIVER", "#!/bin/sh\nexit 10\n")
    monkeypatch.setitem(globals(), "FAKE_EVENT_BACKEND", r'''#!/usr/bin/env python3
import pathlib, os, time, sys
events = pathlib.Path(os.environ["PROBE_ROOT"]) / "events"
with events.open() as stream:
    for path in stream:
        print(path.strip(), end="\0" if sys.argv[0].endswith("inotifywait") else "\n", flush=True)
''')
    events = tmp_path / "events"
    os.mkfifo(events)
    runtime = tmp_path / "runtime"
    status = runtime / "child-agents/ProbeAgent.agy-status.json"
    status.parent.mkdir(parents=True)
    sent = runtime / "sent"

    def activity(value):
        status.write_text(json.dumps(dict(tmux="ProbeAgent|$1|1700000000|300", activity=value)))
        status.chmod(0o600)

    def eventually(condition):
        until = time.monotonic() + FAST_ENOUGH
        while not condition():
            assert time.monotonic() < until, (tmp_path / "watcher.log").read_text()
            time.sleep(.05)

    return runtime, status, sent, events, activity, eventually


@pytest.mark.parametrize("scenario,expected", [
    ("absent", "session_not_found"), ("replaced", "success"), ("busy", "gemini_not_ready"),
])
def test_agy_stale_activity_does_not_suppress_normal_inspection(tmp_path, agy_backend, scenario, expected):
    runtime, _, sent, _, activity, eventually = agy_backend
    activity("work")
    notice = tmp_path / "signals/projects/p/agents/ProbeAgent/9.signal"
    notice.parent.mkdir(parents=True)
    notice.write_text('{"message":{"id":9}}')
    state = runtime / "notify-state.json"
    old = int(time.time()) - 31
    state.write_text(json.dumps({"ProbeAgent:9": dict(last_result="gemini_not_ready", last_attempt_epoch=old)}))
    process, log, _ = _start_watcher(tmp_path, "Linux", scenario=scenario)
    try:
        eventually(lambda: json.loads(state.read_text())["ProbeAgent:9"]["last_attempt_epoch"] > old)
        assert json.loads(state.read_text())["ProbeAgent:9"]["last_result"] == expected
        assert sent.exists() == (scenario == "replaced")
        if scenario != "busy":
            eventually(lambda: not notice.exists())
    finally:
        _stop(process, log)


@pytest.mark.parametrize("system", ["Darwin", "Linux"])
def test_agy_new_event_cannot_pass_waiting_reply(tmp_path, system, agy_backend):
    runtime, status, sent, events, activity, eventually = agy_backend
    if system == "Linux":
        activity("ask")
        status.rename(runtime / "ask")
        activity("wait")
    else:
        activity("work")
    process, log, root = _start_watcher(tmp_path, system)
    try:
        directory = root / "projects/p/agents/ProbeAgent"
        directory.mkdir(parents=True)
        state = runtime / "notify-state.json"
        # Enter was attempted for an older notice, but its receipt never arrived.
        # Keep both its unread signal and its no-replay evidence throughout.
        uncertain = dict(agent="ProbeAgent", msg_key="8", last_result="submit_deferred",
                         wait_reason="prior_delivery_unconfirmed", editor_submit_attempted=True,
                         editor_handoff_epoch=int(time.time()), last_attempt_epoch=int(time.time()))
        state.write_text(json.dumps({"ProbeAgent:8": uncertain}))
        unread = directory / "8.signal"
        unread.write_text('{"message":{"id":8}}')
        with os.fdopen(os.open(events, os.O_RDWR), "w") as stream:
            for mid, priority in [(9, "high"), (10, "normal")]:
                path = directory / f"{mid}.signal"
                path.write_text(json.dumps({"message": {"id": mid, "importance": priority}}))
                print(path, file=stream, flush=True)
                if mid == 9:
                    eventually(lambda: state.exists() and "gemini_not_ready" in state.read_text())
                    assert not sent.exists()
                    activity("wait")
            eventually(lambda: sent.exists() and len(sent.read_text().splitlines()) >= 2)
            assert re.findall(r"message #(\d+)", sent.read_text()) == ["9", "10"]
            assert unread.exists() and json.loads(state.read_text())["ProbeAgent:8"] == uncertain
    finally:
        _stop(process, log)


def _recovery_pass(root, state, paths):
    """Record interpreter starts and decisions before any delivery worker runs."""
    source = WATCHER.read_text(encoding="utf-8")
    functions = "".join(_function(source, name) for name in (
        "bound_watcher_log", "write_heartbeat", "read_signal_meta", "state_should_attempt",
        "importance_rank", "importance_at_least", "handle_signal_file", "process_existing_signals"))
    (root / "notify-state.json").write_text(json.dumps(state))
    script = "set -euo pipefail\n" + functions + r'''
STATE_DIR=$1 STATE_FILE=$1/notify-state.json SIGNALS_DIR=$1/signals
WATCHER_HEARTBEAT_DIR=$1 WATCHER_HEARTBEAT=$1/heartbeat
NOTIFICATION_KEY_HELPER=$2 RETRY_COOLDOWN=30 MAX_WORKERS=2 NOTIFY_MIN_IMPORTANCE=normal
shift 2
python3() { echo python >> "$STATE_DIR/calls"; command python3 "$@"; }
state_mark_result() { echo "$1:$2:$3" >> "$STATE_DIR/calls"; }
acquire_delivery_lease() { echo "$1:$2:ready" >> "$STATE_DIR/calls"; return 1; }
printf '%s\0' "$@" > "$STATE_DIR/paths"
find() { cat "$STATE_DIR/paths"; }
process_existing_signals
'''
    calls = root / "calls"
    calls.write_text("")
    subprocess.run(["/bin/bash", "-c", script, "fixture", root, WATCHER.with_name("notification_key.py"), *paths],
                   check=True, capture_output=True, timeout=15)
    return calls.read_text().splitlines()


def test_agy_retry_filters_other_harnesses_and_skips_spent_heads(tmp_path, monkeypatch):
    recipient = tmp_path / "signals/project/agents/ProbeAgent"
    recipient.mkdir(parents=True)
    later = recipient / "101.signal"
    older = recipient / "99.signal"
    for item in (later, older):
        item.write_text(json.dumps({"message": {"id": int(item.stem)}}))
    other = recipient.with_name("OtherAgent")
    other.mkdir()
    unrelated = other / "1.signal"
    unrelated.write_text('{"message":{"id":1}}')
    past = int(time.time()) - 4
    state = {"ProbeAgent:99": dict(agent="ProbeAgent", last_attempt_epoch=past, last_result="gemini_not_ready"),
             "ProbeAgent:101": dict(agent="ProbeAgent", last_attempt_epoch=past, last_result="gemini_queued")}
    paths = [later, unrelated, older]

    def ready():
        return [line for line in _recovery_pass(tmp_path, state, paths) if line.endswith(":ready")]

    monkeypatch.setenv("AGY_SCAN", "1")
    assert ready() == ["ProbeAgent:99:ready"]
    # The file event for the first notice was missed entirely.
    first = state.pop("ProbeAgent:99")
    assert ready() == ["ProbeAgent:99:ready"]
    state["ProbeAgent:99"] = first
    state["ProbeAgent:99"]["last_result"] = "success"
    assert ready() == ["ProbeAgent:101:ready"]
    state["ProbeAgent:99"]["last_result"] = "gemini_not_ready"
    older.unlink()
    assert ready() == ["ProbeAgent:101:ready"]
    monkeypatch.delenv("AGY_SCAN")
    state["OtherAgent:1"] = dict(last_attempt_epoch=past, last_result="submit_failed")
    assert ready() == ["ProbeAgent:101:ready"]


@pytest.mark.parametrize("result, attempted, blocks", [
    (None, False, True), ("gemini_not_ready", False, True), ("gemini_queued", False, True),
    ("gemini_not_ready", True, False), ("gemini_queued", True, False),
    ("submit_failed", True, False), ("submit_deferred", False, False),
    ("submit_failed", False, False), ("capture_timeout", False, False),
])
def test_agy_fifo_only_waits_for_unsent_notices(tmp_path, result, attempted, blocks):
    recipient = tmp_path / "agents/ProbeAgent"
    recipient.mkdir(parents=True)
    old, reply = recipient / "8.signal", recipient / "9.signal"
    old.write_text('{"message":{"id":8}}')
    reply.write_text('{"message":{"id":9,"importance":"high"}}')
    state = {"ProbeAgent:9": dict(last_result="gemini_queued")}
    if result:
        state["ProbeAgent:8"] = dict(last_result=result, editor_submit_attempted=attempted)
    assert ("ProbeAgent:9:ready" in _recovery_pass(tmp_path, state, [reply])) == (not blocks)


def test_recovery_starts_one_python_for_waiting_signals(tmp_path):
    agents = tmp_path / "signals" / "space\nand newline" / "agents"
    recipient = agents / "CopperFixture"
    recipient.mkdir(parents=True)
    paths = [recipient / "1.signal", recipient / "2.signal", agents / "LegacyFixture.signal"]
    for number, path in enumerate(paths, 1):
        path.write_text(json.dumps({"message": {"id": number}}))
    state = {"CopperFixture:1": {"last_attempt_epoch": int(time.time())},
             "CopperFixture:2": {"terminal": True}, "LegacyFixture:3": {"last_result": "success"}}
    assert _recovery_pass(tmp_path, state, paths) == ["python"]
    assert all(path.is_file() for path in paths)
    assert (tmp_path / "heartbeat").exists()


def test_recovery_keeps_find_order_and_retries_partial_files(tmp_path):
    agents = tmp_path / "signals" / "project" / "agents"
    recipient = agents / "CopperFixture"
    recipient.mkdir(parents=True)
    paths = [recipient / "9.signal", agents / "LegacyFixture.signal", recipient / "2.signal"]
    paths[0].write_text('{"message":{"id":9}}')
    paths[1].write_text('{"message":{"id":')
    paths[2].write_text('{"message":{"id":2,"importance":"low"}}')
    state = {"CopperFixture:9": {"last_attempt_epoch": int(time.time()) - 30}}

    def decisions():
        return [line for line in _recovery_pass(tmp_path, state, paths) if line != "python"]

    assert decisions() == ["CopperFixture:9:ready", "CopperFixture:2:below_min_importance"]
    paths[1].write_text('{"message":{"id":4}}')
    assert decisions() == ["CopperFixture:9:ready", "LegacyFixture:4:ready", "CopperFixture:2:below_min_importance"]


@pytest.mark.parametrize("length,server_truncated", [(2000, False), (2000, True), (2001, False)])
def test_notice_limit_counts_body_characters_before_marking_line_breaks(tmp_path, length, server_truncated):
    body = ("文\t字\n" * 501)[:length]
    signal_file = tmp_path / "notice.signal"
    signal_file.write_text(json.dumps({"message": {"id": 777, "subject": "a\tb", "body_snippet": body,
                                                 "body_truncated": server_truncated}}))
    script = _function(WATCHER.read_text(encoding="utf-8"), "read_signal_meta")
    result = subprocess.run(["/bin/bash", "-c", script + 'read_signal_meta "$1"\n', "watch", str(signal_file)],
                            capture_output=True, text=True, check=True, timeout=10)
    lines = result.stdout.splitlines()
    assert lines[3] == "a b"
    assert lines[6] == body[:2000].replace("\t", " ").replace("\n", " ⏎ ")
    assert lines[7] == ("1" if server_truncated or length > 2000 else "0")


def test_a_lease_freed_by_a_finished_worker_does_not_start_a_second_one(tmp_path):
    """The previous worker records success and frees the lease between this
    handler's state check and its lease: the handler must re-check and stand
    down instead of starting another worker for the same message."""
    source = WATCHER.read_text(encoding="utf-8")
    functions = "".join(_function(source, name) for name in (
        "importance_rank", "importance_at_least", "read_signal_meta", "state_should_attempt",
        "state_mark_result", "release_delivery_lease", "handle_signal_file"))
    functions += _function(source, "acquire_delivery_lease").replace("acquire_delivery_lease()", "real_acquire()")
    signal_file = tmp_path / "signals" / "agents" / "ProbeAgent" / "777.signal"
    signal_file.parent.mkdir(parents=True)
    signal_file.write_text(json.dumps({"message": {"id": 777, "from": "Sender", "subject": "gap"}}))
    leases = tmp_path / "leases"
    script = (
        "set -euo pipefail\n" + functions
        + f"STATE_FILE={shlex.quote(str(tmp_path / 'state.json'))}\n"
        + f"LEASE_DIR={shlex.quote(str(leases))}\n"
        + "RETRY_COOLDOWN=30\nLEASE_TTL=330\nNOTIFY_MIN_IMPORTANCE=low\nMAX_WORKERS=12\n"
        + 'mkdir -p "$LEASE_DIR"\nlog() { :; }\n'
        + "OLD_OWNER=$(real_acquire ProbeAgent 777)\n"
        + "acquire_delivery_lease() {\n"
        + "    state_mark_result ProbeAgent 777 success prior-worker\n"
        + '    release_delivery_lease ProbeAgent 777 "$OLD_OWNER"\n'
        + '    real_acquire "$@"\n'
        + "}\n"
        + f"deliver_worker() {{ echo worker >> {shlex.quote(str(tmp_path / 'workers'))}; }}\n"
        + f"handle_signal_file {shlex.quote(str(signal_file))}\nwait\n"
    )
    result = subprocess.run(["/bin/bash", "-c", script], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "workers").exists(), "a second worker started for a delivered message"
    assert not (leases / "ProbeAgent-777.lock").exists(), "the handler kept a lease it did not use"


@pytest.mark.parametrize(("metadata", "cursor_line", "screen", "expected"), [
    pytest.param("/bin/dsh|8", "", "dsh output\nProgress 100%", "success", id="dsh-foreground"),
    pytest.param("hermes|8", "", "Hermes output\nPrice in $", "success", id="hermes-foreground"),
    pytest.param("node|8", "│ ⌘ ", "Progress 100%\n│ ⌘ ", "success", id="dsh-wrapped"),
    pytest.param("bash|8", "☤ ", "Price in $\n☤ ", "success", id="hermes-wrapped"),
    pytest.param("", "", "Gemini 4 Neon\nuser@host ~ %", "bare_shell", id="unavailable-foreground"),
])
def test_shell_like_output_is_checked_on_the_submitted_pane(tmp_path, metadata, cursor_line, screen, expected):
    source = WATCHER.read_text(encoding="utf-8")
    # Run the worker with fake tmux commands so foreground names and failures
    # are reproducible without installing providers or contacting Mail.
    script = _function(source, "state_mark_result") + _function(source, "deliver_worker") + r'''
set -euo pipefail
STATE_FILE="$1/state.json"
STATE_DIR="$1"
TMPDIR="$1"
PERSISTENT_DELIVER="$1/missing-headless-helper"
TMUX_TIMEOUT=5
run_to() { shift; "$@"; }
release_delivery_lease() { :; }
log() { :; }
tmux() {
    case "$1" in
        list-sessions) echo ProbeAgent ;;
        show-environment) : ;;
        display-message)
            case "$5" in
                '#{pid}|#{session_id}|#{session_name}|#{session_created}|#{pane_id}|#{pane_pid}')
                    printf '300|$1|ProbeAgent|1700000000|%%1|400\n'
                    ;;
                '#{pane_current_command}|#{cursor_y}')
                    [[ "$4" == %1 && -n "$METADATA" ]] || return 1
                    printf '%s\n' "$METADATA"
                    ;;
            esac
            ;;
        capture-pane)
            [[ "$3" == %1 ]] || return 1
            if [[ "$6" == -5 ]]; then
                printf '%s\n' "$SCREEN"
            else
                [[ "$6" == 8 ]] || return 1
                printf '%s\n' "$CURSOR_LINE"
            fi
            ;;
        submit-input)
            [[ "$2" == %1 ]] || return 1
            cp "$3" "$STATE_DIR/submitted"
            ;;
    esac
}
METADATA="$2" CURSOR_LINE="$3" SCREEN="$4"
deliver_worker "$1/777.signal" ProbeAgent 777 Sender fixture normal 0
'''
    result = subprocess.run(["/bin/bash", "-c", script, "fixture", str(tmp_path), metadata, cursor_line, screen],
                            capture_output=True, text=True, check=True, timeout=20)
    state = json.loads((tmp_path / "state.json").read_text())
    assert state["ProbeAgent:777"]["last_result"] == expected, (state, result.stderr)
    submitted = tmp_path / "submitted"
    if expected == "success":
        assert submitted.read_text().startswith("ORRERY Mail notification: message #777")
    else:
        assert not submitted.exists()


def test_the_watcher_logs_repeated_submission_reasons_once(tmp_path):
    source = WATCHER.read_text(encoding="utf-8")
    script = _function(source, "state_mark_result") + _function(source, "deliver_worker") + r'''
set -euo pipefail
STATE_FILE="$1/state.json"
STATE_DIR="$1"
TMPDIR="$1"
PERSISTENT_DELIVER="$1/missing-headless-helper"
TMUX_TIMEOUT=5
run_to() { shift; "$@"; }
release_delivery_lease() { :; }
log() { printf '%s\n' "$*"; }
tmux() {
    case "$1" in
        list-sessions) echo ProbeAgent ;;
        capture-pane) echo 'Claude Code' ;;
        display-message) printf '300|$1|ProbeAgent|1700000000|%%1|400\n' ;;
        show-environment) : ;;
        submit-input)
            if [[ -z "$REASON" ]]; then return 0; fi
            printf '%s\n' "$REASON" >&2
            return 3
            ;;
    esac
}
for REASON in editor_not_empty editor_not_empty editor_not_empty editor_not_empty input_not_found; do
    deliver_worker "$1/777.signal" ProbeAgent 777 Sender "fixture" normal 0
done
cp "$STATE_FILE" "$1/blocked.json"
REASON=""
deliver_worker "$1/777.signal" ProbeAgent 777 Sender "fixture" normal 0
'''
    result = subprocess.run(["/bin/bash", "-c", script, "fixture", str(tmp_path)],
                            capture_output=True, text=True, check=True, timeout=20)
    waiting = [line.strip() for line in result.stdout.splitlines() if "Waiting:" in line]
    assert waiting == [
        "Waiting: agent=ProbeAgent message=777 attempts=3 reason=editor_not_empty",
        "Waiting: agent=ProbeAgent message=777 attempts=5 reason=input_not_found",
    ]
    blocked = json.loads((tmp_path / "blocked.json").read_text())["ProbeAgent:777"]
    assert 0 < blocked["editor_blocked_since_epoch"] <= blocked["last_attempt_epoch"]
    row = json.loads((tmp_path / "state.json").read_text())["ProbeAgent:777"]
    assert row["last_result"] == "success" and "wait_count" not in row
    assert "editor_blocked_since_epoch" not in row


def test_owned_draft_state_survives_recheck_and_clears_for_user_input(tmp_path):
    source = WATCHER.read_text(encoding="utf-8")
    script = _function(source, "state_mark_result") + _function(source, "deliver_worker") + r'''
set -euo pipefail
STATE_FILE="$1/state.json"
STATE_DIR="$1"
TMPDIR="$1"
PERSISTENT_DELIVER="$1/missing-headless-helper"
TMUX_TIMEOUT=5
SCAN_INTERVAL=150
RETRY_COOLDOWN=30
run_to() { shift; "$@"; }
sleep() { :; }
release_delivery_lease() { :; }
log() { printf '%s\n' "$*"; }
tmux() {
    case "$1" in
        list-sessions) echo ProbeAgent ;;
        capture-pane) echo 'Claude Code' ;;
        display-message) printf '300|$1|ProbeAgent|1700000000|%%1|400\n' ;;
        show-environment) : ;;
        submit-input)
            if [[ "$REASON" == "enter_not_confirmed" ]]; then
                if [[ "${!#}" != "--retry-pending" ]]; then
                    printf '%s\n' submission:paste:attempted submission:paste:written \
                        submission:submit:C-m:attempted submission:submit:C-m:sent >&2
                fi
                printf '%s\n' submission:confirm:occupied >&2
            elif [[ "$REASON" == "editor_compacting" ]]; then
                printf '%s\n' submission:paste:already_present >&2
            fi
            printf '%s\n' "$REASON" >&2
            if [[ "$REASON" != "editor_not_empty" ]]; then
                printf '%s\n' 'owned_draft:100:200' >&2
            fi
            return 4
            ;;
    esac
}
printf '%s\n' '{"ProbeAgent:777":{"editor_handoff_epoch":1}}' > "$STATE_FILE"
for REASON in enter_not_confirmed editor_compacting editor_not_empty; do
    deliver_worker "$1/777.signal" ProbeAgent 777 Sender "fixture" normal 0 "" 0 lease "12:34:56:78"
    cp "$STATE_FILE" "$1/$REASON.json"
done
'''
    result = subprocess.run(["/bin/bash", "-c", script, "fixture", str(tmp_path)],
                            capture_output=True, text=True, check=True, timeout=20)
    submissions = [line.split(" stage=", 1) for line in result.stdout.splitlines() if "Submission:" in line]
    assert [stage for _, stage in submissions] == (
        ["paste result=written", "submit result=C-m:sent", "confirm result=occupied reason=enter_not_confirmed"]
        + ["paste result=not_reached", "submit result=not_reached", "confirm result=occupied reason=enter_not_confirmed"]
        + ["paste result=already_present", "submit result=not_reached", "confirm result=not_reached reason=editor_compacting"] * 4
        + ["paste result=not_reached", "submit result=not_reached", "confirm result=not_reached reason=editor_not_empty"]
    )
    assert all(len({tag for tag, _ in submissions[offset:offset+3]}) == 1
               for offset in range(0, len(submissions), 3))
    assert len({tag for tag, _ in submissions}) == 7
    first, second, last = [json.loads((tmp_path / (reason + ".json")).read_text())["ProbeAgent:777"]
                           for reason in ("enter_not_confirmed", "editor_compacting", "editor_not_empty")]
    assert first["owned_draft"] == second["owned_draft"]
    assert first["owned_draft"]["pane_owner"] == "100:200"
    assert first["owned_draft"]["signal"] == "12:34:56:78"
    assert first["owned_draft"]["observation_ttl"] == 360
    assert "owned_draft" not in last


@pytest.mark.parametrize("body, truncated, resumed, end", [
    ("See @MemberB", "0", "", "Body (complete; no inbox fetch needed): See @MemberB "),
    ("C:\\work\\", "0", "", "Body (complete; no inbox fetch needed): C:\\work\\ ⏎"),
    ("C:\\work\\  ", "0", "", "C:\\work\\   ⏎"),
    ("Two lines ⏎ ", "0", "", "Two lines ⏎  "),
    ("See @MemberB", "0", "1", "before you edit.]"),
    ("See @MemberB", "1", "", "tool to read the rest."),
    ("", "0", "", "tool to read it."),
])
def test_enter_after_a_notice_can_only_send_it(tmp_path, body, truncated, resumed, end):
    """At the caret, @name opens a completion that takes Enter, and a last backslash makes Enter a line break."""
    source = WATCHER.read_text(encoding="utf-8")
    script = _function(source, "state_mark_result") + _function(source, "deliver_worker") + r'''
set -euo pipefail
STATE_DIR="$1" STATE_FILE="$1/state.json" TMPDIR="$1" PERSISTENT_DELIVER="$1/missing-headless-helper" TMUX_TIMEOUT=5
run_to() { shift; "$@"; }
release_delivery_lease() { :; }
log() { :; }
tmux() {
    case "$1" in
        list-sessions) echo ProbeAgent ;;
        capture-pane) echo 'Claude Code' ;;
        display-message) printf '300|$1|ProbeAgent|1700000000|%%1|400\n' ;;
        show-options) echo "$RESUMED" ;;
        submit-input) cp "$3" "$STATE_DIR/pasted" ;;
    esac
}
RESUMED="$4"
deliver_worker "$1/777.signal" ProbeAgent 777 Sender "fixture" normal 0 "$2" "$3" lease "12:34:56:78"
'''
    subprocess.run(["/bin/bash", "-c", script, "fixture", str(tmp_path), body, truncated, resumed], check=True, timeout=12)
    assert (tmp_path / "pasted").read_text(encoding="utf-8").endswith(end)


@pytest.mark.parametrize("confirmed", ["empty_stable", "accepted"])
def test_watcher_retries_late_echo_in_one_worker_under_the_same_lease(tmp_path, confirmed):
    source = WATCHER.read_text(encoding="utf-8")
    script = _function(source, "state_mark_result") + _function(source, "deliver_worker") + r'''
set -euo pipefail
CONFIRMED="$2"
STATE_DIR="$1"
STATE_FILE="$1/state.json"
TMPDIR="$1"
PERSISTENT_DELIVER="$1/missing-headless-helper"
TMUX_TIMEOUT=5
run_to() { shift; "$@"; }
release_delivery_lease() { echo "release:$*"; }
log() { printf '%s\n' "$*"; }
count=0
tmux() {
    case "$1" in
        list-sessions) echo ProbeAgent ;;
        capture-pane) echo 'Claude Code' ;;
        display-message) printf '300|$1|ProbeAgent|1700000000|%%1|400\n' ;;
        show-environment) : ;;
        submit-input)
            count=$((count + 1))
            if (( count == 1 )); then
                [[ "$#" == 9 && "$4" == '--mail-target' &&
                   "$5" == '300|$1|ProbeAgent|1700000000|%1|400' &&
                   "$9" == 'ProbeAgent:777' ]] || return 90
                printf '%s\n' submission:paste:written draft_not_confirmed >&2
                return 4
            fi
            [[ "$#" == 10 && "${!#}" == '--retry-pending' ]] || return 91
            if (( count == 2 )); then
                printf '%s\n' prior_delivery_unconfirmed >&2
                return 4
            fi
            printf '%s\n' submission:paste:already_present submission:submit:C-m:sent "submission:confirm:$CONFIRMED" >&2
            ;;
    esac
}
deliver_worker "$1/777.signal" ProbeAgent 777 Sender "fixture" normal 0 "" 0 lease "12:34:56:78"
'''
    result = subprocess.run(["/bin/bash", "-c", script, "fixture", str(tmp_path), confirmed],
                            capture_output=True, text=True, check=True, timeout=12)
    assert result.stdout.count("stage=paste result=written") == 1
    assert result.stdout.count("stage=submit result=C-m:sent") == 1
    assert result.stdout.count(f"stage=confirm result={confirmed} reason=success") == 1
    assert result.stdout.count("release:ProbeAgent 777 lease") == 1
    row = json.loads((tmp_path / "state.json").read_text())["ProbeAgent:777"]
    assert row["last_result"] == "success" and row["source"] == "watcher-terminal"


@pytest.mark.parametrize('case', ['lost', 'late', 'typed', 'typing', 'unknown', 'codex', 'entered'])
def test_lost_paste_across_watcher_scans(tmp_path, case):
    """Drop the first paste. Keep real worker retries, receipt and state transitions."""
    source = WATCHER.read_text()
    script = ''.join(_function(source, name) for name in
                     ('state_should_attempt', 'state_mark_result', 'deliver_worker')) + r'''
set -euo pipefail
STATE_DIR=$1 STATE_FILE=$1/notify-state.json TMPDIR=$1 PERSISTENT_DELIVER=$1/absent
TMUX_TIMEOUT=5 RETRY_COOLDOWN=30
run_to() { shift; "$@"; }
release_delivery_lease() { :; }
sleep() { :; }
log() { echo "$*"; }
tmux() {
    case "$1" in
        list-sessions) echo ProbeAgent ;;
        capture-pane) echo 'Claude Code' ;;
        display-message) printf '300|$1|ProbeAgent|1700000000|%%1|400\n' ;;
        show-environment) : ;;
        submit-input) python3 - "$cycle" "$3" "${!#}" <<'PY'
import itertools, os, runpy, subprocess, sys
from pathlib import Path
from types import SimpleNamespace
cycle, file, flag = sys.argv[1:]
path, case = Path(os.environ['AGENTSTACK_RUNTIME_DIR']), os.environ['SCENARIO']
lib = Path(os.environ['LIB'])
adapter = runpy.run_path(str(lib/'runtime_tmux_consumer.py'))
api = runpy.run_path(str(lib/'pane_submission.py'))
signal = path/'777.signal'
h = adapter['_NotificationHandoff'](signal, adapter['_signal_identity'](signal), 'ProbeAgent:777')
text = Path(file).read_text()
draft = '' if cycle == '1' else {'late': text, 'typed': 'x'}.get(case, '')
if (path/'double').exists():
    draft = text*2
ticks = itertools.count()
submit = api['submit']
submit.__globals__.update(time=SimpleNamespace(monotonic=lambda: next(ticks)*.05, sleep=lambda _: None),
    try_lock=lambda _: os.open(path/'lock', os.O_RDWR|os.O_CREAT, 0o600),
    capture=lambda *a, **kw: api['Frame'](path/'sock', 300, '%1', 400, draft, False,
        editor='codex' if case=='codex' else 'claude', bracketed=True))
def cmd(*args, input=None):
    global draft
    if args[0]=='load-buffer' and case=='typing' and cycle!='1':
        draft = 'x'
    if args[0]=='paste-buffer':
        first = not (path/'pasted').exists()
        (path/'pasted').touch()
        if not first or case=='entered':
            if case=='late' and cycle=='1':
                (path/'double').touch()
                draft = text*2
            else:
                draft = text
    if args[0]=='send-keys' and case!='entered':
        draft = ''
    return subprocess.CompletedProcess(args, 0, '', '')
result = submit(cmd, h.current, '%1', text, claim_handoff=h.claim, enter_handoff=h,
    message_read=lambda: None if case=='unknown' and cycle!='1' else 'unread',
    retry_pending=flag=='--retry-pending', on_wait=lambda reason: print(reason, file=sys.stderr),
    on_trace=lambda *args: print('submission', *args, sep=':', file=sys.stderr))
sys.exit({'accepted':0, 'unknown':4, 'refused':3}[result])
PY
    ;;
    esac
}
for cycle in 1 2 3; do
    echo "scan $cycle"
    if state_should_attempt ProbeAgent 777 "$1/777.signal"; then
        deliver_worker "$1/777.signal" ProbeAgent 777 Sender fixture normal 0 "" 0 lease "12:34:56:78"
    fi
    # Advance the cooldown without delaying the suite.
    python3 - "$STATE_FILE" <<'PY'
import json, sys
from pathlib import Path
p = Path(sys.argv[1])
data = json.loads(p.read_text())
row = data['ProbeAgent:777']
for field in ('last_attempt_epoch', 'editor_handoff_epoch'):
    if field in row:
        row[field] -= 30
p.write_text(json.dumps(data))
PY
done
'''
    (tmp_path/'777.signal').write_text('{}')
    log = subprocess.run(['/bin/bash', '-c', script, 'fixture', str(tmp_path)], check=True,
                         env=dict(os.environ, AGENTSTACK_RUNTIME_DIR=str(tmp_path),
                                  LIB=str(ROOT/'bin/lib'), SCENARIO=case),
                         capture_output=True, text=True, timeout=15).stdout
    scans = log.split('scan ')[1:]
    counts = [s.count('stage=paste result=written') for s in scans]
    assert counts == [1, int(case=='lost'), 0]
    assert [s.count('stage=submit result=C-m:sent') for s in scans] == [
        int(case=='entered'), int(case in ('lost', 'late')), 0]
    row = json.loads((tmp_path/'notify-state.json').read_text())['ProbeAgent:777']
    if case == 'typing':
        assert row['wait_reason'] == 'editor_changed'  # rearmed, then stopped before paste
    else:
        assert ('editor_handoff_epoch' in row) == (case not in ('lost', 'late'))


# --- real filesystem events ---------------------------------------------------

def _inotify_watches(pid: int) -> set[int]:
    inodes: set[int] = set()
    for info in pathlib.Path(f"/proc/{pid}/fdinfo").iterdir():
        try:
            text = info.read_text()
        except OSError:
            continue
        inodes.update(int(m.group(1), 16) for m in re.finditer(r"^inotify wd:\S+ ino:([0-9a-f]+)", text, re.M))
    return inodes


def _event_backend_pid(watcher_pid: int, name: str, deadline: float) -> int:
    while time.monotonic() < deadline:
        result = subprocess.run(["pgrep", "-P", str(watcher_pid), name], capture_output=True, text=True)
        if result.stdout.strip():
            return int(result.stdout.split()[0])
        time.sleep(0.05)
    raise TimeoutError(f"the watcher did not start {name}")


NATIVE_EVENT_BACKEND = {"linux": "inotifywait", "darwin": "fswatch"}.get(sys.platform)


@pytest.mark.skipif(not NATIVE_EVENT_BACKEND or shutil.which(NATIVE_EVENT_BACKEND) is None,
                    reason="requires the platform's filesystem event tool")
def test_real_event_backend_watches_atomic_renames_after_delivery():
    system = "Linux" if sys.platform == "linux" else "Darwin"
    with tempfile.TemporaryDirectory(prefix="orrery-watcher-rename-", dir="/tmp") as td:
        folder = pathlib.Path(td).resolve()
        recipient = folder / "signals" / "projects" / "p" / "agents" / "ProbeAgent"
        recipient.mkdir(parents=True)
        inode = recipient.stat().st_ino
        process, log, _ = _start_watcher(folder, system, event_tool=shutil.which(NATIVE_EVENT_BACKEND), scan_interval=60)
        try:
            # A direct write establishes that the backend is watching before
            # testing the rename. Retry the same ID if startup missed the write.
            warmup = recipient / "776.signal"
            _event_backend_pid(process.pid, NATIVE_EVENT_BACKEND, time.monotonic() + 5)
            deadline = time.monotonic() + 10
            while not (folder / "deliveries.jsonl").exists():
                assert time.monotonic() < deadline, (folder / "watcher.log").read_text()
                warmup.write_text(json.dumps({"message": {"id": 776, "subject": "warmup"}}))
                time.sleep(0.2)
            while warmup.exists():
                assert time.monotonic() < deadline, (folder / "watcher.log").read_text()
                time.sleep(0.05)
            assert recipient.stat().st_ino == inode

            staged = recipient / ".777.signal.fixture.tmp"
            staged.write_text(json.dumps({"message": {"id": 777, "subject": "atomic rename"}}))
            # Let the temp file's creation and update events drain first.
            time.sleep(1.2)
            written = time.monotonic()
            staged.replace(recipient / "777.signal")
            delivered = _deliveries(folder, wait=FAST_ENOUGH, count=2)
        finally:
            _stop(process, log)
        assert [d["subject"] for d in delivered] == ["warmup", "atomic rename"], (folder / "watcher.log").read_text()
        latency = delivered[-1]["at"] - written
        print(f"{system} {NATIVE_EVENT_BACKEND}: delivered {latency:.2f}s after rename")
        assert 0 <= latency < FAST_ENOUGH
        assert recipient.stat().st_ino == inode


@pytest.mark.skipif(sys.platform != "linux" or shutil.which("inotifywait") is None,
                    reason="requires inotifywait on Linux")
def test_real_inotifywait_a_new_recipient_folder_is_delivered_within_seconds():
    # inotifywait is paused while the folder and its signal are created, so its
    # watch for the new folder is certainly not in place when the file lands.
    with tempfile.TemporaryDirectory(prefix="orrery-watcher-inotify-", dir="/tmp") as td:
        folder = pathlib.Path(td)
        process, log, signals_dir = _start_watcher(folder, "Linux", event_tool=shutil.which("inotifywait"))
        try:
            agents = signals_dir / "projects" / "p" / "agents"
            agents.mkdir(parents=True)
            deadline = time.monotonic() + 10
            backend_pid = _event_backend_pid(process.pid, "inotifywait", deadline)
            while agents.stat().st_ino not in _inotify_watches(backend_pid):
                assert time.monotonic() < deadline, "inotifywait never watched the agents folder"
                time.sleep(0.05)
            os.kill(backend_pid, signal.SIGSTOP)
            try:
                target = agents / "ProbeAgent" / "777.signal"
                target.parent.mkdir()
                staged = target.with_name(".777.signal.fixture.tmp")
                staged.write_text(json.dumps({"message": {"id": 777, "from": "ProbeSender",
                                                           "subject": "probe subject"}}))
                staged.replace(target)
                written = time.monotonic()
            finally:
                os.kill(backend_pid, signal.SIGCONT)
            delivered = _deliveries(folder, wait=15)
        finally:
            _stop(process, log)
        assert len(delivered) == 1, (folder / "watcher.log").read_text()
        latency = delivered[0]["at"] - written
        print(f"real inotifywait: delivered {latency:.2f}s after the write")
        assert latency < FAST_ENOUGH, delivered


@pytest.mark.parametrize(("inventory", "expected", "earlier", "told"), [
    # Typed by an earlier attempt, but never sent.
    ("missing", "session_not_found", {"editor_handoff_epoch": 1}, "no_session"),
    # That attempt pressed Enter, so its notice may have appeared before the session ended.
    ("missing", "session_not_found", {"editor_handoff_epoch": 1, "editor_submit_attempted": True}, None),
    ("present", "inject_failed", {}, "unconfirmed"),
    ("failed", "session_lookup_failed", {}, "unconfirmed"),
])
def test_wrong_pane_requires_inventory_to_discard_signal(tmp_path, inventory, expected, earlier, told):
    (tmp_path / "state.json").write_text(json.dumps({"ProbeAgent:777": earlier}))
    pending = tmp_path / "777.signal"
    pending.write_text("{}")
    info = pending.stat()
    identity = f"{info.st_dev}:{info.st_ino}:{info.st_mtime_ns}:{info.st_size}"
    source = WATCHER.read_text(encoding="utf-8")
    script = "".join(_function(source, name) for name in (
        "discard_absent_signal", "state_mark_result", "deliver_worker",
    )) + r'''
set -euo pipefail
STATE_FILE="$1/state.json"
STATE_DIR="$1"
PERSISTENT_DELIVER="$1/missing-headless-helper"
TMUX_TIMEOUT=5
run_to() { shift; "$@"; }
release_delivery_lease() { :; }
log() { :; }
tmux() {
    case "$1" in
        display-message) printf '300|$1|DifferentAgent|1700000000|%%1|400\n' ;;
        list-sessions)
            case "$INVENTORY" in
                missing) echo ProbeAgentLonger ;;
                present) echo ProbeAgent ;;
                failed) return 1 ;;
            esac
            ;;
        *) return 91 ;;
    esac
}
INVENTORY="$2"
deliver_worker "$1/777.signal" ProbeAgent 777 Sender fixture normal 1 "" 0 lease "$3"
'''
    subprocess.run(["/bin/bash", "-c", script, "fixture", str(tmp_path), inventory, identity],
                   capture_output=True, text=True, check=True, timeout=12)
    state = json.loads((tmp_path / "state.json").read_text())
    assert state["ProbeAgent:777"]["last_result"] == expected
    assert pending.exists() == (inventory != "missing")
    found = mail_signals.terminal_delivery(state, ["777"], {"777": ["ProbeAgent"]})["777"]
    assert [answer["state"] for answer in found.values()] == ([told] if told else [])


def test_global_tmux_flags_do_not_suppress_delivery(tmp_path):
    tmux_bin = shutil.which("tmux")
    if tmux_bin is None:
        pytest.skip("requires tmux")
    source = WATCHER.read_text(encoding="utf-8")
    script = _function(source, "state_mark_result") + _function(source, "deliver_worker") + r'''
set -euo pipefail
STATE_DIR="$1"
STATE_FILE="$1/state.json"
TMPDIR="$1"
PERSISTENT_DELIVER="$1/missing-headless-helper"
GEMINI_INTERACTIVE_HELPER="$1/missing-gemini-helper"
TMUX_TIMEOUT=5
run_to() { shift; "$@"; }
release_delivery_lease() { :; }
log() { :; }
tmux() {
    if [[ "$1" == submit-input ]]; then
        cp "$3" "$STATE_DIR/submitted"
    else
        "$TEST_TMUX" -L mail-flags "$@"
    fi
}
deliver_worker "$1/777.signal" ProbeAgent 777 Sender fixture normal 1
'''
    pending = tmp_path / "777.signal"
    pending.write_text("{}")
    with tempfile.TemporaryDirectory(prefix="mail-flags-", dir="/tmp") as isolated:
        env = dict(os.environ, HOME=isolated, TMUX_TMPDIR=isolated, TEST_TMUX=tmux_bin)
        for key in ("TMUX", "TMUX_PANE", "AGENTSTACK_MAIL_DISABLED", "AGENTSTACK_GEMINI_INTERACTIVE"):
            env.pop(key, None)

        def tmux(*args, check=True):
            return subprocess.run([tmux_bin, "-L", "mail-flags", "-f", "/dev/null", *args],
                                  env=env, capture_output=True, text=True, check=check, timeout=10)

        try:
            tmux("new-session", "-d", "-s", "ProbeAgent", "sleep 30")
            for flag in ("AGENTSTACK_MAIL_DISABLED", "AGENTSTACK_GEMINI_INTERACTIVE"):
                tmux("set-environment", "-g", flag, "1")
                assert tmux("show-environment", "-t", "ProbeAgent", flag, check=False).returncode != 0
            subprocess.run(["/bin/bash", "-c", script, "fixture", str(tmp_path)],
                           env=env, capture_output=True, text=True, check=True, timeout=12)
        finally:
            tmux("kill-server", check=False)

    assert not pending.exists()
    assert "ORRERY Mail notification: message #777" in (tmp_path / "submitted").read_text()


def test_a_read_receipt_marks_success_and_removes_the_signal(tmp_path):
    (tmp_path / '777.signal').write_text('{}')
    source = WATCHER.read_text(encoding="utf-8")
    script = _function(source, "state_mark_result") + _function(source, "deliver_worker") + r'''
set -euo pipefail
STATE_DIR="$1"
STATE_FILE="$1/state.json"
TMPDIR="$1"
PERSISTENT_DELIVER="$1/missing-headless-helper"
TMUX_TIMEOUT=5
run_to() { shift; "$@"; }
release_delivery_lease() { echo "release:$*"; }
log() { printf '%s\n' "$*"; }
tmux() {
    case "$1" in
        list-sessions) return 91 ;;
        capture-pane) echo 'Claude Code' ;;
        display-message) printf '300|$1|ProbeAgent|1700000000|%%1|400\n' ;;
        show-environment) : ;;
        submit-input) printf '%s\n' submission:confirm:read >&2 ;;
    esac
}
deliver_worker "$1/777.signal" ProbeAgent 777 Sender "fixture" normal 1 "" 0 lease "12:34:56:78"
'''
    result = subprocess.run(["/bin/bash", "-c", script, "fixture", str(tmp_path)],
                            capture_output=True, text=True, check=True, timeout=12)
    assert "stage=confirm result=read reason=success" in result.stdout
    assert not (tmp_path / '777.signal').exists()
    row = json.loads((tmp_path / "state.json").read_text())["ProbeAgent:777"]
    assert row["last_result"] == "success" and row["source"] == "watcher"  # nothing was typed


def test_a_notice_that_does_not_fit_opens_a_blocked_episode(tmp_path):
    source = WATCHER.read_text(encoding="utf-8")
    script = _function(source, "state_mark_result") + _function(source, "deliver_worker") + r'''
set -euo pipefail
STATE_FILE="$1/state.json"
STATE_DIR="$1"
TMPDIR="$1"
PERSISTENT_DELIVER="$1/missing-headless-helper"
TMUX_TIMEOUT=5
run_to() { shift; "$@"; }
release_delivery_lease() { :; }
log() { printf '%s\n' "$*"; }
tmux() {
    case "$1" in
        list-sessions) echo ProbeAgent ;;
        capture-pane) echo 'Claude Code' ;;
        display-message) printf '300|$1|ProbeAgent|1700000000|%%1|400\n' ;;
        show-environment) : ;;
        submit-input) printf '%s\n' notice_will_not_fit >&2; return 3 ;;
    esac
}
deliver_worker "$1/777.signal" ProbeAgent 777 Sender "fixture" normal 0 "" 0 lease "12:34:56:78"
'''
    result = subprocess.run(["/bin/bash", "-c", script, "fixture", str(tmp_path)],
                            capture_output=True, text=True, check=True, timeout=12)
    assert "reason=notice_will_not_fit" in result.stdout
    row = json.loads((tmp_path / "state.json").read_text())["ProbeAgent:777"]
    assert row["wait_reason"] == "notice_will_not_fit"
    assert 0 < row["editor_blocked_since_epoch"] <= row["last_attempt_epoch"]


def test_input_not_found_alone_opens_a_blocked_episode_and_clears_on_success(tmp_path):
    source = WATCHER.read_text(encoding="utf-8")
    script = _function(source, "state_mark_result") + _function(source, "deliver_worker") + r'''
set -euo pipefail
STATE_FILE="$1/state.json"
STATE_DIR="$1"
TMPDIR="$1"
PERSISTENT_DELIVER="$1/missing-headless-helper"
TMUX_TIMEOUT=5
run_to() { shift; "$@"; }
sleep() { :; }
release_delivery_lease() { :; }
log() { printf '%s\n' "$*"; }
tmux() {
    case "$1" in
        list-sessions) echo ProbeAgent ;;
        capture-pane) echo 'Antigravity' ;;
        display-message) printf '300|$1|ProbeAgent|1700000000|%%1|400\n' ;;
        show-environment) : ;;
        submit-input)
            if [[ -z "$REASON" ]]; then return 0; fi
            printf '%s\n' "$REASON" >&2
            return 3
            ;;
    esac
}
REASON="input_not_found"
deliver_worker "$1/777.signal" ProbeAgent 777 Sender "fixture" normal 0 "" 0 lease "12:34:56:78"
cp "$STATE_FILE" "$1/blocked.json"
REASON=""
deliver_worker "$1/777.signal" ProbeAgent 777 Sender "fixture" normal 0 "" 0 lease "12:34:56:78"
'''
    result = subprocess.run(["/bin/bash", "-c", script, "fixture", str(tmp_path)],
                            capture_output=True, text=True, check=True, timeout=12)
    assert "reason=input_not_found" in result.stdout
    blocked = json.loads((tmp_path / "blocked.json").read_text())["ProbeAgent:777"]
    assert blocked["wait_reason"] == "input_not_found"
    assert 0 < blocked["editor_blocked_since_epoch"] <= blocked["last_attempt_epoch"]
    cleared = json.loads((tmp_path / "state.json").read_text())["ProbeAgent:777"]
    assert cleared["last_result"] == "success"
    assert "editor_blocked_since_epoch" not in cleared


def test_the_three_notice_shapes_keep_the_message_id_before_from(tmp_path):
    source = WATCHER.read_text(encoding="utf-8")

    def build(script):
        return subprocess.run(["/bin/bash", "-c", script, "fixture", str(tmp_path)],
                              capture_output=True, text=True, check=True, timeout=15)

    script = _function(source, "state_mark_result") + _function(source, "deliver_worker") + r'''
set -euo pipefail
STATE_FILE="$1/state.json"
STATE_DIR="$1"
TMPDIR="$1"
PROBE="$1"
PERSISTENT_DELIVER="$1/missing-headless-helper"
TMUX_TIMEOUT=5
run_to() { shift; "$@"; }
release_delivery_lease() { :; }
log() { :; }
tmux() {
    case "$1" in
        list-sessions) echo ProbeAgent ;;
        capture-pane) echo 'Claude Code' ;;
        display-message) printf '300|$1|ProbeAgent|1700000000|%%1|400\n' ;;
        show-environment) : ;;
        submit-input) cp "$3" "$PROBE/notice-${SHAPE}.txt" ;;
    esac
}
SHAPE=complete deliver_worker "$1/1.signal" ProbeAgent 44060 Sender "fixture" normal 0 "Body text" 0
SHAPE=preview deliver_worker "$1/2.signal" ProbeAgent 44061 Sender "fixture" normal 0 "Body text" 1
SHAPE=fetch deliver_worker "$1/3.signal" ProbeAgent 44062 Sender "fixture" normal 0 "" 0
SHAPE=legacy deliver_worker "$1/4.signal" ProbeAgent mtime-1 Sender "fixture" normal 0 "Body text" 0
'''
    build(script)
    complete = (tmp_path / 'notice-complete.txt').read_text()
    preview = (tmp_path / 'notice-preview.txt').read_text()
    fetch = (tmp_path / 'notice-fetch.txt').read_text()
    legacy = (tmp_path / 'notice-legacy.txt').read_text()
    assert complete.startswith('ORRERY Mail notification: message #44060 from Sender [normal]: fixture. Body (complete; ')
    assert preview.startswith('ORRERY Mail notification: message #44061 from Sender [normal]: fixture. Body preview: ')
    assert preview.endswith(' ... Call the ORRERY Mail fetch_inbox tool to read the rest.')
    assert fetch.startswith('ORRERY Mail notification: message #44062 from Sender [normal]: fixture. Please call the ORRERY Mail fetch_inbox tool to read it.')
    assert legacy.startswith('ORRERY Mail notification: message from Sender [normal]: fixture. Body (complete; ')


@pytest.mark.parametrize("evidence", ["owned_draft", "codex_paste"])
def test_newer_notice_waits_only_for_current_paste_evidence(tmp_path, evidence):
    scripts = _function(WATCHER.read_text(encoding="utf-8"), "state_should_attempt")
    signals = tmp_path / "agents" / "ProbeAgent"
    signals.mkdir(parents=True)
    owner = signals / "747.signal"
    later = signals / "748.signal"
    owner.write_text("{}")
    later.write_text("{}")
    info = owner.stat()
    identity = f"{info.st_dev}:{info.st_ino}:{info.st_mtime_ns}:{info.st_size}"
    now = int(time.time())
    observed = {
        "agent": "ProbeAgent", "msg_key": "747", "last_result": "submit_failed",
        "last_attempt_epoch": now - 40, "editor_handoff_epoch": now - 45,
        "wait_reason": "enter_not_confirmed",
        evidence: {"signal": identity, "observation_ttl": 120},
    }
    if evidence == "codex_paste":
        observed[evidence]["observed"] = now - 40
    state = tmp_path / "state.json"

    def allowed(path):
        script = scripts + 'STATE_FILE="$1"\nRETRY_COOLDOWN=30\nstate_should_attempt ProbeAgent "$2" "$3"\n'
        return subprocess.run(["/bin/bash", "-c", script, "fixture", str(state), path.stem, str(path)],
                              capture_output=True, text=True, timeout=5).returncode == 0

    state.write_text(json.dumps({"ProbeAgent:747": observed}))
    assert allowed(owner)  # Only the existing owner needs to reprobe this pane.
    assert not allowed(later)
    expired = {**observed, "last_attempt_epoch": now - 140,
               evidence: {**observed[evidence], "observed": now - 140}}
    state.write_text(json.dumps({"ProbeAgent:747": expired}))
    assert allowed(later)
    state.write_text(json.dumps({"ProbeAgent:747": {**observed, evidence: None}}))
    assert allowed(later)  # The owner saw the pane change.
    state.write_text(json.dumps({"ProbeAgent:747": observed}))
    owner.unlink()
    assert allowed(later)  # The signal was consumed without a new observation.
