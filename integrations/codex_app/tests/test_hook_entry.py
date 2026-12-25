from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import pytest

from agentstack_codex_app.hook_entry import (
    append_spool,
    forward_event,
    hook_output,
    is_codex_desktop_payload,
    normalize_event,
    runtime_dir_from_env,
    session_has_codex_desktop_transcript,
)


# Unix socket paths are capped near 104 bytes, so these tests need a *short*
# temp directory. macOS puts the real one at /private/tmp; Linux has no such
# path at all, and pointing at a directory that does not exist made every one
# of these fail there with FileNotFoundError. None means "use the platform
# default", which on Linux is /tmp and is already short.
SHORT_TMP_DIR = "/private/tmp" if os.path.isdir("/private/tmp") else None

def _transcript(tmp_path: Path, *, originator="Codex Desktop", session_id="session-example"):
    path = tmp_path / ".codex" / "sessions" / "2026" / "07" / "16" / (
        f"rollout-test-{session_id}.jsonl"
    )
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "type": "session_meta",
                "payload": {
                    "id": session_id,
                    "originator": originator,
                    "source": "vscode" if originator == "Codex Desktop" else "cli",
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    return path


def _raw_event(transcript_path=None):
    event = {
        "session_id": "session-example",
        "cwd": "/workspace/example",
        "model": "gpt-example",
        "hook_event_name": "UserPromptSubmit",
        "turn_id": "turn-example",
        "prompt": "private prompt must be dropped",
        "tool_input": {"secret": "must be dropped"},
    }
    if transcript_path is not None:
        event["transcript_path"] = str(transcript_path)
    return event


def test_normalize_event_drops_prompt_and_tool_data():
    event = normalize_event(_raw_event())
    assert event == {
        "schema_version": 1,
        "session_id": "session-example",
        "agent_id": None,
        "cwd": "/workspace/example",
        "model": "gpt-example",
        "hook_event_name": "UserPromptSubmit",
        "turn_id": "turn-example",
    }
    assert "private prompt" not in json.dumps(event)


def test_append_spool_is_private_jsonl(tmp_path):
    path = tmp_path / "runtime" / "events.jsonl"
    append_spool(normalize_event(_raw_event()), path)
    assert os.stat(path).st_mode & 0o777 == 0o600
    assert os.stat(path.parent).st_mode & 0o777 == 0o700
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["session_id"] == "session-example"


def test_forward_event_uses_unix_socket():
    with tempfile.TemporaryDirectory(prefix="cas-hook-", dir=SHORT_TMP_DIR) as directory:
        path = Path(directory) / "bridge.sock"
        received = []
        ready = threading.Event()

        def server():
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
                listener.bind(str(path))
                listener.listen(1)
                ready.set()
                connection, _ = listener.accept()
                with connection:
                    received.append(json.loads(connection.recv(65536)))
                    connection.sendall(b'{"ok":true}\n')

        thread = threading.Thread(target=server)
        thread.start()
        assert ready.wait(1)
        assert forward_event(normalize_event(_raw_event()), path, timeout=1) is True
        thread.join(timeout=1)
        assert received[0]["hook_event_name"] == "UserPromptSubmit"


def test_runtime_dir_does_not_depend_on_plugin_data():
    path = runtime_dir_from_env(
        {"PLUGIN_DATA": "/ignored/plugin/data", "AGENTSTACK_RUNTIME_DIR": "/runtime"}
    )
    assert path == type(path)("/runtime/codex-app")


def test_surface_filter_accepts_only_matching_codex_desktop_transcript(tmp_path):
    desktop = _transcript(tmp_path)
    cli = _transcript(
        tmp_path / "cli",
        originator="codex-tui",
    )

    assert is_codex_desktop_payload(
        _raw_event(desktop),
        codex_home=tmp_path / ".codex",
    )
    assert not is_codex_desktop_payload(
        _raw_event(cli),
        codex_home=tmp_path / "cli" / ".codex",
    )
    assert not is_codex_desktop_payload(
        _raw_event(),
        codex_home=tmp_path / ".codex",
    )
    assert not is_codex_desktop_payload(
        dict(_raw_event(desktop), session_id="other-session"),
        codex_home=tmp_path / ".codex",
    )
    assert session_has_codex_desktop_transcript(
        "session-example",
        sessions_root=tmp_path / ".codex" / "sessions",
    )
    assert not session_has_codex_desktop_transcript(
        "other-session",
        sessions_root=tmp_path / ".codex" / "sessions",
    )


def test_compressed_rollout_is_kept_only_when_allowed(tmp_path):
    sessions_root = tmp_path / ".codex" / "sessions"
    day = sessions_root / "2026" / "12" / "01"
    day.mkdir(parents=True)
    compressed = day / "rollout-2026-session-zst.jsonl.zst"
    compressed.write_bytes(b"\x28\xb5\x2f\xfd" + b"compressed")
    outside = tmp_path / "outside.jsonl.zst"
    outside.write_bytes(b"\x28\xb5\x2f\xfd" + b"outside")
    escaped = day / "rollout-2026-session-link.jsonl.zst"
    escaped.symlink_to(outside)

    assert not session_has_codex_desktop_transcript(
        "session-zst",
        sessions_root=sessions_root,
    )
    assert session_has_codex_desktop_transcript(
        "session-zst",
        sessions_root=sessions_root,
        allow_compressed=True,
    )
    assert not session_has_codex_desktop_transcript(
        "session-link",
        sessions_root=sessions_root,
        allow_compressed=True,
    )


@pytest.mark.parametrize(
    ("event_name", "agent_id", "reserved"),
    [
        ("UserPromptSubmit", None, False),
        ("SessionStart", None, True),
        ("SubagentStart", "subagent-example", True),
    ],
)
def test_hook_entry_spools_without_bridge_unless_identity_is_reserved(
    tmp_path, event_name, agent_id, reserved
):
    script = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "agentstack_codex_app"
        / "hook_entry.py"
    )
    runtime = tmp_path / "runtime"
    transcript = _transcript(tmp_path)
    environment = os.environ.copy()
    environment["AGENTSTACK_CODEX_APP_RUNTIME_DIR"] = str(runtime)
    environment["CODEX_HOME"] = str(tmp_path / ".codex")
    environment["AGENTSTACK_RESERVED_IDENTITY"] = "1" if reserved else "0"
    payload = dict(_raw_event(transcript), hook_event_name=event_name, agent_id=agent_id)
    result = subprocess.run(
        [sys.executable, str(script)],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        env=environment,
        timeout=2,
    )
    assert result.returncode == 0
    assert result.stdout == ""
    spool = runtime / "hook-events.jsonl"
    if reserved:
        assert not spool.exists()
    else:
        assert "private prompt" not in spool.read_text(encoding="utf-8")


