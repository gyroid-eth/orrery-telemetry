"""Per-agent conversation usage totals (request count and input tokens)."""
from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from dashboard import conversation_usage, server
from test_agent_lookup import world  # noqa: F401  (fixture)


def _write_jsonl(path: Path, rows: list[dict]) -> str:
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    return str(path)


def _zstd_compress(data: bytes) -> bytes:
    try:
        from compression import zstd
        return zstd.compress(data)
    except ImportError:
        if shutil.which("zstd") is None:
            pytest.skip("no Zstandard encoder")
        return subprocess.run(["zstd", "-qc"], input=data, capture_output=True, check=True).stdout


def _binding(program: str, path: str | None, sid: str | None, state: str = "bound") -> dict:
    return {
        "program": program,
        "history_binding": state,
        "transcript_path": path,
        "history_session_id": sid,
    }


def _hermes_sessions_db(path: Path, rows: list[tuple]) -> str:
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT, model_config TEXT,"
        " parent_session_id TEXT, end_reason TEXT, api_call_count INTEGER,"
        " input_tokens INTEGER, cache_read_tokens INTEGER, cache_write_tokens INTEGER)"
    )
    con.executemany(
        "INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    con.commit()
    con.close()
    return str(path)


def test_claude_dedupes_request_ids_filters_session_and_handles_compaction(tmp_path):
    path = _write_jsonl(tmp_path / "claude.jsonl", [
        {"type": "user", "sessionId": "sid-1", "message": {"content": "private prompt"}},
        {"type": "assistant", "sessionId": "sid-1", "requestId": "req-1",
         "message": {"content": [{"type": "text", "text": "private reply"}],
                     "usage": {"input_tokens": 100, "cache_read_input_tokens": 40,
                               "cache_creation_input_tokens": 10}}},
        # Same requestId streamed again with updated token count -> counted once with max.
        {"type": "assistant", "sessionId": "sid-1", "requestId": "req-1",
         "message": {"content": [{"type": "text", "text": "more"}],
                     "usage": {"input_tokens": 120, "cache_read_input_tokens": 50,
                               "cache_creation_input_tokens": 10}}},
        # Sidechain and other sessionId must not leak into this conversation.
        {"type": "assistant", "sessionId": "sid-1", "requestId": "req-side", "isSidechain": True,
         "message": {"usage": {"input_tokens": 9999}}},
        {"type": "assistant", "sessionId": "sid-old", "requestId": "req-old",
         "message": {"usage": {"input_tokens": 8888}}},
        # Compaction marker keeps the conversation total cumulative.
        {"type": "system", "subtype": "compact_boundary", "sessionId": "sid-1"},
        {"type": "assistant", "sessionId": "sid-1", "requestId": "req-2",
         "message": {"usage": {"input_tokens": 300, "cache_read_input_tokens": 0,
                               "cache_creation_input_tokens": 25}}},
    ])
    result = conversation_usage.read(_binding("claude-code", path, "sid-1"))
    # input_tokens includes cache read + cache creation: (120+300) + (50+0) + (10+25) = 505.
    assert result == {
        "available": True,
        "requests": 2,
        "input_tokens": 505,
        "cache_read_tokens": 50,
        "cache_creation_tokens": 35,
        "source": "claude_transcript",
        "reason": None,
    }
    assert "private" not in json.dumps(result)


def test_claude_distinguishes_zero_requests_from_mismatch(tmp_path):
    empty = _write_jsonl(tmp_path / "empty.jsonl", [
        {"type": "user", "sessionId": "sid-1", "message": {"content": "hi"}},
    ])
    assert conversation_usage.read(_binding("claude", empty, "sid-1")) == {
        "available": True,
        "requests": 0,
        "input_tokens": 0,
        "cache_read_tokens": 0,
        "cache_creation_tokens": 0,
        "source": "claude_transcript",
        "reason": None,
    }
    mismatch = conversation_usage.read(_binding("claude", empty, "sid-other"))
    assert mismatch["available"] is False
    assert mismatch["requests"] is None and mismatch["input_tokens"] is None
    assert mismatch["reason"] == "session_mismatch"


def test_codex_uses_cumulative_total_and_dedupes_repeats(tmp_path):
    rows = [
        {"type": "session_meta", "payload": {"id": "codex-1"}},
        {"type": "event_msg", "payload": {"type": "token_count", "info": {
            "total_token_usage": {"input_tokens": 200, "cached_input_tokens": 50,
                                  "output_tokens": 20, "total_tokens": 220}}}},
        # Repeated quota update with identical cumulative totals -> not a new request.
        {"type": "event_msg", "payload": {"type": "token_count", "info": {
            "total_token_usage": {"input_tokens": 200, "cached_input_tokens": 50,
                                  "output_tokens": 20, "total_tokens": 220}}}},
        {"type": "event_msg", "payload": {"type": "token_count", "info": {
            "total_token_usage": {"input_tokens": 550, "cached_input_tokens": 120,
                                  "output_tokens": 60, "total_tokens": 610}}}},
    ]
    plain = _write_jsonl(tmp_path / "rollout.jsonl", rows)
    expected = {
        "available": True,
        "requests": 2,
        "input_tokens": 550,
        "cache_read_tokens": 120,
        "cache_creation_tokens": None,
        "source": "codex_rollout",
        "reason": None,
    }
    assert conversation_usage.read(_binding("codex-cli", plain, "codex-1")) == expected

    wrong = conversation_usage.read(_binding("codex", plain, "codex-old"))
    assert wrong["available"] is False and wrong["reason"] == "session_mismatch"
    assert wrong["requests"] is None and wrong["input_tokens"] is None

    archive = tmp_path / "rollout.jsonl.zst"
    archive.write_bytes(_zstd_compress(Path(plain).read_bytes()))
    assert conversation_usage.read(_binding("codex", str(archive), "codex-1")) == expected


def test_codex_zero_token_counts_is_available_zero(tmp_path):
    plain = _write_jsonl(tmp_path / "zero.jsonl", [
        {"type": "session_meta", "payload": {"id": "codex-zero"}},
    ])
    assert conversation_usage.read(_binding("codex", plain, "codex-zero")) == {
        "available": True,
        "requests": 0,
        "input_tokens": 0,
        "cache_read_tokens": 0,
        "cache_creation_tokens": None,
        "source": "codex_rollout",
        "reason": None,
    }


def test_dsh_sums_assistant_usage_including_cache_and_supports_zstd(tmp_path):
    rows = [
        {"type": "turn/start", "seq": 1, "data": {"turn": 1}},
        {"type": "assistant/message", "seq": 2, "data": {
            "message": {"content": [{"type": "text", "text": "secret"}]},
            "usage": {"inputTokens": 100, "cacheReadTokens": 30, "cacheWriteTokens": 15}}},
        # Replayed event with same seq -> counted once.
        {"type": "assistant/message", "seq": 2, "data": {
            "message": {"content": [{"type": "text", "text": "secret"}]},
            "usage": {"inputTokens": 100, "cacheReadTokens": 30, "cacheWriteTokens": 15}}},
        {"type": "assistant/message", "seq": 3, "data": {
            "message": {"content": []},
            "usage": {"inputTokens": 250, "cacheReadTokens": 0, "cacheWriteTokens": 5}}},
    ]
    plain = _write_jsonl(tmp_path / "dsh.jsonl", rows)
    # input_tokens includes cache read + cache write: (100+250) + (30+0) + (15+5) = 400.
    expected = {
        "available": True,
        "requests": 2,
        "input_tokens": 400,
        "cache_read_tokens": 30,
        "cache_creation_tokens": 20,
        "source": "dsh_session",
        "reason": None,
    }
    assert conversation_usage.read(_binding("dsh", plain, "dsh-1")) == expected
    assert "secret" not in json.dumps(expected)

    archive = tmp_path / "dsh.jsonl.zstd"
    archive.write_bytes(_zstd_compress(Path(plain).read_bytes()))
    assert conversation_usage.read(_binding("dsh", str(archive), "dsh-1")) == expected


def test_hermes_sums_compression_chain_and_excludes_branch_reset_subagent(tmp_path):
    db = _hermes_sessions_db(tmp_path / "state.db", [
        ("root", "cli", None, None, "compression", 3, 100, 50, 10),
        ("comp-1", "cli", None, "root", None, 4, 200, 80, 20),
        ("branch-1", "cli", json.dumps({"_branched_from": "root"}), "root", None, 9, 999, 0, 0),
        ("reset-1", "cli", json.dumps({"_reset_from": "root"}), "root", None, 8, 888, 0, 0),
        ("sub-1", "tool", None, "root", None, 7, 777, 0, 0),
    ])
    # root + comp-1: requests=7, input=(100+200)+(50+80)+(10+20)=460, read=130, write=30
    assert conversation_usage.read(_binding("hermes", db, "comp-1")) == {
        "available": True,
        "requests": 7,
        "input_tokens": 460,
        "cache_read_tokens": 130,
        "cache_creation_tokens": 30,
        "source": "hermes_state",
        "reason": None,
    }
    # Branch/reset/subagent do not add their parent's tokens.
    assert conversation_usage.read(_binding("hermes", db, "branch-1"))["requests"] == 9
    assert conversation_usage.read(_binding("hermes", db, "reset-1"))["requests"] == 8
    assert conversation_usage.read(_binding("hermes", db, "sub-1"))["requests"] == 7

    missing = conversation_usage.read(_binding("hermes", db, "nope"))
    assert missing["available"] is False and missing["reason"] == "session_mismatch"

    legacy = tmp_path / "legacy.db"
    con = sqlite3.connect(legacy)
    con.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY)")
    con.execute("INSERT INTO sessions VALUES ('s1')")
    con.commit()
    con.close()
    old = conversation_usage.read(_binding("hermes", str(legacy), "s1"))
    assert old["available"] is False and old["reason"] == "unreadable"


