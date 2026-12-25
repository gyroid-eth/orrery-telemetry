"""The dashboard's Codex resume applies the same child launch policy as spawn_child.sh.

Before 2026-09-04 the resume path hardcoded `--ask-for-approval on-request`,
no network flag and only the vault as an extra writable root, so a resumed
agent asked for approval on every command while a freshly spawned one did not.
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from _installed_client_payload import copy_client_library

sys.path.insert(0, str(Path(__file__).resolve().parent))
from service_teardown import TEST_LABEL_PREFIX  # noqa: E402

import dashboard.server as server
from claude_resume_harness import cleanup_mail
from hooks import child_resume
from test_spawn_child_parent_lineage import _codex_child, _spawn


ROOT = Path(__file__).resolve().parents[1]
AGENT = "BoundCodex"
AGENT_ID = 73
OWNER_TOKEN = "server-owner-token"
SESSION_ID = "01d13f58-8e1a-7777-a3d8-e2ba243cdb49"


@pytest.fixture
def tmux_socket():
    directory = Path(tempfile.mkdtemp(prefix="t", dir="/tmp"))
    try:
        yield directory / "tmux.sock"
    finally:
        shutil.rmtree(directory, ignore_errors=True)


@pytest.fixture
def policy_env(monkeypatch, tmp_path):
    for name in ("AGENTSTACK_CHILD_SANDBOX", "AGENTSTACK_CODEX_SANDBOX",
                 "AGENTSTACK_CODEX_CHILD_APPROVAL", "AGENTSTACK_CODEX_NETWORK",
                 "AGENTSTACK_CODEX_ADD_DIRS", "AGENTSTACK_SPAWN_DIRS",
                 "AGENTSTACK_SPAWN_ROOTS", "AGENTSTACK_HOME"):
        monkeypatch.delenv(name, raising=False)
    project = tmp_path / "proj with space"
    project.mkdir()
    monkeypatch.setattr(server, "PROJECT_KEY", str(project))
    monkeypatch.setattr(server, "SESSION_INDEX_DIR", str(tmp_path / "runtime" / "session_index"))
    monkeypatch.setattr(server, "VAULT", "")
    monkeypatch.setenv("HOME", str(tmp_path))
    source_home = tmp_path / ".codex"
    source_home.mkdir()
    _write_private(source_home / "config.toml", 'model = "gpt-5.6-terra"\n')
    return tmp_path, project


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)


def _seed_bound_receipt(
    runtime: Path,
    project: Path,
    transcript: Path,
    *,
    agent_name: str = AGENT,
    launch_origin: str = "child",
    launch_id: str = "prior-launch",
) -> None:
    transcript.write_text(
        json.dumps(
            {
                "type": "session_meta",
                "payload": {"id": SESSION_ID, "cwd": str(project)},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    receipt = {
        "schema_version": 2,
        "binding_kind": "self",
        "provider": "codex",
        "program": "codex",
        "agent_id": AGENT_ID,
        "agent_name": agent_name,
        "project_key": str(project),
        "registered_by": agent_name,
        "launch_id": launch_id,
        "receipt_id": "prior-receipt",
        "launch_kind": "startup",
        "session_id": SESSION_ID,
        "transcript_path": str(transcript),
        "source": "startup",
        "recorded_at": "2026-09-23T00:00:00+00:00",
        "launch_origin": launch_origin,
    }
    if launch_origin == "child":
        receipt["codex_mcp_profile"] = "orrery-only"
    _write_private(
        runtime / "session_index" / f"{AGENT_ID}.json",
        json.dumps(receipt),
    )


def _child_proxy_config(
    *, agent: str, project: Path, token_file: Path, program: str = "codex"
) -> str:
    quote = lambda value: json.dumps(str(value))
    identity = (
        f"AGENTSTACK_PROXY_AGENT_NAME = {quote(agent)}\n"
        f"AGENTSTACK_PROXY_TOKEN_FILE = {quote(token_file)}\n"
        f"AGENTSTACK_PROXY_PROGRAM = {quote(program)}\n"
        f"AGENTSTACK_PROJECT_KEY = {quote(project)}\n"
    )
    return (
        'profile_marker = "orrery-only"\n\n'
        '[mcp_servers.notion]\n'
        'enabled = false\n\n'
        '[plugins."unrelated@fixture"]\n'
        'enabled = false\n\n'
        '[mcp_servers."orrery-mail"]\n'
        'command = "/fixture/run-mcp.sh"\n'
        'args = []\n\n'
        '[mcp_servers."orrery-mail".env]\n'
        f'{identity}\n'
        '[mcp_servers.agentstack]\n'
        'command = "/fixture/run-mcp.sh"\n'
        'args = []\n\n'
        '[mcp_servers.agentstack.env]\n'
        f'{identity}'
    )


def _seed_child_identity(
    runtime: Path,
    project: Path,
    *,
    state_updates: dict | None = None,
    config_text: str | None = None,
    write_home: bool = True,
) -> tuple[Path, Path, bytes | None]:
    token_file = runtime / f"agent_token_{AGENT}"
    _write_private(token_file, OWNER_TOKEN)
    state = {
        "schema_version": 1,
        "launch_origin": "child",
        "provider": "codex",
        "agent_id": AGENT_ID,
        "agent_name": AGENT,
        "project_key": str(project),
        # Preregistration and the resume bootstrap use these two accepted
        # spellings in the live product; they are one provider family.
        "program": "codex-cli",
        "codex_mcp_profile": "orrery-only",
        "registration_token": OWNER_TOKEN,
        "retired_at": "2026-09-21T00:00:00Z",
        "resume_expires_at": "2999-09-21T00:00:00Z",
    }
    state.update(state_updates or {})
    state_file = runtime / "child-agents" / f"{AGENT}.json"
    _write_private(state_file, json.dumps(state))
    child_home = runtime / "child-agents" / f"{AGENT}.codex-home"
    before = None
    if write_home:
        child_home.mkdir(parents=True, exist_ok=True)
        config = config_text or _child_proxy_config(
            agent=AGENT,
            project=project,
            token_file=token_file,
        )
        config_path = child_home / "config.toml"
        _write_private(config_path, config)
        before = config_path.read_bytes()
    return child_home, token_file, before


def _invoke_resume_entry(monkeypatch, tmp_path, project, runtime, *, registration_project=None, start=None):
    rollout = tmp_path / "rollout-session.jsonl"
    rollout.write_text(
        json.dumps({
            "type": "session_meta",
            "payload": {
                "id": SESSION_ID,
                "cwd": str(project),
            },
        }) + "\n",
        encoding="utf-8",
    )
    install_home = tmp_path / "installed-agentstack"
    bootstrap = install_home / "bin" / "agentstack-codex-bootstrap"
    bootstrap.parent.mkdir(parents=True, exist_ok=True)
    bootstrap.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    installed_hooks = install_home / "hooks"
    installed_hooks.mkdir()
    for helper in ("child_resume.py", "child_tools.py", "screen_state.py"):
        shutil.copy2(ROOT / "hooks" / helper, installed_hooks)
    (install_home / "bin/lib").mkdir(parents=True, exist_ok=True)
    copy_client_library(install_home)
    runner = (
        install_home
        / "integrations"
        / "codex_app"
        / "plugin"
        / "scripts"
        / "run-mcp.sh"
    )
    runner.parent.mkdir(parents=True)
    runner.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    runner.chmod(0o755)
    registration = {
        "agent_id": AGENT_ID,
        "agent_name": AGENT,
        "project_key": str(registration_project or project),
        "program": "codex",
    }
    launched = []
    monkeypatch.setenv("AGENTSTACK_HOME", str(install_home))
    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(server, "_codex_transcript_path", lambda _name: str(rollout))
    monkeypatch.setattr(server, "_codex_registration", lambda _name: registration)
    monkeypatch.setattr(
        server,
        "_launch_resume_tmux",
        lambda args, **kwargs: launched.append(args) or {"ok": True, "adapter": "fixture"},
    )
    return (start or server._do_resume_codex)(AGENT), launched


def _resume_roots(flags: str) -> list[str]:
    argv = shlex.split(flags)
    assert "--add-dir" not in argv
    settings = [value for flag, value in zip(argv, argv[1:])
                if flag == "-c" and value.startswith("sandbox_workspace_write.writable_roots=")]
    assert len(settings) == 1
    return tomllib.loads(settings[0])["sandbox_workspace_write"]["writable_roots"]


def test_resume_defaults_to_never_with_network_and_project_root(policy_env):
    tmp_path, project = policy_env
    flags = server._codex_child_launch_flags()
    assert flags.startswith("--sandbox danger-full-access --ask-for-approval never")
    assert "-c sandbox_workspace_write.network_access=true" in flags
    assert str(project.resolve()) in _resume_roots(flags)
    # The old hardcoded on-request is gone.
    assert "on-request" not in flags


def test_resume_reads_shared_sandbox_without_changing_standalone(policy_env, monkeypatch):
    tmp_path, _ = policy_env
    install_home = tmp_path / "custom-install"
    install_home.mkdir()
    monkeypatch.setattr(server, "HERE", str(install_home / "dashboard"))
    (install_home / "env.sh").write_text("export AGENTSTACK_CODEX_SANDBOX=danger-full-access\n"
                                         "export AGENTSTACK_CHILD_SANDBOX=on\n")
    monkeypatch.setenv("AGENTSTACK_CODEX_CHILD_APPROVAL", "on-request")
    assert shlex.split(server._codex_child_launch_flags())[:4] == [
        "--sandbox", "workspace-write", "--ask-for-approval", "on-request"]
    for flags in (server._codex_child_launch_flags(standalone=True),
                  server._codex_child_launch_flags(child=False)):
        assert shlex.split(flags)[:4] == ["--sandbox", "danger-full-access", "--ask-for-approval", "never"]


@pytest.mark.parametrize("standalone", [True, False, None], ids=["standalone", "parented", "legacy"])
def test_resume_uses_the_recorded_codex_launch_policy(policy_env, monkeypatch, standalone):
    tmp_path, project = policy_env
    runtime = tmp_path / "runtime"
    registration_project = None
    if standalone is None:
        _seed_child_identity(runtime, project)
    else:
        launch_dir = tmp_path / "launch"
        launch_dir.mkdir()
        opts = ("--standalone",) if standalone else ()
        env, args = _codex_child(launch_dir, AGENT, *opts)
        started = _spawn(env, args)
        assert started.returncode == 0, started.stderr
        runtime = Path(env["AGENTSTACK_RUNTIME_DIR"])
        registration_project = env["PROJECT_KEY"]
        project = Path(args[-1])
        assert child_resume.mark_retired(runtime, AGENT, retention_days=30)
    result, launched = _invoke_resume_entry(
        monkeypatch, tmp_path, project, runtime, registration_project=registration_project
    )

    assert result["ok"], result
    flags = shlex.split(launched[0][-1])
    assert flags[flags.index("--sandbox") + 1] == ("workspace-write" if standalone else "danger-full-access")
    if standalone:
        assert "--ask-for-approval" not in flags
    else:
        assert flags[flags.index("--ask-for-approval") + 1] == "never"


def test_resume_honours_installer_settings_and_extra_roots(policy_env, monkeypatch):
    tmp_path, project = policy_env
    preset = tmp_path / "code"
    extra = tmp_path / "extra 'quoted' \"資料\" 🚀"
    worktree_root = tmp_path / "durable-worktrees"
    preset.mkdir()
    extra.mkdir()
    worktree_root.mkdir()
    monkeypatch.setenv("AGENTSTACK_CHILD_SANDBOX", "on")
    monkeypatch.setenv("AGENTSTACK_CODEX_CHILD_APPROVAL", "on-failure")
    monkeypatch.setenv("AGENTSTACK_CODEX_NETWORK", "off")
    monkeypatch.setenv("AGENTSTACK_SPAWN_DIRS", f"{preset}:/does/not/exist")
    monkeypatch.setenv("AGENTSTACK_CODEX_ADD_DIRS", str(extra))
    monkeypatch.setenv("AGENTSTACK_WORKTREE_ROOT", str(worktree_root))
    real_isdir = os.path.isdir
    monkeypatch.setattr(
        server.os.path,
        "isdir",
        lambda path: path == "/tmp/cc-worktrees" or real_isdir(path),
    )
    flags = server._codex_child_launch_flags()
    assert "--sandbox workspace-write" in flags
    assert "--ask-for-approval on-failure" in flags
    assert "network_access" not in flags
    dirs = server._codex_child_add_dirs()
    assert _resume_roots(flags) == dirs
    assert dirs[0] == os.path.realpath(str(project))
    assert os.path.realpath(str(preset)) in dirs
    assert os.path.realpath(str(worktree_root)) in dirs
    assert os.path.realpath("/tmp/cc-worktrees") in dirs
    assert dirs[-1] == os.path.realpath(str(extra))
    assert "/does/not/exist" not in dirs
    assert len(dirs) == len(set(dirs))


def test_codex_child_add_dirs_include_a_worktree_shared_git_dir_only(policy_env):
    tmp_path, _ = policy_env
    source = tmp_path / "source repo"
    worktree = tmp_path / "linked worktree"
    source.mkdir()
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

    linked = server._codex_child_add_dirs(cwd=str(worktree))
    assert os.path.realpath(source / ".git") in linked
    assert os.path.realpath(source) not in linked
    # An ordinary checkout keeps its existing roots; its own .git is already
    # inside the workspace and must not become a separate --add-dir.
    ordinary = server._codex_child_add_dirs(cwd=str(source))
    assert os.path.realpath(source / ".git") not in ordinary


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


def test_codex_child_add_dirs_reject_home_common_dir(policy_env, monkeypatch):
    tmp_path, _ = policy_env
    base = tmp_path / "base"
    home = base / "home"
    base.mkdir()
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    _bare_clone_and_worktree(base, home, home / "linked")

    linked = server._codex_child_add_dirs(cwd=str(home / "linked"))
    assert os.path.realpath(home) not in linked


def test_codex_child_add_dirs_reject_home_parent_common_dir(policy_env, monkeypatch):
    tmp_path, _ = policy_env
    base = tmp_path / "base"
    parent = base / "parent"
    base.mkdir()
    parent.mkdir()
    _bare_clone_and_worktree(base, parent, parent / "home" / "linked")
    home = parent / "home"
    monkeypatch.setenv("HOME", str(home))

    linked = server._codex_child_add_dirs(cwd=str(parent / "home" / "linked"))
    assert os.path.realpath(parent) not in linked


def test_codex_child_add_dirs_reject_case_insensitive_home_common_dir(
        policy_env, monkeypatch):
    tmp_path, _ = policy_env
    base = tmp_path / "base"
    home = base / "probe-home"
    other_spelling = base / "Probe-Home"
    base.mkdir()
    home.mkdir()
    _bare_clone_and_worktree(base, home, home / "linked")
    try:
        same = os.path.samefile(home, other_spelling)
    except OSError:
        same = False
    if not same:
        pytest.skip("requires a case-insensitive filesystem")
    monkeypatch.setenv("HOME", str(other_spelling))

    linked = server._codex_child_add_dirs(cwd=str(home / "linked"))
    assert os.path.realpath(home) not in linked


def test_codex_child_add_dirs_reject_symlinked_home_ancestor(policy_env, monkeypatch):
    tmp_path, _ = policy_env
    base = tmp_path / "base"
    real = base / "real-ancestor"
    base.mkdir()
    real.mkdir()
    link = base / "ancestor-link"
    link.symlink_to(real, target_is_directory=True)
    _bare_clone_and_worktree(base, real, real / "home" / "linked")
    monkeypatch.setenv("HOME", str(link / "home"))

    linked = server._codex_child_add_dirs(cwd=str(real / "home" / "linked"))
    assert os.path.realpath(real) not in linked


@pytest.mark.parametrize("hook_layout", ["current", "old-wsl", "old-linux", "missing-shell"])
def test_resume_sources_the_installed_product_bootstrap(policy_env, monkeypatch, hook_layout):
    tmp_path, project = policy_env
    rollout = tmp_path / "rollout-session.jsonl"
    session_id = SESSION_ID
    rollout.write_text(
        json.dumps({
            "type": "session_meta",
            "payload": {"id": session_id, "cwd": str(project)},
        }) + "\n",
        encoding="utf-8",
    )
    install_home = tmp_path / "installed-agentstack"
    bootstrap = install_home / "bin" / "agentstack-codex-bootstrap"
    bootstrap.parent.mkdir(parents=True)
    bootstrap.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    hooks = install_home / "hooks"
    hooks.mkdir()
    for helper in ("child_resume.py", "child_tools.py", "screen_state.py"):
        shutil.copy2(ROOT / "hooks" / helper, hooks)
    if hook_layout == "current":
        shutil.copy2(ROOT / "hooks/ego_launch_environment.sh", hooks)
    if hook_layout.startswith("old-"):
        monkeypatch.setattr(server, "_child_tools_module", lambda: SimpleNamespace(
            ego_on_wsl=lambda: hook_layout == "old-wsl",
            read_codex_record=lambda _: {"tools": {"browser_mode": "off"}},
        ))
    monkeypatch.setattr(server, "HOOKS_DIR", str(hooks))
    (install_home / "bin/lib").mkdir(parents=True, exist_ok=True)
    copy_client_library(install_home)
    runner = (
        install_home / "integrations" / "codex_app" / "plugin" / "scripts" / "run-mcp.sh"
    )
    runner.parent.mkdir(parents=True)
    runner.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    runner.chmod(0o755)
    launched = []
    runtime = tmp_path / "runtime"
    custom_home = tmp_path / "custom-codex-home"
    custom_home.mkdir()
    _write_private(custom_home / "config.toml", 'model = "gpt-5.6-terra"\n')
    child_home, _token, _old_config = _seed_child_identity(
        runtime, project, write_home=False
    )
    monkeypatch.setenv("AGENTSTACK_HOME", str(install_home))
    monkeypatch.setenv("CODEX_HOME", str(custom_home))
    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(server, "_codex_transcript_path", lambda _name: str(rollout))
    monkeypatch.setattr(
        server,
        "_codex_registration",
        lambda _name: {
            "agent_id": AGENT_ID,
            "agent_name": AGENT,
            "project_key": str(project),
            "program": "codex",
        },
    )
    monkeypatch.setattr(
        server,
        "_open_terminal_tmux",
        lambda args, **kwargs: launched.append(args) or {"ok": True, "adapter": "fixture"},
    )

    result = server._do_resume_codex("BoundCodex")

    assert result["ok"] is True
    assert len(launched) == 1
    inner = launched[0][-1]
    # Claude in Chrome defaults must not reach a Codex child (tmux server env).
    assert inner.startswith(
        "unset NO_COLOR; unset AGENTSTACK_CLAUDE_CHILD_CHROME AGENTSTACK_CLAUDE_CHILD_CHROME_DEVICE; ")
    assert f"source {shlex.quote(str(bootstrap))}" in inner
    assert "AGENTSTACK_CODEX_LAUNCH_KIND=resume" in inner
    assert f"AGENTSTACK_CODEX_RESUME_SESSION_ID={session_id}" in inner
    assert f"export CODEX_HOME={shlex.quote(str(child_home))}" in inner
    assert f"export CODEX_SHARED_CODEX_DIR={shlex.quote(str(child_home))}" in inner
    assert "AGENTSTACK_CODEX_CHILD_MCP_PROFILE=orrery-only" in inner
    assert (child_home / "config.toml").is_file()
    assert ".codex/bin/codex_agent_bootstrap.sh" not in inner

    bin_dir = tmp_path / "fixture-bin"
    bin_dir.mkdir()
    codex = bin_dir / "codex"
    codex.write_text('#!/bin/sh\ntest -z "${AGENTSTACK_EGO_SHIM_DIR+x}${WSL_INTEROP+x}" || exit 6\n'
                     'if command -v ego-browser; then exit 7; fi\nprintf "codex resumed\\n"\n')
    codex.chmod(0o700)
    (hooks / "cleanup-child-agent.sh").write_text("exit 0\n")
    shim = tmp_path / "fixture shim"
    shim.mkdir()
    (shim / "ego-browser").write_text("#!/bin/sh\nexit 7\n")
    (shim / "ego-browser").chmod(0o700)
    alias = tmp_path / "alias"
    alias.symlink_to(shim, target_is_directory=True)
    inherited = os.pathsep.join((str(shim), f"{shim}/.", f"{shim}//", str(shim), str(alias)))
    env = {"PATH": os.pathsep.join((inherited, str(bin_dir), os.defpath)), "HOME": str(tmp_path),
           "AGENTSTACK_EGO_SHIM_DIR": str(shim), "WSL_INTEROP": "/run/WSL/fixture"}
    completed = subprocess.run(["/bin/bash", "-c", inner], env=env, text=True,
                               capture_output=True, timeout=10)
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "codex resumed"


@pytest.mark.parametrize("model", ["gpt-6-sol", "gpt-6-luna", "gpt-5.6-sol"])
def test_standalone_resume_uses_current_home_without_child_lifecycle(
    policy_env, monkeypatch, model
):
    tmp_path, project = policy_env
    runtime = tmp_path / "runtime"
    rollout = tmp_path / "rollout-session.jsonl"
    session_id = SESSION_ID
    rollout.write_text(
        json.dumps(
            {
                "type": "session_meta",
                "payload": {"id": session_id, "cwd": str(project)},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    install_home = tmp_path / "installed-agentstack"
    bootstrap = install_home / "bin" / "agentstack-codex-bootstrap"
    bootstrap.parent.mkdir(parents=True)
    bootstrap.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    token = runtime / f"agent_token_{AGENT}"
    _write_private(token, OWNER_TOKEN)
    receipt = runtime / "session_index" / f"{AGENT_ID}.json"
    _write_private(
        receipt,
        json.dumps(
            {
                "schema_version": 2,
                "binding_kind": "self",
                "provider": "codex",
                "program": "codex",
                "agent_id": AGENT_ID,
                "agent_name": AGENT,
                "project_key": str(project),
                "registered_by": AGENT,
                "transcript_path": str(rollout),
                "launch_origin": "standalone",
            }
        ),
    )
    launched = []
    monkeypatch.setenv("AGENTSTACK_HOME", str(install_home))
    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(server, "SESSION_INDEX_DIR", str(runtime / "session_index"))
    monkeypatch.setattr(server, "_codex_transcript_path", lambda _name: str(rollout))
    monkeypatch.setattr(
        server,
        "_codex_registration",
        lambda _name: {
            "agent_id": AGENT_ID,
            "agent_name": AGENT,
            "project_key": str(project),
            "program": "codex",
        },
    )
    monkeypatch.setattr(
        server,
        "_open_terminal_tmux",
        lambda args, **kwargs: launched.append(args) or {"ok": True, "adapter": "fixture"},
    )

    with rollout.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"type": "turn_context", "payload": {"model": model, "effort": "high"}})+"\n")
    monkeypatch.setenv("AGENTSTACK_CODEX_MODELS", "gpt-other-new-agent-only")
    monkeypatch.setattr(server.codex_models, "normalize_model", lambda *a: pytest.fail("resume must not normalize stored model IDs"))
    original = rollout.read_bytes()
    result = server._do_resume_codex(AGENT)

    assert result["ok"] is True
    inner = launched[0][-1]
    assert "AGENTSTACK_CODEX_LAUNCH_ORIGIN=standalone" in inner
    assert "AGENTSTACK_CODEX_CHILD_MCP_PROFILE" not in inner
    assert "export CODEX_HOME=" not in inner
    assert "cleanup-child-agent.sh" not in inner
    assert "discard-generated" not in inner
    assert "--model" not in inner and "model_reasoning_effort" not in inner
    assert f"codex resume {session_id}" in inner
    assert rollout.read_bytes() == original


def test_deck_resume_exec_receives_the_fresh_launch_pair(policy_env, monkeypatch, cleanup_mail):
    tmp_path, project = policy_env
    zsh = shutil.which("zsh")
    if not zsh:
        pytest.skip("requires zsh to exercise the macOS login-shell boundary")

    session_id = SESSION_ID
    rollout = tmp_path / "rollout-session.jsonl"
    rollout.write_text(
        json.dumps(
            {
                "type": "session_meta",
                "payload": {"id": session_id, "cwd": str(project)},
            }
        )
        + "\n",
        encoding="utf-8",
    )

    install_home = tmp_path / "installed-agentstack"
    bindir = install_home / "bin"
    libdir = bindir / "lib"
    hooks = install_home / "hooks"
    libdir.mkdir(parents=True)
    copy_client_library(install_home)
    hooks.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "bin" / "agentstack-codex-bootstrap", bindir)
    shutil.copy2(ROOT / "hooks" / "prepare-codex-session-binding.py", hooks)
    for name in (
        "child_resume.py",
        "child_tools.py",
        "screen_state.py",
        "cleanup-child-agent.sh",
        "project-context.sh",
        "resolve-agent-name.sh",
    ):
        shutil.copy2(ROOT / "hooks" / name, hooks)
    proxy = (
        install_home / "integrations" / "codex_app" / "plugin" / "scripts" / "run-mcp.sh"
    )
    proxy.parent.mkdir(parents=True)
    proxy.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    proxy.chmod(0o755)
    (libdir / "agentstack-register.sh").write_text(
        "ags_mail_load_token() { :; }\n"
        "ags_mcp_call() { printf '{\"result\":{}}\\n'; }\n"
        "ags_mcp_has_error() { return 1; }\n"
        "ags_start_mail_watcher() { :; }\n"
        "ags_register_session() {\n"
        "  AGS_REGISTERED_AGENT_NAME=BoundCodex\n"
        "  AGS_REGISTERED_AGENT_ID=73\n"
        "  return 0\n"
        "}\n"
        "ags_record_managed_agent() { :; }\n",
        encoding="utf-8",
    )

    home = tmp_path / "home"
    fake_bin = home / ".local" / "bin"
    fake_bin.mkdir(parents=True)
    default_codex_home = home / ".codex"
    shared_sessions = default_codex_home / "sessions"
    shared_sessions.mkdir(parents=True)
    default_config = default_codex_home / "config.toml"
    _write_private(
        default_config,
        'profile_marker = "current-source"\n\n'
        '[mcp_servers."orrery-mail"]\n'
        'url = "http://127.0.0.1:18765/mcp"\n'
        'bearer_token_env_var = "MCP_AGENT_MAIL_TOKEN"\n\n'
        '[mcp_servers.notion]\n'
        'url = "https://mcp.notion.test/mcp"\n'
        'enabled = true\n\n'
        '[plugins."unrelated@fixture"]\n'
        'enabled = true\n',
    )
    default_config_before = default_config.read_bytes()
    zdotdir = tmp_path / "zdotdir"
    zdotdir.mkdir()
    (zdotdir / ".zshenv").write_text(
        "export AGENTSTACK_RUNTIME_DIR=/other-install/runtime\n"
        "export AGENTSTACK_PROJECT_KEY=other-project\n"
        "export AGENTSTACK_MCP_URL=http://127.0.0.1:9/mcp\n",
        encoding="utf-8",
    )
    runtime = tmp_path / "runtime"
    codex_home, _token_file, config_before = _seed_child_identity(runtime, project)
    _write_private(codex_home / "config.toml", 'stale_snapshot = true\n')
    config_before = (codex_home / "config.toml").read_bytes()
    (codex_home / "sessions").symlink_to(shared_sessions, target_is_directory=True)
    capture = tmp_path / "codex-env.txt"
    submit = tmp_path / "submit-prompt"
    release = tmp_path / "release-hook"
    hook_payload = tmp_path / "session-start.json"
    hook_payload.write_text(
        json.dumps(
            {
                "hook_event_name": "SessionStart",
                "source": "resume",
                "session_id": session_id,
                "transcript_path": str(rollout),
                "cwd": str(project),
                "model": "gpt-5.6-terra",
                "permission_mode": "dontAsk",
            }
        ),
        encoding="utf-8",
    )

    fake_tmux = fake_bin / "tmux"
    fake_tmux.write_text(
        "#!/usr/bin/env bash\n"
        "set -eu\n"
        "if [[ \"${1:-}\" == new-session ]]; then\n"
        "  shift\n"
        "  session= cwd=\n"
        "  while [[ $# -gt 0 ]]; do\n"
        "    case \"$1\" in\n"
            "      -A) shift ;;\n"
            "      -s) session=$2; shift 2 ;;\n"
            "      -c) cwd=$2; shift 2 ;;\n"
            "      -e) export \"$2\"; shift 2 ;;\n"
            "      *) break ;;\n"
        "    esac\n"
        "  done\n"
        "  export TMUX=/tmp/fake-tmux TMUX_PANE=%0 FAKE_TMUX_SESSION=$session\n"
        "  cd \"$cwd\"\n"
        "  exec \"$@\"\n"
        "fi\n"
        "case \"${1:-}\" in\n"
        "  display-message) printf '%s\\n' \"$FAKE_TMUX_SESSION\" ;;\n"
        "  set-environment) exit 0 ;;\n"
        "  has-session) exit 1 ;;\n"
        "  rename-session) exit 1 ;;\n"
        "  *) exit 1 ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    fake_codex = fake_bin / "codex"
    fake_codex.write_text(
        "#!/usr/bin/env bash\n"
        f'[[ "$AGENTSTACK_RUNTIME_DIR" == {shlex.quote(str(runtime))} ]] || exit 1\n'
        f'[[ "$AGENTSTACK_PROJECT_KEY" == {shlex.quote(str(project))} ]] || exit 1\n'
        f'[[ "$AGENTSTACK_MCP_URL" == {shlex.quote(cleanup_mail)} ]] || exit 1\n'
        "printf '%s\\t%s\\t%s\\t%s\\t%s\\t%s\\n' \"${AGENTSTACK_CODEX_LAUNCH_BINDING:-}\" "
        "\"${AGENTSTACK_CODEX_LAUNCH_ID:-}\" \"${AGENTSTACK_CODEX_LAUNCH_KIND:-}\" "
        "\"${CODEX_HOME:-}\" \"${CODEX_SHARED_CODEX_DIR:-}\" \"$*\" "
        "> \"$FAKE_CODEX_CAPTURE.tmp\" && "
        "mv -f \"$FAKE_CODEX_CAPTURE.tmp\" \"$FAKE_CODEX_CAPTURE\" || exit 1\n"
        "[[ \"${CODEX_HOME:-}\" == \"$EXPECTED_CODEX_HOME\" ]] || exit 0\n"
        "[[ \"${CODEX_SHARED_CODEX_DIR:-}\" == \"$EXPECTED_CODEX_HOME\" ]] || exit 0\n"
        "[[ \"$(cd \"$CODEX_HOME/sessions\" && pwd -P)\" == "
        "\"$EXPECTED_SHARED_SESSIONS\" ]] || exit 0\n"
        "hooked=0\n"
        "while :; do\n"
        "  if [[ \"$hooked\" == 0 && -f \"$FAKE_CODEX_SUBMIT\" ]]; then\n"
        "    \"$FAKE_HOOK_RUNNER\" < \"$FAKE_HOOK_PAYLOAD\"\n"
        "    hooked=1\n"
        "  fi\n"
        "  [[ -f \"$FAKE_CODEX_RELEASE\" ]] && break\n"
        "  /bin/sleep 0.01\n"
        "done\n",
        encoding="utf-8",
    )
    fake_tmux.chmod(0o755)
    fake_codex.chmod(0o755)

    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("ZDOTDIR", str(zdotdir))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setenv("PATH", f"{fake_bin}:/usr/bin:/bin")
    monkeypatch.setenv("AGENTSTACK_HOME", str(install_home))
    monkeypatch.setenv("AGENTSTACK_PROJECT_KEY", str(project))
    monkeypatch.setenv("AGENTSTACK_RUNTIME_DIR", str(runtime))
    monkeypatch.setenv("AGENTSTACK_MCP_URL", cleanup_mail)
    # server.py resolves service configuration at import time.  Updating only
    # os.environ here made this fixture inherit the caller's import-time mode;
    # under env -i that was the default `auto`, so cleanup correctly stopped
    # before local deletion when no legacy bearer token existed.
    monkeypatch.setattr(server, "MAIL_HTTP_BEARER_MODE", "disabled")
    monkeypatch.setenv("AGENTSTACK_HOOKS_DIR", str(hooks))
    monkeypatch.setenv("AGENTSTACK_PYTHON", sys.executable)
    monkeypatch.setenv("AGENTSTACK_LABEL_PREFIX", TEST_LABEL_PREFIX)
    monkeypatch.setenv("AGENTSTACK_CHILD_SHELL", zsh)
    monkeypatch.setenv("AGENTSTACK_CODEX_LAUNCH_BINDING", "/parent/launch.json")
    monkeypatch.setenv("AGENTSTACK_CODEX_LAUNCH_ID", "parent-launch")
    monkeypatch.setenv("FAKE_CODEX_CAPTURE", str(capture))
    monkeypatch.setenv("FAKE_CODEX_SUBMIT", str(submit))
    monkeypatch.setenv("FAKE_CODEX_RELEASE", str(release))
    monkeypatch.setenv("EXPECTED_CODEX_HOME", str(codex_home))
    monkeypatch.setenv("EXPECTED_SHARED_SESSIONS", str(shared_sessions.resolve()))
    monkeypatch.setenv(
        "FAKE_HOOK_RUNNER",
        str(ROOT / "integrations" / "codex_app" / "plugin" / "scripts" / "run-hook.sh"),
    )
    monkeypatch.setenv("FAKE_HOOK_PAYLOAD", str(hook_payload))

    db = tmp_path / "mail.sqlite3"
    with sqlite3.connect(db) as connection:
        connection.executescript(
            """
            CREATE TABLE projects (id INTEGER PRIMARY KEY, human_key TEXT);
            CREATE TABLE agents (
                id INTEGER PRIMARY KEY,
                project_id INTEGER,
                name TEXT,
                program TEXT,
                last_active_ts TEXT
            );
            """
        )
        connection.execute("INSERT INTO projects VALUES (1, ?)", (str(project),))
        connection.execute(
            "INSERT INTO agents VALUES (73, 1, 'BoundCodex', 'codex', "
            "'2026-09-16 00:00:00')"
        )
    monkeypatch.setattr(server, "DB_PATH", str(db))
    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(server, "SESSION_INDEX_DIR", str(runtime / "session_index"))
    monkeypatch.setattr(server, "CODEX_LAUNCH_DIR", str(runtime / "codex_launches"))
    monkeypatch.setattr(server, "_codex_transcript_path", lambda _name: str(rollout))

    old_prepare = subprocess.run(
        [
            sys.executable,
            str(hooks / "prepare-codex-session-binding.py"),
            "--runtime-dir",
            str(runtime),
            "--agent-id",
            "73",
            "--agent-name",
            "BoundCodex",
            "--project-key",
            str(project),
            "--program",
            "codex",
            "--launch-kind",
            "startup",
            "--history-mode",
            "enabled",
            "--launch-origin",
            "child",
            "--codex-mcp-profile",
            "orrery-only",
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    assert old_prepare.returncode == 0, old_prepare.stderr
    old_launch_path, old_launch_id = old_prepare.stdout.strip().split("\t")
    old_environment = os.environ.copy()
    old_environment.update(
        {
            "AGENTSTACK_CODEX_LAUNCH_BINDING": old_launch_path,
            "AGENTSTACK_CODEX_LAUNCH_ID": old_launch_id,
        }
    )
    old_payload = json.loads(hook_payload.read_text(encoding="utf-8"))
    old_payload["source"] = "startup"
    old_record = subprocess.run(
        [
            sys.executable,
            str(
                ROOT
                / "integrations"
                / "codex_app"
                / "plugin"
                / "scripts"
                / "record-codex-session-index.py"
            ),
        ],
        input=json.dumps(old_payload),
        env=old_environment,
        text=True,
        capture_output=True,
        check=False,
    )
    assert old_record.returncode == 0, old_record.stderr
    assert server._codex_history_binding("BoundCodex")["history_binding"] == "bound"

    processes = []

    def fake_terminal(tmux_args, **_kwargs):
        process = subprocess.Popen(
            [str(fake_tmux), *tmux_args[1:]],
            env=os.environ.copy(),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        processes.append(process)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not capture.exists():
            if process.poll() is not None:
                stdout, stderr = process.communicate()
                return {
                    "ok": False,
                    "adapter": "fixture",
                    "error": stderr or stdout,
                }
            time.sleep(0.01)
        return {
            "ok": capture.exists(),
            "adapter": "fixture",
            "error": "fake Codex did not start",
        }

    monkeypatch.setattr(server, "_open_terminal_tmux", fake_terminal)

    try:
        result = server._do_resume_codex("BoundCodex")

        assert result["ok"] is True, result
        after_grace = time.time() + server.CODEX_BINDING_GRACE_SECONDS + 1
        assert server._codex_history_binding(
            "BoundCodex", now=after_grace
        )["history_binding"] == "bound"
        (
            launch_path,
            launch_id,
            launch_kind,
            observed_codex_home,
            observed_shared_home,
            args,
        ) = capture.read_text(encoding="utf-8").rstrip("\n").split("\t", 5)
        assert launch_path == str(runtime / "codex_launches" / "73.json")
        assert launch_id and launch_id != "parent-launch"
        assert launch_kind == "resume"
        assert observed_codex_home == str(codex_home)
        assert observed_shared_home == str(codex_home)
        assert args.startswith(f"resume {session_id} -C {project}")
        assert "--add-dir" not in args
        assert "sandbox_workspace_write.writable_roots=" in args
        assert str(codex_home) in args
        launch = json.loads(Path(launch_path).read_text(encoding="utf-8"))
        assert launch["launch_id"] == launch_id
        assert launch["claimed_session_id"] is None
        assert launch["resume_session_id"] == session_id
        assert launch["fallback_launch_id"] == old_launch_id
        assert launch["launch_origin"] == "child"
        assert launch["codex_mcp_profile"] == "orrery-only"
        assert (codex_home / "config.toml").read_bytes() != config_before
        child_config = tomllib.loads(
            (codex_home / "config.toml").read_text(encoding="utf-8")
        )
        assert child_config["profile_marker"] == "current-source"
        assert child_config["mcp_servers"]["notion"]["enabled"] is False
        assert child_config["plugins"]["unrelated@fixture"]["enabled"] is False
        assert (codex_home / "sessions").resolve() == shared_sessions.resolve()
        # Real Codex 0.156 emits SessionStart(resume) only after the first
        # prompt is submitted. The fake keeps the REPL open until then.
        submit.write_text("first prompt\n", encoding="utf-8")
        release.write_text("continue\n", encoding="utf-8")
        stdout, stderr = processes[0].communicate(timeout=10)
        assert processes[0].returncode == 0, {"stdout": stdout, "stderr": stderr}
        assert server._codex_history_binding("BoundCodex")["history_binding"] == "bound"
        assert default_config.read_bytes() == default_config_before
        assert not codex_home.exists()
        retained = json.loads(
            (runtime / "child-agents" / f"{AGENT}.json").read_text(encoding="utf-8")
        )
        assert retained["retired_at"]
        assert retained["resume_expires_at"]
        assert _token_file.is_file()

        # A fresh receipt must retain child provenance, otherwise cleanup after
        # the first resume makes the same row fall back to provenance_missing.
        first_receipt = json.loads(
            (runtime / "session_index" / "73.json").read_text(encoding="utf-8")
        )
        assert first_receipt["launch_origin"] == "child"
        assert first_receipt["codex_mcp_profile"] == "orrery-only"

        default_config.write_text(
            default_config.read_text(encoding="utf-8").replace(
                'profile_marker = "current-source"',
                'profile_marker = "current-source-second"',
            ),
            encoding="utf-8",
        )
        default_config.chmod(0o600)
        capture.unlink()
        release.unlink()
        submit.unlink()
        second = server._do_resume_codex("BoundCodex")
        assert second["ok"] is True, second
        second_launch_path, second_launch_id, *_rest = capture.read_text(
            encoding="utf-8"
        ).rstrip("\n").split("\t", 5)
        assert second_launch_id != launch_id
        assert second_launch_path == launch_path
        second_config = tomllib.loads(
            (codex_home / "config.toml").read_text(encoding="utf-8")
        )
        assert second_config["profile_marker"] == "current-source-second"
        # Exit this resumed REPL without a prompt: no SessionStart receipt is
        # emitted, but the exact prior receipt remains authoritative.
        first_receipt_bytes = (
            runtime / "session_index" / "73.json"
        ).read_bytes()
        release.write_text("continue\n", encoding="utf-8")
        stdout, stderr = processes[1].communicate(timeout=10)
        assert processes[1].returncode == 0, {"stdout": stdout, "stderr": stderr}
        assert (runtime / "session_index" / "73.json").read_bytes() == first_receipt_bytes
        assert server._codex_history_binding("BoundCodex")["history_binding"] == "bound"
        assert not codex_home.exists()

        # The no-prompt exit is still one-click resumable. This third launch
        # proves fallback chaining, then submits a prompt so a fresh receipt
        # replaces the fallback normally.
        default_config.write_text(
            default_config.read_text(encoding="utf-8").replace(
                'profile_marker = "current-source-second"',
                'profile_marker = "current-source-third"',
            ),
            encoding="utf-8",
        )
        default_config.chmod(0o600)
        capture.unlink()
        release.unlink()
        third = server._do_resume_codex("BoundCodex")
        assert third["ok"] is True, third
        third_launch_path, third_launch_id, *_rest = capture.read_text(
            encoding="utf-8"
        ).rstrip("\n").split("\t", 5)
        assert third_launch_path == launch_path
        assert third_launch_id not in {launch_id, second_launch_id}
        third_config = tomllib.loads(
            (codex_home / "config.toml").read_text(encoding="utf-8")
        )
        assert third_config["profile_marker"] == "current-source-third"
        assert server._codex_history_binding("BoundCodex")["history_binding"] == "bound"
        submit.write_text("third prompt\n", encoding="utf-8")
        release.write_text("continue\n", encoding="utf-8")
        stdout, stderr = processes[2].communicate(timeout=10)
        assert processes[2].returncode == 0, {"stdout": stdout, "stderr": stderr}
        third_receipt = json.loads(
            (runtime / "session_index" / "73.json").read_text(encoding="utf-8")
        )
        assert third_receipt["launch_id"] == third_launch_id
        assert third_receipt["launch_origin"] == "child"
        assert third_receipt["codex_mcp_profile"] == "orrery-only"
        assert server._codex_history_binding("BoundCodex")["history_binding"] == "bound"
        assert not codex_home.exists()
    finally:
        # An assertion before the normal release must not leave the fake Codex
        # spinning in its first-submit wait loop.
        submit.write_text("prompt\n", encoding="utf-8")
        release.write_text("continue\n", encoding="utf-8")
        for process in processes:
            if process.poll() is None:
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)


def test_resume_child_home_rejects_orphan_without_state(policy_env, monkeypatch):
    tmp_path, project = policy_env
    runtime = tmp_path / "runtime"
    orphan = runtime / "child-agents" / f"{AGENT}.codex-home"
    orphan.mkdir(parents=True)
    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    registration = {
        "agent_id": AGENT_ID,
        "agent_name": AGENT,
        "project_key": str(project),
        "program": "codex",
    }

    with pytest.raises(server._ResumeCapabilityError) as raised:
        server._codex_resume_child_home(AGENT, registration)
    assert raised.value.code == "credential_missing"


@pytest.mark.parametrize(
    ("case", "state_updates", "config_factory", "expected"),
    [
        ("state-project", {"project_key": "/another/project"}, None,
         "state belongs to another registration"),
        ("state-id", {"agent_id": 999}, None,
         "state belongs to another registration"),
        ("state-name", {"agent_name": "OtherAgent"}, None,
         "state belongs to another registration"),
        ("state-token", {"registration_token": "older-owner-token"}, None,
         "state and credential are from different registrations"),
    ],
)
def test_resume_child_home_rejects_identity_or_proxy_mismatch(
    policy_env, monkeypatch, case, state_updates, config_factory, expected
):
    tmp_path, project = policy_env
    runtime = tmp_path / f"runtime-{case}"
    token_file = runtime / f"agent_token_{AGENT}"
    config_text = config_factory(project, token_file) if config_factory else None
    _seed_child_identity(
        runtime,
        project,
        state_updates=state_updates,
        config_text=config_text,
    )
    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    registration = {
        "agent_id": AGENT_ID,
        "agent_name": AGENT,
        "project_key": str(project),
        "program": "codex",
    }

    with pytest.raises(ValueError, match=expected):
        server._codex_resume_child_home(AGENT, registration)


@pytest.mark.parametrize(
    "case", ["state-program-list", "nonascii-token"]
)
def test_resume_entry_rejects_malformed_metadata_before_terminal(
    policy_env, monkeypatch, case
):
    tmp_path, project = policy_env
    runtime = tmp_path / f"runtime-{case}"
    state_updates = None
    config_text = None
    secret = ""
    if case == "state-program-list":
        state_updates = {"program": ["codex"]}
    else:
        secret = "所有者資格情報"
        state_updates = {"registration_token": secret}
    _seed_child_identity(
        runtime,
        project,
        state_updates=state_updates,
        config_text=config_text,
    )

    result, launched = _invoke_resume_entry(monkeypatch, tmp_path, project, runtime)

    assert result["ok"] is False
    assert result["resume_capability"] == "identity_mismatch"
    assert result["error"] == server.RESUME_CAPABILITY_MESSAGES["identity_mismatch"]
    if secret:
        assert secret not in result["error"]
    assert launched == []


def test_resume_entry_discards_old_symlinked_child_config_before_terminal(
    policy_env, monkeypatch
):
    tmp_path, project = policy_env
    runtime = tmp_path / "runtime-symlink-config"
    child_home, _token_file, _before = _seed_child_identity(runtime, project)
    config_path = child_home / "config.toml"
    outside = tmp_path / "outside-config.toml"
    outside.write_bytes(config_path.read_bytes())
    outside.chmod(0o600)
    config_path.unlink()
    config_path.symlink_to(outside)

    result, launched = _invoke_resume_entry(monkeypatch, tmp_path, project, runtime)

    assert result["ok"] is True
    assert len(launched) == 1
    assert outside.is_file()
    assert config_path.is_file()
    assert not config_path.is_symlink()


def test_resume_tmux_receives_runtime_and_retention_environment(
    policy_env, monkeypatch
):
    tmp_path, project = policy_env
    runtime = tmp_path / "runtime-resume-environment"
    _seed_child_identity(runtime, project)
    monkeypatch.setenv("AGENTSTACK_CHILD_RESUME_RETENTION_DAYS", "17")

    result, launched = _invoke_resume_entry(monkeypatch, tmp_path, project, runtime)

    assert result["ok"] is True
    assert len(launched) == 1
    assert f"AGENTSTACK_RUNTIME_DIR={runtime}" in launched[0]
    assert "AGENTSTACK_CHILD_RESUME_RETENTION_DAYS=17" in launched[0]


def test_resume_tmux_receives_agent_identity_environment(
    policy_env, monkeypatch
):
    tmp_path, project = policy_env
    runtime = tmp_path / "runtime-resume-identity"
    _seed_child_identity(runtime, project, state_updates={"parent_agent": "ParentFixture"})
    # This container's root directory is not owned by root, so the receipt
    # directory check stops before argv assembly. Isolate the identity env.
    monkeypatch.setattr(
        server, "_codex_resume_provenance",
        lambda *args, **kwargs: ({
            "agent_id": AGENT_ID, "agent_name": AGENT, "project_key": str(project),
            "provider": "codex", "program": "codex-cli",
            "launch_origin": "child", "codex_mcp_profile": "orrery-only",
        }, None),
    )

    result, launched = _invoke_resume_entry(monkeypatch, tmp_path, project, runtime)

    assert result["ok"] is True, result
    assert len(launched) == 1
    pairs = [
        launched[0][index + 1]
        for index, argument in enumerate(launched[0])
        if argument == "-e" and index + 1 < len(launched[0])
    ]
    assert f"AGENT_NAME={AGENT}" in pairs
    assert "PARENT_AGENT=ParentFixture" in pairs
    assert pairs.count(f"AGENT_NAME={AGENT}") == 1
    assert pairs.count("PARENT_AGENT=ParentFixture") == 1


def test_resume_valid_state_without_home_regenerates_private_home(
    policy_env, monkeypatch
):
    tmp_path, project = policy_env
    runtime = tmp_path / "runtime"
    _seed_child_identity(runtime, project, write_home=False)
    rollout = tmp_path / "rollout-session.jsonl"
    session_id = SESSION_ID
    rollout.write_text(
        json.dumps({
            "type": "session_meta",
            "payload": {"id": session_id, "cwd": str(project)},
        }) + "\n",
        encoding="utf-8",
    )
    install_home = tmp_path / "installed-agentstack"
    bootstrap = install_home / "bin" / "agentstack-codex-bootstrap"
    bootstrap.parent.mkdir(parents=True)
    bootstrap.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    installed_hooks = install_home / "hooks"
    installed_hooks.mkdir()
    for helper in ("child_resume.py", "child_tools.py", "screen_state.py"):
        shutil.copy2(ROOT / "hooks" / helper, installed_hooks)
    (install_home / "bin/lib").mkdir(parents=True, exist_ok=True)
    copy_client_library(install_home)
    runner = (
        install_home / "integrations" / "codex_app" / "plugin" / "scripts" / "run-mcp.sh"
    )
    runner.parent.mkdir(parents=True)
    runner.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    runner.chmod(0o755)
    launched = []
    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    registration = {
        "agent_id": AGENT_ID,
        "agent_name": AGENT,
        "project_key": str(project),
        "program": "codex",
    }
    monkeypatch.setenv("AGENTSTACK_HOME", str(install_home))
    monkeypatch.setattr(server, "_codex_transcript_path", lambda _name: str(rollout))
    monkeypatch.setattr(server, "_codex_registration", lambda _name: registration)
    monkeypatch.setattr(
        server,
        "_open_terminal_tmux",
        lambda args, **kwargs: launched.append(args) or {"ok": True, "adapter": "fixture"},
    )

    result = server._do_resume_codex(AGENT)

    assert result["ok"] is True
    assert len(launched) == 1
    child_home = runtime / "child-agents" / f"{AGENT}.codex-home"
    assert (child_home / "config.toml").is_file()
    assert f"export CODEX_HOME={shlex.quote(str(child_home))}" in launched[0][-1]
    assert f"export CODEX_SHARED_CODEX_DIR={shlex.quote(str(child_home))}" in launched[0][-1]


def test_installed_bootstrap_creates_a_fresh_resume_generation(policy_env):
    tmp_path, project = policy_env
    install_home = tmp_path / "installed-agentstack"
    bindir = install_home / "bin"
    libdir = bindir / "lib"
    hooks = install_home / "hooks"
    libdir.mkdir(parents=True)
    copy_client_library(install_home)
    hooks.mkdir(parents=True, exist_ok=True)
    bootstrap = bindir / "agentstack-codex-bootstrap"
    bootstrap.write_text(
        (ROOT / "bin" / "agentstack-codex-bootstrap").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    prepare = hooks / "prepare-codex-session-binding.py"
    prepare.write_text(
        (ROOT / "hooks" / "prepare-codex-session-binding.py").read_text(
            encoding="utf-8"
        ),
        encoding="utf-8",
    )
    for helper in ("child_resume.py", "child_tools.py", "screen_state.py"):
        shutil.copy2(ROOT / "hooks" / helper, hooks)
    (libdir / "agentstack-register.sh").write_text(
        "ags_mail_load_token() { :; }\n"
        "ags_mcp_call() { printf '{\"result\":{}}\\n'; }\n"
        "ags_mcp_has_error() { return 1; }\n"
        "ags_start_mail_watcher() { :; }\n"
        "ags_register_session() {\n"
        "  AGS_REGISTERED_AGENT_NAME=BoundCodex\n"
        "  AGS_REGISTERED_AGENT_ID=73\n"
        "  return 0\n"
        "}\n"
        "ags_record_managed_agent() { :; }\n",
        encoding="utf-8",
    )
    runtime = tmp_path / "runtime"
    _seed_child_identity(runtime, project, write_home=False)
    _seed_bound_receipt(runtime, project, tmp_path / "prior-rollout.jsonl")
    child_cli_home = tmp_path / "child-cli-home"
    child_cli_home.mkdir()
    (child_cli_home / "sessions").mkdir()
    command = (
        "AGENTSTACK_CODEX_LAUNCH_BINDING=/parent/launch.json; "
        "AGENTSTACK_CODEX_LAUNCH_ID=parent-launch; "
        f'source "{bootstrap}" "{project}" >/dev/null; '
        "status=$?; printf '%s|%s|%s|%s\n' \"$status\" "
        '"$AGENTSTACK_CODEX_LAUNCH_BINDING" "$AGENTSTACK_CODEX_LAUNCH_ID" '
        '"${CODEX_HOME:-}"'
    )
    result = subprocess.run(
        ["bash", "-c", command],
        env={
            "PATH": "/usr/bin:/bin",
            "HOME": str(tmp_path / "clean-home"),
            "CODEX_HOME": str(child_cli_home),
            "AGENTSTACK_PROJECT_KEY": str(project),
            "AGENTSTACK_RUNTIME_DIR": str(runtime),
            "AGENTSTACK_HOOKS_DIR": str(hooks),
            "AGENTSTACK_PYTHON": sys.executable,
            "AGENTSTACK_RESERVED_IDENTITY": "1",
            "AGENTSTACK_CODEX_LAUNCH_KIND": "resume",
            "AGENTSTACK_CODEX_RESUME_SESSION_ID": SESSION_ID,
            "AGENTSTACK_CODEX_CHILD_MCP_PROFILE": "orrery-only",
            "AGENT_NAME": "BoundCodex",
            "TMUX": "",
        },
        text=True,
        capture_output=True,
        check=False,
    )
    status, launch_path, launch_id, codex_home = result.stdout.strip().split("|")
    assert status == "0", result.stderr
    # The bootstrap rebuilds the per-agent home only for a standalone launch;
    # a child resume keeps the home the dashboard exported.
    assert codex_home == str(child_cli_home)
    assert not (runtime / "child-agents" / f"{AGENT}.codex-home").exists()
    assert "Could not prepare a per-agent Codex home" not in result.stderr
    assert launch_path == str(runtime / "codex_launches" / "73.json")
    assert launch_id and launch_id != "parent-launch"
    launch = json.loads(Path(launch_path).read_text(encoding="utf-8"))
    assert launch["launch_kind"] == "resume"
    assert launch["agent_id"] == 73
    assert launch["claimed_session_id"] is None
    assert launch["receipt_id"] is None
    assert launch["resume_session_id"] == SESSION_ID
    assert launch["fallback_launch_id"] == "prior-launch"
    assert launch["fallback_receipt_id"] == "prior-receipt"
    retained = json.loads(
        (runtime / "child-agents" / f"{AGENT}.json").read_text(encoding="utf-8")
    )
    assert retained["resume_in_progress_at"].endswith("Z")


@pytest.mark.parametrize(
    ("invalid_config", "registered_token", "trace_enabled"),
    [
        pytest.param(False, OWNER_TOKEN, True, id="bound-proxy"),
        pytest.param(True, OWNER_TOKEN, True, id="invalid-config"),
        pytest.param(False, "", True, id="missing-registered-token"),
        pytest.param(False, "other-synthetic-owner-token", True, id="mismatched-token"),
        pytest.param(False, OWNER_TOKEN, False, id="xtrace-disabled"),
    ],
)
def test_top_level_bootstrap_keeps_credentials_out_of_xtrace_and_config(
    policy_env, invalid_config, registered_token, trace_enabled
):
    tmp_path, project = policy_env
    install_home = tmp_path / "installed-agentstack"
    bindir = install_home / "bin"
    libdir = bindir / "lib"
    hooks = install_home / "hooks"
    libdir.mkdir(parents=True)
    copy_client_library(install_home)
    hooks.mkdir(parents=True, exist_ok=True)
    bootstrap = bindir / "agentstack-codex-bootstrap"
    shutil.copy2(ROOT / "bin" / "agentstack-codex-bootstrap", bootstrap)
    shutil.copy2(ROOT / "hooks" / "prepare-codex-session-binding.py", hooks)
    for helper in ("child_resume.py", "child_tools.py", "screen_state.py"):
        shutil.copy2(ROOT / "hooks" / helper, hooks)
    runner_path = Path("integrations/codex_app/plugin/scripts/run-mcp.sh")
    runner = install_home / runner_path
    runner.parent.mkdir(parents=True)
    shutil.copy2(ROOT / runner_path, runner)
    (libdir / "agentstack-register.sh").write_text(
        f". {shlex.quote(str(ROOT / 'bin/lib/agentstack-register.sh'))}\n"
        "ags_start_mail_watcher() { :; }\n"
        "ags_pick_adjective_scientist_name() { printf 'CandidateCodex\\n'; }\n"
        "ags_register_session() {\n"
        "  AGS_REGISTERED_AGENT_NAME=TopLevelCodex\n"
        "  AGS_REGISTERED_AGENT_ID=73\n"
        '  AGS_REGISTERED_REGISTRATION_TOKEN="$TEST_REGISTERED_TOKEN"\n'
        '  export CHILD_REGISTRATION_TOKEN="$TEST_REGISTERED_TOKEN"\n'
        '  ags_store_registration_token "$AGS_REGISTERED_AGENT_NAME" "$TEST_SAVED_TOKEN"\n'
        "}\n"
        "ags_record_managed_agent() { :; }\n",
        encoding="utf-8",
    )
    bearer_token = "synthetic-mail-bearer-token"
    mail_env = tmp_path / "mail.env"
    _write_private(mail_env, f"HTTP_BEARER_TOKEN={bearer_token}\n")
    mail_calls = tmp_path / "mail-calls"
    fake_curl = tmp_path / "bin" / "curl"
    fake_curl.parent.mkdir()
    fake_curl.write_text(
        """#!/usr/bin/env python3
