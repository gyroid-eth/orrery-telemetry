"""Decode-only readers against isolated native history and rate files."""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from dashboard import decode_rate, mobile_projection, server


def write(path, value):
    path.write_text(value if isinstance(value, str) else json.dumps(value))
    os.chmod(path, 0o600)
    return str(path)


def write_rows(path, rows):
    return write(path, "".join(json.dumps(row) + "\n" for row in rows))


def stamp(seconds, *, now=None):
    return ((now or datetime.now(timezone.utc)) + timedelta(seconds=seconds)).isoformat()


def assistant(at, *, sid="s", request="a", output=40):
    return {"type": "assistant", "timestamp": at, "sessionId": sid, "requestId": request,
            "message": {"usage": {"output_tokens": output}}}


def user(at, *, sid="s"):
    return {"type": "user", "timestamp": at, "sessionId": sid}


def session_meta(at, *, sid="s"):
    return {"type": "session_meta", "timestamp": at, "payload": {"id": sid}}


def token_count(at, output, *, total=None):
    info = {"last_token_usage": {"output_tokens": output}}
    if total is not None:
        info["total_token_usage"] = total
    return {"type": "event_msg", "timestamp": at,
            "payload": {"type": "token_count", "info": info}}


def test_direct_dashboard_entry_reads_decode_evidence(tmp_path):
    now = datetime.now(timezone.utc)
    rollout = write_rows(tmp_path / "rollout.jsonl", [
        session_meta(stamp(-5, now=now)), token_count(stamp(-1, now=now), 60),
    ])
    write(tmp_path / "decode.json", {"session_id": "s", "tps": 42, "at": now.timestamp(),
          "active": True, "source": "stream", "estimated": True})
    # The installed service puts dashboard/ itself on sys.path.
    script = """
import sys
sys.path.insert(0, sys.argv[1])
import server
assert server._decode_for("codex", sys.argv[2], "s")["tps"] == 15
assert server._decode_dsh({"harness_state_dir": sys.argv[3]}, "s")["tps"] == 42
"""
    subprocess.run([sys.executable, "-I", "-c", script, str(Path(server.__file__).parent),
                    rollout, str(tmp_path)], cwd=tmp_path, check=True)


@pytest.mark.parametrize("kind", ["claude", "codex"])
def test_transcript_decode_cards_project_as_mobile_work(tmp_path, monkeypatch, kind):
    now = datetime.now(timezone.utc)
    start, end = stamp(-5, now=now), stamp(-1, now=now)
    records = ([user(start), assistant(end, output=60)] if kind == "claude"
               else [session_meta(start), token_count(end, 60)])
    transcript = write_rows(tmp_path / "bound.jsonl", records)
    row = dict(name="FixtureAgent", program=kind, running=True, act_state="work",
               history_binding="bound", history_session_id="s", transcript_path=transcript)
    registration = dict(agent_id=1, program=kind, project_key="fixture-project")
    monkeypatch.setattr(server, "_card_child_state", lambda *_: {})
    monkeypatch.setattr(server, "_card_codex_provenance", lambda *_: {})
    monkeypatch.setattr(server, "_claude_chrome_policy_module",
                        lambda: type("Policy", (), {"session_record": lambda *_: None}))
    monkeypatch.setattr(server, "_claude_live_default_tools", lambda *_: None)
    row.update(server._agent_card_fields(row, {}, {}, registration, ()))
    assert row["decode_source"] == "request" and row["decode_tps"] == 15
    projected = mobile_projection.project_agent(row)
    assert (projected["act_state"], projected["decode_tps"], projected["decode_active"]) == ("work", 15, False)


def test_dsh_requires_current_session_and_can_publish_an_estimate(tmp_path):
    state = {"harness_state_dir": str(tmp_path)}
    path = tmp_path / "decode.json"
    now = time.time()
    value = {"session_id": "s", "tps": 42.5, "at": now, "active": True,
             "source": "stream", "estimated": True}
    write(path, value)
    result = server._decode_dsh(state, "s")
    assert result == {"tps": 42.5, "avg_tps": None, "at": now,
                      "active": True, "source": "stream", "estimated": True}
    card = server._decode_card(result, running=True)
    mobile = mobile_projection.project_agent(dict(name="FixtureAgent", program="dsh",
                                                  running=True, act_state="work", **card))
    assert (mobile["act_state"], mobile["decode_tps"], mobile["decode_active"]) == ("work", 42.5, True)
    assert server._decode_dsh(state, "older") is None
    path.chmod(0o644)
    assert server._decode_dsh(state, "s") is None


