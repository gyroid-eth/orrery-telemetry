"""ego lite: one browser, explicit profile, no prompt-line workaround."""
from __future__ import annotations

import http.client
import json
import os
import shlex
import stat
import subprocess
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from dashboard import server
from dashboard.mobile_spawn import MobileSpawn
from hooks import child_tools, claude_chrome_policy, harness_child
from _dashboard_http_fixture import dashboard_http_fixture, install_offline_quotas
from test_mobile_relay import serving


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
    monkeypatch.setattr(child_tools.sys, "platform", "darwin")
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
    assert server._browser_prefs() == {"personal_browser": "chrome", "public_profile": None, "login_profiles": []}


def test_browser_prefs_round_trip_and_permissions(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "BROWSER_PREFS_PATH", tmp_path / "browser-prefs.json")
    saved = server._save_browser_prefs(
        {"id": "Profile 5", "name": "public"}, [{"id": "Profile 6", "name": "login"}])
    assert saved["public_profile"]["id"] == "Profile 5"
    assert oct(server.BROWSER_PREFS_PATH.stat().st_mode & 0o777) == "0o600"
    assert server._browser_prefs()["login_profiles"][0]["id"] == "Profile 6"


def test_spawn_args_resolve_auth_to_an_explicit_profile(monkeypatch):
    monkeypatch.setattr(child_tools.sys, "platform", "darwin")
    prefs = {"public_profile": {"id": "Profile 5", "name": "public"},
             "login_profiles": [{"id": "Profile 6", "name": "login"}]}
    monkeypatch.setattr(server, "_browser_prefs", lambda: prefs)
    tools_module = server._child_tools_module()
    monkeypatch.setattr(tools_module, "browser_profiles",
                        lambda *, strict: [{"id": "Profile 5", "name": "public"},
                                            {"id": "Profile 6", "name": "login"}])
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


def _ego_spec():
    return child_tools.normalize(tools={"browser_mode": "ego", "browser_profile": "Profile 5"})


