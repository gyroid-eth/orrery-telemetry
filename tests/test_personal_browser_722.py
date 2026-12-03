"""Isolated API 72, stable browser readiness, and child transport coverage."""

import http.client
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from _dashboard_http_fixture import dashboard_http_fixture, install_offline_quotas
from dashboard import chrome_readiness, server
from hooks import child_tools, claude_chrome_policy, gemini_interactive
from test_mobile_relay import serving


@pytest.fixture
def prefs(tmp_path, monkeypatch):
    path = tmp_path / "browser-prefs.json"
    monkeypatch.setattr(server, "BROWSER_PREFS_PATH", path)
    return path


def test_http_preferences_read_legacy_and_save_without_ego(prefs, monkeypatch):
    prefs.write_text(json.dumps({"version": 2, "public_profile": {"id": "Profile 5"}}))
    prefs.chmod(0o600)
    install_offline_quotas(server, monkeypatch=monkeypatch)
    monkeypatch.setattr(server, "FRESH_MODE", False)
    monkeypatch.setattr(server, "GLOBAL_MODE", False)
    monkeypatch.setattr(server, "_browser_profiles_cached",
                        lambda **_: pytest.fail("personal browser save queried ego lite"))

    with serving(dashboard_http_fixture(server)) as port:
        def request(method, data=None, origin=None):
            headers = {"Content-Type": "application/json"}
            if origin is not None:
                headers["Origin"] = origin
            with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=3)) as conn:
                conn.request(method, "/api/browser-prefs",
                             json.dumps(data) if data is not None else None, headers)
                response = conn.getresponse()
                data = response.read()
                return response.status, (json.loads(data) if response.headers.get_content_type()
                                         == "application/json" else None)

        assert request("GET")[1]["personal_browser"] == "chrome"
        assert request("POST", {"personal_browser": "brave"}, "http://example.test")[0] == 403
        assert request("POST", {"personal_browser": "/arbitrary/path"})[0] == 400
        status, saved = request("POST", {"personal_browser": "brave"})
        assert status == 200
        assert saved == {"ok": True, "version": 3, "personal_browser": "brave",
                         "public_profile": {"id": "Profile 5", "name": "Profile 5"},
                         "login_profiles": []}
        assert request("GET")[1]["personal_browser"] == "brave"
        assert prefs.stat().st_mode & 0o777 == 0o600


def test_concurrent_disjoint_preferences_merge(prefs, monkeypatch):
    profile = {"id": "Profile 5", "name": "Public"}
    monkeypatch.setattr(server, "_browser_profiles_cached", lambda *, refresh: [profile] if refresh else [])
    with ThreadPoolExecutor(max_workers=2) as pool:
        browser = pool.submit(server._patch_browser_prefs, {"personal_browser": "edge"})
        ego = pool.submit(server._patch_browser_prefs, {"public_profile": profile})
        assert browser.result()[0] == ego.result()[0] == 200
    assert server._browser_prefs() == {"personal_browser": "edge", "public_profile": profile,
                                      "login_profiles": []}
    monkeypatch.setattr(server, "_browser_profiles_cached", lambda **_: [])
    assert server._patch_browser_prefs({"public_profile": None})[0] == 409


@pytest.mark.parametrize("browser", ["chrome", "brave", "edge"])
def test_mac_probe_requires_the_selected_browsers_marker(browser, tmp_path, monkeypatch):
    app, root = chrome_readiness.PERSONAL_BROWSERS[browser][:2]
    applications = tmp_path / "Applications"
    monkeypatch.setattr(chrome_readiness, "_MAC_APPLICATIONS", applications)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    result = SimpleNamespace(returncode=1)

    def process(argv, **_):
        assert argv == ["/usr/bin/pgrep", "-x", app]
        return result

    monkeypatch.setattr(chrome_readiness.subprocess, "run", process)
    assert chrome_readiness.personal_browser_status(browser, wsl=False)["state"] == "absent"
    bundle = applications / f"{app}.app"
    bundle.mkdir(parents=True)
    assert chrome_readiness._mac_state(browser) == "not_found"
    executable = bundle / "Contents/MacOS" / app
    executable.parent.mkdir(parents=True)
    executable.touch()
    assert chrome_readiness._mac_state(browser) == "not_found"
    executable.chmod(0o700)
    assert chrome_readiness.personal_browser_status(browser, wsl=False)["state"] == "stopped"
    result.returncode = 0
    assert chrome_readiness.personal_browser_status(browser, wsl=False)["state"] == "debugging"
    data = tmp_path / "Library/Application Support" / root
    data.mkdir(parents=True)
    marker = data / "DevToolsActivePort"
    marker.write_text("9222\n")
    assert chrome_readiness.personal_browser_status(browser, wsl=False)["state"] == "debugging"
    marker.write_text("9222\n/devtools/browser/testing\n")

    def probe(port, endpoint):
        assert (port, endpoint) == (9222, b"/devtools/browser/testing")
        return "approval"

    monkeypatch.setattr(chrome_readiness, "_devtools_state", probe)
    status = chrome_readiness.personal_browser_status(browser, wsl=False)
    assert status["state"] == "approval" and status["unavailable"] is False
    assert app in status["reason"] and str(data) not in status["reason"]


