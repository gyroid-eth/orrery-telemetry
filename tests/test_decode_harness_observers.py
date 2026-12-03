from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import datetime, timezone
import fcntl
from hashlib import sha256
import io
import json
from pathlib import Path
import runpy
import subprocess
import sys
from threading import Event
import time
from types import SimpleNamespace

import pytest

from dashboard import agy_history, decode_sidecar, mobile_projection, server
from integrations.hermes import thin_guard


ROOT = Path(__file__).resolve().parents[1]
LAUNCH = "1" * 32
SECOND_LAUNCH = "2" * 32
SID = "12345678-1234-1234-1234-123456789abc"
OTHER = "12345678-1234-1234-1234-123456789def"
NAME = "FixtureAgent"


def rate(path, session=SID, launch=LAUNCH):
    return decode_sidecar.read_decode_sidecar(path, session_id=session, launch_id=launch,
                                              allowed_sources={"request"})


@pytest.fixture
def hermes(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTSTACK_DECODE_LAUNCH_ID", LAUNCH)
    path = tmp_path.resolve()
    receipt = path / "native-session.json"
    monkeypatch.setenv("AGENTSTACK_NATIVE_SESSION_FILE", str(receipt))
    monkeypatch.delenv("AGENTSTACK_RUNTIME_MODE", raising=False)
    monkeypatch.delenv("AGENTSTACK_FRESH_CLIENT_CONTEXT", raising=False)
    monkeypatch.setattr(thin_guard, "_decode_scope", None)
    monkeypatch.setattr(thin_guard, "_decode_requests", {})
    monkeypatch.setattr(thin_guard, "_decode_expired_start", 0)
    context = SimpleNamespace(delegated=False)
    monkeypatch.setitem(sys.modules, "agent.delegation_context", SimpleNamespace(
        is_delegated_child_context=lambda: context.delegated))
    hooks = {}
    thin_guard.register(SimpleNamespace(register_hook=hooks.__setitem__))
    hooks["on_session_start"](SID)
    assert receipt.exists()
    return path, context, hooks


def hermes_call(hooks, request, start, *, tokens=40, seconds=2, finish="stop", sid=SID):
    # Non-streamed requests also carry usage and elapsed time.
    event = dict(session_id=sid, api_request_id=request, started_at=start)
    hooks["pre_api_request"](**event)
    hooks["post_api_request"](**event, ended_at=start + seconds, api_duration=seconds,
                             usage={"output_tokens": tokens, "reasoning_tokens": 20},
                             finish_reason=finish, first_chunk_at=None, assistant_message="private response")


def test_hermes_records_normal_call_and_tool_loop(hermes):
    path, _, hooks = hermes
    now = time.time()
    hermes_call(hooks, "turn:api:1", now - 8, tokens=80, finish="tool_calls")
    assert rate(path)["tps"] == 40
    hermes_call(hooks, "turn:api:2", now - 3)
    assert rate(path)["tps"] == 20
    assert rate(path)["avg_tps"] == 30
    assert rate(path)["active"] is False and rate(path)["estimated"] is False
    assert "private response" not in (path / "decode.json").read_text()
    assert "reasoning" not in (path / "decode.json").read_text()
    hermes_call(hooks, "turn:api:1", now - 2, seconds=1, tokens=99)
    assert rate(path)["tps"] == 20


@pytest.mark.parametrize("invalid", [
    "retry", "request_error", "retry_count", "missing_pre", "missing_usage", "zero", "negative",
    "nonfinite", "partial", "truncated", "parent_session", "delegated_context", "different_start",
])
def test_hermes_omits_invalid_attempts(hermes, invalid):
    path, context, hooks = hermes
    start = time.time() - 10
    event = dict(session_id=OTHER if invalid == "parent_session" else SID,
                 api_request_id="turn:api:1", started_at=start)
    context.delegated = invalid == "delegated_context"
    if invalid != "missing_pre":
        hooks["pre_api_request"](**event, retry_count=1 if invalid == "retry_count" else 0)
    if invalid == "retry":
        hooks["pre_api_request"](**event)
    if invalid == "request_error":
        hooks["api_request_error"](**event)
    duration = {"zero": 0, "negative": -1, "nonfinite": float("inf")}.get(invalid, 2)
    if invalid == "different_start":
        event["started_at"] -= 1
    hooks["post_api_request"](
        **event, ended_at=start + duration, api_duration=duration,
        usage=None if invalid == "missing_usage" else {"output_tokens": 50},
        partial=invalid == "partial", finish_reason="length" if invalid == "truncated" else "stop")
    assert rate(path) is None


def test_hermes_resume_replaces_only_from_the_current_generation(hermes, monkeypatch):
    path, context, hooks = hermes
    now = time.time()
    hermes_call(hooks, "old", now - 8)
    old_hooks = runpy.run_path(str(thin_guard.__file__))
    old_hooks["_bind_decode"](path / "native-session.json", SID, LAUNCH)
    old_hooks["decode_before"](session_id=SID, api_request_id="late", started_at=now - 4)
    monkeypatch.setenv("AGENTSTACK_DECODE_LAUNCH_ID", SECOND_LAUNCH)
    context.delegated = True
    hooks["on_session_start"](OTHER)
    assert rate(path) and rate(path, launch=SECOND_LAUNCH) is None
    context.delegated = False
    hooks["on_session_start"](SID)
    old_hooks["decode_after"](session_id=SID, api_request_id="late", started_at=now - 4,
                              ended_at=now - 1, api_duration=3, usage={"output_tokens": 999},
                              finish_reason="stop")
    assert rate(path)["tps"] == 20
    assert rate(path, launch=SECOND_LAUNCH) is None
    hermes_call(hooks, "resumed", now - 3, tokens=80)
    assert rate(path) is None
    assert rate(path, launch=SECOND_LAUNCH)["avg_tps"] == 40


def test_hermes_receipt_rotation_waits_for_in_flight_publication(hermes, monkeypatch):
    path, _, hooks = hermes
    monkeypatch.setattr(thin_guard, "_decode_api", lambda: vars(decode_sidecar))
    at_write, receipt_waiting, release = Event(), Event(), Event()
    writes = []
    write = decode_sidecar.write_private_json
    flock = fcntl.flock

    def paused_write(directory, name, value):
        if name == decode_sidecar.FILENAME:
            at_write.set()
            if not release.wait(3):
                raise TimeoutError("fixture publication barrier")
        write(directory, name, value)
        writes.append(name)

    def observe_lock(fd, operation):
        if operation == fcntl.LOCK_EX:
            with pytest.raises(BlockingIOError):
                flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            receipt_waiting.set()
        return flock(fd, operation)

    monkeypatch.setattr(decode_sidecar, "write_private_json", paused_write)
    monkeypatch.setattr(fcntl, "flock", observe_lock)
    with ThreadPoolExecutor(max_workers=2) as workers:
        old = workers.submit(hermes_call, hooks, "old", time.time() - 4)
        try:
            assert at_write.wait(2)
            monkeypatch.setenv("AGENTSTACK_DECODE_LAUNCH_ID", SECOND_LAUNCH)
            restart = workers.submit(hooks["on_session_start"], SID)
            assert receipt_waiting.wait(2)
            assert json.loads((path / "native-session.json").read_text())["decode_launch_id"] == LAUNCH
        finally:
            release.set()
        old.result(timeout=2)
        restart.result(timeout=2)
    assert writes == ["decode.json", "native-session.json"]
    assert json.loads((path / "native-session.json").read_text())["decode_launch_id"] == SECOND_LAUNCH
    assert rate(path, launch=SECOND_LAUNCH) is None


def headless_step(index, *, step_type="agent_response", state="DONE", session=SID, tokens=40, **extra):
    return {"event": "step_update", "step_update": dict(
        conversation_id=session, step_index=index, step_type=step_type, state=state,
        duration_seconds=2, usage={"output_tokens": tokens, "thinking_tokens": 15},
        text_delta="private response", **extra)}


def headless_result(status="SUCCESS", **extra):
    return {"event": "result", "result": dict(conversation_id=SID, status=status, response="private response",
                                              duration_seconds=30, usage={"output_tokens": 999}, **extra)}


def test_headless_valid_steps_are_deduplicated_and_turn_totals_ignored(tmp_path):
    stream = runpy.run_path(str(ROOT / "bin/agentstack-gemini-stream"))
    log = tmp_path.resolve() / "result.jsonl"
    events = [
        {"event": "init", "conversation_id": SID},
        headless_step(1, state="ACTIVE", tokens=900),
        headless_step(1),
        headless_step(1, tokens=900),
        headless_step(2, step_type="tool", tokens=900),
        headless_step(3, step_type="checkpoint", tokens=900),
        headless_step(4, step_type="subagent", tokens=900),
        headless_step(5, session=OTHER, tokens=900),
        headless_step(6, error={"message": "private failure"}, tokens=900),
        headless_step(7, state="ERROR", tokens=900),
        headless_step(8, subagent_info={"conversation_id": OTHER}, tokens=900),
        headless_step(9, tokens=80),
        headless_result(),
    ]
    observed = []
    lines = io.StringIO("".join(json.dumps(event) + "\n" for event in events))
    assert stream["consume"](log, lines, observed.append, decode_launch_id=LAUNCH) == 0
    assert observed == events
    path = stream["decode_directory"](log, LAUNCH)
    assert rate(path)["avg_tps"] == 30
    assert rate(path)["tps"] == 40
    assert rate(path)["estimated"] is False
    assert rate(path, launch=SECOND_LAUNCH) is None
    assert "private response" not in (path / "decode.json").read_text()


@pytest.mark.parametrize("end", [
    None, headless_result("ERROR"), headless_result(finished_reason="interrupted"),
    headless_result(finished_reason="print_timeout"),
])
def test_headless_partial_turn_does_not_publish(tmp_path, end):
    stream = runpy.run_path(str(ROOT / "bin/agentstack-gemini-stream"))
    log = tmp_path.resolve() / "result.jsonl"
    events = [{"event": "init", "conversation_id": SID}, headless_step(1)]
    if end:
        events.append(end)
    stream["consume"](log, io.StringIO("".join(json.dumps(event) + "\n" for event in events)),
                      decode_launch_id=LAUNCH)
    assert rate(stream["decode_directory"](log, LAUNCH)) is None


@pytest.mark.parametrize("legacy", [False, True], ids=["decode-renderer", "legacy-renderer"])
def test_global_headless_runner_accepts_both_renderer_signatures(tmp_path, monkeypatch, legacy):
    delivery = runpy.run_path(str(ROOT / "bin/lib/runtime_delivery.py"))["RuntimeDelivery"]
    client_root = tmp_path.resolve()
    wrapper_root = ROOT
    if legacy:
        wrapper_root = client_root / "legacy"
        renderer = wrapper_root / "bin/agentstack-gemini-stream"
        renderer.parent.mkdir(parents=True)
        renderer.write_text(
            "import json\n"
            "def consume(log_path, input_stream, on_event=None):\n"
            "    with log_path.open('w') as log:\n"
            "        for line in input_stream:\n"
            "            log.write(line)\n"
            "            if on_event is not None:\n"
            "                on_event(json.loads(line))\n"
            "    return 0\n")
    log = client_root / "provider-home/gemini/result.jsonl"
    log.parent.mkdir(parents=True)
    starts, ended = [], []
    provider = SimpleNamespace(
        pid=123, stdin=io.StringIO(), wait=lambda **_: 0, poll=lambda: 0,
        stdout=io.StringIO("".join(json.dumps(event) + "\n" for event in [
            {"event": "init", "conversation_id": SID}, headless_step(1), headless_result(),
        ])))
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: provider)
    task = b"fixture task"
    row = dict(cwd=str(client_root), launch_id=LAUNCH, receipt_nonce="fixture-nonce",
               task_sha256=sha256(task).hexdigest(), execution={})
    client = SimpleNamespace(
        runtime_dir=client_root, config={"wrapper_root": str(wrapper_root)}, outputs={"task": client_root / "task"},
        operation_mutex=nullcontext, end_session=ended.append)
    instance = SimpleNamespace(
        client=client, launch_path=client_root / "launch", launch=lambda: row,
        launch_task=lambda _: task.decode(), session_start=lambda payload, **kw: starts.append((payload, kw)),
        save=lambda *args: None, api={"read_private": lambda _: task, "atomic_bytes": Path.write_bytes})
    assert delivery.run_gemini(instance, ["fixture-provider"], {}, row) == 0
    assert starts[0][1]["trusted_receipt"] == (LAUNCH, "fixture-nonce")
    assert ended == [{"session_id": SID}]
    assert "private response" in log.read_text()
    result = rate(log.with_name(f"result-{LAUNCH}.decode"))
    if legacy:
        assert result is None
    else:
        assert result["tps"] == 20


