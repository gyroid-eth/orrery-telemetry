import asyncio
import base64
import io
import json
import os
import subprocess
import sys

import pytest
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from PIL import Image

from agentstack_mail import screen_contract as contract
from agentstack_mail.screen_mcp import (
    MAX_ARGUMENT_BYTES, MAX_BYTES, MAX_TEXT_BYTES, Relay, SCHEMAS, ScreenServer, TRUNCATED,
    _describe_argument_error, bound_result, driver_parameters, public_schema,
)


FIXTURE = """\
import asyncio
import json
import os
from pathlib import Path
import sys
from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server
from agentstack_mail.screen_mcp import SCHEMAS

log, scenario = sys.argv[1:]
server = Server("cua-driver", version="0.55.0")
with open(log, "a") as out:
    out.write("started\\n")
Path(log + ".pid").write_text(str(os.getpid()))

@server.list_tools()
async def tools():
    definitions = SCHEMAS["darwin"]
    from agentstack_mail.screen_mcp import FRAME
    result = [types.Tool(name=name, **definition) for name, definition in definitions.items()
              if name != "move_window"]
    if "move_window" in definitions:
        result.append(types.Tool(name="set_window_frame", **FRAME))
    if scenario == "schema":
        result[0].inputSchema = {"type": "object"}
    return result

@server.call_tool()
async def call(name, arguments):
    with open(log, "a") as out:
        out.write(json.dumps([name, arguments])+"\\n")
    if scenario == "hang":
        await asyncio.sleep(60)
    if scenario == "exit":
        raise SystemExit(5)
    structured = {"status": "ok"}
    if name == "list_windows":
        structured = {"windows": [{"pid": 2, "window_id": 3, "layer": 0, "app_name": "Fixture",
                                   "title": "", "is_on_screen": True, "z_index": 1,
                                   "bounds": dict(x=0, y=0, width=600, height=400)}]}
    if name == "get_window_state":
        structured = {"pid": 2, "window_id": 3, "window_title": "fixture title",
                      "tree_markdown": "- [27] Button Synthetic", "snapshot_id": "s00000001"}
    return types.CallToolResult(content=[types.TextContent(type="text", text="fixture")],
                                structuredContent=structured)

async def run():
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())

asyncio.run(run())
"""


class Authority:
    mode = "off"
    unavailable = False

    def __init__(self):
        self.events = []

    async def status(self):
        if self.unavailable:
            from agentstack_mail.screen_mcp import ScreenError
            raise ScreenError("fixture unavailable")
        return {"computer_use": self.mode}

    async def event(self, *event):
        self.events.append(event)


@pytest.fixture
def upstream(tmp_path):
    driver = tmp_path / "driver.py"
    driver.write_text(FIXTURE)
    log = tmp_path / "calls"

    def config(scenario):
        return StdioServerParameters(command=sys.executable, args=[str(driver), str(log), scenario])

    return config, log


@pytest.fixture
def slow_start_allowed(monkeypatch):
    # The fixture driver is a Python process. A busy test machine can need more than the
    # three seconds the real driver gets, and is then stopped before it writes its log.
    from dashboard import screen_driver_probe as mod
    monkeypatch.setattr(mod, "Relay", lambda *args, **kw: Relay(*args, **{**kw, "timeout": 30}))


@pytest.mark.parametrize("scenario", ["normal", "schema"])
def test_windows_catalog_probe_uses_only_read_only_permission_check(tmp_path, scenario, slow_start_allowed):
    from dashboard.screen_driver_probe import DRIVER_INCOMPATIBLE, probe

    driver, log = tmp_path / "driver.py", tmp_path / "calls"
    driver.write_text(FIXTURE.replace('SCHEMAS["darwin"]', 'SCHEMAS["windows"]'))
    params = StdioServerParameters(command=sys.executable, args=[str(driver), str(log), scenario])
    status = asyncio.run(probe(params))
    calls = log.read_text().splitlines()
    if scenario == "schema":
        assert status == DRIVER_INCOMPATIBLE and calls == ["started"]
    else:
        assert status == 0 and calls == ["started", '["check_permissions", {"prompt": false}]']


