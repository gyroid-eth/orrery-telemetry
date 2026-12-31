"""Choosing the tools a child is given: ``base`` and ``tools`` (stage 1).

- The default base preserves unrelated launch settings.
- ``base: mail-only`` gives only ORRERY Mail plus what ``tools`` names.
- A requested selection fails closed if its proxy or configuration is unavailable.
- "Read only" screen access exposes only the classification table's tools.

Every test runs with a temporary HOME, runtime and fake tmux/claude/codex; no
live Mail, dashboard or user configuration is touched.
"""
from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import shlex
import subprocess
import sys
import tempfile
import tomllib

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from _dashboard_http_fixture import install_offline_quotas  # noqa: E402
from _env_isolation import is_inherited_stack_variable  # noqa: E402


def _set_test_environment(monkeypatch, state):
    for key in tuple(os.environ):
        if is_inherited_stack_variable(key) or key in {"AGENT_NAME", "PARENT_AGENT", "PROJECT_KEY"}:
            monkeypatch.delenv(key)
    test_home = state / "home"
    mail = state / "mail"
    test_home.mkdir(exist_ok=True)
    mail.mkdir(exist_ok=True)
    settings = {
        "HOME": str(test_home),
        "AGENTSTACK_HOME": str(state / "agentstack"),
        "AGENTSTACK_LABEL_PREFIX": "org.agentstack.test.child-tools",
        "AGENTSTACK_RUNTIME_DIR": str(state / "runtime"),
        "AGENTSTACK_HOOKS_DIR": str(ROOT / "hooks"),
        "AGENTSTACK_CHILD_RESUME_HELPER": str(ROOT / "hooks" / "child_resume.py"),
        "AGENTSTACK_MAIL_HOME": str(mail),
        "AGENTSTACK_MAIL_DB": str(mail / "fixture.sqlite3"),
        "AGENTSTACK_MAIL_ENV": str(mail / "fixture.env"),
        "AGENTSTACK_MCP_URL": "http://127.0.0.1:9/mcp",
        "AGENTSTACK_PORT": "9",
        "AGENTSTACK_CHILD_START_CHECK": "0",
    }
    if os.name == "nt":
        settings["USERPROFILE"] = str(test_home)
    for key, value in settings.items():
        monkeypatch.setenv(key, value)


