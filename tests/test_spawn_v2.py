"""Unit coverage for the lightweight dashboard spawn API."""
from __future__ import annotations

import json
import pathlib
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

import dashboard.server as server


@pytest.fixture(autouse=True)
def _no_real_claude_catalog(monkeypatch, tmp_path):
    """The real ~/.claude model catalog would decide the aliases and the default,
    and a child claude found by an earlier test would decide its versions.

    Nor do the installed hooks: server.HOOKS_DIR defaults to ~/.agentstack/hooks,
    and once an install carries hooks/claude-child-bin.sh, do_spawn binds the
    child's claude through a login shell -- into the subprocess.run stub of
    whichever test runs, which has no stdout. Where nothing is installed (CI)
    the script is absent and the answer is "unknown". Every test starts there;
    the ones about the binding give their own hooks dir. Chrome readiness has
    its own tests and must also stay independent of this machine's processes."""
    from dashboard import claude_models
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "no-claude-config"))
    monkeypatch.setattr(claude_models, "_bound_child_path", None)
    monkeypatch.setattr(server, "HOOKS_DIR", str(tmp_path / "no-installed-hooks"))
    monkeypatch.setattr(server.chrome_readiness, "personal_browser_reason", lambda *, wsl: ("", False))
    monkeypatch.setattr(server.chrome_readiness, "personal_browser_status",
                        lambda browser, *, wsl: {"state": "ready", "reason": "", "unavailable": False})


@pytest.fixture
def isolated_codex_catalog(monkeypatch, tmp_path):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "no-codex-config"))
    monkeypatch.setenv("AGENTSTACK_HOME", str(tmp_path / "no-installed-stack"))
    resume_helper = pathlib.Path(server.__file__).resolve().parents[1] / "hooks" / "child_resume.py"
    monkeypatch.setenv("AGENTSTACK_CHILD_RESUME_HELPER", str(resume_helper))


def _set_annotation_paths(monkeypatch, tmp_path):
    path = tmp_path / "runtime" / "annotations.json"
    legacy = tmp_path / "dashboard" / "annotations.json"
    monkeypatch.setattr(server, "ANNOT_PATH", str(path))
    monkeypatch.setattr(server, "LEGACY_ANNOT_PATH", str(legacy))
    monkeypatch.setattr(
        server, "_ANNOT_CACHE", {"path": "", "mtime": -1.0, "data": {}}
    )
    return path, legacy


def test_group_only_annotation_is_persisted(monkeypatch, tmp_path):
    path, _legacy = _set_annotation_paths(monkeypatch, tmp_path)

    result = server._write_annotation("WiseFaraday", "", "runtime-audit")

    assert result["ok"] is True
    assert json.loads(path.read_text(encoding="utf-8"))["WiseFaraday"] == {
        "role": "", "group": "runtime-audit",
    }
    assert server._annotations()["WiseFaraday"]["group"] == "runtime-audit"


def test_annotation_is_removed_only_when_all_fields_are_empty(monkeypatch, tmp_path):
    path, _legacy = _set_annotation_paths(monkeypatch, tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps({"WiseFaraday": {"role": "", "emoji": "", "group": "audit"}}),
        encoding="utf-8",
    )

    result = server._write_annotation("WiseFaraday", "", "")

    assert result == {"ok": True, "removed": "WiseFaraday"}
    assert json.loads(path.read_text(encoding="utf-8")) == {}


def test_legacy_annotation_is_read_then_migrated_on_write(monkeypatch, tmp_path):
    path, legacy = _set_annotation_paths(monkeypatch, tmp_path)
    legacy.parent.mkdir(parents=True)
    legacy_data = {
        "WiseFaraday": {"role": "auditor", "emoji": "✳", "group": "runtime"},
        "ProOpus": {"role": "parent", "group": "runtime"},
    }
    legacy.write_text(json.dumps(legacy_data), encoding="utf-8")

    assert server._annotations() == {
        "WiseFaraday": {"role": "auditor", "group": "runtime"},
        "ProOpus": {"role": "parent", "group": "runtime"},
    }

    result = server._write_annotation(
        "WiseFaraday", "runtime maintainer", "runtime"
    )

    assert result["ok"] is True
    migrated = json.loads(path.read_text(encoding="utf-8"))
    assert migrated["WiseFaraday"] == {
        "role": "runtime maintainer", "group": "runtime",
    }
    assert migrated["ProOpus"] == legacy_data["ProOpus"]
    assert json.loads(legacy.read_text(encoding="utf-8")) == legacy_data
    assert server._annotations() == {
        "WiseFaraday": {"role": "runtime maintainer", "group": "runtime"},
        "ProOpus": {"role": "parent", "group": "runtime"},
    }


def test_new_annotation_path_wins_over_legacy(monkeypatch, tmp_path):
    path, legacy = _set_annotation_paths(monkeypatch, tmp_path)
    path.parent.mkdir(parents=True)
    legacy.parent.mkdir(parents=True)
    path.write_text(
        json.dumps({"WiseFaraday": {"role": "new", "group": ""}}),
        encoding="utf-8",
    )
    legacy.write_text(
        json.dumps({"WiseFaraday": {"role": "old", "group": ""}}),
        encoding="utf-8",
    )

    assert server._annotations()["WiseFaraday"]["role"] == "new"
    server._write_annotation("WiseFaraday", "updated", "")
    assert json.loads(path.read_text(encoding="utf-8"))["WiseFaraday"]["role"] == "updated"


def test_annotation_null_case_creates_runtime_store(monkeypatch, tmp_path):
    path, legacy = _set_annotation_paths(monkeypatch, tmp_path)

    assert server._annotations() == {}
    assert not path.exists()
    assert not legacy.exists()

    result = server._write_annotation("WiseFaraday", "maintainer", "")

    assert result["ok"] is True
    assert json.loads(path.read_text(encoding="utf-8"))["WiseFaraday"]["role"] == "maintainer"


def test_spawn_names_uses_launcher_scientist_source(monkeypatch, tmp_path):
    script = tmp_path / "scientists.sh"
    script.write_text('ags_adjective_list() { printf "Sunny\\n"; }\nags_scientist_list() { printf "Curie\\n"; }\n')
    monkeypatch.setattr(server, "SPAWN_SCIENTISTS_SCRIPT", str(script))
    monkeypatch.setattr(
        server, "_spawn_scientist_statuses",
        lambda _adjectives, scientists: {name: "unknown" for name in scientists},
    )
    data = server.spawn_names_payload()
    assert data["names"] == [{"name": "Curie", "portrait": True, "status": "unknown"}]
    assert data["adjectives"] == ["Sunny"]
    assert data["default_model"] == "claude-opus-5-5"
    assert "emoji" not in data


def _launcher_default(env) -> str:
    """What spawn_child.sh resolves for an omitted model, run through its own code."""
    root = pathlib.Path(__file__).resolve().parent.parent
    spawn = (root / "hooks/spawn_child.sh").read_text(encoding="utf-8")
    catalog = spawn[spawn.index("# --- Child model catalog"):spawn.index("normalize_codex_model() {")]
    import os, sys
    result = subprocess.run(
        ["bash", "-c", catalog + '\nload_claude_aliases || exit 1\nnormalize_claude_model ""\n'],
        env={**os.environ, **env, "CLAUDE_MODEL_HELPER": str(root / "dashboard/claude_models.py"),
             "AGENTSTACK_PYTHON": sys.executable},
        capture_output=True, text=True, check=True)
    return result.stdout.strip()


