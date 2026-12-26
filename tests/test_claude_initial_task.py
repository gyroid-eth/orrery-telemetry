"""A Claude child gets its first prompt as an argument and is watched until it acts.

On 2026-10-01 Sonnet 5 children started outside the vault answered the pasted
launch prompt with a question to the user, 6 times in 6, however the prompt was
worded: Claude Code follows instructions inside a paste only when the user's own
message asks it to. The launcher now passes the prompt as `claude [prompt]`, and
a watcher reads the child's transcript: if the first turn calls no tool, or
nothing happens in time, the parent is told by Mail instead of waiting in silence.
"""
from __future__ import annotations

import http.server
import json
import os
import pathlib
import runpy
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from test_spawn_child_embed_task import _fake_launch_env


ROOT = pathlib.Path(__file__).resolve().parents[1]
HELPER = ROOT / "hooks" / "claude-initial-task-status.py"
SPAWN = ROOT / "hooks" / "spawn_child.sh"
HEAD = "Child agent startup. AGENT_NAME=Watched; parent=ParentAgent. Follow the child-agent startup"


def _now_stamp() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _transcript(path: pathlib.Path, *assistant_rows: dict, first_user: str = HEAD + " procedure",
                written: str | None = None) -> None:
    rows = [
        {"type": "mode"},
        {"type": "user", "isMeta": True, "message": {"role": "user", "content": "<local-command>"}},
        {"type": "user", "timestamp": written or _now_stamp(),
         "message": {"role": "user", "content": first_user}},
        *assistant_rows,
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def _assistant(*blocks: dict, stop: str | None, message_id: str | None = None) -> dict:
    message = {"role": "assistant", "content": list(blocks), "stop_reason": stop}
    if message_id:
        message["id"] = message_id
    return {"type": "assistant", "message": message}


THINKING = {"type": "thinking", "thinking": "..."}
TOOL = {"type": "tool_use", "name": "Bash", "input": {"command": "ps"}}
ASK = {"type": "tool_use", "id": "ask1", "name": "AskUserQuestion",
       "input": {"questions": [{"question": "Which one?", "options": []}]}}
QUESTION = {"type": "text", "text": "Before I run anything: did you set this up?"}
REPORT = {"type": "tool_use", "id": "report1", "name": "mcp__orrery-mail__send_message",
          "input": {"to": ["ParentAgent"], "subject": "done", "body_md": "done"}}
DONE = {"type": "text", "text": "Reported to ParentAgent."}
# A tool result comes back as a user row; it is not someone answering.
RESULT = {"type": "user", "message": {"role": "user", "content": [
    {"type": "tool_result", "tool_use_id": "x", "content": "ok"}]}}


def _result(tool_use_id: str, *, error: bool = False, content: str = "ok") -> dict:
    block = {"type": "tool_result", "tool_use_id": tool_use_id, "content": "refused" if error else content}
    if error:
        block["is_error"] = True
    return {"type": "user", "message": {"role": "user", "content": [block]}}


REPORT_OK = _result("report1", content=json.dumps({
    "deliveries": [{"project": "/fixture", "payload": {"id": 1, "to": ["ParentAgent"]}}],
    "count": 1,
}))


def _background_tool(tool_use_id: str) -> dict:
    return {"type": "tool_use", "id": tool_use_id, "name": "Bash",
            "input": {"command": "true", "run_in_background": True}}


def _task_notification(tool_use_id: str) -> dict:
    return {"type": "user", "origin": {"kind": "task-notification"}, "message": {
        "role": "user",
        "content": (f"<task-notification>\n<task-id>task-{tool_use_id}</task-id>\n"
                    f"<tool-use-id>{tool_use_id}</tool-use-id>\n"
                    "<status>completed</status>\n</task-notification>"),
    }}


def _status(projects: pathlib.Path, head: str = HEAD, since: float = 0) -> dict:
    result = subprocess.run(
        [sys.executable, str(HELPER), str(projects), str(since), head, "ParentAgent"],
        text=True, capture_output=True, check=True,
    )
    return json.loads(result.stdout)


# --- reading the transcript ---------------------------------------------------


def test_a_first_turn_calling_tools_is_working_until_it_ends(tmp_path):
    _transcript(tmp_path / "p" / "a.jsonl", _assistant(THINKING, stop="tool_use"),
                _assistant(TOOL, stop="tool_use"), RESULT)
    assert _status(tmp_path)["status"] == "working"


def test_a_first_turn_that_ends_with_the_report_is_reported(tmp_path):
    _transcript(tmp_path / "p" / "a.jsonl", _assistant(TOOL, stop="tool_use"), RESULT,
                _assistant(REPORT, stop="tool_use"), REPORT_OK, _assistant(DONE, stop="end_turn"))
    assert _status(tmp_path)["status"] == "reported"


@pytest.mark.parametrize(("tool", "expected"), [
    (_background_tool("bg1"), "working"),
    (dict(TOOL, id="bg1"), "ended_without_report"),
])
def test_a_turn_ending_without_a_report_waits_for_background_work(tmp_path, tool, expected):
    _transcript(tmp_path / "p" / "a.jsonl", _assistant(tool, stop="tool_use"),
                _result("bg1"), _assistant(QUESTION, stop="end_turn"))
    assert _status(tmp_path)["status"] == expected


def test_a_report_after_a_background_completion_is_seen_on_append(tmp_path):
    module = runpy.run_path(str(HELPER))
    turn = module["FirstTurn"](HEAD, "ParentAgent")
    path = tmp_path / "p" / "a.jsonl"
    _transcript(path, _assistant(_background_tool("bg1"), stop="tool_use"), _result("bg1"),
                _assistant(QUESTION, stop="end_turn"))
    stream = module["Transcript"](path, turn)
    stream.update()
    with path.open("a", encoding="utf-8") as handle:
        for row in (_task_notification("bg1"), _assistant(REPORT, stop="tool_use"),
                    REPORT_OK, _assistant(DONE, stop="end_turn")):
            handle.write(json.dumps(row) + "\n")
    stream.update()
    assert turn.status() == "reported"


def test_a_turn_without_a_report_ends_only_after_all_background_completions(tmp_path):
    path = tmp_path / "p" / "a.jsonl"
    rows = (
        _assistant(_background_tool("bg1"), _background_tool("bg2"), stop="tool_use"),
        _result("bg1"), _result("bg2"), _assistant(QUESTION, stop="end_turn"),
        _task_notification("bg2"), _task_notification("bg2"),
        _assistant(QUESTION, stop="end_turn"),
    )
    _transcript(path, *rows)
    assert _status(tmp_path)["status"] == "working"
    _transcript(path, *rows, _task_notification("bg1"))
    assert _status(tmp_path)["status"] == "working"
    _transcript(path, *rows, _task_notification("bg1"), _assistant(QUESTION, stop="end_turn"))
    assert _status(tmp_path)["status"] == "ended_without_report"


def test_a_failed_background_tool_does_not_delay_the_no_report_status(tmp_path):
    _transcript(tmp_path / "p" / "a.jsonl", _assistant(_background_tool("bg1"), stop="tool_use"),
                _result("bg1", error=True), _assistant(QUESTION, stop="end_turn"))
    assert _status(tmp_path)["status"] == "ended_without_report"


@pytest.mark.parametrize("parent_received", [False, True], ids=["parent-failed", "parent-received"])
def test_partial_delivery_counts_only_when_the_parent_received_it(tmp_path, parent_received):
    parent, other = "ParentAgent@peer-a", "OtherAgent@peer-b"
    delivered, failed = (parent, other) if parent_received else (other, parent)
    report = dict(REPORT, input={**REPORT["input"], "to": [f"@{parent}", f"@{other}"]})
    result = _result("report1", content=json.dumps({
        "count": 1,
        "deliveries": [{"project": f"peer:{delivered.split('@')[1]}",
                        "payload": {"id": 2, "to": [delivered]}}],
        "errors": [{"recipient": failed, "error": "PEER_UNREACHABLE"}],
    }))
    _transcript(tmp_path / "p" / "a.jsonl", _assistant(_background_tool("bg1"), stop="tool_use"),
                _result("bg1"), _assistant(report, stop="tool_use"),
                result, _assistant(DONE, stop="end_turn"))
    module = runpy.run_path(str(HELPER))
    status = module["check"](tmp_path, 0, HEAD, parent)["status"]
    assert status == ("reported" if parent_received else "working")


def test_refused_report_keeps_waiting_for_background_work(tmp_path):
    path = tmp_path / "p" / "a.jsonl"
    rows = (
        _assistant(_background_tool("bg1"), stop="tool_use"), _result("bg1"),
        _assistant(REPORT, stop="tool_use"), _result("report1", error=True),
        _assistant(QUESTION, stop="end_turn"),
    )
    _transcript(path, *rows)
    assert _status(tmp_path)["status"] == "working"

    _transcript(path, *rows, _task_notification("bg1"), _assistant(DONE, stop="end_turn"))
    assert _status(tmp_path)["status"] == "report_failed"


def test_a_report_that_mail_refused_is_not_a_report(tmp_path):
    """Re-check of #163, P2-R1: calling send_message is not delivering it."""
    _transcript(tmp_path / "p" / "a.jsonl", _assistant(REPORT, stop="tool_use"),
                _result("report1", error=True), _assistant(DONE, stop="end_turn"))
    assert _status(tmp_path)["status"] == "report_failed"


def test_a_report_whose_result_never_came_is_not_a_report(tmp_path):
    _transcript(tmp_path / "p" / "a.jsonl", _assistant(REPORT, stop="tool_use"),
                _assistant(DONE, stop="end_turn"))
    assert _status(tmp_path)["status"] == "report_failed"


def test_a_send_message_without_recipients_is_not_the_report(tmp_path):
    unaddressed = dict(REPORT, input={"subject": "x", "body_md": "x"})
    _transcript(tmp_path / "p" / "a.jsonl", _assistant(unaddressed, stop="tool_use"), REPORT_OK,
                _assistant(DONE, stop="end_turn"))
    assert _status(tmp_path)["status"] == "ended_without_report"


def test_an_earlier_conversation_of_the_same_name_is_not_this_launch(tmp_path):
    """Re-check of #163, P2-R2: a relaunch sends the same first words, and the
    old conversation may still be written to (a resume), so its mtime is new."""
    _transcript(tmp_path / "p" / "old.jsonl", _assistant(REPORT, stop="tool_use"), REPORT_OK,
                _assistant(DONE, stop="end_turn"), written="2026-09-01T01:00:00Z")
    assert _status(tmp_path, since=time.time())["status"] == "pending"
    _transcript(tmp_path / "p" / "new.jsonl", _assistant(QUESTION, stop="end_turn"))
    status = _status(tmp_path, since=time.time() - 1)
    assert status["status"] == "declined" and status["transcript"].endswith("new.jsonl")


def test_checking_and_then_declining_in_words_is_caught(tmp_path):
    """Review of #163, P2-2: tools first, then a refusal, and no report."""
    check = {"type": "tool_use", "name": "mcp__orrery-mail__runtime_status", "input": {}}
    _transcript(tmp_path / "p" / "a.jsonl", _assistant(check, stop="tool_use"), RESULT,
                _assistant(QUESTION, stop="end_turn"))
    status = _status(tmp_path)
    assert status["status"] == "ended_without_report"
    assert "did you set this up?" in status["text"]


def test_a_report_to_someone_else_is_not_the_report(tmp_path):
    other = dict(REPORT, input={"to": ["SomeoneElse"], "subject": "x", "body_md": "x"})
    _transcript(tmp_path / "p" / "a.jsonl", _assistant(other, stop="tool_use"), RESULT,
                _assistant(DONE, stop="end_turn"))
    assert _status(tmp_path)["status"] == "ended_without_report"


def _reply(**extra) -> dict:
    """A reply names no recipient unless asked to: Mail answers the original sender."""
    return {"type": "tool_use", "id": "reply1", "name": "mcp__orrery-mail__reply_message",
            "input": {"message_id": 7, "body_md": "done", **extra}}


def _reply_result(*to: str, error: str = "") -> dict:
    """What Mail answers: who got it, and in `errors` who did not."""
    return _result("reply1", content=json.dumps({
        "reply_to": 7, "count": 1, "deliveries": [{"project": "/fixture", "payload": {"id": 8, "to": list(to)}}],
        **({"errors": [{"recipient": error, "error": "PEER_UNREACHABLE"}]} if error else {})}))


BLOCKED_REPLY = _result("reply1", content=json.dumps({"error": {"type": "CONTACT_BLOCKED", "message": "x"}}))


@pytest.mark.parametrize(("parent", "reply", "results", "expected"), [
    ("ParentAgent", _reply(), [_reply_result("ParentAgent")], "reported"),
    ("ParentAgent", _reply(to=["ParentAgent"]), [_reply_result("ParentAgent")], "reported"),
    ("ParentAgent@peer-a", _reply(), [_reply_result("ParentAgent@peer-a")], "reported"),
    ("ParentAgent", _reply(), [_reply_result("SomeoneElse")], "ended_without_report"),
    ("ParentAgent@peer-a", _reply(), [_reply_result("ParentAgent@peer-b")], "ended_without_report"),
    ("ParentAgent", _reply(to=["SomeoneElse"]), [_result("reply1", error=True)], "ended_without_report"),
    ("ParentAgent", _reply(), [_result("reply1", error=True)], "report_failed"),
    ("ParentAgent", _reply(to=["ParentAgent"]), [_result("reply1", error=True)], "report_failed"),
    ("ParentAgent", _reply(), [BLOCKED_REPLY], "report_failed"),
    ("ParentAgent", _reply(), [], "report_failed"),
    # Only the cc got it: a delivery without `to` is not the reply arriving.
    ("ParentAgent@peer-a", _reply(cc=["SomeoneElse"]), [_reply_result(error="ParentAgent@peer-a")], "report_failed"),
], ids=["parent", "named-parent", "remote-parent", "someone-else", "same-name-elsewhere", "someone-else-failed",
        "failed", "named-parent-failed", "blocked", "no-result", "only-cc"])
def test_a_reply_is_the_report_when_the_parent_received_it(tmp_path, parent, reply, results, expected):
    _transcript(tmp_path / "p" / "a.jsonl", _assistant(TOOL, stop="tool_use"), RESULT,
                _assistant(reply, stop="tool_use"), *results, _assistant(DONE, stop="end_turn"))
    module = runpy.run_path(str(HELPER))
    assert module["check"](tmp_path, 0, HEAD, parent)["status"] == expected


@pytest.mark.parametrize(("parent", "recipient"), [
    ("ParentAgent@peer-a", "ParentAgent@peer-a"),
    ("ParentAgent@peer-a", "@ParentAgent@peer-a"),
    ("parentagent@peer-a", "ParentAgent@peer-a"),
])
def test_a_remote_parent_report_without_the_leading_at_is_reported(tmp_path, parent, recipient):
    report = dict(REPORT, input={**REPORT["input"], "to": [recipient]})
    delivered = _result("report1", content=json.dumps({
        "count": 1,
        "deliveries": [{"project": f"peer:{recipient.split('@')[-1]}",
                        "payload": {"id": 2, "to": [recipient]}}],
    }))
    _transcript(tmp_path / "p" / "a.jsonl", _assistant(TOOL, stop="tool_use"), RESULT,
                _assistant(report, stop="tool_use"), delivered,
                _assistant(DONE, stop="end_turn"))
    module = runpy.run_path(str(HELPER))
    assert module["check"](tmp_path, 0, HEAD, parent)["status"] == "reported"


@pytest.mark.parametrize(("recipient", "delivered_project", "delivered_to", "error", "expected"), [
    ("ParentAgent@localbox", "/fixture", ["ParentAgent"], False, "reported"),
    ("@ParentAgent@localbox", "/fixture", ["ParentAgent"], False, "reported"),
    ("ParentAgent@otherbox", "peer:otherbox", ["ParentAgent@otherbox"], False, "ended_without_report"),
    ("ParentAgent@localbox", "/fixture", ["ParentAgent"], True, "ended_without_report"),
])
def test_a_local_parent_addressed_with_a_machine_label_uses_the_delivery_receipt(
    tmp_path, recipient, delivered_project, delivered_to, error, expected
):
    report = dict(REPORT, input={**REPORT["input"], "to": [recipient]})
    delivered = _result(
        "report1",
        error=error,
        content=json.dumps({
            "count": 0 if error else 1,
            "deliveries": [] if error else [{"project": delivered_project,
                                             "payload": {"id": 2, "to": delivered_to}}],
        }),
    )
    _transcript(tmp_path / "p" / "a.jsonl", _assistant(TOOL, stop="tool_use"), RESULT,
                _assistant(report, stop="tool_use"), delivered,
                _assistant(DONE, stop="end_turn"))
    module = runpy.run_path(str(HELPER))
    assert module["check"](tmp_path, 0, HEAD, "ParentAgent")["status"] == expected


def test_a_first_turn_still_being_written_is_thinking(tmp_path):
    _transcript(tmp_path / "p" / "a.jsonl", _assistant(THINKING, stop=None))
    assert _status(tmp_path)["status"] == "thinking"


def test_a_complete_question_row_is_read_before_its_newline_arrives(tmp_path):
    """A turn waiting on AskUserQuestion can be flushed without its newline.

    The row is complete JSON, so holding it as an unfinished line made the
    watcher call the child silent until the person answered and the next write
    completed the line: a false 180s timeout, then a "started" correction.
    """
    path = tmp_path / "p" / "a.jsonl"
    path.parent.mkdir(parents=True)
    rows = [
        {"type": "user", "timestamp": _now_stamp(),
         "message": {"role": "user", "content": HEAD + " procedure"}},
        _assistant(ASK, stop="tool_use"),
    ]
    path.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")
    status = _status(tmp_path)
    assert status["status"] == "working"
    assert status["tools"] == ["AskUserQuestion"]


def test_an_incomplete_last_row_stays_pending_until_it_is_complete(tmp_path):
    """Only a whole JSON object is read early; a half-written row still waits."""
    path = tmp_path / "p" / "a.jsonl"
    path.parent.mkdir(parents=True)
    prompt = {"type": "user", "timestamp": _now_stamp(),
              "message": {"role": "user", "content": HEAD + " procedure"}}
    path.write_text(json.dumps(prompt) + "\n" + '{"type":"assistant","message":',
                    encoding="utf-8")
    assert _status(tmp_path)["status"] == "pending"
    path.write_text(json.dumps(prompt) + "\n"
                    + json.dumps(_assistant(ASK, stop="tool_use")) + "\n",
                    encoding="utf-8")
    assert _status(tmp_path)["status"] == "working"


def test_a_row_read_before_its_newline_is_not_read_again(tmp_path):
    """The incremental reader advances past the row it consumed early."""
    module = runpy.run_path(str(HELPER))
    turn = module["FirstTurn"](HEAD)
    path = tmp_path / "p" / "a.jsonl"
    path.parent.mkdir(parents=True)
    prompt = {"type": "user", "timestamp": _now_stamp(),
              "message": {"role": "user", "content": HEAD + " procedure"}}
    path.write_text(json.dumps(prompt) + "\n" + json.dumps(_assistant(ASK, stop="tool_use")),
                    encoding="utf-8")
    stream = module["Transcript"](path, turn)
    stream.update()
    assert turn.status() == "working" and turn.tools == ["AskUserQuestion"]
    with path.open("a", encoding="utf-8") as handle:
        handle.write("\n" + json.dumps(RESULT) + "\n")
    stream.update()
    assert turn.tools == ["AskUserQuestion"]


def test_a_first_turn_of_text_alone_is_declined_with_its_words(tmp_path):
    """The shape every refusal had on 2026-10-01: thinking, text, end_turn."""
    # Thinking and text are two rows of one message, both stamped end_turn.
    _transcript(tmp_path / "p" / "a.jsonl", _assistant(THINKING, stop="end_turn", message_id="m1"),
                _assistant(QUESTION, stop="end_turn", message_id="m1"))
    status = _status(tmp_path)
    assert status["status"] == "declined"
    assert "did you set this up?" in status["text"]


def test_nothing_from_the_child_yet_is_pending(tmp_path):
    _transcript(tmp_path / "p" / "a.jsonl")
    assert _status(tmp_path)["status"] == "pending"


def test_another_childs_transcript_is_not_read_as_this_one(tmp_path):
    _transcript(tmp_path / "p" / "other.jsonl", _assistant(QUESTION, stop="end_turn"),
                first_user="Child agent startup. AGENT_NAME=Other; parent=ParentAgent.")
    assert _status(tmp_path) == {"status": "pending", "transcript": "", "text": "", "tools": []}


def test_a_transcript_older_than_the_launch_is_ignored(tmp_path):
    path = tmp_path / "p" / "a.jsonl"
    _transcript(path, _assistant(QUESTION, stop="end_turn"))
    os.utime(path, (1000, 1000))
    assert _status(tmp_path, since=time.time())["status"] == "pending"


def test_a_long_multibyte_first_line_still_matches(tmp_path):
    """The head is cut by characters; cutting bytes split a character."""
    first = "あなたは 子（親: 親）。この起動は --embed-task mode です。" + "日本語の文" * 40
    _transcript(tmp_path / "p" / "a.jsonl", _assistant(TOOL, stop="tool_use"), first_user=first)
    assert _status(tmp_path, head=first)["status"] == "working"


# --- the launcher -------------------------------------------------------------


class _Mail(http.server.BaseHTTPRequestHandler):
    calls: list[dict] = []

    def do_POST(self):  # noqa: N802 - http.server API
        length = int(self.headers.get("Content-Length", "0"))
        _Mail.calls.append(json.loads(self.rfile.read(length)))
        body = json.dumps({"jsonrpc": "2.0", "id": 1,
                           "result": {"content": [{"type": "text", "text": "{}"}]}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # noqa: D401 - silence
        pass


@pytest.fixture
def mail():
    _Mail.calls = []
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Mail)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/mcp"
    finally:
        server.shutdown()


def _spawn_watched(tmp_path, mail_url, *, transcript_rows=None, wait="6", extra=None):
    env, workdir = _fake_launch_env(tmp_path, codex=False)
    claude_home = tmp_path / "claude-home"
    (claude_home / "projects").mkdir(parents=True)
    env.update({
        "AGENTSTACK_CHILD_START_CHECK": "1",
        "AGENTSTACK_CHILD_START_WAIT_SECONDS": wait,
        "AGENTSTACK_CHILD_START_POLL_SECONDS": "1",
        "AGENTSTACK_MCP_URL": mail_url,
        "CLAUDE_CONFIG_DIR": str(claude_home),
        "AGENTSTACK_SPAWN_INCIDENT_LOG": str(tmp_path / "incidents.log"),
        **(extra or {}),
    })
    handoff = tmp_path / "child-token"
    handoff.write_text("child-owner-token", encoding="utf-8")
    handoff.chmod(0o600)
    binding = handoff.with_name(handoff.name + ".binding.json")
    binding.write_text(json.dumps({"agent_id": 73, "agent_name": "Watched",
                                   "project_key": "/shared/project", "program": "claude-code"}),
                       encoding="utf-8")
    binding.chmod(0o600)
    result = subprocess.run(
        ["/bin/bash", str(SPAWN), "--pre-registered", "Watched",
         "--child-token-file", str(handoff), "mail task", str(workdir)],
        cwd=ROOT, env=env, text=True, capture_output=True, timeout=60, check=False,
    )
    assert result.returncode == 0, result.stderr
    # The child writes its transcript once it is running, after the launch.
    if transcript_rows is not None:
        _transcript(claude_home / "projects" / "workdir" / "child.jsonl", *transcript_rows)
    return env


@pytest.fixture(autouse=True)
def _end_fake_sessions(tmp_path):
    """A watcher follows its child until the session ends; end it after a test."""
    yield
    (tmp_path / "tmux.alive").unlink(missing_ok=True)


def _append(env, *rows):
    path = pathlib.Path(env["CLAUDE_CONFIG_DIR"]) / "projects" / "workdir" / "child.jsonl"
    with path.open("a", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row) + "\n")


def _wait_for(predicate, seconds=20.0):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.2)
    return False