def _load_fixture_dashboard(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "dashboard" / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return sys.modules[name]


def _isolated_server(shared, state, *, provider=False):
    if shared.DB_PATH == str(state / "mail" / "fixture.sqlite3"):
        return shared
    # Preserve preloaded Dashboard instances and their settings for other tests.
    if not provider:
        return _load_fixture_dashboard("_child_tools_fixture_dashboard", "server.py")
    core = _load_fixture_dashboard("_child_tools_fixture_provider_core", "server.py")
    # The provider entry point installs its extensions onto its cached core.
    # Give it the fixture core during loading and restore the original cache key.
    with pytest.MonkeyPatch.context() as modules:
        modules.setitem(sys.modules, "_orrery_provider_dashboard_core", core)
        return _load_fixture_dashboard("_child_tools_fixture_provider", "provider_server.py")


# The helper modules also import the Dashboard. Set the fixture paths before
# loading any of them, including when this file is collected without conftest.
_TEST_STATE = tempfile.TemporaryDirectory(prefix="child-tools-state-")
_TEST_PATH = pathlib.Path(_TEST_STATE.name)
with pytest.MonkeyPatch.context() as isolated:
    _set_test_environment(isolated, _TEST_PATH)
    from dashboard import provider_server as shared_provider
    from dashboard import server as shared_server
    from hooks import child_tools
    import test_claude_resume_mail as resume_fixtures
    from test_claude_child_chrome import (
        ARGV_PROMPT, PRE_CHROME_INNER, _calls, _handoff, _new_session, _records, _log_text,
        for_launch_home, with_ego_environment,
    )
    from test_claude_resume_mail import NAME, SID, child, resume  # noqa: F401
    from test_spawn_child_embed_task import _codex_handoff, _executable, _fake_launch_env
    server = _isolated_server(shared_server, _TEST_PATH)
    provider_server = _isolated_server(shared_provider, _TEST_PATH, provider=True)


@pytest.fixture(scope="module", autouse=True)
def _isolated_child_tools_state():
    with pytest.MonkeyPatch.context() as isolated:
        _set_test_environment(isolated, _TEST_PATH)
        isolated.setattr(resume_fixtures, "server", server)
        for dashboard in (server, provider_server):
            install_offline_quotas(dashboard, monkeypatch=isolated)
        yield


SPAWN = ROOT / "hooks" / "spawn_child.sh"
POLICY = ROOT / "hooks" / "claude_chrome_policy.py"
WINDOWS_MCP = {
    "type": "stdio", "command": "/mnt/c/Users/me/.local/bin/uvx.exe",
    "args": ["--python", "3.14", "windows-mcp@0.8.6", "serve", "--transport", "stdio"],
}
READ_FLAGS = [
    "--allowed-tools",
    "mcp__windows-mcp__Screenshot,mcp__windows-mcp__Snapshot",
    "--disallowed-tools",
    ",".join(f"mcp__windows-mcp__{t}" for t in (
        "App", "Click", "Clipboard", "DisplayInventory", "FileSystem", "Move",
        "MultiEdit", "MultiSelect", "Notification", "PowerShell", "Process",
        "Registry", "Scrape", "Scroll", "Shortcut", "Type", "Wait", "WaitFor")),
]


def _spec(base=None, tools=None):
    return child_tools.normalize(base, tools)


def _claude_json(path: pathlib.Path, *, servers=None, projects=None) -> str:
    path.write_text(json.dumps({"mcpServers": servers or {}, "projects": projects or {}}),
                    encoding="utf-8")
    return str(path)


CLAUDE_CHROME_NAMES = {
    "browser_batch", "computer", "file_upload", "find", "form_input",
    "get_page_text", "gif_creator", "javascript_tool", "list_connected_browsers",
    "navigate", "read_console_messages", "read_network_requests", "read_page",
    "resize_window", "select_browser", "shortcuts_execute", "shortcuts_list",
    "switch_browser", "tabs_close_mcp", "tabs_context_mcp", "tabs_create_mcp",
    "upload_image",
}


@pytest.mark.parametrize("source", ["browser", "legacy", "installer-default"])
@pytest.mark.parametrize("base", ["default", "mail-only"])
def test_claude_browser_approves_exactly_known_names(tmp_path, source, base):
    cj = _claude_json(tmp_path / "c.json")
    spec = _spec(base, {"browser": True} if source == "browser" else None)
    chrome = source == "legacy"
    if source == "installer-default":
        defaults = child_tools.resolve_defaults(
            "browser", provider="claude", cwd=str(tmp_path), claude_json=cj,
            platform="linux")
        spec, chrome = defaults["spec"], defaults["chrome"]
        spec["base"] = base
    plan = child_tools.claude_plan(spec, cwd=str(tmp_path), chrome=chrome,
                                   claude_json=cj, platform="linux")
    assert plan["servers"] == {}
    assert plan["flags"] == ["--allowed-tools", ",".join(
        f"mcp__claude-in-chrome__{name}" for name in sorted(CLAUDE_CHROME_NAMES))]
    assert len(CLAUDE_CHROME_NAMES) == 22
    assert len(child_tools.CLAUDE_CHROME_TOOLS) == 22
    assert pathlib.Path(cj).read_text() == json.dumps({"mcpServers": {}, "projects": {}})


def test_claude_hides_ego_skill_only_when_it_is_installed(tmp_path):
    cj = _claude_json(tmp_path / "c.json")
    skill = tmp_path / "skills/ego-browser"
    skill.mkdir(parents=True)
    plan = child_tools.claude_plan(_spec("default"), cwd=str(tmp_path), chrome=False,
                                   claude_json=cj, platform="linux")
    settings = json.loads(plan["flags"][plan["flags"].index("--settings") + 1])
    assert settings["skillOverrides"] == {"ego-browser": "off"}
    ego = _spec("default", {"browser_mode": "ego", "browser_auth": "public"})
    plan = child_tools.claude_plan(ego, cwd=str(tmp_path), chrome=False,
                                   claude_json=cj, platform="linux", legacy_ego_spawn=True)
    assert "--settings" not in plan["flags"]


@pytest.mark.parametrize("base, flags", [("default", []), ("mail-only", ["--no-chrome"])])
def test_claude_without_browser_keeps_original_plan(tmp_path, base, flags):
    cj = _claude_json(tmp_path / "c.json")
    assert child_tools.claude_plan(_spec(base), cwd=str(tmp_path), chrome=False,
                                   claude_json=cj, platform="linux") == {
        "servers": {}, "flags": flags}


def test_claude_browser_and_screen_share_one_allowed_flag(tmp_path):
    cj = _claude_json(tmp_path / "c.json", servers={"windows-mcp": WINDOWS_MCP})
    spec = _spec(None, {"browser": True,
                       "screen": {"access": "read", "server": "windows-mcp"}})
    flags = child_tools.claude_plan(spec, cwd=str(tmp_path), chrome=False,
                                    claude_json=cj, platform="linux")["flags"]
    assert flags.count("--allowed-tools") == 1
    allowed = flags[flags.index("--allowed-tools") + 1].split(",")
    assert len(allowed) == 24
    assert set(allowed) == {
        *(f"mcp__claude-in-chrome__{name}" for name in CLAUDE_CHROME_NAMES),
        "mcp__windows-mcp__Screenshot", "mcp__windows-mcp__Snapshot"}
    assert flags[2:] == READ_FLAGS[2:]


# --------------------------------------------------------------------------- #
# the selection
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("values, expected", [
    (["browser"], {"browser": {"device": ""}}),
    (["browser:win-brave"], {"browser": {"device": "win-brave"}}),
    (["chrome-extension"], {"chrome_extension": True}),
    (["screen"], {"screen": {"access": "operate",
                            "server": "orrery-screen" if sys.platform == "darwin" else None}}),
    (["screen:read:windows-mcp"], {"screen": {"access": "read", "server": "windows-mcp"}}),
    (["mcp:b,mcp:a"], {"mcp": ["a", "b"]}),
])
def test_cli_forms(values, expected):
    assert _spec(None, child_tools.parse_cli(values)) == {"base": "default", "tools": expected}


@pytest.mark.parametrize("provider", ["claude", "codex", "dsh", "hermes"])
@pytest.mark.parametrize("target", ["standalone", "child"])
def test_combined_tool_prompt_matches_separate_command(provider, target, capsys):
    argv = ["tools", "parse", "--provider", provider, "--tools", "no-screen,efficient-file-io:on"]
    assert child_tools.main(argv + ["--launch-prompt", target]) == 0
    row, prompt = capsys.readouterr().out.split("\n", 1)
    assert child_tools.main(argv) == 0
    assert capsys.readouterr().out == row + "\n"
    assert child_tools.main(["tools", "prompt", "--spec", row.split("\t")[0], "--provider", provider,
                             "--standalone", "1" if target == "standalone" else "0"]) == 0
    assert prompt and prompt == capsys.readouterr().out


@pytest.mark.parametrize("base, tools, message", [
    ("everything", {}, "base must be"),
    (None, {"shell": True}, "unknown tools"),
    (None, {"screen": "look"}, "access must be"),
    (None, {"mcp": ["orrery-mail"]}, "is ORRERY Mail"),
    (None, {"mcp": ["mcp_agent_mail"]}, "is ORRERY Mail"),
    (None, {"mcp": ["a b"]}, "must match"),
    (None, {"mcp": []}, "non-empty list"),
    (None, {"mcp": ["x", "x"]}, "twice"),
    (None, {"screen": {"access": "read", "server": "x"}, "mcp": ["x"]}, "only once"),
    (None, {"browser": {"device": "a b"}}, "must match"),
    (None, {"chrome_extension": False}, "must be true"),
    (None, {"approve_all": ["x"]}, "also in tools.mcp"),
    (None, {"mcp": ["x"], "approve_all": ["y"]}, "also in tools.mcp"),
])
def test_invalid_selections_are_rejected(base, tools, message):
    with pytest.raises(child_tools.ToolsError, match=message):
        _spec(base, tools)


def test_only_a_selection_fails_closed():
    assert not child_tools.restrictive(_spec())
    assert not child_tools.restrictive(_spec("default"))
    assert child_tools.restrictive(_spec("mail-only"))
    assert child_tools.restrictive(_spec(None, {"mcp": ["x"]}))


def test_chrome_fields_and_tools_browser_must_agree():
    spec = _spec(None, {"browser": {"device": "a"}})
    assert child_tools.merge_chrome(spec, True, "a") == (True, "a")
    assert child_tools.merge_chrome(spec, False, "") == (True, "a")
    with pytest.raises(child_tools.ToolsError, match="different browsers"):
        child_tools.merge_chrome(spec, True, "b")


def test_codex_browser_is_chrome_devtools_and_has_no_device_or_builtin_screen():
    child_tools.check_provider(_spec(None, {"browser": True}), "codex")
    with pytest.raises(child_tools.ToolsError, match="deviceId"):
        child_tools.check_provider(_spec(None, {"browser": {"device": "d"}}), "codex")
    with pytest.raises(child_tools.ToolsError, match="no built-in screen"):
        child_tools.check_provider(child_tools.normalize(tools={"screen": "operate"}, platform="linux"), "codex")


def test_chrome_extension_selection_requires_codex_and_a_configured_plugin(monkeypatch):
    spec = _spec(None, {"chrome_extension": True})
    for provider in ("claude", "dsh", "hermes"):
        with pytest.raises(child_tools.ToolsError, match="only for Codex"):
            child_tools.check_provider(spec, provider)
    with pytest.raises(child_tools.ToolsError, match="is not in the user's Codex config"):
        child_tools.codex_apply({}, spec)
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(child_tools.ToolsError, match="cannot be combined with orrery-screen"):
        child_tools.check_provider(_spec(None, {"chrome_extension": True, "mcp": ["orrery-screen"]}), "codex")


# --------------------------------------------------------------------------- #
# Claude plan
# --------------------------------------------------------------------------- #
def test_mail_only_adds_no_chrome_unless_a_browser_was_chosen(tmp_path):
    cj = _claude_json(tmp_path / "c.json")
    plan = child_tools.claude_plan(_spec("mail-only"), cwd=str(tmp_path), chrome=False,
                                   claude_json=cj, platform="linux")
    assert plan == {"servers": {}, "flags": ["--no-chrome"]}
    plan = child_tools.claude_plan(_spec("mail-only", {"browser": True}), cwd=str(tmp_path),
                                   chrome=True, claude_json=cj, platform="linux")
    assert plan["flags"] == ["--allowed-tools", ",".join(child_tools.claude_chrome_allowed_tools())]


def test_default_base_with_a_server_does_not_touch_chrome(tmp_path):
    cj = _claude_json(tmp_path / "c.json", servers={"notes": {"command": "/usr/bin/notes"}})
    plan = child_tools.claude_plan(_spec(None, {"mcp": ["notes"]}), cwd=str(tmp_path),
                                   chrome=False, claude_json=cj, platform="linux")
    # Selecting a server copies it; its tools are not approved (review of
    # #149: never approve a whole server, and never more than the table knows).
    assert plan == {"servers": {"notes": {"command": "/usr/bin/notes"}}, "flags": []}


@pytest.mark.parametrize("project", [
    {"enabledMcpServers": ["computer-use"]},
    {"enabledMcpServers": ["computer-use"], "disabledMcpServers": ["computer-use"]},
    {},
])
def test_mac_mail_only_denies_native_computer_use_at_launch(tmp_path, project):
    cj = _claude_json(tmp_path / "c.json", projects={str(tmp_path): project})
    plan = child_tools.claude_plan(
        _spec("mail-only"), cwd=str(tmp_path), chrome=False, claude_json=cj, platform="darwin")
    assert plan["servers"] == {}
    flags = plan["flags"]
    assert json.loads(flags[flags.index("--settings") + 1]) == {
        "deniedMcpServers": [{"serverName": "computer-use"}]}
    assert flags[flags.index("--disallowed-tools") + 1] == "mcp__computer-use"
    assert "--no-chrome" in flags


def test_mail_only_on_linux_does_not_read_computer_use(tmp_path):
    cj = _claude_json(tmp_path / "c.json",
                      projects={str(tmp_path): {"enabledMcpServers": ["computer-use"]}})
    plan = child_tools.claude_plan(_spec("mail-only"), cwd=str(tmp_path), chrome=False,
                                   claude_json=cj, platform="linux")
    assert plan["flags"] == ["--no-chrome"]


@pytest.mark.parametrize("access", ["read", "operate"])
@pytest.mark.parametrize("source", [None, "cua-driver", "orrery-screen"])
def test_mac_claude_first_prompt_config_only_has_managed_screen(tmp_path, source, access):
    native = {"command": "/fixture/native-computer-use"}
    relay = {"command": "/fixture/relay", "args": ["-m", "agentstack_mail.screen_mcp"]}
    config = _claude_json(tmp_path / "on.json", servers={
        "computer-use": native, "cua-driver": {"command": "/fixture/cua-driver"},
    }, projects={str(tmp_path): {"enabledMcpServers": ["computer-use"]}})
    spec = child_tools.normalize("mail-only", {"screen": {"access": access, "server": source}},
                                 platform="darwin")
    plan = child_tools.claude_plan(spec, cwd=str(tmp_path), chrome=False,
                                   claude_json=config, platform="darwin", managed_screen=relay)
    projected = child_tools.claude_config({"command": "/fixture/mail"}, claude_json=config,
                                          servers=plan["servers"])
    assert projected["mcpServers"] == {"orrery-mail": {"command": "/fixture/mail"},
                                        "orrery-screen": relay}
    assert "mcp__computer-use" in plan["flags"]
    assert "mcp__orrery-screen__get_window_state" in " ".join(plan["flags"])
    assert "computer-use" not in child_tools.prompt_text(spec, "claude", False)


def test_read_only_windows_mcp_allows_only_the_table_tools(tmp_path):
    cj = _claude_json(tmp_path / "c.json", servers={"windows-mcp": WINDOWS_MCP})
    plan = child_tools.claude_plan(
        _spec("mail-only", {"screen": {"access": "read", "server": "windows-mcp"}}),
        cwd=str(tmp_path), chrome=False, claude_json=cj, platform="linux")
    assert plan["servers"] == {"windows-mcp": WINDOWS_MCP}
    assert plan["flags"] == ["--no-chrome", *READ_FLAGS]
    prompt = child_tools.prompt_text(
        _spec("mail-only", {"screen": {"access": "read", "server": "windows-mcp"}}),
        "claude")
    assert "computer use, read (MCP server windows-mcp)" in prompt
    assert "The computer use tools are read only: do not click, type or open applications." in prompt


SCREEN_OPERATE = ("App", "Click", "DisplayInventory", "Move", "MultiEdit", "MultiSelect",
                  "Scroll", "Shortcut", "Type", "Wait", "WaitFor")
NOT_SCREEN = ("Clipboard", "FileSystem", "Notification", "PowerShell", "Process",
              "Registry", "Scrape")


def test_table_splits_every_tool_into_exactly_one_class():
    table = child_tools.TOOL_TABLE["windows-mcp"]["0.8.6"]
    assert set(table["operate"]) == set(SCREEN_OPERATE)
    tiers = [set(table["read"]), set(table["operate"]), set(NOT_SCREEN)]
    assert set().union(*tiers) == set(table["all"]) and sum(map(len, tiers)) == 20


def test_operate_windows_mcp_approves_only_screen_tools(tmp_path):
    """Review P1-1 (a): operate must not approve PowerShell, Registry, ..."""
    cj = _claude_json(tmp_path / "c.json", servers={"windows-mcp": WINDOWS_MCP})
    plan = child_tools.claude_plan(
        _spec(None, {"screen": {"access": "operate", "server": "windows-mcp"}}),
        cwd=str(tmp_path), chrome=False, claude_json=cj, platform="linux")
    allowed = plan["flags"][plan["flags"].index("--allowed-tools") + 1].split(",")
    denied = plan["flags"][plan["flags"].index("--disallowed-tools") + 1].split(",")
    assert set(allowed) == {f"mcp__windows-mcp__{t}" for t in ("Screenshot", "Snapshot", *SCREEN_OPERATE)}
    assert set(denied) == {f"mcp__windows-mcp__{t}" for t in NOT_SCREEN}
    assert "mcp__windows-mcp__PowerShell" not in allowed


def test_everything_needs_its_own_explicit_selection(tmp_path):
    cj = _claude_json(tmp_path / "c.json", servers={"windows-mcp": WINDOWS_MCP})
    spec = _spec(None, child_tools.parse_cli(["mcp:windows-mcp:all"]))
    assert spec["tools"] == {"mcp": ["windows-mcp"], "approve_all": ["windows-mcp"]}
    plan = child_tools.claude_plan(spec, cwd=str(tmp_path), chrome=False,
                                   claude_json=cj, platform="linux")
    allowed = plan["flags"][plan["flags"].index("--allowed-tools") + 1].split(",")
    assert "mcp__windows-mcp__PowerShell" in allowed and len(allowed) == 20
    assert "arbitrary code" in child_tools.prompt_text(spec, "claude")


@pytest.mark.parametrize("definition", [
    {"command": "/usr/bin/uvx", "args": ["windows-mcp@0.9.0"]},
    {"command": "/home/me/windows-mcp.sh"},
])
def test_unknown_version_is_never_approved_as_a_whole(tmp_path, definition):
    """Review P1-1 (c): an upgraded or unknown server gets no approval at
    all, so a resume cannot widen what the launch approved."""
    cj = _claude_json(tmp_path / "c.json", servers={"windows-mcp": definition})
    for tools in ({"screen": {"access": "operate", "server": "windows-mcp"}},
                  {"mcp": ["windows-mcp"]}):
        plan = child_tools.claude_plan(_spec(None, tools), cwd=str(tmp_path),
                                       chrome=False, claude_json=cj, platform="linux")
        assert plan["flags"] == []
    with pytest.raises(child_tools.ToolsError, match="cannot list"):
        child_tools.claude_plan(_spec(None, {"mcp": ["windows-mcp"], "approve_all": ["windows-mcp"]}),
                                cwd=str(tmp_path), chrome=False, claude_json=cj, platform="linux")


def test_codex_operate_exposes_and_approves_only_screen_tools():
    config = {"mcp_servers": {
        "windows-mcp": {"command": "/mnt/c/uvx.exe", "args": ["windows-mcp@0.8.6"]},
        "node_repl": {"command": "/usr/bin/node_repl"}}}
    child_tools.codex_apply(config, _spec("mail-only", {
        "screen": {"access": "operate", "server": "windows-mcp"}, "mcp": ["node_repl"]}))
    windows = config["mcp_servers"]["windows-mcp"]
    screen = {"Screenshot", "Snapshot", *SCREEN_OPERATE}
    assert set(windows["enabled_tools"]) == screen
    assert set(windows["tools"]) == screen
    node = config["mcp_servers"]["node_repl"]
    assert node == {"command": "/usr/bin/node_repl", "enabled": True,
                    "required": True, "startup_timeout_sec": 60}
    for server_cfg in config["mcp_servers"].values():
        assert "default_tools_approval_mode" not in server_cfg


CHROME_DEVTOOLS = {"command": "npx", "args": ["-y", "chrome-devtools-mcp@latest", "--autoConnect"]}
ARBITRARY = ("evaluate_script", "upload_file", "take_heapsnapshot",
             "performance_start_trace", "performance_stop_trace", "lighthouse_audit",
             "get_network_request", "take_screenshot", "take_snapshot")


def test_chrome_devtools_table_splits_every_tool_into_one_class():
    table = child_tools.TOOL_TABLE["chrome-devtools-mcp"]["1.10.1"]
    tiers = [set(table["read"]), set(table["operate"])]
    assert set().union(*tiers) == set(table["all"]) and sum(map(len, tiers)) == 30
    # the name-classified entry exposes exactly the same names, and no "all"
    star = child_tools.TOOL_TABLE["chrome-devtools-mcp"]["*"]
    assert star["read"] == table["read"] and star["operate"] == table["operate"]
    assert "all" not in star


@pytest.mark.parametrize("args", [
    ["-y", "chrome-devtools-mcp@latest", "--autoConnect"],
    ["chrome-devtools-mcp", "--autoConnect"],
    ["-y", "chrome-devtools-mcp@9.9.9"],
    ["-y", "chrome-devtools-mcp@1.10.1"],
])
def test_codex_browser_exposes_and_approves_only_the_listed_names(args):
    config = {"mcp_servers": {"chrome-devtools": {
        "command": "npx", "args": args,
        "default_tools_approval_mode": "approve",
        "tools": {"new_unknown_tool": {"approval_mode": "approve"}}}}}
    child_tools.codex_apply(config, _spec(None, {"browser": True}))
    server = config["mcp_servers"]["chrome-devtools"]
    table = child_tools.TOOL_TABLE["chrome-devtools-mcp"]["*"]
    names = set(table["read"]) | set(table["operate"])
    assert server["enabled"] is True
    assert set(server["enabled_tools"]) == names == set(server["tools"])
    assert all(v == {"approval_mode": "approve"} for v in server["tools"].values())
    assert "default_tools_approval_mode" not in server
    for tool in ARBITRARY:
        assert server["tools"][tool] == {"approval_mode": "approve"}
    assert "new_unknown_tool" not in server["enabled_tools"]


def test_codex_browser_read_only_through_the_screen_form():
    config = {"mcp_servers": {"chrome-devtools": dict(CHROME_DEVTOOLS)}}
    child_tools.codex_apply(config, _spec(None, {
        "screen": {"access": "read", "server": "chrome-devtools"}}))
    table = child_tools.TOOL_TABLE["chrome-devtools-mcp"]["*"]
    assert set(config["mcp_servers"]["chrome-devtools"]["enabled_tools"]) == set(table["read"])


def test_codex_temporary_browser_works_with_noninteractive_approval(monkeypatch):
    monkeypatch.setattr(child_tools.shutil, "which", lambda _name: "/fixture/npx")
    config = {"approval_policy": "never", "mcp_servers": {"other": {"command": "/fixture/mcp"}}}
    child_tools.codex_apply(config, _spec("mail-only", {"browser_mode": "temporary"}))
    server = config["mcp_servers"]["chrome-devtools"]
    assert "--isolated" in server["args"]
    assert config["approval_policy"] == "never"
    known = set(child_tools.TOOL_TABLE["chrome-devtools-mcp"]["1.10.1"]["all"])
    assert set(server["enabled_tools"]) == set(server["tools"]) == known
    assert all(tool["approval_mode"] == "approve" for tool in server["tools"].values())
    assert "default_tools_approval_mode" not in server
    assert "tools" not in config["mcp_servers"]["other"]


@pytest.mark.parametrize("sandbox", [False, True])
def test_claude_sandbox_setting_merges_with_the_native_screen_filter(sandbox, tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    flags = child_tools.claude_native_screen_flags(platform="darwin")
    result = child_tools.claude_sandbox_flags(flags, sandbox=sandbox, cwd=str(tmp_path))
    assert result.count("--settings") == 1
    assert result[2:] == flags[2:]
    assert json.loads(result[1]) == {**json.loads(flags[1]), "sandbox": {"enabled": sandbox},
                                     "permissions": {"allow": ["WebSearch", "WebFetch"]}}


@pytest.mark.parametrize("scope", ["user", "project", "local"])
@pytest.mark.parametrize("rule", ["deny", "ask"])
def test_claude_child_respects_web_rules(tmp_path, monkeypatch, scope, rule):
    config = tmp_path / "config"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    work = tmp_path / "work"
    (work / ".git").mkdir(parents=True)
    cwd = work / "subdir"
    cwd.mkdir()
    path = (config if scope == "user" else work / ".claude") / (
        "settings.local.json" if scope == "local" else "settings.json")
    path.parent.mkdir()
    path.write_text(json.dumps({"permissions": {rule: ["WebFetch(domain:example.org)"]}}))
    assert child_tools.claude_child_web_settings(cwd) == {"permissions": {"allow": ["WebSearch"]}}
    path.write_text(json.dumps({"permissions": {rule: ["WebFetch", "WebSearch"]}}))
    assert child_tools.claude_child_web_settings(cwd) == {}
    path.write_text("{")
    assert child_tools.claude_child_web_settings(cwd) == {}


def test_browser_read_cannot_approve_host_file_output_arguments():
    config = {"mcp_servers": {"chrome-devtools": dict(CHROME_DEVTOOLS)}}
    child_tools.codex_apply(config, _spec(None, {
        "screen": {"access": "read", "server": "chrome-devtools"}}))
    approved = config["mcp_servers"]["chrome-devtools"]["tools"]
    assert not {"take_snapshot", "take_screenshot", "get_network_request"} & approved.keys()
    assert not {"navigate_page", "evaluate_script", "upload_file"} & approved.keys()


def test_browser_operate_approves_all_known_names_without_a_version_pin():
    config = {"mcp_servers": {"chrome-devtools": dict(CHROME_DEVTOOLS)}}
    child_tools.codex_apply(config, _spec(None, {
        "screen": {"access": "operate", "server": "chrome-devtools"}}))
    server = config["mcp_servers"]["chrome-devtools"]
    known = set(child_tools.TOOL_TABLE["chrome-devtools-mcp"]["1.10.1"]["all"])
    assert set(server["enabled_tools"]) == set(server["tools"]) == known
    assert "default_tools_approval_mode" not in server


@pytest.mark.parametrize("definition", [
    {"command": "node", "args": ["/tmp/chrome-devtools-mcp"]},
    {"command": "node", "args": ["/tmp/chrome-devtools-mcp@1.10.1"]},
    {"command": "npx", "args": ["--package", "chrome-devtools-mcp@1.10.1",
                                "node", "/tmp/custom-mcp.js"]},
    {"command": "npx", "args": ["-p", "chrome-devtools-mcp@latest", "other-server"]},
    {"command": "npx", "args": ["other-server", "chrome-devtools-mcp@1.10.1"]},
    {"command": "npx", "args": ["--", "-y", "chrome-devtools-mcp@1.10.1"]},
])
def test_chrome_package_in_wrapper_or_dependency_never_gets_approved(definition):
    assert child_tools.table_entry(definition) is None
    for selection in ({"browser": True},
                      {"screen": {"access": "read", "server": "chrome-devtools"}},
                      {"mcp": ["chrome-devtools"], "approve_all": ["chrome-devtools"]}):
        with pytest.raises(child_tools.ToolsError):
            child_tools.codex_apply({"mcp_servers": {"chrome-devtools": definition.copy()}},
                                    _spec(None, selection))


def test_browser_server_name_does_not_classify_a_different_package():
    with pytest.raises(child_tools.ToolsError, match="does not run chrome-devtools"):
        child_tools.codex_apply({"mcp_servers": {"chrome-devtools": {
            "command": "uvx", "args": ["windows-mcp@0.8.6"]}}},
            _spec(None, {"browser": True}))


@pytest.mark.parametrize("access", ["read", "operate"])
def test_codex_browser_and_another_screen_have_independent_approvals(access):
    config = {"mcp_servers": {
        "cdp": dict(CHROME_DEVTOOLS),
        "windows-mcp": {"command": "uvx", "args": ["windows-mcp@0.8.6"]}}}
    child_tools.codex_apply(config, _spec(None, {
        "browser": True, "screen": {"access": access, "server": "windows-mcp"}}))
    chrome = child_tools.TOOL_TABLE["chrome-devtools-mcp"]["*"]
    assert set(config["mcp_servers"]["cdp"]["enabled_tools"]) == \
        set(chrome["read"] + chrome["operate"])
    windows = {"Screenshot", "Snapshot"}
    if access == "operate":
        windows.update(SCREEN_OPERATE)
    assert set(config["mcp_servers"]["windows-mcp"]["enabled_tools"]) == windows


def test_claude_pinned_chrome_read_explicitly_denies_operating_and_file_tools(tmp_path):
    cj = _claude_json(tmp_path / "c.json", servers={"cdp": {
        "command": "/usr/local/bin/npx", "args": ["chrome-devtools-mcp@1.10.1"]}})
    plan = child_tools.claude_plan(_spec(None, {
        "screen": {"access": "read", "server": "cdp"}}), cwd=str(tmp_path),
        chrome=False, claude_json=cj, platform="linux")
    flags = plan["flags"]
    allowed = set(flags[flags.index("--allowed-tools") + 1].split(","))
    denied = set(flags[flags.index("--disallowed-tools") + 1].split(","))
    table = child_tools.TOOL_TABLE["chrome-devtools-mcp"]["1.10.1"]
    assert allowed == {f"mcp__cdp__{tool}" for tool in table["read"]}
    assert denied == {f"mcp__cdp__{tool}" for tool in table["all"] if tool not in table["read"]}
    assert {"mcp__cdp__navigate_page", "mcp__cdp__evaluate_script", "mcp__cdp__upload_file"} <= denied


def test_claude_pinned_chrome_operate_approves_scripts_and_file_tools(tmp_path):
    cj = _claude_json(tmp_path / "c.json", servers={"cdp": {
        "command": "/usr/local/bin/npx", "args": ["chrome-devtools-mcp@1.10.1"]}})
    plan = child_tools.claude_plan(_spec(None, {
        "screen": {"access": "operate", "server": "cdp"}}), cwd=str(tmp_path),
        chrome=False, claude_json=cj, platform="linux")
    flags = plan["flags"]
    assert "--disallowed-tools" not in flags
    allowed = set(flags[flags.index("--allowed-tools") + 1].split(","))
    assert len(allowed) == 30
    assert {f"mcp__cdp__{tool}" for tool in (*ARBITRARY, "navigate_page")} <= allowed


@pytest.mark.parametrize("version", ["latest", "9.9.9", ""])
@pytest.mark.parametrize("access", ["read", "operate"])
def test_claude_unknown_chrome_version_cannot_hide_unknown_tools(tmp_path, version, access):
    package = "chrome-devtools-mcp" + ("@" + version if version else "")
    cj = _claude_json(tmp_path / "c.json", servers={"cdp": {
        "command": "/usr/local/bin/npx", "args": [package]}})
    with pytest.raises(child_tools.ToolsError, match="must pin"):
        child_tools.claude_plan(_spec(None, {
            "screen": {"access": access, "server": "cdp"}}), cwd=str(tmp_path),
            chrome=False, claude_json=cj, platform="linux")


def test_codex_browser_finds_a_renamed_server_and_needs_one():
    config = {"mcp_servers": {"cdp": dict(CHROME_DEVTOOLS)}}
    child_tools.codex_apply(config, _spec(None, {"browser": True}))
    assert config["mcp_servers"]["cdp"]["enabled"] is True
    with pytest.raises(child_tools.ToolsError, match="chrome-devtools MCP server"):
        child_tools.codex_apply({"mcp_servers": {"x": {"command": "/bin/x"}}},
                                _spec(None, {"browser": True}))
    with pytest.raises(child_tools.ToolsError, match="wrapper"):
        child_tools.codex_apply(
            {"mcp_servers": {"chrome-devtools": {"command": "/home/me/cdp.sh"}}},
            _spec(None, {"browser": True}))


def test_codex_browser_all_needs_a_pinned_version_and_adds_evaluate_script():
    unpinned = {"mcp_servers": {"chrome-devtools": dict(CHROME_DEVTOOLS)}}
    with pytest.raises(child_tools.ToolsError, match="cannot list"):
        child_tools.codex_apply(unpinned, _spec(None, {
            "mcp": ["chrome-devtools"], "approve_all": ["chrome-devtools"]}))
    pinned = {"mcp_servers": {"chrome-devtools": {
        "command": "npx", "args": ["-y", "chrome-devtools-mcp@1.10.1"]}}}
    child_tools.codex_apply(pinned, _spec(None, {
        "mcp": ["chrome-devtools"], "approve_all": ["chrome-devtools"]}))
    assert "evaluate_script" in pinned["mcp_servers"]["chrome-devtools"]["tools"]


def test_codex_browser_mail_only_keeps_other_servers_off_and_describes_itself():
    spec = _spec("mail-only", {"browser": True})
    assert "chrome-devtools MCP server" in child_tools.prompt_text(spec, "codex")
    assert "Claude in Chrome" in child_tools.prompt_text(spec, "claude")
    assert "take_screenshot" in child_tools.prompt_text(spec, "codex")
    assert "take_screenshot" not in child_tools.prompt_text(spec, "claude")


@pytest.mark.parametrize("provider", ["claude", "codex", "dsh", "hermes", "gemini"])
@pytest.mark.parametrize("mode", ["temporary", "personal"])
def test_devtools_screenshot_paths(provider, mode):
    tools = {"browser_mode": mode}
    if mode == "personal" and provider == "claude":
        assert "take_screenshot" not in child_tools.prompt_text(_spec(None, tools), provider)
        tools["personal_browser"] = "chrome"
    prompt = child_tools.prompt_text(_spec(None, tools), provider)
    assert "take_screenshot" in prompt and "omit filePath" in prompt
    assert "require('os').tmpdir()" in prompt
    assert "client-provided workspace roots" in prompt
    assert "take_screenshot" not in child_tools.prompt_text(
        _spec(None, {"browser_mode": "off"}), provider)


def test_codex_all_needs_a_known_version():
    config = {"mcp_servers": {"x": {"command": "/bin/x"}}}
    with pytest.raises(child_tools.ToolsError, match="cannot list"):
        child_tools.codex_apply(config, _spec(None, {"mcp": ["x"], "approve_all": ["x"]}))


def test_mac_codex_screen_through_node_repl_cannot_be_read_only():
    """Mac Codex reaches the screen and Chrome through node_repl (any JS), so
    no tool split exists; it is not in the table and read only is refused."""
    config = {"mcp_servers": {"node_repl": {"command": "/usr/bin/node_repl"}}}
    with pytest.raises(child_tools.ToolsError, match="classification table"):
        child_tools.codex_apply(config, _spec(
            None, {"screen": {"access": "read", "server": "node_repl"}}))


@pytest.mark.parametrize("session, warns", [("0", True), ("2", False)])
def test_wsl_session_zero_is_reported(tmp_path, monkeypatch, session, warns):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    _executable(bindir / "powershell.exe", f"#!/bin/bash\nprintf '{session}\\r\\n'\n")
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    spec = _spec(None, {"screen": {"access": "read", "server": "windows-mcp"}})
    warning = child_tools.windows_session_warning(spec, environ={"WSL_DISTRO_NAME": "Ubuntu"})
    assert ("session 0" in warning) is warns
    # Not WSL, or no screen server: nothing is probed.
    assert child_tools.windows_session_warning(spec, environ={}) == "" or \
        child_tools.running_in_wsl({})
    assert child_tools.windows_session_warning(
        _spec(None, {"mcp": ["x"]}), environ={"WSL_DISTRO_NAME": "Ubuntu"}) == ""


@pytest.mark.parametrize("definition", [
    {"command": "/home/me/windows-mcp.sh", "args": []},          # wrapper: version unknown
    {"command": "/usr/bin/uvx", "args": ["windows-mcp"]},        # unpinned
    {"command": "/usr/bin/uvx", "args": ["windows-mcp@0.9.0"]},  # not in the table
])
def test_read_only_needs_a_known_pinned_version(tmp_path, definition):
    cj = _claude_json(tmp_path / "c.json", servers={"windows-mcp": definition})
    with pytest.raises(child_tools.ToolsError, match="classification table"):
        child_tools.claude_plan(
            _spec(None, {"screen": {"access": "read", "server": "windows-mcp"}}),
            cwd=str(tmp_path), chrome=False, claude_json=cj, platform="linux")


def test_project_scope_wins_over_user_scope(tmp_path):
    cj = _claude_json(tmp_path / "c.json", servers={"x": {"command": "/user/x"}},
                      projects={str(tmp_path): {"mcpServers": {"x": {"command": "/project/x"}}}})
    plan = child_tools.claude_plan(_spec(None, {"mcp": ["x"]}), cwd=str(tmp_path),
                                   chrome=False, claude_json=cj, platform="linux")
    assert plan["servers"]["x"]["command"] == "/project/x"


@pytest.mark.parametrize("definition, message", [
    (None, "is not in ~/.claude.json"),
    ({"command": "/bin/x", "env": {"API_KEY": "secret"}}, "has env values"),
    ({"type": "http", "url": "https://x", "headers": {"Authorization": "b"}}, "has headers values"),
    ({"command": "npx", "args": ["x"]}, "not an absolute path"),
    ({"command": "./x"}, "not an absolute path"),
    ({"command": "/bin/x", "cwd": "rel"}, "relative cwd"),
    ({"type": "http"}, "has no url"),
])
def test_servers_that_cannot_be_copied_stop_the_launch(tmp_path, definition, message):
    servers = {} if definition is None else {"x": definition}
    cj = _claude_json(tmp_path / "c.json", servers=servers)
    with pytest.raises(child_tools.ToolsError, match=message):
        child_tools.claude_plan(_spec(None, {"mcp": ["x"]}), cwd=str(tmp_path),
                                chrome=False, claude_json=cj, platform="linux")


def test_config_keeps_every_mail_alias_on_the_proxy(tmp_path):
    cj = _claude_json(tmp_path / "c.json", servers={"mcp-agent-mail": {"url": "http://x"},
                                                    "notes": {"command": "/bin/n"}})
    config = child_tools.claude_config({"command": "/proxy"}, claude_json=cj,
                                       servers={"notes": {"command": "/bin/n"}})
    assert config == {"mcpServers": {
        "mcp-agent-mail": {"command": "/proxy"}, "orrery-mail": {"command": "/proxy"},
        "notes": {"command": "/bin/n"}}}


# --------------------------------------------------------------------------- #
# Codex config
# --------------------------------------------------------------------------- #
def test_codex_read_only_exposes_and_approves_only_the_table_tools():
    config = {"mcp_servers": {"windows-mcp": {
        "command": "/mnt/c/uvx.exe", "args": ["windows-mcp@0.8.6", "serve"],
        "enabled": False, "default_tools_approval_mode": "approve"}}}
    child_tools.codex_apply(config, _spec(
        "mail-only", {"screen": {"access": "read", "server": "windows-mcp"}}))
    server_cfg = config["mcp_servers"]["windows-mcp"]
    assert server_cfg["enabled"] is True
    assert server_cfg["enabled_tools"] == ["Screenshot", "Snapshot"]
    assert "default_tools_approval_mode" not in server_cfg
    assert server_cfg["tools"] == {"Screenshot": {"approval_mode": "approve"},
                                   "Snapshot": {"approval_mode": "approve"}}


def test_codex_selected_server_must_exist():
    with pytest.raises(child_tools.ToolsError, match="not in the user's Codex"):
        child_tools.codex_apply({"mcp_servers": {}}, _spec("mail-only", {"mcp": ["x"]}))


@pytest.mark.parametrize("selection", [
    {"browser": True},
    {"screen": {"access": "operate", "server": "chosen"}},
    {"mcp": ["chosen"]},
])
def test_codex_only_selected_servers_become_required(selection):
    import copy
    definition = {**CHROME_DEVTOOLS, "enabled": False, "required": False,
                  "startup_timeout_sec": 120, "tool_timeout_sec": 75,
                  "env": {"MODE": "fixture"}}
    config = {"mcp_servers": {"chosen": definition, "other": {"command": "/bin/other"},
                              "agentstack": {"command": "/bin/mail"},
                              "orrery-mail": {"url": "http://localhost/mail"}}}
    before = copy.deepcopy(config)
    child_tools.codex_apply(config, _spec(None, selection))
    chosen = config["mcp_servers"]["chosen"]
    assert chosen["required"] is True and chosen["enabled"] is True
    for key in ("command", "args", "startup_timeout_sec", "tool_timeout_sec", "env"):
        assert chosen[key] == before["mcp_servers"]["chosen"][key]
    for name in ("other", "agentstack", "orrery-mail"):
        assert config["mcp_servers"][name] == before["mcp_servers"][name]


@pytest.mark.parametrize("timeouts, expected", [
    ({}, {"startup_timeout_sec": 60}),
    ({"startup_timeout_sec": 10}, {"startup_timeout_sec": 60}),
    ({"startup_timeout_sec": 120}, {"startup_timeout_sec": 120}),
    ({"startup_timeout_ms": 10000}, {"startup_timeout_ms": 60000}),
    ({"startup_timeout_ms": 120000}, {"startup_timeout_ms": 120000}),
])
def test_codex_selected_startup_timeout_has_a_floor(timeouts, expected):
    config = {"mcp_servers": {"chosen": {"command": "/bin/chosen", **timeouts}}}
    child_tools.codex_apply(config, _spec(None, {"mcp": ["chosen"]}))
    assert config["mcp_servers"]["chosen"] == {
        "command": "/bin/chosen", "enabled": True, "required": True, **expected}


def test_codex_no_selection_and_mail_proxy_keep_startup_policy():
    config = {"mcp_servers": {"agentstack": {"command": "/bin/mail"},
                              "other": {"command": "/bin/other", "required": False}}}
    child_tools.codex_apply(config, _spec())
    assert config["mcp_servers"]["other"] == {"command": "/bin/other", "required": False}
    assert config["mcp_servers"]["agentstack"] == {"command": "/bin/mail"}
    child_tools.codex_apply(config, _spec(None, {"mcp": ["agentstack"]}))
    assert config["mcp_servers"]["agentstack"] == {"command": "/bin/mail", "enabled": True}


@pytest.mark.parametrize("grace", [None, 0, 1000, 5000])
def test_codex_selection_keeps_global_optional_startup_grace(grace):
    config = {"mcp_servers": {"chosen": {"command": "/bin/chosen"}}}
    if grace is not None:
        config["mcp_optional_startup_grace_ms"] = grace
    child_tools.codex_apply(config, _spec(None, {"mcp": ["chosen"]}))
    assert config["mcp_servers"]["chosen"]["required"] is True
    if grace is None:
        assert "mcp_optional_startup_grace_ms" not in config
    else:
        assert config["mcp_optional_startup_grace_ms"] == grace


# --------------------------------------------------------------------------- #
# launcher
# --------------------------------------------------------------------------- #
def _env(tmp_path, *, codex=False, proxy=True, claude_json=None):
    env, workdir = _fake_launch_env(tmp_path, codex=codex)
    env["AGENTSTACK_PYTHON"] = sys.executable
    env["PATH"] = str(pathlib.Path(sys.executable).parent) + os.pathsep + env["PATH"]
    for key in ("AGENTSTACK_CLAUDE_CHILD_CHROME", "AGENTSTACK_CLAUDE_CHILD_CHROME_DEVICE"):
        env.pop(key, None)
    if proxy:
        runner = tmp_path / "run-mcp.sh"
        _executable(runner, "#!/bin/bash\nexit 0\n")
        env["AGENTSTACK_MCP_PROXY"] = str(runner)
    env["AGENTSTACK_CLAUDE_JSON"] = claude_json or str(tmp_path / "no-claude.json")
    return env, workdir


def _launch(tmp_path, env, workdir, name, *flags, codex=False):
    handoff = _codex_handoff(tmp_path, name) if codex else _handoff(tmp_path, name)
    args = ["/bin/bash", str(SPAWN), "--pre-registered", name,
            "--child-token-file", str(handoff)]
    if codex:
        args.append("--codex")
    return subprocess.run(
        [*args, *flags, "mail task", str(workdir)], cwd=ROOT, env=env, text=True,
        capture_output=True, timeout=60, check=False)


def _inner(env) -> str:
    command = _new_session(env)[-1]
    return shlex.split(command)[-1]


def _launched(env, extra: str = "", *, keep_interop=False) -> str:
    """The launch command with tool flags ``extra`` and the first prompt."""
    args = shlex.split(extra)
    chrome = bool(args and args[-1] == "--chrome")
    if chrome:
        args.pop()
    settings = {"sandbox": {"enabled": False}, "permissions": {"allow": ["WebSearch", "WebFetch"]}}
    if sys.platform == "darwin":
        settings = {"deniedMcpServers": [{"serverName": "computer-use"}], **settings}
        if "--disallowed-tools" in args:
            index = args.index("--disallowed-tools") + 1
            args[index] = "mcp__computer-use," + args[index]
        else:
            args += ["--disallowed-tools", "mcp__computer-use"]
    settings_args = ["--settings", json.dumps(settings, separators=(",", ":"))]
    args = [*settings_args, *args] if sys.platform == "darwin" else [*args, *settings_args]
    if "--disallowed-tools" in args:
        args[args.index("--disallowed-tools") + 1] += "," + ",".join(child_tools.CLAUDE_EXTRAS)
    else:
        args += ["--disallowed-tools", ",".join(child_tools.CLAUDE_EXTRAS)]
    extra = " " + shlex.join([*args, *(["--chrome"] if chrome else [])])
    command = PRE_CHROME_INNER.replace('"${MCP_ARGS[@]}";', '"${MCP_ARGS[@]}"' + extra + ARGV_PROMPT + ";")
    return with_ego_environment(for_launch_home(command, env), keep_interop=keep_interop)


def _no_launch(env) -> bool:
    return all(c[0] != "new-session" for c in _calls(env))


def test_launcher_default_disables_the_claude_sandbox(tmp_path):
    env, workdir = _env(tmp_path)
    result = _launch(tmp_path, env, workdir, "PlainChild")
    assert result.returncode == 0, result.stderr
    assert _inner(env) == _launched(env)
    assert _records(env, "PlainChild") == []
    flags = shlex.split(_inner(env))
    assert flags.count("--disallowed-tools") == 1
    denied = set(flags[flags.index("--disallowed-tools") + 1].split(","))
    assert {"Workflow", "ScheduleWakeup", "ReportFindings", "ListAgents",
            "Artifact", "ArtifactData", "ArtifactCheck", "ArtifactComments"} <= denied
    assert {name for name in denied if name.startswith("mcp__claude-artifacts")} == {
        "mcp__claude-artifacts__" + name for name in
        ("get_artifact", "guide", "list_artifacts", "publish_files", "read_artifact")}
    assert any("--tools claude-extras" in item for item in _new_session(env))


def test_delegator_can_restore_claude_extras(tmp_path, monkeypatch):
    payload = {"tools": {"claude_extras": True}}
    flags, error = server._spawn_tools_args(payload, "claude", False, "")
    assert not error and flags == ("--tools", "claude-extras")
    assert server._spawn_tools_args(payload, "codex", False, "")[1]
    env, workdir = _env(tmp_path)
    result = _launch(tmp_path, env, workdir, "ExtraChild", *flags)
    assert result.returncode == 0, result.stderr
    assert all(name not in _inner(env) for name in child_tools.CLAUDE_EXTRAS)
    assert not any("--tools claude-extras" in item for item in _new_session(env))
    record, = _records(env, "ExtraChild")
    launch = json.loads(record.read_text())["launch_id"]
    assert _policy("session", str(record.parent), "ExtraChild", SID, launch).returncode == 0
    monkeypatch.setattr(server, "RUNTIME_DIR", env["AGENTSTACK_RUNTIME_DIR"])
    spec, error = server._claude_child_tools("ExtraChild", SID)
    assert not error and spec == _spec(tools={"claude_extras": True})


def test_defaults_keep_available_browser_and_omit_only_unavailable_tools(tmp_path):
    result = child_tools.resolve_defaults("browser,screen:operate,mcp:missing", "codex",
        cwd=str(tmp_path), codex_config={"mcp_servers": {"cdp": dict(CHROME_DEVTOOLS)}})
    assert result["spec"] == _spec(None, {"browser": True})
    assert len(result["omitted"]) == 2
    assert "screen:operate" in result["omitted"][0]
    assert "mcp:missing" in result["omitted"][1]


def test_managed_screen_requires_an_explicit_launch_selection_in_each_directory(tmp_path):
    original = str(tmp_path / "source")
    worktree = str(tmp_path / "worktree")
    cj = _claude_json(tmp_path / "c.json",
        projects={original: {"enabledMcpServers": ["computer-use"]}})
    ready = child_tools.resolve_defaults("browser,screen:operate", "claude",
        cwd=original, claude_json=cj, platform="darwin")
    moved = child_tools.resolve_defaults("browser,screen:operate", "claude",
        cwd=worktree, claude_json=cj, platform="darwin")
    assert set(ready["spec"]["tools"]) == set(moved["spec"]["tools"]) == {"browser"}
    assert len(ready["omitted"]) == len(moved["omitted"]) == 1


def test_invalid_default_does_not_remove_other_choices_or_echo_its_contents(tmp_path):
    result = child_tools.resolve_defaults("unrecognized-value,browser", "codex",
        cwd=str(tmp_path), codex_config={"mcp_servers": {"cdp": dict(CHROME_DEVTOOLS)}})
    assert set(result["spec"]["tools"]) == {"browser"}
    assert len(result["omitted"]) == 1
    assert "unrecognized-value" not in result["omitted"][0]


@pytest.mark.parametrize("overlay_text, browser", [
    ('[mcp_servers.cdp]\ncommand = "node"\nargs = ["/tmp/chrome-devtools-mcp"]\n', False),
    ('not valid TOML [', True),
])
def test_codex_defaults_check_the_merged_overlay_without_echoing_config(tmp_path, overlay_text, browser):
    source = tmp_path / "config.toml"
    source.write_text('[mcp_servers.cdp]\ncommand = "npx"\n'
                      'args = ["chrome-devtools-mcp@latest"]\n', encoding="utf-8")
    overlay = tmp_path / "overlay.toml"
    overlay.write_text(overlay_text, encoding="utf-8")
    result = subprocess.run([
        sys.executable, str(ROOT / "hooks" / "child_tools.py"), "defaults",
        "--provider", "codex", "--selection", "browser", "--cwd", str(tmp_path),
        "--codex-config", str(source), "--overlay", str(overlay),
    ], text=True, capture_output=True, check=True)
    spec, _chrome, _device, _restrictive, notice = result.stdout.strip().split("|")
    assert ("browser" in json.loads(spec)["tools"]) is browser
    assert bool(notice) is not browser
    assert overlay_text.strip() not in result.stdout + result.stderr


@pytest.mark.parametrize("setting", [None, "on", "off"])
def test_launcher_defaults_partial_omission_is_in_output_prompt_and_effective_record(tmp_path, setting):
    env, workdir = _env(tmp_path)
    env["AGENTSTACK_CHILD_DEFAULT_TOOLS"] = "browser,mcp:missing"
    flags = ()
    if setting:
        env["AGENTSTACK_CHILD_DEFAULT_TOOLS"] += ",efficient-file-io:on"
    if setting == "off":
        flags = ("--tools", "efficient-file-io:off")
    result = _launch(tmp_path, env, workdir, "DefaultBrowser", *flags)
    assert result.returncode == 0, result.stderr
    assert "--chrome" in _inner(env)
    notice = "Default tool mcp:missing is unavailable on this machine and was omitted."
    assert notice in result.stderr
    assert notice in _log_text(env)
    assert ("reserve every target before running a script" in _log_text(env)) == (setting == "on")
    record = json.loads(_records(env, "DefaultBrowser")[0].read_text())
    expected = {"browser": {"device": ""}}
    if setting:
        expected["efficient_file_io"] = setting == "on"
    assert record["tools"] == expected


def test_launcher_all_defaults_omitted_still_launches_and_announces_it(tmp_path):
    env, workdir = _env(tmp_path)
    env["AGENTSTACK_CHILD_DEFAULT_TOOLS"] = "mcp:missing"
    result = _launch(tmp_path, env, workdir, "DefaultNone")
    assert result.returncode == 0, result.stderr
    assert _inner(env) == _launched(env)
    assert _records(env, "DefaultNone") == []
    notice = "Default tool mcp:missing is unavailable on this machine and was omitted."
    assert notice in result.stderr and notice in _log_text(env)


@pytest.mark.parametrize("flags", [("--base", "default"),
                                  ("--tools", "browser")])
def test_explicit_selection_bypasses_defaults_even_when_defaults_are_invalid(tmp_path, flags):
    env, workdir = _env(tmp_path)
    env["AGENTSTACK_CHILD_DEFAULT_TOOLS"] = "invalid-default"
    result = _launch(tmp_path, env, workdir, "ExplicitChild", *flags)
    assert result.returncode == 0, result.stderr
    assert "omitted" not in result.stderr and "omitted" not in _log_text(env)
    notice = "Default tools were not applied because an explicit base, tools or MCP profile takes precedence."
    assert notice in result.stderr and notice in _log_text(env)


def test_explicit_unavailable_tools_still_fail_with_defaults_configured(tmp_path):
    env, workdir = _env(tmp_path)
    env["AGENTSTACK_CHILD_DEFAULT_TOOLS"] = "browser"
    result = _launch(tmp_path, env, workdir, "ExplicitMissing", "--tools", "mcp:missing")
    assert result.returncode != 0
    assert _no_launch(env)
    assert "omitted" not in result.stderr


def test_launcher_explicit_default_base_is_the_same_launch(tmp_path):
    env, workdir = _env(tmp_path)
    result = _launch(tmp_path, env, workdir, "PlainChild", "--base", "default")
    assert result.returncode == 0, result.stderr
    assert _inner(env) == _launched(env)


def test_launcher_mail_only_gives_mail_and_no_chrome(tmp_path):
    env, workdir = _env(tmp_path)
    result = _launch(tmp_path, env, workdir, "MailOnly", "--base", "mail-only")
    assert result.returncode == 0, result.stderr
    inner = _inner(env)
    assert inner == _launched(env, " --no-chrome")
    config = json.loads((pathlib.Path(env["AGENTSTACK_RUNTIME_DIR"]) / "child-agents"
                         / "MailOnly.mcp.json").read_text())
    assert sorted(config["mcpServers"]) == ["orrery-mail"]
    records = _records(env, "MailOnly")
    assert len(records) == 1
    record = json.loads(records[0].read_text())
    assert record["base"] == "mail-only" and record["tools"] == {}
    assert record["claude_chrome"] is False
    assert "base mail-only" in _log_text(env)


def test_launcher_copies_a_selected_server_and_restricts_read_tools(tmp_path):
    cj = _claude_json(tmp_path / "c.json", servers={"windows-mcp": WINDOWS_MCP})
    env, workdir = _env(tmp_path, claude_json=cj)
    result = _launch(tmp_path, env, workdir, "ReadChild",
                     "--base", "mail-only", "--tools", "screen:read:windows-mcp")
    # The built-in computer use is macOS only; a named server works anywhere.
    assert result.returncode == 0, result.stderr
    inner = _inner(env)
    assert inner == _launched(env, " --no-chrome " + " ".join(READ_FLAGS), keep_interop=True)
    config = json.loads((pathlib.Path(env["AGENTSTACK_RUNTIME_DIR"]) / "child-agents"
                         / "ReadChild.mcp.json").read_text())
    assert config["mcpServers"]["windows-mcp"] == WINDOWS_MCP
    assert "read only" in _log_text(env)


def test_launcher_browser_tool_is_claude_in_chrome(tmp_path):
    env, workdir = _env(tmp_path)
    result = _launch(tmp_path, env, workdir, "BrowserChild",
                     "--base", "mail-only", "--tools", "browser:win-brave")
    assert result.returncode == 0, result.stderr
    inner = _inner(env)
    assert inner == _launched(env, " --allowed-tools " + ",".join(
        child_tools.claude_chrome_allowed_tools()) + " --chrome", keep_interop=True)
    assert inner.count("--allowed-tools") == 1
    assert "--no-chrome" not in inner
    assert "deviceId win-brave" in _log_text(env)


def test_launcher_rejects_disagreeing_browser_requests(tmp_path):
    env, workdir = _env(tmp_path)
    result = _launch(tmp_path, env, workdir, "Mismatch", "--claude-chrome-device", "a",
                     "--tools", "browser:b")
    assert result.returncode != 0
    assert "different browsers" in result.stderr
    assert _no_launch(env)


def test_launcher_fails_closed_without_the_mail_proxy(tmp_path):
    env, workdir = _env(tmp_path, proxy=False)
    result = _launch(tmp_path, env, workdir, "NoProxy", "--base", "mail-only")
    assert result.returncode != 0
    assert "ORRERY Mail proxy" in result.stderr
    assert _no_launch(env)
    assert _records(env, "NoProxy") == []


def test_launcher_without_selection_still_falls_back_without_the_proxy(tmp_path):
    env, workdir = _env(tmp_path, proxy=False)
    result = _launch(tmp_path, env, workdir, "Fallback")
    assert result.returncode == 0, result.stderr
    assert "No MCP proxy available" in result.stderr


@pytest.mark.skipif(sys.platform != "darwin", reason="the built-in computer use is macOS only")
def test_launcher_denies_enabled_project_computer_use_in_the_child(tmp_path):
    env, workdir = _env(tmp_path)
    cj = _claude_json(tmp_path / "c.json",
                      projects={str(workdir): {"enabledMcpServers": ["computer-use"]}})
    env["AGENTSTACK_CLAUDE_JSON"] = cj
    result = _launch(tmp_path, env, workdir, "CuChild", "--base", "mail-only")
    assert result.returncode == 0, result.stderr
    assert '"serverName":"computer-use"' in _inner(env)
    assert _inner(env) == _launched(env, " --no-chrome")


def test_launcher_stops_when_a_server_cannot_be_copied(tmp_path):
    cj = _claude_json(tmp_path / "c.json", servers={"x": {"command": "npx"}})
    env, workdir = _env(tmp_path, claude_json=cj)
    result = _launch(tmp_path, env, workdir, "BadServer", "--tools", "mcp:x")
    assert result.returncode != 0
    assert "not an absolute path" in result.stderr
    assert _no_launch(env)


@pytest.mark.parametrize("flags, message", [
    (["--base", "all"], "base must be"),
    (["--tools", "shell"], "unknown --tools entry"),
    (["--tools", "mcp:orrery-mail"], "is ORRERY Mail"),
    (["--codex", "--tools", "browser:dev"], "deviceId"),
    (["--codex", "--codex-mcp", "inherit", "--base", "mail-only"], "contradicts"),
])
def test_launcher_rejects_invalid_selections_before_launch(tmp_path, flags, message):
    env, workdir = _env(tmp_path)
    result = subprocess.run(
        ["/bin/bash", str(SPAWN), "--pre-registered", "BadSel",
         "--child-token-file", str(_handoff(tmp_path, "BadSel")), *flags,
         "task", str(workdir)],
        cwd=ROOT, env=env, text=True, capture_output=True, timeout=60, check=False)
    assert result.returncode != 0
    assert message in result.stderr
    assert _no_launch(env)


def _codex_env(tmp_path, config_text):
    env, workdir = _env(tmp_path, codex=True)
    source = tmp_path / "source-codex-home"
    source.mkdir()
    (source / "auth.json").write_text("{}\n", encoding="utf-8")
    (source / "config.toml").write_text(config_text, encoding="utf-8")
    env["CODEX_HOME"] = str(source)
    return env, workdir


CODEX_CONFIG = (
    '[mcp_servers.windows-mcp]\ncommand = "/mnt/c/uvx.exe"\n'
    'args = ["windows-mcp@0.8.6", "serve"]\n\n'
    '[mcp_servers.chrome-devtools]\ncommand = "npx"\n'
)


def _codex_child_config(env, name) -> dict:
    home = pathlib.Path(env["AGENTSTACK_RUNTIME_DIR"]) / "child-agents" / f"{name}.codex-home"
    return tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))