def test_new_agent_claude_default_matches_cli_launcher(monkeypatch, tmp_path):
    """NEW AGENT preselects the model the CLI launcher uses when none is given,
    with or without a local catalog that names a newer Opus."""
    import os
    assert _launcher_default({"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}) == "claude-opus-5-5"
    claude = next(p for p in server.spawn_names_payload()["providers"] if p["id"] == "claude")
    assert claude["default_model"] == "claude-opus-5-5"
    assert "claude-opus-5-5" in server._SPAWN_MODELS

    profile = tmp_path / "claude"
    path = profile / "cache/model-catalog/cache.json"
    path.parent.mkdir(parents=True)
    now = int(time.time() * 1000)
    path.write_text(json.dumps({"version": 2, "fetchedAt": now - 1000, "staleAt": now + 3_600_000, "catalog": {
        "surface": "cc", "config": {"models": [{"id": "claude-opus-6", "section": "main", "short_name": "Opus"}]}}}))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(profile))
    assert _launcher_default({"CLAUDE_CONFIG_DIR": str(profile)}) == "claude-opus-6"
    claude = next(p for p in server.spawn_names_payload()["providers"] if p["id"] == "claude")
    assert claude["default_model"] == "claude-opus-6"
    monkeypatch.setattr(server, "spawn_with_launch_spec", lambda payload, spec: {"model": spec.model})
    assert server.do_spawn({"parent": "Parent", "task": "work"}) == {"model": "claude-opus-6"}


def test_spawn_names_status_means_any_adjective_pair_is_free(monkeypatch, tmp_path):
    script = tmp_path / "scientists.sh"
    script.write_text(
        'ags_adjective_list() { printf "Sunny\\nZesty\\n"; }\n'
        'ags_scientist_list() { printf "Boltzmann\\nCurie\\n"; }\n'
    )
    db = tmp_path / "mail.sqlite3"
    with sqlite3.connect(db) as con:
        con.execute("CREATE TABLE agents (name TEXT)")
        con.executemany(
            "INSERT INTO agents(name) VALUES (?)",
            [
                ("SunnyBoltzmann",),
                ("ZestyBoltzmann",),
                ("Curie",),  # bare surname must not determine rail status
                ("SunnyCurie",),
            ],
        )
    monkeypatch.setattr(server, "SPAWN_SCIENTISTS_SCRIPT", str(script))
    monkeypatch.setattr(server, "DB_PATH", str(db))
    server._SPAWN_STATUS_CACHE.update(ts=0.0, key=None, data={})

    names = {
        item["name"]: item["status"]
        for item in server.spawn_names_payload()["names"]
    }
    assert names == {"Boltzmann": "occupied", "Curie": "available"}
    # Local DB rows may have the separator stripped while stock requests keep
    # it.  Comparison normalizes only this occupancy check, never API names.
    assert server._spawn_name_status("Sunny-Boltzmann") == "occupied"
    assert server._spawn_name_status("SunnyBoltzmann") == "occupied"


def test_spawn_name_status_fails_closed_when_db_missing(monkeypatch):
    monkeypatch.setattr(server, "DB_PATH", "/definitely/missing.sqlite3")
    assert server._spawn_name_status("Curie") == "unknown"


def test_spawn_names_keeps_home_preset_symbolic(monkeypatch):
    monkeypatch.delenv("AGENTSTACK_SPAWN_DIRS", raising=False)
    monkeypatch.setattr(server, "PROJECT_KEY", "")
    monkeypatch.setattr(server.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": "Curie\\n"})())
    monkeypatch.setattr(server, "_spawn_name_status", lambda _: "available")
    assert server.spawn_names_payload()["dirs"] == ["~"]


def test_spawn_names_defaults_to_the_project_folder_first(monkeypatch):
    monkeypatch.delenv("AGENTSTACK_SPAWN_DIRS", raising=False)
    monkeypatch.setattr(server, "PROJECT_KEY", "/work/proj")
    monkeypatch.setattr(server.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": "Curie\\n"})())
    monkeypatch.setattr(server, "_spawn_name_status", lambda _: "available")
    assert server.spawn_names_payload()["dirs"] == ["/work/proj", "~"]


def test_spawn_names_keeps_an_explicit_spawn_dirs_unchanged(monkeypatch):
    monkeypatch.setenv("AGENTSTACK_SPAWN_DIRS", "/a:/b")
    monkeypatch.setattr(server, "PROJECT_KEY", "/work/proj")
    monkeypatch.setattr(server.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": "Curie\\n"})())
    monkeypatch.setattr(server, "_spawn_name_status", lambda _: "available")
    assert server.spawn_names_payload()["dirs"] == ["/a", "/b"]


def test_spawn_names_advertises_codex_provider(monkeypatch, isolated_codex_catalog):
    monkeypatch.setenv("AGENTSTACK_CODEX_MODELS", "gpt-test-a, gpt-test-b")
    monkeypatch.setattr(server.codex_models, "resolve_launcher",
                        lambda: server.codex_models.LauncherPolicy(version=(0, 160, 1)))
    monkeypatch.setattr(server.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": "Sunny\n\036Curie\n"})())
    providers = server.spawn_names_payload()["providers"]
    assert next(provider for provider in providers if provider["id"] == "codex") == {
        "id": "codex", "label": "Codex", "program": "codex-cli",
        "harnesses": [{"id": "codex-cli", "label": "Codex", "available": False,
                       "default": False, "reason": "runtime_not_prepared"}],
        "models": ["gpt-test-a", "gpt-test-b"], "default_model": "gpt-6.1-sol",
        "model_source": "override", "model_error": "", "default_error": "",
        "default_effort_error": "", "overflow_models": [],
        "model_note": "",
        "model_efforts": {"gpt-test-a": [], "gpt-test-b": []},
        "model_effort_defaults": {"gpt-test-a": "", "gpt-test-b": ""},
        "efforts": ["low", "medium", "high", "xhigh", "max", "ultra"], "effort_default": "xhigh",
    }


def test_spawn_names_refreshes_claude_and_codex_cli_availability(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(server, "_spawn_scientist_statuses", lambda _, names: dict.fromkeys(names, "unknown"))
    claude_path = tmp_path / ".local/bin/claude"
    codex_path = tmp_path / ".local/bin/codex"
    monkeypatch.setattr(server.claude_models_mod, "child_cli_path", lambda: "")
    monkeypatch.setattr(server.codex_models, "resolve_launcher",
                        lambda: server.codex_models.LauncherPolicy(binary=str(codex_path) if codex_path.exists() else ""))

    def availability():
        return {p["id"]: p["harnesses"][0]["available"] for p in server.spawn_names_payload()["providers"]
                if p["id"] in ("claude", "codex")}

    assert availability() == {"claude": False, "codex": False}
    claude_path.parent.mkdir(parents=True)
    for binary in (claude_path, codex_path):
        binary.write_text("#!/bin/sh\nexit 1\n")
        binary.chmod(0o700)
    assert availability() == {"claude": True, "codex": True}


def test_spawn_names_uses_current_codex_defaults(monkeypatch, tmp_path):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.delenv("AGENTSTACK_CODEX_MODELS", raising=False)
    assert server._codex_models() == [
        "gpt-6.1-sol", "gpt-6-sol", "gpt-6-astra", "gpt-5.6-sol", "gpt-5.6-terra",
        "gpt-5.6-luna", "gpt-6-luna",
    ]


def test_spawn_names_folds_older_codex_models(monkeypatch, tmp_path):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.delenv("AGENTSTACK_CODEX_MODELS", raising=False)
    monkeypatch.setattr(server.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": "Sunny\n\036Curie\n"})())
    monkeypatch.setattr(server, "_spawn_scientist_statuses", lambda *a: {})
    codex = next(p for p in server.spawn_names_payload()["providers"] if p["id"] == "codex")
    assert codex["overflow_models"] == ["gpt-5.6-sol", "gpt-5.6-luna"]
    assert codex["default_model"] not in codex["overflow_models"]
    assert set(codex["overflow_models"]) <= set(codex["models"])


@pytest.fixture(autouse=True)
def _isolated_claude_catalog(monkeypatch, tmp_path):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-profile"))
    monkeypatch.delenv("AGENTSTACK_CLAUDE_MODELS", raising=False)


def test_claude_catalog_adds_picker_choices_without_changing_default(monkeypatch):
    from dashboard import claude_models
    monkeypatch.setattr(claude_models, "discover_catalog", lambda: (("claude-future-9",), (), (), ()))
    monkeypatch.setattr(server.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": "Sunny\n\036Curie\n"})())
    monkeypatch.setattr(server, "_spawn_scientist_statuses", lambda *a: {})
    monkeypatch.setattr(server, "spawn_with_launch_spec", lambda payload, spec: {"model": spec.model, "program": spec.program})
    data = server.spawn_names_payload()
    claude = next(p for p in data["providers"] if p["id"] == "claude")
    assert data["models"] == claude["models"] == ["claude-future-9", *server._SPAWN_MODELS]
    assert data["default_model"] == claude["default_model"] == "claude-opus-5-5"
    assert claude["model_source"] == "local_cache"
    assert server.do_spawn({"parent": "Parent", "task": "work", "model": "claude-future-9"}) == {
        "model": "claude-future-9", "program": "claude-code",
    }
    assert server.do_spawn({"parent": "Parent", "task": "work"})["model"] == "claude-opus-5-5"
    assert server.do_spawn({"parent": "Parent", "task": "work", "model": "claude-sonnet-5"})["model"] == "claude-sonnet-5"


def test_claude_overflow_models_are_listed_without_the_default(monkeypatch):
    from dashboard import claude_models
    monkeypatch.setattr(claude_models, "discover_catalog",
                        lambda: (("claude-opus-5-5", "claude-opus-4-8"), (), ("claude-opus-5-5", "claude-opus-4-8"), ()))
    monkeypatch.setattr(server.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": "Sunny\n\036Curie\n"})())
    monkeypatch.setattr(server, "_spawn_scientist_statuses", lambda *a: {})
    claude = next(p for p in server.spawn_names_payload()["providers"] if p["id"] == "claude")
    assert claude["default_model"] == "claude-opus-5-5"
    # opus-4-8 from the catalog comes before bundled fallback entries; opus-5
    # and sonnet-5 from the bundled table (not listed as main); default never folded.
    assert claude["overflow_models"] == ["claude-opus-4-8", "claude-sonnet-5", "claude-opus-5"]
    assert "claude-opus-4-8" in claude["models"]


def _write_opus_56_catalog(root, *, stale_at=2000):
    data = {
        "version": 2, "fetchedAt": 100, "staleAt": stale_at,
        "catalog": {"surface": "cc", "config": {
            "provider_alias_targets": {
                "opus": {"default": "claude-opus-5-6", "per_provider": {"bedrock": "claude-opus-9-9"}},
                "sonnet": {"default": "claude-sonnet-5-6", "per_provider": {"vertex": "claude-sonnet-9-9"}},
                "fable": {"default": "claude-fable-5-2", "per_provider": {"foundry": "claude-fable-9-9"}},
                "haiku": {"default": "claude-haiku-5-5", "per_provider": {"gateway": "claude-haiku-9-9"}},
            },
            "models": [
                {"id": "claude-opus-5-6", "section": "main", "short_name": "Opus"},
                {"id": "claude-opus-5-5", "section": "main", "short_name": "Opus"},
                {"id": "claude-fable-5-2", "section": "main", "short_name": "Fable"},
                {"id": "claude-sonnet-5-6", "section": "main", "short_name": "Sonnet"},
                {"id": "claude-sonnet-5-5", "section": "main", "short_name": "Sonnet"},
                {"id": "claude-haiku-5-5", "section": "main", "short_name": "Haiku"},
                {"id": "claude-fable-5-1", "section": "overflow", "short_name": "Fable"},
                {"id": "claude-haiku-4-5-20251001", "section": "overflow", "short_name": "Haiku"},
                {"id": "claude-sonnet-5", "section": "overflow", "short_name": "Sonnet"},
                {"id": "claude-opus-5", "section": "overflow", "short_name": "Opus"},
                {"id": "claude-fable-5", "section": "overflow", "short_name": "Fable"},
                {"id": "claude-opus-4-8", "section": "overflow", "short_name": "Opus"},
                {"id": "claude-opus-4-7", "section": "overflow", "short_name": "Opus"},
                {"id": "claude-opus-4-6", "section": "overflow", "short_name": "Opus"},
                {"id": "claude-sonnet-4-6", "section": "deprecated", "short_name": "Sonnet", "disabled": True},
            ],
        }},
    }
    path = root / "cache" / "model-catalog" / "opus56-cc.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_opus_56_fresh_catalog_sets_default_order_overflow_and_hides_deprecated(monkeypatch, tmp_path):
    from dashboard import claude_models
    root = tmp_path / "opus56-profile"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(root))
    monkeypatch.setattr(claude_models.time, "time", lambda: 1.0)
    monkeypatch.setattr(claude_models, "_probe_cli_version", lambda: (2, 2, 0))
    monkeypatch.setattr(server.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": "Sunny\n\036Curie\n"})())
    monkeypatch.setattr(server, "_spawn_scientist_statuses", lambda *a: {})
    monkeypatch.setattr(server, "spawn_with_launch_spec", lambda payload, spec: {"model": spec.model, "program": spec.program})
    _write_opus_56_catalog(root)

    expected_main = [
        "claude-opus-5-6", "claude-opus-5-5", "claude-fable-5-2",
        "claude-sonnet-5-6", "claude-sonnet-5-5", "claude-haiku-5-5",
    ]
    expected_overflow = [
        "claude-fable-5-1", "claude-haiku-4-5-20251001", "claude-sonnet-5", "claude-opus-5",
        "claude-fable-5", "claude-opus-4-8", "claude-opus-4-7", "claude-opus-4-6",
    ]
    data = server.spawn_names_payload()
    claude = next(p for p in data["providers"] if p["id"] == "claude")
    assert data["default_model"] == claude["default_model"] == "claude-opus-5-6"
    assert claude["model_source"] == "local_cache"
    assert data["models"] == claude["models"] == expected_main + expected_overflow
    assert claude["overflow_models"] == expected_overflow
    assert "claude-sonnet-4-6" not in claude["models"]
    assert "claude-sonnet-4-6" not in claude["overflow_models"]
    assert server.do_spawn({"parent": "Parent", "task": "work"})["model"] == "claude-opus-5-6"
    assert server.do_spawn({"parent": "Parent", "task": "work", "model": "claude-sonnet-4-6"})["model"] == "claude-sonnet-4-6"


def test_opus_56_stale_catalog_puts_live_default_ahead_of_bundled(monkeypatch, tmp_path):
    from dashboard import claude_models
    root = tmp_path / "opus56-stale-profile"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(root))
    monkeypatch.setattr(claude_models.time, "time", lambda: 1.0)
    monkeypatch.setattr(claude_models, "_probe_cli_version", lambda: (2, 2, 0))
    monkeypatch.setattr(server.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": "Sunny\n\036Curie\n"})())
    monkeypatch.setattr(server, "_spawn_scientist_statuses", lambda *a: {})
    _write_opus_56_catalog(root, stale_at=500)

    data = server.spawn_names_payload()
    claude = next(p for p in data["providers"] if p["id"] == "claude")
    assert data["default_model"] == claude["default_model"] == "claude-opus-5-6"
    assert claude["model_source"] == "bundled"
    assert claude["models"][0] == "claude-opus-5-6"
    assert claude["models"].index("claude-opus-5-6") < claude["models"].index("claude-opus-5-5")


def test_opus_56_deprecated_bundled_model_is_folded_in_picker(monkeypatch, tmp_path):
    from dashboard import claude_models
    root = tmp_path / "opus56-deprecated-profile"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(root))
    monkeypatch.setattr(claude_models.time, "time", lambda: 1.0)
    monkeypatch.setattr(claude_models, "_probe_cli_version", lambda: (2, 2, 0))
    monkeypatch.setattr(server.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": "Sunny\n\036Curie\n"})())
    monkeypatch.setattr(server, "_spawn_scientist_statuses", lambda *a: {})
    path = _write_opus_56_catalog(root)
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["catalog"]["config"]["models"].append(
        {"id": "claude-opus-5-5", "section": "deprecated", "disabled": True}
    )
    path.write_text(json.dumps(payload), encoding="utf-8")

    claude = next(p for p in server.spawn_names_payload()["providers"] if p["id"] == "claude")
    assert claude["default_model"] == "claude-opus-5-6"
    assert "claude-opus-5-5" in claude["overflow_models"]


@pytest.mark.parametrize("cache_state", ["expired", "missing", "malformed"])
def test_cache_expiry_after_picker_does_not_reject_the_selected_id(monkeypatch, tmp_path, cache_state):
    from dashboard import claude_models
    root = tmp_path / "catalog-profile"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(root))
    path = root / "cache/model-catalog/cache.json"
    path.parent.mkdir(parents=True)
    data = {"version": 2, "fetchedAt": 100, "staleAt": 2000,
            "catalog": {"surface": "cc", "config": {"models": [{"id": "claude-future-9"}]}}}
    path.write_text(json.dumps(data))
    monkeypatch.setattr(claude_models.time, "time", lambda: 1.0)
    assert "claude-future-9" in server._claude_models()
    if cache_state == "expired":
        monkeypatch.setattr(claude_models.time, "time", lambda: 2.0)
    elif cache_state == "missing":
        path.unlink()
    else:
        path.write_text("{")
    assert "claude-future-9" not in server._claude_models()
    monkeypatch.setattr(server, "spawn_with_launch_spec", lambda payload, spec: {"model": spec.model})
    assert server.do_spawn({"parent": "Parent", "task": "work", "model": "claude-future-9"}) == {"model": "claude-future-9"}


@pytest.mark.parametrize("model", ["gpt-9", "claude-", "claude-x;echo BAD", "claude--9"])
def test_formal_claude_id_validation_precedes_launch(monkeypatch, model):
    monkeypatch.setattr(server, "spawn_with_launch_spec", lambda *a: pytest.fail("invalid ID launched"))
    result = server.do_spawn({"parent": "Parent", "task": "work", "model": model})
    assert result["ok"] is False
    assert "model not allowed for provider claude" in result["error"]


@pytest.mark.parametrize("models", ["claude-sonnet-5,claude-future-9", "claude-future-9,claude-sonnet-5"])
def test_override_without_fixed_default_requires_an_explicit_choice(monkeypatch, models):
    monkeypatch.setenv("AGENTSTACK_CLAUDE_MODELS", models)
    assert server._claude_default_model(server._claude_models()) == ""
    monkeypatch.setattr(server, "spawn_with_launch_spec", lambda payload, spec: {"model": spec.model})
    assert server.do_spawn({"parent": "Parent", "task": "work"})["ok"] is False
    assert server.do_spawn({"parent": "Parent", "task": "work", "model": "claude-other-9"})["ok"] is False
    assert server.do_spawn({"parent": "Parent", "task": "work", "model": "claude-future-9"}) == {"model": "claude-future-9"}


@pytest.mark.parametrize("models", [("claude-opus-5-5", "claude-future-9"), ("claude-future-9", "claude-opus-5-5")])
def test_explicit_catalog_order_does_not_change_default(monkeypatch, models):
    monkeypatch.setenv("AGENTSTACK_CLAUDE_MODELS", ",".join(models))
    assert server._claude_default_model(server._claude_models()) == "claude-opus-5-5"



def test_invalid_claude_override_cannot_broaden_launch_policy(monkeypatch):
    monkeypatch.setenv("AGENTSTACK_CLAUDE_MODELS", "claude-opus-5,gpt-not-claude")
    monkeypatch.setattr(server, "spawn_with_launch_spec", lambda *a: pytest.fail("invalid override launched"))
    result = server.do_spawn({"parent": "Parent", "task": "work", "model": "claude-opus-5"})
    assert result == {"ok": False, "error": "AGENTSTACK_CLAUDE_MODELS contains invalid model IDs"}
    assert server._claude_models() == []


def test_invalid_claude_override_does_not_break_codex(monkeypatch):
    monkeypatch.setenv("AGENTSTACK_CLAUDE_MODELS", "invalid")
    monkeypatch.setattr(server, "spawn_with_launch_spec", lambda payload, spec: {"model": spec.model})
    assert server.do_spawn({"parent": "Parent", "task": "work", "provider": "codex"}) == {"model": server._codex_models()[0]}


def test_discovered_claude_model_cannot_be_claimed_by_gemini(monkeypatch):
    from dashboard import gemini_provider_runtime as gemini
    monkeypatch.setenv("AGENTSTACK_CLAUDE_MODELS", "claude-future-9")
    for model in ("claude-future-9", "claude-opus-5", "claude-uncached-99"):
        monkeypatch.setenv("AGENTSTACK_GEMINI_MODELS", model)
        models, error = gemini._gemini_models(server)
        assert models == []
        assert "collides with provider claude" in error


def test_mcp_call_shapes_credentials_to_the_live_server_schema(monkeypatch):
    calls = []

    monkeypatch.setattr(
        server,
        "_mcp_tool_parameters",
        lambda _method: {"project_key", "sender_name", "to", "subject", "body_md"},
    )
    monkeypatch.setattr(
        server,
        "_mcp_jsonrpc",
        lambda method, params, timeout=15: (
            calls.append((method, params, timeout))
            or {
                "ok": True,
                "result": {"structuredContent": {"count": 1}},
            }
        ),
    )

    result = server._mcp_call("send_message", {
        "project_key": "/project",
        "sender_name": "Parent",
        "to": ["Child"],
        "subject": "task",
        "body_md": "work",
        "sender_token": "strict-only-owner-token",
    })

    assert result == {"ok": True, "data": {"count": 1}}
    assert calls[0][0] == "tools/call"
    assert calls[0][1]["arguments"] == {
        "project_key": "/project",
        "sender_name": "Parent",
        "to": ["Child"],
        "subject": "task",
        "body_md": "work",
    }


_PARENT_PROFILE = {"id": 17, "project_id": 3, "name": "Parent",
                   "program": "claude-code", "model": "claude-opus-5-5"}


@pytest.mark.parametrize("model", ["gpt-5.6-sol", "gpt-6-sol", "gpt-6-luna", "gpt-6-pro", "", "sol"])
@pytest.mark.parametrize("asynchronous", [False, True])
def test_codex_spawn_passes_model_effort_and_readback_name(monkeypatch, tmp_path, model, asynchronous):
    launcher = tmp_path / "spawn_child.sh"
    launcher.write_text("#!/bin/bash\n")
    launcher.chmod(0o755)
    monkeypatch.setattr(server, "HOOKS_DIR", str(pathlib.Path(__file__).resolve().parents[1] / "hooks"))
    calls, launched, environments = [], [], []
    records = []
    settled = threading.Event()
    resolved = "gpt-6.1-sol" if model == "sol" else (model or "gpt-6-luna")
    monkeypatch.setattr(server.codex_models, "resolve_launcher",
                        lambda: server.codex_models.LauncherPolicy(version=(0, 160, 1)))
    if model == "sol":
        monkeypatch.setenv("CODEX_HOME", str(tmp_path / "missing-catalog"))
    if not model:
        cache_home = tmp_path / "codex"
        cache_home.mkdir()
        monkeypatch.setenv("CODEX_HOME", str(cache_home))
        (cache_home / "models_cache.json").write_text(json.dumps({
            "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "models": [{"slug": "gpt-6-luna"}],
        }))
    def record(name, result):
        records.append(result)
        if not result.get("pending"):
            settled.set()
    monkeypatch.setattr(server, "_spawn_launch_record", record)
    monkeypatch.delenv("AGENTSTACK_PYTHON", raising=False)

    def mcp(method, args, timeout=15):
        calls.append((method, args))
        if method == "whois" or "existing_agent_id" in args:
            return {"ok": True, "data": _PARENT_PROFILE}
        return {
            "ok": True,
            "data": {
                "id": 73,
                "name": "SunnyCurie",
                "registration_token": "server-child-token",
            } if method == "register_agent" else {},
        }

    monkeypatch.setattr(server, "SPAWN_SCRIPT", str(launcher))
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "agent_token_Parent").write_text("parent-owner-token")
    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(server, "HERE", str(tmp_path))
    monkeypatch.setattr(server, "_project_key", lambda: "/project")
    monkeypatch.setattr(server, "_spawn_name_status", lambda _: "available")
    monkeypatch.setattr(server, "_mcp_call", mcp)
    monkeypatch.setattr(server.time, "sleep", lambda _: None)
    explicit_off = model == "gpt-6-sol"
    request_tools = {"tools": {"browser_mode": "off"}} if explicit_off else {}
    if explicit_off:
        effective_tools = {"browser_mode": "off"}
    elif model == "gpt-6-luna":
        effective_tools = {"browser_mode": "temporary", "screen": {"access": "read"}}
    else:
        effective_tools = {}

    def launch(args, **kwargs):
        environments.append(kwargs["env"])
        launched.append(args)
        directory = runtime / "child-agents"
        directory.mkdir()
        state = directory / "SunnyCurie.json"
        state.write_text(json.dumps(
            dict(agent_id=73, agent_name="SunnyCurie", project_key="/project", program="codex-cli",
                 launch_origin="child", spawn_tools={"base": "default", "tools": effective_tools})))
        state.chmod(0o600)

    monkeypatch.setattr(server.subprocess, "Popen", launch)
    monkeypatch.setattr(server.subprocess, "run", lambda *a, **k: type("R", (), {"returncode": 0})())
    monkeypatch.setattr(server, "_tmux_run", lambda *a, **k: subprocess.CompletedProcess([], 0))
    result = server.do_spawn({"parent": "Parent", "name": "Sunny-Curie", "task": "work", "dir": str(tmp_path), "provider": "codex", "model": model, "effort": "high", "async": asynchronous, **request_tools})

    assert result["ok"] is True
    assert result["model"] == resolved
    assert result["tools_defaulted"] is not explicit_off
    if asynchronous:
        assert result["browser_use"] is None and result["computer_use"] is None
        assert settled.wait(2), "mock launcher did not settle"
        assert records[-1]["model"] == resolved
    final = records[-1] if asynchronous else result
    assert final["tools_defaulted"] is not explicit_off
    expected = {"browser_use": model == "gpt-6-luna", "browser_mode": effective_tools.get("browser_mode", "off"),
                "computer_use": "view" if model == "gpt-6-luna" else "off"}
    card = server._agent_card_fields({"name": "SunnyCurie", "program": "codex-cli"}, {}, {},
                                     {"agent_id": 73, "project_key": "/project", "program": "codex-cli"}, ())
    assert {key: final[key] for key in expected} == expected
    assert {key: card[key] for key in expected} == expected
    if not model:
        assert "from gpt-6.1-sol to gpt-6-luna" in result["model_note"]
        assert result["model_note"] in (tmp_path / "logs/spawn.log").read_text()
        if asynchronous:
            assert records[0]["model_note"] == records[-1]["model_note"] == result["model_note"]
    else:
        assert "model_note" not in result
    assert environments[0]["AGENTSTACK_PYTHON"] == server.sys.executable
    # Separator-only normalization is the same identity, not a substitution.
    assert result["requested_name"] == "SunnyCurie"
    assert result["child_name"] == "SunnyCurie"
    assert result["name_substituted"] is False
    # The request stays in stock-safe hyphen spelling; only the registration
    # response's actual name is used by the launcher/token path below.
    assert [method for method, _ in calls] == [
        "whois", "register_agent", "register_agent", "set_contact_policy", "send_message",
    ]
    assert calls[1][1]["existing_agent_id"] == _PARENT_PROFILE["id"]
    assert calls[2][1]["name"] == "Sunny-Curie"
    assert calls[3][1]["registration_token"] == "server-child-token"
    assert calls[4][1]["sender_token"] == "parent-owner-token"
    assert pathlib.Path(launched[0][4]).read_text() == "server-child-token"
    binding_path = pathlib.Path(launched[0][4] + ".binding.json")
    assert json.loads(binding_path.read_text(encoding="utf-8")) == {
        "agent_id": 73,
        "agent_name": "SunnyCurie",
        "project_key": "/project",
        "program": "codex-cli",
    }
    tool_args = ["--tools", "browser-mode:off"] if explicit_off else []
    assert launched[0][1:] == ["--pre-registered", "SunnyCurie", "--child-token-file", launched[0][4], "--codex", *tool_args, "--model", resolved, "--effort", "high", "work", str(tmp_path)]


def test_auto_spawn_registers_an_explicit_hyphenated_name(monkeypatch, tmp_path):
    """Omitting name must not let stock ORRERY Mail generate a new identity."""
    launcher = tmp_path / "spawn_child.sh"
    launcher.write_text("#!/bin/bash\n")
    launcher.chmod(0o755)
    calls, launched = [], []

    def mcp(method, args, timeout=15):
        calls.append((method, args))
        if method == "whois" or "existing_agent_id" in args:
            return {"ok": True, "data": _PARENT_PROFILE}
        return {
            "ok": True,
            "data": {
                "id": 73,
                "name": "Zesty-Curie",
                "registration_token": "server-child-token",
            } if method == "register_agent" else {},
        }

    monkeypatch.setattr(server, "SPAWN_SCRIPT", str(launcher))
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "agent_token_Parent").write_text("parent-owner-token")
    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(server, "HERE", str(tmp_path))
    monkeypatch.setattr(server, "_project_key", lambda: "/project")
    monkeypatch.setattr(server, "_suggest_any_spawn_name", lambda: "Zesty-Curie")
    monkeypatch.setattr(server, "_mcp_call", mcp)
    monkeypatch.setattr(server.time, "sleep", lambda _: None)
    monkeypatch.setattr(server.subprocess, "Popen", lambda args, **kwargs: launched.append(args))
    monkeypatch.setattr(server.subprocess, "run", lambda *a, **k: type("R", (), {"returncode": 0})())

    task = "work\r\n\n## Task summary\twith details"
    result = server.do_spawn({"parent": "Parent", "task": task, "dir": str(tmp_path)})

    assert result["ok"] is True
    assert result["requested_name"] == "Zesty-Curie"
    assert result["name_substituted"] is False
    _, _, register, contact, send = calls
    assert register == ("register_agent", {
        "project_key": "/project", "program": "claude-code", "model": "claude-opus-5-5",
        "task_description": task, "registration_token": register[1]["registration_token"],
        "name": "Zesty-Curie",
    })
    assert contact == ("set_contact_policy", {
        "project_key": "/project", "agent_name": "Zesty-Curie",
        "policy": "open", "registration_token": "server-child-token",
    })
    assert send[0] == "send_message"
    assert send[1]["sender_token"] == "parent-owner-token"
    assert send[1]["subject"] == "タスク依頼: work ## Task summary with details"
    # The parent keeps an audit copy without a notification of its own task.
    assert send[1]["bcc"] == ["Parent"] and "cc" not in send[1]
    assert task in send[1]["body_md"]
    assert pathlib.Path(launched[0][4]).read_text() == "server-child-token"
    assert launched[0][2] == "Zesty-Curie"


def test_standalone_spawn_skips_mail_injects_full_task_and_drops_parent_env(
        monkeypatch, tmp_path):
    launcher = tmp_path / "spawn_child.sh"
    launcher.write_text("#!/bin/bash\n")
    launcher.chmod(0o755)
    calls, launched = [], []

    def mcp(method, args, timeout=15):
        calls.append((method, args))
        return {
            "ok": True,
            "data": {
                "id": 73,
                "name": "QuietCurie",
                "registration_token": "server-child-token",
            } if method == "register_agent" else {},
        }

    def popen(args, **kwargs):
        launched.append((args, kwargs))

    monkeypatch.setattr(server, "SPAWN_SCRIPT", str(launcher))
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(server, "HERE", str(tmp_path))
    monkeypatch.setattr(server, "_project_key", lambda: "/project")
    monkeypatch.setattr(server, "_spawn_name_status", lambda _: "available")
    monkeypatch.setattr(server, "_mcp_call", mcp)
    monkeypatch.setattr(server.subprocess, "Popen", popen)
    monkeypatch.setattr(
        server.subprocess, "run",
        lambda *a, **k: type("R", (), {"returncode": 0})(),
    )
    monkeypatch.setenv("PARENT_AGENT", "InheritedParent")
    task = "first line\n" + ("full standalone task " * 20)

    result = server.do_spawn({
        "standalone": True,
        "name": "QuietCurie",
        "task": task,
        "dir": str(tmp_path),
    })

    assert result["ok"] is True
    assert result["standalone"] is True
    assert [method for method, _ in calls] == [
        "register_agent", "set_contact_policy",
    ]
    assert calls[1][1]["registration_token"] == "server-child-token"
    args, kwargs = launched[0]
    assert pathlib.Path(args[4]).read_text() == "server-child-token"
    assert "--standalone" in args
    assert args[-2:] == [task.strip(), str(tmp_path)]
    assert "PARENT_AGENT" not in kwargs["env"]


def test_standalone_flag_requires_a_boolean():
    assert server.do_spawn({"standalone": "true"}) == {
        "ok": False, "error": "standalone must be boolean",
    }


def test_missing_local_parent_fails_before_child_registration(monkeypatch, tmp_path):
    launcher = tmp_path / "launcher"
    launcher.touch()
    mail_calls = []

    def mcp(method, args):
        mail_calls.append(method)
        return {"ok": True, "data": {"id": 73, "name": "FixtureChild"}}

    monkeypatch.setattr(server, "SPAWN_SCRIPT", str(launcher))
    monkeypatch.setattr(server, "_project_key", lambda: "/fixture")
    monkeypatch.setattr(server, "_spawn_name_status", lambda _: "available")
    monkeypatch.setattr(server, "_runtime_agent_token", lambda _: "")
    monkeypatch.setattr(server, "_mcp_call", mcp)
    monkeypatch.setattr(server, "_load_peer_snapshot_config", lambda: {
        "peers": {"peer-z": {}, "peer-a": {}},
    })
    monkeypatch.setattr(server, "_resolve_peer_spawn_parent",
                        lambda *args: pytest.fail("bare parent triggered a peer lookup"))

    result = server.do_spawn({
        "provider": "claude", "harness": "claude-code", "model": "claude-opus-5-5",
        "parent": "FixtureParent", "name": "FixtureChild", "task": "work",
        "dir": str(tmp_path), "async": True,
    })

    assert not result["ok"]
    assert mail_calls == []
    assert not result.get("registration_retained")
    assert "name@peer" in result["error"]
    assert "peer-a, peer-z" in result["error"]


def test_stale_local_parent_token_fails_before_child_registration(monkeypatch, tmp_path):
    launcher = tmp_path / "launcher"
    launcher.touch()
    profile = {**_PARENT_PROFILE, "name": "FixtureParent"}
    calls = []

    def mcp(method, args):
        calls.append((method, args))
        if method == "whois":
            return {"ok": True, "data": profile}
        assert method == "register_agent" and args.get("existing_agent_id") == profile["id"]
        return {"ok": False, "error": "registration token mismatch"}

    monkeypatch.setattr(server, "SPAWN_SCRIPT", str(launcher))
    monkeypatch.setattr(server, "_project_key", lambda: "/fixture")
    monkeypatch.setattr(server, "_spawn_name_status", lambda _: "available")
    monkeypatch.setattr(server, "_runtime_agent_token", lambda _: "stale-owner-token")
    monkeypatch.setattr(server, "_mcp_call", mcp)

    result = server.do_spawn({
        "provider": "claude", "harness": "claude-code", "model": "claude-opus-5-5",
        "parent": "FixtureParent", "name": "FixtureChild", "task": "work",
        "dir": str(tmp_path), "async": True,
    })

    assert result == {"ok": False,
                      "error": "parent registration token could not be verified for 'FixtureParent'"}
    assert calls == [
        ("whois", {"project_key": "/fixture", "agent_name": "FixtureParent",
                   "include_recent_commits": False}),
        ("register_agent", {"project_key": "/fixture", "name": "FixtureParent",
                            "existing_agent_id": profile["id"], "program": profile["program"],
                            "model": profile["model"], "registration_token": "stale-owner-token"}),
    ]


@pytest.mark.parametrize("relative", [False, True])
def test_spawn_root_error_lists_effective_folders(monkeypatch, tmp_path, relative):
    first, second, missing = (tmp_path / name for name in ("first", "second", "missing"))
    first.mkdir()
    second.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(first, target_is_directory=True)
    launcher = tmp_path / "launcher"
    launcher.touch()
    monkeypatch.setenv("AGENTSTACK_SPAWN_ROOTS", f"{alias}:{missing}:{second}")
    monkeypatch.setattr(server, "_project_key", lambda: "/fixture")
    spec = server.SpawnLaunchSpec(provider="claude", program="claude-code", model="fixture",
                                  script=str(launcher))

    result = server.spawn_with_launch_spec({
        "standalone": True, "task": "work", "dry_run": True, "require_spawn_root": True,
        "dir": "outside" if relative else str(tmp_path),
    }, spec)

    assert result["error_code"] == "launch_directory"
    assert result["error"] == (
        "Choose a directory allowed by AGENTSTACK_SPAWN_ROOTS: "
        f"{first.resolve()}, {second.resolve()}"
    )


def test_spawn_dry_validation_expands_dir_and_uses_current_default(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "SPAWN_SCRIPT", str(tmp_path / "missing"))
    result = server.do_spawn({"parent": "Parent", "task": "work", "dir": str(tmp_path)})
    assert result["error"].startswith("spawn script missing")


def test_suggest_name_refuses_exhausted_candidates(monkeypatch, tmp_path):
    script = tmp_path / "scientists.sh"
    script.write_text(
        'ags_adjective_list() { printf "Sunny\\nZesty\\n"; }\n'
        'ags_scientist_list() { printf "Boltzmann\\n"; }\n'
    )
    monkeypatch.setattr(server, "SPAWN_SCIENTISTS_SCRIPT", str(script))
    monkeypatch.setattr(server, "_spawn_name_status", lambda _: "occupied")
    assert server.suggest_spawn_name("Boltzmann") is None


@pytest.mark.parametrize("requested", [False, True])
def test_delegated_antigravity_explains_the_forced_worktree(requested, monkeypatch, tmp_path):
    launcher = tmp_path / "launcher"
    launcher.touch()
    monkeypatch.setattr(server, "_project_key", lambda: "/fixture")
    spec = server.SpawnLaunchSpec(provider="gemini", program="antigravity", model="fixture",
                                  script=str(launcher), worktree_required=True)
    result = server.spawn_with_launch_spec({"parent": "FixtureParent", "task": "work", "dir": str(tmp_path),
                                          "worktree": requested, "dry_run": True}, spec)
    assert result["ok"] and result["worktree"] and "--worktree" in result["argv"]
    if requested:
        assert "worktree_notice" not in result
    else:
        assert "managed .agents settings" in result["worktree_notice"]


def test_suggest_name_rejects_scientist_outside_roster(monkeypatch, tmp_path):
    script = tmp_path / "scientists.sh"
    script.write_text(
        'ags_adjective_list() { printf "Stormy\\n"; }\n'
        'ags_scientist_list() { printf "Boltzmann\\n"; }\n'
    )
    monkeypatch.setattr(server, "SPAWN_SCIENTISTS_SCRIPT", str(script))
    monkeypatch.setattr(server, "_spawn_name_status", lambda _: "available")
    assert server.suggest_spawn_name("NotAScientist") is None
    assert server.suggest_spawn_name("Boltzmann") == "Stormy-Boltzmann"


def test_suggest_name_endpoint_returns_409_when_exhausted(monkeypatch):
    monkeypatch.setattr(server, "suggest_spawn_name", lambda _: None)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(f"http://127.0.0.1:{httpd.server_port}/api/suggest-name?scientist=Boltzmann")
        assert error.value.code == 409
    finally:
        httpd.shutdown()
        thread.join()


def test_available_adjectives_use_launch_occupancy_without_returning_registered_names(monkeypatch, tmp_path):
    db = tmp_path / "mail.sqlite3"
    with sqlite3.connect(db) as con:
        con.execute("CREATE TABLE agents(name TEXT)")
        con.executemany("INSERT INTO agents VALUES(?)", [("RainyCurie",), ("Windy-Curie",)])
    monkeypatch.setattr(server, "DB_PATH", str(db))
    monkeypatch.setattr(server, "_spawn_name_vocabulary", lambda: (["Curie"], ["Rainy", "Windy", "Quiet"]))
    assert server._spawn_name_status("Rainy-Curie") == "occupied"
    assert server._spawn_name_status("WindyCurie") == "occupied"
    assert server.suggest_spawn_adjectives("Curie") == ["Quiet"]
    db.unlink()
    assert server.suggest_spawn_adjectives("Curie") is None


def test_spawn_dirs_rejects_traversal_external_and_symlink_escape(monkeypatch, tmp_path):
    root = tmp_path / "root"
    inside = root / "alpha"
    outside = tmp_path / "outside"
    inside.mkdir(parents=True)
    outside.mkdir()
    (root / "zulu").mkdir()
    (root / ".hidden").mkdir()
    (root / "escape").symlink_to(outside, target_is_directory=True)
    monkeypatch.setenv("AGENTSTACK_SPAWN_ROOTS", str(root))

    assert server.spawn_directory_suggestions(str(root / ".."))["dirs"] == []
    assert server.spawn_directory_suggestions(str(outside))["dirs"] == []
    result = server.spawn_directory_suggestions(str(root))
    assert [item["name"] for item in result["dirs"]] == ["alpha", "zulu"]


def test_spawn_directory_search_scope_order_and_cache(monkeypatch, tmp_path):
    root = tmp_path / "root"
    preset = tmp_path / "preset"
    home = tmp_path / "home"
    for parent, dirs in (
        (root, ["Project", "team/myproject", "a/b/c/Project-depth",
                "a/b/c/d/Project-too-deep", "Library/Project-mac",
                "node_modules/Project-dependency", ".cache/Project-hidden"]),
        (preset, ["PROJECT-preset", "Cafe\u0301"]),
        (home, ["Project-home"]),
    ):
        for path in dirs:
            (parent / path).mkdir(parents=True)
    (root / "Project-link").symlink_to(home, target_is_directory=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("AGENTSTACK_SPAWN_ROOTS", str(root))
    monkeypatch.setenv("AGENTSTACK_SPAWN_DIRS", str(preset))
    monkeypatch.setattr(server, "_spawn_search_cache", None)

    def names(query):
        return [item["name"] for item in server.spawn_directory_search(query)["dirs"]]

    assert names(" ProJECT ") == ["Project", "Project-depth", "PROJECT-preset", "myproject"]
    assert len(names("CafÉ")) == 1
    (root / "Project-new").mkdir()
    assert names("new") == []
    scope, _, paths, truncated = server._spawn_search_cache
    server._spawn_search_cache = (scope, 0.0, paths, truncated)
    assert names("new") == ["Project-new"]
    monkeypatch.delenv("AGENTSTACK_SPAWN_DIRS")
    assert names("preset") == []
    assert names("Project-home") == []


def test_scoped_directory_search_reuses_limits_exclusion_and_cache(monkeypatch, tmp_path):
    root = tmp_path / "roots"
    vault = root / "Vault"
    projects = vault / "21_Coding Projects"
    alternate = vault / "other"
    outside = tmp_path / "outside"
    for folder in (
        projects / "tm3000",
        projects / "one" / "two" / "three" / "tm3000-level-four",
        projects / "one" / "two" / "three" / "four" / "tm3000-too-deep",
        projects / "vendor" / "sub" / "tm3000-vendor",
        projects / ".hidden" / "tm3000-hidden",
        alternate / "tm3000-other",
        outside / "tm3000-outside",
    ):
        folder.mkdir(parents=True)
    (projects / "tm3000-link").symlink_to(outside, target_is_directory=True)
    (projects / "alias").symlink_to(alternate, target_is_directory=True)
    monkeypatch.setenv("AGENTSTACK_SPAWN_ROOTS", str(root))
    monkeypatch.setenv("AGENTSTACK_SPAWN_DIRS", str(outside))
    monkeypatch.setattr(server, "_spawn_search_cache", None)

    def names(under, query="tm3000"):
        return [row["name"] for row in server.spawn_directory_search(query, str(under))["dirs"]]

    assert names(projects) == ["tm3000", "tm3000-level-four"]
    assert names(vault) == ["tm3000", "tm3000-other"]
    assert names(projects, "21_coding") == []
    assert names(projects / "alias") == ["tm3000-other"]
    assert names(projects / "vendor" / "sub") == []
    assert names(projects / ".hidden") == []
    for invalid in ("", outside, projects / "tm3000-link", str(projects) + "/..", projects / "missing"):
        with pytest.raises(ValueError, match="QUERY_INVALID"):
            names(invalid)
    assert names(projects) == ["tm3000", "tm3000-level-four"]
    (projects / "tm3000-new").mkdir()
    assert names(projects) == ["tm3000", "tm3000-level-four"]
    key, _, paths, truncated = server._spawn_search_cache
    server._spawn_search_cache = key, 0, paths, truncated
    assert names(projects) == ["tm3000", "tm3000-level-four", "tm3000-new"]


def test_spawn_directory_search_reports_truncation(monkeypatch, tmp_path):
    for name in ("MatchOne", "MatchTwo", "MatchThree"):
        (tmp_path / name).mkdir()
    monkeypatch.setenv("AGENTSTACK_SPAWN_ROOTS", str(tmp_path))
    monkeypatch.setattr(server, "_spawn_search_cache", None)
    monkeypatch.setattr(server, "_SPAWN_SEARCH_RESULT_CAP", 2)
    result = server.spawn_directory_search("match")
    assert result["truncated"] and len(result["dirs"]) == 2
    monkeypatch.setattr(server, "_spawn_search_cache", None)
    monkeypatch.setattr(server, "_SPAWN_SEARCH_ENTRY_CAP", 1)
    result = server.spawn_directory_search("match")
    assert result["truncated"] and len(result["dirs"]) == 1


def test_spawn_directory_search_http_preserves_browsing(monkeypatch, tmp_path):
    found = tmp_path / "group" / "FindMe"
    found.mkdir(parents=True)
    monkeypatch.setenv("AGENTSTACK_SPAWN_ROOTS", str(tmp_path))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_port}/api/fs"
    try:
        with urllib.request.urlopen(base + "/dir-search?q=find") as response:
            assert json.load(response) == {
                "dirs": [{"name": "FindMe", "path": str(found.resolve())}],
                "truncated": False,
            }
        from urllib.parse import urlencode
        under = urlencode({"q": "find", "under": str(found.parent)})
        with urllib.request.urlopen(base + "/dir-search?" + under) as response:
            assert [row["name"] for row in json.load(response)["dirs"]] == ["FindMe"]
        with urllib.request.urlopen(base + "/dirs") as response:
            assert [item["name"] for item in json.load(response)["dirs"]] == ["group"]
        for query in ("q=find&q=other", "q=find&under=", "q=find&under=/&under=/", "q=find&under=%00",
                      urlencode({"q": "find", "under": str(tmp_path.parent)})):
            with pytest.raises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(base + "/dir-search?" + query)
            assert error.value.code == 400
    finally:
        httpd.shutdown()
        thread.join()
        httpd.server_close()


def test_async_spawn_returns_pending_and_settles_in_the_background(monkeypatch, tmp_path):
    """The page closes its modal at once; the verdict arrives via spawn-status."""
    import threading as _threading
    import time as _time
    launcher = tmp_path / "spawn_child.sh"
    launcher.write_text("#!/bin/bash\n")
    launcher.chmod(0o755)
    release = _threading.Event()

    class SlowProc:
        def wait(self, timeout=None):
            assert release.wait(timeout=5), "launcher wait was never released"
            return 0

    def mcp(method, args, timeout=15):
        return {"ok": True, "data": {"id": 73, "name": "QuietCurie", "registration_token": "tok"} if method == "register_agent" else {}}

    monkeypatch.setattr(server, "SPAWN_SCRIPT", str(launcher))
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(server, "HERE", str(tmp_path))
    monkeypatch.setattr(server, "_project_key", lambda: "/project")
    monkeypatch.setattr(server, "_spawn_name_status", lambda _: "available")
    monkeypatch.setattr(server, "_mcp_call", mcp)
    monkeypatch.setattr(server.subprocess, "Popen", lambda *a, **k: SlowProc())
    monkeypatch.setattr(server.subprocess, "run", lambda *a, **k: type("R", (), {"returncode": 0})())

    started = _time.monotonic()
    result = server.do_spawn({"standalone": True, "name": "QuietCurie", "task": "work", "dir": str(tmp_path), "async": True})
    assert _time.monotonic() - started < 1.0, "an async spawn must not wait for the launcher"
    assert result["ok"] is True and result["pending"] is True
    assert not {"tools_defaulted", "browser_use", "computer_use", "browser_mode"} & result.keys()
    assert result["child_name"] == "QuietCurie"
    assert server.spawn_launch_status("QuietCurie")["state"] == "launching"

    release.set()
    deadline = _time.monotonic() + 5
    while server.spawn_launch_status("QuietCurie")["state"] == "launching" and _time.monotonic() < deadline:
        _time.sleep(0.05)
    status = server.spawn_launch_status("QuietCurie")
    assert status["state"] == "ready", status
    assert status["result"]["tmux_session"] == "QuietCurie"
    assert not {"tools_defaulted", "browser_use", "computer_use", "browser_mode"} & status["result"].keys()
    assert server.spawn_launch_status("Nobody")["ok"] is False


def test_sync_spawn_is_unchanged_without_the_async_flag(monkeypatch, tmp_path):
    launcher = tmp_path / "spawn_child.sh"
    launcher.write_text("#!/bin/bash\n")
    launcher.chmod(0o755)

    class Proc:
        def wait(self, timeout=None):
            return 3

    monkeypatch.setattr(server, "SPAWN_SCRIPT", str(launcher))
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(server, "HERE", str(tmp_path))
    monkeypatch.setattr(server, "_project_key", lambda: "/project")
    monkeypatch.setattr(server, "_spawn_name_status", lambda _: "available")
    monkeypatch.setattr(server, "_mcp_call", lambda m, a, timeout=15: {"ok": True, "data": {"id": 73, "name": "QuietCurie", "registration_token": "tok"} if m == "register_agent" else {}})
    monkeypatch.setattr(server.subprocess, "Popen", lambda *a, **k: Proc())
    monkeypatch.setattr(server.subprocess, "run", lambda *a, **k: type("R", (), {"returncode": 0})())
    result = server.do_spawn({"standalone": True, "name": "QuietCurie", "task": "work", "dir": str(tmp_path)})
    assert result["ok"] is False
    assert "exited with status 3" in result["error"]


# --------------------------------------------------------------------------- #
# Readiness timeout: launcher termination grace and cleanup reporting
# --------------------------------------------------------------------------- #
_CLEANUP_LAUNCHER = """#!/bin/bash
# --pre-registered NAME --child-token-file FILE ...
name="$2"
token_file="$4"
cat "$token_file" > "$TEST_RUNTIME/agent_token_$name"
rm -f "$token_file"
cleanup() {
  : > "$TEST_MARK.cleanup-started"
  # Stands in for a mail release/retire or worktree removal still in progress.
  sleep "$TEST_CLEANUP_SECONDS"
  # The fixture common cleanup owns credential deletion after stop proof.
  : > "$TEST_MARK.cleanup-done"
}
trap cleanup EXIT
trap 'exit 143' TERM
printf '%s\\n' "$$" > "$TEST_MARK.pid.tmp"
mv "$TEST_MARK.pid.tmp" "$TEST_MARK.pid"
while :; do sleep 0.05; done
"""


def _successful_fake_cleanup(monkeypatch, tmp_path):
    """A fixture cleanup owns deletion, as the product helper does."""
    def cleanup(script, name, environment):
        runtime = pathlib.Path(environment['AGENTSTACK_RUNTIME_DIR'])
        assert runtime == tmp_path / 'runtime'
        (runtime / ('agent_token_' + name)).unlink(missing_ok=True)
        (runtime / 'child-agents' / (name + '.json')).unlink(missing_ok=True)
        return True
    monkeypatch.setattr(server, '_failed_spawn_cleanup', cleanup)


def _prepare_real_spawn(monkeypatch, tmp_path, script=_CLEANUP_LAUNCHER):
    launcher = tmp_path / "launcher.sh"
    launcher.write_text(script, encoding="utf-8")
    launcher.chmod(0o755)
    runtime = tmp_path / "runtime"
    _successful_fake_cleanup(monkeypatch, tmp_path)

    def mcp(method, args, timeout=15):
        data = {"id": 73, "name": "QuietCurie", "registration_token": "child-owner-token"} \
            if method == "register_agent" else {}
        return {"ok": True, "data": data}

    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(server, "HERE", str(tmp_path))
    monkeypatch.setattr(server, "_project_key", lambda: "/project")
    monkeypatch.setattr(server, "_spawn_name_status", lambda _: "available")
    monkeypatch.setattr(server, "_mcp_call", mcp)
    monkeypatch.setattr(server.subprocess, "run", lambda *a, **k: type("R", (), {"returncode": 1, "stderr": "can't find session: QuietCurie"})())
    real_popen = server.subprocess.Popen
    pid_mark = tmp_path / "mark.pid"

    def popen(*args, **kwargs):
        # Start the readiness clock only once the launcher's traps are in
        # place; a first exec of a new script can take longer than the timeout.
        import time as _time
        proc = real_popen(*args, **kwargs)
        deadline = _time.monotonic() + 30
        while not pid_mark.exists() and proc.poll() is None and _time.monotonic() < deadline:
            _time.sleep(0.02)
        assert pid_mark.exists(), "test launcher never became ready"
        return proc

    monkeypatch.setattr(server.subprocess, "Popen", popen)
    # Reach the timeout path at once; the grace under test stays real.
    monkeypatch.setattr(server, "_SPAWN_READINESS_TIMEOUT_SECONDS", 0.5)
    return launcher, runtime


def _cleanup_spec(launcher, tmp_path, cleanup_seconds, **overrides):
    return server.SpawnLaunchSpec(
        provider="gemini", program="antigravity", model="gemini-test",
        script=str(launcher), signal_process_group=True,
        launcher_env=(
            ("TEST_RUNTIME", str(tmp_path / "runtime")),
            ("TEST_MARK", str(tmp_path / "mark")),
            ("TEST_CLEANUP_SECONDS", str(cleanup_seconds)),
        ),
        **overrides,
    )


def _group_gone(pgid: int, deadline_seconds: float = 5.0) -> bool:
    import os as _os
    import time as _time
    deadline = _time.monotonic() + deadline_seconds
    while _time.monotonic() < deadline:
        try:
            _os.killpg(pgid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            pass
        _time.sleep(0.05)
    return False


def test_process_group_launcher_cleanup_outlives_the_canonical_5s_grace(monkeypatch, tmp_path):
    import time as _time
    launcher, runtime = _prepare_real_spawn(monkeypatch, tmp_path)
    spec = _cleanup_spec(launcher, tmp_path, cleanup_seconds=6)
    assert server._spawn_termination_grace(spec) > 6

    started = _time.monotonic()
    result = server.spawn_with_launch_spec(
        {"standalone": True, "name": "QuietCurie", "task": "work", "dir": str(tmp_path)}, spec)
    elapsed = _time.monotonic() - started

    assert result["ok"] is False
    assert "did not finish readiness checks" in result["error"]
    assert "cleanup_incomplete" not in result
    assert "child registration 'QuietCurie' may remain because" in result["error"]
    assert "child registration 'QuietCurie' remains because" not in result["error"]
    # The cleanup was still running past the old 5s KILL and was allowed to finish.
    assert elapsed >= 5.5
    assert (tmp_path / "mark.cleanup-done").exists()
    assert not (runtime / "agent_token_QuietCurie").exists()
    assert list((runtime / "spawn-tokens").iterdir()) == []
    assert _group_gone(int((tmp_path / "mark.pid").read_text()))


_REASON_LAUNCHER = """#!/bin/bash
echo $$ > "$TEST_MARK.pid"
echo "[spawn_child] Claude Code's first-run setup is not finished; not answered by the launcher (QuietCurie). Last screen:" >&2
echo "[spawn_child] reason: Run 'claude' once in a terminal and finish its setup." >&2
echo "[spawn_child] WARNING: session QuietCurie ended before prompt injection was verified" >&2
exit 1
"""


def test_a_launcher_reason_line_becomes_the_error_the_cockpit_shows(monkeypatch, tmp_path):
    launcher, runtime = _prepare_real_spawn(monkeypatch, tmp_path, script=_REASON_LAUNCHER)
    monkeypatch.setattr(server, "_SPAWN_READINESS_TIMEOUT_SECONDS", 20)
    spec = _cleanup_spec(launcher, tmp_path, cleanup_seconds=0)
    result = server.spawn_with_launch_spec(
        {"standalone": True, "name": "QuietCurie", "task": "work", "dir": str(tmp_path)}, spec)
    assert result["ok"] is False
    assert result["error"].startswith(
        "Run 'claude' once in a terminal and finish its setup. "
        "(spawn launcher exited with status 1); child registration 'QuietCurie'")
    assert "ended before prompt injection was verified" in result["detail"]


@pytest.mark.parametrize("refused,inventory,commands", [
    ("has-session", "OtherAgent\n", ["has-session", "list-sessions"]),
    ("capture-pane", "", ["has-session", "capture-pane", "list-sessions"]),
    ("kill-session", "", ["has-session", "capture-pane", "kill-session", "list-sessions"]),
    ("capture-pane", "QuietCurie\n", ["has-session", "capture-pane", "list-sessions"]),
    ("capture-pane", None, ["has-session", "capture-pane", "list-sessions"]),
], ids=["already-gone", "gone-before-capture", "gone-before-kill",
        "still-present", "inventory-refused"])
def test_async_codex_cleanup_publishes_verdict_when_tmux_refuses(
        monkeypatch, tmp_path, refused, inventory, commands):
    script = """#!/bin/bash
echo $$ > "$TEST_MARK.pid"
echo "[launch-failure] code=cli_question cli=Codex" >&2
echo "[spawn_child] reason: Codex requires folder trust." >&2
exit 1
"""
    launcher, runtime = _prepare_real_spawn(monkeypatch, tmp_path, script=script)
    monkeypatch.setattr(server, "_SPAWN_LAUNCHES", {})
    monkeypatch.setattr(server, "_failed_codex_launches", {})
    monkeypatch.setattr(server, "_wsl_anchor_settle", lambda name: None)
    marker = "a" * 32
    monkeypatch.setattr(server, "_card_private_mapping", lambda path: dict(
        agent_name="QuietCurie", agent_id=73, launch_id=marker, expected_at=time.time()))
    monkeypatch.setattr(server, "_SPAWN_READINESS_TIMEOUT_SECONDS", 20)
    spec = server.SpawnLaunchSpec(
        provider="codex", program="codex", model="codex-test", script=str(launcher),
        launcher_env=(("TEST_MARK", str(tmp_path / "mark")),),
    )
    calls = []

    def tmux(args, **kwargs):
        command = args[0]
        calls.append(command)
        if command == refused or (command == "list-sessions" and inventory is None):
            # Guarded tmux TargetError derives from RuntimeError.
            raise RuntimeError("TMUX_TARGET_UNAVAILABLE")
        stdout = inventory if command == "list-sessions" else ""
        return subprocess.CompletedProcess(args, 0, stdout, "")

    final = threading.Event()
    publish = server._spawn_launch_record

    def record(name, result):
        publish(name, result)
        if not result.get("pending"):
            final.set()

    monkeypatch.setattr(server, "_tmux_run", tmux)
    monkeypatch.setattr(server, "_spawn_launch_record", record)
    pending = server.spawn_with_launch_spec(
        {"standalone": True, "name": "QuietCurie", "task": "work",
         "dir": str(tmp_path), "async": True}, spec)
    assert pending["pending"] is True
    assert final.wait(5), "spawn thread did not publish a final verdict"
    status = server.spawn_launch_status("QuietCurie")
    assert status["state"] == "failed"
    assert status["failure"]["code"] == "cli_question"
    assert server._failed_codex_launches["QuietCurie"] == marker
    result = status["result"]
    assert result["ok"] is False
    assert "spawn launcher exited with status 1" in result["error"]
    cleanup_confirmed = inventory is not None and "QuietCurie" not in inventory.splitlines()
    assert result.get("cleanup_incomplete", False) is not cleanup_confirmed
    assert bool(list((runtime / "spawn-tokens").iterdir())) is not cleanup_confirmed
    assert calls == commands


def test_without_a_reason_line_the_error_is_the_exit_status_as_before(monkeypatch, tmp_path):
    script = _REASON_LAUNCHER.replace(
        'echo "[spawn_child] reason: Run \'claude\' once in a terminal and finish its setup." >&2\n', "")
    assert "reason:" not in script
    launcher, runtime = _prepare_real_spawn(monkeypatch, tmp_path, script=script)
    monkeypatch.setattr(server, "_SPAWN_READINESS_TIMEOUT_SECONDS", 20)
    spec = _cleanup_spec(launcher, tmp_path, cleanup_seconds=0)
    result = server.spawn_with_launch_spec(
        {"standalone": True, "name": "QuietCurie", "task": "work", "dir": str(tmp_path)}, spec)
    assert result["error"].startswith("spawn launcher exited with status 1; child registration")


def test_cleanup_killed_past_its_grace_is_reported_and_keeps_owner_credential(monkeypatch, tmp_path):
    import time as _time
    launcher, runtime = _prepare_real_spawn(monkeypatch, tmp_path)
    spec = _cleanup_spec(launcher, tmp_path, cleanup_seconds=60, termination_grace=1.0)

    started = _time.monotonic()
    result = server.spawn_with_launch_spec(
        {"standalone": True, "name": "QuietCurie", "task": "work", "dir": str(tmp_path)}, spec)
    elapsed = _time.monotonic() - started

    assert elapsed < 20, "a cleanup past its grace must be killed, not awaited"
    assert (tmp_path / "mark.cleanup-started").exists()
    assert not (tmp_path / "mark.cleanup-done").exists()
    assert _group_gone(int((tmp_path / "mark.pid").read_text()))

    assert result["ok"] is False
    assert result["registration_retained"] is True
    assert result["cleanup_incomplete"] is True
    assert "did not finish within 1s of SIGTERM and was killed" in result["error"]
    assert "reservations, registration, worktree and branch may remain" in result["error"]
    # The killed cleanup never released/retired: its owner credential is kept
    # for cleanup-child-agent.sh, while the one-shot handoff is still removed.
    owner = runtime / "agent_token_QuietCurie"
    assert owner.read_text() == "child-owner-token"
    assert f"owner credential kept at {owner}" in result["error"]
    assert "cleanup-child-agent.sh QuietCurie can retire" in result["error"]
    assert "does not remove the worktree or branch" in result["error"]
    assert result["recovery_credential"] == str(owner)
    assert result["cleanup_child_agent_can_recover"] is True
    assert list((runtime / "spawn-tokens").iterdir()) == []


def test_canonical_launcher_timeout_keeps_5s_grace_and_removes_credentials(monkeypatch, tmp_path):
    import subprocess as _subprocess
    launcher = tmp_path / "spawn_child.sh"
    launcher.write_text("#!/bin/bash\n")
    launcher.chmod(0o755)
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    _successful_fake_cleanup(monkeypatch, tmp_path)
    (runtime / "agent_token_QuietCurie").write_text("tok")
    events = []

    class StuckProc:
        pid = 4242

        def wait(self, timeout=None):
            events.append(("wait", timeout))
            raise _subprocess.TimeoutExpired("launcher", timeout)

        def terminate(self):
            events.append(("terminate", None))

        def kill(self):
            events.append(("kill", None))

    monkeypatch.setattr(server, "SPAWN_SCRIPT", str(launcher))
    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(server, "HERE", str(tmp_path))
    monkeypatch.setattr(server, "_project_key", lambda: "/project")
    monkeypatch.setattr(server, "_spawn_name_status", lambda _: "available")
    monkeypatch.setattr(server, "_mcp_call", lambda m, a, timeout=15: {"ok": True, "data": {"id": 73, "name": "QuietCurie", "registration_token": "tok"} if m == "register_agent" else {}})
    monkeypatch.setattr(server.subprocess, "Popen", lambda *a, **k: StuckProc())
    monkeypatch.setattr(server.subprocess, "run",
                        lambda argv, **kwargs: subprocess.CompletedProcess(argv, 0, stdout="", stderr=""))
    monkeypatch.setattr(server.os, "killpg", lambda *a: events.append(("killpg", a)))

    for payload in ({"provider": "claude"}, {"provider": "codex", "model": server._codex_models()[0]}):
        events.clear()
        (runtime / "agent_token_QuietCurie").write_text("tok")
        result = server.do_spawn({"standalone": True, "name": "QuietCurie", "task": "work",
                                  "dir": str(tmp_path), **payload})
        assert result["ok"] is False
        assert "did not finish readiness checks within 120s" in result["error"]
        assert "cleanup_incomplete" not in result
        assert "may remain" not in result["error"]
        assert events[:3] == [("wait", 120), ("terminate", None),
                              ("wait", server._SPAWN_TERMINATE_GRACE_SECONDS)]
        assert events[3] == ("kill", None)
        assert not any(name == "killpg" for name, _ in events)
        assert not (runtime / "agent_token_QuietCurie").exists()
    assert server._SPAWN_TERMINATE_GRACE_SECONDS == 5.0


def test_termination_grace_resolution_and_validation():
    base = dict(provider="p", program="x", model="m", script="/bin/true")
    assert server._spawn_termination_grace(server.SpawnLaunchSpec(**base)) == 5.0
    group = server.SpawnLaunchSpec(**base, signal_process_group=True)
    assert server._spawn_termination_grace(group) == server._SPAWN_CLEANUP_GRACE_SECONDS > 5.0
    tuned = server.SpawnLaunchSpec(**base, signal_process_group=True, termination_grace=30)
    assert server._spawn_termination_grace(tuned) == 30.0
    for bad in (0, -1, float("inf"), float("nan"), True, "10"):
        with pytest.raises(ValueError):
            server.SpawnLaunchSpec(**base, termination_grace=bad)


# --------------------------------------------------------------------------- #
# Killed cleanup: which owner credential survives, and where it is reported
# --------------------------------------------------------------------------- #
_REAL_RUN = subprocess.run
_OWNER_TOKEN = "child-owner-token"

_KILLED_CLEANUP_LAUNCHER = """#!/bin/bash
# --pre-registered NAME --child-token-file FILE ...
name="$2"
token_file="$4"
owner="$TEST_RUNTIME/agent_token_$name"
# A cleanup that never finishes: only the SIGKILL after the grace stops it.
trap '' TERM
case "$TEST_MODE" in
  before-copy) ;;
  empty-owner) : > "$owner" ;;
  partial-owner) head -c 5 "$token_file" > "$owner" ;;
  foreign-owner) printf 'someone-elses-token' > "$owner" ;;
  symlink-owner) ln -s "$TEST_DECOY" "$owner" ;;
  consumed-partial) head -c 5 "$token_file" > "$owner"; rm -f "$token_file" ;;
  copied) cat "$token_file" > "$owner" ;;
esac
printf '%s\\n' "$$" > "$TEST_MARK.pid.tmp"
mv "$TEST_MARK.pid.tmp" "$TEST_MARK.pid"
while :; do sleep 0.05; done
"""


def _killed_cleanup_spec(launcher, tmp_path, mode):
    return server.SpawnLaunchSpec(
        provider="gemini", program="antigravity", model="gemini-test",
        script=str(launcher), signal_process_group=True, termination_grace=1.0,
        launcher_env=(
            ("TEST_RUNTIME", str(tmp_path / "runtime")),
            ("TEST_MARK", str(tmp_path / "mark")),
            ("TEST_MODE", mode),
            ("TEST_DECOY", str(tmp_path / "decoy")),
        ),
    )


def _run_killed_cleanup(monkeypatch, tmp_path, mode):
    launcher, runtime = _prepare_real_spawn(monkeypatch, tmp_path, _KILLED_CLEANUP_LAUNCHER)
    (tmp_path / "decoy").write_text("decoy-content")
    spec = _killed_cleanup_spec(launcher, tmp_path, mode)
    result = server.spawn_with_launch_spec(
        {"standalone": True, "name": "QuietCurie", "task": "work", "dir": str(tmp_path)}, spec)
    assert _group_gone(int((tmp_path / "mark.pid").read_text()))
    assert result["ok"] is False
    assert result["cleanup_incomplete"] is True
    assert result["registration_retained"] is True
    assert "did not finish within 1s of SIGTERM and was killed" in result["error"]
    return result, runtime


def _assert_owner_installed(owner):
    info = owner.lstat()
    assert stat.S_ISREG(info.st_mode)
    assert stat.S_IMODE(info.st_mode) == 0o600
    assert owner.read_text() == _OWNER_TOKEN


@pytest.mark.parametrize("mode", ["before-copy", "empty-owner", "partial-owner"])
def test_killed_cleanup_installs_unconsumed_handoff_as_owner_credential(monkeypatch, tmp_path, mode):
    result, runtime = _run_killed_cleanup(monkeypatch, tmp_path, mode)
    owner = runtime / "agent_token_QuietCurie"

    _assert_owner_installed(owner)
    assert result["recovery_credential"] == str(owner)
    assert result["cleanup_child_agent_can_recover"] is True
    assert f"installed from the unconsumed one-shot handoff at {owner}" in result["error"]
    assert "cleanup-child-agent.sh QuietCurie can retire" in result["error"]
    assert "does not remove the worktree or branch" in result["error"]
    # One usable copy is enough: the handoff it came from is gone, and no
    # staging file is left beside the owner credential.
    assert list((runtime / "spawn-tokens").iterdir()) == []
    assert sorted(p.name for p in runtime.iterdir()) == ["agent_token_QuietCurie", "spawn-tokens"]


@pytest.mark.parametrize("mode", ["foreign-owner", "symlink-owner"])
def test_killed_cleanup_keeps_handoff_when_owner_path_is_not_ours_to_replace(monkeypatch, tmp_path, mode):
    result, runtime = _run_killed_cleanup(monkeypatch, tmp_path, mode)
    owner = runtime / "agent_token_QuietCurie"

    if mode == "symlink-owner":
        # Neither followed nor replaced.
        assert owner.is_symlink()
        assert (tmp_path / "decoy").read_text() == "decoy-content"
        assert f"{owner} is not a regular file" in result["error"]
    else:
        assert owner.read_text() == "someone-elses-token"
        assert f"{owner} is holding a different value" in result["error"]
    token_dir = runtime / "spawn-tokens"
    handoff, = token_dir.glob("*.token")
    assert handoff.read_text() == _OWNER_TOKEN
    assert result["recovery_credential"] == str(handoff)
    # This spec enables managed Antigravity, which needs the matching receipt.
    binding = handoff.with_name(handoff.name + ".binding.json")
    assert json.loads(binding.read_text(encoding="utf-8")) == {
        "agent_id": 73,
        "agent_name": "QuietCurie",
        "project_key": "/project",
        "program": "antigravity",
    }
    assert set(token_dir.iterdir()) == {handoff, binding}
    assert result["cleanup_child_agent_can_recover"] is False
    assert f"unconsumed one-shot handoff kept at {handoff}" in result["error"]
    assert "cannot retire this child" in result["error"]
    assert "cleanup-child-agent.sh QuietCurie can" not in result["error"]


def test_killed_cleanup_without_a_usable_copy_says_so(monkeypatch, tmp_path):
    result, runtime = _run_killed_cleanup(monkeypatch, tmp_path, "consumed-partial")
    owner = runtime / "agent_token_QuietCurie"

    assert owner.read_text() == _OWNER_TOKEN[:5]
    assert result["recovery_credential"] is None
    assert result["cleanup_child_agent_can_recover"] is False
    assert (f"no usable owner credential remains ({owner} is a partial copy; "
            "the one-shot handoff is missing)") in result["error"]
    assert "cleanup-child-agent.sh cannot retire this child" in result["error"]
    assert "cleanup-child-agent.sh QuietCurie can" not in result["error"]
    assert list((runtime / "spawn-tokens").iterdir()) == []


@pytest.mark.parametrize("failure_stage", [None, "checkout", "startup"])
def test_worktree_checkout_does_not_consume_cli_readiness(monkeypatch, tmp_path, failure_stage):
    import types

    phase_file = tmp_path / "phase"
    phase_file.write_text("checkout\n")
    now = 0.0
    phases = []
    monkeypatch.setattr(server, "time", types.SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(server, "_SPAWN_READINESS_TIMEOUT_SECONDS", 2)
    monkeypatch.setattr(server, "_SPAWN_WORKTREE_TIMEOUT_SECONDS", 8)

    class Launcher:
        def wait(self, *, timeout):
            nonlocal now
            now += timeout
            if now >= 5 and failure_stage != "checkout":
                phase_file.write_text("startup\n")
            if now >= 6 and failure_stage is None:
                return 0
            raise subprocess.TimeoutExpired("fixture", timeout)

    if failure_stage is None:
        assert server._wait_spawn_with_checkout(Launcher(), phase_file, phases.append) == 0
        assert phases == ["checkout", "startup"] and now == 6
    else:
        with pytest.raises(subprocess.TimeoutExpired):
            server._wait_spawn_with_checkout(Launcher(), phase_file, phases.append)
        assert phases[-1] == failure_stage
        assert now == (8 if failure_stage == "checkout" else 7)


def test_async_killed_cleanup_reports_recovery_credential_via_spawn_status(monkeypatch, tmp_path):
    launcher, runtime = _prepare_real_spawn(monkeypatch, tmp_path, _KILLED_CLEANUP_LAUNCHER)
    spec = _killed_cleanup_spec(launcher, tmp_path, "before-copy")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{httpd.server_port}/api/spawn-status?name=QuietCurie"
    try:
        pending = server.spawn_with_launch_spec(
            {"standalone": True, "name": "QuietCurie", "task": "work",
             "dir": str(tmp_path), "async": True}, spec)
        assert pending["ok"] is True and pending["pending"] is True
        assert pending["verdict_deadline_seconds"] == server._spawn_verdict_deadline_seconds(spec)

        deadline = time.monotonic() + 30
        while True:
            with urllib.request.urlopen(url) as response:
                status = json.loads(response.read())
            if status["state"] != "launching" or time.monotonic() > deadline:
                break
            time.sleep(0.1)
    finally:
        httpd.shutdown()
        thread.join()

    assert status["state"] == "failed", status
    owner = runtime / "agent_token_QuietCurie"
    _assert_owner_installed(owner)
    assert status["result"]["cleanup_incomplete"] is True
    assert status["result"]["recovery_credential"] == str(owner)
    assert status["result"]["cleanup_child_agent_can_recover"] is True
    assert f"installed from the unconsumed one-shot handoff at {owner}" in status["error"]
    assert list((runtime / "spawn-tokens").iterdir()) == []
    assert _group_gone(int((tmp_path / "mark.pid").read_text()))


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_canonical_real_launcher_timeout_still_deletes_credentials_after_5s(monkeypatch, tmp_path, provider):
    launcher, runtime = _prepare_real_spawn(monkeypatch, tmp_path, _KILLED_CLEANUP_LAUNCHER)
    monkeypatch.setattr(server, "SPAWN_SCRIPT", str(launcher))
    monkeypatch.setenv("TEST_RUNTIME", str(runtime))
    monkeypatch.setenv("TEST_MARK", str(tmp_path / "mark"))
    monkeypatch.setenv("TEST_MODE", "copied")
    payload = {"provider": provider}
    if provider == "codex":
        payload["model"] = server._codex_models()[0]

    started = time.monotonic()
    result = server.do_spawn({"standalone": True, "name": "QuietCurie", "task": "work",
                              "dir": str(tmp_path), **payload})
    elapsed = time.monotonic() - started

    # TERM is ignored, so the canonical 5s grace runs out before the KILL.
    assert server._SPAWN_TERMINATE_GRACE_SECONDS <= elapsed < 15
    assert result["ok"] is False
    assert "did not finish readiness checks" in result["error"]
    for key in ("cleanup_incomplete", "recovery_credential", "cleanup_child_agent_can_recover"):
        assert key not in result
    assert "may remain" not in result["error"]
    assert not (runtime / "agent_token_QuietCurie").exists()
    assert list((runtime / "spawn-tokens").iterdir()) == []


def test_credential_state_never_follows_links_and_rejects_oversized_tokens(tmp_path):
    token = "t" * server._AGENT_TOKEN_MAX_CHARS
    exact = tmp_path / "exact"
    exact.write_text(token + "\n")
    assert server._spawn_credential_state(str(exact), token) == "complete"
    big = tmp_path / "big"
    big.write_text(token + "t")
    assert server._spawn_credential_state(str(big), token + "t") == "oversized"
    link = tmp_path / "link"
    link.symlink_to(exact)
    assert server._spawn_credential_state(str(link), token) == "not-regular"
    assert server._promote_spawn_credential(str(link), token, "not-regular") is False
    assert link.is_symlink()
    # A credential that became complete after inspection is not replaced.
    assert server._promote_spawn_credential(str(exact), token, "empty") is False
    assert server._promote_spawn_credential(str(tmp_path / "gone"), token, "missing") is True
    assert (tmp_path / "gone").read_text() == token


# --------------------------------------------------------------------------- #
# Async verdict deadline: server-derived and consumed by the page watcher
# --------------------------------------------------------------------------- #
def test_verdict_deadline_covers_each_launchers_worst_case():
    base = dict(provider="p", program="x", model="m", script="/bin/true")
    canonical = server.SpawnLaunchSpec(**base)
    group = server.SpawnLaunchSpec(**base, signal_process_group=True)
    tuned = server.SpawnLaunchSpec(**base, signal_process_group=True, termination_grace=300)
    for spec in (canonical, group, tuned):
        worst = (server._SPAWN_READINESS_TIMEOUT_SECONDS + server._spawn_termination_grace(spec)
                 + server._SPAWN_KILL_REAP_SECONDS)
        assert server._spawn_verdict_deadline_seconds(spec) >= worst + 2
    assert server._spawn_verdict_deadline_seconds(canonical) == 170
    assert server._spawn_verdict_deadline_seconds(group) == 315
    assert server._spawn_verdict_deadline_seconds(tuned) == 465


def test_async_pending_deadline_comes_from_the_spec_not_the_payload(monkeypatch, tmp_path):
    launcher = tmp_path / "spawn_child.sh"
    launcher.write_text("#!/bin/bash\n")
    launcher.chmod(0o755)
    release = threading.Event()

    class SlowProc:
        def wait(self, timeout=None):
            assert release.wait(timeout=10), "launcher wait was never released"
            return 0

    monkeypatch.setattr(server, "SPAWN_SCRIPT", str(launcher))
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(server, "HERE", str(tmp_path))
    monkeypatch.setattr(server, "_project_key", lambda: "/project")
    monkeypatch.setattr(server, "_spawn_name_status", lambda _: "available")
    monkeypatch.setattr(server, "_mcp_call", lambda m, a, timeout=15: {"ok": True, "data": {"id": 73, "name": "QuietCurie", "registration_token": "tok"} if m == "register_agent" else {}})
    monkeypatch.setattr(server.subprocess, "Popen", lambda *a, **k: SlowProc())
    monkeypatch.setattr(server.subprocess, "run", lambda *a, **k: type("R", (), {"returncode": 0})())

    spoofed = {"standalone": True, "name": "QuietCurie", "task": "work", "dir": str(tmp_path),
               "async": True, "verdict_deadline_seconds": 99999}
    try:
        for extra in ({"provider": "claude"},
                      {"provider": "codex", "model": server._codex_models()[0]}):
            assert server.do_spawn({**spoofed, **extra}) == {
                "ok": False, "error": "unknown spawn fields: verdict_deadline_seconds",
            }
            valid = {key: value for key, value in spoofed.items()
                     if key != "verdict_deadline_seconds"}
            pending = server.do_spawn({**valid, **extra})
            assert pending["pending"] is True
            assert pending["verdict_deadline_seconds"] == 170
        group = server.SpawnLaunchSpec(provider="gemini", program="antigravity", model="m",
                                       script=str(launcher), signal_process_group=True)
        pending = server.spawn_with_launch_spec(valid, group)
        assert pending["pending"] is True
        assert pending["verdict_deadline_seconds"] == server._spawn_verdict_deadline_seconds(group)
        assert pending["verdict_deadline_seconds"] >= (
            server._SPAWN_READINESS_TIMEOUT_SECONDS + server._SPAWN_CLEANUP_GRACE_SECONDS
            + server._SPAWN_KILL_REAP_SECONDS)
    finally:
        release.set()
    deadline = time.monotonic() + 5
    while server.spawn_launch_status("QuietCurie")["state"] == "launching" and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.spawn_launch_status("QuietCurie")["state"] == "ready"


_WATCH_HARNESS = r"""
let now=0;
Date.now=()=>now;
globalThis.setTimeout=(fn,ms)=>{now+=ms||0;Promise.resolve().then(fn);return 0;};
let verdictAt=Infinity,fetches=0,latency=0,inFlight=false;
const toasts=[];
globalThis.fetch=async()=>{
  if(inFlight)throw Error('overlapping polls');
  inFlight=true;fetches++;
  return {json:async()=>{
    await Promise.resolve();
    now+=latency;inFlight=false;
    return {ok:true,state:now>=verdictAt?'ready':'launching'};
  }};
};
function toast(title,msg,err){toasts.push([title,msg,!!err]);}
function clearSpawnTaskDraft(){}
function tick(){}
function netTick(){}
let view='deck';
async function run(pending,verdictSeconds,wslWarning){
  now=0;fetches=0;toasts.length=0;verdictAt=verdictSeconds*1000;
  await watchSpawnLaunch('QuietCurie','/repo',spawnWatchLimitMs(pending),wslWarning);
  return {toasts:toasts.slice(),elapsed:now,fetches};
}
(async()=>{
  const out={};
  out.groupWorst=await run({verdict_deadline_seconds:GROUP_DEADLINE},GROUP_WORST);
  out.quick=await run({},1.1);
  out.slow=await run({},6);
  latency=1600;
  out.busy=await run({},5);
  latency=0;
  out.groupWithoutDeadline=await run({},GROUP_WORST);
  out.canonicalWorst=await run({verdict_deadline_seconds:CANONICAL_DEADLINE},CANONICAL_WORST);
  out.canonicalLate=await run({verdict_deadline_seconds:CANONICAL_DEADLINE},CANONICAL_DEADLINE+10);
  out.legacyLate=await run({},150);
  out.wslWarning=await run({},2,' · powershell timed out · keep an Ubuntu window open');
  now=0;toasts.length=0;verdictAt=150000;
  await watchSpawnLaunch('QuietCurie','/repo');
  out.defaultArgument={toasts:toasts.slice(),elapsed:now};
  out.limits={
    group:spawnWatchLimitMs({verdict_deadline_seconds:GROUP_DEADLINE}),
    string:spawnWatchLimitMs({verdict_deadline_seconds:'9999'}),
    boolean:spawnWatchLimitMs({verdict_deadline_seconds:true}),
    negative:spawnWatchLimitMs({verdict_deadline_seconds:-5}),
    nan:spawnWatchLimitMs({verdict_deadline_seconds:NaN}),
    infinite:spawnWatchLimitMs({verdict_deadline_seconds:Infinity}),
    shorter:spawnWatchLimitMs({verdict_deadline_seconds:30}),
    huge:spawnWatchLimitMs({verdict_deadline_seconds:1e9}),
    none:spawnWatchLimitMs(null),
  };
  process.stdout.write(JSON.stringify(out));
})().catch(e=>{console.error(e);process.exit(1);});
"""


def test_rendered_watcher_waits_for_the_server_verdict_deadline():
    if shutil.which("node") is None:
        pytest.skip("node is required to run the dashboard watcher")
    source = (pathlib.Path(server.__file__).parent / "index.html").read_bytes()
    rendered = server._render_dashboard_index(source).decode("utf-8")
    assert "watchSpawnLaunch(j.child_name,payload.dir,spawnWatchLimitMs(j),wslWarning,worktreeNotice);" in rendered
    parts = []
    for constant in ("SPAWN_WATCH_DEFAULT_MS", "SPAWN_WATCH_MAX_MS"):
        match = re.search(rf"\nconst {constant}=[^;]+;", rendered)
        assert match, constant
        parts.append(match.group(0))
    for header in ("function spawnWatchLimitMs", "async function watchSpawnLaunch"):
        match = re.search(rf"\n{header}\(.*?\)\{{.*?\n\}}", rendered, re.DOTALL)
        assert match, header
        parts.append(match.group(0))

    base = dict(provider="p", program="x", model="m", script="/bin/true")
    group = server.SpawnLaunchSpec(**base, signal_process_group=True)
    group_worst = (server._SPAWN_READINESS_TIMEOUT_SECONDS + server._SPAWN_CLEANUP_GRACE_SECONDS
                   + server._SPAWN_KILL_REAP_SECONDS + server._SPAWN_FAILURE_CLEANUP_SECONDS)
    canonical = server.SpawnLaunchSpec(**base)
    canonical_worst = (server._SPAWN_READINESS_TIMEOUT_SECONDS + server._SPAWN_TERMINATE_GRACE_SECONDS
                       + server._SPAWN_KILL_REAP_SECONDS + server._SPAWN_FAILURE_CLEANUP_SECONDS)
    harness = (_WATCH_HARNESS
               .replace("GROUP_DEADLINE", str(server._spawn_verdict_deadline_seconds(group)))
               .replace("GROUP_WORST", repr(group_worst))
               .replace("CANONICAL_WORST", repr(canonical_worst))
               .replace("CANONICAL_DEADLINE", str(server._spawn_verdict_deadline_seconds(canonical))))
    result = _REAL_RUN(["node", "-e", "\n".join(parts) + "\n" + harness],
                       capture_output=True, text=True, timeout=20, check=False)
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)

    spawned = [["▸ SPAWNED", "> QuietCurie :: tmux session ready", False]]
    timed_out = [["✕ SPAWN", "> QuietCurie :: no verdict after 140s", True]]
    # A process-group launcher's worst-case verdict lands inside its deadline,
    # where the old fixed 140s watch had already given up.
    assert out["groupWorst"]["toasts"] == spawned
    assert out["quick"]["fetches"] == 3
    assert out["slow"]["fetches"] == 9
    # Responses arrive at 2.1, 4.2 and 7.8 seconds, then netTick after 300 ms.
    assert out["busy"]["fetches"] == 3
    assert out["busy"]["elapsed"] == 8100
    assert out["wslWarning"]["toasts"] == [[
        "▸ SPAWNED · WSL NOT KEPT",
        "> QuietCurie :: tmux session ready · powershell timed out · keep an Ubuntu window open", True,
    ]]
    assert out["groupWithoutDeadline"]["toasts"] == timed_out
    # New server budgets include the final shared cleanup; legacy replies keep 140s.
    assert out["canonicalWorst"]["toasts"] == spawned
    assert out["canonicalLate"]["toasts"] == [["✕ SPAWN", "> QuietCurie :: no verdict after 170s", True]]
    assert 170000 <= out["canonicalLate"]["elapsed"] < 172100
    for key in ("legacyLate", "defaultArgument"):
        assert out[key]["toasts"] == timed_out, key
        assert 140000 <= out[key]["elapsed"] < 142100, key
    limits = out["limits"]
    assert limits["group"] == server._spawn_verdict_deadline_seconds(group) * 1000
    for key in ("string", "boolean", "negative", "nan", "infinite", "shorter", "none"):
        assert limits[key] == 140000, key
    assert limits["huge"] == 3600000


def test_async_spawn_failure_toast_uses_the_public_failure_text():
    if shutil.which("node") is None:
        pytest.skip("node is required to run the dashboard watcher")
    text = (pathlib.Path(server.__file__).parent / "index.html").read_text(encoding="utf-8")
    match = re.search(r"\nasync function watchSpawnLaunch\(.*?\n\}", text, re.DOTALL)
    assert match
    harness = r"""
let now=0;
Date.now=()=>now;
globalThis.setTimeout=(fn)=>{now+=1;Promise.resolve().then(fn);return 0;};
let toastValue=null;
const toast=(title,message,error)=>{toastValue={title,message,error};};
const clearSpawnTaskDraft=()=>{};
const netTick=()=>{};
globalThis.fetch=async()=>({json:async()=>({
  ok:true,state:'failed',error:'spawn launcher exited with status 1',
  failure:{text:'The current ORRERY hooks need review. Open Codex /hooks.'},
})});
(async()=>{
  await watchSpawnLaunch('FixtureAgent','/fixture',1);
  process.stdout.write(JSON.stringify(toastValue));
})().catch(error=>{console.error(error);process.exit(1);});
"""
    result = _REAL_RUN(["node", "-e", match.group(0) + "\n" + harness],
                       capture_output=True, text=True, timeout=10, check=False)
    assert result.returncode == 0, result.stderr
    toast = json.loads(result.stdout)
    assert toast["title"] == "✕ SPAWN FAILED"
    assert "hooks need review" in toast["message"]
    assert "spawn launcher exited" not in toast["message"]


def test_new_agent_surfaces_wsl_hold_failure_with_the_launch():
    if shutil.which("node") is None:
        pytest.skip("node is required to run the NEW AGENT handler")
    text = (pathlib.Path(server.__file__).parent / "index.html").read_text()
    submit = re.search(r"\nasync function submitSpawn\(\)\{.*?\n\}", text, re.DOTALL).group(0)
    harness = r"""
let spmBusy=false,spmReady=true,spmSelectedName='',spmDraftDir='',spmDraftRestored=false;
let spmProviders=[],reply,notice,watch;
const SPM=()=>({classList:{add(){},remove(){}},value:'fixture task'});
const buildSpawnPayload=()=>({task:'fixture task',dir:'/fixture',provider:'fixture',model:'fixture'});
const spawnBrowserBlocked=()=>false, dashboardDemo=false;
const spawnProviderRequirementsMissing=()=>null, saveSpawnTaskDraft=()=>true;
const setSpawnStat=()=>{}, updateSpawnButton=()=>{}, closeSpawnModal=()=>{}, clearSpawnTaskDraft=()=>{};
const spawnWatchLimitMs=()=>140000;
const watchSpawnLaunch=(...args)=>{watch=args;};
const toast=(...args)=>{notice=args;};
globalThis.fetch=async()=>({json:async()=>reply});
globalThis.setTimeout=()=>0;
(async()=>{
  const out=[];
  for(const pending of [true,false]){
    notice=watch=null;
    reply={ok:true,pending,child_name:'FixtureAgent',worktree_notice:'Managed settings require a worktree',wsl_hold:{
      ok:false,state:'timeout',error:'PowerShell timed out',hint:'keep an Ubuntu window open'
    }};
    await submitSpawn();
    out.push({notice,watch});
  }
  process.stdout.write(JSON.stringify(out));
})().catch(error=>{console.error(error);process.exit(1);});
"""
    result = _REAL_RUN(["node", "-e", submit + "\n" + harness], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    pending, immediate = json.loads(result.stdout)
    for outcome in (pending, immediate):
        title, message, warning, duration = outcome["notice"]
        assert "WSL NOT KEPT" in title
        assert "PowerShell timed out" in message and "keep an Ubuntu window open" in message
        assert "Managed settings require a worktree" in message
        assert warning and duration >= 10000
    assert pending["watch"][3].endswith("keep an Ubuntu window open")
    assert pending["watch"][4] == " · Managed settings require a worktree"


def test_invalid_override_remains_a_visible_provider_in_the_api(monkeypatch, isolated_codex_catalog):
    monkeypatch.setattr(server, "_spawn_browser_catalog", lambda: {})
    monkeypatch.setenv("AGENTSTACK_CLAUDE_MODELS", "invalid")
    monkeypatch.setattr(server.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": "Sunny\n\036Curie\n"})())
    monkeypatch.setattr(server, "_spawn_scientist_statuses", lambda *a: {})
    data = server.spawn_names_payload()
    providers = {p["id"]: p for p in data["providers"]}
    assert providers["claude"]["models"] == data["models"] == []
    assert providers["claude"]["default_model"] == data["default_model"] == ""
    assert providers["claude"]["model_source"] == "override"
    assert providers["claude"]["model_error"] == "AGENTSTACK_CLAUDE_MODELS contains invalid model IDs"
    assert providers["codex"]["default_model"] == server._CODEX_DEFAULT_MODEL


def test_formal_fable_id_reaches_launcher_unchanged(monkeypatch):
    monkeypatch.setattr(server, "spawn_with_launch_spec", lambda payload, spec: {"model": spec.model})
    assert server.do_spawn({"parent": "Parent", "task": "work", "model": "claude-fable-5"}) == {"model": "claude-fable-5"}


def test_uncached_claude_ids_cannot_be_assigned_to_gemini_without_override(monkeypatch):
    from dashboard import gemini_provider_runtime as gemini
    monkeypatch.delenv("AGENTSTACK_CLAUDE_MODELS", raising=False)
    monkeypatch.setenv("AGENTSTACK_GEMINI_MODELS", "claude-uncached-99")
    models, error = gemini._gemini_models(server)
    assert models == []
    assert "collides with provider claude" in error


@pytest.mark.parametrize("model", ["gpt-6-sol", "gpt-6-luna", "gpt-future"])
def test_codex_api_and_launcher_policy_agree(monkeypatch, tmp_path, model):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    captured = []
    monkeypatch.setattr(server, "spawn_with_launch_spec", lambda payload, spec: captured.append(spec) or {"ok": True})
    payload = {"standalone": True, "task": "work", "provider": "codex", "model": model}
    assert server.do_spawn(payload)["ok"]
    assert captured[-1].model == model
    assert captured[-1].effort == server.codex_models.resolve_effort(model)
    assert captured[-1].effort_arg == bool(captured[-1].effort)
    if model == "gpt-6-luna":
        assert server.do_spawn({**payload, "effort": "ultra"})["ok"]
        assert captured[-1].effort == "ultra"


def test_codex_api_default_excluded_by_allowlist_never_selects_first(monkeypatch):
    monkeypatch.setenv("AGENTSTACK_CODEX_MODELS", "gpt-6-luna,gpt-5.6-sol")
    monkeypatch.setattr(server, "spawn_with_launch_spec", lambda *a: pytest.fail("disallowed default must not launch"))
    result = server.do_spawn({"standalone": True, "task": "work", "provider": "codex"})
    assert not result["ok"] and "gpt-6.1-sol" in result["error"]


@pytest.fixture(autouse=True)
def isolate_codex_discovery_cache(monkeypatch, tmp_path):
    monkeypatch.setattr(server.codex_models, "cli_version", lambda: (0, 159, 1))
    monkeypatch.setattr(server.codex_models, "resolve_launcher", lambda: server.codex_models.LauncherPolicy(version=(0, 159, 1)))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "isolated-codex-cache"))
    monkeypatch.delenv("AGENTSTACK_CODEX_MODELS", raising=False)


@pytest.mark.parametrize("version, expected", [((0, 158, 0), "gpt-6-sol"), ((0, 159, 1), "gpt-6.1-sol")])
@pytest.mark.parametrize("requested", [None, "sol"])
def test_api_omission_and_sol_use_the_same_cli_default(monkeypatch, version, expected, requested):
    monkeypatch.setattr(server.codex_models, "cli_version", lambda: version)
    monkeypatch.setattr(server.codex_models, "resolve_launcher", lambda: server.codex_models.LauncherPolicy(version=version))
    monkeypatch.setattr(server, "spawn_with_launch_spec", lambda payload, spec: {"ok": True, "model": spec.model})
    payload = {"standalone": True, "task": "work", "provider": "codex"}
    if requested is not None:
        payload["model"] = requested
    assert server.do_spawn(payload) == {"ok": True, "model": expected}


def _stale_new_opus_catalog(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "_spawn_browser_catalog", lambda: {})
    profile = tmp_path / "stale-claude"
    path = profile / "cache/model-catalog/cache.json"
    path.parent.mkdir(parents=True)
    now = int(time.time() * 1000)
    path.write_text(json.dumps({"version": 2, "fetchedAt": now - 7_200_000, "staleAt": now - 3_600_000, "catalog": {
        "surface": "cc", "config": {"models": [{"id": "claude-opus-6", "section": "main", "short_name": "Opus"}]}}}))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(profile))
    launcher_default = _launcher_default({"CLAUDE_CONFIG_DIR": str(profile)})
    monkeypatch.setattr(server.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": "Sunny\n\036Curie\n"})())
    monkeypatch.setattr(server, "_spawn_scientist_statuses", lambda *a: {})
    monkeypatch.setattr(server, "spawn_with_launch_spec", lambda payload, spec: {"model": spec.model})
    return launcher_default


def test_stale_catalog_keeps_picker_default_and_launcher_in_step(monkeypatch, tmp_path):
    """A stale catalog adds no candidates, but what the aliases launch is listed."""
    launcher_default = _stale_new_opus_catalog(tmp_path, monkeypatch)
    monkeypatch.delenv("AGENTSTACK_CLAUDE_MODELS", raising=False)
    claude = next(p for p in server.spawn_names_payload()["providers"] if p["id"] == "claude")
    assert "claude-opus-6" in claude["models"]
    assert claude["default_model"] == "claude-opus-6"
    assert server.do_spawn({"parent": "Parent", "task": "work"}) == {"model": "claude-opus-6"}
    assert launcher_default == "claude-opus-6"


@pytest.mark.parametrize("override,default", [
    ("claude-opus-5-5,claude-sonnet-5-5", ""),
    ("claude-opus-6,claude-sonnet-5-5", "claude-opus-6"),
])
def test_an_explicit_allow_list_is_not_widened_by_the_aliases(monkeypatch, tmp_path, override, default):
    _stale_new_opus_catalog(tmp_path, monkeypatch)
    monkeypatch.setenv("AGENTSTACK_CLAUDE_MODELS", override)
    claude = next(p for p in server.spawn_names_payload()["providers"] if p["id"] == "claude")
    assert claude["models"] == override.split(",")
    assert claude["default_model"] == default


def test_ui_api_and_launcher_check_the_same_child_claude(monkeypatch, tmp_path):
    """The dashboard's PATH has a new claude, the child's login shell an old
    one, and there is no ~/.local/bin/claude: the omitted model must be one
    the child's claude can run, the same in the picker, the API and the CLI."""
    import os
    from dashboard import claude_models

    def native(directory, version):
        path = tmp_path / directory / "claude" / "versions" / version
        path.parent.mkdir(parents=True)
        path.write_text("#!/bin/sh\nexit 99\n")
        path.chmod(0o755)
        return path

    old, new = native("child", "2.0.0"), native("service", "9.0.0")
    (tmp_path / "service-bin").mkdir()
    (tmp_path / "service-bin/claude").symlink_to(new)
    login_shell = tmp_path / "login-shell"
    login_shell.write_text(f"#!/bin/sh\n# what the child's login profile puts first on PATH\necho {old}\n")
    login_shell.chmod(0o755)
    profile = tmp_path / "claude"
    path = profile / "cache/model-catalog/cache.json"
    path.parent.mkdir(parents=True)
    now = int(time.time() * 1000)
    path.write_text(json.dumps({"version": 2, "fetchedAt": now - 1000, "staleAt": now + 3_600_000, "catalog": {
        "surface": "cc", "config": {"models": [
            {"id": "claude-opus-6", "section": "main", "short_name": "Opus", "min_claude_code_version": "8.0.0"}]}}}))
    env = {"CLAUDE_CONFIG_DIR": str(profile), "HOME": str(tmp_path / "home"),
           "AGENTSTACK_CHILD_SHELL": str(login_shell),
           "PATH": f"{tmp_path / 'service-bin'}:/usr/bin:/bin"}
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    hooks = pathlib.Path(__file__).resolve().parent.parent / "hooks"
    monkeypatch.setattr(server, "HOOKS_DIR", str(hooks))

    # Before the dashboard has asked the child's shell, it can only guess from its own PATH.
    assert claude_models.child_cli_path() == str(tmp_path / "service-bin/claude")
    cli_default = _launcher_default({**env, "CHILD_SHELL": str(login_shell), "HOOKS_DIR": str(hooks)})
    assert cli_default == "claude-opus-5-5"

    monkeypatch.setattr(server, "spawn_with_launch_spec", lambda payload, spec: {"model": spec.model})
    assert server.do_spawn({"parent": "Parent", "task": "work"}) == {"model": cli_default}
    assert claude_models.child_cli_path() == str(old)
    names = server.subprocess.run
    monkeypatch.setattr(server.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": "Sunny\n\036Curie\n"})())
    monkeypatch.setattr(server, "_spawn_scientist_statuses", lambda *a: {})
    monkeypatch.setattr(server, "_spawn_browser_catalog", lambda: {})
    claude = next(p for p in server.spawn_names_payload()["providers"] if p["id"] == "claude")
    assert claude["default_model"] == cli_default
    monkeypatch.setattr(server.subprocess, "run", names)
    # A dry run starts no process and uses what was found.
    preview = server.do_spawn({"parent": "Parent", "task": "work", "dry_run": True})
    assert preview["model"] == cli_default, preview


@pytest.mark.parametrize("failure", ["timeout", "oserror"])
def test_a_failed_child_claude_check_stops_before_registration(monkeypatch, tmp_path, failure):
    """An old answer (9.0.0) must not decide the model when the re-check fails."""
    from dashboard import claude_models
    monkeypatch.setattr(claude_models, "_bound_child_path", "/old/claude/versions/9.0.0")
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "claude-child-bin.sh").write_text("#!/bin/bash\n")

    def broken(*args, **kwargs):
        if failure == "timeout":
            raise subprocess.TimeoutExpired(args[0], 10)
        raise OSError("no shell")

    monkeypatch.setattr(claude_models.subprocess, "run", broken)
    monkeypatch.setattr(server, "HOOKS_DIR", str(hooks))
    monkeypatch.setattr(server, "spawn_with_launch_spec", lambda *a: pytest.fail("registered without a checked binary"))
    result = server.do_spawn({"parent": "Parent", "task": "work"})
    assert result["ok"] is False
    assert "could not find the claude a child would run" in result["error"]
    assert claude_models._bound_child_path is None  # The old answer is not reused later.


def test_an_explicit_model_or_a_dry_run_does_not_need_the_check(monkeypatch, tmp_path):
    from dashboard import claude_models
    monkeypatch.setattr(claude_models.subprocess, "run", lambda *a, **k: pytest.fail("started a process"))
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "claude-child-bin.sh").write_text("#!/bin/bash\n")
    monkeypatch.setattr(server, "HOOKS_DIR", str(hooks))
    monkeypatch.setattr(server, "spawn_with_launch_spec", lambda payload, spec: {"model": spec.model})
    assert server.do_spawn({"parent": "Parent", "task": "work", "model": "claude-sonnet-5-5"}) == {"model": "claude-sonnet-5-5"}
    assert server.do_spawn({"parent": "Parent", "task": "work", "dry_run": True}) == {"model": "claude-opus-5-5"}


def test_hooks_without_the_script_count_as_unknown_on_both_sides(monkeypatch, tmp_path):
    from dashboard import claude_models
    monkeypatch.setattr(claude_models, "_bound_child_path", "/old/claude/versions/9.0.0")
    monkeypatch.setattr(server, "HOOKS_DIR", str(tmp_path / "old-hooks"))
    monkeypatch.setattr(server, "spawn_with_launch_spec", lambda payload, spec: {"model": spec.model})
    assert server.do_spawn({"parent": "Parent", "task": "work"}) == {"model": "claude-opus-5-5"}
    assert claude_models._bound_child_path == ""


def test_nvm_node_failure_precedes_registration_cleanup_in_spawn_error(monkeypatch, tmp_path):
    script = '''#!/bin/bash
echo $$ > "$TEST_MARK.pid"
echo "note: skipping codex /synthetic/nvm/bin/codex: '/synthetic/nvm/bin/codex --version' exited with status 127: env: node: No such file or directory" >&2
echo "Error: no usable Codex CLI found" >&2
exit 1
'''
    launcher, runtime = _prepare_real_spawn(monkeypatch, tmp_path, script=script)
    monkeypatch.setattr(server, "_SPAWN_READINESS_TIMEOUT_SECONDS", 20)
    result = server.spawn_with_launch_spec(
        {"standalone": True, "name": "QuietCurie", "task": "work", "dir": str(tmp_path)},
        _cleanup_spec(launcher, tmp_path, cleanup_seconds=0))
    assert not result["ok"]
    assert result["error"].startswith("note: skipping codex /synthetic/nvm/bin/codex:")
    assert result["error"].index("node: No such file") < result["error"].index("child registration")
    assert "no permission to delete" in result["error"]


def test_first_launcher_reason_is_retained_before_later_cleanup_reason(tmp_path):
    log = tmp_path / "spawn.log"
    log.write_text("[spawn_child] reason: original failure\n[spawn_child] reason: cleanup failure\n")
    _, reason = server._spawn_log_tail_and_reason(log)
    assert reason == "original failure"


def test_readiness_reason_outranks_an_earlier_rejected_candidate(tmp_path):
    log = tmp_path / "spawn.log"
    log.write_text("note: skipping codex /synthetic/obsolete: rejected\n"
                   "[spawn_child] reason: selected CLI needs setup\n")
    assert server._spawn_log_tail_and_reason(log)[1] == "selected CLI needs setup"


def test_replaced_codex_candidate_does_not_hide_the_actual_launch_error(tmp_path):
    log = tmp_path / "spawn.log"
    log.write_text("note: skipping codex /synthetic/obsolete: missing node\n"
                   "Error: could not prepare the Codex MCP profile\n"
                   "Error: cleanup failed\n")
    assert server._spawn_log_tail_and_reason(log)[1] == (
        "Error: could not prepare the Codex MCP profile")


def test_all_codex_candidates_failed_keeps_node_detail_before_cleanup(tmp_path):
    log = tmp_path / "spawn.log"
    log.write_text("note: skipping codex /synthetic/obsolete: missing node\n"
                   "Error: no usable Codex CLI found\n"
                   "Error: cleanup failed\n")
    assert server._spawn_log_tail_and_reason(log)[1] == (
        "note: skipping codex /synthetic/obsolete: missing node; "
        "Error: no usable Codex CLI found")


def test_discarded_codex_note_alone_is_not_a_launch_failure_reason(tmp_path):
    log = tmp_path / "spawn.log"
    log.write_text("note: skipping codex /synthetic/obsolete: missing node\n")
    assert server._spawn_log_tail_and_reason(log)[1] == ""


@pytest.mark.parametrize("returncode", [0, 1])
@pytest.mark.parametrize("old_line", [
    "[spawn_child] reason: obsolete setup failure\n",
    "note: skipping codex /synthetic/windows: obsolete Windows install\n",
])
def test_spawn_failure_reads_only_the_current_append_interval(monkeypatch, tmp_path, returncode, old_line):
    script = ('#!/bin/bash\necho $$ > "$TEST_MARK.pid"\n'
              'echo "Error: current launch failure" >&2\n'
              f"exit {returncode}\n")
    launcher, _ = _prepare_real_spawn(monkeypatch, tmp_path, script=script)
    log = tmp_path / "logs/spawn.log"
    log.parent.mkdir()
    log.write_text("過去の起動\n" + old_line)
    result = server.spawn_with_launch_spec(
        {"standalone": True, "name": "QuietCurie", "task": "work", "dir": str(tmp_path)},
        _cleanup_spec(launcher, tmp_path, cleanup_seconds=0))
    assert not result["ok"]
    assert result["error"].startswith("Error: current launch failure")
    assert "obsolete" not in result["error"] + result["detail"]
    assert "過去の起動" not in result["detail"]
    assert old_line in log.read_text()  # The shared historical log is retained.


def test_all_failed_candidates_keep_windows_and_node_notes_in_order(tmp_path):
    log = tmp_path / "spawn.log"
    notes = ["note: skipping codex /mnt/c/npm/codex: Windows shim",
             "note: skipping codex /synthetic/nvm/bin/codex: env: node: No such file or directory"]
    log.write_text("\n".join([*notes, "Error: no usable Codex CLI found"]))
    assert server._spawn_log_tail_and_reason(log)[1] == "; ".join(
        [*notes, "Error: no usable Codex CLI found"])


def test_overlapping_launches_report_only_their_own_details(monkeypatch, tmp_path):
    launcher, _ = _prepare_real_spawn(monkeypatch, tmp_path)
    spec = _cleanup_spec(launcher, tmp_path, cleanup_seconds=0)
    first_waiting, second_finished = threading.Event(), threading.Event()
    results = {}

    def mcp(method, args, **kwargs):
        data = dict(id=73, name=args["name"], registration_token="fixture-token") if method == "register_agent" else {}
        return {"ok": True, "data": data}

    def popen(argv, *, stdout, **kwargs):
        name = argv[2]

        class Process:
            def wait(self, timeout):
                if name == "QuietCurie":
                    first_waiting.set()
                    assert second_finished.wait(10)
                stdout.write(f"Error: diagnostic for {name}\n".encode())
                return 1

        return Process()

    def launch(name):
        results[name] = server.spawn_with_launch_spec(
            {"standalone": True, "name": name, "task": "work", "dir": str(tmp_path)}, spec)

    monkeypatch.setattr(server, "_mcp_call", mcp)
    monkeypatch.setattr(server.subprocess, "Popen", popen)
    worker = threading.Thread(target=launch, args=("QuietCurie",))
    worker.start()
    try:
        assert first_waiting.wait(10)
        launch("CleverNewton")
    finally:
        second_finished.set()
        worker.join(10)
    assert not worker.is_alive()
    for name, other in (("QuietCurie", "CleverNewton"), ("CleverNewton", "QuietCurie")):
        result = results[name]
        assert result["error"].startswith(f"Error: diagnostic for {name}")
        assert f"diagnostic for {name}" in result["detail"]
        assert other not in result["detail"]
    history = (tmp_path / "logs/spawn.log").read_text()
    assert all(f"diagnostic for {name}" in history for name in results)


def test_all_failed_candidates_report_omitted_count_within_limit(tmp_path):
    log = tmp_path / "spawn.log"
    notes = [f"note: skipping codex /synthetic/{index}: " + "x" * 130 for index in range(8)]
    log.write_text("\n".join([*notes, "Error: no usable Codex CLI found"]))
    reason = server._spawn_log_tail_and_reason(log)[1]
    assert reason == ("; ".join(notes[:2]) + "; (+6 more skipped candidates); "
                      "Error: no usable Codex CLI found")
    assert len(reason) <= 500


def test_a_single_oversized_candidate_still_leaves_room_for_omitted_count(tmp_path):
    log = tmp_path / "spawn.log"
    log.write_text("note: skipping codex /" + "x" * 600 +
                   "\nnote: skipping codex /second: missing node\nError: no usable Codex CLI found")
    reason = server._spawn_log_tail_and_reason(log)[1]
    assert reason.startswith("note: skipping codex /")
    assert reason.endswith("…; (+1 more skipped candidates); Error: no usable Codex CLI found")
    assert len(reason) == 500


def test_single_oversized_candidate_keeps_final_resolution_error(tmp_path):
    log = tmp_path / "spawn.log"
    log.write_text("note: skipping codex /" + "x" * 600 +
                   "\nError: no usable Codex CLI found")
    reason = server._spawn_log_tail_and_reason(log)[1]
    assert reason.startswith("note: skipping codex /")
    assert reason.endswith("…; Error: no usable Codex CLI found")
    assert "more skipped" not in reason
    assert len(reason) == 500


def test_long_error_remains_whole_when_candidate_count_exceeds_budget(tmp_path):
    log = tmp_path / "spawn.log"
    error = "Error: no usable Codex CLI found " + "E" * 438
    assert len(error) == 471
    log.write_text("note: skipping codex /first: " + "x" * 600 +
                   "\nnote: skipping codex /second: missing node\n" + error)
    assert server._spawn_log_tail_and_reason(log)[1] == error
