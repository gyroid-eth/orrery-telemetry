"""A Codex child keeps existing hook trust when the manifest path changes.

Codex records hook trust in config.toml as
`[hooks.state."<path>/.codex/hooks.json:<event>:<i>:<j>"] trusted_hash = ...`.
A `--worktree` child runs in a checkout at another path, so the same project
hooks, unchanged, waited on Codex's "N hooks need review" screen (4.5 minutes in
the 2026-10-01 run-through) and none of them ran meanwhile. The child's own
config.toml therefore carries the source checkout's trust over to the worktree
path. The hash is of the hook's content (checked on Codex 0.159.2: a copied
hash makes an identical hook active and leaves a changed one in review), so
Codex still refuses any hook that differs. The user's own config is not touched.
"""
from __future__ import annotations

import json
import fcntl
import os
import tomllib
from pathlib import Path

import pytest

from hooks import child_resume
from test_claude_resume_mail import NAME, TOKEN, private


TRUSTED = "sha256:" + "a" * 64
OTHER = "sha256:" + "b" * 64


def _checkouts(tmp_path: Path) -> tuple[Path, Path]:
    source = tmp_path / "vault"
    (source / ".git" / "worktrees" / NAME).mkdir(parents=True)
    (source / ".git" / "worktrees" / NAME / "commondir").write_text("../..\n", encoding="utf-8")
    worktree = tmp_path / "worktrees" / NAME
    (worktree / "sub").mkdir(parents=True)
    (worktree / ".git").write_text(f"gitdir: {source}/.git/worktrees/{NAME}\n", encoding="utf-8")
    # git's own back-reference from the metadata to this worktree.
    (source / ".git" / "worktrees" / NAME / "gitdir").write_text(f"{worktree}/.git\n", encoding="utf-8")
    return source, worktree


def _user_config(tmp_path: Path, source: Path, extra: str = "") -> Path:
    home = tmp_path / "codex-home"
    home.mkdir()
    (home / "config.toml").write_text(
        'model = "gpt-6-luna"\n\n[hooks.state]\n\n'
        f'[hooks.state."{source}/.codex/hooks.json:pre_tool_use:0:0"]\ntrusted_hash = "{TRUSTED}"\n\n'
        f'[hooks.state."{source}/.codex/hooks.json:session_start:0:0"]\ntrusted_hash = "{OTHER}"\n\n'
        '[hooks.state."agentstack-codex-app@agentstack-local:hooks/hooks.json:stop:0:0"]\n'
        f'trusted_hash = "{TRUSTED}"\n' + extra,
        encoding="utf-8",
    )
    return home


def _build(tmp_path: Path, source_home: Path, work_dir: Path | None) -> dict:
    runtime = tmp_path / "runtime"
    private(runtime / f"agent_token_{NAME}", TOKEN)
    private(runtime / "child-agents" / f"{NAME}.json", json.dumps({
        "agent_id": 73, "agent_name": NAME, "project_key": "/p", "program": "codex",
        "registration_token": TOKEN,
    }))
    child_resume.prepare_active_state(runtime, NAME, project_key="/p", program="codex")
    runner = tmp_path / "run-mcp.sh"
    runner.write_text("#!/bin/bash\nexit 0\n")
    runner.chmod(0o755)
    home = child_resume.build_home(
        home=runtime / "child-agents" / f"{NAME}.codex-home", source=source_home, runner=runner,
        child=NAME, project_key="/p", token_file=runtime / f"agent_token_{NAME}",
        mcp_url="http://127.0.0.1:9/mcp", mail_env="", runtime_dir=runtime, bearer_mode="disabled",
        python_bin="", mcp_profile="inherit", work_dir=work_dir,
    )
    return tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))["hooks"]["state"]


@pytest.fixture
def user_hook_paths(tmp_path):
    source = tmp_path / "codex-home"
    source.mkdir()
    child = tmp_path / "runtime" / "child-agents" / f"{NAME}.codex-home"
    return source / "hooks.json", child / "hooks.json"


def _build_user_hook_state(tmp_path, source_hooks, state):
    config_path = source_hooks.with_name("config.toml")
    config_text = child_resume._emit_toml({"hooks": {"state": state}})
    private(config_path, config_text)
    result = _build(tmp_path, source_hooks.parent, None)
    assert config_path.read_text(encoding="utf-8") == config_text
    return result


def test_child_home_keeps_trusted_and_disabled_user_hooks(tmp_path, user_hook_paths):
    source, child = user_hook_paths
    source.write_text("{}\n", encoding="utf-8")
    trusted = {"trusted_hash": TRUSTED, "trusted_content_hash": OTHER, "enabled": True}
    disabled = {"enabled": False}
    original = {
        f"{source}:session_start:0:0": trusted,
        f"{source}:session_start:0:1": disabled,
        f"{source}:session_start:0:2": {"enabled": True},
        f"{source}:session_start:0:3": {"trusted_content_hash": OTHER},
        f"{source}:session_start:0:4": {"trusted_hash": 42},
        f"{source}.bak:session_start:0:0": {"trusted_hash": OTHER},
    }
    assert _build_user_hook_state(tmp_path, source, original) == {
        **original,
        f"{child}:session_start:0:0": trusted,
        f"{child}:session_start:0:1": disabled,
    }
    assert child.is_symlink() and child.resolve() == source.resolve()


@pytest.mark.parametrize("dangling_link", [False, True])
def test_child_home_adds_no_state_without_a_user_hook_file(tmp_path, user_hook_paths, dangling_link):
    source, child = user_hook_paths
    if dangling_link:
        source.symlink_to("missing.json")
    original = {f"{source}:session_start:0:0": {"trusted_hash": TRUSTED}}
    assert _build_user_hook_state(tmp_path, source, original) == original
    assert not child.exists()


@pytest.mark.parametrize("existing", [{"enabled": False}, {"trusted_hash": OTHER}, {}])
def test_existing_child_hook_state_wins(tmp_path, user_hook_paths, existing):
    source, child = user_hook_paths
    source.write_text("{}\n", encoding="utf-8")
    original = {
        f"{source}:session_start:0:0": {"trusted_hash": TRUSTED},
        f"{child}:session_start:0:0": existing,
    }
    assert _build_user_hook_state(tmp_path, source, original) == original


@pytest.mark.parametrize("existing", [{"enabled": False}, {"trusted_hash": OTHER}, {"enabled": True}])
def test_rebuilding_keeps_private_child_hook_state(tmp_path, user_hook_paths, existing):
    source, child = user_hook_paths
    source.write_text("{}\n", encoding="utf-8")
    original = {f"{source}:session_start:0:0": {"trusted_hash": TRUSTED}}
    child_key = f"{child}:session_start:0:0"
    assert _build_user_hook_state(tmp_path, source, original)[child_key] == {"trusted_hash": TRUSTED}
    _set_case_config(child.with_name("config.toml"), lambda c: c["hooks"]["state"].update({child_key: existing}))
    assert _build_user_hook_state(tmp_path, source, original) == {**original, child_key: existing}
    assert _build_user_hook_state(tmp_path, source, {}) == {child_key: existing}


def test_rebuilding_keeps_child_disable_over_source_config_for_child_key(tmp_path, user_hook_paths):
    source, child = user_hook_paths
    source.write_text("{}\n", encoding="utf-8")
    child_key = f"{child}:session_start:0:0"
    original = {child_key: {"trusted_hash": TRUSTED, "enabled": True}}
    _build_user_hook_state(tmp_path, source, original)
    _set_case_config(child.with_name("config.toml"), lambda c: c["hooks"]["state"][child_key].update(enabled=False))
    assert _build_user_hook_state(tmp_path, source, original) == {
        child_key: {"trusted_hash": TRUSTED, "enabled": False},
    }


def test_rebuilding_ignores_hook_state_from_another_proxy_binding(tmp_path, user_hook_paths):
    source, child = user_hook_paths
    source.write_text("{}\n", encoding="utf-8")
    original = {f"{source}:session_start:0:0": {"trusted_hash": TRUSTED}}
    child_key = f"{child}:session_start:0:0"
    _build_user_hook_state(tmp_path, source, original)
    config = child.with_name("config.toml")
    _set_case_config(config, lambda c: c["hooks"]["state"].update({child_key: {"trusted_hash": OTHER}}))
    _set_case_config(config, lambda c: c["mcp_servers"]["orrery-mail"]["env"].update(
        AGENTSTACK_PROXY_AGENT_NAME="AnotherAgent"))
    assert _build_user_hook_state(tmp_path, source, original)[child_key] == {"trusted_hash": TRUSTED}