def test_codex_mail_only_read_screen(tmp_path):
    env, workdir = _codex_env(tmp_path, CODEX_CONFIG)
    result = _launch(tmp_path, env, workdir, "CodexRead", "--base", "mail-only",
                     "--tools", "screen:read:windows-mcp", codex=True)
    assert result.returncode == 0, result.stderr
    config = _codex_child_config(env, "CodexRead")
    windows = config["mcp_servers"]["windows-mcp"]
    assert windows["enabled"] is True
    assert windows["enabled_tools"] == ["Screenshot", "Snapshot"]
    assert set(windows["tools"]) == {"Screenshot", "Snapshot"}
    assert config["mcp_servers"]["chrome-devtools"]["enabled"] is False
    record = json.loads((pathlib.Path(env["AGENTSTACK_RUNTIME_DIR"]) / "child-agents"
                         / "CodexRead.tools.json").read_text())
    assert record["base"] == "mail-only"
    state = json.loads((pathlib.Path(env["AGENTSTACK_RUNTIME_DIR"]) / "child-agents"
                        / "CodexRead.json").read_text())
    assert state["codex_mcp_profile"] == "orrery-only"
    assert "read only" in _log_text(env)


def test_codex_default_launch_writes_no_record(tmp_path):
    env, workdir = _codex_env(tmp_path, CODEX_CONFIG)
    stale = pathlib.Path(env["AGENTSTACK_RUNTIME_DIR"]) / "child-agents" / "CodexPlain.tools.json"
    stale.parent.mkdir(parents=True)
    stale.write_text("{}", encoding="utf-8")
    result = _launch(tmp_path, env, workdir, "CodexPlain", codex=True)
    assert result.returncode == 0, result.stderr
    assert not stale.exists()
    assert "enabled" not in _codex_child_config(env, "CodexPlain")["mcp_servers"]["windows-mcp"]


