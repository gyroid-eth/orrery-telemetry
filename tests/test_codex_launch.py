#!/usr/bin/env python3
"""Regression tests for Codex child launch flags, readiness and window focus.

Covers the 2026-07-24 tester report, defect C (sections 6.3 and 6.5) and the
2026-07-22 UX question about the child window stealing focus.

Runnable two ways (pytest and the repository test dependencies required):
    python3 tests/test_codex_launch.py
    pytest tests/test_codex_launch.py
"""
from __future__ import annotations

if __name__ == "__main__":
    import os
    import sys
    from pathlib import Path

    test_file = Path(__file__).resolve()
    os.chdir(test_file.parents[1])
    os.execv(sys.executable, [sys.executable, "-m", "pytest", str(test_file), *sys.argv[1:]])


import hashlib
import os
import pathlib
import json
import re
import shlex
import stat
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone

import pytest

_ROOT = pathlib.Path(__file__).resolve().parent.parent
_SPAWN = _ROOT / "hooks" / "spawn_child.sh"

# Real footers observed in the field. The first is what the tester's Codex
# printed while idle and accepting input — it has no "% left" segment, which is
# why matching that one string made the launcher wait out its whole timeout.
_FOOTER_TESTER = "\n".join(["", "  gpt-5.5 xhigh · ~/obsidian", ""])
_FOOTER_CONTEXT = "\n".join(
    ["", "  gpt-5.5 medium · Context 100% left · ~/workspace/notes", ""]
)
_FOOTER_SHORTCUTS = "\n".join(["", "  ? for shortcuts", ""])
_MODEL_DIALOG = "\n".join(
    ["  Use existing model", "  Upgrade", "  gpt-5.5 xhigh · ~/obsidian"]
)
_STARTING_UP = "\n".join(["Loading...", "", ""])


def _extract(func: str) -> str:
    """Pull one function definition out of the launcher.

    spawn_child.sh runs its main flow at import time, so the helpers are
    extracted rather than sourced.
    """
    text = _SPAWN.read_text(encoding="utf-8")
    marker = f"\n{func}() {{"
    start = text.index(marker) + 1
    end = text.index("\n}\n", start) + len("\n}\n")
    return text[start:end]


def _model_catalog() -> str:
    text = _SPAWN.read_text(encoding="utf-8")
    start = text.index("# --- Child model catalog")
    end = text.index("# --- Claude モデル名の正規化 ---", start)
    return text[start:end]


def _worktree_base_assignment() -> str:
    """Return the launcher's real WORKTREE_BASE assignment."""
    return next(
        line
        for line in _SPAWN.read_text(encoding="utf-8").splitlines()
        if line.startswith("WORKTREE_BASE=")
    )


def _run_bash(script: str, env: dict[str, str] | None = None,
              check: bool = False) -> subprocess.CompletedProcess[str]:
    run_env = os.environ.copy()
    run_env["_ags_bin_lib"] = str(_ROOT / "bin/lib")
    if env:
        run_env.update(env)
    result = subprocess.run(
        ["bash", "-c", script],
        cwd=_ROOT,
        env=run_env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=check,
    )
    # An extracted function that calls a helper the test did not extract fails
    # with "command not found", which a guard in an `if` silently reads as false.
    assert "command not found" not in result.stderr, result.stderr
    return result


@pytest.fixture
def configured_launcher_python(tmp_path, monkeypatch):
    python3 = tmp_path / "python3"
    python3.write_text("#!/bin/sh\nexit 7\n", encoding="utf-8")
    python3.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=os.pathsep)
    monkeypatch.setenv("AGENTSTACK_PYTHON", sys.executable)


# Everything claude_accept_trust_dialog needs, in one place, so a new guard it
# calls cannot be left out of the extraction.
def _claude_trust_helpers() -> str:
    return "\n".join(_extract(name) for name in (
        "pane_nonblank_tail",
        "pane_normalize_nbsp",
        "claude_trust_dialog_present",
        "claude_user_prompt_present",
        "claude_choice_block_kind",
        "claude_trust_screen_to_answer",
        "claude_unknown_choice_present",
        "trust_target_matches",
        "claude_accept_trust_dialog",
    ))


def _ready(pane: str) -> bool:
    script = _extract("pane_nonblank_tail") + "\n" + _extract("codex_pane_ready") + '\ncodex_pane_ready "$PANE"\n'
    return _run_bash(script, {"PANE": pane}).returncode == 0


def test_readiness_accepts_every_observed_idle_footer():
    # The regression: this footer used to read as "not ready" for 90s.
    assert _ready(_FOOTER_TESTER)
    assert _ready(_FOOTER_CONTEXT)
    assert _ready(_FOOTER_SHORTCUTS)


def test_readiness_rejects_dialogs_and_startup():
    # A pending model dialog is not readiness, even though the footer is drawn.
    assert not _ready(_MODEL_DIALOG)
    assert not _ready(_STARTING_UP)
    assert not _ready("")


def _codex_stub(tmpdir: pathlib.Path, help_text: str) -> None:
    stub = tmpdir / "codex"
    stub.write_text(
        "#!/bin/bash\n"
        'if [[ "$1" == "--help" ]]; then\n'
        f"  cat <<'EOF'\n{help_text}\nEOF\n"
        "  exit 0\n"
        "fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)


def _codex_lookup() -> str:
    """The binary lookup codex_approval_flags depends on, with the candidate
    rules it sources from hooks/codex-bin.sh."""
    lib = (_SPAWN.parent / "codex-bin.sh").read_text(encoding="utf-8")
    return lib + "\n" + _extract("codex_search_path") + "\n" + _extract("find_codex_bin") + "\n"


def _flags(help_text: str) -> str:
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = pathlib.Path(tmp)
        _codex_stub(tmpdir, help_text)
        script = _codex_lookup() + _extract("codex_approval_flags") + "\ncodex_approval_flags\n"
        return _run_bash(
            script, {"PATH": f"{tmpdir}:{os.environ['PATH']}"}
        ).stdout.strip()


def test_approval_flags_follow_the_installed_cli():
    # Current CLI (0.144.6 and later): --full-auto was removed.
    assert _flags("  -s, --sandbox <MODE>\n      --ask-for-approval <POLICY>") == \
        "--ask-for-approval never"
    # Older CLI that still has it.
    assert _flags("  -s, --sandbox <MODE>\n      --full-auto") == "--full-auto"
    # Unknown build: pass nothing rather than an argument it would reject.
    assert _flags("  -s, --sandbox <MODE>") == ""


def _flags_with_env(help_text: str | None, env: dict[str, str]) -> str:
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = pathlib.Path(tmp)
        run_env = {"HOME": tmp, **env}
        if help_text is None:
            # No codex anywhere: an empty PATH plus an empty ~/.local/bin.
            run_env["PATH"] = "/usr/bin:/bin"
        else:
            _codex_stub(tmpdir, help_text)
            run_env["PATH"] = f"{tmpdir}:/usr/bin:/bin"
        script = _codex_lookup() + _extract("codex_approval_flags") + "\ncodex_approval_flags\n"
        return _run_bash(script, run_env).stdout.strip()


_MODERN_HELP = "  -s, --sandbox <MODE>\n      --ask-for-approval <POLICY>"


def test_approval_policy_comes_from_the_installer_setting():
    assert _flags_with_env(_MODERN_HELP, {"AGENTSTACK_CODEX_CHILD_APPROVAL": "on-request"}) == \
        "--ask-for-approval on-request"
    # Empty setting is the product default, not "let codex decide".
    assert _flags_with_env(_MODERN_HELP, {"AGENTSTACK_CODEX_CHILD_APPROVAL": ""}) == \
        "--ask-for-approval never"


@pytest.mark.parametrize("policy", [None, "never", "untrusted"])
def test_standalone_codex_has_no_approval_arguments(policy):
    env = {"USE_CODEX": "true", "STANDALONE": "true"}
    if policy is not None:
        env["AGENTSTACK_CODEX_CHILD_APPROVAL"] = policy
    assert _flags_with_env(_MODERN_HELP, env) == ""


def test_missing_codex_on_the_spawner_path_still_pins_the_policy():
    # The dashboard runs under launchd's minimal PATH. Probing `codex --help`
    # there used to yield an empty string, and the child silently fell back to
    # Codex's own on-request default (2026-09-04).
    assert _flags_with_env(None, {}) == "--ask-for-approval never"


def _broken_codex_stub(tmpdir: pathlib.Path, *, exit_code: int, stderr: str = "") -> None:
    """A codex that is present but cannot answer --help: an npm wrapper whose
    platform package is missing, a binary for another architecture, ..."""
    stub = tmpdir / "codex"
    stub.write_text(
        "#!/bin/bash\n"
        f"printf '%s\\n' {stderr!r} >&2\n"
        f"exit {exit_code}\n",
        encoding="utf-8",
    )
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)


def _flags_with_broken_codex(*, exit_code: int, env: dict[str, str] | None = None):
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = pathlib.Path(tmp)
        _broken_codex_stub(
            tmpdir,
            exit_code=exit_code,
            stderr="Error: Missing optional dependency @openai/codex-darwin-arm64",
        )
        script = _codex_lookup() + _extract("codex_approval_flags") + "\ncodex_approval_flags\n"
        return _run_bash(
            script, {"HOME": tmp, "PATH": f"{tmpdir}:/usr/bin:/bin", **(env or {})}
        )


def test_a_codex_that_cannot_answer_help_still_pins_the_policy():
    """A failed probe is not evidence about the flags. The wrapper on the
    spawner's path crashed on a missing optional dependency (2026-09-17); the
    launcher read the empty help as "neither flag", passed nothing, and the
    child ran under Codex's on-request default, asking for approvals the
    operator's policy had turned off."""
    result = _flags_with_broken_codex(exit_code=1)
    assert result.stdout.strip() == "--ask-for-approval never"
    # A codex that cannot answer --version is not used at all (it would not
    # start a child either); the policy is pinned as for a missing one.
    assert "skipping codex" in result.stderr
    # The operator's policy still wins over the product default.
    result = _flags_with_broken_codex(
        exit_code=1, env={"AGENTSTACK_CODEX_CHILD_APPROVAL": "on-request"}
    )
    assert result.stdout.strip() == "--ask-for-approval on-request"


def test_an_empty_help_answer_is_a_failed_probe_not_an_unknown_build():
    # Exit 0 with nothing printed is what a wrapper that swallowed its child's
    # failure looks like. Only a help text that names neither flag means an
    # unknown build (test_approval_flags_follow_the_installed_cli).
    result = _flags_with_broken_codex(exit_code=0)
    assert result.stdout.strip() == "--ask-for-approval never"


def test_explicit_codex_bin_is_probed_instead_of_path():
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = pathlib.Path(tmp)
        _codex_stub(tmpdir, "  -s, --sandbox <MODE>\n      --full-auto")
        script = _codex_lookup() + _extract("codex_approval_flags") + "\ncodex_approval_flags\n"
        out = _run_bash(script, {"PATH": "/usr/bin:/bin", "HOME": tmp,
                                 "AGENTSTACK_CODEX_BIN": str(tmpdir / "codex")}).stdout.strip()
    assert out == "--full-auto"


def test_network_flag_defaults_on_and_honours_off():
    script = _extract("codex_network_flags") + "\ncodex_network_flags\n"
    assert _run_bash(script, {}).stdout.strip() == \
        "-c sandbox_workspace_write.network_access=true"
    for off in ("off", "0", "false"):
        assert _run_bash(script, {"AGENTSTACK_CODEX_NETWORK": off}).stdout.strip() == ""


