"""Synthetic Codex quota reads. Never start Codex or use an installed home."""
from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from dashboard.quotas import build_default_service
from dashboard.quotas import codex
from dashboard.quotas.service import QuotaService


def _usage(account, used, *, reset=None):
    return {
        "accountId": account,
        "rateLimits": {
            "primary": {"usedPercent": used, "windowDurationMins": 300, "resetsAt": reset},
        },
    }


def test_relogin_at_same_home_never_restores_another_accounts_windows(tmp_path, monkeypatch):
    # The file metadata alone cannot identify the account in a new response.
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    (tmp_path / "auth.json").touch()
    now = [1000]
    monkeypatch.setattr(codex, "time", SimpleNamespace(time=lambda: now[0]))
    outcomes = iter([
        _usage("fixture-first", 73),
        {"accountId": "fixture-second", "rateLimits": {}},
        _usage("fixture-second", 16),
    ])

    def read(command, *, timeout):
        return next(outcomes)

    provider = codex.CodexQuotaProvider(command="fixture", reader=read)
    service = QuotaService([provider], clock=lambda: now[0])
    first = service.read_all()["providers"][0]
    assert first["buckets"][0]["remaining_percent"] == 27
    now[0] += provider.ttl_seconds + 1
    switched = service.read_all()["providers"][0]
    assert switched["buckets"] == []
    assert switched["last_observed_at"] is None
    now[0] += provider.ttl_seconds + 1
    current = service.read_all()["providers"][0]
    assert current["buckets"][0]["remaining_percent"] == 84
    assert current["buckets"][0]["value_status"] == "current"
    assert "fixture-second" not in json.dumps(current)


@pytest.mark.parametrize("identifier", [None, "", "   ", 3])
def test_unidentified_read_only_counts_once_and_discards_previous(tmp_path, monkeypatch, identifier):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    (tmp_path / "auth.json").touch()
    now = [1000]
    monkeypatch.setattr(codex, "time", SimpleNamespace(time=lambda: now[0]))
    outcomes = iter([_usage("fixture-known", 55), _usage(identifier, 65)])

    def read(command, *, timeout):
        return next(outcomes)

    service = QuotaService([codex.CodexQuotaProvider("fixture", reader=read)], clock=lambda: now[0])
    assert service.read_all()["providers"][0]["buckets"][0]["used_percent"] == 55
    now[0] += 121
    assert service.read_all()["providers"][0]["buckets"][0]["used_percent"] == 65
    now[0] += 1  # Still inside the TTL. No reading may be reused.
    unavailable = service.read_all()["providers"][0]
    assert unavailable["buckets"] == []
    assert unavailable["last_observed_at"] is None


