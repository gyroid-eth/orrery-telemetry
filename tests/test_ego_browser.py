"""ego lite: one browser, explicit profile, no prompt-line workaround."""
from __future__ import annotations

import http.client
import json
import os
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from dashboard import mobile_input, server
from dashboard.mobile_spawn import MobileSpawn
from hooks import child_tools, claude_chrome_policy, harness_child
from _dashboard_http_fixture import dashboard_http_fixture, install_offline_quotas
from test_mobile_relay import serving


@pytest.mark.parametrize(("profile", "valid"), [
    ("a", True), ("Profile 1", True), ("a" * 64, True), ("a" * 65, False), ("", False),
    *[("a" + char + "b", False) for char in (",", "'", '"', "\\", "\x00", "\n", "\x1f")],
])
def test_profile_id_boundaries_match_across_inputs(profile, valid):
    assert bool(child_tools.PROFILE_ID_RE.fullmatch(profile)) == valid
    assert bool(server._browser_profile_entry({"id": profile})) == valid
    assert mobile_input._valid_browser_choice("ego", {"browser_profile": profile}) == valid


def test_ego_requires_mode_and_accepts_profile_id():
    spec = child_tools.normalize(None, {
        "browser_mode": "ego", "browser_auth": "public", "browser_profile": "Profile 5"})
    assert spec["tools"] == {
        "browser_mode": "ego", "browser_auth": "public", "browser_profile": "Profile 5"}
    with pytest.raises(child_tools.ToolsError):
        child_tools.normalize(None, {"browser_mode": "off", "browser_auth": "public"})
    with pytest.raises(child_tools.ToolsError):
        child_tools.normalize(None, {"browser_mode": "ego", "browser_profile": "two, ids"})


def test_ego_prompt_passes_profile_only_when_creating_the_task_space():
    spec = child_tools.normalize(None, {"browser_mode": "ego", "browser_profile": "Profile 5"})
    text = child_tools.prompt_text(spec, "claude")
    assert "profile id Profile 5" in text
    space = '"orrery/<child>/<slug>"'
    create = f'await taskSpace({space}, {{profileId: "Profile 5"}});'
    finish = f'await taskSpace({space}); await task.finish({{ keep: [] }});'
    assert create in text
    assert finish in text
    assert text.index(create) < text.index(finish)
    assert "Always pass profileId" not in text
    assert "do not use" not in text.lower()
    assert "ego-browser nodejs" in text
    other = child_tools.prompt_text(child_tools.normalize(None, {"browser_mode": "off"}), "claude")
    assert "ego" not in other.lower()


@pytest.mark.parametrize("provider", ["claude", "codex", "dsh", "hermes"])
def test_ego_prompt_runs_scripts_from_stdin_instead_of_the_runtime_dir(provider):
    """The first ego step must not need a write outside the workspace.

    dsh's default workspace-write lets a child write only the session
    workspace (and temporary areas), so a script under $DSH_HOME asks for
    approval before the first page is read. Every harness can pipe the script
    on stdin, so the instruction never names an out-of-workspace file.
    """
    text = child_tools.prompt_text(_ego_spec(), provider)
    assert "nodejs <<'EOF'" in text
    assert "Write no script file" in text
    assert "runtime dir" not in text.lower()
    assert "< <file>" not in text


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
    monkeypatch.setattr(child_tools, "_temporary_browser_runtime", lambda *_: (None, []))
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
    assert child_tools.prepare_ego_shim(_ego_spec(), tmp_path, provider="claude", sandbox="off") is None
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
        "interop_env": lambda *, interactive=False: {**os.environ, "WSL_INTEROP": str(socket)},
        "invalidate_interop": invalidated.append,
        "_windows_system_program": lambda name: None,
    }
    monkeypatch.setattr(child_tools, "_ego_wsl_anchor", lambda: anchor)
    binary = _pe(tmp_path / "Program Files" / "ego-browser.exe")
    monkeypatch.setattr(child_tools, "_EGO_WINDOWS_PATH", binary)
    monkeypatch.setattr(child_tools.shutil, "which", lambda name: None)
    child_tools._EGO_CACHE.clear()
    child_tools._WINDOWS_LINUX_PATH_CACHE.clear()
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
    anchor["interop_env"] = lambda *, interactive=False: {"WSL_INTEROP": str(fresh if invalidated else stale)}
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

    def interop_unavailable(*, interactive=False):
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


@pytest.mark.parametrize(("harness", "key", "sandbox", "allowed"), [
    ("claude", "claude-code", "off", True),
    ("codex", "codex", "read-only", True),
    ("codex", "codex", "workspace-write", True),
    ("codex", "codex", "danger-full-access", True),
    ("dsh", "dsh", "auto-review", True),
    ("dsh", "dsh", "workspace-write", True),
    ("dsh", "dsh", "danger-full-access", True),
    ("hermes", "hermes", "inherit", False),
    ("hermes", "hermes", "local", True),
    ("gemini", "antigravity", "inherit", False),
    ("gemini", "antigravity", "on", False),
    ("gemini", "antigravity", "off", True),
])
def test_wsl_spawn_preflight_matches_catalog_policy(wsl_ego, monkeypatch, tmp_path, harness, key, sandbox, allowed):
    profile = {"id": "Profile 5", "name": "Public"}
    monkeypatch.setattr(server, "_child_tools_module", lambda: child_tools)
    monkeypatch.setattr(server, "_ego_launch_sandboxes", lambda **_: {key: sandbox})
    monkeypatch.setattr(server, "_browser_prefs", lambda: {"public_profile": profile, "login_profiles": []})
    monkeypatch.setattr(child_tools, "browser_profiles", lambda *, strict: [profile])
    monkeypatch.setattr(child_tools, "ego_state", lambda home=None: {"state": "ready"})
    spec = _ego_spec()
    reason = child_tools.ego_harness_reason(harness, sandbox=sandbox)
    assert bool(reason) is not allowed
    args, error = server._spawn_tools_args(spec, harness, False, "")
    assert (bool(args), error) == (allowed, reason or None)
    modes = child_tools.launch_browser_modes({}, home=tmp_path, ego_sandboxes={key: sandbox})
    assert ("ego" in modes[key]) is allowed


