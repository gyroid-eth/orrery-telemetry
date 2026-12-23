"""Exercise the actual selection step and its fail-open-to-full branch."""
import json
import os
from pathlib import Path
import subprocess
import textwrap

import pytest

from scripts import ci_macos

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("scenario", ["empty", "error", "rollout", "selected"])
def test_plan(tmp_path, scenario):
    source = (ROOT / ".github/workflows/tests.yml").read_text().split("id: mac\n", 1)[1]
    script = source.split("        run: |\n", 1)[1].split("\n      - ", 1)[0]
    test = tmp_path / "tests/test_sample.py"
    test.parent.mkdir()
    test.write_text("pytest.mark.skipif" + "(sys.platform != 'darwin')" if scenario != "empty" else "")
    if scenario == "error":
        test.write_bytes(b"\xff")
    output = tmp_path / "outputs"
    output.touch()
    summary = tmp_path / "summary"
    git = "git() { return " + ("1" if scenario == "rollout" else "0") + "; }\n"
    subprocess.run(["bash", "-eu", "-c", git + textwrap.dedent(script)], check=True, cwd=tmp_path,
                   env={**os.environ, "BASE": "base", "PYTHONPATH": str(ROOT),
                        "GITHUB_OUTPUT": str(output), "GITHUB_STEP_SUMMARY": str(summary)})
    if scenario == "selected":
        assert json.loads(output.read_text().removeprefix("files=")) == ["tests/test_sample.py"]
    else:
        assert not output.read_text() and "all four shards" in summary.read_text()


def test_missing_file_and_explicit_opt_in(tmp_path):
    report = tmp_path / "report.xml"
    report.write_text('<testsuite><testcase file="tests/test_a.py" name="test_a[secret]">'
                      '<skipped message="requires macOS"/></testcase></testsuite>')
    with pytest.raises(SystemExit) as exc:
        ci_macos.audit(report, ["tests/test_b.py"])
    assert ci_macos.MARK in str(exc.value) and "tests/test_a.py" in str(exc.value)
    assert "secret" not in str(exc.value)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_a.py").write_text(ci_macos.MARK + "\n")
    files = ci_macos.select(tmp_path)
    assert files == ["tests/test_a.py"] and ci_macos.audit(report, files) == 1
