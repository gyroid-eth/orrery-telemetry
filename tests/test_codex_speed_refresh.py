"""Refresh is an explicit same-origin request to the selected fake CLI only."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sys
import threading
import urllib.error
import urllib.request

import pytest

import dashboard.provider_server as server
from test_spawn_child_parent_lineage import _codex_child, _launched, _spawn
from test_spawn_dry_run import spawn_http
from test_spawn_speed import FAST, MODEL, OTHER, cache, get_codex, request, row


REFRESH = "?view=models&refresh=1"
SCRIPT = r"""
import json, pathlib, sys
if sys.argv[1:] == ["--version"]:
    print("codex-cli 0.179.0")
    sys.exit(0)
if sys.argv[1:] == ["--help"]:
    print("--ask-for-approval <POLICY>")
    sys.exit(0)
assert sys.argv[1:] == ["app-server", "--stdio"]
root = pathlib.Path(__file__).parent
mode = (root / "mode").read_text()
with (root / "calls").open("a") as stream:
    stream.write("called\n")
for line in sys.stdin:
    msg = json.loads(line)
    method = msg["method"]
    if method == "initialize":
        result = {}
    elif method == "initialized":
        continue
    else:
        assert method == "model/list" and msg["params"]["includeHidden"] is False
        if mode == "error":
            print(json.dumps({"id": msg["id"], "error": {"message": "private-value"}}), flush=True)
            continue
        if mode == "overflow":
            print("x" * (2 * 1024 * 1024 + 1), flush=True)
            continue
        if "cursor" not in msg["params"]:
            result = {"data": [{"model": OTHER, "hidden": True, "serviceTiers": FAST}], "nextCursor": "next"}
        else:
            assert msg["params"]["cursor"] == "next"
            item = {"model": MODEL, "hidden": False, "serviceTiers": FAST,
                    "defaultServiceTier": "priority", "description": "private-value"}
            result = {"data": [item], "nextCursor": "next" if mode == "loop" else None}
    print(json.dumps({"id": msg["id"], "result": result}), flush=True)
