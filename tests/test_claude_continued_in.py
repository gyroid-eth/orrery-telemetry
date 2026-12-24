"""A conversation Claude Code moved to another session id is followed."""
from __future__ import annotations

import io
import json
import os
import sqlite3

import pytest

from dashboard import claude_history, server
from hooks import claude_chrome_policy
from test_dashboard_claude_history_binding import AGENT, SID, binding, rewrite  # noqa: F401 (fixture)

SECOND = "a6ebe00c-1111-4222-8333-123456789abc"
THIRD = "b7fcf11d-1111-4222-8333-123456789abc"


@pytest.fixture(autouse=True)
def fresh_cache():
    claude_history.invalidate_roster_cache()


def line(**record):
    return json.dumps(record) + "\n"


def moved(binding, source, target):
    with (binding["directory"] / f"{source}.jsonl").open("a") as handle:
        handle.write(line(type="continued-in", timestamp="2026-12-08T15:13:32.031Z",
                          sessionId=source, continuedInSessionId=target))


def derived(sid, source):
    return line(type="derived-from", v=1, sessionId=sid, sessions=[
        {"type": "claude_code_session", "id": source, "via": "compact"}])


def successor(binding, sid, *, source=SID, header=None):
    path = binding["directory"] / f"{sid}.jsonl"
    owner = header or sid
    path.write_text(line(type="ai-title", sessionId=owner) + derived(owner, source)
                    + line(type="user", sessionId=owner))
    return path


def bound(binding):
    result = server._claude_history_binding(AGENT)
    assert result["history_binding"] == "bound"
    return result["history_session_id"], result["transcript_path"]


def original(binding):
    return SID, str(binding["transcript"])


def only_this_project(binding):
    """History and resume look names up without a project; drop the namesake."""
    with sqlite3.connect(binding["db"]) as con:
        con.execute("DELETE FROM agents WHERE id=99")


def test_no_continuation_stays(binding):
    assert bound(binding) == original(binding)


def test_one_step(binding):
    target = successor(binding, SECOND)
    moved(binding, SID, SECOND)
    # Metadata after the hand-over does not bring the conversation back.
    with binding["transcript"].open("a") as handle:
        handle.write(line(type="ai-title", sessionId=SID))
    assert bound(binding) == (SECOND, str(target))
    only_this_project(binding)
    assert binding["resolvers"]["_indexed_transcript"](AGENT) == str(target)


def test_two_steps_and_a_move_seen_after_the_first_poll(binding):
    successor(binding, SECOND)
    assert bound(binding) == original(binding)
    moved(binding, SID, SECOND)
    assert bound(binding)[0] == SECOND
    target = successor(binding, THIRD, source=SECOND)
    moved(binding, SECOND, THIRD)
    assert bound(binding) == (THIRD, str(target))


def compacted(binding, sid, *, source, header=None):
    """The shape a compact leaves: metadata, then large snapshots, then talk."""
    path = binding["directory"] / f"{sid}.jsonl"
    owner = header or sid
    path.write_text(
        line(type="ai-title", sessionId=owner) + line(type="session-owner", sessionId=owner)
        + line(type="derived-from", v=1, sessionId=owner, sessions=[
            {"type": "claude_code_session", "id": source, "via": "compact"},
            {"type": "claude_code_session", "id": source, "via": "fork"}])
        + line(type="file-history-snapshot", snapshot="x" * 15360) * 20
        + line(type="user", sessionId=owner))
    return path


def test_compacted_successor_with_its_first_message_far_from_the_start(binding):
    target = compacted(binding, SECOND, source=SID)
    moved(binding, SID, SECOND)
    assert target.read_bytes().index(b'"type": "user"') > 300_000
    assert bound(binding) == (SECOND, str(target))
    third = compacted(binding, THIRD, source=SECOND)
    moved(binding, SECOND, THIRD)
    assert bound(binding) == (THIRD, str(third))


@pytest.mark.parametrize("change", [{"source": THIRD}, {"source": SID, "header": THIRD}])
def test_compacted_successor_of_something_else(binding, change):
    compacted(binding, SECOND, **change)
    moved(binding, SID, SECOND)
    assert bound(binding) == original(binding)


def test_receipt_that_names_the_compacted_file(binding):
    # After a resume under the new id the receipt points at that file itself.
    target = compacted(binding, SECOND, source=SID)
    rewrite(binding, session_id=SECOND, transcript_path=str(target))
    assert bound(binding) == (SECOND, str(target))