@pytest.fixture
def tui(tmp_path):
    root = tmp_path.resolve()
    home = root / "home"
    runtime = root / "runtime"
    workspace = root / "workspace"
    workspace.mkdir()
    identity = f"{NAME}|$8|1000|123"
    nonce = agy_history.prepare(runtime, home, NAME, 5, "fixture-project", workspace, identity)
    transcript = home / ".gemini/antigravity-cli/brain" / SID / ".system_generated/logs/transcript.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text('{"type":"USER_INPUT","text":"private conversation"}\n')
    common = dict(conversationId=SID, workspacePaths=[str(workspace)], transcriptPath=str(transcript),
                  lastUserInput="private conversation")
    assert agy_history.record(runtime, NAME, nonce, common)
    return SimpleNamespace(home=home, runtime=runtime, workspace=workspace, nonce=nonce,
                           transcript=transcript, common=common, identity=identity,
                           at=int(time.time()) - 20)


def hook(tui, event, tick, at, *, invocation=0, steps=1, **metadata):
    payload = dict(tui.common, hookEventName=event, invocationNum=invocation, initialNumSteps=steps)
    agy_history.observe_decode(tui.runtime, NAME, tui.nonce, tui.identity, payload | metadata,
                               event, tick=tick, at=at)


def append(tui, *rows):
    with tui.transcript.open("a") as handle:
        for row in rows:
            handle.write(json.dumps(row) + "\n")