def _executable(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(0o700)
    return path


def _pe(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"MZ" + bytes(58) + (64).to_bytes(4, "little") + b"PE\0\0")
    path.chmod(0o700)
    return path


def test_macos_native_binary_output_and_quoted_prompt(tmp_path, monkeypatch):
    monkeypatch.setattr(child_tools.sys, "platform", "darwin")
    monkeypatch.setattr(child_tools.Path, "home", lambda: tmp_path / "Apps With Spaces")
    binary = _executable(Path.home() / ".local/bin/ego-browser", """#!/bin/sh
if [ "$1" = --version ]; then
    printf 'ego-browser 1.2.3\n'
    printf 'a diagnostic\n' >&2
else
    printf 'app status\n[{"id":"Profile 5","name":"Public"}]\n'
fi
""")
    assert child_tools.ego_state(refresh=True) == {
        "state": "ready", "version": "ego-browser 1.2.3", "binary": str(binary)}
    assert child_tools.browser_profiles() == [{"id": "Profile 5", "name": "Public"}]
    prompt = child_tools.prompt_text(_ego_spec(), "claude")
    assert f"{shlex.quote(str(binary))} nodejs" in prompt
    assert "wslpath" not in prompt
    assert child_tools.prepare_ego_shim(_ego_spec(), tmp_path, provider="claude", sandbox="off") == ""
    assert not (tmp_path / "child-agents").exists()


def test_ego_on_non_wsl_linux_is_platform_unsupported(monkeypatch):
    monkeypatch.setattr(child_tools.sys, "platform", "linux")
    monkeypatch.setattr(child_tools, "running_in_wsl", lambda: False)
    monkeypatch.setattr(child_tools.os, "uname", lambda: SimpleNamespace(release="6.8.0-generic"))
    assert child_tools.ego_state(refresh=True)["state"] == "platform_unsupported"
    assert child_tools.browser_profiles() == []


@pytest.fixture
def wsl_ego(tmp_path, monkeypatch):
    monkeypatch.setattr(child_tools.sys, "platform", "linux")
    monkeypatch.setattr(child_tools, "running_in_wsl", lambda: True)
    monkeypatch.delenv("USERPROFILE", raising=False)
    socket = tmp_path / "fixture_interop"
    socket.touch()
    invalidated = []
    anchor = {
        "interop_env": lambda: {**os.environ, "WSL_INTEROP": str(socket)},
        "invalidate_interop": invalidated.append,
        "_windows_system_program": lambda name: None,
    }
    monkeypatch.setattr(child_tools, "_ego_wsl_anchor", lambda: anchor)
    binary = _pe(tmp_path / "Program Files" / "ego-browser.exe")
    monkeypatch.setattr(child_tools, "_EGO_WINDOWS_PATH", binary)
    monkeypatch.setattr(child_tools.shutil, "which", lambda name: None)
    child_tools._EGO_CACHE.clear()
    return binary, anchor, socket, invalidated


@pytest.mark.parametrize("version_stdout", ["", "diagnostic banner\r\n"])
def test_wsl_version_and_profiles_use_stderr_and_trim_crlf(wsl_ego, monkeypatch, version_stdout):
    binary, _, socket, _ = wsl_ego
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        assert argv[0] == str(binary)
        assert kwargs["env"]["WSL_INTEROP"] == str(socket)
        assert kwargs["stdin"] == subprocess.DEVNULL and kwargs["timeout"] > 0
        assert kwargs["encoding"] == "utf-8"
        stdout = version_stdout
        stderr = "ego-browser 1.2.3\r\n  node v26\r\n"
        if argv[1] == "nodejs":
            assert argv[2] == "-e" and "await profiles()" in argv[3]
            stdout = 'status only\n'
            stderr = 'log before result\r\n[{"id":"Profile 5","name":"公開用"}]\r\nlog after result\r\n'
        return subprocess.CompletedProcess(argv, 0, stdout, stderr)

    monkeypatch.setattr(child_tools.subprocess, "run", run)
    state = {"binary": str(binary), "version": "ego-browser 1.2.3", "state": "ready"}
    assert child_tools.ego_state(refresh=True) == state
    assert child_tools.ego_state() == state
    assert child_tools.browser_profiles() == [{"id": "Profile 5", "name": "公開用"}]
    assert len(calls) == 2
    prompt = child_tools.prompt_text(_ego_spec(), "claude")
    assert "ego-browser nodejs" in prompt and str(binary) not in prompt
    for example in ("wslpath -w", "wslpath -u", r"\\wsl.localhost\...", "/mnt/c/...", r"C:\mnt\c\..."):
        assert example in prompt


@pytest.mark.parametrize("diagnostic", ["initialization failed", "ego-browser command failed"])
def test_wsl_version_requires_a_banner_even_on_zero_exit(wsl_ego, monkeypatch, diagnostic):
    binary, _, _, _ = wsl_ego
    monkeypatch.setattr(child_tools.subprocess, "run", lambda argv, **kwargs:
                        subprocess.CompletedProcess(argv, 0, "", diagnostic + "\r\n"))
    assert child_tools.ego_state(refresh=True) == {"binary": str(binary), "version": "", "state": "error"}
    assert "version check" in child_tools.ego_reason("error")


@pytest.mark.parametrize("source", ["path", "profile_env", "profile_registry", "program_files", "registry_path"])
def test_wsl_discovers_verified_pe_with_and_without_path(source, wsl_ego, tmp_path, monkeypatch):
    default, anchor, _, _ = wsl_ego
    fake = _executable(tmp_path / "wrong/ego-browser.exe", "#!/bin/sh\nexit 0\n")
    home = tmp_path / "Windows profile"
    candidates = {
        "path": tmp_path / "bin/ego-browser.exe",
        "profile_env": home / ".local/share/ego/active_version_dir/ego-browser.exe",
        "program_files": default,
        "registry_path": tmp_path / "Windows Apps/ego-browser.exe",
    }
    candidates["profile_registry"] = candidates["profile_env"]
    if source != "program_files":
        default.unlink()
    binary = _pe(candidates[source])
    anchor["_windows_system_program"] = lambda name: f"/windows/{name}"
    windows_home = r"C:\Users\Example"
    windows_path = r"C:\Users\Example\.local/share/ego/active_version_dir"

    if source == "profile_env":
        monkeypatch.setenv("USERPROFILE", windows_home)

    def which(name):
        # A PATH wrapper is never passed to the Windows runner.
        return str(binary if source == "path" and name.endswith(".exe") else fake)

    def run(argv, **kwargs):
        assert kwargs["stdin"] == subprocess.DEVNULL and kwargs["timeout"] > 0
        if argv[0] == "wslpath":
            directory = {windows_home: home, windows_path: binary.parent}.get(argv[2])
            return subprocess.CompletedProcess(argv, 0 if directory else 1,
                                               f"{directory}\n" if directory else "", "")
        assert argv[0:2] == ["/windows/reg.exe", "query"] and argv[3] == "/v"
        if argv[4] == "USERPROFILE" and source == "profile_registry":
            assert argv[2] == r"HKCU\Volatile Environment"
            return subprocess.CompletedProcess(argv, 0, f"  USERPROFILE  REG_SZ  {windows_home}\r\n", "")
        if argv[4] == "Path" and source == "registry_path":
            assert argv[2] == r"HKCU\Environment"
            return subprocess.CompletedProcess(argv, 0, f'  Path  REG_EXPAND_SZ  X:; "{windows_path}"\r\n', "")
        return subprocess.CompletedProcess(argv, 1, "", "registry key unavailable")

    monkeypatch.setattr(child_tools.shutil, "which", which)
    monkeypatch.setattr(child_tools.subprocess, "run", run)
    assert child_tools.ego_binary() == str(binary)


def test_wsl_probe_refreshes_a_stale_interop_socket(wsl_ego, tmp_path, monkeypatch):
    _, anchor, stale, invalidated = wsl_ego
    fresh = tmp_path / "fresh_interop"
    fresh.touch()
    anchor["interop_env"] = lambda: {"WSL_INTEROP": str(fresh if invalidated else stale)}
    used = []

    def run(argv, *, env, **kwargs):
        used.append(env["WSL_INTEROP"])
        if len(used) == 1:
            return subprocess.CompletedProcess(argv, 1, "", "<3>WSL (42) ERROR: UtilConnectVsock: connect failed\r\n")
        return subprocess.CompletedProcess(argv, 0, "", "ego-browser 1.2.3\r\n")

    monkeypatch.setattr(child_tools.subprocess, "run", run)
    assert child_tools.ego_state(refresh=True)["state"] == "ready"
    assert used == [str(stale), str(fresh)]
    assert invalidated == [str(stale)]


@pytest.mark.parametrize("profile_state", ["timeout", "not_running", "interop_unavailable", "not_installed"])
def test_wsl_failures_keep_distinct_states(wsl_ego, monkeypatch, profile_state):
    binary, anchor, _, invalidated = wsl_ego

    def run(argv, **kwargs):
        if profile_state == "timeout":
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        return subprocess.CompletedProcess(argv, 1, "", "the app did not answer\r\n")

    def interop_unavailable():
        raise OSError("no usable socket")

    if profile_state == "interop_unavailable":
        monkeypatch.setattr(child_tools, "running_in_wsl", lambda: False)
        monkeypatch.setattr(child_tools.os, "uname", lambda: SimpleNamespace(release="6.8.0-microsoft-standard-WSL2"))
        anchor["interop_env"] = interop_unavailable
    if profile_state == "not_installed":
        binary.unlink()
    monkeypatch.setattr(child_tools.subprocess, "run", run)
    with pytest.raises(child_tools.EgoError, match=f"ego_{profile_state}"):
        child_tools.browser_profiles(strict=True)
    assert child_tools.browser_profiles() == []
    version_state = "error" if profile_state == "not_running" else profile_state
    assert child_tools.ego_state(refresh=True)["state"] == version_state
    assert not invalidated


@pytest.mark.parametrize("harness", ["codex", "dsh", "hermes", "antigravity", "gemini"])
def test_wsl_catalog_and_validation_refuse_harnesses_without_a_shim(wsl_ego, monkeypatch, harness):
    tools_module = server._child_tools_module()
    monkeypatch.setattr(tools_module, "running_in_wsl", lambda: True)
    spec = _ego_spec()
    reason = child_tools.ego_harness_reason(harness)
    assert "no managed Windows shim" in reason
    with pytest.raises(child_tools.ToolsError, match="no managed Windows shim"):
        child_tools.check_provider(spec, harness)
    args, error = server._spawn_tools_args(spec, harness, False, "")
    assert args == () and error == reason


@pytest.mark.parametrize("legacy,sandbox,standalone,allowed,reason", [
    (True, "off", False, True, ""), (True, "on", False, False, "sandbox enabled"),
    (True, "on", True, True, ""), (False, "off", False, False, "new Claude launch"),
    (False, "on", True, False, "new Claude launch"),
])
def test_wsl_catalog_and_claude_launch_modes(wsl_ego, monkeypatch, tmp_path, legacy, sandbox,
                                           standalone, allowed, reason):
    monkeypatch.setattr(child_tools, "ego_state", lambda home=None: {"state": "ready"})
    monkeypatch.setattr(child_tools, "_temporary_browser_runtime", lambda home=None: (None, []))
    unavailable = {}
    modes = child_tools.launch_browser_modes({}, home=tmp_path, unavailable=unavailable,
                                             legacy_new_spawn=legacy, sandbox=sandbox, standalone=standalone)
    assert ("ego" in modes["claude-code"]) is allowed
    assert all("ego" not in modes[key] for key in ("dsh", "hermes", "codex", "antigravity"))
    assert reason in unavailable["ego"]["reason"]
    assert "Hermes" in unavailable["ego"]["harness_reasons"]["hermes"]
    with pytest.raises(child_tools.ToolsError, match="new Claude launch"):
        child_tools.claude_plan(_ego_spec(), cwd=str(tmp_path), chrome=False,
                                claude_json=str(tmp_path / "claude.json"))


def test_spawn_requires_live_profile_and_explains_probe_failure(wsl_ego, monkeypatch):
    tools_module = server._child_tools_module()
    monkeypatch.setattr(tools_module, "running_in_wsl", lambda: True)
    monkeypatch.setattr(server, "_child_sandbox_mode", lambda: "off")
    monkeypatch.setattr(server, "_browser_prefs", lambda: {
        "public_profile": {"id": "Profile 5", "name": "Public"}, "login_profiles": []})
    monkeypatch.setattr(server, "_browser_profiles_cached", lambda: [{"id": "Profile 5"}])
    monkeypatch.setattr(tools_module, "browser_profiles", lambda *, strict: [])
    assert server._spawn_tools_args(_ego_spec(), "claude", False, "")[1].startswith("ego_profile_missing")

    def unavailable(*, strict):
        assert strict
        raise tools_module.EgoError("timeout")

    monkeypatch.setattr(tools_module, "browser_profiles", unavailable)
    assert server._spawn_tools_args(_ego_spec(), "claude", False, "")[1].startswith("ego_timeout:")


@pytest.mark.parametrize("mode", ["FRESH_MODE", "GLOBAL_MODE"])
def test_wsl_non_legacy_mode_does_not_offer_or_preflight_ego(wsl_ego, monkeypatch, mode):
    monkeypatch.setattr(server, "_child_tools_module", lambda: child_tools)
    monkeypatch.setattr(server, mode, True)
    monkeypatch.setattr(child_tools, "native_codex_config", lambda **kwargs: {})
    monkeypatch.setattr(child_tools, "ego_state", lambda home=None: {"state": "ready"})
    monkeypatch.setattr(server, "_browser_prefs", lambda: {"public_profile": None, "login_profiles": []})
    monkeypatch.setattr(server, "_personal_browser_status", lambda *args, **kwargs: {})
    assert "ego" not in server._spawn_browser_catalog()["browser_modes"]["claude-code"]
    assert "new Claude launch in legacy mode" in server._spawn_tools_args(
        {**_ego_spec(), "standalone": True}, "claude", False, "")[1]


@pytest.mark.parametrize("entry,standalone,sandbox", [
    ("mobile", True, "on"), ("api", True, "on"), ("api", False, "off"), ("api", False, "on"),
])
def test_wsl_ego_spawn_preflight_and_shim(wsl_ego, tmp_path, monkeypatch, entry, standalone, sandbox):
    binary, _, _, _ = wsl_ego
    profile = {"id": "Profile 5", "name": "Public"}
    model = "claude-sonnet-4-5"
    launcher = Path(child_tools.__file__).with_name("spawn_child.sh")
    monkeypatch.setattr(server, "_child_tools_module", lambda: child_tools)
    monkeypatch.setattr(server, "_claude_catalog", lambda: SimpleNamespace(error=None, source="fixture"))
    monkeypatch.setattr(server, "_child_sandbox_mode", lambda: sandbox)
    monkeypatch.setattr(server, "_browser_prefs", lambda: {"public_profile": profile, "login_profiles": []})
    monkeypatch.setattr(server, "_project_key", lambda: "/fixture")
    monkeypatch.setattr(server, "_spawn_root_matches", lambda path: path == str(tmp_path))
    monkeypatch.setattr(server, "_personal_browser_status", lambda *args, **kwargs: {})
    monkeypatch.setattr(server, "SPAWN_SCRIPT", str(launcher))
    monkeypatch.setattr(child_tools, "native_codex_config", lambda **kwargs: {})
    monkeypatch.setattr(child_tools, "ego_state", lambda home=None: {"state": "ready"})
    monkeypatch.setattr(child_tools, "_ego_profiles", lambda path, **kwargs: [profile])
    install_offline_quotas(server, monkeypatch=monkeypatch)

    with serving(dashboard_http_fixture(server)) as port:
        def preflight(payload):
            with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=5)) as connection:
                connection.request("POST", "/api/spawn", json.dumps({**payload, "dry_run": True}),
                                   {"Content-Type": "application/json"})
                response = connection.getresponse()
                return response.status, json.load(response)

        if entry == "mobile":
            captured = []

            def submit(payload):
                assert payload["standalone"] is True
                assert payload["tools"] == {"browser_mode": "ego", "browser_auth": "public"}
                status, result = preflight({**payload, "require_spawn_root": True})
                captured.append((status, result))
                return {**result, "child_name": "FixtureCurie"}

            source = {**server._spawn_browser_catalog(), "dirs": [{"path": str(tmp_path)}], "providers": [
                {"id": "claude", "models": [{"id": model}], "harnesses": [
                    {"id": "claude-code", "label": "Claude", "available": True}]}]}
            mobile = MobileSpawn(lambda: source, submit, lambda name: {}, directories=lambda path, mode:
                                 {"path": path, "roots": [str(tmp_path)]})
            epoch = "a" * 32
            catalog = mobile.catalog(epoch, configurable=True)
            assert "ego" in catalog["models"][0]["harnesses"][0]["browser_modes"]
            result = mobile.launch(epoch, {"catalog": catalog["catalog"], "receipt": "b" * 32,
                                           "model": 0, "harness": "claude-code", "directory": 0,
                                           "task": "Verify", "role": "", "computer": False, "effort": None,
                                           "browser_mode": "ego", "browser_auth": "public"})
            assert result == {"state": "ready", "name": "FixtureCurie"}
            [(status, result)] = captured
        else:
            status, result = preflight({"task": "Verify", "provider": "claude", "model": model,
                                        "standalone": standalone, "parent": "FixtureParent", "dir": str(tmp_path),
                                        "tools": {"browser_mode": "ego", "browser_auth": "public"}})
    if not standalone and sandbox == "on":
        assert status == 400 and "sandbox enabled" in result["error"]
        return
    assert status == 200 and result["ok"] and result["standalone"] is standalone
    argv = result["argv"]
    assert argv[0] == str(launcher) and ("--standalone" in argv) is standalone
    spec = child_tools.normalize(tools=child_tools.parse_cli([value for flag, value in zip(argv, argv[1:])
                                                              if flag == "--tools"]))
    assert spec["tools"]["browser_profile"] == profile["id"]

    # Run the launcher's real tool-plan and pane command with synthetic interop and Claude.
    adapter = tmp_path / "policy_fixture.py"
    adapter.write_text("""import os, sys
from hooks import child_tools

child_tools.ego_on_wsl = lambda: True
child_tools._require_ego_binary = lambda home=None: os.environ['FIXTURE_PE']
child_tools._ego_profiles = lambda path: [{'id': 'Profile 5'}]
sys.executable = os.environ['FIXTURE_SHIM_EXEC']
raise SystemExit(child_tools.main(sys.argv[1:]))
""")
    shell = _executable(tmp_path / "shell", '#!/bin/sh\nexec /bin/bash -c "$2"\n')
    shim_exec = _executable(tmp_path / "Windows Fixture", '#!/bin/sh\nprintf "%s\\n" "$@"\n')
    claude = _executable(tmp_path / "claude", '''#!/bin/sh
test "$(command -v ego-browser)" = "$AGENTSTACK_EGO_SHIM_DIR/ego-browser" || exit 1
printf '%s\n' "$AGENTSTACK_EGO_SHIM_DIR" "$@"
ego-browser --version
''')
    _executable(tmp_path / "cleanup-child-agent.sh", "#!/bin/sh\nexit 0\n")
    source = launcher.read_text()
    functions = [name + "() {" + source.split(f"\n{name}() {{", 1)[1].split("\n}\n", 1)[0] + "\n}\n"
                 for name in ("claude_tools_plan", "claude_child_launch_command")]
    driver = (''.join(functions) + 'python3() { "$FIXTURE_PYTHON" "$FIXTURE_POLICY" "$@"; }\n'
              'claude_tools_plan || exit 1\neval "$(claude_child_launch_command)"')
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "CHILD_SHELL": str(shell),
           "PYTHONPATH": str(launcher.parents[1]), "PYTHONDONTWRITEBYTECODE": "1",
           "HOOKS_DIR": str(launcher.parent), "AGENTSTACK_HOOKS_DIR": str(tmp_path),
           "RUNTIME_DIR": str(tmp_path / "runtime"), "WORK_DIR": str(tmp_path),
           "CLAUDE_CHILD_BIN": str(claude), "AGENTSTACK_CHILD_SANDBOX": sandbox,
           "STANDALONE": "true" if standalone else "false",
           "CHILD_TOOLS_SPEC": json.dumps(spec, separators=(",", ":")),
           "FIXTURE_PYTHON": child_tools.sys.executable, "FIXTURE_POLICY": str(adapter),
           "FIXTURE_PE": str(binary), "FIXTURE_SHIM_EXEC": str(shim_exec)}
    output = subprocess.check_output(["/bin/bash", "-c", driver], env=env, text=True, timeout=10).splitlines()
    shim_dir = Path(output[0])
    assert shim_dir.parent == tmp_path / "runtime" / "child-agents"
    assert not shim_dir.exists()
    assert output[-3:] == ["ego-exec", str(binary), "--version"]
    settings = [json.loads(value) for flag, value in zip(output, output[1:]) if flag == "--settings"]
    sandbox_settings = [setting.get("sandbox", {}) for setting in settings]
    if standalone:
        assert not any(config.get("enabled") for config in sandbox_settings)
    else:
        assert {"enabled": sandbox == "on"} in sandbox_settings