def test_hook_entry_skips_cli_and_ephemeral_payloads_without_spooling(tmp_path):
    script = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "agentstack_codex_app"
        / "hook_entry.py"
    )
    runtime = tmp_path / "runtime"
    cli_transcript = _transcript(tmp_path, originator="codex-tui")
    environment = os.environ.copy()
    environment["AGENTSTACK_CODEX_APP_RUNTIME_DIR"] = str(runtime)
    environment["CODEX_HOME"] = str(tmp_path / ".codex")

    for payload in (_raw_event(cli_transcript), _raw_event()):
        result = subprocess.run(
            [sys.executable, str(script)],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            env=environment,
            timeout=2,
        )
        assert result.returncode == 0
        assert result.stdout == ""
    assert not (runtime / "hook-events.jsonl").exists()


def test_post_tool_use_pending_response_becomes_short_system_message():
    event = normalize_event(dict(_raw_event(), hook_event_name="PostToolUse"))
    output = hook_output(
        event,
        {
            "ok": True,
            "pending": {
                "count": 2,
                "agent_name": "Calm-Noether",
                "project_key": "/workspace/example",
                "subject": "must not be copied",
            },
        },
    )
    assert output["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
    assert "agentstack.fetch_inbox" in output["hookSpecificOutput"]["additionalContext"]
    assert output["systemMessage"] == "AgentStack: 2 pending messages for Calm-Noether."
    assert "must not be copied" not in json.dumps(output)


def test_user_prompt_submit_pending_returns_context_and_stop_is_ignored():
    pending_response = {
        "ok": True,
        "pending": {
            "count": 1,
            "agent_name": "Calm-Noether",
            "project_key": "/workspace/example",
        },
    }
    ups = normalize_event(dict(_raw_event(), hook_event_name="UserPromptSubmit"))
    output = hook_output(ups, pending_response)
    assert output["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"
    context = output["hookSpecificOutput"]["additionalContext"]
    assert "agentstack.fetch_inbox" in context
    assert "Unless the user says otherwise" in context
    assert "session_id" not in context
    assert output["systemMessage"] == "AgentStack: 1 pending message for Calm-Noether."

    stop = normalize_event(dict(_raw_event(), hook_event_name="Stop"))
    assert hook_output(stop, pending_response) is None


def test_session_start_response_supplies_exact_proxy_bootstrap_identity():
    event = normalize_event(dict(_raw_event(), hook_event_name="SessionStart"))
    output = hook_output(event, {"ok": True})
    context = output["hookSpecificOutput"]["additionalContext"]
    assert output["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert 'session_id="session-example"' in context
    assert "agent_id=null" in context
    assert "agentstack.bootstrap" in context
    assert "AGENT_NAME" in context
    assert "TMUX" in context
    assert "identity is unknown" in context