def test_change_during_refresh_cannot_publish_the_previous_login(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    auth = tmp_path / "auth.json"
    auth.touch()
    now = [1000]
    monkeypatch.setattr(codex, "time", SimpleNamespace(time=lambda: now[0]))

    def read(command, *, timeout):
        if now[0] == 1000:
            return _usage("fixture-first", 73)
        auth.write_bytes(b"changed")
        raise TimeoutError

    service = QuotaService([codex.CodexQuotaProvider("fixture", reader=read)], clock=lambda: now[0])
    assert service.read_all()["providers"][0]["status"] == "ok"
    now[0] += 121
    result = service.read_all()["providers"][0]
    assert result["buckets"] == [] and result["last_observed_at"] is None


def test_login_change_while_waiting_for_another_provider_hides_finished_read(tmp_path, monkeypatch):
    from threading import Event
    from dashboard.quotas.base import QuotaSnapshot

    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    auth = tmp_path / "auth.json"
    auth.touch()
    finished = Event()
    provider = codex.CodexQuotaProvider("fixture", reader=lambda *a, **kw: _usage("fixture-first", 73))

    class Other:
        provider_name = source_name = "other"
        ttl_seconds = 60

        def read(self):
            assert finished.wait(3)
            auth.write_bytes(b"changed")
            return QuotaSnapshot("other", "other", 1000, "unavailable")

    service = QuotaService([provider, Other()])
    original = service._read_provider

    def mark_finished(current):
        result = original(current)
        if current is provider:
            finished.set()
        return result

    monkeypatch.setattr(service, "_read_provider", mark_finished)
    row = service.read_all()["providers"][0]
    assert row["status"] == "unavailable"
    assert row["buckets"] == [] and row["last_observed_at"] is None


def test_previous_window_loses_its_numbers_at_reset(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    (tmp_path / "auth.json").touch()
    now = [1000]
    monkeypatch.setattr(codex, "time", SimpleNamespace(time=lambda: now[0]))

    def read(command, *, timeout):
        if now[0] == 1000:
            return _usage("fixture-known", 57, reset=1150)
        raise TimeoutError

    service = QuotaService([codex.CodexQuotaProvider("fixture", reader=read)], clock=lambda: now[0])
    assert service.read_all()["providers"][0]["status"] == "ok"
    now[0] += 121
    assert service.read_all()["providers"][0]["buckets"][0]["value_status"] == "previous"
    now[0] = 1150
    bucket = service.read_all()["providers"][0]["buckets"][0]
    assert bucket["value_status"] == "unknown"
    assert "remaining_percent" not in bucket and "used_percent" not in bucket
    now[0] = 1601
    assert service.read_all()["providers"][0]["buckets"] == []


def _service(monkeypatch, home, setting, read):
    monkeypatch.setenv("CODEX_HOME", str(home))
    if setting is None:
        monkeypatch.delenv("AGENTSTACK_CODEX_HOMES", raising=False)
    else:
        monkeypatch.setenv("AGENTSTACK_CODEX_HOMES", setting)
    monkeypatch.setattr(codex, "_read_app_server_rate_limits", read)
    service = build_default_service()
    # Exercise registration and service caching without querying other providers.
    service.providers = [p for p in service.providers if isinstance(p, codex.CodexQuotaProvider)]
    return service


@pytest.mark.parametrize("named,previous", [(False, False), (False, True), (True, True)])
def test_overlapping_codex_reads_return_without_waiting_or_reusing_quota(tmp_path, monkeypatch, named, previous):
    from concurrent.futures import ThreadPoolExecutor, wait
    from threading import Event

    now = [1000]
    monkeypatch.setattr(codex, "time", SimpleNamespace(time=lambda: now[0]))
    home = tmp_path / "extra" if named else tmp_path
    home.mkdir(exist_ok=True)
    (home / "auth.json").touch()
    setting = json.dumps({"Garden": str(home)}) if named else None
    entered, release = Event(), Event()
    calls = []

    def read(command, *, timeout, home):
        if previous and now[0] == 1000:
            return _usage("fixture-known", 21)
        calls.append(home)
        entered.set()
        release.wait(10)
        raise TimeoutError

    service = _service(monkeypatch, tmp_path, setting, read)
    service.providers = service.providers[-1:]  # Only contend for the selected home.
    service._clock = lambda: now[0]
    if previous:
        assert service.read_all()["providers"][-1]["buckets"][0]["remaining_percent"] == 79
        now[0] += 121
    with ThreadPoolExecutor(max_workers=4) as pool:
        first = pool.submit(service.read_all)
        try:
            assert entered.wait(3)
            others = [pool.submit(service.read_all) for _ in range(3)]
            _, pending = wait(others, timeout=3)
            assert not pending, "overlapping requests queued behind the reader"
            for future in others:
                [row] = future.result()["providers"]
                assert row["provider"] == ("codex:Garden" if named else "codex")
                assert row["status"] == "unavailable" and row["reason"] == "refresh_in_progress"
                assert row["buckets"] == [] and row["last_observed_at"] is None
                assert row["checked_at"] is None
        finally:
            release.set()
    assert calls == [home]
    failed = first.result()["providers"][-1]
    assert failed["reason"] == "provider_read_failed"
    if previous:
        assert failed["buckets"][0]["value_status"] == "previous"
    else:
        assert failed["buckets"] == []


@pytest.mark.parametrize("primary", [True, False])
def test_codex_reads_follow_a_retargeted_home_link(tmp_path, monkeypatch, primary):
    first, second = tmp_path / "first", tmp_path / "second"
    for folder in (first, second):
        folder.mkdir()
        (folder / "auth.json").touch()
    link = tmp_path / "selected"
    link.symlink_to(first, target_is_directory=True)
    # The default can also be named through a different path to the same folder.
    setting = json.dumps({"Garden": str(first if primary else link)})

    def read(command, *, timeout, home):
        if home.resolve() == second.resolve():
            return _usage("fixture-second", 52)
        return _usage("fixture-first", 21)

    service = _service(monkeypatch, link if primary else tmp_path, setting, read)
    before = service.read_all()["providers"]
    assert len(before) == (1 if primary else 2)
    assert before[-1]["buckets"][0]["remaining_percent"] == 79
    link.unlink()
    link.symlink_to(second, target_is_directory=True)
    row = service.read_all()["providers"][-1]
    assert row["provider"] == ("codex" if primary else "codex:Garden")
    assert row["account_name"] == "Garden"
    assert row["buckets"][0]["remaining_percent"] == 48


@pytest.mark.parametrize("alias", [False, True])
def test_default_and_named_homes_are_distinct_and_do_not_expose_ids(tmp_path, monkeypatch, caplog, alias):
    current, other = tmp_path / "start", tmp_path / "extra"
    for home in (current, other):
        home.mkdir()
        (home / "auth.json").touch()
    names = {"Garden": str(other)}
    if alias:
        link = tmp_path / "link"
        link.symlink_to(current, target_is_directory=True)
        names["Studio"] = str(link)
    calls = []
    now = [1000]
    monkeypatch.setattr(codex, "time", SimpleNamespace(time=lambda: now[0]))

    def read(command, *, timeout, home=None):
        assert os.environ["CODEX_HOME"] == str(current)
        calls.append(home)
        if home == other and now[0] > 1000:
            raise TimeoutError("fixture-hidden-two")
        return _usage("fixture-hidden-one", 21) if home == current else _usage("fixture-hidden-two", 52)

    service = _service(monkeypatch, current, json.dumps(names), read)
    service._clock = lambda: now[0]
    first = service.read_all()
    assert [r["provider"] for r in first["providers"]] == ["codex", "codex:Garden"]
    assert [r["account_name"] for r in first["providers"]] == ["Studio" if alias else "default", "Garden"]
    assert [r["buckets"][0]["used_percent"] for r in first["providers"]] == [21, 52]
    assert service.read_all() == first
    assert sorted(calls) == sorted((current, other))
    now[0] += 121
    rows = service.read_all()["providers"]
    assert [r["buckets"][0]["value_status"] for r in rows] == ["current", "previous"]
    assert rows[1]["buckets"][0]["used_percent"] == 52
    (other / "auth.json").unlink()
    now[0] += 1
    signed_out = service.read_all()["providers"][1]
    assert signed_out["buckets"] == [] and signed_out["last_observed_at"] is None
    exposed = json.dumps([first, rows, signed_out]) + caplog.text
    assert "fixture-hidden" not in exposed and str(tmp_path) not in exposed


@pytest.mark.parametrize("setting", [
    None, "", "{}", "{bad", "[]", '{"A":"relative"}', '{"default":"OTHER"}',
    '{"A":"CURRENT","A":"OTHER"}', '{"A":"CURRENT","B":"CURRENT/."}',
    '{"":"OTHER"}', '{"A":4}', '{"A":"OTHER/missing"}',
])
def test_bad_configuration_is_separate_and_never_removes_default(tmp_path, monkeypatch, setting):
    other = tmp_path / "extra"
    other.mkdir()
    if setting:
        setting = setting.replace("CURRENT", str(tmp_path)).replace("OTHER", str(other))
    calls = []

    def read(command, *, timeout, home=None):
        calls.append(home or Path(os.environ["CODEX_HOME"]))
        return _usage(None, 35)

    result = _service(monkeypatch, tmp_path, setting, read).read_all()
    assert calls == [tmp_path]
    [row] = result["providers"]
    assert row["provider"] == "codex"
    assert row["buckets"][0]["used_percent"] == 35
    if setting in (None, "", "{}"):
        assert "codex_homes_error" not in result
    else:
        assert result.get("codex_homes_error") == "invalid_config"
        assert str(tmp_path) not in json.dumps(result)
        assert row["account_name"] == "default"
    assert not (other / "missing").exists()


def test_home_override_only_reaches_the_child_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    extra = tmp_path / "other"
    extra.mkdir()
    received = []

    def capture(command, **kwargs):
        received.append((kwargs.get("env") or os.environ).get("CODEX_HOME"))
        raise OSError

    monkeypatch.setattr(codex.subprocess, "Popen", capture)
    monkeypatch.setenv("AGENTSTACK_CODEX_HOMES", json.dumps({"Garden": str(extra)}))
    service = build_default_service()
    for provider in service.providers:
        if isinstance(provider, codex.CodexQuotaProvider):
            with pytest.raises(OSError):
                provider.read()
    assert received == [str(tmp_path), str(extra)]
    assert os.environ["CODEX_HOME"] == str(tmp_path)