def _incidents(tmp_path) -> str:
    log = tmp_path / "incidents.log"
    return log.read_text(encoding="utf-8") if log.exists() else ""


def test_a_child_that_declines_is_reported_to_its_parent_by_the_launcher(tmp_path, mail):
    _spawn_watched(tmp_path, mail, transcript_rows=[
        _assistant(THINKING, stop="end_turn", message_id="m1"),
                _assistant(QUESTION, stop="end_turn", message_id="m1")])
    assert _wait_for(lambda: _Mail.calls), _incidents(tmp_path)
    arguments = _Mail.calls[0]["params"]["arguments"]
    assert _Mail.calls[0]["params"]["name"] == "send_message"
    assert arguments["sender_name"] == "Watched" and arguments["to"] == ["ParentAgent"]
    assert arguments["sender_token"] == "child-owner-token"
    assert arguments["subject"] == "[launcher] Watched がタスクを始めていません"
    # Never presented as the child's own words.
    assert arguments["body_md"].startswith(
        "この Mail は Watched 本人ではなく、ORRERY の launcher（spawn_child.sh）が自動で送りました。")
    assert "> Before I run anything: did you set this up?" in arguments["body_md"]
    assert _wait_for(lambda: "Watched: declined; told ParentAgent by Mail" in _incidents(tmp_path))