def test_child_add_dirs_cover_project_presets_roots_and_operator_extras():
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        project = root / "proj with space"
        preset = root / "code"
        typeahead_root = root / "roots"
        extra = root / "extra"
        worktree_root = root / "durable-worktrees"
        legacy_worktree_root = root / "legacy-worktrees"
        child_home = root / "child.codex-home"
        for d in (project, preset, typeahead_root, extra, worktree_root,
                  legacy_worktree_root, child_home,
                  root / ".claude", root / ".codex", root / ".agentstack"):
            d.mkdir()
        add_dirs = _extract("codex_child_add_dirs").replace(
            "/tmp/cc-worktrees", str(legacy_worktree_root)
        )
        script = (
            f"HOME={shlex.quote(tmp)}\n"
            f"PROJECT_KEY={shlex.quote(str(project))}\n"
            f"WORKTREE_BASE={shlex.quote(str(worktree_root))}\n"
            f"AGENTSTACK_HOME_DIR={shlex.quote(str(root / '.agentstack'))}\n"
            + add_dirs
            + f"\ncodex_child_add_dirs {shlex.quote(str(child_home))}\n"
        )
        env = {
            "HOME": tmp,
            "AGENTSTACK_SPAWN_DIRS": f"~/code:{project}:/does/not/exist",
            "AGENTSTACK_SPAWN_ROOTS": str(typeahead_root),
            "AGENTSTACK_CODEX_ADD_DIRS": str(extra),
        }
        out = _run_bash(script, env).stdout.strip()
    got = out.split(":")
    real = lambda p: os.path.realpath(str(p))  # noqa: E731
    assert got == [real(project), real(preset), real(typeahead_root),
                   real(root / ".agentstack"), real(worktree_root),
                   real(legacy_worktree_root),
                   real(root / ".claude"),
                   real(root / ".codex"), real(child_home), real(extra)]
    # Missing entries are dropped, and the project appears once even though
    # it is also listed as a preset.
    assert "/does/not/exist" not in out


