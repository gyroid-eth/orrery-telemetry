"""WSL: keep the distro running while agents work, and only then.

The dashboard keeps one hidden Windows `wsl.exe` running a foreground
anchor while there is work. It releases that client after the grace period.
Other Windows clients can still keep WSL running.

Nothing here reaches Windows: `powershell.exe`, `cmd.exe` and `wslpath` are
fakes, the anchor runs as a local subprocess where `wsl.exe` would start it,
and every state directory is temporary.
"""

from __future__ import annotations

import base64
import json
import os
import pathlib
import re
import shlex
import subprocess
import sys
import threading
import time

import pytest

from dashboard import server, wsl_anchor

ROOT = pathlib.Path(__file__).resolve().parent.parent
ANCHOR = ROOT / "dashboard" / "wsl_anchor.py"
WSLCONFIG = ROOT / "scripts" / "lib" / "wslconfig.py"
INSTALL = ROOT / "scripts" / "install.sh"
DOCTOR = ROOT / "scripts" / "doctor.sh"
INDEX = ROOT / "dashboard" / "index.html"
HAS_PROC = pathlib.Path("/proc/self/stat").exists()


def _script(path: pathlib.Path, body: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(0o755)
    return path


def _wait(predicate, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


def _start_hold(directory: pathlib.Path, nonce: str) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, str(ANCHOR), "hold", str(directory), nonce],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def _want(directory: pathlib.Path, **data) -> None:
    wsl_anchor._write_json(directory / "wanted.json", data)


@pytest.fixture(autouse=True)
def _fast_anchor(monkeypatch):
    monkeypatch.setattr(wsl_anchor, "ANCHOR_POLL_SECONDS", 0.05)


# --- the anchor (runs inside the hidden wsl.exe) -------------------------------

def test_anchor_holds_while_wanted_and_ends_by_itself(tmp_path):
    _want(tmp_path, hold=True, until=time.time() + 60, pids=[])
    proc = _start_hold(tmp_path, "n1")
    try:
        assert _wait(lambda: wsl_anchor._read_json(tmp_path / "anchor.json").get("nonce") == "n1")
        assert wsl_anchor.anchor_running(tmp_path)
        # A second anchor for the same distro gives way at once.
        second = subprocess.run([sys.executable, str(ANCHOR), "hold", str(tmp_path), "n2"], timeout=10)
        assert second.returncode == 0
        assert wsl_anchor._read_json(tmp_path / "anchor.json")["nonce"] == "n1"
        # Release: it ends on its own; nothing kills it.
        _want(tmp_path, hold=False, until=time.time(), pids=[])
        proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
    assert not wsl_anchor.anchor_running(tmp_path)
    assert not (tmp_path / "anchor.json").exists()


def test_an_expired_lease_ends_the_anchor(tmp_path):
    _want(tmp_path, hold=True, until=time.time() - 1, pids=[])
    proc = _start_hold(tmp_path, "n1")
    assert proc.wait(timeout=10) == 0


@pytest.mark.skipif(not HAS_PROC, reason="process start ticks come from /proc (Linux, as in WSL)")
def test_without_the_controller_the_anchor_holds_while_recorded_agents_live(tmp_path):
    agent = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        ticks = wsl_anchor.process_start_ticks(agent.pid)
        # The dashboard died: its lease has run out, but the agent it saw lives.
        _want(tmp_path, hold=True, until=time.time() - 1, pids=[[agent.pid, ticks]])
        proc = _start_hold(tmp_path, "n1")
        time.sleep(0.5)
        assert proc.poll() is None
        agent.kill()
        agent.wait()
        assert proc.wait(timeout=10) == 0
    finally:
        if agent.poll() is None:
            agent.kill()


@pytest.mark.skipif(not HAS_PROC, reason="process start ticks come from /proc (Linux, as in WSL)")
def test_a_recycled_pid_does_not_count(tmp_path):
    pid = os.getpid()
    ticks = wsl_anchor.process_start_ticks(pid)
    assert wsl_anchor.process_matches(pid, ticks)
    assert not wsl_anchor.process_matches(pid, ticks + 1)


# --- the controller (a thread in the dashboard) --------------------------------

class Clock:
    def __init__(self):
        self.now = time.time()

    def __call__(self):
        return self.now


class LocalStarter:
    """Where wsl.exe would run the anchor, run it as a local subprocess."""

    def __init__(self, fail=None):
        self.calls = []
        self.procs = []
        self.fail = fail

    def __call__(self, distro, argv):
        self.calls.append((distro, argv))
        if self.fail:
            return None, self.fail
        self.procs.append(subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        return 4242, ""

    def stop(self):
        for proc in self.procs:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def _controller(tmp_path, work, starter, clock):
    return wsl_anchor.Controller(
        work, tmp_path, "Ubuntu",
        lambda nonce: [sys.executable, str(ANCHOR), "hold", str(tmp_path), nonce],
        starter=starter, clock=clock, sleep_ready=lambda s: time.sleep(0.05),
    )


def test_hold_while_agents_run_then_release_after_the_grace(tmp_path, monkeypatch):
    monkeypatch.setattr(wsl_anchor, "READY_TIMEOUT_SECONDS", 1e9)
    clock, starter = Clock(), LocalStarter()
    work = {"now": ({"agents": 2}, [], True)}
    controller = _controller(tmp_path, lambda: work["now"], starter, clock)
    try:
        status = controller.tick()
        assert status["state"] == "holding"
        assert status["reasons"] == {"agents": 2}
        assert status["windows_pid"] == 4242
        assert starter.calls[0][0] == "Ubuntu"
        # Still working: no second anchor.
        clock.now += 5
        assert controller.tick()["state"] == "holding"
        assert len(starter.calls) == 1
        # Every agent exited: keep holding through the grace period.
        work["now"] = ({"agents": 0}, [], True)
        clock.now += 5
        status = controller.tick()
        assert status["state"] == "releasing" and status["grace_seconds_left"] == 55
        assert wsl_anchor.anchor_running(tmp_path)
        clock.now += wsl_anchor.GRACE_SECONDS
        status = controller.tick()
        assert status["state"] == ("releasing" if status["anchor_running"] else "idle")
        assert wsl_anchor._read_json(tmp_path / "wanted.json")["hold"] is False
        starter.procs[0].wait(timeout=10)  # the anchor ended by itself
        assert not wsl_anchor.anchor_running(tmp_path)
        assert controller.tick()["state"] == "idle"
        assert len(starter.calls) == 1
    finally:
        starter.stop()


def test_release_stays_releasing_until_the_anchor_unlocks(tmp_path):
    clock, starter = Clock(), LocalStarter()
    controller = _controller(tmp_path, lambda: ({}, [], True), starter, clock)
    # An anchor left running across a dashboard restart has no local grace
    # clock. Its Windows PID is recovered from the matching nonce.
    wsl_anchor._write_json(tmp_path / "anchor.json", {"nonce": "fixture"})
    wsl_anchor._write_json(tmp_path / "client.json", {"nonce": "fixture", "windows_pid": 4242, "launcher": "wmi"})
    with (tmp_path / "lock").open("wb") as lock:
        wsl_anchor.fcntl.flock(lock, wsl_anchor.fcntl.LOCK_EX)
        status = controller.tick()
        assert status["state"] == "releasing"
        assert status["grace_seconds_left"] == 0
        assert status["anchor_running"] is True
        assert status["windows_pid"] == 4242
        assert wsl_anchor._read_json(tmp_path / "wanted.json")["hold"] is False

    status = controller.tick()
    assert status["state"] == "idle"
    assert status["anchor_running"] is False
    assert status["windows_pid"] is None
    assert not starter.calls


def test_a_slow_start_publishes_a_fresh_status(tmp_path, monkeypatch):
    directory = tmp_path / "wsl-anchor"
    clock = Clock()
    observed_at = clock.now
    running = False

    def slow_start(_distro, argv):
        nonlocal running
        pending = wsl_anchor._read_json(directory / "status.json")
        assert pending["state"] == "starting"
        assert pending["anchor_running"] is False and pending["windows_pid"] is None
        clock.now += 60
        wsl_anchor._write_json(directory / "anchor.json", {"nonce": argv[-1]})
        running = True
        return 4242, ""

    monkeypatch.setattr(wsl_anchor, "anchor_running", lambda _: running)
    wsl_anchor._write_json(directory / "status.json", {
        "state": "holding", "windows_pid": 5678, "updated": clock.now,
    })
    controller = _controller(directory, lambda: ({"agents": 1}, [], True), slow_start, clock)
    status = controller.tick()
    assert status["observed_at"] == observed_at
    assert status["updated"] == clock.now
    assert status["state"] == "holding" and status["windows_pid"] == 4242
    assert wsl_anchor._read_json(directory / "status.json") == status

    monkeypatch.setenv("AGENTSTACK_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(server, "_is_wsl", lambda: True)
    monkeypatch.setattr(server, "_wsl_anchor_module", lambda: wsl_anchor)
    monkeypatch.setitem(server._WSL_ANCHOR, "controller", controller)
    monkeypatch.setattr(server.time, "time", clock)
    public_status = server.wsl_anchor_status()
    assert public_status["age"] == 0
    assert "observed_at" not in public_status


@pytest.mark.parametrize("receipt", ["missing", "old-launcher", "wrong-nonce", "matching"])
def test_holding_requires_the_ready_nonce_and_detached_pid(tmp_path, monkeypatch, receipt):
    clock = Clock()
    running = False

    def starter(_distro, argv):
        nonlocal running
        running = True
        nonce = argv[-1]
        wsl_anchor._write_json(tmp_path / "anchor.json", {"nonce": nonce, "pid": 101})
        clock.now += wsl_anchor.WINDOWS_START_TIMEOUT_SECONDS
        if receipt == "matching":
            return 4242, ""
        if receipt == "wrong-nonce":
            wsl_anchor._write_json(tmp_path / "client.json", {
                "nonce": "other", "windows_pid": 4242, "launcher": "wmi",
            })
        if receipt == "old-launcher":
            wsl_anchor._write_json(tmp_path / "client.json", {"nonce": nonce, "windows_pid": 4242})
        return None, "powershell.exe printed no PID within 60s"

    monkeypatch.setattr(wsl_anchor, "anchor_running", lambda _: running)
    controller = _controller(tmp_path, lambda: ({"agents": 1}, [], True), starter, clock)
    status = controller.tick()
    assert status["anchor_running"] is True
    if receipt == "matching":
        assert status["state"] == "holding" and status["windows_pid"] == 4242
    else:
        assert status["state"] == "failed" and status["windows_pid"] is None
        assert "no PID" in status["error"]
        assert controller.tick()["state"] == "failed"


def test_nothing_is_started_without_work(tmp_path):
    clock, starter = Clock(), LocalStarter()
    controller = _controller(tmp_path, lambda: ({"agents": 0}, [], True), starter, clock)
    assert controller.tick()["state"] == "idle"
    assert starter.calls == []


def test_a_launch_reservation_or_a_visible_page_alone_is_work(tmp_path, monkeypatch):
    monkeypatch.setattr(wsl_anchor, "READY_TIMEOUT_SECONDS", 1e9)
    for kind in ("reservation", "page"):
        directory = tmp_path / kind
        if kind == "reservation":
            wsl_anchor.reserve(directory, "spawn-1")
        else:
            wsl_anchor.touch_page_lease(directory, "page-1")
        clock, starter = Clock(), LocalStarter()
        controller = _controller(directory, lambda: ({"agents": 0}, [], True), starter, clock)
        try:
            status = controller.tick()
            assert status["state"] == "holding"
            assert status["reasons"] == ({"launching": 1} if kind == "reservation" else {"pages": 1})
            assert len(starter.calls) == 1
        finally:
            starter.stop()
    # Released reservations and closed pages no longer count.
    wsl_anchor.release_reservation(tmp_path / "reservation", "spawn-1")
    wsl_anchor.touch_page_lease(tmp_path / "page", "page-1", release=True)
    assert wsl_anchor.fresh_reservations(tmp_path / "reservation") == 0
    assert wsl_anchor.fresh_leases(tmp_path / "page") == 0


def test_unobservable_work_keeps_the_last_confirmed_hold_and_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(wsl_anchor, "READY_TIMEOUT_SECONDS", 1e9)
    clock, starter = Clock(), LocalStarter()
    work = {"now": ({"agents": 1}, [[4321, 99]], True)}
    controller = _controller(tmp_path, lambda: work["now"], starter, clock)
    try:
        controller.tick()
        # tmux / ps stop answering for longer than the grace period.
        work["now"] = ({}, [], False)
        for _ in range(3):
            clock.now += wsl_anchor.GRACE_SECONDS
            status = controller.tick()
            assert status["state"] == "unknown"
            wanted = wsl_anchor._read_json(tmp_path / "wanted.json")
            assert wanted["hold"] is True and wanted["pids"] == [[4321, 99]]
        assert wsl_anchor.anchor_running(tmp_path)
        # Observation is back and the agent has really exited: normal release.
        work["now"] = ({"agents": 0}, [], True)
        clock.now += 5
        assert controller.tick()["state"] == "releasing"
        clock.now += wsl_anchor.GRACE_SECONDS
        controller.tick()
        assert wsl_anchor._read_json(tmp_path / "wanted.json")["hold"] is False
        starter.procs[0].wait(timeout=10)
        assert controller.tick()["state"] == "idle"
    finally:
        starter.stop()


def test_a_failing_tick_is_reported_not_hidden(tmp_path, monkeypatch):
    def broken():
        raise RuntimeError("ps exploded")

    controller = _controller(tmp_path, broken, LocalStarter(), Clock())
    monkeypatch.setattr(wsl_anchor, "TICK_SECONDS", 0.01)

    def stop_after_one(timeout):
        raise SystemExit

    monkeypatch.setattr(controller.wake, "wait", stop_after_one)
    with pytest.raises(SystemExit):
        controller.run_forever()
    status = wsl_anchor._read_json(tmp_path / "status.json")
    assert status["state"] == "error" and "ps exploded" in status["error"]


def test_a_reservation_waits_for_a_decision_in_progress(tmp_path):
    import threading

    done = threading.Event()
    with wsl_anchor._locked(tmp_path):
        thread = threading.Thread(target=lambda: (wsl_anchor.reserve(tmp_path, "spawn-2"), done.set()))
        thread.start()
        time.sleep(0.3)
        assert not done.is_set()  # blocked while the controller decides
    thread.join(timeout=5)
    assert done.is_set() and wsl_anchor.fresh_reservations(tmp_path) == 1


def test_an_anchor_that_dies_early_is_started_again(tmp_path, monkeypatch):
    monkeypatch.setattr(wsl_anchor, "READY_TIMEOUT_SECONDS", 1e9)
    clock, starter = Clock(), LocalStarter()
    controller = _controller(tmp_path, lambda: ({"agents": 1}, [], True), starter, clock)
    try:
        controller.tick()
        starter.procs[0].kill()
        starter.procs[0].wait()
        clock.now += 5
        assert controller.tick()["state"] == "holding"
        assert len(starter.calls) == 2
    finally:
        starter.stop()


def test_a_failed_start_is_reported_and_retries_are_bounded(tmp_path):
    clock, starter = Clock(), LocalStarter(fail="powershell.exe is not reachable (Windows interop off?)")
    controller = _controller(tmp_path, lambda: ({"agents": 1}, [], True), starter, clock)
    for _ in range(5):
        status = controller.tick()
        clock.now += 5
    assert status["state"] == "failed"
    assert "interop" in status["error"]
    assert len(starter.calls) == wsl_anchor.MAX_START_FAILURES
    clock.now += wsl_anchor.RETRY_AFTER_FAILURE_SECONDS
    controller.tick()
    assert len(starter.calls) == wsl_anchor.MAX_START_FAILURES + 1


def test_the_windows_pid_is_shown_even_when_ready_came_late(tmp_path, monkeypatch):
    monkeypatch.setattr(wsl_anchor, "READY_TIMEOUT_SECONDS", 0)  # ready "times out"
    clock, starter = Clock(), LocalStarter()
    controller = _controller(tmp_path, lambda: ({"agents": 1}, [], True), starter, clock)
    try:
        controller.tick()
        assert _wait(lambda: wsl_anchor.anchor_running(tmp_path))
        clock.now += 5
        status = controller.tick()
        assert status["state"] == "holding" and status["windows_pid"] == 4242
        # A new dashboard finds the same client on record.
        fresh = _controller(tmp_path, lambda: ({"agents": 1}, [], True), starter, clock)
        assert fresh.tick()["windows_pid"] == 4242
    finally:
        starter.stop()


def test_an_anchor_that_never_reports_ready_is_a_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(wsl_anchor, "READY_TIMEOUT_SECONDS", 0)
    clock = Clock()
    controller = _controller(tmp_path, lambda: ({"agents": 1}, [], True), lambda d, a: (7, ""), clock)
    status = controller.tick()
    assert status["state"] == "failed"
    assert "ready" in status["error"]


def test_page_leases_and_reservations_expire(tmp_path):
    wsl_anchor.touch_page_lease(tmp_path, "page-x")
    wsl_anchor.reserve(tmp_path, "spawn-x")
    now = time.time()
    assert wsl_anchor.fresh_leases(tmp_path, now) == 1
    assert wsl_anchor.fresh_leases(tmp_path, now + wsl_anchor.PAGE_LEASE_SECONDS + 1) == 0
    assert wsl_anchor.fresh_reservations(tmp_path, now) == 1
    assert wsl_anchor.fresh_reservations(tmp_path, now + wsl_anchor.RESERVATION_SECONDS + 1) == 0
    assert not wsl_anchor.touch_page_lease(tmp_path, "../escape")


def test_the_anchor_keeps_the_last_readable_wishes_and_unknown_processes():
    now = time.time()
    original = wsl_anchor.process_state
    try:
        wsl_anchor.process_state = lambda pid, ticks: "unknown"
        assert wsl_anchor.keep_holding({"hold": False, "until": now, "pids": [[1, 2]]}, now)
        wsl_anchor.process_state = lambda pid, ticks: "dead"
        assert not wsl_anchor.keep_holding({"hold": False, "until": now, "pids": [[1, 2]]}, now)
    finally:
        wsl_anchor.process_state = original


def test_an_unreadable_wanted_file_does_not_end_the_anchor(tmp_path):
    _want(tmp_path, hold=True, until=time.time() + 60, pids=[])
    proc = _start_hold(tmp_path, "n1")
    try:
        assert _wait(lambda: wsl_anchor._read_json(tmp_path / "anchor.json").get("nonce") == "n1")
        (tmp_path / "wanted.json").write_text("{not json", encoding="utf-8")
        time.sleep(2.5)  # more than one poll of the subprocess
        assert proc.poll() is None
        _want(tmp_path, hold=False, until=time.time(), pids=[])
        assert proc.wait(timeout=10) == 0
    finally:
        if proc.poll() is None:
            proc.kill()


# --- starting the Windows client ------------------------------------------------

def test_the_powershell_starts_a_hidden_foreground_wsl_exe():
    script = wsl_anchor.start_script("Example Ubuntu", ["/usr/bin/python3", "/a b/wsl_anchor.py", "hold", "/s", "n"])
    assert "Invoke-CimMethod -ClassName Win32_Process -MethodName Create" in script
    assert "ShowWindow=[uint16]0" in script and "CreateFlags=[uint32]16" in script
    assert "ProcessStartupInformation = $startup" in script
    assert "$p.ReturnValue -ne 0" in script
    assert "wsl.exe" in script
    assert "$ProgressPreference = 'SilentlyContinue'" in script
    assert 'WriteLine("ORRERY_WSL_PID=$($p.ProcessId)")' in script
    payload = re.search(r"FromBase64String\('([^']+)'\)", script).group(1)
    assert base64.b64decode(payload).decode() == '-d "Example Ubuntu" --exec /usr/bin/python3 "/a b/wsl_anchor.py" hold /s n'
    for forbidden in ("Start-Process", "--shutdown", "--terminate", ".wslconfig"):
        assert forbidden not in script


def test_start_windows_client_reads_the_pid_and_refuses_unsafe_arguments(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    _script(bin_dir / "powershell.exe", 'echo ORRERY_WSL_PID=31337\n')
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.setattr(wsl_anchor, "interop_env", lambda: {"WSL_INTEROP": "/fixture/interop"})
    assert wsl_anchor.start_windows_client("Ubuntu", ["/usr/bin/python3", "x"]) == (31337, "")
    assert wsl_anchor.start_windows_client("Ubuntu", ["/home/a b/python3"]) == (31337, "")
    pid, error = wsl_anchor.start_windows_client("Ubuntu", ["bad\nargument"])
    assert pid is None and "invalid" in error
    _script(bin_dir / "powershell.exe", "echo boom >&2\nexit 1\n")
    pid, error = wsl_anchor.start_windows_client("Ubuntu", ["x"])
    assert pid is None and "boom" in error


def test_start_windows_client_waits_for_slow_powershell_and_recovers_a_published_pid(monkeypatch):
    import subprocess

    cli_xml = b"#< CLIXML\r\n<Objs>Preparing modules for first use.</Objs>\r\n"
    monkeypatch.setattr(wsl_anchor, "_powershell", lambda: "/fixture/powershell.exe")
    monkeypatch.setattr(wsl_anchor, "interop_env", lambda: {"WSL_INTEROP": "/fixture/interop"})

    def slow_powershell(argv, *, timeout, **kwargs):
        assert timeout >= 60  # Cold PowerShell exceeded the former 30-second deadline.
        return subprocess.CompletedProcess(argv, 0, cli_xml + b"ORRERY_WSL_PID=31337\r\n", cli_xml)

    monkeypatch.setattr(wsl_anchor.subprocess, "run", slow_powershell)
    assert wsl_anchor.start_windows_client("TestDistro", ["hold"]) == (31337, "")

    def linger_after_pid(argv, *, timeout, **kwargs):
        raise subprocess.TimeoutExpired(argv, timeout, output=cli_xml + b"ORRERY_WSL_PID=31337\r\n")

    monkeypatch.setattr(wsl_anchor.subprocess, "run", linger_after_pid)
    assert wsl_anchor.start_windows_client("TestDistro", ["hold"]) == (31337, "")

    def timeout_before_pid(argv, *, timeout, **kwargs):
        raise subprocess.TimeoutExpired(argv, timeout, output=cli_xml + b"ORRERY_WSL_PID=31")

    monkeypatch.setattr(wsl_anchor.subprocess, "run", timeout_before_pid)
    assert wsl_anchor.start_windows_client("TestDistro", ["hold"]) == (
        None, "powershell.exe printed no PID within 60s",
    )


@pytest.fixture
def interop_sockets(tmp_path, monkeypatch):
    from types import SimpleNamespace

    sockets = [tmp_path / name for name in ("123_interop", "456_interop")]
    for age, socket in enumerate(sockets, start=1):
        socket.touch()
        os.utime(socket, (age, age))
    older, newer = map(str, sockets)
    monkeypatch.setattr(wsl_anchor, "_interop_selections", {})
    monkeypatch.delenv("WSL_INTEROP", raising=False)
    monkeypatch.setattr(wsl_anchor, "_windows_system_program", lambda path: "/fixture/cmd.exe")
    monkeypatch.setattr(wsl_anchor, "_powershell", lambda: "/fixture/powershell.exe")

    original = wsl_anchor.interop_env
    monkeypatch.setattr(wsl_anchor, "interop_env", lambda: original(str(tmp_path)))
    calls = []
    dead = set()

    def run(argv, *, env, timeout, **kwargs):
        assert argv == ["/fixture/cmd.exe", "/d", "/c", "exit"]
        assert 1 <= timeout <= 2
        path = env["WSL_INTEROP"]
        calls.append(path)
        if path in dead:
            raise subprocess.TimeoutExpired(argv, timeout)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(wsl_anchor.subprocess, "run", run)
    return SimpleNamespace(older=older, newer=newer, calls=calls, dead=dead)


def test_interop_checks_newest_and_falls_back_to_working_older_socket(interop_sockets, monkeypatch):
    sockets = interop_sockets
    sockets.dead.add(sockets.newer)
    monkeypatch.setenv("WSL_INTEROP", sockets.newer)
    assert wsl_anchor.interop_env()["WSL_INTEROP"] == sockets.older
    assert wsl_anchor.interop_env()["WSL_INTEROP"] == sockets.older
    assert sockets.calls == [sockets.newer, sockets.older]
    assert os.environ["WSL_INTEROP"] == sockets.newer


def test_interop_all_dead_returns_reason_without_launching_powershell(interop_sockets):
    sockets = interop_sockets
    sockets.dead.update((sockets.older, sockets.newer))
    with pytest.raises(wsl_anchor.InteropUnavailable, match="No usable Windows interop socket"):
        wsl_anchor.interop_env()
    assert wsl_anchor.start_windows_client("Ubuntu", ["hold"]) == (
        None, "No usable Windows interop socket. Open a WSL terminal and try again.",
    )
    assert sockets.calls == [sockets.newer, sockets.older]


def test_interop_reselects_after_cached_socket_stops_working(interop_sockets, monkeypatch):
    sockets = interop_sockets
    assert wsl_anchor.interop_env()["WSL_INTEROP"] == sockets.newer
    sockets.dead.add(sockets.newer)
    probe = wsl_anchor.subprocess.run

    def run(argv, *, env, timeout, **kwargs):
        if argv[0] == "/fixture/powershell.exe":
            assert env["WSL_INTEROP"] == sockets.newer
            return subprocess.CompletedProcess(argv, 1, b"", b"accept4 failed 110")
        return probe(argv, env=env, timeout=timeout, **kwargs)

    monkeypatch.setattr(wsl_anchor.subprocess, "run", run)
    pid, error = wsl_anchor.start_windows_client("Ubuntu", ["hold"])
    assert pid is None and "accept4 failed 110" in error
    assert wsl_anchor.interop_env()["WSL_INTEROP"] == sockets.older
    assert sockets.calls == [sockets.newer, sockets.newer, sockets.older]


def test_interop_reselects_when_cached_socket_disappears(interop_sockets):
    sockets = interop_sockets
    assert wsl_anchor.interop_env()["WSL_INTEROP"] == sockets.newer
    pathlib.Path(sockets.newer).unlink()
    assert wsl_anchor.interop_env()["WSL_INTEROP"] == sockets.older
    assert sockets.calls == [sockets.newer, sockets.older]


def test_interop_rechecks_the_order_when_the_cache_expires(interop_sockets, monkeypatch):
    from types import SimpleNamespace

    clock = SimpleNamespace(now=1)
    monkeypatch.setattr(wsl_anchor, "time", SimpleNamespace(monotonic=lambda: clock.now))
    sockets = interop_sockets
    sockets.dead.add(sockets.newer)
    assert wsl_anchor.interop_env()["WSL_INTEROP"] == sockets.older
    sockets.dead.clear()
    assert wsl_anchor.interop_env()["WSL_INTEROP"] == sockets.older
    clock.now += wsl_anchor.INTEROP_CACHE_SECONDS
    assert wsl_anchor.interop_env()["WSL_INTEROP"] == sockets.newer
    assert sockets.calls == [sockets.newer, sockets.older, sockets.newer]


SESSION_ID_ARGV = ["/fixture/powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive",
                    "-Command", "[System.Diagnostics.Process]::GetCurrentProcess().SessionId"]


def test_interactive_interop_prefers_a_non_session_zero_socket(monkeypatch, tmp_path):
    newer = tmp_path / "2_interop"  # the user's desktop (Session 2)
    older = tmp_path / "1_interop"  # a service/SSH login (Session 0)
    for age, socket in enumerate((older, newer), start=1):
        socket.touch()
        os.utime(socket, (age, age))
    monkeypatch.setattr(wsl_anchor, "_interop_selections", {})
    monkeypatch.delenv("WSL_INTEROP", raising=False)
    monkeypatch.setattr(wsl_anchor, "_powershell", lambda: "/fixture/powershell.exe")

    def run(argv, *, env, timeout, **kwargs):
        assert argv == SESSION_ID_ARGV
        assert timeout == wsl_anchor.INTEROP_INTERACTIVE_PROBE_SECONDS
        # The measured Session 0 socket leaves SESSIONNAME unexpanded.
        session = "%SESSIONNAME%" if env["WSL_INTEROP"] == str(older) else "2"
        return subprocess.CompletedProcess(argv, 0, session + "\r\n", "")

    monkeypatch.setattr(wsl_anchor.subprocess, "run", run)
    assert wsl_anchor.interop_env(str(tmp_path), interactive=True)["WSL_INTEROP"] == str(newer)


def test_interactive_interop_reports_when_every_socket_is_session_zero(monkeypatch, tmp_path):
    sockets = [tmp_path / name for name in ("2_interop", "1_interop")]
    for age, socket in enumerate(sockets, start=1):
        socket.touch()
        os.utime(socket, (age, age))
    monkeypatch.setattr(wsl_anchor, "_interop_selections", {})
    monkeypatch.delenv("WSL_INTEROP", raising=False)
    monkeypatch.setattr(wsl_anchor, "_powershell", lambda: "/fixture/powershell.exe")
    calls = []

    def run(argv, *, env, timeout, **kwargs):
        calls.append(env["WSL_INTEROP"])
        return subprocess.CompletedProcess(argv, 0, "0\r\n", "")

    monkeypatch.setattr(wsl_anchor.subprocess, "run", run)
    with pytest.raises(wsl_anchor.InteropUnavailable) as error:
        wsl_anchor.interop_env(str(tmp_path), interactive=True)
    assert "desktop" in str(error.value) and "Session 0" in str(error.value)
    assert calls == [str(socket) for socket in reversed(sockets)]


@pytest.fixture
def no_desktop(monkeypatch, tmp_path):
    """Two service sockets. `hang` holds a probe until it is set; `desktop` names a socket that reaches the screen."""
    from types import SimpleNamespace
    state = SimpleNamespace(calls=[], hang=threading.Event(), started=threading.Event(), desktop=None, now=1000.0)
    state.hang.set()
    for age, name in enumerate(("1_interop", "2_interop"), start=1):
        (tmp_path / name).touch()
        os.utime(tmp_path / name, (age, age))
    monkeypatch.setattr(wsl_anchor, "_interop_selections", {}, raising=False)
    monkeypatch.setattr(wsl_anchor, "_interop_selection", None, raising=False)
    monkeypatch.delenv("WSL_INTEROP", raising=False)
    monkeypatch.setattr(wsl_anchor, "_powershell", lambda: "/fixture/powershell.exe")
    monkeypatch.setattr(wsl_anchor, "_windows_system_program", lambda name: "/fixture/" + name)
    monkeypatch.setattr(wsl_anchor.time, "monotonic", lambda: state.now)

    def run(argv, *, env, **kwargs):
        if "cmd.exe" in argv[0]:
            return subprocess.CompletedProcess(argv, 0, "", "")
        state.calls.append(pathlib.Path(env["WSL_INTEROP"]).name)
        state.started.set()
        assert state.hang.wait(5)
        return subprocess.CompletedProcess(argv, 0, "2" if env["WSL_INTEROP"] == state.desktop else "0", "")

    monkeypatch.setattr(wsl_anchor.subprocess, "run", run)

    def look(**options):
        try:
            return wsl_anchor.interop_env(str(tmp_path), **options)["WSL_INTEROP"]
        except wsl_anchor.InteropUnavailable:
            return None

    state.look = look
    state.root = tmp_path
    yield state
    state.hang.set()


def test_no_desktop_is_remembered_until_a_new_terminal_opens(no_desktop):
    assert no_desktop.look(interactive=True) is None and len(no_desktop.calls) == 2
    no_desktop.now += 25
    assert no_desktop.look(interactive=True) is None and len(no_desktop.calls) == 2
    no_desktop.desktop = str(no_desktop.root / "3_interop")
    pathlib.Path(no_desktop.desktop).touch()
    assert no_desktop.look(interactive=True) == no_desktop.desktop  # At once, not after the wait.


def test_a_socket_that_recovers_is_found_without_a_new_terminal(no_desktop):
    assert no_desktop.look(interactive=True) is None
    no_desktop.desktop = str(no_desktop.root / "2_interop")
    no_desktop.now += 31
    assert no_desktop.look(interactive=True) == no_desktop.desktop


def test_only_one_caller_waits_for_a_socket_that_does_not_answer(no_desktop):
    assert no_desktop.look(interactive=True) is None
    no_desktop.now += 31
    no_desktop.started.clear()
    no_desktop.hang.clear()
    first = threading.Thread(target=no_desktop.look, kwargs={"interactive": True})
    first.start()
    assert no_desktop.started.wait(5)
    answers = []
    others = threading.Thread(target=lambda: answers.extend((
        no_desktop.look(interactive=True), no_desktop.look())), daemon=True)
    others.start()
    others.join(3)
    # The desktop is still unknown, and a caller that needs no desktop goes on.
    assert answers == [None, str(no_desktop.root / "2_interop")]
    no_desktop.hang.set()
    first.join(5)
    assert len(no_desktop.calls) == 4


@pytest.fixture
def restart(no_desktop, monkeypatch, tmp_path):
    """Forget everything in memory, as a new process does, and continue from the saved answer."""
    monkeypatch.setattr(wsl_anchor, "_interop_file", None)
    monkeypatch.setattr(wsl_anchor, "_boot_id", lambda: "boot-1")
    saved = tmp_path / "state" / "interop.json"

    def start():
        wsl_anchor._interop_selections.clear()
        wsl_anchor.keep_interop_answer(saved)

    start()
    start.saved = saved
    return start


def test_a_restarted_dashboard_does_not_wait_for_an_answer_it_had(no_desktop, restart):
    assert no_desktop.look(interactive=True) is None and len(no_desktop.calls) == 2
    restart()
    assert no_desktop.look(interactive=True) is None and len(no_desktop.calls) == 2
    # An older answer is looked up again by one caller, and the others go on with it.
    no_desktop.now += 31
    restart()
    no_desktop.started.clear()
    no_desktop.hang.clear()
    first = threading.Thread(target=no_desktop.look, kwargs={"interactive": True})
    first.start()
    assert no_desktop.started.wait(5)
    answers = []
    other = threading.Thread(target=lambda: answers.append(no_desktop.look(interactive=True)), daemon=True)
    other.start()
    other.join(3)
    assert answers == [None]
    # A desktop that is reachable by now is found by that look.
    no_desktop.desktop = str(no_desktop.root / "1_interop")
    no_desktop.hang.set()
    first.join(5)
    assert no_desktop.look(interactive=True) == no_desktop.desktop
    restart()
    count = len(no_desktop.calls)
    assert no_desktop.look(interactive=True) == no_desktop.desktop and len(no_desktop.calls) == count


@pytest.mark.parametrize("change", ("boot", "terminal", "damaged", "failed", "replaced"))
def test_a_saved_desktop_answer_that_no_longer_holds_is_not_used(no_desktop, restart, monkeypatch, change):
    reachable = str(no_desktop.root / "2_interop")
    if change in ("failed", "replaced"):
        no_desktop.desktop = reachable
    no_desktop.look(interactive=True)
    count = len(no_desktop.calls)
    if change == "boot":
        monkeypatch.setattr(wsl_anchor, "_boot_id", lambda: "another")
    elif change == "terminal":
        reachable = str(no_desktop.root / "3_interop")
        pathlib.Path(reachable).touch()
    elif change == "damaged":
        restart.saved.write_text('{"boot": "x", "source": 1}')
    elif change == "failed":
        wsl_anchor.invalidate_interop(reachable)
    else:
        pathlib.Path(reachable).unlink()
        pathlib.Path(reachable).touch()
    no_desktop.desktop = reachable
    restart()
    assert no_desktop.look(interactive=True) == reachable and len(no_desktop.calls) > count


def test_the_dashboard_looks_again_behind_a_saved_desktop_answer(no_desktop, monkeypatch, tmp_path):
    anchor = server.chrome_readiness._windows_anchor()
    looked = threading.Event()
    monkeypatch.setitem(anchor, "_interop_file", None)
    monkeypatch.setitem(anchor, "_interop_selections", {})
    monkeypatch.setitem(anchor, "_boot_id", lambda: "boot-1")
    monkeypatch.setitem(anchor, "interop_env", lambda **options: options == {"interactive": True} and looked.set())
    monkeypatch.setenv("AGENTSTACK_RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(server, "_is_wsl", lambda: False)
    server._continue_wsl_interop()
    assert anchor["_interop_file"] is None
    monkeypatch.setattr(server, "_is_wsl", lambda: True)
    server._continue_wsl_interop()  # Nothing is saved yet: no Windows program starts for it.
    assert anchor["_interop_file"] == tmp_path / "runtime" / "wsl-anchor" / "interop.json"
    assert not looked.wait(.2)
    anchor["_save_interop_answer"](anchor["_InteropSelection"](("/fixture", "", True), 1.0, error="no desktop"))
    server._continue_wsl_interop()
    assert looked.wait(5) and anchor["_interop_selections"][True].error == "no desktop"


# --- what counts as work, in the dashboard --------------------------------------

def _fake_tmux_run(outputs):
    """Dashboard tmux transport stand-in, keyed by tmux subcommand."""
    from types import SimpleNamespace

    def run(argv, **kwargs):
        result = outputs[argv[0]]
        if isinstance(result, Exception):
            raise result
        return SimpleNamespace(**result)

    return run


def test_work_counts_live_agent_processes_not_recorders(monkeypatch):
    sep = server.SEP
    panes = "\n".join([
        f"RedCurie{sep}100",       # claude running (maybe waiting for approval)
        f"BlueBohr{sep}200",       # codex running
        f"GreyDirac{sep}300",      # agent exited: only a shell left (a recorder may be attached)
        f"mail-watcher{sep}400",   # infra
        f"warm-opus{sep}500",      # warm-up pool
    ])
    names = {100: "bash", 101: "claude", 200: "bash", 201: "codex", 300: "bash",
             400: "bash", 401: "claude", 500: "bash", 501: "claude"}
    children = {100: [101], 200: [201], 400: [401], 500: [501]}
    monkeypatch.setattr(server, "_tmux_run", _fake_tmux_run({"list-panes": {"returncode": 0, "stdout": panes, "stderr": ""}}))
    monkeypatch.setattr(server, "_process_tree_snapshot", lambda: (names, children))
    monkeypatch.setattr(wsl_anchor, "process_start_ticks", lambda pid: pid * 10)
    monkeypatch.setattr(server, "_wsl_anchor_module", lambda: wsl_anchor)
    reasons, pids, known = server._wsl_anchor_work()
    assert known and reasons == {"agents": 2}
    assert sorted(pids) == [[101, 1010], [201, 2010]]
    assert "list-clients" not in server._wsl_anchor_work.__code__.co_consts


def test_work_counts_the_claude_npm_entrypoint_but_not_other_node(tmp_path, monkeypatch):
    proc = tmp_path / "proc"
    for pid in (101, 102):
        (proc / str(pid)).mkdir(parents=True)
    cli = tmp_path / "node_modules/@anthropic-ai/claude-code/cli.js"
    cli.parent.mkdir(parents=True)
    cli.touch()
    shim = tmp_path / "claude"
    shim.symlink_to(cli)
    (proc / "101/cmdline").write_bytes(b"/usr/bin/node\0/fixture/dev-server.js\0")
    (proc / "102/cmdline").write_bytes(b"/usr/bin/node\0" + os.fsencode(shim) + b"\0")
    monkeypatch.setattr(server, "Path", lambda path: proc if path == "/proc" else pathlib.Path(path))
    names = {100: "bash", 101: "node", 102: "node"}
    children = {100: [101]}
    monkeypatch.setattr(server, "_tmux_run", _fake_tmux_run({"list-panes": {
        "returncode": 0, "stdout": f"fixture{server.SEP}100", "stderr": "",
    }}))
    monkeypatch.setattr(server, "_process_tree_snapshot", lambda: (names, children))
    monkeypatch.setattr(server, "_wsl_anchor_module", lambda: wsl_anchor)
    monkeypatch.setattr(wsl_anchor, "process_start_ticks", lambda pid: pid * 10)
    assert server._wsl_anchor_work() == ({"agents": 0}, [], True)
    children[100] = [102, 101]  # The unrelated Node is visited first.
    assert server._wsl_anchor_work() == ({"agents": 1}, [[102, 1020]], True)


@pytest.mark.parametrize("program,comm,cmdline", [
    ("dsh", "node", "node /fixture/node_modules/@deepseek-ai/dsh/lib/bin.js"),
    ("hermes", "python3", "python3 -m hermes_cli.main"),
])
def test_work_counts_dsh_and_hermes_without_other_agents(monkeypatch, program, comm, cmdline):
    from types import SimpleNamespace

    server._NATIVE_COMMAND_CACHE.clear()
    names = {100: "bash", 101: comm}
    children = {100: [101]}
    monkeypatch.setattr(server, "_tmux_run", _fake_tmux_run({"list-panes": {
        "returncode": 0, "stdout": f"fixture{server.SEP}100", "stderr": "",
    }}))
    monkeypatch.setattr(server, "_process_tree_snapshot", lambda: (names, children))
    monkeypatch.setattr(server, "_wsl_anchor_module", lambda: wsl_anchor)
    monkeypatch.setattr(wsl_anchor, "process_start_ticks", lambda pid: pid * 10)
    monkeypatch.setattr(server.subprocess, "run",
                        lambda *a, **k: SimpleNamespace(returncode=0, stdout=cmdline))
    reasons, pids, known = server._wsl_anchor_work()
    assert known and reasons == {"agents": 1}, program
    assert pids == [[101, 1010]]


def test_work_that_cannot_be_observed_is_unknown_not_empty(monkeypatch):
    import subprocess as sp

    monkeypatch.setattr(server, "_wsl_anchor_module", lambda: wsl_anchor)
    sep = server.SEP
    # No tmux server: nothing can be running in it (known, empty).
    for err in ("no server running on /tmp/tmux-1000/default\n",
                "error connecting to /tmp/tmux-1000/default (No such file or directory)\n"):
        monkeypatch.setattr(server, "_tmux_run", _fake_tmux_run({"list-panes": {
            "returncode": 1, "stdout": "", "stderr": err}}))
        assert server._wsl_anchor_work() == ({"agents": 0}, [], True)
    # A socket that cannot be opened, or tmux missing right now: unknown.
    monkeypatch.setattr(server, "_tmux_run", _fake_tmux_run({"list-panes": {
        "returncode": 1, "stdout": "", "stderr": "error connecting to /tmp/tmux-1000/default (Permission denied)\n"}}))
    assert server._wsl_anchor_work()[2] is False
    monkeypatch.setattr(server, "_tmux_run", _fake_tmux_run({"list-panes": FileNotFoundError("tmux")}))
    assert server._wsl_anchor_work()[2] is False
    # tmux fails or hangs: unknown.
    monkeypatch.setattr(server, "_tmux_run", _fake_tmux_run({"list-panes": {
        "returncode": 1, "stdout": "", "stderr": "lost server"}}))
    assert server._wsl_anchor_work()[2] is False
    monkeypatch.setattr(server, "_tmux_run", _fake_tmux_run({"list-panes": sp.TimeoutExpired("tmux", 5)}))
    assert server._wsl_anchor_work()[2] is False
    # tmux answers but ps does not: unknown.
    monkeypatch.setattr(server, "_tmux_run", _fake_tmux_run({"list-panes": {
        "returncode": 0, "stdout": f"RedCurie{sep}100", "stderr": ""}}))
    monkeypatch.setattr(server, "_process_tree_snapshot", lambda: None)
    assert server._wsl_anchor_work()[2] is False


class FakeController:
    def __init__(self, directory):
        self.dir = directory
        self.wake = __import__("threading").Event()
        self.settled_calls = []

    answer = {"state": "holding"}

    def settled(self, since, timeout):
        # The reservation exists before the controller is asked to decide.
        self.settled_calls.append(wsl_anchor.fresh_reservations(self.dir))
        return self.answer


def test_a_dashboard_launch_is_reserved_before_it_starts_and_released_after(tmp_path, monkeypatch):
    fake = FakeController(tmp_path)
    monkeypatch.setitem(server._WSL_ANCHOR, "controller", fake)
    monkeypatch.setattr(server, "_wsl_anchor_module", lambda: wsl_anchor)
    seen = []

    def sync_spawn(payload):
        seen.append(wsl_anchor.fresh_reservations(tmp_path))
        return {"ok": True, "name": "RedCurie"}

    monkeypatch.setattr(server, "do_spawn", sync_spawn)
    result = server.do_spawn_held({})
    assert result["ok"] and result["wsl_hold"] == {"ok": True, "state": "holding"}
    assert fake.settled_calls == [1] and seen == [1]
    assert wsl_anchor.fresh_reservations(tmp_path) == 0
    # A failed launch releases it too.
    monkeypatch.setattr(server, "do_spawn", lambda payload: {"ok": False, "error": "boom"})
    server.do_spawn_held({})
    assert wsl_anchor.fresh_reservations(tmp_path) == 0


def test_a_hold_that_did_not_start_is_reported_with_the_launch(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "_wsl_anchor_module", lambda: wsl_anchor)
    monkeypatch.setattr(server, "do_spawn", lambda payload: {"ok": True, "child_name": "RedCurie"})
    for answer in ({"state": "failed", "error": "powershell.exe is not reachable"},
                   {"state": "timeout", "error": "the WSL hold did not start in time"}):
        fake = FakeController(tmp_path)
        fake.answer = answer
        monkeypatch.setitem(server._WSL_ANCHOR, "controller", fake)
        hold = server.do_spawn_held({})["wsl_hold"]
        assert hold["ok"] is False and hold["state"] == answer["state"]
        assert answer["error"] in hold["error"] and "Ubuntu window" in hold["hint"]


def test_dry_run_skips_the_hold_and_reservation_failure_keeps_launching(tmp_path, monkeypatch):
    fake = FakeController(tmp_path / "file" / "state")
    fake.dir.parent.write_text("not a directory")
    monkeypatch.setitem(server._WSL_ANCHOR, "controller", fake)
    monkeypatch.setattr(server, "_wsl_anchor_module", lambda: wsl_anchor)
    monkeypatch.setattr(server, "do_spawn", lambda payload: {"ok": True})

    assert server.do_spawn_held({"dry_run": True}) == {"ok": True}
    result = server.do_spawn_held({})
    assert result["ok"]
    assert result["wsl_hold"]["state"] == "failed"
    assert "cannot reserve" in result["wsl_hold"]["error"]
    assert fake.settled_calls == []


def test_a_status_from_before_the_launch_is_not_its_answer(tmp_path):
    wsl_anchor._write_json(tmp_path / "status.json", {"state": "holding", "updated": time.time() - 30})
    assert wsl_anchor.wait_settled(tmp_path, time.time(), 0.3)["state"] == "timeout"
    since = time.time()
    wsl_anchor._write_json(tmp_path / "status.json", {"state": "failed", "error": "x", "updated": since + 0.01})
    assert wsl_anchor.wait_settled(tmp_path, since, 1)["state"] == "failed"
    wsl_anchor._write_json(tmp_path / "status.json", {
        "state": "holding", "observed_at": since - 1, "updated": since + 0.01,
    })
    assert wsl_anchor.wait_settled(tmp_path, since, 0)["state"] == "timeout"


def test_a_real_async_launch_keeps_its_reservation_until_it_settles(tmp_path, monkeypatch):
    """Run the real do_spawn with stand-ins for external dependencies."""
    import threading
    from types import SimpleNamespace
    from unittest import mock

    fake = FakeController(tmp_path / "state")
    launcher = _script(tmp_path / "spawn_child.sh", "exit 0\n")
    release, done = threading.Event(), threading.Event()

    class Proc:
        pid = 4321

        def wait(self, timeout=None):
            release.wait(5)
            return 0

        def poll(self):
            return 0 if release.is_set() else None

    def mcp(method, args, timeout=15):
        if method == "register_agent":
            return {"ok": True, "data": {"id": 73, "name": "QuietCurie", "registration_token": "fake"}}
        return {"ok": True, "data": {}}

    real_record = server._spawn_launch_record

    def record(name, result):
        real_record(name, result)
        if not result.get("pending"):
            done.set()

    monkeypatch.setattr(server, "_wsl_anchor_module", lambda: wsl_anchor)
    monkeypatch.setitem(server._WSL_ANCHOR, "controller", fake)
    with mock.patch.multiple(server, SPAWN_SCRIPT=str(launcher), RUNTIME_DIR=str(tmp_path / "runtime"),
                             HERE=str(tmp_path), ANNOT_PATH=str(tmp_path / "annotations.json"),
                             LEGACY_ANNOT_PATH=str(tmp_path / "legacy.json")), \
            mock.patch.object(server, "_project_key", return_value="/project"), \
            mock.patch.object(server, "_spawn_name_status", return_value="available"), \
            mock.patch.object(server, "_bind_claude_child_cli_path", return_value="/fake/claude"), \
            mock.patch.object(server, "_mcp_call", side_effect=mcp), \
            mock.patch.object(server.subprocess, "Popen", return_value=Proc()), \
            mock.patch.object(server, "_tmux_run", return_value=SimpleNamespace(returncode=0, stdout="", stderr="")), \
            mock.patch.object(server, "_spawn_launch_record", side_effect=record), \
            mock.patch.dict(server._SPAWN_LAUNCHES, {}, clear=True):
        result = server.do_spawn_held({"standalone": True, "name": "QuietCurie", "task": "work",
                                       "dir": str(tmp_path), "async": True})
        assert result.get("pending") is True and result.get("child_name") == "QuietCurie", result
        assert fake.settled_calls == [1]
        # The launcher is still running: the reservation must still be there.
        assert wsl_anchor.fresh_reservations(fake.dir) == 1
        release.set()
        assert done.wait(10)
    assert wsl_anchor.fresh_reservations(fake.dir) == 0


def test_page_lease_endpoint(tmp_path, monkeypatch):
    fake = FakeController(tmp_path)
    monkeypatch.setitem(server._WSL_ANCHOR, "controller", fake)
    monkeypatch.setattr(server, "_wsl_anchor_module", lambda: wsl_anchor)
    assert server.wsl_anchor_page_lease({"id": "abc123"})["ok"]
    assert wsl_anchor.fresh_leases(tmp_path) == 1 and fake.wake.is_set()
    assert server.wsl_anchor_page_lease({"id": "abc123", "release": True})["ok"]
    assert wsl_anchor.fresh_leases(tmp_path) == 0
    assert not server.wsl_anchor_page_lease({"id": "../x"})["ok"]
    monkeypatch.setitem(server._WSL_ANCHOR, "controller", None)
    assert server.wsl_anchor_page_lease({"id": "abc123"}) == {"ok": True, "active": False}


def test_shell_launchers_reserve_before_starting():
    for name, marker in (("agent-start", 'SESSION="pending-$$"'), ("agent-start-codex", 'SESSION="codex-pending-$$"')):
        text = (ROOT / "bin" / name).read_text(encoding="utf-8")
        assert text.index("ags_wsl_reserve_launch agent-start") > text.index(marker)
        assert text.index("ags_wsl_reserve_launch agent-start") < text.index("new-session")


def _reserve_cli(state, *extra):
    return subprocess.run([sys.executable, str(ANCHOR), "reserve", str(state), "tok-1", *extra],
                          capture_output=True, text=True, timeout=30)


def test_reserve_cli_waits_for_the_controller_and_reports_failures(tmp_path):
    import threading

    # No dashboard: say so at once, keep the reservation.
    result = _reserve_cli(tmp_path, "--wait", "5")
    assert result.returncode == 1 and "dashboard is not running" in result.stderr
    assert wsl_anchor.fresh_reservations(tmp_path) == 1
    # A controller that decides after the reservation: held.
    wsl_anchor._write_json(tmp_path / "status.json", {"state": "idle", "updated": time.time()})
    timer = threading.Timer(0.5, lambda: wsl_anchor._write_json(
        tmp_path / "status.json", {"state": "holding", "updated": time.time()}))
    timer.start()
    assert _reserve_cli(tmp_path, "--wait", "5").returncode == 0
    timer.join()
    # A controller that cannot hold: the reason is shown.
    wsl_anchor._write_json(tmp_path / "status.json", {"state": "idle", "updated": time.time()})
    timer = threading.Timer(0.5, lambda: wsl_anchor._write_json(
        tmp_path / "status.json", {"state": "failed", "error": "interop off", "updated": time.time()}))
    timer.start()
    result = _reserve_cli(tmp_path, "--wait", "5")
    timer.join()
    assert result.returncode == 1 and "interop off" in result.stderr
    # A reservation waits for a decision in progress (same lock).
    with wsl_anchor._locked(tmp_path):
        proc = subprocess.Popen([sys.executable, str(ANCHOR), "reserve", str(tmp_path), "tok-2"])
        time.sleep(0.5)
        assert proc.poll() is None
    assert proc.wait(timeout=10) == 0
    # An unwritable state directory is reported, not ignored.
    blocked = tmp_path / "file"
    blocked.write_text("x")
    result = _reserve_cli(blocked / "sub")
    assert result.returncode == 1 and "cannot reserve" in result.stderr


def test_the_shell_helper_uses_the_cli_and_never_blocks_the_launch(tmp_path):
    proc_version = tmp_path / "version"
    proc_version.write_text("Linux version 6.6 (microsoft-standard-WSL2)\n")
    lib = ROOT / "bin" / "lib" / "agentstack-launch.sh"
    script = f"set -euo pipefail\nAGS_PROG=agent-start\n. {shlex.quote(str(lib))}\nags_wsl_reserve_launch agent-start\necho launched\n"
    env = {"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", "AGS_WSL_PROC_VERSION": str(proc_version),
           "AGENTSTACK_RUNTIME_DIR": str(tmp_path / "runtime"), "AGENTSTACK_PYTHON": sys.executable,
           "AGENTSTACK_WSL_ANCHOR_HELPER": str(ANCHOR), "AGS_WSL_RESERVE_WAIT": "2"}
    result = subprocess.run(["/bin/bash", "-c", script], env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0 and result.stdout.strip() == "launched"
    assert "dashboard is not running" in result.stderr and "continuing without a WSL hold" in result.stderr
    assert wsl_anchor.fresh_reservations(tmp_path / "runtime" / "wsl-anchor") == 1
    # Off, or outside WSL: nothing happens.
    for extra in ({"AGENTSTACK_WSL_ANCHOR": "0"}, {"AGS_WSL_PROC_VERSION": str(tmp_path / "none")}):
        other = tmp_path / ("r" + next(iter(extra.values()))[-4:])
        result = subprocess.run(["/bin/bash", "-c", script], env={**env, **extra, "AGENTSTACK_RUNTIME_DIR": str(other)},
                                capture_output=True, text=True, timeout=30)
        assert result.stdout.strip() == "launched" and result.stderr == ""
        assert not other.exists()


def test_a_known_agent_counts_until_its_death_is_confirmed(tmp_path, monkeypatch):
    monkeypatch.setattr(wsl_anchor, "READY_TIMEOUT_SECONDS", 1e9)
    clock, starter = Clock(), LocalStarter()
    work = {"now": ({"agents": 1}, [[4321, 99]], True)}
    controller = _controller(tmp_path, lambda: work["now"], starter, clock)
    states = {"v": "alive"}
    monkeypatch.setattr(wsl_anchor, "process_state", lambda pid, ticks: states["v"])
    try:
        controller.tick()
        # tmux says nothing runs, but the process is still there.
        work["now"] = ({"agents": 0}, [], True)
        clock.now += wsl_anchor.GRACE_SECONDS + 5
        status = controller.tick()
        assert status["state"] == "holding" and status["reasons"] == {"agents": 1}
        states["v"] = "dead"
        clock.now += 5
        assert controller.tick()["state"] == "releasing"
    finally:
        starter.stop()


def test_the_page_renews_its_lease_only_while_visible():
    html = INDEX.read_text(encoding="utf-8")
    assert "/api/wsl-anchor/lease" in html
    assert "setInterval(()=>{ if(!document.hidden) wslPageLease(false); },15000);" in html
    assert "window.addEventListener('pagehide',()=>wslPageLease(true));" in html


def test_status_is_unsupported_outside_wsl(monkeypatch):
    monkeypatch.setattr(server, "_is_wsl", lambda: False)
    assert server.wsl_anchor_status()["state"] == "unsupported"
    monkeypatch.setattr(server, "_is_wsl", lambda: True)
    monkeypatch.setenv("AGENTSTACK_WSL_ANCHOR", "0")
    assert server.wsl_anchor_status()["state"] == "disabled"


def test_status_waits_for_this_controller_before_reusing_a_saved_hold(tmp_path, monkeypatch):
    clock = Clock()
    directory = tmp_path / "wsl-anchor"
    wsl_anchor._write_json(directory / "status.json", {"state": "holding", "windows_pid": 4242,
                                                      "updated": clock() - 1})
    controller = _controller(directory, lambda: ({}, [], True), LocalStarter(), clock)
    monkeypatch.setenv("AGENTSTACK_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(server, "_is_wsl", lambda: True)
    monkeypatch.setattr(server, "_wsl_anchor_module", lambda: wsl_anchor)
    monkeypatch.setitem(server._WSL_ANCHOR, "controller", controller)
    assert server.wsl_anchor_status()["state"] == "starting"
    controller.tick()
    assert server.wsl_anchor_status()["state"] == "idle"


def test_the_anchor_is_not_started_outside_wsl_or_when_off(monkeypatch):
    monkeypatch.setitem(server._WSL_ANCHOR, "controller", None)
    monkeypatch.setattr(server, "_is_wsl", lambda: False)
    server._start_wsl_anchor()
    assert server._WSL_ANCHOR["controller"] is None
    monkeypatch.setattr(server, "_is_wsl", lambda: True)
    monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu")
    monkeypatch.setenv("AGENTSTACK_WSL_ANCHOR", "0")
    server._start_wsl_anchor()
    assert server._WSL_ANCHOR["controller"] is None


def test_wsl_distro_falls_back_to_wslpath_and_logs_when_unavailable(monkeypatch, capsys):
    monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)
    monkeypatch.delenv("AGENTSTACK_WSL_ANCHOR", raising=False)
    monkeypatch.setattr(server, "_is_wsl", lambda: True)
    monkeypatch.setattr(server, "_wsl_anchor_module", lambda: wsl_anchor)
    monkeypatch.setattr(wsl_anchor.shutil, "which", lambda name: "/usr/bin/wslpath" if name == "wslpath" else None)
    monkeypatch.setattr(wsl_anchor.subprocess, "run",
                        lambda argv, **kwargs: subprocess.CompletedProcess(argv, 0, b"//wsl.localhost/Ubuntu/\n", b""))
    assert server._wsl_distro() == "Ubuntu"

    # A failed wslpath is not trusted, even when it printed a plausible path;
    # output that is not UTF-8 gives no name instead of raising.
    for code, out in ((1, b"//wsl.localhost/Fail/\n"), (0, b"\xff\xfe")):
        monkeypatch.setattr(wsl_anchor.subprocess, "run",
                            lambda argv, code=code, out=out, **kwargs: subprocess.CompletedProcess(argv, code, out, b""))
        assert wsl_anchor.distro_name() == ""
    monkeypatch.setitem(server._WSL_ANCHOR, "controller", None)
    server._start_wsl_anchor()
    assert server._WSL_ANCHOR["controller"] is None
    assert "WSL_DISTRO_NAME" in capsys.readouterr().err


# --- the header ------------------------------------------------------------------

def _view(status: dict) -> dict:
    html = INDEX.read_text(encoding="utf-8")
    block = re.search(r"function wslAnchorView\(d\)\{.*?\n\}\n", html, re.DOTALL).group(0)
    script = block + f"\nconsole.log(JSON.stringify(wslAnchorView({json.dumps(status)})));\n"
    done = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    return json.loads(done.stdout)


def test_header_shows_why_wsl_is_kept_and_hides_once_released():
    view = _view({"state": "holding", "reasons": {"agents": 2, "pages": 1}, "age": 1})
    assert view["show"] and view["label"] == "WSL kept · 2 agents · page open"
    view = _view({"state": "releasing", "reasons": {}, "grace_seconds_left": 42, "age": 1})
    assert view["show"] and view["label"] == "WSL hold ends in 42s"
    assert "stops only if no window" in view["title"]
    view = _view({"state": "unknown", "reasons": {"unknown": 1}, "age": 1})
    assert view["show"] and view["label"] == "WSL kept · state unknown"
    view = _view({"state": "failed", "error": "powershell.exe is not reachable", "age": 1})
    assert view["show"] and view["status"] == "red" and "powershell.exe" in view["title"]
    view = _view({"state": "error", "error": "RuntimeError: x", "age": 1})
    assert view["show"] and view["label"] == "WSL hold error"
    view = _view({"state": "holding", "reasons": {"agents": 1}, "age": 120})
    assert view["label"] == "WSL status stale" and view["status"] == "red"
    for state in ("idle", "unsupported", "disabled", "stopped"):
        assert _view({"state": state})["show"] is False
    html = INDEX.read_text(encoding="utf-8")
    assert '<div id="wsl-anchor" class="mail-health" hidden' in html
    assert "#wsl-anchor[hidden]{display:none}" in html


# --- .wslconfig is read, never written --------------------------------------------

def _parse(text: str) -> dict:
    spec = __import__("importlib.util").util.spec_from_file_location("wslconfig", WSLCONFIG)
    module = __import__("importlib.util").util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.parse(text)


def test_wslconfig_reader_understands_only_what_wsl_reads():
    assert _parse("[general]\ninstanceIdleTimeout=-1 # keep\n[wsl2]\nvmIdleTimeout=-1\n") == {
        "instanceIdleTimeout": {"state": "set", "value": -1},
        "vmIdleTimeout": {"state": "set", "value": -1},
    }
    assert _parse("[wsl2]\nmemory=8GB\n")["instanceIdleTimeout"]["state"] == "unset"
    assert _parse("[general]\ninstanceIdleTimeout=15000\n")["instanceIdleTimeout"]["value"] == 15000
    # Each of these would be read differently by WSL: never "set".
    for text in (
        "[general]\ninstanceIdleTimeout=-1 ; keep\n",
        "[ general ]\ninstanceIdleTimeout=-1\n",
        "[general]\ninstanceIdleTimeout=-2147483649\n",
        '[general]\ninstanceIdleTimeout="-1"\n',
        "[General]\ninstanceIdleTimeout=-1\n",
        "[general]\ninstanceIdleTimeout=-1\ninstanceIdleTimeout=-1\n",
        "[general]\ninstanceIdleTimeout=-08\n",   # invalid octal for WSL
        "[general]\ninstanceIdleTimeout=-010\n",  # octal -8 for WSL
    ):
        assert _parse(text)["instanceIdleTimeout"]["state"] == "unknown", text
    # A key under another section is not the setting.
    assert _parse("[wsl2]\ninstanceIdleTimeout=-1\n")["instanceIdleTimeout"]["state"] == "unset"


def test_nothing_writes_the_windows_wslconfig():
    source = WSLCONFIG.read_text(encoding="utf-8")
    assert "write_bytes" not in source and "write_text" not in source and "os.replace" not in source


def test_windows_profile_survives_a_japanese_name_and_an_ampersand(tmp_path):
    profile = tmp_path / "c" / "Users" / "利用者 & co"
    profile.mkdir(parents=True)
    raw = "USERPROFILE=C:\\Users\\利用者 & co\r\n".encode("utf-16-le")
    (tmp_path / "raw").write_bytes(raw)
    cmd = _script(tmp_path / "bin" / "cmd.exe",
                  f'[ "$1 $2 $3 $4" = "/d /u /c set USERPROFILE" ] || exit 9\ncat {shlex.quote(str(tmp_path / "raw"))}\n')
    wslpath = _script(tmp_path / "bin" / "wslpath",
                      f'[ "$2" = "C:\\\\Users\\\\利用者 & co" ] || exit 1\necho {shlex.quote(str(profile))}\n')
    spec = __import__("importlib.util").util.spec_from_file_location("wslconfig", WSLCONFIG)
    module = __import__("importlib.util").util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.windows_profile(str(cmd), str(wslpath)) == profile
    (tmp_path / "raw").write_bytes(b"\xff")  # odd length: not UTF-16
    assert module.windows_profile(str(cmd), str(wslpath)) is None


# --- installer and doctor ----------------------------------------------------------

def test_installer_records_the_choice_and_rejects_other_values(tmp_path):
    source = INSTALL.read_text(encoding="utf-8")
    env_block = source[source.index("write_env_file() {"):source.index("stop_new_agent_mail() {")]
    assert '"AGENTSTACK_WSL_ANCHOR": "$WSL_ANCHOR_SETTING"' in env_block
    assert "wslconfig.py\" ensure" not in source and "instanceIdleTimeout=-1 to" not in source
    home = tmp_path / "home"
    home.mkdir()
    result = subprocess.run(
        ["/bin/bash", str(INSTALL), "--dry-run", "--install-dir", str(tmp_path / "stack"),
         "--project-key", str(tmp_path)],
        env={"HOME": str(home), "PATH": "/usr/bin:/bin", "AGENTSTACK_WSL_ANCHOR": "yes"},
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 2
    assert "AGENTSTACK_WSL_ANCHOR must be 0 or 1" in result.stderr


def _block(path: pathlib.Path, start: str, end: str) -> str:
    text = path.read_text(encoding="utf-8")
    a = text.index(start)
    return text[a:text.index(end, a) + len(end)]


def _doctor(tmp_path, *, status=None, wslconfig=None, setting=None):
    tmp_path.mkdir(parents=True, exist_ok=True)
    runtime = tmp_path / "runtime"
    if status is not None:
        wsl_anchor._write_json(runtime / "wsl-anchor" / "status.json", status)
    profile = tmp_path / "profile"
    profile.mkdir(exist_ok=True)
    if wslconfig is not None:
        (profile / ".wslconfig").write_bytes(wslconfig)
    raw = tmp_path / "raw"
    raw.write_bytes("USERPROFILE=C:\\Users\\tester\r\n".encode("utf-16-le"))
    bin_dir = tmp_path / "bin"
    _script(bin_dir / "cmd.exe", f"cat {shlex.quote(str(raw))}\n")
    _script(bin_dir / "wslpath", f"echo {shlex.quote(str(profile))}\n")
    script = (
        "set -euo pipefail\n"
        f"SCRIPT_DIR={shlex.quote(str(ROOT / 'scripts'))}\n"
        f"PYTHON_BIN={shlex.quote(sys.executable)}\n"
        f"INSTALL_DIR={shlex.quote(str(tmp_path))}\n"
        "running_under_wsl() { return 0; }\n"
        + _block(DOCTOR, "# --- WSL anchor", "# --- end WSL anchor ---")
        + "\nreport_wsl_anchor\n"
    )
    env = {"HOME": str(tmp_path), "PATH": f"{bin_dir}:/usr/bin:/bin", "AGENTSTACK_RUNTIME_DIR": str(runtime)}
    if setting is not None:
        env["AGENTSTACK_WSL_ANCHOR"] = setting
    return subprocess.run(["/bin/bash", "-c", script], env=env, capture_output=True, text=True, timeout=30)


def test_doctor_reports_the_anchor(tmp_path):
    now = time.time()
    out = _doctor(tmp_path / "hold", status={"state": "holding", "reasons": {"agents": 2},
                                             "windows_pid": 77, "updated": now}).stdout
    assert "ok: WSL anchor: keeping WSL running for agents 2 (Windows wsl.exe PID 77)" in out
    out = _doctor(tmp_path / "fail", status={"state": "failed", "error": "powershell.exe is not reachable",
                                             "updated": now}).stdout
    assert "warn: WSL anchor: cannot keep WSL running for the agents: powershell.exe is not reachable" in out
    out = _doctor(tmp_path / "stale", status={"state": "holding", "updated": now - 600}).stdout
    assert "warn: WSL anchor: status is" in out and "WSL_DISTRO_NAME" in out
    out = _doctor(tmp_path / "none").stdout
    assert "warn: WSL anchor: no status yet" in out and "WSL_DISTRO_NAME" in out
    out = _doctor(tmp_path / "off", setting="0").stdout
    assert "note: WSL anchor is off" in out and "warn:" not in out


def test_doctor_explains_a_global_idle_setting_and_how_to_undo_it(tmp_path):
    status = {"state": "idle", "updated": time.time()}
    out = _doctor(tmp_path / "set", status=status,
                  wslconfig=b"[wsl2]\r\nvmIdleTimeout=-1\r\n\r\n[general]\r\ninstanceIdleTimeout=-1\r\n").stdout
    assert "instanceIdleTimeout=-1: every distro keeps running until 'wsl --shutdown'" in out
    assert "vmIdleTimeout=-1: the WSL VM keeps running" in out
    assert "after verifying the automatic hold" in out
    out = _doctor(tmp_path / "odd", status=status, wslconfig=b"[general]\r\ninstanceIdleTimeout=-1 ; x\r\n").stdout
    assert "cannot tell how WSL reads instanceIdleTimeout" in out
    out = _doctor(tmp_path / "plain", status=status, wslconfig=b"[wsl2]\r\nmemory=8GB\r\n").stdout
    assert "note:" not in out


@pytest.mark.parametrize("answer", ["\r\n", "%SESSIONNAME%\r\n", "Services\r\n"])
def test_interactive_interop_rejects_an_unproven_session(monkeypatch, tmp_path, answer):
    socket = tmp_path / "9_interop"
    socket.touch()
    monkeypatch.setattr(wsl_anchor, "_interop_selections", {})
    monkeypatch.delenv("WSL_INTEROP", raising=False)
    monkeypatch.setattr(wsl_anchor, "_powershell", lambda: "/fixture/powershell.exe")

    def run(argv, *, env, timeout, **kwargs):
        return subprocess.CompletedProcess(argv, 0, answer, "")

    monkeypatch.setattr(wsl_anchor.subprocess, "run", run)
    with pytest.raises(wsl_anchor.InteropUnavailable, match="Session 0"):
        wsl_anchor.interop_env(str(tmp_path), interactive=True)
