"""Record missing browser cases on Linux and replay a partition by exact node ID.

Put the directory containing this plugin on PYTHONPATH. Run from bridge/
for the cockpit or the repository root for telemetry. For example:

    pytest --rootdir=. -p ci_screen --screen-save=missed.json tests
    pytest --rootdir=. -p ci_screen --screen-credit=done.json @required.ids
    pytest --rootdir=. -p ci_screen --screen-from=missed.json \
        --screen-covered=done.json --screen-part=1/4 tests

Keep the same revision, working directory and rootdir. Pytest may otherwise
infer a different root from existing manifest paths. Pass --screen-from once
per source shard. Credit only successful browser jobs. Start a private browser
before replay and export both CDP URLs. Files contain no test arguments.
"""
import ast
from collections import Counter
import hashlib
import json
from pathlib import Path
import re

import pytest


def browser_files(directory):
    """Include tests using a shared phone/CDP fixture, even via another test."""
    dependencies = {}
    screens = set()
    for path in sorted(directory.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        imports = dependencies[path.stem] = set()
        for node in ast.walk(ast.parse(source, filename=str(path))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr in ("skip", "skipif", "importorskip"):
                    labels = [*node.args, *(kw.value for kw in node.keywords if kw.arg == "reason")]
                    if any(isinstance(arg, ast.Constant) and isinstance(arg.value, str)
                           and (reason(arg.value) or arg.value == "playwright.sync_api") for arg in labels):
                        screens.add(path.stem)
            if isinstance(node, ast.ImportFrom):
                # These transport helpers do not require a shared CDP browser.
                if all(alias.name in {"_WebSocket", "serve_reader"} for alias in node.names):
                    continue
                imports.add((node.module or "").split(".")[-1])
            if isinstance(node, ast.Import) or (isinstance(node, ast.ImportFrom) and node.module == "tests"):
                imports.update(alias.name.split(".")[-1] for alias in node.names)
    while more := {name for name, refs in dependencies.items() if refs & screens} - screens:
        screens.update(more)
    return sorted(directory / (name + ".py") for name in screens if name.startswith("test_"))


def key(nodeid):
    return hashlib.sha256(nodeid.encode()).hexdigest()


def reason(message):
    if re.search(r"\b(?:ORRERY_(?:TEST_)?CDP_URL|CDP)\b|needs test browser", message, re.I):
        return "cdp"
    if "could not import 'playwright.sync_api'" in message:
        return "playwright"
    if any(word in message for word in ("paired cockpit", "paired desktop", "paired Demo", "cockpit Demo assets",
                                        "requires cockpit READ_PLAYER", "ORRERY_DEMO_BRIDGE_ROOT",
                                        "ORRERY_GRAPH_EFFECTS_BRIDGE_ROOT",
                                        "set VISUAL_BRIDGE", "needs Demo")):
        return "assets"
    return None


def partition(paths, part, covered=()):
    match = re.fullmatch(r"([1-9][0-9]*)/([1-9][0-9]*)", part)
    if not match:
        raise pytest.UsageError("expected --screen-part INDEX/COUNT (one-based)")
    index, count = map(int, match.groups())
    ids = set()
    for path in paths:
        rows = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(rows, dict) or any(not re.fullmatch("[a-f0-9]{64}", k)
                                             or v not in ("assets", "cdp", "playwright")
                                             for k, v in rows.items()):
            raise pytest.UsageError("invalid screen manifest")
        if ids.intersection(rows):
            raise pytest.UsageError("duplicate screen IDs across manifests")
        ids.update(rows)
    for path in covered:
        done = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(done, list) or any(
            not isinstance(k, str) or not re.fullmatch("[a-f0-9]{64}", k) for k in done
        ):
            raise pytest.UsageError("invalid screen coverage")
        ids.difference_update(done)
    if not index <= count <= len(ids):
        raise pytest.UsageError("invalid or empty screen partition")
    return set(sorted(ids)[index - 1::count])


def pytest_addoption(parser):
    group = parser.getgroup("screen")
    group.addoption("--screen-save", type=Path)
    group.addoption("--screen-credit", type=Path)
    group.addoption("--screen-covered", action="append", default=[])
    group.addoption("--screen-from", action="append", default=[])
    group.addoption("--screen-part", default="1/1")


def pytest_configure(config):
    save, sources = config.option.screen_save, config.option.screen_from
    credit, covered = config.option.screen_credit, config.option.screen_covered
    if not sources and (covered or config.option.screen_part != "1/1"):
        raise pytest.UsageError("screen partition options require --screen-from")
    if not (save or sources or credit):
        return
    if credit and (save or sources):
        raise pytest.UsageError("--screen-credit is a separate run")
    if sources and (save or getattr(config.option, "numprocesses", None)):
        raise pytest.UsageError("replay needs one serial pytest process and no --screen-save")
    if not hasattr(config, "workerinput"):
        selected = partition(sources, config.option.screen_part, covered) if sources else None
        config.pluginmanager.register(Screen(save, selected, credit))


class Screen:
    def __init__(self, save, selected, credit=None):
        self.save = save
        self.credit = credit
        self.selected = selected
        self.missed = {}
        self.passed = Counter()
        self.skipped = False

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, config, items):
        if self.selected is None:
            return
        kept, rest = [], []
        for item in items:
            (kept if key(item.nodeid) in self.selected else rest).append(item)
        if Counter(key(item.nodeid) for item in kept) != Counter(self.selected):
            raise pytest.UsageError("screen IDs missing or collected twice on this checkout")
        config.hook.pytest_deselected(items=rest)
        items[:] = kept

    def pytest_runtest_logreport(self, report):
        if report.skipped:
            self.skipped = True
            if self.save:
                detail = report.longrepr
                category = reason(str(detail[2] if isinstance(detail, tuple) else detail))
                if category:
                    self.missed[key(report.nodeid)] = category
        elif not self.save and report.when == "call" and report.passed:
            self.passed[key(report.nodeid)] += 1

    def pytest_sessionfinish(self, session):
        if self.save:
            self.save.write_text(json.dumps(self.missed, sort_keys=True) + "\n", encoding="utf-8")
        elif self.credit:
            if not session.exitstatus:
                self.credit.write_text(json.dumps(sorted(self.passed)) + "\n", encoding="utf-8")
        elif not session.exitstatus and (self.skipped or self.passed != Counter(self.selected)):
            session.exitstatus = pytest.ExitCode.TESTS_FAILED


if __name__ == "__main__":
    for candidate in browser_files(Path("tests")):
        print(candidate)
