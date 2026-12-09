"""Git fixtures must stay isolated even when pytest is started by Git."""

import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("node", [
    "tests/test_ci_test_scope.py::test_real_git_change_records_preserve_full_fallback",
    "tests/test_changelog_release.py::test_released_checkout_keeps_fragment_directory_and_links",
])
def test_git_fixture_does_not_change_the_callers_repository(tmp_path, node):
    parent = tmp_path / "caller"
    parent.mkdir()
    home = tmp_path / "home"
    hooks = home / "hooks"
    hooks.mkdir(parents=True)
    (home / ".gitconfig").write_text(f'[core]\n\thooksPath = "{hooks.as_posix()}"\n')
    hook = hooks / "commit-msg"
    hook.write_text('#!/bin/sh\nprintf "ran\\n" >> "$HOME/hook-ran"\nexit 1\n')
    hook.chmod(0o755)
    ignore = home / ".config/git/ignore"
    ignore.parent.mkdir(parents=True)
    ignore.write_text("/changelog.d/\n")

    def home_files():
        return {path.relative_to(home): path.read_bytes() if path.is_file() else None
                for path in home.rglob("*")}

    home_before = home_files()
    caller_env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    caller_env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"),
                      GIT_CONFIG_SYSTEM=str(home / ".gitconfig"))
    # Setup and observations must be independent of the helper being tested.
    setup_home = tmp_path / "setup-home"
    setup_home.mkdir()
    setup_env = {**caller_env, "HOME": str(setup_home), "XDG_CONFIG_HOME": str(setup_home),
                 "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TEMPLATE_DIR": ""}

    def git(*args):
        return subprocess.check_output(["git", "-C", str(parent), *args], env=setup_env)

    git("-c", "init.templateDir=", "init", "-q")
    tracked = parent / "tracked"
    tracked.write_text("original\n")
    git("add", "tracked")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
        "-c", "commit.gpgsign=false", "commit", "-qm", "caller baseline")
    tracked.write_text("uncommitted caller work\n")
    refs = git("show-ref")
    index = parent / ".git/index"
    staged = index.read_bytes()
    config = (parent / ".git/config").read_bytes()

    result = subprocess.run(
        [sys.executable, "-m", "pytest", "--noconftest", "-q", "--basetemp", str(tmp_path / "child"), node],
        cwd=ROOT, env={**caller_env, "GIT_DIR": str(parent / ".git"), "GIT_WORK_TREE": str(parent),
                       "GIT_INDEX_FILE": str(parent / ".git/index")},
        text=True, capture_output=True, timeout=60,
    )

    assert git("show-ref") == refs, "fixture changed the caller's Git refs"
    assert index.read_bytes() == staged, "fixture changed the caller's Git index"
    assert (parent / ".git/config").read_bytes() == config
    assert tracked.read_text() == "uncommitted caller work\n"
    assert home_files() == home_before, "fixture executed the caller's hook or changed its HOME"
    assert result.returncode == 0, result.stdout + result.stderr
