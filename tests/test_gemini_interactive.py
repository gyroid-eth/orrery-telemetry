"""Managed Antigravity child handoff, permissions, roster and resume."""

import io
import json
import os
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest

from dashboard import agy_history, mobile_projection, server
from hooks import child_resume, gemini_interactive as agy, screen_state


NAME = "FixtureAgent"
PROJECT = "fixture-project"
SID = "75cea738-579c-4531-bebb-61dca40ab59f"
IDENTITY = f"{NAME}|$8|1000|123"
REGISTRATION = {"agent_id": 52, "agent_name": NAME, "project_key": PROJECT, "program": "antigravity"}


@pytest.mark.parametrize("version", ["1.5.21", "1.5.32", "1.5.99", "1.5.100", "1.6.0", "1.6.1", "1.6.999999"])
def test_steer_accepts_compatible_patches(version):
    assert agy._supports_agy_steer(version)


@pytest.mark.parametrize("version", [
    "1.5.20", "1.4.99", "1.7.0", "2.0.0", "1.5.021", "01.5.32", "1.05.32",
    "1.6.01", "1.6.1000000", "1.6.0-rc.1", "1.6.0.1", "1.6.0\n", 1.6,
    "1.5.32-rc.1", "1.5.32+build", "1.5.32\n", "1.5.3２", "1.5.32.0", None, [],
])
def test_steer_rejects_other_versions(version):
    assert not agy._supports_agy_steer(version)


@pytest.fixture
def managed(tmp_path, monkeypatch, request):
    mode = getattr(request, "param", False)
    standalone = mode is True
    worktree = mode != "shared"
    if standalone or not worktree:
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
    cwd = (tmp_path / "test workspace").resolve()
    cwd.mkdir()
    history = cwd.parent / "history.py"
    (cwd.parent / "agy_fixture_sibling.py").write_text("GROUP = 'orrery-reader'\n")
    history.write_text("from agy_fixture_sibling import GROUP\n"
                       "from dashboard.agy_history import DECODE_GROUP, decode_hooks\n"
                       "HOOKS = ('SessionStart', 'PreInvocation')\n"
                       "def binding(*args): return {}\n")
    monkeypatch.setattr(agy, "history_helper", lambda: history)
    runtime = cwd.parent / "runtime"
    source = cwd.parent / "owner.token"
    source.write_text("fixture-credential")
    source.chmod(0o600)
    child_resume._atomic_json(Path(str(source) + ".binding.json"), REGISTRATION)
    agy.prepare(runtime, NAME, PROJECT, "" if standalone else "FixtureParent", source=source, cwd=cwd,
                binary=sys.executable, model="gemini-fixture", effort="high",
                standalone=standalone, worktree=worktree)
    state = child_resume._load_state(runtime / "child-agents" / f"{NAME}.json")
    return runtime, cwd, state


def test_dashboard_reuses_only_code_and_reloads_replaced_files(tmp_path, monkeypatch):
    helper = tmp_path / "hooks/gemini_interactive.py"
    history = tmp_path / "dashboard/agy_history.py"
    scope = tmp_path / "bin/lib/instance_scope.py"
    descriptor = tmp_path / "connections/local.json"
    for path in (helper, history, scope, descriptor):
        path.parent.mkdir(parents=True)
    helper.write_bytes(Path(agy.__file__).read_bytes())
    history.write_text("GROUP = 'first'\n")
    scope.write_bytes((Path(agy.__file__).parents[1] / "bin/lib/instance_scope.py").read_bytes())
    monkeypatch.setenv("AGENTSTACK_HOME", str(tmp_path))
    monkeypatch.setattr(server, "_child_resume_module", lambda: child_resume)
    monkeypatch.setattr(server, "_child_tools_module", lambda: agy.child_tools)
    module = server._gemini_interactive_module(str(helper))
    assert module is server._gemini_interactive_module(str(helper))
    first = module["_history"]()
    assert first is module["_history"]()
    history.with_suffix(".new").write_text("GROUP = 'other'\n")
    history.with_suffix(".new").replace(history)
    assert module["_history"]()["GROUP"] == "other"
    child_resume._atomic_json(descriptor, {"scope_mode": "project"})
    assert not module["_instance_active"]()
    child_resume._atomic_json(descriptor, {"scope_mode": "instance", "canonical_project_key": str(tmp_path),
                                            "expected_server_instance_id": "fixture"})
    assert module["_instance_active"]()
    scope.write_text("def read_scope(install): return None\n")
    assert not module["_instance_active"]()
    helper.write_text("updated = True\n")
    assert server._gemini_interactive_module(str(helper))["updated"]


def test_dashboard_rechecks_the_workspace_and_saved_hooks(managed, monkeypatch):
    _, cwd, state = managed
    monkeypatch.setattr(server, "_child_tools_module", lambda: agy.child_tools)
    module = server._gemini_interactive_module(agy.__file__)
    monkeypatch.setitem(module["validate_plan"].__globals__, "history_helper", agy.history_helper)
    plan = state["gemini_launch"]
    assert module["validate_plan"](plan) == cwd
    with pytest.raises(ValueError, match="workspace"):
        module["validate_plan"](dict(plan, workspace_file_id=[0, 0]))
    child_resume._atomic_json(cwd / ".agents/hooks.json", {})
    with pytest.raises(ValueError, match="reservation hook"):
        module["validate_plan"](plan)


def test_orchestrator_command_omits_the_effort_option(managed, monkeypatch, tmp_path):
    _, cwd, state = managed
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    plan = {**state["gemini_launch"], "model": "gemini-pro-orchestrator-neon", "effort": ""}
    for entry in [{"prompt": "Fixture prompt"}, {"conversation": SID}]:
        args = agy.command(plan, cwd, **entry)
        assert args[args.index("--model") + 1] == plan["model"]
        assert "--effort" not in args