def planner(at, tokens=40, **extra):
    return dict(type="PLANNER_RESPONSE", status="DONE", output_tokens=tokens,
                created_at=datetime.fromtimestamp(at, timezone.utc).isoformat(), **extra)


def tui_rate(tui):
    return rate(agy_history.decode_directory(tui.runtime, NAME, tui.nonce), launch=tui.nonce)


def test_tui_tool_steps_and_final_response_are_recorded_separately(tui):
    a = tui.at
    hook(tui, "PreInvocation", 1, a, invocation=0, steps=1)
    path = agy_history.decode_directory(tui.runtime, NAME, tui.nonce)
    assert "private" not in (path / agy_history.DECODE_PENDING).read_text()
    append(tui, planner(a, step_index=1, tool_calls=[{"private": "argument"}]),
           {"type": "GENERIC"}, {"type": "GENERIC"})
    hook(tui, "PostInvocation", 3, a + 2, invocation=0, steps=4)
    assert tui_rate(tui)["tps"] == 20
    hook(tui, "PreInvocation", 6, a + 5, invocation=1, steps=4)
    append(tui, planner(a + 5, tokens=90, step_index=4))
    hook(tui, "PostInvocation", 9, a + 8, invocation=1, steps=5)
    assert tui_rate(tui) == dict(tps=30, avg_tps=26, at=a + 8, source="request",
                                 active=False, estimated=True)
    assert json.loads((path / agy_history.DECODE_PENDING).read_text()) == dict(session=SID, seen=[0, 1])
    hook(tui, "Stop", 10, a + 9)
    assert not (path / agy_history.DECODE_PENDING).exists()