@pytest.mark.parametrize("browser,process,root", [
    ("chrome", "chrome", r"Google\Chrome"),
    ("brave", "brave", r"BraveSoftware\Brave-Browser"),
    ("edge", "msedge", r"Microsoft\Edge"),
])
def test_windows_probe_and_mcp_use_same_selected_host_root(browser, process, root, monkeypatch):
    class InteropUnavailable(RuntimeError):
        pass

    env = {"WSL_INTEROP": "/fixture/interop"}
    windows_home = r"D:\Fixture User\AppData\Local"
    anchor = {"_powershell": lambda: "/fixture/powershell.exe", "interop_env": lambda: env,
              "InteropUnavailable": InteropUnavailable}
    monkeypatch.setattr(chrome_readiness, "_windows_anchor", lambda: anchor)
    verdict = SimpleNamespace(state="ready")

    def run(argv, **kwargs):
        assert kwargs["env"] == env
        assert argv[0] == "/fixture/powershell.exe"
        script = argv[-1]
        if script == "$env:LOCALAPPDATA":
            return SimpleNamespace(stdout=windows_home + "\n")
        assert f"Get-Process -Name '{process}'" in script
        assert f"{root}\\User Data\\DevToolsActivePort" in script
        assert "App Paths" in script and "127.0.0.1" in script
        return SimpleNamespace(stdout=verdict.state + "\n")

    monkeypatch.setattr(chrome_readiness.subprocess, "run", run)
    for raw, state in [("ready", "ready"), ("approval", "approval"), ("not_found", "absent"),
                       ("stopped", "stopped"), ("debugging", "debugging"),
                       ("permission", "permission"), ("reply_timeout", "timeout"), ("unknown", "unknown")]:
        verdict.state = raw
        status = chrome_readiness.personal_browser_status(browser, wsl=True)
        assert status["state"] == state
        assert status["unavailable"] is (state not in {"ready", "approval"})
    assert chrome_readiness.personal_browser_directory(browser, wsl=True) == f"{windows_home}\\{root}\\User Data"


@pytest.fixture(params=[False, True], ids=["mac", "wsl"])
def platform(request, monkeypatch, tmp_path):
    wsl = request.param
    monkeypatch.setattr(child_tools.sys, "platform", "linux" if wsl else "darwin")
    monkeypatch.setattr(child_tools, "running_in_wsl", lambda *_: wsl)
    registry = {"PERSONAL_BROWSERS": chrome_readiness.PERSONAL_BROWSERS,
                "verified_browser_choices": lambda *, wsl: [
                    {"id": browser} for browser in chrome_readiness.PERSONAL_BROWSERS],
                "personal_browser_status": lambda browser, *, wsl: {"state": "ready", "unavailable": False},
                "personal_browser_directory": lambda browser, *, wsl: (
                    "D:\\Fixture User\\Data\\" + browser if wsl else "/tmp/Fixture User/" + browser)}
    monkeypatch.setattr(child_tools, "_personal_browser_registry", lambda: registry)
    monkeypatch.setattr(child_tools, "_browser_npx", lambda: {"command": "/fixture/npx"})
    monkeypatch.setattr(child_tools, "_windows_browser_npx", lambda: {
        "command": "/fixture/node.exe",
        "args": [r"C:\Program Files\nodejs\node_modules\npm\bin\npx-cli.js"]})
    monkeypatch.setattr(child_tools, "_screen_state", lambda: {"launch_definition": lambda *_a, **_k: (None, None)})
    return wsl