import json
import os
import sys

assert "Authorization: Bearer " + os.environ["TEST_BEARER_TOKEN"] in sys.argv
tool = json.load(sys.stdin)["params"]["name"]
with open(os.environ["TEST_MAIL_CALLS"], "a", encoding="utf-8") as calls:
    calls.write(tool + "\\n")
if tool == os.environ.get("TEST_FAIL_CALL"):
    raise SystemExit(22)
print(json.dumps({"result": {}}))
""",
        encoding="utf-8",
    )
    fake_curl.chmod(0o755)
    runtime = tmp_path / "runtime"
    source_home = tmp_path / "custom codex home"
    config = 'model = [' if invalid_config else (
        'model = "gpt-5.6-terra"\n'
        '[plugins."agentstack-codex-app@test"]\n'
        'enabled = true\n'
        '[mcp_servers.chrome-devtools]\n'
        'command = "chrome-devtools-mcp"\n'
        'enabled = true\n'
    )
    _write_private(source_home / "config.toml", config)
    _write_private(source_home / "auth.json", "{}")
    (source_home / "sessions").mkdir()
    (source_home / "rules").mkdir()
    trace_file = tmp_path / "bootstrap.trace"
    command = r'''
exec 3>"$3"
BASH_XTRACEFD=3
source "$1" "$2"
status=$?
case $- in
    *x*) echo xtrace=on ;;
    *) echo xtrace=off ;;
esac
if [[ "$status" != 0 ]]; then exit "$status"; fi
exec bash -c '
    printf "%s\n" "$AGENT_NAME" "$AGENTSTACK_CODEX_LAUNCH_BINDING" \
        "$AGENTSTACK_CODEX_LAUNCH_ID" "$CODEX_HOME" "${AGENTSTACK_RESERVED_IDENTITY:-}"
'
'''
    argv = [
        "bash", *(["-x"] if trace_enabled else []), "-c", command,
        "bootstrap-test", str(bootstrap), str(project), str(trace_file),
    ]
    env = {
        "PATH": f"{fake_curl.parent}:/usr/bin:/bin",
        "HOME": str(tmp_path / "clean-home"),
        "CODEX_HOME": str(source_home),
        "AGENTSTACK_MAIL_ENV": str(mail_env),
        "AGENTSTACK_MCP_URL": "http://127.0.0.1:1/mcp",
        "AGENTSTACK_PROJECT_KEY": str(project),
        "AGENTSTACK_RUNTIME_DIR": str(runtime),
        "AGENTSTACK_HOOKS_DIR": str(hooks),
        "AGENTSTACK_PYTHON": sys.executable,
        "TEST_REGISTERED_TOKEN": registered_token,
        "TEST_SAVED_TOKEN": OWNER_TOKEN,
        "TEST_BEARER_TOKEN": bearer_token,
        "TEST_MAIL_CALLS": str(mail_calls),
    }
    tokens = {bearer_token, OWNER_TOKEN, registered_token} - {""}

    def run_bootstrap(environment):
        result = subprocess.run(argv, env=environment, text=True, capture_output=True, check=False)
        trace = trace_file.read_text(encoding="utf-8")
        for token in tokens:
            assert token not in result.stdout
            assert token not in result.stderr
            assert token not in trace
        if trace_enabled:
            assert "xtrace=on" in result.stdout.splitlines()
            # Bash 3.2 still traces to stderr because it predates BASH_XTRACEFD.
            assert "source " in trace or "source " in result.stderr
        else:
            assert "xtrace=off" in result.stdout.splitlines()
            assert trace == ""
        return result

    result = run_bootstrap(env)
    assert result.returncode == 0, result.stderr
    assert mail_calls.read_text(encoding="utf-8").splitlines() == ["health_check"]
    name, launch_path, launch_id, codex_home, reserved = result.stdout.splitlines()[-5:]
    assert name == "TopLevelCodex"
    assert launch_id
    launch = json.loads(Path(launch_path).read_text(encoding="utf-8"))
    assert launch["launch_kind"] == "startup"
    assert launch["launch_origin"] == "standalone"
    assert "codex_mcp_profile" not in launch
    generated_home = runtime / "child-agents" / f"{name}.codex-home"
    warning = "Could not prepare a per-agent Codex home with bound ORRERY Mail"
    if invalid_config or registered_token != OWNER_TOKEN:
        assert warning in result.stderr
        assert codex_home == str(source_home)
        assert reserved == ""
        assert not generated_home.exists()
    else:
        assert warning not in result.stderr
        assert codex_home == str(generated_home)
        assert reserved == "1"
        assert (generated_home / "sessions").readlink() == source_home / "sessions"
        assert (generated_home / "archived_sessions").readlink() == (
            source_home / "archived_sessions"
        )
        assert (source_home / "archived_sessions").is_dir()
        assert (generated_home / "auth.json").readlink() == source_home / "auth.json"
        assert (generated_home / "rules").readlink() == source_home / "rules"
        config_text = (generated_home / "config.toml").read_text(encoding="utf-8")
        for token in tokens:
            assert token not in config_text
        generated_config = tomllib.loads(config_text)
        assert generated_config["mcp_servers"]["chrome-devtools"]["enabled"] is True
        plugin = generated_config["plugins"]["agentstack-codex-app@test"]
        assert plugin["enabled"] is True
        assert plugin["mcp_servers"]["agentstack"]["enabled"] is False
        for alias in ("orrery-mail", "agentstack"):
            proxy = generated_config["mcp_servers"][alias]
            assert Path(proxy["command"]).resolve() == runner
            assert proxy["env"]["AGENTSTACK_PROXY_AGENT_NAME"] == name
            assert proxy["env"]["AGENTSTACK_PROJECT_KEY"] == str(project)
            assert proxy["env"]["AGENTSTACK_MAIL_ENV"] == str(mail_env)
            assert "AGENTSTACK_PROXY_PARENT_AGENT" not in proxy["env"]
            token_file = Path(proxy["env"]["AGENTSTACK_PROXY_TOKEN_FILE"])
            assert token_file == runtime / f"agent_token_{name}"
            assert token_file.read_text() == OWNER_TOKEN
    assert (source_home / "config.toml").read_text() == config

    _seed_bound_receipt(
        runtime,
        project,
        tmp_path / "top-level-rollout.jsonl",
        agent_name="TopLevelCodex",
        launch_origin="standalone",
        launch_id=launch_id,
    )

    resume_codex_home = tmp_path / "dashboard default codex home"
    (resume_codex_home / "sessions").mkdir(parents=True)
    if not invalid_config and registered_token == OWNER_TOKEN:
        # Simulate a home built before archived_sessions was linked: Codex
        # wrote the archive into the generated home, not the shared home.
        archived = generated_home / "archived_sessions"
        if archived.is_symlink():
            archived.unlink()
        elif archived.exists():
            shutil.rmtree(archived)
        shared_archive = source_home / "archived_sessions"
        if shared_archive.is_dir() and not shared_archive.is_symlink():
            shared_archive.rmdir()
        archived.mkdir()
        (archived / "rollout-archived-a.jsonl").write_text(
            '{"type": "session_meta"}\n', encoding="utf-8"
        )

    resume_env = {
        **env,
        "AGENTSTACK_RESERVED_IDENTITY": "1",
        "AGENTSTACK_CODEX_LAUNCH_KIND": "resume",
        "AGENTSTACK_CODEX_RESUME_SESSION_ID": SESSION_ID,
        "AGENTSTACK_CODEX_LAUNCH_ORIGIN": "standalone",
        "AGENT_NAME": "TopLevelCodex",
    }
    if not invalid_config and registered_token == OWNER_TOKEN:
        # The dashboard's new shell does not carry the startup CODEX_HOME.
        resume_env["CODEX_HOME"] = str(resume_codex_home)
    resumed = run_bootstrap(resume_env)
    assert resumed.returncode == 0, resumed.stderr
    assert mail_calls.read_text(encoding="utf-8").splitlines() == [
        "health_check", "health_check", "unretire_agent",
    ]
    _, resumed_path, resumed_id, resumed_home, _ = resumed.stdout.splitlines()[-5:]
    assert resumed_path == launch_path
    assert resumed_id and resumed_id != launch_id
    resume_launch = json.loads(Path(resumed_path).read_text(encoding="utf-8"))
    assert resume_launch["launch_kind"] == "resume"
    assert resume_launch["resume_session_id"] == SESSION_ID
    assert resume_launch["fallback_launch_id"] == launch_id
    assert resume_launch["launch_origin"] == "standalone"
    assert "codex_mcp_profile" not in resume_launch
    assert not (runtime / "child-agents" / "TopLevelCodex.json").exists()
    if invalid_config or registered_token != OWNER_TOKEN:
        assert warning in resumed.stderr
        assert resumed_home == str(source_home)
    else:
        assert warning not in resumed.stderr
        assert resumed_home == codex_home
        assert resumed_home == str(generated_home)
        # The resumed CLI reaches the conversation through the same shared
        # sessions directory that the startup launch used, even though this
        # shell's CODEX_HOME is the dashboard default.
        assert (generated_home / "sessions").readlink() == source_home / "sessions"
        assert os.path.realpath(generated_home / "sessions") == os.path.realpath(
            source_home / "sessions"
        )
        # The archive written into the old generated home survives the rebuild.
        shared_archive = source_home / "archived_sessions"
        assert (shared_archive / "rollout-archived-a.jsonl").is_file()
        assert (generated_home / "archived_sessions").readlink() == shared_archive
        assert (
            generated_home / "archived_sessions" / "rollout-archived-a.jsonl"
        ).is_file()
        resumed_config = (generated_home / "config.toml").read_text(encoding="utf-8")
        for token in tokens:
            assert token not in resumed_config

    if not invalid_config and registered_token == OWNER_TOKEN:
        for failing_tool, warning_text in (
            ("health_check", "ORRERY Mail unreachable"),
            ("unretire_agent", "resumed Codex identity could not be unretired"),
        ):
            failed = run_bootstrap({**resume_env, "TEST_FAIL_CALL": failing_tool})
            assert failed.returncode == 1
            assert warning_text in failed.stderr


@pytest.mark.skipif(shutil.which("tmux") is None, reason="requires tmux")
def test_resume_bootstrap_writes_the_launch_identity_to_the_tmux_session(policy_env, monkeypatch, tmux_socket):
    tmp_path, project = policy_env
    install_home = tmp_path / "installed-agentstack"
    bindir = install_home / "bin"
    libdir = bindir / "lib"
    hooks = install_home / "hooks"
    libdir.mkdir(parents=True)
    copy_client_library(install_home)
    hooks.mkdir(parents=True, exist_ok=True)
    bootstrap = bindir / "agentstack-codex-bootstrap"
    bootstrap.write_text(
        (ROOT / "bin" / "agentstack-codex-bootstrap").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (hooks / "prepare-codex-session-binding.py").write_text(
        (ROOT / "hooks" / "prepare-codex-session-binding.py").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    for helper in ("child_resume.py", "child_tools.py", "screen_state.py"):
        shutil.copy2(ROOT / "hooks" / helper, hooks)
    (libdir / "agentstack-register.sh").write_text(
        "ags_mail_load_token() { :; }\n"
        "ags_mcp_call() { printf '{\"result\":{}}\\n'; }\n"
        "ags_mcp_has_error() { return 1; }\n"
        "ags_start_mail_watcher() { :; }\n"
        "ags_register_session() {\n"
        "  AGS_REGISTERED_AGENT_NAME=BoundCodex\n"
        "  AGS_REGISTERED_AGENT_ID=73\n"
        "  return 0\n"
        "}\n"
        "ags_record_managed_agent() { :; }\n",
        encoding="utf-8",
    )
    runner = install_home / "integrations" / "codex_app" / "plugin" / "scripts" / "run-mcp.sh"
    runner.parent.mkdir(parents=True)
    runner.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    runner.chmod(0o755)
    runtime = tmp_path / "runtime"
    _seed_child_identity(runtime, project, write_home=False)
    _seed_bound_receipt(runtime, project, tmp_path / "prior-rollout.jsonl")
    socket = tmux_socket
    status = tmp_path / "bootstrap.status"
    errors = tmp_path / "bootstrap.err"
    command = (
        f"source {shlex.quote(str(bootstrap))} {shlex.quote(str(project))} "
        f">/dev/null 2>{shlex.quote(str(errors))}; "
        f"printf '%s' \"$?\" > {shlex.quote(str(status))}.tmp && "
        f"/bin/mv {shlex.quote(str(status))}.tmp {shlex.quote(str(status))}; sleep 30"
    )
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path / "clean-home"),
        "AGENTSTACK_PROJECT_KEY": str(project),
        "AGENTSTACK_RUNTIME_DIR": str(runtime),
        "AGENTSTACK_HOOKS_DIR": str(hooks),
        "AGENTSTACK_PYTHON": sys.executable,
        "AGENTSTACK_RESERVED_IDENTITY": "1",
        "AGENTSTACK_CODEX_LAUNCH_KIND": "resume",
        "AGENTSTACK_CODEX_RESUME_SESSION_ID": SESSION_ID,
        "AGENTSTACK_CODEX_CHILD_MCP_PROFILE": "orrery-only",
        "AGENT_NAME": AGENT,
    }
    subprocess.run(
        ["tmux", "-S", str(socket), "-f", "/dev/null", "new-session",
         "-d", "-s", AGENT, "-c", str(project),
         "-e", "AGENTSTACK_CODEX_LAUNCH_ID=stale-launch",
         "-e", "AGENTSTACK_CODEX_LAUNCH_BINDING=/parent/stale.json",
         "/bin/bash", "-c", command],
        env=env, check=True, capture_output=True, text=True, timeout=5,
    )
    try:
        deadline = time.monotonic() + 5
        while not status.exists() and time.monotonic() < deadline:
            time.sleep(.02)
        assert status.exists(), errors.read_text() if errors.exists() else "bootstrap did not finish"
        assert status.read_text() == "0", errors.read_text()
        observed = {}
        for key in ("AGENTSTACK_CODEX_LAUNCH_ID", "AGENTSTACK_CODEX_LAUNCH_BINDING"):
            result = subprocess.run(
                ["tmux", "-S", str(socket), "show-environment", "-t", AGENT, key],
                env=env, capture_output=True, text=True, timeout=5,
            )
            assert result.returncode == 0, result.stderr
            observed[key] = result.stdout.strip().removeprefix(key + "=")
        launch_path = runtime / "codex_launches" / "73.json"
        launch = json.loads(launch_path.read_text(encoding="utf-8"))
        assert observed["AGENTSTACK_CODEX_LAUNCH_ID"] == launch["launch_id"]
        assert observed["AGENTSTACK_CODEX_LAUNCH_BINDING"] == str(launch_path)

        monkeypatch.setattr(server, "CODEX_LAUNCH_DIR", str(runtime / "codex_launches"))
        monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
        registration = {
            "agent_id": launch["agent_id"], "agent_name": AGENT,
            "project_key": str(project), "program": launch["program"],
        }
        session = {
            "codex_launch_id": launch["launch_id"],
            "_display_environment": {
                key: f"{key}={value}" for key, value in observed.items()
            },
        }
        assert server._codex_pane_launch_matches(AGENT, session, registration)
    finally:
        subprocess.run(["tmux", "-S", str(socket), "kill-server"],
                       env=env, capture_output=True, timeout=5)


@pytest.mark.skipif(shutil.which("tmux") is None, reason="requires tmux")
@pytest.mark.parametrize(("kind", "expected_status"), [
    ("startup", "0"), ("resume", "1"),
])
@pytest.mark.parametrize("failure", ["setter_fails", "pane_elsewhere", "pane_unset"])
def test_bootstrap_launch_identity_failure_is_fatal_only_for_resume(
    policy_env, tmp_path, kind, expected_status, failure, tmux_socket
):
    _, project = policy_env
    install_home = tmp_path / "failing-installed-agentstack"
    bindir = install_home / "bin"
    libdir = bindir / "lib"
    hooks = install_home / "hooks"
    libdir.mkdir(parents=True)
    copy_client_library(install_home)
    hooks.mkdir(parents=True, exist_ok=True)
    bootstrap = bindir / "agentstack-codex-bootstrap"
    bootstrap.write_text(
        (ROOT / "bin" / "agentstack-codex-bootstrap").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (hooks / "prepare-codex-session-binding.py").write_text(
        (ROOT / "hooks" / "prepare-codex-session-binding.py").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    for helper in ("child_resume.py", "child_tools.py", "screen_state.py"):
        shutil.copy2(ROOT / "hooks" / helper, hooks)
    (libdir / "agentstack-register.sh").write_text(
        "ags_mail_load_token() { :; }\n"
        "ags_mcp_call() { printf '{\"result\":{}}\\n'; }\n"
        "ags_mcp_has_error() { return 1; }\n"
        "ags_start_mail_watcher() { :; }\n"
        "ags_register_session() {\n"
        "  AGS_REGISTERED_AGENT_NAME=BoundCodex\n"
        "  AGS_REGISTERED_AGENT_ID=73\n"
        "  return 0\n"
        "}\n"
        "ags_record_managed_agent() { :; }\n"
        "ags_registration_token_file() { printf '%s\\n' \"$1\"; }\n",
        encoding="utf-8",
    )
    runner = install_home / "integrations" / "codex_app" / "plugin" / "scripts" / "run-mcp.sh"
    runner.parent.mkdir(parents=True)
    runner.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    runner.chmod(0o755)
    runtime = tmp_path / "failing-runtime"
    _seed_child_identity(runtime, project, write_home=False)
    _seed_bound_receipt(runtime, project, tmp_path / "failing-prior-rollout.jsonl")
    real_tmux = shutil.which("tmux")
    fakebin = tmp_path / "failing-tmux-bin"
    fakebin.mkdir()
    (fakebin / "tmux").write_text(
        "#!/bin/sh\n"
        + ("if [ \"$1\" = set-environment ]; then exit 1; fi\n" if failure == "setter_fails" else "")
        + f"exec {shlex.quote(real_tmux)} \"$@\"\n",
        encoding="utf-8",
    )
    (fakebin / "tmux").chmod(0o755)
    socket = tmux_socket
    status = tmp_path / f"failing-{kind}.status"
    errors = tmp_path / f"failing-{kind}.err"
    # pane_elsewhere: the pane id names another session of the same server.
    # pane_unset: inside tmux, but the pane id is missing.
    prelude = {
        "setter_fails": "",
        "pane_elsewhere": "TMUX_PANE=$(tmux list-panes -t =Other -F '#{pane_id}'); export TMUX_PANE; ",
        "pane_unset": "unset TMUX_PANE; ",
    }[failure]
    command = (
        prelude
        + f"source {shlex.quote(str(bootstrap))} {shlex.quote(str(project))} "
        f">/dev/null 2>{shlex.quote(str(errors))}; "
        f"printf '%s' \"$?\" > {shlex.quote(str(status))}.tmp && "
        f"/bin/mv {shlex.quote(str(status))}.tmp {shlex.quote(str(status))}; sleep 20"
    )
    env = {
        "PATH": f"{fakebin}:/usr/bin:/bin",
        "HOME": str(tmp_path / f"clean-home-{kind}"),
        "AGENTSTACK_PROJECT_KEY": str(project),
        "AGENTSTACK_RUNTIME_DIR": str(runtime),
        "AGENTSTACK_HOOKS_DIR": str(hooks),
        "AGENTSTACK_PYTHON": sys.executable,
        "AGENTSTACK_RESERVED_IDENTITY": "1",
        "AGENTSTACK_CODEX_LAUNCH_KIND": kind,
        "AGENT_NAME": AGENT,
    }
    if kind == "resume":
        env["AGENTSTACK_CODEX_RESUME_SESSION_ID"] = SESSION_ID
        env["AGENTSTACK_CODEX_CHILD_MCP_PROFILE"] = "orrery-only"
    subprocess.run(
        [real_tmux, "-S", str(socket), "-f", "/dev/null", "new-session",
         "-d", "-s", "Other", "-c", str(project), "/bin/bash", "-c", "sleep 30"],
        env=env, check=True, capture_output=True, text=True, timeout=5,
    )
    subprocess.run(
        [real_tmux, "-S", str(socket), "-f", "/dev/null", "new-session",
         "-d", "-s", AGENT, "-c", str(project), "/bin/bash", "-c", command],
        env=env, check=True, capture_output=True, text=True, timeout=5,
    )
    try:
        deadline = time.monotonic() + 5
        while not status.exists() and time.monotonic() < deadline:
            time.sleep(.02)
        assert status.exists(), errors.read_text() if errors.exists() else "bootstrap did not finish"
        assert status.read_text() == expected_status, errors.read_text()
        if kind == "resume":
            assert "refusing to resume" in errors.read_text()
        else:
            assert "continuing without it" in errors.read_text()
        other_env = subprocess.run(
            [real_tmux, "-S", str(socket), "show-environment", "-t", "=Other"],
            env=env, capture_output=True, text=True, timeout=5,
        ).stdout
        assert "AGENTSTACK_CODEX_LAUNCH_ID" not in other_env
    finally:
        subprocess.run([real_tmux, "-S", str(socket), "kill-server"],
                       env=env, capture_output=True, timeout=5)


def test_archived_sessions_stop_when_a_shared_name_exists(tmp_path):
    source = tmp_path / "shared-codex-home"
    home = tmp_path / "runtime" / "child-agents" / "ArchiveCodex.codex-home"
    old_archive = home / "archived_sessions"
    shared_archive = source / "archived_sessions"
    old_archive.mkdir(parents=True)
    shared_archive.mkdir(parents=True)
    old_file = old_archive / "rollout-a.jsonl"
    shared_file = shared_archive / "rollout-a.jsonl"
    old_file.write_text("old\n", encoding="utf-8")
    shared_file.write_text("shared\n", encoding="utf-8")

    with pytest.raises(ValueError, match=r"rollout-a\.jsonl.*File exists"):
        child_resume._adopt_archived_sessions(home, source)

    assert old_file.read_text(encoding="utf-8") == "old\n"
    assert shared_file.read_text(encoding="utf-8") == "shared\n"


def test_archived_sessions_stop_when_shared_points_into_the_rebuilt_home(tmp_path):
    source = tmp_path / "shared-codex-home"
    source.mkdir()
    home = tmp_path / "runtime" / "child-agents" / "ArchiveCodex.codex-home"
    archived = home / "archived_sessions"
    archived.mkdir(parents=True)
    (archived / "rollout-a.jsonl").write_text("a\n", encoding="utf-8")
    (source / "archived_sessions").symlink_to(archived, target_is_directory=True)

    with pytest.raises(ValueError, match="resolves inside"):
        child_resume._adopt_archived_sessions(home, source)

    assert (archived / "rollout-a.jsonl").read_text(encoding="utf-8") == "a\n"


def test_build_home_succeeds_without_archive_link_when_shared_home_is_read_only(
    tmp_path, monkeypatch, capsys
):
    runtime = tmp_path / "runtime"
    source = tmp_path / "shared-codex-home"
    source.mkdir()
    (source / "config.toml").write_text("", encoding="utf-8")
    (source / "sessions").mkdir()
    (source / "history.jsonl").write_text("", encoding="utf-8")
    (source / "session_index.jsonl").write_text("", encoding="utf-8")
    token = runtime / "agent_token_ArchiveCodex"
    _write_private(token, "archive-owner-token")
    runner = tmp_path / "run-mcp.sh"
    runner.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    runner.chmod(0o755)
    monkeypatch.setenv("AGS_REGISTERED_REGISTRATION_TOKEN", "archive-owner-token")
    archive_path = source / "archived_sessions"
    real_mkdir = Path.mkdir

    def deny_shared_archive(path, *args, **kwargs):
        if path == archive_path:
            raise PermissionError(13, "Permission denied", str(path))
        return real_mkdir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", deny_shared_archive)
    home = child_resume.build_home(
        home=runtime / "child-agents" / "ArchiveCodex.codex-home",
        source=source,
        runner=runner,
        child="ArchiveCodex",
        project_key="/p",
        token_file=token,
        mcp_url="http://127.0.0.1:9/mcp",
        mail_env="",
        runtime_dir=runtime,
        bearer_mode="disabled",
        python_bin="",
        mcp_profile="inherit",
        standalone=True,
    )
    assert home.is_dir()
    assert not (home / "archived_sessions").exists()
    assert "could not create the shared Codex archive" in capsys.readouterr().err


@pytest.mark.parametrize(
    "failure_mode", ["session_missing", "project_unset", "health_unreachable"]
)
def test_reserved_resume_stops_before_exec_when_binding_preconditions_fail(
    policy_env, failure_mode
):
    tmp_path, project = policy_env
    install_home = tmp_path / "installed-agentstack"
    bindir = install_home / "bin"
    libdir = bindir / "lib"
    libdir.mkdir(parents=True)
    copy_client_library(install_home)
    bootstrap = bindir / "agentstack-codex-bootstrap"
    bootstrap.write_text(
        (ROOT / "bin" / "agentstack-codex-bootstrap").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    health_status = 1 if failure_mode == "health_unreachable" else 0
    (libdir / "agentstack-register.sh").write_text(
        "ags_mail_load_token() { :; }\n"
        f"ags_mcp_call() {{ return {health_status}; }}\n"
        "ags_start_mail_watcher() { :; }\n"
        "ags_record_managed_agent() { :; }\n",
        encoding="utf-8",
    )
    runtime = tmp_path / "runtime"
    command = (
        f'source "{bootstrap}" "{project}" >/dev/null '
        "&& printf REACHED_CODEX_EXEC_BRANCH"
    )
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(tmp_path / "clean-home"),
        "AGENTSTACK_PROJECT_KEY": (
            "" if failure_mode == "project_unset" else str(project)
        ),
        "AGENTSTACK_RUNTIME_DIR": str(runtime),
        "AGENTSTACK_RESERVED_IDENTITY": "1",
        "AGENTSTACK_CODEX_LAUNCH_KIND": "resume",
        "AGENTSTACK_CODEX_RESUME_SESSION_ID": (
            "" if failure_mode == "session_missing" else SESSION_ID
        ),
        "AGENTSTACK_CODEX_CHILD_MCP_PROFILE": "inherit",
        "AGENT_NAME": "BoundCodex",
        "TMUX": "",
    }

    result = subprocess.run(
        ["bash", "-c", command],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode != 0
    assert "REACHED_CODEX_EXEC_BRANCH" not in result.stdout
    assert not (runtime / "codex_launches").exists()
    if failure_mode == "session_missing":
        assert "no valid target session id" in result.stderr


@pytest.mark.parametrize("origin", ["child", "standalone"])
@pytest.mark.parametrize("scenario", ["custom_over_path", "stale_fallback_to_path", "nvm_adjacent_node", "unset_uses_path"])
def test_codex_resume_selects_the_same_binary_and_node_path_as_launch(
    policy_env, monkeypatch, origin, scenario
):
    tmp_path, project = policy_env
    install_home = tmp_path / "install"
    bootstrap = install_home / "bin" / "agentstack-codex-bootstrap"
    bootstrap.parent.mkdir(parents=True)
    bootstrap.write_text("# stub bootstrap\nreturn 0\n", encoding="utf-8")
    cleanup = install_home / "hooks" / "cleanup-child-agent.sh"
    cleanup.parent.mkdir(parents=True)
    cleanup.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    cleanup.chmod(0o755)
    runtime = tmp_path / "runtime"
    child_home = runtime / "child-home"
    child_home.mkdir(parents=True)
    rollout = tmp_path / "rollout.jsonl"
    _seed_bound_receipt(runtime, project, rollout, launch_origin=origin)

    path_bin = tmp_path / "path-bin"
    path_bin.mkdir()
    path_codex = path_bin / "codex"
    path_codex.write_text("#!/bin/sh\necho PATH_CODEX\n", encoding="utf-8")
    path_codex.chmod(0o755)

    custom_dir = tmp_path / "custom dir"
    custom_dir.mkdir()
    custom_codex = custom_dir / "codex"
    custom_codex.write_text("#!/bin/sh\necho CUSTOM_CODEX\n", encoding="utf-8")
    custom_codex.chmod(0o755)

    nvm_dir = tmp_path / ".nvm" / "versions" / "node" / "v24.0.0" / "bin"
    nvm_dir.mkdir(parents=True)
    nvm_node = nvm_dir / "node"
    nvm_node.write_text("#!/bin/sh\necho NVM_CODEX\n", encoding="utf-8")
    nvm_node.chmod(0o755)
    nvm_codex = nvm_dir / "codex"
    nvm_codex.write_text("#!/usr/bin/env node\n", encoding="utf-8")
    nvm_codex.chmod(0o755)

    minimal_path = f"{path_bin}:/usr/bin:/bin"
    if scenario == "custom_over_path":
        monkeypatch.setenv("AGENTSTACK_CODEX_BIN", str(custom_codex))
        monkeypatch.setenv("PATH", minimal_path)
        expected_out = "CUSTOM_CODEX"
        expected_bin = str(custom_codex)
    elif scenario == "stale_fallback_to_path":
        monkeypatch.setenv("AGENTSTACK_CODEX_BIN", str(tmp_path / "missing" / "codex"))
        monkeypatch.setenv("PATH", minimal_path)
        expected_out = "PATH_CODEX"
        expected_bin = str(path_codex)
    elif scenario == "unset_uses_path":
        monkeypatch.delenv("AGENTSTACK_CODEX_BIN", raising=False)
        monkeypatch.setenv("PATH", minimal_path)
        expected_out = "PATH_CODEX"
        expected_bin = ""
    else:
        monkeypatch.setenv("AGENTSTACK_CODEX_BIN", str(nvm_codex))
        monkeypatch.setenv("PATH", "/usr/bin:/bin")
        expected_out = "NVM_CODEX"
        expected_bin = str(nvm_codex)

    monkeypatch.setenv("AGENTSTACK_HOME", str(install_home))
    monkeypatch.setenv("AGENTSTACK_HOOKS_DIR", str(ROOT / "hooks"))
    monkeypatch.setenv("AGENTSTACK_CHILD_SHELL", "/bin/bash")
    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(server, "SESSION_INDEX_DIR", str(runtime / "session_index"))
    monkeypatch.setattr(server, "_codex_transcript_path", lambda _name: str(rollout))
    monkeypatch.setattr(
        server,
        "_codex_registration",
        lambda _name: {
            "agent_id": AGENT_ID,
            "agent_name": AGENT,
            "project_key": str(project),
            "program": "codex",
        },
    )
    monkeypatch.setattr(
        server,
        "_codex_resume_provenance",
        lambda *_a, **_kw: ({"launch_origin": origin}, None),
    )
    monkeypatch.setattr(
        server,
        "_codex_child_launch_flags",
        lambda *_a, **_kw: "--sandbox workspace-write",
    )
    monkeypatch.setattr(server, "_resume_child_tools", lambda: SimpleNamespace())
    monkeypatch.setattr(
        server,
        "_child_resume_module",
        lambda: SimpleNamespace(tools_change_generation=lambda: ""),
    )
    monkeypatch.setattr(
        server,
        "_codex_resume_child_home",
        lambda *_a, **_kw: (str(child_home), "orrery-only", False, {"parent_agent": "Parent"}),
    )
    seen_rebuild_env: list[str | None] = []

    def _fake_rebuild(*args, **kwargs):
        seen_rebuild_env.append(kwargs.get("codex_bin", ""))

    monkeypatch.setattr(server, "_rebuild_codex_child_home", _fake_rebuild)
    monkeypatch.setattr(server, "_validate_codex_standalone_credential", lambda _s: None)
    launched: list[list[str]] = []
    monkeypatch.setattr(
        server,
        "_open_terminal_tmux",
        lambda args, **kwargs: launched.append(args) or {"ok": True, "adapter": "fixture"},
    )

    result = server._do_resume_codex(AGENT)
    assert result["ok"] is True, result
    if origin == "child":
        assert seen_rebuild_env == [expected_bin]
    inner = launched[0][-1]
    run_env = {
        "HOME": str(tmp_path),
        "PATH": minimal_path if scenario != "nvm_adjacent_node" else "/usr/bin:/bin",
        "AGENTSTACK_CODEX_BIN": str(tmp_path / "wrong-profile-override"),
    }
    exec_result = subprocess.run(
        ["/bin/bash", "-c", inner],
        env=run_env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert exec_result.returncode == 0, exec_result.stdout + exec_result.stderr
    assert exec_result.stdout.strip() == expected_out


def test_codex_resume_available_accepts_configured_binary_without_path(tmp_path, monkeypatch):
    install_home = tmp_path / "install"
    bootstrap = install_home / "bin" / "agentstack-codex-bootstrap"
    bootstrap.parent.mkdir(parents=True)
    bootstrap.write_text("#!/bin/sh\n", encoding="utf-8")
    custom_codex = tmp_path / "custom" / "codex"
    custom_codex.parent.mkdir()
    custom_codex.write_text("#!/bin/sh\necho codex-cli 0.159.0\n", encoding="utf-8")
    custom_codex.chmod(0o755)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("AGENTSTACK_HOOKS_DIR", str(ROOT / "hooks"))
    monkeypatch.setenv("AGENTSTACK_CHILD_SHELL", "/bin/bash")
    monkeypatch.delenv("AGENTSTACK_CODEX_BIN", raising=False)

    assert server._codex_resume_available(str(install_home)) is False
    monkeypatch.setenv("AGENTSTACK_CODEX_BIN", str(custom_codex))
    assert server._codex_resume_available(str(install_home)) is True
    monkeypatch.setenv("AGENTSTACK_CODEX_BIN", str(tmp_path / "missing" / "codex"))
    assert server._codex_resume_available(str(install_home)) is False
    bootstrap.unlink()
    monkeypatch.setenv("AGENTSTACK_CODEX_BIN", str(custom_codex))
    assert server._codex_resume_available(str(install_home)) is False
