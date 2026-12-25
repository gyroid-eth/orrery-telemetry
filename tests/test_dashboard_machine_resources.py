import http.client
import json
import os
import plistlib
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from types import SimpleNamespace

import pytest

from _dashboard_http_fixture import dashboard_http_fixture
from dashboard import machine_resources as resources, server


def metrics(load=0.25):
    return dict(cores=8, load1=load * 8, load_per_core=load,
                memory_available_bytes=resources.GIB * 4, memory_total_bytes=resources.GIB * 8,
                tmp_free_bytes=resources.GIB * 3, tmp_total_bytes=resources.GIB * 16)


def process(pid, parent, name, *, started="fixture", cpu=0):
    return resources.Process(pid, parent, os.getuid(), cpu, 2048, started, name)


@pytest.mark.parametrize("platform,memory,tmp_in_memory", [
    ("linux", (4096, 8192), True),
    ("darwin", (16384 * 6, 8192), False),
])
def test_pressure_values(platform, memory, tmp_in_memory, monkeypatch):
    monkeypatch.setattr(resources.sys, "platform", platform)
    monkeypatch.setattr(resources.os, "getloadavg", lambda: (12.0, 10.0, 9.0))
    monkeypatch.setattr(resources.os, "cpu_count", lambda: 8)
    monkeypatch.setattr(resources.shutil, "disk_usage", lambda _: SimpleNamespace(free=1, total=100))
    def read_text(path, **kwargs):
        if str(path) == "/proc/mounts":
            assert platform == "linux"
            return "/dev/sda1 / ext4 rw 0 0\ntmpfs /tmp tmpfs rw,size=33554432k 0 0\n"
        assert str(path) == "/proc/meminfo"
        return "MemTotal: 8 kB\nMemAvailable: 4 kB\n"

    monkeypatch.setattr(resources.Path, "read_text", read_text)
    monkeypatch.setattr(resources, "_mac_memory_total", lambda: 8192)
    monkeypatch.setattr(resources, "_gpu_utilization", lambda: None)
    monkeypatch.setattr(resources, "_command", lambda _: (
        "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
        "Pages free: 1.\nPages inactive: 2.\nPages speculative: 3.\n"
    ))
    result = resources.pressure()
    assert result["load_per_core"] == 1.5
    assert (result["memory_available_bytes"], result["memory_total_bytes"]) == memory
    assert result["tmp_free_bytes"] == 1
    assert result["tmp_in_memory"] is tmp_in_memory
    assert "gpu_utilization_percent" not in result
    assert resources.pressure_reasons(result) == ["load", "tmp"]
    monkeypatch.setattr(resources, "_gpu_utilization", lambda: 100)
    with_gpu = resources.pressure()
    assert with_gpu["gpu_utilization_percent"] == 100
    assert resources.pressure_reasons(with_gpu) == ["load", "tmp"]
    assert resources._linux_memory("MemFree: 3 kB\n") == (None, None)
    assert resources._mac_memory("unreadable") is None


@pytest.mark.parametrize("readings,expected", [([27, 81, 101], 81), ([0], 0), ([True, -1], None)])
def test_mac_gpu_reads_performance_statistics(monkeypatch, readings, expected):
    monkeypatch.setattr(resources, "sys", SimpleNamespace(platform="darwin"))
    devices = [{"PerformanceStatistics": {"Device Utilization %": value,
                                           "Renderer Utilization %": 100}} for value in readings]
    devices.append({"Device Utilization %": 100})
    calls = []

    def run(args, **kwargs):
        calls.append((args, kwargs["timeout"]))
        return SimpleNamespace(stdout=plistlib.dumps(devices).decode())

    monkeypatch.setattr(resources.subprocess, "run", run)
    assert resources._gpu_utilization() == expected
    assert calls == [(["/usr/sbin/ioreg", "-a", "-r", "-d", "1", "-c", "IOAccelerator"], 1)]