def test_hermes_wal_updates_are_not_cached(tmp_path):
    conversation_usage._clear_cache()
    db_path = tmp_path / "wal-state.db"
    db = _hermes_sessions_db(db_path, [
        ("s-wal", "cli", None, None, None, 6, 100, 20, 5),
    ])
    writer = sqlite3.connect(db)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.commit()
        before = db_path.stat()
        first = conversation_usage.read(_binding("hermes", db, "s-wal"))
        assert first["available"] is True and first["requests"] == 6

        writer.execute(
            "UPDATE sessions SET api_call_count = 7, input_tokens = 140 WHERE id = 's-wal'"
        )
        writer.commit()
        after = db_path.stat()
        assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)

        second = conversation_usage.read(_binding("hermes", db, "s-wal"))
        assert second["available"] is True
        assert second["requests"] == 7
        assert second["input_tokens"] == 165
    finally:
        writer.close()


@pytest.mark.parametrize("program", ["agy", "antigravity", "antigravity-cli"])
def test_unsupported_harnesses_return_unavailable_with_reason(tmp_path, program):
    path = _write_jsonl(tmp_path / "x.jsonl", [{"type": "assistant"}])
    result = conversation_usage.read(_binding(program, path, "s1"))
    assert result["available"] is False
    assert result["requests"] is None and result["input_tokens"] is None
    assert result["reason"] == "unsupported_harness"


