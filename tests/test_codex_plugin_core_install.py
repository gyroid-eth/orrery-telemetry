"""The core installer uses the shared Codex integration library in plugin-only mode."""
from __future__ import annotations

import json
import os
from pathlib import Path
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
    assert (selected / "scripts/record-codex-session-index.py").is_file()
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
    assert "# refreshed" in (selected / "scripts/run-hook.sh").read_text(encoding="utf-8")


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