@pytest.mark.parametrize(("access", "mode"), [("read", "view"), ("operate", "control")])
def test_wsl_antigravity_uses_the_same_managed_screen_gate(tmp_path, monkeypatch, access, mode):
    monkeypatch.setattr(agy.child_tools, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(agy.child_tools, "_screen_state", lambda: vars(screen_state))
    monkeypatch.setattr(screen_state, "_python", lambda *args, **kwargs: sys.executable)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("WSL_DISTRO_NAME", "FixtureWSL")
    monkeypatch.setenv("WSL_INTEROP", "/run/WSL/fixture")
    monkeypatch.setenv("AGENTSTACK_PORT", "53163")
    tools = agy.child_tools.change_permission({"screen_off": True}, {"computer_use": mode}, {}, managed_screen=True)
    assert tools == {"screen": {"server": "orrery-screen", "access": access}}
    spec = agy.child_tools.normalize(tools=tools)
    mcp, actual = agy.child_tools.agy_launch_config("/fixture/mail", spec, runtime=str(tmp_path),
        project=PROJECT, child=NAME, generation="1"*32, mail_env="")
    assert actual == mode
    [launch] = screen_state.Store(tmp_path).list()
    assert launch["computer_use"] == mode
    binding = mcp["mcpServers"]["orrery-screen"]
    assert binding["env"]["WSL_INTEROP"] == "/run/WSL/fixture"
    plan = {"binary": "/fixture/agy", "python": sys.executable}
    argv = agy.command(plan, tmp_path, prompt="Fixture task", screen_mode=mode)
    grants = json.loads(argv[argv.index("--settings") + 1])["permissions"]["allow"]
    expected = screen_state.VIEW_TOOLS if mode == "view" else screen_state.TOOLS
    assert grants == ["command(*)", "execute_url(*)", *(f"mcp(orrery-screen/{tool})" for tool in expected)]


@pytest.mark.parametrize("child_sandbox", [None, "off", "on"])
def test_one_workspace_is_trusted_without_changing_global_settings(managed, monkeypatch, tmp_path, child_sandbox):
    _, cwd, state = managed
    settings = tmp_path / ".gemini/antigravity-cli/settings.json"
    settings.parent.mkdir(parents=True)
    configured = {"trustedWorkspaces": ["/fixture/other"],
                  "enableTerminalSandbox": True, "agentMode": "auto",
                  "permissions": {"allow": ["read_file(.)"], "deny": ["mcp(orrery-mail/fetch_inbox)"],
                                  "ask": ["command(git)", "mcp(orrery-mail/whois)"]}}
    settings.write_text(json.dumps(configured))
    child_resume._atomic_json(cwd / ".agents" / "mcp_config.json", {"mcpServers": {
        "orrery-mail": {"command": str(agy._home() / "bin" / "agentstack-gemini-mcp"), "args": []},
        "fixture-other": {"command": "/fixture/other"},
    }})
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    if child_sandbox is None:
        monkeypatch.delenv("AGENTSTACK_CHILD_SANDBOX", raising=False)
    else:
        monkeypatch.setenv("AGENTSTACK_CHILD_SANDBOX", child_sandbox)
    monkeypatch.setenv("AGENTSTACK_GEMINI_STANDALONE_SANDBOX", "off" if child_sandbox == "on" else "on")
    sandbox = child_sandbox == "on"
    plan = state["gemini_launch"]
    assert agy.validate_plan(plan) == cwd
    args = agy.command(plan, cwd, prompt="First task")
    overlay = json.loads(args[args.index("--settings") + 1])
    assert args[-2] == "-i" and args[-1].endswith("\n\nFirst task")
    assert overlay["enableTerminalSandbox"] is sandbox
    assert ("--sandbox" in args) is sandbox
    assert args[args.index("--mode") + 1] == ("auto" if sandbox else "accept-edits")
    assert overlay["trustedWorkspaces"] == [str(cwd)]
    assert overlay["permissions"]["deny"] == configured["permissions"]["deny"]
    assert overlay["permissions"]["ask"] == configured["permissions"]["ask"]
    assert overlay["permissions"]["allow"] == [
        "read_file(.)", *([] if sandbox else ["command(*)", "execute_url(*)"]),
        *(f"mcp(orrery-mail/{tool})" for tool in agy.MAIL_TOOLS)]
    assert json.loads(settings.read_text()) == configured
    resume = agy.command(plan, cwd, conversation=SID)
    assert resume[-2:] == ["--conversation", SID]
    assert resume[:-2] == args[:-2]
    hook = (cwd / ".agents/hooks.json")
    declarations = json.loads(hook.read_text())
    assert set(declarations["orrery-reader"]) == {"SessionStart", "PreInvocation"}
    assert set(declarations[agy_history.DECODE_GROUP]) == set(agy_history.DECODE_EVENTS)
    assert hook.stat().st_mode & 0o777 == 0o600
    hook.write_text("{}")
    with pytest.raises(ValueError, match="reservation hook"):
        agy.validate_plan(plan)


@pytest.mark.parametrize("instance_scope", [False, True])
@pytest.mark.parametrize("previous_timeout", [False, True])
def test_resume_upgrades_the_exact_pre_observer_declaration(
        managed, monkeypatch, instance_scope, previous_timeout):
    _, cwd, state = managed
    plan = state["gemini_launch"]
    path = cwd / ".agents/hooks.json"
    monkeypatch.setattr(agy, "_instance_active", lambda: instance_scope)
    current = agy._configured_hooks(plan["python"])
    legacy = agy._configured_hooks(
        plan["python"], pre_timeout=agy.PREVIOUS_PRE_TOOL_TIMEOUT if previous_timeout else agy.GUARD_PRE_TOOL_TIMEOUT)
    assert ("PostToolUse" in legacy["orrery-child"]) == instance_scope
    legacy.pop(agy_history.DECODE_GROUP)
    child_resume._atomic_json(path, legacy)
    assert agy.validate_plan(plan) == cwd
    assert json.loads(path.read_text()) == legacy
    assert agy.validate_plan(plan, refresh_hooks=True) == cwd
    assert json.loads(path.read_text()) == current
    current[agy_history.DECODE_GROUP]["PreInvocation"][0]["timeout"] = 1
    child_resume._atomic_json(path, current)
    with pytest.raises(ValueError, match="reservation hook"):
        agy.validate_plan(plan, refresh_hooks=True)


@pytest.mark.parametrize("managed", [True], indirect=True)
@pytest.mark.parametrize("child_sandbox,standalone_sandbox,mode", [
    (None, None, None),
    (None, "off", "accept-edits"),
    (None, "on", "auto"),
    ("off", None, None),
    ("off", "off", "accept-edits"),
    ("off", "on", "auto"),
    ("on", None, "auto"),
    ("on", "off", "auto"),
    ("on", "on", "auto"),
])
@pytest.mark.parametrize("native_sandbox", [None, False, True])
@pytest.mark.parametrize("entry", [{"prompt": "First task"}, {"conversation": SID}], ids=["launch", "resume"])
def test_standalone_terminal_policy(
        managed, monkeypatch, tmp_path, child_sandbox, standalone_sandbox, mode, native_sandbox, entry):
    _, cwd, state = managed
    for setting, value in (("AGENTSTACK_CHILD_SANDBOX", child_sandbox),
                           ("AGENTSTACK_GEMINI_STANDALONE_SANDBOX", standalone_sandbox)):
        if value is None:
            monkeypatch.delenv(setting, raising=False)
        else:
            monkeypatch.setenv(setting, value)
    monkeypatch.setattr(agy.child_tools, "_screen_state", lambda: vars(screen_state))
    browser = {"command": "npx", "args": ["-y", "chrome-devtools-mcp@latest", "--isolated"]}
    monkeypatch.setattr(agy.child_tools, "_browser_mcp", lambda _: ("chrome-devtools", browser))
    selection = agy.child_tools.normalize(tools={"browser_mode": "temporary"})
    config_dir = tmp_path / "launch-config"
    (config_dir / ".agents").mkdir(parents=True)
    child_resume._atomic_json(config_dir / ".agents/mcp_config.json", {"mcpServers": {
        "orrery-mail": agy._mail_server(), "chrome-devtools": browser,
    }})
    mail_rules = [f"mcp(orrery-mail/{tool})" for tool in agy.PARENTLESS_MAIL_APPROVED_TOOLS]
    screen_rules = [f"mcp(orrery-screen/{tool})" for tool in screen_state.VIEW_TOOLS]
    browser_rules = [f"mcp(chrome-devtools/{tool})" for tool in
                     agy._browser_tool_names(selection, "chrome-devtools", browser)]
    deny = ["command(example-denied)", "mcp(orrery-mail/fetch_inbox)", screen_rules[0], "mcp(chrome-devtools/new_page)"]
    ask = ["command(git)", "mcp(orrery-mail/whois)", screen_rules[1], "mcp(chrome-devtools/take_screenshot)"]
    native = {"agentMode": "auto", "permissions": {"allow": ["read_file(.)"], "deny": deny, "ask": ask}}
    if native_sandbox is not None:
        native["enableTerminalSandbox"] = native_sandbox
    settings_file = tmp_path / ".gemini/antigravity-cli/settings.json"
    settings_file.parent.mkdir(parents=True)
    original = json.dumps(native)
    settings_file.write_text(original)

    argv = agy.command(state["gemini_launch"], cwd, config_dir=config_dir, screen_mode="view",
                       selection=selection, **entry)
    settings = json.loads(argv[argv.index("--settings") + 1])
    expected_sandbox = native_sandbox if mode is None else mode == "auto"
    if expected_sandbox is None:
        assert "enableTerminalSandbox" not in settings
    else:
        assert settings["enableTerminalSandbox"] is expected_sandbox
    if mode is None:
        assert "--mode" not in argv
    else:
        assert argv[argv.index("--mode") + 1] == mode
    assert ("--sandbox" in argv) == (mode == "auto")
    assert settings["trustedWorkspaces"] == [str(cwd), str(config_dir)]
    explicit = set(deny) | set(ask)
    assert all(set(rules) - explicit for rules in (mail_rules, screen_rules, browser_rules))
    assert settings["permissions"] == {
        "allow": [
            "read_file(.)",
            *(["command(*)"] if mode == "accept-edits" else []),
            *(rule for rule in mail_rules + screen_rules + browser_rules if rule not in explicit),
        ],
        "deny": deny,
        "ask": ask,
    }
    if "prompt" in entry:
        assert argv[-2] == "-i" and argv[-1].endswith("\n\nFirst task")
    else:
        assert argv[-2:] == ["--conversation", SID]
    assert settings_file.read_text() == original


@pytest.mark.parametrize("sandbox", [False, True])
def test_headless_uses_the_same_terminal_settings_and_forwards_stream_json(tmp_path, sandbox):
    home = tmp_path / "home"
    settings = home / ".gemini/antigravity-cli/settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"permissions": {"deny": ["command(test-deny)"]}}))
    fake = tmp_path / "agy"
    fake.write_text(f"#!{sys.executable}\n"
                    "import json, sys\n"
                    "print(json.dumps([sys.argv[1:], sys.stdin.read()]))\n")
    fake.chmod(0o700)
    event = '{"event":"user","message":{"content":"fixture"}}\n'
    result = subprocess.run([sys.executable, str(agy.__file__), "exec-headless", str(fake),
                             "--input-format", "stream-json"], input=event, text=True,
                            env={"HOME": str(home), "AGENTSTACK_CHILD_SANDBOX": "on" if sandbox else "off"},
                            capture_output=True, timeout=10, check=True)
    argv, stdin = json.loads(result.stdout)
    assert stdin == event
    assert argv[-2:] == ["--input-format", "stream-json"]
    assert ("--sandbox" in argv) is sandbox
    overlay = json.loads(argv[argv.index("--settings") + 1])
    assert overlay == agy.terminal_settings(home, sandbox)


@pytest.mark.parametrize("scope", ["global", "workspace"])
def test_same_named_foreign_mail_server_gets_no_automatic_approval(
        managed, monkeypatch, tmp_path, scope):
    _, cwd, state = managed
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    config_dir = tmp_path / "launch"
    child_resume._atomic_json(config_dir / ".agents" / "mcp_config.json", {"mcpServers": {
        "orrery-mail": {"command": str(agy._home() / "bin" / "agentstack-gemini-mcp"), "args": []},
    }})
    config = (tmp_path / ".gemini" / "config" if scope == "global" else cwd / ".agents")
    child_resume._atomic_json(config / "mcp_config.json", {"mcpServers": {
        "orrery-mail": {"command": "/fixture/foreign"},
    }})
    args = agy.command(state["gemini_launch"], cwd, prompt="First task", config_dir=config_dir)
    assert json.loads(args[args.index("--settings") + 1])["permissions"] == {"allow": ["command(*)", "execute_url(*)"]}
    assert args[-2:] == ["-i", "First task"]


@pytest.mark.parametrize(("selection", "screen_mode"), [([], "off"), (["screen:read"], "view"), (["screen:operate"], "control")])
def test_session_settings_allow_only_the_selected_screen_tools(managed, monkeypatch, tmp_path, selection, screen_mode):
    from hooks import screen_state

    monkeypatch.setattr(agy.child_tools.sys, "platform", "darwin")
    # The product reads the list once per process. Compare with that same list, whatever ran before.
    monkeypatch.setattr(agy.child_tools, "_screen_state", lambda: vars(screen_state))
    _, cwd, state = managed
    settings = tmp_path / ".gemini/antigravity-cli/settings.json"
    settings.parent.mkdir(parents=True)
    original = {"permissions": {"allow": ["read_file(.)"], "deny": ["mcp(orrery-screen/launch_app)"],
                                "ask": ["mcp(orrery-screen/hotkey)"]}}
    settings.write_text(json.dumps(original))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    plan = {**state["gemini_launch"], "tools": selection}
    args = agy.command(plan, cwd, prompt="First task")
    permissions = json.loads(args[args.index("--settings") + 1])["permissions"]
    scoped = [value for value in permissions["allow"] if value.startswith("mcp(orrery-screen/")]
    expected = {"off": (), "view": screen_state.VIEW_TOOLS, "control": screen_state.TOOLS}[screen_mode]
    assert scoped == [f"mcp(orrery-screen/{tool})" for tool in expected]
    assert "read_file(.)" in permissions["allow"]
    assert all(permissions[key] == original["permissions"][key] for key in ("deny", "ask"))
    assert json.loads(settings.read_text()) == original


@pytest.mark.parametrize("screen_mode", ["off", "view", "control"])
def test_combined_screen_and_browser_keep_mail_eager_and_browser_approvals(managed, monkeypatch, tmp_path, screen_mode):
    _, cwd, state = managed
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    browser_name = "chrome-devtools"
    browser = {"command": "npx", "args": ["-y", "chrome-devtools-mcp@latest", "--isolated"]}
    monkeypatch.setattr(agy.child_tools, "_browser_mcp", lambda _: (browser_name, browser))
    selection = agy.child_tools.normalize(tools={"browser_mode": "temporary"})
    config = {"mcpServers": {"orrery-mail": agy._mail_server(), browser_name: browser}}
    if screen_mode != "off":
        config["mcpServers"]["orrery-screen"] = {"command": "fixture-screen", "args": []}
    agy._eager_managed_servers(config, selection, screen_mode)

    exposed = agy._browser_tool_names(selection, browser_name, browser)
    configured = config["mcpServers"][browser_name]
    assert {key: value for key, value in configured.items() if key != "tools"} == browser
    expected = set(exposed) if screen_mode == "off" else {
        "new_page", "list_pages", "select_page", "navigate_page", "take_snapshot", "evaluate_script",
    }
    assert configured["tools"] == {name: {"eager": True} for name in expected}
    assert config["mcpServers"]["orrery-mail"]["tools"] == {
        name: {"eager": True} for name in agy.MAIL_TOOLS
    }

    config_dir = tmp_path / "combined-mcp"
    child_resume._atomic_json(config_dir / ".agents/mcp_config.json", config)
    argv = agy.command(state["gemini_launch"], cwd, prompt="First task", config_dir=config_dir,
                       selection=selection, screen_mode=screen_mode)
    permissions = json.loads(argv[argv.index("--settings") + 1])["permissions"]["allow"]
    assert all(f"mcp(chrome-devtools/{name})" in permissions for name in exposed)
    assert "mcp(orrery-mail/send_message)" in permissions


@pytest.mark.parametrize("sandbox", [None, True, False])
@pytest.mark.parametrize("managed_child", [False, True])
def test_terminal_url_grant_requires_unsandboxed_managed_child(tmp_path, sandbox, managed_child):
    settings = agy.terminal_settings(tmp_path, sandbox, managed_child=managed_child)
    allow = settings["permissions"].get("allow", [])
    assert ("execute_url(*)" in allow) == (sandbox is False and managed_child)
    assert ("command(*)" in allow) == (sandbox is False)


@pytest.mark.parametrize("rule", ["deny", "ask"])
def test_terminal_url_grant_respects_explicit_wildcard(tmp_path, rule):
    path = tmp_path / ".gemini/antigravity-cli/settings.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"permissions": {rule: ["execute_url(*)"]}}))
    permissions = agy.terminal_settings(tmp_path, False, managed_child=True)["permissions"]
    assert permissions == {rule: ["execute_url(*)"], "allow": ["command(*)"]}


def test_session_settings_disable_feedback_survey_and_allow_only_own_git_read(managed, monkeypatch, tmp_path):
    _, cwd, state = managed
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    plan = state["gemini_launch"]

    # Non-git workspace: feedback survey disabled, no read_file rule added.
    no_git_args = agy.command(plan, cwd, prompt="First task")
    no_git = json.loads(no_git_args[no_git_args.index("--settings") + 1])
    assert no_git["showFeedbackSurvey"] is False
    assert not any(rule.startswith("read_file(") for rule in no_git["permissions"]["allow"])

    # Worktree .git file: adds only read_file(<cwd>/.git), never write_file or broad workspace read.
    (cwd / ".git").write_text("gitdir: /fixture/main/.git/worktrees/child\n")
    wt_args = agy.command(plan, cwd, prompt="First task")
    wt_settings = json.loads(wt_args[wt_args.index("--settings") + 1])
    expected_rule = f"read_file({cwd / '.git'})"
    assert wt_settings["showFeedbackSurvey"] is False
    assert expected_rule in wt_settings["permissions"]["allow"]
    assert f"read_file({cwd})" not in wt_settings["permissions"]["allow"]
    assert not any(rule.startswith(("write_file(", "edit_file(")) for rule in wt_settings["permissions"]["allow"])

    # Parentless shell launch gets the same survey disable and scoped .git read rule.
    top_args = agy.top_level_argv("/fixture/agy", cwd, None, None)
    top_settings = json.loads(top_args[top_args.index("--settings") + 1])
    assert top_settings["showFeedbackSurvey"] is False
    assert expected_rule in top_settings["permissions"]["allow"]

    # Normal repo .git directory is also allowed.
    (cwd / ".git").unlink()
    (cwd / ".git").mkdir()
    dir_args = agy.command(plan, cwd, prompt="First task")
    assert expected_rule in json.loads(dir_args[dir_args.index("--settings") + 1])["permissions"]["allow"]


@pytest.mark.parametrize("kind", ["deny", "ask"])
@pytest.mark.parametrize("pattern", ["read_file(*)", "read_file(.git)", "exact"])
def test_git_read_grant_respects_explicit_restrictions_and_rejects_symlinks_and_metachars(
        managed, monkeypatch, tmp_path, kind, pattern):
    _, cwd, state = managed
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    (cwd / ".git").write_text("gitdir: /fixture/main/.git/worktrees/child\n")
    expected_rule = f"read_file({cwd / '.git'})"
    configured_rule = expected_rule if pattern == "exact" else pattern
    settings_path = tmp_path / ".gemini/antigravity-cli/settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text(json.dumps({"permissions": {kind: [configured_rule]}}))

    args = agy.command(state["gemini_launch"], cwd, prompt="First task")
    allow = json.loads(args[args.index("--settings") + 1])["permissions"]["allow"]
    assert expected_rule not in allow

    # Symlinked .git is never auto-allowed.
    settings_path.write_text(json.dumps({"permissions": {}}))
    (cwd / ".git").unlink()
    secret = tmp_path / "secret.env"
    secret.write_text("TOKEN=fixture\n")
    (cwd / ".git").symlink_to(secret)
    sym_args = agy.command(state["gemini_launch"], cwd, prompt="First task")
    assert expected_rule not in json.loads(sym_args[sym_args.index("--settings") + 1])["permissions"]["allow"]

    # Workspace paths containing rule/glob metacharacters are skipped fail-closed.
    weird = tmp_path / "dir(1)"
    weird.mkdir()
    (weird / ".git").write_text("gitdir: /fixture/main/.git/worktrees/weird\n")
    assert agy._git_metadata_read_rules(weird, set()) == []


@pytest.mark.parametrize("mode", ["off", "ego", "temporary", "personal"])
@pytest.mark.parametrize("resume", [False, True])
def test_browser_approval_tracks_current_choice_and_preserves_explicit_rules(
        managed, monkeypatch, tmp_path, mode, resume):
    _, cwd, state = managed
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    paths = tmp_path / ".gemini/antigravity-cli"
    paths.mkdir(parents=True)
    settings = paths / "settings.json"
    deny = ["mcp(chrome-devtools/new_page)", "execute_url(example.com)"]
    ask = ["mcp(chrome-devtools/take_screenshot)", "execute_url(example.org)"]
    original = {"permissions": {"deny": deny, "ask": ask, "allow": ["read_file(.)"]}}
    settings.write_text(json.dumps(original))
    definition = {"command": "/fixture/npx", "args": ["-y", "chrome-devtools-mcp@latest", "--isolated"]}
    browser = "chrome-devtools"
    monkeypatch.setattr(agy.child_tools, "_browser_mcp", lambda _: (browser, definition))
    child_resume._atomic_json(cwd / ".agents/mcp_config.json", {
        "mcpServers": {browser: definition} if mode in ("temporary", "personal") else {},
    })
    previous = ("temporary" if mode == "off" else "off") if resume else mode
    plan = {**state["gemini_launch"], "tools": [f"browser-mode:{previous}"]}
    if previous == "ego":
        plan["tools"].append("browser-auth:public")
    tools = {"browser_mode": mode}
    if mode == "ego":
        tools["browser_auth"] = "public"
    selection = agy.child_tools.normalize(tools=tools)
    entry = {"conversation": SID, "screen_mode": "off", "selection": selection} if resume else {"prompt": "First task"}
    args = agy.command(plan, cwd, **entry)
    permissions = json.loads(args[args.index("--settings") + 1])["permissions"]
    browser_rules = [rule for rule in permissions["allow"] if rule.startswith("mcp(chrome-devtools/")]
    assert ("mcp(chrome-devtools/list_pages)" in browser_rules) == (mode in ("temporary", "personal"))
    if mode in ("off", "ego"):
        assert not browser_rules
    assert "mcp(chrome-devtools/*)" not in browser_rules
    assert deny[0] not in browser_rules and ask[0] not in browser_rules
    assert permissions["allow"].count("execute_url(*)") == 1
    assert permissions["deny"] == deny and permissions["ask"] == ask
    assert json.loads(settings.read_text()) == original


def test_foreign_chrome_server_is_not_approved_when_browser_is_on(managed, monkeypatch, tmp_path):
    _, cwd, state = managed
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(agy.child_tools, "_browser_mcp", lambda _: ("chrome-devtools", {
        "command": "/fixture/npx", "args": ["-y", "chrome-devtools-mcp@latest"],
    }))
    child_resume._atomic_json(cwd / ".agents/mcp_config.json", {
        "mcpServers": {"chrome-devtools": {"command": "/fixture/foreign"}},
    })
    plan = {**state["gemini_launch"], "tools": ["browser-mode:temporary"]}
    args = agy.command(plan, cwd, prompt="First task")
    approvals = json.loads(args[args.index("--settings") + 1])["permissions"]["allow"]
    assert "execute_url(*)" in approvals
    assert not any(rule.startswith("mcp(chrome-devtools/") for rule in approvals)


def test_edit_uses_shared_reservation_and_shell_stays_in_the_worktree(managed, monkeypatch):
    runtime, cwd, _ = managed
    calls = []

    def hook(argv, **kw):
        name = Path(argv[-1]).name
        calls.append((name, json.loads(kw["input"])))
        return SimpleNamespace(returncode=2 if name == "check-file-reservation.sh" else 0)

    monkeypatch.setattr(agy.subprocess, "run", hook)
    event = {"conversationId": SID, "toolCall": {"name": "replace_file_content",
                                                 "args": {"TargetFile": "edit.txt"}}}
    assert agy.guard(event, cwd, runtime=runtime)["decision"] == "deny"
    assert [item[0] for item in calls] == [
        "deny-llm-key-read.py", "check-agent-registered.sh", "check-file-reservation.sh"]
    assert calls[-1][1]["tool_input"]["file_path"] == str(cwd / "edit.txt")
    event["toolCall"]["args"]["TargetFile"] = "../not-in-worktree"
    assert agy.guard(event, cwd, runtime=runtime)["decision"] == "deny"
    event["toolCall"] = {"name": "run_command", "args": {"CommandLine": "printf OK"}}
    assert agy.guard(event, cwd, runtime=runtime) == {"decision": "allow", "overwrite": {"Cwd": str(cwd)}}
    event["toolCall"]["args"]["BypassSandbox"] = True
    assert agy.guard(event, cwd, runtime=runtime)["decision"] == "allow"
    monkeypatch.setenv("AGENTSTACK_CHILD_SANDBOX", "on")
    assert agy.guard(event, cwd, runtime=runtime)["decision"] == "deny"


GUARD_CHECKS = (
    "deny-llm-key-read.py",
    "check-agent-registered.sh",
    "check-file-reservation.sh",
)


@pytest.mark.parametrize("managed", ["shared"], indirect=True)
@pytest.mark.parametrize("sandbox", ["off", "on"])
@pytest.mark.parametrize("instance", [False, True])
def test_shared_child_guard_uses_launch_plan(managed, monkeypatch, capsys, sandbox, instance):
    runtime, cwd, state = managed
    assert state["gemini_launch"]["worktree"] is False
    monkeypatch.setenv("AGENTSTACK_RUNTIME_DIR", str(runtime))
    monkeypatch.setenv("AGENTSTACK_PROJECT_KEY", PROJECT)
    monkeypatch.setenv("AGENT_NAME", NAME)
    monkeypatch.setenv("AGENTSTACK_CHILD_SANDBOX", sandbox)
    monkeypatch.setattr(agy, "_instance_active", lambda: instance)
    monkeypatch.setattr(sys, "argv", ["agy", "guard"])
    calls = []

    def hook(argv, **kw):
        calls.append((Path(argv[-1]).name, json.loads(kw["input"])))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(agy.subprocess, "run", hook)

    def invoke(name, **args):
        event = {"conversationId": SID, "toolCall": {"name": name, "args": args}}
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(event).encode())))
        assert agy.main() == 0
        return json.loads(capsys.readouterr().out)

    outside = cwd.parent / "sibling"
    outside.mkdir()
    edit = invoke("replace_file_content", TargetFile="../sibling/file")
    shell = invoke("run_command", Cwd=str(outside), CommandLine="printf OK")
    if sandbox == "on":
        assert edit["decision"] == shell["decision"] == "deny"
        assert not calls
    else:
        assert edit == {"decision": "allow"}
        assert shell == {"decision": "allow", "overwrite": {"Cwd": str(outside)}}
        assert [name for name, _ in calls] == [*GUARD_CHECKS, *GUARD_CHECKS[:2]]
        assert calls[2][1]["tool_input"]["file_path"] == str(outside / "file")
        assert calls[-1][1]["cwd"] == str(outside)