def test_missing_successor(binding):
    moved(binding, SID, SECOND)
    assert bound(binding) == original(binding)
    # The new file can appear after the hand-over line.
    target = successor(binding, SECOND)
    assert bound(binding) == (SECOND, str(target))


def test_successor_with_another_id(binding):
    successor(binding, SECOND, header=THIRD)
    moved(binding, SID, SECOND)
    assert bound(binding) == original(binding)


@pytest.mark.parametrize("tail", [line(type="assistant", sessionId=SID), "{broken\n"])
def test_conversation_or_broken_line_after_hand_over(binding, tail):
    successor(binding, SECOND)
    moved(binding, SID, SECOND)
    with binding["transcript"].open("a") as handle:
        handle.write(tail)
    assert bound(binding) == original(binding)


def test_successor_that_does_not_say_where_it_came_from(binding):
    (binding["directory"] / f"{SECOND}.jsonl").write_text(line(type="user", sessionId=SECOND))
    moved(binding, SID, SECOND)
    assert bound(binding) == original(binding)


def test_cycle_stops(binding):
    target = successor(binding, SECOND)
    moved(binding, SID, SECOND)
    moved(binding, SECOND, SID)
    assert bound(binding) == (SECOND, str(target))


def test_successor_claimed_by_another_agent(binding):
    successor(binding, SECOND)
    moved(binding, SID, SECOND)
    (binding["indices"] / "43.json").write_text(json.dumps(
        {**binding["record"], "agent_id": 43, "agent_name": "Other", "registered_by": "Other",
         "session_id": SECOND, "transcript_path": str(binding["directory"] / f"{SECOND}.jsonl")}))
    assert bound(binding) == original(binding)
    only_this_project(binding)
    assert binding["resolvers"]["_indexed_transcript"](AGENT) == str(binding["transcript"])


def test_large_transcript_reads_only_the_tail_once(binding, monkeypatch):
    with binding["transcript"].open("a") as handle:
        handle.write(line(type="user", sessionId=SID, message="x" * 1000) * 4000)
    successor(binding, SECOND)
    moved(binding, SID, SECOND)
    size = binding["transcript"].stat().st_size
    assert size > 4_000_000
    reads = []

    class Counting(io.BufferedReader):
        def read(self, *args):
            data = super().read(*args)
            reads.append(len(data))
            return data

    real = os.fdopen
    inode = binding["transcript"].stat().st_ino

    def fdopen(fd, *args, **kwargs):
        if args[:1] == ("rb",) and os.fstat(fd).st_ino == inode:
            return Counting(io.FileIO(fd, "rb"))
        return real(fd, *args, **kwargs)

    monkeypatch.setattr(claude_history.os, "fdopen", fdopen)
    assert bound(binding)[0] == SECOND
    assert sum(reads) == claude_history._CONTINUATION_TAIL
    assert bound(binding)[0] == SECOND
    assert sum(reads) == claude_history._CONTINUATION_TAIL  # cached by file version


@pytest.mark.parametrize("steps", [1, 2])
def test_launch_record_of_an_earlier_id_after_a_restart(binding, tmp_path, monkeypatch, steps):
    # The receipt already names the new file and nothing has walked the chain.
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path / "runtime"))
    children = tmp_path / "runtime" / "child-agents"
    claude_chrome_policy._write(claude_chrome_policy.session_path(str(children), AGENT, SID), {
        "version": 4, "agent_name": AGENT, "session_id": SID, "launch_id": "a" * 32,
        "standalone": False, "claude_chrome": False, "chrome_device": "",
        "base": "mail-only", "tools": {}})
    target, sid = successor(binding, SECOND), SECOND
    if steps == 2:
        target, sid = successor(binding, THIRD, source=SECOND), THIRD
    rewrite(binding, session_id=sid, transcript_path=str(target))
    assert bound(binding) == (sid, str(target))
    record_sid = server._claude_launch_sid(AGENT, sid, str(target))
    assert record_sid == SID
    spec, error = server._claude_child_tools(AGENT, record_sid)
    assert not error and spec["base"] == "mail-only"
    monkeypatch.setattr(server, "_claude_resume_tools",
                        lambda session, step, cwd, chrome, *, read_settings=None: (None, None, f"asked {step}"))
    assert server._claude_resume_tools_capability(AGENT, sid, str(target)) == "config_unrestorable"
