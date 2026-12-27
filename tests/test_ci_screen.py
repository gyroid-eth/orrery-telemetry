"""The screen replay must not go green when the browser is missing."""
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from scripts.ci_screen import Screen, browser_files, key, partition, reason


def test_shared_browser_helpers(tmp_path):
    (tmp_path / "phone.py").write_text("def cdp(): pytest.skip('requires ORRERY_CDP_URL')")
    (tmp_path / "test_phone.py").write_text("from phone import cdp")
    (tmp_path / "test_sheet.py").write_text("import test_phone as helper")
    (tmp_path / "test_pdf.py").write_text("pytest.importorskip('playwright.sync_api')")
    (tmp_path / "test_unit.py").write_text("import os")
    (tmp_path / "test_server.py").write_text("from phone import serve_reader")
    assert [p.name for p in browser_files(tmp_path)] == [
        "test_pdf.py", "test_phone.py", "test_sheet.py"]


def test_manual_partitions():
    import re
    workflow = Path(__file__).resolve().parents[1] / ".github/workflows/manual-screen.yml"
    text = workflow.read_text()
    assert text.split("on:\n", 1)[1].split("\n\n", 1)[0].strip() == "workflow_dispatch:"
    assert "max-parallel: 3" in text
    for target, total in (("cockpit", 18), ("telemetry", 6)):
        assert re.findall(rf"target: {target}, part: '([^']+)'", text) == [
            f"{i}/{total}" for i in range(1, total + 1)]


@pytest.mark.parametrize("message, expected", [
    ("set ORRERY_TEST_CDP_URL to an existing CDP browser", "cdp"),
    ("ORRERY_CDP_URL is required for the real phone page", "cdp"),
    ("requires CDP", "cdp"),
    ("could not import 'playwright.sync_api': missing", "playwright"),
    ("requires cockpit READ_PLAYER", "assets"),
    ("needs cockpit Demo assets", "assets"),
    ("paired Demo mask script required", "assets"),
    ("ORRERY_GRAPH_EFFECTS_BRIDGE_ROOT must point to the cockpit bridge", "assets"),
    ("node is unavailable", None),
    ("requires macOS", None),
])
def test_skip_reason(message, expected):
    assert reason(message) == expected


def test_disjoint_and_complete(tmp_path):
    ids = {key(str(i)): "cdp" for i in range(17)}
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(ids))
    groups = [partition([path], f"{i}/4") for i in range(1, 5)]
    assert set.union(*groups) == set(ids)
    assert sum(map(len, groups)) == len(ids)
    assert sorted(map(len, groups)) == [4, 4, 4, 5]
    for invalid in ("0/4", "2/1", "1/18", "all"):
        with pytest.raises(pytest.UsageError):
            partition([path], invalid)
    with pytest.raises(pytest.UsageError, match="duplicate"):
        partition([path, path], "1/1")
    credit = tmp_path / "required.json"
    recorder = Screen(None, None, credit)
    recorder.pytest_runtest_logreport(SimpleNamespace(nodeid="0", skipped=False, when="call", passed=True))
    recorder.pytest_sessionfinish(SimpleNamespace(exitstatus=0))
    assert partition([path], "1/1", [credit]) == set(ids) - {key("0")}


def test_save_and_replay(tmp_path):
    path = tmp_path / "manifest.json"
    case = SimpleNamespace(nodeid="tests/test_page.py::test_tab[private]")
    saving = Screen(path, None)
    saving.pytest_runtest_logreport(SimpleNamespace(
        nodeid=case.nodeid, skipped=True, longrepr=("path", 2, "Skipped: requires CDP")))
    saving.pytest_sessionfinish(None)
    assert json.loads(path.read_text()) == {key(case.nodeid): "cdp"}
    replay = Screen(None, partition([path], "1/1"))
    for wrong in ([], [case, case]):
        with pytest.raises(pytest.UsageError):
            replay.pytest_collection_modifyitems(None, wrong)
    dropped = []
    config = SimpleNamespace(hook=SimpleNamespace(pytest_deselected=lambda items: dropped.extend(items)))
    other = SimpleNamespace(nodeid="other")
    items = [other, case]
    replay.pytest_collection_modifyitems(config, items)
    assert items == [case] and dropped == [other]


@pytest.mark.parametrize("passes, skip, code", [(0, False, 1), (1, False, 0), (2, False, 1), (1, True, 1)])
def test_requires_exactly_one_success(passes, skip, code):
    replay = Screen(None, {key("case")})
    for _ in range(passes):
        replay.pytest_runtest_logreport(SimpleNamespace(
            nodeid="case", skipped=False, when="call", passed=True))
    if skip:
        replay.pytest_runtest_logreport(SimpleNamespace(nodeid="case", skipped=True))
    session = SimpleNamespace(exitstatus=0)
    replay.pytest_sessionfinish(session)
    assert session.exitstatus == code


def test_replay_exit_status(tmp_path):
    scripts = Path(__file__).resolve().parents[1] / "scripts"
    page = tmp_path / "test_page.py"
    page.write_text("import pytest\ndef test_tab(): pytest.skip('requires CDP')\n")
    (tmp_path / "conftest.py").write_text(
        f"import sys\nsys.path.insert(0, {str(scripts)!r})\npytest_plugins = ['ci_screen']\n")

    def run(option, expected):
        result = subprocess.run(
            [sys.executable, "-B", "-m", "pytest", "--rootdir=.", "-q", option, page.name],
            cwd=tmp_path, capture_output=True, text=True, timeout=30)
        assert result.returncode == expected, result.stdout + result.stderr

    run("--screen-save=found.json", 0)
    run("--screen-from=found.json", 1)
    page.write_text("def test_tab(): pass\ndef test_not_selected(): assert False\n")
    run("--screen-from=found.json", 0)
    page.write_text("def test_renamed(): pass\n")
    run("--screen-from=found.json", 4)