def test_antigravity_decode_flows_from_verified_launch_to_mobile(tui, monkeypatch):
    hook(tui, "PreInvocation", 1, tui.at)
    append(tui, planner(tui.at, step_index=1))
    measured_at = tui.at + 2
    hook(tui, "PostInvocation", 3, measured_at, steps=2)
    program = "antigravity"
    registration = dict(agent_id=5, program=program, project_key="fixture-project")
    live = dict(name=NAME, session_id="$8", created=1000, tmux_pid=123,
                pane_pid=12, activity=1000, attached=False, title="", cmd="agy")
    mail = dict(model="", model_raw="", program=program, last_active=1000)
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tui.runtime))
    monkeypatch.setattr(server, "FRESH_MODE", False)
    monkeypatch.setattr(server, "GLOBAL_MODE", False)
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
    monkeypatch.setattr(server, "_project_key", lambda: "")
    monkeypatch.setattr(server, "_resume_registration", lambda *_: registration)
    monkeypatch.setattr(server, "_display_tmux_state", lambda: {NAME: live})
    monkeypatch.setattr(server, "agentmail_state", lambda **_: ({NAME: mail}, {}))
    monkeypatch.setattr(server, "_process_tree_snapshot", lambda: ({}, {}))
    monkeypatch.setattr(server, "_tmux_row_state", lambda *_: (program, "agent", True, None))
    monkeypatch.setattr(server, "_roster_tmux_observations", lambda *_: ({}, {}))
    monkeypatch.setattr(server, "_roster_runtime", lambda *_: {"act_state": "work"})
    monkeypatch.setattr(server, "_provider_stall_view", lambda *_: None)
    monkeypatch.setattr(server, "_resume_capability_for_row", lambda *_, **__: "not_required")
    for function in ("_codex_app_runtimes", "_deliverables_index", "_annotations",
                     "_name_substitutions", "_persistent_profiles", "_card_screen_launches"):
        monkeypatch.setattr(server, function, lambda *args: {})
    monkeypatch.setattr(server, "_retired_names", lambda *_: set())

    def agents():
        return json.loads(server._AgentsAnswer(None).body("live"))

    monkeypatch.setattr(server.time, "time", lambda: measured_at + 300)
    roster = agents()
    row = roster["agents"][0]
    assert row["history_session_id"] == SID
    assert "_decode_sample" not in row
    assert {key: value for key, value in row.items() if key.startswith("decode_")} == {
        "decode_tps": 20, "decode_avg_tps": 20, "decode_source": "request",
        "decode_at": measured_at, "decode_active": False, "decode_estimated": True,
    }
    projected = mobile_projection.project_agents(roster)[0]
    assert (projected["act_state"], projected["decode_tps"], projected["decode_active"]) == ("work", 20, False)
    assert "decode_at" not in projected and "decode_source" not in projected

    path = agy_history.decode_directory(tui.runtime, NAME, tui.nonce) / "decode.json"
    path.chmod(0o644)
    assert "decode_tps" not in agents()["agents"][0]
    path.chmod(0o600)
    live["tmux_pid"] += 1
    assert "decode_tps" not in agents()["agents"][0]
    live["tmux_pid"] -= 1
    monkeypatch.setattr(server.time, "time", lambda: measured_at + 301)
    projected = mobile_projection.project_agents(agents())[0]
    assert projected["act_state"] == "work"
    assert not any(key.startswith("decode_") for key in projected)


