"""Tests for deterministic CI pytest file sharding."""

import subprocess
import sys
from pathlib import Path

import pytest

from scripts import ci_shard_files

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_real_repo_four_shards_are_disjoint_complete_and_non_empty():
    all_files = ci_shard_files.discover_test_files(REPO_ROOT)
    assert all_files == sorted(all_files)
    assert any(path.startswith("tests/") for path in all_files)
    assert any(path.startswith("integrations/") for path in all_files)
    assert any(path.startswith("packages/agentstack_mail/tests/") for path in all_files)
    assert "tests/test_real_tui_s1.py" not in all_files
    assert not any(path.startswith("tests/windows/") for path in all_files)

    shards = [ci_shard_files.select_shard(shard, 4, REPO_ROOT) for shard in range(1, 5)]
    assert all(shards)
    for i in range(4):
        for j in range(i + 1, 4):
            assert set(shards[i]).isdisjoint(shards[j])
    assert sorted(path for shard in shards for path in shard) == all_files


def test_discovery_inclusions_and_exclusions(tmp_path):
    included = [
        "tests/test_alpha.py",
        "tests/nested/beta_test.py",
        "integrations/sample/tests/test_gamma.py",
        "packages/agentstack_mail/tests/delta_test.py",
    ]
    excluded = [
        "tests/windows/test_win.py",
        "tests/windows/sub/win_test.py",
        "tests/test_real_tui_s1.py",
        "tests/__pycache__/test_cached.py",
        "tests/node_modules/test_vendor.py",
        "tests/.hidden/test_secret.py",
        "tests/._test.py",
        "tests/helper.py",
        "tests/test_notes.txt",
        "other/test_outside.py",
    ]
    for rel in (*included, *excluded):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# fixture\n")

    assert ci_shard_files.discover_test_files(tmp_path) == sorted(included)


def test_cli_outputs_shard_lines_and_rejects_invalid_args(tmp_path):
    result = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts/ci_shard_files.py"), "1", "4"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    lines = result.stdout.splitlines()
    assert lines == ci_shard_files.select_shard(1, 4, REPO_ROOT)

    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_only.py").write_text("# fixture\n")
    empty = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts/ci_shard_files.py"), "2", "2"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert empty.returncode != 0
    assert empty.stdout == ""


@pytest.mark.parametrize("args", [
    [],
    ["1"],
    ["1", "4", "extra"],
    ["0", "4"],
    ["5", "4"],
    ["-1", "4"],
    ["1", "0"],
    ["one", "4"],
    ["1", "four"],
])
def test_cli_fails_on_invalid_arguments(args):
    result = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts/ci_shard_files.py"), *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert result.stdout == ""