def test_symlinked_runtime_uses_physical_child_key_and_keeps_legacy_disable(tmp_path, user_hook_paths):
    source, child = user_hook_paths
    source.write_text("{}\n", encoding="utf-8")
    real_parent = tmp_path / "physical"
    (real_parent / "runtime").mkdir(parents=True)
    (tmp_path / "alias").symlink_to(real_parent)
    # Build with a symlink in the runtime's parent path.
    work_path = tmp_path / "alias"
    child = work_path / "runtime" / "child-agents" / child.parent.name / child.name
    physical_child = real_parent / "runtime" / "child-agents" / child.parent.name / child.name
    original = {f"{source}:session_start:0:0": {"trusted_hash": TRUSTED}}
    target_key = f"{physical_child}:session_start:0:0"
    assert _build_user_hook_state(work_path, source, original) == {**original, target_key: {"trusted_hash": TRUSTED}}

    def legacy_disable(config):
        state = config["hooks"]["state"]
        del state[target_key]
        state[f"{child}:session_start:0:0"] = {"enabled": False}

    _set_case_config(child.with_name("config.toml"), legacy_disable)
    assert _build_user_hook_state(work_path, source, original) == {**original, target_key: {"enabled": False}}


@pytest.mark.parametrize("alias_entry", [
    {"trusted_hash": TRUSTED}, {"trusted_hash": OTHER}, {"enabled": False},
    {"trusted_hash": TRUSTED, "trusted_content_hash": OTHER},
])
def test_symlinked_user_hooks_carry_matching_aliases_once(tmp_path, user_hook_paths, alias_entry):
    source, child = user_hook_paths
    manifest = tmp_path / "shared-hooks.json"
    manifest.write_text("{}\n", encoding="utf-8")
    source.symlink_to(manifest)
    trusted = {"trusted_hash": TRUSTED}
    original = {
        f"{source}:session_start:0:0": trusted,
        f"{manifest.resolve()}:session_start:0:0": alias_entry,
        f"{manifest.resolve()}:session_start:0:1": trusted,
    }
    expected = {**original, f"{child}:session_start:0:1": trusted}
    if alias_entry == trusted:
        expected[f"{child}:session_start:0:0"] = trusted
    elif alias_entry.get("enabled") is False:
        expected[f"{child}:session_start:0:0"] = {"enabled": False}
    assert _build_user_hook_state(tmp_path, source, original) == expected
    assert child.resolve() == manifest.resolve()


def test_unapproved_source_alias_blocks_copying_approval_from_realpath(tmp_path, user_hook_paths):
    source, _child = user_hook_paths
    manifest = tmp_path / "shared-hooks.json"
    manifest.write_text("{}\n", encoding="utf-8")
    source.symlink_to(manifest)
    original = {
        f"{source}:session_start:0:0": {"enabled": True},
        f"{manifest.resolve()}:session_start:0:0": {"trusted_hash": TRUSTED},
    }
    assert _build_user_hook_state(tmp_path, source, original) == original


def test_source_alias_disable_overrides_stale_realpath_approval(tmp_path, user_hook_paths):
    source, child = user_hook_paths
    manifest = tmp_path / "shared-hooks.json"
    manifest.write_text("{}\n", encoding="utf-8")
    source.symlink_to(manifest)
    source_key = f"{source}:session_start:0:0"
    real_key = f"{manifest.resolve()}:session_start:0:0"
    child_key = f"{child}:session_start:0:0"
    approved = {"trusted_hash": TRUSTED, "enabled": True}
    assert _build_user_hook_state(tmp_path, source, {source_key: approved, real_key: approved})[child_key] == approved
    result = _build_user_hook_state(tmp_path, source, {source_key: {"enabled": False}, real_key: approved})
    assert result[child_key] == {"enabled": False}


def test_child_review_of_discovered_unapproved_hook_survives_rebuild(tmp_path, user_hook_paths):
    source, child = user_hook_paths
    source.write_text(json.dumps({"hooks": {"SessionStart": [{"hooks": [
        {"type": "command", "command": "echo fixture"},
        {"type": "command", "command": "echo second"},
    ]}]}}), encoding="utf-8")
    child_key = f"{child}:session_start:0:0"
    second_key = f"{child}:session_start:0:1"
    assert child_key not in _build_user_hook_state(tmp_path, source, {})
    marker = child.parent / child_resume.CODEX_USER_HOOK_COPIES
    record = json.loads(marker.read_text())
    assert record["entries"] == {child_key: None, second_key: None}
    reviewed = {"trusted_hash": TRUSTED, "enabled": True}
    _set_case_config(child.with_name("config.toml"), lambda c: c["hooks"]["state"].update({child_key: reviewed}))
    assert _build_user_hook_state(tmp_path, source, {})[child_key] == reviewed
    assert json.loads(marker.read_text())["entries"][child_key] is None
    assert _build_user_hook_state(tmp_path, source, {})[child_key] == reviewed


def test_source_disable_overrides_an_independently_reviewed_child_hook(tmp_path, user_hook_paths):
    source, child = user_hook_paths
    manifest = tmp_path / "shared-hooks.json"
    manifest.write_text(json.dumps({"hooks": {"SessionStart": [{"hooks": [
        {"type": "command", "command": "echo fixture"},
    ]}]}}), encoding="utf-8")
    source.symlink_to(manifest)
    child_key = f"{child}:session_start:0:0"
    _build_user_hook_state(tmp_path, source, {})
    approval = {"trusted_hash": TRUSTED, "enabled": True}
    _set_case_config(child.with_name("config.toml"), lambda c: c["hooks"]["state"].update({child_key: approval}))
    assert _build_user_hook_state(tmp_path, source, {})[child_key] == approval

    disabled = {f"{source}:session_start:0:0": {"enabled": False},
                f"{manifest}:session_start:0:0": approval}
    assert _build_user_hook_state(tmp_path, source, disabled)[child_key] == {"enabled": False}
    assert _build_user_hook_state(tmp_path, source, disabled)[child_key] == {"enabled": False}


def test_source_disable_does_not_replace_an_independent_child_disable(tmp_path, user_hook_paths):
    source, child = user_hook_paths
    source.write_text("{}\n", encoding="utf-8")
    source_key = f"{source}:session_start:0:0"
    child_key = f"{child}:session_start:0:0"
    approval = {source_key: {"trusted_hash": TRUSTED}}
    _build_user_hook_state(tmp_path, source, approval)
    disabled = {"enabled": False}
    _set_case_config(child.with_name("config.toml"), lambda c: c["hooks"]["state"].update({child_key: disabled}))
    assert _build_user_hook_state(tmp_path, source, {source_key: disabled})[child_key] == disabled
    assert _build_user_hook_state(tmp_path, source, approval)[child_key] == disabled


def test_source_home_and_manifest_symlinks_preserve_physical_home_hook_key(tmp_path, user_hook_paths):
    physical, child = user_hook_paths
    alias = tmp_path / "aliased-codex-home"
    alias.symlink_to(physical.parent.name)
    manifest = tmp_path / "shared-hooks.json"
    manifest.write_text("{}\n", encoding="utf-8")
    physical.symlink_to(Path("..") / manifest.name)
    source = alias / physical.name
    physical_key = f"{physical}:session_start:0:0"
    child_key = f"{child}:session_start:0:0"
    approval = {"trusted_hash": TRUSTED, "enabled": True}
    assert _build_user_hook_state(tmp_path, source, {physical_key: approval})[child_key] == approval

    disabled = {physical_key: {"enabled": False}, f"{manifest}:session_start:0:0": approval}
    assert _build_user_hook_state(tmp_path, source, disabled)[child_key] == {"enabled": False}