@pytest.mark.parametrize("executable", ["/usr/bin/nvidia-smi", "/usr/lib/wsl/lib/nvidia-smi", None])
def test_linux_gpu_reads_peak_and_supports_wsl_path(monkeypatch, executable):
    monkeypatch.setattr(resources, "sys", SimpleNamespace(platform="linux"))
    wsl_path = "/usr/lib/wsl/lib/nvidia-smi"
    if executable == wsl_path:
        resolved = {wsl_path: executable}
    else:
        resolved = {"nvidia-smi": executable}
    monkeypatch.setattr(resources, "shutil", SimpleNamespace(which=resolved.get))
    calls = []

    def run(args, **kwargs):
        calls.append((args, kwargs["timeout"]))
        return SimpleNamespace(stdout=" 18\nN/A\n 76\r\n101\n")

    monkeypatch.setattr(resources.subprocess, "run", run)
    assert resources._gpu_utilization() == (76 if executable else None)
    expected = [([executable, "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"], 1)] if executable else []
    assert calls == expected


def test_gpu_timeout_omits_reading(monkeypatch):
    monkeypatch.setattr(resources, "sys", SimpleNamespace(platform="darwin"))

    def timed_out(args, **kwargs):
        raise resources.subprocess.TimeoutExpired(args, kwargs["timeout"], output=b"unfinished")

    monkeypatch.setattr(resources.subprocess, "run", timed_out)
    assert resources._gpu_utilization() is None


def test_ps_parser_handles_executable_spaces(monkeypatch):
    monkeypatch.setattr(resources, "_command", lambda _: (
        "22 1 501 7.5 32 1-00:02:03 Wed Dec 9 12:00:00 2026 /fixture/Google Chrome for Testing\n"
        "unreadable"
    ))
    assert resources.processes()[22] == resources.Process(
        22, 1, 501, 7.5, 32768, "Wed Dec 9 12:00:00 2026", "/fixture/Google Chrome for Testing", 86523)


@pytest.fixture
def inventory(monkeypatch):
    worker = resources.Agent("Cobalt", 7, 41, "fixture")
    state = SimpleNamespace(
        rows={
            41: process(41, 1, "codex"),
            42: process(42, 41, "chrome"),
            43: process(43, 42, "chrome"),
            44: process(44, 1, "chrome"),
            45: process(45, 1, "chrome"),
            46: process(46, 1, "chrome"),
            47: process(47, 1, "chrome"),
            48: process(48, 41, "chrome"),
            49: process(49, 1, "chrome"),
        },
        argv={
            42: ["chrome", "--headless=new", "--user-data-dir", "/fixture/trees/Cobalt/Profile One"],
            43: ["chrome", "--type=renderer", "--headless=new"],
            44: ["chrome", "--enable-automation", "--user-data-dir=/fixture/trees/Cobalt/Another"],
            45: ["chrome", "--headless=new"],
            46: ["chrome", "--remote-debugging-port=9876"],
            47: ["chrome", "--remote-debugging-pipe"],
            48: ["chrome", "--user-data-dir=/fixture/trees/Cobalt/Personal"],
            49: ["chrome"],
        },
        cwd={},
        sessions={"Cobalt": {}},
        agents={"Cobalt": worker},
        now=0,
    )
    monkeypatch.setattr(resources, "processes", lambda pid=None: state.rows)
    monkeypatch.setattr(resources.agent_process, "argv", lambda pid: state.argv.get(pid))
    monkeypatch.setattr(resources.agent_process, "cwd", lambda pid: state.cwd.get(pid))
    monkeypatch.setattr(resources, "pressure", metrics)
    monkeypatch.setattr(resources, "time", SimpleNamespace(monotonic=lambda: state.now, time=resources.time.time))
    monitor = resources.Monitor(lambda _: (state.agents, state.sessions), lambda _: "fixture",
                                lambda name: state.sessions is not None and name not in state.sessions,
                                lambda: "/fixture/trees")
    return monitor, state


