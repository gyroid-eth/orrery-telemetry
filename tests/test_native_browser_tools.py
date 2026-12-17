"""Managed macOS launch and permission-change plans with offline transports."""
import pytest

from hooks import child_tools as tools


@pytest.mark.parametrize("provider", ["claude", "codex", "dsh", "hermes", "antigravity"])
@pytest.mark.parametrize("browser", ["off", "temporary", "personal", "ego"])
@pytest.mark.parametrize("computer", ["off", "view", "control"])
def test_mac_permissions(tmp_path, monkeypatch, provider, browser, computer):
    monkeypatch.setattr(tools.sys, "platform", "darwin")
    monkeypatch.setattr(tools, "_browser_npx", lambda: {"command": "npx"})
    monkeypatch.setattr(tools, "_temporary_browser_runtime", lambda: ({"command": "npx"}, []))
    relay = {"command": "relay", "args": [computer]}
    monkeypatch.setattr(tools, "_screen_state", lambda: {
        "TOOLS": ["screen"], "launch_definition": lambda *a, **kw: (relay, computer)})
    choice = {"browser_mode": browser}
    if browser == "ego":
        choice.update(browser_auth="public", browser_profile="public-id")
    initial = dict(choice)
    if computer != "off":
        initial["screen"] = {"access": "read" if computer == "view" else "operate"}
    changed = tools.change_permission({"browser_mode": "off"}, dict(choice, computer_use=computer), {})
    for raw in (initial, changed):
        spec = tools.normalize(tools=raw)
        tools.check_provider(spec, provider)
        assert (tools.screen_mode(spec) or "off") == computer
        assert all(spec["tools"][key] == value for key, value in choice.items())
        screen = relay if tools.screen_mode(spec) else None
        options = dict(cwd=str(tmp_path), claude_json=str(tmp_path / "absent"), managed_screen=screen)
        if provider == "claude":
            servers = tools.claude_plan(spec, chrome=False, **options)["servers"]
        elif provider == "codex":
            config = {}
            tools.codex_apply(config, spec, managed_screen=screen)
            servers = config.get("mcp_servers", {})
        elif provider == "antigravity":
            config, _ = tools.agy_launch_config("mail", spec, runtime=tmp_path, project="fixture",
                child="Worker", mail_env="", generation="test", home=tmp_path, cwd=tmp_path)
            servers = config["mcpServers"]
        else:
            plan = tools.native_plan(spec, **options)
            assert plan["browser_mode"] == browser
            servers = plan["servers"]
        if computer != "off":
            assert servers["orrery-screen"]["args"] == [computer]
        assert ("chrome-devtools" in servers) == (browser == "temporary" or
                                                   browser == "personal" and provider != "claude")
