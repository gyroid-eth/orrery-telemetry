import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def run(home, *arguments):
    env = {**os.environ, "HOME": str(home), "AGENTSTACK_HOME": str(home / "stack"),
           "AGENTSTACK_LABEL_PREFIX": "org.agentstack.test.protected-roots",
           "AGENTSTACK_PYTHON": sys.executable}
    result = subprocess.run(
        [str(ROOT / "bin/agentstack-protected-roots"), "--json", *map(str, arguments)],
        env=env, capture_output=True, text=True, timeout=10,
    )
    return result.returncode, json.loads(result.stdout)


def test_ledger_lifecycle_and_status(tmp_path):
    folder = tmp_path / "vault"
    nested = folder / "notes"
    nested.mkdir(parents=True)
    alias = tmp_path / "alias"
    alias.symlink_to(folder)
    path = tmp_path / "stack/protected-roots.json"

    assert run(tmp_path, "status") == (0, {
        "ok": True, "schema_version": 1, "state": "unmigrated", "roots": [],
    })
    assert not path.exists()
    rc, added = run(tmp_path, "add", alias)
    assert rc == 0 and added["changed"]
    assert added["input_path"] == str(alias)
    assert added["normalized_path"] == str(folder.resolve())
    assert run(tmp_path, "add", folder)[1]["changed"] is False
    assert run(tmp_path, "add", nested)[1]["roots"] == [
        {"path": str(folder.resolve()), "shared_id": None},
        {"path": str(nested.resolve()), "shared_id": None},
    ]
    assert path.stat().st_mode & 0o777 == 0o600
    rc, status = run(tmp_path, "status", "--check-path", alias / "notes/new.md")
    assert rc == 0
    assert status["match"] == str(nested.resolve())
    assert status["reservation_key"] == str(nested.resolve() / "new.md")
    nested.rmdir()
    assert run(tmp_path, "remove", nested)[1]["changed"] is True
    assert run(tmp_path, "remove", folder)[1]["state"] == "active"
    assert run(tmp_path, "list")[1]["roots"] == []


def test_root_refusal_broad_warning_and_invalid_ledger(tmp_path):
    rc, output = run(tmp_path, "add", "//")
    assert rc == 2 and output["error"]["code"] == "ROOT_NOT_ALLOWED"
    assert run(tmp_path, "add", "relative")[1]["error"]["code"] == "INVALID_PATH"
    assert run(tmp_path, "add", tmp_path / "*")[1]["error"]["code"] == "INVALID_PATH"
    assert run(tmp_path, "add", tmp_path / "missing")[1]["error"]["code"] == "NOT_A_DIRECTORY"
    assert run(tmp_path, "add", tmp_path)[1]["warnings"] == ["BROAD_ROOT"]
    assert run(tmp_path, "add", tmp_path / "stack")[1]["warnings"] == ["BROAD_ROOT"]
    path = tmp_path / "stack/protected-roots.json"
    original = '{"schema_version":1,"state":"migrating","roots":[]}'
    path.write_text(original)
    assert run(tmp_path, "status")[0] == 2
    assert run(tmp_path, "add", tmp_path)[0] == 2
    assert path.read_text() == original
    path.unlink()
    wire = tmp_path / "outside.json"
    wire.write_text("{}")
    path.symlink_to(wire)
    assert run(tmp_path, "add", tmp_path)[0] == 2
    assert wire.read_text() == "{}"


def test_concurrent_updates_preserve_every_root(tmp_path):
    paths = [tmp_path / f"folder-{n}" for n in range(4)]
    for path in paths:
        path.mkdir()
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as workers:
        assert all(rc == 0 for rc, _ in workers.map(lambda path: run(tmp_path, "add", path), paths))
    assert {item["path"] for item in run(tmp_path, "list")[1]["roots"]} == {
        str(path.resolve()) for path in paths
    }


def test_wsl_mappings_require_evidence_and_are_unambiguous(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "bin/lib"))
    from protected_roots import verified_drives

    mounts = (
        r"11 1 0:2 / /mnt/c rw - 9p drvfs rw,aname=drvfs;path=C:\134;uid=1000"
        "\n"
        r"12 1 0:3 / /mount\040space rw - drvfs D:\134 rw"
        "\n"
        r"13 1 0:4 /subdir /mnt/bind rw - drvfs D:\134 rw"
        "\n"
        "14 1 0:5 / /mnt/f rw - ext4 /dev/sdd rw\n"
    )
    assert verified_drives(mounts) == {"c": "/mnt/c", "d": "/mount space"}
    assert verified_drives(mounts + r"15 1 0:3 / /other rw - drvfs D:\134 rw") == {"c": "/mnt/c"}