@pytest.mark.parametrize(("error", "words", "used_a_tool", "says"), [
    ("server_error", "API Error: 503 Service temporarily unavailable.", False, "少し待ってから"),
    ("authentication_failed", "Please run /login · API Error: 401 invalid api key", False, "`/login`"),
    ("rate_limit", "API Error: Request rejected (429)", False, "別のモデル"),
    ("server_error", "API Error: 503 Service temporarily unavailable.", True, "少し待ってから"),
    (None, "API Error: 503 Service temporarily unavailable.", False, "見分けられませんでした"),
])
def test_an_api_error_is_not_told_as_a_refusal(tmp_path, mail, error, words, used_a_tool, says):
    """Claude Code 2.1.358 writes its own API failure as an assistant row that ends the turn."""
    failed = _assistant({"type": "text", "text": words}, stop="stop_sequence")
    if error:
        failed.update(isApiErrorMessage=True, error=error)
    _spawn_watched(tmp_path, mail, transcript_rows=[
        *([_assistant(TOOL, stop="tool_use"), RESULT] if used_a_tool else []), failed])
    assert _wait_for(lambda: _Mail.calls), _incidents(tmp_path)
    arguments = _Mail.calls[0]["params"]["arguments"]
    assert ("API のエラーで止まりました" in arguments["subject"]) is bool(error)
    assert says in arguments["body_md"] and "> " + words in arguments["body_md"]
    assert "タスクを断ったか、" not in arguments["body_md"] and "忘れた" not in arguments["body_md"]
    assert len(_Mail.calls) == 1