def test_browser_ownership_cache_and_orphan_cleanup(inventory, monkeypatch):
    monitor, state = inventory
    calls = []
    monkeypatch.setattr(monitor, "_terminate", lambda row, ident: calls.append((row.pid, ident)))
    first = monitor.snapshot()
    assert monitor.snapshot() is first
    by_pid = {row["pid"]: row for row in first["browsers"]}
    assert set(by_pid) == {42, 44, 45, 46, 47}
    assert (by_pid[42]["agent"], by_pid[42]["owner_active"]) == ("Cobalt", True)
    for pid in (44, 45, 46, 47):
        assert by_pid[pid]["agent"] is None and not by_pid[pid]["can_close"]
        assert monitor.close(by_pid[pid]["id"]) == (409, "browser_not_closable")
    assert "/fixture" not in json.dumps(first)
    browser_id = by_pid[42]["id"]
    assert monitor.close(browser_id) == (409, "browser_not_closable")
    state.rows[42] = replace(state.rows[42], parent=1)
    # One failed argv read must not discard the observed owner of a live browser.
    argv = state.argv.pop(42)
    state.now = 10
    assert all(row["pid"] != 42 for row in monitor.snapshot()["browsers"])
    state.argv[42] = argv
    state.agents["Cobalt"] = resources.Agent("Cobalt", 7, None)
    state.sessions = {}
    assert monitor.close(browser_id) == (409, "browser_not_closable")  # original provider still alive
    state.rows.pop(41)
    assert next(row for row in monitor.snapshot()["browsers"] if row["id"] == browser_id)["can_close"]
    registrations = state.agents
    state.agents = {}
    state.sessions = None
    assert monitor.close(browser_id) == (409, "browser_not_closable")
    state.sessions = {}
    assert monitor.close(browser_id) == (409, "browser_not_closable")  # registration missing
    state.agents = registrations
    with monkeypatch.context() as recheck:
        recheck.setattr(monitor, "owner_absent", lambda _: False)
        assert monitor.close(browser_id) == (409, "browser_not_closable")
    assert calls == []
    assert monitor.close(browser_id) == (200, None)
    assert monitor.close(browser_id) == (409, "browser_not_closable")
    assert calls == [(42, browser_id)]


