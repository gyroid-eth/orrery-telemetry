import asyncio
from contextlib import contextmanager
import http.client
import json
import threading
from urllib.parse import urlencode
from types import SimpleNamespace

import pytest

from dashboard import http_operator, server, screen_http
from hooks import screen_state


@pytest.mark.parametrize("platform, enabled", [("darwin", True), ("linux", False)])
def test_non_wsl_catalog_keeps_existing_computer_use_field(monkeypatch, platform, enabled):
    monkeypatch.setattr(server, "_is_wsl", lambda: False)
    monkeypatch.setattr(server, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(server, "FRESH_MODE", False)
    expected = {"computer_use": enabled}
    if enabled:
        expected["computer_modes"] = ["off", "view", "control"]
    else:
        expected["computer_use_reason"] = "Computer use is unavailable in this launch mode."
    assert server._spawn_computer_catalog() == expected


@pytest.mark.parametrize("returncode, message", [
    (0, None),
    (2, "Windows Cua Driver executable was not found or is not executable."),
    (3, "Windows Cua Driver is not usable. Check its daemon and permissions on Windows, then try again."),
    (4, "Install the Windows Cua Driver version supported by ORRERY."),
    (5, "Windows Cua Driver is running but is not answering. On Windows, run "
        "`cua-driver stop`, then `cua-driver autostart kick`, and try again."),
])
def test_wsl_catalog_checks_operator_then_windows_relay(monkeypatch, tmp_path, returncode, message):
    home = tmp_path / "install"
    calls = []
    monkeypatch.setenv("AGENTSTACK_HOME", str(home))
    monkeypatch.setenv("AGENTSTACK_CUA_DRIVER", "/fixture/cua-driver.exe")
    monkeypatch.setattr(server, "_is_wsl", lambda: True)
    monkeypatch.setattr(server, "FRESH_MODE", False)
    monkeypatch.setattr(server, "GLOBAL_MODE", False)
    monkeypatch.setattr(screen_http, "interop_env", lambda *, interactive=False: {"WSL_INTEROP": "/fixture/interop"})
    module = screen_http.state_module(server.HOOKS_DIR)
    monkeypatch.setattr(module, "_python", lambda mail_env, *, deadline=None, allow_cached=False: "/fixture/mail-python")
    monkeypatch.setattr(screen_http.subprocess, "run", lambda *args, **kwargs:
                        (calls.append((args, kwargs)) or SimpleNamespace(returncode=returncode)))
    screen_http._windows_driver_ok.clear()
    try:
        assert server._spawn_computer_catalog() == {
            "computer_use": False, "computer_use_transport": "orrery-screen",
            "computer_modes": ["off"],
            "computer_use_reason": "Configure the ORRERY HTTP operator for Computer use.",
        }
        assert not calls
        http_operator.configure(home)
        fields = server._spawn_computer_catalog()
        assert fields == {"computer_use": not message, "computer_use_transport": "orrery-screen",
                          "computer_modes": ["off"] if message else ["off", "view", "control"],
                          **({"computer_use_reason": message} if message else {})}
        (argv, opts), = calls
        assert argv[0][:2] == ["/fixture/mail-python", "-I"]
        assert argv[0][2].endswith("/screen_driver_probe.py")
        assert opts["env"]["WSL_INTEROP"] == "/fixture/interop"
        assert opts["env"]["AGENTSTACK_CUA_DRIVER"] == "/fixture/cua-driver.exe"
    finally:
        screen_http._windows_driver_ok.clear()


def test_wsl_driver_failure_is_not_remembered(monkeypatch, tmp_path):
    http_operator.configure(tmp_path)
    monkeypatch.setattr(screen_http, "interop_env",
                        lambda *, interactive=False: {"WSL_INTEROP": "/fixture/interop"})
    state = screen_http.state_module(server.HOOKS_DIR)
    monkeypatch.setattr(state, "_python", lambda *args, **kwargs: "/fixture/mail-python")
    calls = []
    monkeypatch.setattr(screen_http.subprocess, "run", lambda *args, **kwargs:
                        (calls.append(1) or SimpleNamespace(returncode=3)))
    screen_http._windows_driver_ok.clear()
    try:
        reason = screen_http.wsl_computer_use_reason(tmp_path, server.HOOKS_DIR)
        assert reason == screen_http._WINDOWS_NOT_USABLE
        assert screen_http.wsl_computer_use_reason(tmp_path, server.HOOKS_DIR) == reason
        assert len(calls) == 2
    finally:
        screen_http._windows_driver_ok.clear()


def test_wsl_driver_timeout_reports_a_stuck_daemon(monkeypatch, tmp_path):
    import subprocess

    http_operator.configure(tmp_path)
    monkeypatch.setattr(screen_http, "interop_env",
                        lambda *, interactive=False: {"WSL_INTEROP": "/fixture/interop"})
    state = screen_http.state_module(server.HOOKS_DIR)
    monkeypatch.setattr(state, "_python", lambda *args, **kwargs: "/fixture/mail-python")
    calls = []

    def run(argv, *, timeout, **kwargs):
        calls.append(1)
        raise subprocess.TimeoutExpired(argv, timeout)

    monkeypatch.setattr(screen_http.subprocess, "run", run)
    screen_http._windows_driver_ok.clear()
    try:
        assert screen_http.wsl_computer_use_reason(tmp_path, server.HOOKS_DIR) == (
            screen_http._WINDOWS_STUCK)
        assert len(calls) == 1
    finally:
        screen_http._windows_driver_ok.clear()


def test_wsl_driver_success_is_remembered_briefly(monkeypatch, tmp_path):
    http_operator.configure(tmp_path)
    monkeypatch.setattr(screen_http, "interop_env",
                        lambda *, interactive=False: {"WSL_INTEROP": "/fixture/interop"})
    state = screen_http.state_module(server.HOOKS_DIR)
    monkeypatch.setattr(state, "_python", lambda *args, **kwargs: "/fixture/mail-python")
    calls = []
    monkeypatch.setattr(screen_http.subprocess, "run", lambda *args, **kwargs:
                        (calls.append(1) or SimpleNamespace(returncode=0)))
    screen_http._windows_driver_ok.clear()
    try:
        assert screen_http.wsl_computer_use_reason(tmp_path, server.HOOKS_DIR) == ""
        assert screen_http.wsl_computer_use_reason(tmp_path, server.HOOKS_DIR) == ""
        assert len(calls) == 1
    finally:
        screen_http._windows_driver_ok.clear()


def test_wsl_computer_use_reselects_a_socket_after_cua_times_out(monkeypatch, tmp_path):
    import subprocess

    http_operator.configure(tmp_path)
    choices = iter(("/fixture/broken_interop", "/fixture/working_interop"))
    monkeypatch.setattr(screen_http, "interop_env", lambda *, interactive=False: {"WSL_INTEROP": next(choices)})
    invalidated = []
    monkeypatch.setattr(screen_http, "invalidate_interop", invalidated.append)
    state = screen_http.state_module(server.HOOKS_DIR)
    monkeypatch.setattr(state, "_python", lambda *args, **kwargs: "/fixture/mail-python")
    calls = []

    def run(argv, *, env, timeout, **kwargs):
        calls.append(env["WSL_INTEROP"])
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(argv, timeout)
        return subprocess.CompletedProcess(argv, 0)

    screen_http._windows_driver_ok.clear()
    monkeypatch.setattr(screen_http.subprocess, "run", run)
    try:
        assert screen_http.wsl_computer_use_reason(tmp_path, server.HOOKS_DIR) == ""
        assert calls == ["/fixture/broken_interop", "/fixture/working_interop"]
        assert invalidated == ["/fixture/broken_interop"]
    finally:
        screen_http._windows_driver_ok.clear()


def test_wsl_computer_use_reports_unavailable_when_no_socket_responds(monkeypatch, tmp_path):
    from dashboard.wsl_anchor import InteropUnavailable

    http_operator.configure(tmp_path)
    monkeypatch.setenv("WSL_INTEROP", "/fixture/unverified_interop")

    def unavailable(*, interactive=False):
        raise InteropUnavailable("No usable Windows interop socket.")

    def unexpected(*args, **kwargs):
        pytest.fail("the driver should not run without verified interop")

    monkeypatch.setattr(screen_http, "interop_env", unavailable)
    monkeypatch.setattr(screen_http, "_windows_driver_reason", unexpected)
    assert screen_http.wsl_launch_interop() == ""
    assert screen_http.wsl_computer_use_reason(tmp_path, server.HOOKS_DIR) == (
        "No usable Windows interop socket."
    )


@contextmanager
def dashboard(monkeypatch, work, global_mode):
    home = work / "install"
    http_operator.configure(home)
    monkeypatch.setenv("AGENTSTACK_HOME", str(home))
    monkeypatch.setattr(server, "RUNTIME_DIR", str(home / "runtime"))
    monkeypatch.setattr(server, "GLOBAL_MODE", global_mode)
    listener = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    monkeypatch.setenv("AGENTSTACK_PORT", str(listener.server_port))
    worker = threading.Thread(target=listener.serve_forever, daemon=True)
    worker.start()

    def request(method, path, token=None, body=None, headers=None):
        values = {"Content-Type": "application/json"}
        if token:
            values["Authorization"] = "Bearer " + token
        values.update(headers or {})
        conn = http.client.HTTPConnection(*listener.server_address, timeout=3)
        try:
            conn.request(method, path, json.dumps(body) if body is not None else None, values)
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    try:
        yield request, http_operator.read_capability(home), screen_state.Store(home / "runtime")
    finally:
        listener.shutdown()
        listener.server_close()
        worker.join(timeout=2)


@pytest.mark.parametrize("global_mode", [False, True])
def test_child_cannot_change_generation_permissions(monkeypatch, tmp_path, global_mode):
    with dashboard(monkeypatch, tmp_path, global_mode) as (request, operator, store):
        project, agent = "sample-project", "SampleAgent"
        runtime, first, second = "1"*32, "2"*32, "3"*32
        target = dict(project=project, runtime=runtime, agent=agent, generation=first)
        token = store.launch(project, runtime, agent, first, "off")
        assert token not in str(request("GET", screen_http.OPERATOR, operator))
        assert request("GET", screen_http.CHILD, token) == (
            200, {"project": project, "runtime": runtime, "generation": first,
                  "computer_use": "off", "source": "default"},
        )
        body = {**target, "computer_use": "view"}
        assert request("POST", screen_http.OPERATOR, body=body)[0] == 403
        assert request("POST", screen_http.OPERATOR, token, body)[0] == 403
        assert request("POST", screen_http.OPERATOR, operator, body, {
            "Origin": "http://example.invalid",
        })[0] == 403
        assert request("POST", screen_http.OPERATOR, operator, {**body, "project": "other-project"})[0] == 404
        assert request("POST", screen_http.OPERATOR, operator, {**body, "runtime": "b"*32})[0] == 404
        assert request("POST", screen_http.OPERATOR, operator, {**body, "generation": second})[0] == 404
        assert request("POST", screen_http.OPERATOR, operator, body)[1]["source"] == "operator"
        assert request("GET", screen_http.CHILD, token)[1]["computer_use"] == "view"
        assert request("GET", screen_http.CHILD + "?" + urlencode(target), token)[0] == 400
        assert request("GET", screen_http.CHILD, operator)[0] == 403

        token_other = store.launch("other-project", runtime, agent, first, "off")
        assert request("GET", screen_http.CHILD, token_other)[1]["computer_use"] == "off"
        assert request("GET", screen_http.CHILD, token)[0] == 403
        new_token = store.launch(project, runtime, agent, second, "off")
        assert request("GET", screen_http.CHILD, token)[0] == 403
        assert request("GET", screen_http.CHILD, new_token)[1]["computer_use"] == "off"
        assert request("GET", screen_http.OPERATOR + "?" + urlencode(target), operator)[0] == 404
        store.revoke(target)
        assert request("GET", screen_http.CHILD, new_token)[0] == 200


def test_audit_scope_and_shape(monkeypatch, tmp_path):
    with dashboard(monkeypatch, tmp_path, False) as (request, operator, store):
        target = dict(project="sample-project", runtime="1"*32, agent="SampleAgent", generation="2"*32)
        token = store.launch(*target.values(), "control")
        other_target = {**target, "agent": "OtherAgent"}
        other = store.launch(*other_target.values(), "view")
        for i, outcome in enumerate(("ok", "denied", "upstream_error")):
            event = dict(call_id=str(i)*32, tool="get_window_state", phase="start", result=None)
            assert request("POST", screen_http.CHILD_EVENTS, token, {**event, "title": "secret"})[0] == 400
            assert request("POST", screen_http.CHILD_EVENTS, token, event)[0] == 200
            finish = {**event, "phase": "finish", "result": outcome}
            assert request("POST", screen_http.CHILD_EVENTS, other, finish)[0] == 409
            assert request("POST", screen_http.CHILD_EVENTS, token, finish)[0] == 200
        endpoint = screen_http.EVENTS + "?" + urlencode(target)
        assert request("GET", endpoint, token)[0] == 403
        rows = request("GET", endpoint, operator)[1]["calls"]
        assert {r["result"] for r in rows} == {"ok", "denied", "upstream_error"}
        assert all(set(r) == {"call_id", "agent", "tool", "started", "finished", "result"} for r in rows)
        assert all(r["agent"] == target["agent"] for r in rows)


def test_tool_calls_are_rechecked_via_real_stdio_and_http(monkeypatch, tmp_path):
    asyncio.run(_tool_calls_are_rechecked_via_real_stdio_and_http(monkeypatch, tmp_path))


async def _tool_calls_are_rechecked_via_real_stdio_and_http(monkeypatch, tmp_path):
    from datetime import timedelta
    import sys

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    from agentstack_mail.screen_mcp import SCHEMAS, driver_platform, public_schema
    from test_screen_mcp import FIXTURE

    monkeypatch.setenv("AGENTSTACK_SCREEN_PYTHON", sys.executable)
    platform = driver_platform()
    driver, log = tmp_path / "driver", tmp_path / "calls"
    fixture = FIXTURE.replace('SCHEMAS["darwin"]', f"SCHEMAS[{platform!r}]")
    driver.write_text("#!" + sys.executable + "\n" + fixture.replace(
        "log, scenario = sys.argv[1:]", f"log, scenario = {str(log)!r}, 'normal'",
    ))
    driver.chmod(0o700)
    monkeypatch.setenv("AGENTSTACK_CUA_DRIVER", str(driver))
    with dashboard(monkeypatch, tmp_path, False) as (request, operator, store):
        runtime = store.directory.parent
        definition = screen_state.definition(
            runtime, "sample-project", "SampleAgent", "1" * 32, "off",
        )
        async with stdio_client(StdioServerParameters(**definition)) as (read, write):
            async with ClientSession(read, write, read_timeout_seconds=timedelta(seconds=8)) as mcp:
                assert (await mcp.initialize()).serverInfo.name == "orrery-screen"
                initial = (await mcp.list_tools()).tools
                assert {tool.name: tool.inputSchema for tool in initial} == {
                    tool: public_schema(value, tool) for tool, value in SCHEMAS[platform].items()
                }
                assert (await mcp.call_tool("check_permissions", {})).isError
                assert not log.exists()
                state = store.list()[0]
                state.pop("source")
                for mode, action_error in (("view", True), ("control", False), ("off", True)):
                    status, payload = request("POST", screen_http.OPERATOR, operator, {
                        **state, "computer_use": mode,
                    })
                    assert status == 200 and payload["computer_use"] == mode
                    assert (await mcp.list_tools()).tools == initial
                    assert (await mcp.call_tool("click", {"pid": 2})).isError is action_error
                assert log.read_text().splitlines() == ["started", '["click", {"pid": 2}]']
                assert request("POST", screen_http.OPERATOR, operator, {
                    **state, "computer_use": "control",
                })[0] == 200
                respond = screen_http.respond
                release = threading.Event()

                def delay_lookup(handler, path, *args):
                    if path == screen_http.CHILD:
                        release.wait(4)
                        handler.close_connection = True
                    else:
                        respond(handler, path, *args)

                monkeypatch.setattr(screen_http, "respond", delay_lookup)
                try:
                    delayed = await mcp.call_tool("click", {"pid": 2})
                    assert delayed.isError and "照会できません" in delayed.content[0].text
                finally:
                    release.set()
                    monkeypatch.setattr(screen_http, "respond", respond)
                assert len(log.read_text().splitlines()) == 2
                store.revoke({key: state[key] for key in screen_state.TARGET})
                assert (await mcp.call_tool("click", {"pid": 2})).isError


def test_sigterm_closes_inflight_upstream_with_open_stdin(monkeypatch, tmp_path):
    import os
    import select
    import subprocess
    import sys
    import time

    from agentstack_mail.screen_mcp import driver_platform
    from test_screen_mcp import FIXTURE

    platform = driver_platform()
    driver, log = tmp_path / "driver", tmp_path / "calls"
    fixture = FIXTURE.replace('SCHEMAS["darwin"]', f"SCHEMAS[{platform!r}]")
    driver.write_text("#!" + sys.executable + "\n" + fixture.replace(
        "log, scenario = sys.argv[1:]", f"log, scenario = {str(log)!r}, 'hang'",
    ))
    driver.chmod(0o700)
    monkeypatch.setenv("AGENTSTACK_SCREEN_PYTHON", sys.executable)
    monkeypatch.setenv("AGENTSTACK_CUA_DRIVER", str(driver))
    with dashboard(monkeypatch, tmp_path, False) as (_request, _operator, store):
        definition = screen_state.definition(
            store.directory.parent, "sample-project", "SampleAgent", "1"*32, "control",
        )
        proc = subprocess.Popen([definition["command"], *definition["args"]],
                                env={**os.environ, **definition["env"]}, text=True,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL)

        def send(method, **fields):
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method, **fields}) + "\n")
            proc.stdin.flush()

        try:
            send("initialize", id=1, params={"protocolVersion": "2025-11-25",
                "capabilities": {}, "clientInfo": {"name": "fixture", "version": "1"}})
            assert select.select([proc.stdout], [], [], 5)[0]
            assert "result" in json.loads(proc.stdout.readline())
            send("notifications/initialized")
            send("tools/call", id=2, params={"name": "click", "arguments": {"pid": 2}})
            deadline = time.monotonic() + 5
            while not (log.exists() and '"click"' in log.read_text()):
                assert time.monotonic() < deadline
                time.sleep(0.05)
            upstream_pid = int(log.with_suffix(".pid").read_text())
            proc.terminate()
            assert proc.wait(timeout=6) == 0
            with pytest.raises(ProcessLookupError):
                os.kill(upstream_pid, 0)
            target = {key: store.list()[0][key] for key in screen_state.TARGET}
            assert store.recent(target)[0]["result"] == "upstream_error"
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            pid_file = log.with_suffix(".pid")
            if pid_file.exists():
                pid = int(pid_file.read_text())
                status = subprocess.run(["ps", "-p", str(pid), "-o", "command="],
                                        capture_output=True, text=True)
                if str(driver) in status.stdout:
                    os.kill(pid, 15)
