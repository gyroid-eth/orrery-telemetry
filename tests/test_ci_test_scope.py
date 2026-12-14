"""CI narrows only known regular-file modifications and documentation."""
import os
import runpy
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

from scripts import ci_test_scope
from _git_fixture import isolate_git_environment


ADAPTER = b"dashboard/quotas/codex.py"


@pytest.mark.parametrize("event", ["push", "schedule", "workflow_dispatch"])
@pytest.mark.parametrize("ci_mode", ["selected", "shadow"])
def test_non_pr_events_run_full_scope_without_shadow(event, ci_mode, tmp_path):
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/tests.yml").read_text()
    step = workflow.split("- name: Classify pull request changes\n", 1)[1]
    script = step.split("        run: |\n", 1)[1].split("\n      - ", 1)[0]
    output = tmp_path / "output"
    result = subprocess.run(
        ["bash", "-eu", "-c", textwrap.dedent(script)],
        cwd=tmp_path,
        env={
            **os.environ,
            "CI_MODE": ci_mode,
            "GITHUB_EVENT_NAME": event,
            "GITHUB_OUTPUT": str(output),
            "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        },
        check=True,
        capture_output=True,
    )
    assert result.stderr == b""
    assert output.read_text().splitlines() == ["scope=all", "shadow=false"]


def test_release_note_pattern_matches_standalone_release_script():
    script = Path(ci_test_scope.__file__).with_name("changelog-release.py")
    fragment = runpy.run_path(str(script))["FRAGMENT_NAME"]
    assert ci_test_scope.RELEASE_NOTE.pattern == rb"changelog\.d/" + fragment.pattern.encode("ascii")


def record(path, status=b"M", old=b"100644", new=b"100644"):
    return b":" + old + b" " + new + b" 0000000 abcd123 " + status + b"\0" + path + b"\0"


@pytest.mark.parametrize(("diff", "scope"), [
    (record(b"changelog.d/000001-note.md", b"A", b"000000"), "docs"),
    (record(b"changelog.d/000001-note.md"), "docs"),
    (record(b"changelog.d/000001-note.md", b"D", new=b"000000"), "docs"),
    (record(b"changelog.d/draft/000001-note.md"), "docs"),
    (record(b"README.md", b"A", b"000000"), "docs"),
    (record(b"README.md", b"D", new=b"000000"), "docs"),
    (record(b"docs/images/global-mail-dark.png", b"D", new=b"000000"), "docs"),
    (record(ADAPTER) + record(b"changelog.d/000001-note.md"), "quota"),
    (record(ADAPTER) + record(b"changelog.d/branch-fix.md"), "quota"),
    (record(ADAPTER) + record(b"changelog.d/branch-.md"), "all"),
    (record(ADAPTER) + record(b"README.en.md"), "all"),
    pytest.param(record(ADAPTER) + record(b"docs/api.md"), "all", id="quota-and-api-contract"),
    (record(b"dashboard/chrome_readiness.py"), "dashboard"),
    (record(b"packages/agentstack_mail/src/agentstack_mail/archive_cli.py"), "mail"),
    (record(b"integrations/codex_app/tests/test_mcp_server.py"), "mcp"),
    (record(b"hooks/macos_consent_guard.py"), "hooks"),
    (record(b"dashboard/turn_outcome.py") + record(b"tests/test_turn_outcome.py"), "provider"),
    (record(b"scripts/lib/merge_settings.py"), "installer"),
    (record(b"scripts/windows/owned_job.py"), "os"),
    (record(b"dashboard/chrome_readiness.py") + record(ADAPTER), "all"),
    (record(ADAPTER) + record(b"dashboard/server.py"), "all"),
    (record(b"packages/agentstack_mail/src/agentstack_mail/storage.py"), "all"),
    (record(b"tests/conftest.py"), "all"),
    (record(b"tests/test_chrome_readiness.py", b"A", b"000000"), "all"),
    (record(b".github/workflows/tests.yml"), "all"),
    (record(b"skills/delegate/SKILL.md"), "all"),
    (record(ADAPTER, b"D", new=b"000000") + record(b"dashboard/other.py", b"A", b"000000"), "all"),
    (record(ADAPTER, b"T", new=b"120000"), "all"),
    (record(b"README.md", b"T", new=b"120000"), "all"),
    (record(ADAPTER + b"\nother.py"), "all"),
    (record(b"README.md\nother.py"), "all"),
    (record(ADAPTER)[:-1], "all"),
    (b"", "all"),
])
def test_classify(diff, scope):
    assert ci_test_scope.classify(diff)[0] == scope


@pytest.mark.parametrize("path", [
    b"README.md", b"README.en.md", b"CONTRIBUTING.md", b"CHANGELOG.md", b"AGENTS.md",
    b"docs/en/getting-started.md", b"docs/install.en.md", b"docs/install.md", b"docs/api.en.md",
    b"docs/agentstack-mail.md", b"integrations/chatgpt_mcp/README.md",
    b"scripts/windows/README.md",
])
def test_documentation_only_changes_use_the_docs_scope(path):
    assert ci_test_scope.classify(record(path))[0] == "docs"


@pytest.mark.parametrize("path", [
    b"docs/img/deck.jpg", b"docs/images/global-mail-dark.png", b"docs/images/deep/diagram.webp",
    b"docs/mobile/screen.gif", b"docs/logo.svg", b"docs/picture.jpeg",
])
def test_documentation_images_use_the_docs_scope(path):
    assert ci_test_scope.classify(record(path))[0] == "docs"


@pytest.mark.parametrize("path", [
    b"assets/logo.png", b"docs/diagram.pdf", b"docs/diagram.PNG", b"docs/notes.txt",
])
def test_non_documentation_files_keep_full_coverage(path):
    assert ci_test_scope.classify(record(path))[0] == "all"


def test_documentation_and_code_mixed_needs_the_full_suite():
    assert ci_test_scope.classify(record(ADAPTER) + record(b"docs/install.md"))[0] == "all"
    assert ci_test_scope.classify(record(b"docs/install.md") + record(ADAPTER))[0] == "all"


def test_release_note_and_docs_mixed_use_the_docs_scope():
    diff = record(b"changelog.d/000001-note.md") + record(b"docs/install.md")
    assert ci_test_scope.classify(diff)[0] == "docs"


@pytest.mark.parametrize("path", [
    b"claude/CLAUDE.md", b"codex/AGENTS.md",
    b"templates/fresh/claude/CLAUDE.md", b"templates/fresh/codex/AGENTS.md",
    b"bin/lib/harness_instructions.md", b"skills/delegate/SKILL.md", b"skills/log/SKILL.md",
    b"integrations/codex_app/plugin/skills/coordinate/SKILL.md",
    b"tests/fixtures/managed_blocks/codex-AGENTS-helper-first.md",
    b"packages/agentstack_mail/README.md", b"packages/agentstack_mail/NOTICE.md",
    b"integrations/codex_app/README.md", b"docs/fresh-global-update.md",
    b"docs/agentstack-mail.en.md",
    b"docs/global-delivery-client.md", b"docs/global-delivery-client.en.md",
])
def test_documentation_read_as_input_is_not_docs_only(path):
    assert ci_test_scope.classify(record(path))[0] == "all"
    assert ci_test_scope.classify(record(path, b"D", new=b"000000"))[0] == "all"


@pytest.mark.parametrize("path", [
    b"dashboard/quotas/base.py", b"dashboard/quotas/service.py", b"dashboard/wsl_anchor.py",
    b"dashboard/harness_runtime.py", b"scripts/lib/wslconfig.py", b"scripts/install.sh",
    b"hooks/spawn_child.sh", b"bin/lib/runtime_delivery.py",
    b"packages/agentstack_mail/src/agentstack_mail/search_query.py",
    b"integrations/codex_app/src/agentstack_codex_app/mcp_server.py",
    b"integrations/codex_app/plugin/scripts/run-mcp.sh", b"scripts/windows/run_codex_proxy.py",
    b"integrations/codex_app/tests/conftest.py", b"tests/windows/conftest.py",
    b"packages/agentstack_mail/tests/conftest.py", b"tests/_env_isolation.py",
    b"tests/_dashboard_http_fixture.py", b"tests/fixtures/native_activity/human-wait-captures.json",
])
def test_shared_paths_run_the_full_suite(path):
    assert ci_test_scope.classify(record(path))[0] == "all"


def test_failed_diff_uses_full_scope(monkeypatch):
    def failed(*args, **kwargs):
        raise subprocess.CalledProcessError(128, "git diff")

    monkeypatch.setattr(ci_test_scope.subprocess, "check_output", lambda *_, **__: "a" * 40 + "\n")
    monkeypatch.setattr(ci_test_scope.subprocess, "run", failed)
    assert ci_test_scope.pull_request_scope("a" * 40, "b" * 40) == (
        "all", "Git could not compare the PR commits",
    )


@pytest.mark.parametrize(("scope", "consumer_test"), [
    ("quota", "tests/test_dashboard_quota_http.py"),
    ("mail", "tests/test_agentstack_mail_contract.py"),
    ("dashboard", "tests/test_chrome_readiness.py"),
    ("dashboard", "tests/test_dashboard_agent_card.py"),
    ("mcp", "tests/test_mcp_readonly_contract.py"),
    ("mcp", "integrations/codex_app/tests/test_mcp_server.py"),
    ("hooks", "tests/test_global_runtime_delivery.py"),
    ("provider", "tests/test_runtime_provider.py"),
    ("installer", "tests/test_runtime_defaults.py"),
    ("os", "tests/test_spawn_parity.py"),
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


def test_missing_file_in_test_glob_cannot_be_replaced_with_a_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(ci_test_scope, "SMOKE_TESTS", ())
    monkeypatch.setitem(ci_test_scope.MACOS_TESTS, "dashboard", ("test_*.py",))
    (tmp_path / "test_valid.py").touch()
    (tmp_path / "test_directory.py").mkdir()
    with pytest.raises(ValueError, match="regular test files"):
        ci_test_scope.selected_paths("dashboard", tmp_path)


def test_selected_runner_uses_resolved_paths_and_report(monkeypatch):
    calls = []

    def run(args):
        calls.append(args)
        return subprocess.CompletedProcess(args, returncode=1)

    monkeypatch.setattr(ci_test_scope.subprocess, "run", run)
    assert ci_test_scope.main(["--run-selected", "dashboard", "selected.xml"]) == 1
    command, = calls
    paths = ci_test_scope.selected_paths("dashboard")
    assert "--junitxml=selected.xml" in command
    assert "junit_family=xunit1" in command
    assert command[-len(paths):] == paths


@pytest.fixture
def git_repository(tmp_path, monkeypatch):
    isolate_git_environment(monkeypatch, tmp_path.parent / (tmp_path.name + "-git-home"))
    monkeypatch.chdir(tmp_path)

    def git(*args):
        return subprocess.check_output(["git", *args], text=True).strip()

    def commit(message, *parents):
        git("add", "-A")
        tree = git("write-tree")
        parent_args = [arg for parent in parents for arg in ("-p", parent)]
        return git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
                   "commit-tree", tree, *parent_args, "-m", message)

    git("init", "-q", "--object-format=sha1")
    return git, commit


def classify_with_workflow_step(tmp_path, base, head):
    root = Path(__file__).resolve().parents[1]
    (tmp_path / "scripts").mkdir(exist_ok=True)
    shutil.copy2(root / "scripts/ci_test_scope.py", tmp_path / "scripts/ci_test_scope.py")
    workflow = (root / ".github/workflows/tests.yml").read_text()
    step = workflow.split("- name: Classify pull request changes\n", 1)[1]
    script = step.split("        run: |\n", 1)[1].split("\n      - ", 1)[0]
    output = tmp_path / "output"
    subprocess.run(
        ["bash", "-eu", "-c", textwrap.dedent(script)],
        cwd=tmp_path,
        env={
            **os.environ,
            "CI_MODE": "shadow",
            "GITHUB_EVENT_NAME": "pull_request",
            "PR_BASE": base,
            "PR_HEAD": head,
            "GITHUB_OUTPUT": str(output),
            "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        },
        check=True,
        capture_output=True,
    )
    return output.read_text().splitlines()


def copy_selected_test_names(tmp_path, scope):
    """Create empty names so the classifier's path validation succeeds."""
    root = Path(__file__).resolve().parents[1]
    for pattern in (*ci_test_scope.SMOKE_TESTS, *ci_test_scope.MACOS_TESTS[scope]):
        for path in root.glob(pattern):
            target = tmp_path / path.relative_to(root)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"")


def test_docs_pull_request_skips_shadow_and_the_other_platforms(tmp_path, git_repository):
    _, commit = git_repository
    (tmp_path / "README.md").write_text("base\n")
    base = commit("base")
    (tmp_path / "README.md").write_text("documentation change\n")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "install.md").write_text("guide\n")
    (tmp_path / "docs" / "picture.png").write_bytes(b"png")
    head = commit("docs", base)
    assert classify_with_workflow_step(tmp_path, base, head) == ["scope=docs", "shadow=false"]


def test_scoped_code_pull_request_still_uses_shadow(tmp_path, git_repository):
    _, commit = git_repository
    copy_selected_test_names(tmp_path, "quota")
    adapter = tmp_path / "dashboard/quotas/codex.py"
    adapter.parent.mkdir(parents=True)
    adapter.write_text("before\n")
    base = commit("base")
    adapter.write_text("after\n")
    head = commit("code", base)
    assert classify_with_workflow_step(tmp_path, base, head) == ["scope=quota", "shadow=true"]


@pytest.mark.parametrize("operation", ["modify", "rename", "delete"])
def test_real_git_change_records_preserve_full_fallback(tmp_path, git_repository, operation):
    _, commit = git_repository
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
    head = commit(operation, base)
    assert ci_test_scope.pull_request_scope(base, head)[0] == ("provider" if operation == "modify" else "all")


def test_diverged_base_uses_the_common_ancestor(tmp_path, git_repository):
    _, commit = git_repository
    adapter = tmp_path / ADAPTER.decode("ascii")
    adapter.parent.mkdir(parents=True)
    adapter.write_text("before\n")
    ancestor = commit("ancestor")
    adapter.write_text("after\n")
    head = commit("head", ancestor)
    adapter.write_text("before\n")
    (tmp_path / "README.md").write_text("base-only change\n")
    base = commit("base", ancestor)
    assert ci_test_scope.pull_request_scope(base, head)[0] == "quota"


def test_criss_cross_merge_runs_the_full_suite(tmp_path, git_repository):
    git, commit = git_repository
    note = tmp_path / "changelog.d/000001-note.md"
    note.parent.mkdir()
    ancestor = commit("ancestor")
    note.write_text("first\n")
    first = commit("first", ancestor)
    note.write_text("second\n")
    second = commit("second", ancestor)
    base = commit("base merge", first, second)
    head = commit("head merge", second, first)
    assert set(git("merge-base", "--all", base, head).splitlines()) == {first, second}
    assert ci_test_scope.pull_request_scope(base, head) == ("all", "Git did not find a unique PR merge base")


def test_unresolvable_or_unrelated_pr_commits_run_the_full_suite(git_repository):
    git, commit = git_repository
    base = commit("base")
    unrelated = commit("unrelated")
    tree = git("rev-parse", f"{base}^{{tree}}")
    for head in ("invalid", "f" * 40, unrelated, tree):
        assert ci_test_scope.pull_request_scope(base, head)[0] == "all"