@pytest.mark.parametrize("change", ["conflict", "disabled", "different-source", "revoked", "new-approval"])
def test_rebuild_re_evaluates_the_previous_source_copy(tmp_path, user_hook_paths, change):
    source, child = user_hook_paths
    manifest = tmp_path / "shared-hooks.json"
    manifest.write_text("{}\n", encoding="utf-8")
    source.symlink_to(manifest)
    source_key = f"{source}:session_start:0:0"
    real_key = f"{manifest.resolve()}:session_start:0:0"
    child_key = f"{child}:session_start:0:0"
    trusted = {"trusted_hash": TRUSTED}
    original = {source_key: trusted, real_key: trusted}
    assert _build_user_hook_state(tmp_path, source, original)[child_key] == trusted

    # Saving the config may make Codex's default enabled value explicit.
    _set_case_config(child.with_name("config.toml"), lambda c: c["hooks"]["state"][child_key].update(enabled=True))
    expected_child = {}
    if change == "conflict":
        current = {source_key: {"enabled": True}, real_key: trusted}
    elif change == "disabled":
        current = {source_key: {"enabled": False}}
        expected_child = {child_key: {"enabled": False}}
    elif change == "new-approval":
        current = {source_key: {"trusted_hash": OTHER}}
        expected_child = {child_key: {"trusted_hash": OTHER}}
    else:
        current = {}
        if change == "different-source":
            replacement = tmp_path / "other-home"
            replacement.mkdir()
            source = replacement / "hooks.json"
            source.write_bytes(manifest.read_bytes())

    assert _build_user_hook_state(tmp_path, source, current) == {**current, **expected_child}


@pytest.mark.parametrize("damage", ["missing", "invalid", "symlink", "empty"])
def test_unverified_copy_record_cannot_retain_a_previous_grant(tmp_path, user_hook_paths, damage):
    source, child = user_hook_paths
    source.write_text(json.dumps({"hooks": {"SessionStart": [{"hooks": [
        {"type": "command", "command": "echo fixture"},
    ]}]}}), encoding="utf-8")
    child_key = f"{child}:session_start:0:0"
    disabled_key = f"{child}:session_start:0:1"
    source_state = {f"{source}:session_start:0:0": {"trusted_hash": TRUSTED}}
    assert _build_user_hook_state(tmp_path, source, source_state)[child_key] == {"trusted_hash": TRUSTED}
    _set_case_config(child.with_name("config.toml"), lambda c: c["hooks"]["state"].update({
        disabled_key: {"enabled": False},
    }))
    marker = child.parent / child_resume.CODEX_USER_HOOK_COPIES
    marker.unlink()
    if damage == "invalid":
        private(marker, "{\"version\":1,\"entries\":{\"bad\":false}}\n")
    elif damage == "empty":
        private(marker, '{"version":1,"entries":{}}\n')
    elif damage == "symlink":
        outside = tmp_path / "outside.json"
        private(outside, '{"version":1,"entries":{}}\n')
        marker.symlink_to(outside)

    assert _build_user_hook_state(tmp_path, source, {}) == {disabled_key: {"enabled": False}}


def test_the_source_checkouts_hook_trust_reaches_the_worktree_path(tmp_path):
    source, worktree = _checkouts(tmp_path)
    user = _user_config(tmp_path, source)
    before = (user / "config.toml").read_text(encoding="utf-8")
    state = _build(tmp_path, user, worktree / "sub")
    assert state[f"{worktree}/.codex/hooks.json:pre_tool_use:0:0"]["trusted_hash"] == TRUSTED
    assert state[f"{worktree}/.codex/hooks.json:session_start:0:0"]["trusted_hash"] == OTHER
    # The source's own trust and the plugin's are kept as they were.
    assert state[f"{source}/.codex/hooks.json:pre_tool_use:0:0"]["trusted_hash"] == TRUSTED
    assert "agentstack-codex-app@agentstack-local:hooks/hooks.json:stop:0:0" in state
    # The user's own config is never written.
    assert (user / "config.toml").read_text(encoding="utf-8") == before


def test_nothing_the_user_did_not_trust_is_trusted(tmp_path):
    source, worktree = _checkouts(tmp_path)
    user = _user_config(tmp_path, source)
    state = _build(tmp_path, user, worktree)
    added = {key for key in state if key.startswith(str(worktree))}
    assert added == {f"{worktree}/.codex/hooks.json:pre_tool_use:0:0",
                     f"{worktree}/.codex/hooks.json:session_start:0:0"}


def test_trust_the_user_already_gave_the_worktree_path_wins(tmp_path):
    source, worktree = _checkouts(tmp_path)
    user = _user_config(tmp_path, source, extra=(
        f'\n[hooks.state."{worktree}/.codex/hooks.json:pre_tool_use:0:0"]\ntrusted_hash = "{OTHER}"\n'))
    state = _build(tmp_path, user, worktree)
    assert state[f"{worktree}/.codex/hooks.json:pre_tool_use:0:0"]["trusted_hash"] == OTHER


def test_a_main_checkout_gets_nothing_extra(tmp_path):
    source, _worktree = _checkouts(tmp_path)
    user = _user_config(tmp_path, source)
    state = _build(tmp_path, user, source)
    assert len(state) == 3


def test_a_submodule_is_not_a_worktree(tmp_path):
    source, _worktree = _checkouts(tmp_path)
    module = tmp_path / "vault" / "lib"
    module.mkdir()
    (source / ".git" / "modules" / "lib").mkdir(parents=True)
    (module / ".git").write_text(f"gitdir: {source}/.git/modules/lib\n", encoding="utf-8")
    user = _user_config(tmp_path, source)
    assert len(_build(tmp_path, user, module)) == 3


def test_no_work_dir_keeps_the_previous_behaviour(tmp_path):
    source, _worktree = _checkouts(tmp_path)
    user = _user_config(tmp_path, source)
    assert len(_build(tmp_path, user, None)) == 3


def test_both_launch_paths_pass_the_work_dir():
    root = Path(__file__).resolve().parents[1]
    spawn = (root / "hooks" / "spawn_child.sh").read_text(encoding="utf-8")
    start = spawn.index("write_child_codex_home() {")
    assert '--work-dir "$WORK_DIR"' in spawn[start:spawn.index("\n}\n", start)]
    server = (root / "dashboard" / "server.py").read_text(encoding="utf-8")
    start = server.index("def _rebuild_codex_child_home(")
    assert '"--work-dir"' in server[start:server.index("\ndef ", start + 10)]


def test_a_checkout_whose_git_directory_is_kept_elsewhere(tmp_path):
    """The vault's `.git` is a file naming a git directory outside it, and git
    records no path for the vault itself; its worktree must still find it."""
    store = tmp_path / "Obsidian_Git" / "obsidian.git"
    (store / "worktrees" / NAME).mkdir(parents=True)
    (store / "worktrees" / NAME / "commondir").write_text("../..\n", encoding="utf-8")
    source = tmp_path / "vault"
    source.mkdir()
    (source / ".git").write_text(f"gitdir: {store}\n", encoding="utf-8")
    worktree = tmp_path / "worktrees" / NAME
    worktree.mkdir(parents=True)
    (worktree / ".git").write_text(f"gitdir: {store}/worktrees/{NAME}\n", encoding="utf-8")
    (store / "worktrees" / NAME / "gitdir").write_text(f"{worktree}/.git\n", encoding="utf-8")
    user = _user_config(tmp_path, source)
    state = _build(tmp_path, user, worktree)
    assert state[f"{worktree}/.codex/hooks.json:pre_tool_use:0:0"]["trusted_hash"] == TRUSTED


def test_another_repositorys_trust_is_not_carried(tmp_path):
    source, worktree = _checkouts(tmp_path)
    other = tmp_path / "other-repo"
    (other / ".git").mkdir(parents=True)
    user = _user_config(tmp_path, other)
    state = _build(tmp_path, user, worktree)
    assert not any(key.startswith(str(worktree)) for key in state)


# --- review of #174 ----------------------------------------------------------


def _carried(tmp_path: Path, worktree: Path, source: Path) -> list[str]:
    user = _user_config(tmp_path, source)
    state = _build(tmp_path, user, worktree)
    return [key for key in state if key.startswith(str(worktree))]


def test_a_git_file_naming_no_real_worktree_borrows_nothing(tmp_path):
    """P2-1: `gitdir: <trusted>/.git/worktrees/does-not-exist` alone is not a worktree."""
    source, _worktree = _checkouts(tmp_path)
    stranger = tmp_path / "unrelated"
    stranger.mkdir()
    (stranger / ".git").write_text(f"gitdir: {source}/.git/worktrees/does-not-exist\n", encoding="utf-8")
    assert _carried(tmp_path, stranger, source) == []