def test_windows_catalog_probe_reports_a_running_but_unanswering_daemon(tmp_path, slow_start_allowed):
    from dashboard.screen_driver_probe import DRIVER_NOT_ANSWERING, probe

    driver, log = tmp_path / "driver.py", tmp_path / "calls"
    driver.write_text(FIXTURE.replace('SCHEMAS["darwin"]', 'SCHEMAS["windows"]'))
    params = StdioServerParameters(command=sys.executable, args=[str(driver), str(log), "hang"])
    assert asyncio.run(probe(params)) == DRIVER_NOT_ANSWERING
    assert log.read_text().splitlines() == ["started", '["check_permissions", {"prompt": false}]']


@pytest.mark.parametrize(("phase", "outcome", "cleanup_kind", "expected"), [
    ("open", "timeout", "broken", "not_answering"),
    ("call", "timeout", "broken", "not_answering"),
    ("open", "screen_error", "broken", "incompatible"),
    ("call", "ok", "broken", 0),
    ("open", "file_not_found", "broken", FileNotFoundError),
    ("open", "cancelled", "broken", asyncio.CancelledError),
    ("call", "timeout", "cancelled", asyncio.CancelledError),
    ("call", "timeout", "cancelled_group", BaseExceptionGroup),
])
def test_windows_catalog_probe_preserves_verdict_and_cancellation_on_cleanup_error(
        monkeypatch, phase, outcome, cleanup_kind, expected):
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    import anyio
    from agentstack_mail.screen_mcp import ScreenError
    from dashboard import screen_driver_probe as mod

    cleanup_order = []

    def make_outcome():
        return {
            "ok": None,
            "timeout": TimeoutError("timed out"),
            "screen_error": ScreenError("incompatible"),
            "file_not_found": FileNotFoundError("missing driver"),
            "cancelled": asyncio.CancelledError(),
        }[outcome]

    def make_cleanup():
        if cleanup_kind == "broken":
            return ExceptionGroup("late reply", [anyio.BrokenResourceError()])
        if cleanup_kind == "cancelled":
            return asyncio.CancelledError()
        return BaseExceptionGroup("cancelled", [asyncio.CancelledError()])

    @asynccontextmanager
    async def failing_transport():
        try:
            yield
        finally:
            cleanup_order.append("transport")
            raise make_cleanup()

    async def fake_call(name, arguments):
        assert (name, arguments) == ("check_permissions", {"prompt": False})
        error = make_outcome()
        if error is not None:
            raise error
        return SimpleNamespace(isError=False, structuredContent={"effect": "ok"})

    async def fake_open(self, stack):
        stack.callback(cleanup_order.append, "diagnostics")
        await stack.enter_async_context(failing_transport())
        if phase == "open":
            raise make_outcome()
        self.session = SimpleNamespace(call_tool=fake_call)

    monkeypatch.setattr(Relay, "_open", fake_open)
    params = StdioServerParameters(command=sys.executable, args=[])
    expected_value = {
        "not_answering": mod.DRIVER_NOT_ANSWERING,
        "incompatible": mod.DRIVER_INCOMPATIBLE,
    }.get(expected, expected)
    if isinstance(expected_value, type) and issubclass(expected_value, BaseException):
        with pytest.raises(expected_value) as caught:
            asyncio.run(mod.probe(params))
        if expected_value is BaseExceptionGroup:
            assert any(isinstance(exc, asyncio.CancelledError) for exc in caught.value.exceptions)
    else:
        assert asyncio.run(mod.probe(params)) == expected_value
    assert cleanup_order == ["transport", "diagnostics"]


def test_fixed_list_and_live_permissions(upstream):
    asyncio.run(_fixed_list_and_live_permissions(upstream))


