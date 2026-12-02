"""Native context observation, identity, bounded I/O, and legacy fallback."""
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import time

import pytest

from dashboard import context_observation as context, claude_quota_observe
import dashboard.server as server

SID = "12345678-abcd-1234-abcd-123456789abc"
OTHER = "87654321-abcd-1234-abcd-123456789abc"
ROOT = Path(__file__).resolve().parents[1]


def _claude_payload(path, used=42.6, sid=SID):
    return {"session_id": sid, "transcript_path": str(path),
            "context_window": {"used_percentage": used, "context_window_size": 200000}}


def _line(record):
    return json.dumps(record) + "\n"


def _header(sid=SID):
    return {"type": "session_meta", "payload": {"id": sid}}


def _count(tokens=56000, window=100000, total=9000000, *, observed_at=None):
    observed_at = time.time() if observed_at is None else observed_at
    return {"timestamp": datetime.fromtimestamp(observed_at, timezone.utc).isoformat(),
            "type": "event_msg", "payload": {"type": "token_count", "info": {
        "model_context_window": window, "last_token_usage": {"total_tokens": tokens},
        "total_token_usage": {"total_tokens": total},
    }}}


def _rollout(tmp_path, *records, sid=SID):
    file = tmp_path / "rollout.jsonl"
    file.write_text("".join(map(_line, (_header(sid), *records))))
    return file


def test_claude_snapshot_is_session_bound_and_private(tmp_path):
    path = tmp_path / "claude.jsonl"
    path.touch()
    context.observe_claude(tmp_path, _claude_payload(path))
    sample = context.claude_context(tmp_path, SID, str(path), 1)
    assert sample == {"ctx_used": 43, "ctx_window": "200000", "ctx_window_tokens": 200000}
    assert not context.claude_context(tmp_path, OTHER, str(path), 1)
    assert not context.claude_context(tmp_path, SID, str(tmp_path / "other.jsonl"), 1)
    assert not context.claude_context(tmp_path, SID, str(path), time.time() + 10)
    if os.name != "nt":
        assert (tmp_path / "claude-context" / f"{SID}.json").stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("invalid", [True, "43", -1, 101, float("nan"), None])
def test_claude_invalid_new_sample_replaces_old_sample(tmp_path, invalid):
    path = tmp_path / "claude.jsonl"
    path.touch()
    context.observe_claude(tmp_path, _claude_payload(path))
    context.observe_claude(tmp_path, _claude_payload(path, invalid))
    assert not context.claude_context(tmp_path, SID, str(path), 1)


