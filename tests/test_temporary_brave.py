"""Temporary (isolated) browser falls back to an installed Brave when Chrome is absent.

No browser is started: these tests only build MCP arguments and catalog fields.
"""
import pytest

from dashboard.mobile_spawn import MobileSpawn
from hooks import child_tools
from test_mobile_spawn import local_catalog

PERSONAL_FLAGS = {"--autoConnect", "--userDataDir", "--browserUrl", "--wsEndpoint"}


@pytest.fixture
def mac(tmp_path, monkeypatch):
    monkeypatch.setattr(child_tools.sys, "platform", "darwin")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(child_tools, "_MAC_APPLICATIONS", tmp_path / "system")
    monkeypatch.setattr(child_tools, "_browser_npx", lambda home=None: {"command": "/fixture/npx"})

    def install(name):
        executable = tmp_path / "Applications" / f"{name}.app" / "Contents/MacOS" / name
        executable.parent.mkdir(parents=True)
        executable.touch()
        executable.chmod(0o700)
        return executable
    return install


def temporary_args():
    return child_tools._browser_mcp("temporary")[1]["args"]


def test_brave_only_falls_back_to_an_isolated_launch_that_never_opens_a_personal_profile(mac):
    brave = mac("Brave Browser")
    args = temporary_args()
    assert "--isolated" in args
    assert args[args.index("--executablePath") + 1] == str(brave)
    assert not PERSONAL_FLAGS & {arg.split("=", 1)[0] for arg in args}
    assert child_tools.temporary_browser_name() == "Brave"


@pytest.mark.parametrize("extra", [[], ["Brave Browser"]])
def test_chrome_keeps_the_existing_temporary_launch(mac, extra):
    mac("Google Chrome")
    for name in extra:
        mac(name)
    assert "--executablePath" not in temporary_args()
    assert "--isolated" in temporary_args()
    assert child_tools.temporary_browser_name() is None


def test_no_installed_browser_keeps_the_existing_launch(mac):
    assert "--executablePath" not in temporary_args()
    assert child_tools.temporary_browser_name() is None


def test_non_executable_brave_does_not_override_chrome_default(mac):
    mac("Brave Browser").chmod(0o600)
    assert "--executablePath" not in temporary_args()
    assert child_tools.temporary_browser_name() is None


def test_system_installed_brave_is_used(mac):
    brave = child_tools._MAC_APPLICATIONS / "Brave Browser.app/Contents/MacOS/Brave Browser"
    brave.parent.mkdir(parents=True)
    brave.touch()
    brave.chmod(0o700)
    args = temporary_args()
    assert args[args.index("--executablePath") + 1] == str(brave)
    assert "--isolated" in args
    assert child_tools.temporary_browser_name() == "Brave"


def test_other_platforms_are_unchanged(mac, monkeypatch):
    mac("Brave Browser")
    monkeypatch.setattr(child_tools.sys, "platform", "linux")
    monkeypatch.setattr(child_tools, "running_in_wsl", lambda: False)
    assert "--executablePath" not in temporary_args()
    assert child_tools.temporary_browser_name() is None


def test_my_browser_never_falls_back_to_brave(mac):
    mac("Brave Browser")
    args = child_tools._browser_mcp("personal")[1]["args"]
    assert "--autoConnect" in args and "--executablePath" not in args and "--isolated" not in args


def test_prompt_names_the_browser_that_will_open(mac):
    spec = child_tools.normalize(tools={"browser_mode": "temporary"})
    assert "Temporary Chrome." in child_tools.prompt_text(spec, "claude")
    mac("Brave Browser")
    prompt = child_tools.prompt_text(spec, "claude")
    assert "Temporary Brave (isolated)." in prompt and "Temporary Chrome" not in prompt


def test_temporary_prompt_keeps_isolation_whichever_browser_opens(mac):
    # The isolated mode must never be answered by switching to a personal profile.
    spec = child_tools.normalize(tools={"browser_mode": "temporary"})
    for installed in (None, "Brave Browser"):
        if installed:
            mac(installed)
        for provider in ("claude", "codex", "dsh", "hermes", "antigravity"):
            prompt = child_tools.prompt_text(spec, provider)
            assert "registered chrome-devtools MCP" in prompt
            assert "Do not switch to a personal browser profile" in prompt
            assert "My Brave" not in prompt
    personal = child_tools.prompt_text(child_tools.normalize(tools={"browser_mode": "personal"}), "claude")
    assert "Do not switch to a personal browser profile" not in personal


def test_mobile_catalog_labels_only_the_brave_fallback():
    def route(browser):
        source = {**local_catalog(), "browser_modes": {"hermes": ["off", "temporary"], "dsh": ["off"]},
                  "browser": browser}
        return MobileSpawn(lambda: source, None, None).catalog("a" * 32, configurable=True)["models"][0]["harnesses"]
    hermes, dsh = route({"temporary_browser_name": "Brave"})
    assert hermes["temporary_browser_name"] == "Brave"
    assert "temporary_browser_name" not in dsh  # not offered for that harness
    for browser in ({}, {"temporary_browser_name": "Evil"}, {"temporary_browser_name": None}):
        assert "temporary_browser_name" not in route(browser)[0]


@pytest.mark.parametrize("name,expected", [("Brave", "Brave"), (None, None)])
def test_dashboard_catalog_reports_the_fallback_name_only_when_it_applies(monkeypatch, name, expected):
    from dashboard import server
    tools = server._child_tools_module()
    monkeypatch.setattr(tools, "native_codex_config", lambda **kw: {})
    monkeypatch.setattr(tools, "launch_browser_modes", lambda *a, **kw: {"claude-code": ["off", "temporary"]})
    monkeypatch.setattr(tools, "temporary_browser_name", lambda home=None: name)
    monkeypatch.setattr(server, "_managed_personal_catalog", lambda *a, **kw: None)
    monkeypatch.setattr(server, "_personal_browser_status", lambda *a, **kw: {})
    monkeypatch.setattr(server, "_browser_prefs", lambda: {"public_profile": None, "login_profiles": []})
    monkeypatch.setattr(server, "_browser_ego_state", lambda: {"state": "not_installed", "reason": ""})
    assert server._spawn_browser_catalog()["browser"].get("temporary_browser_name") == expected
