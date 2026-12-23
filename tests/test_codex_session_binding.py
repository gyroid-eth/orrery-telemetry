"""End-to-end fixtures for Codex launch expectations and SessionStart receipts."""

from __future__ import annotations

from _cleanup_mail import cleanup_mail_server

import fcntl
import importlib.util
import json
import os
import shlex
import signal
import shutil
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from service_teardown import TEST_LABEL_PREFIX  # noqa: E402
from _installed_client_payload import copy_client_library  # noqa: E402

from dashboard import server


ROOT = Path(__file__).resolve().parents[1]
CODEX_APP_INSTALLER = ROOT / "scripts" / "install-codex-app-integration.sh"
CODEX_MARKETPLACE_BUILDER = ROOT / "scripts" / "build-codex-app-marketplace.py"
HAVE_CODEX_CLI = shutil.which("codex") is not None
needs_codex_cli = pytest.mark.skipif(
    not HAVE_CODEX_CLI,
    reason="requires the Codex CLI to exercise the selected plugin cache",
)
AGENT = "BoundCodex"
AGENT_ID = 73
SESSION_ID = "01d13f58-8e1a-7777-a3d8-e2ba243cdb49"


def _module(relative: str, name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


prepare_mod = _module("hooks/prepare-codex-session-binding.py", "prepare_codex_binding")
record_mod = _module(
    "integrations/codex_app/plugin/scripts/record-codex-session-index.py",
    "record_codex_binding",
)


def _registration(project: Path) -> dict:
    return {
        "agent_id": AGENT_ID,
        "agent_name": AGENT,
        "project_key": str(project),
        "program": "codex",
    }


def _rollout(path: Path, session_id: str = SESSION_ID) -> None:
    path.write_text(
        json.dumps(
            {
                "type": "session_meta",
                "payload": {"id": session_id, "cwd": str(path.parent)},
            }
        )
        + "\n",
        encoding="utf-8",
    )


def _payload(transcript: Path, **overrides: object) -> dict:
    payload = {
        "hook_event_name": "SessionStart",
        "source": "startup",
        "session_id": SESSION_ID,
        "transcript_path": str(transcript),
    }
    payload.update(overrides)
    return payload


def _old_cached_plugin(tmp_path: Path) -> dict[str, object]:
    """Use the real CLI to select the pre-recorder form of the current plugin."""

    home = tmp_path / "plugin-home"
    codex_home = home / ".codex"
    codex_home.mkdir(parents=True)
    install_dir = home / ".agentstack" / "integrations" / "codex_app"
    shutil.copytree(ROOT / "integrations" / "codex_app", install_dir)
    plugin = install_dir / "plugin"
    runner = plugin / "scripts" / "run-hook.sh"
    text = runner.read_text(encoding="utf-8")
    start = text.index("# CLI history binding is deliberately separate")
    end = text.index("printf '%s' \"$payload\" | exec", start)
    runner.write_text(text[:start] + text[end:], encoding="utf-8")
    (plugin / "scripts" / "record-codex-session-index.py").unlink()

    marketplace = install_dir / "marketplace"
    subprocess.run(
        [
            sys.executable,
            str(CODEX_MARKETPLACE_BUILDER),
            str(install_dir),
            str(marketplace),
            "--marketplace-name",
            "agentstack-local",
        ],
        check=True,
    )
    environment = os.environ.copy()
    environment.update({"HOME": str(home), "CODEX_HOME": str(codex_home)})
    environment.pop("AGENTSTACK_CODEX_APP_INSTALL_DIR", None)
    environment.pop("AGENTSTACK_CODEX_APP_RUNTIME_DIR", None)
    subprocess.run(
        ["codex", "plugin", "marketplace", "add", str(marketplace), "--json"],
        env=environment,
        capture_output=True,
        text=True,
        check=True,
    )
    installed = subprocess.run(
        [
            "codex",
            "plugin",
            "add",
            "agentstack-codex-app@agentstack-local",
            "--json",
        ],
        env=environment,
        capture_output=True,
        text=True,
        check=True,
    )
    cached = Path(json.loads(installed.stdout)["installedPath"])
    assert not (cached / "scripts" / "record-codex-session-index.py").exists()

    return {
        "home": home,
        "environment": environment,
        "install_dir": install_dir,
        "cached": cached,
    }


@pytest.fixture()
def binding_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    runtime = tmp_path / "runtime"
    project = tmp_path / "project"
    project.mkdir()
    transcript = tmp_path / "sessions" / "rollout.jsonl"
    transcript.parent.mkdir()
    _rollout(transcript)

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
            "INSERT INTO agents VALUES (?, 1, ?, 'codex', '2026-09-15 08:00:00')",
            (AGENT_ID, AGENT),
        )

    monkeypatch.setattr(server, "DB_PATH", str(db))
    monkeypatch.setattr(server, "PROJECT_KEY", str(project))
    monkeypatch.setattr(server, "VAULT", "")
    monkeypatch.setattr(server, "SESSION_INDEX_DIR", str(runtime / "session_index"))
    monkeypatch.setattr(server, "CODEX_LAUNCH_DIR", str(runtime / "codex_launches"))
    return {
        "runtime": runtime,
        "project": project,
        "transcript": transcript,
        "registration": _registration(project),
    }


def _prepare(env: dict, *, now: float = 100.0, history_mode: str = "enabled"):
    return prepare_mod.prepare(
        env["runtime"],
        env["registration"],
        launch_kind="startup",
        history_mode=history_mode,
        now=now,
    )


def _prepare_child(
    env: dict, *, profile: str = "orrery-only", now: float = 100.0
):
    return prepare_mod.prepare(
        env["runtime"],
        env["registration"],
        launch_kind="startup",
        history_mode="enabled",
        launch_origin="child",
        codex_mcp_profile=profile,
        now=now,
    )


def _prepare_standalone(
    env: dict, *, launch_kind: str = "startup", now: float = 100.0
):
    return prepare_mod.prepare(
        env["runtime"],
        env["registration"],
        launch_kind=launch_kind,
        history_mode="enabled",
        launch_origin="standalone",
        resume_session_id=SESSION_ID if launch_kind == "resume" else None,
        now=now,
    )


def _record(env: dict, launch_path: Path, launch_id: str, **overrides: object) -> str:
    return record_mod.record_payload(
        _payload(env["transcript"], **overrides),
        launch_path=launch_path,
        launch_id=launch_id,
    )