@pytest.mark.parametrize("harness", ["claude", "codex", "dsh", "hermes", "antigravity"])
@pytest.mark.parametrize("browser", ["chrome", "brave", "edge"])
def test_all_managed_planner_combinations(platform, harness, browser, tmp_path):
    spec = child_tools.normalize(tools={"browser_mode": "personal", "personal_browser": browser})
    settings = str(tmp_path / "claude.json")
    codex = {"mcp_servers": {"other-browser": {
        "command": "npx", "args": ["chrome-devtools-mcp@1.10.1", "--autoConnect", "--channel=beta"]}}}
    if harness == "claude":
        plan = child_tools.claude_plan(spec, cwd=str(tmp_path), chrome=False, claude_json=settings)
        assert "--no-chrome" in plan["flags"]
        assert not any("claude-in-chrome" in flag for flag in plan["flags"])
        definitions = plan["servers"]
    elif harness == "codex":
        child_tools.codex_apply(codex, spec)
        definitions = codex["mcp_servers"]
        assert definitions["other-browser"]["enabled"] is False
        assert definitions["chrome-devtools"]["enabled_tools"]
    elif harness == "antigravity":
        config, _ = child_tools.agy_launch_config(
            "/fixture/mail", spec, runtime=tmp_path, project="/fixture", child="TestCurie",
            mail_env="", generation="test", home=tmp_path, cwd=tmp_path)
        definitions = config["mcpServers"]
    else:
        definitions = child_tools.native_plan(
            spec, cwd=str(tmp_path), claude_json=settings, codex_config=codex)["servers"]
        assert "other-browser" not in definitions
    definition = definitions["chrome-devtools"]
    assert definition["command"] == ("/fixture/node.exe" if platform else "/fixture/npx")
    assert "chrome-devtools-mcp@1.10.1" in definition["args"]
    assert "--autoConnect" in definition["args"]
    assert "--no-usage-statistics" in definition["args"]
    expected = "D:\\Fixture User\\Data\\" if platform else "/tmp/Fixture User/"
    assert "--userDataDir=" + expected + browser in definition["args"]
    assert not any(arg.startswith(("--channel", "--isolated")) for arg in definition["args"])


def test_legacy_claude_devices_and_temporary_isolation(platform, monkeypatch, tmp_path):
    spec = child_tools.normalize(tools={"browser_mode": "personal"})
    assert child_tools.merge_chrome(spec, True, "device-test") == (True, "device-test")
    cwd = str(tmp_path)
    plan = child_tools.claude_plan(spec, cwd=cwd, chrome=True, claude_json=cwd + "/claude.json")
    assert "chrome-devtools" not in plan["servers"]
    assert "--no-chrome" not in plan["flags"]
    args = (["--executablePath", "/fixture/chromium"] if platform else [])
    monkeypatch.setattr(child_tools, "_temporary_browser_runtime", lambda: ({"command": "npx"}, args))
    temporary = child_tools._browser_mcp("temporary")[1]
    assert "--isolated" in temporary["args"]
    assert "--autoConnect" not in temporary["args"]
    assert not any(arg.startswith("--userDataDir") for arg in temporary["args"])


def test_antigravity_approval_matches_the_managed_definition(platform, monkeypatch, tmp_path):
    spec = child_tools.normalize(tools={"browser_mode": "personal", "personal_browser": "edge"})
    expected = child_tools.browser_mcp_for_tools(spec["tools"])[1]

    def matches(home, cwd, config, name, definition, eager_names):
        assert name == "chrome-devtools" and definition == expected
        assert "list_pages" in eager_names
        return True

    monkeypatch.setattr(gemini_interactive, "_matches_managed_mcp", matches)
    monkeypatch.setattr(gemini_interactive, "child_tools", child_tools)
    rules = gemini_interactive._managed_browser_approval_rules(tmp_path, tmp_path, tmp_path, spec)
    assert "mcp(chrome-devtools/list_pages)" in rules