def test_a_child_that_works_and_reports_is_left_alone(tmp_path, mail):
    env = _spawn_watched(tmp_path, mail, transcript_rows=[
        _assistant(THINKING, stop="tool_use"), _assistant(TOOL, stop="tool_use"), RESULT])
    time.sleep(2)
    _append(env, _assistant(REPORT, stop="tool_use"), REPORT_OK, _assistant(DONE, stop="end_turn"))
    assert _wait_for(lambda: "Watched started its task and reported" in _incidents(tmp_path))
    assert _Mail.calls == []


def test_a_child_that_ends_without_reporting_is_reported_by_the_launcher(tmp_path, mail):
    check = {"type": "tool_use", "name": "mcp__orrery-mail__runtime_status", "input": {}}
    _spawn_watched(tmp_path, mail, transcript_rows=[
        _assistant(check, stop="tool_use"), RESULT, _assistant(QUESTION, stop="end_turn")])
    assert _wait_for(lambda: _Mail.calls), _incidents(tmp_path)
    arguments = _Mail.calls[0]["params"]["arguments"]
    assert arguments["subject"] == "[launcher] Watched が報告せずに最初の turn を終えました"
    assert "> Before I run anything: did you set this up?" in arguments["body_md"]


def test_a_child_still_thinking_at_the_deadline_is_told_apart_and_corrected(tmp_path, mail):
    """Review of #163, P2-3: no "not started" for a long first turn, and a
    correction once the child does start."""
    env = _spawn_watched(tmp_path, mail, wait="2", transcript_rows=[_assistant(THINKING, stop=None)])
    assert _wait_for(lambda: _Mail.calls), _incidents(tmp_path)
    first = _Mail.calls[0]["params"]["arguments"]
    assert first["subject"] == "[launcher] Watched はまだ最初の応答の途中です"
    assert first["importance"] == "normal"
    _append(env, _assistant(TOOL, stop="tool_use"))
    assert _wait_for(lambda: len(_Mail.calls) >= 2), _incidents(tmp_path)
    assert _Mail.calls[1]["params"]["arguments"]["subject"] == (
        "[launcher] Watched がタスクを始めました（先の知らせの訂正）")


