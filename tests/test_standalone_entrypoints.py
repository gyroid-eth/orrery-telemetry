"""Direct test scripts must collect the same fixture-backed tests as pytest."""
import os
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(("filename", "test_name"), [
    ("test_await_reply.py", "test_resolved_project_key_prefers_installed_env"),
    ("test_codex_launch.py", "test_delegate_example_omits_effort_and_launcher_resolves_configured_default"),
    ("test_mail_watcher_service.py", "test_lock_owner_uid_ignores_gnu_dash_f_filesystem_noise"),
    ("test_transcript_ownership.py", "test_a_legacy_index_record_is_not_exact_authority"),
    ("test_bash32_local_selfref.py", "test_no_selfreferencing_local"),
    ("test_stat_portability.py", "test_the_lint_would_catch_the_bug_it_was_written_for"),
])
def test_standalone_collects_fixture_and_late_definitions(tmp_path, filename, test_name):
    env = os.environ.copy()
    env.pop("PYTEST_ADDOPTS", None)
    result = subprocess.run(
        [sys.executable, str(ROOT / "tests" / filename), "--collect-only", "-q", "-n", "0"],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"tests/{filename}::{test_name}" in result.stdout.splitlines()