def test_tui_bounded_flush_uses_original_post_time(tui, monkeypatch):
    a = tui.at
    hook(tui, "PreInvocation", 1, a)
    calls = []

    def flush(seconds):
        calls.append(seconds)
        append(tui, planner(a))

    monkeypatch.setattr(agy_history.time, "sleep", flush)
    hook(tui, "PostInvocation", 3, a + 2)
    assert calls and tui_rate(tui)["at"] == a + 2


def test_tui_overlapping_invocations_cannot_claim_each_others_planner(tui):
    a = tui.at
    hook(tui, "PreInvocation", 1, a, invocation=0)
    hook(tui, "PreInvocation", 2, a, invocation=1)
    append(tui, planner(a, tokens=200, step_index=1))
    hook(tui, "PostInvocation", 4, a + 2, invocation=1, steps=2)
    assert tui_rate(tui) is None
    append(tui, planner(a + 2, step_index=2))
    hook(tui, "PostInvocation", 5, a + 3, invocation=0, steps=3)
    assert tui_rate(tui) is None
    hook(tui, "PreInvocation", 6, a + 4, invocation=2, steps=3)
    append(tui, planner(a + 4, step_index=3, invocation_num=2))
    hook(tui, "PostInvocation", 8, a + 6, invocation=2, steps=4)
    assert tui_rate(tui)["tps"] == 20