async def _fixed_list_and_live_permissions(upstream):
    config, log = upstream
    authority = Authority()
    relay = Relay(SCHEMAS["darwin"], authority, lambda: config("normal"), timeout=4)
    server = ScreenServer(relay)

    async with server._lifespan_manager():
        async def listing():
            result = await server._list_tools_mcp()
            return [tool.model_dump(exclude_none=True) for tool in result]

        fixed = await listing()
        assert {t["name"] for t in fixed} == set(contract.VIEW_TOOLS + contract.CONTROL_TOOLS)
        assert (await server._call_tool_mcp("typo", {})).isError
        assert (await server._call_tool_mcp("check_permissions", {})).isError
        assert not log.exists()

        authority.mode = "view"
        assert await listing() == fixed
        assert (await server._call_tool_mcp("click", {"pid": 2})).isError
        assert (await server._call_tool_mcp("check_permissions", {"prompt": True})).isError
        assert (await server._call_tool_mcp("get_window_state", {
            "pid": 2, "window_id": 3, "screenshot_out_file": "/tmp/fixture.png",
        })).isError
        assert not log.exists()
        read = await server._call_tool_mcp("get_window_state", {"pid": 2, "window_id": 3})
        assert not read.isError
        assert read.structuredContent["window_title"] == "fixture title"

        authority.mode = "control"
        assert await listing() == fixed
        assert not (await server._call_tool_mcp("click", {"pid": 2})).isError
        authority.mode = "off"
        assert (await server._call_tool_mcp("check_permissions", {})).isError
        authority.mode, authority.unavailable = "control", True
        assert (await server._call_tool_mcp("click", {"pid": 2})).isError

    started, first, clicked = log.read_text().splitlines()
    assert started == "started"
    assert json.loads(first) == ["get_window_state", {
        "pid": 2, "window_id": 3, "full_output": False,
        "max_depth": 25, "max_elements": 250, "max_image_dimension": 1280,
    }]
    assert json.loads(clicked) == ["click", {"pid": 2}]
    assert len(authority.events) == 18
    for start, finish in zip(authority.events[::2], authority.events[1::2]):
        assert start[:2] == finish[:2]
        assert start[2] == "start" and finish[2] == "finish"
        assert finish[3] in {"ok", "denied"}
    assert "fixture title" not in repr(authority.events)


@pytest.mark.parametrize("scenario", ["schema", "hang", "exit"])
def test_relay_stops_and_never_replays(upstream, scenario):
    asyncio.run(_relay_stops_and_never_replays(upstream, scenario))


async def _relay_stops_and_never_replays(upstream, scenario):
    config, log = upstream
    authority = Authority()
    authority.mode = "control"
    # The same limit also covers starting the fixture driver (Python and the
    # mcp import). On a slow runner that alone took over 2 seconds, so the
    # click never reached the driver. Only "hang" waits for the full limit.
    relay = Relay(SCHEMAS["darwin"], authority, lambda: config(scenario), timeout=10)
    server = ScreenServer(relay)
    async with server._lifespan_manager():
        assert (await server._call_tool_mcp("click", {"pid": 2})).isError
        assert (await server._call_tool_mcp("click", {"pid": 2})).isError
    assert log.read_text().splitlines() == {
        "schema": ["started"],
        "hang": ["started", '["click", {"pid": 2}]'],
        "exit": ["started", '["click", {"pid": 2}]'],
    }[scenario]
    assert authority.events[-1][-1] == "upstream_error"
    with pytest.raises(ProcessLookupError):
        os.kill(int(log.with_suffix(".pid").read_text()), 0)