def test_claude_uses_latest_block_and_the_session_local_input(tmp_path):
    now = datetime.now(timezone.utc)
    at = lambda seconds: stamp(seconds, now=now)
    path = write_rows(tmp_path / "session.jsonl", [
        user(at(-25)),
        assistant(at(-22), output=30),
        user(at(-10)),
        assistant(at(-8), request="b", output=80),
        user(at(-4)),
        user(at(-3), sid="other"),
        dict(user(at(-3)), isSidechain=True),
        assistant(at(-2), output=40)
    ])
    result = decode_rate.claude(path, "s")
    assert result["source"] == "request" and result["active"] is False
    assert result["tps"] == 20.0          # The final block of a arrived after b.
    assert result["avg_tps"] == 30.0      # 120 tokens / 4 s, even though a appears twice.
    assert decode_rate.claude(path, "other") is None


def test_codex_checks_the_session_and_uses_the_header_for_a_complete_log(tmp_path):
    now = datetime.now(timezone.utc)
    at = lambda seconds: stamp(seconds, now=now)
    path = write_rows(tmp_path / "rollout.jsonl", [
        session_meta(at(-10)), token_count(at(-8), 40), token_count(at(-4), 60),
    ])
    result = decode_rate.codex(path, "s")
    assert result["tps"] == 15.0          # 60 tokens over the last 4 s.
    assert result["avg_tps"] == 16.7      # 100 tokens over 6 s including the first request.
    assert result["source"] == "request"
    assert decode_rate.codex(path, "other") is None


def test_codex_tail_does_not_invent_a_start_for_the_first_visible_request(tmp_path):
    now = datetime.now(timezone.utc)
    at = lambda seconds: stamp(seconds, now=now)
    path = write_rows(tmp_path / "rollout.jsonl", [
        session_meta(at(-12)), {"padding": "x" * decode_rate.TAIL_BYTES},
        {"type": "event_msg", "timestamp": at(-10)},
        token_count(at(-8), 99), token_count(at(-4), 60),
    ])
    result = decode_rate.codex(path, "s")
    assert result["tps"] == result["avg_tps"] == 15.0


def test_codex_quota_only_event_does_not_restart_request_timing(tmp_path):
    now = datetime.now(timezone.utc)
    at = lambda seconds: stamp(seconds, now=now)
    path = write_rows(tmp_path / "rollout.jsonl", [
        session_meta(at(-10)), token_count(at(-8), 40),
        {"type": "event_msg", "timestamp": at(-5),
         "payload": {"type": "token_count", "info": None, "rate_limits": {}}},
        token_count(at(-4), 60),
    ])
    result = decode_rate.codex(path, "s")
    assert result["tps"] == 15.0
    assert result["avg_tps"] == 16.7


@pytest.mark.parametrize("counter", ["output_tokens", "reasoning_output_tokens", "total_tokens"])
def test_codex_ignores_quota_rebroadcasts_with_stale_usage(tmp_path, monkeypatch, counter):
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(decode_rate.time, "time", now.timestamp)
    at = lambda seconds: stamp(seconds, now=now)
    first = token_count(at(-8), 40, total={counter: 140})
    second = token_count(at(-4), 60, total={counter: 300})
    path = write_rows(tmp_path / "rollout.jsonl", [
        session_meta(at(-10)), first,
        dict(first, timestamp=at(-5), payload=dict(first["payload"], rate_limits={})),
        second,
        dict(second, timestamp=at(-1), payload=dict(second["payload"], rate_limits={})),
    ])
    result = decode_rate.codex(path, "s")
    assert result["tps"] == 15.0
    assert result["avg_tps"] == 16.7
    assert result["at"] == now.timestamp() - 4


def test_claude_keeps_a_complete_user_record_at_the_tail_boundary(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc)
    first = user(stamp(-3, now=now))
    last = assistant(stamp(-1, now=now))
    tail = "".join(json.dumps(row) + "\n" for row in (first, last))
    monkeypatch.setattr(decode_rate, "TAIL_BYTES", len(tail.encode()))
    path = write(tmp_path / "claude.jsonl", '{}\n' + tail)
    assert decode_rate.claude(path, "s")["tps"] == 20.0