@pytest.mark.parametrize("legacy,sandbox,standalone,allowed,reason", [
    (True, "off", False, True, ""), (True, "on", False, False, "sandbox enabled"),
    (True, "on", True, True, ""), (False, "off", False, False, "managed launch"),
    (False, "on", True, False, "managed launch"),
])
def test_wsl_catalog_and_claude_launch_modes(wsl_ego, monkeypatch, tmp_path, legacy, sandbox,
                                           standalone, allowed, reason):
    monkeypatch.setattr(child_tools, "ego_state", lambda home=None: {"state": "ready"})
    monkeypatch.setattr(child_tools, "_temporary_browser_runtime", lambda *_: (None, []))
    unavailable = {}
    modes = child_tools.launch_browser_modes({}, home=tmp_path, unavailable=unavailable,
                                             legacy_new_spawn=legacy, sandbox=sandbox, standalone=standalone)
    assert ("ego" in modes["claude-code"]) is allowed
    # Codex and dsh follow the managed launch, not a narrower sandbox.
    for key in ("codex", "dsh"):
        assert ("ego" in modes[key]) is legacy
    assert all("ego" not in modes[key] for key in ("hermes", "antigravity"))
    assert reason in unavailable["ego"]["reason"]
    assert unavailable["ego"]["harness_reasons"]["hermes"]
    with pytest.raises(child_tools.ToolsError, match="managed launch"):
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


def test_roster_does_not_wait_for_windows(wsl_ego, monkeypatch):
    _, anchor, socket, _ = wsl_ego
    now, answer, desktop, looks = [1000.0], threading.Event(), [], []

    def interop_env(*, interactive=False):
        looks.append(1)
        assert answer.wait(10)
        if not desktop:
            raise OSError("no desktop")
        return {**os.environ, "WSL_INTEROP": str(socket)}

    anchor["interop_env"] = interop_env
    monkeypatch.setattr(server, "_child_tools_module", lambda: child_tools)
    monkeypatch.setattr(server, "_child_sandbox_mode", lambda: "off")
    monkeypatch.setattr(server.codex_models, "read_launcher_setting", lambda key, **_: None)
    monkeypatch.setattr(child_tools, "native_codex_config", lambda **_: {})
    monkeypatch.setattr(child_tools, "_windows_browser_npx", lambda: {"command": "/fixture/node.exe", "args": []})
    monkeypatch.setattr(child_tools.subprocess, "run",
                        lambda argv, **_: subprocess.CompletedProcess(argv, 0, "ego-browser 1.2.3\r\n", ""))
    monkeypatch.setattr(server, "_managed_personal_catalog", lambda *args, **kwargs: {"status_by_harness": {}})
    monkeypatch.setattr(server, "_WSL_BROWSER_MODES_CACHE", {}, raising=False)
    monkeypatch.setattr(server, "time", SimpleNamespace(**{**vars(time), "monotonic": lambda: now[0]}))

    def roster():
        """The dsh browser modes in the roster, or None if it had to wait."""
        said = []
        reader = threading.Thread(target=lambda: said.append(server._permission_browser_catalog()[0].get("dsh")), daemon=True)
        reader.start()
        reader.join(3)
        return said[0] if said else "waited"

    def settles(check):
        end = time.time() + 5
        while not check(roster() or []) and time.time() < end:
            time.sleep(.01)
        return check(roster() or [])

    try:
        assert [roster() for _ in range(3)] == [None] * 3
        end = time.time() + 5
        while not looks and time.time() < end:
            time.sleep(.01)
        assert len(looks) == 1  # One look at a time.
        answer.set()
        assert settles(lambda modes: "off" in modes and not {"personal", "ego"} & set(modes))
        answer.clear()
        desktop.append(True)  # A WSL terminal was opened from the Windows desktop.
        child_tools._EGO_CACHE.clear()
        now[0] += 16
        assert "ego" not in roster()  # The last answer, at once.
        answer.set()
        assert settles(lambda modes: {"personal", "ego"} <= set(modes))
    finally:
        answer.set()


@pytest.mark.parametrize("child_sandbox", ["off", "on"])
def test_wsl_catalog_distinguishes_standalone_and_parented_policies(wsl_ego, monkeypatch, child_sandbox):
    monkeypatch.setattr(server, "_child_tools_module", lambda: child_tools)
    monkeypatch.setattr(server, "_child_sandbox_mode", lambda: child_sandbox)
    monkeypatch.setattr(server.codex_models, "read_launcher_setting", lambda key, **_: None)
    monkeypatch.setattr(child_tools, "native_codex_config", lambda **_: {})
    monkeypatch.setattr(child_tools, "ego_state", lambda home=None: {"state": "ready"})
    monkeypatch.setattr(server, "_browser_prefs", lambda: {"personal_browser": "chrome",
                                                          "public_profile": None, "login_profiles": []})
    monkeypatch.setattr(server, "_personal_browser_status", lambda *args, **kwargs: {})
    monkeypatch.setattr(server, "_browser_probe", lambda cache, key, probe, allow_cached, unknown: probe())

    modes, unavailable, _ = server._permission_browser_catalog()
    assert "ego" in modes["dsh"] and "ego" in modes["codex"]
    for standalone in (True, False):
        options, reasons = server._browser_control_options(
            "claude-code", modes, unavailable, {}, standalone=standalone)
        assert ("ego" in options) == (standalone or child_sandbox == "off")
        if "ego" not in options:
            assert "sandbox" in reasons["ego"]["reason"]
    ego = server._spawn_browser_catalog()["browser"]["ego"]
    # Standalone: Antigravity has no managed interactive launch and Hermes has
    # no parent, while Codex and dsh now follow the default sandbox.
    assert set(ego["harness_reasons"]) == {"hermes", "antigravity"}
    expected = set() if child_sandbox == "off" else {"claude-code", "hermes", "antigravity"}
    assert set(ego["parented_harness_reasons"]) == expected
    assert ego["hermes_full_access_reason"] == ""
    assert "managed local Hermes terminal backend" in ego["hermes_workspace_reason"]
    assert ego["dsh_full_access_reason"] == ""
    assert server._ego_launch_sandboxes(standalone=False, dsh_approval_mode="danger-full-access")["dsh"] == "danger-full-access"


@pytest.mark.parametrize(("kind", "standalone_sandbox", "allowed"), [
    ("hermes", "off", False), ("antigravity", "inherit", False),
    ("antigravity", "on", False), ("antigravity", "off", True),
])
def test_wsl_permission_options_respect_top_level_policy(wsl_ego, monkeypatch, kind, standalone_sandbox, allowed):
    monkeypatch.setattr(server, "_child_tools_module", lambda: child_tools)
    monkeypatch.setattr(server, "_child_sandbox_mode", lambda: "off")
    monkeypatch.setattr(server.codex_models, "read_launcher_setting", lambda key, **_:
                        standalone_sandbox if key == "AGENTSTACK_GEMINI_STANDALONE_SANDBOX" else None)
    catalog = ({kind: ["off", "ego"]}, {}, {})
    options, reasons = server._browser_control_options(kind, *catalog, standalone=True)
    assert ("ego" in options) == allowed
    if not allowed:
        assert reasons["ego"]["reason"]
    assert "ego" in server._browser_control_options(kind, *catalog)[0]