def test_tui_reused_completed_invocation_quarantines_until_stop(tui):
    a = tui.at
    hook(tui, "PreInvocation", 1, a, invocation=0)
    hook(tui, "PreInvocation", 2, a, invocation=1)
    hook(tui, "PostInvocation", 3, a + 2, invocation=0)
    hook(tui, "PreInvocation", 4, a + 3, invocation=0)
    hook(tui, "PostInvocation", 5, a + 4, invocation=0)  # An old Post is replayed.
    hook(tui, "PostInvocation", 6, a + 5, invocation=1)
    hook(tui, "PreInvocation", 7, a + 6, invocation=2)
    append(tui, planner(a + 6, tokens=200, step_index=1))  # A delayed DONE has no invocation ID.
    hook(tui, "PostInvocation", 9, a + 8, invocation=2, steps=2)
    assert tui_rate(tui) is None

    hook(tui, "Stop", 10, a + 9)
    hook(tui, "PreInvocation", 11, a + 10, invocation=0, steps=2)
    append(tui, planner(a + 10, step_index=2, invocation_num=0))
    hook(tui, "PostInvocation", 13, a + 12, invocation=0, steps=3)
    assert tui_rate(tui)["tps"] == 20


@pytest.mark.parametrize("reason", ["short", "stop", "ambiguous", "missing_flush", "wrong_identity",
                                    "wrong_invocation", "old_row", "earlier_step", "later_step",
                                    "other_planner_invocation", "subagent", "duplicate_pre"])
def test_tui_suppresses_unpaired_or_ambiguous_samples(tui, monkeypatch, reason):
    a = tui.at
    monkeypatch.setattr(agy_history, "DECODE_FLUSH_SECONDS", 0)
    hook(tui, "PreInvocation", 1, a, parentConversationId=OTHER if reason == "subagent" else "")
    if reason == "duplicate_pre":
        hook(tui, "PreInvocation", 2, a)
    if reason == "stop":
        hook(tui, "Stop", 2, a + 1, terminationReason="USER_CANCELED")
    if reason == "wrong_identity":
        tui.identity = f"{NAME}|$8|1001|123"
    row = planner(a - 30 if reason == "old_row" else a,
                  step_index={"earlier_step": 0, "later_step": 2}.get(reason, 1),
                  invocation_num=1 if reason == "other_planner_invocation" else 0)
    if reason != "missing_flush":
        append(tui, row)
    if reason == "ambiguous":
        append(tui, row)
    hook(tui, "PostInvocation", 1.25 if reason == "short" else 4, a + 3,
         invocation=1 if reason == "wrong_invocation" else 0, steps=2)
    assert tui_rate(tui) is None


def test_tui_rotation_of_same_path_is_not_an_invocation(tui):
    a = tui.at
    hook(tui, "PreInvocation", 1, a)
    tui.transcript.rename(tui.transcript.with_suffix(".retained"))
    append(tui, planner(a))
    with pytest.raises(ValueError, match="changed"):
        hook(tui, "PostInvocation", 4, a + 3)
    assert tui_rate(tui) is None