"""


@pytest.fixture
def selected_cli(monkeypatch, tmp_path):
    home = tmp_path / "codex"
    home.mkdir()
    binary = tmp_path / "fixture-cli"
    binary.write_text(f"#!{sys.executable}\nMODEL, OTHER, FAST = {MODEL!r}, {OTHER!r}, {FAST!r}\n" + SCRIPT)
    binary.chmod(0o700)
    (tmp_path / "mode").write_text("normal")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("AGENTSTACK_HOME", str(tmp_path / "stack"))
    monkeypatch.setenv("AGENTSTACK_RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setenv("AGENTSTACK_GEMINI_MODELS", "gemini-4-argon-high")
    monkeypatch.setenv("AGENTSTACK_CODEX_MODELS", f"{MODEL},{OTHER}")
    monkeypatch.setattr(server, "SPAWN_SCRIPT", str(tmp_path / "mode"))
    monkeypatch.setattr(server, "_project_key", lambda: "/project")
    policy = server.codex_models.LauncherPolicy(str(binary), (0, 179, 0))
    monkeypatch.setattr(server.codex_models, "resolve_launcher", lambda: policy)
    monkeypatch.setattr(server, "_spawn_picker_fields", lambda *_: {})
    return home


@pytest.mark.parametrize("key", ["fixture", "", None], ids=["set", "empty", "unset"])
def test_speed_probe_omits_api_key_only_in_child(monkeypatch, tmp_path, key):
    expected = {"HOME": str(tmp_path), "CODEX_HOME": str(tmp_path / "codex"), "PATH": "/fixture/bin"}
    parent = expected.copy()
    if key is not None:
        parent["OPENAI_API_KEY"] = key
    monkeypatch.setattr(os, "environ", parent.copy())

    def probe(command, *, env=None, **kwargs):
        assert command == ["fixture-cli", "app-server", "--stdio"]
        assert os.environ == parent
        child = os.environ if env is None else env
        assert child == expected
        raise OSError("fixture launch failure")

    monkeypatch.setattr(server.codex_speeds.subprocess, "Popen", probe)
    with pytest.raises(OSError, match="fixture launch failure"):
        server.codex_speeds._query("fixture-cli")
    assert os.environ == parent


@pytest.mark.parametrize("change", [
    "none", "timestamp", "timestamp-success", "settings", "exception",
    "identity", "home", "cli", "replacement", "version", "runtime",
])
def test_overlapping_refresh_shares_only_the_same_target(selected_cli, monkeypatch, change):
    speeds = server.codex_speeds
    home = selected_cli
    cache(home, age=301)
    launcher = server.codex_models.resolve_launcher()
    started, joined, release = threading.Event(), threading.Event(), threading.Event()
    calls = []

    def resolve():
        if started.is_set():
            joined.set()
        return launcher

    def query(binary):
        calls.append(binary)
        if len(calls) == 1:
            started.set()
            assert release.wait(5)
            if change == "exception":
                raise ArithmeticError("fixture exception")
            if change != "timestamp-success":
                raise TimeoutError("fixture timeout")
        assert release.is_set()
        return {MODEL: "fast"}

    monkeypatch.setattr(server.codex_models, "resolve_launcher", resolve)
    monkeypatch.setattr(speeds, "_query", query)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(speeds.refresh)
        try:
            assert started.wait(5)
            if change in ("timestamp", "timestamp-success"):
                cache(home, age=600)
            elif change == "settings":
                (home / "config.toml").write_text('service_tier = "default"\n')
            elif change == "identity":
                cache(home, age=301, identity="other")
            elif change == "home":
                home = home.parent / "other-home"
                home.mkdir()
                monkeypatch.setenv("CODEX_HOME", str(home))
                cache(home, age=301)
            elif change == "cli":
                launcher = server.codex_models.LauncherPolicy(str(home / "other-cli"), launcher.version)
            elif change == "replacement":
                Path(launcher.binary).write_text("replacement")
            elif change == "runtime":
                monkeypatch.setenv("AGENTSTACK_RUNTIME_DIR", str(home.parent / "other-runtime"))
            elif change == "version":
                launcher = server.codex_models.LauncherPolicy(launcher.binary, (0, 178, 0))
            second = pool.submit(speeds.refresh)
            assert joined.wait(5)
            assert not second.done()
        finally:
            release.set()
        if change == "exception":
            with pytest.raises(ArithmeticError, match="fixture exception"):
                first.result(timeout=5)
        else:
            first.result(timeout=5)
        second.result(timeout=5)

    if change in ("none", "timestamp", "timestamp-success", "settings", "exception"):
        assert len(calls) == 1
        assert server.codex_models.provider_catalog()["model_speeds"][MODEL] == []
        assert server.do_spawn(request(home, speed="fast"))["error_code"] == "speed_catalog_stale"
        speeds.refresh()  # A later request can retry, even with no change to the target.
    assert len(calls) == 2 and calls[-1] == launcher.binary
    expected = "standard" if change == "settings" else "fast"
    assert server.codex_models.provider_catalog()["model_speed_defaults"][MODEL] == expected
    assert server.do_spawn(request(home, speed="fast"))["ok"]


def test_only_explicit_refresh_reads_all_pages_once_and_spawn_uses_the_result(selected_cli, spawn_http):
    home = selected_cli
    calls = home.parent / "calls"
    native = cache(home, row(), row(OTHER), age=301)
    original = native.read_bytes()
    before = get_codex(spawn_http, "?view=models")
    get_codex(spawn_http, "?refresh=1")
    get_codex(spawn_http, "?view=models&refresh=0")
    assert not calls.exists()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: get_codex(spawn_http, REFRESH), range(2)))
    assert calls.exists() and calls.read_text().splitlines() == ["called"]
    for provider in (*results, get_codex(spawn_http, REFRESH), get_codex(spawn_http)):
        assert provider["model_speeds"] == {MODEL: ["standard", "fast"], OTHER: []}
        assert provider["model_speed_defaults"] == {MODEL: "fast", OTHER: ""}
        for key in ("models", "default_model", "model_efforts", "model_effort_defaults"):
            assert provider[key] == before[key]
        assert "private-value" not in json.dumps(provider)
    assert server.do_spawn(request(home, speed="standard"))["ok"]
    assert server.do_spawn(request(home, model=OTHER, speed="fast"))["error_code"] == "speed_not_declared"
    assert calls.read_text().splitlines() == ["called"]
    assert native.read_bytes() == original
    for path in (home.parent / "runtime").glob("*.json"):
        assert "private-value" not in path.read_text()
        assert path.stat().st_mode & 0o077 == 0
    cache(home, row(service_tiers=[]))
    assert server.do_spawn(request(home, speed="fast"))["error_code"] == "speed_not_declared"
    assert get_codex(spawn_http, REFRESH)["model_speeds"][MODEL] == []
    assert calls.read_text().splitlines() == ["called"]


def test_missing_tier_metadata_can_be_refreshed_for_the_separate_launcher(selected_cli, spawn_http, monkeypatch):
    root = selected_cli.parent
    env, args = _codex_child(root, "CopperFixture", "--model", MODEL, "--speed", "standard")
    home = Path(env["CODEX_HOME"])
    monkeypatch.setenv("CODEX_HOME", str(home))
    env["AGENTSTACK_CODEX_BIN"] = server.codex_models.resolve_launcher().binary
    env["AGENTSTACK_CODEX_MODELS"] = f"{MODEL},{OTHER}"
    incomplete = row()
    del incomplete["service_tiers"]
    native = cache(home, incomplete)
    original = native.read_bytes()
    assert not get_codex(spawn_http, "?view=models").get("model_speeds", {}).get(MODEL)
    assert not (root / "calls").exists()
    assert get_codex(spawn_http, REFRESH).get("model_speeds", {}).get(MODEL) == ["standard", "fast"]
    result = _spawn(env, args)
    assert result.returncode == 0 and _launched(env), result.stderr
    assert "AGENTSTACK_CODEX_SERVICE_TIER=default" in Path(env["FAKE_TMUX_LOG"]).read_text().split("\034")
    assert native.read_bytes() == original and (root / "calls").read_text().splitlines() == ["called"]


@pytest.mark.parametrize("mode", ["error", "loop", "overflow"])
def test_failed_refresh_never_restores_old_speed_or_part_of_a_page(selected_cli, spawn_http, mode):
    home = selected_cli
    cache(home, age=301)
    (home.parent / "mode").write_text(mode)
    before = get_codex(spawn_http, "?view=models")
    after = get_codex(spawn_http, REFRESH)
    assert (home.parent / "calls").exists()
    assert after["model_speeds"][MODEL] == [] and after["model_speed_defaults"][MODEL] == ""
    assert after["models"] == before["models"] and after["model_efforts"] == before["model_efforts"]
    assert "private-value" not in json.dumps(after)
    assert server.do_spawn(request(home, speed="fast"))["error_code"] == "speed_catalog_stale"
    assert server.do_spawn(request(home))["ok"]


def test_refresh_is_bound_to_the_selected_home_and_cli(selected_cli, spawn_http, monkeypatch):
    home = selected_cli
    policy = server.codex_models.resolve_launcher()
    get_codex(spawn_http, REFRESH)
    assert server.do_spawn(request(home, speed="fast"))["ok"]
    for changed in (server.codex_models.LauncherPolicy(policy.binary, (0, 178, 0)),
                    server.codex_models.LauncherPolicy(str(home / "different"), policy.version)):
        monkeypatch.setattr(server.codex_models, "resolve_launcher", lambda: changed)
        assert server.do_spawn(request(home, speed="fast"))["error_code"] == "speed_catalog_unavailable"
    monkeypatch.setattr(server.codex_models, "resolve_launcher", lambda: policy)
    monkeypatch.setenv("CODEX_HOME", str(home.parent / "other-home"))
    assert server.do_spawn(request(home, speed="fast"))["error_code"] == "speed_catalog_unavailable"


def test_cross_site_navigation_cannot_start_discovery(selected_cli, spawn_http):
    req = urllib.request.Request(spawn_http.url + "/api/spawn-names" + REFRESH,
                                 headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"})
    with pytest.raises(urllib.error.HTTPError) as exc:
        urllib.request.urlopen(req, timeout=5)
    assert exc.value.code == 403
    assert not (selected_cli.parent / "calls").exists()