def test_wsl_mobile_keeps_standalone_ego_policy_for_native_harnesses():
    source = {"providers": [{"id": "strata", "models": [{"id": "fixture"}], "harnesses": [
        {"id": key, "available": True} for key in ("dsh", "hermes")]}], "dirs": ["/fixture"],
        "browser_modes": {"dsh": ["off"], "hermes": ["off"]}, "browser": {"ego": {
            "harness_reasons": {"hermes": "requires local terminal", "dsh": "requires full access"},
            "parented_harness_reasons": {"dsh": "requires full access"}, "dsh_full_access_reason": "",
        }}}
    model, = MobileSpawn(lambda: source, None, None).catalog("fixture", configurable=True)["models"]
    routes = {route["id"]: route for route in model["harnesses"]}
    assert routes["dsh"]["browser_modes"] == routes["hermes"]["browser_modes"] == ["off"]
    assert "Full access in Desktop" in routes["dsh"]["browser_ego_reason"]
    assert "parent agent in Desktop" in routes["hermes"]["browser_ego_reason"]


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


@pytest.mark.parametrize("replacement", [None, "symlink", "directory", "file"])
def test_managed_shim_is_private_and_only_added_to_selected_child_path(wsl_ego, tmp_path, monkeypatch, replacement):
    binary, _, _, _ = wsl_ego
    profile_calls = []

    def profiles(verified_binary):
        profile_calls.append(verified_binary)
        return [{"id": "Profile 5"}]

    monkeypatch.setattr(child_tools, "_ego_profiles", profiles)
    # The synthetic interpreter shows exactly what the executable shim forwards.
    python = sys.executable
    interpreter = _executable(tmp_path / "Python With Spaces", '#!/bin/sh\nprintf "%s\\n" "$@"\ncat\n')
    monkeypatch.setattr(child_tools.sys, "executable", str(interpreter))
    runtime = tmp_path.resolve() / "Runtime With Spaces"
    off = child_tools.normalize(tools={"browser_mode": "off"})
    assert child_tools.prepare_ego_shim(off, runtime, provider="claude", sandbox="off") is None
    with pytest.raises(child_tools.ToolsError, match="sandbox enabled"):
        child_tools.prepare_ego_shim(_ego_spec(), runtime, provider="claude", sandbox="on")
    assert not runtime.exists()
    shim = child_tools.prepare_ego_shim(_ego_spec(), runtime, provider="claude", sandbox="off")
    shim_dir = Path(shim.path)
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
    launcher_path = Path(child_tools.__file__).with_name("spawn_child.sh")
    launcher = launcher_path.read_text()
    scrub_path = launcher.split('\n_ags_bin_lib=', 1)[0]
    function = launcher.split("\nclaude_child_launch_command() {", 1)[1].split("\n}\n", 1)[0]
    driver = tmp_path / "launch.sh"
    driver.write_text(scrub_path + "\nclaude_child_launch_command() {" + function
                      + "\n}\neval \"$(claude_child_launch_command)\"")
    (tmp_path / 'ego_launch_environment.sh').symlink_to(launcher_path.with_name('ego_launch_environment.sh'))
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path / "home"), "CHILD_SHELL": str(shell),
           "CLAUDE_CHILD_BIN": str(claude), "AGENTSTACK_HOOKS_DIR": str(tmp_path),
           "HOOKS_DIR": str(launcher_path.parent), "AGENTSTACK_PYTHON": python}
    assert subprocess.check_output(["/bin/bash", driver], env=env, text=True) == ""
    nested = {**env, "PATH": f"{shim_dir}:{shim_dir}:{env['PATH']}", "AGENTSTACK_EGO_SHIM_DIR": str(shim_dir)}
    assert subprocess.check_output(["/bin/bash", driver], env=nested, text=True) == ""
    if replacement == "file":
        (shim_dir / "ego-browser").rename(shim_dir / "original")
        outside = _executable(shim_dir / "ego-browser", "do not run or delete this")
    elif replacement:
        shim_dir.rename(runtime / "original")
        target = runtime / "outside" if replacement == "symlink" else shim_dir
        outside = _executable(target / "ego-browser", "do not run or delete this")
        if replacement == "symlink":
            shim_dir.symlink_to(target, target_is_directory=True)
    identity = f"{shim.device}:{shim.inode}:{shim.file_device}:{shim.file_inode}"
    result = subprocess.run(["/bin/bash", driver],
                            env={**env, "CLAUDE_CHILD_EGO_BIN_DIR": shim.path,
                                 "CLAUDE_CHILD_EGO_RECEIPT": f"{identity} {shim.path}"},
                            capture_output=True, text=True, timeout=10)
    if replacement:
        assert result.returncode == 1 and "ego_shim_path" in result.stderr
        assert not result.stdout
        assert outside.read_text() == "do not run or delete this"
        return
    assert result.returncode == 0, result.stderr
    selected = result.stdout
    assert selected.splitlines() == [str(shim_dir / "ego-browser"), "-B", child_tools.__file__, "ego-exec",
                                     str(binary), "nodejs", "a b", "$argument", 'console.log("公開用")']
    assert not shim_dir.exists()


def test_wsl_shim_refreshes_interop_on_exec_failure(wsl_ego, tmp_path, monkeypatch):
    binary, anchor, stale, invalidated = wsl_ego
    fresh = tmp_path / "fresh_interop"
    anchor["interop_env"] = lambda *, interactive=False: {"WSL_INTEROP": str(fresh if invalidated else stale)}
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


@pytest.mark.parametrize("parent_link", [False, True])
def test_relay_rejects_links_even_to_the_same_socket(wsl_ego, monkeypatch, parent_link):
    binary, *_ = wsl_ego
    with tempfile.TemporaryDirectory() as tmp, socket.socket(socket.AF_UNIX) as listener:
        folder = Path(tmp) / "sockets"
        folder.mkdir(mode=0o700)
        monkeypatch.setattr(child_tools, "_INTEROP_DIR", str(folder))
        path = folder / "2_interop"
        listener.bind(str(path))
        identity = child_tools._interop_id(str(path))
        assert identity and child_tools._alternate_sockets(None, time.monotonic() + 2)
        target = folder if parent_link else path
        target.rename(target.with_name("real"))
        target.symlink_to("real")
        assert child_tools._interop_id(str(path)) is None
        assert not child_tools._alternate_sockets(None, time.monotonic() + 2)
        monkeypatch.setattr(os, "execve", lambda *_: pytest.fail("followed a link"))
        with pytest.raises(child_tools.EgoError, match="ego_relay"):
            child_tools._exec_ego_shim(str(binary), ["--version"], json.dumps([str(path), *identity]))