def test_failed_reads_are_not_cached(tmp_path, monkeypatch):
    conversation_usage._clear_cache()
    path = _write_jsonl(tmp_path / "retry.jsonl", [
        {"type": "assistant", "sessionId": "sid-1", "requestId": "r1",
         "message": {"usage": {"input_tokens": 10, "cache_read_input_tokens": 5,
                               "cache_creation_input_tokens": 2}}},
    ])
    calls = [0]
    original = conversation_usage._read_claude

    def flaky(p, sid, deadline):
        calls[0] += 1
        if calls[0] == 1:
            return conversation_usage._unavailable("timeout")
        return original(p, sid, deadline)

    monkeypatch.setattr(conversation_usage, "_read_claude", flaky)
    first = conversation_usage.read(_binding("claude", path, "sid-1"))
    assert first["available"] is False and first["reason"] == "timeout"
    second = conversation_usage.read(_binding("claude", path, "sid-1"))
    assert second["available"] is True and second["input_tokens"] == 17
    assert calls[0] == 2
    # Third call hits the cache for the successful result.
    third = conversation_usage.read(_binding("claude", path, "sid-1"))
    assert third == second and calls[0] == 2


def test_unbound_missing_and_symlink_return_unavailable_not_zero(tmp_path):
    unbound = conversation_usage.read(_binding("claude", None, None, state="unbound"))
    assert unbound["available"] is False and unbound["reason"] == "not_bound"
    assert unbound["requests"] is None and unbound["input_tokens"] is None

    missing = conversation_usage.read(_binding("claude", str(tmp_path / "nope.jsonl"), "s1"))
    assert missing["available"] is False and missing["reason"] == "unreadable"

    real = tmp_path / "real.jsonl"
    _write_jsonl(real, [{"type": "user", "sessionId": "s1"}])
    link = tmp_path / "link.jsonl"
    link.symlink_to(real)
    sym = conversation_usage.read(_binding("claude", str(link), "s1"))
    assert sym["available"] is False and sym["reason"] == "unreadable"


