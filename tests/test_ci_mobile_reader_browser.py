from pathlib import Path
from xml.etree import ElementTree

import pytest

from scripts.ci_mobile_reader_browser import NODE_IDS, verify_report


CASES = tuple(
    (f"tests.{Path(filename).stem}", name)
    for filename, name in (node_id.split("::", 1) for node_id in NODE_IDS)
)


def write_report(path, cases=CASES, outcome=None):
    suite = ElementTree.Element("testsuite")
    for classname, name in cases:
        ElementTree.SubElement(suite, "testcase", classname=classname, name=name)
    if outcome:
        ElementTree.SubElement(suite[-1], outcome)
    ElementTree.ElementTree(suite).write(path)


def test_browser_workflow_runs_and_uploads_the_required_cases():
    path = Path(__file__).resolve().parents[1] / ".github/workflows/tests.yml"
    workflow = path.read_text()
    job = workflow.split("\n  mobile-reader-browser:\n", 1)[1].split("\n  tests:\n", 1)[0]
    assert "    needs: docs\n" in job
    assert (
        "    if: ${{ !cancelled() && ((needs.docs.outputs.scope != 'docs' && "
        "needs.docs.outputs.scope != 'quota') || needs.docs.outputs.shadow == 'true') }}\n"
    ) in job
    assert "- uses: actions/setup-node@v4" in job
    assert 'export ORRERY_TEST_CDP_URL="${cdp#ORRERY_TEST_CDP_URL=}"' in job
    assert 'export ORRERY_CDP_URL="$ORRERY_TEST_CDP_URL"' in job
    assert 'python -m scripts.ci_mobile_reader_browser "$RUNNER_TEMP/required-browser.xml"' in job
    assert "          path: ${{ runner.temp }}/required-browser.xml\n" in job
    assert "          if-no-files-found: error\n" in job
    assert "          overwrite: true\n" in job


def test_report_accepts_the_exact_required_cases_in_any_order(tmp_path):
    assert len(CASES) == len(set(CASES)) == 15
    assert {filename for filename, _ in CASES if not filename.startswith("tests.test_mobile_")} == {
        "tests.mobile_reader_browser",
        "tests.test_dashboard_help_map",
        "tests.test_dashboard_mail_markdown",
        "tests.test_live_effort_harnesses",
    }
    report = tmp_path / "required-browser.xml"
    write_report(report, reversed(CASES))
    verify_report(report)


@pytest.mark.parametrize("cases", [
    (),
    CASES[:-1],
    CASES[:-1] + (CASES[0],),
    CASES[:-1] + ((CASES[-1][0], CASES[-1][1] + "[unexpected]"),),
    CASES[:-1] + (("tests.other_module", CASES[-1][1]),),
])
def test_report_rejects_missing_duplicate_or_unexpected_ids(tmp_path, cases):
    report = tmp_path / "required-browser.xml"
    write_report(report, cases)
    with pytest.raises(ValueError, match="Required browser test IDs differ"):
        verify_report(report)


@pytest.mark.parametrize("outcome", ["skipped", "failure", "error"])
def test_report_requires_each_case_to_succeed(tmp_path, outcome):
    report = tmp_path / "required-browser.xml"
    write_report(report, outcome=outcome)
    with pytest.raises(ValueError, match=f"reported {outcome}"):
        verify_report(report)


def test_report_rejects_missing_or_invalid_xml(tmp_path):
    report = tmp_path / "required-browser.xml"
    with pytest.raises(FileNotFoundError):
        verify_report(report)
    report.write_text("<testsuite>")
    with pytest.raises(ElementTree.ParseError):
        verify_report(report)
