"""Collect the listed files once, then require exactly one pass per assigned ID."""
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import sys

import pytest

PARTS = {"cockpit": 18, "telemetry": 6}
# Four non-screen cases mixed into the Linux files need macOS or a case-insensitive disk.
OTHER_OS = {
    "tests/test_pdf_links.py::test_the_reader_gives_only_web_links_and_places_in_the_document",
    "tests/test_markdown_wikilinks.py::test_home_directory_never_becomes_a_document_scope[True]",
    *("tests/test_markdown_wikilinks.py::test_macos_data_volume_never_becomes_a_document_scope"
      f"[/System/Volumes/{name}]" for name in ("Data", "dATA")),
}


def files(target):
    names = Path(__file__).with_name(f"ci_screen_{target}.txt").read_text().split()
    # Flag common new page drivers and shared fixture imports for review.
    driver = re.compile(r"CDP_URL|Page\.navigate|Runtime\.evaluate|playwright\.sync_api|chromium_tabs|"
                        r"chrome_command\(|shutil\.which\(['\"]chromium|(?:from|import) (?:"
                        + "|".join(map(re.escape, names)) + r")\b")
    helpers = {"test_ci_screen", "test_ci_mobile_reader_browser", "test_test_browser_script",
               # Opt-in paired Cockpit run with a private HOME and tmux server.
               "test_pending_flow",
               "test_claude_chrome_local_browser", "test_ego_browser",
               "test_chromium_startup", "test_browser_fixture_startup", "test_browser_launch_keychain"}
    paths = [f"tests/{name}.py" for name in names]
    missing = [p for p in Path("tests").rglob("*.py") if p.stem not in helpers and p.as_posix() not in paths
               and "def test_" in (source := p.read_text(encoding="utf-8"))
               and (p.stem.endswith("_browser") or driver.search(source))]
    if missing or len(names) != len(set(names)):
        raise SystemExit(f"Review duplicate entries or unlisted screen files for {target}: {missing}")
    return paths


def digest(nodeid):
    return hashlib.sha256(nodeid.encode()).hexdigest()


def partition(ids, part, total):
    if len(ids) != len(set(ids)) or not 1 <= part <= total <= len(ids):
        raise ValueError("duplicate IDs or invalid/empty screen partition")
    return sorted(ids)[part - 1::total]


class Screen:
    def __init__(self, expected=None):
        self.expected = expected
        self.passed = Counter()
        self.skipped = []

    def pytest_collectreport(self, report):
        if report.skipped:
            self.skipped.append(report.nodeid)

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, items, config):
        self.cases = {digest(i.nodeid): i.nodeid for i in items if i.nodeid not in OTHER_OS}
        if len(self.cases) != sum(i.nodeid not in OTHER_OS for i in items):
            raise pytest.UsageError("duplicate screen IDs")
        self.webkit = {digest(i.nodeid) for i in items
                       if "webkit" in i.fixturenames or "[webkit-" in i.nodeid}
        if self.expected is None:
            return
        kept, rest = [], []
        for item in items:
            (kept if digest(item.nodeid) in self.expected else rest).append(item)
        config.hook.pytest_deselected(items=rest)
        items[:] = kept

    def pytest_runtest_logreport(self, report):
        if report.skipped:
            self.skipped.append(report.nodeid)
        elif report.when == "call" and report.passed:
            self.passed[digest(report.nodeid)] += 1


def main(target, path, mode):
    paths = files(target)
    collecting = mode == "collect"
    ids = [] if collecting else json.loads(path.read_text())
    screen = Screen(None if collecting else set(partition(ids, int(mode), PARTS[target])))
    options = ["--collect-only", "-qq"] if collecting else ["-q", "-rs", "--durations=10", "--tb=short", "--timeout=300"]
    status = pytest.main(["--rootdir=.", *options, *paths], plugins=[screen])
    if status or screen.skipped:
        raise SystemExit(f"pytest exit {status}, skipped {screen.skipped}")
    if collecting:
        if set(paths) != {name.split("::")[0] for name in screen.cases.values()}:
            raise SystemExit("a listed file collected no screen cases")
        path.write_text(json.dumps(sorted(screen.cases)))
        jobs = [dict(target=target, part=i, webkit=bool(screen.webkit.intersection(
            partition(screen.cases, i, PARTS[target])))) for i in range(1, PARTS[target] + 1)]
        print(target, len(screen.cases), "cases")
        path.with_suffix(".jobs").write_text(json.dumps(jobs))
    elif set(ids) != screen.cases.keys() or screen.passed != Counter(screen.expected):
        raise SystemExit("collection changed or assigned tests did not pass exactly once")


if __name__ == "__main__":
    main(sys.argv[1], Path(sys.argv[2]), sys.argv[3])