def test_no_transcript_at_all_is_reported_as_unverified_not_as_declined(tmp_path, mail):
    _spawn_watched(tmp_path, mail, transcript_rows=None)
    assert _wait_for(lambda: _Mail.calls), _incidents(tmp_path)
    arguments = _Mail.calls[0]["params"]["arguments"]
    assert arguments["subject"] == "[launcher] Watched がタスクを始めたか確かめられません"
    assert "確かめられませんでした" in arguments["body_md"]


def test_the_check_is_off_when_the_suite_says_so(tmp_path, mail):
    env, workdir = _fake_launch_env(tmp_path, codex=False)
    assert env.get("AGENTSTACK_CHILD_START_CHECK") == "0"


def test_the_wait_defaults_to_three_minutes():
    text = SPAWN.read_text(encoding="utf-8")
    assert 'CLAUDE_START_WAIT_SECONDS="${AGENTSTACK_CHILD_START_WAIT_SECONDS:-180}"' in text


def test_the_prompt_names_the_orrery_mail_tool():
    """Haiku 4.5 and Sonnet 5 children reported through Claude Code's SendMessage."""
    text = SPAWN.read_text(encoding="utf-8")
    start = text.index("build_embedded_task_prompt() {")
    builder = text[start:text.index("\n}\n", start)]
    assert "ORRERY Mail の send_message（Claude Code の SendMessage ではない）" in builder


def test_the_launch_says_who_started_the_session_in_the_system_prompt(tmp_path):
    """An identity claimed inside the conversation read as an injection.

    With the task as the first user message alone, Sonnet 5 children outside
    the vault still declined 2 of 3 on 2026-10-01; with the operator's launch
    command also saying, in the system prompt, who started the session and
    what its first message is, 3 of 3 started.
    """
    env, workdir = _fake_launch_env(tmp_path, codex=False)
    handoff = tmp_path / "child-token"
    handoff.write_text("child-owner-token", encoding="utf-8")
    handoff.chmod(0o600)
    handoff.with_name(handoff.name + ".binding.json").write_text(json.dumps(
        {"agent_id": 73, "agent_name": "Told", "project_key": "/shared/project",
         "program": "claude-code"}), encoding="utf-8")
    handoff.with_name(handoff.name + ".binding.json").chmod(0o600)
    result = subprocess.run(
        ["/bin/bash", str(SPAWN), "--pre-registered", "Told",
         "--child-token-file", str(handoff), "mail task", str(workdir)],
        cwd=ROOT, env=env, text=True, capture_output=True, timeout=60, check=False,
    )
    assert result.returncode == 0, result.stderr
    log = pathlib.Path(env["FAKE_TMUX_LOG"]).read_text(encoding="utf-8")
    launch = next(chunk for chunk in log.split("CALL")[1:] if chunk.startswith("\034new-session"))
    args = launch.split("\035", 1)[0].split("\034")
    system = next(arg for arg in args if arg.startswith("CLAUDE_CHILD_SYSTEM_PROMPT="))
    assert "the ORRERY child agent Told" in system and "parent agent ParentAgent" in system
    assert "mcp__orrery-mail__send_message" in system
    # Re-check of #163, P2-R3: this fixture has no per-child proxy, so the
    # prompt must not claim a bound connection or a runtime_status that is not there.
    assert "already bound" not in system and "runtime_status" not in system
    assert "reaches ORRERY Mail directly" in system
    # Facts only (review of #163, P2-1): the launcher does not know that a
    # person asked for this task, so it must not say so.
    assert "at the request" not in system and "person who runs both" not in system
    assert "using your usual judgment" in system
    assert "include_bodies set to true" in system
    assert 'call fetch_inbox with {"include_bodies": true}' in log
    assert '--append-system-prompt "$CLAUDE_CHILD_SYSTEM_PROMPT"' in args[-1]