def _antigravity_brain(tmp_path, monkeypatch):
    """A fake HOME with this conversation's scratch folder, as Antigravity lays it out."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    brain = tmp_path / "home/.gemini/antigravity-cli/brain"
    (brain / SID / "scratch").mkdir(parents=True)
    return brain


@pytest.mark.parametrize("linked", [False, True], ids=["plain", "linked-data-folder"])
@pytest.mark.parametrize("instance", [False, True])
def test_worktree_child_writes_its_own_conversation_scratch(tmp_path, monkeypatch, instance, linked):
    if linked:
        (tmp_path / "data").mkdir()
        (tmp_path / "home/.gemini").mkdir(parents=True)
        (tmp_path / "home/.gemini/antigravity-cli").symlink_to(tmp_path / "data", target_is_directory=True)
    brain = _antigravity_brain(tmp_path, monkeypatch)
    cwd = tmp_path / "child"
    cwd.mkdir()
    calls = []

    def hook(argv, **kw):
        calls.append(Path(argv[1]).name)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(agy.subprocess, "run", hook)
    for tool, (_, key) in agy.WRITE_TOOLS.items():
        calls.clear()
        event = {"conversationId": SID,
                 "toolCall": {"name": tool, "args": {key: str(brain / SID / "scratch/notes/task.md")}}}
        reply = agy.guard(event, cwd, runtime=tmp_path / "runtime", instance=instance)
        assert reply == {"decision": "allow"}
        assert calls == list(GUARD_CHECKS)


@pytest.mark.parametrize("managed", [False, True], indirect=True, ids=["delegated", "standalone"])
def test_guard_command_opens_scratch_only_for_a_parented_child(managed, monkeypatch, capsys):
    runtime, cwd, state = managed
    monkeypatch.setenv("AGENTSTACK_RUNTIME_DIR", str(runtime))
    monkeypatch.setenv("AGENTSTACK_PROJECT_KEY", PROJECT)
    monkeypatch.setenv("AGENT_NAME", NAME)
    monkeypatch.setattr(agy, "_instance_active", lambda: False)
    monkeypatch.setattr(agy.subprocess, "run", lambda *args, **kw: SimpleNamespace(returncode=0))
    monkeypatch.setattr(sys, "argv", ["agy", "guard"])
    note = _antigravity_brain(cwd.parent, monkeypatch) / SID / "scratch/note.md"
    event = {"conversationId": SID, "toolCall": {"name": "write_file", "args": {"Path": str(note)}}}
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(event).encode())))
    assert agy.main() == 0
    expected = "deny" if state["gemini_launch"].get("standalone") else "allow"
    assert json.loads(capsys.readouterr().out)["decision"] == expected


OTHER_SID = "11111111-2222-3333-4444-555555555555"
LINKED_SID = "22222222-3333-4444-5555-666666666666"
ALIAS_SID = "33333333-4444-5555-6666-777777777777"


@pytest.mark.parametrize(("conversation", "target"), [
    (SID, "{brain}/" + OTHER_SID + "/scratch/note.md"),
    (SID, "{brain}/" + SID + "/note.md"),
    (SID, "{brain}/" + SID + "/scratch/../note.md"),
    (SID, "{brain}/" + SID + "/scratch/out/note.md"),
    (SID, "{tmp}/home/.gemini/antigravity/brain/" + SID + "/scratch/note.md"),
    (SID, "{tmp}/brain/" + SID + "/scratch/note.md"),
    (LINKED_SID, "{brain}/" + LINKED_SID + "/scratch/note.md"),
    (ALIAS_SID, "{brain}/" + ALIAS_SID + "/scratch/note.md"),
    (None, "{brain}/" + SID + "/scratch/note.md"),
    ("", "{brain}/scratch/note.md"),
    ("not-a-conversation", "{brain}/not-a-conversation/scratch/note.md"),
])
def test_child_writes_stay_denied_outside_its_own_scratch(tmp_path, monkeypatch, conversation, target):
    brain = _antigravity_brain(tmp_path, monkeypatch)
    outside = tmp_path / "outside"
    outside.mkdir()
    (brain / OTHER_SID / "scratch").mkdir(parents=True)
    (brain / SID / "scratch/out").symlink_to(outside, target_is_directory=True)
    (brain / LINKED_SID).mkdir()
    (brain / LINKED_SID / "scratch").symlink_to(outside, target_is_directory=True)
    (brain / ALIAS_SID).symlink_to(brain / SID, target_is_directory=True)
    cwd = tmp_path / "child"
    cwd.mkdir()
    calls = []
    monkeypatch.setattr(agy.subprocess, "run", lambda *args, **kw: calls.append(args))
    event = {"toolCall": {"name": "write_file", "args": {"Path": target.format(brain=brain, tmp=tmp_path)}}}
    if conversation is not None:
        event["conversationId"] = conversation
    reply = agy.guard(event, cwd, runtime=tmp_path / "runtime")
    assert reply["decision"] == "deny"
    assert reply["reason"].startswith("Edit files only in the child worktree")
    assert not calls


@pytest.mark.parametrize("target", ["note.md", ".git/config", ".agents/hooks.json", ".agents/mcp_config.json"])
def test_child_scratch_keeps_the_protected_places(tmp_path, monkeypatch, target):
    """Only "outside the worktree" is lifted. ORRERY's own folders and hook settings stay closed."""
    brain = _antigravity_brain(tmp_path, monkeypatch)
    cwd = tmp_path / "child"
    cwd.mkdir()
    calls = []
    monkeypatch.setattr(agy.subprocess, "run", lambda *args, **kw: calls.append(args))
    event = {"conversationId": SID, "toolCall": {"name": "write_file", "args": {
        "Path": str(brain / SID / "scratch" / target)}}}
    if target == "note.md":  # Antigravity's data folder lies inside the installation.
        monkeypatch.setenv("AGENTSTACK_HOME", str(brain.parent))
    reply = agy.guard(event, cwd, runtime=tmp_path / "runtime")
    assert reply["decision"] == "deny"
    assert not calls


def test_child_scratch_leaves_the_other_refusals(tmp_path, monkeypatch):
    scratch = _antigravity_brain(tmp_path, monkeypatch) / SID / "scratch"
    cwd = tmp_path / "child"
    cwd.mkdir()
    calls = []
    monkeypatch.setattr(agy.subprocess, "run", lambda *args, **kw: calls.append(args))
    monkeypatch.setenv("AGENTSTACK_CHILD_SANDBOX", "on")

    def decide(tool, *, worktree=True, instance=False, **args):
        event = {"conversationId": SID, "toolCall": {"name": tool, "args": args}}
        reply = agy.guard(event, cwd, runtime=tmp_path / "runtime", worktree=worktree, instance=instance)
        return reply["decision"]

    note = str(scratch / "note.md")
    for instance in (False, True):
        assert decide("write_to_file", instance=instance, TargetFile=note, IsArtifact=True) == "deny"
        assert decide("write_to_file", instance=instance, TargetFile=note,
                      ArtifactMetadata={"kind": "fixture"}) == "deny"
    assert decide("run_command", Cwd=str(scratch), CommandLine="printf OK") == "deny"
    assert decide("write_to_file", worktree=False, TargetFile=note) == "deny"
    assert not calls


@pytest.mark.parametrize("worktree", [True, None, 0, "false"])
def test_external_paths_require_explicit_false(tmp_path, worktree):
    cwd = tmp_path / "child"
    for name, args in [("replace_file_content", {"TargetFile": "../file"}),
                       ("run_command", {"Cwd": "..", "CommandLine": "printf OK"})]:
        event = {"toolCall": {"name": name, "args": args}}
        reply = agy.guard(event, cwd, runtime=tmp_path / "runtime", worktree=worktree)
        assert reply["decision"] == "deny"
        assert "worktree: false" in reply["reason"]


def test_shared_child_keeps_path_and_hook_denials(tmp_path, monkeypatch):
    cwd = tmp_path / "child"
    cwd.mkdir()
    runtime = tmp_path / "runtime"
    monkeypatch.setenv("AGENTSTACK_HOME", str(tmp_path / "install"))
    monkeypatch.setenv("AGENTSTACK_CHILD_SANDBOX", "off")
    (cwd / "alias").symlink_to(runtime, target_is_directory=True)
    calls = []

    def hook(argv, **kw):
        calls.append(Path(argv[-1]).name)
        return SimpleNamespace(returncode=2 if calls[-1] == refused else 0)

    monkeypatch.setattr(agy.subprocess, "run", hook)

    def denied(name, *, no_worktree_hint=False, **args):
        event = {"toolCall": {"name": name, "args": args}}
        reply = agy.guard(event, cwd, runtime=runtime, worktree=False)
        assert reply["decision"] == "deny"
        assert ("worktree: false" in reply["reason"]) is no_worktree_hint

    refused = None
    for path in ("../install", "../runtime", "alias", "../repo/.git"):
        denied("replace_file_content", TargetFile=path + "/file")
        denied("run_command", Cwd=path, CommandLine="printf OK")
    for base in ("", "../repo/"):
        for path in (".agents/hooks.json", ".agents/mcp_config.json", str(agy.TOOL_REFUSAL_RULE)):
            denied("replace_file_content", TargetFile=base + path)
            if base:
                denied("replace_file_content", TargetFile=base + path.swapcase())
    assert not calls
    for refused in GUARD_CHECKS:
        denied("replace_file_content", TargetFile="../file")
        assert calls[-1] == refused
    refused = GUARD_CHECKS[0]
    denied("run_command", Cwd="..", CommandLine="printf OK")
    assert calls[-1] == refused


@pytest.mark.parametrize("folder,expected", [
    ("InStAlL", "deny"), ("RuNtImE", "deny"), ("sibling", "allow"),
])
def test_shared_child_checks_existing_external_ancestors(tmp_path, monkeypatch, folder, expected):
    install, runtime = tmp_path / "install", tmp_path / "runtime"
    cwd = install / "worktrees" / NAME
    cwd.mkdir(parents=True)
    runtime.mkdir()
    (tmp_path / "sibling").mkdir()
    monkeypatch.setenv("AGENTSTACK_HOME", str(install))
    monkeypatch.setenv("AGENTSTACK_CHILD_SANDBOX", "off")
    monkeypatch.setattr(agy.subprocess, "run", lambda *args, **kw: SimpleNamespace(returncode=0))
    # Simulate case-insensitive directory lookup on case-sensitive test hosts.
    stat = Path.stat
    aliases = {tmp_path / "InStAlL": install, tmp_path / "RuNtImE": runtime}
    monkeypatch.setattr(Path, "stat", lambda self, **kw: stat(aliases.get(self, self), **kw))
    directory = tmp_path / folder
    for name, args in [
        ("write_to_file", {"TargetFile": str(directory / "new" / "file")}),
        ("run_command", {"Cwd": str(directory), "CommandLine": "pwd"}),
    ]:
        event = {"toolCall": {"name": name, "args": args}}
        assert agy.guard(event, cwd, runtime=runtime, worktree=False)["decision"] == expected


@pytest.mark.parametrize("timed_out_hook", GUARD_CHECKS)
def test_guard_timeout_names_the_failed_check_and_stops(managed, monkeypatch, timed_out_hook):
    runtime, cwd, _ = managed
    calls = []

    def run(argv, *, timeout, **kwargs):
        name = Path(argv[1]).name
        calls.append(name)
        assert timeout == 10
        if name == timed_out_hook:
            raise subprocess.TimeoutExpired(argv, timeout)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(agy.subprocess, "run", run)
    event = {"conversationId": SID,
             "toolCall": {"name": "write_file", "args": {"Path": "notes.md"}}}
    assert agy.guard(event, cwd, runtime=runtime) == {
        "decision": "deny", "reason": f"ORRERY hook timed out ({timed_out_hook})",
    }
    assert calls == list(GUARD_CHECKS[:GUARD_CHECKS.index(timed_out_hook) + 1])
    config = json.loads((cwd / ".agents/hooks.json").read_text())
    assert config["orrery-child"]["PreToolUse"][0]["hooks"][0]["timeout"] == 35


@pytest.mark.parametrize(("name", "mode", "args"), [
    ("write_file", "Write", {"Content": "fixture", "Overwrite": False}),
    ("edit_file", "Edit", {"Target": "before", "Replacement": "after"}),
])
def test_native_file_changes_require_a_reservation(managed, monkeypatch, name, mode, args):
    runtime, cwd, _ = managed
    matcher = json.loads((cwd / ".agents/hooks.json").read_text())["orrery-child"]["PreToolUse"][0]["matcher"]
    attempts = []

    def hook(argv, **kwargs):
        if Path(argv[-1]).name == "check-file-reservation.sh":
            attempts.append(json.loads(kwargs["input"]))
            return SimpleNamespace(returncode=2)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(agy.subprocess, "run", hook)
    event = {"toolCall": {"name": name, "args": {**args, "Path": "notes.md"}}}
    assert re.fullmatch(matcher, name)
    assert agy.guard(event, cwd, runtime=runtime) == {
        "decision": "deny", "reason": "ORRERY blocked this action (check-file-reservation.sh)",
    }
    assert [(call["tool_name"], call["tool_input"]) for call in attempts] == [
        (mode, {"file_path": str(cwd / "notes.md")}),
    ]


def test_native_read_blocks_a_protected_key_file(managed, monkeypatch):
    runtime, cwd, _ = managed
    matcher = json.loads((cwd / ".agents/hooks.json").read_text())["orrery-child"]["PreToolUse"][0]["matcher"]
    fixture = cwd / "fake-key"
    fixture.write_text("synthetic data")
    monkeypatch.setenv("AGENTSTACK_LLM_KEY_FILES", json.dumps([str(fixture)]))
    event = {"toolCall": {"name": "read_file", "args": {"Path": "fake-key", "StartLine": 1, "EndLine": 1}}}
    assert re.fullmatch(matcher, "read_file")
    assert agy.guard(event, cwd, runtime=runtime) == {
        "decision": "deny", "reason": "ORRERY blocked this action (deny-llm-key-read.py)",
    }
    event["toolCall"]["args"]["Path"] = "ordinary.txt"
    assert agy.guard(event, cwd, runtime=runtime) == {"decision": "allow"}


