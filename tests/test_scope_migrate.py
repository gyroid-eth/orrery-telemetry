"""Targeted tests for scope migration preflight fixes and security invariants."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from bin.lib import scope_migrate
from bin.lib import scope_migrate_checks as checks


ROOT = Path(__file__).resolve().parents[1]


def _make_executable(path: Path, body: str = "#!/bin/sh\nexit 0\n", mode: int = 0o755) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(mode)
    return path


def _make_proxy_dir(home: Path) -> Path:
    bridge_dir = home / "integrations/codex_app"
    for rel in ("plugin/scripts", "src", "schemas"):
        (bridge_dir / rel).mkdir(parents=True, mode=0o755, exist_ok=True)
    _make_executable(bridge_dir / "plugin/scripts/run-mcp.sh", mode=0o755)
    return bridge_dir


def test_homebrew_0775_directory_with_symlinked_tmux_passes_checks(tmp_path):
    brew = tmp_path / "opt/homebrew"
    brew_bin = brew / "bin"
    cellar_bin = brew / "Cellar/tmux/3.5a/bin"
    for folder in (brew, brew_bin, brew / "Cellar", brew / "Cellar/tmux",
                   brew / "Cellar/tmux/3.5a", cellar_bin):
        folder.mkdir(parents=True, exist_ok=True)
        folder.chmod(0o775)
    real_tmux = _make_executable(cellar_bin / "tmux", mode=0o555)
    link_tmux = brew_bin / "tmux"
    link_tmux.symlink_to(Path("../Cellar/tmux/3.5a/bin/tmux"))

    resolved = checks.resolve_tool("tmux", state={}, search_dirs=[str(brew_bin)])
    assert resolved == str(real_tmux.resolve())

    report = checks.tool_report("tmux", state={"resolved_tools": {"tmux": str(real_tmux.resolve())}})
    assert report["ok"] is True and report["path"] == str(real_tmux.resolve())

    # Legacy state without tmux entry probes verified Homebrew binary.
    fallback_report = checks.tool_report("tmux", state={}, search_dirs=[str(brew_bin)])
    assert fallback_report["ok"] is True and fallback_report["path"] == str(real_tmux.resolve())


def test_tool_checks_still_fail_closed_on_world_writable_dir_or_writable_binary(tmp_path):
    world_dir = tmp_path / "world"
    world_dir.mkdir()
    world_dir.chmod(0o777)
    tmux_in_world = _make_executable(world_dir / "tmux", mode=0o755)
    assert checks.resolve_tool("tmux", search_dirs=[str(world_dir)]) is None
    assert checks.tool_report("tmux", state={"resolved_tools": {"tmux": str(tmux_in_world)}})["ok"] is False

    safe_dir = tmp_path / "safe"
    safe_dir.mkdir(mode=0o700)
    safe_tmux = _make_executable(safe_dir / "real-tmux", mode=0o755)
    untrusted_link = world_dir / "tmux-link"
    untrusted_link.symlink_to(safe_tmux)
    assert checks.tool_report("tmux", state={"resolved_tools": {"tmux": str(untrusted_link)}})["ok"] is False

    # Group-writable executable binary itself remains rejected.
    writable_bin = _make_executable(safe_dir / "tmux", mode=0o775)
    assert checks.resolve_tool("tmux", search_dirs=[str(safe_dir)]) is None
    assert checks.tool_report("tmux", state={"resolved_tools": {"tmux": str(writable_bin)}})["ok"] is False


def test_install_sh_resolved_tool_accepts_homebrew_0775_and_rejects_world_writable(tmp_path):
    installer = (ROOT / "scripts/install.sh").read_text(encoding="utf-8")
    snippet = installer.split("def _resolved_tool(name):", 1)[1].split("\nmanifest[\"resolved_tools\"]", 1)[0]
    code = "import os, pathlib, sys\ndef _resolved_tool(name):" + snippet + "\nprint(_resolved_tool('tmux') or '')\n"

    brew_bin = tmp_path / "brew/bin"
    cellar_bin = tmp_path / "brew/Cellar/tmux/1/bin"
    for folder in (tmp_path / "brew", brew_bin, tmp_path / "brew/Cellar",
                   tmp_path / "brew/Cellar/tmux", tmp_path / "brew/Cellar/tmux/1", cellar_bin):
        folder.mkdir(parents=True, exist_ok=True)
        folder.chmod(0o775)
    real_tmux = _make_executable(cellar_bin / "tmux", mode=0o555)
    (brew_bin / "tmux").symlink_to(Path("../Cellar/tmux/1/bin/tmux"))

    ok_run = subprocess.run(
        [sys.executable, "-c", code],
        env={"PATH": str(brew_bin)},
        capture_output=True, text=True, timeout=10,
    )
    assert ok_run.returncode == 0
    assert ok_run.stdout.strip() == str(brew_bin / "tmux")

    world_bin = tmp_path / "world-bin"
    world_bin.mkdir()
    world_bin.chmod(0o777)
    (world_bin / "tmux").symlink_to(real_tmux)
    bad_run = subprocess.run(
        [sys.executable, "-c", code],
        env={"PATH": str(world_bin)},
        capture_output=True, text=True, timeout=10,
    )
    assert bad_run.returncode == 0
    assert bad_run.stdout.strip() == ""


def _installer_tool_resolver_code():
    installer = (ROOT / "scripts/install.sh").read_text(encoding="utf-8")
    snippet = installer.split("def _resolved_tool(name):", 1)[1].split("\nmanifest[\"resolved_tools\"]", 1)[0]
    return "import os, pathlib, sys\ndef _resolved_tool(name):" + snippet + "\nprint(_resolved_tool('tmux') or '')\n"


def test_homebrew_tmux_upgrade_keeps_recorded_installer_tool_path_valid(tmp_path, monkeypatch):
    brew = tmp_path / "brew"
    brew_bin = brew / "bin"
    old_cellar_bin = brew / "Cellar/tmux/3.8/bin"
    for folder in (brew, brew_bin, brew / "Cellar", brew / "Cellar/tmux",
                   brew / "Cellar/tmux/3.8", old_cellar_bin):
        folder.mkdir(parents=True, exist_ok=True)
        folder.chmod(0o775)
    old_tmux = _make_executable(old_cellar_bin / "tmux", mode=0o555)
    link = brew_bin / "tmux"
    link.symlink_to(Path("../Cellar/tmux/3.8/bin/tmux"))

    done = subprocess.run(
        [sys.executable, "-c", _installer_tool_resolver_code()],
        env={"PATH": str(brew_bin)}, capture_output=True, text=True, timeout=10,
    )
    assert done.returncode == 0
    recorded = done.stdout.strip()
    assert recorded == str(link)

    # brew upgrade removes the versioned Cellar directory and retargets bin/tmux.
    shutil.rmtree(old_tmux.parents[1])
    new_cellar_bin = brew / "Cellar/tmux/3.8a/bin"
    for folder in (brew / "Cellar/tmux/3.8a", new_cellar_bin):
        folder.mkdir(parents=True, exist_ok=True)
        folder.chmod(0o775)
    new_tmux = _make_executable(new_cellar_bin / "tmux", mode=0o555)
    link.unlink()
    link.symlink_to(Path("../Cellar/tmux/3.8a/bin/tmux"))

    monkeypatch.setenv("AGENTSTACK_SCOPE_TOOL_DIRS", str(brew_bin))
    state = {"resolved_tools": {"tmux": recorded}}
    report = checks.tool_report("tmux", state=state)
    assert report["ok"] is True
    assert report["path"] == str(new_tmux.resolve())


def test_missing_recorded_tool_re_resolves_a_verified_upgraded_target(tmp_path, monkeypatch):
    brew = tmp_path / "brew"
    brew_bin = brew / "bin"
    new_cellar_bin = brew / "Cellar/tmux/3.8a/bin"
    for folder in (brew, brew_bin, brew / "Cellar", brew / "Cellar/tmux",
                   brew / "Cellar/tmux/3.8a", new_cellar_bin):
        folder.mkdir(parents=True, exist_ok=True)
        folder.chmod(0o775)
    new_tmux = _make_executable(new_cellar_bin / "tmux", mode=0o555)
    (brew_bin / "tmux").symlink_to(Path("../Cellar/tmux/3.8a/bin/tmux"))
    old_recorded = str(brew / "Cellar/tmux/3.8/bin/tmux")

    monkeypatch.setenv("AGENTSTACK_SCOPE_TOOL_DIRS", str(brew_bin))
    state = {"resolved_tools": {"tmux": old_recorded}}
    report = checks.tool_report("tmux", state=state)
    assert report["ok"] is True
    assert report["path"] == str(new_tmux.resolve())
    assert report.get("rebound_from") == old_recorded
    assert checks.recorded_tool("tmux", state=state) == str(new_tmux.resolve())
    assert checks.resolve_tool("tmux", state=state) == str(new_tmux.resolve())


def test_symlink_in_world_writable_sticky_directory_is_rejected(tmp_path, monkeypatch):
    world = tmp_path / "world"
    world.mkdir()
    world.chmod(0o1777)
    target = _make_executable(tmp_path / "target" / "tmux", mode=0o755)
    link = world / "tmux"
    link.symlink_to(target)
    monkeypatch.setattr(checks, "_allowed_temp_root",
                        lambda path, info: Path(path).resolve() == world.resolve())

    assert checks.tool_path_ok(str(link)) is False
    report = checks.tool_report("tmux", state={"resolved_tools": {"tmux": str(link)}})
    assert report["ok"] is False and report["reason"] == "RESOLVED_TOOL_UNSAFE"
    missing = str(tmp_path / "gone/bin/tmux")
    fallback = checks.tool_report(
        "tmux", state={"resolved_tools": {"tmux": missing}}, search_dirs=[str(world)])
    assert fallback["ok"] is False

    done = subprocess.run(
        [sys.executable, "-c", _installer_tool_resolver_code()],
        env={"PATH": str(world)}, capture_output=True, text=True, timeout=10,
    )
    assert done.returncode == 0
    assert done.stdout.strip() == ""


def test_missing_recorded_tool_without_replacement_reports_missing(tmp_path, monkeypatch):
    empty = tmp_path / "empty-tools"
    empty.mkdir(mode=0o700)
    monkeypatch.setenv("AGENTSTACK_SCOPE_TOOL_DIRS", str(empty))
    missing = str(tmp_path / "gone/Cellar/tmux/3.8/bin/tmux")
    report = checks.tool_report("tmux", state={"resolved_tools": {"tmux": missing}})
    assert report["ok"] is False
    assert report["reason"] == "RESOLVED_TOOL_UNSAFE"
    assert report.get("missing") is True


def test_capability_gate_cockpit_absent_vs_running_vs_explicit_false(tmp_path, monkeypatch):
    home = tmp_path / "stack"
    (home / "runtime").mkdir(parents=True, mode=0o700)
    state = {
        "installed_capabilities": {
            "instance_origin_key_v1": True,
            "dashboard_instance_resume_v1": True,
        },
        "components": {
            "dashboard": {"installed_capabilities": {"dashboard_instance_resume_v1": True}},
        },
    }
    deployment = {"installed_capabilities": {"instance_origin_key_v1": True}}

    # 1. No Cockpit installed or running (and unrelated orrery-telemetry process present): PASSES.
    uid = os.getuid()
    monkeypatch.setattr(
        checks, "_process_table",
        lambda **kw: [(os.getpid() + 10, uid, ["python3", "/opt/dev/orrery-telemetry/dashboard/server.py"])],
    )
    gate_absent = checks.capability_gate(state, deployment, home=home)
    assert gate_absent["complete"] is True, gate_absent["missing"]
    cockpit_check = next(c for c in gate_absent["checks"] if c["capability"] == "cockpit_clean_env_v1")
    assert cockpit_check["ok"] is True and cockpit_check["source"] == "not-installed"

    # 2. Older Cockpit IS running without capability record: BLOCKS.
    for argv in (
        ["/Applications/ORRERY.app/Contents/MacOS/ORRERY"],
        ["python3", "/opt/cockpit/bridge/orrery_backend.py", "--host", "127.0.0.1", "--port", "8791"],
    ):
        monkeypatch.setattr(
            checks, "_process_table",
            lambda _argv=argv, **kw: [(os.getpid() + 11, uid, _argv)],
        )
        gate_running_old = checks.capability_gate(state, deployment, home=home)
        assert gate_running_old["complete"] is False
        assert [c["capability"] for c in gate_running_old["missing"]] == ["cockpit_clean_env_v1"]

    # 3. Upgraded Cockpit running with runtime/cockpit-service.json proving capability: PASSES.
    cockpit_state = home / "runtime/cockpit-service.json"
    cockpit_state.write_text(json.dumps({
        "pid": os.getpid() + 11,
        "installed_capabilities": {"cockpit_clean_env_v1": True},
    }), encoding="utf-8")
    cockpit_state.chmod(0o600)
    gate_running_new = checks.capability_gate(state, deployment, home=home)
    assert gate_running_new["complete"] is True, gate_running_new["missing"]

    # 3b. A record that names a different backend pid cannot approve it.
    cockpit_state.write_text(json.dumps({
        "pid": os.getpid() + 12,
        "installed_capabilities": {"cockpit_clean_env_v1": True},
    }), encoding="utf-8")
    cockpit_state.chmod(0o600)
    gate_mismatch = checks.capability_gate(state, deployment, home=home)
    assert gate_mismatch["complete"] is False
    assert [c["capability"] for c in gate_mismatch["missing"]] == ["cockpit_clean_env_v1"]

    # 4. Explicit false ALWAYS blocks even when Cockpit is stopped.
    cockpit_state.unlink()
    monkeypatch.setattr(checks, "_process_table", lambda **kw: [])
    state_false = dict(state, installed_capabilities={**state["installed_capabilities"], "cockpit_clean_env_v1": False})
    gate_false = checks.capability_gate(state_false, deployment, home=home)
    assert gate_false["complete"] is False
    assert [c["capability"] for c in gate_false["missing"]] == ["cockpit_clean_env_v1"]

    # 5. Unreadable process table fails closed.
    monkeypatch.setattr(checks, "_process_table", lambda **kw: None)
    gate_unverified = checks.capability_gate(state, deployment, home=home)
    assert gate_unverified["complete"] is False
    assert "cockpit_clean_env_v1" in {c["capability"] for c in gate_unverified["missing"]}

    # 6. Historical home=None contract remains strict.
    gate_no_home = checks.capability_gate(state, deployment)
    assert "cockpit_clean_env_v1" in {c["capability"] for c in gate_no_home["missing"]}


def test_child_mcp_proxy_only_dir_validation(tmp_path):
    home = tmp_path / "stack"
    proxy_dir = _make_proxy_dir(home)
    assert scope_migrate._is_child_mcp_proxy_only_dir(proxy_dir) is True

    # Active bridge service unit fails closed.
    assert scope_migrate._is_child_mcp_proxy_only_dir(proxy_dir, bridge_units_present=True) is False

    # Unexpected bridge file (env.sh) fails closed.
    env_sh = proxy_dir / "env.sh"
    env_sh.write_text("export AGENTSTACK_MCP_URL=http://127.0.0.1:18765/mcp\n", encoding="utf-8")
    assert scope_migrate._is_child_mcp_proxy_only_dir(proxy_dir) is False
    env_sh.unlink()
    assert scope_migrate._is_child_mcp_proxy_only_dir(proxy_dir) is True

    # World-writable directory fails closed.
    proxy_dir.chmod(0o777)
    assert scope_migrate._is_child_mcp_proxy_only_dir(proxy_dir) is False
    proxy_dir.chmod(0o755)

    # Empty directory fails closed.
    empty = tmp_path / "empty/integrations/codex_app"
    empty.mkdir(parents=True, mode=0o700)
    assert scope_migrate._is_child_mcp_proxy_only_dir(empty) is False

    # Symlinked directory fails closed.
    linked_parent = tmp_path / "linked/integrations"
    linked_parent.mkdir(parents=True, mode=0o700)
    (linked_parent / "codex_app").symlink_to(proxy_dir)
    assert scope_migrate._is_child_mcp_proxy_only_dir(linked_parent / "codex_app") is False
