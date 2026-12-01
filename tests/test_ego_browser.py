"""ego lite: one browser, explicit profile, no prompt-line workaround."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from dashboard import server
from hooks import child_tools, claude_chrome_policy, harness_child


def test_ego_requires_mode_and_accepts_profile_id():
    spec = child_tools.normalize(None, {
        "browser_mode": "ego", "browser_auth": "public", "browser_profile": "Profile 5"})
    assert spec["tools"] == {
        "browser_mode": "ego", "browser_auth": "public", "browser_profile": "Profile 5"}
    with pytest.raises(child_tools.ToolsError):
        child_tools.normalize(None, {"browser_mode": "off", "browser_auth": "public"})
    with pytest.raises(child_tools.ToolsError):
        child_tools.normalize(None, {"browser_mode": "ego", "browser_profile": "two, ids"})


def test_ego_prompt_carries_the_id_and_no_dont_use_line():
    spec = child_tools.normalize(None, {"browser_mode": "ego", "browser_profile": "Profile 5"})
    text = child_tools.prompt_text(spec, "claude")
    assert 'profile id Profile 5' in text and 'profileId: "Profile 5"' in text
    assert "do not use" not in text.lower()
    assert "ego-browser nodejs" in text
    other = child_tools.prompt_text(child_tools.normalize(None, {"browser_mode": "off"}), "claude")
    assert "ego" not in other.lower()


def test_claude_hides_the_ego_skill_unless_selected(monkeypatch, tmp_path):
    monkeypatch.setattr(child_tools.sys, "platform", "darwin")
    monkeypatch.setattr(child_tools, "claude_native_screen_flags", lambda platform=None: [])
    (tmp_path / "skills/ego-browser").mkdir(parents=True)
    cj = str(tmp_path / "claude.json")
    off = child_tools.claude_plan(child_tools.normalize(None, {"browser_mode": "off"}),
                                  cwd="/tmp", chrome=False, claude_json=cj)
    settings = json.loads(off["flags"][off["flags"].index("--settings") + 1])
    assert settings["skillOverrides"] == {"ego-browser": "off"}
    assert "--no-chrome" in off["flags"]
    ego = child_tools.claude_plan(child_tools.normalize(
        None, {"browser_mode": "ego", "browser_auth": "public"}),
        cwd="/tmp", chrome=False, claude_json=cj)
    assert "--no-chrome" in ego["flags"]
    ego_settings = json.loads(ego["flags"][ego["flags"].index("--settings") + 1])
    assert "skillOverrides" not in ego_settings
    no_skill = child_tools.claude_plan(child_tools.normalize(None, {"browser_mode": "off"}),
                                       cwd="/tmp", chrome=False, claude_json="/none")
    no_skill_settings = json.loads(no_skill["flags"][no_skill["flags"].index("--settings") + 1])
    assert "skillOverrides" not in no_skill_settings


def test_launch_browser_modes_offers_ego_only_when_ready(monkeypatch):
    monkeypatch.setattr(child_tools, "ego_state",
                        lambda home=None, refresh=False: {"state": "ready", "version": "v", "binary": "/x"})
    monkeypatch.setattr(child_tools, "_temporary_browser_runtime", lambda home=None: (None, []))
    modes = child_tools.launch_browser_modes({})
    assert "ego" in modes["claude-code"] and "ego" in modes["antigravity"]
    monkeypatch.setattr(child_tools, "ego_state",
                        lambda home=None, refresh=False: {"state": "platform_unsupported", "version": "", "binary": ""})
    assert "ego" not in child_tools.launch_browser_modes({})["claude-code"]


def test_dsh_personal_farm_hides_ego_unless_selected(tmp_path, monkeypatch):
    source = tmp_path / "claude" / "skills"
    (source / "ego-browser").mkdir(parents=True)
    (source / "other-skill").mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setattr(child_tools, "ego_state",
                        lambda home=None, refresh=False: {"state": "ready", "version": "v", "binary": "/x"})
    state = tmp_path / "state"
    home, reason = harness_child.personal_skill_home("dsh")
    assert reason is None and Path(home) == tmp_path / "claude"
    from integrations.dsh import thin_config
    farm = thin_config.build_personal_farm(source, state / "dsh-agents-home", include_ego=False)
    assert (farm / "skills" / "other-skill").is_symlink()
    assert not (farm / "skills" / "ego-browser").exists()
    farm = thin_config.build_personal_farm(source, state / "dsh-agents-home", include_ego=True)
    assert (farm / "skills" / "ego-browser").is_symlink()


def test_session_text_repeats_the_profile_id():
    state = {"version": claude_chrome_policy.RESUME_TOOLS_VERSION,
             "base": "default", "standalone": False, "claude_chrome": False,
             "tools": {"browser_mode": "ego", "browser_profile": "Profile 5",
                       "browser_auth": "public"}}
    text = claude_chrome_policy.session_text(state)
    assert 'profile id Profile 5' in text and 'profileId: "Profile 5"' in text


def test_browser_prefs_unreadable_is_empty(tmp_path, monkeypatch):
    path = tmp_path / "browser-prefs.json"
    path.write_text("{not json")
    path.chmod(0o600)
    monkeypatch.setattr(server, "BROWSER_PREFS_PATH", path)
    assert server._browser_prefs() == {"public_profile": None, "login_profiles": []}


def test_browser_prefs_round_trip_and_permissions(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "BROWSER_PREFS_PATH", tmp_path / "browser-prefs.json")
    saved = server._save_browser_prefs(
        {"id": "Profile 5", "name": "public"}, [{"id": "Profile 6", "name": "login"}])
    assert saved["public_profile"]["id"] == "Profile 5"
    assert oct(server.BROWSER_PREFS_PATH.stat().st_mode & 0o777) == "0o600"
    assert server._browser_prefs()["login_profiles"][0]["id"] == "Profile 6"


def test_spawn_args_resolve_auth_to_an_explicit_profile(monkeypatch):
    prefs = {"public_profile": {"id": "Profile 5", "name": "public"},
             "login_profiles": [{"id": "Profile 6", "name": "login"}]}
    monkeypatch.setattr(server, "_browser_prefs", lambda: prefs)
    monkeypatch.setattr(server, "_browser_profiles_cached",
                        lambda: [{"id": "Profile 5", "name": "public"},
                                 {"id": "Profile 6", "name": "login"}])
    tools_module = server._child_tools_module()
    monkeypatch.setattr(tools_module, "ego_state",
                        lambda home=None, refresh=False: {"state": "ready", "version": "", "binary": "/x"})
    args, error = server._spawn_tools_args(
        {"base": "default", "tools": {"browser_mode": "ego", "browser_auth": "public"}},
        "claude", False, "")
    assert error is None
    assert "browser-profile:Profile 5" in args and "browser-auth:public" in args
    args, error = server._spawn_tools_args(
        {"base": "default", "tools": {"browser_mode": "ego", "browser_auth": "login"}},
        "dsh", False, "", provider_id="opencode-go")
    assert error is None
    assert "browser-profile:Profile 6" in args and "browser-auth:login" in args
    args, error = server._spawn_tools_args(
        {"base": "default", "tools": {"browser_mode": "ego"}}, "claude", False, "")
    assert error and error.startswith("ego lite needs")
    args, error = server._spawn_tools_args(
        {"base": "default", "tools": {"browser_mode": "ego"}}, "dsh", False, "", provider_id="opencode-go")
    assert error is None and "browser-profile:Profile 5" in args