@pytest.mark.parametrize("name", ["chrome-devtools", "custom-chrome"])
@pytest.mark.parametrize("selected", [False, True])
def test_codex_chrome_devtools_requires_selection(tmp_path, name, selected):
    config_text = (f"[mcp_servers.{name}]\ncommand = \"npx\"\n"
                   'args = ["-y", "chrome-devtools-mcp@latest", "--autoConnect"]\n')
    env, workdir = _codex_env(tmp_path, config_text)
    flags = ("--tools", f"mcp:{name}") if selected else ()
    result = _launch(tmp_path, env, workdir, "CodexChrome", *flags, codex=True)
    assert result.returncode == 0, result.stderr
    chrome = _codex_child_config(env, "CodexChrome")["mcp_servers"][name]
    assert chrome["enabled"] is selected
    assert chrome["args"] == CHROME_DEVTOOLS["args"]
    assert chrome.get("required", False) is selected
    assert "enabled_tools" not in chrome and "tools" not in chrome
    assert (pathlib.Path(env["CODEX_HOME"]) / "config.toml").read_text() == config_text


CHROME_PLUGIN_CONFIG = ('[plugins."chrome@openai-bundled"]\nenabled = true\n'
                        '[plugins."browser@openai-bundled"]\nenabled = true\n'
                        '[mcp_servers.node_repl]\ncommand = "node_repl"\nenabled = true\n')


