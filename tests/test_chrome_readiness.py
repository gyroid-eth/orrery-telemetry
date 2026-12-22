"""Chrome readiness probe timing and card Browser-mode regression tests."""

import types

import pytest

from dashboard import chrome_readiness, server

AGENT = "Worker"


def test_windows_probe_waits_for_a_slow_loopback_connect_failure():
    # A closed Windows loopback port has been observed to take ~2,075ms to
    # report ConnectFailure.  The old 700ms request timeout expired first, so
    # that verdict was mislabelled as a generic reply timeout.
    inner_ms = chrome_readiness._WINDOWS_REQUEST_TIMEOUT_MS
    assert inner_ms > 2075
    script = chrome_readiness._WINDOWS_CHECK
    assert "__REQUEST_TIMEOUT_MS__" not in script
    assert f"$request.Timeout = {inner_ms}" in script
    assert f"$request.ReadWriteTimeout = {inner_ms}" in script
    assert "if ($_.Exception.Status -eq 'Timeout') { 'reply_timeout' }" in script
    assert "elseif ($_.Exception.Status -eq 'ConnectFailure') { 'debugging' }" in script


def test_windows_process_budget_safely_exceeds_the_request_timeout():
    request_seconds = chrome_readiness._WINDOWS_REQUEST_TIMEOUT_MS / 1000
    assert chrome_readiness._WINDOWS_PROCESS_TIMEOUT_SECONDS >= request_seconds + 2


def test_windows_probe_passes_the_outer_budget_to_subprocess(monkeypatch):
    seen = []

    def run(argv, **kwargs):
        seen.append(kwargs["timeout"])
        return types.SimpleNamespace(stdout="debugging\n")

    monkeypatch.setattr(chrome_readiness.subprocess, "run", run)
    assert chrome_readiness._windows_chrome_state("/fixture/powershell.exe", {}) == "debugging"
    assert seen == [chrome_readiness._WINDOWS_PROCESS_TIMEOUT_SECONDS]


def test_windows_closed_port_state_reports_the_debugging_guidance(monkeypatch):
    monkeypatch.setattr(chrome_readiness, "_windows_state", lambda: "debugging")
    message, unavailable = chrome_readiness.personal_browser_reason(wsl=True)
    # The ConnectFailure verdict must not borrow the reply-timeout wording.
    assert "chrome://inspect/#remote-debugging" in message
    assert "did not respond in time" not in message
    assert unavailable is True


@pytest.mark.parametrize(
    ("reason", "offered"),
    [
        ("", True),
        (chrome_readiness.APPROVAL_REASON, True),
        ("Chrome's remote debugging is unavailable on Windows. "
         "Open chrome://inspect/#remote-debugging in Chrome and enable remote debugging.", False),
    ],
    ids=["ready", "approval", "unavailable"],
)
def test_browser_control_options_gate_personal_on_live_readiness(reason, offered):
    status = ({"codex": {"reason": reason, "unavailable": reason != chrome_readiness.APPROVAL_REASON}}
              if reason else {})
    options, unavailable = server._browser_control_options(
        "codex", {"codex": ["off", "personal"]}, {}, status)
    assert ("personal" in options) is offered
    assert ("personal" in unavailable) is (not offered)
    if not offered:
        assert unavailable["personal"] == reason


def _patch_running_codex(monkeypatch):
    monkeypatch.setattr(
        server,
        "tmux_state",
        lambda: {
            AGENT: {
                "name": AGENT,
                "created": 100,
                "session_id": "$59",
                "activity": 200,
                "attached": False,
                "client_tty": None,
                "cmd": "zsh",
                "pane_pid": 5900,
                "title": "",
            }
        },
    )
    monkeypatch.setattr(
        server,
        "agentmail_state",
        lambda: (
            {
                AGENT: {
                    "model": "GPT 5.6",
                    "model_raw": "gpt-5.6-sol",
                    "program": "codex-cli",
                    "task": "test",
                    "last_active": 150,
                }
            },
            {},
        ),
    )
    monkeypatch.setattr(server, "_process_tree_snapshot", lambda: ({5900: "codex"}, {5900: []}))
    monkeypatch.setattr(server, "_codex_app_runtimes", lambda: {})
    monkeypatch.setattr(server, "_deliverables_index", lambda: {})
    monkeypatch.setattr(server, "_retired_names", lambda _project: set())
    monkeypatch.setattr(server, "_name_substitutions", lambda: {})
    monkeypatch.setattr(server, "_agent_runtime", lambda *_args: {})
    monkeypatch.setattr(server, "_project_key", lambda: "")
    monkeypatch.setattr(server, "_batched_registrations", lambda: None)
    monkeypatch.setattr(server, "_persistent_profiles", lambda: {})
    monkeypatch.setattr(server, "_agent_card_fields", lambda *a, **k: {
        "harness_kind": "codex", "computer_use": "off", "browser_use": True,
        "browser_mode": "personal", "parent_state": "top",
        "history_binding": "bound", "history_session_id": "session",
        "permission_resume_supported": True,
    })
    monkeypatch.setattr(server, "_stalled_turn_fields", lambda *a, **k: {})
    monkeypatch.setattr(server, "_resume_capability_for_row", lambda *a, **k: "ready")
    monkeypatch.setattr(server, "_claude_row_mail_fields", lambda *a, **k: {})