@pytest.mark.parametrize("condition", ["stale", "future", "non-finite", "missing"])
@pytest.mark.parametrize("kind", ["claude", "codex", "dsh"])
def test_invalid_decode_evidence_is_omitted(tmp_path, monkeypatch, condition, kind):
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    now = datetime.now(timezone.utc)
    offset = {"stale": -302, "future": 10}.get(condition)
    start = stamp(offset - 2, now=now) if offset is not None else stamp(-2, now=now)
    at = stamp(offset, now=now) if offset is not None else float("nan")
    if kind == "claude":
        item = assistant(at)
        if condition == "missing":
            item = dict(item, timestamp=stamp(-1, now=now), message=["invalid usage"])
        path = write_rows(tmp_path / "session.jsonl", [user(start), item])
        result = server._decode_for(kind, path, "s")
    elif kind == "codex":
        item = token_count(at, 40)
        if condition == "missing":
            item = token_count(stamp(-1, now=now), {})
        path = write_rows(tmp_path / "rollout.jsonl", [session_meta(start), item])
        result = server._decode_for(kind, path, "s")
    else:
        if offset is not None:
            at = now.timestamp() + offset
        value = {"session_id": "s", "tps": 40, "source": "stream",
                 "estimated": False, "active": True, "at": at}
        if condition == "missing":
            del value["at"]
        write(tmp_path / "decode.json", value)
        result = server._decode_dsh({"harness_state_dir": str(tmp_path)}, "s")
    assert result is None
    assert server._decode_card(result, running=True) == {}
    if kind in {"claude", "codex"}:
        program = "claude-code" if kind == "claude" else "codex"
        row = {"name": "Worker", "program": program, "history_binding": "bound",
               "history_session_id": "s", "transcript_path": path}
        registration = {"agent_id": 4, "project_key": "test", "program": program}
        card = server._agent_card_fields(row, {}, {}, registration, ())
        assert card["harness_kind"] == kind
        assert not any(field.startswith("decode_") for field in card)


def test_decode_cache_rechecks_the_sample_time_when_the_file_is_still_recent(tmp_path, monkeypatch):
    now = time.time()
    clock = [now]
    monkeypatch.setattr(decode_rate.time, "time", lambda: clock[0])
    origin = datetime.fromtimestamp(now, timezone.utc)
    path = write_rows(tmp_path / "session.jsonl", [
        user(stamp(-301, now=origin)), assistant(stamp(-299, now=origin)),
    ])
    assert server._decode_for("claude", path, "s")["tps"] == 20.0
    clock[0] += 2
    assert server._decode_for("claude", path, "s") is None


def test_claude_skips_prompt_wait_before_a_requests_first_repeated_block(tmp_path):
    now = datetime.now(timezone.utc)
    at = lambda seconds: stamp(seconds, now=now)
    path = write_rows(tmp_path / "session.jsonl", [
        user(at(-10)),
        assistant(at(-6), output=20),
        assistant(at(-2), output=100),
    ])
    result = decode_rate.claude(path, "s")
    assert result["tps"] == 25.0          # 100 tokens over the 4 s block span.
    assert result["avg_tps"] == 25.0


def test_claude_discards_short_repeated_block_spans_without_using_prompt_time(tmp_path, monkeypatch):
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(decode_rate.time, "time", now.timestamp)
    at = lambda seconds: stamp(seconds, now=now)
    path = tmp_path / "session.jsonl"
    short_turn = [user(at(-52)), assistant(at(-2), request="b", output=20),
                  assistant(at(-1.8), request="b", output=100)]
    assert decode_rate.claude(write_rows(path, short_turn), "s") is None

    single_block = [user(at(-57)), assistant(at(-55), output=60)]
    result = decode_rate.claude(write_rows(path, single_block + short_turn), "s")
    assert result["tps"] == result["avg_tps"] == 30.0
    assert result["at"] == now.timestamp() - 55


@pytest.mark.parametrize(("tps", "expected"), [(1500.0, 1500.0), (5000.0, 5000.0), (5000.1, None)])
def test_dsh_high_speed_rates_keep_the_existing_bound(tmp_path, tps, expected):
    now = time.time()
    write(tmp_path / "decode.json", {"session_id": "s", "tps": tps, "at": now,
          "active": True, "source": "engine", "estimated": False})
    result = server._decode_dsh({"harness_state_dir": str(tmp_path)}, "s")
    if expected is None:
        assert result is None
    else:
        assert result["tps"] == expected
        assert result["source"] == "engine"