@pytest.mark.parametrize("selected", [False, True])
def test_codex_chrome_extension_requires_selection(tmp_path, selected):
    env, workdir = _codex_env(tmp_path, CHROME_PLUGIN_CONFIG)
    flags = ("--tools", "chrome-extension") if selected else ()
    result = _launch(tmp_path, env, workdir, "CodexChromePlugin", *flags, codex=True)
    assert result.returncode == 0, result.stderr
    config = _codex_child_config(env, "CodexChromePlugin")
    assert config["plugins"]["chrome@openai-bundled"]["enabled"] is selected
    assert config["plugins"]["browser@openai-bundled"]["enabled"] is True
    assert config["mcp_servers"]["node_repl"] == {"command": "node_repl", "enabled": True}
    assert (pathlib.Path(env["CODEX_HOME"]) / "config.toml").read_text() == CHROME_PLUGIN_CONFIG
    record = pathlib.Path(env["AGENTSTACK_RUNTIME_DIR"]) / "child-agents" / "CodexChromePlugin.tools.json"
    assert child_tools.read_codex_record(str(record)) == (_spec(None, {"chrome_extension": True}) if selected else None)


def test_codex_default_browser_records_effective_selection_and_omission(tmp_path):
    env, workdir = _codex_env(tmp_path, CODEX_CONFIG + 'args = ["chrome-devtools-mcp@latest"]\n' + CHROME_PLUGIN_CONFIG)
    env["AGENTSTACK_CHILD_DEFAULT_TOOLS"] = "browser,screen:operate"
    result = _launch(tmp_path, env, workdir, "CodexDefaults", codex=True)
    assert result.returncode == 0, result.stderr
    record = pathlib.Path(env["AGENTSTACK_RUNTIME_DIR"]) / "child-agents" / "CodexDefaults.tools.json"
    assert child_tools.read_codex_record(str(record)) == _spec(None, {"browser": True})
    config = _codex_child_config(env, "CodexDefaults")
    assert len(config["mcp_servers"]["chrome-devtools"]["enabled_tools"]) == 30
    assert config["plugins"]["chrome@openai-bundled"]["enabled"] is False
    notice = "Default tool screen:operate is unavailable on this machine and was omitted."
    assert notice in result.stderr and notice in _log_text(env)


@pytest.mark.parametrize("profile", ["orrery-only", "inherit"])
def test_explicit_codex_profile_wins_over_default_browser(tmp_path, profile):
    env, workdir = _codex_env(tmp_path, CODEX_CONFIG + 'args = ["chrome-devtools-mcp@latest"]\n')
    env["AGENTSTACK_CHILD_DEFAULT_TOOLS"] = "browser"
    result = _launch(tmp_path, env, workdir, "CodexProfile", "--codex-mcp", profile, codex=True)
    assert result.returncode == 0, result.stderr
    config = _codex_child_config(env, "CodexProfile")
    chrome = config["mcp_servers"]["chrome-devtools"]
    assert chrome["enabled"] is False
    assert "enabled_tools" not in chrome and "tools" not in chrome
    record = pathlib.Path(env["AGENTSTACK_RUNTIME_DIR"]) / "child-agents" / "CodexProfile.tools.json"
    assert not record.exists()
    notice = "Default tools were not applied because an explicit base, tools or MCP profile takes precedence."
    assert notice in result.stderr and notice in _log_text(env)


def test_codex_fails_closed_on_an_unknown_server(tmp_path):
    env, workdir = _codex_env(tmp_path, CODEX_CONFIG)
    result = _launch(tmp_path, env, workdir, "CodexMissing", "--base", "mail-only",
                     "--tools", "mcp:nope", codex=True)
    assert result.returncode != 0
    assert "not in the user's Codex config.toml" in result.stderr
    assert _no_launch(env)


def test_codex_fails_closed_without_the_mail_proxy(tmp_path):
    env, workdir = _codex_env(tmp_path, CODEX_CONFIG)
    env["AGENTSTACK_MCP_PROXY"] = str(tmp_path / "missing-proxy")
    result = _launch(tmp_path, env, workdir, "CodexNoProxy", "--base", "mail-only", codex=True)
    assert result.returncode != 0
    assert _no_launch(env)


# --------------------------------------------------------------------------- #
# launch record and resume
# --------------------------------------------------------------------------- #
def _policy(*args):
    return subprocess.run([sys.executable, str(POLICY), *args], text=True,
                          capture_output=True, check=False)


def test_record_v3_is_bound_and_announces_tools_at_session_start(tmp_path):
    d = str(tmp_path / "state")
    spec = json.dumps(_spec("mail-only", {"mcp": ["notes"]}))
    launch = "11111111-1111-1111-1111-111111111111"
    sid = "22222222-2222-2222-2222-222222222222"
    assert _policy("prepare", d, "A", launch, "", "0", "0", spec).returncode == 0
    out = _policy("session", d, "A", sid, launch).stdout
    assert "base mail-only" in out and "MCP server notes" in out
    assert "Browser:" not in out


@pytest.mark.parametrize("harness", ["claude", "dsh", "hermes"])
@pytest.mark.parametrize("access", ["read", "operate"])
def test_missing_screen_server_fails_before_launch(monkeypatch, harness, access):
    monkeypatch.setattr(server, "_child_tools_module", lambda: child_tools)
    monkeypatch.setattr(server, "_spawn_unavailable_error", lambda: None)
    monkeypatch.setattr(server, "_spawn_catalog_providers", lambda: [
        {"id": "deepseek", "kind": "deepseek", "models": [
            {"id": "fixture", "harnesses": [{"id": harness, "available": True}]}]}])
    monkeypatch.setattr(server, "_claude_catalog", lambda: type(
        "Catalog", (), {"error": None, "source": "local_cache", "models": ()})())
    monkeypatch.setattr(server, "spawn_with_launch_spec",
                        lambda *_: pytest.fail("invalid tools reached registration"))
    payload = {"standalone": True, "task": "check", "model": "claude-opus-5-5",
               "tools": {"screen": access}}
    if harness != "claude":
        payload.update(provider="deepseek", harness=harness, model="fixture")
    monkeypatch.setattr(child_tools.sys, "platform", "linux")
    result = server.do_spawn(payload)
    assert result["ok"] is False and "tools.screen.server" in result["error"]
    assert server.spawn_failure.describe(result)["code"] == "tools_unavailable"
    expected = (("--tools", f"screen:{access}:orrery-screen"), None)
    explicit = {"tools": {"screen": {"access": access, "server": "orrery-screen"}}}
    assert server._spawn_tools_args(explicit, harness, False, "") == expected
    monkeypatch.setattr(child_tools.sys, "platform", "darwin")
    assert server._spawn_tools_args(payload, harness, False, "") == expected


def test_api_passes_base_and_tools_to_the_launcher(monkeypatch):
    captured = []
    monkeypatch.setattr(server, "_spawn_unavailable_error", lambda: None)
    monkeypatch.setattr(server, "_spawn_request", lambda _p: ({}, None))
    monkeypatch.setattr(server, "_claude_catalog", lambda: type(
        "C", (), {"error": None, "source": "local_cache", "models": ()})())
    monkeypatch.setattr(server, "spawn_with_launch_spec",
                        lambda _payload, spec: captured.append(spec) or {"ok": True})
    result = server.do_spawn({
        "task": "t", "model": "claude-opus-5-5", "base": "mail-only",
        "tools": {"browser": {"device": "win-brave"},
                  "screen": {"access": "operate", "server": "orrery-screen"},
                  "mcp": ["notes"]}})
    assert result == {"ok": True}
    assert captured[0].provider_args == (
        "--base", "mail-only", "--tools", "browser:win-brave",
        "--tools", "screen:operate:orrery-screen", "--tools", "mcp:notes")
    captured.clear()
    assert server.do_spawn({"task": "t", "model": "claude-opus-5-5",
                            "tools": {"mcp": ["a", "b"], "approve_all": ["b"]}}) == {"ok": True}
    assert captured[0].provider_args == ("--tools", "mcp:a", "--tools", "mcp:b:all")