def test_spawn_checks_the_reviewed_id_before_readiness(prefs, monkeypatch):
    monkeypatch.setattr(server.sys, "platform", "darwin")
    monkeypatch.setattr(server, "_is_wsl", lambda: False)
    monkeypatch.setattr(server, "_child_tools_module", lambda: child_tools)
    server._patch_browser_prefs({"personal_browser": "brave"})
    checked = []

    def readiness(browser, *, allow_cached):
        checked.append(browser)
        assert allow_cached is False
        return {"state": "approval", "reason": "Choose Allow in Brave.", "unavailable": False}

    monkeypatch.setattr(server, "_managed_personal_status", readiness)
    for browser in ("edge", "brave"):
        payload = {"tools": {"browser_mode": "personal", "personal_browser": browser}}
        args, error = server._spawn_tools_args(payload, "claude", False, "")
        if browser == "edge":
            assert args == () and "changed in Settings" in error
        else:
            assert args == ("--tools", "browser-mode:personal", "--tools", "browser-personal:brave")
            assert error is None
    assert checked == ["brave"]


def test_spawn_rejects_preference_change_during_live_probe(prefs, monkeypatch):
    monkeypatch.setattr(server.sys, "platform", "darwin")
    monkeypatch.setattr(server, "_is_wsl", lambda: False)
    monkeypatch.setattr(server, "_child_tools_module", lambda: child_tools)
    server._patch_browser_prefs({"personal_browser": "brave"})

    def readiness(browser, *, allow_cached):
        assert browser == "brave" and not allow_cached
        assert server._patch_browser_prefs({"personal_browser": "edge"})[0] == 200
        return {"state": "ready", "reason": "", "unavailable": False}

    monkeypatch.setattr(server, "_managed_personal_status", readiness)
    args, error = server._spawn_tools_args({"tools": {
        "browser_mode": "personal", "personal_browser": "brave"}}, "claude", False, "")
    assert args == () and "changed in Settings" in error


@pytest.mark.parametrize("browser", ["brave", "edge"])
def test_wsl_release_gate_precedes_ready_probe_and_mcp(browser, monkeypatch):
    monkeypatch.setattr(child_tools.sys, "platform", "linux")
    monkeypatch.setattr(child_tools, "running_in_wsl", lambda: True)
    probed = []

    def ready(*args, **kwargs):
        probed.append((args, kwargs))
        return {"state": "ready", "reason": "", "unavailable": False}

    monkeypatch.setattr(child_tools, "_personal_browser_registry", lambda: {
        "verified_browser_choices": chrome_readiness.verified_browser_choices,
        "personal_browser_status": ready,
    })
    with pytest.raises(child_tools.ToolsError, match="not been verified"):
        child_tools.check_personal_browser(browser)
    with pytest.raises(child_tools.ToolsError, match="not been verified"):
        child_tools._managed_browser_mcp(browser)
    assert probed == []


def test_claude_and_codex_records_keep_browser_selection(platform, tmp_path):
    spec = child_tools.normalize(tools={"browser_mode": "personal", "personal_browser": "brave"})
    directory = str(tmp_path)
    name = "FixtureCurie"
    generation = "selection-123"
    claude_chrome_policy.prepare(directory, name, generation, "", True, False, json.dumps(spec))
    path = claude_chrome_policy.pending_path(directory, name, generation)
    record = claude_chrome_policy.read_record(path, name)
    assert record["tools"] == spec["tools"] and record["claude_chrome"] is False
    assert "Brave Browser" in claude_chrome_policy.session_text(record)
    with pytest.raises(claude_chrome_policy.RecordError):
        claude_chrome_policy.prepare(directory, name, generation, "device-test", True, True, json.dumps(spec))
    codex = tmp_path / "codex-tools.json"
    child_tools.write_codex_record(str(codex), spec)
    assert child_tools.read_codex_record(str(codex)) == spec
    changed = child_tools.change_permission(spec["tools"], {"browser_mode": "off"}, {})
    assert "personal_browser" not in changed


def test_browser_catalog_only_advertises_verified_os_choices(monkeypatch):
    monkeypatch.setattr(server, "FRESH_MODE", False)
    monkeypatch.setattr(server, "GLOBAL_MODE", False)
    monkeypatch.setattr(server, "_is_wsl", lambda: True)
    result = server._managed_personal_catalog("brave", child_tools, {"antigravity": ["off"]})
    assert [entry["id"] for entry in result["choices"]] == ["chrome"]
    assert all(row["unavailable"] for row in result["status_by_harness"].values())
    assert result["id"] == "brave"
    monkeypatch.setattr(server, "FRESH_MODE", True)
    assert server._managed_personal_catalog("brave", child_tools, {}) is None