def test_metadata_that_points_at_another_worktree_borrows_nothing(tmp_path):
    source, worktree = _checkouts(tmp_path)
    (source / ".git" / "worktrees" / NAME / "gitdir").write_text(
        f"{tmp_path}/somewhere-else/.git\n", encoding="utf-8")
    assert _carried(tmp_path, worktree, source) == []


@pytest.mark.parametrize("commondir", [None, "", "../../no-such-dir"], ids=["missing", "empty", "dangling"])
def test_without_a_usable_commondir_nothing_is_borrowed(tmp_path, commondir):
    source, worktree = _checkouts(tmp_path)
    marker = source / ".git" / "worktrees" / NAME / "commondir"
    if commondir is None:
        marker.unlink()
    else:
        marker.write_text(commondir + "\n", encoding="utf-8")
    assert _carried(tmp_path, worktree, source) == []


def _alias_config(tmp_path: Path, source: Path, alias_hash: str) -> Path:
    alias = tmp_path / "alias"
    alias.symlink_to(source)
    home = tmp_path / "codex-home"
    home.mkdir()
    (home / "config.toml").write_text(
        "[hooks.state]\n\n"
        f'[hooks.state."{source}/.codex/hooks.json:session_start:0:0"]\ntrusted_hash = "{TRUSTED}"\n\n'
        f'[hooks.state."{alias}/.codex/hooks.json:session_start:0:0"]\ntrusted_hash = "{alias_hash}"\n',
        encoding="utf-8",
    )
    return home


def test_trust_given_under_a_symlinked_path_too_is_written_once(tmp_path):
    """P2-2: two trust entries for one checkout must not declare one table twice."""
    source, worktree = _checkouts(tmp_path)
    state = _build(tmp_path, _alias_config(tmp_path, source, TRUSTED), worktree)
    assert state[f"{worktree}/.codex/hooks.json:session_start:0:0"]["trusted_hash"] == TRUSTED


def test_disagreeing_trust_for_one_hook_is_left_to_review(tmp_path):
    source, worktree = _checkouts(tmp_path)
    state = _build(tmp_path, _alias_config(tmp_path, source, OTHER), worktree)
    assert f"{worktree}/.codex/hooks.json:session_start:0:0" not in state


def test_metadata_elsewhere_cannot_point_its_commondir_at_a_trusted_repository(tmp_path):
    """Re-check of #174, P2-R1: real metadata with a correct back-reference, but
    under another repository's worktrees/, naming the trusted repository as its
    commondir. Nothing is written under the trusted repository."""
    source, _worktree = _checkouts(tmp_path)
    other_repo = tmp_path / "other-repo"
    metadata = other_repo / ".git" / "worktrees" / "other"
    metadata.mkdir(parents=True)
    stranger = tmp_path / "stranger"
    stranger.mkdir()
    (stranger / ".git").write_text(f"gitdir: {metadata}\n", encoding="utf-8")
    (metadata / "gitdir").write_text(f"{stranger}/.git\n", encoding="utf-8")
    (metadata / "commondir").write_text(f"{source}/.git\n", encoding="utf-8")
    assert _carried(tmp_path, stranger, source) == []


PARENT = "ParentCurie"
PLUGIN = "agentstack-codex-app@fixture"
PARENT_HOOK = f"{PLUGIN}:hooks/hooks.json:pre_tool_use:1:0"


@pytest.fixture
def parent_case(tmp_path):
    """Two private generated homes; the ordinary source lacks the new approval."""
    runtime = tmp_path / "runtime"
    source = tmp_path / "source-home"
    source.mkdir()
    private(source / "config.toml", child_resume._emit_toml({
        "model": "source-model", "sandbox_mode": "read-only",
        "plugins": {PLUGIN: {"enabled": True}},
        "mcp_servers": {"source-only": {"command": "source-only"}},
    }))
    parent_source = tmp_path / "parent-source"
    parent_source.mkdir()
    private(parent_source / "config.toml", child_resume._emit_toml({
        "model": "parent-model", "sandbox_mode": "danger-full-access",
        "plugins": {PLUGIN: {"enabled": True}},
        "mcp_servers": {"parent-only": {"command": "parent-only"}},
        "hooks": {"state": {PARENT_HOOK: {"trusted_hash": TRUSTED}}},
    }))
    runner = tmp_path / "run-mcp.sh"
    runner.write_text("#!/bin/bash\nexit 0\n")
    runner.chmod(0o700)

    def build(name, source_home, parent="", work_dir=None, overlay="", use_recorded_parent=False):
        private(runtime / f"agent_token_{name}", TOKEN)
        private(runtime / "child-agents" / f"{name}.json", json.dumps({
            "agent_id": 74 if name == PARENT else 73, "agent_name": name,
            "project_key": "/p", "program": "codex", "registration_token": TOKEN,
        }))
        child_resume.prepare_active_state(runtime, name, project_key="/p", program="codex",
                                         parent_agent=parent)
        home = child_resume.build_home(
            home=runtime / "child-agents" / f"{name}.codex-home", source=source_home,
            runner=runner, child=name, project_key="/p", token_file=runtime / f"agent_token_{name}",
            mcp_url="http://127.0.0.1:9/mcp", mail_env="", runtime_dir=runtime,
            bearer_mode="disabled", python_bin="", mcp_profile="inherit",
            parent_agent="" if use_recorded_parent else parent,
            work_dir=work_dir, overlay_setting=overlay,
        )
        return tomllib.loads((home / "config.toml").read_text())

    build(PARENT, parent_source)
    return {"runtime": runtime, "source": source, "build": build,
            "parent_home": runtime / "child-agents" / f"{PARENT}.codex-home",
            "parent_state": runtime / "child-agents" / f"{PARENT}.json",
            "parent_lock": runtime / "child-agents" / f".{PARENT}.resume.lock"}


@pytest.mark.parametrize("resume", [False, True])
@pytest.mark.parametrize(("trust_status", "content"), [
    ("trusted", "c"),
    ("modified", "c"),
    ("trusted", "d"),
])
def test_current_user_plugin_approval_wins_over_a_stale_parent(parent_case, tmp_path, monkeypatch,
                                                                resume, trust_status, content):
    operator_home = tmp_path / "operator"
    codex_home = operator_home / ".codex"
    plugin_root = codex_home / "plugins" / "cache" / "fixture"
    hooks = plugin_root / "hooks"
    hooks.mkdir(parents=True)
    manifest = hooks / "hooks.json"
    manifest.write_text("{}\n")
    monkeypatch.setenv("HOME", str(operator_home))
    (parent_case["source"] / "plugins").symlink_to(codex_home / "plugins")
    fresh_entry = {"trusted_hash": OTHER, "trusted_content_hash": "sha256:" + "c" * 64, "enabled": True}
    private(codex_home / "config.toml", child_resume._emit_toml({
        "plugins": {PLUGIN: {"enabled": True}},
        "hooks": {"state": {PARENT_HOOK: fresh_entry}},
    }))
    monkeypatch.setattr(child_resume, "_observed_local_hook_trust", lambda home, cwd: [{
        "key": PARENT_HOOK, "pluginId": PLUGIN, "sourcePath": str(manifest), "enabled": True,
        "currentHash": fresh_entry["trusted_hash"] + "/sha256:" + content * 64,
        "trustStatus": trust_status,
    }])
    if resume:
        _set_case_config(parent_case["source"] / "config.toml", lambda config: config.update(
            hooks={"state": {PARENT_HOOK: {"trusted_hash": TRUSTED}}}))
        parent_case["build"](NAME, parent_case["source"], PARENT)
    result = parent_case["build"](NAME, parent_case["source"], PARENT, use_recorded_parent=resume)
    expected = fresh_entry if trust_status == "trusted" and content == "c" else {"trusted_hash": TRUSTED}
    assert result["hooks"]["state"][PARENT_HOOK] == expected
    assert tomllib.loads((parent_case["parent_home"] / "config.toml").read_text())["hooks"]["state"][PARENT_HOOK] == {
        "trusted_hash": TRUSTED}
    assert tomllib.loads((codex_home / "config.toml").read_text())["hooks"]["state"][PARENT_HOOK] == fresh_entry


