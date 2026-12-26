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

    weights, default_weight = ci_shard_files.load_weights()
    assert default_weight > 0
    heaviest_four = sorted(all_files, key=lambda p: (-weights.get(p, default_weight), p))[:4]
    shard_of = {path: idx for idx, shard in enumerate(shards) for path in shard}
    assert len({shard_of[path] for path in heaviest_four}) == 4

    shard_loads = [sum(weights.get(path, default_weight) for path in shard) for shard in shards]
    mean_load = sum(shard_loads) / len(shard_loads)
    assert max(shard_loads) <= mean_load * 1.05
    for shard in shards:
        shard_weights = [weights.get(path, default_weight) for path in shard]
        assert shard_weights == sorted(shard_weights, reverse=True)


@pytest.mark.parametrize("total", [1, 2, 3, 4, 8])
def test_real_repo_partition_invariant_across_shard_counts(total):
    all_files = ci_shard_files.discover_test_files(REPO_ROOT)
    shards = [ci_shard_files.select_shard(shard, total, REPO_ROOT) for shard in range(1, total + 1)]
    flattened = [path for shard in shards for path in shard]
    assert len(flattened) == len(all_files)
    assert len(set(flattened)) == len(all_files)
    assert sorted(flattened) == all_files


@pytest.mark.parametrize("weights,default_weight,expected_max_load", [
    (
        {
            "tests/test_a.py": 100.0,
            "tests/test_b.py": 90.0,
            "tests/test_c.py": 80.0,
            "tests/test_d.py": 70.0,
            "tests/test_stale_missing.py": 999.0,
        },
        5.0,
        105.0,
    ),
    (
        {
            "tests/test_a.py": -10.0,
            "tests/test_b.py": float("nan"),
        },
        2.0,
        6.0,
    ),
    ({}, 1.5, 4.5),
])
def test_lpt_balances_heavy_and_unknown_files_without_dropping(
    tmp_path, weights, default_weight, expected_max_load,
):
    names = [f"tests/test_{letter}.py" for letter in "abcdefghij"]
    for rel in names:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# fixture\n")

    shards = [
        ci_shard_files.select_shard(shard, 4, tmp_path, weights=weights, default_weight=default_weight)
        for shard in range(1, 5)
    ]
    assert sorted(path for shard in shards for path in shard) == sorted(names)
    assert sum(len(shard) for shard in shards) == len(names)
    assert "tests/test_stale_missing.py" not in {p for shard in shards for p in shard}

    def weight_of(path: str) -> float:
        raw = weights.get(path)
        return raw if isinstance(raw, (int, float)) and raw > 0 and raw == raw else default_weight

    loads = [sum(weight_of(path) for path in shard) for shard in shards]
    assert max(loads) <= expected_max_load
    if "tests/test_d.py" in weights:
        top_four = [f"tests/test_{c}.py" for c in "abcd"]
        assigned = {next(i for i, shard in enumerate(shards) if path in shard) for path in top_four}
        assert len(assigned) == 4


def test_unknown_files_use_median_of_valid_measurements(tmp_path):
    path = tmp_path / "weights.json"
    path.write_text('{"weights":{"a":2,"b":4,"c":90,"d":0,"e":false}}')
    assert ci_shard_files.load_weights(path) == ({"a": 2, "b": 4, "c": 90}, 4)


def test_missing_weights_file_falls_back_deterministically(tmp_path):
    assert ci_shard_files.load_weights(tmp_path / "missing.json") == ({}, ci_shard_files.DEFAULT_WEIGHT)
    files = [f"tests/test_{i}.py" for i in range(8)]
    bins = ci_shard_files.partition_shards(files, 4, weights={}, default_weight=None)
    assert [len(b) for b in bins] == [2, 2, 2, 2]
    assert sorted(p for b in bins for p in b) == sorted(files)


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