def test_a_prompt_too_long_for_one_argument_goes_through_a_private_file(tmp_path):
    """Linux allows 128 KiB per argument; beyond it `claude` cannot start."""
    env, workdir = _fake_launch_env(tmp_path, codex=False)
    env["AGENTSTACK_CLAUDE_ARGV_PROMPT_MAX_BYTES"] = "200"
    handoff = tmp_path / "child-token"
    handoff.write_text("child-owner-token", encoding="utf-8")
    handoff.chmod(0o600)
    handoff.with_name(handoff.name + ".binding.json").write_text(json.dumps(
        {"agent_id": 73, "agent_name": "Long", "project_key": "/shared/project",
         "program": "claude-code"}), encoding="utf-8")
    handoff.with_name(handoff.name + ".binding.json").chmod(0o600)
    task = tmp_path / "task.md"
    task.write_text("Long task. " * 100, encoding="utf-8")
    result = subprocess.run(
        ["/bin/bash", str(SPAWN), "--pre-registered", "Long", "--child-token-file", str(handoff),
         "--embed-task", "--task-file", str(task), str(workdir)],
        cwd=ROOT, env=env, text=True, capture_output=True, timeout=60, check=False,
    )
    assert result.returncode == 0, result.stderr
    log = pathlib.Path(env["FAKE_TMUX_LOG"]).read_text(encoding="utf-8")
    passed = log.split("ARGV_TASK\034600\034", 1)[1].split("CALL", 1)[0]
    # The argument starts as the prompt does (so it is recognised) and points
    # at the file that holds the whole prompt.
    assert passed.startswith("あなたは Long: this launch prompt is too long")
    task_file = pathlib.Path(passed.split("in the file ", 1)[1].split(". Read", 1)[0])
    assert task_file.stat().st_mode & 0o777 == 0o600
    assert "Long task. Long task." in task_file.read_text(encoding="utf-8")


def test_the_system_prompt_says_bound_only_with_a_proxy():
    text = SPAWN.read_text(encoding="utf-8")
    start = text.index("claude_child_system_prompt() {")
    builder = text[start:text.index("\n}\n", start) + 3]

    def render(config: str, embed: str = "true") -> str:
        return subprocess.run(["/bin/bash", "-c", builder + 'claude_child_system_prompt Kid Dad "$1" "$2"', "_", config, embed],
                              text=True, capture_output=True, check=True).stdout

    with_proxy, without = render("/tmp/kid-mcp.json"), render("")
    assert "already bound to the name Kid" in with_proxy and "runtime_status" in with_proxy
    assert "already bound" not in without and "runtime_status" not in without
    assert "The first user message contains the task" in with_proxy
    by_mail = render("/tmp/kid-mcp.json", "false")
    assert "The first user message tells you how to fetch the task" in by_mail
    assert "include_bodies set to true" in by_mail