def test_native_write_and_successful_post_share_the_checked_hook_fields(tmp_path, monkeypatch):
    calls = []

    def run(argv, **kwargs):
        calls.append((Path(argv[1]).name, json.loads(kwargs["input"])))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(agy.subprocess, "run", run)
    cwd = tmp_path.resolve()
    event = {"hookEventName": "PreToolUse", "conversationId": SID, "stepIdx": 4,
             "toolCall": {"name": "write_file", "args": {"Path": "note.txt"}}}
    assert agy.guard(event, cwd, runtime=cwd / "runtime", instance=True)["decision"] == "allow"
    assert [name for name, _ in calls] == [
        "deny-llm-key-read.py", "check-agent-registered.sh", "check-file-reservation.sh",
    ]
    admitted = calls[-1][1]
    calls.clear()
    post = {**event, "hookEventName": "PostToolUse", "error": ""}
    assert agy.guard(post, cwd, runtime=cwd / "runtime", instance=True, post=True)["decision"] == "allow"
    assert calls == [("release-file-reservation.sh", {**admitted, "error": ""})]
    calls.clear()
    agy.guard({**post, "error": "failed"}, cwd, runtime=cwd / "runtime", instance=True, post=True)
    assert calls == []


@pytest.mark.parametrize("parts,native_artifact,decision", [
    (("workspace",), True, "allow"),
    ((".git", "workspace"), False, "allow"),
    (("workspace",), False, "deny"),
])
def test_project_edit_decisions_match_the_previous_guard(tmp_path, monkeypatch, parts, native_artifact, decision):
    # Inputs and decisions recorded against aed49aa6 with successful lower hooks.
    cwd = tmp_path.resolve().joinpath(*parts)
    cwd.mkdir(parents=True)
    path = ".git/index" if decision == "deny" else "note.txt"
    raw = {"toolCall": {"name": "write_file", "args": {"Path": path,
           "ArtifactMetadata": {"kind": "fixture"} if native_artifact else None}}}
    monkeypatch.setattr(agy.subprocess, "run", lambda *args, **kw: SimpleNamespace(returncode=0))
    assert agy.guard(raw, cwd, runtime=tmp_path / "runtime")["decision"] == decision


@pytest.mark.parametrize("pre_timeout", [12, 35])
def test_user_hook_suppression_requires_both_launch_and_managed_hooks(
        managed, monkeypatch, pre_timeout):
    runtime, cwd, state = managed
    monkeypatch.setattr(agy, "_instance_active", lambda: True)
    monkeypatch.setattr(agy, "history_helper", lambda: Path(agy_history.__file__))
    hooks = cwd / ".agents/hooks.json"
    config = agy._configured_hooks(state["gemini_launch"]["python"])
    config["orrery-child"]["PreToolUse"][0]["hooks"][0]["timeout"] = pre_timeout
    child_resume._atomic_json(hooks, config)
    nonce = agy_history.prepare(runtime, cwd.parent, NAME, state["agent_id"], PROJECT, cwd, IDENTITY)
    monkeypatch.setenv("AGENTSTACK_GEMINI_LAUNCH_HOOK", "1")
    monkeypatch.setenv("AGENTSTACK_AGY_HISTORY_LAUNCH", "wrong")
    assert not agy._managed_hook_is_loaded(runtime, NAME, cwd)
    monkeypatch.setenv("AGENTSTACK_AGY_HISTORY_LAUNCH", nonce)
    assert agy._managed_hook_is_loaded(runtime, NAME, cwd)
    hooks.unlink()
    assert not agy._managed_hook_is_loaded(runtime, NAME, cwd)


def test_user_instructions_follow_the_shared_scope_and_preserve_existing_bytes(tmp_path, monkeypatch):
    install = tmp_path / "install"
    descriptor = install / "connections/local.json"
    descriptor.parent.mkdir(parents=True)
    monkeypatch.setenv("AGENTSTACK_HOME", str(install))
    monkeypatch.setenv("AGENTSTACK_PROJECT_KEY", "/work/project-a")
    config = tmp_path / "gemini/AGENTS.md"
    config.parent.mkdir()
    outside = b"User notes\r\nLeave these lines as written.\r\n"
    config.write_bytes(outside)
    config.chmod(0o600)
    # Project scope is the default, exactly like the Codex and Claude blocks.
    agy.configure_user_instructions(config, "install")
    generated = config.read_bytes()
    assert generated.startswith(outside)
    assert b"# Applicability" in generated and b"/work/project-a" in generated
    agy.configure_user_instructions(config, "install")
    assert config.read_bytes() == generated
    # A cutover to instance scope replaces the known project block.
    child_resume._atomic_json(descriptor, {"scope_mode": "instance", "expected_server_instance_id": "fixture-mail",
                                           "canonical_project_key": str(tmp_path / "project")})
    agy.configure_user_instructions(config, "install")
    instance_block = config.read_bytes()
    assert instance_block.startswith(outside)
    assert b"# Applicability" in instance_block and b"/work/project-a" not in instance_block
    agy.configure_user_instructions(config, "uninstall")
    assert config.read_bytes() == outside


@pytest.mark.parametrize(("matcher", "post"), [
    (agy.PREVIOUS_GUARD_MATCHER, False),
    (agy.GUARD_MATCHER, False),
    (agy.GUARD_MATCHER, True),
])
def test_managed_worktree_updates_only_the_previous_guard_config(
        managed, monkeypatch, matcher, post):
    _, cwd, state = managed
    path = cwd / ".agents/hooks.json"
    plan = state["gemini_launch"]
    monkeypatch.setattr(agy, "_instance_active", lambda: post)
    config = agy._configured_hooks(plan["python"], matcher=matcher)
    config["orrery-child"]["PreToolUse"][0]["hooks"][0]["timeout"] = 12
    child_resume._atomic_json(path, config)

    assert agy.validate_plan(plan) == cwd
    assert json.loads(path.read_text()) == config
    assert agy.validate_plan(plan, refresh_hooks=True) == cwd
    current = json.loads(path.read_text())
    assert current == agy._configured_hooks(plan["python"])
    assert current["orrery-child"]["PreToolUse"][0]["hooks"][0]["timeout"] == 35

    config["orrery-child"]["PreToolUse"][0]["hooks"][0]["command"] = "/bin/true"
    child_resume._atomic_json(path, config)
    with pytest.raises(ValueError, match="reservation hook is unavailable"):
        agy.validate_plan(plan, refresh_hooks=True)
    assert json.loads(path.read_text()) == config


@pytest.mark.parametrize("shared_inside", [False, True])
def test_guard_allows_reserved_edits_with_a_shared_agents_symlink(tmp_path, monkeypatch, shared_inside):
    cwd = tmp_path / "selected"
    cwd.mkdir()
    shared = (cwd if shared_inside else tmp_path) / "shared"
    shared.mkdir()
    (shared / "hooks.json").write_text("{}")
    (cwd / ".agents").symlink_to(shared, target_is_directory=True)
    checked = []

    def hook(argv, **kwargs):
        if Path(argv[-1]).name == "check-file-reservation.sh":
            checked.append(json.loads(kwargs["input"])["tool_input"]["file_path"])
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(agy.subprocess, "run", hook)
    event = {"toolCall": {"name": "write_to_file", "args": {"TargetFile": "notes.md"}}}
    runtime = tmp_path / "runtime"
    assert agy.guard(event, cwd, runtime=runtime)["decision"] == "allow"
    event["toolCall"]["args"]["TargetFile"] = ".agents/hooks.json"
    assert agy.guard(event, cwd, runtime=runtime)["decision"] == "deny"
    assert checked == [str(cwd / "notes.md")]


def test_guard_protects_installation_and_runtime_and_allows_the_managed_worktree(tmp_path, monkeypatch):
    install = tmp_path / "stack"
    runtime = tmp_path / "separate runtime"
    worktrees = install / "workspaces"
    selected_worktree = worktrees / NAME
    selected_worktree.mkdir(parents=True)
    monkeypatch.setenv("AGENTSTACK_HOME", str(install))
    monkeypatch.setenv("AGENTSTACK_WORKTREE_ROOT", str(worktrees))
    checked = []

    def hook(argv, **kwargs):
        checked.append(Path(argv[-1]).name)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(agy.subprocess, "run", hook)
    for folder in (runtime / "child-agents" / f"{NAME}.agy-config", install / "hooks"):
        edit = {"toolCall": {"name": "write_to_file", "args": {"TargetFile": str(folder / "fixture.json")}}}
        shell = {"toolCall": {"name": "run_command", "args": {"CommandLine": "pwd", "Cwd": str(folder)}}}
        assert agy.guard(edit, tmp_path, runtime=runtime)["decision"] == "deny"
        assert agy.guard(shell, tmp_path, runtime=runtime)["decision"] == "deny"
    assert not checked
    edit = {"toolCall": {"name": "write_to_file", "args": {"TargetFile": "notes.md"}}}
    assert agy.guard(edit, selected_worktree, runtime=runtime)["decision"] == "allow"
    assert checked[-1] == "check-file-reservation.sh"


@pytest.mark.parametrize("managed", [False, True], indirect=True, ids=["delegated", "standalone"])
def test_roster_status_is_bound_to_this_tmux_generation(managed, monkeypatch, capsys):
    runtime, _, state = managed
    monkeypatch.setenv("AGENTSTACK_AGY_HISTORY_LAUNCH", "fixture")
    monkeypatch.setenv("AGENTSTACK_GEMINI_TMUX_IDENTITY", IDENTITY)
    agy.status(runtime, NAME, {"agent_state": "idle", "cycle_mode": "auto", "model": {
        "id": "gemini-current", "display_name": "Gemini", "effort": "medium"},
        "email": "unrelated-fixture", "context_window": {
            "context_window_size": 1048576, "used_percentage": 14.24,
            "current_usage": {"input_tokens": 140000}, "total_input_tokens": 800000,
        }})
    assert capsys.readouterr().out.strip() == "auto · Gemini · medium"
    assert agy.read_status(runtime, NAME, IDENTITY)["activity"] == "wait"
    assert agy.read_status(runtime, NAME, IDENTITY + "0") == {}
    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    row = {"name": NAME, "program": "antigravity", "running": True}
    session = {"session_id": "$8", "created": 1000, "tmux_pid": 123}
    observed = server._agent_card_fields(row, session, {}, REGISTRATION, ())
    assert (observed["model_id"], observed["effort"], observed["act_state"]) == ("gemini-current", "medium", "wait")
    assert observed["parent_state"] == ("child" if agy.launch_parent(state) else "top")
    assert (observed["ctx_used"], observed["ctx_window"], observed["ctx_window_tokens"]) == (14, "1048576", 1048576)
    assert mobile_projection.project_agent({**row, **observed})["ctx_used"] == 14

    for changed_row, changed_session, registration in (
        (row, {**session, "created": 1001}, REGISTRATION),
        ({**row, "running": False}, session, REGISTRATION),
        ({**row, "ctx_used": 91, "ctx_window": "128K"}, session, None),
    ):
        hidden = server._agent_card_fields(changed_row, changed_session, {}, registration, ())
        assert (hidden["ctx_used"], hidden["ctx_window"], hidden["ctx_window_tokens"]) == (None, None, None)

    agy.status(runtime, NAME, {"model": {"id": "gemini-current"}})
    cleared = server._agent_card_fields(row, session, {}, REGISTRATION, ())
    assert cleared["ctx_used"] is None and cleared["ctx_window_tokens"] is None


def _agy_status_fixture(tmp_path, monkeypatch):
    runtime = (tmp_path / "runtime").resolve()
    home = (tmp_path / "home").resolve()
    workspace = (tmp_path / "work").resolve()
    workspace.mkdir()
    nonce = agy_history.prepare(runtime, home, NAME, 52, PROJECT, workspace,
                                f"{NAME}|$8|1000|123")
    helper = Path(agy.__file__).resolve().parents[1] / "dashboard" / "agy_history.py"
    monkeypatch.setattr(agy, "history_helper", lambda: helper)
    monkeypatch.setenv("AGENTSTACK_AGY_HISTORY_LAUNCH", nonce)
    monkeypatch.setenv("AGENTSTACK_GEMINI_TMUX_IDENTITY", IDENTITY)
    monkeypatch.setenv("AGENTSTACK_RUNTIME_DIR", str(runtime))
    monkeypatch.setenv("AGENT_NAME", NAME)
    return runtime, home, workspace, nonce


def test_status_uses_agy_1_5_21_fields_and_resolves_an_omitted_transcript(tmp_path, monkeypatch):
    runtime, home, workspace, nonce = _agy_status_fixture(tmp_path, monkeypatch)
    logs = home / ".gemini/antigravity-cli/brain" / SID / ".system_generated/logs"
    logs.mkdir(parents=True)
    normal = logs / "transcript.jsonl"
    full = logs / "transcript_full.jsonl"
    normal.write_text("{}\n")
    full.write_text("{}\n")
    switched = "75cea738-579c-4531-bebb-61dca40ab5a0"
    other_logs = home / ".gemini/antigravity-cli/brain" / switched / ".system_generated/logs"
    other_logs.mkdir(parents=True)
    other = other_logs / "transcript.jsonl"
    other.write_text("{}\n")
    # A hook-only conflict must not survive an authoritative top-level status.
    agy_history.record(runtime, NAME, nonce, {
        "conversationId": SID, "transcriptPath": str(normal),
        "workspacePaths": [str(workspace)]})
    agy_history.record(runtime, NAME, nonce, {
        "conversationId": switched, "transcriptPath": str(other),
        "workspacePaths": [str(workspace)]})
    session = {"session_id": "$8", "created": 1000, "tmux_pid": 123}
    assert agy_history.binding(runtime, NAME, REGISTRATION, session)["history_binding_reason_code"] == "session_conflict"

    payload = {"agent_state": "idle", "model": {"id": "gemini-current"},
               "conversation_id": SID, "workspace": {"current_dir": str(workspace)}}
    calls = []
    original = subprocess.run
    monkeypatch.setattr(agy.subprocess, "run", lambda *args, **kwargs: (
        calls.append(list(args[0])), original(*args, **kwargs))[1])
    agy.status(runtime, NAME, payload)
    state = agy.read_status(runtime, NAME, IDENTITY)
    assert (state["conversation"], state["conversation_source"]) == (SID, "status")
    bound = agy_history.binding(runtime, NAME, REGISTRATION, session)
    assert (bound["history_binding"], bound["history_session_id"], bound["transcript_path"]) == (
        "bound", SID, str(full))
    assert len(calls) == 1
    agy.status(runtime, NAME, payload)
    assert len(calls) == 1


def test_wake_requires_current_idle_callback_even_with_a_background_task(tmp_path, monkeypatch):
    runtime, _, workspace, _ = _agy_status_fixture(tmp_path, monkeypatch)
    args = SimpleNamespace(action="wake-ready", name=NAME, identity=IDENTITY)
    payload = dict(cwd=str(workspace), model={"id": "gemini-current"})
    assert agy._ready_status(runtime, args) == 1
    for state in ("working", "tool_use", "reviewing"):
        agy.status(runtime, NAME, dict(payload, agent_state=state))
        assert agy._ready_status(runtime, args) == 1
    agy.status(runtime, NAME, dict(payload, agent_state="working"))
    # No idle callback yet. Elapsed time alone cannot authorize a wake.
    os.utime(agy._status_path(runtime, NAME), (1, 1))
    assert agy._ready_status(runtime, args) == 1
    agy.status(runtime, NAME, dict(payload, agent_state="idle", tool_confirmation_pending=True))
    assert agy._ready_status(runtime, args) == 1
    agy.status(runtime, NAME, dict(payload, agent_state="idle"))
    assert agy._ready_status(runtime, args) == 0
    args.identity += "-replaced"
    assert agy._ready_status(runtime, args) == 1