def test_tui_resume_fences_stale_callbacks_even_with_same_conversation(tui):
    a = tui.at
    hook(tui, "PreInvocation", 1, a)
    old = tui.nonce
    tui.nonce = agy_history.prepare(tui.runtime, tui.home, NAME, 5, "fixture-project",
                                    tui.workspace, tui.identity)
    assert agy_history.record(tui.runtime, NAME, tui.nonce, tui.common)
    append(tui, planner(a))
    tui.nonce, new = old, tui.nonce
    hook(tui, "PostInvocation", 4, a + 3)
    assert tui_rate(tui) is None
    tui.nonce = new
    hook(tui, "PostInvocation", 4, a + 3)
    assert tui_rate(tui) is None
    hook(tui, "PreInvocation", 5, a + 4)
    append(tui, planner(a + 4, tokens=90))
    hook(tui, "PostInvocation", 8, a + 7)
    assert tui_rate(tui)["avg_tps"] == 30


def test_tui_observer_timeout_returns_noop_without_invoking_a_model(monkeypatch, capsys):
    monkeypatch.setenv("AGENTSTACK_GEMINI_DECODE_MODE", "managed")
    monkeypatch.setattr(agy_history.sys, "stdin", io.TextIOWrapper(io.BytesIO(b'{}')))

    def timeout(*args, **options):
        assert options["timeout"] < 2
        raise subprocess.TimeoutExpired(args[0], options["timeout"])

    monkeypatch.setattr(agy_history.subprocess, "run", timeout)
    agy_history._decode_hook("managed", "PreInvocation")
    assert json.loads(capsys.readouterr().out) == {}


def test_tui_cli_observer_accepts_its_own_session_and_is_fail_open(tui):
    env = dict(AGENTSTACK_GEMINI_DECODE_MODE="managed", AGENTSTACK_RUNTIME_DIR=str(tui.runtime),
               AGENTSTACK_AGY_HISTORY_LAUNCH=tui.nonce, AGENTSTACK_GEMINI_TMUX_IDENTITY=tui.identity,
               AGENT_NAME=NAME, PYTHONDONTWRITEBYTECODE="1")
    command = [sys.executable, str(agy_history.__file__)]
    for event, tick, stamp in (("PreInvocation", 1, tui.at), ("PostInvocation", 3, tui.at + 2)):
        if event == "PostInvocation":
            append(tui, planner(tui.at))
        payload = dict(tui.common, hookEventName=event, invocationNum=0, initialNumSteps=1)
        subprocess.run([*command, "decode-worker", event, str(tick), str(stamp)],
                       input=json.dumps(payload), text=True, capture_output=True, env=env, check=True)
    assert tui_rate(tui)["tps"] == 20
    result = subprocess.run([*command, "decode-hook", "managed", "PostInvocation"], input="bad JSON", text=True,
                            capture_output=True, env=env, check=True)
    assert not result.stderr and json.loads(result.stdout) == {}
    result = subprocess.run([*command, "decode-hook", "managed", "Stop"], input="bad JSON", text=True,
                            capture_output=True, env=env, check=True)
    assert not result.stderr and json.loads(result.stdout) == {"decision": "stop"}


def test_optional_reader_adds_and_removes_only_managed_groups(tui):
    config = tui.home / ".gemini/config/hooks.json"
    config.parent.mkdir()
    config.write_text(json.dumps({"user": {"Stop": []}}))
    agy_history.configure(config, "install")
    groups = json.loads(config.read_text())
    assert set(groups) == {"user", agy_history.GROUP, agy_history.DECODE_READER_GROUP}
    agy_history.configure(config, "install")
    assert json.loads(config.read_text()) == groups
    agy_history.configure(config, "uninstall")
    assert json.loads(config.read_text()) == {"user": {"Stop": []}}
