"""Deterministic pytest test-file sharding for CI."""

import os
import sys
from pathlib import Path

SEARCH_ROOTS = ("tests", "integrations", "packages/agentstack_mail/tests")
EXCLUDED_DIRS = frozenset({"__pycache__", "node_modules"})
EXCLUDED_FILES = frozenset({"tests/test_real_tui_s1.py"})
EXCLUDED_PREFIXES = ("tests/windows/",)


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


def select_shard(shard: int, total: int, root: Path = Path(".")) -> list[str]:
    if total < 1 or shard < 1 or shard > total:
        raise ValueError(f"invalid shard {shard}/{total}")
    return [p for i, p in enumerate(discover_test_files(root)) if i % total == shard - 1]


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