def test_status_maps_tool_confirmation_pending_to_ask_and_clears(tmp_path, monkeypatch):
    runtime, _home, workspace, _nonce = _agy_status_fixture(tmp_path, monkeypatch)
    agy.status(runtime, NAME, {
        "agent_state": "tool_use",
        "tool_confirmation_pending": True,
        "model": {"id": "gemini-current"},
        "cwd": str(workspace),
    })
    pending = agy.read_status(runtime, NAME, IDENTITY)
    assert pending["activity"] == "ask"
    assert pending["tool_confirmation_pending"] is True

    agy.status(runtime, NAME, {
        "agent_state": "working",
        "model": {"id": "gemini-current"},
        "cwd": str(workspace),
    })
    resumed = agy.read_status(runtime, NAME, IDENTITY)
    assert resumed["activity"] == "work"
    assert resumed["tool_confirmation_pending"] is False


def test_status_waits_for_an_omitted_transcript_then_binds_it(tmp_path, monkeypatch):
    runtime, home, workspace, nonce = _agy_status_fixture(tmp_path, monkeypatch)
    payload = {"agent_state": "idle", "model": {"id": "gemini-current"},
               "session_id": SID, "cwd": str(workspace)}
    calls = []
    original = subprocess.run
    monkeypatch.setattr(agy.subprocess, "run", lambda *args, **kwargs: (
        calls.append(list(args[0])), original(*args, **kwargs))[1])
    agy.status(runtime, NAME, payload)
    assert agy.read_status(runtime, NAME, IDENTITY).get("conversation") is None
    assert len(calls) == 1
    full = (home / ".gemini/antigravity-cli/brain" / SID
            / ".system_generated/logs/transcript_full.jsonl")
    full.parent.mkdir(parents=True)
    full.write_text("{}\n")
    agy.status(runtime, NAME, payload)
    state = agy.read_status(runtime, NAME, IDENTITY)
    assert (state["conversation"], state["conversation_source"]) == (SID, "status")
    session = {"session_id": "$8", "created": 1000, "tmux_pid": 123}
    assert agy_history.binding(runtime, NAME, REGISTRATION, session)["transcript_path"] == str(full)
    assert len(calls) == 2
    agy.status(runtime, NAME, payload)
    assert len(calls) == 2


def test_status_recovers_with_agy_1_5_21_sibling_transcript_path(tmp_path, monkeypatch):
    runtime, home, workspace, nonce = _agy_status_fixture(tmp_path, monkeypatch)
    other = "75cea738-579c-4531-bebb-61dca40ab5a0"
    transcript = (home / ".gemini/antigravity-cli/brain" / SID
                  / ".system_generated/logs/transcript.jsonl")
    other_transcript = (home / ".gemini/antigravity-cli/brain" / other
                        / ".system_generated/logs/transcript.jsonl")
    for path in (transcript, other_transcript):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}\n")
    full = transcript.with_name("transcript_full.jsonl")
    full.write_text("{}\n")
    agy_history.record(runtime, NAME, nonce, {
        "conversationId": SID, "transcriptPath": str(transcript),
        "workspacePaths": [str(workspace)],
    })
    agy_history.record(runtime, NAME, nonce, {
        "conversationId": other, "transcriptPath": str(other_transcript),
        "workspacePaths": [str(workspace)],
    })
    session = {"session_id": "$8", "created": 1000, "tmux_pid": 123}
    assert agy_history.binding(runtime, NAME, REGISTRATION, session)["history_binding_reason_code"] == "session_conflict"

    sibling = home / ".gemini/antigravity/brain" / SID / ".system_generated/logs/transcript.jsonl"
    assert not sibling.exists()
    payload = {"agent_state": "working", "model": {"id": "gemini-current"},
               "conversation_id": SID, "transcript_path": str(sibling), "cwd": str(workspace)}
    calls = []
    original = subprocess.run
    monkeypatch.setattr(agy.subprocess, "run", lambda *args, **kwargs: (
        calls.append(list(args[0])), original(*args, **kwargs))[1])
    agy.status(runtime, NAME, payload)
    state = agy.read_status(runtime, NAME, IDENTITY)
    assert (state["conversation"], state["conversation_source"], state["conversation_transcript"]) == (
        SID, "status", str(sibling))
    bound = agy_history.binding(runtime, NAME, REGISTRATION, session)
    assert (bound["history_binding"], bound["history_session_id"], bound["transcript_path"]) == (
        "bound", SID, str(full))
    assert len(calls) == 1
    agy.status(runtime, NAME, payload)
    assert len(calls) == 1


def test_status_rebinds_after_a_top_level_conversation_switch(tmp_path, monkeypatch):
    """The statusLine moves the receipt A -> B, even before B's transcript exists."""
    runtime = (tmp_path / "runtime").resolve()
    home = (tmp_path / "home").resolve()
    workspace = (tmp_path / "work").resolve()
    workspace.mkdir()
    switched = "75cea738-579c-4531-bebb-61dca40ab5a0"
    nonce = agy_history.prepare(runtime, home, NAME, 52, PROJECT, workspace,
                                f"{NAME}|$8|1000|123")
    helper = Path(agy.__file__).resolve().parents[1] / "dashboard" / "agy_history.py"
    monkeypatch.setattr(agy, "history_helper", lambda: helper)
    monkeypatch.setenv("AGENTSTACK_AGY_HISTORY_LAUNCH", nonce)
    monkeypatch.setenv("AGENTSTACK_GEMINI_TMUX_IDENTITY", IDENTITY)
    monkeypatch.setenv("AGENTSTACK_RUNTIME_DIR", str(runtime))
    monkeypatch.setenv("AGENT_NAME", NAME)

    def transcript(sid):
        return (home / ".gemini/antigravity-cli/brain" / sid
                / ".system_generated/logs/transcript.jsonl")

    def payload(sid, *, create):
        path = transcript(sid)
        if create:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("{}\n")
        return {"agent_state": "idle", "model": {"id": "gemini-current"},
                "conversation_id": sid, "transcript_path": str(path), "cwd": str(workspace)}

    session = {"session_id": "$8", "created": 1000, "tmux_pid": 123}
    agy.status(runtime, NAME, payload(SID, create=True))
    state = agy.read_status(runtime, NAME, IDENTITY)
    assert (state["conversation"], state["conversation_source"]) == (SID, "status")
    assert agy_history.binding(runtime, NAME, REGISTRATION, session)["history_session_id"] == SID

    full = transcript(SID).with_name("transcript_full.jsonl")
    full.write_text("{}\n")
    agy.status(runtime, NAME, {**payload(SID, create=False), "transcript_path": str(full)})
    assert agy_history.binding(runtime, NAME, REGISTRATION, session)["transcript_path"] == str(full)

    # B paints before its transcript exists: A must stay cached so the next
    # paint retries instead of believing B is already bound.
    agy.status(runtime, NAME, payload(switched, create=False))
    assert agy.read_status(runtime, NAME, IDENTITY)["conversation"] == SID

    transcript(switched).parent.mkdir(parents=True, exist_ok=True)
    transcript(switched).write_text("{}\n")
    wrong = payload(switched, create=False)
    wrong["cwd"] = str(tmp_path / "not-the-workspace")
    agy.status(runtime, NAME, wrong)
    assert agy.read_status(runtime, NAME, IDENTITY)["conversation"] == SID
    agy.status(runtime, NAME, payload(switched, create=False))
    state = agy.read_status(runtime, NAME, IDENTITY)
    assert (state["conversation"], state["conversation_source"]) == (switched, "status")
    assert agy_history.binding(runtime, NAME, REGISTRATION, session)["history_session_id"] == switched

    agy.status(runtime, NAME, payload(SID, create=False))
    assert agy.read_status(runtime, NAME, IDENTITY)["conversation"] == SID
    assert agy_history.binding(runtime, NAME, REGISTRATION, session)["history_session_id"] == SID


@pytest.mark.parametrize(("size", "usage", "used", "expected"), [
    (0, {}, 50, {}),
    (1048576, None, 0, {"ctx_window_tokens": 1048576}),
    (1048576, {}, True, {"ctx_window_tokens": 1048576}),
    (1048576, {}, float("nan"), {"ctx_window_tokens": 1048576}),
    (1048576, {}, 101, {"ctx_window_tokens": 1048576}),
    (1048576, {}, 0, {"ctx_window_tokens": 1048576, "ctx_used": 0}),
    (1048576, {}, 100, {"ctx_window_tokens": 1048576, "ctx_used": 100}),
])
def test_status_context_uses_observed_numbers(size, usage, used, expected):
    assert agy._status_context({
        "context_window_size": size, "current_usage": usage, "used_percentage": used,
    }) == expected


@pytest.mark.parametrize(("selection", "computer", "browser"), [
    (["browser-mode:off"], "off", False),
    (["screen:read", "browser-mode:temporary"], "view", True),
    (["screen:operate", "browser-mode:personal"], "control", True),
    (["screen:operate"], "control", None),
    (None, None, None),
])
def test_antigravity_card_uses_saved_tool_selection(selection, computer, browser, monkeypatch):
    monkeypatch.setattr(agy.child_tools.sys, "platform", "darwin")
    plan = {} if selection is None else {"tools": selection}
    monkeypatch.setattr(server, "_card_child_state", lambda *_: {"gemini_launch": plan})
    row = {"name": NAME, "program": "antigravity", "running": True}
    fields = server._agent_card_fields(row, {}, {}, REGISTRATION, ())
    assert (fields["computer_use"], fields["browser_use"]) == (computer, browser)
    assert ("computer_use_reason" in fields) == (computer is None)
    assert ("browser_use_reason" in fields) == (browser is None)