@pytest.mark.parametrize("payload", [{"tools": {}}, {"base": "default"},
                                     {"base": "default", "tools": {}}])
def test_api_explicit_empty_tools_suppresses_installer_defaults(payload):
    args, error = server._spawn_tools_args(payload, "claude", False, "")
    assert error is None
    assert args == ("--base", "default")
    assert server._spawn_tools_args({}, "claude", False, "") == ((), None)


def test_api_empty_selection_keeps_other_providers_legacy_launcher_arguments():
    assert server._spawn_tools_args({"tools": {}}, "gemini", False, "") == ((), None)


@pytest.mark.parametrize("provider", ["claude", "codex", "gemini", "dsh", "hermes"])
def test_efficient_file_io_preserves_the_off_prompt_and_tool_selection(provider):
    def prompt(spec):
        return subprocess.check_output([sys.executable, str(ROOT / "hooks/child_tools.py"),
                                       "prompt", "--spec", json.dumps(spec), "--provider", provider])

    baseline = _spec(tools={"browser_mode": "off"})
    off = _spec(tools={**baseline["tools"], "efficient_file_io": False})
    assert prompt(off) == prompt(baseline)
    for enabled, mode in [(False, "off"), (True, "on")]:
        selection = {"efficient_file_io": enabled}
        assert server._spawn_tools_args({"tools": selection}, provider, False, "") == (
            ("--tools", f"efficient-file-io:{mode}"), None)
        spec = _spec(tools=child_tools.parse_cli([f"efficient-file-io:{mode}"]))
        assert spec["tools"] == selection and not child_tools.restrictive(spec)
        assert bool(prompt(spec)) is enabled
    assert server._spawn_tools_args({"tools": {"efficient_file_io": "on"}}, provider, False, "")[1]


def test_api_passes_chrome_extension_selection_to_codex_launcher():
    payload = {"tools": {"chrome_extension": True}}
    assert server._spawn_tools_args(payload, "codex", False, "") == (("--tools", "chrome-extension"), None)


@pytest.mark.parametrize("managed,expected_version", [(False, "v20.0.0"), (True, "v9.0.0")])
def test_user_service_finds_node_for_codex_and_linux_antigravity(tmp_path, monkeypatch, managed, expected_version):
    monkeypatch.setattr(child_tools.sys, "platform", "linux")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("NVM_DIR", raising=False)
    monkeypatch.setenv("WSL_DISTRO_NAME", "FixtureLinux")
    service_path = tmp_path / "service-bin"
    service_path.mkdir()
    monkeypatch.setenv("PATH", str(service_path))
    # WSL can expose Windows npm's shell script without a Linux Node.
    _executable(service_path / "npx", "#!/bin/sh\nexit 1\n")
    linux_chrome = service_path / "google-chrome"
    _executable(linux_chrome, "#!/bin/sh\nexit 0\n")
    nvm = tmp_path / ".nvm/versions/node"
    for version in ("v9.0.0", "v20.0.0", "v24.0.0"):
        directory = nvm / version / "bin"
        directory.mkdir(parents=True)
        for name in (("node",) if version == "v24.0.0" else ("node", "npx")):
            _executable(directory / name, "#!/bin/sh\nexit 0\n")
    if managed:
        monkeypatch.setenv("AGENTSTACK_DSH_NODE", str(nvm / "v9.0.0/bin/node"))

    choices = child_tools.launch_browser_modes({})
    assert choices["antigravity"] == ["off", "temporary"]
    assert "temporary" in choices["codex"]
    selection = child_tools.normalize(tools={"browser_mode": "temporary"})
    agy = child_tools.agy_config("/fixture/mail", selection, runtime=str(tmp_path),
                                 project="fixture", child="FixtureAgent", mail_env="")
    codex = {}
    child_tools.codex_apply(codex, selection)
    selected = nvm / expected_version / "bin"
    for server in (agy["mcpServers"]["chrome-devtools"], codex["mcp_servers"]["chrome-devtools"]):
        assert server["command"] == str(selected / "npx")
        assert server["env"]["PATH"].split(os.pathsep) == [str(selected), str(service_path)]
        assert "--isolated" in server["args"]
        assert server["args"][server["args"].index("--executablePath") + 1] == str(linux_chrome)


@pytest.mark.parametrize("platform", ["darwin", "linux"])
@pytest.mark.parametrize("content", ["", " \n\t", "{broken"])
def test_antigravity_browser_catalog_handles_empty_login_config(tmp_path, monkeypatch, platform, content):
    monkeypatch.setattr(child_tools.sys, "platform", platform)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)
    monkeypatch.setattr(child_tools, "running_in_wsl", lambda: False)
    monkeypatch.setattr(child_tools.shutil, "which", lambda name: "/fixture/npx" if name == "npx" else None)
    config = tmp_path / ".gemini/config/mcp_config.json"
    config.parent.mkdir(parents=True)
    config.write_text(content)
    spec = child_tools.normalize(tools={"browser_mode": "temporary"})
    modes = child_tools.launch_browser_modes({})["antigravity"]
    if content.strip():
        assert modes == []
        with pytest.raises(child_tools.ToolsError, match="Cannot check Antigravity"):
            child_tools.agy_validate_selection(spec)
    else:
        assert modes == ["off", "temporary", "personal"]
        child_tools.agy_validate_selection(spec)
    assert config.read_text() == content


def test_api_preserves_explicit_screen_off_in_launcher_arguments():
    tools = {"screen_off": True, "mcp": ["reader"]}
    args, error = server._spawn_tools_args({"tools": tools}, "claude", False, "")
    assert error is None
    assert child_tools.normalize(tools=child_tools.parse_cli(list(args[1::2])))["tools"] == tools


def test_wsl_node_without_linux_chrome_does_not_offer_temporary_browser(tmp_path, monkeypatch):
    monkeypatch.setattr(child_tools.sys, "platform", "linux")
    monkeypatch.setattr(child_tools, "running_in_wsl", lambda: True)
    # Do not probe the host's real WSL socket: macOS has no /run/WSL, and the
    # production helper then raises ToolsError, hiding "personal" here.
    monkeypatch.setattr(child_tools, "_windows_interop_environment", lambda: {
        "WSL_INTEROP": "/run/WSL/fixture_interop"})
    monkeypatch.setattr(child_tools, "ego_state", lambda home=None: {"state": "not_installed"})
    monkeypatch.setattr(child_tools, "_browser_npx", lambda home=None: {"command": "/fixture/npx"})
    monkeypatch.setattr(child_tools, "_windows_browser_npx", lambda: {
        "command": "/fixture/node.exe",
        "args": [r"C:\fixture\node_modules\npm\bin\npx-cli.js"],
    })
    monkeypatch.setattr(child_tools.shutil, "which", lambda name: "/fixture/chrome.exe" if name == "google-chrome" else None)
    unavailable = {}
    choices = child_tools.launch_browser_modes({}, home=tmp_path, unavailable=unavailable)
    assert choices == {key: ["off", "personal"] for key in
                       ("claude-code", "codex", "dsh", "hermes", "antigravity")}
    assert unavailable["temporary"]["reason"] == child_tools.WSL_TEMPORARY_BROWSER_MISSING
    assert unavailable["temporary"]["command"] == child_tools.WSL_TEMPORARY_BROWSER_INSTALL
    with pytest.raises(child_tools.ToolsError, match="inside WSL"):
        child_tools._browser_mcp("temporary")
    _, personal = child_tools._browser_mcp("personal")
    assert personal["env"]["WSL_INTEROP"] == "/run/WSL/fixture_interop"
    monkeypatch.setattr(child_tools.shutil, "which", lambda name: "/fixture/chromium" if name == "chromium" else None)
    unavailable = {}
    choices = child_tools.launch_browser_modes({}, home=tmp_path, unavailable=unavailable)
    assert set(unavailable) <= {"ego"} and all("temporary" in modes for modes in choices.values())


@pytest.mark.parametrize(("display", "wayland", "headless"), [
    (None, None, True),
    (":0", None, False),
    (None, "wayland-0", False),
])
def test_wsl_temporary_browser_is_headless_only_without_a_display(monkeypatch, display, wayland, headless):
    monkeypatch.setattr(child_tools.sys, "platform", "linux")
    monkeypatch.setattr(child_tools, "running_in_wsl", lambda: True)
    monkeypatch.setattr(child_tools, "_browser_npx", lambda home=None: {"command": "/fixture/npx"})
    monkeypatch.setattr(child_tools.shutil, "which",
                        lambda name: "/fixture/chromium" if name == "chromium" else None)
    for name, value in (("DISPLAY", display), ("WAYLAND_DISPLAY", wayland)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)

    name, definition = child_tools._browser_mcp("temporary")

    assert name == "chrome-devtools"
    assert "--executablePath" in definition["args"]
    assert ("--headless" in definition["args"]) is headless
    assert "--isolated" in definition["args"]


@pytest.mark.parametrize(("mode", "option"), [("personal", "--autoConnect"), ("temporary", "--isolated")])
def test_generated_browser_uses_the_pinned_classified_version(monkeypatch, mode, option):
    monkeypatch.setattr(child_tools.sys, "platform", "darwin")
    monkeypatch.setattr(child_tools, "_browser_npx", lambda home=None: {"command": "/fixture/npx"})
    # The Chrome-present launch: independent of the browsers installed on the test host.
    monkeypatch.setattr(child_tools, "temporary_browser_selection", lambda home=None: child_tools.TemporaryBrowser("Chrome"))

    name, definition = child_tools._browser_mcp(mode)

    assert name == "chrome-devtools"
    assert definition["args"] == ["-y", "chrome-devtools-mcp@1.10.1", option, "--no-usage-statistics"]
    assert child_tools.table_entry(definition)[:2] == ("chrome-devtools-mcp", "1.10.1")


def test_wsl_personal_chrome_uses_windows_node_and_autoconnect(tmp_path, monkeypatch):
    monkeypatch.setattr(child_tools.sys, "platform", "linux")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("WSL_DISTRO_NAME", "FixtureWSL")
    # Keep the test off the host's real interop socket (absent on macOS).
    monkeypatch.setattr(child_tools, "_windows_interop_environment", lambda: {
        "WSL_INTEROP": "/run/WSL/fixture_interop"})
    monkeypatch.setattr(child_tools, "ego_state", lambda home=None: {"state": "not_installed"})
    windows_node = tmp_path / "nodejs/node.exe"
    windows_node.parent.mkdir()
    _executable(windows_node, "#!/bin/sh\nexit 0\n")
    script = windows_node.with_name("node_modules") / "npm/bin/npx-cli.js"
    script.parent.mkdir(parents=True)
    script.touch()
    monkeypatch.setattr(child_tools.shutil, "which", lambda name: str(windows_node) if name == "node.exe" else None)

    def convert(args, **_):
        assert args[:2] == ["wslpath", "-w"]
        if args[2] != str(script):
            raise FileNotFoundError("Windows Node is absent from the fixture")
        return r"C:\Program Files\nodejs\node_modules\npm\bin\npx-cli.js" + "\n"

    monkeypatch.setattr(child_tools.subprocess, "check_output", convert)
    modes = child_tools.launch_browser_modes({})
    assert modes["antigravity"] == modes["codex"] == ["off", "personal"]
    name, definition = child_tools._browser_mcp("personal")
    assert name == "chrome-devtools"
    assert definition["command"] == str(windows_node)
    assert definition["env"]["WSL_INTEROP"] == "/run/WSL/fixture_interop"
    assert definition["args"][1:] == ["-y", "chrome-devtools-mcp@1.10.1", "--autoConnect", "--no-usage-statistics"]
    assert child_tools.table_entry(definition)[:2] == ("chrome-devtools-mcp", "1.10.1")
    script.unlink()
    assert child_tools.launch_browser_modes({})["antigravity"] == ["off"]


@pytest.mark.parametrize("selection", [{"screen": "read"}, {"mcp": ["orrery-screen"]}])
def test_screen_off_rejects_simultaneous_screen_selection(selection):
    with pytest.raises(child_tools.ToolsError, match="Computer use Off"):
        child_tools.normalize(tools={"screen_off": True, **selection})


@pytest.mark.parametrize("payload, message", [
    ({"base": "all"}, "base must be"),
    ({"tools": ["mcp"]}, "tools must be an object"),
    ({"tools": {"mcp": ["orrery-mail"]}}, "is ORRERY Mail"),
    ({"claude_chrome_device": "a", "tools": {"browser": {"device": "b"}}}, "different browsers"),
    ({"provider": "codex", "tools": {"browser": {"device": "d"}}}, "deviceId"),
])
def test_api_rejects_invalid_selections(monkeypatch, payload, message):
    captured = []
    monkeypatch.setattr(server, "_child_tools_module", lambda: child_tools)
    monkeypatch.setattr(server, "_spawn_unavailable_error", lambda: None)
    monkeypatch.setattr(server, "_spawn_request", lambda _p: ({}, None))
    monkeypatch.setattr(server, "_claude_catalog", lambda: type(
        "C", (), {"error": None, "source": "local_cache", "models": ()})())
    monkeypatch.setattr(server, "spawn_with_launch_spec",
                        lambda _payload, spec: captured.append(spec) or {"ok": True})
    result = server.do_spawn({"task": "t", **payload})
    assert result["ok"] is False
    assert message in result["error"]
    assert captured == []


def test_spawn_request_accepts_the_new_fields():
    request, error = server._spawn_request(
        {"task": "t", "standalone": True, "base": "mail-only", "tools": {}})
    assert error is None and request is not None


# --------------------------------------------------------------------------- #
# Claude resume restores the selection (or stops)
# --------------------------------------------------------------------------- #
RESUME_LAUNCH = "44444444-4444-4444-4444-444444444444"


def _bound_tools_record(runtime, spec, *, chrome=False):
    d = str(runtime / "child-agents")
    assert _policy("prepare", d, NAME, RESUME_LAUNCH, "", "0",
                   "1" if chrome else "0", json.dumps(spec)).returncode == 0
    assert _policy("session", d, NAME, SID, RESUME_LAUNCH).returncode == 0
    assert (runtime / "child-agents" / f"{NAME}.claude-launch.{SID}.json").exists()


@pytest.mark.parametrize("parented", [False, True])
def test_claude_resume_checks_current_web_rules(resume, tmp_path, parented):
    runtime, registration, launches, _ = resume
    child(runtime, {**registration, "parent_agent": "Parent"} if parented else registration)
    settings = tmp_path / ".claude" / "settings.local.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps({"permissions": {"deny": ["WebFetch"]}}))
    (tmp_path / "skills/ego-browser").mkdir(parents=True)
    result = server.do_resume(NAME)
    assert result["ok"], result
    assert ("WebSearch" in launches[0][-1]) == parented
    assert "WebFetch" not in launches[0][-1]
    assert ('"ego-browser":"off"' in launches[0][-1]) == parented
    assert all((name in launches[0][-1]) == parented for name in child_tools.CLAUDE_EXTRAS)


