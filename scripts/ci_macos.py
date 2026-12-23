"""Select macOS files before the Ubuntu shards start, then audit their actual skips."""
import json
import os
from pathlib import Path
import re
import sys
from xml.etree import ElementTree

from scripts.ci_shard_files import discover_test_files, partition_shards

REASON = re.compile(
    r"darwin|mac[ -]?os(?! or linux)|launchd|launchctl|plutil|fsevents|fswatch|filesystem event tool|"
    r"case[- ]insensitive|distinguishes (?:these spellings|directory spelling)|host systemctl|bash 3\.2", re.I)
MARK = "# ci: macos"
DECORATOR = re.compile(
    r"""(?:skipif|skipUnless|skipIf)\(\s*(?:sys\.platform\s*[!=]=\s*["']darwin|"""
    r"""not os\.access\(["']/usr/bin/plutil|not NATIVE_EVENT_BACKEND)""")
INLINE = re.compile(r"(?:skip|skipTest)\((.*)")


def select(root):
    files = []
    for name in discover_test_files(root):
        path = root / name
        if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()) or len(name.splitlines()) != 1:
            raise ValueError("unsafe test path")
        source = path.read_text(encoding="utf-8")
        # Look for the platform guards and inline skip messages without importing tests.
        if (MARK in source.splitlines() or DECORATOR.search(source)
                or any(REASON.search(line) for line in INLINE.findall(source))):
            files.append(name)
    return partition_shards(files, 1)[0]


def audit(report, files):
    cases = list(ElementTree.parse(report).iter("testcase"))
    if not cases:
        raise ValueError("empty Ubuntu report")
    count = 0
    for case in cases:
        skip = case.find("skipped")
        if skip is None or not REASON.search(skip.get("message", "")):
            continue
        count += 1
        name = case.get("file", "")
        if files and name not in files:
            test = case.get("name", "").partition("[")[0]
            raise SystemExit(f"{name}::{test} was skipped on Ubuntu and needs macOS coverage. "
                             f"Add the line '{MARK}' to {name} and push the change.")
    return count


if __name__ == "__main__":
    if len(sys.argv) == 1:
        files = select(Path("."))
        if files:
            print(json.dumps(files))
    else:
        print(audit(sys.argv[1], json.loads(os.environ["MAC_FILES"] or "[]")))
