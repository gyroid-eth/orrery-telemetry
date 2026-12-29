"""The core installer uses the shared Codex integration library in plugin-only mode."""
from __future__ import annotations

import json
import os
from pathlib import Path
import runpy
import shutil
import signal
import subprocess
import sys
import time

import pytest


ROOT = Path(__file__).resolve().parent.parent
INSTALL = ROOT / "scripts/install.sh"
WRAPPER = ROOT / "scripts/install-codex-app-integration.sh"
PLUGIN_ID = "agentstack-codex-app@agentstack-local"


_FAKE_CODEX = r'''#!__PYTHON__
import json, os, pathlib, shutil, sys
state_path = pathlib.Path(os.environ["ORRERY_TEST_STATE"])
log_path = pathlib.Path(os.environ["ORRERY_TEST_LOG"])
state = json.loads(state_path.read_text(encoding="utf-8"))
args = sys.argv[1:]
with log_path.open("a", encoding="utf-8") as handle:
    handle.write(json.dumps(args) + "\n")
if args == ["--version"]:
    print("codex-cli 0.157.0")
elif args == ["plugin", "marketplace", "list", "--json"]:
    print(json.dumps({"marketplaces": state.get("marketplaces", [])}))
elif len(args) >= 4 and args[:3] == ["plugin", "marketplace", "add"]:
    root = pathlib.Path(args[3])
    manifest = json.loads((root / ".agents/plugins/marketplace.json").read_text(encoding="utf-8"))
    name = manifest["name"]
    state.setdefault("marketplaces", []).append({
        "name": name,
        "marketplaceSource": {"sourceType": "local", "source": str(root)},
        "root": str(root),
    })
    state_path.write_text(json.dumps(state), encoding="utf-8")
    print(json.dumps({"marketplaceName": name, "installedRoot": str(root), "alreadyAdded": False}))
elif args[:2] == ["plugin", "list"]:
    if state.get("legacy") and "-m" in args:
        raise SystemExit(2)
    if state.get("stall"):
        import time
        time.sleep(60)
    if state.get("bad_shape"):
        print('{"installed": {}}')
        raise SystemExit(0)
    installed = state.get("installed", [])
    if "-m" in args:
        installed = [p for p in installed if p["pluginId"].endswith("@" + args[3])]
    print(json.dumps({"installed": installed}))
elif len(args) >= 3 and args[:2] == ["plugin", "add"]:
    plugin_id = args[2]
    name, _, marketplace = plugin_id.partition("@")
    root = next(item["root"] for item in state["marketplaces"] if item["name"] == marketplace)
    source = pathlib.Path(root) / "plugins" / name
    built = json.loads((source / ".codex-plugin/plugin.json").read_text(encoding="utf-8"))
    version = built["version"]
    target = pathlib.Path(os.environ["CODEX_HOME"]) / "plugins/cache" / marketplace / name / version
    if target.exists():
        shutil.rmtree(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, target)
    item = {
        "pluginId": plugin_id, "name": name, "marketplaceName": marketplace,
        "version": version, "installed": True, "enabled": True,
        "installedPath": str(target),
        "source": {"source": "local", "path": str(source)},
        "marketplaceSource": {"sourceType": "local", "source": str(root)},
    }
    state["installed"] = [entry for entry in state.get("installed", [])
                          if entry.get("pluginId") != plugin_id] + [item]
    state_path.write_text(json.dumps(state), encoding="utf-8")
    print(json.dumps({
        "pluginId": plugin_id, "name": name, "marketplaceName": marketplace,
        "version": version, "installedPath": str(target), "authPolicy": "ON_INSTALL",
    }))
else:
    print("unexpected codex arguments", file=sys.stderr)
    raise SystemExit(2)
'''


@pytest.fixture
def fixture(tmp_path: Path):
    home = tmp_path / "home"
    codex_home = home / ".codex"
    codex_home.mkdir(parents=True)
    integration = home / ".agentstack/integrations/codex_app"
    for name in ("plugin", "src", "schemas"):
        shutil.copytree(ROOT / "integrations/codex_app" / name, integration / name)
    codex = tmp_path / "bin/codex"
    codex.parent.mkdir(parents=True)
    codex.write_text(_FAKE_CODEX.replace("__PYTHON__", sys.executable), encoding="utf-8")
    codex.chmod(0o755)
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"marketplaces": [], "installed": []}), encoding="utf-8")
    log = tmp_path / "codex.log"
    environment = dict(os.environ, HOME=str(home), CODEX_HOME=str(codex_home),
                       ORRERY_TEST_STATE=str(state), ORRERY_TEST_LOG=str(log))

    def run(*extra: str):
        return subprocess.run(
            [str(WRAPPER), "--plugin-only", "--install-dir", str(integration),
             "--shared-codex-home", str(codex_home), "--codex-bin", str(codex),
             "--python-bin", sys.executable, *extra],
            env=environment, capture_output=True, text=True, timeout=30, check=False,
        )

    def read_state():
        return json.loads(state.read_text(encoding="utf-8"))

    def write_state(value):
        state.write_text(json.dumps(value), encoding="utf-8")

    def calls():
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]

    return run, read_state, write_state, calls, integration, codex_home


def test_scoped_registry_and_legacy_fallback(fixture):
    run, _, write_state, calls, _, _ = fixture
    scoped = ["plugin", "list", "-m", "custom-market", "--json"]
    for legacy in (False, True):
        write_state({"legacy": legacy})
        before = len(calls())
        result = run("--dry-run", "--marketplace-name", "custom-market")
        assert result.returncode == 0, result.stderr
        listings = [c for c in calls()[before:] if c[:2] == ["plugin", "list"]]
        assert listings == [scoped] + ([["plugin", "list", "--json"]] if legacy else [])


