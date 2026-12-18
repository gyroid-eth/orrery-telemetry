import importlib.util
import json
from pathlib import Path
import subprocess
import os
import sys
import fcntl
import shutil

import pytest

spec = importlib.util.spec_from_file_location("cleanup", Path(__file__).resolve().parents[1] / "scripts/cleanup-generations.py")
cleanup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cleanup)


def write(path, **data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))
    path.chmod(0o600)


@pytest.fixture
def install(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(cleanup, "processes", lambda: set())
    base = tmp_path / "harnesses/hermes"
    profiles = base / "profiles"
    profiles.mkdir(parents=True)
    (profiles / "history").write_text("safe")
    roots = []
    for name in ("now", "before", "obsolete"):
        root = base / name
        roots.append(str(root))
        receipt = root / ".orrery-managed-install.json"
        write(receipt, complete=True, harness="hermes",
              details=dict(managed_root=str(root), generation_receipt=str(receipt)))
        (root / "profiles").symlink_to(profiles)
    write(base / "current.json", generation="now", previous_generation="before", managed_root=roots[0])
    service = tmp_path / "mail-service"
    current, old, unused, busy = candidates(tmp_path)
    for candidate in (current, old, unused, busy):
        write(candidate / "venv/.orrery-venv-origin.json", kind="orrery-mail-venv-origin-v1",
              managed_checkout_build=True, source_id=candidate.name)
        (candidate / "venv/pyvenv.cfg").touch()
        (candidate / "venv/bin").mkdir()
        (candidate / "venv/bin/python").symlink_to(sys.executable)
    for root in (old, current):
        metadata = service / "renders" / root.name / "deployment.json"
        env = metadata.with_name("service.env")
        write(metadata, kind="orrery-mail-deployment-v1", candidate_venv=str(root / "venv"),
              source_id=root.name, state_root=str(service), mcp_url="local", service_env=str(env),
              enroll_bin=str(root / "venv/bin/agentstack-enroll"))
        env.touch(mode=0o600)
    write(tmp_path / "install-state.json", tool="claude-agent-stack", install_dir=str(tmp_path),
          managed_harness_roots=roots, env={"AGENTSTACK_MCP_URL": "local"},
          agent_mail=dict(candidate_venv=str(current / "venv"), service_env=str(env), state_root=str(service),
                          previous_candidate_venv=str(old / "venv"), deployment_metadata=str(metadata),
                          deployment_identified=True))
    return tmp_path


def candidates(install):
    return [install / "mail-service/candidates" / (letter * 40) for letter in "abcd"]


def test_preview_apply(install, monkeypatch, capsys):
    current, old, unused, busy = candidates(install)
    monkeypatch.setattr(cleanup, "processes", lambda: {busy / "venv/bin/python"})
    manifest = install / "install-state.json"
    before = manifest.read_bytes()
    base = install / "harnesses/hermes"
    cleanup.cleanup(install)
    assert "would remove" in capsys.readouterr().out
    assert before == manifest.read_bytes() and unused.exists() and (base / "obsolete").exists()
    cleanup.cleanup(install, True)
    assert not unused.exists() and not (base / "obsolete").exists()
    assert all(path.exists() for path in (current, old, busy, base / "now", base / "before"))
    assert (base / "profiles/history").read_text() == "safe"
    assert cleanup.read(manifest)["managed_harness_roots"] == [str(base / name) for name in ("now", "before")]


@pytest.mark.parametrize("fault", ["missing", "mismatch", "real_profiles", "unknown_previous", "redirect"])
def test_retain_unproven(install, fault):
    root = install / "harnesses/hermes/obsolete"
    receipt = root / ".orrery-managed-install.json"
    if fault == "missing":
        receipt.unlink()
    elif fault == "mismatch":
        data = cleanup.read(receipt)
        data["details"]["managed_root"] = str(install)
        write(receipt, **data)
    elif fault == "real_profiles":
        (root / "profiles").unlink()
        (root / "profiles").mkdir()
    elif fault == "redirect":
        receipt.rename(install / "outside")
        receipt.symlink_to(install / "outside")
    else:
        pointer = root.parent / "current.json"
        data = cleanup.read(pointer)
        del data["previous_generation"]
        write(pointer, **data)
    unused = candidates(install)[2]
    (unused / "venv/.orrery-venv-origin.json").unlink()
    cleanup.cleanup(install, True)
    assert root.exists() and unused.exists()


def test_process_failure(install, monkeypatch):
    def failed():
        raise subprocess.TimeoutExpired("lsof", 30)
    monkeypatch.setattr(cleanup, "processes", failed)
    with pytest.raises(subprocess.TimeoutExpired):
        cleanup.cleanup(install, True)
    assert all(path.exists() for path in candidates(install))


def test_legacy_previous_and_manifest_reference(install):
    manifest = install / "install-state.json"
    data = cleanup.read(manifest)
    del data["agent_mail"]["previous_candidate_venv"]
    current, previous, free, pinned = candidates(install)
    (install / "alias").symlink_to(pinned)
    data["env"]["runner"] = str(install / "alias/venv/bin/python")
    write(manifest, **data)
    cleanup.cleanup(install, True)
    assert all(path.exists() for path in candidates(install))
    cleanup.cleanup(install, True, {"mail": previous.name})
    assert not free.exists()
    assert current.exists() and previous.exists() and pinned.exists()


def test_recheck_before_removal(install, monkeypatch):
    root = install / "harnesses/hermes/obsolete"
    snapshots = iter([set(), {root}])
    monkeypatch.setattr(cleanup, "processes", lambda: next(snapshots))
    with pytest.raises(ValueError, match="changed"):
        cleanup.cleanup(install, True)
    assert root.exists()

@pytest.mark.parametrize("fault", ["profiles", "ancestor", "target"])
def test_swap_during_rename(install, monkeypatch, fault):
    root = install / "harnesses/hermes/obsolete"
    rename = os.rename

    def swap(src, dst, **kwargs):
        if fault == "profiles":
            (root / "profiles").unlink()
            (root / "profiles").mkdir()
            (root / "profiles/history").write_text("keep")
        elif fault == "ancestor":
            rename(root.parent, install / "saved")
            root.mkdir(parents=True)
            (root / "history").write_text("keep")
        else:
            rename(root, install / "saved")
            root.mkdir()
            (root / "history").write_text("keep")
        rename(src, dst, **kwargs)

    monkeypatch.setattr(os, "rename", swap)
    with pytest.raises(ValueError, match="interrupted"):
        cleanup.cleanup(install, True)
    assert any(p.read_text() == "keep" for p in install.rglob("history"))


def test_concurrent_manifest(install, monkeypatch):
    manifest = install / "install-state.json"
    save = cleanup.save

    def concurrent(*args):
        write(manifest, concurrent=True)
        save(*args)

    monkeypatch.setattr(cleanup, "save", concurrent)
    with pytest.raises(ValueError, match="manifest changed"):
        cleanup.cleanup(install, True)
    assert cleanup.read(manifest) == {"concurrent": True}


def test_busy_lock(install):
    with cleanup.directory(install) as fd:
        fcntl.flock(fd, fcntl.LOCK_EX)
        with pytest.raises(BlockingIOError):
            cleanup.cleanup(install, True)


def test_no_abbreviation(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["cleanup", "--a"])
    with pytest.raises(SystemExit) as error:
        cleanup.main()
    assert error.value.code == 2


def test_unknown_cwd():
    with pytest.raises(ValueError, match="working directory"):
        list(cleanup.paths("--config=alias/settings", None))


def test_wrong_service_env(install):
    manifest = install / "install-state.json"
    data = cleanup.read(manifest)
    data["agent_mail"]["update"] = {"previous_service_env": data["agent_mail"]["service_env"]}
    write(manifest, **data)
    cleanup.cleanup(install, True)
    assert all(path.exists() for path in candidates(install))


@pytest.mark.parametrize("fault", ["origin", "env", "permissions", "dummy", "venv", "missing"])
def test_untrusted_previous(install, fault):
    current, old, free, busy = candidates(install)
    manifest = install / "install-state.json"
    data = cleanup.read(manifest)
    del data["agent_mail"]["previous_candidate_venv"]
    write(manifest, **data)
    metadata = install / "mail-service/renders" / old.name / "deployment.json"
    if fault == "origin":
        (old / "venv/.orrery-venv-origin.json").unlink()
    elif fault == "env":
        metadata.with_name("service.env").unlink()
    elif fault == "permissions":
        metadata.chmod(0o644)
    elif fault == "dummy":
        old = old.parent / "fake"
        old.mkdir()
    elif fault == "venv":
        (old / "venv/pyvenv.cfg").unlink()
    else:
        metadata.unlink()
    (install / "harnesses/hermes/before/.orrery-managed-install.json").unlink()
    cleanup.cleanup(install, True, {"mail": old.name})
    assert free.exists() and (install / "harnesses/hermes/obsolete").exists()


@pytest.mark.skipif(not shutil.which("lsof"), reason="requires lsof")
@pytest.mark.parametrize("alias", ["alias", "alias dir"])
def test_real_relative_alias(install, alias):
    root = candidates(install)[2]
    (install / alias).symlink_to(root)
    script = root / "venv/serve.py"
    script.write_text("import sys; print('ready', flush=True); sys.stdin.read()")
    with subprocess.Popen([sys.executable, f"{alias}/venv/serve.py"], cwd=install,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
        try:
            assert child.stdout.readline() == b"ready\n"
            selection = ["-p", str(child.pid)]
            assert cleanup.referenced(root, cleanup.process_paths(selection, selection))
        finally:
            child.terminate()


def test_dsh_reinstall(install, monkeypatch):
    from scripts.lib import managed_harness_install as installer
    repo = Path(__file__).resolve().parents[1]
    base = install / "harnesses/dsh"
    monkeypatch.setattr(installer, "validate", lambda *args: None)
    monkeypatch.setattr(installer, "install_dsh",
                        lambda repo, root, *args, **kwargs: {"runtime": str(root / "runtime")})
    for name in ("first", "second", "third", "third"):
        monkeypatch.setattr(installer, "generation_id", lambda *args: name)
        installer.provision(repo, install, "dsh", choice="enable")
    assert cleanup.read(base / "current.json")["previous_generation"] == "second"
    manifest = install / "install-state.json"
    data = cleanup.read(manifest)
    data["managed_harness_roots"].extend(str(base / name) for name in ("first", "second", "third"))
    write(manifest, **data)
    cleanup.cleanup(install, True)
    assert not (base / "first").exists()
    assert (base / "second").exists() and (base / "third").exists()

def test_no_dir_fd_stops_before_move(install, monkeypatch):
    def legacy_rmtree(path):
        pytest.fail("unsafe deletion")

    legacy_rmtree.avoids_symlink_attacks = True
    monkeypatch.setattr(shutil, "rmtree", legacy_rmtree)
    before = set(install.rglob("*"))
    with pytest.raises(ValueError, match="dir_fd"):
        cleanup.cleanup(install, True)
    assert set(install.rglob("*")) == before


def test_unreadable_live_argv(install, monkeypatch):
    monkeypatch.setattr(cleanup, "process_reader", lambda: {"argv": lambda pid: None})
    monkeypatch.setattr(cleanup, "inspect", lambda cmd: (
        "p123\0fcwd\0n" + str(install) + "\0" if cmd[0] == "lsof" else "123 S\n"))
    monkeypatch.setattr(os, "kill", lambda pid, signal: None)
    with pytest.raises(ValueError, match="cannot read argv"):
        cleanup.process_paths([], [])


def test_darwin_argv_boundaries(install, monkeypatch):
    reader = cleanup.process_reader()
    raw = ((2).to_bytes(4, sys.byteorder) + b"/bin/python\0\0python\0"
           b"alias dir/venv/serve.py\0IGNORED=secret\0")
    monkeypatch.setitem(reader["_darwin_argv"].__globals__, "_darwin_process_args", lambda pid: raw)
    args = reader["_darwin_argv"](123)
    assert args == ["python", "alias dir/venv/serve.py"]
    refs = set(cleanup.paths(args, install, argv=True))
    assert install / "alias dir/venv/serve.py" in refs
    assert install / "alias" not in refs
