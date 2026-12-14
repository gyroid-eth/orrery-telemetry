"""Conservative test scopes for the pull request workflow."""

import re
import subprocess
import sys
from pathlib import Path


COMMIT_ID = re.compile(r"[0-9a-f]{40}")
RELEASE_NOTE = re.compile(rb"changelog\.d/(?:\d{6}|branch)-[a-z0-9][a-z0-9-]*\.md")
QUOTA_ADAPTERS = {
    b"dashboard/quotas/antigravity.py",
    b"dashboard/quotas/claude.py",
    b"dashboard/quotas/claude_account.py",
    b"dashboard/quotas/claude_route.py",
    b"dashboard/quotas/codex.py",
}
# Scope only reviewed leaf code and its dedicated tests. Shared entry points,
# fixtures, contracts and dependencies keep the default full suite.
CHANGED_PATHS = {
    "quota": QUOTA_ADAPTERS,
    "mail": {
        b"packages/agentstack_mail/src/agentstack_mail/archive_cli.py",
        b"packages/agentstack_mail/tests/test_archive_cli.py",
    },
    "dashboard": {b"dashboard/chrome_readiness.py", b"tests/test_chrome_readiness.py"},
    "mcp": {b"integrations/codex_app/tests/test_mcp_server.py"},
    "hooks": {b"hooks/macos_consent_guard.py", b"tests/test_macos_consent_guard.py"},
    "provider": {
        b"dashboard/human_wait.py", b"dashboard/provider_stalls.py", b"dashboard/turn_outcome.py",
        b"dashboard/turn_stalls.py", b"tests/test_human_wait.py", b"tests/test_provider_stalls.py",
        b"tests/test_provider_stall_rearm.py", b"tests/test_turn_outcome.py", b"tests/test_turn_stalls.py",
    },
    "installer": {
        b"scripts/lib/merge_settings.py", b"scripts/lib/merge_claude_mcp.py",
        b"tests/test_claude_mcp_registration.py", b"tests/test_settings_permissions.py",
        b"tests/test_settings_removal_is_respected.py",
    },
    "os": {
        b"scripts/windows/owned_job.py", b"scripts/windows/spawn_catalog.py",
        b"tests/windows/test_spawn_catalog.py",
    },
}
SCOPE_FOR_PATH = {path: scope for scope, paths in CHANGED_PATHS.items() for path in paths}