@pytest.mark.parametrize("foreign", [False, True])
def test_legacy_listing_covers_all_registered_markets(fixture, foreign):
    run, _, write_state, calls, _, _ = fixture
    write_state({"legacy": True, "marketplaces": [{"name": "one"}, {"name": "two"}],
                 "installed": [{"pluginId": "agentstack-codex-app@two"}] if foreign else []})
    result = run("--dry-run")
    assert result.returncode == 0, result.stderr
    assert ("skipped" if foreign else "would install") in result.stdout
    assert [c for c in calls() if c[:2] == ["plugin", "list"]] == [
        ["plugin", "list", "-m", "agentstack-local", "--json"], ["plugin", "list", "--json"]]


@pytest.mark.skipif(not hasattr(os, "fork"), reason="requires POSIX process groups")
@pytest.mark.parametrize("signum", [0, signal.SIGINT, signal.SIGTERM])
def test_plugin_cli_interrupt_stops_launcher_and_grandchild(tmp_path, signum):
    import fcntl

    cli = tmp_path / "launcher.py"
    cli.write_text("""
import fcntl, os, sys, time
from pathlib import Path
root = Path(__file__).parent
marker = (root / "launcher").open("w")
fcntl.flock(marker, fcntl.LOCK_EX)
child = os.fork()
role = "launcher" if child else "grandchild"
if not child:
    marker.close()
    marker = (root / role).open("w")
    fcntl.flock(marker, fcntl.LOCK_EX)
    if int(sys.argv[2]):
        os.kill(int(sys.argv[1]), int(sys.argv[2]))
time.sleep(0.5)
(root / (role + ".late")).touch()
if child:
    os.waitpid(child, 0)
""")
    driver = """
import os, sys
from scripts.codex_plugin_ownership import run_cli
run_cli([sys.executable, sys.argv[1], str(os.getpid()), sys.argv[2]], sys.argv[3], timeout=4)
"""
    result = subprocess.run([sys.executable, "-c", driver, str(cli), str(int(signum)), str(tmp_path)],
                            cwd=ROOT, capture_output=True, timeout=6)
    assert result.returncode == -signum, result.stderr
    if signum:
        time.sleep(0.6)
    for role in ("launcher", "grandchild"):
        with (tmp_path / role).open("r+") as marker:
            fcntl.flock(marker, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert (tmp_path / (role + ".late")).exists() is (not signum)


def test_scoped_absence_does_not_replace_other_registration(fixture):
    run, _, write_state, calls, _, _ = fixture
    write_state({"marketplaces": [{"name": "other"}],
                 "installed": [{"pluginId": "agentstack-codex-app@other"}]})
    result = run()
    assert result.returncode == 0 and "skipped" in result.stdout
    assert [c for c in calls() if c[:2] == ["plugin", "list"]] == [
        ["plugin", "list", "-m", name, "--json"] for name in ("agentstack-local", "other")]
    assert not any("add" in c for c in calls())


def test_unknown_registry_shape_never_means_absent(fixture):
    run, _, write_state, calls, _, _ = fixture
    write_state({"bad_shape": True})
    result = run()
    assert result.returncode != 0 and "invalid Codex installed plugin list" in result.stderr
    assert not any("add" in c for c in calls())


@pytest.mark.parametrize("legacy", [False, True])
def test_stalled_plugin_list_warns_and_stops_before_writes(fixture, tmp_path, legacy):
    _, _, write_state, calls, integration, codex_home = fixture
    write_state({"stall": True, "legacy": legacy})
    result = subprocess.run(
        ["/bin/bash", "-c", _install_function_bash()],
        env=dict(os.environ, HOME=str(codex_home.parent), CODEX_HOME=str(codex_home),
                 PYTHON_BIN=sys.executable, SCRIPT_DIR=str(INSTALL.parent),
                 INSTALL_DIR=str(integration.parents[1]), CODEX_BIN_SETTING=str(tmp_path / "bin/codex"),
                 ORRERY_TEST_STATE=str(tmp_path / "state.json"), ORRERY_TEST_LOG=str(tmp_path / "codex.log"),
                 DRY_RUN="true" if legacy else "false"),
        capture_output=True, text=True, timeout=12, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "timed out" in result.stderr and "warning: Codex plugin was not installed" in result.stderr
    scoped = ["plugin", "list", "-m", "agentstack-local", "--json"]
    assert [c for c in calls() if c[0] == "plugin"] == [scoped] + ([["plugin", "list", "--json"]] if legacy else [])
    assert not (integration / "marketplace").exists()


def test_plugin_only_first_install_uses_the_shared_registration_path(fixture):
    run, read_state, _, calls, integration, codex_home = fixture
    result = run()
    assert result.returncode == 0, result.stderr
    assert "Codex plugin: installed (agentstack-codex-app@agentstack-local)." in result.stdout
    state = read_state()
    assert [item["pluginId"] for item in state["installed"]] == [PLUGIN_ID]
    assert state["installed"][0]["enabled"] is True
    assert Path(state["marketplaces"][0]["root"]) == (integration / "marketplace").resolve()
    selected = Path(state["installed"][0]["installedPath"])
    assert not (selected / "scripts/record-codex-session-index.py").exists()
    assert not (selected / "skills").exists()
    assert not (selected / "src").exists()
    for launcher in (
        "run-mcp.sh",
        "run-hook.sh",
        "run-reservation-guard.sh",
        "run-shell-reservation-guard.sh",
        "run-key-read-guard.sh",
    ):
        assert (selected / "scripts" / launcher).is_file()
        assert (selected / "scripts" / launcher).stat().st_mode & 0o111
    assert any(call[:3] == ["plugin", "marketplace", "add"] for call in calls())
    assert any(call[:2] == ["plugin", "add"] for call in calls())
    for forbidden in ("env.sh", "install-state.json", "runtime", "launchd"):
        assert not (integration / forbidden).exists()


def test_plugin_only_update_refreshes_the_same_plugin_without_duplicates(fixture):
    run, read_state, _, calls, integration, _ = fixture
    assert run().returncode == 0
    hook = integration / "plugin/scripts/run-hook.sh"
    hook.write_text(hook.read_text(encoding="utf-8") + "\n# refreshed\n", encoding="utf-8")
    result = run()
    assert result.returncode == 0, result.stderr
    assert "Codex plugin: refreshed (agentstack-codex-app@agentstack-local)." in result.stdout
    state = read_state()
    assert [item["pluginId"] for item in state["installed"]] == [PLUGIN_ID]
    assert sum(call[:2] == ["plugin", "add"] for call in calls()) == 2
    assert sum(call[:3] == ["plugin", "marketplace", "add"] for call in calls()) == 1
    selected = Path(state["installed"][0]["installedPath"])
    assert str(hook) in (selected / "scripts/run-hook.sh").read_text(encoding="utf-8")
    assert "# refreshed" not in (selected / "scripts/run-hook.sh").read_text(encoding="utf-8")
    assert "# refreshed" in hook.read_text(encoding="utf-8")


def test_plugin_only_leaves_existing_bridge_files_untouched(fixture):
    run, read_state, _, _, integration, _ = fixture
    env = integration / "env.sh"
    manifest = integration / "install-state.json"
    launchd = integration / "launchd/bridge.plist"
    launchd.parent.mkdir()
    env.write_text("sentinel env\n", encoding="utf-8")
    manifest.write_text("sentinel manifest\n", encoding="utf-8")
    launchd.write_text("sentinel plist\n", encoding="utf-8")
    result = run()
    assert result.returncode == 0, result.stderr
    assert env.read_text(encoding="utf-8") == "sentinel env\n"
    assert manifest.read_text(encoding="utf-8") == "sentinel manifest\n"
    assert launchd.read_text(encoding="utf-8") == "sentinel plist\n"
    assert read_state()["installed"][0]["pluginId"] == PLUGIN_ID


OTHER_PLUGIN = {"name": "another-plugin", "source": {"source": "local", "path": "./plugins/another-plugin"}}


def _add_another_plugin(marketplace: Path) -> tuple[Path, Path]:
    kept = marketplace / "plugins/another-plugin/keep.txt"
    kept.parent.mkdir(parents=True)
    kept.write_text("another plugin's data\n", encoding="utf-8")
    listing = marketplace / ".agents/plugins/marketplace.json"
    listing.parent.mkdir(parents=True, exist_ok=True)
    data = (json.loads(listing.read_text(encoding="utf-8")) if listing.exists()
            else {"name": "agentstack-local", "plugins": []})
    data["plugins"].insert(0, OTHER_PLUGIN)
    listing.write_text(json.dumps(data), encoding="utf-8")
    return kept, listing


@pytest.mark.parametrize("orrery", ["never-installed", "removed", "installed"])
def test_update_keeps_another_plugin_in_the_same_marketplace(fixture, tmp_path, orrery):
    run, read_state, write_state, _, integration, codex_home = fixture
    marketplace = integration / "marketplace"
    if orrery != "never-installed":
        assert run().returncode == 0
    kept, listing = _add_another_plugin(marketplace)
    if orrery != "installed":
        write_state({"installed": [], "marketplaces": [{
            "name": "agentstack-local", "root": str(marketplace),
            "marketplaceSource": {"sourceType": "local", "source": str(marketplace)},
        }]})
    stale = marketplace / "plugins/agentstack-codex-app/stale.txt"
    stale.parent.mkdir(parents=True, exist_ok=True)
    stale.write_text("from an older build", encoding="utf-8")

    result = subprocess.run(
        ["/bin/bash", "-c", _install_function_bash()],
        env=dict(os.environ, HOME=str(codex_home.parent), CODEX_HOME=str(codex_home),
                 PYTHON_BIN=sys.executable, SCRIPT_DIR=str(INSTALL.parent), DRY_RUN="false",
                 INSTALL_DIR=str(integration.parents[1]), CODEX_BIN_SETTING=str(tmp_path / "bin/codex"),
                 ORRERY_TEST_STATE=str(tmp_path / "state.json"), ORRERY_TEST_LOG=str(tmp_path / "codex.log")),
        capture_output=True, text=True, timeout=30, check=False,
    )

    assert result.returncode == 0 and "warning" not in result.stderr, result.stderr
    assert kept.read_text(encoding="utf-8") == "another plugin's data\n"
    plugins = json.loads(listing.read_text(encoding="utf-8"))["plugins"]
    assert plugins[0] == OTHER_PLUGIN
    assert [item["name"] for item in plugins] == ["another-plugin", "agentstack-codex-app"]
    assert not stale.exists()
    assert [item["pluginId"] for item in read_state()["installed"]] == [PLUGIN_ID]


@pytest.mark.parametrize("failure", ["write", "swap", "listing", "unreadable-listing"])
def test_a_failed_marketplace_build_leaves_the_previous_one(fixture, monkeypatch, failure):
    run, _, _, _, integration, _ = fixture
    marketplace = integration / "marketplace"
    assert run().returncode == 0
    _, listing = _add_another_plugin(marketplace)
    if failure == "unreadable-listing":
        listing.write_text("{", encoding="utf-8")

    def tree():
        return {str(path.relative_to(integration)): path.read_bytes()
                for path in integration.rglob("*") if path.is_file()}

    before = tree()
    builder = runpy.run_path(str(ROOT / "scripts/build-codex-app-marketplace.py"))
    if failure == "write":
        def fail(*_args):
            raise OSError("disk full")
        monkeypatch.setitem(builder["build"].__globals__, "write_thin_launchers", fail)
    elif failure != "unreadable-listing":
        target = "marketplace.json" if failure == "listing" else "agentstack-codex-app"
        real, armed = os.replace, [True]

        def replace(source, destination):
            if armed and str(destination).startswith(str(marketplace)) and Path(destination).name == target:
                armed.clear()
                raise OSError("disk full")
            return real(source, destination)
        monkeypatch.setattr(os, "replace", replace)

    with pytest.raises((OSError, SystemExit)):
        builder["build"](integration, marketplace, "agentstack-local")

    assert tree() == before


def test_a_linked_marketplace_listing_is_left_unchanged(fixture):
    run, _, _, _, integration, _ = fixture
    marketplace = integration / "marketplace"
    assert run().returncode == 0
    listing = marketplace / ".agents/plugins/marketplace.json"
    listing.unlink()
    listing.symlink_to(integration / "moved-away.json")
    builder = runpy.run_path(str(ROOT / "scripts/build-codex-app-marketplace.py"))

    with pytest.raises(builder["SymlinkPathError"]):
        builder["build"](integration, marketplace, "agentstack-local")

    assert listing.is_symlink()


def test_plugin_only_does_not_reenable_or_refresh_a_disabled_plugin(fixture):
    run, read_state, write_state, calls, _, _ = fixture
    assert run().returncode == 0
    state = read_state()
    state["installed"][0]["enabled"] = False
    write_state(state)
    before = len(calls())
    result = run()
    assert result.returncode == 0, result.stderr
    assert "disabled; left unchanged" in result.stdout
    new_calls = calls()[before:]
    assert not any(call[:2] == ["plugin", "add"] for call in new_calls)
    assert not any(call[:3] == ["plugin", "marketplace", "add"] for call in new_calls)
    assert read_state()["installed"][0]["enabled"] is False


def test_plugin_only_skips_a_foreign_marketplace_without_writes(fixture, tmp_path):
    run, read_state, _, calls, integration, _ = fixture
    other = tmp_path / "other-marketplace"
    other.mkdir()
    state = {
        "marketplaces": [{
            "name": "agentstack-local",
            "marketplaceSource": {"sourceType": "local", "source": str(other)},
            "root": str(other),
        }],
        "installed": [],
    }
    (tmp_path / "state.json").write_text(json.dumps(state), encoding="utf-8")
    before = len(calls())
    result = run()
    assert result.returncode == 0, result.stderr
    assert "skipped" in result.stdout
    new_calls = calls()[before:]
    assert not any(call[:3] == ["plugin", "marketplace", "add"] for call in new_calls)
    assert not any(call[:2] == ["plugin", "add"] for call in new_calls)
    assert read_state() == state
    assert not (integration / "marketplace").exists()


def test_plugin_only_dry_run_does_not_build_or_register(fixture):
    run, read_state, _, calls, integration, _ = fixture
    before = len(calls())
    result = run("--dry-run")
    assert result.returncode == 0, result.stderr
    assert "DRY-RUN would install Codex plugin agentstack-codex-app@agentstack-local." in result.stdout
    new_calls = calls()[before:]
    assert not any(call[:3] == ["plugin", "marketplace", "add"] for call in new_calls)
    assert not any(call[:2] == ["plugin", "add"] for call in new_calls)
    assert not (integration / "marketplace").exists()
    assert read_state()["installed"] == []


def test_plugin_only_rejects_incomplete_payload(fixture):
    run, _, _, _, integration, _ = fixture
    shutil.rmtree(integration / "plugin")
    result = run()
    assert result.returncode != 0
    assert "installed plugin manifest is missing" in result.stderr


def test_plugin_only_does_not_replace_through_a_symlinked_marketplace(fixture, tmp_path):
    run, read_state, _, calls, integration, _ = fixture
    outside = tmp_path / "outside"
    outside.mkdir()
    keep = outside / "keep.txt"
    keep.write_text("keep\n", encoding="utf-8")
    (integration / "marketplace").symlink_to(outside, target_is_directory=True)
    before = len(calls())
    result = run()
    assert result.returncode == 0, result.stderr
    assert "symlink" in result.stderr
    assert keep.read_text(encoding="utf-8") == "keep\n"
    new_calls = calls()[before:]
    assert not any(call[:2] == ["plugin", "add"] for call in new_calls)
    assert not any(call[:3] == ["plugin", "marketplace", "add"] for call in new_calls)
    assert read_state()["installed"] == []


def _install_function_bash() -> str:
    source = INSTALL.read_text(encoding="utf-8")
    start = source.index("install_codex_plugin() {")
    function = source[start:source.index("\n}\n", start) + 3]
    return (
        "set -euo pipefail\n"
        "say(){ printf '%s\\n' \"$*\"; }\n"
        "warn(){ printf 'warning: %s\\n' \"$*\" >&2; }\n"
        + function
        + "\nTIER=tier1\nDRY_RUN=\"$DRY_RUN\"\nPYTHON_BIN=\"$PYTHON_BIN\"\n"
        + "SCRIPT_DIR=\"$SCRIPT_DIR\"\nINSTALL_DIR=\"$INSTALL_DIR\"\n"
        + "CODEX_CONTEXT_AVAILABLE=1\nCODEX_BIN_SETTING=\"$CODEX_BIN_SETTING\"\n"
        + "CODEX_HOME=\"$CODEX_HOME\"\nPROJECT_KEY=/project\n"
        + "install_codex_plugin\n"
    )


def test_install_function_calls_the_shared_library_with_bridge_marketplace(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    fake = scripts / "install-codex-app-integration.sh"
    fake.write_text(
        "#!/usr/bin/env bash\n"
        "printf '%s\\n' \"$*\" > \"$ARGS_OUT\"\n"
        "printf '%s\\n' 'Codex plugin: installed (fake).'\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    codex = tmp_path / "codex"
    codex.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    codex.chmod(0o755)
    install = tmp_path / "install"
    integration = install / "integrations/codex_app"
    integration.mkdir(parents=True)
    (integration / "install-state.json").write_text(
        json.dumps({"plugin": {"marketplace_name": "custom-market"}}), encoding="utf-8")
    args_out = tmp_path / "args.txt"
    result = subprocess.run(
        ["/bin/bash", "-c", _install_function_bash()],
        env=dict(os.environ, PYTHON_BIN=sys.executable, SCRIPT_DIR=str(scripts),
                 INSTALL_DIR=str(install), CODEX_BIN_SETTING=str(codex),
                 CODEX_HOME=str(codex_home), ARGS_OUT=str(args_out), DRY_RUN="true"),
        capture_output=True, text=True, timeout=15, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "Codex plugin: installed (fake)." in result.stdout
    assert args_out.read_text(encoding="utf-8").split() == [
        "--plugin-only", "--install-dir", str(integration),
        "--marketplace-name", "custom-market", "--shared-codex-home", str(codex_home),
        "--codex-bin", str(codex), "--python-bin", sys.executable, "--dry-run",
    ]


def test_install_function_warns_but_does_not_stop_the_install(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    fake = scripts / "install-codex-app-integration.sh"
    fake.write_text(
        "#!/usr/bin/env bash\n"
        "printf '%s\\n' 'Codex plugin: failed (registry).'\n"
        "exit 1\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    codex = tmp_path / "codex"
    codex.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    codex.chmod(0o755)
    result = subprocess.run(
        ["/bin/bash", "-c", _install_function_bash()],
        env=dict(os.environ, PYTHON_BIN=sys.executable, SCRIPT_DIR=str(scripts),
                 INSTALL_DIR=str(tmp_path / "install"), CODEX_BIN_SETTING=str(codex),
                 CODEX_HOME=str(codex_home), DRY_RUN="false"),
        capture_output=True, text=True, timeout=15, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "failed (registry)" in result.stdout
    assert "warning: Codex plugin was not installed" in result.stderr


def test_install_function_skips_without_codex_or_codex_home(tmp_path):
    script = _install_function_bash()
    for codex_bin, codex_home in (("", str(tmp_path / "missing-home")),
                                  (sys.executable, str(tmp_path / "missing-home"))):
        result = subprocess.run(
            ["/bin/bash", "-c", script],
            env=dict(os.environ, PYTHON_BIN=sys.executable, SCRIPT_DIR=str(ROOT / "scripts"),
                     INSTALL_DIR=str(tmp_path / "install"), CODEX_BIN_SETTING=codex_bin,
                     CODEX_HOME=codex_home, DRY_RUN="false"),
            capture_output=True, text=True, timeout=15, check=False,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout == ""
        assert not (tmp_path / "install").exists()


def _core_install_fixture(tmp_path: Path, manifest: str | None = None):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    args_out = tmp_path / "args.txt"
    fake = scripts / "install-codex-app-integration.sh"
    fake.write_text(
        "#!/usr/bin/env bash\n"
        "printf 'called\\n' > \"$ARGS_OUT\"\n"
        "printf '%s\\n' 'Codex plugin: installed (fake).'\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    codex = tmp_path / "codex"
    codex.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    codex.chmod(0o755)
    install = tmp_path / "install"
    integration = install / "integrations/codex_app"
    integration.mkdir(parents=True)
    if manifest is not None:
        (integration / "install-state.json").write_text(manifest, encoding="utf-8")
    env = dict(os.environ, PYTHON_BIN=sys.executable, SCRIPT_DIR=str(scripts),
               INSTALL_DIR=str(install), CODEX_BIN_SETTING=str(codex),
               CODEX_HOME=str(codex_home), ARGS_OUT=str(args_out), DRY_RUN="false")
    return env, args_out


def test_install_function_respects_a_disabled_bridge_manifest(tmp_path):
    env, args_out = _core_install_fixture(
        tmp_path, json.dumps({"tool": "agentstack-codex-app",
                              "plugin": {"enabled": False, "marketplace_name": "custom-market"}}))
    result = subprocess.run(
        ["/bin/bash", "-c", _install_function_bash()],
        env=env, capture_output=True, text=True, timeout=15, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "disabled; left unchanged" in result.stdout
    assert not args_out.exists()


def test_install_function_skips_when_bridge_manifest_is_unreadable(tmp_path):
    env, args_out = _core_install_fixture(tmp_path, "not json")
    result = subprocess.run(
        ["/bin/bash", "-c", _install_function_bash()],
        env=env, capture_output=True, text=True, timeout=15, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "manifest could not be read" in result.stderr
    assert not args_out.exists()


@pytest.mark.parametrize("layout", ["child-path", "source-marker"])
def test_install_function_skips_a_temporary_child_codex_home(tmp_path, layout):
    env, args_out = _core_install_fixture(tmp_path)
    if layout == "child-path":
        child_home = tmp_path / "runtime/child-agents/Child.codex-home"
        child_home.mkdir(parents=True)
    else:
        child_home = tmp_path / "generated-home"
        child_home.mkdir()
        (child_home / ".orrery-source-home").write_text(str(tmp_path / "codex-home") + "\n")
    env["CODEX_HOME"] = str(child_home)
    result = subprocess.run(
        ["/bin/bash", "-c", _install_function_bash()],
        env=env, capture_output=True, text=True, timeout=15, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "temporary child home" in result.stderr
    assert "shared CODEX_HOME" in result.stderr
    assert not args_out.exists()


def test_install_function_refreshes_and_syncs_when_codex_enabled_beats_stale_manifest(tmp_path):
    import importlib.util, shlex

    home = tmp_path / "home"
    codex_home = tmp_path / "codex-home"
    home.mkdir()
    codex_home.mkdir()
    install = tmp_path / "install"
    integration = install / "integrations/codex_app"
    for name in ("plugin", "src", "schemas"):
        shutil.copytree(ROOT / "integrations/codex_app" / name, integration / name)
    marketplace = integration / "marketplace"
    subprocess.run(
        [sys.executable, str(ROOT / "scripts/build-codex-app-marketplace.py"),
         str(integration), str(marketplace)],
        check=True,
        capture_output=True,
    )
    cached = codex_home / "plugins/cache/agentstack-local/agentstack-codex-app/0.1.0"
    shutil.copytree(marketplace / "plugins/agentstack-codex-app", cached)
    stale = cached / "scripts/run-hook.sh"
    stale.write_text("#!/bin/sh\n# stale cache\n", encoding="utf-8")
    stale.chmod(0o755)
    state_file = tmp_path / "state.json"
    state_file.write_text(json.dumps({
        "marketplaces": [{
            "name": "agentstack-local",
            "marketplaceSource": {"sourceType": "local", "source": str(marketplace)},
            "root": str(marketplace),
        }],
        "installed": [{
            "pluginId": PLUGIN_ID, "name": "agentstack-codex-app",
            "marketplaceName": "agentstack-local", "version": "0.1.0",
            "installed": True, "enabled": True, "installedPath": str(cached),
            "source": {"source": "local", "path": str(marketplace / "plugins/agentstack-codex-app")},
            "marketplaceSource": {"sourceType": "local", "source": str(marketplace)},
        }],
    }), encoding="utf-8")
    fake_node_dir = tmp_path / "node-bin"
    fake_node_dir.mkdir()
    fake_node = fake_node_dir / "node"
    fake_node.write_text(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} \"$@\"\n", encoding="utf-8")
    fake_node.chmod(0o755)
    codex = tmp_path / "bin/codex"
    codex.parent.mkdir()
    codex.write_text(_FAKE_CODEX.replace("#!__PYTHON__", "#!/usr/bin/env node"), encoding="utf-8")
    codex.chmod(0o755)
    (codex_home / "config.toml").write_text(
        '[plugins."agentstack-codex-app@agentstack-local"]\nenabled = true\n', encoding="utf-8"
    )
    manifest = integration / "install-state.json"
    manifest.write_text(json.dumps({
        "tool": "agentstack-codex-app",
        "plugin": {"enabled": False, "selected_path": None, "payload_digest": None,
                   "marketplace_name": "agentstack-local"},
    }), encoding="utf-8")
    env = {
        "HOME": str(home), "PATH": "/usr/bin:/bin", "CODEX_HOME": str(codex_home),
        "PYTHON_BIN": sys.executable, "SCRIPT_DIR": str(ROOT / "scripts"),
        "INSTALL_DIR": str(install), "CODEX_BIN_SETTING": str(codex),
        "ORRERY_TEST_STATE": str(state_file), "ORRERY_TEST_LOG": str(tmp_path / "codex.log"),
        "DRY_RUN": "false", "CHILD_SHELL": "/bin/bash",
        "CODEX_CHILD_PATH_SETUP": f'export PATH={shlex.quote(str(fake_node_dir))}:"$PATH"',
    }
    result = subprocess.run(
        ["/bin/bash", "-c", _install_function_bash()],
        env=env, capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Codex plugin: refreshed" in result.stdout
    assert "# stale cache" not in stale.read_text(encoding="utf-8")
    sys.path.insert(0, str(ROOT / "scripts"))
    from codex_plugin_trust import payload_digest
    synced = json.loads(manifest.read_text(encoding="utf-8"))
    assert synced["plugin"]["enabled"] is True
    assert synced["plugin"]["selected_path"] == str(cached)
    assert synced["plugin"]["payload_digest"] == payload_digest(marketplace / "plugins/agentstack-codex-app")

    # Disabled in config.toml still skips when manifest is disabled.
    manifest.write_text(json.dumps({
        "tool": "agentstack-codex-app",
        "plugin": {"enabled": False, "selected_path": None, "payload_digest": None,
                   "marketplace_name": "agentstack-local"},
    }), encoding="utf-8")
    (codex_home / "config.toml").write_text(
        '[plugins."agentstack-codex-app@agentstack-local"]\nenabled = false\n', encoding="utf-8"
    )
    skipped = subprocess.run(
        ["/bin/bash", "-c", _install_function_bash()],
        env=env, capture_output=True, text=True, timeout=30, check=False,
    )
    assert skipped.returncode == 0
    assert "disabled; left unchanged" in skipped.stdout


def test_coordinate_skill_transition_and_bundled_link_ownership(tmp_path):
    source = INSTALL.read_text(encoding="utf-8")
    start = source.index("install_codex_skill_links() {")
    fn = source[start:source.index("\n}\n", start) + 3]
    script = (
        "set -euo pipefail\n"
        'plan(){ printf "plan: %s\\n" "$*"; }\n'
        'warn(){ printf "warning: %s\\n" "$*" >&2; }\n'
        "run(){ \"$@\"; }\n"
        "install_skill_links_for(){ :; }\n"
        'symlink_points_to(){ [ "$(readlink "$1")" = "$2" ]; }\n'
        + fn
        + "\ninstall_codex_skill_links\n"
    )
    install = tmp_path / "install"
    coord_source = install / "integrations/codex_app/plugin/skills/coordinate"
    coord_source.mkdir(parents=True)
    (coord_source / "SKILL.md").write_text("---\nname: coordinate\n---\n", encoding="utf-8")
    (install / "install-state.json").write_text("{}", encoding="utf-8")
    codex_home = tmp_path / "codex-home"
    skills_dir = codex_home / "skills"
    skills_dir.mkdir(parents=True)
    env = dict(os.environ, TIER="tier1", DRY_RUN="false", PYTHON_BIN=sys.executable,
               REPO_ROOT=str(ROOT), INSTALL_DIR=str(install),
               CODEX_HOME=str(codex_home), CODEX_SKILLS_DIR=str(skills_dir))

    res = subprocess.run(["/bin/bash", "-c", script], env=env, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    link = skills_dir / "coordinate"
    assert link.is_symlink() and link.resolve() == coord_source.resolve()

    # Re-running reuses the existing matching link cleanly.
    res_reuse = subprocess.run(["/bin/bash", "-c", script], env=env, capture_output=True, text=True)
    assert res_reuse.returncode == 0, res_reuse.stderr
    assert "reuse Codex skill link" in res_reuse.stdout

    # Ownership check verifies and removes the coordinate link cleanly.
    sys.path.insert(0, str(ROOT / "bin/lib"))
    import bundled_skill_links
    recs = list(bundled_skill_links.records(install, []))
    assert len(recs) == 1
    assert bundled_skill_links.check(install, recs[0], remove=True) == "owned"
    assert not link.exists() and not link.is_symlink()


def test_report_codex_hook_review_includes_where_and_codex_home_prefix(tmp_path):
    import re

    source = INSTALL.read_text(encoding="utf-8")
    probe = re.search(r"^report_codex_hook_review\(\) \{\n.*?^\}", source, re.M | re.S).group()
    codex_home = tmp_path / "custom codex"
    codex_home.mkdir()
    install = tmp_path / "install"
    custom_integ = tmp_path / "custom-integ"
    expected = custom_integ / "marketplace/plugins/agentstack-codex-app"
    expected.mkdir(parents=True)
    diag = tmp_path / "codex-reservation-status.py"
    diag.write_text(
        "import sys\n"
        f"idx = sys.argv.index('--expected-plugin-root')\n"
        f"assert sys.argv[idx + 1] == {str(expected)!r}, sys.argv\n"
        "assert sys.argv[-1] == '--lifecycle-only'\n"
        "print('warn: cached ORRERY Codex plugin is stale')\n",
        encoding="utf-8",
    )
    env = dict(os.environ, CODEX_CONTEXT_AVAILABLE="1", CODEX_BIN_SETTING="/bin/bash",
               CODEX_HOME=str(codex_home), INSTALL_DIR=str(install),
               AGENTSTACK_CODEX_APP_INSTALL_DIR=str(custom_integ),
               CHILD_SHELL="/bin/bash", SCRIPT_DIR=str(tmp_path),
               CODEX_CHILD_PATH_SETUP="true", PYTHON_BIN=sys.executable,
               CODEX_PLUGIN_SKIP_REASON="foreign marketplace")
    result = subprocess.run(["/bin/bash", "-c", probe + "\nreport_codex_hook_review"],
                            env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert "foreign marketplace" in result.stdout
    assert "cached ORRERY Codex plugin is stale" in result.stdout
    assert f"Where: shared CODEX_HOME ({codex_home}) -> /hooks" in result.stdout
    assert "Next: CODEX_HOME=" in result.stdout and "/bin/bash" in result.stdout


def test_intentional_disable_emits_no_skip_warning_while_errors_and_foreign_do(tmp_path):
    import re

    source = INSTALL.read_text(encoding="utf-8")
    install_fn = source[source.index("install_codex_plugin() {"):source.index("\n}\n", source.index("install_codex_plugin() {")) + 3]
    review_fn = re.search(r"^report_codex_hook_review\(\) \{\n.*?^\}", source, re.M | re.S).group()
    harness = (
        "set -euo pipefail\n"
        'say(){ printf "%s\\n" "$*"; }\n'
        'warn(){ printf "warning: %s\\n" "$*" >&2; }\n'
        + install_fn + "\n" + review_fn + "\n"
        "TIER=tier1\nDRY_RUN=false\nCODEX_CONTEXT_AVAILABLE=1\n"
        "install_codex_plugin\nreport_codex_hook_review\n"
    )
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    codex = tmp_path / "codex"
    codex.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    codex.chmod(0o755)
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    diag = scripts / "codex-reservation-status.py"
    diag.write_text("print('ok: All 9 discovered ORRERY Codex hooks are trusted')\n", encoding="utf-8")
    install = tmp_path / "install"
    integ = install / "integrations/codex_app"
    integ.mkdir(parents=True)
    manifest = integ / "install-state.json"
    fake = scripts / "install-codex-app-integration.sh"
    fake.write_text("#!/usr/bin/env bash\nprintf '%s\\n' \"$FAKE_OUT\"\nexit \"${FAKE_RC:-0}\"\n", encoding="utf-8")
    fake.chmod(0o755)
    base_env = dict(os.environ, PYTHON_BIN=sys.executable, SCRIPT_DIR=str(scripts),
                    INSTALL_DIR=str(install), CODEX_BIN_SETTING=str(codex),
                    CODEX_HOME=str(codex_home), CHILD_SHELL="/bin/bash",
                    CODEX_CHILD_PATH_SETUP="true")

    # 1. Intentional disable (manifest=false + config.toml absent/false): no warn, no /hooks banner.
    manifest.write_text(json.dumps({"tool": "agentstack-codex-app",
                                    "plugin": {"enabled": False, "marketplace_name": "agentstack-local"}}), encoding="utf-8")
    res_disabled = subprocess.run(["/bin/bash", "-c", harness], env=base_env, capture_output=True, text=True)
    assert res_disabled.returncode == 0, res_disabled.stderr
    assert "warn: Codex plugin refresh skipped/failed" not in res_disabled.stdout
    assert "Open /hooks" not in res_disabled.stdout

    # 2. Plugin-only reports disabled: no warn, no /hooks banner.
    manifest.unlink()
    env_po_disabled = {**base_env, "FAKE_OUT": "Codex plugin: disabled; left unchanged (agentstack-codex-app@agentstack-local: disabled)."}
    res_po = subprocess.run(["/bin/bash", "-c", harness], env=env_po_disabled, capture_output=True, text=True)
    assert res_po.returncode == 0, res_po.stderr
    assert "warn: Codex plugin refresh skipped/failed" not in res_po.stdout
    assert "Open /hooks" not in res_po.stdout

    # 3. Foreign registration skip DOES emit warn + /hooks banner.
    env_foreign = {**base_env, "FAKE_OUT": "Codex plugin: skipped (agentstack-codex-app@agentstack-local: foreign root)."}
    res_foreign = subprocess.run(["/bin/bash", "-c", harness], env=env_foreign, capture_output=True, text=True)
    assert res_foreign.returncode == 0, res_foreign.stderr
    assert "warn: Codex plugin refresh skipped/failed" in res_foreign.stdout
    assert "foreign root" in res_foreign.stdout
    assert "Open /hooks" in res_foreign.stdout

    # 4. Refresh failure DOES emit warn + /hooks banner.
    env_fail = {**base_env, "FAKE_OUT": "boom", "FAKE_RC": "1"}
    res_fail = subprocess.run(["/bin/bash", "-c", harness], env=env_fail, capture_output=True, text=True)
    assert res_fail.returncode == 0, res_fail.stderr
    assert "warn: Codex plugin refresh skipped/failed (refresh failed (exit 1))." in res_fail.stdout
    assert "Open /hooks" in res_fail.stdout

    # 5. Corrupt manifest DOES emit warn + /hooks banner.
    manifest.write_text("not json", encoding="utf-8")
    res_corrupt = subprocess.run(["/bin/bash", "-c", harness], env=base_env, capture_output=True, text=True)
    assert res_corrupt.returncode == 0, res_corrupt.stderr
    assert "existing integration manifest could not be read" in res_corrupt.stdout
    assert "Open /hooks" in res_corrupt.stdout


def test_install_codex_plugin_passes_codex_bin_to_child_shell(tmp_path):
    source = INSTALL.read_text(encoding="utf-8")
    install_fn = source[source.index("install_codex_plugin() {"):source.index("\n}\n", source.index("install_codex_plugin() {")) + 3]
    codex_dir = tmp_path / "codex dir"
    codex_dir.mkdir()
    codex = codex_dir / "codex"
    codex.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    codex.chmod(0o755)
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    fake = scripts / "install-codex-app-integration.sh"
    fake.write_text(
        "#!/usr/bin/env bash\n"
        'printf "Codex plugin: installed agentstack-codex-app@agentstack-local\\n"\n'
        'printf "received_codex_bin=%s\\n" "${AGENTSTACK_CODEX_BIN:-}"\n',
        encoding="utf-8",
    )
    fake.chmod(0o755)
    install = tmp_path / "install"
    (install / "integrations/codex_app").mkdir(parents=True)
    # Fail immediately if install_codex_plugin omits AGENTSTACK_CODEX_BIN when running CHILD_SHELL.
    setup = (
        '[[ -n "${AGENTSTACK_CODEX_BIN:-}" ]] || { echo "AGENTSTACK_CODEX_BIN was empty" >&2; exit 9; }'
    )
    env = {k: v for k, v in os.environ.items() if k != "AGENTSTACK_CODEX_BIN"}
    env.update(
        PYTHON_BIN=sys.executable,
        SCRIPT_DIR=str(scripts),
        INSTALL_DIR=str(install),
        CODEX_BIN_SETTING=str(codex),
        CODEX_HOME=str(codex_home),
        CHILD_SHELL="/bin/bash",
        CODEX_CHILD_PATH_SETUP=setup,
    )
    harness = (
        "set -euo pipefail\n"
        'say(){ printf "%s\\n" "$*"; }\n'
        'warn(){ printf "warning: %s\\n" "$*" >&2; }\n'
        + install_fn + "\n"
        "TIER=tier1\nDRY_RUN=false\nCODEX_CONTEXT_AVAILABLE=1\n"
        "CODEX_PLUGIN_INSTALLED=false\nCODEX_PLUGIN_SKIP_REASON=\n"
        "install_codex_plugin\n"
        'printf "skip=%s installed=%s\\n" "$CODEX_PLUGIN_SKIP_REASON" "$CODEX_PLUGIN_INSTALLED"\n'
    )
    res = subprocess.run(["/bin/bash", "-c", harness], env=env, capture_output=True, text=True, timeout=15)
    assert res.returncode == 0, res.stderr
    assert f"received_codex_bin={codex}" in res.stdout, res.stdout + res.stderr
    assert "skip= installed=true" in res.stdout, res.stdout + res.stderr
