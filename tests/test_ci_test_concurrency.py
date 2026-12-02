"""Only queued tests for the same workflow inputs share a group."""

import re
from pathlib import Path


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
    if "\n  schedule:\n" in workflow:
        assert "github.event_name == 'schedule' && github.run_id || 'same-request'" in inputs
