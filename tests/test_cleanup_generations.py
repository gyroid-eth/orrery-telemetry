import importlib.util
import json
from pathlib import Path
import subprocess

import pytest

spec = importlib.util.spec_from_file_location("cleanup", Path(__file__).resolve().parents[1] / "scripts/cleanup-generations.py")
cleanup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cleanup)


def write(path, **data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


@pytest.fixture
def install(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(cleanup, "processes", lambda: b"quiet")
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
    metadata = service / "renders/current/deployment.json"
    write(metadata, kind="orrery-mail-deployment-v1", candidate_venv=str(current / "venv"), source_id=current.name)
    write(tmp_path / "install-state.json", tool="claude-agent-stack", install_dir=str(tmp_path),
          managed_harness_roots=roots, agent_mail=dict(candidate_venv=str(current / "venv"),
          previous_candidate_venv=str(old / "venv"), deployment_metadata=str(metadata), deployment_identified=True))
    return tmp_path


def candidates(install):
    return [install / "mail-service/candidates" / (letter * 40) for letter in "abcd"]


def test_preview_apply(install, monkeypatch, capsys):
    current, old, unused, busy = candidates(install)
    monkeypatch.setattr(cleanup, "processes", lambda: str(busy / "venv/bin/python").encode())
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
    data["env"] = {"runner": str(pinned / "venv/bin/python")}
    write(manifest, **data)
    cleanup.cleanup(install, True)
    assert all(path.exists() for path in candidates(install))
    cleanup.cleanup(install, True, {"mail": previous.name})
    assert not free.exists()
    assert current.exists() and previous.exists() and pinned.exists()


def test_recheck_before_removal(install, monkeypatch):
    root = install / "harnesses/hermes/obsolete"
    snapshots = iter([b"quiet", str(root).encode()])
    monkeypatch.setattr(cleanup, "processes", lambda: next(snapshots))
    with pytest.raises(ValueError, match="changed"):
        cleanup.cleanup(install, True)
    assert root.exists()
