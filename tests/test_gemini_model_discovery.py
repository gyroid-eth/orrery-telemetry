"""Bounded Antigravity discovery and the independent Gemini spawn policy."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import urllib.error
import urllib.request

import pytest

import dashboard.provider_server as server


gemini = sys.modules["_orrery_provider_dashboard_gemini"]
BASE = SimpleNamespace(_SPAWN_MODELS=(), _codex_models=lambda: ())
FALLBACK = ["gemini-4-neon-high", "gemini-4-neon-medium", "gemini-4-neon-low"]


@pytest.fixture(autouse=True)
def _isolated_cache(monkeypatch):
    monkeypatch.setattr(gemini, "_CLI_CATALOG_CACHE", None)


def _fake_cli(monkeypatch, tmp_path: Path, body: str) -> Path:
    binary = tmp_path / "agy"
    binary.write_text(f"#!{sys.executable}\n{body}\n", encoding="utf-8")
    binary.chmod(0o755)
    monkeypatch.setenv("AGENTSTACK_GEMINI_BIN", str(binary))
    monkeypatch.delenv("AGENTSTACK_GEMINI_MODELS", raising=False)
    return binary


def test_cli_catalog_excludes_unavailable_fallbacks_and_other_providers(monkeypatch, tmp_path):
    rows = ("gemini-4-argon-medium\tMedium\n"
            "gemini-4-argon-high\tHigh\n"
            "gemini-4-argon-low\tLow\n"
            "gemini-4-argon-high\tDuplicate\n"
            "claude-opus-5-5-high\tClaude\n"
            "gpt-oss-120b-medium\tGPT\n"
            "gemini-invalid model\tInvalid\n")
    _fake_cli(monkeypatch, tmp_path, f"import sys\nsys.stdout.write({rows!r})")
    models, error, source = gemini._gemini_models_with_source(BASE)
    assert error == "" and source == "cli"
    assert models == ["gemini-4-argon-medium", "gemini-4-argon-high", "gemini-4-argon-low"]
    item = gemini._catalog_item(models, model_source=source)
    assert item["model_source"] == "cli"
    assert item["default_model"] == "gemini-4-argon-medium"
    assert item["model_efforts"]["gemini-4-argon-medium"] == [
        "low", "medium", "high"]


def test_default_is_the_current_light_model():
    assert gemini._catalog_item(FALLBACK)["default_model"] == "gemini-4-neon-high"


def test_default_follows_the_catalog_when_the_preferred_name_is_gone(monkeypatch):
    monkeypatch.setattr(gemini, "_discover_models",
                        lambda: ("gemini-5-carbon-low", "gemini-5-carbon-high"))
    models, error = gemini._gemini_models(BASE)
    assert error == ""
    assert models[0] == "gemini-5-carbon-low"


def test_stale_default_model_is_rejected_when_the_catalog_is_readable(monkeypatch, tmp_path):
    monkeypatch.setattr(gemini, "_discover_models", lambda: tuple(FALLBACK))
    result = server.do_spawn({
        "parent": "Parent", "task": "audit", "dir": str(tmp_path),
        "provider": "gemini", "model": "gemini-3.8-flash-high", "effort": "high",
        "resources": "src/**", "dry_run": True,
    })
    assert result == {
        "ok": False,
        "error": "model not allowed for provider gemini: gemini-3.8-flash-high",
    }


def test_single_effort_is_the_only_offered_effort():
    models = FALLBACK + ["gemini-4-argon-high"]
    catalog = gemini._catalog_item(models)
    assert catalog["model_efforts"]["gemini-4-argon-high"] == ["high"]
    assert catalog["model_efforts"]["gemini-4-neon-high"] == ["low", "medium", "high"]
    assert gemini._catalog_item(["custom-model"])["model_efforts"]["custom-model"] == [
        "low", "medium", "high"]


def test_xhigh_is_offered_only_for_families_with_that_variant():
    catalog = gemini._catalog_item(FALLBACK + [
        "gemini-4-neon-xhigh", "gemini-4-neon-low",
        "gemini-4-carbon-high", "gemini-4-argon-low", "gemini-4-argon-medium",
        "gemini-4-argon-high", "gemini-pro-orchestrator", "xhigh",
    ])
    assert catalog["efforts"] == ["low", "medium", "high", "xhigh"]
    levels = catalog["model_efforts"]
    assert levels["gemini-4-neon-high"] == ["low", "medium", "high", "xhigh"]
    assert levels["gemini-4-carbon-high"] == ["high"]
    assert "xhigh" not in levels["gemini-4-argon-high"]
    assert levels["gemini-pro-orchestrator"] == []
    assert levels["xhigh"] == ["low", "medium", "high"]


def test_cache_coalesces_concurrent_queries_and_override_skips_cli(monkeypatch, tmp_path):
    counter = tmp_path / "calls.txt"
    monkeypatch.setenv("AGY_TEST_COUNTER", str(counter))
    _fake_cli(monkeypatch, tmp_path, "import os,time\n"
              "with open(os.environ['AGY_TEST_COUNTER'], 'a') as f: f.write('call\\n')\n"
              "time.sleep(0.2)\nprint('gemini-4-argon-high\\tArgon')")
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: gemini._gemini_models(BASE)[0], range(6)))
    assert all(models == ["gemini-4-argon-high"] for models in results)
    assert counter.read_text().splitlines() == ["call"]

    monkeypatch.setenv("AGENTSTACK_GEMINI_MODELS", "custom-model")
    assert gemini._gemini_models_with_source(BASE) == (["custom-model"], "", "override")
    assert counter.read_text().splitlines() == ["call"]


def test_failure_recovers_soon_and_keeps_last_success(monkeypatch, tmp_path):
    _fake_cli(monkeypatch, tmp_path, "import os,sys\n"
              "if os.environ.get('AGY_TEST_FAIL') == '1': sys.exit(1)\n"
              "print('gemini-4-argon-high\\tArgon')")
    monkeypatch.setenv("AGY_TEST_FAIL", "1")
    assert gemini._gemini_models_with_source(BASE) == (FALLBACK, "", "bundled")
    assert gemini._CLI_CATALOG_CACHE[2] == ()

    monkeypatch.setenv("AGY_TEST_FAIL", "0")
    monkeypatch.setattr(gemini, "_CLI_CATALOG_CACHE", _expired())
    assert gemini._gemini_models(BASE)[0] == ["gemini-4-argon-high"]

    monkeypatch.setenv("AGY_TEST_FAIL", "1")
    monkeypatch.setattr(gemini, "_CLI_CATALOG_CACHE", _expired())
    assert gemini._gemini_models(BASE)[0] == ["gemini-4-argon-high"]
    _wait_for_refresh()
    assert gemini._gemini_models(BASE)[0] == ["gemini-4-argon-high"]
    # A list nobody could confirm for a day is no longer shown.
    monkeypatch.setattr(gemini, "_CLI_CATALOG_CACHE", _expired(gemini._CLI_CATALOG_STALE))
    assert gemini._gemini_models_with_source(BASE) == (FALLBACK, "", "bundled")


def _expired(age=gemini._CLI_CATALOG_TTL):
    key, _, models, _ = gemini._CLI_CATALOG_CACHE
    return key, 0, models, time.monotonic() - age


def _wait_for_refresh():
    for thread in threading.enumerate():
        if thread.name == "agy-models":
            thread.join(10)
            assert not thread.is_alive()


def test_an_expired_list_is_answered_at_once_while_one_process_reads_the_next(monkeypatch, tmp_path):
    calls, gate = tmp_path / "calls.txt", tmp_path / "gate"
    monkeypatch.setenv("AGY_TEST_COUNTER", str(calls))
    monkeypatch.setenv("AGY_TEST_GATE", str(gate))
    _fake_cli(monkeypatch, tmp_path, "import os,time\n"
              "with open(os.environ['AGY_TEST_COUNTER'], 'a') as f: f.write('call\\n')\n"
              "n = len(open(os.environ['AGY_TEST_COUNTER']).readlines())\n"
              "while n > 1 and not os.path.exists(os.environ['AGY_TEST_GATE']): time.sleep(0.02)\n"
              "print(f'gemini-{n}-argon-high\\tArgon')")
    assert gemini._gemini_models(BASE)[0] == ["gemini-1-argon-high"]
    monkeypatch.setattr(gemini, "_CLI_CATALOG_CACHE", _expired())
    # The CLI cannot finish before the gate opens, so none of these waited for it.
    for _ in range(4):
        assert gemini._gemini_models(BASE)[0] == ["gemini-1-argon-high"]
    gate.touch()
    _wait_for_refresh()
    assert gemini._gemini_models(BASE)[0] == ["gemini-2-argon-high"]
    assert calls.read_text().splitlines() == ["call"] * 2


def test_a_roster_card_does_not_wait_for_the_first_list(monkeypatch, tmp_path):
    gate, calls = tmp_path / "gate", tmp_path / "calls.txt"
    _fake_cli(monkeypatch, tmp_path, "import os,time\n"
              f"open({str(calls)!r}, 'a').write('call\\n')\n"
              f"while not os.path.exists({str(gate)!r}): time.sleep(0.02)\n"
              "print('gemini-4-argon-low\\tArgon')")
    before = gemini.model_efforts_for("gemini-4-argon-low")
    lists, cards = [], []
    readers = [threading.Thread(target=lambda: lists.append(gemini._gemini_models(BASE)[0])) for _ in range(2)]
    for reader in readers:
        reader.start()
    deadline = time.monotonic() + 10
    while not calls.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    card = threading.Thread(target=lambda: cards.append(
        (gemini.model_efforts_for("gemini-4-argon-low"), gemini.known_models())), daemon=True)
    card.start()
    card.join(2)
    answered = list(cards)
    gate.touch()
    for reader in readers:
        reader.join(10)
    assert answered == [(before, ())]
    assert lists == [["gemini-4-argon-low"]] * 2 and calls.read_text().splitlines() == ["call"]
    assert gemini.model_efforts_for("gemini-4-argon-low") == ("low",)
    assert gemini.known_models() == ("gemini-4-argon-low",)


@pytest.mark.parametrize("body", [
    "import sys; sys.exit(1)",
    "print('claude-opus-5-5-high\\tClaude')",
    "print('gemini-4-argon-high invalid-no-tab')",
    "import sys; sys.stdout.buffer.write(b'gemini-4-argon-high\\tArgon\\n'*6000)",
    "import sys; sys.stdout.buffer.write(b'\\xff\\xfe')",
    "for i in range(129): print(f'gemini-test-{i}\\tTest')",
])
def test_cli_invalid_response_falls_back(monkeypatch, tmp_path, body):
    _fake_cli(monkeypatch, tmp_path, body)
    assert gemini._gemini_models(BASE) == (FALLBACK, "")


def test_cli_timeout_is_bounded(monkeypatch, tmp_path):
    _fake_cli(monkeypatch, tmp_path, "import time; time.sleep(3)")
    monkeypatch.setattr(gemini, "_CLI_CATALOG_TIMEOUT", 0.1)
    assert gemini._gemini_models(BASE) == (FALLBACK, "")


@pytest.mark.skipif(os.name != "posix", reason="Requires POSIX process-group handling")
def test_cli_timeout_keeps_fallback_when_group_cleanup_is_denied(monkeypatch, tmp_path):
    from unittest.mock import MagicMock, Mock

    _fake_cli(monkeypatch, tmp_path, "pass")
    process = Mock()
    selector = MagicMock()
    selector.__enter__.return_value.select.return_value = []
    monkeypatch.setattr(gemini.selectors, "DefaultSelector", lambda: selector)
    monkeypatch.setattr(gemini.subprocess, "Popen", Mock(return_value=process))
    denied = Mock(side_effect=PermissionError())
    monkeypatch.setattr(gemini.os, "killpg", denied)

    assert gemini._gemini_models_with_source(BASE) == (FALLBACK, "", "bundled")
    denied.assert_called_once_with(process.pid, signal.SIGKILL)
    process.wait.assert_called_once_with(timeout=1)
    process.stdout.close.assert_called_once_with()


def test_explicit_allow_list_spawn_does_not_query_cli(monkeypatch, tmp_path):
    def unexpected():
        pytest.fail("An explicit Gemini allow-list started model discovery")
    monkeypatch.setattr(gemini, "_discover_models", unexpected)
    monkeypatch.setenv("AGENTSTACK_GEMINI_MODELS", "gemini-4-argon-high")
    result = server.do_spawn({"parent":"Parent", "task":"audit", "dir":str(tmp_path),
                              "provider":"gemini", "model":"gemini-4-argon-high",
                              "effort":"high", "resources":"../invalid", "dry_run":True})
    assert result["ok"] is False
    assert result["error"].startswith("resource must not contain parent traversal: ../invalid. ")
    assert "repository-relative paths that exclude .git" in result["error"]


@pytest.mark.parametrize("browser_navigation", [False, True])
def test_cross_origin_catalog_request_does_not_trigger_discovery(monkeypatch, browser_navigation):
    # Non-navigation requests fail at the existing authority guard. A cross-
    # site navigation passes that guard but must fail before model discovery.
    calls: list[str] = []
    monkeypatch.setattr(server, "spawn_names_payload", lambda: calls.append("read") or {})
    http = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    worker = threading.Thread(target=http.handle_request, daemon=True)
    worker.start()
    headers = ({"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"}
               if browser_navigation else
               {"Origin": "https://example.invalid", "Sec-Fetch-Site": "cross-site"})
    request = urllib.request.Request(
        f"http://127.0.0.1:{http.server_port}/api/spawn-names", headers=headers,
    )
    try:
        with pytest.raises(urllib.error.HTTPError) as raised:
            urllib.request.urlopen(request, timeout=5)
        assert raised.value.code == 403
        body = raised.value.read()
        if browser_navigation:
            assert json.loads(body) == {"error":"cross_origin_spawn_names_request"}
        else:
            assert b"Untrusted dashboard authority" in body
    finally:
        worker.join(timeout=6)
        http.server_close()
    assert not worker.is_alive()
    assert calls == []


def test_same_origin_catalog_request_still_works(monkeypatch):
    monkeypatch.setattr(server, "spawn_names_payload", lambda: {"providers":[]})
    http = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    worker = threading.Thread(target=http.handle_request, daemon=True)
    worker.start()
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{http.server_port}/api/spawn-names", timeout=5,
        ) as response:
            assert json.loads(response.read()) == {"providers":[]}
    finally:
        worker.join(timeout=6)
        http.server_close()
    assert not worker.is_alive()


@pytest.mark.skipif(os.name != "posix", reason="Requires a separate POSIX process group")
@pytest.mark.parametrize("failure", ["timeout", "overflow"])
def test_aborted_cli_kills_inherited_stdout_child_after_parent_exit(monkeypatch, tmp_path, failure):
    marker = tmp_path / "owned-processes.txt"
    child_code = ("import time; time.sleep(3)" if failure == "timeout" else
                  "import os,time; time.sleep(0.15); os.write(1,b'x'*70000); time.sleep(3)")
    _fake_cli(monkeypatch, tmp_path, "import os,subprocess,sys\n"
              f"child = subprocess.Popen([sys.executable,'-c',{child_code!r}], "
              "stdin=subprocess.DEVNULL,stderr=subprocess.DEVNULL)\n"
              "with open(os.environ['AGY_TEST_OWNED'], 'w') as f:\n"
              "    f.write(f'{os.getpid()} {os.getpgrp()} {child.pid}')")
    monkeypatch.setenv("AGY_TEST_OWNED", str(marker))
    # Allow the wrapper to record its child before timing out the inherited stdout pipe.
    monkeypatch.setattr(gemini, "_CLI_CATALOG_TIMEOUT", 1.5)

    def active(pid):
        result = subprocess.run(["ps", "-p", str(pid), "-o", "stat="],
                                capture_output=True, text=True, timeout=2)
        state = result.stdout.strip()
        return result.returncode == 0 and bool(state) and not state.startswith("Z")

    try:
        started = time.monotonic()
        assert gemini._gemini_models(BASE) == (FALLBACK, "")
        assert time.monotonic() - started < 2.5
        parent_pid, group_id, child_pid = map(int, marker.read_text().split())
        assert parent_pid == group_id != os.getpgrp()
        assert not active(parent_pid)
        for _ in range(15):
            if not active(child_pid):
                break
            time.sleep(0.03)
        assert not active(child_pid), "aborted CLI left an inherited-stdout child running"
    finally:
        # A failed regression must not leave a live fixture process behind.
        if marker.exists():
            _, group_id, child_pid = map(int, marker.read_text().split())
            try:
                if group_id != os.getpgrp() and os.getpgid(child_pid) == group_id:
                    os.killpg(group_id, signal.SIGKILL)
            except ProcessLookupError:
                pass


@pytest.mark.skipif(os.name != "posix", reason="Requires POSIX process-group handling")
def test_successful_catalog_read_does_not_signal_process_group(monkeypatch, tmp_path):
    _fake_cli(monkeypatch, tmp_path, "print('gemini-4-argon-high\\tArgon')")
    def unexpected_group_signal(*_):
        pytest.fail("a completed catalog read must not signal a recycled process group")
    monkeypatch.setattr(gemini.os, "killpg", unexpected_group_signal)
    assert gemini._gemini_models(BASE) == (["gemini-4-argon-high"], "")
