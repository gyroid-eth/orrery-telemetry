"""Human hook approvals given in a Codex child are carried to the user's config.

A Codex child runs in a disposable CODEX_HOME, so an approval given on the
child's "Hooks need review" screen used to vanish with that home. The carry
touches only the `hooks.state` table: it appends new tables and replaces a
single `trusted_hash` line, preserving comments and every other table.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from hooks import child_resume
from test_claude_resume_mail import TOKEN, private
from test_cleanup_child_agent import _arrange_child_state


TRUSTED = "sha256:" + "a" * 64
OTHER = "sha256:" + "b" * 64


def _user_home(tmp_path: Path) -> Path:
    home = tmp_path / "home" / ".codex"
    home.mkdir(parents=True)
    private(home / "config.toml", (
        "# keep this comment\n"
        'model = "gpt-6-luna"\n\n'
        '[hooks.state."old.example:hooks.json:session_start:0:0"]\n'
        f'trusted_hash = "{OTHER}"  # keep this inline comment\n\n'
        "[projects.\"/work\"]\n"
        'trust_level = "trusted"\n'
    ))
    return home


def _child_home(runtime: Path, name: str, relative: str) -> Path:
    home = runtime / "child-agents" / f"{name}.codex-home"
    home.mkdir(parents=True)
    private(home / "config.toml", (
        'model = "child-model"\n\n'
        f'[hooks.state."{relative}:session_start:0:0"]\n'
        f'trusted_hash = "{TRUSTED}"\n\n'
        '[projects."/child-only"]\n'
        'trust_level = "trusted"\n'
    ))
    return home


def _prepare_target(runtime: Path, name: str) -> None:
    private(runtime / f"agent_token_{name}", TOKEN)
    private(runtime / "child-agents" / f"{name}.json", json.dumps({
        "agent_id": 74, "agent_name": name, "project_key": "/p",
        "program": "codex", "registration_token": TOKEN,
    }))
    child_resume.prepare_active_state(runtime, name, project_key="/p", program="codex")


def _runner(tmp_path: Path) -> Path:
    runner = tmp_path / "run-mcp.sh"
    runner.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    runner.chmod(0o755)
    return runner


def _build(runtime: Path, source: Path, name: str) -> Path:
    return child_resume.build_home(
        home=runtime / "child-agents" / f"{name}.codex-home",
        source=source,
        runner=_runner(runtime.parent),
        child=name,
        project_key="/p",
        token_file=runtime / f"agent_token_{name}",
        mcp_url="http://127.0.0.1:9/mcp",
        mail_env="",
        runtime_dir=runtime,
        bearer_mode="disabled",
        python_bin="",
        mcp_profile="inherit",
    )


def test_cleanup_carries_approval_before_removing_the_child_home(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    with _arrange_child_state(tmp_path) as (name, env, artifacts):
        user_home = _user_home(tmp_path)
        child_home = artifacts[-1]
        private(child_home / "config.toml", (
            '[hooks.state."child.example:hooks.json:session_start:0:0"]\n'
            f'trusted_hash = "{TRUSTED}"\n'
        ))
        env["HOME"] = str(tmp_path / "home")
        env["CODEX_HOME"] = str(user_home)
        env["AGENTSTACK_CHILD_RESUME_HELPER"] = str(
            Path(__file__).resolve().parents[1] / "hooks" / "child_resume.py")
        env["AGENTSTACK_PYTHON"] = sys.executable

        result = subprocess.run(
            ["/bin/bash", str(Path(__file__).resolve().parents[1]
                              / "hooks" / "cleanup-child-agent.sh"), name],
            cwd=Path(__file__).resolve().parents[1], env=env,
            capture_output=True, text=True, timeout=30,
        )

        assert result.returncode == 0, result.stderr
        assert not child_home.exists()
        config = (user_home / "config.toml").read_text(encoding="utf-8")
        assert "child.example:hooks.json:session_start:0:0" in config
        assert TRUSTED in config
        assert "# keep this comment" in config
        assert "[projects.\"/work\"]" in config


def test_spawn_carries_a_living_siblings_approval(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    runtime = tmp_path / "runtime"
    user_home = _user_home(tmp_path)
    _child_home(runtime, "Sibling", "/sibling/hooks.json")
    _prepare_target(runtime, "NewChild")

    home = _build(runtime, user_home, "NewChild")

    config = (user_home / "config.toml").read_text(encoding="utf-8")
    assert "/sibling/hooks.json:session_start:0:0" in config
    assert TRUSTED in config
    assert "# keep this comment" in config
    assert "/child-only" not in config
    target = (home / "config.toml").read_text(encoding="utf-8")
    assert "/sibling/hooks.json:session_start:0:0" in target


def test_approval_added_after_the_child_was_built_is_carried(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    runtime = tmp_path / "runtime"
    user_home = _user_home(tmp_path)
    _prepare_target(runtime, "A")
    home = _build(runtime, user_home, "A")
    later = "/later/hooks.json:session_start:0:0"
    with (home / "config.toml").open("a", encoding="utf-8") as stream:
        stream.write(f'\n[hooks.state."{later}"]\ntrusted_hash = "{TRUSTED}"\n')

    before = (user_home / "config.toml").read_text(encoding="utf-8")
    assert child_resume.carry_child_hook_approvals(runtime, "A") == 1

    after = (user_home / "config.toml").read_text(encoding="utf-8")
    assert later in after
    assert after.startswith(before)


def test_same_id_with_a_different_hash_replaces_only_that_line(tmp_path: Path) -> None:
    runtime = tmp_path / "runtime"
    user_home = _user_home(tmp_path)
    key = 'old.example:hooks.json:session_start:0:0'
    home = _child_home(runtime, "A", "old.example:hooks.json")

    assert child_resume.carry_child_hook_approvals(runtime, "A", user_home=user_home) == 1

    config = (user_home / "config.toml").read_text(encoding="utf-8")
    assert config.count(f'[hooks.state."{key}"]') == 1
    assert TRUSTED in config and OTHER not in config
    assert "# keep this comment" in config
    assert "# keep this inline comment" in config
    assert "[projects.\"/work\"]" in config
    assert 'model = "gpt-6-luna"' in config
    assert 'model = "child-model"' not in config


def test_only_the_hooks_state_table_is_copied(tmp_path: Path) -> None:
    runtime = tmp_path / "runtime"
    user_home = _user_home(tmp_path)
    _child_home(runtime, "A", "/child/hooks.json")

    child_resume.carry_child_hook_approvals(runtime, "A", user_home=user_home)

    config = (user_home / "config.toml").read_text(encoding="utf-8")
    assert "/child/hooks.json:session_start:0:0" in config
    assert "/child-only" not in config
    assert 'model = "child-model"' not in config


def test_product_written_approval_is_not_copied(tmp_path: Path) -> None:
    runtime = tmp_path / "runtime"
    user_home = _user_home(tmp_path)
    home = _child_home(runtime, "A", "/generated/hooks.json")
    key = "/generated/hooks.json:session_start:0:0"
    entry = {"trusted_hash": TRUSTED}
    private(home / child_resume.CODEX_PRODUCT_HOOK_STATE, json.dumps({
        "version": 1,
        "entries": {key: child_resume._hook_decision_digest(entry)},
    }))

    assert child_resume.carry_child_hook_approvals(runtime, "A", user_home=user_home) == 0
    assert key not in (user_home / "config.toml").read_text(encoding="utf-8")


def test_disabled_hook_is_not_carried(tmp_path: Path) -> None:
    runtime = tmp_path / "runtime"
    user_home = _user_home(tmp_path)
    home = runtime / "child-agents" / "A.codex-home"
    home.mkdir(parents=True)
    private(home / "config.toml", (
        '[hooks.state."child.example:hooks.json:session_start:0:0"]\n'
        'enabled = false\n'
    ))

    assert child_resume.carry_child_hook_approvals(runtime, "A", user_home=user_home) == 0
    assert "child.example" not in (user_home / "config.toml").read_text(encoding="utf-8")


def test_broken_sibling_config_does_not_stop_a_new_child(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    runtime = tmp_path / "runtime"
    user_home = _user_home(tmp_path)
    broken = runtime / "child-agents" / "Broken.codex-home"
    broken.mkdir(parents=True)
    private(broken / "config.toml", "[hooks.state\nnot toml")
    _prepare_target(runtime, "NewChild")

    home = _build(runtime, user_home, "NewChild")

    assert (home / "config.toml").is_file()
    assert "# keep this comment" in (user_home / "config.toml").read_text(encoding="utf-8")


def test_broken_child_config_does_not_stop_cleanup(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    with _arrange_child_state(tmp_path) as (name, env, artifacts):
        user_home = _user_home(tmp_path)
        private(artifacts[-1] / "config.toml", "[hooks.state\nnot toml")
        env["HOME"] = str(tmp_path / "home")
        env["CODEX_HOME"] = str(user_home)
        env["AGENTSTACK_CHILD_RESUME_HELPER"] = str(
            Path(__file__).resolve().parents[1] / "hooks" / "child_resume.py")
        env["AGENTSTACK_PYTHON"] = sys.executable

        result = subprocess.run(
            ["/bin/bash", str(Path(__file__).resolve().parents[1]
                              / "hooks" / "cleanup-child-agent.sh"), name],
            cwd=Path(__file__).resolve().parents[1], env=env,
            capture_output=True, text=True, timeout=30,
        )

        assert result.returncode == 0, result.stderr
        assert not artifacts[-1].exists()
        assert "# keep this comment" in (user_home / "config.toml").read_text(encoding="utf-8")