def test_verified_parent_approval_reaches_child_without_changing_source_home(parent_case):
    case = parent_case
    watched = [case["source"] / "config.toml", case["parent_state"],
               case["parent_home"] / "config.toml", case["parent_lock"]]
    before = {p: (p.read_bytes(), p.stat().st_mtime_ns, p.stat().st_mode) for p in watched}
    result = case["build"](NAME, case["source"], PARENT)
    assert result.get("hooks", {}).get("state", {}).get(PARENT_HOOK) == {"trusted_hash": TRUSTED}
    assert result["model"] == "source-model" and result["sandbox_mode"] == "read-only"
    assert result["mcp_servers"]["source-only"] == {"command": "source-only"}
    assert "parent-only" not in result["mcp_servers"]
    assert all((p.read_bytes(), p.stat().st_mtime_ns, p.stat().st_mode) == before[p] for p in watched)


def test_parent_approval_keeps_the_original_hash_for_native_change_detection(parent_case):
    result = parent_case["build"](NAME, parent_case["source"], PARENT)
    copied = result.get("hooks", {}).get("state", {}).get(PARENT_HOOK, {})
    # The launcher carries the approval; it must not manufacture approval for
    # a different definition. Codex performs the current-hash check itself.
    assert copied.get("trusted_hash") == TRUSTED
    assert copied.get("trusted_hash") != OTHER


def _set_case_config(path, change):
    config = tomllib.loads(path.read_text())
    change(config)
    private(path, child_resume._emit_toml(config))


def _child_hook_state(case, parent=PARENT):
    return case["build"](NAME, case["source"], parent).get("hooks", {}).get("state", {})


def test_stale_parent_approval_cannot_override_current_user_hook_conflict(parent_case, tmp_path):
    source = parent_case["source"] / "hooks.json"
    manifest = tmp_path / "shared-hooks.json"
    manifest.write_text("{}\n", encoding="utf-8")
    source.symlink_to(manifest)
    source_key = f"{source}:session_start:0:0"
    real_key = f"{manifest.resolve()}:session_start:0:0"
    child = parent_case["runtime"] / "child-agents" / f"{NAME}.codex-home" / "hooks.json"
    child_key = f"{child}:session_start:0:0"
    trusted = {"trusted_hash": TRUSTED}
    old = {source_key: trusted, real_key: trusted}
    _set_case_config(parent_case["parent_home"] / "config.toml", lambda c: c["hooks"]["state"].update(old))
    config_path = source.with_name("config.toml")
    _set_case_config(config_path, lambda c: c.update(hooks={"state": old}))
    assert _child_hook_state(parent_case)[child_key] == trusted

    unreviewed = {"enabled": True}
    _set_case_config(config_path, lambda c: c["hooks"]["state"].update({source_key: unreviewed}))
    result = _child_hook_state(parent_case)
    assert result[source_key] == unreviewed and result[real_key] == trusted
    assert child_key not in result
    assert result[PARENT_HOOK] == trusted


@pytest.mark.parametrize("revocation", ["disabled", "removed"])
def test_generated_parent_source_does_not_reintroduce_revoked_user_hook(parent_case, tmp_path, revocation):
    case = parent_case
    source = case["source"] / "hooks.json"
    manifest = tmp_path / "shared-user-hooks.json"
    manifest.write_text("{}\n", encoding="utf-8")
    source.symlink_to(manifest)
    source_key = f"{source}:session_start:0:0"
    real_key = f"{manifest.resolve()}:session_start:0:0"
    child = case["runtime"] / "child-agents" / f"{NAME}.codex-home" / "hooks.json"
    child_key = f"{child}:session_start:0:0"
    approved = {"trusted_hash": TRUSTED, "enabled": True}
    config = source.with_name("config.toml")
    _set_case_config(config, lambda c: c.update(hooks={"state": {source_key: approved, real_key: approved}}))
    case["build"](PARENT, case["source"])
    assert case["build"](NAME, case["parent_home"], PARENT)["hooks"]["state"][child_key] == approved
    if revocation == "disabled":
        _set_case_config(config, lambda c: c["hooks"]["state"].update({source_key: {"enabled": False}}))
    else:
        _set_case_config(config, lambda c: c["hooks"]["state"].clear())
    state = case["build"](NAME, case["parent_home"], PARENT)["hooks"]["state"]
    if revocation == "disabled":
        assert state[child_key] == {"enabled": False}
    else:
        assert child_key not in state
    assert tomllib.loads((case["parent_home"] / "config.toml").read_text())["hooks"]["state"][source_key] == approved


def test_nested_generated_homes_refresh_current_user_hook_decision(parent_case):
    case = parent_case
    source = case["source"] / "hooks.json"
    source.write_text("{}\n", encoding="utf-8")
    source_key = f"{source}:session_start:0:0"
    approved = {"trusted_hash": TRUSTED, "enabled": True}
    config = source.with_name("config.toml")
    _set_case_config(config, lambda c: c.update(hooks={"state": {source_key: approved}}))
    case["build"](PARENT, case["source"])
    case["build"]("MiddleCurie", case["parent_home"], PARENT)
    middle = case["runtime"] / "child-agents" / "MiddleCurie.codex-home"
    child_key = f"{case['runtime'] / 'child-agents' / (NAME + '.codex-home') / 'hooks.json'}:session_start:0:0"
    assert case["build"](NAME, middle, "MiddleCurie")["hooks"]["state"][child_key] == approved
    _set_case_config(config, lambda c: c["hooks"]["state"].clear())
    assert child_key not in case["build"](NAME, middle, "MiddleCurie")["hooks"]["state"]


def _standalone_builder(runtime, runner, monkeypatch):
    monkeypatch.setenv("AGS_REGISTERED_REGISTRATION_TOKEN", TOKEN)
    token_file = runtime / f"agent_token_{NAME}"
    private(token_file, TOKEN)
    home = runtime / "child-agents" / f"{NAME}.codex-home"

    def build(source):
        return child_resume.build_home(
            home=home, source=source, runner=runner, child=NAME, project_key="/p",
            token_file=token_file, mcp_url="http://127.0.0.1:9/mcp", mail_env="",
            runtime_dir=runtime, bearer_mode="disabled", python_bin="",
            mcp_profile="inherit", standalone=True,
        )

    return home, build


def _hook_home_builder(case, standalone, monkeypatch):
    if standalone:
        return _standalone_builder(case["runtime"], case["source"].parent / "run-mcp.sh", monkeypatch)
    home = case["runtime"] / "child-agents" / f"{NAME}.codex-home"

    def build(source):
        case["build"](NAME, source)
        return home

    return home, build


@pytest.mark.parametrize("standalone", [False, True], ids=["managed", "standalone"])
@pytest.mark.parametrize("legacy", [False, True], ids=["added-hook", "legacy-home"])
def test_local_disable_without_baseline_survives_three_rebuilds(parent_case, monkeypatch, standalone, legacy):
    user = parent_case["source"]
    manifest_path = user / "hooks.json"
    hooks = [{"type": "command", "command": "echo first fixture"}]
    manifest = {"hooks": {"SessionStart": [{"hooks": hooks}]}}
    private(manifest_path, json.dumps(manifest))
    home, build = _hook_home_builder(parent_case, standalone, monkeypatch)
    config = build(user) / "config.toml"
    record = home / child_resume.CODEX_USER_HOOK_COPIES
    if legacy:
        record.unlink()
        slot = 0
    else:
        hooks.append({"type": "command", "command": "echo added fixture"})
        private(manifest_path, json.dumps(manifest))
        slot = 1
    target = f"{home / 'hooks.json'}:session_start:0:{slot}"
    _set_case_config(user / "config.toml", lambda c: c.update(
        hooks={"state": {f"{manifest_path}:session_start:0:{slot}": {"trusted_hash": TRUSTED}}}))
    _set_case_config(config, lambda c: c.update(hooks={"state": {target: {"enabled": False}}}))

    states = [tomllib.loads((build(user) / "config.toml").read_text())["hooks"]["state"][target]
              for _ in range(3)]
    assert states == [{"enabled": False}] * 3
    assert json.loads(record.read_bytes())["entries"][target] is None