def test_managed_shim_is_private_and_only_added_to_selected_child_path(wsl_ego, tmp_path, monkeypatch):
    binary, _, _, _ = wsl_ego
    profile_calls = []

    def profiles(verified_binary):
        profile_calls.append(verified_binary)
        return [{"id": "Profile 5"}]

    monkeypatch.setattr(child_tools, "_ego_profiles", profiles)
    # The synthetic interpreter shows exactly what the executable shim forwards.
    interpreter = _executable(tmp_path / "Python With Spaces", '#!/bin/sh\nprintf "%s\\n" "$@"\ncat\n')
    monkeypatch.setattr(child_tools.sys, "executable", str(interpreter))
    runtime = tmp_path / "Runtime With Spaces"
    off = child_tools.normalize(tools={"browser_mode": "off"})
    assert child_tools.prepare_ego_shim(off, runtime, provider="claude", sandbox="off") == ""
    with pytest.raises(child_tools.ToolsError, match="sandbox enabled"):
        child_tools.prepare_ego_shim(_ego_spec(), runtime, provider="claude", sandbox="on")
    assert not runtime.exists()
    shim_dir = Path(child_tools.prepare_ego_shim(_ego_spec(), runtime, provider="claude", sandbox="off"))
    assert profile_calls == [str(binary)]
    assert stat.S_IMODE(shim_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE((shim_dir / "ego-browser").stat().st_mode) == 0o700

    shell = _executable(tmp_path / "isolated-shell", '#!/bin/sh\nexec /bin/bash -c "$2"\n')
    claude = _executable(tmp_path / "claude", """#!/bin/sh
if command -v ego-browser; then
    printf 'console.log("公開用")\n' | ego-browser nodejs 'a b' '$argument'
fi
""")
    _executable(tmp_path / "cleanup-child-agent.sh", "#!/bin/sh\nexit 0\n")
    launcher = (Path(child_tools.__file__).with_name("spawn_child.sh")).read_text()
    scrub_path = launcher.split('\nif [[ "${AGENTSTACK_FRESH_CLIENT_CONTEXT', 1)[0]
    function = launcher.split("\nclaude_child_launch_command() {", 1)[1].split("\n}\n", 1)[0]
    driver = scrub_path + "\nclaude_child_launch_command() {" + function + "\n}\neval \"$(claude_child_launch_command)\""
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path / "home"), "CHILD_SHELL": str(shell),
           "CLAUDE_CHILD_BIN": str(claude), "AGENTSTACK_HOOKS_DIR": str(tmp_path)}
    assert subprocess.check_output(["/bin/bash", "-c", driver], env=env, text=True) == ""
    nested = {**env, "PATH": f"{shim_dir}:{env['PATH']}", "AGENTSTACK_EGO_SHIM_DIR": str(shim_dir)}
    assert subprocess.check_output(["/bin/bash", "-c", driver], env=nested, text=True) == ""
    selected = subprocess.check_output(["/bin/bash", "-c", driver],
                                       env={**env, "CLAUDE_CHILD_EGO_BIN_DIR": str(shim_dir)}, text=True)
    assert selected.splitlines() == [str(shim_dir / "ego-browser"), "-B", child_tools.__file__, "ego-exec",
                                     str(binary), "nodejs", "a b", "$argument", 'console.log("公開用")']
    assert not shim_dir.exists()