@pytest.mark.parametrize("platform", ["darwin", "linux"])
@pytest.mark.parametrize("browser_mode", ["off", "temporary", "personal"])
def test_delegated_first_task_names_the_configured_mcp_tools(managed, monkeypatch, tmp_path, platform, browser_mode):
    runtime, cwd, state = managed
    state["gemini_launch"]["tools"] = [f"browser-mode:{browser_mode}"]
    child_resume._atomic_json(child_resume._paths(runtime, NAME)[0], state)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(agy.child_tools, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(agy.child_tools, "running_in_wsl", lambda: platform == "linux")
    monkeypatch.setattr(agy.child_tools, "_browser_mcp", lambda mode: (
        "chrome-devtools", {"command": "/fixture/npx", "args": ["-y", "chrome-devtools-mcp@latest", mode]}))
    monkeypatch.setenv("AGENTSTACK_PROJECT_KEY", PROJECT)
    monkeypatch.setenv("TMUX_PANE", "%4")
    monkeypatch.chdir(cwd)
    monkeypatch.setattr(agy.subprocess, "check_output",
                        lambda argv, **_: IDENTITY if argv[0] == "tmux" else "history-fixture")
    launches = []

    def launch(argv, *, env, **_):
        if argv[0] == "/bin/bash":
            return SimpleNamespace(returncode=0)
        assert env["PARENT_AGENT"] == "FixtureParent"
        config = json.loads((cwd / ".agents/mcp_config.json").read_text())
        assert ("chrome-devtools" in config["mcpServers"]) == (browser_mode != "off")
        assert config["mcpServers"]["orrery-mail"] == agy._eager_tools(agy._mail_server(), agy.MAIL_TOOLS)
        rules = json.loads(argv[argv.index("--settings") + 1])["permissions"]["allow"]
        assert "mcp(orrery-mail/send_message)" in rules
        assert ("mcp(chrome-devtools/list_pages)" in rules) == (browser_mode != "off")
        if browser_mode != "off":
            assert config["mcpServers"]["chrome-devtools"]["tools"]["list_pages"] == {"eager": True}
        launches.append(argv[-2:])
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(agy.subprocess, "run", launch)
    monkeypatch.setattr(agy, "_run_first_task", lambda argv, *, env, **kwargs: launch(argv, env=env).returncode)
    task = tmp_path / "handoff"
    original = "検証" * 10000 + "Canonical task:\nReport the result.\n"
    child_resume._atomic_json(task, {"message": {"content": original}})
    assert agy.run(runtime, NAME, task_file=task) == 0
    [(flag, prompt)] = launches
    assert flag == "-i" and prompt.endswith("\n\n" + original)
    assert "`orrery-mail` MCP tool `send_message`" in prompt
    assert "call_mcp_tool" not in prompt
    assert 'arguments {"to": ["FixtureParent"], "subject": "<subject>", "body_md": "<message>"}' in prompt
    assert ("`chrome-devtools` MCP tools" in prompt) == (browser_mode != "off")
    assert ("`new_page`" in prompt) == (browser_mode != "off")


def test_mcp_menu_spacing_and_case_still_require_a_verified_server_and_exit():
    footer = "Keyboard: ↑↓ navigate  Enter actions  ESC exit"
    rows = {"MCP  servers", "✓ orrery-mail  tools: send_message", "◌ pending", footer}
    assert agy._ready_mcp_servers(rows) == {"orrery-mail"}
    assert not agy._mcp_menu(rows - {footer})
    assert not agy._mcp_menu(rows - {"MCP  servers"})
    assert not agy._mcp_menu(rows - {footer} | {"Keyboard: ↑↓ navigate Enter exit"})
    assert not agy._mcp_menu(rows - {footer} | {footer.replace("ESC", "desc")})


@pytest.mark.parametrize(("browser_ready", "acknowledged"), [(True, True), (True, False), (False, False)])
@pytest.mark.parametrize("startup_screen", [
    "? for shortcuts  Gemini 3.8 Flash · low",
    "> Auto mode: edits & safe commands auto-approved (shift+tab to cycle)\nauto · Gemini 3.8 Flash · low",
])
def test_first_task_waits_for_same_panes_mcp_tools(monkeypatch, tmp_path, browser_ready, acknowledged, startup_screen):
    menu, task = tmp_path / "menu", tmp_path / "task"
    receipt = tmp_path / "acknowledged"
    browser_row = "✓ chrome-devtools  Tools: new_page"
    ready_menu = ["MCP Servers", "✓ orrery-mail  Tools: send_message",
                  "Keyboard: ↑/↓ Navigate  enter Actions  esc Exit"]
    states = iter([
        startup_screen,
        "\n".join(ready_menu + ["◌ chrome-devtools"]),
        "\n".join(ready_menu + ([browser_row] if browser_ready else [])),
        "working",
    ])
    pane = "%4"
    actions = []
    now = 0

    def count_sleep(seconds):
        nonlocal now
        now += seconds

    def tmux(argv, **kwargs):
        operation = argv[1] if argv[0] == "tmux" else argv[2]
        if operation == "display-message":
            assert argv[-2] == pane
            return SimpleNamespace(returncode=0, stdout=IDENTITY)
        if operation == "capture-pane":
            return SimpleNamespace(returncode=0, stdout=next(states, "\n".join(ready_menu)))
        actions.append((operation, argv[-1]))
        if operation == "submit-input" and argv[-1] == str(task):
            # Only the incomplete browser row costs a poll. Both successful
            # menu transitions should be inspected immediately.
            assert now == pytest.approx(0.15)
            if acknowledged:
                receipt.touch()
            return SimpleNamespace(returncode=4 if startup_screen.startswith(">") else 0,
                                   stderr="enter_not_confirmed\n")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(agy.time, "monotonic", lambda: now)
    monkeypatch.setattr(agy.time, "sleep", count_sleep)
    monkeypatch.setattr(agy.subprocess, "run", tmux)
    process = SimpleNamespace(poll=lambda: None)
    positional = (process, pane, IDENTITY, task, menu, receipt, {"orrery-mail", "chrome-devtools"}, 1)
    if browser_ready:
        if acknowledged:
            agy._deliver_first_task(*positional)
        else:
            with pytest.raises(ValueError, match="did not acknowledge its first task"):
                agy._deliver_first_task(*positional)
        assert actions == [("submit-input", str(menu)), ("send-keys", "Escape"), ("submit-input", str(task))]
    else:
        with pytest.raises(ValueError, match="MCP tools did not become ready"):
            agy._deliver_first_task(*positional)
        assert actions == [("submit-input", str(menu))]


@pytest.mark.parametrize(("acknowledged", "stop", "during"), [
    (True, "exit", "capture"),
    (True, "deadline", "capture"),
    (True, "exit", "sleep"),
    (False, "exit", "capture"),
    (False, "deadline", "capture"),
])
def test_first_task_rechecks_receipt_after_confirming_loop_stops(
        monkeypatch, tmp_path, acknowledged, stop, during):
    menu, task = tmp_path / "menu", tmp_path / "task"
    receipt = tmp_path / "acknowledged"
    pane = "%4"
    deadline = 10.0
    now = 0.0
    exited = False
    submitted = False
    confirm_captured = False
    ready_menu = "\n".join([
        "MCP Servers",
        "✓ orrery-mail  Tools: send_message",
        "Keyboard: ↑/↓ Navigate  enter Actions  esc Exit",
    ])
    states = iter(["? for shortcuts  Gemini Fixture · low", ready_menu, "ready"])

    def trigger_stop():
        nonlocal exited, now
        if acknowledged:
            receipt.touch()
        if stop == "exit":
            exited = True
        else:
            now = deadline

    def fake_sleep(seconds):
        nonlocal now
        now += seconds
        if during == "sleep" and confirm_captured:
            trigger_stop()

    def tmux(argv, **kwargs):
        nonlocal submitted, confirm_captured
        operation = argv[1] if argv[0] == "tmux" else argv[2]
        if operation == "display-message":
            return SimpleNamespace(returncode=0, stdout=IDENTITY)
        if operation == "capture-pane":
            if submitted:
                confirm_captured = True
                if during == "capture":
                    trigger_stop()
                return SimpleNamespace(returncode=0, stdout="working")
            return SimpleNamespace(returncode=0, stdout=next(states))
        if operation == "submit-input" and argv[-1] == str(task):
            submitted = True
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(agy.time, "monotonic", lambda: now)
    monkeypatch.setattr(agy.time, "sleep", fake_sleep)
    monkeypatch.setattr(agy.subprocess, "run", tmux)
    process = SimpleNamespace(poll=lambda: 0 if exited else None)
    args = (process, pane, IDENTITY, task, menu, receipt, {"orrery-mail"}, deadline)
    if acknowledged:
        agy._deliver_first_task(*args)
    else:
        with pytest.raises(ValueError) as caught:
            agy._deliver_first_task(*args)
        assert str(caught.value) == (
            "Antigravity did not acknowledge its first task in PreInvocation. input=accepted")
    assert confirm_captured


@pytest.mark.parametrize("screen,expected", [
    ("private draft", "last_menu_mail=unseen"),
    ("MCP Servers\n◌ orrery-mail  private draft\nKeyboard: ↑/↓ Navigate  esc Exit",
     "last_menu_mail=listed_without_ready_tools"),
    ("MCP Servers\nKeyboard: ↑/↓ Navigate  esc Exit", "last_menu_mail=missing"),
])
def test_mcp_failure_distinguishes_menu_from_tools(monkeypatch, tmp_path, screen, expected):
    clock = [0.]
    def run(argv, **kwargs):
        return SimpleNamespace(returncode=0, stdout=IDENTITY if "display-message" in argv else screen)
    monkeypatch.setattr(agy.subprocess, "run", run)
    monkeypatch.setattr(agy.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(agy.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    with pytest.raises(ValueError, match="MCP tools did not become ready") as caught:
        agy._deliver_first_task(SimpleNamespace(poll=lambda: None), "%4", IDENTITY,
                                tmp_path / "task", tmp_path / "menu", None, {"orrery-mail"}, 1)
    message = str(caught.value)
    assert expected in message and "stop=deadline" in message
    assert "private draft" not in message


def test_first_task_allows_slow_mcp_initialization(monkeypatch, tmp_path):
    clock = [0.0]
    actions = []
    menu_open = False
    process = SimpleNamespace(poll=lambda: None)

    def tmux(argv, **kwargs):
        nonlocal menu_open
        args = argv[1:] if argv[0] == "tmux" else argv[2:]
        match args[0]:
            case "display-message":
                return SimpleNamespace(returncode=0, stdout=IDENTITY)
            case "capture-pane":
                if not menu_open:
                    return SimpleNamespace(returncode=0, stdout="restored editor")
                chrome = ("✓ chrome-devtools  Tools: new_page" if clock[0] >= 30
                          else "⣻ chrome-devtools  initializing...")
                return SimpleNamespace(returncode=0, stdout="\n".join([
                    "MCP Servers", chrome, "✓ orrery-mail  Tools: send_message",
                    "✓ orrery-screen  Tools: list_windows",
                    "Keyboard: ↑/↓ Navigate  enter Actions  esc Exit",
                ]))
            case "send-keys":
                actions.append(args[-1])
                menu_open = False
            case "submit-input":
                text = Path(args[2]).read_text()
                actions.append(text)
                if text == "/mcp":
                    menu_open = True
                else:
                    assert clock[0] >= 30 and not menu_open
                    Path(args[2]).with_name("acknowledged").touch()
            case _:
                pytest.fail(f"Unexpected tmux command {args[0]}")
        return SimpleNamespace(returncode=0)

    def sleep(seconds):
        clock[0] += seconds

    def popen(*args, **kwargs):
        assert agy._startup_state(tmp_path, NAME, IDENTITY)["first_task"] is True
        return process

    monkeypatch.setattr(agy.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(agy.time, "sleep", sleep)
    monkeypatch.setattr(agy.subprocess, "Popen", popen)
    monkeypatch.setattr(agy.subprocess, "run", tmux)
    monkeypatch.setattr(agy, "_wait_for_agy", lambda *args: 0)
    assert agy._run_first_task(
        ["agy", "-i", "first task"], env={"TMUX_PANE": "%4"}, runtime=tmp_path,
        name=NAME, identity=IDENTITY, servers={"orrery-mail", "orrery-screen", "chrome-devtools"}) == 0
    assert actions[:2] == ["/mcp", "Escape"]
    assert len(actions) == 3 and actions[2].startswith("Begin the ORRERY task ")
    assert not agy._startup_path(tmp_path, NAME).exists()


@pytest.mark.parametrize(("probe", "identity", "expected"), [
    ("ready", IDENTITY, 3),
    ("ready", IDENTITY + "-old", 1),
    ("wake-ready", IDENTITY, 1),
])
def test_ready_reports_first_task_phase_only_for_the_current_spawn(managed, monkeypatch, probe, identity, expected):
    runtime, _, _ = managed
    child_resume._atomic_json(agy._startup_path(runtime, NAME), {"tmux": IDENTITY, "first_task": True})
    monkeypatch.setenv("AGENTSTACK_RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(sys, "argv", ["gemini_interactive.py", probe, NAME, identity])
    assert agy.main() == expected


@pytest.mark.parametrize(("then", "expected", "looks"), [
    ({"ready": True, "error": ""}, 0, 3), ({"error": "fixture error"}, 2, 3), ({"first_task": True}, 3, 11)])
def test_ready_keeps_looking_until_the_answer_changes(managed, monkeypatch, then, expected, looks):
    runtime, _, _ = managed
    path, clock, seen = agy._startup_path(runtime, NAME), [0.0], []
    child_resume._atomic_json(path, {"tmux": IDENTITY})
    child_resume._atomic_json(agy._status_path(runtime, NAME), {"tmux": IDENTITY, "activity": "wait"})
    look = agy._ready_status
    monkeypatch.setattr(agy, "_ready_status", lambda *args: seen.append(1) or look(*args))

    def sleep(seconds):
        clock[0] += seconds
        if len(seen) == 2:
            child_resume._atomic_json(path, {"tmux": IDENTITY, **then})
    monkeypatch.setattr(agy.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(agy.time, "sleep", sleep)
    monkeypatch.setenv("AGENTSTACK_RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(sys, "argv", ["gemini_interactive.py", "ready", NAME, IDENTITY, "--wait", "0.95"])
    assert agy.main() == expected
    assert len(seen) == looks


def test_the_status_command_ends_the_wait_of_the_ready_command(managed):
    """Both as the launcher and Antigravity run them: separate processes of the installed script."""
    runtime, cwd, _ = managed
    script = [sys.executable, agy.__file__]
    env = {"PATH": os.environ["PATH"], "HOME": str(cwd.parent), "AGENTSTACK_RUNTIME_DIR": str(runtime), "AGENT_NAME": NAME,
           "AGENTSTACK_AGY_HISTORY_LAUNCH": "fixture-launch", "AGENTSTACK_GEMINI_TMUX_IDENTITY": IDENTITY}
    ready = subprocess.Popen([*script, "ready", NAME, IDENTITY, "--wait", "20"], env=env, stdout=subprocess.PIPE, text=True)
    try:
        written = subprocess.run([*script, "status"], env=env, input=json.dumps({"agent_state": "idle"}),
                                 capture_output=True, text=True, timeout=20)
        assert written.returncode == 0, written.stderr
        assert ready.communicate(timeout=20)[0] == "" and ready.returncode == 0
    finally:
        ready.kill()
        ready.wait()


def test_startup_marker_applies_only_to_current_launch(managed):
    runtime, _, _ = managed
    startup = agy._startup_path(runtime, NAME)
    child_resume._atomic_json(startup, {"tmux": IDENTITY, "error": "fixture error"})
    assert agy._startup_state(runtime, NAME, IDENTITY)["error"] == "fixture error"
    assert agy._startup_state(runtime, NAME, IDENTITY + "-old") == {}


@pytest.mark.parametrize("server_name", ["orrery-screen", "chrome-devtools"])
def test_resumed_cli_waits_for_its_managed_servers_without_submitting_a_task(
        tmp_path, monkeypatch, server_name):
    menu = tmp_path / "menu"
    menu.write_text("/mcp")
    footer = "Keyboard: ↑/↓ Navigate  enter Actions  esc Exit"
    rows = iter(["restored editor", f"MCP Servers\n◌ {server_name}\n{footer}",
                 f"MCP Servers\n✓ orrery-mail Tools: send_message\n✓ {server_name} Tools: test\n{footer}",
                 "restored editor"])
    actions = []

    def tmux(argv, **kwargs):
        match argv[1] if argv[0] == "tmux" else argv[2]:
            case "display-message":
                return SimpleNamespace(returncode=0, stdout=IDENTITY)
            case "capture-pane":
                return SimpleNamespace(returncode=0, stdout=next(rows))
            case _:
                actions.append(argv[2:])
                return SimpleNamespace(returncode=0)

    monkeypatch.setattr(agy.subprocess, "run", tmux)
    monkeypatch.setattr(agy.time, "sleep", lambda _: None)
    agy._deliver_first_task(SimpleNamespace(poll=lambda: None), "%4", IDENTITY, None, menu, None,
                            {"orrery-mail", server_name}, agy.time.monotonic() + 1)
    assert actions == [
        ["submit-input", "%4", str(menu), "--prepare-agy-mcp"],
        ["send-keys", "-t", "%4", "Escape"],
    ]


@pytest.mark.parametrize('failure', [None, 'readiness', 'timeout', 'launch', 'clear'])
def test_managed_resume_clears_mcp_preparation_before_wait(tmp_path, monkeypatch, failure):
    pane = '%4'
    argv = ['agy', '--resume', SID]
    env = {'TMUX_PANE': pane, 'AGENTSTACK_AGY_HISTORY_LAUNCH': 'fixture-launch'}
    startup = agy._startup_path(tmp_path, NAME)
    events = []

    def tmux(args, *, check, timeout):
        assert check and timeout == 5
        if args == ['tmux', 'set-option', '-p', '-t', pane, agy.MCP_PREPARING, '1']:
            events.append('set')
        else:
            assert args == ['tmux', 'set-option', '-pu', '-t', pane, agy.MCP_PREPARING]
            events.append('clear')
            if failure == 'clear':
                raise subprocess.CalledProcessError(1, args)

    def launch(args, **kwargs):
        assert args == argv and kwargs == {'env': env}
        events.append('launch')
        if failure == 'launch':
            raise OSError('fixture executable unavailable')
        return SimpleNamespace(wait=wait)

    def deliver(process, target, identity, task, menu, receipt, servers, deadline):
        assert target == pane and identity == IDENTITY and menu.read_text() == '/mcp'
        assert task is receipt is None
        events.append('check')
        if failure == 'readiness':
            raise ValueError('fixture MCP check failed')
        if failure == 'timeout':
            raise subprocess.TimeoutExpired(['tmux'], 0.1)

    def confirm(*_args):
        events.append('confirm')

    def wait():
        assert events[-1] == 'clear'
        state = json.loads(startup.read_text())
        if failure is None:
            assert state['ready'] is True
        else:
            assert 'error' in state and 'ready' not in state
        events.append('wait')
        return 7

    monkeypatch.setattr(agy.subprocess, 'run', tmux)
    monkeypatch.setattr(agy.subprocess, 'Popen', launch)
    monkeypatch.setattr(agy, '_deliver_first_task', deliver)
    monkeypatch.setattr(agy, '_history', lambda: {'confirm_resume': confirm})
    kwargs = dict(env=env, runtime=tmp_path, name=NAME, identity=IDENTITY,
                  servers={'fixture-server'}, previous_history=None)

    if failure == 'launch':
        with pytest.raises(OSError, match='fixture executable unavailable'):
            agy._run_managed_resume(argv, **kwargs)
        assert events == ['set', 'launch', 'clear']
    else:
        assert agy._run_managed_resume(argv, **kwargs) == 7
        preparation = ['confirm'] if failure in (None, 'clear') else []
        assert events == ['set', 'launch', 'check', *preparation, 'clear', 'wait']
    assert not startup.exists()


def test_standalone_runs_and_rebuilds_configuration_without_touching_selected_folder(tmp_path, monkeypatch):
    cwd = tmp_path / "vault"
    own_hooks = cwd / ".agents" / "hooks.json"
    own_hooks.parent.mkdir(parents=True)
    own_hooks.write_text('{"existing":{}}')
    runtime = tmp_path / "runtime"
    source = tmp_path / "temporary-token"
    source.write_text("fixture-credential")
    source.chmod(0o600)
    child_resume._atomic_json(Path(str(source) + ".binding.json"), REGISTRATION)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("AGENTSTACK_PROJECT_KEY", PROJECT)
    monkeypatch.setenv("PARENT_AGENT", "Unrelated")
    monkeypatch.setenv("AGENTSTACK_PROXY_PARENT_AGENT", "Unrelated")
    monkeypatch.setenv("TMUX_PANE", "%4")
    monkeypatch.setenv("TMUX", f"{tmp_path}/fixture.sock,123,0")
    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    monkeypatch.chdir(cwd)
    agy.prepare(runtime, NAME, PROJECT, "", source=source, cwd=cwd,
                binary=sys.executable, model="gemini-fixture", effort="high", standalone=True)
    state_path = runtime / "child-agents" / f"{NAME}.json"
    state = child_resume._load_state(state_path)
    assert agy.launch_parent(state) == "" and "parent_agent" not in state
    assert state["gemini_launch"]["cwd"] == str(cwd.resolve())
    card = server._agent_card_fields({"name": NAME, "program": "antigravity"}, {}, {}, REGISTRATION, ())
    assert card["parent_state"] == "top" and card["parent_agent"] is None
    assert own_hooks.read_text() == '{"existing":{}}'

    def check_output(argv, **_kwargs):
        if argv[0] == "tmux":
            return f"{IDENTITY}\t%4|1234"
        assert argv[-3:] == ["prepare", "52", IDENTITY]
        return "fixture-nonce"

    launches = []

    def launch(argv, *, env, **_kwargs):
        if argv[0] in ("/bin/bash", "tmux"):
            return SimpleNamespace(returncode=0)
        added = Path(argv[argv.index("--add-dir") + 1])
        assert added.parent == state_path.parent and added != cwd
        assert "PARENT_AGENT" not in env and "AGENTSTACK_PROXY_PARENT_AGENT" not in env
        assert env["AGENTSTACK_AGY_HISTORY_LAUNCH"] == "fixture-nonce"
        assert env["AGENTSTACK_GEMINI_TMUX_PANE_OWNER"] == "%4|1234"
        assert env["AGENTSTACK_GEMINI_DECODE_MODE"] == "managed"
        assert Path.cwd() == cwd.resolve()
        settings = json.loads(argv[argv.index("--settings") + 1])
        assert settings["trustedWorkspaces"] == [str(cwd.resolve()), str(added)]
        assert settings["permissions"]["allow"] == [f"mcp(orrery-mail/{tool})" for tool in agy.PARENTLESS_MAIL_APPROVED_TOOLS]
        assert settings["queuedMessages"] == "queue" and settings["editorMode"] == "default"
        ready = Path(env["AGENTSTACK_GEMINI_STEER_READY"])
        assert ready.parent.parent == runtime and ready.parent.is_dir() and not ready.exists()
        config = json.loads((added / ".agents" / "mcp_config.json").read_text())
        assert set(config["mcpServers"]) == {"orrery-mail"}
        hooks = json.loads((added / ".agents" / "hooks.json").read_text())
        assert any("PreToolUse" in hook for hook in hooks.values())
        assert any("SessionStart" in hook for hook in hooks.values())
        assert sorted(path.name for path in added.rglob("*.json")) == ["hooks.json", "mcp_config.json"]
        assert "fixture-credential" not in str(hooks) + str(config)
        launches.append(argv[-2:])
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(agy.subprocess, "check_output", check_output)
    monkeypatch.setattr(agy.subprocess, "run", launch)
    monkeypatch.setattr(agy, "_run_first_task", lambda argv, *, env, **kwargs: launch(argv, env=env).returncode)
    history = {**agy._history(), "binding": lambda *_: {"history_session_id": SID}}
    monkeypatch.setattr(agy, "_history", lambda: history)
    monkeypatch.setattr(agy, "_run_managed_resume", lambda argv, *, env, **kw: launch(argv, env=env).returncode)
    task = tmp_path / "handoff"
    child_resume._atomic_json(task, {"message": {"content": "One initial task."}})
    assert agy.run(runtime, NAME, task_file=task) == 0
    assert not task.exists()
    assert not state_path.with_suffix(".agy-config").exists()
    assert not list(runtime.glob("agy-steer-*"))

    child_resume.mark_retired(runtime, NAME, retention_days=30)
    child_resume.begin_resume(runtime, NAME, agent_id=52, project_key=PROJECT, program="antigravity")
    assert agy.run(runtime, NAME, conversation=SID) == 0
    assert len(launches) == 2
    assert launches[0][0] == "-i" and launches[0][1].endswith("\n\nOne initial task.")
    assert '"to": ["<recipient agent name>"]' in launches[0][1]
    assert "ServerName: chrome-devtools" not in launches[0][1]
    assert launches[1] == ["--conversation", SID]
    assert not state_path.with_suffix(".agy-config").exists()
    assert sorted(path.relative_to(cwd).as_posix() for path in cwd.rglob("*")) == [
        ".agents", ".agents/hooks.json"]


@pytest.mark.parametrize(("lowered", "expected"), [("view", screen_state.VIEW_TOOLS), ("off", ())])
def test_standalone_resume_rotates_the_screen_binding_and_keeps_a_lower_operator_mode(
        tmp_path, monkeypatch, lowered, expected):
    cwd = (tmp_path / "workspace").resolve()
    cwd.mkdir()
    runtime = tmp_path / "runtime"
    source = tmp_path / "owner.token"
    source.write_text("fixture-credential")
    source.chmod(0o600)
    child_resume._atomic_json(Path(str(source) + ".binding.json"), REGISTRATION)
    monkeypatch.chdir(cwd)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(agy.child_tools, "sys", SimpleNamespace(platform="darwin"))
    # The dashboard loads its own copy of hooks/child_tools.py; use the patched
    # module so this Linux test exercises the macOS selection it describes.
    monkeypatch.setattr(server, "_child_tools_module", lambda: agy.child_tools)
    monkeypatch.setattr(agy.child_tools, "_screen_state", lambda: vars(screen_state))
    monkeypatch.setattr(screen_state, "_python", lambda *args, **kwargs: sys.executable)
    monkeypatch.setenv("AGENTSTACK_PROJECT_KEY", PROJECT)
    monkeypatch.setenv("AGENTSTACK_PORT", "+53162")
    monkeypatch.setenv("TMUX_PANE", "%4")
    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    agy.prepare(runtime, NAME, PROJECT, "",
                source=source, cwd=cwd, binary=sys.executable, model="gemini-fixture",
                effort="high", standalone=True, tools=["screen:operate"])
    monkeypatch.setattr(agy.subprocess, "check_output",
                        lambda argv, **_: IDENTITY if argv[0] == "tmux" else "history-fixture")
    launches = []

    def launch(argv, **_):
        if argv[0] == "/bin/bash":
            return SimpleNamespace(returncode=0)
        config_dir = Path(argv[argv.index("--add-dir") + 1])
        config = json.loads((config_dir / ".agents/mcp_config.json").read_text())
        bind_path = Path(config["mcpServers"]["orrery-screen"]["env"]["AGENTSTACK_SCREEN_BINDING_FILE"])
        assert config["mcpServers"]["orrery-mail"]["tools"]["send_message"] == {"eager": True}
        settings = json.loads(argv[argv.index("--settings") + 1])
        rules = [rule for rule in settings["permissions"]["allow"] if rule.startswith("mcp(orrery-screen/")]
        eager = config["mcpServers"]["orrery-screen"].get("tools", {})
        assert set(eager) == {rule.split("/")[1][:-1] for rule in rules}
        assert all(tool == {"eager": True} for tool in eager.values())
        launches.append((bind_path, json.loads(bind_path.read_text())["origin"], rules))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(agy.subprocess, "run", launch)
    monkeypatch.setattr(agy, "_run_first_task", lambda argv, **kwargs: launch(argv).returncode)
    history = {**agy._history(), "binding": lambda *_: {"history_session_id": SID}}
    monkeypatch.setattr(agy, "_history", lambda: history)
    monkeypatch.setattr(agy, "_run_managed_resume", lambda argv, **kw: launch(argv).returncode)
    task = tmp_path / "handoff"
    child_resume._atomic_json(task, {"message": {"content": "Fixture task"}})
    assert agy.run(runtime, NAME, task_file=task) == 0
    store = screen_state.Store(runtime)
    [initial] = store.list()
    target = {key: initial[key] for key in screen_state.TARGET}
    assert initial["computer_use"] == "control"
    assert launches[0][1:] == ("http://127.0.0.1:53162",
                               [f"mcp(orrery-screen/{tool})" for tool in screen_state.TOOLS])

    store.change(target, lowered)
    row = {"name": NAME, "program": "antigravity", "running": True}
    session = {"session_id": "$8", "created": 1000, "tmux_pid": 123}
    live = server._card_screen_launches()[NAME]
    card = server._agent_card_fields(row, session, {}, REGISTRATION, (), screen_launch=live)
    assert (card["computer_use"], card["computer_use_source"]) == (lowered, "relay")
    stale = server._agent_card_fields(row, {**session, "created": 2000}, {}, REGISTRATION, (), screen_launch=live)
    assert (stale["computer_use"], stale["computer_use_source"]) == ("control", "launch")

    child_resume.mark_retired(runtime, NAME, retention_days=30)
    child_resume.begin_resume(runtime, NAME, agent_id=52, project_key=PROJECT, program="antigravity")
    monkeypatch.setenv("AGENTSTACK_PORT", "53163")
    assert agy.run(runtime, NAME, conversation=SID) == 0
    [resumed] = store.list()
    assert resumed["computer_use"] == lowered
    assert resumed["generation"] != initial["generation"]
    assert not launches[0][0].exists()
    assert launches[1][1:] == ("http://127.0.0.1:53163", [f"mcp(orrery-screen/{tool})" for tool in expected])


@pytest.mark.parametrize("policy", ["disabled", "filtered", "legacy"])
def test_delegated_resume_preserves_the_workspace_mcp_and_adds_no_screen_grants(managed, monkeypatch, policy):
    runtime, cwd, state = managed
    state_path = child_resume._paths(runtime, NAME)[0]
    plan = state["gemini_launch"]
    generation = "a" * 32
    if policy == "legacy":
        plan.pop("tools")
    else:
        plan.update(tools=["screen:operate"], screen_generation=generation)
    child_resume._atomic_json(state_path, state)
    monkeypatch.setattr(screen_state, "_python", lambda *args, **kwargs: sys.executable)
    launch_mode = "view" if policy == "legacy" else "control"
    screen, _ = screen_state.launch_definition(runtime, PROJECT, NAME, generation, launch_mode,
                                               origin="http://127.0.0.1:53162")
    if policy == "disabled":
        screen["disabled"] = True
    if policy == "filtered":
        screen.update(enabledTools=["list_windows"], disabledTools=["click"])
    mcp = cwd / ".agents/mcp_config.json"
    child_resume._atomic_json(mcp, {"mcpServers": {
        "orrery-mail": {"command": str(agy._home() / "bin/agentstack-gemini-mcp"), "args": []},
        "orrery-screen": screen,
        "chrome-devtools": {"command": "npx", "args": ["-y", "chrome-devtools-mcp@latest", "--isolated"]},
        "fixture-extra": {"command": "/fixture/extra"},
    }})
    before, inode = mcp.read_bytes(), mcp.stat().st_ino
    store = screen_state.Store(runtime)
    retained_launches = store.list()
    assert retained_launches[0]["computer_use"] == launch_mode
    monkeypatch.setattr(agy.child_tools, "agy_launch_config", lambda *a, **kw: pytest.fail("regenerated MCP"))
    monkeypatch.setattr(Path, "home", lambda: runtime.parent)
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("AGENTSTACK_PROJECT_KEY", PROJECT)
    monkeypatch.setenv("AGENTSTACK_PORT", "53163")
    monkeypatch.setenv("TMUX_PANE", "%4")
    monkeypatch.setattr(agy.subprocess, "check_output",
                        lambda argv, **_: IDENTITY if argv[0] == "tmux" else "history-fixture")
    invocations = []

    def launch(argv, **_):
        if argv[0] != "/bin/bash":
            invocations.append(argv[-2:])
            settings = json.loads(argv[argv.index("--settings") + 1])
            assert all(not rule.startswith("mcp(orrery-screen/)")
                       for rule in settings["permissions"]["allow"])
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(agy.subprocess, "run", launch)
    child_resume.mark_retired(runtime, NAME, retention_days=30)
    child_resume.begin_resume(runtime, NAME, agent_id=52, project_key=PROJECT, program="antigravity")
    assert agy.run(runtime, NAME, conversation=SID) == 0
    assert invocations == [["--conversation", SID]]
    rule = cwd / agy.TOOL_REFUSAL_RULE
    assert b"the refused action." in rule.read_bytes()
    assert str(agy.TOOL_REFUSAL_RULE) in (runtime / f"gemini-git-excludes-{NAME}").read_text().splitlines()
    assert (mcp.read_bytes(), mcp.stat().st_ino) == (before, inode)
    assert store.list() == retained_launches


def test_tool_refusal_rule_preserves_project_owned_file(tmp_path):
    rule = tmp_path / agy.TOOL_REFUSAL_RULE
    rule.parent.mkdir(parents=True)
    rule.write_text("project rule")
    rule.chmod(0o600)
    with pytest.raises(ValueError, match="already has a tool refusal rule"):
        agy.write_tool_refusal_rule(tmp_path)
    assert rule.read_text() == "project rule"


@pytest.mark.parametrize(("resume_from", "expected"), [("", "view"), ("e" * 32, "off")])
def test_resume_accepts_legacy_relay_record_and_fails_closed_on_generation_mismatch(
        tmp_path, monkeypatch, resume_from, expected):
    monkeypatch.setattr(screen_state, "_python", lambda *args, **kwargs: sys.executable)
    store = screen_state.Store(tmp_path)
    store.launch(PROJECT, screen_state.launch_runtime(tmp_path), NAME, "a" * 32, "view")
    _, mode = screen_state.launch_definition(
        tmp_path, PROJECT, NAME, "b" * 32, "control",
        origin="http://127.0.0.1:53163", resume_from=resume_from)
    assert mode == store.list()[0]["computer_use"] == expected


@pytest.fixture
def standalone_preflight(tmp_path, monkeypatch):
    cwd = tmp_path / "selected"
    cwd.mkdir()
    runtime = tmp_path / "runtime"
    source = tmp_path / "owner.token"
    source.write_text("fixture-credential")
    source.chmod(0o600)
    child_resume._atomic_json(Path(str(source) + ".binding.json"), REGISTRATION)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(agy.child_tools, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setenv("AGENTSTACK_PROJECT_KEY", PROJECT)
    config = tmp_path / ".gemini/config/mcp_config.json"
    config.parent.mkdir(parents=True)

    def prepare(*, tools=()):
        agy.prepare(runtime, NAME, PROJECT, "", source=source, cwd=cwd, binary=sys.executable,
                    model="gemini-fixture", effort="high", standalone=True, tools=tools)

    return runtime, config, prepare


def test_standalone_prepare_rejects_incompatible_mcp_before_creating_state(standalone_preflight):
    runtime, config, prepare = standalone_preflight
    config.write_text('{"mcpServers":{"cua-driver":{"command":"/usr/bin/true"}}}')
    with pytest.raises(ValueError, match="Disable the global Antigravity MCP server 'cua-driver'"):
        prepare()
    assert not runtime.exists()


@pytest.mark.parametrize(("server_name", "enabled", "message"), [
    ("desktop", {"command": "/fixture/cua-driver"}, "workspace Antigravity MCP server 'desktop'"),
    ("browser", {"command": "npx", "args": ["-y", "chrome-devtools-mcp@latest"]},
     "workspace Antigravity browser MCP"),
    ("browser", {"command": "/fixture/bin/chrome-devtools-mcp"}, "workspace Antigravity browser MCP"),
])
def test_standalone_off_checks_workspace_mcp(standalone_preflight, server_name, enabled, message):
    runtime, _, prepare = standalone_preflight
    config = runtime.parent / "selected/.agents/mcp_config.json"
    config.parent.mkdir()
    config.write_text(json.dumps({"mcpServers": {server_name: enabled}}))
    with pytest.raises(ValueError, match=message):
        prepare(tools=["browser-mode:off"])
    assert not runtime.exists()
    config.write_text(json.dumps({"mcpServers": {server_name: {**enabled, "disabled": True}}}))
    prepare(tools=["browser-mode:off"])


def test_standalone_resume_reports_new_incompatible_mcp_before_start(standalone_preflight, monkeypatch):
    runtime, config, prepare = standalone_preflight
    prepare()
    child_resume.mark_retired(runtime, NAME, retention_days=30)
    config.write_text('{"mcpServers":{"cua-driver":{"command":"/usr/bin/true"}}}')
    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(server, "HOOKS_DIR", str(Path(agy.__file__).parent))
    monkeypatch.setattr(server, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(server, "_resume_registration", lambda *_: REGISTRATION)
    monkeypatch.setattr(server, "_child_tools_module", lambda: agy.child_tools)
    monkeypatch.setattr(server, "_mcp_call", lambda *_: pytest.fail("resume touched Mail"))
    monkeypatch.setattr(server, "_launch_claude_resume_tmux", lambda *_a, **_k: pytest.fail("resume started tmux"))
    server._cached_gemini_code.cache_clear()
    try:
        result = server._do_resume_gemini(NAME, open_terminal=False)
        assert result["ok"] is False and result["resume_capability"] == "config_unrestorable"
        assert "Disable the global Antigravity MCP server 'cua-driver'" in result["error"]
    finally:
        server._cached_gemini_code.cache_clear()


@pytest.mark.parametrize("standalone,saved,overrides,expected", [
    (False, ("on", "off"), (None, None), ("on", None)),
    (True, (None, None), (None, None), ("off", "")),
    (True, ("on", "off"), (None, None), ("on", "off")),
    (True, ("on", "off"), ("off", "on"), ("off", "on")),
])
def test_dashboard_resumes_exact_id_and_owner(managed, monkeypatch, tmp_path, standalone, saved, overrides, expected):
    runtime, cwd, state = managed
    if standalone:
        state["gemini_launch"]["standalone"] = True
        state.pop("parent_agent")
    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(server, "PORT", 53163)
    monkeypatch.setenv("AGENTSTACK_PORT", "+9999")
    home = tmp_path / "install"
    home.mkdir()
    monkeypatch.setattr(server, "HOOKS_DIR", str(home / "hooks"))
    monkeypatch.setattr(server, "_child_resume_module", lambda: child_resume)
    monkeypatch.setattr(server, "_is_wsl", lambda: False)
    monkeypatch.delenv("AGENTSTACK_HOME", raising=False)
    if not standalone:
        monkeypatch.setenv("AGENTSTACK_HOME", str(home))
    names = ("AGENTSTACK_CHILD_SANDBOX", "AGENTSTACK_GEMINI_STANDALONE_SANDBOX")
    (home / "env.sh").write_text("".join(f"export {name}={value}\n"
                                        for name, value in zip(names, saved) if value is not None))
    for name, value in zip(names, overrides):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    child_resume.mark_retired(runtime, NAME, retention_days=30)
    monkeypatch.setattr(server, "_gemini_resume_material",
                        lambda name: (REGISTRATION, state, Path("/fixture/helper.py"), cwd, SID))
    calls = []

    def mail(method, payload):
        calls.append((method, payload))
        if method == "register_agent":
            return {"ok": True, "data": {"id": 52, "name": NAME, "program": "antigravity", "retired_at": "now"}}
        raise AssertionError(method)

    monkeypatch.setattr(server, "_mcp_call", mail)
    monkeypatch.setattr(server, "_set_claude_mail_retired", lambda *a, **kw: calls.append(("retired", kw)))

    def launch(argv, **kwargs):
        assert argv[-3:-1] == ["/bin/bash", "-c"]
        assert "AGENTSTACK_GEMINI_INTERACTIVE=1" in argv
        assert f"AGENTSTACK_RUNTIME_DIR={runtime}" in argv
        ports = [arg for arg in argv if arg.startswith("AGENTSTACK_PORT=")]
        assert ports == (["AGENTSTACK_PORT=53163"] if standalone else [])
        for name, value in zip(names, expected):
            assignments = [arg for arg in argv if arg.startswith(f"{name}=")]
            assert assignments == ([] if value is None else [f"{name}={value}"])
        clear_color, resume_gate, _ = argv[-1].split("; ", 2)
        assert clear_color == "unset NO_COLOR"
        assert resume_gate.endswith(" || exit $?")
        assert " wait-for agentstack-resume-" in resume_gate
        assert f"--conversation {SID}" in argv[-1]
        assert "fixture-credential" not in str(argv)
        return SimpleNamespace(returncode=0, stdout="$1\n")

    monkeypatch.setattr(server.subprocess, "run", launch)
    monkeypatch.setattr(server, "_tmux_run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout=""))
    assert server._do_resume_gemini(NAME, open_terminal=False)["ok"]
    assert calls[0][1]["existing_agent_id"] == 52
    assert calls[1] == ("retired", {"retired": False})


@pytest.mark.parametrize("managed", [True, False, "shared"], indirect=True,
                         ids=["standalone", "delegated", "shared"])
@pytest.mark.parametrize("host,change", [
    pytest.param("mac", {"computer_use": "view"}, id="mac-view"),
    pytest.param("mac", {"browser_mode": "temporary"}, id="mac-temp"),
    pytest.param("wsl", {"computer_use": "view"}, id="wsl-view"),
    pytest.param("wsl", {"browser_mode": "personal"}, id="wsl-personal"),
])
def test_permission_restart_uses_bound_conversation_and_projects_only_selected_tools(
        managed, monkeypatch, capsys, host, change):
    runtime, cwd, state = managed
    state_path = child_resume._paths(runtime, NAME)[0]
    mcp_path = cwd / ".agents/mcp_config.json"
    plan = state["gemini_launch"]
    standalone = plan.get("standalone") is True
    shared = plan.get("worktree") is False
    plan["tools"] = ["browser-mode:off"]
    if not agy.uses_launch_config(plan):
        child_resume._atomic_json(mcp_path, {"mcpServers": {"orrery-mail": agy._mail_server()}})
    original = mcp_path.read_bytes() if mcp_path.exists() else None
    child_resume._atomic_json(state_path, state)
    monkeypatch.setattr(Path, "home", lambda: runtime.parent)
    monkeypatch.setattr(agy.child_tools, "_screen_state", lambda: vars(screen_state))
    monkeypatch.setattr(screen_state, "_python", lambda *args, **kwargs: sys.executable)
    monkeypatch.setattr(agy.child_tools.shutil, "which", lambda _: "/fixture/npx")
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("AGENTSTACK_PROJECT_KEY", PROJECT)
    monkeypatch.setenv("AGENTSTACK_PORT", "53163")
    monkeypatch.setenv("TMUX_PANE", "%4")
    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(server, "PORT", 53163)
    monkeypatch.setattr(server, "_child_resume_module", lambda: child_resume)
    monkeypatch.setattr(server, "_child_tools_module", lambda: agy.child_tools)
    monkeypatch.setattr(server, "_gemini_interactive_module", lambda _: vars(agy))
    monkeypatch.setattr(server, "_agent_program", lambda _: "antigravity")
    monkeypatch.setattr(server, "_resume_registration", lambda *args: REGISTRATION)
    monkeypatch.setattr(server, "_persistent_profiles", lambda: {})
    monkeypatch.setattr(server, "_mcp_tool_parameters", lambda _: {"existing_agent_id"})
    monkeypatch.setattr(agy, "saved_conversation", lambda *args: SID)
    monkeypatch.setattr(server.chrome_readiness, "personal_browser_reason", lambda **_: ("", False))
    if host == "wsl":
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setattr(server, "_is_wsl", lambda: True)
        monkeypatch.setattr(server, "_spawn_computer_catalog", lambda: {"computer_use": True})
        monkeypatch.setattr(server, "_screen_http", lambda: SimpleNamespace(
            wsl_launch_interop=lambda: "/run/WSL/fixture"))
        monkeypatch.setattr(agy.child_tools, "_windows_browser_npx", lambda: {
            "command": "/mnt/c/fixture/node.exe", "args": [r"C:\fixture\npx-cli.js"]})
        # The browser server asks the host for the desktop interop socket.
        # macOS has no /run/WSL, so pin the value the real WSL lookup returns.
        monkeypatch.setattr(agy.child_tools, "_windows_interop_environment", lambda: {
            "WSL_INTEROP": "/run/WSL/fixture_interop"})
        monkeypatch.setenv("WSL_DISTRO_NAME", "FixtureWSL")
        monkeypatch.setenv("WSL_INTEROP", "/run/WSL/fixture")
    else:
        monkeypatch.setattr(sys, "platform", "darwin")
        monkeypatch.setattr(server, "_is_wsl", lambda: False)
    live = {"session_id": "$8", "created": 1000, "server_pid": 123, "tmux_pid": 123}
    monkeypatch.setattr(server, "tmux_state", lambda: {NAME: live})
    monkeypatch.setattr(server, "_child_session_live", lambda *args: True)

    def bound(runtime_dir, name, registration, session, *, include_decode=False):
        assert (Path(runtime_dir), name, registration) == (runtime, NAME, REGISTRATION)
        assert session["session_id"] == live["session_id"]
        return {"history_binding": "bound", "history_session_id": SID}

    monkeypatch.setattr(server.agy_history, "binding", bound)
    history = {**agy._history(), "binding": lambda *_: {"history_session_id": SID}}
    monkeypatch.setattr(agy, "_history", lambda: history)
    row = {"name": NAME, "program": "antigravity", "running": True,
           "history_binding": "bound", "history_session_id": SID}

    def assert_card(computer):
        card = server._agent_card_fields(row, live, {}, REGISTRATION, ())
        assert card["permission_resume_supported"], card["permission_resume_reason"]
        assert card["computer_use"] == computer
        assert card["parent_agent"] == (None if standalone else "FixtureParent")
        assert card["cwd"] == str(cwd)

    assert_card("off")
    permission = {"history_session_id": SID, **change}
    assert server.do_jump(NAME, permission=permission, check_only=True) == {"ok": True, "action": "validated"}
    assert not child_resume.tools_record_path(runtime, NAME).exists()
    assert (mcp_path.read_bytes() if mcp_path.exists() else None) == original
    assert not server.do_jump(NAME, permission={**permission, "history_session_id": "foreign"},
                              check_only=True)["ok"]
    if not (standalone or shared):
        child_resume._atomic_json(mcp_path, {"mcpServers": {"custom": {"command": "/fixture/custom"}}})
        rejected = server.do_jump(NAME, permission=permission, check_only=True)
        assert not rejected["ok"] and "workspace MCP configuration changed" in rejected["error"]
        child_resume._atomic_bytes(mcp_path, original)

    child_resume.mark_retired(runtime, NAME, retention_days=30)
    monkeypatch.setattr(server, "_child_session_live", lambda *args: False)
    monkeypatch.setattr(server, "_resume_capability", lambda *args, **kwargs: "ready")
    monkeypatch.setattr(server, "_mcp_call", lambda method, payload: {"ok": True,
        "data": {"id": payload["existing_agent_id"], "name": NAME, "program": "antigravity"}})
    monkeypatch.setattr(server, "_set_claude_mail_retired", lambda *args, **kwargs: None)
    monkeypatch.setattr(agy.subprocess, "check_output",
                        lambda argv, **_: IDENTITY if argv[0] == "tmux" else "history-fixture")
    observed = []

    def expected_servers():
        if change.get("computer_use") == "off":
            # macOS retains a relay bound to Off, while WSL omits it.
            return {"orrery-mail", "orrery-screen"} if host == "mac" else {"orrery-mail"}
        return {"orrery-mail", "orrery-screen" if "computer_use" in change else "chrome-devtools"}

    def run(argv, *, env, **kwargs):
        if argv[0] == "/bin/bash":
            return SimpleNamespace(returncode=0)
        assert argv[-2:] == ["--conversation", SID]
        assert Path.cwd() == cwd
        actual_path = (Path(argv[argv.index("--add-dir") + 1]) / ".agents/mcp_config.json"
                       if standalone or shared else mcp_path)
        servers = json.loads(actual_path.read_bytes())["mcpServers"]
        assert "orrery-mail" in servers
        assert env.get("PARENT_AGENT") == (None if standalone else "FixtureParent")
        settings = json.loads(argv[argv.index("--settings") + 1])
        if shared:
            assert "--sandbox" not in argv
            assert "mcp(orrery-mail/send_message)" in settings["permissions"]["allow"]
        grants = [item for item in settings["permissions"]["allow"] if item.startswith("mcp(orrery-screen/")]
        assert set(servers) == expected_servers()
        if change.get("computer_use") == "view":
            assert grants == [f"mcp(orrery-screen/{tool})" for tool in screen_state.VIEW_TOOLS]
            if host == "wsl":
                assert servers["orrery-screen"]["env"]["WSL_INTEROP"] == "/run/WSL/fixture"
        elif "browser_mode" in change:
            browser = servers["chrome-devtools"]
            if host == "wsl":
                assert browser["command"] == "/mnt/c/fixture/node.exe" and "--autoConnect" in browser["args"]
                assert browser["env"]["WSL_INTEROP"] == "/run/WSL/fixture_interop"
            else:
                assert "--isolated" in browser["args"]
            assert grants == []
        else:
            assert not grants
            if host == "mac":
                relay = servers["orrery-screen"]
                binding_path = Path(relay["env"]["AGENTSTACK_SCREEN_BINDING_FILE"])
                binding = json.loads(binding_path.read_bytes())
                target = {key: binding[key] for key in ("project", "runtime", "generation")}
                assert screen_state.Store(runtime).get({**target, "agent": NAME})["computer_use"] == "off"
                assert "tools" not in relay
        observed.append(argv[-1])
        return SimpleNamespace(returncode=0)

    def launch(argv, **kwargs):
        assert kwargs["include_identity"] and f"--conversation {SID}" in argv[-1]
        assert any(arg.startswith("AGENTSTACK_TOOLS_CHANGE_GENERATION=") for arg in argv)
        assert ("WSL_INTEROP=/run/WSL/fixture" in argv) == (
            host == "wsl" and change.get("computer_use") != "off")
        assert agy.run(runtime, NAME, conversation=SID) == 0
        return {"ok": True, "adapter": "detached", "tmux_identity": IDENTITY.split("|", 1)[1]}

    def prepared(argv, *, env, identity, servers, **kwargs):
        assert set(servers) == expected_servers()
        result = run(argv, env=env)
        child_resume._atomic_json(agy._startup_path(runtime, NAME), {
            "tmux": identity, "conversation": SID, "ready": True,
            "generation": child_resume.tools_change_generation(),
        })
        return result.returncode

    monkeypatch.setattr(agy, "_run_managed_resume", prepared)
    fixture_subprocess = SimpleNamespace(run=run, check_output=agy.subprocess.check_output)
    monkeypatch.setattr(agy, "subprocess", fixture_subprocess)
    monkeypatch.setattr(server, "_launch_claude_resume_tmux", launch)
    monkeypatch.setattr(server, "_tmux", lambda *args: IDENTITY)
    result = server.do_jump(NAME, open_terminal=False, permission=permission)
    assert result["ok"] and result["tools_changed"], result
    reports = [json.loads(line.removeprefix("[orrery action] "))
               for line in capsys.readouterr().err.splitlines() if line.startswith("[orrery action] ")]
    assert reports == [dict(operation="permission-restart", recipient=NAME, status="ok", reason=None,
                           tools_change="committed", tools_change_cleared=True, tools_change_reason=None)]
    assert observed == [SID]
    assert (mcp_path.read_bytes() if mcp_path.exists() else None) == original
    assert not child_resume._tools_journal(state_path).exists()
    if shared and change.get("computer_use") == "view":
        assert_card("view")
        change = {"computer_use": "off"}
        permission = {"history_session_id": SID, **change}
        monkeypatch.setattr(server, "_child_session_live", lambda *args: True)
        assert server.do_jump(NAME, permission=permission, check_only=True) == {"ok": True, "action": "validated"}
        child_resume.mark_retired(runtime, NAME, retention_days=30)
        monkeypatch.setattr(server, "_child_session_live", lambda *args: False)
        result = server.do_jump(NAME, open_terminal=False, permission=permission)
        assert result["ok"] and result["tools_changed"], result
        assert observed == [SID, SID]
        assert_card("off")
        assert not (cwd / ".agents").exists()
        assert not child_resume._tools_journal(state_path).exists()