@pytest.mark.parametrize("standalone", [False, True], ids=["managed", "standalone"])
@pytest.mark.parametrize("local", [False, True], ids=["automatic", "local"])
def test_only_local_disables_survive_a_rebuild_without_the_manifest(parent_case, monkeypatch, standalone, local):
    user = parent_case["source"]
    manifest_path = user / "hooks.json"
    manifest = json.dumps({"hooks": {"SessionStart": [{"hooks": [
        {"type": "command", "command": "echo first fixture"},
        {"type": "command", "command": "echo unreviewed fixture"},
    ]}]}})
    private(manifest_path, manifest)
    home, build = _hook_home_builder(parent_case, standalone, monkeypatch)
    config = user / "config.toml"
    source_key = f"{manifest_path}:session_start:0:0"
    approval = {"trusted_hash": TRUSTED}
    disabled = {"enabled": False}
    _set_case_config(config, lambda c: c.update(
        hooks={"state": {source_key: approval if local else disabled}}))
    child_config = build(user) / "config.toml"
    target = f"{home / 'hooks.json'}:session_start:0:0"
    unchecked = f"{home / 'hooks.json'}:session_start:0:1"

    def modify(c):
        c["hooks"]["state"][unchecked] = {"trusted_hash": OTHER}
        if local:
            c["hooks"]["state"][target] = disabled

    _set_case_config(child_config, modify)
    manifest_path.unlink()
    without_manifest = tomllib.loads((build(user) / "config.toml").read_text())["hooks"]["state"]
    if local:
        copies = json.loads((home / child_resume.CODEX_USER_HOOK_COPIES).read_bytes())["entries"]
        assert copies[target] is None
    private(manifest_path, manifest)
    _set_case_config(config, lambda c: c["hooks"]["state"].update({source_key: approval}))
    restored = tomllib.loads((build(user) / "config.toml").read_text())["hooks"]["state"]

    assert without_manifest.get(target) == (disabled if local else None)
    assert restored[target] == (disabled if local else approval)
    assert unchecked not in without_manifest and unchecked not in restored


def test_generated_source_revocation_clears_symlinked_destination_aliases(parent_case, monkeypatch):
    user = parent_case["source"]
    manifest = user / "hooks.json"
    private(manifest, "{}\n")
    config = user / "config.toml"
    approval = {"trusted_hash": TRUSTED}
    _set_case_config(config, lambda c: c.update(
        hooks={"state": {f"{manifest}:session_start:0:0": approval}}))
    parent_case["build"](PARENT, user)
    generated = parent_case["parent_home"]

    real_parent = user.parent / "physical-runtime-parent"
    real_parent.mkdir()
    alias = user.parent / "runtime-parent-link"
    alias.symlink_to(real_parent)
    other_alias = user.parent / "other-runtime-parent-link"
    other_alias.symlink_to(real_parent)
    home, build = _standalone_builder(alias / "runtime", user.parent / "run-mcp.sh", monkeypatch)
    relative_hook = home.relative_to(alias) / "hooks.json"
    paths = {home / "hooks.json", real_parent / relative_hook, other_alias / relative_hook}
    keys = {f"{path}:session_start:0:0" for path in paths}
    _set_case_config(generated / "config.toml", lambda c: c["hooks"]["state"].update(
        {key: approval for key in keys}))
    _set_case_config(config, lambda c: c["hooks"]["state"].clear())

    rebuilt = tomllib.loads((build(generated) / "config.toml").read_text())["hooks"]["state"]
    assert not keys.intersection(rebuilt)


@pytest.mark.parametrize("generated", [False, True], ids=["user-home", "generated-home"])
@pytest.mark.parametrize("bound", [True, False], ids=["verified", "wrong-project"])
def test_standalone_rebuild_carries_only_verified_local_disables(parent_case, monkeypatch, generated, bound):
    user = parent_case["source"]
    manifest = user / "hooks.json"
    private(manifest, json.dumps({"hooks": {"SessionStart": [{"hooks": [
        {"type": "command", "command": "echo approved fixture"},
        {"type": "command", "command": "echo unreviewed fixture"},
    ]}]}}))
    approval = {"trusted_hash": TRUSTED}
    _set_case_config(user / "config.toml", lambda c: c.update(
        hooks={"state": {f"{manifest}:session_start:0:0": approval}}))
    source = user
    if generated:
        parent_case["build"](PARENT, user)
        source = parent_case["parent_home"]
    home, build = _standalone_builder(parent_case["runtime"], user.parent / "run-mcp.sh", monkeypatch)
    config = build(source) / "config.toml"
    target = f"{home / 'hooks.json'}:session_start:0:0"
    unreviewed = f"{home / 'hooks.json'}:session_start:0:1"
    assert tomllib.loads(config.read_text())["hooks"]["state"][target] == approval

    def modify(config):
        config["hooks"]["state"].update({
            target: {**approval, "enabled": False},
            unreviewed: {"trusted_hash": OTHER},
        })
        if not bound:
            config["mcp_servers"]["agentstack"]["env"]["AGENTSTACK_PROJECT_KEY"] = "/foreign"

    _set_case_config(config, modify)
    for _ in range(2):
        trust = tomllib.loads((build(source) / "config.toml").read_text())["hooks"]["state"]
        assert trust[target] == ({"enabled": False} if bound else approval)
        assert unreviewed not in trust


@pytest.mark.parametrize("alternate_runtime", [False, True], ids=["same-runtime", "alternate-runtime"])
def test_standalone_home_rechecks_user_hook_trust_from_generated_source(parent_case, monkeypatch, alternate_runtime):
    user_home = parent_case["source"]
    runtime = user_home.parent / "alternate-runtime" if alternate_runtime else parent_case["runtime"]
    user_hooks = user_home / "hooks.json"
    manifest = {"hooks": {"SessionStart": [{"hooks": [
        {"type": "command", "command": "echo approved fixture"},
        {"type": "command", "command": "echo unreviewed fixture"},
    ]}]}}
    private(user_hooks, json.dumps(manifest))
    user_config = user_home / "config.toml"
    source_key = f"{user_hooks}:session_start:0:0"
    trusted = {"trusted_hash": TRUSTED}
    _set_case_config(user_config, lambda c: c.update(hooks={"state": {source_key: trusted}}))
    user_rule = user_home / "rules" / "user.rules"
    private(user_rule, "# User fixture\n")
    rules = child_resume.codex_child_exec_rules()
    if rules is None:
        with monkeypatch.context() as platform:
            platform.setattr(child_resume.sys, "platform", "darwin")
            rules = child_resume.codex_child_exec_rules()
        monkeypatch.setattr(child_resume, "codex_child_exec_rules", lambda: rules)
    parent_case["build"](PARENT, user_home)
    source = parent_case["parent_home"]
    guard = source / "rules" / child_resume.CODEX_CHILD_RULES
    assert guard.read_bytes() == rules
    record_name = child_resume.CODEX_USER_HOOK_COPIES
    source_config_before = (source / "config.toml").read_bytes()
    source_record_before = (source / record_name).read_bytes()

    def reject_child_rules():
        pytest.fail("standalone builds must skip managed child rules")

    monkeypatch.setattr(child_resume, "codex_child_exec_rules", reject_child_rules)
    standalone, build_home = _standalone_builder(runtime, user_home.parent / "run-mcp.sh", monkeypatch)
    target_key = f"{standalone / 'hooks.json'}:session_start:0:0"
    unreviewed_key = f"{standalone / 'hooks.json'}:session_start:0:1"

    def build():
        before = user_config.read_bytes()
        home = build_home(source)
        config_text = (home / "config.toml").read_text(encoding="utf-8")
        assert TOKEN not in config_text
        config = tomllib.loads(config_text)
        assert "AGENTSTACK_PROXY_PARENT_AGENT" not in config["mcp_servers"]["orrery-mail"]["env"]
        assert user_config.read_bytes() == before
        return config["hooks"]["state"]

    assert build()[target_key] == trusted
    marker = standalone / record_name
    assert not marker.is_symlink() and marker.stat().st_mode & 0o777 == 0o600
    assert json.loads(marker.read_bytes())["entries"] == {
        target_key: child_resume._hook_decision_digest(trusted), unreviewed_key: None,
    }

    _set_case_config(user_config, lambda c: c["hooks"]["state"].clear())
    updated = build()
    assert target_key not in updated and unreviewed_key not in updated
    assert json.loads(marker.read_bytes())["entries"] == {target_key: None, unreviewed_key: None}
    assert (source / "config.toml").read_bytes() == source_config_before
    assert (source / record_name).read_bytes() == source_record_before
    assert json.loads(user_hooks.read_bytes()) == manifest
    assert (standalone / "rules" / user_rule.name).resolve() == user_rule.resolve()
    assert not os.path.lexists(standalone / "rules" / guard.name)
    assert guard.read_bytes() == rules
    assert not (standalone.parent / f"{NAME}.json").exists()