SMOKE_TESTS = (
    "tests/test_dashboard_startup.py", "tests/test_ci_test_scope.py", "tests/test_ci_shadow_report.py",
    "tests/test_docs_consistency.py", "tests/test_doc_anchor_links.py", "tests/test_changelog_release.py",
    "tests/test_no_personal_identifiers.py",
)
MACOS_TESTS = {
    "quota": (
        "tests/test_dashboard_quota*.py", "tests/test_dashboard_claude_account_quota.py",
        "tests/test_deepseek_balance.py", "tests/test_opencode_go.py", "tests/test_credential_reasons.py",
    ),
    "mail": (
        "packages/agentstack_mail/tests/test_archive*.py",
        "packages/agentstack_mail/tests/test_native_archive_commit.py",
        "packages/agentstack_mail/tests/test_runtime_contract.py", "tests/test_agentstack_mail_contract.py",
        "tests/test_fresh_install_payload.py",
    ),
    "dashboard": (
        "tests/test_chrome_readiness.py", "tests/test_dashboard_agent_card.py",
        "tests/test_claude_child_chrome.py", "tests/test_claude_chrome_local_browser.py",
        "tests/test_spawn_v2.py", "tests/test_resume_tools_change.py", "tests/test_gemini_new_agent.py",
        "tests/test_gemini_interactive.py", "tests/test_mobile_spawn*.py", "tests/test_mobile_workspace.py",
    ),
    "mcp": (
        "integrations/codex_app/tests/test_*.py", "tests/test_codex_app*.py", "tests/test_child_mcp_config.py",
        "tests/test_child_tools*.py", "tests/test_codex_reservation_guard.py", "tests/test_mcp_readonly_contract.py",
        "tests/test_native_child_resume.py", "tests/test_daemon_service.py", "tests/test_fresh_install_payload.py",
        "tests/test_mail_notice_measure.py", "tests/test_reservation_conflict_http.py",
        "tests/test_runtime_defaults.py", "tests/test_spawn_child_parent_lineage.py",
        "packages/agentstack_mail/tests/test_show_files.py", "packages/agentstack_mail/tests/test_fresh_*mcp.py",
    ),
    "hooks": (
        "tests/test_macos_consent_guard.py", "tests/test_llm_key_read_guard.py",
        "tests/test_gemini_interactive.py", "tests/test_runtime_defaults.py",
        "tests/test_global_runtime_delivery.py", "tests/test_native_child_resume.py",
        "packages/agentstack_mail/tests/test_fresh_guard.py",
    ),
    "provider": (
        "tests/test_human_wait.py", "tests/test_provider_stall*.py", "tests/test_turn_*.py",
        "tests/test_harness_activity.py", "tests/test_dashboard_tmux_reuse.py",
        "tests/test_runtime_provider.py", "tests/test_runtime_target_http.py", "tests/test_runtime_tmux_target.py",
        "tests/r2_tb_v3/test_operator_confirmation.py",
    ),
    "installer": (
        "tests/test_install*.py", "tests/test_fresh_install_payload.py", "tests/test_runtime_defaults.py",
        "tests/test_claude_mcp_registration.py", "tests/test_gemini_core_install_boundary.py",
        "tests/test_llm_key_read_guard.py", "tests/test_settings_*.py", "tests/test_*uninstall*.py",
    ),
    "os": (
        "tests/test_wsl_*.py", "tests/test_mobile_wsl.py", "tests/test_screen_http.py",
        "tests/test_gemini_new_agent.py", "tests/test_chrome_readiness.py", "tests/test_runtime_tmux_consumer.py",
        "tests/test_spawn_parity.py", "tests/test_spawn_v2.py", "tests/test_mobile_spawn.py",
        "tests/test_spawn_failure_reason.py", "tests/test_install_service_path.py",
        "packages/agentstack_mail/tests/test_service.py",
    ),
}
REGULAR_CHANGE = re.compile(rb":100644 100644 [0-9a-f]+ [0-9a-f]+ M")
DOCUMENT_ADD = re.compile(rb":000000 100644 [0-9a-f]+ [0-9a-f]+ A")
DOCUMENT_DELETE = re.compile(rb":100644 000000 [0-9a-f]+ [0-9a-f]+ D")
DOCUMENT_STATUSES = (REGULAR_CHANGE, DOCUMENT_ADD, DOCUMENT_DELETE)
MARKDOWN = re.compile(rb"[^\0]*\.md")
DOC_IMAGE = re.compile(rb"docs/(?:[^/\0]+/)*[^/\0]+\.(?:png|gif|jpg|jpeg|svg|webp)")
# Instruction templates, skills, packaged metadata and the guides that tests
# parse are read as input, so changing them still needs the full suite.
INPUT_DOCUMENT = re.compile(
    rb"(?:"
    rb"claude/CLAUDE\.md|codex/AGENTS\.md|"
    rb"templates/fresh/(?:claude/CLAUDE|codex/AGENTS)\.md|"
    rb"bin/lib/harness_instructions\.md|"
    rb"skills/[^/\0]+/SKILL\.md|"
    rb"integrations/codex_app/plugin/skills/[^/\0]+/SKILL\.md|"
    rb"tests/fixtures/managed_blocks/[^/\0]+\.md|"
    rb"packages/agentstack_mail/(?:README|NOTICE)\.md|"
    rb"integrations/codex_app/README\.md|"
    rb"docs/fresh-global-update\.md|"
    rb"docs/agentstack-mail\.en\.md|"
    rb"docs/global-delivery-client(?:\.en)?\.md"
    rb")"
)


