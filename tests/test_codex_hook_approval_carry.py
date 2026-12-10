"""Human hook approvals given in a Codex child are carried to the user's config.

A Codex child runs in a disposable CODEX_HOME, so an approval given on the
child's "Hooks need review" screen used to vanish with that home. The carry
touches only the `hooks.state` table: it appends new tables and replaces the
hash lines of an existing one, preserving comments and every other table.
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
NEW = "sha256:" + "c" * 64
NEW_CONTENT = "sha256:" + "d" * 64


def _observed(monkeypatch, current: dict[str, str]) -> None:
    """Replace Codex's hooks/list observation with one snapshot."""
    monkeypatch.setattr(
        child_resume, "_observed_local_hook_trust",
        lambda home, cwd: [
            {"key": key, "currentHash": value, "trustStatus": "trusted", "enabled": True}
            for key, value in current.items()
        ],
    )


def _fake_codex(tmp_path: Path, current: dict[str, str]) -> Path:
    """A small app-server that answers only the hooks/list snapshot."""
    binary = tmp_path / "bin" / "codex"
    binary.parent.mkdir(parents=True)
    binary.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        f"CURRENT = {current!r}\n"
        "for line in sys.stdin:\n"
        "    request = json.loads(line)\n"
        "    if 'id' not in request:\n"
        "        continue\n"
        "    if request.get('method') == 'hooks/list':\n"
        "        cwd = request['params']['cwds'][0]\n"
        "        hooks = [{'key': key, 'currentHash': value}\n"
        "                 for key, value in CURRENT.items()]\n"
        "        result = {'data': [{'cwd': cwd, 'hooks': hooks, 'errors': []}]}\n"
        "    else:\n"
        "        result = {}\n"
        "    print(json.dumps({'id': request['id'], 'result': result}), flush=True)\n",
        encoding="utf-8",
    )
    binary.chmod(0o755)
    return binary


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


def _private_child_state(artifacts: list[Path]) -> None:
    """The shared fixture writes with the process umask; production state is 0600."""
    for path in artifacts[:2]:
        private(path, path.read_text(encoding="utf-8"))