@pytest.mark.parametrize(
    ("reason", "offered"),
    [
        (chrome_readiness.APPROVAL_REASON, True),
        ("Chrome's remote debugging is unavailable on Windows. "
         "Open chrome://inspect/#remote-debugging in Chrome and enable remote debugging.", False),
    ],
    ids=["approval", "unavailable"],
)
def test_running_agent_card_hides_unready_personal_chrome(monkeypatch, reason, offered):
    _patch_running_codex(monkeypatch)
    monkeypatch.setattr(server, "_permission_browser_catalog", lambda: (
        {"codex": ["off", "personal"]}, {},
        {"codex": {"reason": reason, "unavailable": not offered}}))

    control = server.build_agents()[0]["permission_controls"]["browser_use"]

    assert control["action"] == "restart"
    assert ("personal" in control["options"]) is offered
    assert ("personal" in control.get("unavailable", {})) is (not offered)
    if not offered:
        assert control["options"] == ["off"]
        assert control["unavailable"]["personal"] == reason


def _browser_probe_tools(monkeypatch, modes=None):
    tools = types.SimpleNamespace(
        native_codex_config=lambda **_: {},
        launch_browser_modes=lambda config, **options: dict(
            modes or {"codex": ["off", "personal"]}),
        ego_on_wsl=lambda: False,
        _native_codex_browser=lambda config, explicit=True: None,
    )
    monkeypatch.setattr(server, "_child_tools_module", lambda: tools)
    monkeypatch.setattr(server, "_child_resume_module", lambda: None)
    monkeypatch.setattr(server, "_browser_prefs", lambda: {"personal_browser": "chrome"})
    return tools


def _unavailable_status(reason):
    return {"state": "stopped", "reason": reason, "unavailable": True}


@pytest.fixture
def probes(monkeypatch):
    """Run queued display probes only when the test releases them."""
    jobs = []
    def thread(*, target, daemon):
        assert daemon
        return types.SimpleNamespace(start=lambda: jobs.append(target))
    monkeypatch.setattr(server, "threading", types.SimpleNamespace(Thread=thread))
    return jobs


def test_permission_browser_catalog_reuses_a_fresh_probe(monkeypatch, probes):
    calls = []
    _browser_probe_tools(monkeypatch)
    monkeypatch.setattr(server, "_is_wsl", lambda: True)
    monkeypatch.setattr(chrome_readiness, "personal_browser_status",
                        lambda browser, *, wsl: calls.append((browser, wsl)) or _unavailable_status("unavailable"))

    for _ in range(6):
        status = server._permission_browser_catalog()[2]["codex"]
        assert status["state"] == "unknown" and status["unavailable"]
    assert len(probes) == 1 and not calls
    probes.pop()()
    first = server._permission_browser_catalog()
    second = server._permission_browser_catalog()

    assert calls == [("chrome", True)]
    assert first[2] == second[2]
    assert first[2]["codex"] == _unavailable_status("unavailable")