def classify(raw_diff: bytes) -> tuple[str, str]:
    """Read raw Git records with rename detection disabled."""
    records = raw_diff.split(b"\0")
    if records.pop() != b"" or not records or len(records) % 2:
        return "all", "empty or incomplete Git diff"

    focused = set()
    documentation = False
    for change, path in zip(records[::2], records[1::2]):
        regular = REGULAR_CHANGE.fullmatch(change)
        documented = any(status.fullmatch(change) for status in DOCUMENT_STATUSES)
        if documented and (MARKDOWN.fullmatch(path) or DOC_IMAGE.fullmatch(path)):
            if INPUT_DOCUMENT.fullmatch(path):
                return "all", f"documentation is read as input: {path!r}"
            if not RELEASE_NOTE.fullmatch(path):
                documentation = True
            continue
        if regular and path in SCOPE_FOR_PATH:
            focused.add(SCOPE_FOR_PATH[path])
            continue
        return "all", f"change requires full coverage: {path!r}"

    if documentation and focused:
        return "all", "documentation and code changes need full coverage"
    if len(focused) > 1:
        return "all", "changes span more than one test scope"
    if focused:
        scope, = focused
        return scope, f"mapped {scope} inputs and reverse dependencies"
    if documentation:
        return "docs", "Markdown and documentation images only"
    return "docs", "release-note fragments only"


def pull_request_scope(base: str, head: str) -> tuple[str, str]:
    if not all(COMMIT_ID.fullmatch(sha) for sha in (base, head)):
        return "all", "missing or invalid PR commit IDs"
    try:
        merge_bases = subprocess.check_output(
            ["git", "merge-base", "--all", base, head], encoding="ascii", errors="replace",
        ).splitlines()
        if len(merge_bases) != 1 or not COMMIT_ID.fullmatch(merge_bases[0]):
            return "all", "Git did not find a unique PR merge base"
        diff = subprocess.run(
            ["git", "diff", "--raw", "--no-renames", "--no-ext-diff", "--ignore-submodules=none",
             "-z", merge_bases[0], head, "--"],
            check=True, stdout=subprocess.PIPE,
        )
    except (OSError, subprocess.CalledProcessError):
        return "all", "Git could not compare the PR commits"
    return classify(diff.stdout)


def selected_paths(scope: str, root: Path = Path(".")) -> list[str]:
    paths = set()
    for pattern in (*SMOKE_TESTS, *MACOS_TESTS[scope]):
        matches = list(root.glob(pattern))
        if not matches or any(not path.is_file() or path.is_symlink() for path in matches):
            raise ValueError(f"expected regular test files for {pattern}")
        paths.update(path.relative_to(root).as_posix() for path in matches)
    return sorted(paths)


def planned_scope(base: str, head: str, root: Path = Path(".")) -> tuple[str, str]:
    scope, reason = pull_request_scope(base, head)
    if scope in MACOS_TESTS:
        try:
            selected_paths(scope, root)
        except (OSError, ValueError) as error:
            return "all", f"selected test paths unavailable: {error}"
    return scope, reason


def main(args: list[str]) -> int:
    if len(args) == 3 and args[0] == "--run-selected":
        _, scope, report = args
        try:
            paths = selected_paths(scope)
        except (OSError, ValueError, KeyError) as error:
            print(f"Selected tests unavailable: {error}", file=sys.stderr)
            return 1
        return subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-n", "auto", "--dist", "loadfile",
             f"--junitxml={report}", "-o", "junit_family=xunit1", *paths],
        ).returncode
    scope, reason = planned_scope(*args)
    print(f"Test scope {scope}: {reason}", file=sys.stderr)
    print(scope)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