def test_the_watch_counts_from_the_launch_not_from_its_own_start(tmp_path, mail):
    """Re-check of #163, R2 follow-up: the watcher starts after tmux, the ready
    wait and registration; a child that answered before then must still count."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "tmux").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")  # session alive
    (bindir / "tmux").chmod(0o755)
    claude_home = tmp_path / "claude-home"
    launched = time.time() - 30
    written = datetime.fromtimestamp(launched + 2, timezone.utc).isoformat().replace("+00:00", "Z")
    _transcript(claude_home / "projects" / "w" / "child.jsonl",
                _assistant(QUESTION, stop="end_turn", message_id="m1"), written=written)
    token = tmp_path / "token"
    token.write_text("child-owner-token", encoding="utf-8")
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", CLAUDE_CONFIG_DIR=str(claude_home),
               CHILD_START_TOKEN_FILE=str(token), CHILD_START_MCP_URL=mail,
               CHILD_START_PROJECT_KEY="/shared/project", CHILD_START_WAIT_SECONDS="60",
               CHILD_START_POLL_SECONDS="1", AGENTSTACK_SPAWN_INCIDENT_LOG=str(tmp_path / "incidents.log"))
    subprocess.run([sys.executable, str(HELPER), "watch", "Watched", "ParentAgent", HEAD, str(launched)],
                   env=env, timeout=30, check=True)
    assert [c["params"]["arguments"]["subject"] for c in _Mail.calls] == [
        "[launcher] Watched がタスクを始めていません"]


def test_the_launcher_takes_the_launch_time_before_starting_the_child():
    lines = SPAWN.read_text(encoding="utf-8").splitlines()
    taken = [i for i, line in enumerate(lines) if line.strip().startswith('CLAUDE_LAUNCH_EPOCH="$(date')]
    # Both cold starts and the warm paste: the next line starts the child.
    following = sorted(lines[i + 1].strip().split(" ")[0:2][0] + " " + lines[i + 1].strip().split(" ")[1]
                       for i in taken)
    assert following == ["send_prompt_to_pane \"$CHILD_NAME\"", "tmux new-session", "tmux new-session"]
    for i in taken:
        if lines[i + 1].strip().startswith("tmux new-session"):
            assert "CLAUDE_CHILD_MODEL" in "\n".join(lines[i + 1:i + 6])


def test_a_chrome_choice_delays_the_first_task_warning_until_after_the_answer(monkeypatch):
    watch = runpy.run_path(str(HELPER))["watch"]
    code = watch.__globals__
    clock = [100]
    screens = iter([True, None, True, False])
    sent = []
    monkeypatch.setenv("CHILD_START_WAITING_FOR_CHROME", "true")
    monkeypatch.setenv("CHILD_START_WAIT_SECONDS", "10")
    monkeypatch.setenv("CHILD_START_POLL_SECONDS", "5")
    monkeypatch.setitem(code, "time", SimpleNamespace(
        time=lambda: clock[0], sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds)))
    monkeypatch.setitem(code, "find_transcript", lambda *args: None)
    monkeypatch.setitem(code, "_chrome_question_open", lambda child: next(screens))
    monkeypatch.setitem(code, "_exit_mark", lambda child: "" if clock[0] < 130 else None)
    monkeypatch.setitem(code, "send_notice", lambda kind, *args: sent.append((clock[0], kind)))
    monkeypatch.setitem(code, "_note", lambda message: None)

    assert watch("Watched", "ParentAgent", HEAD, launched=25) == 0
    assert sent == [(125, "unverified")]


def test_an_open_question_defers_the_start_warning_until_it_is_answered(monkeypatch, tmp_path):
    """The pane shows a question before its transcript row is flushed."""
    watch = runpy.run_path(str(HELPER))["watch"]
    code = watch.__globals__
    clock = [100]
    path = tmp_path / "p" / "a.jsonl"
    _transcript(path)
    calls = [0]

    def question_open(child):
        calls[0] += 1
        if calls[0] == 4:
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(_assistant(ASK, stop="tool_use")) + "\n")
        return calls[0] < 4

    sent = []
    monkeypatch.setenv("CHILD_START_WAIT_SECONDS", "10")
    monkeypatch.setenv("CHILD_START_POLL_SECONDS", "5")
    monkeypatch.setitem(code, "time", SimpleNamespace(
        time=lambda: clock[0], sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds)))
    monkeypatch.setitem(code, "find_transcript", lambda *args: path)
    monkeypatch.setitem(code, "_input_question_open", question_open)
    monkeypatch.setitem(code, "_exit_mark", lambda child: "" if clock[0] < 160 else None)
    monkeypatch.setitem(code, "send_notice", lambda kind, *args: sent.append((clock[0], kind)))
    monkeypatch.setitem(code, "_note", lambda message: None)

    assert watch("Watched", "ParentAgent", HEAD, launched=25) == 0
    assert sent == []
    assert calls[0] == 4


def test_a_silent_child_without_a_question_still_times_out(monkeypatch, tmp_path):
    """Suppressing the warning for a question must not hide a silent start."""
    watch = runpy.run_path(str(HELPER))["watch"]
    code = watch.__globals__
    clock = [100]
    path = tmp_path / "p" / "a.jsonl"
    _transcript(path)

    sent = []
    monkeypatch.setenv("CHILD_START_WAIT_SECONDS", "10")
    monkeypatch.setenv("CHILD_START_POLL_SECONDS", "5")
    monkeypatch.setitem(code, "time", SimpleNamespace(
        time=lambda: clock[0], sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds)))
    monkeypatch.setitem(code, "find_transcript", lambda *args: path)
    monkeypatch.setitem(code, "_input_question_open", lambda child: False)
    monkeypatch.setitem(code, "_exit_mark", lambda child: "" if clock[0] < 200 else None)
    monkeypatch.setitem(code, "send_notice", lambda kind, *args: sent.append((clock[0], kind)))
    monkeypatch.setitem(code, "_note", lambda message: None)

    assert watch("Watched", "ParentAgent", HEAD, launched=25) == 0
    assert sent == [(100, "timeout")]


def test_an_open_question_also_defers_a_thinking_notice(monkeypatch, tmp_path):
    """A flushed thinking row must not outrun the question row behind it."""
    watch = runpy.run_path(str(HELPER))["watch"]
    code = watch.__globals__
    clock = [100]
    path = tmp_path / "p" / "a.jsonl"
    _transcript(path, _assistant(THINKING, stop=None))
    calls = [0]

    def question_open(child):
        calls[0] += 1
        if calls[0] == 4:
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(_assistant(ASK, stop="tool_use")) + "\n")
        return calls[0] < 4

    sent = []
    monkeypatch.setenv("CHILD_START_WAIT_SECONDS", "10")
    monkeypatch.setenv("CHILD_START_POLL_SECONDS", "5")
    monkeypatch.setitem(code, "time", SimpleNamespace(
        time=lambda: clock[0], sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds)))
    monkeypatch.setitem(code, "find_transcript", lambda *args: path)
    monkeypatch.setitem(code, "_input_question_open", question_open)
    monkeypatch.setitem(code, "_exit_mark", lambda child: "" if clock[0] < 160 else None)
    monkeypatch.setitem(code, "send_notice", lambda kind, *args: sent.append((clock[0], kind)))
    monkeypatch.setitem(code, "_note", lambda message: None)

    assert watch("Watched", "ParentAgent", HEAD, launched=25) == 0
    assert sent == []
    assert calls[0] == 4


def test_a_thinking_child_without_a_question_still_gets_the_thinking_notice(monkeypatch, tmp_path):
    watch = runpy.run_path(str(HELPER))["watch"]
    code = watch.__globals__
    clock = [100]
    path = tmp_path / "p" / "a.jsonl"
    _transcript(path, _assistant(THINKING, stop=None))

    sent = []
    monkeypatch.setenv("CHILD_START_WAIT_SECONDS", "10")
    monkeypatch.setenv("CHILD_START_POLL_SECONDS", "5")
    monkeypatch.setitem(code, "time", SimpleNamespace(
        time=lambda: clock[0], sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds)))
    monkeypatch.setitem(code, "find_transcript", lambda *args: path)
    monkeypatch.setitem(code, "_input_question_open", lambda child: False)
    monkeypatch.setitem(code, "_exit_mark", lambda child: "" if clock[0] < 200 else None)
    monkeypatch.setitem(code, "send_notice", lambda kind, *args: sent.append((clock[0], kind)))
    monkeypatch.setitem(code, "_note", lambda message: None)

    assert watch("Watched", "ParentAgent", HEAD, launched=25) == 0
    assert sent == [(100, "thinking")]


def test_the_input_question_helper_reads_the_current_pane(monkeypatch):
    helper = runpy.run_path(str(HELPER))["_input_question_open"]
    code = helper.__globals__
    question = "\n".join([
        "Which database should I use?",
        "❯ 1. SQLite",
        "  2. Postgres",
        "Enter to select · ↑/↓ to navigate · Esc to cancel",
    ])
    monkeypatch.setitem(code, "subprocess", SimpleNamespace(
        run=lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout=question)))
    assert helper("Watched") is True
    monkeypatch.setitem(code, "subprocess", SimpleNamespace(
        run=lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout="❯ \n")))
    assert helper("Watched") is False
    monkeypatch.setitem(code, "subprocess", SimpleNamespace(
        run=lambda *args, **kwargs: SimpleNamespace(returncode=1, stdout=question)))
    assert helper("Watched") is None


INTERRUPTED = {"type": "user", "message": {"role": "user", "content": [
    {"type": "text", "text": "[Request interrupted by user]"}]}}
UNREPORTED = (_assistant({"type": "text", "text": "Checked."}, stop="end_turn"),)
SENT = _assistant(REPORT, stop="tool_use")
UNDELIVERED = (SENT, _result("report1", error=True), *UNREPORTED)
REPLIED = _assistant(_reply(), stop="tool_use")


@pytest.mark.parametrize(("rows", "mark", "closes", "kind", "at"), [
    (UNREPORTED, (10, 40), 26, "closed", 26),                  # Exit waited for the turn, then closed it.
    (UNREPORTED, (10, 40), 100, "ended_without_report", 40),   # That Exit was given up.
    ((INTERRUPTED,), (10, 50), 24, "closed", 24),              # Exit pressed again.
    ((INTERRUPTED,), None, 26, "closed", 26),                  # Exit declined an approval that nobody had booked.
    ((INTERRUPTED,), None, 100, "ended_without_report", 30),   # Escape in the terminal, and the child stays.
    ((), (10, 50), 24, "closed", 24),                          # It closed before the turn's end was written.
    (UNREPORTED, (30, 60), 45, "ended_without_report", 20),    # It had stopped before anyone pressed Exit.
    (UNREPORTED, None, 22, "ended_without_report", 20),        # It ended by itself.
    (UNDELIVERED, (10, 40), 26, "report_failed", 20),          # Exit does not hide a report that failed.
    ((SENT,), (10, 50), 24, "closed_undelivered", 24),         # Closed while the report was on its way.
    ((SENT, REPORT_OK), (10, 50), 24, None, None),             # Closed after the report arrived.
    ((REPLIED, _reply_result("ParentAgent")), (10, 50), 24, None, None),         # The same for a reply,
    ((REPLIED, _reply_result("ParentAgent"), *UNREPORTED), None, 100, None, None),  # also when it stays open.
    ((REPLIED, _reply_result("SomeoneElse")), (10, 50), 24, "closed", 24),       # A reply to someone else is no report.
    ((REPLIED,), (10, 50), 24, "closed_undelivered", 24),      # Closed while the reply was on its way.
])
def test_a_child_closed_by_exit_is_told_as_closed(monkeypatch, tmp_path, rows, mark, closes, kind, at):
    watch = runpy.run_path(str(HELPER))["watch"]
    code = watch.__globals__
    clock, notices, calls = [0.0], [], []
    path = tmp_path / "p/s.jsonl"
    _transcript(path, _assistant({"type": "tool_use", "id": "t1", "name": "Read", "input": {}}, stop="tool_use"))

    def sleep(seconds):
        before = clock[0]
        clock[0] += seconds
        if before < 20 <= clock[0]:
            with path.open("a") as handle:
                handle.writelines(json.dumps(row) + "\n" for row in rows)

    def tmux(command, **_kwargs):
        calls.append(clock[0])
        if clock[0] >= closes:
            return subprocess.CompletedProcess(command, 1, "", "can't find session: Alpha")
        held = mark and mark[0] <= clock[0] < mark[1]
        return subprocess.CompletedProcess(command, 0, f"{'a' * 32}|1800000000\n" if held else "\n", "")

    monkeypatch.setitem(code, "time", SimpleNamespace(
        time=lambda: 1_700_000_000 + clock[0], sleep=sleep, strftime=time.strftime))
    monkeypatch.setitem(code, "subprocess", SimpleNamespace(run=tmux, SubprocessError=subprocess.SubprocessError))
    monkeypatch.setitem(code, "find_transcript", lambda *_a: path)
    monkeypatch.setitem(code, "send_notice", lambda told, *_a, **_k: notices.append((told, clock[0])) or "")
    monkeypatch.setitem(code, "_note", lambda _message: None)
    watch("Alpha", "ParentAgent", HEAD, 1_700_000_000)
    assert [told for told, _when in notices] == ([kind] if kind else [])
    assert not kind or at <= notices[0][1] <= at + 8
    assert len(calls) == len(set(calls))  # One tmux call for each look.


@pytest.mark.parametrize(("kind", "importance", "subject"), [
    ("closed", "normal", "[launcher] Alpha は報告を送らずに閉じました"),
    ("closed_undelivered", "high", "[launcher] Alpha の報告が ParentAgent に届いていません"),
])
def test_a_closed_notice_fits_a_child_that_is_gone_or_reopened(tmp_path, mail, monkeypatch, kind, importance, subject):
    code = runpy.run_path(str(HELPER))
    token = tmp_path / "token"
    token.write_text("child-owner-token")
    monkeypatch.setenv("CHILD_START_TOKEN_FILE", str(token))
    monkeypatch.setenv("CHILD_START_MCP_URL", mail)
    _Mail.calls.clear()
    watch = code["watch"]
    marks = iter(["closing", None])

    def exit_mark(child):
        token.unlink(missing_ok=True)
        return next(marks)

    monkeypatch.setitem(watch.__globals__, "_exit_mark", exit_mark)
    monkeypatch.setitem(watch.__globals__, "find_transcript", lambda *_: None)
    monkeypatch.setenv("CHILD_START_POLL_SECONDS", "0")
    turn = code["FirstTurn"](HEAD, "ParentAgent")
    monkeypatch.setattr(turn, "text", lambda: "Half way.")
    if kind == "closed_undelivered":
        turn.report_ids.add("unconfirmed")
    monkeypatch.setitem(watch.__globals__, "FirstTurn", lambda *_: turn)
    assert watch("Alpha", "ParentAgent", HEAD) == 0
    arguments = _Mail.calls[0]["params"]["arguments"]
    assert arguments["sender_token"] == "child-owner-token"
    assert (arguments["importance"], arguments["subject"]) == (importance, subject)
    assert "開き直している事もあります。画面を見てから" in arguments["body_md"]
    assert "入力を待っています" not in arguments["body_md"] and "tmux session" not in arguments["body_md"]
    assert "> Half way." in arguments["body_md"]
