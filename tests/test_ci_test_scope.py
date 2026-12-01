"""CI narrows only known regular-file modifications and documentation."""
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
    (record(ADAPTER) + record(b"dashboard/server.py"), "all"),
    (record(b"skills/setup/SKILL.md"), "all"),
    (record(ADAPTER, b"D", new=b"000000") + record(b"dashboard/other.py", b"A", b"000000"), "all"),
    (record(ADAPTER, b"T", new=b"120000"), "all"),
    (record(ADAPTER + b"\nother.py"), "all"),
    (record(ADAPTER)[:-1], "all"),
    (b"", "all"),
])
def test_classify(diff, scope):
    assert ci_test_scope.classify(diff)[0] == scope


def test_failed_diff_uses_full_scope(monkeypatch):
    def failed(*args, **kwargs):
        raise subprocess.CalledProcessError(128, "git diff")

    monkeypatch.setattr(ci_test_scope.subprocess, "run", failed)
    assert ci_test_scope.pull_request_scope("a" * 40, "b" * 40)[0] == "all"