@pytest.mark.parametrize("expire", [False, True])
def test_relay_limits_enumeration_and_attempts(tmp_path, monkeypatch, expire):
    monkeypatch.setattr(child_tools, "_INTEROP_DIR", str(tmp_path))
    scanned = []

    def entries():
        for i in range(1000):
            scanned.append(i)
            yield SimpleNamespace(name=f"{i}_interop")

    monkeypatch.setattr(child_tools.os, "scandir", lambda fd: closing(entries()))
    monkeypatch.setattr(child_tools, "_interop_socket", lambda fd, name: (len(scanned), name))
    monkeypatch.setattr(child_tools, "time", SimpleNamespace(monotonic=lambda: len(scanned)))
    candidates = child_tools._alternate_sockets(None, 2 if expire else 1000)
    assert len(scanned) == (2 if expire else 64)
    assert [row[0] for row in candidates] == ([] if expire else [64, 63, 62, 61])


@pytest.mark.parametrize("available", [True, False])
def test_relay_fallback_binds_only_the_verified_desktop(wsl_ego, tmp_path, monkeypatch, available):
    binary, anchor, origin, invalidated = wsl_ego
    paths = [str(origin), "other-user", "other-session", "service", "matching"]
    identities = {path: (1, i, 3) for i, path in enumerate(paths)}
    monkeypatch.setattr(child_tools, "_interop_id", identities.get)
    anchor["_powershell"] = lambda: "powershell"
    monkeypatch.setattr(child_tools, "_alternate_sockets",
                        lambda *_: [(-i, path, identities[path]) for i, path in enumerate(paths[1:])])
    calls = []

    def run(argv, *, env, timeout, **kw):
        assert 0 < timeout <= 3
        path = env["WSL_INTEROP"]
        if argv[0] == "powershell":
            sid = "S-1-5-22" if path == "other-user" else "S-1-5-11"
            session = {"other-session": 3, "service": 0}.get(path, 2)
            return subprocess.CompletedProcess(argv, 0, f"{sid}\r\n{session}\r\n", "")
        assert argv[0] == str(binary) and "await profiles()" in argv[-1]
        calls.append(path)
        if path == "matching" and available:
            return subprocess.CompletedProcess(argv, 0, '[{"id":"Profile 5"}]', "")
        return subprocess.CompletedProcess(argv, 10, "", "medium-integrity relay failed. cannot enable SE_IMPERSONATE (0x514)")

    monkeypatch.setattr(subprocess, "run", run)
    if not available:
        with pytest.raises(child_tools.EgoError, match="non-elevated Windows terminal"):
            child_tools.browser_profiles(strict=True)
    else:
        shim = child_tools.prepare_ego_shim(_ego_spec(), tmp_path, provider="claude", sandbox="off",
                                            standalone=True, managed_resume=True)
        try:
            command = shlex.split((Path(shim.path) / "ego-browser").read_text().splitlines()[1])
            argv = command[command.index("ego-exec-bound") - 1:-1] + ["nodejs", "-e", "one action"]
            executed = []

            def execute(exe, args, env):
                executed.append((env["WSL_INTEROP"], args))
                raise SystemExit(0)

            monkeypatch.setattr(os, "execve", execute)
            with pytest.raises(SystemExit):
                child_tools.main(argv)
            identities["matching"] = (1, 4, 99)
            assert child_tools.main(argv) == 1
            assert executed == [("matching", [str(binary), "nodejs", "-e", "one action"])]
        finally:
            child_tools.discard_ego_shim(shim)
    assert calls == [str(origin), "matching"] and not invalidated


@pytest.mark.parametrize("code, error", [(10, "different error (0x514)"),
                                        (1, "medium-integrity relay failed. cannot enable SE_IMPERSONATE (0x514)")])
def test_other_ego_errors_do_not_search_desktops(wsl_ego, monkeypatch, code, error):
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, code, "", error))
    with pytest.raises(child_tools.EgoError, match="ego_not_running"):
        child_tools.browser_profiles(strict=True)


def test_wsl_disappeared_profile_does_not_create_a_shim(wsl_ego, tmp_path, monkeypatch):
    monkeypatch.setattr(child_tools, "_ego_profiles", lambda binary: [])
    with pytest.raises(child_tools.ToolsError, match="ego_profile_missing"):
        child_tools.prepare_ego_shim(_ego_spec(), tmp_path, provider="claude", sandbox="off")
    assert not (tmp_path / "child-agents").exists()


@pytest.mark.parametrize(("provider", "sandbox"), [
    ("claude", "off"),
    ("codex", "danger-full-access"),
    ("dsh", "danger-full-access"),
    ("hermes", "local"),
])
@pytest.mark.parametrize("resume", [False, True], ids=["spawn", "resume"])
@pytest.mark.parametrize("tamper", [False, True], ids=["intact", "receipt-tampered"])
def test_wsl_ego_pane_prepares_and_cleans_up_its_own_shim(wsl_ego, tmp_path, monkeypatch,
                                                       provider, sandbox, resume, tamper):
    binary, _, _, _ = wsl_ego
    runtime = tmp_path.resolve() / "private runtime"
    shim_exec = _executable(tmp_path / "fixture python", '#!/bin/sh\nprintf "%s\\n" "$@"\n')
    adapter = tmp_path / "policy fixture.py"
    adapter.write_text(
        "import os, sys\n"
        "from pathlib import Path\n"
        "from hooks import child_tools\n"
        "child_tools.ego_on_wsl = lambda: True\n"
        "child_tools._require_ego_binary = lambda: os.environ['FIXTURE_PE']\n"
        "child_tools._ego_profiles = lambda _: [{'id': 'Profile 5'}]\n"
        "sys.executable = os.environ['FIXTURE_SHIM_EXEC']\n"
        "if sys.argv[1] == 'ego-verify' and os.environ['FIXTURE_TAMPER']:\n"
        "    shim = Path(sys.argv[3].partition(' ')[2])\n"
        "    shim.rename(shim.with_suffix('.original'))\n"
        "    shim.symlink_to(os.environ['FIXTURE_TAMPER'], target_is_directory=True)\n"
        "raise SystemExit(child_tools.main(sys.argv))\n")
    monkeypatch.setattr(child_tools, "__file__", str(adapter))
    monkeypatch.setattr(child_tools, "_require_ego_binary", lambda: str(binary))
    monkeypatch.setattr(child_tools, "_ego_profiles", lambda _: [{"id": "Profile 5"}])
    prefix = child_tools.ego_shell_prefix(
        _ego_spec(), runtime, provider=provider, sandbox=sandbox, managed_resume=resume)
    assert not runtime.exists()
    outside = tmp_path / "outside"
    if tamper:
        _executable(outside / "ego-browser", "do not run or delete this")
    command = prefix + 'test "$(command -v ego-browser)" = "$AGENTSTACK_EGO_SHIM_DIR/ego-browser" && ego-browser --version'
    result = subprocess.run(
        ["/bin/bash", "-uc", command], capture_output=True, text=True, timeout=10,
        env={"PATH": os.defpath, "PYTHONPATH": str(Path(server.__file__).resolve().parents[1]),
             "PYTHONDONTWRITEBYTECODE": "1", "FIXTURE_PE": str(binary), "FIXTURE_SHIM_EXEC": str(shim_exec),
             "FIXTURE_TAMPER": str(outside) if tamper else ""})
    if tamper:
        assert result.returncode == 1 and "ego_shim_path" in result.stderr
        assert not result.stdout
        assert (outside / "ego-browser").read_text() == "do not run or delete this"
        return
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-3:] == ["ego-exec", str(binary), "--version"]
    assert list((runtime / "child-agents").iterdir()) == []


