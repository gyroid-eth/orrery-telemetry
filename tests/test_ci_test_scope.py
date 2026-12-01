"""CI narrows only known regular-file modifications and documentation."""
from pathlib import Path
import subprocess

import pytest

from scripts import ci_test_scope


ADAPTER = b"dashboard/quotas/codex.py"


def record(path, status=b"M", old=b"100644", new=b"100644"):
    return b":" + old + b" " + new + b" 0000000 abcd123 " + status + b"\0" + path + b"\0"


@pytest.mark.parametrize(("diff", "scope"), [
    (record(b"README.md"), "docs"),
    (record(b"changelog.d/000001-note.md", b"A", b"000000"), "docs"),
    (record(ADAPTER) + record(b"README.md"), "quota"),
    pytest.param(record(ADAPTER) + record(b"docs/api.md"), "all", id="quota-and-api-contract"),
    (record(b"docs/api.en.md"), "all"),
    (record(b"dashboard/chrome_readiness.py"), "dashboard"),
    (record(b"packages/agentstack_mail/src/agentstack_mail/archive_cli.py"), "mail"),
    (record(b"integrations/codex_app/src/agentstack_codex_app/mcp_server.py"), "mcp"),
    (record(b"hooks/macos_consent_guard.py"), "hooks"),
    (record(b"dashboard/turn_outcome.py") + record(b"tests/test_turn_outcome.py"), "provider"),
    (record(b"scripts/lib/merge_settings.py"), "installer"),
    (record(b"scripts/windows/owned_job.py"), "os"),
    (record(b"dashboard/chrome_readiness.py") + record(b"dashboard/wsl_anchor.py"), "all"),
    (record(ADAPTER) + record(b"dashboard/server.py"), "all"),
    (record(b"packages/agentstack_mail/src/agentstack_mail/storage.py"), "all"),
    (record(b"tests/conftest.py"), "all"),
    (record(b".github/workflows/tests.yml"), "all"),
    (record(b"skills/setup/SKILL.md"), "all"),
    (record(ADAPTER, b"D", new=b"000000") + record(b"dashboard/other.py", b"A", b"000000"), "all"),
    (record(ADAPTER, b"T", new=b"120000"), "all"),
    (record(ADAPTER + b"\nother.py"), "all"),
    (record(ADAPTER)[:-1], "all"),
    (b"", "all"),
])
def test_classify(diff, scope):
    assert ci_test_scope.classify(diff)[0] == scope


def test_mail_contract_document_always_runs_full_suite():
    document = record(b"docs/agentstack-mail.en.md")
    mail = record(b"packages/agentstack_mail/src/agentstack_mail/archive_cli.py")
    assert [ci_test_scope.classify(diff)[0] for diff in (document, mail + document)] == ["all", "all"]


def test_failed_diff_uses_full_scope(monkeypatch):
    def failed(*args, **kwargs):
        raise subprocess.CalledProcessError(128, "git diff")

    monkeypatch.setattr(ci_test_scope.subprocess, "run", failed)
    assert ci_test_scope.pull_request_scope("a" * 40, "b" * 40)[0] == "all"


@pytest.mark.parametrize(("scope", "consumer_test"), [
    ("quota", "tests/test_dashboard_quota_http.py"),
    ("mail", "tests/test_fresh_install_payload.py"),
    ("dashboard", "tests/test_resume_tools_change.py"),
    ("mcp", "tests/test_child_mcp_config.py"),
    ("hooks", "tests/test_gemini_interactive.py"),
    ("provider", "tests/test_dashboard_tmux_reuse.py"),
    ("installer", "tests/test_runtime_defaults.py"),
    ("os", "tests/test_mobile_wsl.py"),
])
def test_area_includes_reverse_consumers_and_common_smoke(scope, consumer_test):
    root = Path(__file__).resolve().parents[1]
    tests = ci_test_scope.selected_paths(scope, root)
    assert consumer_test in tests
    assert set(ci_test_scope.SMOKE_TESTS) <= set(tests)
    assert len(tests) == len(set(tests))


def test_missing_test_paths_make_the_plan_full(tmp_path, monkeypatch):
    monkeypatch.setattr(ci_test_scope, "pull_request_scope", lambda *_: ("provider", "known area"))
    scope, reason = ci_test_scope.planned_scope("a" * 40, "b" * 40, tmp_path)
    assert scope == "all"
    assert "unavailable" in reason


@pytest.mark.parametrize("operation", ["modify", "rename", "delete"])
def test_real_git_change_records_preserve_full_fallback(tmp_path, monkeypatch, operation):
    monkeypatch.chdir(tmp_path)

    def git(*args):
        return subprocess.check_output(["git", *args], text=True).strip()

    def commit(message):
        git("add", "-A")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
            "-c", "commit.gpgsign=false", "commit", "-qm", message)
        return git("rev-parse", "HEAD")

    git("init", "-q")
    path = tmp_path / "dashboard/turn_outcome.py"
    path.parent.mkdir()
    path.write_text("before\n")
    base = commit("base")
    if operation == "modify":
        path.write_text("after\n")
    elif operation == "rename":
        path.rename(path.with_name("turn_stalls.py"))
    else:
        path.unlink()
    head = commit(operation)
    assert ci_test_scope.pull_request_scope(base, head)[0] == ("provider" if operation == "modify" else "all")