def test_cleanup_carries_approval_before_removing_the_child_home(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    with _arrange_child_state(tmp_path) as (name, env, artifacts):
        _private_child_state(artifacts)
        user_home = _user_home(tmp_path)
        child_home = artifacts[-1]
        key = "child.example:hooks.json:session_start:0:0"
        private(child_home / "config.toml", (
            f'[hooks.state."{key}"]\n'
            f'trusted_hash = "{TRUSTED}"\n'
        ))
        env["HOME"] = str(tmp_path / "home")
        env["CODEX_HOME"] = str(user_home)
        env["AGENTSTACK_CODEX_BIN"] = str(_fake_codex(tmp_path, {key: TRUSTED}))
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
    _observed(monkeypatch, {"/sibling/hooks.json:session_start:0:0": TRUSTED})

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
    _observed(monkeypatch, {later: TRUSTED})

    before = (user_home / "config.toml").read_text(encoding="utf-8")
    assert child_resume.carry_child_hook_approvals(runtime, "A") == 1

    after = (user_home / "config.toml").read_text(encoding="utf-8")
    assert later in after
    assert after.startswith(before)


def test_same_id_with_a_different_hash_replaces_only_that_line(
    tmp_path: Path, monkeypatch,
) -> None:
    runtime = tmp_path / "runtime"
    user_home = _user_home(tmp_path)
    monkeypatch.setenv("CODEX_HOME", str(user_home))
    key = 'old.example:hooks.json:session_start:0:0'
    home = _child_home(runtime, "A", "old.example:hooks.json")
    _observed(monkeypatch, {key: TRUSTED})

    assert child_resume.carry_child_hook_approvals(runtime, "A", user_home=user_home) == 1

    config = (user_home / "config.toml").read_text(encoding="utf-8")
    assert config.count(f'[hooks.state."{key}"]') == 1
    assert TRUSTED in config and OTHER not in config
    assert "# keep this comment" in config
    assert "# keep this inline comment" in config
    assert "[projects.\"/work\"]" in config
    assert 'model = "gpt-6-luna"' in config
    assert 'model = "child-model"' not in config


def test_stale_child_approval_does_not_replace_the_users_newer_hash(
    tmp_path: Path, monkeypatch,
) -> None:
    """#1000: an old home must not roll the user's /hooks approval back."""
    runtime = tmp_path / "runtime"
    user_home = _user_home(tmp_path)
    monkeypatch.setenv("CODEX_HOME", str(user_home))
    key = 'old.example:hooks.json:session_start:0:0'
    private(user_home / "config.toml", (
        "# keep this comment\n"
        'model = "gpt-6-luna"\n\n'
        f'[hooks.state."{key}"]\n'
        f'trusted_hash = "{NEW}"\n'
        f'trusted_content_hash = "{NEW_CONTENT}"\n\n'
        "[projects.\"/work\"]\n"
        'trust_level = "trusted"\n'
    ))
    _child_home(runtime, "Finished", "old.example:hooks.json")
    _observed(monkeypatch, {key: NEW + "/" + NEW_CONTENT})
    before = (user_home / "config.toml").read_text(encoding="utf-8")

    assert child_resume.carry_child_hook_approvals(
        runtime, "Finished", user_home=user_home) == 0

    assert (user_home / "config.toml").read_text(encoding="utf-8") == before
    config = before
    assert NEW in config and NEW_CONTENT in config
    assert TRUSTED not in config


def test_current_child_approval_replaces_the_users_stale_hash(
    tmp_path: Path, monkeypatch,
) -> None:
    runtime = tmp_path / "runtime"
    user_home = _user_home(tmp_path)
    monkeypatch.setenv("CODEX_HOME", str(user_home))
    key = 'old.example:hooks.json:session_start:0:0'
    private(user_home / "config.toml", (
        f'[hooks.state."{key}"]\n'
        f'trusted_hash = "{TRUSTED}"\n'
        f'trusted_content_hash = "{NEW}"\n'
    ))
    child = _child_home(runtime, "A", "old.example:hooks.json")
    private(child / "config.toml", (
        f'[hooks.state."{key}"]\n'
        f'trusted_hash = "{NEW}"\n'
        f'trusted_content_hash = "{NEW_CONTENT}"\n'
    ))
    _observed(monkeypatch, {key: NEW + "/" + NEW_CONTENT})

    assert child_resume.carry_child_hook_approvals(
        runtime, "A", user_home=user_home) == 1

    config = (user_home / "config.toml").read_text(encoding="utf-8")
    assert TRUSTED not in config
    assert config.count(f'[hooks.state."{key}"]') == 1
    assert f'trusted_hash = "{NEW}"' in config
    assert f'trusted_content_hash = "{NEW_CONTENT}"' in config


def test_current_content_hash_is_added_to_an_existing_table(
    tmp_path: Path, monkeypatch,
) -> None:
    runtime = tmp_path / "runtime"
    user_home = _user_home(tmp_path)
    monkeypatch.setenv("CODEX_HOME", str(user_home))
    key = 'old.example:hooks.json:session_start:0:0'
    private(user_home / "config.toml", (
        f'[hooks.state."{key}"]\n'
        f'trusted_hash = "{TRUSTED}"\n'
    ))
    child = _child_home(runtime, "A", "old.example:hooks.json")
    private(child / "config.toml", (
        f'[hooks.state."{key}"]\n'
        f'trusted_hash = "{NEW}"\n'
        f'trusted_content_hash = "{NEW_CONTENT}"\n'
    ))
    _observed(monkeypatch, {key: NEW + "/" + NEW_CONTENT})

    assert child_resume.carry_child_hook_approvals(
        runtime, "A", user_home=user_home) == 1

    config = (user_home / "config.toml").read_text(encoding="utf-8")
    assert config.count(f'[hooks.state."{key}"]') == 1
    assert config.count("trusted_content_hash") == 1
    assert f'trusted_hash = "{NEW}"' in config
    assert f'trusted_content_hash = "{NEW_CONTENT}"' in config


@pytest.mark.parametrize("observation", ["empty", "raises"])
def test_unobservable_current_hash_writes_nothing(
    tmp_path: Path, monkeypatch, observation: str,
) -> None:
    runtime = tmp_path / "runtime"
    user_home = _user_home(tmp_path)
    monkeypatch.setenv("CODEX_HOME", str(user_home))
    _child_home(runtime, "A", "old.example:hooks.json")
    if observation == "empty":
        monkeypatch.setattr(child_resume, "_observed_local_hook_trust",
                            lambda home, cwd: [])
    else:
        def unavailable(home, cwd):
            raise RuntimeError("codex is unavailable")
        monkeypatch.setattr(child_resume, "_observed_local_hook_trust", unavailable)
    before = (user_home / "config.toml").read_text(encoding="utf-8")

    assert child_resume.carry_child_hook_approvals(
        runtime, "A", user_home=user_home) == 0

    assert (user_home / "config.toml").read_text(encoding="utf-8") == before


def test_only_the_hooks_state_table_is_copied(tmp_path: Path, monkeypatch) -> None:
    runtime = tmp_path / "runtime"
    user_home = _user_home(tmp_path)
    monkeypatch.setenv("CODEX_HOME", str(user_home))
    _child_home(runtime, "A", "/child/hooks.json")
    _observed(monkeypatch, {"/child/hooks.json:session_start:0:0": TRUSTED})

    child_resume.carry_child_hook_approvals(runtime, "A", user_home=user_home)

    config = (user_home / "config.toml").read_text(encoding="utf-8")
    assert "/child/hooks.json:session_start:0:0" in config
    assert "/child-only" not in config
    assert 'model = "child-model"' not in config


def test_product_written_approval_is_not_copied(tmp_path: Path, monkeypatch) -> None:
    runtime = tmp_path / "runtime"
    user_home = _user_home(tmp_path)
    monkeypatch.setenv("CODEX_HOME", str(user_home))
    home = _child_home(runtime, "A", "/generated/hooks.json")
    key = "/generated/hooks.json:session_start:0:0"
    entry = {"trusted_hash": TRUSTED}
    private(home / child_resume.CODEX_PRODUCT_HOOK_STATE, json.dumps({
        "version": 1,
        "entries": {key: child_resume._hook_decision_digest(entry)},
    }))

    assert child_resume.carry_child_hook_approvals(runtime, "A", user_home=user_home) == 0
    assert key not in (user_home / "config.toml").read_text(encoding="utf-8")


def test_disabled_hook_is_not_carried(tmp_path: Path, monkeypatch) -> None:
    runtime = tmp_path / "runtime"
    user_home = _user_home(tmp_path)
    monkeypatch.setenv("CODEX_HOME", str(user_home))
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
    monkeypatch.setenv("CODEX_HOME", str(user_home))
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
        _private_child_state(artifacts)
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