def test_wsl_antigravity_resume_replaces_inherited_shim(wsl_ego, tmp_path, monkeypatch):
    monkeypatch.setattr(child_tools, "_ego_profiles", lambda _: [{"id": "Profile 5"}])
    old = str(tmp_path / "parent")
    selected = child_tools.prepare_ego_shim(
        _ego_spec(), tmp_path.resolve(), provider="antigravity", sandbox="off", managed_resume=True)
    try:
        env = {"PATH": old + ":" + old + ":/usr/bin:" + old,
               "AGENTSTACK_EGO_SHIM_DIR": old, "WSL_INTEROP": "/run/WSL/fixture"}
        child_env = child_tools.ego_launch_environment(env, selected)
        assert child_env["PATH"] == selected.path + ":/usr/bin"
        assert child_env["AGENTSTACK_EGO_SHIM_DIR"] == selected.path
        assert child_env["WSL_INTEROP"] == env["WSL_INTEROP"]
        assert child_tools.ego_launch_environment(env, keep_interop=True) == {
            "PATH": "/usr/bin", "WSL_INTEROP": "/run/WSL/fixture"}
        assert child_tools.ego_launch_environment(env) == {"PATH": "/usr/bin"}
        assert child_tools.ego_launch_environment(child_env) == {"PATH": "/usr/bin"}
    finally:
        child_tools.discard_ego_shim(selected)
    assert list((tmp_path / "child-agents").iterdir()) == []


def test_wsl_antigravity_resume_checks_ego_before_reopening_mail(wsl_ego, tmp_path, monkeypatch):
    plan = {"standalone": True}
    monkeypatch.setattr(server, "_child_tools_module", lambda: child_tools)
    monkeypatch.setattr(server, "_is_wsl", lambda: True)
    monkeypatch.setattr(server, "_gemini_resume_material", lambda _: (
        {}, {"gemini_launch": plan}, tmp_path / "helper.py", tmp_path, "fixture"))
    monkeypatch.setattr(server, "_gemini_interactive_module", lambda _path: {
        "permission_selection": lambda *args: None,
        "_tool_selection": lambda _: _ego_spec(),
    })
    monkeypatch.setattr(server, "_ego_launch_sandboxes", lambda **_: {"antigravity": "on"})

    result = server._do_resume_gemini("Fixture", open_terminal=False)

    assert result["ok"] is False
    assert "terminal sandbox to be explicitly off" in result["error"]


@pytest.mark.parametrize(("program", "settings", "sandbox"), [
    ("dsh", {"dsh_approval_mode": "danger-full-access"}, "danger-full-access"),
    ("hermes", {"parent_agent": "Parent", "child_sandbox": False}, "local"),
])
def test_wsl_native_resume_uses_saved_policy_in_launch_command(wsl_ego, tmp_path, monkeypatch, program, settings, sandbox):
    spec = _ego_spec()
    (tmp_path / "input.json").write_text(json.dumps({
        "agent_name": "Fixture", "program": program, "cwd": str(tmp_path),
        "runtime_dir": str(tmp_path), "tools": spec, "resume_session_id": "fixture", **settings,
    }))
    (tmp_path / "launch.json").write_text(json.dumps({
        "argv": ["/fixture/native-cli", "--resume", "fixture"], "cwd": str(tmp_path),
    }))
    seen = []

    def prefix(selection, runtime, **policy):
        seen.append((selection, runtime, policy))
        return "fixture-shim; "

    monkeypatch.setattr(harness_child.child_tools, "ego_on_wsl", lambda: True)
    monkeypatch.setattr(harness_child.child_tools, "ego_shell_prefix", prefix)
    command = harness_child.command(tmp_path, "Fixture")
    assert seen == [(spec, str(tmp_path), {"provider": program, "sandbox": sandbox, "managed_resume": True})]
    assert (child_tools.ego_shell_environment(spec)
            + "(fixture-shim; env /fixture/native-cli --resume fixture);") in command


@pytest.mark.parametrize(("program", "settings"), [
    ("dsh", {"dsh_approval_mode": "danger-full-access"}),
    ("hermes", {"parent_agent": "Parent", "child_sandbox": False}),
])
def test_wsl_ego_prefix_keeps_shim_before_install_bin(tmp_path, monkeypatch, program, settings):
    spec = _ego_spec()
    (tmp_path / "input.json").write_text(json.dumps({
        "agent_name": "Fixture", "program": program, "cwd": str(tmp_path),
        "runtime_dir": str(tmp_path), "tools": spec, "resume_session_id": "fixture",
        **settings,
    }))
    (tmp_path / "launch.json").write_text(json.dumps({
        "argv": ["/bin/sh", "-c", 'printf %s "$PATH"'], "cwd": str(tmp_path),
    }))
    monkeypatch.setattr(harness_child.child_tools, "ego_on_wsl", lambda: True)
    monkeypatch.setattr(harness_child.child_tools, "ego_shell_prefix",
                        lambda *args, **kwargs: 'export PATH="/SHIMDIR:$PATH"; ')
    command = harness_child.command(tmp_path, "Fixture")
    prefix = command.split("; native_rc=$?", 1)[0]
    result = subprocess.run(["/bin/bash", "-c", prefix], capture_output=True, text=True,
                            env={**os.environ, "PATH": "/usr/bin:/bin"}, timeout=10)
    assert result.returncode == 0, result.stderr
    entries = result.stdout.split(os.pathsep)
    assert entries[0] == "/SHIMDIR"
    assert str(Path(harness_child.ROOT) / "bin") in entries