@pytest.fixture
def linux_browser_adoption(inventory, monkeypatch):
    monitor, state = inventory
    monkeypatch.setattr(resources, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(resources, "os", SimpleNamespace(**vars(resources.os)))
    monkeypatch.setattr(resources, "signal", SimpleNamespace(**vars(resources.signal)))
    state.rows[307] = process(307, 1, "systemd")
    state.rows[308] = process(308, 1, "supervisor")
    state.argv[307] = ["/usr/lib/systemd/systemd", "--user"]

    read_text = resources.Path.read_text

    def read_status(path, **kwargs):
        if path.parent.parent == resources.Path("/proc") and path.name == "status":
            row = state.rows.get(int(path.parent.name))
            if row is None:
                raise FileNotFoundError(path)
            return f"Name:\t{row.executable}\nUid:\t" + "\t".join([str(row.uid)] * 4) + "\n"
        return read_text(path, **kwargs)

    monkeypatch.setattr(resources.Path, "read_text", read_status)
    signals = []
    monkeypatch.setattr(resources.os, "pidfd_open", lambda pid: pid + 100, raising=False)
    monkeypatch.setattr(resources.os, "close", lambda fd: None)
    monkeypatch.setattr(resources.signal, "pidfd_send_signal", lambda *args: signals.append(args), raising=False)
    browser_id = monitor.snapshot()["browsers"][0]["id"]
    return monitor, state, signals, browser_id


def test_browser_adopted_by_linux_user_manager_can_close(linux_browser_adoption, monkeypatch):
    monitor, state, signals, browser_id = linux_browser_adoption
    state.rows[42] = replace(state.rows[42], parent=307)
    state.agents["Cobalt"] = resources.Agent("Cobalt", 7, None)
    state.sessions = {}
    assert monitor.close(browser_id) == (409, "browser_not_closable")  # provider still alive
    state.rows.pop(41)
    assert next(row for row in monitor.snapshot()["browsers"] if row["id"] == browser_id)["can_close"]
    with monkeypatch.context() as recheck:
        recheck.setattr(monitor, "owner_absent", lambda _: False)
        assert monitor.close(browser_id) == (409, "browser_not_closable")
    with monkeypatch.context() as recheck:
        unrelated = replace(state.rows[42], parent=308)
        recheck.setattr(resources, "processes", lambda pid=None: {42: unrelated} if pid else state.rows)
        assert monitor.close(browser_id) == (409, "browser_changed")
    assert signals == []
    assert monitor.close(browser_id) == (200, None)
    assert signals == [(142, resources.signal.SIGTERM)]


def test_browser_with_unrelated_linux_parent_cannot_close(linux_browser_adoption):
    monitor, state, signals, browser_id = linux_browser_adoption
    state.rows[42] = replace(state.rows[42], parent=308)
    state.agents["Cobalt"] = resources.Agent("Cobalt", 7, None)
    state.sessions = {}
    state.rows.pop(41)
    assert monitor.close(browser_id) == (409, "browser_not_closable")
    assert not next(row for row in monitor.snapshot()["browsers"] if row["id"] == browser_id)["can_close"]
    assert signals == []


def test_pid_reuse_refuses_old_id_and_profile_does_not_override_observed_owner(inventory):
    monitor, state = inventory
    old_id = monitor.snapshot()["browsers"][0]["id"]
    state.rows[42] = replace(state.rows[42], started="reused", parent=1)
    state.rows.pop(41)
    state.agents["Cobalt"] = resources.Agent("Cobalt", 7, None)
    state.sessions = {}
    assert monitor.close(old_id) == (404, "browser_not_found")
    state.agents["Copper"] = resources.Agent("Copper", 8, 50, "fixture")
    state.rows[50] = process(50, 1, "codex")
    state.rows[42] = replace(state.rows[42], parent=50)
    state.cwd[42] = "/fixture/trees/Cobalt"
    row = next(row for row in monitor.snapshot()["browsers"] if row["pid"] == 42)
    assert row["agent"] == "Copper" and row["owner_active"] and not row["can_close"]


def test_worktree_cwd_protects_browsers_of_running_agents(inventory, monkeypatch):
    monitor, state = inventory
    state.cwd.update({44: "/fixture/trees/Cobalt/tests", 45: "/fixture/trees-other/Cobalt"})
    signals = []
    monkeypatch.setattr(monitor, "_terminate", lambda row, _: signals.append(row.pid))

    by_pid = {row["pid"]: row for row in monitor.snapshot()["browsers"]}
    detached = by_pid[44]
    assert (detached["agent"], detached["owner_active"], detached["can_close"]) == ("Cobalt", True, False)
    assert monitor.close(detached["id"]) == (409, "browser_not_closable")
    for pid in (45, 46):
        assert by_pid[pid]["agent"] is None and not by_pid[pid]["can_close"]
    state.cwd[45] = "/fixture/trees/Cobalt"
    assert monitor.close(by_pid[45]["id"]) == (409, "browser_not_closable")
    assert monitor.close(by_pid[46]["id"]) == (409, "browser_not_closable")
    state.agents["Cobalt"] = resources.Agent("Cobalt", 7, None)
    state.sessions = {}
    assert monitor.close(detached["id"]) == (409, "browser_not_closable")  # provider PID is still alive
    state.rows.pop(41)
    assert monitor.close(detached["id"]) == (409, "browser_not_closable")  # only cwd evidence remains
    assert signals == []


def test_worktree_cwd_keeps_owner_when_roster_is_unavailable(inventory):
    monitor, state = inventory
    state.agents = {}
    state.sessions = None
    state.cwd[44] = "/fixture/trees/Cobalt"

    row = next(row for row in monitor.snapshot()["browsers"] if row["pid"] == 44)
    assert (row["agent"], row["owner_active"], row["can_close"]) == ("Cobalt", None, False)
    assert monitor.close(row["id"]) == (409, "browser_not_closable")


def test_local_agent_mapping_requires_current_tmux_and_project(monkeypatch):
    marker = "$1/%2/40/3"
    table = {
        "list-sessions": server.SEP.join(("Cobalt", "1", "2", "$1", "", "", "Quartz", "", "3", "", "", "", marker)),
        "list-panes": server.SEP.join((marker, "Cobalt", "11", "shell", "40", "cwd=/fixture/trees/Cobalt", "")),
    }
    monkeypatch.setattr(server, "_tmux_observed", lambda args: table[args[0]])
    monkeypatch.setattr(server, "_project_key", lambda: "/fixture/project")
    monkeypatch.setattr(server, "_batched_registrations", lambda: SimpleNamespace(by_project={
        ("/fixture/project", "Cobalt"): {"id": 7, "program": "codex-cli"},
        ("/fixture/peer", "Copper"): {"id": 8, "program": "codex-cli"},
    }))
    monkeypatch.setattr(resources.agent_process, "argv", lambda pid: ["codex"] if pid == 41 else None)
    rows = {40: process(40, 1, "shell"), 41: process(41, 40, "codex")}
    agents, sessions = server._machine_agents(rows)
    assert agents == {"Cobalt": resources.Agent("Cobalt", 7, 41, "fixture")}
    assert sessions["Cobalt"]["parent_agent"] == "Quartz"
    table["list-panes"] = None
    assert server._machine_agents(rows) == ({}, None)
    table["list-sessions"] = ""
    assert server._machine_agents(rows) == ({"Cobalt": resources.Agent("Cobalt", 7, None)}, {})


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_signal_is_targeted_and_revalidated(platform, inventory, monkeypatch):
    monitor, state = inventory
    monkeypatch.setattr(resources, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(resources, "os", SimpleNamespace(**vars(resources.os)))
    monkeypatch.setattr(resources, "signal", SimpleNamespace(**vars(resources.signal)))
    state.rows[42] = replace(state.rows[42], parent=1, started="Wed Dec 9 12:00:00 2026")
    monkeypatch.setattr(monitor, "start_token", lambda _: "Wed Dec  9 12:00:00 2026")
    browser = resources._browser(state.rows[42])
    effects = []

    def observe(pid):
        effects.append(("verify", pid))
        return state.rows
    def open_pidfd(pid):
        effects.append(("open", pid))
        return pid + 100

    monkeypatch.setattr(resources, "processes", observe)
    monkeypatch.setattr(resources.os, "kill", lambda *args: effects.append(args))
    monkeypatch.setattr(resources.os, "pidfd_open", open_pidfd, raising=False)
    monkeypatch.setattr(resources.os, "close", lambda fd: effects.append(("close", fd)))
    monkeypatch.setattr(resources.signal, "pidfd_send_signal", lambda *args: effects.append(args), raising=False)
    monitor._terminate(state.rows[42], browser.id)
    linux = platform == "linux"
    verify = [("open", 42), ("verify", 42)] if linux else [("verify", 42)]
    release = [("close", 142)] if linux else []
    assert effects == verify + [(142 if linux else 42, resources.signal.SIGTERM)] + release
    effects.clear()
    state.rows[42] = replace(state.rows[42], started="reused")
    with pytest.raises(ValueError, match="identity"):
        monitor._terminate(browser.process, browser.id)
    assert effects == verify + release


def test_snapshot_returns_last_result_during_refresh(inventory, monkeypatch):
    monitor, state = inventory
    cached = monitor.snapshot()
    started, release = threading.Event(), threading.Event()

    def processes():
        started.set()
        assert release.wait(5)
        return state.rows

    monkeypatch.setattr(resources, "processes", processes)
    state.now = 10
    with ThreadPoolExecutor(max_workers=2) as pool:
        updating = pool.submit(monitor.snapshot)
        try:
            assert started.wait(2)
            assert pool.submit(monitor.snapshot).result(timeout=1) is cached
        finally:
            release.set()
        assert updating.result(timeout=2) is not cached


def test_saturation_duration_and_mail_claim(inventory, tmp_path, monkeypatch):
    monitor, state = inventory
    values = metrics(2.5)
    monkeypatch.setattr(resources, "pressure", lambda: values.copy())
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(server, "_project_key", lambda: "/fixture/project")
    monkeypatch.setattr(server, "_retired_names", lambda _: set())
    monkeypatch.setattr(server, "_stall_parent", lambda *_: "")
    monkeypatch.setattr(server, "_runtime_agent_token", lambda _: "fixture-token")
    monkeypatch.setattr(monitor, "agents", lambda _: (
        {"Cobalt": state.agents["Cobalt"], "Quartz": resources.Agent("Quartz", 8, 48)},
        {"Cobalt": dict(parent_agent="Quartz", mail_disabled=""),
         "Quartz": dict(parent_agent="", mail_disabled="")},
    ))
    samples = []
    monkeypatch.setattr(resources, "processes", lambda: samples.append(state.now) or state.rows)
    state.rows[42] = replace(state.rows[42], cpu_percent=98)
    deliveries = []
    monkeypatch.setattr(server, "_mcp_call",
                        lambda method, args, timeout: deliveries.append((method, args)) or {"ok": False})
    for state.now in range(0, 61, 10):
        monitor.tick(server._notify_machine_saturation, server._clear_machine_saturation)
        assert len(deliveries) == int(state.now >= 60)
    assert deliveries[0][0] == "send_message"
    assert deliveries[0][1]["to"] == ["Quartz"]
    assert samples == list(range(0, 61, 10))
    assert "PID 42" in deliveries[0][1]["body_md"] and "agent Cobalt" in deliveries[0][1]["body_md"]
    # A response timeout can follow a committed send and must not trigger a retry.
    state.now = 70
    monitor.tick(server._notify_machine_saturation, server._clear_machine_saturation)
    assert len(deliveries) == 1
    values["load_per_core"] = 0.1
    values["memory_total_bytes"] = None
    for state.now in range(80, 391, 10):
        monitor.tick(server._notify_machine_saturation, server._clear_machine_saturation)
        assert server._machine_saturation_claim().exists()
    values["memory_total_bytes"] = metrics()["memory_total_bytes"]
    for state.now in list(range(400, 700, 10)) + list(range(730, 1030, 10)):
        monitor.tick(server._notify_machine_saturation, server._clear_machine_saturation)
        assert server._machine_saturation_claim().exists()
    state.now = 1030
    monitor.tick(server._notify_machine_saturation, server._clear_machine_saturation)
    assert not server._machine_saturation_claim().exists()
    values["load_per_core"] = 3.0
    for state.now in range(1040, 1101, 10):
        monitor.tick(server._notify_machine_saturation, server._clear_machine_saturation)
        assert len(deliveries) == 1 + int(state.now >= 1100)


def test_saturation_mail_moves_on_after_rejection(inventory, tmp_path, monkeypatch):
    monitor, state = inventory
    parents = {"Agate": "", "Cobalt": "Indigo", "Indigo": "", "Jade": "Agate", "Quartz": ""}
    agents = {name: resources.Agent(name, pid, pid) for pid, name in enumerate(parents, 60)}
    sessions = {name: dict(parent_agent=parent, mail_disabled="") for name, parent in parents.items()}
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(server, "_project_key", lambda: "/fixture/project")
    monkeypatch.setattr(server, "_retired_names", lambda _: set())
    monkeypatch.setattr(server, "_stall_parent", lambda name, _: None if name == "Agate" else "")
    monkeypatch.setattr(server, "_runtime_agent_token", lambda _: "fixture-token")
    monkeypatch.setattr(monitor, "agents", lambda _: (agents.copy(), sessions.copy()))
    monkeypatch.setattr(resources, "pressure", lambda: metrics(2.5))
    deliveries = []

    def send(method, args, timeout):
        name, = args["to"]
        deliveries.append(name)
        if name == "Indigo":
            return {"ok": False, "rejected": True}
        return {"ok": True}

    monkeypatch.setattr(server, "_mcp_call", send)
    for state.now in range(0, 81, 10):
        monitor.tick(server._notify_machine_saturation, server._clear_machine_saturation)
    assert deliveries == ["Indigo"]
    assert not server._machine_saturation_claim().exists()
    sessions["Cobalt"]["parent_agent"] = "Quartz"
    for state.now in (90, 100):
        monitor.tick(server._notify_machine_saturation, server._clear_machine_saturation)
    assert deliveries == ["Indigo", "Quartz"]
    assert server._machine_saturation_claim().exists()


def test_machine_resources_http(inventory, monkeypatch):
    monitor, state = inventory
    monkeypatch.setattr(server, "_MACHINE_RESOURCES", monitor)
    monkeypatch.setattr(resources, "SUPPORTED", True)
    monkeypatch.delenv("AGENTSTACK_DASHBOARD_ALLOWED_ORIGINS", raising=False)
    with dashboard_http_fixture(server) as httpd:
        thread = threading.Thread(target=httpd.serve_forever)
        thread.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=3)

            def request(method, path, body=None, **headers):
                conn.request(method, path, body, headers)
                response = conn.getresponse()
                return response.status, response.read()

            status, raw = request("GET", resources.GET_PATH)
            assert status == 200 and json.loads(raw)["pressure"]["cores"] == 8
            browser_id = json.loads(raw)["browsers"][0]["id"]
            post = json.dumps({"id": browser_id})
            assert request("POST", resources.CLOSE_PATH, post)[0] == 415
            headers = {"Content-Type": "application/json"}
            assert request("POST", resources.CLOSE_PATH, post, Origin="https://fixture.invalid", **headers)[0] == 403
            assert request("POST", resources.CLOSE_PATH, '{"pid":42}', **headers)[0] == 400
            status, raw = request("POST", resources.CLOSE_PATH, post, **headers)
            assert status == 409 and json.loads(raw)["error"] == "browser_not_closable"
            state.rows = None
            state.now = 10
            assert json.loads(request("GET", resources.GET_PATH)[1])["browsers"] is None
            conn.close()
        finally:
            httpd.shutdown()
            thread.join()


def test_remote_close_is_denied_without_reading_body(monkeypatch):
    class RemoteHandler(server.Handler):
        def setup(self):
            super().setup()
            self.client_address = ("192.0.2.42", self.client_address[1])

    monkeypatch.setattr(resources, "SUPPORTED", True)
    with dashboard_http_fixture(server, handler=RemoteHandler) as httpd:
        httpd.timeout = 2
        thread = threading.Thread(target=httpd.handle_request)
        thread.start()
        try:
            with closing(http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=2)) as conn:
                conn.putrequest("POST", resources.CLOSE_PATH)
                conn.putheader("Content-Type", "application/json")
                conn.putheader("Content-Length", "80")
                conn.endheaders()
                response = conn.getresponse()
                assert response.status == 403
                assert json.loads(response.read())["error"] == "loopback_required"
        finally:
            thread.join(timeout=3)