def test_claude_wrapping_preserves_stdout_and_records_native_context(tmp_path, monkeypatch, capsys):
    path = tmp_path / "claude.jsonl"
    path.touch()
    monkeypatch.setenv("AGENTSTACK_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(_claude_payload(path))))
    monkeypatch.setattr(claude_quota_observe, "_delegate", lambda command, raw: (print("custom") or 0))
    assert claude_quota_observe.main(["--exec", "custom"]) == 0
    assert capsys.readouterr().out == "custom\n"
    assert context.claude_context(tmp_path, SID, str(path), 1)["ctx_used"] == 43


def test_installed_statusline_keeps_settings_and_delegate_under_a_custom_install(tmp_path):
    home, installed = tmp_path / "home", tmp_path / "custom-install"
    home.mkdir()
    installed.mkdir()
    (installed / "install-state.json").write_text("{}\n")
    installer = (ROOT / "scripts/install.sh").read_text()
    start = installer.index("GEMINI_RUNTIME_FILES=(")
    end = installer.index("# The child MCP proxy", start)
    # Apply the real copy rule to a small dashboard distribution fixture.
    source = tmp_path / "component/dashboard"
    source.mkdir(parents=True)
    for name in ("claude_quota_observe.py", "context_observation.py", "server.py"):
        shutil.copyfile(ROOT / "dashboard" / name, source / name)
    env = {"HOME": str(home), "PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1"}
    copy_core = installer[start:end] + '\nDRY_RUN=false\nplan() { :; }\ncopy_core_tree "$1" "$2" dashboard'
    subprocess.run(["/bin/bash", "-c", copy_core, "fixture", str(source), str(installed / "dashboard")],
                   env=env, check=True)
    helper = installed / "dashboard/claude_quota_observe.py"
    transcript = tmp_path / "fixture.jsonl"
    transcript.touch()
    payload = _claude_payload(transcript)
    payload["model"] = {"display_name": "Fixture"}
    payload["rate_limits"] = {"five_hour": {"used_percentage": 17}}
    raw = "  " + json.dumps(payload) + "\n"
    settings = home / ".claude/settings.json"
    settings.parent.mkdir()
    delegate = tmp_path / "status.py"
    delegated_input = tmp_path / "delegated.json"
    delegate.write_text(
        "import pathlib, sys\n"
        "pathlib.Path(sys.argv[1]).write_text(sys.stdin.read())\n"
        "print('ctx: 12% used')\n"
        "print('custom notice', file=sys.stderr)\n"
        "raise SystemExit(7)\n"
    )
    command = [sys.executable, str(helper), "--exec", sys.executable, str(delegate), str(delegated_input)]
    settings.write_text(json.dumps({"statusLine": {"type": "command", "command": shlex.join(command)},
                                    "fixture_existing_setting": [1, 2]}))
    initial = settings.read_bytes()

    def run(argv, **overrides):
        return subprocess.run(argv, env={**env, **overrides}, cwd=home, input=raw,
                              text=True, capture_output=True, timeout=10)

    assert run([sys.executable, str(helper)]).stdout == "[Fixture] | ctx: 43% used | 5h 83% left\n"
    runtime = installed / "runtime"
    assert context.claude_context(runtime, SID, str(transcript), 1)["ctx_used"] == 43
    assert (runtime / "claude-quota.json").is_file()
    assert not (home / ".agentstack").exists()
    cli = shlex.split(json.loads(settings.read_text())["statusLine"]["command"])
    for options in ({}, {"AGENTSTACK_RUNTIME_DIR": str(transcript)}):
        observed = run(cli, **options)
        assert (observed.stdout, observed.stderr, observed.returncode) == ("ctx: 12% used\n", "custom notice\n", 7)
        assert delegated_input.read_text() == raw
    explicit_runtime, explicit_quota = tmp_path / "explicit-runtime", tmp_path / "explicit/quota.json"
    observed = run([sys.executable, str(helper)], AGENTSTACK_RUNTIME_DIR=str(explicit_runtime),
                   AGENTSTACK_CLAUDE_QUOTA_SNAPSHOT=str(explicit_quota))
    assert observed.returncode == 0 and explicit_quota.is_file()
    assert context.claude_context(explicit_runtime, SID, str(transcript), 1)["ctx_used"] == 43
    assert not (explicit_runtime / "claude-quota.json").exists()
    assert settings.read_bytes() == initial


def test_claude_compact_and_replaced_transcript_require_a_fresh_observation(tmp_path):
    transcript = tmp_path / "transcript.jsonl"
    transcript.touch()
    context.observe_claude(tmp_path, _claude_payload(transcript))
    assert context.claude_context(tmp_path, SID, str(transcript), 1)["ctx_used"] == 43
    transcript.write_text(_line({"type": "system", "subtype": "compact_boundary", "sessionId": SID}))
    assert not context.claude_context(tmp_path, SID, str(transcript), 1)
    snapshot = tmp_path / "claude-context" / f"{SID}.json"
    assert str(transcript) not in snapshot.read_text()
    context.observe_claude(tmp_path, _claude_payload(transcript, 8))
    assert context.claude_context(tmp_path, SID, str(transcript), 1)["ctx_used"] == 8
    replacement = tmp_path / "replacement"
    replacement.write_bytes(transcript.read_bytes())
    replacement.replace(transcript)
    assert not context.claude_context(tmp_path, SID, str(transcript), 1)


def test_claude_accepts_an_existing_configured_transcript_directory(tmp_path):
    projects = tmp_path / "projects"
    projects.mkdir()
    transcript = projects / "fixture.jsonl"
    transcript.touch()
    configured = tmp_path / "configured-projects"
    configured.symlink_to(projects, target_is_directory=True)
    context.observe_claude(tmp_path, _claude_payload(configured / transcript.name))
    assert context.claude_context(tmp_path, SID, str(transcript), 1)["ctx_used"] == 43
    other = tmp_path / "other-projects"
    other.mkdir()
    (other / transcript.name).touch()
    configured.unlink()
    configured.symlink_to(other, target_is_directory=True)
    assert not context.claude_context(tmp_path, SID, str(configured / transcript.name), 1)


def test_codex_latest_context_not_accumulated_tokens(tmp_path):
    path = _rollout(tmp_path, _count(tokens=20000), _count(tokens=56000))
    assert context.codex_context(SID, str(path), 1) == {
        "ctx_used": 50, "ctx_window": "100000", "ctx_window_tokens": 100000,
    }
    assert not context.codex_context(OTHER, str(path), 1)


def test_codex_accepts_long_session_meta(tmp_path):
    header = _header()
    header["payload"]["base_instructions"] = {"text": "x" * (70 * 1024)}
    path = tmp_path / "rollout.jsonl"
    path.write_text(_line(header) + _line(_count()))
    assert context.codex_context(SID, str(path), 1)["ctx_used"] == 50


def test_codex_resume_waits_for_a_count_from_the_current_launch(tmp_path):
    launched = time.time() - 5
    path = _rollout(tmp_path, _count(observed_at=launched - 1))
    assert not context.codex_context(SID, str(path), launched)
    with path.open("a") as stream:
        stream.write(_line(_count(tokens=12000, observed_at=launched + 1)))
    assert context.codex_context(SID, str(path), launched)["ctx_used"] == 0


def test_codex_compaction_invalidates_preceding_sample_and_new_count_restores_it(tmp_path):
    path = _rollout(tmp_path, _count(), {"type": "compacted", "payload": {}})
    assert not context.codex_context(SID, str(path), 1)
    with path.open("a") as stream:
        stream.write(_line(_count(tokens=12000)))
    assert context.codex_context(SID, str(path), 1)["ctx_used"] == 0


def test_codex_ignores_quota_only_but_rejects_incomplete_tail(tmp_path):
    path = _rollout(tmp_path, _count(), {"type": "event_msg", "payload": {"type": "token_count", "info": None}})
    assert context.codex_context(SID, str(path), 1)["ctx_used"] == 50
    with path.open("a") as stream:
        stream.write('{"type":"compacted"')
    assert not context.codex_context(SID, str(path), 1)


def test_codex_rollback_and_rollout_alias_do_not_publish_a_previous_sample(tmp_path):
    path = _rollout(tmp_path, _count())
    with path.open("a") as stream:
        stream.write(_line({"type": "event_msg", "payload": {"type": "thread_rolled_back"}}))
    assert not context.codex_context(SID, str(path), 1)
    with path.open("a") as stream:
        stream.write(_line(_count(tokens=12000)))
    assert context.codex_context(SID, str(path), 1)["ctx_used"] == 0
    alias = tmp_path / "alias.jsonl"
    alias.symlink_to(path)
    assert not context.codex_context(SID, str(alias), 1)


def test_codex_bounded_tail_and_cache_invalidation(tmp_path, monkeypatch):
    path = _rollout(tmp_path, {"type": "response_item", "payload": {"text": "x" * 2000000}}, _count())
    original = context._open_regular
    opened = []

    def tracked(path):
        opened.append(path)
        return original(path)

    monkeypatch.setattr(context, "_open_regular", tracked)
    assert context.codex_context(SID, str(path), 1)["ctx_used"] == 50
    assert context.codex_context(SID, str(path), 1)["ctx_used"] == 50
    assert len(opened) == 1
    with path.open("a") as stream:
        stream.write(_line(_count(tokens=100000)))
    assert context.codex_context(SID, str(path), 1)["ctx_used"] == 100
    assert len(opened) == 2


@pytest.mark.parametrize("tokens", [True, "56000", -1, None])
def test_codex_does_not_infer_from_invalid_last_usage(tmp_path, tokens):
    path = _rollout(tmp_path, _count(tokens=tokens))
    assert not context.codex_context(SID, str(path), 1)


def test_roster_direct_priority_and_fallback(tmp_path, monkeypatch):
    path = _rollout(tmp_path, _count())
    row = {"name": "ExactCodex", "running": True, "program": "codex-cli", "history_binding": "bound",
           "history_session_id": SID, "transcript_path": str(path), "ctx_used": 12}
    session = {"created": 1}
    registration = {"agent_id": 1}
    provenance = {"launch_origin": "child", "expected_at": 1}
    monkeypatch.setattr(server, "_card_codex_provenance", lambda *_: provenance)
    monkeypatch.setattr(server, "_card_child_state", lambda *_: {})
    monkeypatch.setattr(server, "_permission_resident_reason", lambda *_, **__: "")
    monkeypatch.setattr(server, "_card_process_permissions", lambda *_: {})
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))

    def card(fields):
        return {**fields, **server._agent_card_fields(fields, session, {}, registration, ())}

    assert card(row)["ctx_used"] == 50
    for fields in ({"history_binding": "unbound"}, {"running": False}, {"reader_phase": "compacting"}):
        assert card({**row, **fields})["ctx_used"] == 12
    provenance.clear()
    assert card(row)["ctx_used"] == 12