def test_worktree_child_add_dirs_include_only_the_shared_git_common_dir():
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        source = root / "source repo"
        worktree = root / "linked worktree"
        worktree_root = root / "worktrees"
        child_home = root / "child.codex-home"
        for d in (source, worktree_root, child_home, root / ".agentstack"):
            d.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q", str(source)], check=True)
        (source / "fixture.txt").write_text("fixture\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(source), "add", "fixture.txt"], check=True)
        subprocess.run([
            "git", "-C", str(source), "-c", "user.name=Fixture",
            "-c", "user.email=fixture@example.invalid",
            "commit", "-qm", "initial",
        ], check=True)
        subprocess.run([
            "git", "-C", str(source), "worktree", "add", "-q",
            "-b", "exp/Fixture", str(worktree),
        ], check=True)

        script = (
            f"HOME={shlex.quote(tmp)}\n"
            f"PROJECT_KEY={shlex.quote(str(worktree))}\n"
            f"WORKTREE_BASE={shlex.quote(str(worktree_root))}\n"
            f"WORKTREE_DIR={shlex.quote(str(worktree))}\n"
            f"AGENTSTACK_HOME_DIR={shlex.quote(str(root / '.agentstack'))}\n"
            + _extract("codex_child_add_dirs")
            + f"\ncodex_child_add_dirs {shlex.quote(str(child_home))}\n"
        )
        out = _run_bash(script, {"HOME": tmp}).stdout.strip()
    got = out.split(":")
    assert os.path.realpath(str(source / ".git")) in got
    assert os.path.realpath(str(worktree)) in got
    # The shared common dir is narrow: the source checkout's working tree and
    # the rest of the repository stay outside the child's writable roots.
    assert os.path.realpath(str(source)) not in got


def _bare_clone_and_worktree(base, common, worktree):
    origin = base / "origin"
    origin.mkdir()
    subprocess.run(["git", "init", "-q", str(origin)], check=True)
    (origin / "fixture.txt").write_text("fixture\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(origin), "add", "fixture.txt"], check=True)
    subprocess.run([
        "git", "-C", str(origin), "-c", "user.name=Fixture",
        "-c", "user.email=fixture@example.invalid",
        "commit", "-qm", "initial",
    ], check=True)
    subprocess.run(["git", "clone", "-q", "--bare", str(origin), str(common)], check=True)
    worktree.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([
        "git", "-C", str(common), "worktree", "add", "-q",
        "-b", "exp/Fixture", str(worktree),
    ], check=True)


def _run_codex_add_dirs(script_env, worktree, root):
    child_home = root / "child.codex-home"
    child_home.mkdir(parents=True, exist_ok=True)
    (root / ".agentstack").mkdir(parents=True, exist_ok=True)
    script = (
        f"HOME={shlex.quote(str(script_env['home']))}\n"
        f"PROJECT_KEY={shlex.quote(str(worktree))}\n"
        f"WORKTREE_BASE={shlex.quote(str(script_env['worktree_root']))}\n"
        f"WORKTREE_DIR={shlex.quote(str(worktree))}\n"
        f"AGENTSTACK_HOME_DIR={shlex.quote(str(script_env['agentstack_home']))}\n"
        + _extract("codex_child_add_dirs")
        + f"\ncodex_child_add_dirs {shlex.quote(str(child_home))}\n"
    )
    out = _run_bash(script, {"HOME": str(script_env['home'])}).stdout.strip()
    return out.split(":")


def test_worktree_child_add_dirs_reject_home_common_dir():
    with tempfile.TemporaryDirectory() as tmp:
        base = pathlib.Path(tmp)
        home = base / "home"
        home.mkdir()
        _bare_clone_and_worktree(base, home, home / "linked")
        got = _run_codex_add_dirs({
            "home": home,
            "worktree_root": base / "worktrees",
            "agentstack_home": base / ".agentstack",
        }, home / "linked", base)
    assert os.path.realpath(str(home)) not in got


def test_worktree_child_add_dirs_reject_home_parent_common_dir():
    with tempfile.TemporaryDirectory() as tmp:
        base = pathlib.Path(tmp)
        parent = base / "parent"
        parent.mkdir()
        home = parent / "home"
        _bare_clone_and_worktree(base, parent, home / "linked")
        got = _run_codex_add_dirs({
            "home": home,
            "worktree_root": base / "worktrees",
            "agentstack_home": base / ".agentstack",
        }, home / "linked", base)
    assert os.path.realpath(str(parent)) not in got


def test_worktree_child_add_dirs_reject_colon_common_dir():
    with tempfile.TemporaryDirectory() as tmp:
        base = pathlib.Path(tmp)
        source = base / "source:with-colon"
        source.mkdir()
        _bare_clone_and_worktree(base, source, base / "linked")
        prefix = base / "source"
        prefix.mkdir()
        got = _run_codex_add_dirs({
            "home": base,
            "worktree_root": base / "worktrees",
            "agentstack_home": base / ".agentstack",
        }, base / "linked", base)
    assert os.path.realpath(str(source)) not in got
    # Before the colon guard the list split at ':' and granted the unrelated
    # 'source' directory that happened to exist next to it.
    assert os.path.realpath(str(prefix)) not in got


def test_worktree_child_add_dirs_reject_case_insensitive_home_common_dir():
    with tempfile.TemporaryDirectory() as tmp:
        base = pathlib.Path(tmp)
        home = base / "probe-home"
        other_spelling = base / "Probe-Home"
        home.mkdir()
        _bare_clone_and_worktree(base, home, home / "linked")
        try:
            same = os.path.samefile(home, other_spelling)
        except OSError:
            same = False
        if not same:
            pytest.skip("requires a case-insensitive filesystem")
        got = _run_codex_add_dirs({
            "home": other_spelling,
            "worktree_root": base / "worktrees",
            "agentstack_home": base / ".agentstack",
        }, home / "linked", base)
    assert os.path.realpath(str(home)) not in got


def test_worktree_child_add_dirs_reject_symlinked_home_ancestor():
    with tempfile.TemporaryDirectory() as tmp:
        base = pathlib.Path(tmp)
        real = base / "real-ancestor"
        real.mkdir()
        link = base / "ancestor-link"
        link.symlink_to(real, target_is_directory=True)
        _bare_clone_and_worktree(base, real, real / "home" / "linked")
        got = _run_codex_add_dirs({
            "home": link / "home",
            "worktree_root": base / "worktrees",
            "agentstack_home": base / ".agentstack",
        }, real / "home" / "linked", base)
    assert os.path.realpath(str(real)) not in got


def test_default_worktree_is_created_below_install_root(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    subprocess.run(["git", "init", "-q", str(source)], check=True)
    subprocess.run(
        ["git", "-C", str(source), "config", "user.email", "fixture@example.invalid"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(source), "config", "user.name", "Fixture"], check=True
    )
    (source / "tracked.txt").write_text("fixture\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(source), "add", "tracked.txt"], check=True)
    subprocess.run(["git", "-C", str(source), "commit", "-qm", "fixture"], check=True)

    install_root = tmp_path / "install"
    child = "PersistentRoot-" + hashlib.sha256(
        str(tmp_path).encode("utf-8")
    ).hexdigest()[:12]
    script = "\n".join(
        (
            "set -e",
            f"HOME={shlex.quote(str(tmp_path / 'home'))}",
            f"AGENTSTACK_HOME_DIR={shlex.quote(str(install_root))}",
            _worktree_base_assignment(),
            "USE_WORKTREE=true",
            "WORKTREE_BASE_REV=",
            "WORKTREE_BASE_RESOLVED=",
            "WORKTREE_DIR=",
            "WORKTREE_SOURCE=",
            f'. {shlex.quote(str(_SPAWN.with_name("project-context.sh")))}',
            _extract("maybe_create_worktree"),
            f"maybe_create_worktree {shlex.quote(child)} {shlex.quote(str(source))}",
            'printf "%s\\n" "$WORKTREE_DIR"',
        )
    )
    result = _run_bash(script)
    assert result.returncode == 0, result.stderr
    worktree = pathlib.Path(result.stdout.strip())
    try:
        assert worktree == install_root / "worktrees" / child
        assert (worktree / "tracked.txt").read_text(encoding="utf-8") == "fixture\n"
    finally:
        subprocess.run(
            ["git", "-C", str(source), "worktree", "remove", "--force", str(worktree)],
            check=False,
            capture_output=True,
        )
        subprocess.run(
            ["git", "-C", str(source), "branch", "-D", f"exp/{child}"],
            check=False,
            capture_output=True,
        )


def test_worktree_root_override_is_used_and_synced_roots_stay_rejected(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    subprocess.run(["git", "init", "-q", str(source)], check=True)
    subprocess.run(
        ["git", "-C", str(source), "config", "user.email", "fixture@example.invalid"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(source), "config", "user.name", "Fixture"], check=True
    )
    (source / "tracked.txt").write_text("fixture\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(source), "add", "tracked.txt"], check=True)
    subprocess.run(["git", "-C", str(source), "commit", "-qm", "fixture"], check=True)

    child = "CustomRoot-" + hashlib.sha256(str(tmp_path).encode()).hexdigest()[:12]
    custom_root = tmp_path / "durable-worktrees"
    script = "\n".join(
        (
            "set -e",
            f"HOME={shlex.quote(str(tmp_path / 'home'))}",
            f"AGENTSTACK_HOME_DIR={shlex.quote(str(tmp_path / 'install'))}",
            _worktree_base_assignment(),
            "USE_WORKTREE=true",
            "WORKTREE_BASE_REV=",
            "WORKTREE_BASE_RESOLVED=",
            "WORKTREE_DIR=",
            "WORKTREE_SOURCE=",
            f'. {shlex.quote(str(_SPAWN.with_name("project-context.sh")))}',
            _extract("maybe_create_worktree"),
            f"maybe_create_worktree {shlex.quote(child)} {shlex.quote(str(source))}",
            'printf "%s\\n" "$WORKTREE_DIR"',
        )
    )
    result = _run_bash(script, {"AGENTSTACK_WORKTREE_ROOT": str(custom_root)})
    assert result.returncode == 0, result.stderr
    worktree = pathlib.Path(result.stdout.strip())
    try:
        assert worktree == custom_root / child
    finally:
        subprocess.run(
            ["git", "-C", str(source), "worktree", "remove", "--force", str(worktree)],
            check=False,
            capture_output=True,
        )
        subprocess.run(
            ["git", "-C", str(source), "branch", "-D", f"exp/{child}"],
            check=False,
            capture_output=True,
        )

    rejected = _run_bash(
        script,
        {"AGENTSTACK_WORKTREE_ROOT": str(tmp_path / "Obsidian" / "worktrees")},
    )
    assert rejected.returncode != 0
    assert "outside synced/vault folders" in rejected.stderr

    relative = _run_bash(script, {"AGENTSTACK_WORKTREE_ROOT": "relative-worktrees"})
    assert relative.returncode != 0
    assert "must be an absolute path" in relative.stderr


def test_launcher_owns_the_codex_flags_and_never_hands_off_to_a_user_launcher():
    text = _SPAWN.read_text(encoding="utf-8")
    assert "launch_codex_workspace.sh" not in text.replace(
        "a user-side launcher (~/.codex/bin/...)", ""
    ), "spawn_child.sh still defers to the user's ~/.codex/bin launcher"
    # Both launch paths apply network flags and the resolved writable roots.
    # (Written in the zsh/bash-shared subset: see test_child_shell_portability.)
    assert text.count('$(printf "%s" "$AGENTSTACK_CODEX_PERMISSION_FLAGS") $(printf "%s" "$AGENTSTACK_CODEX_NETWORK_FLAGS")') == 2
    assert text.count('for d in $(printf "%s" "$AGENTSTACK_CODEX_ADD_DIRS_RESOLVED"); do') == 2
    assert text.count('-e "AGENTSTACK_CODEX_ADD_DIRS_RESOLVED=$(codex_child_add_dirs "$CHILD_CODEX_HOME")"') == 2
    assert text.count('CHILD_CODEX_BIN="$(resolve_codex_bin)"') == 2
    assert text.count('-e "AGENTSTACK_CODEX_BIN=$CHILD_CODEX_BIN"') == 2
    assert text.count('env -u OPENAI_API_KEY "$AGENTSTACK_CODEX_BIN" -C "$PWD"') == 2
    assert 'env -u OPENAI_API_KEY codex -C "$PWD"' not in text


def _model_call(function: str, *args: str, extra_env=None, prelude: str = "") -> subprocess.CompletedProcess[str]:
    functions = ["normalize_claude_model", "normalize_codex_model",
                 "validate_codex_effort"]
    script = _model_catalog() + "\n" + "\n".join(
        _extract(name) for name in functions
    )
    command = " ".join([function, *(shlex.quote(arg) for arg in args)])
    if function == "normalize_claude_model":
        # As both launch paths do: resolve the aliases in the launching shell first.
        prelude = prelude or "load_claude_aliases || exit 1"
    return _run_bash(script + "\n" + prelude + "\n" + command + "\n", {"HOOKS_DIR": str(_ROOT / "hooks"), "CODEX_MODEL_HELPER": str(_ROOT / "dashboard/codex_models.py"), "CLAUDE_MODEL_HELPER": str(_ROOT / "dashboard/claude_models.py"), "CLAUDE_CONFIG_DIR": str(_ROOT / ".missing-test-claude-config"), "AGENTSTACK_PYTHON": sys.executable, "CODEX_HOME": str(_ROOT / ".missing-test-codex-home"), "AGENTSTACK_CODEX_BIN": "", **(extra_env or {})})


def test_model_catalog_fallback_preserves_aliases_and_old_ids_without_cli_version():
    expected = {
        ("normalize_claude_model", ""): "claude-opus-5-5",
        ("normalize_claude_model", "opus"): "claude-opus-5-5",
        ("normalize_claude_model", "opus[1m]"): "claude-opus-4-8[1m]",
        ("normalize_claude_model", "claude-opus-4-8"): "claude-opus-4-8",
        ("normalize_claude_model", "claude-opus-5"): "claude-opus-5",
        ("normalize_claude_model", "opus-5"): "claude-opus-5",
        ("normalize_claude_model", "opus-5[1m]"): "claude-opus-5[1m]",
        ("normalize_claude_model", "opus-5-5[1m]"): "claude-opus-5-5[1m]",
        ("normalize_claude_model", "opus-5-5-1m"): "claude-opus-5-5[1m]",
        ("normalize_claude_model", "opus55[1m]"): "claude-opus-5-5[1m]",
        ("normalize_claude_model", "sonnet"): "claude-sonnet-5-5",
        ("normalize_claude_model", "Sonnet 5.5"): "claude-sonnet-5-5",
        ("normalize_claude_model", "sonnet-5-5"): "claude-sonnet-5-5",
        ("normalize_claude_model", "sonnet55"): "claude-sonnet-5-5",
        ("normalize_claude_model", "sonnet5.5"): "claude-sonnet-5-5",
        ("normalize_claude_model", "sonnet-5.5"): "claude-sonnet-5-5",
        ("normalize_claude_model", "claude-sonnet-5-5"): "claude-sonnet-5-5",
        ("normalize_claude_model", "sonnet-5"): "claude-sonnet-5",
        ("normalize_claude_model", "sonnet5"): "claude-sonnet-5",
        ("normalize_claude_model", "claude-sonnet-5"): "claude-sonnet-5",
        ("normalize_claude_model", "opus-5-5"): "claude-opus-5-5",
        ("normalize_claude_model", "opus55"): "claude-opus-5-5",
        ("normalize_claude_model", "Opus 5.5"): "claude-opus-5-5",
        ("normalize_claude_model", "haiku"): "claude-haiku-4-5-20251001",
        ("normalize_claude_model", "haiku-4-5"): "claude-haiku-4-5-20251001",
        ("normalize_claude_model", "Haiku 4.5"): "claude-haiku-4-5-20251001",
        ("normalize_claude_model", "fable-5-1"): "claude-fable-5-1",
        ("normalize_claude_model", "Fable 5.1"): "claude-fable-5-1",
        ("normalize_claude_model", "sonnet-4-6"): "claude-sonnet-4-6",
        ("normalize_claude_model", "fable"): "claude-fable-5-1",
        ("normalize_claude_model", "claude-fable-5"): "claude-fable-5",
        ("normalize_claude_model", "claude-future-9"): "claude-future-9",
        ("normalize_codex_model", ""): "gpt-6-sol",
        ("normalize_codex_model", "sol"): "gpt-6-sol",
        ("normalize_codex_model", "terra"): "gpt-5.6-terra",
        ("normalize_codex_model", "luna"): "gpt-6-luna",
        ("normalize_codex_model", "astra"): "gpt-6-astra",
        ("normalize_codex_model", "gpt-6-astra"): "gpt-6-astra",
        ("normalize_codex_model", "gpt-5.5"): "gpt-5.5",
    }
    for (function, raw), normalized in expected.items():
        result = _model_call(function, raw, extra_env={"AGENTSTACK_CHILD_SHELL": "/usr/bin/false"})
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == normalized


def _claude_catalog_profile(tmp_path, rows, stale_in_ms=3_600_000):
    """A Claude Code model catalog whose "main" rows name newer models."""
    import time
    now = int(time.time() * 1000)
    models = [{"id": model, "section": section, "short_name": family, **extra}
              for model, section, family, extra in rows]
    path = tmp_path / "claude" / "cache" / "model-catalog" / "cache.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"version": 2, "fetchedAt": now - 1000, "staleAt": now + stale_in_ms,
                                "catalog": {"surface": "cc", "config": {"models": models}}}))
    return str(tmp_path / "claude")


_NEWER = [("claude-opus-6", "main", "Opus", {}), ("claude-sonnet-6", "main", "Sonnet", {}),
          ("claude-haiku-5", "main", "Haiku", {}), ("claude-fable-6", "main", "Fable", {}),
          ("claude-sonnet-5-5", "overflow", "Sonnet", {})]


@pytest.mark.parametrize("raw,expected", [
    ("", "claude-opus-6"), ("opus", "claude-opus-6"), ("sonnet", "claude-sonnet-6"),
    ("haiku", "claude-haiku-5"), ("fable", "claude-fable-6"),
    # Versioned aliases pin a generation and do not follow the catalog.
    ("sonnet-5-5", "claude-sonnet-5-5"), ("sonnet-5", "claude-sonnet-5"), ("opus-5-5", "claude-opus-5-5"),
    ("haiku-4-5", "claude-haiku-4-5-20251001"), ("opus[1m]", "claude-opus-4-8[1m]"),
])
def test_unversioned_aliases_follow_the_local_claude_catalog(tmp_path, raw, expected):
    profile = _claude_catalog_profile(tmp_path, _NEWER)
    result = _model_call("normalize_claude_model", raw, extra_env={"CLAUDE_CONFIG_DIR": profile})
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == expected


@pytest.mark.parametrize("raw,expected", [
    ("", "claude-opus-5-6"),
    ("opus", "claude-opus-5-6"),
    ("sonnet", "claude-sonnet-5-6"),
    ("fable", "claude-fable-5-2"),
    ("haiku", "claude-haiku-5-5"),
])
def test_launcher_uses_provider_alias_targets_with_multiple_main_rows(tmp_path, raw, expected):
    import time
    now = int(time.time() * 1000)
    data = {
        "version": 2, "fetchedAt": now - 1000, "staleAt": now + 3_600_000,
        "catalog": {"surface": "cc", "config": {
            "provider_alias_targets": {
                "opus": {"default": "claude-opus-5-6", "per_provider": {"bedrock": "claude-opus-9-9"}},
                "sonnet": {"default": "claude-sonnet-5-6", "per_provider": {"vertex": "claude-sonnet-9-9"}},
                "fable": {"default": "claude-fable-5-2", "per_provider": {"foundry": "claude-fable-9-9"}},
                "haiku": {"default": "claude-haiku-5-5", "per_provider": {"gateway": "claude-haiku-9-9"}},
            },
            "models": [
                {"id": "claude-opus-5-6", "section": "main", "short_name": "Opus"},
                {"id": "claude-opus-5-5", "section": "main", "short_name": "Opus"},
                {"id": "claude-fable-5-2", "section": "main", "short_name": "Fable"},
                {"id": "claude-sonnet-5-6", "section": "main", "short_name": "Sonnet"},
                {"id": "claude-sonnet-5-5", "section": "main", "short_name": "Sonnet"},
                {"id": "claude-haiku-5-5", "section": "main", "short_name": "Haiku"},
                {"id": "claude-sonnet-4-6", "section": "deprecated", "short_name": "Sonnet", "disabled": True},
            ],
        }},
    }
    path = tmp_path / "claude" / "cache" / "model-catalog" / "opus56-cc.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    result = _model_call("normalize_claude_model", raw, extra_env={"CLAUDE_CONFIG_DIR": str(tmp_path / "claude")})
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == expected


def test_warm_pool_identities_and_report_follow_the_same_resolution(tmp_path):
    profile = _claude_catalog_profile(tmp_path, _NEWER, stale_in_ms=-1)
    result = _model_call(
        "report_claude_alias", "Sonnet", "claude-sonnet-6",
        extra_env={"CLAUDE_CONFIG_DIR": profile},
        prelude='load_claude_aliases || exit 1; printf "%s %s\\n" "$CLAUDE_WARM_OPUS_MODEL" "$CLAUDE_WARM_SONNET_MODEL"')
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "claude-opus-6 claude-sonnet-6"
    assert "Claude model sonnet -> claude-sonnet-6 (local_catalog: catalog is stale)" in result.stderr


def test_alias_report_names_the_bundled_table_and_why(tmp_path):
    _versioned_claude(tmp_path / ".local/bin/claude", "2.1.280")
    env = {"HOME": str(tmp_path), "CHILD_SHELL": "/bin/bash", "PATH": "/usr/bin:/bin"}
    result = _model_call("report_claude_alias", "", "claude-opus-5-5",
                         extra_env=env, prelude="load_claude_aliases || exit 1")
    assert result.returncode == 0, result.stderr
    assert ("Claude model (default opus) -> claude-opus-5-5 "
            "(bundled: no readable local Claude Code model catalog)") in result.stderr
    pinned = _model_call("report_claude_alias", "sonnet-5", "claude-sonnet-5",
                         extra_env=env, prelude="load_claude_aliases || exit 1")
    assert pinned.stderr == ""


def _versioned_claude(path: pathlib.Path, version: str) -> pathlib.Path:
    # Native installs link `claude` to .../claude/versions/<version>.
    target = path.parent.parent / f"share-{version}" / "claude" / "versions" / version
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("#!/bin/sh\nexit 99\n")
    target.chmod(0o755)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(target)
    return path


def test_versions_are_checked_against_the_claude_the_child_runs(tmp_path):
    """~/.local/bin wins in the child; a newer claude elsewhere on PATH or in
    AGENTSTACK_CLAUDE_BIN must not unlock a model the child cannot run."""
    profile = _claude_catalog_profile(
        tmp_path, [("claude-sonnet-6", "main", "Sonnet", {"min_claude_code_version": "8.0.0"})])
    home = tmp_path / "home"
    child_claude = _versioned_claude(home / ".local/bin/claude", "2.0.0")
    newer = _versioned_claude(tmp_path / "pathbin/claude", "9.0.0")
    env = {"CLAUDE_CONFIG_DIR": profile, "HOME": str(home), "CHILD_SHELL": "/bin/bash",
           "PATH": f"{newer.parent}:/usr/bin:/bin", "AGENTSTACK_CLAUDE_BIN": str(newer)}
    result = _model_call("normalize_claude_model", "sonnet", extra_env=env,
                         prelude='load_claude_aliases || exit 1; echo "bin=$CLAUDE_CHILD_BIN" >&2')
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "claude-sonnet-5-5"
    assert f"bin={child_claude}" in result.stderr

    # The same binary is the one the child's command runs.
    launch = _run_bash(_extract("claude_child_launch_command") + "\nclaude_child_launch_command\n",
                       {"CHILD_SHELL": "/bin/bash"})
    assert '"${CLAUDE_CHILD_BIN:-claude}" --model "$CLAUDE_CHILD_MODEL"' in launch.stdout
    text = _SPAWN.read_text(encoding="utf-8")
    assert text.count('-e "CLAUDE_CHILD_BIN=$CLAUDE_CHILD_BIN"') == 2

    # With the child's claude new enough, the catalog row is used.
    (home / ".local/bin/claude").unlink()
    _versioned_claude(home / ".local/bin/claude", "8.0.0")
    result = _model_call("normalize_claude_model", "sonnet", extra_env=env)
    assert result.stdout.strip() == "claude-sonnet-6", result.stderr


@pytest.mark.parametrize("status,warm_type,model,claims", [
    ("opus ready (claude-opus-5-5)", "opus", "claude-opus-5-5", True),
    # Started before the catalog moved on: not the requested model.
    ("opus ready (claude-opus-5-5)", "opus", "claude-opus-6", False),
    # A pool that does not say which model it started is not trusted.
    ("opus ready", "opus", "claude-opus-5-5", False),
    ("sonnet ready (claude-opus-6)", "opus", "claude-opus-6", False),
    ("opus starting (claude-opus-6)", "opus", "claude-opus-6", False),
    ("opus ready (claude-opus-6[1m])", "opus", "claude-opus-6", False),
    ("opus ready (claude-opus-6)\nsonnet ready (claude-sonnet-6)", "sonnet", "claude-sonnet-6", True),
    ("opus ready (claude-opus-6)", "__skip_warm__", "claude-opus-6", False),
])
def test_warm_pool_is_claimed_only_for_the_model_it_started(status, warm_type, model, claims):
    result = _run_bash(_model_catalog() + f"\nwarm_pool_has_model {shlex.quote(warm_type)} {shlex.quote(model)} {shlex.quote(status)}\n")
    assert (result.returncode == 0) is claims, result.stderr
    assert 'warm_pool_has_model "$WARM_TYPE" "$CHILD_MODEL" "$WARM_STATUS"' in _SPAWN.read_text(encoding="utf-8")


def test_unresolvable_aliases_stop_the_launch_instead_of_guessing():
    result = _model_call("normalize_claude_model", "sonnet",
                         extra_env={"AGENTSTACK_PYTHON": "/usr/bin/false"})
    assert result.returncode != 0
    assert "could not resolve the Claude model aliases" in result.stderr
    unloaded = _model_call("normalize_claude_model", "sonnet", prelude=":")
    assert unloaded.returncode != 0
    assert "load_claude_aliases must run first" in unloaded.stderr
    assert unloaded.stdout.strip() == ""


def test_model_specific_effort_constraints_are_enforced():
    accepted = _model_call("validate_codex_effort", "gpt-5.6-sol", "ultra")
    assert accepted.returncode == 0
    assert accepted.stdout.strip() == "ultra"

    luna = _model_call("validate_codex_effort", "gpt-5.6-luna", "ultra")
    assert luna.returncode == 0
    assert luna.stdout.strip() == "ultra"

    legacy = _model_call("validate_codex_effort", "gpt-5.5", "max")
    assert legacy.returncode == 0
    assert legacy.stdout.strip() == "max"

    unknown = _model_call("validate_codex_effort", "gpt-5.6-sol", "extreme")
    assert unknown.returncode != 0
    assert "unknown Codex reasoning effort" in unknown.stderr


def test_both_launch_paths_use_the_shared_model_catalog():
    text = _SPAWN.read_text(encoding="utf-8")
    assert text.count('normalize_codex_model "$CLAUDE_MODEL"') == 2
    assert text.count('validate_codex_effort "$CHILD_MODEL" "$CODEX_EFFORT"') == 2
    assert text.count('normalize_claude_model "$CLAUDE_MODEL"') == 2
    assert '${CLAUDE_MODEL:-gpt-5.5}' not in text
    assert '"$CLAUDE_WARM_OPUS_MODEL")' in text
    assert '"$CLAUDE_WARM_SONNET_MODEL")' in text
    # Both Claude paths resolve the aliases first and say where they pointed.
    assert text.count("load_claude_aliases || exit 1") == 2
    assert text.count('report_claude_alias "$CLAUDE_MODEL" "$CHILD_MODEL"') == 2
    # No generation of an unversioned alias is fixed in the launcher.
    assert not re.search(r'^CLAUDE_(DEFAULT|WARM)_\w*MODEL="claude-', text, re.M)


def test_launcher_no_longer_hardcodes_full_auto():
    text = _SPAWN.read_text(encoding="utf-8")
    assert "--full-auto \\" not in text, "hardcoded --full-auto still in a launch line"
    # Both launch paths share one permission snapshot between ego setup and Codex.
    assert text.count('CODEX_CHILD_PERMISSION_FLAGS="$(codex_permission_flags)"') == 2
    assert text.count('prepare_codex_ego "$CODEX_CHILD_PERMISSION_FLAGS"') == 2
    assert text.count('-e "AGENTSTACK_CODEX_PERMISSION_FLAGS=$CODEX_CHILD_PERMISSION_FLAGS"') == 2
    assert text.count('$(printf "%s" "$AGENTSTACK_CODEX_PERMISSION_FLAGS")') == 2


def test_dead_child_fails_fast_instead_of_waiting_out_the_timeout():
    text = _SPAWN.read_text(encoding="utf-8")
    # The shared Codex watch checks liveness; both cold paths abort on it.
    assert "codex_session_alive" in _extract("codex_watch_initial_task")
    assert text.count("exited before starting its task") == 2


def test_unproven_mcp_error_is_not_explicit_session_absence():
    # An error string alone proves neither process death nor task startup.
    script = (
        'sleep() { :; }\n'
        'tmux() { echo "Error: required MCP server chosen failed to initialize"; return 1; }\n'
        'codex_initial_task_status() { echo unknown; }\n'
        'spawn_note() { printf "%s\\n" "$*"; }\n'
        + _extract("codex_session_alive") + "\n"
        + _extract("codex_watch_initial_task")
        + '\nSECONDS=0; codex_watch_initial_task Child task test /l id\n'
    )
    result = _run_bash(script)
    assert result.returncode == 3
    assert "died" not in result.stderr
    assert "confirmation unknown" in result.stdout


def test_trust_dialog_uses_carriage_return_and_has_a_hard_attempt_limit():
    helper = _extract("codex_accept_trust_dialog")
    script = _accept_script_with_screens(
        [_CODEX_TRUST_OLD], "codex_accept_trust_dialog",
        extra=_CODEX_TRUST_HELPERS, detected=True,
    )
    accepted = _run_bash(
        script, {"SCREEN_0": _CODEX_TRUST_OLD, "DETECTED_SCREEN": _CODEX_TRUST_OLD, "WORKTREE_DIR": str(_ROOT)},
    )
    assert accepted.returncode == 0
    assert accepted.stdout.strip() == "KEYS:send-keys -t Child C-m"
    assert "(1/10)" in accepted.stderr

    exhausted = _run_bash(
        helper + '\ncodex_accept_trust_dialog Child 11 10 test-prefix ""\n'
    )
    assert exhausted.returncode != 0
    assert exhausted.stdout == ""
    assert "persisted after 10 attempts" in exhausted.stderr

    text = _SPAWN.read_text(encoding="utf-8")
    # Codex: one shared watch (both cold paths) with its own attempt limit.
    watch = _extract("codex_watch_initial_task")
    assert "trust_max=10" in watch and "codex_accept_trust_dialog" in watch
    assert text.count('codex_watch_initial_task "$CHILD_NAME" "$CODEX_PROMPT"') == 2
    # Claude: both paths share one wait, which keeps the trust gate.
    claude_wait = _extract("wait_for_claude_ready")
    assert "trust_max=5" in claude_wait and "claude_accept_trust_dialog" in claude_wait
    assert text.count('if ! wait_for_claude_ready "$CHILD_NAME"') == 2


def test_claude_fresh_directory_trust_gate_is_not_mistaken_for_readiness():
    ready = _extract("pane_nonblank_tail") + "\n" + _extract("pane_normalize_nbsp") + "\n" + _extract("claude_trust_dialog_present") + "\n" + _extract("claude_pane_ready")
    trust = _claude_trust_helpers()

    gated = _run_bash(
        ready + '\nclaude_pane_ready "$PANE"\n',
        {"PANE": "Do you trust the files in this folder?\n  Yes\n  No"},
    )
    assert gated.returncode != 0

    prompt = _run_bash(
        ready + '\nclaude_pane_ready "$PANE"\n',
        {"PANE": "Claude Code\n\n❯ "},
    )
    assert prompt.returncode == 0

    # The helper decides from its own capture, so the stub shows the dialog.
    accepted = _run_bash(
        trust + "\nWORKTREE_DIR=$PWD; tmux() { case \"$1\" in display-message) pwd ;; capture-pane) printf '%s\\n' "
        "'Do you trust the files in this folder?' '  Yes' '  No' ;; "
        "*) printf '%s\\n' \"$*\" ;; esac; }\n"
        + "\nclaude_accept_trust_dialog Child 1 5 test-prefix\n"
    )
    assert accepted.returncode == 0
    assert accepted.stdout.strip() == "send-keys -t Child C-m"
    assert "Claude trust dialog detected" in accepted.stderr


def test_readiness_timeouts_fail_instead_of_injecting_into_unknown_ui():
    text = _SPAWN.read_text(encoding="utf-8")
    assert "injecting prompt anyway" not in text
    # Claude only: a cold Codex task is its argv and is never injected.
    # Both Claude paths go through the one shared wait.
    assert text.count("refusing to inject the task into an unknown screen state") == 1
    assert "refusing to inject" in _extract("wait_for_claude_ready")
    assert text.count("claude_accept_trust_dialog") == 2  # definition + shared wait
    assert text.count('if ! wait_for_claude_ready "$CHILD_NAME"') == 2


def test_prompt_injection_is_verified_in_every_launch_path():
    text = _SPAWN.read_text(encoding="utf-8")
    verifier = _extract("verify_injection")

    # Only a claimed warm Claude session still receives a paste, and verifies
    # it. Cold Claude starts take the prompt as their argv and, like Codex,
    # are watched until they act on it.
    assert text.count('verify_injection "$CHILD_NAME"') == 1
    assert text.count('flush_queued_prompt "$CHILD_NAME"') == 1
    assert text.count('codex_watch_initial_task "$CHILD_NAME"') == 2
    assert text.count('claude_watch_initial_task "$CHILD_NAME"') == 2
    assert "capture-pane" in verifier and "-S -1000" in verifier
    assert "kill-session" not in verifier


def test_injection_verifier_uses_scrollback_and_warns_without_killing():
    spawn_note = _extract("spawn_note")
    verifier = _extract("verify_injection")
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = pathlib.Path(tmp)
        incident_log = tmpdir / "spawn-incidents.log"
        tmux_log = tmpdir / "tmux.log"
        common = f"""
SPAWN_INCIDENT_LOG={str(incident_log)!r}
INJECTION_VERIFIED=false
{spawn_note}
{_extract("injection_match_key")}
{_extract("injection_utf8_locale")}
{verifier}
sleep() {{ :; }}
"""
        delivered = _run_bash(
            common
            + f"""
tmux() {{
    printf '%s\\n' "$*" >> {str(tmux_log)!r}
    printf '%s\\n' 'Canonical task' 'begins with details'
}}
verify_injection Child 'Canonical task begins with details'
printf '%s\\n' "$INJECTION_VERIFIED"
"""
        )
        assert delivered.returncode == 0, delivered.stderr
        assert delivered.stdout.strip() == "true"
        assert "injected ok (Child)" in incident_log.read_text(encoding="utf-8")
        assert "-S -1000" in tmux_log.read_text(encoding="utf-8")

        incident_log.unlink()
        tmux_log.unlink()
        missing = _run_bash(
            common
            + f"""
tmux() {{ printf '%s\\n' "$*" >> {str(tmux_log)!r}; }}
status=0
verify_injection Child 'Task text that never arrived' || status=$?
printf '%s\\n' "$status"
"""
        )
        assert missing.returncode == 0, missing.stderr
        assert missing.stdout.strip() == "1"
        warning = incident_log.read_text(encoding="utf-8")
        assert "injection not verified (Child)" in warning
        assert "do not close the child on this message alone" in warning
        assert "close the child session" not in warning
        assert "kill-session" not in tmux_log.read_text(encoding="utf-8")


def _verifier_env(tmpdir: pathlib.Path) -> str:
    return f"""
SPAWN_INCIDENT_LOG={str(tmpdir / 'spawn-incidents.log')!r}
INJECTION_VERIFIED=false
{_extract("spawn_note")}
{_extract("injection_match_key")}
{_extract("injection_utf8_locale")}
{_extract("verify_injection")}
sleep() {{ :; }}
"""


def test_injection_verifier_matches_a_markdown_heading_the_repl_renders_without_hashes():
    # Claude Code renders a submitted `## Role: ...` line as `Role: ...`, so a
    # needle that keeps the hashes can never match (2026-09-08: two healthy
    # children were reported FAILED). Both sides drop the Markdown markers.
    with tempfile.TemporaryDirectory() as tmp:
        result = _run_bash(
            _verifier_env(pathlib.Path(tmp))
            + """
tmux() {
    printf '%s\\n' '❯ Role: 引用文献' '  Task summary: ハチ論文 Tier A — 注入検証' \\
        '  これは spawn_child.sh の verify_injection を再現するテスト'
}
verify_injection Child '## Role: 引用文献
## Task summary: ハチ論文 Tier A — 注入検証

これは spawn_child.sh の verify_injection を再現するテスト'
printf '%s\\n' "$INJECTION_VERIFIED"
"""
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "true"


def test_injection_verifier_slices_the_needle_by_character_under_a_c_locale():
    # ${var:0:N} counts bytes under LC_ALL=C and cuts Japanese text
    # mid-character; the needle then is invalid UTF-8 and never matches.
    with tempfile.TemporaryDirectory() as tmp:
        result = _run_bash(
            _verifier_env(pathlib.Path(tmp))
            + """
export LC_ALL=C
tmux() {
    printf '%s\\n' '❯ あなたは Child（親: Parent）。この起動は embed-task mode です。' \\
        '  ORRERY Mail への登録は親が完了済み・儀式不要です。'
}
verify_injection Child 'あなたは Child（親: Parent）。この起動は embed-task mode です。ORRERY Mail への登録は親が完了済み・儀式不要です。'
printf '%s\\n' "$INJECTION_VERIFIED"
"""
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "true"


def test_codex_binary_is_found_under_per_user_node_prefixes():
    # The dashboard's launchd PATH is minimal; codex installed through nvm,
    # nodebrew or ~/.npm-global must still be found (2026-09-08: NEW AGENT
    # Codex spawn failed with "Codex CLI not found" on a nodebrew host).
    with tempfile.TemporaryDirectory() as tmp:
        home = pathlib.Path(tmp)
        prefix = home / ".nodebrew" / "current" / "bin"
        prefix.mkdir(parents=True)
        fake = prefix / "codex"
        fake.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        fake.chmod(0o755)
        script = f"{_codex_lookup()}\n{_extract('resolve_codex_bin')}\nresolve_codex_bin\n"
        found = _run_bash(script, {"HOME": str(home), "PATH": "/usr/bin:/bin",
                                   "AGENTSTACK_CODEX_BIN": ""})
        assert found.returncode == 0, found.stderr
        assert found.stdout.strip() == str(fake)

        # A stale explicit path falls through to the search instead of failing.
        stale = _run_bash(script, {"HOME": str(home), "PATH": "/usr/bin:/bin",
                                   "AGENTSTACK_CODEX_BIN": str(home / "gone" / "codex")})
        assert stale.returncode == 0, stale.stderr
        assert stale.stdout.strip() == str(fake)

        # Nothing anywhere: the launcher still says so instead of guessing.
        missing = _run_bash(script, {"HOME": str(home / "empty"), "PATH": "/usr/bin:/bin",
                                     "AGENTSTACK_CODEX_BIN": ""})
        assert missing.returncode == 1
        assert "no usable Codex CLI found" in missing.stderr


def test_injection_verifier_accepts_the_prompt_tail_when_the_head_scrolled_off():
    # Claude Code runs on the alternate screen: tmux keeps no scrollback, and a
    # task taller than the viewport shows only its last lines. The verifier
    # must accept the tail of the prompt (2026-09-08: history_size 0 on every
    # Claude pane; healthy children were reported FAILED).
    prompt = "あなたは Child（親: Parent）。以下のタスクが正本です。\n" + "\n".join(
        f"- 手順 {i}: 中身" for i in range(80)
    ) + "\n完了したら send_message で Parent に報告してください。"
    with tempfile.TemporaryDirectory() as tmp:
        result = _run_bash(
            _verifier_env(pathlib.Path(tmp))
            + """
tmux() {
    printf '%s\\n' '  - 手順 78: 中身' '  - 手順 79: 中身' \\
        '  完了したら send_message で Parent に報告してください。' '✻ Thinking…'
}
verify_injection Child "$PROMPT"
printf '%s\\n' "$INJECTION_VERIFIED"
""",
            {"PROMPT": prompt},
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "true"


def test_injection_verifier_waits_thirty_seconds():
    verifier = _extract("verify_injection")
    assert "waited < 30" in verifier
    assert "waited < 10" not in verifier


def test_queued_claude_prompt_is_flushed_with_an_empty_submit():
    flush = _extract("flush_queued_prompt")
    spawn_note = _extract("spawn_note")
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = pathlib.Path(tmp)
        flushed = tmpdir / "flushed"
        tmux_log = tmpdir / "tmux.log"
        result = _run_bash(
            f"""
SPAWN_INCIDENT_LOG={str(tmpdir / 'spawn-incidents.log')!r}
{spawn_note}
{flush}
sleep() {{ :; }}
tmux() {{
    printf '%s\\n' "$*" >> {str(tmux_log)!r}
    if [[ "$1" == capture-pane ]]; then
        [[ -f {str(flushed)!r} ]] || printf '%s\\n' 'Press up to edit queued messages'
    elif [[ "$1" == send-keys ]]; then
        : > {str(flushed)!r}
    fi
}}
flush_queued_prompt Child
"""
        )
        assert result.returncode == 0, result.stderr
        calls = tmux_log.read_text(encoding="utf-8")
        assert "send-keys -t Child C-m" in calls
        assert flushed.exists()


def _run_send_prompt(tmpdir: pathlib.Path, prompt: str, input_line: str) -> list[str]:
    tmux_log = tmpdir / "tmux.log"
    pasted = tmpdir / "pasted"
    result = _run_bash(
        f"""
{_extract("injection_utf8_locale")}
{_extract("resubmit_if_left_in_input")}
{_extract("send_prompt_to_pane")}
sleep() {{ :; }}
tmux() {{
    printf '%s\\n' "$*" >> {str(tmux_log)!r}
    case "$1" in
        load-buffer) cat "$4" > {str(pasted)!r} ;;
        capture-pane) printf '%s\\n' '› earlier history line' {input_line!r} ;;
    esac
    return 0
}}
send_prompt_to_pane Child "$PROMPT" 0.5
""",
        env={"PROMPT": prompt},
    )
    assert result.returncode == 0, result.stderr
    assert pasted.read_text(encoding="utf-8") == prompt
    return tmux_log.read_text(encoding="utf-8").splitlines()


def test_prompt_is_pasted_as_bracketed_paste_then_submitted():
    prompt = "Child agent startup. AGENT_NAME=Child; parent=Parent.\n2行目"
    with tempfile.TemporaryDirectory() as tmp:
        calls = _run_send_prompt(pathlib.Path(tmp), prompt, "› Ask Codex to do anything")
    paste = next(i for i, c in enumerate(calls) if c.startswith("paste-buffer -p -d "))
    assert calls[paste].endswith("-t Child")
    assert calls[paste + 1] == "send-keys -t Child C-m"
    assert not any(c.startswith("send-keys -t Child -l") for c in calls)
    assert calls.count("send-keys -t Child C-m") == 1


def test_prompt_left_in_the_input_box_is_submitted_once_more():
    prompt = "Child agent startup. AGENT_NAME=Child; parent=Parent."
    for input_line in ("› Child agent startup. AGENT_NAME=Chi", "❯ [Pasted text #1 +40 lines]",
                       "› [Pasted Content 5120 chars]"):
        with tempfile.TemporaryDirectory() as tmp:
            calls = _run_send_prompt(pathlib.Path(tmp), prompt, input_line)
        assert calls.count("send-keys -t Child C-m") == 2, input_line


def test_optional_terminal_open_is_detached_from_spawn_completion():
    text = _SPAWN.read_text(encoding="utf-8")
    helper = _extract("open_child_terminal")
    assert '(_open_child_terminal "$1") </dev/null >/dev/null 2>&1 &' in helper
    assert "optional observer side effect" in text


def test_preregistered_standalone_contract_is_parentless_and_direct_prompted():
    text = _SPAWN.read_text(encoding="utf-8")
    prereg = text[text.index("# --- Pre-registered mode ---"):
                  text.index("# --- Argument validation ---")]

    assert 'STANDALONE=false' in text
    assert '--standalone requires --pre-registered' in text
    assert 'if [[ "$STANDALONE" != true ]]; then' in prereg
    assert 'TMUX_ENV_ARGS+=(-e "PARENT_AGENT=$PARENT_NAME")' in prereg
    assert "a standalone agent with no parent" in prereg
    assert prereg.count("${TASK}") >= 2
    # Claude pastes; the Codex task is the child's argv.
    assert prereg.count('send_prompt_to_pane "$CHILD_NAME"') == 1
    assert 'codex_watch_initial_task "$CHILD_NAME" "$CODEX_PROMPT"' in prereg
    assert "\\033[200~" not in prereg


def test_child_window_opens_in_the_background_by_default():
    text = _SPAWN.read_text(encoding="utf-8")
    assert "open -na Ghostty.app" not in text, "child window still steals focus"
    assert "open ${open_bg[@]+\"${open_bg[@]}\"} -na Ghostty.app" in text
    assert 'AGENTSTACK_FOCUS_CHILD' in text
    # iTerm and Terminal open the same way, through LaunchServices with the
    # same background flag, and never through an Apple Event.
    assert 'open ${open_bg[@]+"${open_bg[@]}"} -b "$bundle" "$open_file"' in text
    assert "osascript -e" not in text


@pytest.mark.parametrize("terminal", ["ghostty", "terminal"])
def test_child_terminal_uses_configured_python(tmp_path, configured_launcher_python, terminal):
    interpreter = tmp_path / "selected python"
    interpreter.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\n", encoding="utf-8")
    interpreter.chmod(0o755)
    open_stub = tmp_path / "open"
    open_stub.write_text(
        "#!/bin/bash\n"
        'for arg in "$@"; do\n'
        '    if [[ "$arg" == -e ]]; then shift; exec "$@"; fi\n'
        '    shift\n'
        'done\n'
        'exec /bin/bash "$arg"\n',
        encoding="utf-8",
    )
    open_stub.chmod(0o755)
    script = "\n".join((
        _extract("terminal_adapter"),
        _extract("_open_child_terminal"),
        "_open_child_terminal Child",
    ))
    result = _run_bash(script, {
        "AGENTSTACK_PYTHON": str(interpreter),
        "TERMINAL_SETTING": terminal,
        "TMPDIR": str(tmp_path),
    })
    assert result.returncode == 0, result.stderr
    consumer = _ROOT / "bin/lib/runtime_tmux_consumer.py"
    assert result.stdout.splitlines() == [str(consumer), "attach-session", "-t", "Child"]


def test_proxy_recovers_python_from_agentstack_mail_env_when_caller_omits_it():
    runner = _ROOT / "integrations" / "codex_app" / "plugin" / "scripts" / "run-mcp.sh"
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        home = root / "home"
        bridge = root / "bridge"
        home.mkdir()
        bridge.mkdir()
        log = root / "python.log"
        selected = root / "selected-python"
        selected.write_text(
  "#!/bin/bash\n"
  'printf \'%s\\n\' "$0|$1" > "$AGENTSTACK_TEST_PYTHON_LOG"\n',
  encoding="utf-8",
        )
        selected.chmod(selected.stat().st_mode | stat.S_IEXEC)
        mail_env = root / "service.env"
        mail_env.write_text(
  f'AGENTSTACK_PYTHON="{selected}"\n'
  "HTTP_BEARER_TOKEN=unused-in-disabled-mode\n",
  encoding="utf-8",
        )
        env = os.environ.copy()
        env.pop("AGENTSTACK_PYTHON", None)
        env.update({
  "HOME": str(home),
  "AGENTSTACK_CODEX_APP_INSTALL_DIR": str(bridge),
  "AGENTSTACK_MAIL_ENV": str(mail_env),
  "AGENTSTACK_MAIL_HTTP_BEARER_MODE": "disabled",
  "AGENTSTACK_TEST_PYTHON_LOG": str(log),
        })
        result = subprocess.run(
  ["bash", str(runner)],
  cwd=_ROOT,
  env=env,
  text=True,
  stdout=subprocess.PIPE,
  stderr=subprocess.PIPE,
  check=False,
        )
        assert result.returncode == 0, result.stderr
        assert log.read_text(encoding="utf-8").startswith(f"{selected}|")



def test_launcher_normalization_uses_configured_cli_version():
    for version, expected in [("0.158.0", "gpt-6-sol"), ("0.159.0", "gpt-6.1-sol"), ("0.159.1", "gpt-6.1-sol")]:
        with tempfile.TemporaryDirectory() as directory:
            binary = pathlib.Path(directory) / "codex"
            binary.write_text(f'#!/bin/sh\n[ "$1" = --version ] || exit 2\necho "codex-cli {version}"\n')
            binary.chmod(0o755)
            for requested in ("", "sol"):
                result = _model_call("normalize_codex_model", requested, extra_env={"AGENTSTACK_CODEX_BIN": str(binary)})
                assert result.returncode == 0, result.stderr
                assert result.stdout.strip() == expected




# --- 2026-09-03: trust dialogs and padded panes -------------------------------

_CLAUDE_SAFETY_CHECK = (
    " Accessing workspace:\n /Users/example/code/project\n"
    " Quick safety check: Is this a project you created or one you trust? (Like your\n"
    " own code, a well-known open source project, or work from your team). If not,\n"
    " take a moment to review what's in this folder first.\n"
    " Claude Code'll be able to read, edit, and execute files here.\n"
    " Security guide\n ❯ No, exit\n   Yes, I trust this folder\n"
    " Enter to confirm · Esc to cancel\n" + "\n" * 12
)
_CLAUDE_SAFETY_CHECK_YES_SELECTED = _CLAUDE_SAFETY_CHECK.replace(
    " ❯ No, exit\n   Yes, I trust this folder", "   No, exit\n ❯ Yes, I trust this folder"
)
_CODEX_FOOTER_PADDED = (
    "› Ask Codex to do anything\n\n"
    "  gpt-5.6-sol low · Context 100% left · ~/code/project · weekly 74% left\n"
    + "\n" * 20
)
_CODEX_TRUST_IN_SCROLLBACK = (
    "> You are in /Users/example/code/project\n"
    "  Do you trust the contents of this directory? Working with untrusted contents\n"
    "› 1. Yes, continue\n  2. No, quit\n  Press enter to continue\n"
    + "\n" * 8
    + _CODEX_FOOTER_PADDED
)


def _helpers() -> str:
    return "\n".join(
        _extract(name)
        for name in (
            "pane_nonblank_tail",
            "pane_normalize_nbsp",
            "codex_trust_dialog_present",
            "claude_trust_dialog_present",
        )
    )


def test_claude_safety_check_dialog_is_never_readiness():
    ready = _helpers() + "\n" + _extract("claude_pane_ready")
    # The selected row also starts with the cursor glyph ("❯ No, exit"); the
    # old bare-prompt regex read that as an empty input row and typed the task
    # into the dialog, and the following Enter chose "No, exit".
    assert _run_bash(ready + '\nclaude_pane_ready "$PANE"\n', {"PANE": _CLAUDE_SAFETY_CHECK}).returncode != 0
    assert _run_bash(ready + '\nclaude_pane_ready "$PANE"\n', {"PANE": _CLAUDE_SAFETY_CHECK_YES_SELECTED}).returncode != 0
    assert _run_bash(ready + '\nclaude_pane_ready "$PANE"\n', {"PANE": "Claude Code\n\n❯ \n" + "\n" * 30}).returncode == 0


# Claude Code 2.1.282 startup screen, captured from a failed spawn: the empty
# input row carries a placeholder and there is no "for shortcuts" footer.
_CLAUDE_2_1_282_STARTUP = "\n".join([
    "",
    "",
    "─" * 80,
    '❯ Try "fix lint errors"',
    "─" * 80,
    "  project | Opus 5.5",
    "  ⏵⏵ auto mode on (shift+tab to cycle) · ← for agents",
])


def test_claude_2_1_282_placeholder_prompt_is_readiness():
    ready = _helpers() + "\n" + _extract("claude_pane_ready")
    assert _run_bash(ready + '\nclaude_pane_ready "$PANE"\n', {"PANE": _CLAUDE_2_1_282_STARTUP}).returncode == 0
    # The dialogs stay not ready even though their selected row starts with ❯.
    assert _run_bash(ready + '\nclaude_pane_ready "$PANE"\n', {"PANE": _CLAUDE_SAFETY_CHECK}).returncode != 0
    assert _run_bash(ready + '\nclaude_pane_ready "$PANE"\n', {"PANE": _CLAUDE_SAFETY_CHECK_YES_SELECTED}).returncode != 0


def test_claude_terminal_readers_use_configured_python(configured_launcher_python):
    chrome_choice = (
        "❯ No, keep browser tools off\n"
        "  Yes, use my browser\n"
        "Enter to confirm · Esc to keep browser tools off"
    )
    helpers = "\n".join((
        _helpers(),
        _extract("claude_pane_ready"),
        _extract("claude_chrome_question_current"),
    ))
    for function, screen, expected in (
        ("claude_pane_ready", _CLAUDE_2_1_282_STARTUP, 0),
        ("claude_pane_ready", chrome_choice, 1),
        ("claude_chrome_question_current", chrome_choice, 0),
        ("claude_chrome_question_current", _CLAUDE_2_1_282_STARTUP, 1),
    ):
        result = _run_bash(helpers + f'\n{function} "$PANE"\n', {"PANE": screen})
        assert result.returncode == expected, (function, result)


def test_spawn_child_parses_tools_with_configured_python(configured_launcher_python):
    # Tools are parsed before argument validation, registration, or launch.
    result = _run_bash(
        '/bin/bash "$SPAWN" --base default --standalone "example task"',
        {"SPAWN": str(_SPAWN)},
    )
    assert result.returncode == 1
    assert "--standalone requires --pre-registered" in result.stderr


def test_spawn_child_policy_and_json_use_configured_python(configured_launcher_python):
    script = "\n".join((
        "set -eu",
        _extract("claude_chrome_prompt_block"),
        _extract("parse_resource_paths_json"),
        "CLAUDE_CHILD_CHROME=true CLAUDE_CHILD_CHROME_DEVICE=test-device STANDALONE=true",
        "claude_chrome_prompt_block",
        r"printf '\n'",
        """parse_resource_paths_json 'src/file.sh, "docs/a,b.md"'""",
    ))
    result = _run_bash(script, {"HOOKS_DIR": str(_ROOT / "hooks")})
    assert result.returncode == 0, result.stderr
    assert "deviceId test-device" in result.stdout
    assert json.loads(result.stdout.splitlines()[-1]) == ["src/file.sh", "docs/a,b.md"]


def test_claude_safety_check_detector_sees_both_wordings():
    detector = _helpers()
    for pane in (_CLAUDE_SAFETY_CHECK, "Do you trust the files in this folder?\n  Yes\n  No\n"):
        assert _run_bash(detector + '\nclaude_trust_dialog_present "$PANE"\n', {"PANE": pane}).returncode == 0
    assert _run_bash(detector + '\nclaude_trust_dialog_present "$PANE"\n', {"PANE": "Claude Code\n\n❯ \n"}).returncode != 0


def _accept_with_screens(screens: list[str]) -> str:
    """Run claude_accept_trust_dialog against a tmux stub that returns the given
    capture-pane screens in order and records every send-keys."""
    stub_lines = [
        # capture-pane runs inside $(...), so the cursor lives in a file rather
        # than a shell variable that a subshell would lose.
        'SCREEN_IDX_FILE="$(mktemp)"; printf 0 > "$SCREEN_IDX_FILE"',
        "tmux() {",
        '  case "$1" in',
        "    display-message) pwd ;;",
        "    capture-pane)",
        '      local idx; idx="$(cat "$SCREEN_IDX_FILE")"',
        '      printf \'%s\' "${SCREENS[$idx]}"',
        '      if (( idx + 1 < ${#SCREENS[@]} )); then printf %s "$((idx + 1))" > "$SCREEN_IDX_FILE"; fi',
        "      ;;",
        "    send-keys)",
        '      printf \'KEYS:%s\\n\' "$*"',
        "      ;;",
        "  esac",
        "}",
        "sleep() { :; }",
    ]
    env = {f"SCREEN_{i}": screen for i, screen in enumerate(screens)}
    env["WORKTREE_DIR"] = str(_ROOT)
    script = (
        "SCREENS=(" + " ".join(f'"$SCREEN_{i}"' for i in range(len(screens))) + ")\n"
        + "\n".join(stub_lines)
        + "\n"
        + _claude_trust_helpers()
        + "\nclaude_accept_trust_dialog Child 1 5 test-prefix\n"
    )
    return _run_bash(script, env).stdout


def test_claude_trust_tolerates_spacing_but_never_accepts_a_new_action():
    pane = _CLAUDE_SAFETY_CHECK_YES_SELECTED.replace("Yes, I trust", "YES,  I TRUST").replace(
        "Enter to confirm · Esc to cancel", "enter confirm • esc cancel")
    assert "Child C-m" in _accept_with_screens([pane])
    assert "KEYS:" not in _accept_with_screens([pane.replace("I TRUST", "I SHARE")])
    assert "KEYS:" not in _accept_with_screens(["Do you trust this folder?\n  No"])


def test_claude_trust_without_heading_requires_complete_controls():
    menu = "   No, exit\n ❯ Yes, I trust this folder\n"
    assert "Child C-m" in _accept_with_screens([menu + " ENTER  to confirm · esc to cancel\n"])
    for footer in ("", "Enter to confirm", "Enter confirm another operation",
                   "Enter to confirm · Esc to cancel something else"):
        other = "Different question?\n" + menu + footer
        assert "KEYS:" not in _accept_with_screens([other])
        assert "Child C-m" not in _accept_with_screens([_CLAUDE_SAFETY_CHECK, other])


def test_claude_safety_check_moves_to_yes_before_confirming():
    out = _accept_with_screens([_CLAUDE_SAFETY_CHECK, _CLAUDE_SAFETY_CHECK_YES_SELECTED])
    keys = [line for line in out.splitlines() if line.startswith("KEYS:")]
    assert keys == ["KEYS:send-keys -t Child Down", "KEYS:send-keys -t Child C-m"]


def test_claude_safety_check_confirms_directly_when_yes_is_selected():
    out = _accept_with_screens([_CLAUDE_SAFETY_CHECK_YES_SELECTED])
    keys = [line for line in out.splitlines() if line.startswith("KEYS:")]
    assert keys == ["KEYS:send-keys -t Child C-m"]


def test_claude_safety_check_never_presses_enter_on_no_exit():
    # Down did not move the cursor (screen unchanged): refuse to confirm.
    out = _accept_with_screens([_CLAUDE_SAFETY_CHECK, _CLAUDE_SAFETY_CHECK])
    keys = [line for line in out.splitlines() if line.startswith("KEYS:")]
    assert keys == ["KEYS:send-keys -t Child Down"]


def test_codex_readiness_survives_a_padded_pane():
    ready = _helpers() + "\n" + _extract("codex_pane_ready")
    assert _run_bash(ready + '\ncodex_pane_ready "$PANE"\n', {"PANE": _CODEX_FOOTER_PADDED}).returncode == 0


def test_codex_polls_capture_the_visible_screen_only():
    # A capture with scrollback kept an already-accepted trust dialog in view,
    # so the launcher pressed Enter on every poll and never reached readiness.
    text = _SPAWN.read_text(encoding="utf-8")
    assert 'capture-pane -t "$CHILD_NAME" -p -S -30' not in text
    # The shared Claude wait plus the shared Codex watch.
    assert 'pane_text=$(tmux capture-pane -t "$session_name" -p 2>/dev/null || true)' in _extract("wait_for_claude_ready")
    assert 'if pane_text="$(tmux capture-pane -t "$session_name" -p 2>/dev/null)"; then' in _extract("codex_watch_initial_task")


def test_child_shell_never_sources_a_user_bootstrap():
    text = _SPAWN.read_text(encoding="utf-8")
    assert "codex_agent_bootstrap" not in text


def test_child_proxy_configs_carry_the_bearer_mode():
    # Claude and Codex start the proxy with the config's env table only, so
    # the mode must be written there or the proxy defaults to "auto" and
    # exits on a bearer-disabled service env before answering initialize.
    text = _SPAWN.read_text(encoding="utf-8")
    child_home_helper = (_ROOT / "hooks" / "child_resume.py").read_text(
        encoding="utf-8"
    )
    # The Claude child's config is written by hooks/child_tools.py for both
    # the launcher and the dashboard resume.
    assert "hooks/child_tools.py" in text or "child_tools.py\" claude-config" in text
    child_tools_text = (_ROOT / "hooks" / "child_tools.py").read_text(encoding="utf-8")
    assert "AGENTSTACK_MAIL_HTTP_BEARER_MODE=args.bearer_mode," in child_tools_text
    assert (
        '"AGENTSTACK_MAIL_HTTP_BEARER_MODE = " + _toml_string(bearer_mode)'
        in child_home_helper
    )
    run_mcp = (_ROOT / "integrations" / "codex_app" / "plugin" / "scripts" / "run-mcp.sh").read_text(encoding="utf-8")
    assert 'env["AGENTSTACK_PYTHON"] = args.python_bin' in child_tools_text
    assert (
        'lines.append("AGENTSTACK_PYTHON = " + _toml_string(python_bin))'
        in child_home_helper
    )
    assert "read -r MCP_AGENT_MAIL_TOKEN" not in run_mcp
    assert "  AGENTSTACK_PYTHON\n" in run_mcp


@pytest.mark.parametrize("permissions", [
    "--sandbox workspace-write",
    "--sandbox workspace-write --ask-for-approval never",
    "--sandbox danger-full-access --ask-for-approval never",
])
def test_actual_codex_launch_commands_keep_models_and_optional_efforts(permissions, monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTSTACK_HOME", str(tmp_path / "agentstack"))
    text = _SPAWN.read_text(encoding="utf-8")
    snippets = re.findall(r'EXTRA_ARGS=\(\)\n.*?--model "\$AGENTSTACK_CODEX_MODEL" -- "\$AGENTSTACK_CODEX_TASK"', text, re.S)
    assert len(snippets) == 2
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        fake = root / "codex"
        fake.write_text(f"#!{sys.executable}\nimport json,sys\nprint(json.dumps(sys.argv[1:]))\n")
        fake.chmod(0o755)
        for raw, effort in [("sol", "ultra"), ("luna", "max"), ("gpt-5.6-luna", "xhigh"), ("gpt-future", "")]:
            normalized = _model_call("normalize_codex_model", raw)
            assert normalized.returncode == 0, normalized.stderr
            model = normalized.stdout.strip()
            validated = _model_call("validate_codex_effort", model, effort)
            assert validated.returncode == 0, validated.stderr
            for snippet in snippets:
                task_file = root / "task"
                task_file.write_text("task", encoding="utf-8")
                result = _run_bash(snippet, {
                    "AGENTSTACK_CODEX_PROMPT_FILE": str(task_file),
                    "AGENTSTACK_CODEX_BIN": str(fake),
                    "AGENTSTACK_CODEX_MODEL": model,
                    "AGENTSTACK_CODEX_EFFORT": validated.stdout.strip(),
                    "AGENTSTACK_CODEX_ADD_DIRS_RESOLVED": "",
                    "AGENTSTACK_CODEX_PERMISSION_FLAGS": permissions,
                    "AGENTSTACK_CODEX_NETWORK_FLAGS": "",
                })
                assert result.returncode == 0, result.stderr
                argv = json.loads(result.stdout)
                assert argv[2:argv.index("-c")] == permissions.split()
                assert argv[argv.index("--model")+1] == model
                assert [x for x in argv if x.startswith("model_reasoning_effort=")] == (
                    ["model_reasoning_effort="+effort] if effort else [])


# --- 2026-09-28: Codex 0.153-0.157 trust dialog ------------------------------

_CODEX_TRUST_NEW = (
    "> You are in /home/example/work/project\n\n"
    "  Trust this folder? Codex can read, edit, and run files here. Only trust\n"
    "  folders whose contents you know.\n\n"
    "› 1. Trust and continue\n"
    "  2. Quit\n\n"
    "  enter continue · esc quit\n"
    + "\n" * 10
)
_CODEX_TRUST_NEW_QUIT_SELECTED = _CODEX_TRUST_NEW.replace(
    "› 1. Trust and continue\n  2. Quit", "  1. Trust and continue\n› 2. Quit"
)
_CODEX_TRUST_OLD = (
    "> You are in /Users/example/code/project\n"
    "  Do you trust the contents of this directory? Working with untrusted contents\n"
    "› 1. Yes, continue\n  2. No, quit\n  Press enter to continue\n"
)


def test_codex_trust_detector_sees_old_and_new_wordings():
    detector = _helpers()
    for pane in (_CODEX_TRUST_OLD, _CODEX_TRUST_NEW, _CODEX_TRUST_NEW_QUIT_SELECTED):
        assert _run_bash(detector + '\ncodex_trust_dialog_present "$PANE"\n', {"PANE": pane}).returncode == 0
    assert _run_bash(detector + '\ncodex_trust_dialog_present "$PANE"\n', {"PANE": _CODEX_FOOTER_PADDED}).returncode != 0


_CODEX_TRUST_HELPERS = ("trust_target_matches", "pane_nonblank_tail", "codex_trust_screen_up", "codex_trust_without_selection")

def _codex_accept_with_screens(screens: list[str], *, detected_screen: str | None = None) -> list[str]:
    script = _accept_script_with_screens(screens, "codex_accept_trust_dialog",
                                         extra=_CODEX_TRUST_HELPERS, detected=True)
    env = {f"SCREEN_{i}": x for i, x in enumerate(screens)}
    env["WORKTREE_DIR"] = str(_ROOT)
    env["DETECTED_SCREEN"] = screens[0] if detected_screen is None else detected_screen
    result = _run_bash(script, env)
    assert result.returncode == 0, result.stderr
    return [line for line in result.stdout.splitlines() if line.startswith("KEYS:")]


def _accept_script_with_screens(screens, func, extra=(), *, detected=False):
    """The same capture-pane / send-keys stub as _accept_with_screens, for any accept helper."""
    lines = [
        'SCREEN_IDX_FILE="$(mktemp)"; printf 0 > "$SCREEN_IDX_FILE"',
        "tmux() {",
        '  case "$1" in',
        '    display-message) printf "%s" "${PANE_DIR:-$PWD}" ;;',
        "    capture-pane)",
        '      local idx; idx="$(cat "$SCREEN_IDX_FILE")"',
        '      printf \'%s\' "${SCREENS[$idx]}"',
        '      if (( idx + 1 < ${#SCREENS[@]} )); then printf %s "$((idx + 1))" > "$SCREEN_IDX_FILE"; fi',
        "      ;;",
        "    send-keys)",
        '      printf \'KEYS:%s\\n\' "$*"',
        "      ;;",
        "  esac",
        "}",
        "sleep() { :; }",
    ]
    detected_arg = ' "$(printf %s "$DETECTED_SCREEN")"' if detected else ""
    return (
        "SCREENS=(" + " ".join(f'"$SCREEN_{i}"' for i in range(len(screens))) + ")\n"
        + "\n".join(lines) + "\n"
        + "\n".join(_extract(name) for name in ("pane_normalize_nbsp", *extra, func))
        + f"\n{func} Child 1 10 test-prefix{detected_arg}\n"
    )


def test_codex_new_trust_dialog_confirms_only_the_trust_row():
    assert _codex_accept_with_screens([_CODEX_TRUST_NEW]) == ["KEYS:send-keys -t Child C-m"]


def test_codex_new_trust_dialog_moves_off_quit_before_confirming():
    keys = _codex_accept_with_screens([_CODEX_TRUST_NEW_QUIT_SELECTED, _CODEX_TRUST_NEW])
    assert keys == ["KEYS:send-keys -t Child Up", "KEYS:send-keys -t Child C-m"]


def test_codex_new_trust_dialog_never_presses_enter_on_quit():
    keys = _codex_accept_with_screens([_CODEX_TRUST_NEW_QUIT_SELECTED, _CODEX_TRUST_NEW_QUIT_SELECTED])
    assert keys == ["KEYS:send-keys -t Child Up"]


def test_codex_back_dialog_confirms_only_the_trust_row():
    trust = _CODEX_TRUST_NEW.replace("2. Quit", "2. Back to Agent Command Center").replace("esc quit", "esc back")
    back = trust.replace("› 1.", "  1.").replace("  2.", "› 2.")
    assert _codex_accept_with_screens([trust]) == ["KEYS:send-keys -t Child C-m"]
    assert _codex_accept_with_screens([back, trust]) == ["KEYS:send-keys -t Child Up", "KEYS:send-keys -t Child C-m"]
    assert _codex_accept_with_screens([back, back]) == ["KEYS:send-keys -t Child Up"]


def test_codex_old_trust_dialog_keeps_the_plain_carriage_return():
    assert _codex_accept_with_screens([_CODEX_TRUST_OLD]) == ["KEYS:send-keys -t Child C-m"]


# --- 2026-09-29 review: a new dialog is never confirmed blind -----------------

_CODEX_TRUST_WRAPPED_QUIT_SELECTED = (
    "> You are in /home/example\nTrust this folder?\n  1. Trust and\n     continue\n› 2. Quit\n"
    "enter continue · esc quit\n"
)
_CODEX_TRUST_WRAPPED_TRUST_SELECTED = _CODEX_TRUST_WRAPPED_QUIT_SELECTED.replace(
    "  1. Trust and\n     continue\n› 2. Quit", "› 1. Trust and\n     continue\n  2. Quit"
)


def test_codex_wrapped_label_with_quit_selected_is_never_confirmed():
    keys = _codex_accept_with_screens([_CODEX_TRUST_WRAPPED_QUIT_SELECTED, _CODEX_TRUST_WRAPPED_QUIT_SELECTED])
    assert keys == ["KEYS:send-keys -t Child Up"]


def test_codex_wrapped_label_with_trust_selected_is_confirmed():
    assert _codex_accept_with_screens([_CODEX_TRUST_WRAPPED_TRUST_SELECTED]) == ["KEYS:send-keys -t Child C-m"]


def test_codex_empty_or_unrecognised_capture_is_never_confirmed():
    assert _codex_accept_with_screens([""]) == []
    assert _codex_accept_with_screens(["Trust this folder?\n"]) == []


_TRUST_172 = (_ROOT / "tests/fixtures/codex-0.172-trust-frame.txt").read_text(encoding="utf-8")
_RESTRICTED_172 = (_ROOT / "tests/fixtures/codex-0.172-restricted-frame.txt").read_text(encoding="utf-8")
_TRUST_172_BACK_SELECTED = _TRUST_172.replace("› 1.", "  1.").replace("  2.", "› 2.")


@pytest.mark.parametrize("next_screen", [
    _RESTRICTED_172,
    _CODEX_FOOTER_PADDED,
    _TRUST_172.replace("/fixture/repository", "/fixture/other-repository"),
], ids=["open-restricted", "composer", "different-trust-target"])
def test_codex_trust_screen_change_stops_sending_keys(next_screen):
    assert _codex_accept_with_screens([next_screen], detected_screen=_TRUST_172) == []
    assert _codex_accept_with_screens([_TRUST_172_BACK_SELECTED, next_screen]) == [
        "KEYS:send-keys -t Child Up",
    ]


def test_codex_trust_screen_allows_selecting_then_accepting_the_same_folder():
    assert _codex_accept_with_screens([_TRUST_172_BACK_SELECTED, _TRUST_172]) == [
        "KEYS:send-keys -t Child Up", "KEYS:send-keys -t Child C-m",
    ]


def test_codex_trust_screen_with_two_selections_gets_no_keys():
    assert _codex_accept_with_screens([_TRUST_172.replace("  2.", "› 2.")]) == []


def test_codex_trust_heading_is_not_mistaken_for_the_selected_row():
    heading = "  Trust this folder?\n  1. Trust and continue\n› 2. Quit\n  enter continue · esc quit\n"
    assert _codex_accept_with_screens([heading]) == ["KEYS:send-keys -t Child Up"]


_CODEX_TRUST_FRAMES = (
    "codex-0.158-trust-frame.txt",
    "codex-0.167-trust-frame.txt",
    "codex-0.172-trust-frame.txt",
    "codex-0.174-trust-frame.txt",
    "codex-0.174-trust-frame-wrapped.txt",
    "codex-0.177-trust-frame.txt",  # Last seven nonblank rows captured on WSL 0.177.3.
)


@pytest.mark.parametrize("name", _CODEX_TRUST_FRAMES)
def test_codex_trust_frames_are_detected_and_confirmed(name):
    pane = (_ROOT / "tests/fixtures" / name).read_text(encoding="utf-8")
    detector = "\n".join(_extract(function) for function in (
        "pane_nonblank_tail", "pane_normalize_nbsp", "codex_trust_screen_up"))
    selected = _run_bash(detector + '\ncodex_trust_screen_up "$PANE" selection\n', {"PANE": pane})
    assert selected.returncode == 0, selected.stderr
    assert selected.stdout.strip() == "1"
    assert _codex_accept_with_screens([pane]) == ["KEYS:send-keys -t Child C-m"]


def test_trust_target_requires_same_directory_before_each_key(tmp_path):
    link = tmp_path / "link"
    link.symlink_to(_ROOT, target_is_directory=True)
    script = _accept_script_with_screens([_TRUST_172], "codex_accept_trust_dialog",
                                         extra=_CODEX_TRUST_HELPERS, detected=True)
    env = dict(DETECTED_SCREEN=_TRUST_172, SCREEN_0=_TRUST_172, WORKTREE_DIR=str(link))
    result = _run_bash(script, dict(env, PANE_DIR=str(_ROOT)))
    assert result.returncode == 0 and "KEYS:send-keys -t Child C-m" in result.stdout
    result = _run_bash(script, dict(env, PANE_DIR=str(tmp_path)))
    assert result.returncode != 0 and "KEYS:" not in result.stdout
    script = _accept_script_with_screens([_TRUST_172_BACK_SELECTED, _TRUST_172],
                                         "codex_accept_trust_dialog", extra=_CODEX_TRUST_HELPERS, detected=True)
    script = script.replace('    send-keys)', '    send-keys) PANE_DIR="$OTHER_DIR"')
    result = _run_bash(script, dict(env, SCREEN_0=_TRUST_172_BACK_SELECTED, SCREEN_1=_TRUST_172,
                                   DETECTED_SCREEN=_TRUST_172_BACK_SELECTED, OTHER_DIR=str(tmp_path)))
    assert result.returncode != 0 and "Child Up" in result.stdout and "Child C-m" not in result.stdout


def test_trust_shortcut_label_can_change_but_actions_cannot():
    pane = (_ROOT / "tests/fixtures/codex-0.177-trust-frame.txt").read_text(encoding="utf-8")
    assert _codex_accept_with_screens([pane.replace("^c quit", "Ctrl+C   quit")]) == [
        "KEYS:send-keys -t Child C-m"]
    assert _codex_accept_with_screens([pane.replace("^c quit", "tab details")]) == []
    assert _codex_accept_with_screens([pane.replace("enter continue", "enter review")]) == []


def test_codex_restricted_screen_is_still_not_answered():
    assert _codex_accept_with_screens([_RESTRICTED_172]) == []


# --- #60: no startup update screen in a product-launched Codex ----------------
# Codex's "Update available" screen defaults to `npm install -g @openai/codex`.
# An unattended child has nobody to decline it, and a launcher that stops the
# child mid-install leaves the machine's codex half replaced.

_NO_UPDATE = "check_for_update_on_startup=false"


def test_every_codex_launch_turns_off_the_startup_update_check():
    spawn = _SPAWN.read_text(encoding="utf-8")
    assert spawn.count(
        '$(printf "%s" "$AGENTSTACK_CODEX_NETWORK_FLAGS") -c ' + _NO_UPDATE + " \\\n"
    ) == 2
    windows = (_ROOT / "scripts" / "windows" / "codex_launcher.py").read_text(encoding="utf-8")
    assert f"'-c', '{_NO_UPDATE}'" in windows


def test_agent_start_codex_turns_off_the_startup_update_check():
    text = (_ROOT / "bin" / "agent-start-codex").read_text(encoding="utf-8")
    function = text[text.index("build_codex_cmd() {"):text.index("\n}\n", text.index("build_codex_cmd() {")) + 3]
    result = subprocess.run(
        ["/bin/bash", "-c",
         "set -euo pipefail\nCODEX_BIN=codex\nSANDBOX=workspace-write\nAPPROVAL=on-request\n"
         + function + '\nbuild_codex_cmd /tmp\n'],
        text=True, capture_output=True, check=True,
    )
    assert f"-c {_NO_UPDATE}" in result.stdout


def test_dashboard_resume_turns_off_the_startup_update_check(monkeypatch):
    sys.path.insert(0, str(_ROOT / "dashboard"))
    import server  # noqa: PLC0415

    for network in ("on", "off"):
        monkeypatch.setenv("AGENTSTACK_CODEX_NETWORK", network)
        assert f"-c {_NO_UPDATE}" in server._codex_child_launch_flags()


def test_the_dashboard_never_kills_a_codex_updating_itself(monkeypatch):
    # #60: a spawn that fails while Codex runs `npm install -g` must leave the
    # session alone, or the machine's codex is left half replaced.
    from dashboard import server

    screens = {"updating": "Updating Codex via `npm install -g @openai/codex`...\n", "idle": "› Ask Codex\n"}
    for name, screen in screens.items():
        monkeypatch.setattr(server, "_tmux_run",
                            lambda argv, s=screen, **_kw: server.subprocess.CompletedProcess(argv, 0, s, ""))
        assert server._codex_self_update_on_screen("Child") is (name == "updating")
    source = (_ROOT / "dashboard" / "server.py").read_text(encoding="utf-8")
    body = source[source.index("    def kill_spawn_session() -> bool:"):]
    body = body[:body.index("\n\n")]
    assert body.index("_codex_self_update_on_screen") < body.index("'kill-session'")


@pytest.mark.parametrize("parent, started", [("", False), ("ParentAgent", True)])
def test_the_first_turn_watch_runs_only_when_there_is_a_parent_to_tell(tmp_path, parent, started):
    """A standalone child is not asked to report; watching its first turn only
    produced "declined; could not tell the parent by Mail: no parent to tell"
    for a child that was working as asked (2026-10-04)."""
    mark = tmp_path / "watch-started"
    fake_python = tmp_path / "python"
    fake_python.write_text(f"#!/bin/sh\ntouch '{mark}'\n", encoding="utf-8")
    fake_python.chmod(0o755)
    script = _extract("claude_watch_initial_task") + "\n" + (
        'claude_prompt_head() { printf "%s" "$1"; }\n'
        f'claude_watch_initial_task Probe-Curie "{parent}" /nonexistent "task text"\n'
        "wait\n"
    )
    result = _run_bash(script, {"AGENTSTACK_CHILD_START_CHECK": "1",
                                "AGENTSTACK_PYTHON": str(fake_python), "HOOKS_DIR": str(tmp_path)})
    assert result.returncode == 0, result.stderr
    import time
    deadline = time.monotonic() + 5
    while started and not mark.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert mark.exists() is started


@pytest.mark.parametrize("age", [0, 3600])
def test_delegate_launcher_default_falls_back_and_prints_notice(tmp_path, age):
    binary = tmp_path / "codex"
    binary.write_text('#!/bin/sh\n[ "$1" = --version ] || exit 2\necho "codex-cli 0.160.1"\n')
    binary.chmod(0o755)
    fetched = (datetime.now(timezone.utc) - timedelta(seconds=age)).isoformat()
    (tmp_path / "models_cache.json").write_text(json.dumps({
        "fetched_at": fetched, "models": [{"slug": "gpt-6-luna"}],
    }))
    env = {"AGENTSTACK_CODEX_BIN": str(binary), "CODEX_HOME": str(tmp_path)}
    for requested in ("", "sol"):
        result = _model_call("normalize_codex_model", requested, extra_env=env)
        if requested == "sol" and age == 0:
            assert result.returncode != 0 and "no eligible sol" in result.stderr
            continue
        assert result.returncode == 0, result.stderr
        if requested == "sol":
            assert result.stdout.strip() == "gpt-6.1-sol"
            assert result.stderr == ""
        else:
            assert result.stdout.strip() == "gpt-6-luna"
            assert "from gpt-6.1-sol to gpt-6-luna" in result.stderr
            if age:
                assert fetched in result.stderr and "Start codex once" in result.stderr
    explicit = _model_call("normalize_codex_model", "gpt-6.1-sol", extra_env=env)
    assert explicit.stdout.strip() == "gpt-6.1-sol"
    assert explicit.stderr == ""
    # /delegate captures resolve's JSON before preregistration and later passes
    # its formal ID to the launcher. The note must survive that capture.
    resolve_env = {**os.environ, **env, "AGENTSTACK_CHILD_SHELL": "/bin/bash"}
    for requested in ("", "sol", "gpt-6.1-sol"):
        result = subprocess.run([sys.executable, str(_ROOT / "dashboard/codex_models.py"),
                                 "resolve", requested], env=resolve_env,
                                capture_output=True, text=True, timeout=20)
        if requested == "sol" and age == 0:
            assert result.returncode != 0 and "no eligible sol" in result.stderr
            continue
        assert result.returncode == 0, result.stderr
        policy = json.loads(result.stdout)
        if requested:
            assert policy["model"] == ("gpt-6.1-sol" if requested == "sol" else requested)
            assert "model_note" not in policy and result.stderr == ""
        else:
            assert policy["model"] == "gpt-6-luna"
            assert policy["model_note"] in result.stderr


def test_delegate_example_omits_effort_and_launcher_resolves_configured_default(tmp_path):
    skill = (_ROOT / 'skills/delegate/SKILL.md').read_text()
    assert 'omit `effort` to keep the native default' in skill
    assert 'if effort:\n    payload["effort"] = effort' in skill
    stack = tmp_path / 'stack'
    stack.mkdir()
    (stack / 'env.sh').write_text('export AGENTSTACK_CODEX_DEFAULT_EFFORT=high\n')
    result = _model_call('validate_codex_effort', 'gpt-6-sol', '',
                         extra_env={'AGENTSTACK_HOME': str(stack), 'AGENTSTACK_LABEL_PREFIX': 'org.agentstack.test.codex-default-effort'})
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == 'high'
    explicit = _model_call('validate_codex_effort', 'gpt-6-sol', 'medium',
                           extra_env={'AGENTSTACK_HOME': str(stack), 'AGENTSTACK_LABEL_PREFIX': 'org.agentstack.test.codex-default-effort'})
    assert explicit.returncode == 0, explicit.stderr
    assert explicit.stdout.strip() == 'medium'


@pytest.mark.parametrize("profile_override", ["", "empty", "stale"])
@pytest.mark.parametrize("subdir", ["good", "my dir", "it's \"codex\" dir"])
def test_codex_child_environment_restores_codex_bin_after_login_profile(
    tmp_path, profile_override, subdir
):
    target_dir = tmp_path / subdir
    target_dir.mkdir()
    codex = target_dir / "codex"
    codex.write_text('#!/bin/sh\nprintf "CODEX_OK:%s\\n" "$1"\n', encoding="utf-8")
    codex.chmod(0o755)
    override_line = {
        "": "",
        "empty": 'export AGENTSTACK_CODEX_BIN=""',
        "stale": 'export AGENTSTACK_CODEX_BIN="/nonexistent/stale-codex"',
    }[profile_override]
    login = tmp_path / "login-shell"
    login.write_text(
        "#!/bin/bash\n"
        f"{override_line}\n"
        "shift\n"
        'exec /bin/bash -c "$@"\n',
        encoding="utf-8",
    )
    login.chmod(0o755)
    fn = _extract("codex_child_environment_exports_quoted")
    # Run through an outer /bin/sh to mirror tmux's single-quoted command parsing.
    script = (
        f"{fn}\n"
        f"TMUX_ENV_ARGS=(-e {shlex.quote(f'AGENTSTACK_CODEX_BIN={codex}')})\n"
        'EXPORTS_Q="$(codex_child_environment_exports_quoted)"\n'
        f"LOGIN={shlex.quote(str(login))}\n"
        'COMMAND="$LOGIN -lc \'$EXPORTS_Q env -u OPENAI_API_KEY \\"\\$AGENTSTACK_CODEX_BIN\\" --probe\'"\n'
        '/bin/sh -c "$COMMAND"\n'
    )
    result = subprocess.run(
        ["/bin/bash", "-euo", "pipefail", "-c", script],
        env={"PATH": os.environ["PATH"], "AGENTSTACK_CODEX_BIN": str(codex)},
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "CODEX_OK:--probe"
