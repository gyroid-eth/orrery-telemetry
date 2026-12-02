"""Only queued tests for the same workflow inputs share a group."""

import re
from pathlib import Path


def test_daily_and_manual_runs_add_independent_macos_jobs():
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/tests.yml").read_text()
    triggers = workflow.split("\non:\n", 1)[1].split("\nconcurrency:\n", 1)[0]
    assert re.findall(r"^  (\w+):$", triggers, re.MULTILINE) == [
        "push", "pull_request", "schedule", "workflow_dispatch",
    ]
    assert "  push:\n    branches: [master]\n" in triggers
    assert re.findall(r"^    - cron: '([^']+)'", triggers, re.MULTILINE) == ["17 18 * * *"]

    jobs_text = workflow.split("\njobs:\n", 1)[1]
    blocks = re.split(r"^  ([\w-]+):\n", jobs_text, flags=re.MULTILINE)[1:]
    jobs = dict(zip(blocks[::2], blocks[1::2]))
    primary = jobs["tests"]
    assert "    if: ${{ !cancelled() && (needs.docs.outputs.scope != 'docs' || needs.docs.outputs.shadow == 'true') }}\n" in primary
    assert "    steps: &macos_steps\n" in primary
    assert "          python-version: ${{ env.PYTHON_VERSION }}\n" in primary

    for job_id, version in (("tests", "3.12"), ("tests-py311", "3.11"), ("tests-py314", "3.14")):
        job = jobs[job_id]
        assert f"    name: tests (python {version})\n" in job
        assert "    needs: docs\n" in job
        assert "    runs-on: macos-latest\n" in job
        assert f'      PYTHON_VERSION: "{version}"\n' in job
        assert "    strategy:" not in job
        if job_id != "tests":
            assert "    if: ${{ github.event_name == 'schedule' || github.event_name == 'workflow_dispatch' }}\n" in job
            assert "    steps: *macos_steps\n" in job


def test_queue_key_preserves_running_tests_and_distinguishes_revisions():
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/tests.yml").read_text()
    block, jobs = workflow.split("\nconcurrency:\n", 1)[1].split("\njobs:\n", 1)
    assert re.search(r"^  cancel-in-progress: false$", block, re.MULTILINE)

    group, = re.findall(r"\$\{\{\s*format\('([^']+)',\s*(.*?)\)\s*\}\}", block, re.DOTALL)
    template, arguments = group
    inputs = [part.strip() for part in arguments.split(",")]
    assert inputs[:6] == [
        "github.workflow",
        "github.event_name",
        "github.ref",
        "github.sha",
        "github.event.pull_request.base.sha || github.event.before || 'full-history'",
        "github.event.pull_request.head.sha || 'checkout'",
    ]
    runner_labels = ("ubuntu-latest", "windows-latest", "macos-latest")
    assert set(re.findall(r"^    runs-on: (.+)$", jobs, re.MULTILINE)) == set(runner_labels)
    remaining_slots = [f"{{{index}}}" for index in range(1, len(inputs))]
    assert template == "-".join(("{0}", *runner_labels, *remaining_slots))
    assert "github.event_name == 'schedule' && github.run_id || 'same-request'" in inputs