@pytest.mark.parametrize("damage", ["missing-record", "symlinked-record", "retargeted-manifest"])
def test_alternate_runtime_does_not_follow_unverified_hook_provenance(parent_case, monkeypatch, damage):
    user = parent_case["source"]
    hooks = user / "hooks.json"
    manifest = json.dumps({"hooks": {"SessionStart": [{"hooks": [
        {"type": "command", "command": "echo reviewed fixture"},
    ]}]}})
    private(hooks, manifest)
    approval = {"trusted_hash": TRUSTED}
    config = user / "config.toml"
    _set_case_config(config, lambda c: c.update(
        hooks={"state": {f"{hooks}:session_start:0:0": approval}}))
    parent_case["build"](PARENT, user)
    generated = parent_case["parent_home"]
    _set_case_config(config, lambda c: c["hooks"]["state"].clear())
    record = generated / child_resume.CODEX_USER_HOOK_COPIES
    if damage == "missing-record":
        record.unlink()
    elif damage == "symlinked-record":
        copied_record = user.parent / "copied-record.json"
        record.rename(copied_record)
        record.symlink_to(copied_record)
    else:
        replacement = user.parent / "replacement-home"
        replacement_hooks = replacement / "hooks.json"
        private(replacement_hooks, manifest)
        private(replacement / "config.toml", child_resume._emit_toml({
            "hooks": {"state": {f"{replacement_hooks}:session_start:0:0": approval}},
        }))
        (generated / "hooks.json").unlink()
        (generated / "hooks.json").symlink_to(replacement_hooks)

    home, build = _standalone_builder(user.parent / "alternate-runtime", user.parent / "run-mcp.sh", monkeypatch)
    state = tomllib.loads((build(generated) / "config.toml").read_text())["hooks"]["state"]
    assert f"{home / 'hooks.json'}:session_start:0:0" not in state


@pytest.mark.parametrize("parent", ["", "UnknownParent", NAME])
def test_no_formal_verified_parent_does_not_borrow_another_agents_approval(parent_case, parent):
    assert PARENT_HOOK not in _child_hook_state(parent_case, parent)


@pytest.mark.parametrize("field,value", [
    ("agent_name", "AnotherParent"), ("project_key", "/other-project"),
    ("program", "claude-code"), ("agent_id", True), ("provider", "claude"),
    ("retired_at", "2026-10-01T00:00:00Z"), ("resume_in_progress_at", "pending"),
    ("tools_change_generation", "a" * 32),
])
def test_foreign_or_incomplete_parent_falls_back_to_native_review(parent_case, field, value):
    path = parent_case["parent_state"]
    state = json.loads(path.read_text())
    state[field] = value
    private(path, json.dumps(state))
    assert PARENT_HOOK not in _child_hook_state(parent_case)


@pytest.mark.parametrize("damage", [
    "missing-state", "missing-lock", "invalid-state", "invalid-config",
    "state-symlink", "config-symlink", "lock-symlink", "home-symlink",
    "config-readable", "state-readable", "lock-readable", "home-readable", "config-hardlink",
])
def test_unsafe_parent_paths_are_not_repaired_or_used(parent_case, damage):
    case = parent_case
    paths = {"state": case["parent_state"], "lock": case["parent_lock"],
             "config": case["parent_home"] / "config.toml", "home": case["parent_home"]}
    operation, item = damage.split("-", 1)
    if operation == "missing":
        paths[item].unlink()
    elif operation == "invalid":
        paths[item].write_text("[invalid")
    elif item == "symlink":
        original = paths[operation]
        saved = original.with_name(original.name + ".saved")
        original.rename(saved)
        original.symlink_to(saved)
    elif item == "readable":
        paths[operation].chmod(0o755 if operation == "home" else 0o644)
    elif item == "hardlink":
        os.link(paths[operation], paths[operation].with_name("extra-link"))
    assert PARENT_HOOK not in _child_hook_state(case)
    if operation == "missing":
        assert not paths[item].exists()


def test_a_parent_directory_with_another_owner_is_not_used(parent_case, monkeypatch):
    original = Path.lstat

    def foreign(path, *args, **kwargs):
        info = original(path, *args, **kwargs)
        if path == parent_case["parent_home"]:
            fields = list(info)
            fields[4] = os.getuid() + 1
            return os.stat_result(fields)
        return info

    monkeypatch.setattr(Path, "lstat", foreign)
    assert PARENT_HOOK not in _child_hook_state(parent_case)


