import os
import re
import subprocess
import textwrap
from pathlib import Path
from xml.etree import ElementTree

import pytest

from scripts import ci_shadow_report, ci_test_scope


def test_shadow_reports_omitted_failure_separately_from_a_changed_result(tmp_path):
    selected, full = (tmp_path / name for name in ("selected.xml", "full.xml"))
    selected.write_text(
        '<testsuites><testsuite time="1.2">'
        '<testcase classname="tests.example" name="matched"/>'
        '</testsuite></testsuites>',
    )
    full.write_text(
        '<testsuites><testsuite time="5.6">'
        '<testcase classname="tests.example" name="matched"><error/></testcase>'
        '<testcase classname="tests.example" name="omitted"><failure/></testcase>'
        '</testsuite></testsuites>',
    )
    summary = ci_shadow_report.summarize(selected, full)
    assert "| Selected | 1 | 0 | 1.20 |" in summary
    assert "| Full | 2 | 2 | 5.60 |" in summary
    assert "Full-run failures outside the selection: 1" in summary
    assert "Full-run failures with a different selected result: 1" in summary


def test_shadow_excludes_skips_and_preserves_teardown_errors(tmp_path):
    selected, full = (tmp_path / name for name in ("selected.xml", "full.xml"))
    selected.write_text(
        '<testsuite time="1.2">'
        '<testcase classname="tests.example" name="teardown"><skipped/></testcase>'
        '</testsuite>',
    )
    full.write_text(
        '<testsuite time="5.6">'
        '<testcase classname="tests.example" name="teardown"><skipped/><error/></testcase>'
        '<testcase classname="tests.example" name="not_run"><skipped/></testcase>'
        '</testsuite>',
    )
    summary = ci_shadow_report.summarize(selected, full)
    assert "| Selected | 0 | 0 | 1.20 |" in summary
    assert "| Full | 1 | 1 | 5.60 |" in summary
    assert "Full-run failures outside the selection: 1" in summary
    assert "Full-run failures with a different selected result: 0" in summary


def test_shadow_missing_report_is_reported_as_unavailable(tmp_path, capsys):
    missing = str(tmp_path / "missing.xml")
    assert ci_shadow_report.main(missing, missing) == 1
    assert "comparison unavailable" in capsys.readouterr().out


def test_new_area_report_excludes_unrun_cases_and_keeps_omitted_failures(tmp_path):
    root = Path(__file__).resolve().parents[1]
    scope = ci_test_scope.SCOPE_FOR_PATH[b"dashboard/chrome_readiness.py"]
    consumer = "tests/test_chrome_readiness.py"
    outside = "tests/test_human_wait.py"
    paths = ci_test_scope.selected_paths(scope, root)
    assert consumer in paths and outside not in paths

    def write_report(filename, cases):
        suite = ElementTree.Element("testsuite", time="1.0")
        for file, name, outcome in cases:
            case = ElementTree.SubElement(suite, "testcase", file=file, classname=Path(file).stem, name=name)
            if outcome:
                ElementTree.SubElement(case, outcome)
        report = tmp_path / filename
        ElementTree.ElementTree(suite).write(report)
        return report

    selected = write_report("selected.xml", [
        (consumer, "readiness", None), (consumer, "platform_only", "skipped"),
    ])
    full = write_report("full.xml", [
        (consumer, "readiness", "error"), (consumer, "platform_only", "skipped"),
        (outside, "wait", "failure"),
    ])
    summary = ci_shadow_report.summarize(selected, full)
    assert "| Selected | 1 | 0 | 1.00 |" in summary
    assert "Full-run failures outside the selection: 1" in summary
    assert "Full-run failures with a different selected result: 1" in summary


def test_workflow_queue_and_classifier_share_shadow_mode():
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/tests.yml").read_text()
    concurrency, jobs = workflow.split("\njobs:\n", 1)
    mode, = re.findall(r"CI_MODE: \$\{\{ (.*?) \}\}", jobs)
    assert mode == "vars.ORRERY_CI_SHADOW == 'off' && 'selected' || 'shadow'"
    assert f"{mode}) }}}}" in concurrency


@pytest.mark.parametrize(("scope", "shadow", "macos", "other", "expected"), [
    ("all", "false", "success", "success", 0),
    ("all", "false", "failure", "success", 1),
    ("all", "false", "cancelled", "success", 1),
    ("all", "false", "skipped", "success", 1),
    ("docs", "false", "skipped", "skipped", 0),
    ("docs", "true", "success", "success", 0),
    ("docs", "true", "failure", "success", 1),
])
def test_required_check_uses_the_macos_matrix_result(scope, shadow, macos, other, expected, tmp_path):
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/tests.yml").read_text()
    plan = workflow.split("\n  test-plan:\n", 1)[1]
    assert "    name: selected tests passed\n" in plan
    assert "tests" in re.search(r"^    needs: \[([^]]+)\]", plan, re.MULTILINE)[1].split(", ")
    assert "      MACOS: ${{ needs.tests.result }}\n" in plan
    script = plan.split("        run: |\n", 1)[1]

    result = subprocess.run(
        ["bash", "-eu", "-o", "pipefail", "-c", textwrap.dedent(script)],
        env={
            **os.environ,
            "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
            "SCOPE": scope,
            "SHADOW": shadow,
            "DOCS": "success",
            "MACOS": macos,
            **dict.fromkeys(("WINDOWS", "SECRET", "PANE", "WATCHER"), other),
        },
        capture_output=True,
    )
    assert result.returncode == expected
    assert f"macOS={macos}".encode() in result.stdout