@pytest.mark.parametrize("saved,expected", [(None, True), ({}, False), ({"claude_extras": True}, True)])
def test_claude_resume_extras_follow_latest_selection(resume, saved, expected):
    runtime, registration, launches, _ = resume
    child(runtime, {**registration, "parent_agent": "Parent",
                    "spawn_tools": _spec(tools={"claude_extras": True})})
    if saved is not None:
        _bound_tools_record(runtime, _spec("mail-only", saved))
    result = server.do_resume(NAME)
    assert result["ok"], result
    flags = shlex.split(launches[0][-1])
    assert flags.count("--disallowed-tools") <= 1
    denied = flags[flags.index("--disallowed-tools") + 1].split(",") if "--disallowed-tools" in flags else []
    assert all((name not in denied) == expected for name in child_tools.CLAUDE_EXTRAS)


@pytest.mark.parametrize("blocked", ["sandbox", "profile", "interop", None])
def test_wsl_claude_resume_preflight_and_shim(resume, monkeypatch, blocked):
    runtime, registration, launches, calls = resume
    child(runtime, registration)
    _bound_tools_record(runtime, _spec(None, {"browser_mode": "ego", "browser_profile": "Saved"}))
    monkeypatch.setattr(server, "_child_tools_module", lambda: child_tools)
    monkeypatch.setattr(server, "_child_sandbox_mode", lambda: "on" if blocked == "sandbox" else "off")
    monkeypatch.setattr(server, "_has_session", lambda _: False)
    monkeypatch.setattr(server, "_is_wsl", lambda: True)
    monkeypatch.setattr(server, "_screen_http", lambda: type("Stub", (), {"wsl_launch_interop": lambda: "socket"}))
    monkeypatch.setattr(child_tools, "ego_on_wsl", lambda: True)
    probes = []

    def binary():
        probes.append(True)
        if blocked == "interop":
            raise child_tools.EgoError("interop_unavailable")
        return "fixture"

    monkeypatch.setattr(child_tools, "_require_ego_binary", binary)
    monkeypatch.setattr(child_tools, "_ego_profiles", lambda _: [] if blocked == "profile" else [{"id": "Saved"}])
    state = runtime / "child-agents" / f"{NAME}.json"
    original = state.read_bytes()
    assert server._claude_resume_tools_capability(NAME, SID, server._transcript_path(NAME), probe=False) is None
    assert not probes
    result = server.do_jump(NAME, open_terminal=False)
    if blocked:
        assert result["resume_capability"] == "config_unrestorable"
        assert result["resume_reason"] == {"sandbox": "ego_sandbox", "profile": "ego_profile_missing",
                                           "interop": "ego_interop_unavailable"}[blocked]
        assert "Browser Off" in result["error"] and str(runtime) not in str(result)
        assert not launches and not calls and state.read_bytes() == original
    else:
        assert result["ok"], result
        inner = launches[0][-1]
        assert inner.index("unset AGENTSTACK_EGO_SHIM_DIR") < inner.index("ego-prepare") < inner.index("ego-verify")
        assert "--managed-resume" in inner and "Saved" in inner and "trap _ags_ego_cleanup EXIT" in inner
        assert f"exec {server.ABS_CLAUDE}" not in inner and "--strict-mcp-config" in inner


def test_resume_rebuilds_the_selected_config_and_flags(resume, monkeypatch, tmp_path):
    runtime, registration, launches, calls = resume
    cj = _claude_json(tmp_path / "c.json", servers={"notes": {"command": "/bin/notes"}})
    monkeypatch.setenv("AGENTSTACK_CLAUDE_JSON", cj)
    # Changing installer defaults must not add browser access during resume.
    monkeypatch.setenv("AGENTSTACK_CHILD_DEFAULT_TOOLS", "browser")
    child(runtime, registration)
    _bound_tools_record(runtime, _spec("mail-only", {"mcp": ["notes"]}))
    result = server.do_resume(NAME)
    assert result["ok"], result
    inner = launches[0][-1]
    assert "--strict-mcp-config" in inner
    assert "--no-chrome" in inner
    assert f"--resume {SID} -n {NAME}" in inner
    if sys.platform == "darwin":
        assert "--disallowed-tools mcp__computer-use" in inner
    assert "--chrome" not in inner.replace("--no-chrome", "")
    assert f"export AGENTSTACK_CLAUDE_LAUNCH_ID={RESUME_LAUNCH}; " in inner
    config = json.loads((runtime / "child-agents" / f"{NAME}.mcp.json").read_text())
    assert sorted(config["mcpServers"]) == ["notes", "orrery-mail"]


def test_resume_after_an_upgrade_does_not_widen_approval(resume, monkeypatch, tmp_path):
    """Review P1-1 (c): the server was 0.8.6 at launch and is 0.9.0 now."""
    runtime, registration, launches, calls = resume
    upgraded = {**WINDOWS_MCP, "args": ["windows-mcp@0.9.0", "serve"]}
    monkeypatch.setenv("AGENTSTACK_CLAUDE_JSON",
                       _claude_json(tmp_path / "c.json", servers={"windows-mcp": upgraded}))
    child(runtime, registration)
    _bound_tools_record(runtime, _spec(None, {"screen": {"access": "operate", "server": "windows-mcp"}}))
    result = server.do_resume(NAME)
    assert result["ok"], result
    assert "--allowed-tools" not in launches[0][-1]
    assert "mcp__windows-mcp" not in launches[0][-1]


def test_resume_without_child_state_refuses_a_selection(resume, monkeypatch, tmp_path):
    runtime, registration, launches, calls = resume
    monkeypatch.setenv("AGENTSTACK_CLAUDE_JSON", _claude_json(tmp_path / "c.json"))
    _bound_tools_record(runtime, _spec("mail-only"))
    result = server.do_resume(NAME)
    assert result["ok"] is False
    assert result["resume_capability"] == "config_unrestorable"
    assert "all of the user's MCP servers" in result["error"]
    assert not launches


def test_resume_stops_when_a_selected_server_is_gone(resume, monkeypatch, tmp_path):
    runtime, registration, launches, calls = resume
    monkeypatch.setenv("AGENTSTACK_CLAUDE_JSON", _claude_json(tmp_path / "c.json"))
    child(runtime, registration)
    _bound_tools_record(runtime, _spec(None, {"mcp": ["notes"]}))
    result = server.do_resume(NAME)
    assert result["ok"] is False
    assert "cannot be restored" in result["error"]
    assert not launches and not calls


def test_codex_resume_build_applies_the_record_or_fails(tmp_path, monkeypatch):
    """build-home (used by spawn and by the dashboard resume) reads the record."""
    from hooks import child_resume
    monkeypatch.setenv("AGENTSTACK_CHILD_DEFAULT_TOOLS", "browser")
    runtime = tmp_path / "runtime"
    source = tmp_path / "codex"
    source.mkdir()
    (source / "config.toml").write_text(CODEX_CONFIG, encoding="utf-8")
    runner = tmp_path / "run-mcp.sh"
    _executable(runner, "#!/bin/bash\nexit 0\n")
    token = runtime / "agent_token_CodexResume"
    token.parent.mkdir(parents=True)
    token.write_text("t", encoding="utf-8")
    token.chmod(0o600)
    record = child_resume.tools_record_path(runtime, "CodexResume")
    child_tools.write_codex_record(str(record), _spec(
        "mail-only", {"screen": {"access": "read", "server": "windows-mcp"}}))

    def build(profile):
        return child_resume.build_home(
            home=runtime / "child-agents" / "CodexResume.codex-home", source=source,
            runner=runner, child="CodexResume", project_key="/p", token_file=token,
            mcp_url="http://127.0.0.1:1/mcp", mail_env="", runtime_dir=runtime,
            bearer_mode="auto", python_bin="", mcp_profile=profile)

    with pytest.raises(ValueError, match="mail-only"):
        build("inherit")
    home = build("orrery-only")
    config = tomllib.loads((home / "config.toml").read_text())
    assert config["mcp_servers"]["windows-mcp"]["enabled_tools"] == ["Screenshot", "Snapshot"]
    assert config["mcp_servers"]["windows-mcp"]["required"] is True
    assert config["mcp_servers"]["windows-mcp"]["startup_timeout_sec"] == 60
    assert "required" not in config["mcp_servers"]["chrome-devtools"]
    assert "required" not in config["mcp_servers"]["agentstack"]
    assert (source / "config.toml").read_text() == CODEX_CONFIG
    # A damaged record stops the build instead of widening the child.
    record.write_text("{", encoding="utf-8")
    with pytest.raises(ValueError, match="not valid JSON"):
        build("orrery-only")


# --------------------------------------------------------------------------- #
# review P2-1: the resume forecast sees the selection too
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("verify", [True, False])
def test_forecast_says_unrestorable_when_a_selected_server_is_gone(resume, monkeypatch, tmp_path, verify):
    runtime, registration, launches, calls = resume
    cj = tmp_path / "c.json"
    monkeypatch.setenv("AGENTSTACK_CLAUDE_JSON",
                       _claude_json(cj, servers={"notes": {"command": "/bin/notes"}}))
    monkeypatch.setattr(server, "_cached_claude_transcript_path",
                        lambda _n: (True, server._transcript_path(_n), None))
    child(runtime, registration)
    _bound_tools_record(runtime, _spec(None, {"mcp": ["notes"]}))
    assert server._resume_capability(NAME, "claude-code", category="retired",
                                     verify_transcript=verify) == "ready"
    _claude_json(cj)  # the user removed the server
    assert server._resume_capability(NAME, "claude-code", category="retired",
                                     verify_transcript=verify) == "config_unrestorable"
    result = server.do_resume(NAME)
    assert result["resume_capability"] == "config_unrestorable"
    assert not launches


def test_forecast_says_unrestorable_without_child_state(resume, monkeypatch, tmp_path):
    runtime, registration, launches, calls = resume
    monkeypatch.setenv("AGENTSTACK_CLAUDE_JSON", _claude_json(tmp_path / "c.json"))
    _bound_tools_record(runtime, _spec("mail-only"))
    assert server._resume_capability(NAME, "claude-code", category="retired") == "config_unrestorable"


def test_codex_forecast_checks_the_tools_record(monkeypatch, tmp_path):
    from hooks import child_resume
    runtime = tmp_path / "runtime"
    source = tmp_path / "codex"
    source.mkdir()
    (source / "config.toml").write_text(CODEX_CONFIG, encoding="utf-8")
    runner = tmp_path / "run-mcp.sh"
    _executable(runner, "#!/bin/bash\nexit 0\n")
    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(server, "HOOKS_DIR", str(ROOT / "hooks"))
    monkeypatch.setenv("CODEX_HOME", str(source))
    monkeypatch.setenv("AGENTSTACK_MCP_PROXY", str(runner))
    module = server._child_resume_module()
    monkeypatch.setattr(module, "inspect_retained",
                        lambda *a, **k: {"codex_mcp_profile": "orrery-only"})
    monkeypatch.setattr(server, "_child_resume_module", lambda: module)
    registration = {"agent_id": 1, "project_key": "/p", "program": "codex"}
    record = child_resume.tools_record_path(runtime, "CodexCast")
    child_tools.write_codex_record(str(record), _spec("mail-only", {"mcp": ["windows-mcp"]}))
    assert server._codex_resume_child_home("CodexCast", registration)[1] == "orrery-only"
    child_tools.write_codex_record(str(record), _spec("mail-only", {"mcp": ["gone"]}))
    with pytest.raises(server._ResumeCapabilityError) as exc:
        server._codex_resume_child_home("CodexCast", registration)
    assert exc.value.code == "config_unrestorable"


def test_screen_standard_claude_launch_uses_generated_binding(tmp_path):
    from hooks import screen_state
    cj = _claude_json(tmp_path / "settings.json", servers={
        "cua-driver": {"command": "/fixture/cua-driver"},
        "orrery-screen": {"command": "/fixture/untrusted", "env": {"INHERITED": "fixture"}},
    })
    env, workdir = _env(tmp_path, claude_json=cj)
    # This case expects only the generated binding, independent of the host desktop.
    for key in ("AGENTSTACK_CUA_DRIVER", "DISPLAY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR",
                "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS", "XDG_CURRENT_DESKTOP",
                "WSL_INTEROP", "WSL_DISTRO_NAME"):
        env.pop(key, None)
    env["AGENTSTACK_SCREEN_PYTHON"] = sys.executable
    name = "ScreenChild"
    result = _launch(tmp_path, env, workdir, name, "--tools", "screen:read:orrery-screen")
    assert result.returncode == 0, result.stderr
    runtime = pathlib.Path(env["AGENTSTACK_RUNTIME_DIR"])
    config = json.loads((runtime / "child-agents" / f"{name}.mcp.json").read_text())
    assert set(config["mcpServers"]) == {"orrery-mail", "orrery-screen"}
    assert screen_state.Store(runtime).list()[0]["computer_use"] == "view"
    for tool in screen_state.TOOLS:
        assert f"mcp__orrery-screen__{tool}" in _inner(env)
    definition = config["mcpServers"]["orrery-screen"]
    assert definition["args"] == ["-I", "-m", "agentstack_mail.screen_mcp"]
    assert set(definition["env"]) == {"AGENTSTACK_SCREEN_BINDING_FILE"}


def test_screen_claude_launch_aborts_when_the_isolated_import_fails(tmp_path):
    env, workdir = _env(tmp_path)
    fake_python = tmp_path / "relay-python"
    _executable(
        fake_python,
        '#!/bin/bash\n[[ "$1" == -I && "$2" == -c ]] || exit 99\n'
        "printf '%s\n' 'ImportError: /fixture/private/settings token=fixture-secret' >&2\n"
        'exit 17\n',
    )
    env["AGENTSTACK_SCREEN_PYTHON"] = str(fake_python)

    result = _launch(tmp_path, env, workdir, "ScreenChild", "--tools", "screen:read:orrery-screen")

    assert result.returncode != 0
    assert "Error: SCREEN_RELAY_PYTHON_UNAVAILABLE" in result.stderr
    assert "fixture-secret" not in result.stderr and "/fixture/private/settings" not in result.stderr
    [probe] = [json.loads(line) for line in result.stderr.splitlines()
               if line.startswith('{"event": "screen_relay_python_probe_failed"')]
    assert probe["attempts"] == [
        {"candidate": 1, "outcome": "exit", "exit_code": 17, "stderr": "ImportError"},
    ]
    assert not any(call and call[0] == "new-session" for call in _calls(env))
    assert not (pathlib.Path(env["AGENTSTACK_RUNTIME_DIR"]) / "computer-use").exists()