def test_switching_browser_off_removes_the_saved_ego_profile():
    tools = {**_ego_spec()["tools"], "browser_auth": "login"}
    selected = child_tools.change_permission(tools, {"browser_mode": "off"}, {})
    assert child_tools.normalize(tools=selected)["tools"] == {"browser_mode": "off"}


@pytest.mark.parametrize("component", ["child-agents", "runtime", "ancestor"])
def test_wsl_shim_refuses_symlinks_in_runtime_chain(wsl_ego, tmp_path, monkeypatch, component):
    outside = tmp_path / "outside"
    outside.mkdir()
    if component == "ancestor":
        (tmp_path / "alias").symlink_to(outside, target_is_directory=True)
        runtime = tmp_path / "alias" / "runtime"
    else:
        runtime = tmp_path / "runtime"
        if component == "runtime":
            runtime.symlink_to(outside, target_is_directory=True)
        else:
            runtime.mkdir()
            (runtime / "child-agents").symlink_to(outside, target_is_directory=True)
    monkeypatch.setattr(child_tools, "_ego_profiles", lambda _: [{"id": "Profile 5"}])

    with pytest.raises(child_tools.ToolsError, match="ego_shim_path"):
        child_tools.prepare_ego_shim(_ego_spec(), runtime, provider="claude", sandbox="off")

    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("exists", [True, False])
def test_inherited_shim_aliases_are_removed_from_python_and_posix_path(tmp_path, exists):
    shim = tmp_path / "shim with spaces"
    alias = tmp_path / "alias"
    if exists:
        _executable(shim / "ego-browser", '#!/bin/sh\nexit 0\n')
        alias.symlink_to(shim, target_is_directory=True)
    entries = [str(shim), f"{shim}/.", f"{shim}//", f"{shim}/.//."]
    if exists:
        entries.append(str(alias))
    env = {"PATH": ":".join([*entries, os.defpath]), "AGENTSTACK_EGO_SHIM_DIR": str(shim),
           "WSL_INTEROP": "/run/WSL/fixture"}
    assert child_tools.ego_launch_environment(env) == {"PATH": os.defpath}
    helper = Path(child_tools.__file__).with_name("ego_launch_environment.sh")
    result = subprocess.run(["/bin/sh", "-uc", '. "$1"; ags_ego_launch_environment; '
                             'printf "%s\\n" "$PATH"; ! command -v ego-browser', "sh", str(helper)],
                            env=env, capture_output=True, text=True, timeout=5)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == os.defpath


@pytest.mark.parametrize("replacement", ["symlink", "directory"])
@pytest.mark.parametrize("stage", ["mkdir", "open", "write", "discard"])
def test_wsl_shim_rechecks_leaf_identity_before_publish_and_cleanup(wsl_ego, tmp_path, monkeypatch, replacement, stage):
    runtime = tmp_path.resolve() / "runtime"
    parent = runtime / "child-agents"
    target = tmp_path / "outside"
    kept = tmp_path / "original"
    (target / "notice").parent.mkdir(mode=0o700)
    (target / "notice").write_text("leave this unchanged")
    monkeypatch.setattr(child_tools, "_ego_profiles", lambda _: [{"id": "Profile 5"}])

    def replace():
        path, = parent.glob("ego-browser-*")
        path.rename(kept)
        if replacement == "symlink":
            path.symlink_to(target, target_is_directory=True)
            return target
        target.rename(path)
        return path

    if stage == "discard":
        shim = child_tools.prepare_ego_shim(_ego_spec(), runtime, provider="claude", sandbox="off")
        outside = replace()
        with pytest.raises(child_tools.ToolsError, match="ego_shim_path"):
            child_tools.discard_ego_shim(shim)
    else:
        changed = []
        if stage == "mkdir":
            original_mkdir = os.mkdir

            def mkdir(path, *args, **kwargs):
                original_mkdir(path, *args, **kwargs)
                if str(path).startswith("ego-browser-") and kwargs.get("dir_fd") is not None:
                    changed.append(replace())

            monkeypatch.setattr(os, "mkdir", mkdir)
        elif stage == "open":
            original_open = os.open

            def open_file(path, flags, *args, **kwargs):
                if str(path).startswith("ego-browser-") and kwargs.get("dir_fd") is not None:
                    changed.append(replace())
                return original_open(path, flags, *args, **kwargs)

            monkeypatch.setattr(os, "open", open_file)
        else:
            original_chmod = os.fchmod

            def chmod(fd, mode):
                original_chmod(fd, mode)
                changed.append(replace())

            monkeypatch.setattr(os, "fchmod", chmod)
        with pytest.raises(child_tools.ToolsError, match="ego_shim_path"):
            child_tools.prepare_ego_shim(_ego_spec(), runtime, provider="claude", sandbox="off")
        outside, = changed

    assert (outside / "notice").read_text() == "leave this unchanged"
    assert list(outside.iterdir()) == [outside / "notice"]
    assert (kept / "ego-browser").exists() == (stage in {"write", "discard"})


@pytest.mark.skipif(os.uname().sysname != "Linux", reason="the WSL2 creation watch uses Linux inotify")
def test_wsl_shim_rejects_even_an_empty_private_directory_swapped_before_open(wsl_ego, tmp_path, monkeypatch):
    runtime = tmp_path.resolve() / "runtime"
    target = tmp_path / "private replacement"
    target.mkdir(mode=0o700)
    original = tmp_path / "original"
    original_mkdir = os.mkdir
    changed = []

    def mkdir(path, *args, **kwargs):
        original_mkdir(path, *args, **kwargs)
        if str(path).startswith("ego-browser-") and kwargs.get("dir_fd") is not None:
            child = runtime / "child-agents" / path
            child.rename(original)
            target.rename(child)
            changed.append(child)

    monkeypatch.setattr(os, "mkdir", mkdir)
    monkeypatch.setattr(child_tools, "_ego_profiles", lambda _: [{"id": "Profile 5"}])

    with pytest.raises(child_tools.ToolsError, match="replaced during creation"):
        child_tools.prepare_ego_shim(_ego_spec(), runtime, provider="claude", sandbox="off")

    swapped, = changed
    assert list(swapped.iterdir()) == list(original.iterdir()) == []


