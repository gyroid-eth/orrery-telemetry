"""Synthetic terminal-record fixtures for the stalled-turn reader.

The shapes come from the harnesses' public records and the dashboard's own
readers; no real conversation is copied.  Only terminal fields are present.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import sqlite3
import shutil
import subprocess
import time

import pytest

from dashboard import harness_activity, server, turn_outcome, turn_stalls

NOW = int(time.time())


def _iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat().replace("+00:00", "Z")


def _write(path, rows):
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    return str(path)


def test_rows_keep_standard_json_semantics_with_mixed_rollout_lines():
    data = "\n".join((
        "\ufeff" + '{"bom":true}',
        '{"truncated":',
        "[1, 2]",
        "null",
        '  {"text":"合成 🦀","integer":18446744073709551616,"key":0,"key":1}  ',
        '{"surrogate":"\\ud800","large_float":1e999}',
    ))
    assert turn_outcome._rows(data) == [
        {"text": "合成 🦀", "integer": 18_446_744_073_709_551_616, "key": 1},
        {"surrogate": "\ud800", "large_float": float("inf")},
    ]


def test_claude_max_tokens(tmp_path):
    path = _write(tmp_path / "claude.jsonl", [
        {"type": "user", "message": {"content": "go"}, "timestamp": _iso(NOW - 20)},
        {"type": "assistant", "message": {"id": "m1", "stop_reason": "max_tokens",
                                          "content": [{"type": "text", "text": "cut"}]},
         "timestamp": _iso(NOW - 10)},
    ])
    assert turn_outcome.observe("claude", path, now=NOW) == {
        "state": "stalled", "reason": "max_tokens", "at": NOW - 10}


def test_claude_api_error(tmp_path):
    path = _write(tmp_path / "claude.jsonl", [
        {"type": "user", "message": {"content": "go"}, "timestamp": _iso(NOW - 20)},
        {"type": "assistant", "isApiErrorMessage": True,
         "message": {"id": "m1", "model": "<synthetic>", "stop_reason": "stop_sequence",
                     "content": [{"type": "text", "text": "API Error"}]},
         "timestamp": _iso(NOW - 10)},
    ])
    assert turn_outcome.observe("claude-code", path, now=NOW)["reason"] == "api_error"


def test_claude_session_limit_is_a_usage_limit_with_its_recorded_reset(tmp_path):
    resets_at = NOW + 3600
    path = _write(tmp_path / "session-limit.jsonl", [
        {"type": "user", "message": {"content": "go"}, "timestamp": _iso(NOW - 20)},
        {"type": "assistant", "isApiErrorMessage": True, "error": "rate_limit",
         "apiErrorStatus": 429,
         "quotaLimits": {"status": "rejected", "resetsAt": resets_at,
                         "rateLimitType": "five_hour", "overageStatus": "allowed"},
         "message": {"id": "m1", "stop_reason": "stop_sequence",
                     "content": [{
                         "type": "text",
                         "text": "You've hit your session limit · resets 9:99pm (Asia/Tokyo)"}]},
         "timestamp": _iso(NOW - 10)},
    ])
    outcome = turn_outcome.observe("claude", path, now=NOW)
    assert outcome["reason"] == "usage_limit"
    assert outcome["reset"] == datetime.fromtimestamp(
        resets_at, timezone(timedelta(hours=9))).strftime("%Y-%m-%d %H:%M JST")
    # The structured window alone is enough; the wording is not required.
    structured = _write(tmp_path / "structured-limit.jsonl", [
        {"type": "user", "message": {"content": "go"}, "timestamp": _iso(NOW - 20)},
        {"type": "assistant", "isApiErrorMessage": True, "error": "rate_limit",
         "apiErrorParams": {"rate_limit_info": {"status": "rejected", "resetsAt": resets_at}},
         "message": {"id": "m1", "stop_reason": "stop_sequence",
                     "content": [{"type": "text", "text": "API Error"}]},
         "timestamp": _iso(NOW - 10)},
    ])
    assert turn_outcome.observe("claude", structured, now=NOW)["reason"] == "usage_limit"


def test_claude_limit_wording_without_quota_is_its_own_reason(tmp_path):
    path = _write(tmp_path / "hour-limit.jsonl", [
        {"type": "user", "message": {"content": "go"}, "timestamp": _iso(NOW - 20)},
        {"type": "assistant", "isApiErrorMessage": True, "error": "rate_limit",
         "apiErrorStatus": 429,
         "message": {"id": "m1", "stop_reason": "stop_sequence",
                     "content": [{
                         "type": "text",
                         "text": "You've hit your 9-hour limit · resets 9:99am (Asia/Tokyo)"
                                 " · out of usage credits"}]},
         "timestamp": _iso(NOW - 10)},
    ])
    outcome = turn_outcome.observe("claude", path, now=NOW)
    assert outcome["reason"] == "usage_limit" and "reset" not in outcome


def test_claude_retryable_throttle_stays_an_api_error(tmp_path):
    for index, quota in enumerate((
            None,
            # A transient 429 can carry the per-window snapshot too; an
            # allowed window must not look like a spent allowance.
            {"status": "allowed", "resetsAt": NOW + 3600, "rateLimitType": "five_hour"})):
        row = {"type": "assistant", "isApiErrorMessage": True, "error": "rate_limit",
               "apiErrorStatus": 429,
               "message": {"id": "m1", "stop_reason": "stop_sequence",
                           "content": [{"type": "text", "text": "Overloaded"}]},
               "timestamp": _iso(NOW - 10)}
        if quota is not None:
            row["quotaLimits"] = quota
        path = _write(tmp_path / f"throttle-{index}.jsonl", [
            {"type": "user", "message": {"content": "go"}, "timestamp": _iso(NOW - 20)},
            row,
        ])
        outcome = turn_outcome.observe("claude", path, now=NOW)
        assert outcome == {"state": "stalled", "reason": "api_error", "at": NOW - 10}


def test_claude_normal_end_ignores_a_later_error(tmp_path):
    path = _write(tmp_path / "late-error.jsonl", [
        {"type": "user", "message": {"content": "go"}, "timestamp": _iso(NOW - 30)},
        {"type": "assistant", "message": {"id": "m1", "stop_reason": "end_turn"},
         "timestamp": _iso(NOW - 20)},
        {"type": "system", "level": "error", "subtype": "api_error",
         "timestamp": _iso(NOW - 10)},
    ])
    assert turn_outcome.observe("claude", path, now=NOW)["state"] == "ok"


def test_claude_normal_end_ignores_a_sidechain_error(tmp_path):
    path = _write(tmp_path / "sidechain-error.jsonl", [
        {"type": "user", "message": {"content": "go"}, "timestamp": _iso(NOW - 30)},
        {"type": "assistant", "message": {"id": "m1", "stop_reason": "end_turn"},
         "timestamp": _iso(NOW - 20)},
        {"type": "system", "level": "error", "subtype": "api_error",
         "isSidechain": True, "timestamp": _iso(NOW - 10)},
        {"type": "user", "isSidechain": True, "message": {"content": "subagent"},
         "timestamp": _iso(NOW - 5)},
    ])
    assert turn_outcome.observe("claude", path, now=NOW)["state"] == "ok"


def test_claude_tool_use_then_error_is_stalled(tmp_path):
    path = _write(tmp_path / "tool-error.jsonl", [
        {"type": "user", "message": {"content": "go"}, "timestamp": _iso(NOW - 30)},
        {"type": "assistant", "message": {"id": "m1", "stop_reason": "tool_use"},
         "timestamp": _iso(NOW - 20)},
        {"type": "system", "level": "error", "subtype": "api_error",
         "timestamp": _iso(NOW - 10)},
    ])
    assert turn_outcome.observe("claude", path, now=NOW)["state"] == "stalled"


def test_claude_unfinished_then_error_is_stalled(tmp_path):
    path = _write(tmp_path / "none-error.jsonl", [
        {"type": "user", "message": {"content": "go"}, "timestamp": _iso(NOW - 30)},
        {"type": "assistant", "message": {"id": "m1", "stop_reason": None},
         "timestamp": _iso(NOW - 20)},
        {"type": "system", "level": "error", "subtype": "api_error",
         "timestamp": _iso(NOW - 10)},
    ])
    assert turn_outcome.observe("claude", path, now=NOW)["state"] == "stalled"


def test_claude_normal_and_new_unfinished_turn(tmp_path):
    normal = _write(tmp_path / "normal.jsonl", [
        {"type": "user", "message": {"content": "go"}, "timestamp": _iso(NOW - 20)},
        {"type": "assistant", "message": {"id": "m1", "stop_reason": "end_turn"},
         "timestamp": _iso(NOW - 10)},
    ])
    assert turn_outcome.observe("claude", normal, now=NOW)["state"] == "ok"
    unfinished = _write(tmp_path / "unfinished.jsonl", [
        {"type": "user", "message": {"content": "one"}, "timestamp": _iso(NOW - 40)},
        {"type": "assistant", "message": {"id": "m1", "stop_reason": "end_turn"},
         "timestamp": _iso(NOW - 30)},
        {"type": "user", "message": {"content": "two"}, "timestamp": _iso(NOW - 20)},
        {"type": "assistant", "message": {"id": "m2", "stop_reason": "tool_use"},
         "timestamp": _iso(NOW - 10)},
    ])
    assert turn_outcome.observe("claude", unfinished, now=NOW) is None


def test_codex_max_tokens_and_normal(tmp_path):
    rows = [
        {"type": "event_msg", "timestamp": _iso(NOW - 20),
         "payload": {"type": "task_started", "turn_id": "t1"}},
        {"type": "event_msg", "timestamp": _iso(NOW - 10),
         "payload": {"type": "task_complete", "turn_id": "t1",
                     "completed_at": NOW - 10,
                     "error": {"message": "Incomplete response returned, reason: max_output_tokens"}}},
    ]
    path = _write(tmp_path / "codex.jsonl", rows)
    assert turn_outcome.observe("codex", path, now=NOW)["reason"] == "max_tokens"
    rows[-1]["payload"].pop("error")
    normal = _write(tmp_path / "normal.jsonl", rows)
    assert turn_outcome.observe("codex-cli", normal, now=NOW)["state"] == "ok"


def test_codex_normal_terminal_ignores_a_later_error(tmp_path):
    path = _write(tmp_path / "normal-then-error.jsonl", [
        {"type": "event_msg", "timestamp": _iso(NOW - 30),
         "payload": {"type": "task_started", "turn_id": "t1"}},
        {"type": "event_msg", "timestamp": _iso(NOW - 20),
         "payload": {"type": "task_complete", "turn_id": "t1", "completed_at": NOW - 20}},
        {"type": "event_msg", "timestamp": _iso(NOW - 10),
         "payload": {"type": "error", "message": "late tool error"}},
    ])
    assert turn_outcome.observe("codex", path, now=NOW)["state"] == "ok"


def test_codex_complete_then_abort_is_ignored(tmp_path):
    path = _write(tmp_path / "complete-then-abort.jsonl", [
        {"type": "event_msg", "timestamp": _iso(NOW - 30),
         "payload": {"type": "task_started", "turn_id": "t1"}},
        {"type": "event_msg", "timestamp": _iso(NOW - 20),
         "payload": {"type": "task_complete", "turn_id": "t1", "completed_at": NOW - 20}},
        {"type": "event_msg", "timestamp": _iso(NOW - 10),
         "payload": {"type": "turn_aborted", "turn_id": "t1", "reason": "interrupted",
                     "completed_at": NOW - 10,
                     "error": {"message": "post-turn abort"}}},
    ])
    assert turn_outcome.observe("codex", path, now=NOW)["state"] == "ok"


def test_codex_budget_limited_is_unknown(tmp_path):
    path = _write(tmp_path / "budget.jsonl", [
        {"type": "event_msg", "timestamp": _iso(NOW - 30),
         "payload": {"type": "task_started", "turn_id": "t1"}},
        {"type": "event_msg", "timestamp": _iso(NOW - 10),
         "payload": {"type": "turn_aborted", "turn_id": "t1",
                     "reason": "budget_limited", "completed_at": NOW - 10}},
    ])
    assert turn_outcome.observe("codex", path, now=NOW)["state"] == "unknown"


def test_codex_api_error_and_unfinished(tmp_path):
    failed = _write(tmp_path / "failed.jsonl", [
        {"type": "event_msg", "timestamp": _iso(NOW - 20),
         "payload": {"type": "task_started", "turn_id": "t1"}},
        {"type": "event_msg", "timestamp": _iso(NOW - 10),
         "payload": {"type": "turn_aborted", "turn_id": "t1", "reason": "interrupted",
                     "completed_at": NOW - 10,
                     "error": {"message": "stream disconnected"}}},
    ])
    assert turn_outcome.observe("codex", failed, now=NOW)["reason"] == "api_error"
    unfinished = _write(tmp_path / "unfinished.jsonl", [
        {"type": "event_msg", "timestamp": _iso(NOW - 40),
         "payload": {"type": "task_started", "turn_id": "t1"}},
        {"type": "event_msg", "timestamp": _iso(NOW - 30),
         "payload": {"type": "task_complete", "turn_id": "t1"}},
        {"type": "event_msg", "timestamp": _iso(NOW - 20),
         "payload": {"type": "task_started", "turn_id": "t2"}},
    ])
    assert turn_outcome.observe("codex", unfinished, now=NOW) is None


def test_codex_usage_limit_is_its_own_reason_with_the_reset_fragment(tmp_path):
    message = ("You’ve hit your usage limit. Visit https://chatgpt.com/settings/usage"
               " to purchase more credits or try again at Dec 8th, 2026 12:12 PM.")
    path = _write(tmp_path / "usage-limit.jsonl", [
        {"type": "event_msg", "timestamp": _iso(NOW - 20),
         "payload": {"type": "task_started", "turn_id": "t1"}},
        {"type": "event_msg", "timestamp": _iso(NOW - 10),
         "payload": {"type": "task_complete", "turn_id": "t1", "completed_at": NOW - 10,
                     "error": {"message": message,
                               "codex_error_info": "usage_limit_exceeded"}}},
    ])
    assert turn_outcome.observe("codex", path, now=NOW) == {
        "state": "stalled", "reason": "usage_limit", "at": NOW - 10,
        "reset": "Dec 8th, 2026 12:12 PM"}


def test_codex_usage_limit_text_alone_is_recognised(tmp_path):
    path = _write(tmp_path / "usage-limit-text.jsonl", [
        {"type": "event_msg", "timestamp": _iso(NOW - 20),
         "payload": {"type": "task_started", "turn_id": "t1"}},
        {"type": "event_msg", "timestamp": _iso(NOW - 10),
         "payload": {"type": "task_complete", "turn_id": "t1", "completed_at": NOW - 10,
                     "error": {"message": "You’ve hit your usage limit. Try again at"
                                          " Dec 16th, 2026 2:06 PM."}}},
    ])
    outcome = turn_outcome.observe("codex", path, now=NOW)
    assert outcome["reason"] == "usage_limit"
    assert outcome["reset"] == "Dec 16th, 2026 2:06 PM"


def test_codex_retryable_throttle_and_overload_stay_api_errors(tmp_path):
    for index, error in enumerate((
            {"message": "Too many requests, please retry.",
             "codex_error_info": "rate_limit_exceeded"},
            {"message": "The server is overloaded",
             "codex_error_info": "server_overloaded"})):
        path = _write(tmp_path / f"throttle-{index}.jsonl", [
            {"type": "event_msg", "timestamp": _iso(NOW - 20),
             "payload": {"type": "task_started", "turn_id": "t1"}},
            {"type": "event_msg", "timestamp": _iso(NOW - 10),
             "payload": {"type": "task_complete", "turn_id": "t1",
                         "completed_at": NOW - 10, "error": error}},
        ])
        outcome = turn_outcome.observe("codex", path, now=NOW)
        assert outcome == {"state": "stalled", "reason": "api_error", "at": NOW - 10}


def test_dsh_max_tokens_error_and_completed(tmp_path):
    rows = [
        {"type": "turn/start", "time": (NOW - 20) * 1000, "data": {"turn": 1}},
        {"type": "turn/end", "time": (NOW - 10) * 1000,
         "data": {"turn": 1, "reason": {"kind": "max-tokens"}}},
    ]
    path = _write(tmp_path / "session.jsonl", rows)
    assert turn_outcome.observe("dsh", path, now=NOW)["reason"] == "max_tokens"
    rows[-1]["data"]["reason"] = {"kind": "error", "error": {"code": "SERVER", "message": "503"}}
    error = _write(tmp_path / "error.jsonl", rows)
    assert turn_outcome.observe("dsh", error, now=NOW)["reason"] == "api_error"
    rows[-1]["data"]["reason"] = {"kind": "completed"}
    completed = _write(tmp_path / "completed.jsonl", rows)
    assert turn_outcome.observe("dsh", completed, now=NOW)["state"] == "ok"


def test_dsh_new_turn_after_end_is_not_stalled(tmp_path):
    path = _write(tmp_path / "running.jsonl", [
        {"type": "turn/end", "time": (NOW - 20) * 1000,
         "data": {"turn": 1, "reason": {"kind": "max-tokens"}}},
        {"type": "turn/start", "time": (NOW - 10) * 1000, "data": {"turn": 2}},
    ])
    assert turn_outcome.observe("dsh", path, now=NOW) is None


def _zstd_frames(rows):
    """One frame per append, as dsh writes them."""
    try:
        from compression import zstd
        compress = zstd.compress
    except ImportError:
        if shutil.which("zstd") is None:
            pytest.skip("no Zstandard encoder")

        def compress(data):
            return subprocess.run(["zstd", "-qc"], input=data, capture_output=True, check=True).stdout
    return [compress(json.dumps(row).encode() + b"\n") for row in rows]


@pytest.mark.parametrize("command", [True, False])
def test_dsh_zstd_tail(tmp_path, monkeypatch, command):
    frames = _zstd_frames([
        {"type": "turn/start", "time": (NOW - 20) * 1000, "data": {"turn": 1}},
        {"type": "tool/output", "time": (NOW - 15) * 1000, "data": {"text": "x" * 1_500_000}},
        {"type": "turn/end", "time": (NOW - 10) * 1000,
         "data": {"turn": 1, "reason": {"kind": "max-tokens"}}},
        {"type": "session/title", "data": {"title": "Sample"}}])
    if not command:
        pytest.importorskip("compression.zstd")
        monkeypatch.setenv("PATH", str(tmp_path))
    target = tmp_path / "session.jsonl.zstd"
    stalled = {"state": "stalled", "reason": "max_tokens", "at": NOW - 10}
    target.write_bytes(b"".join(frames))
    assert turn_outcome.observe("dsh", str(target), now=NOW) == stalled
    # The last frame can still be incomplete.
    target.write_bytes(b"".join(frames)[:-4])
    assert turn_outcome.observe("dsh", str(target), now=NOW) == stalled
    target.write_bytes(b"not a frame")
    assert turn_outcome.observe("dsh", str(target), now=NOW) is None


def test_dsh_long_turn_end_is_read_when_start_falls_out_of_tail(tmp_path):
    rows = [{"type": "turn/start", "time": (NOW - 600) * 1000, "data": {"turn": 1}}]
    rows += [{"type": "tool/output", "time": (NOW - 500) * 1000,
              "data": {"text": "x" * 120}} for _ in range(6000)]
    rows.append({"type": "turn/end", "time": (NOW - 10) * 1000,
                 "data": {"turn": 1, "reason": {"kind": "max-tokens"}}})
    path = _write(tmp_path / "long-turn.jsonl", rows)
    assert path and (tmp_path / "long-turn.jsonl").stat().st_size > turn_outcome.TAIL_BYTES
    assert turn_outcome.observe("dsh", path, now=NOW) == {
        "state": "stalled", "reason": "max_tokens", "at": NOW - 10}


def _padded(tmp_path, name, first, filler, last):
    rows = [first] + [filler(index) for index in range(6000)] + [last]
    path = _write(tmp_path / name, rows)
    assert (tmp_path / name).stat().st_size > turn_outcome.TAIL_BYTES
    return path


def test_claude_terminal_is_read_when_prompt_falls_out_of_tail(tmp_path):
    path = _padded(
        tmp_path, "claude-long.jsonl",
        {"type": "user", "message": {"content": "go"}, "timestamp": _iso(NOW - 600)},
        lambda index: {"type": "progress", "timestamp": _iso(NOW - 500),
                       "data": {"text": "x" * 120}},
        {"type": "assistant", "message": {"id": "m1", "stop_reason": "max_tokens"},
         "timestamp": _iso(NOW - 10)})
    assert turn_outcome.observe("claude", path, now=NOW)["reason"] == "max_tokens"


def test_codex_terminal_is_read_when_start_falls_out_of_tail(tmp_path):
    path = _padded(
        tmp_path, "codex-long.jsonl",
        {"type": "event_msg", "timestamp": _iso(NOW - 600),
         "payload": {"type": "task_started", "turn_id": "t1"}},
        lambda index: {"type": "event_msg", "timestamp": _iso(NOW - 500),
                       "payload": {"type": "token_count", "text": "x" * 120}},
        {"type": "event_msg", "timestamp": _iso(NOW - 10),
         "payload": {"type": "task_complete", "turn_id": "t1", "completed_at": NOW - 10,
                     "error": {"message": "Incomplete response returned, reason: max_output_tokens"}}})
    assert turn_outcome.observe("codex", path, now=NOW)["reason"] == "max_tokens"


def test_agy_terminal_is_read_when_input_falls_out_of_tail(tmp_path):
    path = _padded(
        tmp_path, "agy-long.jsonl",
        {"type": "USER_INPUT", "status": "DONE", "created_at": _iso(NOW - 600)},
        lambda index: {"type": "PLANNER_RESPONSE", "status": "DONE",
                       "created_at": _iso(NOW - 500), "text": "x" * 120,
                       "tool_calls": [{"name": "run_command"}]},
        {"type": "ERROR_MESSAGE", "status": "DONE", "created_at": _iso(NOW - 10),
         "error": "Your previous response was cut off because it exceeded the output token limit"})
    assert turn_outcome.observe("agy", path, now=NOW)["reason"] == "max_tokens"


def test_claude_meta_line_after_max_tokens_does_not_hide_the_stall(tmp_path):
    path = _write(tmp_path / "meta-after.jsonl", [
        {"type": "assistant", "message": {"id": "m1", "stop_reason": "max_tokens"},
         "timestamp": _iso(NOW - 30)},
        {"type": "user", "isMeta": True, "message": {"content": "system reminder"},
         "timestamp": _iso(NOW - 10)},
    ])
    assert turn_outcome.observe("claude", path, now=NOW)["reason"] == "max_tokens"


def test_claude_hook_input_after_max_tokens_is_not_stalled(tmp_path):
    path = _write(tmp_path / "hook.jsonl", [
        {"type": "assistant", "message": {"id": "m1", "stop_reason": "max_tokens"},
         "timestamp": _iso(NOW - 30)},
        {"type": "user", "origin": {"kind": "hook"}, "message": {"content": "continue"},
         "timestamp": _iso(NOW - 10)},
    ])
    assert turn_outcome.observe("claude", path, now=NOW) is None


def test_codex_error_followed_by_progress_is_not_stalled(tmp_path):
    path = _write(tmp_path / "retry.jsonl", [
        {"type": "event_msg", "timestamp": _iso(NOW - 30),
         "payload": {"type": "task_started", "turn_id": "t1"}},
        {"type": "event_msg", "timestamp": _iso(NOW - 20),
         "payload": {"type": "error", "message": "stream disconnected, retrying"}},
        {"type": "event_msg", "timestamp": _iso(NOW - 10),
         "payload": {"type": "agent_message", "message": "still working"}},
    ])
    assert turn_outcome.observe("codex", path, now=NOW) is None


def test_codex_mid_turn_error_with_start_outside_tail_is_not_stalled(tmp_path):
    path = _padded(
        tmp_path, "codex-mid-error.jsonl",
        {"type": "event_msg", "timestamp": _iso(NOW - 600),
         "payload": {"type": "task_started", "turn_id": "t1"}},
        lambda index: {"type": "event_msg", "timestamp": _iso(NOW - 500),
                       "payload": {"type": "token_count", "text": "x" * 120}},
        {"type": "event_msg", "timestamp": _iso(NOW - 20),
         "payload": {"type": "error", "message": "stream disconnected, retrying"}})
    rows = path and (tmp_path / "codex-mid-error.jsonl").read_text().splitlines()
    rows.append(json.dumps({"type": "event_msg", "timestamp": _iso(NOW - 10),
                            "payload": {"type": "agent_message", "message": "still working"}}))
    (tmp_path / "codex-mid-error.jsonl").write_text("\n".join(rows) + "\n")
    assert turn_outcome.observe("codex", path, now=NOW) is None


def test_codex_terminal_error_before_usage_is_stalled(tmp_path):
    path = _write(tmp_path / "error-usage.jsonl", [
        {"type": "event_msg", "timestamp": _iso(NOW - 30),
         "payload": {"type": "task_started", "turn_id": "t1"}},
        {"type": "event_msg", "timestamp": _iso(NOW - 20),
         "payload": {"type": "error", "message": "stream disconnected"}},
        {"type": "event_msg", "timestamp": _iso(NOW - 10),
         "payload": {"type": "token_count"}},
    ])
    assert turn_outcome.observe("codex", path, now=NOW)["reason"] == "api_error"


def test_codex_error_is_stalled_only_as_the_last_record(tmp_path):
    path = _write(tmp_path / "error-last.jsonl", [
        {"type": "event_msg", "timestamp": _iso(NOW - 30),
         "payload": {"type": "task_started", "turn_id": "t1"}},
        {"type": "event_msg", "timestamp": _iso(NOW - 10),
         "payload": {"type": "error", "message": "stream disconnected"}},
    ])
    assert turn_outcome.observe("codex", path, now=NOW)["reason"] == "api_error"


def test_agy_terminal_limit_after_a_normal_line_is_stalled(tmp_path):
    path = _write(tmp_path / "limit-after-normal.jsonl", [
        {"type": "USER_INPUT", "status": "DONE", "created_at": _iso(NOW - 30)},
        {"type": "PLANNER_RESPONSE", "status": "DONE", "created_at": _iso(NOW - 20)},
        {"type": "ERROR_MESSAGE", "status": "DONE", "created_at": _iso(NOW - 10),
         "error": "Your previous response was cut off because it exceeded the output token limit"},
    ])
    assert turn_outcome.observe("agy", path, now=NOW)["reason"] == "max_tokens"


def _hermes_db(path, rows):
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT,"
                       " role TEXT, content TEXT, timestamp REAL, finish_reason TEXT)")
    connection.executemany(
        "INSERT INTO messages (session_id, role, content, timestamp, finish_reason)"
        " VALUES (?, ?, '', ?, ?)", rows)
    connection.commit()
    connection.close()
    return str(path)


def test_hermes_length_error_and_normal(tmp_path):
    length = _hermes_db(tmp_path / "length.db", [
        ("s1", "user", NOW - 20, None), ("s1", "assistant", NOW - 10, "length")])
    assert turn_outcome.observe("hermes", length, session_id="s1", now=NOW)["reason"] == "max_tokens"
    for finish in ("error", "agent_error", "content_filter"):
        error = _hermes_db(tmp_path / f"{finish}.db", [
            ("s1", "user", NOW - 20, None), ("s1", "assistant", NOW - 10, finish)])
        assert turn_outcome.observe("hermes", error, session_id="s1", now=NOW)["reason"] == "api_error"
    normal = _hermes_db(tmp_path / "normal.db", [
        ("s1", "user", NOW - 20, None), ("s1", "assistant", NOW - 10, "stop")])
    assert turn_outcome.observe("hermes", normal, session_id="s1", now=NOW)["state"] == "ok"
    replied = _hermes_db(tmp_path / "replied.db", [
        ("s1", "user", NOW - 20, None), ("s1", "assistant", NOW - 10, "length"),
        ("s1", "user", NOW - 5, None)])
    assert turn_outcome.observe("hermes", replied, session_id="s1", now=NOW)["state"] == "unknown"
    post_tool = _hermes_db(tmp_path / "post-tool.db", [
        ("s1", "user", NOW - 30, None), ("s1", "assistant", NOW - 20, "tool_calls"),
        ("s1", "tool", NOW - 10, None)])
    assert turn_outcome.observe("hermes", post_tool, session_id="s1", now=NOW) == {
        "state": "stalled", "reason": "unknown", "at": NOW - 10}


def test_agy_output_limit_and_api_error(tmp_path):
    limit = _write(tmp_path / "limit.jsonl", [
        {"type": "USER_INPUT", "status": "DONE", "created_at": _iso(NOW - 20)},
        {"type": "ERROR_MESSAGE", "status": "DONE", "created_at": _iso(NOW - 10),
         "error": "Your previous response was cut off because it exceeded the output token limit"},
    ])
    assert turn_outcome.observe("antigravity", limit, now=NOW)["reason"] == "max_tokens"
    error = _write(tmp_path / "error.jsonl", [
        {"type": "USER_INPUT", "status": "DONE", "created_at": _iso(NOW - 20)},
        {"type": "ERROR_MESSAGE", "status": "DONE", "created_at": _iso(NOW - 10),
         "error": "API error (attempt 1): UNAVAILABLE (code 503)"},
    ])
    assert turn_outcome.observe("agy", error, now=NOW)["reason"] == "api_error"
    normal = _write(tmp_path / "normal.jsonl", [
        {"type": "USER_INPUT", "status": "DONE", "created_at": _iso(NOW - 20)},
        {"type": "PLANNER_RESPONSE", "status": "DONE", "created_at": _iso(NOW - 10)},
    ])
    assert turn_outcome.observe("antigravity-cli", normal, now=NOW)["state"] == "ok"


def test_agy_user_explicit_starts_a_new_turn(tmp_path):
    path = _write(tmp_path / "user-explicit.jsonl", [
        {"type": "USER_INPUT", "status": "DONE", "created_at": _iso(NOW - 40)},
        {"type": "PLANNER_RESPONSE", "status": "DONE", "created_at": _iso(NOW - 30)},
        {"type": "USER_EXPLICIT", "status": "DONE", "created_at": _iso(NOW - 20)},
        {"type": "ERROR_MESSAGE", "status": "DONE", "created_at": _iso(NOW - 10),
         "error": "API error (attempt 1): UNAVAILABLE (code 503)"},
    ])
    assert turn_outcome.observe("agy", path, now=NOW)["state"] == "stalled"


def test_agy_tool_call_done_is_not_a_turn_end(tmp_path):
    path = _write(tmp_path / "tool-done.jsonl", [
        {"type": "USER_INPUT", "status": "DONE", "created_at": _iso(NOW - 30)},
        {"type": "PLANNER_RESPONSE", "status": "DONE", "created_at": _iso(NOW - 20),
         "tool_calls": [{"name": "run_command"}]},
        {"type": "ERROR_MESSAGE", "status": "DONE", "created_at": _iso(NOW - 10),
         "error": "run_command failed"},
    ])
    assert turn_outcome.observe("agy", path, now=NOW)["state"] == "stalled"


def test_agy_normal_terminal_ignores_a_later_error(tmp_path):
    path = _write(tmp_path / "normal-then-error.jsonl", [
        {"type": "USER_INPUT", "status": "DONE", "created_at": _iso(NOW - 30)},
        {"type": "PLANNER_RESPONSE", "status": "DONE", "created_at": _iso(NOW - 20)},
        {"type": "ERROR_MESSAGE", "status": "DONE", "created_at": _iso(NOW - 10),
         "error": "A tool invocation failed"},
    ])
    assert turn_outcome.observe("agy", path, now=NOW)["state"] == "ok"


def test_agy_old_error_then_new_turn_is_not_stalled(tmp_path):
    path = _write(tmp_path / "old.jsonl", [
        {"type": "USER_INPUT", "status": "DONE", "created_at": _iso(NOW - 60)},
        {"type": "ERROR_MESSAGE", "status": "DONE", "created_at": _iso(NOW - 50),
         "error": "API error (attempt 1): UNAVAILABLE (code 503)"},
        {"type": "USER_INPUT", "status": "DONE", "created_at": _iso(NOW - 20)},
        {"type": "PLANNER_RESPONSE", "status": "DONE", "created_at": _iso(NOW - 10)},
    ])
    assert turn_outcome.observe("agy", path, now=NOW)["state"] == "ok"


def test_unknown_and_old_outcomes_are_not_stalled(tmp_path):
    assert turn_outcome.observe("claude", str(tmp_path / "missing.jsonl"), now=NOW) is None
    old = _write(tmp_path / "old.jsonl", [
        {"type": "user", "message": {"content": "go"}, "timestamp": _iso(NOW - 90000)},
        {"type": "assistant", "message": {"id": "m1", "stop_reason": "max_tokens"},
         "timestamp": _iso(NOW - 89990)},
    ])
    assert turn_outcome.observe("claude", old, now=NOW)["state"] == "unknown"


def _row(**values):
    row = {"name": "Child", "program": "claude", "category": "agent", "running": True,
           "act_state": "wait", "history_binding": "bound", "transcript_path": "/tmp/x",
           "history_session_id": "s", "created": NOW - 100, "mail_active": NOW - 100}
    row.update(values)
    return row


@pytest.mark.parametrize("activity", ["work", "ask", "question"])
def test_active_states_are_never_stalled(monkeypatch, activity):
    monkeypatch.setattr(turn_outcome, "observe",
                        lambda *_a, **_k: {"state": "stalled", "reason": "max_tokens", "at": NOW - 10})
    assert server._stalled_turn_fields(_row(act_state=activity), NOW) == {}


def test_waiting_child_is_stalled_until_a_new_instruction(monkeypatch):
    monkeypatch.setattr(turn_outcome, "observe",
                        lambda *_a, **_k: {"state": "stalled", "reason": "max_tokens", "at": NOW - 10})
    assert server._stalled_turn_fields(_row(), NOW)["act_state"] == "stalled"
    # The dashboard sends the notice as the child; its own send is not movement.
    assert server._stalled_turn_fields(_row(mail_active=NOW - 5), NOW)["act_state"] == "stalled"
    assert server._stalled_turn_fields(
        _row(instruction={"ts": NOW - 5, "subject": "continue"}), NOW) == {}


def _claude_error_then_local(local):
    return [
        {"type": "user", "message": {"content": "go"}, "timestamp": _iso(NOW - 30)},
        {"type": "assistant", "isApiErrorMessage": True,
         "message": {"id": "m1", "model": "<synthetic>", "stop_reason": "stop_sequence",
                     "content": [{"type": "text", "text": "API Error: ENOTFOUND"}]},
         "timestamp": _iso(NOW - 20)},
        {**local, "timestamp": _iso(NOW - 10)},
    ]


@pytest.mark.parametrize("local", [
    {"type": "user", "sessionId": "session", "rowSource": "local", "isSidechain": False,
     "message": {"content": "<local-command-stdout>Set effort level to medium"
                            " (this session only): OK</local-command-stdout>"}},
    {"type": "user", "message": {"content": "<command-name>/effort</command-name>\n"
                                              "<command-message>effort</command-message>\n"
                                              "<command-args>medium</command-args>"}},
    {"type": "user", "message": {"content": "<local-command-stdout>Compacted"
                                              " (ctrl+o to see full summary)</local-command-stdout>"}},
])
def test_claude_local_command_after_api_error_keeps_the_stall(tmp_path, local):
    path = _write(tmp_path / "local-command.jsonl", _claude_error_then_local(local))
    assert turn_outcome.observe("claude", path, now=NOW) == {
        "state": "stalled", "reason": "api_error", "at": NOW - 20}


def test_claude_prompt_quoting_a_local_command_is_still_an_instruction(tmp_path):
    prompt = ("example: <local-command-stdout>Set effort level to medium"
              " (this session only): OK</local-command-stdout>")
    path = _write(tmp_path / "quoted-command.jsonl", _claude_error_then_local(
        {"type": "user", "message": {"content": prompt}}))
    assert turn_outcome.observe("claude", path, now=NOW) is None


def test_stalled_turn_survives_local_command_with_waiting_pane(tmp_path):
    rule = "─" * 58
    pane = "\n".join([rule, "❯ ", rule, "  workspace | Opus 5.5 | ctx: 34% used",
                      "  ⏵⏵ auto mode on (shift+tab to cycle)"])
    assert server._parse_runtime(pane)["act_state"] == "wait"
    path = _write(tmp_path / "wait-pane.jsonl", _claude_error_then_local(
        {"type": "user", "sessionId": "session", "rowSource": "local", "isSidechain": False,
         "message": {"content": "<local-command-stdout>Set effort level to medium"
                                " (this session only): OK</local-command-stdout>"}}))
    fields = server._stalled_turn_fields(_row(transcript_path=path), NOW)
    assert fields["act_state"] == "stalled"
    assert fields["stall_reason_code"] == "api_error"
    assert fields["stall_at"] == NOW - 20


def test_finished_rows_are_never_stalled(monkeypatch):
    monkeypatch.setattr(turn_outcome, "observe",
                        lambda *_a, **_k: {"state": "stalled", "reason": "max_tokens", "at": NOW - 10})
    assert server._stalled_turn_fields(_row(running=False, category="finished"), NOW) == {}


def test_normal_waiting_child_is_not_stalled(monkeypatch):
    monkeypatch.setattr(turn_outcome, "observe",
                        lambda *_a, **_k: {"state": "ok", "reason": "", "at": NOW - 10})
    assert server._stalled_turn_fields(_row(), NOW) == {}
    monkeypatch.setattr(turn_outcome, "observe",
                        lambda *_a, **_k: {"state": "stalled", "reason": "api_error", "at": NOW - 90000})
    assert server._stalled_turn_fields(_row(), NOW) == {}


_DSH_BOX = ["╭" + "─" * 58 + "╮", "  ⌸ ❯" + " " * 52 + "⛶", "╰" + "─" * 58 + "╯"]


def _dsh_first_turn(*tail):
    """dsh-tui 0.16.1 before any response: the footer has no context usage yet."""
    return [{"type": "turn/start", "time": (NOW - 60) * 1000, "data": {"turn": 1}},
            {"type": "llm/retry", "time": (NOW - 30) * 1000, "data": {"turn": 1, "retry": 1}},
            {"type": "llm/retry-started", "time": (NOW - 29) * 1000, "data": {"turn": 1, "retry": 1}},
            *tail]


_DSH_FAILED = {"type": "turn/end", "time": (NOW - 10) * 1000, "data": {"turn": 1, "reason": {
    "kind": "error", "error": {"code": "TIMEOUT", "message": "DeepSeek Messages stream idle timeout"}}}}


def test_dsh_stopped_before_its_first_response_is_stalled_and_told_once(tmp_path):
    screen = "\n".join(["  ❯ hello", "  ──── turn error · DeepSeek Messages stream idle timeout ────",
                        *_DSH_BOX, "   local-model · high · workspace"])
    activity = harness_activity.parse_activity(screen, "dsh")
    path = _write(tmp_path / "session.jsonl", _dsh_first_turn(_DSH_FAILED))
    fields = server._stalled_turn_fields(
        _row(program="dsh", act_state=activity, transcript_path=path), NOW)
    assert (fields.get("act_state"), fields.get("stall_reason_code"), fields.get("stall_at")) == (
        "stalled", "api_error", NOW - 10)
    sent = []
    monitor = turn_stalls.Monitor(tmp_path / "turn-stalls.json", lambda row: sent.append(row) or "sent")
    sample = dict(name="Child", parent="Parent", generation="g", program="dsh", agent_id=1,
                  project_key="/project", stall_at=fields["stall_at"], reason="", reset="",
                  reason_code=fields["stall_reason_code"])
    for tick in range(4):
        monitor.tick([sample], now=NOW + tick * 30)
    assert len(sent) == 1


@pytest.mark.parametrize("rows", [
    [],
    [{"type": "turn/start", "time": (NOW - 180) * 1000, "data": {"turn": 1}}],
    _dsh_first_turn(),
    _dsh_first_turn(_DSH_FAILED, {"type": "turn/start", "time": (NOW - 5) * 1000, "data": {"turn": 2}}),
], ids=["starting", "loading", "retrying", "new-turn"])
@pytest.mark.parametrize("activity", [None, "work", "wait"])
def test_dsh_without_a_finished_first_turn_is_not_stalled(tmp_path, rows, activity):
    path = _write(tmp_path / "session.jsonl", rows)
    assert server._stalled_turn_fields(
        _row(program="dsh", act_state=activity, transcript_path=path), NOW) == {}


@pytest.mark.parametrize("program", ["claude", "codex", "agy", "hermes"])
def test_unread_screen_is_not_a_stop_for_other_harnesses(monkeypatch, program):
    monkeypatch.setattr(turn_outcome, "observe",
                        lambda *_a, **_k: {"state": "stalled", "reason": "api_error", "at": NOW - 10})
    assert server._stalled_turn_fields(_row(program=program, act_state=None), NOW) == {}

def test_usage_limit_stall_reaches_the_notice_fields(monkeypatch):
    monkeypatch.setattr(turn_outcome, "observe",
                        lambda *_a, **_k: {"state": "stalled", "reason": "usage_limit",
                                           "at": NOW - 10, "reset": "2026-12-08 03:12 UTC"})
    fields = server._stalled_turn_fields(_row(), NOW)
    assert fields["stall_reason_code"] == "usage_limit"
    assert fields["stall_reason"] == turn_outcome.REASONS["usage_limit"]
    assert fields["stall_reset"] == "2026-12-08 03:12 UTC"
    # No recorded reset time: the row simply does not carry the field.
    monkeypatch.setattr(turn_outcome, "observe",
                        lambda *_a, **_k: {"state": "stalled", "reason": "usage_limit",
                                           "at": NOW - 10})
    assert "stall_reset" not in server._stalled_turn_fields(_row(), NOW)


def test_dsh_spent_balance_code_is_a_usage_limit():
    for code in ("QUOTA", "ACCOUNT_QUOTA"):
        assert turn_outcome._failure_kind(
            {"message": "Insufficient Balance", "code": code, "status": 402}) == "usage_limit"
    assert turn_outcome._failure_kind(
        {"message": "Too Many Requests", "code": "RATE_LIMIT", "status": 429}) == "api_error"


@pytest.mark.parametrize("text", (
    "Usage limit reached",
    "You've used your included Fable usage for this week",
))
def test_claude_limit_wordings_without_a_quota_record(text):
    row = {"type": "assistant", "error": "rate_limit", "isApiErrorMessage": True,
           "message": {"content": [{"type": "text", "text": text}]}}
    assert turn_outcome._claude_limit(row, row["message"])["reason"] == "usage_limit"


def _hermes_meta_db(path, rows):
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT,"
                       " role TEXT, content TEXT, timestamp REAL, finish_reason TEXT,"
                       " display_kind TEXT, display_metadata TEXT)")
    connection.executemany(
        "INSERT INTO messages (session_id, role, content, timestamp, finish_reason,"
        " display_kind, display_metadata) VALUES (?, ?, '', ?, ?, ?, ?)",
        [(r[0], r[1], r[2], r[3], None, r[4]) if len(r) == 5 else r for r in rows])
    connection.commit()
    connection.close()
    return str(path)


@pytest.mark.parametrize(("meta", "expected_state", "expected_reason"), [
    (json.dumps({
        "error": "HTTP 402: Insufficient credits",
        "error_surface": {"layer": "billing", "code": "billing", "retryable": False},
    }), "stalled", "usage_limit"),
    (json.dumps({
        "error": "HTTP 429: Rate limit exceeded, please retry",
        "error_surface": {"layer": "provider", "code": "rate_limit", "retryable": True},
    }), "stalled", "api_error"),
    (json.dumps({
        "error": "Internal server error",
        "error_surface": {"layer": "provider", "code": "server_error", "retryable": True},
    }), "stalled", "api_error"),
    (json.dumps({
        "error": "Connection error.",
        "error_surface": {"layer": "endpoint", "code": "timeout", "retryable": True},
    }), "stalled", "api_error"),
    (json.dumps({
        "error": "Provider reported usage/credit exhaustion (unverified)",
        "error_surface": {"layer": "billing", "code": "billing_unverified", "retryable": False},
    }), "stalled", "api_error"),
    (None, "ok", ""),
    (json.dumps({"interrupted": True}), "ok", ""),
])
def test_hermes_failed_turn_boundary_rows(tmp_path, meta, expected_state, expected_reason):
    db = _hermes_meta_db(tmp_path / "boundary.db", [
        ("s1", "user", NOW - 20, None, None, None),
        ("s1", "assistant", NOW - 10, None, "failed_turn", meta),
    ])
    outcome = turn_outcome.observe("hermes", db, session_id="s1", now=NOW)
    assert outcome == {"state": expected_state, "reason": expected_reason, "at": NOW - 10}


def test_hermes_billing_metadata_is_a_usage_limit_without_leaking_text(tmp_path):
    meta = json.dumps({
        "error": "Billing or credits exhausted: account sample-acct balance depleted",
        "error_surface": {"layer": "billing", "code": "billing", "retryable": False},
    })
    db = _hermes_meta_db(tmp_path / "billing.db", [
        ("s1", "user", NOW - 20, None, None),
        ("s1", "assistant", NOW - 10, "error", meta),
    ])
    outcome = turn_outcome.observe("hermes", db, session_id="s1", now=NOW)
    assert outcome == {"state": "stalled", "reason": "usage_limit", "at": NOW - 10}
    assert "sample-acct" not in json.dumps(outcome)

    # A matching marker in display_metadata["error"] also classifies as usage_limit.
    quota_meta = json.dumps({
        "error": "Exceeded your current quota",
        "error_surface": {"layer": "provider", "code": "rate_limit", "retryable": True},
    })
    db2 = _hermes_meta_db(tmp_path / "quota.db", [
        ("s1", "user", NOW - 20, None, None),
        ("s1", "assistant", NOW - 10, "agent_error", quota_meta),
    ])
    assert turn_outcome.observe("hermes", db2, session_id="s1", now=NOW) == {
        "state": "stalled", "reason": "usage_limit", "at": NOW - 10}


@pytest.mark.parametrize(("finish", "meta"), [
    ("error", json.dumps({
        "error": "Provider reported usage/credit exhaustion (unverified)",
        "error_surface": {"layer": "billing", "code": "billing_unverified", "retryable": False},
    })),
    ("error", json.dumps({
        "error": "429 Too many requests, please retry",
        "error_surface": {"layer": "provider", "code": "rate_limit", "retryable": True},
    })),
    ("error", json.dumps({
        "error": "Service overloaded, try again shortly",
        "error_surface": {"layer": "provider", "code": "overloaded", "retryable": True},
    })),
    ("content_filter", json.dumps({
        "error": "blocked",
        "error_surface": {"layer": "billing", "code": "billing", "retryable": False},
    })),
    ("error", None),
    ("error", "{not-json"),
])
def test_hermes_transient_unverified_or_unknown_errors_stay_api_error(tmp_path, finish, meta):
    db = _hermes_meta_db(tmp_path / "stay.db", [
        ("s1", "user", NOW - 20, None, None),
        ("s1", "assistant", NOW - 10, finish, meta),
    ])
    assert turn_outcome.observe("hermes", db, session_id="s1", now=NOW) == {
        "state": "stalled", "reason": "api_error", "at": NOW - 10}


@pytest.mark.parametrize("error_value", [
    "Quota limit reached (sample plan)",
    "You have exceeded your current quota, check billing.",
    {"code": "RESOURCE_EXHAUSTED", "message": "Model quota limit exceeded for sample-acct"},
])
def test_agy_quota_error_is_a_usage_limit_without_leaking_text(tmp_path, error_value):
    path = _write(tmp_path / "agy-quota.jsonl", [
        {"type": "USER_INPUT", "status": "DONE", "created_at": _iso(NOW - 20)},
        {"type": "ERROR_MESSAGE", "status": "DONE", "created_at": _iso(NOW - 10),
         "error": error_value},
    ])
    outcome = turn_outcome.observe("agy", path, now=NOW)
    assert outcome == {"state": "stalled", "reason": "usage_limit", "at": NOW - 10}
    assert "sample-acct" not in json.dumps(outcome)


@pytest.mark.parametrize("error_value", [
    "API error (attempt 1): 429 Too many requests",
    "API error (attempt 1): overloaded",
    "API error (attempt 1): RESOURCE_EXHAUSTED (code 429)",
    "max output tokens exceeded in checkpoint",
])
def test_agy_transient_or_unrelated_errors_stay_api_error(tmp_path, error_value):
    path = _write(tmp_path / "agy-transient.jsonl", [
        {"type": "USER_INPUT", "status": "DONE", "created_at": _iso(NOW - 20)},
        {"type": "ERROR_MESSAGE", "status": "DONE", "created_at": _iso(NOW - 10),
         "error": error_value},
    ])
    assert turn_outcome.observe("agy", path, now=NOW) == {
        "state": "stalled", "reason": "api_error", "at": NOW - 10}


def test_agy_planner_error_quota_after_normal_is_usage_limit_but_tool_error_stays_ok(tmp_path):
    planner = _write(tmp_path / "planner-quota.jsonl", [
        {"type": "USER_INPUT", "status": "DONE", "created_at": _iso(NOW - 30)},
        {"type": "PLANNER_RESPONSE", "status": "DONE", "created_at": _iso(NOW - 20)},
        {"type": "PLANNER_RESPONSE", "status": "ERROR", "created_at": _iso(NOW - 10),
         "error": "Quota limit reached"},
    ])
    assert turn_outcome.observe("agy", planner, now=NOW) == {
        "state": "stalled", "reason": "usage_limit", "at": NOW - 10}

    tool = _write(tmp_path / "tool-quota.jsonl", [
        {"type": "USER_INPUT", "status": "DONE", "created_at": _iso(NOW - 30)},
        {"type": "PLANNER_RESPONSE", "status": "DONE", "created_at": _iso(NOW - 20)},
        {"type": "ERROR_MESSAGE", "status": "DONE", "created_at": _iso(NOW - 10),
         "error": "Tool output mentioned quota exceeded"},
    ])
    assert turn_outcome.observe("agy", tool, now=NOW)["state"] == "ok"