def test_bound_tree_and_pixel_coordinates():
    def png(width, height):
        data = io.BytesIO()
        Image.new("RGB", (width, height)).save(data, format="PNG")
        return types.ImageContent(type="image", mimeType="image/png",
                                  data=base64.b64encode(data.getvalue()).decode())

    tree = {"pid": 2, "window_id": 3, "capture_id": "sample",
            "elements": [{"element_index": i + 27, "role": "Button", "depth": 0,
                          "label": "観" * 1000} for i in range(200)]}
    result = bound_result(types.CallToolResult(content=[
        png(1450, 200), png(1280, 900), png(1100, 1000),
        types.TextContent(type="text", text=json.dumps(tree, ensure_ascii=False)),
    ], structuredContent=tree))

    assert len(result.model_dump_json().encode()) < MAX_BYTES
    limited = result.structuredContent
    assert len(json.dumps(limited, ensure_ascii=False).encode()) <= MAX_TEXT_BYTES + 2000
    assert limited["capture_id"] == "sample"
    assert limited["elements"] == tree["elements"][:len(limited["elements"])]
    assert 0 < len(limited["elements"]) < len(tree["elements"])
    assert [block.data for block in result.content if isinstance(block, types.ImageContent)] == [png(1280, 900).data]
    assert result.content[-1].text == TRUNCATED


@pytest.mark.parametrize(("platform", "binary", "args"), [
    ("darwin", "cua-driver", ["mcp"]),
    ("linux", "cua-driver", ["mcp"]),
    ("windows", "cua-driver.exe", ["mcp", "--socket", r"\\.\pipe\cua-driver"]),
])
def test_pinned_platform_tool_definitions_and_command(monkeypatch, platform, binary, args):
    monkeypatch.setenv("AGENTSTACK_CUA_DRIVER", "/fixture/" + binary)
    monkeypatch.setenv("AGENTSTACK_SCREEN_BINDING_FILE", "/fixture/private")
    monkeypatch.setenv("WSL_INTEROP", "/fixture/interop")
    monkeypatch.setenv("WSLENV", "AGENTSTACK_SCREEN_BINDING_FILE/w")
    monkeypatch.setenv("CUA_DRIVER_RS_TELEMETRY_ENABLED", "true")
    monkeypatch.setenv("CUA_DRIVER_RS_UPDATE_CHECK", "true")
    params = driver_parameters(platform)
    assert params.command == "/fixture/" + binary
    assert params.args == args and params.env["WSL_INTEROP"] == "/fixture/interop"
    assert "AGENTSTACK_SCREEN_BINDING_FILE" not in params.env
    assert params.env["CUA_DRIVER_RS_TELEMETRY_ENABLED"] == "false"
    assert params.env["CUA_DRIVER_RS_UPDATE_CHECK"] == "false"
    if platform == "windows":
        assert set(params.env["WSLENV"].split(":")) == {
            "CUA_DRIVER_RS_TELEMETRY_ENABLED/w",
            "CUA_DRIVER_RS_UPDATE_CHECK/w",
        }
    else:
        assert "WSLENV" not in params.env
    definitions = SCHEMAS[platform]
    expected = set(contract.VIEW_TOOLS + contract.CONTROL_TOOLS)
    assert set(definitions) == (expected if platform == "darwin" else expected - {"move_window"})
    read = public_schema(definitions["get_window_state"], "get_window_state")
    assert "screenshot_out_file" not in read["properties"]
    assert read["properties"]["max_image_dimension"]["maximum"] == 1280
    check = public_schema(definitions["check_permissions"], "check_permissions")
    assert check["properties"]["prompt"]["const"] is False


@pytest.mark.parametrize("version", ["0.55.0", "0.56.0"])
@pytest.mark.parametrize(("platform", "name"), [("darwin", "cua-driver"), ("windows", "cua-driver.exe")])
def test_driver_receives_opt_outs_after_executable_change(monkeypatch, tmp_path, version, platform, name):
    binary = tmp_path / version / name
    binary.parent.mkdir()
    binary.write_text(
        "#!/bin/sh\n"
        f"echo {version}\n"
        'echo "$CUA_DRIVER_RS_TELEMETRY_ENABLED"\n'
        'echo "$CUA_DRIVER_RS_UPDATE_CHECK"\n'
    )
    binary.chmod(0o755)
    monkeypatch.setenv("AGENTSTACK_CUA_DRIVER", str(binary))
    monkeypatch.setenv("CUA_DRIVER_RS_TELEMETRY_ENABLED", "true")
    monkeypatch.setenv("CUA_DRIVER_RS_UPDATE_CHECK", "true")

    params = driver_parameters(platform)
    output = subprocess.check_output([params.command, *params.args], env=params.env, text=True)

    assert output.splitlines() == [version, "false", "false"]