@pytest.mark.skipif(not shutil.which("tmux"), reason="tmux is unavailable")
def test_native_pane_drops_tmux_global_shim_and_interop(tmp_path, monkeypatch):
    result = tmp_path / "pane-env.json"
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "cleanup-child-agent.sh").write_text(":\n")
    monkeypatch.setattr(harness_child, "ROOT", tmp_path)
    emitter = "import json, os, sys; json.dump(dict(os.environ), open(sys.argv[1], 'w'))"
    (tmp_path / "input.json").write_text(json.dumps({"agent_name": "Fixture", "cwd": str(tmp_path)}))
    (tmp_path / "launch.json").write_text(json.dumps({
        "cwd": str(tmp_path), "argv": [sys.executable, "-c", emitter, str(result)],
    }))
    command = harness_child.command(tmp_path, "Fixture")
    shim = str(tmp_path / "parent shim")
    env = {"PATH": f"{shim}:{shim}:{os.defpath}:{shim}", "HOME": str(tmp_path), "SHELL": "/bin/bash",
           "AGENTSTACK_EGO_SHIM_DIR": shim, "WSL_INTEROP": "/run/WSL/fixture"}

    with tempfile.TemporaryDirectory(prefix="ego-tmux-") as directory:
        tmux = [shutil.which("tmux"), "-S", directory + "/socket", "-f", "/dev/null"]
        try:
            subprocess.run([*tmux, "new-session", "-d", "-s", "fixture", command], env=env, check=True, timeout=5)
            for _ in range(100):
                if (tmp_path / "native-exit.status").exists():
                    break
                time.sleep(0.02)
        finally:
            subprocess.run([*tmux, "kill-server"], env=env, capture_output=True, timeout=5)

    captured = json.loads(result.read_text())
    assert "AGENTSTACK_EGO_SHIM_DIR" not in captured and "WSL_INTEROP" not in captured
    assert shim not in captured["PATH"].split(":")


@pytest.mark.parametrize(("program", "settings"), [("dsh", {"dsh_approval_mode": "danger-full-access"}),
                                                   ("hermes", {"parent_agent": "Parent"})])
def test_native_resume_rejects_missing_ego_profile_before_mail_or_tmux(wsl_ego, tmp_path, monkeypatch, program, settings):
    document = {"program": program, "resume_session_id": "fixture-id", **settings}
    spec = _ego_spec()
    forbidden = lambda *args, **kwargs: pytest.fail("preflight must run before resume mutations")
    module = SimpleNamespace(native_tools_selection=lambda *args: spec, begin_resume=forbidden)
    monkeypatch.setattr(server, "_child_resume_module", lambda: module)
    monkeypatch.setattr(server, "_child_tools_module", lambda: child_tools)
    monkeypatch.setattr(server, "_native_resume_material", lambda *args: (
        {"agent_id": 42, "project_key": "fixture"}, {"parent_agent": settings.get("parent_agent")}, document))
    monkeypatch.setattr(server, "_child_sandbox_mode", lambda: "off")
    monkeypatch.setattr(server, "_register_claude_resume", forbidden)
    monkeypatch.setattr(server, "_launch_claude_resume_tmux", forbidden)
    monkeypatch.setattr(server, "_standard_catalog_module", lambda: SimpleNamespace(thin_launcher=lambda: harness_child))
    monkeypatch.setattr(child_tools, "_ego_profiles", lambda _: [])
    monkeypatch.setattr(harness_child, "child_tools", child_tools)

    result = server._do_resume_native("Fixture", program)

    assert result["ok"] is False
    assert result["error"].startswith("ego_profile_missing:")


_EGO_SIGNAL_RUNNER = """
import os, signal, sys
from pathlib import Path
from hooks import child_tools, gemini_interactive
runtime = Path(sys.argv[1])
child_tools.ego_on_wsl = lambda: True
child_tools._require_ego_binary = lambda: '/fixture/ego-browser.exe'
child_tools._ego_profiles = lambda _: [{'id': 'Profile 5'}]
spec = {'tools': {'browser_mode': 'ego', 'browser_profile': 'Profile 5'}}
with gemini_interactive._ego_shim(spec, runtime, standalone=False, managed_resume=False) as shim:
    assert Path(shim.path, 'ego-browser').is_file()
    if sys.argv[2] == 'tmux':
        (runtime / 'ready').touch()
        signal.pause()
    else:
        os.kill(os.getpid(), int(sys.argv[2]))
"""