def test_standalone_provenance_survives_in_bound_receipt(
    binding_env: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    launch_path, launch_id = _prepare_standalone(binding_env)
    assert _record(binding_env, launch_path, launch_id) == "bound"

    receipt_path = (
        binding_env["runtime"] / "session_index" / f"{AGENT_ID}.json"
    )
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert receipt["launch_origin"] == "standalone"
    assert "codex_mcp_profile" not in receipt

    monkeypatch.setattr(server, "RUNTIME_DIR", str(binding_env["runtime"]))
    provenance, reason = server._codex_resume_provenance(AGENT)
    assert reason is None
    assert provenance is not None
    assert provenance["launch_origin"] == "standalone"
    assert provenance["codex_mcp_profile"] is None

    resume_path, resume_id = _prepare_standalone(
        binding_env, launch_kind="resume", now=200.0
    )
    assert _record(
        binding_env, resume_path, resume_id, source="resume"
    ) == "bound"
    resumed = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert resumed["launch_kind"] == "resume"
    assert resumed["launch_origin"] == "standalone"
    assert "codex_mcp_profile" not in resumed


def test_child_provenance_survives_private_cleanup_in_bound_receipt(
    binding_env: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    launch_path, launch_id = _prepare_child(binding_env)
    assert _record(binding_env, launch_path, launch_id) == "bound"

    receipt_path = (
        binding_env["runtime"] / "session_index" / f"{AGENT_ID}.json"
    )
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert receipt["agent_id"] == AGENT_ID
    assert receipt["agent_name"] == AGENT
    assert receipt["project_key"] == str(binding_env["project"])
    assert receipt["provider"] == "codex"
    assert receipt["launch_origin"] == "child"
    assert receipt["codex_mcp_profile"] == "orrery-only"
    assert "registration_token" not in receipt

    # Normal cleanup removes the private state, credential and generated home;
    # the non-secret receipt remains the durable child/unmanaged distinction.
    private_dir = binding_env["runtime"] / "child-agents"
    private_dir.mkdir()
    private_state = private_dir / f"{AGENT}.json"
    private_state.write_text('{"registration_token":"secret"}\n')
    private_state.unlink()
    monkeypatch.setattr(server, "RUNTIME_DIR", str(binding_env["runtime"]))
    monkeypatch.setattr(server, "_terminal_adapter", lambda: "tmux")

    provenance, reason = server._codex_resume_provenance(AGENT)
    assert reason is None
    assert provenance == {
        "agent_id": AGENT_ID,
        "agent_name": AGENT,
        "project_key": str(binding_env["project"]),
        "provider": "codex",
        "program": "codex",
        "launch_origin": "child",
        "codex_mcp_profile": "orrery-only",
    }
    assert (
        server._resume_capability(AGENT, "codex", category="retired")
        == "credential_missing"
    )


def test_unmanaged_receipt_is_not_promoted_to_child_provenance(
    binding_env: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    launch_path, launch_id = _prepare(binding_env)
    assert _record(binding_env, launch_path, launch_id) == "bound"
    monkeypatch.setattr(server, "RUNTIME_DIR", str(binding_env["runtime"]))
    monkeypatch.setattr(server, "_terminal_adapter", lambda: "tmux")

    provenance, reason = server._codex_resume_provenance(AGENT)
    assert provenance is not None
    assert reason == "provenance_missing"
    assert (
        server._resume_capability(AGENT, "codex", category="retired")
        == "provenance_missing"
    )


@pytest.mark.parametrize(
    ("launch_origin", "codex_mcp_profile"),
    [
        ("child", None),
        (None, "inherit"),
        ("standalone", "inherit"),
        ("child", "untrusted-profile"),
        ("child", ["inherit"]),
    ],
)
def test_prepare_rejects_partial_or_unknown_child_provenance(
    binding_env: dict,
    launch_origin: str | None,
    codex_mcp_profile: object,
) -> None:
    with pytest.raises(ValueError):
        prepare_mod.prepare(
            binding_env["runtime"],
            binding_env["registration"],
            launch_kind="startup",
            history_mode="enabled",
            launch_origin=launch_origin,
            codex_mcp_profile=codex_mcp_profile,
        )


def test_recorder_does_not_bind_partial_child_provenance(binding_env: dict) -> None:
    launch_path, launch_id = _prepare(binding_env)
    launch = json.loads(launch_path.read_text(encoding="utf-8"))
    launch["launch_origin"] = "child"
    launch_path.write_text(json.dumps(launch), encoding="utf-8")

    assert _record(binding_env, launch_path, launch_id) == "stale_launch"
    assert not (
        binding_env["runtime"] / "session_index" / f"{AGENT_ID}.json"
    ).exists()


def _adopt_child_handoff(
    tmp_path: Path,
    *,
    runtime: Path,
    agent_name: str,
    project_key: str,
    token: Path,
) -> Path:
    """Run spawn_child.sh's real handoff contract without starting tmux."""

    spawn = (ROOT / "hooks" / "spawn_child.sh").read_text(encoding="utf-8")
    start = spawn.index("child_token_file_path() {")
    end = spawn.index("\nprepare_claude_child_resume_state() {", start)
    sidecar = token.with_name(token.name + ".binding.json")
    script = (
        'set -eu\n'
        'HARNESS="" STANDALONE=false PARENT_NAME=Parent CODEX_MCP_PROFILE=inherit\n'
        f'RUNTIME_DIR="{runtime}"\n'
        f'HOOKS_DIR="{ROOT / "hooks"}"\n'
        f'PROJECT_KEY="{project_key}"\n'
        'CHILD_STATE_DIR="$RUNTIME_DIR/child-agents"\n'
        'CHILD_REGISTRATION_GENERATION=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n'
        + spawn[start:end]
        + f'\nstage_child_registration "{agent_name}" codex "{token}"\n'
        + f'finish_child_registration "{agent_name}"\n'
        + f'rm -f "{token}" "{sidecar}"\n'
    )
    adopted = subprocess.run(
        ["bash", "-c", script], text=True, capture_output=True, check=False
    )
    assert adopted.returncode == 0, adopted.stderr
    state_path = runtime / "child-agents" / f"{agent_name}.json"
    assert state_path.is_file(), {
        "stdout": adopted.stdout,
        "stderr": adopted.stderr,
        "token": str(token),
        "sidecar": str(sidecar),
    }
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["parent_agent"] == "Parent"
    assert state["codex_mcp_profile"] == "inherit"
    return state_path


def _executable(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def _codex_entrypoint_layout(tmp_path: Path, layout: str) -> dict[str, Path]:
    if layout == "source":
        root = ROOT
    else:
        root = tmp_path / "installed-agentstack"
        copy_client_library(root)
        for relative in (
            "bin/agentstack-preregister-child",
            "hooks/spawn_child.sh",
            "hooks/ego_launch_environment.sh",
            "hooks/codex-bin.sh",
            "dashboard/codex_models.py",
            "hooks/child_resume.py",
            "hooks/prepare-codex-session-binding.py",
            "scripts/codex_plugin_trust.py",
            "integrations/codex_app/plugin/scripts/record-codex-session-index.py",
        ):
            source = ROOT / relative
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    return {
        "root": root,
        "preregister": root / "bin" / "agentstack-preregister-child",
        "register_lib": root / "bin" / "lib" / "agentstack-register.sh",
        "spawn": root / "hooks" / "spawn_child.sh",
        "hooks": root / "hooks",
        "recorder": (
            root
            / "integrations"
            / "codex_app"
            / "plugin"
            / "scripts"
            / "record-codex-session-index.py"
        ),
    }


def _fake_codex_launch_env(
    tmp_path: Path, *, runtime: Path, project: Path, layout: dict[str, Path]
) -> tuple[dict[str, str], Path]:
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    tmux_log = tmp_path / "tmux.log"
    tmux_alive = tmp_path / "tmux.alive"
    _executable(
        fake_bin / "tmux",
        "#!/bin/bash\n"
        "{ printf 'CALL'; for arg in \"$@\"; do printf '\\034%s' \"$arg\"; done; "
        "printf '\\035\\n'; } >> \"$FAKE_TMUX_LOG\"\n"
        "case \"${1:-}\" in\n"
        "  new-session) : > \"$FAKE_TMUX_ALIVE\" ;;\n"
        # This binding fixture launches a running child. An idle model header
        # alone makes the launcher exhaust its initial-task watch; fake sleep
        # removes the delays but still leaves 30 polls near the outer timeout.
        "  capture-pane) printf '\\ngpt-5.6-terra medium · ~/workspace\\n"
        "Working (1s • esc to interrupt)\\n' ;;\n"
        "  has-session) [[ -f \"$FAKE_TMUX_ALIVE\" ]] ;;\n"
        "  kill-session) rm -f \"$FAKE_TMUX_ALIVE\" ;;\n"
        "  display-message) printf 'ParentAgent\\n' ;;\n"
        "esac\n",
    )
    _executable(fake_bin / "sleep", "#!/bin/bash\nexit 0\n")
    _executable(
        fake_bin / "codex",
        "#!/bin/bash\n"
        "if [[ \"${1:-}\" == --help ]]; then\n"
        "  printf '%s\\n' '  --ask-for-approval <POLICY>'\n"
        "fi\n",
    )
    _executable(fake_bin / "claude", "#!/bin/bash\nexit 0\n")

    fake_register = tmp_path / "fake-register.sh"
    fake_register.write_text(
        f'. "{layout["register_lib"]}"\n'
        "ags_mail_load_token() { :; }\n"
        "ags_has_scientist_suffix() { return 0; }\n"
        "ags_generate_registration_token() { printf 'sent-token\\n'; }\n"
        "ags_mcp_call() {\n"
        "  if [[ \"$1\" == register_agent ]]; then\n"
        "    printf '{\"id\":73,\"name\":\"BoundCodex\","
        "\"registration_token\":\"server-owner-token\"}\\n'\n"
        "  else\n"
        "    printf '{\"id\":1}\\n'\n"
        "  fi\n"
        "}\n"
        "ags_mcp_has_error() { return 1; }\n"
        "ags_extract_agent_name() { "
        "python3 -c 'import json,sys; print(json.load(sys.stdin)[\"name\"])'; }\n"
        "ags_extract_agent_id() { "
        "python3 -c 'import json,sys; print(json.load(sys.stdin)[\"id\"])'; }\n"
        "ags_extract_registration_token() { "
        "python3 -c 'import json,sys; print(json.load(sys.stdin)[\"registration_token\"])'; }\n"
        "ags_apply_contact_policy() { :; }\n"
        "ags_record_name_substitution() { :; }\n",
        encoding="utf-8",
    )

    home = tmp_path / "home"
    codex_home = tmp_path / "codex-home"
    workdir = tmp_path / "workdir"
    home.mkdir()
    codex_home.mkdir()
    workdir.mkdir()
    env = os.environ.copy()
    for inherited in (
        "AGENT_NAME",
        "CHILD_REGISTRATION_TOKEN",
        "AGENTSTACK_CODEX_LAUNCH_BINDING",
        "AGENTSTACK_CODEX_LAUNCH_ID",
    ):
        env.pop(inherited, None)
    env.update(
        {
            "PATH": f"{fake_bin}:/usr/bin:/bin",
            "HOME": str(home),
            "CODEX_HOME": str(codex_home),
            "PARENT_AGENT": "ParentAgent",
            "PROJECT_KEY": str(project),
            "AGENTSTACK_PROJECT_KEY": str(project),
            "AGENTSTACK_RUNTIME_DIR": str(runtime),
            "AGENTSTACK_HOOKS_DIR": str(layout["hooks"]),
            "AGENTSTACK_HOME": str(layout["root"]),
            "AGENTSTACK_LABEL_PREFIX": TEST_LABEL_PREFIX,
            "AGENTSTACK_REGISTER_LIB": str(fake_register),
            "AGENTSTACK_ENV_FILE": "",
            "AGENTSTACK_MCP_PROXY": str(tmp_path / "missing-proxy"),
            "AGENTSTACK_MCP_URL": "http://127.0.0.1:9/mcp",
            "AGENTSTACK_MAIL_ENV": str(tmp_path / "missing-mail-env"),
            "AGENTSTACK_MAIL_HTTP_BEARER_MODE": "disabled",
            "AGENTSTACK_MANAGED_AGENTS_FILE": str(runtime / "managed_agents.txt"),
            "AGENTSTACK_TERMINAL": "none",
            "AGENTSTACK_PYTHON": sys.executable,
            "FAKE_TMUX_LOG": str(tmux_log),
            "FAKE_TMUX_ALIVE": str(tmux_alive),
        }
    )
    from _fake_tmux_transport import add_transport_evidence
    add_transport_evidence(fake_bin, env)
    return env, workdir


def _tmux_new_session_env(log_path: Path) -> tuple[dict[str, str], list[str]]:
    calls = []
    for record in log_path.read_text(encoding="utf-8").split("\x1d\n"):
        if not record:
            continue
        assert record.startswith("CALL\x1c")
        calls.append(record.removeprefix("CALL\x1c").split("\x1c"))
    command = next(call for call in calls if call[0] == "new-session")
    child_env: dict[str, str] = {}
    for index, argument in enumerate(command[:-1]):
        if argument == "-e":
            key, value = command[index + 1].split("=", 1)
            child_env[key] = value
    return child_env, command


def _run_preregistered_codex_spawn(
    *,
    layout: dict[str, Path],
    env: dict[str, str],
    workdir: Path,
    task_file: Path,
    handoff: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    args = ["/bin/bash", str(layout["spawn"]), "--pre-registered", AGENT]
    if handoff is not None:
        args.extend(["--child-token-file", str(handoff)])
    args.extend(
        [
            "--codex",
            "--model",
            "gpt-5.6-terra",
            "--effort",
            "medium",
            "--embed-task",
            "--task-file",
            str(task_file),
            str(workdir),
        ]
    )
    return subprocess.run(
        args,
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        timeout=15,
        check=False,
    )


@pytest.mark.parametrize(
    ("layout_name", "restore_token_from_state"),
    [("source", False), ("installed", False), ("source", True)],
)
def test_preregister_no_arg_spawn_reaches_recorder_and_reader(
    binding_env, tmp_path: Path, layout_name: str, restore_token_from_state: bool
) -> None:
    layout = _codex_entrypoint_layout(tmp_path, layout_name)
    env, workdir = _fake_codex_launch_env(
        tmp_path,
        runtime=binding_env["runtime"],
        project=binding_env["project"],
        layout=layout,
    )
    task_file = tmp_path / "task.md"
    task_file.write_text("Verify the canonical Codex registration binding.", encoding="utf-8")
    handoff = tmp_path / "token-BoundCodex"
    state_path = binding_env["runtime"] / "child-agents" / f"{AGENT}.json"
    assert not state_path.exists()

    preregister = subprocess.run(
        [
            str(layout["preregister"]),
            "--project-key",
            str(binding_env["project"]),
            "--name",
            AGENT,
            "--program",
            "codex",
            "--model",
            "gpt-5.6-terra",
            "--task-description",
            "fixture child",
            "--token-file-out",
            str(handoff),
        ],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert preregister.returncode == 0, preregister.stderr
    assert preregister.stdout.strip() == AGENT
    sidecar = handoff.with_name(handoff.name + ".binding.json")
    assert handoff.is_file() and sidecar.is_file()
    canonical_token = binding_env["runtime"] / f"agent_token_{AGENT}"
    assert canonical_token.is_file() and state_path.is_file()
    assert canonical_token.stat().st_mode & 0o777 == 0o600
    assert state_path.stat().st_mode & 0o777 == 0o600

    # The documented no-arg launch may happen after the caller has discarded
    # its temporary handoff. Nothing in the fixture copies the sidecar into
    # child state; preregister itself must have persisted the formal receipt.
    handoff.unlink()
    sidecar.unlink()
    if restore_token_from_state:
        canonical_token.unlink()
    spawn = _run_preregistered_codex_spawn(
        layout=layout,
        env=env,
        workdir=workdir,
        task_file=task_file,
    )
    assert spawn.returncode == 0, spawn.stderr
    assert spawn.stdout.strip() == AGENT

    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert canonical_token.is_file()
    assert {
        key: state[key]
        for key in (
            "agent_id",
            "agent_name",
            "program",
            "project_key",
            "registration_token",
        )
    } == {
        "agent_id": AGENT_ID,
        "agent_name": AGENT,
        "program": "codex",
        "project_key": str(binding_env["project"]),
        "registration_token": "server-owner-token",
    }
    assert state["schema_version"] == 1
    assert state["launch_origin"] == "child"
    assert state["provider"] == "codex"
    assert state["codex_mcp_profile"] == "inherit"
    assert state["retired_at"] is None
    assert state["resume_expires_at"] is None
    assert handoff.exists() is False and sidecar.exists() is False

    child_env, command = _tmux_new_session_env(Path(env["FAKE_TMUX_LOG"]))
    launch_path = Path(child_env["AGENTSTACK_CODEX_LAUNCH_BINDING"])
    launch_id = child_env["AGENTSTACK_CODEX_LAUNCH_ID"]
    assert child_env["AGENTSTACK_CODEX_MODEL"] == "gpt-5.6-terra"
    assert child_env["AGENTSTACK_CODEX_EFFORT"] == "medium"
    assert launch_path == binding_env["runtime"] / "codex_launches" / f"{AGENT_ID}.json"
    launch = json.loads(launch_path.read_text(encoding="utf-8"))
    assert launch["launch_id"] == launch_id
    assert launch["agent_id"] == AGENT_ID
    assert launch["project_key"] == str(binding_env["project"])
    assert "$AGENTSTACK_CODEX_BIN" in command[-1]
    combined_output = preregister.stdout + preregister.stderr + spawn.stdout + spawn.stderr
    assert "server-owner-token" not in combined_output
    assert "server-owner-token" not in Path(env["FAKE_TMUX_LOG"]).read_text(
        encoding="utf-8"
    )

    recorder_env = env.copy()
    recorder_env.update(
        {
            "AGENTSTACK_CODEX_LAUNCH_BINDING": str(launch_path),
            "AGENTSTACK_CODEX_LAUNCH_ID": launch_id,
        }
    )
    recorded = subprocess.run(
        [sys.executable, str(layout["recorder"])],
        input=json.dumps(_payload(binding_env["transcript"])),
        cwd=ROOT,
        env=recorder_env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert recorded.returncode == 0, recorded.stderr
    assert server._codex_history_binding(AGENT, now=200.0)["history_binding"] == "bound"


def test_normal_child_cleanup_keeps_spawned_codex_history_bound(
    binding_env, tmp_path: Path
) -> None:
    """A normal child exit must not make its verified rollout disappear."""

    layout = _codex_entrypoint_layout(tmp_path, "source")
    env, workdir = _fake_codex_launch_env(
        tmp_path,
        runtime=binding_env["runtime"],
        project=binding_env["project"],
        layout=layout,
    )
    source_home = Path(env["CODEX_HOME"])
    shared_sessions = source_home / "sessions"
    rollout = shared_sessions / "2026" / "09" / "18" / "rollout-fixture.jsonl"
    rollout.parent.mkdir(parents=True)
    _rollout(rollout)
    proxy = tmp_path / "fixture-mcp-proxy"
    _executable(proxy, "#!/bin/bash\nexit 0\n")
    env["AGENTSTACK_MCP_PROXY"] = str(proxy)

    task_file = tmp_path / "task.md"
    task_file.write_text("Exit normally after binding history.", encoding="utf-8")
    handoff = tmp_path / "token-BoundCodex"
    preregister = subprocess.run(
        [
            str(layout["preregister"]),
            "--project-key",
            str(binding_env["project"]),
            "--name",
            AGENT,
            "--program",
            "codex",
            "--model",
            "gpt-5.6-terra",
            "--task-description",
            "cleanup receipt fixture",
            "--token-file-out",
            str(handoff),
        ],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert preregister.returncode == 0, preregister.stderr
    spawned = _run_preregistered_codex_spawn(
        layout=layout,
        env=env,
        workdir=workdir,
        task_file=task_file,
        handoff=handoff,
    )
    assert spawned.returncode == 0, spawned.stderr

    child_env, _command = _tmux_new_session_env(Path(env["FAKE_TMUX_LOG"]))
    child_home = Path(child_env["CODEX_HOME"])
    child_rollout = child_home / "sessions" / rollout.relative_to(shared_sessions)
    assert child_rollout.resolve() == rollout.resolve()
    recorder_env = env | {
        "AGENTSTACK_CODEX_LAUNCH_BINDING": child_env[
            "AGENTSTACK_CODEX_LAUNCH_BINDING"
        ],
        "AGENTSTACK_CODEX_LAUNCH_ID": child_env["AGENTSTACK_CODEX_LAUNCH_ID"],
    }
    recorded = subprocess.run(
        [sys.executable, str(layout["recorder"])],
        input=json.dumps(_payload(child_rollout)),
        cwd=ROOT,
        env=recorder_env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert recorded.returncode == 0, recorded.stderr
    assert server._codex_history_binding(AGENT, now=200.0)["history_binding"] == "bound"
    receipt = json.loads(
        (
            binding_env["runtime"] / "session_index" / f"{AGENT_ID}.json"
        ).read_text(encoding="utf-8")
    )
    assert receipt["transcript_path"] == str(rollout.resolve())
    assert receipt["launch_origin"] == "child"
    assert receipt["codex_mcp_profile"] == "inherit"
    assert "registration_token" not in receipt

    with cleanup_mail_server() as mail_url:
        cleaned = subprocess.run(
            ["/bin/bash", str(ROOT / "hooks" / "cleanup-child-agent.sh"), AGENT],
            cwd=ROOT,
            env={**env, "AGENTSTACK_MCP_URL": mail_url},
            text=True,
            capture_output=True,
            check=False,
            timeout=30,
        )
    assert cleaned.returncode == 0, cleaned.stderr
    assert not child_home.exists()
    assert rollout.is_file()
    assert server._codex_history_binding(AGENT, now=200.0)["history_binding"] == "bound"
    provenance, reason = server._codex_resume_provenance(AGENT)
    assert reason is None
    assert provenance is not None
    assert provenance["launch_origin"] == "child"
    assert provenance["codex_mcp_profile"] == "inherit"


def test_reader_recovers_legacy_cleaned_child_home_receipt(
    binding_env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server, "RUNTIME_DIR", str(binding_env["runtime"]))
    launch_path, launch_id = _prepare(binding_env)
    assert _record(binding_env, launch_path, launch_id) == "bound"
    source_home = tmp_path / "source-codex-home"
    rollout = source_home / "sessions" / "2026" / "09" / "18" / "rollout.jsonl"
    rollout.parent.mkdir(parents=True)
    _rollout(rollout)
    stale = (
        binding_env["runtime"]
        / "child-agents"
        / f"{AGENT}.codex-home"
        / "sessions"
        / "2026"
        / "09"
        / "18"
        / "rollout.jsonl"
    )
    receipt_path = binding_env["runtime"] / "session_index" / f"{AGENT_ID}.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["transcript_path"] = str(stale)
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(source_home))

    state = server._codex_history_binding(AGENT, now=200.0)

    assert state["history_binding"] == "bound"
    assert state["transcript_path"] == str(rollout.resolve())


@pytest.mark.parametrize(
    "failure",
    ["outside-child-home", "outside-source-home", "wrong-session-id"],
)
def test_reader_does_not_broaden_legacy_receipt_recovery(
    binding_env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    monkeypatch.setattr(server, "RUNTIME_DIR", str(binding_env["runtime"]))
    launch_path, launch_id = _prepare(binding_env)
    assert _record(binding_env, launch_path, launch_id) == "bound"
    source_home = tmp_path / "source-codex-home"
    rollout = source_home / "sessions" / "2026" / "09" / "18" / "rollout.jsonl"
    rollout.parent.mkdir(parents=True)
    if failure == "outside-source-home":
        outside = tmp_path / "outside-source-home" / "rollout.jsonl"
        outside.parent.mkdir(parents=True)
        _rollout(outside)
        rollout.symlink_to(outside)
    else:
        _rollout(
            rollout,
            "another-session" if failure == "wrong-session-id" else SESSION_ID,
        )
    if failure == "outside-child-home":
        stale = binding_env["runtime"] / "other" / "2026" / "09" / "18" / "rollout.jsonl"
    else:
        stale = (
            binding_env["runtime"]
            / "child-agents"
            / f"{AGENT}.codex-home"
            / "sessions"
            / "2026"
            / "09"
            / "18"
            / "rollout.jsonl"
        )
    receipt_path = binding_env["runtime"] / "session_index" / f"{AGENT_ID}.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["transcript_path"] = str(stale)
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(source_home))

    state = server._codex_history_binding(AGENT, now=200.0)

    assert state["history_binding"] == "unconfirmed"
    assert state["history_binding_reason_code"] == "receipt_missing"


@needs_codex_cli
def test_refreshed_cli_cache_runner_reaches_recorder_and_reader(
    binding_env, tmp_path: Path
) -> None:
    plugin_fixture = _old_cached_plugin(tmp_path)
    cached = plugin_fixture["cached"]
    assert isinstance(cached, Path)
    environment = dict(plugin_fixture["environment"])
    install_dir = plugin_fixture["install_dir"]
    assert isinstance(install_dir, Path)
    launch_path, launch_id = _prepare(binding_env)
    hook_environment = dict(environment)
    hook_environment.update(
        {
            "AGENTSTACK_CODEX_APP_INSTALL_DIR": str(install_dir),
            "AGENTSTACK_CODEX_LAUNCH_BINDING": str(launch_path),
            "AGENTSTACK_CODEX_LAUNCH_ID": launch_id,
            "AGENTSTACK_PYTHON": sys.executable,
        }
    )
    payload = json.dumps(_payload(binding_env["transcript"]))
    cached_runner = cached / "scripts" / "run-hook.sh"

    launcher = cached_runner.read_bytes()
    before_install = subprocess.run(
        [str(cached_runner)],
        input=payload,
        env=hook_environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert before_install.returncode == 0, before_install.stderr
    assert not (binding_env["runtime"] / "session_index" / f"{AGENT_ID}.json").exists()
    assert server._codex_history_binding(AGENT, now=200.0)["history_binding"] == (
        "unconfirmed"
    )

    # The cached launcher delegates to the installed payload. Updating the
    # payload alone must enable the recorder, even before a cache refresh.
    for name in ("plugin", "src"):
        shutil.copytree(
            ROOT / "integrations" / "codex_app" / name,
            install_dir / name,
            dirs_exist_ok=True,
        )
    before_refresh = subprocess.run(
        [str(cached_runner)], input=payload, env=hook_environment,
        capture_output=True, text=True, check=False,
    )
    assert before_refresh.returncode == 0, before_refresh.stderr
    assert server._codex_history_binding(AGENT, now=200.0)["history_binding"] == "bound"

    refreshed = subprocess.run(
        [
            str(CODEX_APP_INSTALLER),
            "--refresh-plugin-only",
            "--install-dir",
            str(install_dir),
            "--marketplace-name",
            "agentstack-local",
            "--python-bin",
            sys.executable,
            "--codex-bin",
            shutil.which("codex") or "codex",
        ],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert refreshed.returncode == 0, refreshed.stderr
    assert "Plugin refresh complete" in refreshed.stdout
    assert not (cached / "scripts" / "record-codex-session-index.py").exists()
    assert cached_runner.read_bytes() == launcher

    # A new launch must earn its own binding after refresh.
    launch_path, launch_id = _prepare(binding_env)
    hook_environment["AGENTSTACK_CODEX_LAUNCH_BINDING"] = str(launch_path)
    hook_environment["AGENTSTACK_CODEX_LAUNCH_ID"] = launch_id
    assert server._codex_history_binding(AGENT, now=200.0)["history_binding"] == "unconfirmed"

    recorded = subprocess.run(
        [str(cached_runner)],
        input=payload,
        env=hook_environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert recorded.returncode == 0, recorded.stderr
    assert server._codex_history_binding(AGENT, now=200.0)["history_binding"] == "bound"


@pytest.mark.parametrize(
    "failure_mode",
    [
        "missing",
        "corrupt",
        "project_mismatch",
        "name_mismatch",
        "provider_mismatch",
        "token_mismatch",
        "prepare_failure",
    ],
)
def test_no_arg_codex_spawn_rejects_untrusted_canonical_state_before_cli(
    binding_env, tmp_path: Path, failure_mode: str
) -> None:
    layout = _codex_entrypoint_layout(tmp_path, "source")
    env, workdir = _fake_codex_launch_env(
        tmp_path,
        runtime=binding_env["runtime"],
        project=binding_env["project"],
        layout=layout,
    )
    task_file = tmp_path / "task.md"
    task_file.write_text("Must not reach Codex.", encoding="utf-8")
    runtime = binding_env["runtime"]
    runtime.mkdir(parents=True, exist_ok=True)
    canonical_token = runtime / f"agent_token_{AGENT}"
    canonical_token.write_text("server-owner-token", encoding="utf-8")
    canonical_token.chmod(0o600)
    state_path = runtime / "child-agents" / f"{AGENT}.json"
    state_path.parent.mkdir(mode=0o700)
    state = {
        "agent_id": AGENT_ID,
        "agent_name": AGENT,
        "program": "codex",
        "project_key": str(binding_env["project"]),
        "registration_token": "server-owner-token",
    }
    if failure_mode == "corrupt":
        state_path.write_text("{", encoding="utf-8")
    elif failure_mode != "missing":
        if failure_mode == "project_mismatch":
            state["project_key"] = str(tmp_path / "other-project")
        elif failure_mode == "name_mismatch":
            state["agent_name"] = "OtherCodex"
        elif failure_mode == "provider_mismatch":
            state["program"] = "claude-code"
        elif failure_mode == "token_mismatch":
            state["registration_token"] = "older-registration-token"
        state_path.write_text(json.dumps(state), encoding="utf-8")
    if state_path.exists():
        state_path.chmod(0o600)
        if failure_mode == "prepare_failure":
            empty_hooks = tmp_path / "hooks-without-prepare"
            empty_hooks.mkdir()
            shutil.copy2(ROOT / "hooks" / "child_resume.py", empty_hooks)
            shutil.copy2(ROOT / "hooks" / "codex-bin.sh", empty_hooks)
            copy_client_library(tmp_path)
            env["AGENTSTACK_HOOKS_DIR"] = str(empty_hooks)
    env["AGENTSTACK_CODEX_LAUNCH_BINDING"] = "/parent/launch.json"
    env["AGENTSTACK_CODEX_LAUNCH_ID"] = "parent-launch"

    result = _run_preregistered_codex_spawn(
        layout=layout,
        env=env,
        workdir=workdir,
        task_file=task_file,
    )

    assert result.returncode != 0
    tmux_log = Path(env["FAKE_TMUX_LOG"])
    assert not tmux_log.exists() or "\x1cnew-session\x1c" not in tmux_log.read_text(
        encoding="utf-8"
    )
    assert "server-owner-token" not in result.stdout + result.stderr
    if failure_mode == "prepare_failure":
        assert "fresh Codex history binding expectation" in result.stderr
    else:
        assert "canonical Codex registration metadata is missing" in result.stderr
        assert "Re-run agentstack-preregister-child" in result.stderr
        assert "legacy token-only runtime entry" in result.stderr


@pytest.mark.parametrize("valid_sidecar", [True, False], ids=["success", "failure"])
def test_explicit_codex_handoff_is_consumed_only_after_success(
    binding_env, tmp_path: Path, valid_sidecar: bool
) -> None:
    layout = _codex_entrypoint_layout(tmp_path, "source")
    env, workdir = _fake_codex_launch_env(
        tmp_path,
        runtime=binding_env["runtime"],
        project=binding_env["project"],
        layout=layout,
    )
    task_file = tmp_path / "task.md"
    task_file.write_text("Exercise the explicit handoff.", encoding="utf-8")
    handoff = tmp_path / "explicit-token"
    handoff.write_text("server-owner-token", encoding="utf-8")
    handoff.chmod(0o600)
    sidecar = handoff.with_name(handoff.name + ".binding.json")
    if valid_sidecar:
        sidecar.write_text(json.dumps(_registration(binding_env["project"])), encoding="utf-8")
    else:
        sidecar.write_text("{", encoding="utf-8")
    sidecar.chmod(0o600)

    result = _run_preregistered_codex_spawn(
        layout=layout,
        env=env,
        workdir=workdir,
        task_file=task_file,
        handoff=handoff,
    )

    canonical_token = binding_env["runtime"] / f"agent_token_{AGENT}"
    state_path = binding_env["runtime"] / "child-agents" / f"{AGENT}.json"
    if valid_sidecar:
        assert result.returncode == 0, result.stderr
        assert not handoff.exists() and not sidecar.exists()
        assert canonical_token.is_file() and state_path.is_file()
    else:
        assert result.returncode != 0
        assert handoff.is_file() and sidecar.is_file()
        assert not canonical_token.exists() and not state_path.exists()
        tmux_log = Path(env["FAKE_TMUX_LOG"])
        assert not tmux_log.exists() or "\x1cnew-session\x1c" not in tmux_log.read_text(
            encoding="utf-8"
        )


def test_metadata_without_hook_becomes_unconfirmed_after_grace(binding_env) -> None:
    _prepare(binding_env, now=100.0)

    pending = server._codex_history_binding(AGENT, now=109.0)
    unconfirmed = server._codex_history_binding(AGENT, now=111.0)

    assert pending["history_binding"] == "pending"
    assert unconfirmed["history_binding"] == "unconfirmed"
    assert unconfirmed["history_binding_reason_code"] == "hook_not_observed"
    reason = unconfirmed["history_binding_reason"]
    assert "plugin" in reason
    assert "/hooks" in reason
    assert "new Codex process" in reason


def test_future_launch_timestamp_does_not_extend_the_display_grace(binding_env) -> None:
    _prepare(binding_env, now=200.0)

    state = server._codex_history_binding(AGENT, now=100.0)

    assert state["history_binding"] == "unconfirmed"
    assert state["history_binding_reason_code"] == "hook_not_observed"


def test_same_launch_payload_becomes_the_verified_receipt(binding_env) -> None:
    launch_path, launch_id = _prepare(binding_env)

    assert _record(binding_env, launch_path, launch_id) == "bound"
    state = server._codex_history_binding(AGENT, now=200.0)

    assert state["history_binding"] == "bound"
    assert state["transcript_path"] == str(binding_env["transcript"])
    receipt = json.loads(
        (binding_env["runtime"] / "session_index" / f"{AGENT_ID}.json").read_text(
            encoding="utf-8"
        )
    )
    assert receipt["launch_id"] == launch_id
    assert receipt["provider"] == "codex"
    assert receipt["registered_by"] == AGENT


def test_resume_revalidates_the_same_session_id_and_payload_path(binding_env) -> None:
    startup_path, startup_id = _prepare(binding_env)
    assert _record(binding_env, startup_path, startup_id) == "bound"
    launch_path, launch_id = prepare_mod.prepare(
        binding_env["runtime"],
        binding_env["registration"],
        launch_kind="resume",
        history_mode="enabled",
        resume_session_id=SESSION_ID,
        now=100.0,
    )

    assert _record(
        binding_env, launch_path, launch_id, source="resume"
    ) == "bound"
    receipt = json.loads(
        (binding_env["runtime"] / "session_index" / f"{AGENT_ID}.json").read_text(
            encoding="utf-8"
        )
    )
    assert receipt["launch_kind"] == "resume"
    assert receipt["source"] == "resume"
    assert receipt["session_id"] == SESSION_ID


def test_receipt_program_must_match_the_current_registration(binding_env) -> None:
    launch_path, launch_id = _prepare(binding_env)
    assert _record(binding_env, launch_path, launch_id) == "bound"
    receipt_path = binding_env["runtime"] / "session_index" / f"{AGENT_ID}.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["program"] = "codex-cli"
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")

    state = server._codex_history_binding(AGENT, now=200.0)

    assert state["history_binding"] == "unconfirmed"
    assert state["history_binding_reason_code"] == "receipt_missing"
    assert "history_session_id" not in state


def test_old_valid_index_is_not_success_for_a_new_launch(binding_env) -> None:
    first_path, first_id = _prepare(binding_env, now=100.0)
    assert _record(binding_env, first_path, first_id) == "bound"

    _prepare(binding_env, now=200.0)

    assert server._codex_transcript_path(AGENT) is None
    state = server._codex_history_binding(AGENT, now=211.0)
    assert state["history_binding"] == "unconfirmed"


def test_unclaimed_resume_keeps_the_exact_previous_receipt_authoritative(
    binding_env,
) -> None:
    first_path, first_id = _prepare_standalone(binding_env, now=100.0)
    assert _record(binding_env, first_path, first_id) == "bound"
    assert server._codex_history_binding(AGENT, now=200.0)["history_session_id"] == SESSION_ID
    old_receipt = json.loads(
        (
            binding_env["runtime"] / "session_index" / f"{AGENT_ID}.json"
        ).read_text(encoding="utf-8")
    )

    resume_path, resume_id = _prepare_standalone(
        binding_env, launch_kind="resume", now=200.0
    )
    launch = json.loads(resume_path.read_text(encoding="utf-8"))

    assert resume_id != first_id
    assert launch["resume_session_id"] == SESSION_ID
    assert launch["fallback_launch_id"] == old_receipt["launch_id"]
    assert launch["fallback_receipt_id"] == old_receipt["receipt_id"]
    state = server._codex_history_binding(AGENT, now=211.0)
    assert state["history_binding"] == "bound"
    assert state["history_session_id"] == SESSION_ID
    assert state["transcript_path"] == str(binding_env["transcript"])


def test_context_follows_verified_codex_launch_compact_and_same_name_new_session(binding_env, tmp_path, monkeypatch):
    codex_home = tmp_path / "fixture-codex-home"
    codex_home.mkdir()
    settings = codex_home / "config.toml"
    settings.write_text('model = "fixture-model"\n[history]\npersistence = "save-all"\n')
    original_settings = settings.read_bytes()
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    transcript = binding_env["transcript"]

    def add_count(path, observed_at, tokens):
        with path.open("a") as stream:
            stream.write(json.dumps({
                "type": "event_msg", "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(observed_at)),
                "payload": {"type": "token_count", "info": {"model_context_window": 100000,
                    "last_token_usage": {"total_tokens": tokens}, "total_token_usage": {"total_tokens": 999999}}},
            }) + "\n")

    def shown(launch_id):
        health = server._codex_history_binding(AGENT, now=400)
        row = {"name": AGENT, "running": True, "program": "codex", "ctx_used": 12, **health}
        marker = "AGENTSTACK_CODEX_LAUNCH_ID"
        session = {"created": 100, "codex_launch_id": launch_id,
                   "_display_environment": {marker: f"{marker}={launch_id}"}}
        registration = binding_env["registration"]
        provenance = (server._card_codex_provenance(row, session, registration)
                      if health["history_binding"] == "bound" else {})
        return {**row, **server._session_context_fields(row, session, registration, provenance)}["ctx_used"]

    startup, startup_id = _prepare_standalone(binding_env, now=100)
    assert _record(binding_env, startup, startup_id) == "bound"
    add_count(transcript, 101, 56000)
    assert shown(startup_id) == 50

    resume, resume_id = _prepare_standalone(binding_env, launch_kind="resume", now=200)
    assert shown(resume_id) == 12
    receipt = json.loads(resume.read_bytes())
    for invalid in (None, "200", time.time() + 60):
        resume.write_text(json.dumps({**receipt, "expected_at": invalid}))
        assert shown(resume_id) == 12
    resume.write_text(json.dumps(receipt))
    assert _record(binding_env, resume, resume_id, source="resume") == "bound"
    add_count(transcript, 201, 12000)
    assert shown(resume_id) == 0
    with transcript.open("a") as stream:
        stream.write('{"type":"compacted","payload":{}}\n')
    assert shown(resume_id) == 12

    same_name, another_launch = _prepare_standalone(binding_env, now=300)
    other_id = "01d13f58-8e1a-7777-a3d8-e2ba243cdb50"
    other = transcript.with_name("rollout-new.jsonl")
    _rollout(other, other_id)
    assert shown(another_launch) == 12
    assert _record({**binding_env, "transcript": other}, same_name, another_launch, session_id=other_id) == "bound"
    assert shown(another_launch) == 12
    add_count(other, 301, 34000)
    assert shown(another_launch) == 25
    assert shown(resume_id) == 12
    assert settings.read_bytes() == original_settings
    assert _prepare(binding_env, now=400, history_mode="disabled")
    assert shown(another_launch) == 12


@pytest.mark.parametrize(("collision", "evidence"), [
    (False, "valid"), (True, "valid"), (True, "wrong-marker"),
    (True, "global-only"), (True, "wrong-receipt"), (True, "missing-marker"),
    (True, "public-receipt"), (True, "symlink-receipt"), (True, "index-unavailable"),
    (False, "public-receipt"), (False, "index-symlink"), (True, "index-symlink"),
    (True, "runtime-symlink"), (False, "writable-index"), (False, "writable-runtime"),
    (True, "invalid-last-reason"),
])
def test_roster_context_with_same_name_in_another_project(binding_env, monkeypatch, collision, evidence):
    """A verified live child is not ambiguous merely because an old project used its name."""
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
    monkeypatch.setattr(server, "RUNTIME_DIR", str(binding_env["runtime"]))
    monkeypatch.setattr(server, "_project_key", lambda: str(binding_env["project"]))
    with sqlite3.connect(server.DB_PATH) as con:
        for column in ("model", "task_description", "retired_at"):
            con.execute(f"ALTER TABLE agents ADD COLUMN {column} TEXT")
        con.execute("UPDATE agents SET model='fixture-model', task_description='fixture'")
        if collision:
            con.execute("INSERT INTO projects VALUES (2, 'other-project')")
            con.execute(
                "INSERT INTO agents (id,project_id,name,program,last_active_ts,model,retired_at) "
                "VALUES (74,2,?,'codex','2026-09-16 08:00:00','fixture-model','2026-09-16 08:01:00')",
                (AGENT,),
            )
    launch, marker = _prepare_child(binding_env, now=100)
    assert _record(binding_env, launch, marker) == "bound"
    with binding_env["transcript"].open("a") as stream:
        stream.write(json.dumps({
            "type": "event_msg", "timestamp": "1970-01-01T00:01:41Z",
            "payload": {"type": "token_count", "info": {"model_context_window": 100000,
                "last_token_usage": {"total_tokens": 56000}}},
        }) + "\n")
    receipt = binding_env["runtime"] / "session_index" / f"{AGENT_ID}.json"
    if evidence == "wrong-receipt":
        receipt.write_text(json.dumps({**json.loads(receipt.read_text()), "project_key": "other-project"}))
    elif evidence in {"public-receipt", "invalid-last-reason"}:
        receipt.chmod(0o644)
        if evidence == "invalid-last-reason":
            launch.write_text(json.dumps({**json.loads(launch.read_text()), "last_reason": []}))
    elif evidence == "symlink-receipt":
        target = receipt.rename(receipt.with_name("receipt-target.json"))
        receipt.symlink_to(target)
    elif evidence in {"index-symlink", "runtime-symlink"}:
        directory = receipt.parent if evidence == "index-symlink" else binding_env["runtime"]
        target = directory.rename(directory.with_name("receipt-store"))
        directory.symlink_to(target, target_is_directory=True)
    elif evidence in {"writable-index", "writable-runtime"}:
        directory = receipt.parent if evidence == "writable-index" else binding_env["runtime"]
        directory.chmod(0o775)
    pane_marker = {"wrong-marker": "f" * 32, "missing-marker": ""}.get(evidence, marker)
    key = "AGENTSTACK_CODEX_LAUNCH_ID"
    session = {"created": 100, "title": "", "cmd": "codex", "attached": False,
               "activity": 101, "codex_launch_id": pane_marker}
    local = "" if evidence == "global-only" else f"{key}={pane_marker}"
    session["_display_environment"] = {key: local}
    monkeypatch.setattr(server, "_display_tmux_state", lambda: {AGENT: session})
    monkeypatch.setattr(server, "tmux_state", lambda: {AGENT: session})
    monkeypatch.setattr(server, "_roster_tmux_observations",
                        lambda *_: ({}, {AGENT: {key: local}}))
    monkeypatch.setattr(server, "_process_tree_snapshot", lambda: None)
    monkeypatch.setattr(server, "_tmux_row_state", lambda *_: ("codex", "agent", True, None))
    # The roster and NETWORK share _roster_runtime. Simulate the pane
    # reading below it so the graph can receive a later context value.
    pane_context = None
    monkeypatch.setattr(server, "_agent_runtime", lambda *_, **__: {"ctx_used": pane_context})
    monkeypatch.setattr(server, "_card_process_permissions", lambda *_: {})
    monkeypatch.setattr(server, "_permission_resident_reason", lambda *_, **__: "")
    monkeypatch.setattr(server, "_permission_browser_catalog", lambda: ({}, {}, {}))
    monkeypatch.setattr(server, "_resume_capability_for_row", lambda *_, **__: "not_required")
    monkeypatch.setattr(server, "_unregistered_legacy_children", lambda *_a, **_k: [])
    monkeypatch.setattr(server, "_provider_stall_view", lambda *_: None)
    monkeypatch.setattr(server, "agentmail_state", lambda **_: ({
        AGENT: {"program": "codex", "model": "fixture-model", "last_active": 101}}, {}))
    for helper in ("_codex_app_runtimes", "_deliverables_index", "_annotations",
                   "_name_substitutions", "_persistent_profiles"):
        monkeypatch.setattr(server, helper, dict)

    decode_reads = []
    decode_for = server._decode_for

    def track_decode(kind, path, session_id):
        decode_reads.append((kind, path, session_id))
        return decode_for(kind, path, session_id)

    monkeypatch.setattr(server, "_decode_for", track_decode)
    row, = server.build_agents()
    invalid_receipt = evidence in {
        "wrong-receipt", "public-receipt", "symlink-receipt", "index-symlink",
        "runtime-symlink", "writable-index", "writable-runtime", "invalid-last-reason",
    }
    if evidence in {"valid", "index-unavailable"}:
        assert decode_reads == [("codex", str(binding_env["transcript"]), SESSION_ID)]
        assert row["project_key"] == str(binding_env["project"])
        assert row["ctx_used"] == 50
        assert row["ctx_window_tokens"] == 100000
    else:
        assert row["project_key"] == (None if collision else str(binding_env["project"]))
        assert row["ctx_used"] is None
        assert not decode_reads
    assert row["history_binding"] == ("unconfirmed" if invalid_receipt else "bound")
    light_row = server.history_binding_row(AGENT)
    assert light_row is not None
    for field in ("history_binding", "history_binding_reason_code", "transcript_path", "history_session_id"):
        assert light_row[field] == row.get(field)
    if invalid_receipt:
        assert light_row["transcript_path"] is None
        assert light_row["history_session_id"] is None
    if evidence == "invalid-last-reason":
        assert light_row["history_binding_reason_code"] == "hook_not_observed"

    # NETWORK must apply the same launch admission for a colliding name.
    node = {"name": AGENT, "program": "codex", "last_active": 101}
    monkeypatch.setattr(server, "_raw_graph", lambda: {"nodes": [node]})
    monkeypatch.setattr(server, "_graph_keep", lambda *_: ({AGENT}, 101, {AGENT: session}, {}, None))
    monkeypatch.setattr(server, "_agent_process_alive", lambda *_: True)
    if evidence == "index-unavailable":
        pane_context = 12
        # A scoped fallback lookup still succeeds without the collision index.
        monkeypatch.setattr(server, "_batched_registrations", lambda: None)
        assert server._resume_registration(AGENT, {"codex"})["agent_id"] == AGENT_ID
    graph_row, = server.graph_payload(7, False)["nodes"]
    assert graph_row["ctx_used"] == (pane_context if evidence == "index-unavailable" else row["ctx_used"])
    if evidence == "valid":
        assert graph_row["ctx_window"] == row["ctx_window"]


@pytest.mark.parametrize(("entry", "link", "case"), [
    ("tmp", "private/tmp", "standard"),
    ("var", "/private/var", "standard"),
    ("etc", "private/etc", "standard"),
    ("tmp", "private/tmp", "foreign-owner"),
    ("tmp", "private/var", "unexpected-target"),
    ("shortcut", "private/tmp", "unknown-entry"),
    ("tmp", "private/tmp", "non-darwin"),
    ("tmp", "private/tmp", "index-symlink"),
    ("var", "private/var", "receipt-symlink"),
])
def test_darwin_codex_receipt_root_alias(binding_env, tmp_path, monkeypatch, entry, link, case):
    launch, marker = _prepare_child(binding_env, now=100)
    assert _record(binding_env, launch, marker) == "bound"

    filesystem = tmp_path / "filesystem"
    canonical_entry = "tmp" if case == "unknown-entry" else entry
    index = filesystem / "private" / canonical_entry / "runtime" / "session_index"
    index.parent.mkdir(parents=True)
    (binding_env["runtime"] / "session_index").rename(index)
    if case == "index-symlink":
        target = index.rename(index.with_name("actual_index"))
        index.symlink_to(target.name, target_is_directory=True)
    elif case == "receipt-symlink":
        receipt = index / f"{AGENT_ID}.json"
        target = receipt.rename(index / "actual_receipt.json")
        receipt.symlink_to(target.name)
    (filesystem / entry).symlink_to(link, target_is_directory=True)

    # Substitute the filesystem root and the simulated OS entry's owner only.
    # The directory walk, readlink and symlink refusal use real descriptors.
    filesystem_info = filesystem.stat()
    open_path = os.open
    lstat_path = os.lstat

    def open_fixture_root(path, flags, *args, **kwargs):
        return open_path(filesystem if path == "/" else path, flags, *args, **kwargs)

    def lstat_system_entry(path, *, dir_fd=None):
        info = lstat_path(path, dir_fd=dir_fd)
        if path == entry and dir_fd is not None and os.path.samestat(os.fstat(dir_fd), filesystem_info):
            fields = list(info)
            fields[stat.ST_UID] = 1 if case == "foreign-owner" else 0
            return os.stat_result(fields)
        return info

    with monkeypatch.context() as patch:
        patch.setattr(server.sys, "platform", "linux" if case == "non-darwin" else "darwin")
        patch.setattr(server.os, "open", open_fixture_root)
        patch.setattr(server.os, "lstat", lstat_system_entry)
        patch.setattr(server, "SESSION_INDEX_DIR", f"/{entry}/runtime/session_index")
        binding = server._codex_history_binding(AGENT, now=200)
        if case == "standard":
            assert binding["history_binding"] == "bound"
            assert binding["transcript_path"] == str(binding_env["transcript"])
            provenance, reason = server._codex_resume_provenance(AGENT, transcript_path=binding["transcript_path"])
            assert reason is None and provenance["launch_origin"] == "child"
        else:
            assert binding["history_binding"] == "unconfirmed"
            assert "transcript_path" not in binding


def test_startup_expectation_invalidates_an_unclaimed_resume_fallback(
    binding_env,
) -> None:
    first_path, first_id = _prepare_standalone(binding_env, now=100.0)
    assert _record(binding_env, first_path, first_id) == "bound"
    _prepare_standalone(binding_env, launch_kind="resume", now=200.0)
    assert server._codex_history_binding(AGENT, now=211.0)[
        "history_binding"
    ] == "bound"

    _prepare_standalone(binding_env, now=300.0)

    state = server._codex_history_binding(AGENT, now=311.0)
    assert state["history_binding"] == "unconfirmed"
    assert state["history_binding_reason_code"] == "hook_not_observed"


def test_resume_hook_for_a_different_session_poison_fails_closed(
    binding_env,
) -> None:
    first_path, first_id = _prepare_standalone(binding_env, now=100.0)
    assert _record(binding_env, first_path, first_id) == "bound"
    resume_path, resume_id = _prepare_standalone(
        binding_env, launch_kind="resume", now=200.0
    )
    other_id = "02e24a69-9f2b-8888-b4e9-f3cb354dec50"
    other = binding_env["transcript"].with_name("other-session.jsonl")
    _rollout(other, other_id)

    result = record_mod.record_payload(
        _payload(other, source="resume", session_id=other_id),
        launch_path=resume_path,
        launch_id=resume_id,
    )

    assert result == "id_mismatch"
    state = server._codex_history_binding(AGENT, now=211.0)
    assert state["history_binding"] == "unconfirmed"
    assert state["history_binding_reason_code"] == "id_mismatch"
    assert not (
        binding_env["runtime"] / "session_index" / f"{AGENT_ID}.json"
    ).exists()


def test_unclaimed_resume_fallback_may_chain_only_for_the_same_header(
    binding_env,
) -> None:
    first_path, first_id = _prepare_standalone(binding_env, now=100.0)
    assert _record(binding_env, first_path, first_id) == "bound"

    _prepare_standalone(binding_env, launch_kind="resume", now=200.0)
    second_path, _second_id = _prepare_standalone(
        binding_env, launch_kind="resume", now=300.0
    )
    second = json.loads(second_path.read_text(encoding="utf-8"))
    assert second["resume_session_id"] == SESSION_ID
    assert server._codex_history_binding(AGENT, now=311.0)[
        "history_binding"
    ] == "bound"

    _rollout(binding_env["transcript"], "different-session-id")
    with pytest.raises(ValueError):
        _prepare_standalone(binding_env, launch_kind="resume", now=400.0)
    # Failed preparation did not publish another expectation generation.
    assert json.loads(second_path.read_text(encoding="utf-8"))["launch_id"] == second[
        "launch_id"
    ]


def test_unclaimed_resume_fallback_cannot_chain_to_a_different_requested_id(
    binding_env,
) -> None:
    first_path, first_id = _prepare_standalone(binding_env, now=100.0)
    assert _record(binding_env, first_path, first_id) == "bound"
    resume_path, _resume_id = _prepare_standalone(
        binding_env, launch_kind="resume", now=200.0
    )
    previous = json.loads(resume_path.read_text(encoding="utf-8"))

    with pytest.raises(ValueError):
        prepare_mod.prepare(
            binding_env["runtime"],
            binding_env["registration"],
            launch_kind="resume",
            history_mode="enabled",
            launch_origin="standalone",
            resume_session_id="02e24a69-9f2b-8888-b4e9-f3cb354dec50",
            now=300.0,
        )

    assert json.loads(resume_path.read_text(encoding="utf-8"))["launch_id"] == previous[
        "launch_id"
    ]


def test_resume_fallback_cannot_change_recorded_provenance(binding_env) -> None:
    first_path, first_id = _prepare_standalone(binding_env, now=100.0)
    assert _record(binding_env, first_path, first_id) == "bound"

    with pytest.raises(ValueError):
        prepare_mod.prepare(
            binding_env["runtime"],
            binding_env["registration"],
            launch_kind="resume",
            history_mode="enabled",
            launch_origin="child",
            codex_mcp_profile="orrery-only",
            resume_session_id=SESSION_ID,
            now=200.0,
        )

    assert server._codex_history_binding(AGENT, now=211.0)[
        "history_binding"
    ] == "bound"


def test_standalone_receipt_can_move_to_child_only_with_its_owned_adoption(binding_env, monkeypatch):
    from hooks import child_resume

    runtime, registration = binding_env["runtime"], binding_env["registration"]
    first_path, first_id = _prepare_standalone(binding_env, now=100.0)
    assert _record(binding_env, first_path, first_id) == "bound"
    receipt = runtime / "session_index" / f"{AGENT_ID}.json"
    original = receipt.read_bytes()
    owner = b"local-fixture-owner"
    child_resume._atomic_bytes(runtime / f"agent_token_{AGENT}", owner)
    state = {**registration, "schema_version": 1, "provider": "codex", "launch_origin": "child",
             "registration_token": owner.decode(), "permission_adoption": SESSION_ID,
             "codex_standalone": True, "codex_mcp_profile": "inherit",
             "retired_at": "2026-10-01T00:00:00Z", "resume_expires_at": "2099-01-01T00:00:00Z"}
    tools = child_resume.tools_record_path(runtime, AGENT)
    generation = child_resume.begin_tools_change(
        runtime, AGENT, state, tools, {"base": "default", "tools": {}}, "inherit", adopt=True)
    args = dict(resume_session_id=SESSION_ID, launch_origin="child", codex_mcp_profile="inherit")
    monkeypatch.setenv("AGENTSTACK_TOOLS_CHANGE_GENERATION", "a" * 32)
    with pytest.raises(ValueError, match="verified prior receipt"):
        prepare_mod.check_resume(runtime, registration, **args)
    monkeypatch.setenv("AGENTSTACK_TOOLS_CHANGE_GENERATION", generation)
    assert prepare_mod.check_resume(runtime, registration, **args)[0] == first_id
    with pytest.raises(ValueError, match="verified prior receipt"):
        prepare_mod.check_resume(runtime, registration, **{**args, "codex_mcp_profile": "orrery-only"})
    launch_path, launch_id = prepare_mod.prepare(
        runtime, registration, launch_kind="resume", history_mode="enabled", now=200.0, **args)
    launch = json.loads(launch_path.read_bytes())
    assert launch["launch_id"] == launch_id and launch["fallback_launch_id"] == first_id
    assert launch["launch_origin"] == "child"
    assert receipt.read_bytes() == original
    child_resume.finish_tools_change(runtime, AGENT, generation, commit=False)


def test_write_failure_does_not_raise_and_is_visible(binding_env, monkeypatch) -> None:
    launch_path, launch_id = _prepare(binding_env)
    original = record_mod._atomic_json

    def fail_receipt(path: Path, payload: dict) -> None:
        if path.parent.name == "session_index":
            raise OSError("fixture: full disk")
        original(path, payload)

    monkeypatch.setattr(record_mod, "_atomic_json", fail_receipt)

    assert _record(binding_env, launch_path, launch_id) == "write_failed"
    state = server._codex_history_binding(AGENT, now=200.0)
    assert state["history_binding"] == "unconfirmed"
    assert state["history_binding_reason_code"] == "write_failed"


def test_write_failure_cannot_leave_an_old_receipt_authoritative(
    binding_env, monkeypatch
) -> None:
    launch_path, launch_id = _prepare(binding_env)
    assert _record(binding_env, launch_path, launch_id) == "bound"
    receipt_path = binding_env["runtime"] / "session_index" / f"{AGENT_ID}.json"
    old_receipt = receipt_path.read_text(encoding="utf-8")
    original = record_mod._atomic_json

    def fail_replacement(path: Path, payload: dict) -> None:
        if path == receipt_path:
            raise OSError("fixture: receipt replacement failed")
        original(path, payload)

    monkeypatch.setattr(record_mod, "_atomic_json", fail_replacement)

    assert _record(
        binding_env, launch_path, launch_id, source="compact"
    ) == "write_failed"
    assert receipt_path.read_text(encoding="utf-8") == old_receipt
    state = server._codex_history_binding(AGENT, now=200.0)
    assert state["history_binding"] == "unconfirmed"
    assert state["history_binding_reason_code"] == "write_failed"


def test_receipt_commit_is_success_even_if_diagnostic_update_fails(
    binding_env, monkeypatch
) -> None:
    launch_path, launch_id = _prepare(binding_env)
    original = record_mod._atomic_json

    def fail_bound_hint(path: Path, payload: dict) -> None:
        if path == launch_path and payload.get("last_reason") == "bound":
            raise OSError("fixture: diagnostic metadata is not writable")
        original(path, payload)

    monkeypatch.setattr(record_mod, "_atomic_json", fail_bound_hint)

    assert _record(binding_env, launch_path, launch_id) == "bound"
    assert server._codex_history_binding(AGENT, now=200.0)["history_binding"] == "bound"


def test_launch_expectation_atomic_failure_never_reports_a_new_generation(
    binding_env, monkeypatch
) -> None:
    launch_path, launch_id = _prepare(binding_env)
    assert _record(binding_env, launch_path, launch_id) == "bound"
    original = prepare_mod._atomic_json

    def fail_launch(path: Path, payload: dict) -> None:
        raise OSError("fixture: launch metadata is not writable")

    monkeypatch.setattr(prepare_mod, "_atomic_json", fail_launch)
    with pytest.raises(OSError):
        _prepare(binding_env, now=200.0)
    monkeypatch.setattr(prepare_mod, "_atomic_json", original)

    # The old run remains internally consistent; callers must abort before a
    # new CLI starts because no new generation was returned.
    assert server._codex_history_binding(AGENT, now=211.0)["history_binding"] == "bound"
    assert _record(binding_env, launch_path, launch_id) == "bound"


def test_launch_lock_open_failure_never_reports_a_new_generation(
    binding_env, monkeypatch
) -> None:
    launch_path, launch_id = _prepare(binding_env)
    assert _record(binding_env, launch_path, launch_id) == "bound"
    original_open = prepare_mod.os.open

    def fail_lock(path, *args, **kwargs):
        if str(path).endswith(".lock"):
            raise OSError("fixture: launch lock cannot be opened")
        return original_open(path, *args, **kwargs)

    with monkeypatch.context() as patcher:
        patcher.setattr(prepare_mod.os, "open", fail_lock)
        with pytest.raises(OSError):
            _prepare(binding_env, now=200.0)

    assert server._codex_history_binding(AGENT, now=211.0)["history_binding"] == "bound"


def test_late_old_callback_cannot_replace_current_receipt(binding_env) -> None:
    launch_path, old_id = _prepare(binding_env, now=100.0)
    current_path, current_id = _prepare(binding_env, now=200.0)
    assert launch_path == current_path
    assert _record(binding_env, current_path, current_id) == "bound"

    other = binding_env["transcript"].with_name("old.jsonl")
    _rollout(other, "old-session-id")
    late = record_mod.record_payload(
        _payload(other, session_id="old-session-id"),
        launch_path=launch_path,
        launch_id=old_id,
    )

    assert late == "stale_launch"
    receipt = json.loads(
        (binding_env["runtime"] / "session_index" / f"{AGENT_ID}.json").read_text(
            encoding="utf-8"
        )
    )
    assert receipt["launch_id"] == current_id
    assert receipt["session_id"] == SESSION_ID


def test_inherited_same_launch_cannot_bind_a_second_cli_process(binding_env) -> None:
    launch_path, launch_id = _prepare(binding_env)
    assert _record(binding_env, launch_path, launch_id) == "bound"
    other = binding_env["transcript"].with_name("inherited-child.jsonl")
    _rollout(other, "nested-cli-session-id")

    result = record_mod.record_payload(
        _payload(other, session_id="nested-cli-session-id", source="startup"),
        launch_path=launch_path,
        launch_id=launch_id,
    )

    assert result == "id_mismatch"
    state = server._codex_history_binding(AGENT, now=200.0)
    assert state["history_binding"] == "unconfirmed"
    assert state["history_binding_reason_code"] == "id_mismatch"


def test_conflicting_session_stays_rejected_after_receipt_is_removed(binding_env) -> None:
    launch_path, launch_id = _prepare(binding_env)
    assert _record(binding_env, launch_path, launch_id) == "bound"
    other = binding_env["transcript"].with_name("conflicting-session.jsonl")
    _rollout(other, "conflicting-session-id")
    conflict = _payload(other, session_id="conflicting-session-id", source="startup")

    assert record_mod.record_payload(
        conflict, launch_path=launch_path, launch_id=launch_id
    ) == "id_mismatch"
    assert not (
        binding_env["runtime"] / "session_index" / f"{AGENT_ID}.json"
    ).exists()
    for source in ("startup", "compact"):
        conflict["source"] = source
        assert record_mod.record_payload(
            conflict, launch_path=launch_path, launch_id=launch_id
        ) == "id_mismatch"
    assert server._codex_history_binding(AGENT, now=200.0)["history_binding"] == "unconfirmed"


def test_clear_cannot_switch_a_claimed_launch_to_another_session(binding_env) -> None:
    launch_path, launch_id = _prepare(binding_env)
    assert _record(binding_env, launch_path, launch_id) == "bound"
    other = binding_env["transcript"].with_name("clear-session.jsonl")
    _rollout(other, "clear-session-id")

    assert record_mod.record_payload(
        _payload(other, session_id="clear-session-id", source="clear"),
        launch_path=launch_path,
        launch_id=launch_id,
    ) == "id_mismatch"
    assert server._codex_history_binding(AGENT, now=200.0)["history_binding"] == "unconfirmed"
    # The conflict is terminal for this generation, even if A reports again.
    assert _record(binding_env, launch_path, launch_id, source="compact") == "id_mismatch"


def test_conflict_is_unconfirmed_even_if_the_stale_index_cannot_be_deleted(
    binding_env, monkeypatch
) -> None:
    launch_path, launch_id = _prepare(binding_env)
    assert _record(binding_env, launch_path, launch_id) == "bound"
    receipt_path = binding_env["runtime"] / "session_index" / f"{AGENT_ID}.json"
    old_receipt = receipt_path.read_text(encoding="utf-8")
    other = binding_env["transcript"].with_name("undeletable-conflict.jsonl")
    _rollout(other, "undeletable-session-id")
    original_unlink = Path.unlink

    def fail_receipt_unlink(path: Path, *args, **kwargs) -> None:
        if path == receipt_path:
            raise PermissionError("fixture: stale receipt cannot be deleted")
        return original_unlink(path, *args, **kwargs)

    with monkeypatch.context() as patcher:
        patcher.setattr(Path, "unlink", fail_receipt_unlink)
        assert record_mod.record_payload(
            _payload(other, session_id="undeletable-session-id"),
            launch_path=launch_path,
            launch_id=launch_id,
        ) == "id_mismatch"

    assert receipt_path.read_text(encoding="utf-8") == old_receipt
    state = server._codex_history_binding(AGENT, now=200.0)
    assert state["history_binding"] == "unconfirmed"
    assert state["history_binding_reason_code"] == "id_mismatch"


def test_null_transcript_is_unconfirmed_not_disabled(binding_env) -> None:
    launch_path, launch_id = _prepare(binding_env)
    assert _record(binding_env, launch_path, launch_id, transcript_path=None) == "no_transcript"
    state = server._codex_history_binding(AGENT, now=200.0)
    assert state["history_binding"] == "unconfirmed"
    assert state["history_binding_reason_code"] == "no_transcript"


def test_missing_transcript_is_unconfirmed_as_no_transcript(binding_env) -> None:
    launch_path, launch_id = _prepare(binding_env)
    missing = binding_env["transcript"].with_name("missing.jsonl")

    assert record_mod.record_payload(
        _payload(missing), launch_path=launch_path, launch_id=launch_id
    ) == "no_transcript"
    state = server._codex_history_binding(AGENT, now=200.0)
    assert state["history_binding"] == "unconfirmed"
    assert state["history_binding_reason_code"] == "no_transcript"


def test_explicit_no_history_launch_is_disabled(binding_env) -> None:
    _prepare(binding_env, history_mode="disabled")
    state = server._codex_history_binding(AGENT, now=200.0)
    assert state["history_binding"] == "disabled"


@pytest.mark.parametrize("hook_event", ["SessionStart", "SubagentStart"])
def test_builtin_subagent_event_is_ignored(binding_env, hook_event: str) -> None:
    launch_path, launch_id = _prepare(binding_env)
    result = _record(
        binding_env,
        launch_path,
        launch_id,
        hook_event_name=hook_event,
        agent_id="builtin-child",
    )
    assert result == "ignored"
    assert not (binding_env["runtime"] / "session_index" / f"{AGENT_ID}.json").exists()


def test_cli_entrypoint_is_fail_open_on_bad_payload(tmp_path: Path) -> None:
    launch_path = tmp_path / "runtime" / "codex_launches" / f"{AGENT_ID}.json"
    result = subprocess.run(
        [
            sys.executable,
            str(
                ROOT
                / "integrations/codex_app/plugin/scripts/record-codex-session-index.py"
            ),
        ],
        input="not json",
        text=True,
        capture_output=True,
        env={
            "AGENTSTACK_CODEX_LAUNCH_BINDING": str(launch_path),
            "AGENTSTACK_CODEX_LAUNCH_ID": "missing",
        },
        check=False,
    )
    assert result.returncode == 0
    log_text = (tmp_path / "runtime" / "codex-session-binding.log").read_text(
        encoding="utf-8"
    )
    event = json.loads(log_text)
    assert event["phase"] == "outcome"
    assert event["outcome"] == "invalid_payload"
    assert event["error_type"] == "JSONDecodeError"
    assert "missing" not in log_text


def test_session_start_deadline_survives_a_one_second_lock_wait(
    binding_env, tmp_path: Path
) -> None:
    launch_path, launch_id = _prepare_standalone(binding_env)
    receipt_path = binding_env["runtime"] / "session_index" / f"{AGENT_ID}.json"
    log_path = binding_env["runtime"] / "codex-session-binding.log"
    runner = (
        ROOT / "integrations" / "codex_app" / "plugin" / "scripts" / "run-hook.sh"
    )
    hooks = json.loads(
        (
            ROOT
            / "integrations"
            / "codex_app"
            / "plugin"
            / "hooks"
            / "hooks.json"
        ).read_text(encoding="utf-8")
    )
    timeout_seconds = hooks["hooks"]["SessionStart"][0]["hooks"][0]["timeoutSec"]
    assert timeout_seconds >= 5
    payload = json.dumps(
        _payload(binding_env["transcript"], cwd=str(binding_env["project"]))
    )
    # A slow interpreter start (a loaded CI runner) is part of the second
    # scenario: the recorder reaches the lock half a second late (#122).
    slow_python = tmp_path / "slow-python"
    slow_python.write_text(
        f"#!/bin/bash\nsleep 0.5\nexec {shlex.quote(sys.executable)} \"$@\"\n",
        encoding="utf-8",
    )
    slow_python.chmod(0o755)
    environment = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "AGENTSTACK_PYTHON": sys.executable,
        "AGENTSTACK_CODEX_APP_RUNTIME_DIR": str(tmp_path / "app-runtime"),
        "AGENTSTACK_CODEX_LAUNCH_BINDING": str(launch_path),
        "AGENTSTACK_CODEX_LAUNCH_ID": launch_id,
    }
    lock_path = launch_path.with_suffix(".lock")

    # Reproduce the former one-second Codex hook deadline.  The recorder has
    # entered and logged its start, but is killed while waiting for the same
    # per-agent lock, leaving neither a transition nor a receipt.
    descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(descriptor, fcntl.LOCK_EX)
    process = subprocess.Popen(
        [str(runner)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=environment,
        start_new_session=True,
    )
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            process.communicate(payload, timeout=1)
        os.killpg(process.pid, signal.SIGKILL)
        process.communicate()
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)
    assert not receipt_path.exists()
    first_events = [
        json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()
    ]
    assert [event["phase"] for event in first_events] == ["started"]

    # The configured deadline leaves enough room for the same delayed lock.
    descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(descriptor, fcntl.LOCK_EX)

    def release_lock() -> None:
        # Hold the lock for 1.25 s after the recorder has started, not after
        # this test started it: the recorder logs "started" before it waits
        # for the lock, so the wait it measures is at least that long however
        # slowly the interpreter came up (#122).
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            lines = log_path.read_text(encoding="utf-8").splitlines()
            if len(lines) > len(first_events):
                break
            time.sleep(0.01)
        time.sleep(1.25)
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)

    releaser = threading.Thread(target=release_lock)
    releaser.start()
    completed = subprocess.run(
        [str(runner)],
        input=payload,
        capture_output=True,
        text=True,
        env={**environment, "AGENTSTACK_PYTHON": str(slow_python)},
        timeout=timeout_seconds,
        check=False,
    )
    releaser.join(timeout=5)

    assert completed.returncode == 0, completed.stderr
    assert receipt_path.is_file()
    events = [
        json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()
    ]
    successful = events[len(first_events) :]
    assert successful[-1]["phase"] == "outcome"
    assert successful[-1]["outcome"] == "bound"
    lock_event = next(event for event in successful if event["phase"] == "lock_acquired")
    assert lock_event["duration_ms"] >= 1_000
    assert {event["phase"] for event in successful} >= {
        "started",
        "header_checked",
        "launch_transitioned",
        "receipt_written",
        "outcome",
    }


def test_cli_entrypoint_derives_runtime_from_launch_path_not_ambient_env(
    binding_env, tmp_path: Path
) -> None:
    launch_path, launch_id = _prepare(binding_env)
    poisoned_runtime = tmp_path / "parent-runtime"
    result = subprocess.run(
        [
            sys.executable,
            str(
                ROOT
                / "integrations/codex_app/plugin/scripts/record-codex-session-index.py"
            ),
        ],
        input=json.dumps(_payload(binding_env["transcript"])),
        text=True,
        capture_output=True,
        env={
            "AGENTSTACK_CODEX_LAUNCH_BINDING": str(launch_path),
            "AGENTSTACK_CODEX_LAUNCH_ID": launch_id,
            "AGENTSTACK_RUNTIME_DIR": str(poisoned_runtime),
        },
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert (
        binding_env["runtime"] / "session_index" / f"{AGENT_ID}.json"
    ).is_file()
    assert not (poisoned_runtime / "session_index" / f"{AGENT_ID}.json").exists()


def test_preregister_receipt_reaches_child_state_without_name_lookup(tmp_path: Path) -> None:
    fake_lib = tmp_path / "register.sh"
    fake_lib.write_text(
        """
ags_mail_load_token() { :; }
ags_has_scientist_suffix() { return 0; }
ags_generate_registration_token() { printf 'sent-token\\n'; }
ags_mcp_call() {
  if [[ "$1" == register_agent ]]; then
    printf '{"id":73,"name":"BoundCodex","registration_token":"owner-token"}\\n'
  else
    printf '{}\\n'
  fi
}
ags_mcp_has_error() { return 1; }
ags_extract_agent_name() { python3 -c 'import json,sys; print(json.load(sys.stdin)["name"])'; }
ags_extract_agent_id() { python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])'; }
ags_extract_registration_token() { python3 -c 'import json,sys; print(json.load(sys.stdin)["registration_token"])'; }
ags_store_registration_token() { :; }
ags_apply_contact_policy() { :; }
""",
        encoding="utf-8",
    )
    token = tmp_path / "token-BoundCodex"
    preregister = subprocess.run(
        [
            str(ROOT / "bin" / "agentstack-preregister-child"),
            "--project-key",
            str(tmp_path / "project"),
            "--name",
            AGENT,
            "--program",
            "codex",
            "--model",
            "gpt-test",
            "--token-file-out",
            str(token),
        ],
        text=True,
        capture_output=True,
        env={
            "PATH": "/usr/bin:/bin",
            "HOME": str(tmp_path),
            "AGENTSTACK_REGISTER_LIB": str(fake_lib),
            "AGENTSTACK_ENV_FILE": "",
        },
        check=False,
    )
    assert preregister.returncode == 0, preregister.stderr
    sidecar = token.with_name(token.name + ".binding.json")
    assert json.loads(sidecar.read_text(encoding="utf-8")) == {
        "agent_id": AGENT_ID,
        "agent_name": AGENT,
        "project_key": str(tmp_path / "project"),
        "program": "codex",
    }

    runtime = tmp_path / "runtime"
    state_path = _adopt_child_handoff(
        tmp_path,
        runtime=runtime,
        agent_name=AGENT,
        project_key=str(tmp_path / "project"),
        token=token,
    )
    state = json.loads(
        state_path.read_text(encoding="utf-8")
    )
    assert state["agent_id"] == AGENT_ID
    assert state["program"] == "codex"
    assert not token.exists() and not sidecar.exists()

    launch_path, launch_id = prepare_mod.prepare(
        runtime, state, launch_kind="startup", history_mode="enabled", now=100.0
    )
    transcript = tmp_path / "delegate-rollout.jsonl"
    _rollout(transcript)
    assert record_mod.record_payload(
        _payload(transcript), launch_path=launch_path, launch_id=launch_id
    ) == "bound"
    assert (runtime / "session_index" / f"{AGENT_ID}.json").is_file()


def test_deck_new_agent_handoff_reaches_recorder_and_reader(
    binding_env, monkeypatch, tmp_path: Path
) -> None:
    runtime = binding_env["runtime"]
    runtime.mkdir(mode=0o700)
    parent_token = "parent-owner-token"
    (runtime / "agent_token_Parent").write_text(parent_token, encoding="utf-8")
    parent_profile = {
        "id": AGENT_ID + 1, "name": "Parent", "project_id": 1,
        "program": "claude-code", "model": "test-model",
    }
    launcher = tmp_path / "spawn_child.sh"
    launcher.write_text("#!/bin/bash\n", encoding="utf-8")
    launcher.chmod(0o755)
    launched: list[list[str]] = []

    def mcp(method: str, args: dict, timeout: int = 15) -> dict:
        del timeout
        if method == "whois":
            assert args["agent_name"] == parent_profile["name"]
            return {"ok": True, "data": parent_profile}
        if method == "register_agent":
            if "existing_agent_id" in args:
                assert args["existing_agent_id"] == parent_profile["id"]
                assert args["registration_token"] == parent_token
                return {"ok": True, "data": parent_profile}
            return {
                "ok": True,
                "data": {
                    "id": AGENT_ID,
                    "name": AGENT,
                    "registration_token": "server-child-token",
                },
            }
        return {"ok": True, "data": {}}

    monkeypatch.setattr(server, "SPAWN_SCRIPT", str(launcher))
    monkeypatch.setattr(server, "HERE", str(tmp_path))
    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(server, "_spawn_name_status", lambda _name: "available")
    monkeypatch.setattr(server, "_mcp_call", mcp)
    monkeypatch.setattr(server, "_runtime_agent_token", lambda _name: parent_token)
    # This handoff/recorder test isolates launch policy, which has real-process
    # integration coverage in test_spawn_child_codex_bin.py.
    monkeypatch.setattr(server.codex_models, "resolve_launcher", lambda: server.codex_models.LauncherPolicy())
    from _legacy_dashboard_transport import install_legacy_transport
    install_legacy_transport(monkeypatch, tmp_path, server, lambda *a, **kw: subprocess.CompletedProcess([], 0, "", ""))
    with monkeypatch.context() as process_patch:
        process_patch.setattr(
            server.subprocess, "Popen", lambda args, **_kwargs: launched.append(args)
        )
        process_patch.setattr(
            server.subprocess,
            "run",
            lambda *_args, **_kwargs: type("Result", (), {"returncode": 0})(),
        )
        result = server.do_spawn(
            {
                "parent": "Parent",
                "name": AGENT,
                "task": "verify deck binding",
                "dir": str(tmp_path),
                "provider": "codex",
                "model": "gpt-5.6-sol",
                "effort": "high",
            }
        )
    assert result["ok"] is True, result

    token = Path(launched[0][4])
    state_path = _adopt_child_handoff(
        tmp_path,
        runtime=runtime,
        agent_name=AGENT,
        project_key=str(binding_env["project"]),
        token=token,
    )
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["agent_id"] == AGENT_ID
    assert state["program"] == "codex-cli"
    with sqlite3.connect(server.DB_PATH) as connection:
        connection.execute(
            "UPDATE agents SET program='codex-cli' WHERE id=?", (AGENT_ID,)
        )

    launch_path, launch_id = prepare_mod.prepare(
        runtime, state, launch_kind="startup", history_mode="enabled", now=100.0
    )
    assert _record(binding_env, launch_path, launch_id) == "bound"
    assert server._codex_history_binding(AGENT, now=200.0)["history_binding"] == "bound"


def test_deck_badges_are_only_wired_in_the_card_renderer() -> None:
    html = (ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")
    card_start = html.index("function bay(a,i)")
    card_end = html.index("\nfunction render()", card_start)
    card = html[card_start:card_end]
    assert "? UNBOUND" in card
    assert "— NO HISTORY" in card
    assert html.count("? UNBOUND") == 1
    assert html.count("— NO HISTORY") == 1


# --- #125: a dashboard-spawned child (registered as "codex-cli") resumes
# through the bootstrap, which prepares with `--program codex`. -----------------


def _bound_codex_cli_child(env: dict) -> dict:
    """Bind one child launch whose registration spelled the program codex-cli."""

    registration = {**env["registration"], "program": "codex-cli"}
    launch_path, launch_id = prepare_mod.prepare(
        env["runtime"],
        registration,
        launch_kind="startup",
        history_mode="enabled",
        launch_origin="child",
        codex_mcp_profile="orrery-only",
        now=100.0,
    )
    assert _record(env, launch_path, launch_id) == "bound"
    receipt_path = env["runtime"] / "session_index" / f"{AGENT_ID}.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert receipt["program"] == "codex-cli"
    return receipt


def test_codex_cli_child_resumes_with_the_bootstrap_program_spelling(
    binding_env: dict,
) -> None:
    receipt = _bound_codex_cli_child(binding_env)

    # The same arguments agentstack-codex-bootstrap passes: --program codex.
    launch_path, launch_id = prepare_mod.prepare(
        binding_env["runtime"],
        {**binding_env["registration"], "program": "codex"},
        launch_kind="resume",
        history_mode="enabled",
        launch_origin="child",
        codex_mcp_profile="orrery-only",
        resume_session_id=SESSION_ID,
        now=200.0,
    )

    launch = json.loads(launch_path.read_text(encoding="utf-8"))
    assert launch["launch_id"] == launch_id
    assert launch["launch_kind"] == "resume"
    assert launch["fallback_launch_id"] == receipt["launch_id"]
    assert launch["fallback_receipt_id"] == receipt["receipt_id"]


def test_resume_check_only_accepts_the_other_spelling_and_writes_nothing(
    binding_env: dict,
) -> None:
    receipt = _bound_codex_cli_child(binding_env)
    runtime = binding_env["runtime"]
    launch_path = runtime / "codex_launches" / f"{AGENT_ID}.json"
    receipt_path = runtime / "session_index" / f"{AGENT_ID}.json"
    launch_before = launch_path.read_bytes()
    receipt_before = receipt_path.read_bytes()

    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "hooks" / "prepare-codex-session-binding.py"),
            "--check-only",
            "--runtime-dir", str(runtime),
            "--agent-id", str(AGENT_ID),
            "--agent-name", AGENT,
            "--project-key", binding_env["registration"]["project_key"],
            "--program", "codex",
            "--launch-kind", "resume",
            "--launch-origin", "child",
            "--codex-mcp-profile", "orrery-only",
            "--resume-session-id", SESSION_ID,
        ],
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    # The verified receipt's spelling, which the bootstrap then keeps.
    assert result.stdout == "codex-cli\n"
    assert launch_path.read_bytes() == launch_before
    assert receipt_path.read_bytes() == receipt_before
    assert prepare_mod.check_resume(
        runtime,
        {**binding_env["registration"], "program": "codex"},
        resume_session_id=SESSION_ID,
        launch_origin="child",
        codex_mcp_profile="orrery-only",
    ) == (receipt["launch_id"], receipt["receipt_id"], "codex-cli")


def test_resume_check_only_refuses_a_mismatch_without_writing(
    binding_env: dict,
) -> None:
    _bound_codex_cli_child(binding_env)
    runtime = binding_env["runtime"]
    launch_path = runtime / "codex_launches" / f"{AGENT_ID}.json"
    launch_before = launch_path.read_bytes()

    with pytest.raises(ValueError, match="does not match a verified prior receipt"):
        prepare_mod.check_resume(
            runtime,
            {**binding_env["registration"], "program": "codex"},
            resume_session_id="11111111-2222-3333-4444-555555555555",
            launch_origin="child",
            codex_mcp_profile="orrery-only",
        )
    # Another program family is still refused.
    with pytest.raises(ValueError, match="not for Codex CLI"):
        prepare_mod.check_resume(
            runtime,
            {**binding_env["registration"], "program": "claude-code"},
            resume_session_id=SESSION_ID,
            launch_origin="child",
            codex_mcp_profile="orrery-only",
        )
    assert launch_path.read_bytes() == launch_before


@pytest.mark.parametrize("original", ["codex-cli", "codex"])
def test_resume_closed_before_first_input_stays_resumable(
    binding_env: dict, monkeypatch: pytest.MonkeyPatch, original: str
) -> None:
    """#125 acceptance: resume, close before any prompt (no new SessionStart
    receipt), and the next dashboard resume is still ready."""

    monkeypatch.setattr(server, "_terminal_adapter", lambda: "macos")
    with sqlite3.connect(server.DB_PATH) as connection:
        connection.execute(
            "UPDATE agents SET program=? WHERE id=?", (original, AGENT_ID)
        )
    registration = {**binding_env["registration"], "program": original}
    launch_path, launch_id = prepare_mod.prepare(
        binding_env["runtime"],
        registration,
        launch_kind="startup",
        history_mode="enabled",
        launch_origin="child",
        codex_mcp_profile="orrery-only",
        now=100.0,
    )
    assert _record(binding_env, launch_path, launch_id) == "bound"
    # This fixture carries no retained child credential, so the capability
    # stops at that later gate; what matters is that the history gate before
    # it (the one that failed in #125 with no_history) passes before and after.
    before = server._resume_capability(AGENT, original, category="retired")
    assert before != "no_history"

    # The bootstrap's check does not know the spelling in advance ...
    *_nonces, program = prepare_mod.check_resume(
        binding_env["runtime"],
        {**binding_env["registration"], "program": "codex"},
        resume_session_id=SESSION_ID,
        launch_origin="child",
        codex_mcp_profile="orrery-only",
    )
    assert program == original
    # ... and re-registers and prepares under the verified receipt's spelling.
    with sqlite3.connect(server.DB_PATH) as connection:
        connection.execute(
            "UPDATE agents SET program=? WHERE id=?", (program, AGENT_ID)
        )
    prepare_mod.prepare(
        binding_env["runtime"],
        {**binding_env["registration"], "program": program},
        launch_kind="resume",
        history_mode="enabled",
        launch_origin="child",
        codex_mcp_profile="orrery-only",
        resume_session_id=SESSION_ID,
        now=200.0,
    )

    # No SessionStart(resume) arrives: the prior receipt stays authoritative.
    state = server._codex_history_binding(AGENT, now=250.0)
    assert state["history_binding"] == "bound", state
    after = server._resume_capability(AGENT, program, category="retired")
    assert after == before
    assert after != "no_history"
