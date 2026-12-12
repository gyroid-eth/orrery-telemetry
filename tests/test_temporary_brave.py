"""Temporary browser selection, isolation flags, and catalog projection."""

import shlex

import pytest

from dashboard.mobile_spawn import MobileSpawn
from hooks import child_tools
from test_mobile_spawn import local_catalog

BROWSERS = (
    ("Chrome", "Google Chrome", "google-chrome"),
    ("Chromium", "Chromium", "chromium"),
    ("Brave", "Brave Browser", "brave-browser"),
    ("Edge", "Microsoft Edge", "microsoft-edge"),
    ("Vivaldi", "Vivaldi", "vivaldi"),
)
OVERRIDE = "AGENTSTACK_TEMPORARY_BROWSER_EXECUTABLE"
PERSONAL_FLAGS = {"--autoConnect", "--userDataDir", "--browserUrl", "--wsEndpoint"}


@pytest.fixture
def browser_fixture(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv(OVERRIDE, raising=False)
    monkeypatch.delenv("AGENTSTACK_HOME", raising=False)
    monkeypatch.setattr(child_tools, "_MAC_APPLICATIONS", tmp_path / "system")
    monkeypatch.setattr(child_tools, "_browser_npx", lambda home=None: {"command": "/fixture/npx"})
    monkeypatch.setattr(child_tools.shutil, "which", lambda name: None)

    def install(path, mode=0o700):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        path.chmod(mode)
        return path

    return install


@pytest.mark.parametrize("platform", ["darwin", "linux", "wsl"])
@pytest.mark.parametrize("first", range(len(BROWSERS)), ids=[b[0] for b in BROWSERS])
def test_temporary_search_order_and_override(browser_fixture, tmp_path, monkeypatch, platform, first):
    monkeypatch.setattr(child_tools.sys, "platform", "darwin" if platform == "darwin" else "linux")
    monkeypatch.setattr(child_tools, "running_in_wsl", lambda: platform == "wsl")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    commands = {}
    paths = {}
    # Include the lower-priority browsers, installing Chrome in the user's
    # Applications directory and the rest in the system directory.
    for name, app, command in BROWSERS[first:]:
        if platform == "darwin":
            root = tmp_path / ("Applications" if name == "Chrome" else "system")
            path = root / f"{app}.app/Contents/MacOS" / app
        else:
            path = tmp_path / "bin" / command
            commands[command] = str(path)
        paths[name] = browser_fixture(path)
    monkeypatch.setattr(child_tools.shutil, "which", commands.get)

    expected = BROWSERS[first][0]
    choice = child_tools.temporary_browser_selection()
    assert choice.name == expected and not choice.override_reason
    args = child_tools._browser_mcp("temporary")[1]["args"]
    assert "--isolated" in args
    assert not PERSONAL_FLAGS & {arg.split("=", 1)[0] for arg in args}
    assert choice.executable == str(paths[expected])
    assert args[args.index("--executablePath") + 1] == choice.executable

    custom = browser_fixture(tmp_path / "Custom Browser")
    env_file = tmp_path / ".agentstack/env.sh"
    env_file.parent.mkdir()
    env_file.write_text(f"export {OVERRIDE}={shlex.quote(str(custom))}\n")
    assert child_tools.temporary_browser_selection() == child_tools.TemporaryBrowser("Custom Browser", str(custom))
    args = child_tools._browser_mcp("temporary")[1]["args"]
    assert "--isolated" in args and args[args.index("--executablePath") + 1] == str(custom)

    invalid = (
        ("relative-browser", "absolute path"),
        (str(tmp_path / "missing"), "executable file"),
        (str(browser_fixture(tmp_path / "not-executable", 0o600)), "executable file"),
    )
    if platform == "wsl":
        invalid += ((str(browser_fixture(tmp_path / "chrome.exe")), "inside WSL"),)
    for path, reason in invalid:
        monkeypatch.setenv(OVERRIDE, path)
        fallback = child_tools.temporary_browser_selection()
        assert fallback[:2] == choice[:2] and reason in fallback.override_reason
    temporary = {}
    assert "temporary" in child_tools.launch_browser_modes({}, temporary_info=temporary)["claude-code"]
    assert temporary == {"name": expected, "override_reason": fallback.override_reason}

    monkeypatch.setenv(OVERRIDE, "")
    assert child_tools.temporary_browser_selection() == choice
    personal = child_tools._browser_mcp("personal")[1]["args"] if platform != "wsl" else None
    if personal is not None:
        assert "--autoConnect" in personal and "--executablePath" not in personal and "--isolated" not in personal


def test_temporary_system_chrome_uses_the_default_mcp_arguments(browser_fixture, tmp_path, monkeypatch):
    monkeypatch.setattr(child_tools.sys, "platform", "darwin")
    chrome = "Google Chrome.app/Contents/MacOS/Google Chrome"
    browser_fixture(tmp_path / "system" / chrome)
    browser_fixture(tmp_path / "Applications" / chrome)

    assert child_tools.temporary_browser_selection() == child_tools.TemporaryBrowser("Chrome")
    args = child_tools._browser_mcp("temporary")[1]["args"]
    assert "--isolated" in args and "--executablePath" not in args


def test_prompt_reports_temporary_browser_without_extra_instructions(browser_fixture, tmp_path, monkeypatch):
    monkeypatch.setattr(child_tools.sys, "platform", "darwin")
    spec = child_tools.normalize(tools={"browser_mode": "temporary"})
    assert "Temporary Chrome." in child_tools.prompt_text(spec, "claude")
    browser_fixture(tmp_path / "Applications/Brave Browser.app/Contents/MacOS/Brave Browser")
    for provider in ("claude", "codex", "dsh", "hermes", "antigravity"):
        prompt = child_tools.prompt_text(spec, provider)
        assert "Temporary Brave (isolated)." in prompt
        assert "registered chrome-devtools MCP" not in prompt
        assert "Do not switch to a personal browser profile" not in prompt


@pytest.mark.parametrize("name", ["Brave", "Edge", "", None])
def test_mobile_catalog_reports_the_selected_browser_on_eligible_harnesses(name):
    reason = "Use an absolute executable path."
    source = {**local_catalog(), "browser_modes": {"hermes": ["off", "temporary"], "dsh": ["off"]},
              "browser": {"temporary_browser_name": name, "temporary": {"override_reason": reason}}}
    hermes, dsh = MobileSpawn(lambda: source, None, None).catalog(
        "a" * 32, configurable=True)["models"][0]["harnesses"]
    assert hermes.get("temporary_browser_name") == (name or None)
    assert hermes["browser_temporary_override_reason"] == reason
    assert "temporary_browser_name" not in dsh and "browser_temporary_override_reason" not in dsh


@pytest.fixture
def dashboard_browser_catalog(monkeypatch):
    from dashboard import server

    tools = server._child_tools_module()
    monkeypatch.setattr(tools, "native_codex_config", lambda **kw: {})
    monkeypatch.setattr(server, "_managed_personal_catalog", lambda *a, **kw: None)
    monkeypatch.setattr(server, "_personal_browser_status", lambda *a, **kw: {})
    monkeypatch.setattr(server, "_browser_prefs", lambda: {"public_profile": None, "login_profiles": []})
    monkeypatch.setattr(server, "_browser_ego_state", lambda: {"state": "not_installed", "reason": ""})
    return server, tools


@pytest.mark.parametrize("name", ["Brave", "Edge", None])
def test_dashboard_catalog_reports_the_same_name_as_the_launcher(monkeypatch, dashboard_browser_catalog, name):
    server, tools = dashboard_browser_catalog

    def launch_modes(*args, temporary_info, **options):
        temporary_info.update(name=name, override_reason="Use an absolute executable path.")
        return {"claude-code": ["off", "temporary"]}

    monkeypatch.setattr(tools, "launch_browser_modes", launch_modes)
    catalog = server._spawn_browser_catalog()["browser"]
    assert catalog.get("temporary_browser_name") == name
    assert catalog["temporary"]["override_reason"] == "Use an absolute executable path."


def test_dashboard_catalog_accepts_hooks_from_before_temporary_info(monkeypatch, dashboard_browser_catalog):
    server, tools = dashboard_browser_catalog

    def launch_modes(config, *, unavailable, legacy_new_spawn, standalone, ego_sandboxes):
        return {"claude-code": ["off", "temporary"]}

    monkeypatch.setattr(tools, "launch_browser_modes", launch_modes)
    catalog = server._spawn_browser_catalog()
    assert catalog["browser_modes"]["claude-code"] == ["off", "temporary"]
    assert "temporary_browser_name" not in catalog["browser"]


def test_dashboard_catalog_propagates_errors_from_browser_hooks(monkeypatch, dashboard_browser_catalog):
    server, tools = dashboard_browser_catalog

    def launch_modes(*args, **options):
        assert options["temporary_info"] == {}
        raise TypeError("hook call failed internally")

    monkeypatch.setattr(tools, "launch_browser_modes", launch_modes)
    with pytest.raises(TypeError, match="hook call failed internally"):
        server._spawn_browser_catalog()