@pytest.mark.parametrize(("program", "provider", "used"), [("codex-cli", "codex", 50), ("claude-code", "claude", 43)])
def test_graph_reads_the_bound_context_and_keeps_pane_fallback(tmp_path, monkeypatch, program, provider, used):
    path = _rollout(tmp_path, _count())
    if provider == "claude":
        context.observe_claude(tmp_path, _claude_payload(path))
    name = "ExactFixture"
    session = {"title": "", "cmd": provider, "created": 1}
    node = {"name": name, "program": program, "last_active": 1}
    binding = {"history_binding": "bound", "history_session_id": SID, "transcript_path": str(path)}
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
    monkeypatch.setattr(server, "DB_PATH", str(tmp_path / "mail.sqlite3"))
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(server, "SESSION_INDEX_DIR", str(tmp_path / "session_index"))
    monkeypatch.setattr(server, "_raw_graph", lambda: {"nodes": [node]})
    monkeypatch.setattr(server, "_graph_keep", lambda *_: ({name}, 1, {name: session}, {}, None))
    monkeypatch.setattr(server, "_agent_process_alive", lambda *_: True)
    pane = {"ctx_used": 12}
    monkeypatch.setattr(server, "_agent_runtime", lambda *_: pane)
    monkeypatch.setattr(server, "_resume_registration", lambda *_: {"agent_id": 1})
    monkeypatch.setattr(server, "_history_binding_fields", lambda *_, **__: binding)
    monkeypatch.setattr(server, "_card_codex_provenance",
                        lambda *_: {"launch_origin": "standalone", "expected_at": 1})
    for helper in ("_deliverables_index", "_annotations", "_name_substitutions", "_persistent_profiles"):
        monkeypatch.setattr(server, helper, dict)
    assert server.graph_payload(7, False)["nodes"][0]["ctx_used"] == used
    pane["_reader_compaction"] = (provider, 0)
    assert server.graph_payload(7, False)["nodes"][0]["ctx_used"] == 12
    pane.pop("_reader_compaction")
    binding["history_session_id"] = OTHER
    assert server.graph_payload(7, False)["nodes"][0]["ctx_used"] == 12
    binding["history_session_id"] = SID
    binding["history_binding"] = "pending"
    assert server.graph_payload(7, False)["nodes"][0]["ctx_used"] == 12