@pytest.mark.parametrize("signum", [signal.SIGHUP, signal.SIGINT, signal.SIGTERM])
def test_wsl_antigravity_signal_removes_shim(wsl_ego, tmp_path, signum):
    result = subprocess.run([sys.executable, "-B", "-c", _EGO_SIGNAL_RUNNER, str(tmp_path.resolve()), str(int(signum))],
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == -signum, result.stderr
    assert list((tmp_path / "child-agents").iterdir()) == []


@pytest.mark.skipif(not shutil.which("tmux"), reason="tmux is unavailable")
def test_wsl_antigravity_tmux_hangup_removes_shim(tmp_path):
    runtime = tmp_path.resolve()
    env = {"PATH": os.defpath, "HOME": str(runtime), "SHELL": "/bin/bash",
           "PYTHONPATH": str(Path(child_tools.__file__).resolve().parents[1])}
    command = "exec " + shlex.join([sys.executable, "-B", "-c", _EGO_SIGNAL_RUNNER, str(runtime), "tmux"])
    with tempfile.TemporaryDirectory(prefix="ego-tmux-") as directory:
        tmux = [shutil.which("tmux"), "-S", directory + "/socket", "-f", "/dev/null"]
        try:
            subprocess.run([*tmux, "new-session", "-d", "-s", "fixture", command], env=env, check=True, timeout=5)
            for _ in range(100):
                if (runtime / "ready").exists():
                    break
                time.sleep(0.02)
            assert (runtime / "ready").exists()
            subprocess.run([*tmux, "kill-session", "-t", "fixture"], env=env, check=True, timeout=5)
            for _ in range(100):
                if not list((runtime / "child-agents").iterdir()):
                    break
                time.sleep(0.02)
        finally:
            subprocess.run([*tmux, "kill-server"], env=env, capture_output=True, timeout=5)
    assert list((runtime / "child-agents").iterdir()) == []


@pytest.mark.parametrize("preregistered", [False, True])
def test_wsl_gemini_headless_launcher_rejects_ego_before_registration(tmp_path, preregistered):
    root = Path(child_tools.__file__).resolve().parents[1]
    _executable(tmp_path / "uname", "#!/bin/sh\nprintf 'FreeBSD\\n'\n")
    adapter = _executable(tmp_path / "python", f"#!{sys.executable}\n"
        "import sys\nfrom hooks import child_tools\n"
        "child_tools.ego_on_wsl = lambda: True\nraise SystemExit(child_tools.main(sys.argv[1:]))\n")
    task = tmp_path / "task"
    task.write_text("Fixture task")
    env = {"PATH": str(tmp_path) + ":" + os.defpath, "HOME": str(tmp_path), "PYTHONPATH": str(root),
           "AGENTSTACK_HOME": str(tmp_path), "AGENTSTACK_PYTHON": str(adapter), "PARENT_AGENT": "Parent",
           "AGENTSTACK_PROJECT_KEY": "fixture", "AGENTSTACK_GEMINI_TASK_FILE": str(task),
           "AGENTSTACK_LABEL_PREFIX": "org.agentstack.test.ego-headless",
           "AGENTSTACK_GEMINI_RESOURCES": "fixture"}
    if preregistered:
        launcher = "spawn_gemini_preregistered.sh"
        args = ["--pre-registered", "Fixture", "--child-token-file", str(task)]
    else:
        launcher = "spawn_gemini_child.sh"
        args = ["--unsafe-no-resources"]
    result = subprocess.run(["/bin/bash", str(root / "hooks" / launcher), *args,
                             "--tools", "browser-mode:ego,browser-profile:Profile 5", "Fixture task", str(tmp_path)],
                            env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 2
    assert "requires a managed interactive Antigravity launch" in result.stderr


@pytest.mark.parametrize(("permission", "sandbox", "parent", "allowed"), [
    ("workspace-write", "off", "Parent", False),
    ("danger-full-access", "on", "Parent", True),
    ("danger-full-access", "off", None, False),
])
def test_wsl_hermes_jump_checks_saved_permission_before_exit(
        wsl_ego, tmp_path, monkeypatch, permission, sandbox, parent, allowed):
    from hooks import child_resume

    state = {"parent_agent": parent, "agent_id": 1, "harness_state_dir": str(tmp_path)}
    document = {"program": "hermes", "hermes_permission": permission}
    old = {"base": "default", "tools": {"browser_mode": "off"}}
    monkeypatch.delenv("AGENTSTACK_HERMES_PERMISSION", raising=False)
    monkeypatch.setenv("AGENTSTACK_CLAUDE_JSON", str(tmp_path / "absent"))
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(server, "_child_resume_module", lambda: child_resume)
    monkeypatch.setattr(server, "_child_tools_module", lambda: child_tools)
    monkeypatch.setattr(server, "_child_sandbox_mode", lambda: sandbox)
    monkeypatch.setattr(server, "_standard_catalog_module", lambda: SimpleNamespace(thin_launcher=lambda: harness_child))
    monkeypatch.setattr(server, "_child_session_live", lambda *_: True)
    monkeypatch.setattr(server, "tmux_state", lambda: {"Worker": {"session_id": "$1"}})
    monkeypatch.setattr(server, "_permission_resume_material", lambda *a, **kw:
                        ("hermes", "hermes", state, None, old, str(tmp_path)))
    monkeypatch.setattr(server, "_browser_prefs", lambda: {"public_profile": {"id": "public-id"}, "login_profiles": []})
    monkeypatch.setattr(server, "_mcp_tool_parameters", lambda _: {"existing_agent_id"})
    monkeypatch.setattr(child_resume, "native_resume_input", lambda *_: document)
    monkeypatch.setattr(harness_child, "child_tools", child_tools)
    monkeypatch.setattr(child_tools, "native_codex_config", lambda **_: {})
    monkeypatch.setattr(child_tools, "_require_ego_binary", lambda: "fixture")
    monkeypatch.setattr(child_tools, "_ego_profiles", lambda _: [{"id": "public-id"}])

    result = server.do_jump("Worker", check_only=True, permission={
        "history_session_id": "session-one", "browser_mode": "ego", "browser_auth": "public"})
    assert result["ok"] is allowed, result
    if not allowed:
        assert "managed local Hermes" in result["error"]


def test_wsl_hermes_cards_cache_options_by_saved_permission(wsl_ego, tmp_path, monkeypatch):
    from hooks import child_resume
    from test_chrome_readiness import _patch_running_codex
    from test_native_child_resume import child

    read_card = server._agent_card_fields
    _patch_running_codex(monkeypatch)
    session = server.tmux_state()["Worker"]
    agent = server.agentmail_state()[0]["Worker"]
    monkeypatch.delenv("AGENTSTACK_HERMES_PERMISSION", raising=False)
    monkeypatch.setattr(server, "_child_tools_module", lambda: child_tools)
    monkeypatch.setattr(server, "_child_resume_module", lambda: child_resume)
    monkeypatch.setattr(child_tools, "native_codex_config", lambda **_: {})
    monkeypatch.setattr(child_tools, "ego_state", lambda home=None: {"state": "ready"})
    monkeypatch.setattr(server, "_browser_prefs", lambda: {"personal_browser": "chrome"})
    monkeypatch.setattr(server, "_managed_personal_catalog", lambda *_: None)
    monkeypatch.setattr(server, "_personal_browser_status", lambda *a, **kw: {})
    monkeypatch.setattr(server, "_browser_probe", lambda cache, key, probe, allow_cached, unknown: probe())
    permissions = {"FirstAgent": "workspace-write", "SecondAgent": "danger-full-access"}
    cards = {}
    for name, permission in permissions.items():
        runtime, state, document, event = child(tmp_path, name, "hermes")
        monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
        state["parent_agent"] = "Parent"
        document.update(parent_agent="Parent", hermes_permission=permission,
                        tools={"base": "default", "tools": {"browser_mode": "off"}})
        child_resume._atomic_json(runtime / "child-agents" / (name + ".json"), state)
        child_resume._atomic_json(Path(document["state_dir"]) / "input.json", document)
        history = dict(history_binding="bound", history_session_id=event["native_session_id"],
                       transcript_path=str(tmp_path / "fixture.jsonl"))
        row = dict(name=name, program="hermes", running=True, **history)
        cards[name] = {**history, **read_card(row, {}, {}, state, ())}
    monkeypatch.setattr(server, "tmux_state", lambda: {
        name: dict(session, name=name, session_id=f"${i}") for i, name in enumerate(cards, 1)})
    monkeypatch.setattr(server, "agentmail_state", lambda: ({name: agent for name in cards}, {}))
    monkeypatch.setattr(server, "_agent_card_fields", lambda row, *a, **kw: cards[row["name"]])
    for default in ("on", "off"):
        monkeypatch.setattr(server, "_child_sandbox_mode", lambda: default)
        rows = server.build_agents()
        assert len(rows) == 2
        for row in rows:
            assert "_hermes_permission" not in row
            control = row["permission_controls"]["browser_use"]
            assert ("ego" in control["options"]) == (permissions[row["name"]] == "danger-full-access")