def test_http_history_binding_requires_usage_query_param(world, monkeypatch, tmp_path):  # noqa: F811
    transcript = _write_jsonl(tmp_path / "live.jsonl", [
        {"type": "assistant", "sessionId": "sid-LiveClaude", "requestId": "r1",
         "message": {"usage": {"input_tokens": 77, "cache_read_input_tokens": 11,
                               "cache_creation_input_tokens": 3}}},
    ])
    child_dir = tmp_path / "runtime" / "child-agents"
    child_dir.mkdir(parents=True)
    child_state = child_dir / "LiveClaude.json"
    child_state.write_text(json.dumps({
        "agent_name": "LiveClaude",
        "project_key": server._project_key(),
        "spawn_tools": {"efficient_file_io": True},
    }), encoding="utf-8")
    child_state.chmod(0o600)
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(server, "_claude_history_binding", lambda name, **_kw: {
        "history_binding": "bound", "transcript_path": transcript,
        "history_binding_reason": "", "history_binding_reason_code": "bound",
        "history_session_id": f"sid-{name}", "history_receipt_ts": "2026-11-04T00:00:00Z",
    })

    # Track calls to prove plain history-binding never scans the transcript.
    usage_calls = []
    real_read = server.conversation_usage.read
    monkeypatch.setattr(server.conversation_usage, "read",
                        lambda row: usage_calls.append(row) or real_read(row))

    base_row = server.history_binding_row("LiveClaude")
    assert set(base_row) == set(server.HISTORY_BINDING_FIELDS)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{httpd.server_port}/api/agents/LiveClaude/history-binding", timeout=10
        ) as response:
            plain = json.loads(response.read())["agent"]
            assert response.status == 200
        assert set(plain) == set(server.HISTORY_BINDING_FIELDS)
        assert usage_calls == []

        with urllib.request.urlopen(
            f"http://127.0.0.1:{httpd.server_port}/api/agents/LiveClaude/history-binding?usage=1", timeout=10
        ) as response:
            with_usage = json.loads(response.read())["agent"]
            assert response.status == 200
        assert len(usage_calls) == 1
        assert with_usage["efficient_file_io"] is True
        assert with_usage["usage"] == {
            "available": True,
            "requests": 1,
            "input_tokens": 91,
            "cache_read_tokens": 11,
            "cache_creation_tokens": 3,
            "source": "claude_transcript",
            "reason": None,
        }
    finally:
        httpd.shutdown()
        httpd.server_close()
