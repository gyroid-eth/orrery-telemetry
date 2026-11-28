import concurrent.futures
import json
import os
from pathlib import Path
from shlex import quote
import shutil
import subprocess
import sys
import unicodedata

import pytest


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


def test_invalid_symlink_destination_preserves_ledger(tmp_path):
    valid = tmp_path / "valid"
    valid.mkdir()
    invalid = tmp_path / "notes[v1]"
    invalid.mkdir()
    link = tmp_path / "alias"
    link.symlink_to(invalid)
    assert run(tmp_path, "add", valid)[0] == 0
    ledger = tmp_path / "stack/protected-roots.json"
    before = ledger.read_bytes()
    assert run(tmp_path, "add", link)[0] == 2
    assert ledger.read_bytes() == before
    assert run(tmp_path, "list")[0] == 0


@pytest.mark.parametrize("name, alias", [("Notes", "notes"), ("が", unicodedata.normalize("NFD", "が"))])
def test_existing_root_alias_is_one_folder(tmp_path, name, alias):
    root, alternate = tmp_path / name, tmp_path / alias
    root.mkdir()
    if not alternate.exists() or not alternate.samefile(root):
        pytest.skip("fixture filesystem distinguishes these spellings")
    stored = run(tmp_path, "add", root)[1]["normalized_path"]
    status = run(tmp_path, "status", "--check-path", alternate / "new.md")[1]
    assert status["match"] == stored
    assert status["reservation_key"] == str(Path(stored) / "new.md")
    assert run(tmp_path, "add", alternate)[1]["changed"] is False
    assert run(tmp_path, "remove", alternate)[1]["roots"] == []


def test_case_sensitive_roots_are_distinct(tmp_path):
    first, second = tmp_path / "Notes", tmp_path / "notes"
    first.mkdir()
    if second.exists():
        pytest.skip("fixture filesystem is case-insensitive")
    second.mkdir()
    assert not first.samefile(second)
    assert run(tmp_path, "add", first)[0] == 0
    assert run(tmp_path, "status", "--check-path", second / "new.md")[1]["match"] is None
    assert run(tmp_path, "add", second)[1]["changed"] is True
    remaining = run(tmp_path, "remove", second)[1]["roots"]
    assert remaining == [{"path": str(first.resolve()), "shared_id": None}]


def test_installed_launcher_uses_its_env_and_python(tmp_path):
    home, stack = tmp_path / "home", tmp_path / "custom-stack"
    home.mkdir()
    library = stack / "bin/lib"
    library.mkdir(parents=True)
    launcher = stack / "bin/agentstack-protected-roots"
    for source, destination in (
        (ROOT / "bin/agentstack-protected-roots", launcher),
        (ROOT / "bin/lib/protected_roots.py", library / "protected_roots.py"),
        (ROOT / "bin/lib/global-client-loader.sh", library / "global-client-loader.sh"),
        (ROOT / "packages/agentstack_mail/src/agentstack_mail/reservation_paths.py", library / "reservation_paths.py"),
    ):
        shutil.copy2(source, destination)
    marker = stack / "python-called"
    python = stack / "selected-python"
    python.write_text(f"#!/bin/bash\ntouch {quote(str(marker))}\nexec {quote(sys.executable)} \"$@\"\n")
    python.chmod(0o700)
    (stack / "env.sh").write_text(f"export AGENTSTACK_HOME={quote(str(stack))}\n"
                                  f"export AGENTSTACK_PYTHON={quote(str(python))}\n")
    result = subprocess.run([str(launcher), "--json", "add", str(home)],
                            env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert marker.is_file()
    assert (stack / "protected-roots.json").is_file()
    assert not (home / ".agentstack/protected-roots.json").exists()


@pytest.mark.parametrize("alternate", [str.swapcase, lambda name: unicodedata.normalize("NFD", name)])
def test_status_uses_filesystem_spelling_below_root(tmp_path, alternate):
    root = tmp_path / "TestFolder"
    folder = root / "Notes-が"
    target = folder / "Record-が.md"
    folder.mkdir(parents=True)
    target.write_text("fixture")
    alias = tmp_path / alternate(root.name) / alternate(folder.name) / alternate(target.name)
    if not alias.exists() or not alias.samefile(target):
        pytest.skip("fixture filesystem distinguishes these spellings")
    assert run(tmp_path, "add", root)[0] == 0
    actual = run(tmp_path, "status", "--check-path", target)[1]
    other = run(tmp_path, "status", "--check-path", alias)[1]
    assert actual["reservation_key"] == str(target.resolve())
    assert other["reservation_key"] == actual["reservation_key"]


@pytest.mark.parametrize("replace_ancestor", [False, True])
def test_replaced_root_cannot_implicitly_protect_symlink_destination(tmp_path, replace_ancestor):
    original = tmp_path / "origin" / "stored"
    original.mkdir(parents=True)
    first = run(tmp_path, "add", original)[1]
    replaced = original.parent if replace_ancestor else original
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    actual = elsewhere / original.name if replace_ancestor else elsewhere
    actual.mkdir(exist_ok=True)
    replaced.rename(replaced.with_name(replaced.name + "-moved"))
    replaced.symlink_to(elsewhere, target_is_directory=True)
    assert original.samefile(actual)
    assert run(tmp_path, "status", "--check-path", actual / "missing.md")[1]["match"] is None
    assert run(tmp_path, "add", actual)[1]["changed"] is True
    remaining = run(tmp_path, "remove", first["normalized_path"])[1]["roots"]
    assert remaining == [{"path": str(actual.resolve()), "shared_id": None}]


def test_status_keeps_checking_after_searchable_directory_cannot_be_listed(tmp_path):
    root = tmp_path / "Vault"
    traverse_only = root / "Notes"
    pages = traverse_only / "Pages"
    item = pages / "Record.md"
    pages.mkdir(parents=True)
    item.write_text("fixture")
    alternate = pages.with_name("pages") / "record.md"
    requested = alternate if alternate.exists() and alternate.samefile(item) else item
    assert run(tmp_path, "add", root)[0] == 0

    mode = traverse_only.stat().st_mode & 0o777
    traverse_only.chmod(0o100)
    try:
        if os.access(traverse_only, os.R_OK):
            pytest.skip("effective user can list a search-only directory")
        assert requested.samefile(item)
        code, result = run(tmp_path, "status", "--check-path", requested)
        assert code == 0, result
        assert result["match"] == str(root.resolve())
        assert result["reservation_key"] == str(root.resolve() / "Notes" / requested.parent.name / item.name)
    finally:
        traverse_only.chmod(mode)
