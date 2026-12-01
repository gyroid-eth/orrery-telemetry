"""Conservative test scopes for the pull request workflow."""

import re
import subprocess
import sys


DOCUMENTS = {b"README.md", b"README.en.md", b"CONTRIBUTING.md", b"CHANGELOG.md"}
DOC_SUFFIXES = (b".md", b".png", b".jpg", b".jpeg", b".gif", b".webp", b".svg")
QUOTA_ADAPTERS = {
    b"dashboard/quotas/antigravity.py",
    b"dashboard/quotas/claude.py",
    b"dashboard/quotas/claude_account.py",
    b"dashboard/quotas/claude_route.py",
    b"dashboard/quotas/codex.py",
}
REGULAR_CHANGE = re.compile(rb":100644 100644 [0-9a-f]+ [0-9a-f]+ M")
DOCUMENT_ADD = re.compile(rb":000000 100644 [0-9a-f]+ [0-9a-f]+ A")


def classify(raw_diff: bytes) -> tuple[str, str]:
    """Read raw Git records with rename detection disabled."""
    records = raw_diff.split(b"\0")
    if records.pop() != b"" or not records or len(records) % 2:
        return "all", "empty or incomplete Git diff"

    quota = False
    for change, path in zip(records[::2], records[1::2]):
        if path == b"docs/api.md":
            return "all", "public API documentation is covered by contract tests"
        regular = REGULAR_CHANGE.fullmatch(change)
        doc = (path in DOCUMENTS or path == b"changelog.d/README.txt"
               or path.startswith((b"docs/", b"changelog.d/")) and path.endswith(DOC_SUFFIXES))
        if doc and (regular or DOCUMENT_ADD.fullmatch(change)):
            continue
        if regular and path in QUOTA_ADAPTERS:
            quota = True
            continue
        return "all", f"change requires full coverage: {path!r}"

    return ("quota", "mapped dashboard quota adapters") if quota else ("docs", "documentation only")


def pull_request_scope(base: str, head: str) -> tuple[str, str]:
    if not all(re.fullmatch(r"[0-9a-f]{40}", sha) for sha in (base, head)):
        return "all", "missing or invalid PR commit IDs"
    try:
        diff = subprocess.run(
            ["git", "diff", "--raw", "--no-renames", "--no-ext-diff", "-z", f"{base}...{head}", "--"],
            check=True, stdout=subprocess.PIPE,
        )
    except (OSError, subprocess.CalledProcessError):
        return "all", "Git could not compare the PR commits"
    return classify(diff.stdout)


if __name__ == "__main__":
    scope, reason = pull_request_scope(*sys.argv[1:])
    print(f"Test scope {scope}: {reason}", file=sys.stderr)
    print(scope)