def test_wsl_shim_refreshes_interop_on_exec_failure(wsl_ego, tmp_path, monkeypatch):
    binary, anchor, stale, invalidated = wsl_ego
    fresh = tmp_path / "fresh_interop"
    anchor["interop_env"] = lambda: {"WSL_INTEROP": str(fresh if invalidated else stale)}
    calls = []

    def execve(path, argv, env):
        calls.append((path, argv, env["WSL_INTEROP"]))
        if len(calls) == 1:
            raise OSError("stale socket")
        raise SystemExit(0)

    monkeypatch.setattr(child_tools.os, "execve", execve)
    with pytest.raises(SystemExit) as exit_info:
        child_tools._exec_ego_shim(str(binary), ["nodejs", "-e", 'console.log("日本語")'])
    assert exit_info.value.code == 0
    assert calls == [(str(binary), [str(binary), "nodejs", "-e", 'console.log("日本語")'], str(socket))
                     for socket in (stale, fresh)]
    assert invalidated == [str(stale)]


def test_wsl_disappeared_profile_does_not_create_a_shim(wsl_ego, tmp_path, monkeypatch):
    monkeypatch.setattr(child_tools, "_ego_profiles", lambda binary: [])
    with pytest.raises(child_tools.ToolsError, match="ego_profile_missing"):
        child_tools.prepare_ego_shim(_ego_spec(), tmp_path, provider="claude", sandbox="off")
    assert not (tmp_path / "child-agents").exists()