def test_permission_browser_catalog_reprobes_after_the_ttl(monkeypatch, probes):
    calls = []
    now = [100.0]
    _browser_probe_tools(monkeypatch)
    monkeypatch.setattr(server, "_is_wsl", lambda: True)
    monkeypatch.setattr(server.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(chrome_readiness, "personal_browser_status",
                        lambda browser, *, wsl: calls.append(wsl) or _unavailable_status("unavailable"))

    server._permission_browser_catalog()
    probes.pop()()
    now[0] += server._PERSONAL_BROWSER_CACHE_TTL - 0.1
    server._permission_browser_catalog()
    assert calls == [True]

    now[0] += 0.2
    assert server._permission_browser_catalog()[2]["codex"]["reason"] == "unavailable"
    assert calls == [True]
    probes.pop()()
    assert calls == [True, True]


def test_changed_probe_function_does_not_reuse_an_old_entry(monkeypatch, probes):
    calls = []
    _browser_probe_tools(monkeypatch)
    monkeypatch.setattr(server, "_is_wsl", lambda: True)
    monkeypatch.setattr(chrome_readiness, "personal_browser_status",
                        lambda browser, *, wsl: calls.append("first") or _unavailable_status("first"))
    server._permission_browser_catalog()

    monkeypatch.setattr(chrome_readiness, "personal_browser_status",
                        lambda browser, *, wsl: calls.append("second") or _unavailable_status("second"))
    assert server._permission_browser_catalog()[2]["codex"]["state"] == "unknown"
    for job in probes:
        job()
    status = server._permission_browser_catalog()[2]

    assert calls == ["first", "second"]
    assert status["codex"]["reason"] == "second"


def test_live_probe_refreshes_the_cache_used_by_the_cards(monkeypatch, probes):
    calls = []
    _browser_probe_tools(monkeypatch)
    monkeypatch.setattr(server, "_is_wsl", lambda: True)

    def probe(browser, *, wsl):
        calls.append(wsl)
        return _unavailable_status(f"reason-{len(calls)}")

    monkeypatch.setattr(chrome_readiness, "personal_browser_status", probe)

    server._permission_browser_catalog()
    probes.pop()()
    assert calls == [True]
    for _ in range(2):
        server._managed_personal_status("chrome", allow_cached=False)
    assert calls == [True, True, True]

    displayed = server._permission_browser_catalog()[2]["codex"]["reason"]
    assert displayed == "reason-3"
    assert calls == [True, True, True]


def test_spawn_browser_catalog_bypasses_the_display_cache(monkeypatch, probes):
    calls = []
    managed = []
    tools = _browser_probe_tools(monkeypatch)
    monkeypatch.setattr(server, "_is_wsl", lambda: True)
    monkeypatch.setattr(server, "_browser_ego_state",
                        lambda: {"state": "not_installed", "reason": ""})
    monkeypatch.setattr(server, "_browser_prefs",
                        lambda: {"public_profile": None, "login_profiles": []})
    monkeypatch.setattr(chrome_readiness, "personal_browser_status",
                        lambda browser, *, wsl: managed.append(browser) or _unavailable_status("unavailable"))
    monkeypatch.setattr(chrome_readiness, "personal_browser_reason",
                        lambda *, wsl: calls.append(wsl) or ("unavailable", True))

    server._personal_browser_status({"codex"}, tools, {}, allow_cached=True)
    server._managed_personal_status("chrome", allow_cached=True)
    for job in probes:
        job()
    assert calls == [True]
    server._spawn_browser_catalog()

    # The picker bypasses both caches and shares the new probe with the legacy view.
    assert calls == [True]
    assert managed == ["chrome", "chrome"]

def test_background_check_cannot_replace_a_live_result(monkeypatch, probes):
    monkeypatch.setattr(server, "_is_wsl", lambda: True)
    reasons = iter(["live", "late"])
    monkeypatch.setattr(chrome_readiness, "personal_browser_status",
                        lambda *a, **kw: _unavailable_status(next(reasons)))
    check = server._managed_personal_status
    assert check("chrome", allow_cached=True)["state"] == "unknown"
    assert check("chrome", allow_cached=False)["reason"] == "live"
    probes.pop()()
    assert check("chrome", allow_cached=True)["reason"] == "live"


def test_stuck_display_probe_retries_once_after_one_minute(monkeypatch, probes):
    now = [100.]
    monkeypatch.setattr(server.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(server, "_is_wsl", lambda: True)
    reasons = iter(["previous", "retry", "late"])
    monkeypatch.setattr(chrome_readiness, "personal_browser_status",
                        lambda *a, **kw: _unavailable_status(next(reasons)))
    check = server._managed_personal_status
    check("chrome", allow_cached=False)
    now[0] = 116.
    assert check("chrome", allow_cached=True)["reason"] == "previous"
    now[0] = 175.9
    assert check("chrome", allow_cached=True)["reason"] == "previous"
    assert len(probes) == 1
    now[0] = 176.
    for _ in range(5):
        assert check("chrome", allow_cached=True)["reason"] == "previous"
    assert len(probes) == 2
    probes.pop()()
    probes.pop()()
    assert check("chrome", allow_cached=True)["reason"] == "retry"