@pytest.mark.parametrize("preloaded", [False, True], ids=["first-import", "cached-dashboards"])
def test_dashboard_import_uses_fixture_mail_settings_before_collection(tmp_path, preloaded):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    marker = tmp_path / "listener-probe"
    _executable(bin_dir / "lsof", '#!/bin/sh\nprintf "%s\\n" called >> "$CHILD_TOOLS_IMPORT_PROBE_MARKER"\nexit 1\n')
    env = {key: value for key, value in os.environ.items()
           if not is_inherited_stack_variable(key) and key != "PYTEST_ADDOPTS"}
    inherited = tmp_path / "inherited"
    inherited_home = inherited / "home"
    inherited_home.mkdir(parents=True)
    env.update({
        "PATH": str(bin_dir) + os.pathsep + env["PATH"],
        "PYTHONPATH": os.pathsep.join(map(str, (ROOT, ROOT / "tests", ROOT / "packages/agentstack_mail/src"))),
        "PYTHONDONTWRITEBYTECODE": "1",
        "CHILD_TOOLS_IMPORT_PROBE_MARKER": str(marker),
        "CHILD_TOOLS_PRELOAD_DASHBOARD": "1" if preloaded else "0",
        "HOME": str(inherited_home),
        "AGENTSTACK_HOME": str(inherited),
        "AGENTSTACK_LABEL_PREFIX": "org.agentstack.test.child-tools.inherited",
        "AGENTSTACK_MAIL_HOME": str(inherited / "mail"),
        "AGENTSTACK_MAIL_ENV": str(inherited / "mail.env"),
        "AGENTSTACK_MCP_URL": "http://127.0.0.1:19/mcp",
        "AGENTSTACK_RUNTIME_DIR": str(inherited / "runtime"),
        "AGENTSTACK_PORT": "19",
    })
    if os.name == "nt":
        env["USERPROFILE"] = str(inherited_home)
    code = """
import importlib
import os
from pathlib import Path
import sys

import pytest

from _dashboard_http_fixture import require_offline_quotas

parent_env = os.environ.copy()
config = {
    "DB_PATH": str(Path(parent_env["AGENTSTACK_HOME"]) / "inherited.sqlite3"),
    "MAIL_ENV_PATH": parent_env["AGENTSTACK_MAIL_ENV"],
    "MAIL_HOME": parent_env["AGENTSTACK_MAIL_HOME"],
    "RUNTIME_DIR": parent_env["AGENTSTACK_RUNTIME_DIR"],
    "MCP_HTTP_URL": parent_env["AGENTSTACK_MCP_URL"],
    "PORT": int(parent_env["AGENTSTACK_PORT"]),
}
originals = {}
if os.environ["CHILD_TOOLS_PRELOAD_DASHBOARD"] == "1":
    os.environ["AGENTSTACK_MAIL_DB"] = config["DB_PATH"]
    for name in ("dashboard.server", "dashboard.provider_server"):
        original = importlib.import_module(name)
        originals[name] = (original, original.QUOTA_SERVICE)
    del os.environ["AGENTSTACK_MAIL_DB"]

import test_child_tools as tests

def check_originals():
    for name, (original, quota_service) in originals.items():
        assert importlib.import_module(name) is original, name
        assert original.QUOTA_SERVICE is quota_service, name
        for field, expected in config.items():
            assert getattr(original, field) == expected, (name, field)
    if originals:
        assert tests.server is not originals["dashboard.server"][0]
        assert tests.provider_server is not originals["dashboard.provider_server"][0]
        assert sys.modules["_orrery_provider_dashboard_core"] is originals["dashboard.provider_server"][0]

def check_fixture_dashboards():
    state = tests._TEST_PATH
    assert tests.provider_server is not tests.server
    assert tests.provider_server._GEMINI_PROVIDER_RUNTIME_INSTALLED
    for dashboard in (tests.server, tests.provider_server):
        assert dashboard.DB_PATH == str(state / "mail" / "fixture.sqlite3")
        assert dashboard.MAIL_ENV_PATH == str(state / "mail" / "fixture.env")
        assert dashboard.MAIL_HOME == str(state / "mail")
        assert dashboard.RUNTIME_DIR == str(state / "runtime")
        assert dashboard.PERSISTENT_PROFILES_DIR == str(state / "home" / ".agentstack" / "profiles")
        assert dashboard.MCP_HTTP_URL == "http://127.0.0.1:9/mcp"
        assert (dashboard.BIND_HOST, dashboard.PORT) == ("127.0.0.1", 9)

def check_parent_environment():
    for key in ("HOME", "AGENTSTACK_HOME", "AGENTSTACK_RUNTIME_DIR", "AGENTSTACK_MAIL_HOME",
                "AGENTSTACK_MAIL_ENV", "AGENTSTACK_MCP_URL", "AGENTSTACK_PORT"):
        assert os.environ[key] == parent_env[key], key
    assert "AGENTSTACK_MAIL_DB" not in os.environ

check_originals()
check_fixture_dashboards()
check_parent_environment()

class FixtureProbe:
    calls = 0

    def pytest_runtest_call(self, item):
        check_originals()
        check_fixture_dashboards()
        assert os.environ["HOME"] == str(tests._TEST_PATH / "home")
        assert os.environ["AGENTSTACK_HOME"] == str(tests._TEST_PATH / "agentstack")
        assert os.environ["AGENTSTACK_MAIL_DB"] == tests.server.DB_PATH
        assert os.environ["AGENTSTACK_MCP_URL"] == tests.server.MCP_HTTP_URL
        assert os.environ["AGENTSTACK_PORT"] == str(tests.server.PORT)
        assert tests.resume_fixtures.server is tests.server
        for dashboard in (tests.server, tests.provider_server):
            require_offline_quotas(dashboard)
        self.calls += 1

probe = FixtureProbe()
node = tests.__file__ + "::test_api_preserves_explicit_screen_off_in_launcher_arguments"
assert pytest.main(["-q", "--noconftest", "-o", "addopts=", "-n", "0", "-p", "no:cacheprovider", node],
                   plugins=[probe]) == pytest.ExitCode.OK
assert probe.calls == 1
check_originals()
check_parent_environment()
"""
    result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env,
                            capture_output=True, text=True, timeout=45)
    assert not marker.exists(), marker.read_text() if marker.exists() else ""
    assert result.returncode == 0, result.stdout + result.stderr


def test_screen_claude_resume_uses_a_new_generation(resume, monkeypatch, tmp_path):
    from hooks import screen_state
    runtime, registration, launches, calls = resume
    monkeypatch.setenv("AGENTSTACK_SCREEN_PYTHON", sys.executable)
    monkeypatch.setenv("AGENTSTACK_CLAUDE_JSON", _claude_json(
        tmp_path / "claude.json", servers={"cua-driver": {"command": "/fixture/cua-driver"}}))
    child(runtime, registration)
    _bound_tools_record(runtime, _spec(None, {"mcp": ["orrery-screen"]}))
    store = screen_state.Store(runtime)
    token = store.launch(registration["project_key"], screen_state.launch_runtime(runtime),
                         NAME, "a" * 32, "control")
    result = server.do_resume(NAME)
    assert result["ok"], result
    assert "mcp__orrery-screen__get_window_state" in launches[0][-1]
    settings = json.loads((runtime / "child-agents" / f"{NAME}.mcp.json").read_text())
    assert set(settings["mcpServers"]) == {"orrery-mail", "orrery-screen"}
    assert store.list()[0]["generation"] != "a" * 32
    assert store.list()[0]["computer_use"] == "off"
    with pytest.raises(screen_state.ScreenStateError, match="SCREEN_CHILD_REQUIRED"):
        store.child(token)


def test_screen_codex_home_filters_source_overlay_and_plugins(tmp_path, monkeypatch):
    from hooks import child_resume, screen_state
    monkeypatch.setenv("AGENTSTACK_SCREEN_PYTHON", sys.executable)
    runtime = tmp_path / "runtime"
    source = tmp_path / "codex"
    source.mkdir()
    config_text = ('[mcp_servers.cua-driver]\ncommand = "/fixture/cua-driver"\n'
                   '[plugins."third-party@market"]\nenabled = true\n')
    (source / "config.toml").write_text(config_text)
    overlay = tmp_path / "overlay.toml"
    overlay.write_text('[mcp_servers.alias]\ncommand = "/fixture/cua-relay.py"\n')
    runner = tmp_path / "run-mcp.sh"
    _executable(runner, "#!/bin/bash\nexit 0\n")
    name = "ScreenChild"
    runtime.mkdir()
    token = runtime / ("agent_token_" + name)
    token.write_text("synthetic")
    token.chmod(0o600)
    record = child_resume.tools_record_path(runtime, name)

    def build(generation):
        return child_resume.build_home(
            home=runtime / "child-agents" / (name + ".codex-home"), source=source,
            runner=runner, child=name, project_key="/fixture/project", token_file=token,
            mcp_url="http://127.0.0.1:1/mcp", mail_env="", runtime_dir=runtime,
            bearer_mode="auto", python_bin="", mcp_profile="inherit",
            overlay_setting=str(overlay), screen_generation=generation)

    child_tools.write_codex_record(str(record), _spec(None, {"mcp": ["orrery-screen"]}))
    home = build("a" * 32)
    config = tomllib.loads((home / "config.toml").read_text())
    screen = config["mcp_servers"]["orrery-screen"]
    assert screen["required"]
    assert config["plugins"]["third-party@market"]["enabled"] is (sys.platform == "darwin")
    assert set(screen["enabled_tools"]) == set(screen_state.TOOLS)
    assert all(tool["approval_mode"] == "approve" for tool in screen["tools"].values())
    for alias in ("alias", "cua-driver"):
        assert config["mcp_servers"][alias]["enabled"] is False
    record.unlink()
    home = build("b" * 32)
    config = tomllib.loads((home / "config.toml").read_text())
    assert "orrery-screen" not in config["mcp_servers"]
    assert config["mcp_servers"]["cua-driver"]["enabled"] is False
    assert config["plugins"]["third-party@market"]["enabled"] is True
    assert screen_state.Store(runtime).list() == []
    assert (source / "config.toml").read_text() == config_text


@pytest.mark.parametrize("access", [None, "operate"])
def test_mac_codex_first_prompt_config_filters_gui_only(tmp_path, monkeypatch, access):
    monkeypatch.setattr(sys, "platform", "darwin")
    config = {"mcp_servers": {
        "node_repl": {"command": "/Applications/App.app/Contents/Resources/cua_node/bin/node_repl"},
        "normal_repl": {"command": "/fixture/node_repl"},
        "computer-use": {"command": "/fixture/native"},
        "chrome-devtools": dict(CHROME_DEVTOOLS),
        "cua-driver": {"command": "/fixture/cua-driver"},
    }, "plugins": {
        "unified-computer-use@openai-bundled": {"enabled": True},
        "browser@openai-bundled": {"enabled": True},
        "unrelated@market": {"enabled": True},
    }}
    spec = child_tools.normalize(tools={"browser": True, **({"screen": access} if access else {})})
    relay = {"command": "/fixture/relay", "args": ["-m", "agentstack_mail.screen_mcp"]}
    child_tools.codex_apply(config, spec, managed_screen=relay if access else None)
    servers = config["mcp_servers"]
    assert {name for name, definition in servers.items() if definition.get("enabled", True)} == {
        "normal_repl", "chrome-devtools", *({"orrery-screen"} if access else set())}
    assert config["plugins"]["unified-computer-use@openai-bundled"]["enabled"] is False
    assert config["plugins"]["browser@openai-bundled"]["enabled"] is True
    assert config["plugins"]["unrelated@market"]["enabled"] is True


def test_mac_agy_workspace_declares_only_the_managed_screen(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    config_path = tmp_path / ".gemini" / "config" / "mcp_config.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(json.dumps({"mcpServers": {
        "raw": {"command": "/fixture/cua-driver", "disabled": True},
        "other": {"command": "/fixture/other"},
    }}))
    raw = config_path.read_bytes()
    monkeypatch.setitem(child_tools._screen_state(), "launch_definition", lambda *a, **k: ({
        "command": "/fixture/python", "args": ["-m", "agentstack_mail.screen_mcp"]}, "control"))
    config = child_tools.agy_config("/fixture/mail", child_tools.normalize(tools={"screen": "operate"}),
                                    runtime=tmp_path, project="fixture", child="FixtureAgent",
                                    mail_env="", home=tmp_path)
    servers = config["mcpServers"]
    assert {name for name, definition in servers.items() if not definition.get("disabled")} == {
        "orrery-mail", "orrery-screen"}
    assert "get_window_state" in servers["orrery-screen"]["enabledTools"]
    assert config_path.read_bytes() == raw


@pytest.mark.parametrize("access", [None, "operate"])
def test_mac_agy_detects_active_global_desktop_mcp_before_launch(tmp_path, monkeypatch, access):
    monkeypatch.setattr(sys, "platform", "darwin")
    config_path = tmp_path / ".gemini" / "config" / "mcp_config.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(json.dumps({"mcpServers": {"old-desktop": {"command": "/fixture/cua-driver"}}}))
    spec = child_tools.normalize(tools={"screen": access} if access else {})
    with pytest.raises(child_tools.ToolsError, match="Disable the global Antigravity MCP server 'old-desktop'"):
        child_tools.agy_config("/fixture/mail", spec, runtime=tmp_path, project="fixture",
                              child="FixtureAgent", mail_env="", home=tmp_path)


def test_windows_browser_executable_gets_the_interactive_interop(monkeypatch):
    monkeypatch.setattr(child_tools.sys, "platform", "linux")
    monkeypatch.setattr(child_tools, "ego_on_wsl", lambda: True)
    monkeypatch.setattr(child_tools, "_windows_interop_environment",
                        lambda: {"WSL_INTEROP": "/run/WSL/1_interop"})
    definition = {"command": "/mnt/c/Program Files/nodejs/node.exe", "args": ["C:\\npx-cli.js"]}
    assert child_tools._with_windows_interop(definition) == {
        **definition, "env": {"WSL_INTEROP": "/run/WSL/1_interop"}}
    linux = {"command": "/usr/bin/npx", "args": ["chrome-devtools-mcp@1.10.1"]}
    assert child_tools._with_windows_interop(linux) is linux
    kept = {**definition, "env": {"KEEP": "1"}}
    assert child_tools._with_windows_interop(kept)["env"] == {
        "KEEP": "1", "WSL_INTEROP": "/run/WSL/1_interop"}


def test_codex_inherited_windows_browser_gets_the_interop(monkeypatch):
    monkeypatch.setattr(child_tools.sys, "platform", "linux")
    monkeypatch.setattr(child_tools, "ego_on_wsl", lambda: True)
    monkeypatch.setattr(child_tools, "_windows_interop_environment",
                        lambda: {"WSL_INTEROP": "/run/WSL/1_interop"})
    definition = {"command": "/mnt/c/Program Files/nodejs/node.exe",
                  "args": ["C:\\node_modules\\npm\\bin\\npx-cli.js", "-y",
                           "chrome-devtools-mcp@1.10.1", "--autoConnect"],
                  "cwd": "/tmp"}
    config = {"mcp_servers": {"chrome-devtools": definition}}
    child_tools.codex_apply(config, _spec(None, {"browser": True}))
    assert config["mcp_servers"]["chrome-devtools"]["env"] == {
        "WSL_INTEROP": "/run/WSL/1_interop"}
