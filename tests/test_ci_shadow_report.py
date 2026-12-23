import json
import os
import re
import subprocess
import textwrap
from pathlib import Path
from xml.etree import ElementTree

import pytest

from scripts import ci_shadow_report, ci_test_scope


def test_public_results_omit_private_junit_fields_and_parameter_values(tmp_path, capsys):
    report = tmp_path / "full.xml"
    report.write_text(
        '<testsuite hostname="private"><properties><property value="private"/></properties>'
        '<testcase file="tests/test_a.py" classname="tests.test_a" name="test_x[private]" time="1.25">'
        '<failure message="private">private</failure><system-out>private</system-out></testcase>'
        '<testcase file="tests/test_a.py" classname="tests.test_a" name="test_x[other]">'
        '<skipped message="private"/></testcase>'
        '<testcase name="private/path" classname="/private"><error>private</error></testcase>'
        '<testcase name="test_ok" classname="tests.test_b"/></testsuite>'
    )
    assert ci_shadow_report.main("--public-results", str(report)) == 0
    raw = capsys.readouterr().out
    assert "private" not in raw and "other" not in raw
    rows = json.loads(raw)
    assert rows == ci_shadow_report.public_results(report)
    assert all(set(row) == {"name", "status", "seconds"} for row in rows)
    assert [row["status"] for row in rows] == ["failed", "skipped", "failed", "passed"]
    assert rows[0]["seconds"] == 1.25
    assert rows[0]["name"].startswith("tests.test_a.test_x[")
    assert rows[0]["name"] != rows[1]["name"]
    assert rows[2]["name"].startswith("case[")


@pytest.mark.parametrize("xml", ['<testsuite/>', '<testcase time="invalid"/>', '<bad'])
def test_public_results_reject_incomplete_or_invalid_input(tmp_path, xml):
    path = tmp_path / "full.xml"
    path.write_text(xml)
    assert ci_shadow_report.main("--public-results", str(path)) == 1


@pytest.mark.parametrize("signal", [
    "FSEvents", "launchctl", "libproc", "ACLs", "Bash 3.2", "NFD",
    "sys.platform", "Darwin", "platform.system()", "os.uname()",
])
def test_macos_shadow_keeps_platform_markers(signal):
    assert ci_shadow_report.OS_MARKER.search(signal)


def test_macos_shadow_reports_only_executed_outside_failures(tmp_path):
    (tmp_path / "test_platform.py").write_text("import sys\nif sys.platform == 'darwin': pass")
    (tmp_path / "test_launchd.py").write_text("")
    (tmp_path / "test_text.py").write_text("assert 1")
    full = tmp_path / "full.xml"
    full.write_text(
        '<testsuite time="3">'
        '<testcase file="test_platform.py" classname="p" name="native"><failure/></testcase>'
        '<testcase file="test_launchd.py" classname="p" name="service"/>'
        '<testcase file="test_text.py" classname="t" name="off"><skipped/></testcase>'
        '<testcase file="test_text.py" classname="t" name="passed"/>'
        '<testcase file="test_text.py" classname="t" name="broken[&lt;x&gt;]"/>'
        '<testcase file="test_text.py" classname="t" name="broken[&lt;x&gt;]"><error/></testcase>'
        '<testcase classname="m" name="missing"><failure/></testcase>'
        '<testcase file="gone.py" classname="m" name="gone"/>'
        '</testsuite>'
    )
    result = ci_shadow_report.macos_shadow(full, tmp_path)
    assert "| OS marker | 2 | 1 |" in result
    assert "| No marker | 2 | 1 |" in result
    assert "| Unknown file | 2 | 1 |" in result
    assert "outside the proposed macOS selection: 1" in result
    assert "test_text.py::t::broken[&lt;x&gt;]" in result
    assert "::native" not in result and "::missing" not in result


