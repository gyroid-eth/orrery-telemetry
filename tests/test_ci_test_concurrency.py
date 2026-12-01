"""The queue key and workflow job must agree on the requested coverage."""

import re
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize(("setting", "expected"), [("off", "false"), ("OFF", "false"), ("", "true")])
def test_queue_and_job_share_shadow_mode(setting, expected):
    root = Path(__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/tests.yml").read_text()
    concurrency, jobs = workflow.split("\njobs:\n", maxsplit=1)
    mode = re.search(r"CI_MODE: \$\{\{ (.*?) \}\}", jobs)
    assert mode is not None
    assert mode[1] == "vars.ORRERY_CI_SHADOW == 'off' && 'selected' || 'shadow'"
    assert f"{mode[1]}," in concurrency

    # Actions string comparisons ignore case. Run the job's Bash with its output.
    normalized = "selected" if setting.casefold() == "off" else "shadow"
    lines = jobs.split("          shadow=false\n", maxsplit=1)[1].split("          echo", maxsplit=1)[0]
    script = f'scope=quota\nCI_MODE="$1"\nshadow=false\n{lines}\nprintf "%s" "$shadow"'
    actual = subprocess.check_output(
        ["bash", "-c", script, "check-shadow-mode", normalized],
        text=True,
    )
    assert actual == expected
