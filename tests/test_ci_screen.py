"""A green screen job requires the entire assigned collection to pass."""
from collections import Counter
from pathlib import Path
import json
import subprocess
import sys

import pytest

from scripts import ci_screen as screen


@pytest.mark.parametrize("total", screen.PARTS.values())
def test_partition(total):
    ids = list(map(str, range(101)))
    parts = [screen.partition(ids, i, total) for i in range(1, total + 1)]
    assert Counter(x for group in parts for x in group) == Counter(ids)
    for invalid in (ids[:1], ids + ids):
        with pytest.raises(ValueError):
            screen.partition(invalid, 1, total)


def test_known_drivers_are_listed(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    tests = Path("tests")
    tests.mkdir()
    assert {"tests/test_remote_history_scroll.py", "tests/test_mini_telemetry_pointer.py"} <= set(screen.files("cockpit"))
    assert {"tests/test_mobile_multitouch_and_frame_repel.py", "tests/mobile_reader_browser.py"} <= set(screen.files("telemetry"))
    (tests / "test_new.py").write_text("from mobile_reader_browser import phone\ndef test_new(phone): pass")
    with pytest.raises(SystemExit, match="test_new"):
        screen.files("telemetry")


def test_every_screen_file_here_is_listed(monkeypatch):
    # The screen workflow is started by hand, so a missing name would otherwise
    # surface only when someone needs its result.
    monkeypatch.chdir(Path(__file__).resolve().parents[1])
    assert screen.files("telemetry")


def test_real_collection_and_replay(tmp_path):
    scripts = Path(screen.__file__).parent
    (tmp_path / "tests").mkdir()
    (tmp_path / "ci_screen.py").write_bytes((scripts / "ci_screen.py").read_bytes())
    (tmp_path / "ci_screen_telemetry.txt").write_text("mobile_reader_browser")
    page = tmp_path / "tests/mobile_reader_browser.py"
    original = "import pytest\n" + "".join(f"def test_tab_{i}(): pass\n" for i in range(6))
    page.write_text(original)
    manifest = tmp_path / "ids.json"

    def run(mode, ok):
        result = subprocess.run([sys.executable, "-B", "ci_screen.py", "telemetry", manifest.name, mode],
                                cwd=tmp_path, capture_output=True, text=True, timeout=30)
        assert (result.returncode == 0) == ok, result.stdout + result.stderr
        return result.stdout + result.stderr

    run("collect", True)
    ids = json.loads(manifest.read_text())
    assert len(ids) == 6
    assert [job["webkit"] for job in json.loads(manifest.with_suffix(".jobs").read_text())] == [False] * 6
    page.write_text(original.replace("import pytest\n", "import pytest\n@pytest.fixture\ndef webkit(): pass\n")
                    .replace("test_tab_2()", "test_tab_2(webkit)"))
    run("collect", True)
    needs = [job["part"] for job in json.loads(manifest.with_suffix(".jobs").read_text()) if job["webkit"]]
    assert needs == [ids.index(screen.digest("tests/mobile_reader_browser.py::test_tab_2")) + 1]
    page.write_text(original)
    run("1", True)
    page.write_text(original.replace("pass", "pytest.skip('unfamiliar message')"))
    assert "unfamiliar message" in run("1", False)
    page.write_text(original.replace("tab_3", "renamed"))
    run("1", False)
    page.write_text(original)
    manifest.write_text(json.dumps(ids + ids[:1]))
    run("1", False)
    manifest.write_text(json.dumps(ids[:-1]))
    run("1", False)