def test_expanded_shadow_uses_one_hop_across_shards_and_keeps_unknowns_separate(tmp_path):
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_platform.py").write_text("import sys; sys.platform")
    files = {
        "consumer": "from tests.test_platform import helper",
        "mention": "# test_platform.py",
        "indirect": "import test_consumer",
        "fresh_start": "",
        "spawn_child_retry": "",
        "codex_hook_setup": "",
        "mail_p2_health_watchdog": "",
        "codex_reservation_guard": "",
    }
    suite = ElementTree.Element("testsuite", time="1")
    for name, text in files.items():
        (tests / f"test_{name}.py").write_text(text)
    for name in [*files, "missing"]:
        case = ElementTree.SubElement(suite, "testcase", file=f"tests/test_{name}.py",
                                      classname="suite", name="<broken>")
        ElementTree.SubElement(case, "failure")
    full = tmp_path / "full.xml"
    ElementTree.ElementTree(suite).write(full)
    result = ci_shadow_report.macos_shadow(full, tmp_path)
    assert "outside the proposed macOS selection: 8" in result
    assert "| Unknown file | 1 | 1 |" in result
    assert "Executed cases outside the expanded macOS selection: 1" in result
    _, tail = result.split("Full-run failures outside the expanded macOS selection: 1")
    assert "test_indirect.py::suite::&lt;broken&gt;" in tail
    assert tail.count("::suite::") == 1


def test_macos_shadow_is_advisory_on_pass_and_failure(tmp_path, capsys):
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/tests.yml").read_text()
    block = workflow.split("- name: Report proposed macOS file selection", 1)[1].split("\n\n", 1)[0]
    assert "(github.event_name == 'pull_request' || github.event_name == 'push') && matrix.shard" in block
    assert "steps.full.outcome == 'success' || steps.full.outcome == 'failure'" in block
    assert 'continue-on-error: true' in block
    assert '--macos-files "$RUNNER_TEMP/ci-full.xml"' in block
    assert ci_shadow_report.main("--macos-files", str(tmp_path / "missing.xml")) == 1
    assert "unavailable" in capsys.readouterr().out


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
    block = concurrency.split("group: >-\n", 1)[1].split("  cancel-in-progress:", 1)[0]
    pr_group, non_pr_group = block.split("|| format(", 1)
    # A new PR push cancels the old run regardless of the shadow setting.
    assert mode not in pr_group
    assert f"{mode}) }}}}" in non_pr_group


@pytest.fixture
def verify_selected_jobs(tmp_path):
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/tests.yml").read_text()
    plan = workflow.split("\n  test-plan:\n", 1)[1]
    assert "    name: ${{ github.event.pull_request.draft && 'draft - tests deferred' || 'selected tests passed' }}\n" in plan
    assert "    if: ${{ always() && !github.event.pull_request.draft }}\n" in plan
    assert "      EVENT: ${{ github.event_name }}\n" in plan
    dependencies = re.search(r"^    needs: \[([^]]+)\]", plan, re.MULTILINE)[1].split(", ")
    for variable, job in (
        ("MACOS_311", "tests-py311"), ("MACOS_312", "tests"), ("MACOS_314", "tests-py314"),
        ("UBUNTU", "ubuntu-full"), ("BROWSER", "mobile-reader-browser"),
    ):
        assert job in dependencies
        assert f"      {variable}: ${{{{ needs.{job}.result }}}}\n" in plan
    script = plan.split("        run: |\n", 1)[1]

    def verify(event, *, scope="all", shadow="false", other="success", browser=None, **lane_results):
        return subprocess.run(
            ["bash", "-eu", "-o", "pipefail", "-c", textwrap.dedent(script)],
            env={
                **os.environ,
                "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
                "EVENT": event,
                "SCOPE": scope,
                "SHADOW": shadow,
                "DOCS": "success",
                "UBUNTU": "success" if event == "pull_request" and scope != "docs" else "skipped",
                "MAC_FILES": "",
                "COUNTS": "{}",
                "MACOS_311": "skipped",
                "MACOS_312": "success",
                "MACOS_314": "skipped",
                "BROWSER": other if browser is None else browser,
                **dict.fromkeys(("WINDOWS", "SECRET", "PANE", "WATCHER"), other),
                **lane_results,
            },
            capture_output=True,
            text=True,
        )

    return verify