def test_argument_errors_explain_limit_and_never_echo_secrets(upstream):
    asyncio.run(_argument_errors_explain_limit_and_never_echo_secrets(upstream))


async def _argument_errors_explain_limit_and_never_echo_secrets(upstream):
    config, log = upstream
    authority = Authority()
    authority.mode = "view"
    relay = Relay(SCHEMAS["darwin"], authority, lambda: config("normal"), timeout=4)
    server = ScreenServer(relay)

    async def call_err(name, args):
        result = await server._call_tool_mcp(name, args)
        assert result.isError
        return result.content[0].text

    async with server._lifespan_manager():
        msg = await call_err("get_window_state", {"pid": 2, "window_id": 3, "max_elements": 1500})
        assert msg == "`max_elements` は 250 以下にしてください（指定は 1500）。許可の問題ではありません。"

        msg = await call_err("get_window_state", {"pid": 2, "window_id": 3, "max_depth": 0})
        assert "`max_depth`" in msg and "1" in msg and "0" in msg and "許可の問題ではありません。" in msg

        msg = await call_err("check_permissions", {"prompt": True})
        assert "`prompt`" in msg and "false" in msg and "許可の問題ではありません。" in msg

        msg = await call_err("get_window_state", {
            "pid": 2, "window_id": 3, "screenshot_out_file": "/tmp/secret-capture.png",
        })
        assert "`screenshot_out_file`" in msg and "許可の問題ではありません。" in msg
        assert "secret-capture" not in msg

        msg = await call_err("get_window_state", {
            "pid": 2, "window_id": 3, "secret_key_xyz": "secret_val_xyz",
        })
        assert "定義にない引数" in msg and "許可の問題ではありません。" in msg
        assert "secret_key_xyz" not in msg and "secret_val_xyz" not in msg

        msg = await call_err("get_window_state", {
            "pid": 2, "window_id": 3, "tree_format": "SECRET_TOKEN_999",
        })
        assert "`tree_format`" in msg and "markdown" in msg and "許可の問題ではありません。" in msg
        assert "SECRET_TOKEN_999" not in msg

        msg = await call_err("get_window_state", {"pid": 2, "window_id": 3, "max_elements": True})
        assert "`max_elements`" in msg and "型" in msg and "許可の問題ではありません。" in msg
        assert "True" not in msg

        msg = await call_err("get_window_state", {"pid": 2})
        assert "必須引数 `window_id`" in msg and "許可の問題ではありません。" in msg

        big = {"pid": 2, "window_id": 3, "extra": "SECRET_BIG_" * 7000}
        msg = await call_err("get_window_state", big)
        expected_bytes = len(json.dumps(big, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode())
        assert expected_bytes > MAX_ARGUMENT_BYTES
        assert str(MAX_ARGUMENT_BYTES) in msg and str(expected_bytes) in msg
        assert "許可の問題ではありません。" in msg and "SECRET_BIG_" not in msg

        msg = await call_err("get_window_state", {"pid": 2, "window_id": 3, "max_elements": float("nan")})
        assert "形式が無効" in msg and "許可の問題ではありません。" in msg

        msg = await call_err("hotkey", {"pid": 2, "keys": [123]})
        assert "`keys[0]`" in msg and "string" in msg and "許可の問題ではありません。" in msg

        msg = await call_err("click", {"pid": 2, "target": {"x": "bad"}})
        assert "必須引数 `target.kind`" in msg and "許可の問題ではありません。" in msg

    assert not log.exists()
    assert all(ev[3] == "denied" for ev in authority.events if ev[2] == "finish")

    # Exercise minItems / maxItems / maxLength / minLength directly via Draft202012Validator.
    from jsonschema import Draft202012Validator

    item_validator = Draft202012Validator({
        "type": "object",
        "properties": {
            "text": {"type": "string", "minLength": 2, "maxLength": 4},
            "keys": {"type": "array", "minItems": 2, "maxItems": 3},
        },
        "additionalProperties": False,
    })
    too_short = _describe_argument_error("t", item_validator, {"text": "x"})
    assert "`text`" in too_short and "2" in too_short and "1" in too_short and "x" not in too_short.replace("`text`", "")
    too_long = _describe_argument_error("t", item_validator, {"text": "SECRET_LONG"})
    assert "`text`" in too_long and "4" in too_long and "11" in too_long and "SECRET_LONG" not in too_long
    too_few = _describe_argument_error("t", item_validator, {"keys": ["a"]})
    assert "`keys`" in too_few and "2" in too_few and "1" in too_few
    too_many = _describe_argument_error("t", item_validator, {"keys": ["a", "b", "c", "d"]})
    assert "`keys`" in too_many and "3" in too_many and "4" in too_many


def test_move_window(monkeypatch, upstream):
    config, log = upstream
    auth = Authority()
    relay = Relay(SCHEMAS["darwin"], auth, lambda: config("normal"))
    displays = [dict(display_id=7, x=-1200, y=-800, width=1200, height=800)]
    monkeypatch.setattr("agentstack_mail.screen_mcp.active_displays", lambda: displays)
    args = dict(pid=2, window_id=3, display_id=7)

    async def exercise():
        async with ScreenServer(relay)._lifespan_manager():
            auth.mode = "view"
            assert (await relay.call("move_window", args)).isError
            assert not log.exists()
            result = await relay.call("list_windows", {})
            assert result.structuredContent["displays"] == displays
            assert json.loads(result.content[0].text)["displays"] == displays
            auth.mode = "control"
            assert (await relay.call("move_window", dict(args, pid=4))).isError
            assert not (await relay.call("move_window", args)).isError
            displays.clear()
            assert (await relay.call("move_window", args)).isError
            frames = [json.loads(line)[1] for line in log.read_text().splitlines()
                      if "set_window_frame" in line]
            assert frames == [dict(pid=2, window_id=3, x=-900, y=-600, width=600, height=400)]

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("on_current_space", "frame_error", "expect_space_hint"),
    [
        (False, True, True),
        (False, False, False),
        (True, True, False),
        (None, True, False),
    ],
)
def test_move_window_reports_other_space_only_after_failure(
    monkeypatch, on_current_space, frame_error, expect_space_hint
):
    auth = Authority()
    auth.mode = "control"
    relay = Relay(SCHEMAS["darwin"], auth, lambda: None)
    calls = []

    window = {"pid": 2, "window_id": 3, "layer": 0,
              "bounds": dict(x=0, y=0, width=600, height=400)}
    if on_current_space is not None:
        window["on_current_space"] = on_current_space

    class FakeSession:
        async def call_tool(self, name, arguments):
            calls.append(name)
            if name == "list_windows":
                return types.CallToolResult(
                    content=[], structuredContent={"windows": [window]}, isError=False
                )
            return types.CallToolResult(
                content=[types.TextContent(type="text", text="tool_invocation_failed")],
                isError=frame_error,
            )

    relay.session = FakeSession()
    monkeypatch.setattr(
        "agentstack_mail.screen_mcp.active_displays",
        lambda: [dict(display_id=7, x=0, y=0, width=1200, height=800)],
    )

    async def exercise():
        async with ScreenServer(relay)._lifespan_manager():
            return await relay.call("move_window", dict(pid=2, window_id=3, display_id=7))

    result = asyncio.run(exercise())
    # Never refuse before calling set_window_frame.
    assert calls == ["list_windows", "set_window_frame"]
    assert result.isError is frame_error
    if expect_space_hint:
        assert "別の Space" in result.content[0].text
        assert "1 回表示" in result.content[0].text
        assert auth.events[-1][3] == "upstream_error"
    elif frame_error:
        assert result.content[0].text == "tool_invocation_failed"
        assert auth.events[-1][3] == "upstream_error"
    else:
        assert auth.events[-1][3] == "ok"
