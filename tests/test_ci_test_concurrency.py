"""Only queued tests for the same workflow inputs share a group."""

import re
from pathlib import Path


def test_daily_and_manual_runs_expand_the_macos_matrix():
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/tests.yml").read_text()
    triggers = workflow.split("\non:\n", 1)[1].split("\nconcurrency:\n", 1)[0]
    assert re.findall(r"^  (\w+):$", triggers, re.MULTILINE) == [
        "push", "pull_request", "schedule", "workflow_dispatch",
    ]
    assert "  push:\n    branches: [master]\n" in triggers
    assert re.findall(r"^    - cron: '([^']+)'", triggers, re.MULTILINE) == ["17 18 * * *"]

    macos = workflow.split("\n  tests:\n", 1)[1].split("\n  test-plan:\n", 1)[0]
    matrix = macos.split("\n      matrix:\n", 1)[1].split("\n    name:", 1)[0]
    version = matrix.split("python-version: >-", 1)[1]
    assert " ".join(version.split()) == (
        "${{ fromJSON((github.event_name == 'schedule' || github.event_name == 'workflow_dispatch') "
        "&& '[\"3.11\", \"3.12\", \"3.14\"]' || '[\"3.12\"]') }}"
    )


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
