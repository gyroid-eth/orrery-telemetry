"""Per-launch speed choices at the public picker, spawn and cold child boundaries."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace
import urllib.request

import pytest

import dashboard.provider_server as server
from test_codex_initial_prompt_argv import SHELLS, _child_scripts, _run_child, _task_file
from test_spawn_child_parent_lineage import _codex_child, _launched, _spawn
from test_spawn_dry_run import preview_env, spawn_http


MODEL = "gpt-6.1-sol"
OTHER = "gpt-6-luna"
FAST = [{"id": "priority", "name": "Fast"}]


def row(model=MODEL, **fields):
    return {"slug": model, "visibility": "list", "supported_reasoning_levels": [{"effort": "high"}],
            "default_reasoning_level": "high", "service_tiers": FAST, **fields}


def cache(home, *rows, age=0, **fields):
    path = home / "models_cache.json"
    fetched = datetime.fromtimestamp(time.time() - age, timezone.utc).isoformat()
    path.write_text(json.dumps({"fetched_at": fetched, "models": rows or [row()], **fields}))
    return path


def get_codex(post, query=""):
    with urllib.request.urlopen(post.url + "/api/spawn-names" + query, timeout=12) as response:
        return next(p for p in json.load(response)["providers"] if p["id"] == "codex")


def request(home, **fields):
    return {"standalone": True, "provider": "codex", "model": MODEL, "effort": "high",
            "task": "fixture", "dir": str(home), "dry_run": True, **fields}


@pytest.fixture
def codex(monkeypatch, preview_env):
    directory, _ = preview_env
    home = directory / "codex"
    home.mkdir()
    monkeypatch.setenv("AGENTSTACK_RUNTIME_DIR", str(directory / "runtime"))
    monkeypatch.setenv("AGENTSTACK_GEMINI_MODELS", "gemini-4-argon-high")
    monkeypatch.setattr(server, "_spawn_picker_fields", lambda *_: {})
    policy = server.codex_models.LauncherPolicy(binary=str(directory / "codex-cli"), version=(0, 179, 0))
    monkeypatch.setattr(server.codex_models, "resolve_launcher", lambda: policy)
    return home


def test_picker_keeps_speed_support_and_selected_default_separate(codex, spawn_http, monkeypatch):
    monkeypatch.setenv("AGENTSTACK_CODEX_MODELS", f"{MODEL},{OTHER}")
    cache(codex, row(), row(OTHER, priority=1, service_tiers=[{"id": "flex", "name": "Fast"}]))
    (codex / "config.toml").write_text('service_tier = "fast"\nfixture = "private-value"\n')
    for query in ("", "?view=models", "?view=models&refresh=1"):
        provider = get_codex(spawn_http, query)
        assert provider["models"] == [MODEL, OTHER]
        assert provider["model_efforts"] == {MODEL: ["high"], OTHER: ["high"]}
        assert provider.get("model_speeds") == {MODEL: ["standard", "fast"], OTHER: []}
        assert provider.get("model_speed_defaults") == {MODEL: "fast", OTHER: ""}
        assert "private-value" not in json.dumps(provider)


@pytest.mark.parametrize("saved,default,expected", [
    ("", None, "standard"), ("", "priority", "fast"), ("", "other", ""),
    ('service_tier = "priority"', None, "fast"), ('service_tier = "default"', "priority", "standard"),
    ('service_tier = "other"', None, ""), ("broken =", None, ""),
])
def test_defaults_do_not_invent_saved_preferences(codex, saved, default, expected):
    cache(codex, row(default_service_tier=default))
    if saved:
        (codex / "config.toml").write_text(saved)
    provider = server.codex_models.provider_catalog()
    assert provider.get("model_speeds", {}).get(MODEL) == ["standard", "fast"]
    assert provider["model_speed_defaults"][MODEL] == expected


def test_child_overlay_and_disabled_fast(codex, monkeypatch):
    cache(codex)
    (codex / "config.toml").write_text('service_tier = "fast"\n')
    overlay = codex / "child.toml"
    monkeypatch.setenv("AGENTSTACK_CODEX_CHILD_CONFIG_OVERLAY", str(overlay))
    overlay.write_text('service_tier = "default"\n')
    assert server.codex_models.provider_catalog().get("model_speed_defaults", {}).get(MODEL) == "standard"
    overlay.write_text("[features]\nfast_mode = false\n")
    assert server.codex_models.provider_catalog()["model_speeds"][MODEL] == []
    assert server.do_spawn(request(codex, speed="fast"))["error_code"] == "speed_not_declared"
    # The launcher ignores an invalid overlay and retains the base settings.
    (codex / "config.toml").write_text("[features]\nfast_mode = false\n")
    overlay.write_text("broken =")
    assert server.codex_models.provider_catalog()["model_speeds"][MODEL] == []
    assert server.do_spawn(request(codex, speed="standard"))["error_code"] == "speed_not_declared"


@pytest.mark.parametrize("link_base,base,overlay,expected", [
    (False, 'service_tier = "default"', 'service_tier = "fast"', "fast"),
    (False, 'service_tier = "priority"', 'service_tier = "default"', "standard"),
    (False, 'service_tier = "fast"', "[features]\nfast_mode = false", ""),
    (False, 'service_tier = "priority"', "broken =", "fast"),
    (True, 'service_tier = "fast"', None, "fast"),
    (True, 'service_tier = "default"', None, "standard"),
    (True, "[features]\nfast_mode = false", None, ""),
    (True, 'service_tier = "default"', 'service_tier = "priority"', "fast"),
])
def test_linked_speed_settings_match_child_home(codex, monkeypatch, tmp_path, link_base, base, overlay, expected):
    pytest.importorskip("fcntl")
    from test_codex_models import _load_child_resume

    monkeypatch.setenv("HOME", str(tmp_path))
    cache(codex)
    config = codex / "config.toml"
    if link_base:
        config.symlink_to("saved.toml")
    config.write_text(base + "\n", encoding="utf-8")
    setting = ""
    if overlay is not None:
        target = tmp_path / "override.toml"
        target.write_text(overlay + "\n", encoding="utf-8")
        link = tmp_path / "active.toml"
        link.symlink_to(target.name)
        setting = str(link)
    monkeypatch.setenv("AGENTSTACK_CODEX_CHILD_CONFIG_OVERLAY", setting)

    # Build only the isolated configuration. The preview fixture forbids launches.
    runner = tmp_path / "runner"
    runner.touch(mode=0o700)
    token = tmp_path / "fixture-token"
    token.touch(mode=0o600)
    token.write_text("fixture")
    runtime = tmp_path / "runtime"
    resume = _load_child_resume()
    child = resume.build_home(
        home=runtime / "child-agents" / "CopperFixture.codex-home", source=codex,
        runner=runner, child="CopperFixture", project_key=str(tmp_path), token_file=token,
        mcp_url="http://localhost:9/mcp", mail_env="", runtime_dir=runtime,
        bearer_mode="off", python_bin="", mcp_profile="inherit", overlay_setting=setting)
    effective = resume._toml().loads((child / "config.toml").read_text(encoding="utf-8"))
    if expected:
        assert effective["service_tier"] in (("fast", "priority") if expected == "fast" else ("default",))
    else:
        assert effective["features"]["fast_mode"] is False

    provider = server.codex_models.provider_catalog()
    assert provider["model_speed_defaults"][MODEL] == expected
    assert provider["model_speeds"][MODEL] == (["standard", "fast"] if expected else [])
    preview = server.do_spawn(request(codex, speed="fast"))
    if expected:
        assert preview["ok"]
    else:
        assert preview["error_code"] == "speed_not_declared"


def test_speed_overlay_rechecks_link_and_keeps_metadata_limits(codex, monkeypatch):
    pytest.importorskip("fcntl")
    cache(codex)
    (codex / "config.toml").write_text('service_tier = "default"\n')
    target = codex / "override.toml"
    target.write_text('service_tier = "priority"\n')
    link = codex / "active.toml"
    monkeypatch.setenv("AGENTSTACK_CODEX_CHILD_CONFIG_OVERLAY", str(link))
    for name, expected in [("override.toml", "fast"), ("missing.toml", "standard"),
                           ("active.toml", "standard"), (".", "standard")]:
        link.symlink_to(name)
        assert server.codex_models.provider_catalog()["model_speed_defaults"][MODEL] == expected
        link.unlink()
    link.symlink_to(target)
    with target.open("ab") as stream:
        stream.write(b" " * server.codex_models.MAX_BYTES)  # Still valid TOML.
    assert server.codex_models.provider_catalog()["model_speed_defaults"][MODEL] == "standard"


def test_preview_and_omission_keep_the_same_alias_effort_and_saved_config(codex, spawn_http):
    cache(codex)
    config = codex / "config.toml"
    config.write_text('service_tier = "fast"\n')
    before = sorted(codex.parent.rglob("*"))
    for speed in (None, "standard", "fast", None):
        fields = {"speed": speed} if speed else {}
        status, result = spawn_http(request(codex, model="sol", **fields))
        assert status == 200 and result["model"] == MODEL and result["effort"] == "high"
        assert {k: v for k, v in result.items() if k == "speed"} == fields
        flags = ["--speed", speed] if speed else []
        assert result["argv"][result["argv"].index("--codex"):] == [
            "--codex", *flags, "--model", MODEL, "--effort", "high", "fixture", str(codex)]
    assert config.read_text() == 'service_tier = "fast"\n'
    assert sorted(codex.parent.rglob("*")) == before
    assert server.do_spawn(request(codex, model="gpt-fixture-future"))["ok"]


@pytest.mark.parametrize("asynchronous,speed", [(False, "fast"), (True, "standard"), (True, "")])
def test_only_explicit_speed_is_returned_at_acceptance_and_completion(codex, monkeypatch, asynchronous, speed):
    cache(codex)
    finished = threading.Event()
    records, launches = [], []

    def record(name, result):
        records.append(result)
        if not result.get("pending"):
            finished.set()

    def fake_mail(method, args, timeout=15):
        data = {"id": 73, "name": "CopperFixture", "registration_token": "fixture"}
        return {"ok": True, "data": data if method == "register_agent" else {}}

    monkeypatch.setattr(server, "_spawn_launch_record", record)
    monkeypatch.setattr(server, "_mcp_call", fake_mail)
    monkeypatch.setattr(server.subprocess, "Popen", lambda args, **kw: launches.append(args))
    monkeypatch.setattr(server.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0))
    monkeypatch.setattr(server, "_tmux_run", lambda *a, **kw: SimpleNamespace(returncode=0))
    fields = {"speed": speed} if speed else {}
    result = server.do_spawn(request(codex, dry_run=False, name="CopperFixture", **{"async": asynchronous}, **fields))
    assert result["ok"], result
    if asynchronous:
        assert result["pending"] and finished.wait(5)
        assert records[-1]["ok"] and not records[-1].get("pending")
    for response in (result, *records):
        assert {k: v for k, v in response.items() if k == "speed"} == fields
    assert len(launches) == 1
    assert ("--speed" in launches[0]) is bool(speed)
    if speed:
        assert launches[0][launches[0].index("--speed") + 1] == speed


def test_explicit_speed_errors_are_fixed_before_registration(codex, spawn_http, monkeypatch):
    cache(codex, row(), row(OTHER, service_tiers=[]))

    def rejects(code, **fields):
        status, result = spawn_http(request(codex, dry_run=False, **fields))
        assert status == 400 and result["ok"] is False
        assert result.get("error_code") == result["failure"]["code"] == code
        assert result["failure"]["stage"] == "settings"
        assert result["failure"]["text"] and "private-value" not in json.dumps(result)

    for invalid in (None, "", True, 1, [], {}, " fast", "FAST", "priority", "default", "private-value"):
        rejects("invalid_speed", speed=invalid)
    for provider in ("claude", "gemini"):
        rejects("speed_unsupported_provider", provider=provider, speed="fast")
    for model in (OTHER, "gpt-future"):
        for speed in ("standard", "fast"):
            rejects("speed_not_declared", model=model, speed=speed)
    monkeypatch.setenv("AGENTSTACK_CODEX_MODELS", OTHER)
    assert "model not allowed" in server.do_spawn(request(codex, speed="fast"))["error"]


def test_native_harness_validation_precedes_speed_validation(codex, spawn_http):
    payload = request(codex, provider="deepseek", speed="fast", dry_run=False)
    status, result = spawn_http(payload)
    assert status == 400 and result["error_code"] == "unsupported_harness"
    status, result = spawn_http({**payload, "harness": "dsh"})
    assert status == 400 and result["ok"] is False
    assert result.get("error_code") == result["failure"]["code"] == "speed_unsupported_provider"
    assert result["failure"]["stage"] == "settings"


def test_only_fresh_listed_priority_is_evidence(codex, monkeypatch):
    now = int(time.time())
    monkeypatch.setattr(time, "time", lambda: now)
    cache(codex, age=300)
    assert server.do_spawn(request(codex, speed="fast"))["ok"]
    cache(codex, age=301)
    assert server.do_spawn(request(codex, speed="standard"))["error_code"] == "speed_catalog_stale"
    assert server.do_spawn(request(codex))["ok"]
    for bad in (row(visibility="hide"), row(service_tiers=["priority"]), row(service_tiers=None),
                row(service_tiers=[{"name": "priority"}]), row(service_tiers=[{"id": "fast"}])):
        cache(codex, bad)
        assert server.codex_models.provider_catalog()["model_speeds"].get(MODEL, []) == []
        assert not server.do_spawn(request(codex, speed="fast"))["ok"]
    cache(codex, row(), row(service_tiers=[]))
    assert not server.do_spawn(request(codex, speed="fast"))["ok"]
    cache(codex).write_text("broken")
    assert server.do_spawn(request(codex, speed="fast"))["error_code"] == "speed_catalog_unavailable"


@pytest.mark.parametrize("speed,tier", [("fast", "priority"), ("standard", "default"), ("", "")])
def test_launcher_passes_only_this_childs_selected_tier(tmp_path, speed, tier):
    flags = ["--speed", speed] if speed else []
    env, args = _codex_child(tmp_path, "CopperFixture", "--model", MODEL, "--effort", "high", *flags)
    env["AGENTSTACK_CODEX_SERVICE_TIER"] = "inherited"
    cache(Path(env["CODEX_HOME"]))
    result = _spawn(env, args)
    assert result.returncode == 0 and _launched(env), result.stderr
    fields = Path(env["FAKE_TMUX_LOG"]).read_text().split("\034")
    assert f"AGENTSTACK_CODEX_SERVICE_TIER={tier}" in fields


def test_launcher_rechecks_expired_catalog_before_starting_tmux(tmp_path, monkeypatch):
    env, args = _codex_child(tmp_path, "CopperFixture", "--model", MODEL, "--speed", "fast")
    cache(Path(env["CODEX_HOME"]), age=301)
    result = _spawn(env, args)
    assert result.returncode != 0 and not _launched(env)
    observed = server.spawn_failure.from_log(result.stderr)
    assert observed == {"code": "speed_catalog_stale", "cli": "Codex"}
    assert server.spawn_failure.describe({"launch_failure": observed})["stage"] == "settings"
    # After async acceptance the launcher log is the only source of the reason.
    monkeypatch.setattr(server, "_SPAWN_LAUNCHES", {})
    monkeypatch.setattr(server, "_wsl_anchor_settle", lambda _: None)
    server._spawn_launch_record("CopperFixture", {"ok": True, "pending": True, "provider": "codex"})
    log = tmp_path / "launcher.log"
    log.write_text(result.stderr)
    server._spawn_launch_record("CopperFixture", {"ok": False, **server._spawn_log_failure(log)})
    status = server.spawn_launch_status("CopperFixture")
    assert status["state"] == "failed" and status["failure"]["code"] == "speed_catalog_stale"
    assert "select" in status["failure"]["text"].lower()


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("which", [0, 1], ids=["preregistered", "legacy"])
@pytest.mark.parametrize("tier", ["priority", "default", ""])
def test_cold_launch_argv_keeps_the_prompt_and_effort(tmp_path, shell, which, tier):
    prompt = "--speed fast\none argument"
    script = f"AGENTSTACK_CODEX_SERVICE_TIER={tier}\n" + _child_scripts()[which]
    result, argv = _run_child(tmp_path, shell, script, _task_file(tmp_path, prompt))
    assert result.returncode == 0 and argv is not None, result.stderr
    configs = [value for flag, value in zip(argv, argv[1:]) if flag == "-c"]
    assert [v for v in configs if v.startswith("service_tier=")] == ([f"service_tier={tier}"] if tier else [])
    assert "model_reasoning_effort=low" in configs
    assert argv[-2:] == ["--", prompt]