@pytest.mark.timeout(5)
def test_busy_parent_does_not_wait_while_the_child_lock_is_held(parent_case):
    with parent_case["parent_lock"].open("rb") as writer:
        fcntl.flock(writer.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert PARENT_HOOK not in _child_hook_state(parent_case)


@pytest.mark.parametrize("pending", ["tools-change", "legacy-migration", "registration-pending"])
def test_dangling_parent_transaction_marker_still_requires_review(parent_case, pending):
    marker = parent_case["parent_state"].with_name(f".{PARENT}.{pending}.json")
    marker.symlink_to(marker.with_name("missing-transaction"))
    assert PARENT_HOOK not in _child_hook_state(parent_case)
    assert marker.is_symlink()


@pytest.mark.parametrize("field,value", [
    ("AGENTSTACK_PROXY_AGENT_NAME", "AnotherParent"),
    ("AGENTSTACK_PROJECT_KEY", "/foreign"), ("AGENTSTACK_PROXY_PROGRAM", "claude"),
    ("AGENTSTACK_PROXY_TOKEN_FILE", "/unrelated/token"),
    ("AGENTSTACK_RUNTIME_DIR", "/unrelated/runtime"),
])
def test_parent_proxy_binding_must_match_the_canonical_identity(parent_case, field, value):
    _set_case_config(parent_case["parent_home"] / "config.toml",
                     lambda c: c["mcp_servers"]["orrery-mail"]["env"].update({field: value}))
    assert PARENT_HOOK not in _child_hook_state(parent_case)


@pytest.mark.parametrize("hooks", [
    [], {"state": []}, {"state": {PARENT_HOOK: "not-a-record"}},
    {"state": {PARENT_HOOK: {"trusted_hash": 42}}},
    {"state": {PARENT_HOOK: {"trusted_hash": "unapproved"}}},
    {"state": {PARENT_HOOK: {"trusted_hash": TRUSTED, "enabled": 1}}},
    {"state": {PARENT_HOOK: {"enabled": True}}},
])
def test_malformed_or_unapproved_parent_records_add_no_trust(parent_case, hooks):
    _set_case_config(parent_case["parent_home"] / "config.toml", lambda c: c.update(hooks=hooks))
    assert PARENT_HOOK not in _child_hook_state(parent_case)


def test_explicit_source_disable_wins_over_parent_approval(parent_case):
    _set_case_config(parent_case["source"] / "config.toml",
                     lambda c: c.update(hooks={"state": {PARENT_HOOK: {"enabled": False}}}))
    assert _child_hook_state(parent_case)[PARENT_HOOK] == {"enabled": False}


def test_explicit_disable_in_existing_child_is_not_reenabled_on_rebuild(parent_case):
    case = parent_case
    case["build"](NAME, case["source"], "")
    target = case["runtime"] / "child-agents" / f"{NAME}.codex-home" / "config.toml"
    _set_case_config(target, lambda c: c.update(hooks={"state": {PARENT_HOOK: {"enabled": False}}}))
    assert _child_hook_state(case)[PARENT_HOOK] == {"enabled": False}


@pytest.mark.parametrize("entry", [{"trusted_hash": TRUSTED, "enabled": False}, {"enabled": False}])
def test_parent_disabled_or_unapproved_hook_is_not_inherited(parent_case, entry):
    _set_case_config(parent_case["parent_home"] / "config.toml",
                     lambda c: c["hooks"]["state"].update({PARENT_HOOK: entry}))
    assert PARENT_HOOK not in _child_hook_state(parent_case)


def test_parent_disabled_entry_does_not_replace_a_baseline_decision(parent_case):
    _set_case_config(parent_case["source"] / "config.toml",
                     lambda c: c.update(hooks={"state": {PARENT_HOOK: {"trusted_hash": OTHER}}}))
    _set_case_config(parent_case["parent_home"] / "config.toml",
                     lambda c: c["hooks"]["state"][PARENT_HOOK].update(enabled=False))
    assert _child_hook_state(parent_case)[PARENT_HOOK] == {"trusted_hash": OTHER}


def test_parent_approval_replaces_stale_source_hash_without_enabling_anything(parent_case):
    _set_case_config(parent_case["source"] / "config.toml",
                     lambda c: c.update(hooks={"state": {PARENT_HOOK: {"trusted_hash": OTHER}}}))
    assert _child_hook_state(parent_case)[PARENT_HOOK] == {"trusted_hash": TRUSTED}


@pytest.mark.parametrize("approval", [{"trusted_hash": TRUSTED, "enabled": False}, {"enabled": False}])
def test_source_project_disable_survives_worktree_rekey(parent_case, tmp_path, approval):
    checkout, worktree = _checkouts(tmp_path)
    key = f"{checkout}/.codex/hooks.json:pre_tool_use:0:0"
    _set_case_config(parent_case["source"] / "config.toml",
                     lambda c: c.update(hooks={"state": {key: approval}}))
    result = parent_case["build"](NAME, parent_case["source"], PARENT, worktree)
    assert result["hooks"]["state"][f"{worktree}/.codex/hooks.json:pre_tool_use:0:0"] == approval


def test_overlay_disable_is_not_lost_when_adding_parent_approval(parent_case, tmp_path):
    overlay = tmp_path / "overlay.toml"
    private(overlay, child_resume._emit_toml({"hooks": {"state": {PARENT_HOOK: {"enabled": False}}}}))
    result = parent_case["build"](NAME, parent_case["source"], PARENT, overlay=str(overlay))
    assert result["hooks"]["state"][PARENT_HOOK].get("enabled") is False


def test_overlay_project_disable_applies_before_worktree_aliases(parent_case, tmp_path):
    checkout, worktree = _checkouts(tmp_path)
    key = f"{checkout}/.codex/hooks.json:pre_tool_use:0:0"
    _set_case_config(parent_case["parent_home"] / "config.toml",
                     lambda c: c["hooks"]["state"].update({key: {"trusted_hash": TRUSTED}}))
    overlay = tmp_path / "overlay.toml"
    private(overlay, child_resume._emit_toml({"hooks": {"state": {key: {"enabled": False}}}}))
    result = parent_case["build"](NAME, parent_case["source"], PARENT, worktree, str(overlay))
    assert result["hooks"]["state"][f"{worktree}/.codex/hooks.json:pre_tool_use:0:0"]["enabled"] is False


def test_rebuild_uses_the_parent_in_the_existing_child_record(parent_case):
    result = parent_case["build"](NAME, parent_case["source"], PARENT, use_recorded_parent=True)
    assert result["hooks"]["state"][PARENT_HOOK] == {"trusted_hash": TRUSTED}


@pytest.mark.parametrize("scenario", ["approved", "unapproved", "replaced", "different", "revoked", "foreign"])
def test_resume_carries_only_the_same_childs_workspace_trust(parent_case, tmp_path, scenario):
    case = parent_case
    workspace = (tmp_path / "workspace").resolve()
    workspace.mkdir()
    other = (tmp_path / "other workspace").resolve()
    other.mkdir()
    runtime = case["runtime"]
    source = case["source"]
    runner = tmp_path / "run-mcp.sh"
    home = runtime / "child-agents" / f"{NAME}.codex-home"
    case["build"](NAME, source, work_dir=workspace)
    if scenario != "unapproved":
        _set_case_config(home / "config.toml", lambda config: config.update(projects={
            str(workspace): {"trust_level": "trusted"},
            str(other): {"trust_level": "trusted"},
        }))
    if scenario == "foreign":
        _set_case_config(home / "config.toml", lambda config:
                         config["mcp_servers"]["orrery-mail"]["env"].update(AGENTSTACK_PROXY_AGENT_NAME=PARENT))
    assert child_resume.mark_retired(runtime, NAME, retention_days=30,
                                     codex_work_dir=workspace, codex_runner=runner)
    child_resume.discard_generated(runtime, NAME)
    if scenario == "replaced":
        workspace.rename(workspace.with_name("old workspace"))
        workspace.mkdir()
    if scenario == "revoked":
        _set_case_config(source / "config.toml", lambda config: config.update(projects={
            str(workspace): {"trust_level": "untrusted"},
        }))
    baseline = (source / "config.toml").read_bytes()
    child_resume.build_home(home=home, source=source, runner=runner, child=NAME, project_key="/p",
        token_file=runtime / f"agent_token_{NAME}", mcp_url="http://127.0.0.1:9/mcp", mail_env="",
        runtime_dir=runtime, bearer_mode="disabled", python_bin="", mcp_profile="inherit",
        work_dir=other if scenario == "different" else workspace)
    projects = tomllib.loads((home / "config.toml").read_text()).get("projects", {})
    expected = {"approved": {str(workspace): {"trust_level": "trusted"}},
                "revoked": {str(workspace): {"trust_level": "untrusted"}}}.get(scenario, {})
    assert projects == expected
    assert (source / "config.toml").read_bytes() == baseline


@pytest.mark.parametrize("scenario", ["same", "revoked", "different-workdir"])
def test_worktree_resume_carries_the_childs_existing_source_repo_trust(parent_case, tmp_path, scenario):
    case = parent_case
    root, worktree = _checkouts(tmp_path)
    root, worktree = root.resolve(), worktree.resolve()
    runtime, source = case["runtime"], case["source"]
    runner = tmp_path / "run-mcp.sh"
    home = runtime / "child-agents" / f"{NAME}.codex-home"
    case["build"](NAME, source, work_dir=worktree)
    _set_case_config(home / "config.toml", lambda config: config.update(
        projects={str(root): {"trust_level": "trusted"}}))
    assert child_resume.mark_retired(runtime, NAME, retention_days=30,
                                     codex_work_dir=worktree, codex_runner=runner)
    child_resume.discard_generated(runtime, NAME)
    if scenario == "revoked":
        _set_case_config(source / "config.toml", lambda config: config.update(
            projects={str(root): {"trust_level": "untrusted"}}))
    original = (source / "config.toml").read_bytes()
    child_resume.build_home(home=home, source=source, runner=runner, child=NAME, project_key="/p",
        token_file=runtime / f"agent_token_{NAME}", mcp_url="http://127.0.0.1:9/mcp", mail_env="",
        runtime_dir=runtime, bearer_mode="disabled", python_bin="", mcp_profile="inherit",
        work_dir=worktree / "sub" if scenario == "different-workdir" else worktree)
    projects = tomllib.loads((home / "config.toml").read_text()).get("projects", {})
    level = {"same": "trusted", "revoked": "untrusted"}.get(scenario)
    assert projects == ({str(root): {"trust_level": level}} if level else {})
    assert (source / "config.toml").read_bytes() == original


def test_nested_codex_spawn_and_resume_regenerate_managed_rules(parent_case, monkeypatch):
    runtime = parent_case["runtime"]
    parent_home = parent_case["parent_home"]
    filename = child_resume.CODEX_CHILD_RULES
    inherited = parent_home / "rules"
    inherited.mkdir(exist_ok=True)
    parent_rules = inherited / filename
    parent_rules.write_bytes(b'# Previous managed policy\n')
    user_rules = inherited / "user.rules"
    user_rules.write_bytes(b'# User policy\n')
    generated = runtime / "child-agents" / f"{NAME}.codex-home" / "rules"
    for index, expected in enumerate((b'# Current policy at spawn\n', b'# Current policy at resume\n')):
        monkeypatch.setattr(child_resume, "codex_child_exec_rules", lambda: expected)
        parent_case["build"](NAME, parent_home, PARENT, use_recorded_parent=bool(index))
        assert (generated / filename).read_bytes() == expected
        assert not (generated / filename).is_symlink()
        assert (generated / "user.rules").read_bytes() == user_rules.read_bytes()
        assert parent_rules.read_bytes() == b'# Previous managed policy\n'