@pytest.mark.parametrize(("event", "scope", "shadow", "macos", "other", "expected"), [
    ("push", "all", "false", "success", "success", 0),
    ("push", "all", "false", "failure", "success", 1),
    ("push", "all", "false", "cancelled", "success", 1),
    ("push", "all", "false", "skipped", "success", 1),
    ("pull_request", "all", "false", "success", "success", 0),
    ("pull_request", "docs", "false", "skipped", "skipped", 0),
    # Documentation never uses shadow mode, so this combination is not a plan.
    ("pull_request", "docs", "true", "success", "success", 1),
    ("pull_request", "docs", "true", "failure", "success", 1),
])
def test_required_check_preserves_pr_and_push_scope(verify_selected_jobs, event, scope, shadow, macos, other, expected):
    result = verify_selected_jobs(event, scope=scope, shadow=shadow, other=other, MACOS_312=macos)
    assert result.returncode == expected
    assert f"3.11=skipped 3.12={macos} 3.14=skipped" in result.stdout


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out", "skipped", ""])
def test_required_check_rejects_unsuccessful_pr_jobs(verify_selected_jobs, conclusion):
    for job in ("UBUNTU", "MACOS_312"):
        assert verify_selected_jobs("pull_request", **{job: conclusion}).returncode == 1
    assert verify_selected_jobs("pull_request", scope="dashboard", browser=conclusion).returncode == 1


def test_browser_job_follows_existing_documentation_and_quota_scopes(verify_selected_jobs):
    assert verify_selected_jobs(
        "pull_request", scope="quota", other="skipped", WINDOWS="success", browser="success",
    ).returncode == 1
    assert verify_selected_jobs(
        "pull_request", scope="quota", other="skipped", WINDOWS="success", browser="skipped",
    ).returncode == 0
    assert verify_selected_jobs(
        "pull_request", scope="quota", shadow="true", browser="skipped",
    ).returncode == 1
    assert verify_selected_jobs("pull_request", scope="quota", shadow="true").returncode == 0


@pytest.mark.parametrize("event", ["pull_request", "push"])
@pytest.mark.parametrize("job", ["MACOS_311", "MACOS_314"])
def test_required_check_expects_compatibility_jobs_to_skip_on_pr_and_push(verify_selected_jobs, event, job):
    assert verify_selected_jobs(event, **{job: "success"}).returncode == 1


@pytest.mark.parametrize("event", ["schedule", "workflow_dispatch"])
def test_required_check_accepts_three_successful_macos_jobs(verify_selected_jobs, event):
    result = verify_selected_jobs(event, MACOS_311="success", MACOS_314="success")
    assert result.returncode == 0
    assert "3.11=success 3.12=success 3.14=success" in result.stdout


@pytest.mark.parametrize("event", ["schedule", "workflow_dispatch"])
@pytest.mark.parametrize("job", ["MACOS_311", "MACOS_312", "MACOS_314"])
@pytest.mark.parametrize("conclusion", ["cancelled", "skipped", "failure"])
def test_required_check_rejects_one_unsuccessful_macos_job(verify_selected_jobs, event, job, conclusion):
    macos_results = {"MACOS_311": "success", "MACOS_312": "success", "MACOS_314": "success"}
    macos_results[job] = conclusion
    assert verify_selected_jobs(event, **macos_results).returncode == 1


@pytest.mark.parametrize("event", ["schedule", "workflow_dispatch"])
def test_required_check_rejects_a_narrowed_scope_for_the_compatibility_jobs(verify_selected_jobs, event):
    result = verify_selected_jobs(
        event, scope="docs", other="skipped", MACOS_311="success", MACOS_312="skipped", MACOS_314="success",
    )
    assert result.returncode == 1

def test_pr_selection_summary(verify_selected_jobs, tmp_path):
    counts = json.dumps({f"cases_{i}": str(i) for i in range(1, 5)})
    assert verify_selected_jobs("pull_request", MAC_FILES='["a.py", "b.py"]', COUNTS=counts).returncode == 0
    assert "2 files, 10 macOS-related Ubuntu skips" in (tmp_path / "summary").read_text()
