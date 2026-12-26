"""Deterministic duration-balanced pytest test-file sharding for CI."""

from collections.abc import Iterable, Mapping
import json
import math
import os
from pathlib import Path
from statistics import median
import sys

SEARCH_ROOTS = ("tests", "integrations", "packages/agentstack_mail/tests")
EXCLUDED_DIRS = frozenset({"__pycache__", "node_modules"})
EXCLUDED_FILES = frozenset({"tests/test_real_tui_s1.py"})
EXCLUDED_PREFIXES = ("tests/windows/",)
WEIGHTS_FILE = Path(__file__).with_name("ci_shard_weights.json")
DEFAULT_WEIGHT = 1.0


def _positive_weight(value: object, fallback: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return fallback
    weight = float(value)
    return weight if math.isfinite(weight) and weight > 0 else fallback


def load_weights(path: Path = WEIGHTS_FILE) -> tuple[dict[str, float], float]:
    """Load per-file duration weights and fallback weight from JSON."""
    if not path.is_file():
        return {}, DEFAULT_WEIGHT
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        return {}, DEFAULT_WEIGHT
    entries = raw.get("weights")
    if not isinstance(entries, Mapping):
        return {}, _positive_weight(raw.get("default_weight"), DEFAULT_WEIGHT)
    weights = {}
    for key, value in entries.items():
        if isinstance(key, str):
            weight = _positive_weight(value, 0.0)
            if weight > 0:
                weights[key] = weight
    fallback = median(weights.values()) if weights else DEFAULT_WEIGHT
    return weights, _positive_weight(raw.get("default_weight"), fallback)


def discover_test_files(root: Path = Path(".")) -> list[str]:
    root = Path(root)
    files: set[str] = set()
    for rel_root in SEARCH_ROOTS:
        base = root / rel_root
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            current = Path(dirpath)
            dirnames[:] = sorted(
                d for d in dirnames
                if not d.startswith(".") and d not in EXCLUDED_DIRS
                and f"{(current / d).relative_to(root).as_posix()}/" not in EXCLUDED_PREFIXES
            )
            for name in filenames:
                if name.startswith(".") or not name.endswith(".py"):
                    continue
                if not (name.startswith("test_") or name.endswith("_test.py")):
                    continue
                path = current / name
                rel = path.relative_to(root).as_posix()
                if rel not in EXCLUDED_FILES and not rel.startswith(EXCLUDED_PREFIXES) and path.is_file():
                    files.add(rel)
    return sorted(files)


def partition_shards(
    files: Iterable[str],
    total: int,
    weights: Mapping[str, float] | None = None,
    default_weight: float | None = None,
) -> list[list[str]]:
    """Partition unique files across ``total`` shards using deterministic LPT."""
    if total < 1:
        raise ValueError(f"invalid total shards {total}")
    if weights is None:
        loaded_weights, loaded_default = load_weights()
        weight_map: Mapping[str, float] = loaded_weights
        fallback = _positive_weight(default_weight, loaded_default) if default_weight is not None else loaded_default
    else:
        weight_map = weights
        fallback = _positive_weight(default_weight, DEFAULT_WEIGHT) if default_weight is not None else DEFAULT_WEIGHT

    unique_files = sorted(set(files))
    file_weights = {
        path: _positive_weight(weight_map.get(path), fallback)
        for path in unique_files
    }
    ordered = sorted(unique_files, key=lambda path: (-file_weights[path], path))

    bins: list[list[str]] = [[] for _ in range(total)]
    loads = [0.0] * total
    for path in ordered:
        idx = min(range(total), key=lambda i: (loads[i], len(bins[i]), i))
        bins[idx].append(path)
        loads[idx] += file_weights[path]
    return bins


def select_shard(
    shard: int,
    total: int,
    root: Path = Path("."),
    weights: Mapping[str, float] | None = None,
    default_weight: float | None = None,
) -> list[str]:
    if total < 1 or shard < 1 or shard > total:
        raise ValueError(f"invalid shard {shard}/{total}")
    return partition_shards(
        discover_test_files(root),
        total,
        weights=weights,
        default_weight=default_weight,
    )[shard - 1]


def main(args: list[str], root: Path = Path(".")) -> int:
    if len(args) != 2:
        print("usage: ci_shard_files.py <shard> <total>", file=sys.stderr)
        return 2
    try:
        shard, total = int(args[0]), int(args[1])
        selected = select_shard(shard, total, root)
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    if not selected:
        print(f"error: shard {shard}/{total} is empty", file=sys.stderr)
        return 1
    sys.stdout.write("\n".join(selected) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
