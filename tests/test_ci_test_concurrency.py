"""Non-PR runs share a group only for identical inputs; a new PR push replaces the old run."""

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
    assert "  pull_request:\n    types: [opened, synchronize, reopened, ready_for_review]" in triggers
    for job in ("tests", "secret-service-linux", "pane-frame-replay", "portable-startup", "watcher-linux"):
        assert "    if: ${{ !cancelled() && !github.event.pull_request.draft && " in jobs[job]
    primary = jobs["tests"]
    assert "    name: tests (python 3.12, shard ${{ matrix.shard }}/${{ needs.docs.outputs.mac_files && 1 || 4 }})\n" in primary
    assert "    needs: docs\n" in primary
    assert "    runs-on: macos-latest\n" in primary
    assert '      PYTHON_VERSION: "3.12"\n' in primary
    assert "    if: ${{ !cancelled() && !github.event.pull_request.draft && (needs.docs.outputs.scope != 'docs' || needs.docs.outputs.shadow == 'true') }}\n" in primary
    assert (
        "    strategy:\n"
        "      fail-fast: false\n"
        "      matrix:\n"
        "        shard: ${{ fromJSON(needs.docs.outputs.mac_files && '[1]' || '[1,2,3,4]') }}\n"
    ) in primary
    assert "    steps: &suite_steps\n" in primary
    assert "          python-version: ${{ env.PYTHON_VERSION }}\n" in primary

    step_parts = re.split(r"^      - name: (.+)\n", primary, flags=re.MULTILINE)[1:]
    steps = dict(zip(step_parts[::2], step_parts[1::2]))
    for step_name in (
        "Run S1 terminal submission on macOS",
        "Build and inspect agentstack-mail distribution",
    ):
        if_line = re.search(r"^        if: (.+)$", steps[step_name], re.MULTILINE)
        assert if_line and "(matrix.shard || 1) == 1" in if_line[1], step_name

    ubuntu = jobs["ubuntu-full"]
    assert "    needs: docs" in ubuntu and "    runs-on: ubuntu-latest" in ubuntu
    assert "github.event_name == 'pull_request'" in ubuntu and "needs.docs.outputs.scope != 'docs'" in ubuntu
    assert "shard: [1, 2, 3, 4]" in ubuntu and "steps: *suite_steps" in ubuntu
    assert "runner.os == 'Linux'" in steps["Audit Ubuntu skips against the macOS selection"]
    assert "matrix.shard == 1" in steps["Test atomic Mail signal renames with FSEvents"]
    assert "          SHARD_INDEX: ${{ matrix.shard || '' }}\n" in steps["Run full tests"]
    assert "          SHARD_TOTAL: ${{ matrix.shard && 4 || '' }}\n" in steps["Run full tests"]
    assert "--dist loadfile --no-loadscope-reorder" in steps["Run full tests"]

    for job_id, version in (("tests-py311", "3.11"), ("tests-py314", "3.14")):
        job = jobs[job_id]
        assert f"    name: tests (python {version})\n" in job
        assert "    needs: docs\n" in job
        assert "    runs-on: macos-latest\n" in job
        assert f'      PYTHON_VERSION: "{version}"\n' in job
        assert "    strategy:" not in job
        assert "    if: ${{ github.event_name == 'schedule' || github.event_name == 'workflow_dispatch' }}\n" in job
        assert "    steps: *suite_steps\n" in job

    assert not re.search(r"\b(mapfile|readarray)\b", workflow)


def test_queue_key_preserves_running_tests_and_distinguishes_revisions():
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/tests.yml").read_text()
    block, jobs = workflow.split("\nconcurrency:\n", 1)[1].split("\njobs:\n", 1)
    assert re.search(
        r"^  cancel-in-progress: \$\{\{ github\.event_name == 'pull_request' \}\}$",
        block, re.MULTILINE,
    )

    expression = block.split("group: >-\n", 1)[1].split("  cancel-in-progress:", 1)[0]
    pr_expression, non_pr_expression = expression.split("|| format(", 1)
    non_pr_expression = "format(" + non_pr_expression

    def parse_format(text):
        match = re.fullmatch(r"\s*format\('([^']+)',\s*(.*?)\)\s*(?:\}\})?\s*", text, re.DOTALL)
        assert match, text
        template, arguments = match.groups()
        return template, [part.strip() for part in arguments.split(",")]

    assert "github.event_name == 'pull_request'" in pr_expression
    pr_template, pr_inputs = parse_format(pr_expression[pr_expression.index("format("):])
    assert pr_template == "{0}-{1}-{2}-pull-request"
    assert pr_inputs == [
        "github.workflow", "github.event_name", "github.event.pull_request.number",
    ]
    for token in (
        "github.sha", "github.event.before", "github.event.pull_request.base.sha",
        "github.event.pull_request.head.sha", "github.run_id", "ORRERY_CI_SHADOW",
    ):
        assert token not in pr_expression

    template, inputs = parse_format(non_pr_expression)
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
