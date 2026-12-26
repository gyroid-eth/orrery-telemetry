"""Exit during a turn waits for its end, then leaves the same launch once."""
from __future__ import annotations

import json
import pathlib
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "dashboard"), str(ROOT / "tests")]

import exit_after_turn  # noqa: E402
from _exit_terminal import ExitPane, ExitTerminal  # noqa: E402
from test_dashboard_exit_wrapper import _load_server  # noqa: E402

KEY, OTHER = "a" * 32, "b" * 32
NAME = "FixtureWorker"


class Agent:
    """A session whose clock moves only when the waiting thread pauses."""

    def __init__(self, states, *, results=({"ok": True},), limit=None):
        self.now, self.states, self.results = 1_800_000_000, list(states), list(results)
        self.session, self.key, self.value = "$3", KEY, ""
        self.left, self.reads, self.done, self.events = [], 0, threading.Event(), {}
        self.pauses, self.limit = 0, limit

    def exits(self, **changes):
        return exit_after_turn.PendingExits(**{**dict(
            launch=self.launch, state=self.state, leave=self.leave, mark=self.mark,
            clock=lambda: self.now, pause=self.pause), **changes})

    def launch(self, name):
        return (self.session, self.key, self.value) if self.session else None

    def state(self, name):
        self.reads += 1
        return self.states.pop(0) if len(self.states) > 1 else self.states[0]

    def leave(self, name, key):
        self.left.append((name, key, self.now))
        return self.results.pop(0) if len(self.results) > 1 else self.results[0]

    def mark(self, session_id, value):
        assert session_id == self.session
        self.value = value or ""
        return True

    def pause(self, seconds):
        self.pauses += 1
        self.now += seconds
        if event := self.events.get(self.pauses):
            event()

    def run(self, exits, key=None):
        assert exits.request(NAME)
        deadline = time.monotonic() + 5
        while exits._watched and time.monotonic() < deadline:
            time.sleep(0.002)
        assert not exits._watched


def test_it_leaves_once_when_the_turn_ends_and_nothing_runs_afterwards():
    agent = Agent(["working"] * 5 + ["ready"])
    agent.events[8] = lambda: setattr(agent, "session", None)
    agent.run(agent.exits())
    assert [(name, key) for name, key, _ in agent.left] == [(NAME, KEY)]
    assert agent.reads == 6  # Not read again after /exit was sent.


@pytest.mark.parametrize("state", ["working", "waiting", "draft"])
def test_it_never_leaves_during_work_a_question_or_a_draft_and_ends_after_thirty_minutes(state):
    agent = Agent([state])
    agent.run(agent.exits())
    assert not agent.left and agent.value == ""
    assert 1800 <= agent.now - 1_800_000_000 < 1840
    assert agent.reads < 400


def test_another_launch_in_the_same_pane_is_not_closed_and_the_mark_goes():
    agent = Agent(["working"])
    agent.events[3] = lambda: setattr(agent, "key", OTHER)
    agent.run(agent.exits())
    assert not agent.left and agent.value == ""


def test_a_new_session_with_the_same_name_is_left_alone():
    agent = Agent(["working"])
    agent.events[3] = lambda: (setattr(agent, "session", "$9"), setattr(agent, "value", ""), setattr(agent, "key", OTHER))
    agent.run(agent.exits())
    assert not agent.left


def test_a_failed_attempt_is_tried_again_and_a_permanent_one_is_not():
    agent = Agent(["ready"], results=[{"ok": False, "error": "busy"}, {"ok": True}])
    agent.events[4] = lambda: setattr(agent, "session", None)
    agent.run(agent.exits())
    assert len(agent.left) == 2
    agent = Agent(["ready"], results=[{"ok": False, "error": "old tmux"}])
    agent.run(agent.exits(final=lambda error: error == "old tmux"))
    assert len(agent.left) == 1 and agent.value == ""


def test_a_second_request_keeps_the_first_end_and_one_thread():
    agent = Agent(["working"])
    held = threading.Event()
    exits = agent.exits(pause=lambda _: held.wait(5))
    assert exits.request(NAME)
    first, count = agent.value, threading.active_count()
    agent.now += 600
    assert exits.request(NAME)
    assert agent.value == first and threading.active_count() == count
    agent.session = None
    held.set()


def test_an_agent_that_stays_after_exit_gets_its_mail_back():
    agent = Agent(["ready"])
    agent.run(agent.exits())
    assert len(agent.left) == 1 and agent.value == ""


@pytest.mark.parametrize("value", ["", "1", KEY, f"{KEY}|99", f"{KEY}|1800000000x", f"{KEY}|1799999999"])
def test_only_a_complete_future_mark_holds(value):
    assert exit_after_turn.pending(value, 1_800_000_000) is None


# ---- the dashboard request ----

def _native(name):
    """A recorded screen with its cursor on the input row."""
    text = (ROOT / "tests/fixtures/native_activity" / name).read_text()
    text = text.replace("cli.tui.placeholder_busy", "\x1b[3mcli.tui.placeholder_busy\x1b[23m")
    rows = text.splitlines()
    row = next(i for i, line in enumerate(rows) if "❯" in line or line.startswith("⚠"))
    return text, row, rows[row].index("❯") + 2 if "❯" in rows[row] else 4


RULE = "─" * 44
WORKING = {
    "claude-code": ("claude", f"{RULE}\n❯ \n{RULE}\n  auto mode on · esc to interrupt\n", 1, 2),
    "codex-cli": ("codex", "• Working (12s • esc to interrupt)\n\n› \n? for shortcuts\n", 2, 2),
    "antigravity": ("agy", f"⠋ Working...\n{RULE}\n> \n{RULE}\nesc to cancel   Gemini 4 Neon · high\n", 2, 2),
    "dsh": ("dsh", *_native("dsh-work.txt")),
    "hermes": ("hermes", *_native("hermes-work.txt")),
}


@pytest.fixture
def server(monkeypatch, tmp_path):
    module = _load_server()
    monkeypatch.setattr(module, "RUNTIME_DIR", str(tmp_path))
    module.real_lookup = module.lookup_agent
    monkeypatch.setattr(module, "lookup_agent", lambda *_a, **_k: {"category": "agent", "attached": False})
    return module


def _answers(monkeypatch, server, error, *, key=True):
    requested = []
    monkeypatch.setattr(server, "do_exit", lambda name, **_k: {"ok": error is None, **({"error": error} if error else {})})
    monkeypatch.setattr(server._PENDING_EXITS, "request", lambda name: requested.append(name) or key)
    return server.do_exit_after_turn(NAME), requested


@pytest.mark.parametrize("reason", ["EXIT_AGENT_WORKING", "EXIT_INPUT_BUSY", "EXIT_INPUT_UNCONFIRMED", "EXIT_COMMAND_UNCONFIRMED"])
def test_work_and_passing_failures_are_accepted_for_later(monkeypatch, server, reason):
    result, requested = _answers(monkeypatch, server, server._runtime_tmux_api()[reason])
    assert result == {"ok": True, "session": NAME, "booked": True, "actions": ["exit-booked"]}
    assert requested == [NAME]


@pytest.mark.parametrize("reason", ["EXIT_DRAFT_PRESENT", "EXIT_VIEW_OPEN", "EXIT_APPROVAL_WAITING", "EXIT_NEEDS_TMUX_38"])
def test_what_needs_a_person_is_refused_as_before(monkeypatch, server, reason):
    text = server._runtime_tmux_api()[reason]
    result, requested = _answers(monkeypatch, server, text)
    assert not result["ok"] and result["error"] == text and not requested
    assert (result.get("error_code") == "exit_waiting") is (reason == "EXIT_APPROVAL_WAITING")


def test_an_idle_agent_leaves_now_and_an_unnamed_launch_keeps_the_refusal(monkeypatch, server):
    assert _answers(monkeypatch, server, None) == ({"ok": True}, [])
    text = server._runtime_tmux_api()["EXIT_AGENT_WORKING"]
    assert _answers(monkeypatch, server, text, key=False)[0] == {"ok": False, "error": text}


@pytest.mark.parametrize("program", WORKING)
def test_each_working_screen_is_read_as_work_and_recorded_as_work(monkeypatch, server, tmp_path, program):
    editor, *screen = WORKING[program]
    monkeypatch.setattr(server, "_agent_program", lambda _: program)
    monkeypatch.setattr(server, "_tmux_session_env", lambda *_: "")
    terminal = ExitTerminal(monkeypatch, server, NAME, editor=editor, screen=tuple(screen))
    monkeypatch.setattr(server, "_tmux", lambda args: terminal.command(args).stdout)
    api = server._runtime_tmux_api()
    read = lambda: api["terminal_exit_state"](
        lambda *args, **kwargs: terminal.command(list(args), **kwargs), "%41",
        lambda text: server.harness_activity.parse_activity(text, program))
    assert read() == "working"
    result = server.do_exit(NAME)
    assert result == {"ok": False, "error": api["EXIT_AGENT_WORKING"]} and not terminal.mutations
    frame, = (tmp_path / "child-agents" / f"{NAME}.exit-refusals").glob("*.ansi")
    assert b'"reason": "agent-working"' in frame.read_bytes().partition(b"\n")[0]
    terminal.screen = None
    assert read() == "ready"
    terminal.input = "half a sentence"
    assert read() == "draft"


def test_codex_writing_its_answer_is_still_working(monkeypatch, server):
    # Recorded from codex-cli 0.179: no "Working" row while the answer streams.
    text = (f"› LONG job please\n\n• step 0 step 1 step 2\n\n{RULE}\n› \n{RULE}\n"
            "  gpt-5 default · /tmp/work · Remember it.\n"
            "  ← for agents · esc to interrupt      ⚠ 1 warning · f2 to view\n")
    monkeypatch.setattr(server, "_agent_program", lambda _: "codex-cli")
    ordinary = server.do_exit
    monkeypatch.setattr(server, "_tmux_session_env", lambda *_: "")
    monkeypatch.setattr(server, "do_exit", lambda *_a, **_k: pytest.fail("/exit during the answer"))
    monkeypatch.setattr(server._PENDING_EXITS, "request", lambda _: True)
    for screen, state in ((text, "working"), (text.replace("esc to interrupt", "? for shortcuts"), "ready")):
        terminal = ExitTerminal(monkeypatch, server, NAME, editor="codex", screen=(screen, 5, 2))
        monkeypatch.setattr(server, "_tmux", lambda args: "%41")
        assert server._pending_exit_state(NAME) == state
        if state == "working":
            # The guard before /exit reads it the same way: an ordinary Exit is refused too.
            monkeypatch.setattr(server, "_tmux", lambda args: terminal.command(args).stdout)
            assert ordinary(NAME) == {"ok": False, "error": server._runtime_tmux_api()["EXIT_AGENT_WORKING"]}
            monkeypatch.setattr(server, "_tmux", lambda args: "%41")
            assert server.do_exit_after_turn(NAME)["booked"] is True and not terminal.mutations


def test_an_open_approval_is_waiting_and_is_not_deferred(monkeypatch, server):
    terminal = ExitTerminal(monkeypatch, server, NAME, editor="hermes",
                            screen=_native("hermes-approval-real-footer.txt"))
    monkeypatch.setattr(server, "_agent_program", lambda _: "hermes")
    monkeypatch.setattr(server, "_tmux", lambda args: terminal.command(args).stdout)
    monkeypatch.setattr(server._PENDING_EXITS, "request", lambda _: pytest.fail("deferred"))
    result = server.do_exit_after_turn(NAME)
    assert result["error_code"] == "exit_waiting" and not terminal.mutations


@pytest.mark.parametrize(("fields", "waits"), [
    ({}, False),                                                      # an older cockpit
    ({"expected_start": "a" * 64}, False),                            # Reboot
    ({"history_session_id": "saved"}, False),                         # a permission change
    ({"history_session_id": "saved", "interrupt": False}, False),     # another provider
    ({"history_session_id": "saved", "after_turn": True}, False),
    ({"after_turn": "yes"}, False),
    ({"after_turn": True, "expected_start": "a" * 64}, True),
])
def test_only_a_plain_exit_that_asks_can_wait(monkeypatch, server, fields, waits):
    calls = []
    monkeypatch.setattr(server, "do_exit", lambda *_a, **_k: calls.append(False) or {"ok": True})
    monkeypatch.setattr(server, "do_exit_after_turn", lambda *_a, **_k: calls.append(True) or {"ok": True})
    http = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    try:
        request = urllib.request.Request(f"http://127.0.0.1:{http.server_port}/api/exit",
                                         data=json.dumps({"session": NAME, **fields}).encode(),
                                         headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=5) as response:
            assert response.status == 200
    finally:
        http.shutdown()
        http.server_close()
    assert calls == [waits]


def _turn(states, *, accept=True):
    """A screen that shows ``states`` in order, one step per key."""
    keys, clock = [], [0.0]

    def press():
        keys.append(states[min(len(keys), len(states) - 1)])
        return accept

    return keys, {"state": lambda: states[min(len(keys), len(states) - 1)], "press": press,
                  "clock": lambda: clock[0], "pause": lambda seconds: clock.__setitem__(0, clock[0] + seconds)}


@pytest.mark.parametrize(("seen", "states", "pressed"), [
    ("working", ["working", "ready"], ["working"]),
    ("waiting", ["waiting", "working", "ready"], ["waiting", "working"]),  # Declined, and the turn went on.
    ("working", ["waiting"], []),                                          # An approval nobody was shown.
    ("waiting", ["working"], []),
    ("working", ["ready"], []),                                            # The key would open a menu.
    ("working", ["draft"], []),
    ("working", ["working", "draft"], ["working"]),
    ("working", ["working"], ["working"] * 3),
])
def test_a_turn_is_stopped_only_as_the_person_saw_it(seen, states, pressed):
    keys, screen = _turn(states)
    assert exit_after_turn.stop_turn(seen, **screen) is bool(pressed)
    assert keys == pressed


def test_a_refused_key_stops_nothing():
    keys, screen = _turn(["working", "ready"], accept=False)
    assert exit_after_turn.stop_turn("working", **screen) is False and len(keys) == 1


def test_stopping_needs_the_same_launch_and_a_known_harness(monkeypatch, server):
    keys = []
    monkeypatch.setattr(server, "_agent_program", lambda _: "codex-cli")
    monkeypatch.setattr(server, "_pending_exit_launch", lambda _: ("$1", "a" * 32, ""))
    monkeypatch.setattr(server, "_pending_exit_state", lambda _: "ready" if keys else "working")
    monkeypatch.setattr(server, "_expected_action_launch", lambda _n, start, _p: start == "a" * 64)
    monkeypatch.setattr(server, "_tmux_run", lambda args, **_k: keys.extend([args] if args[0] == "send-keys" else []) or subprocess.CompletedProcess(args, 0, "", ""))
    monkeypatch.setattr(server, "do_exit", lambda *_a, **_k: {"ok": True, "actions": ["exit-sent"]})
    monkeypatch.setattr(server._PENDING_EXITS, "request", lambda _: True)
    assert "interrupted" not in server.do_exit_after_turn(NAME, expected_start="b" * 64, stop_now="working")
    monkeypatch.setattr(server, "_agent_program", lambda _: "another")
    assert "interrupted" not in server.do_exit_after_turn(NAME, stop_now="working")
    assert not keys
    monkeypatch.setattr(server, "_agent_program", lambda _: "codex-cli")
    result = server.do_exit_after_turn(NAME, expected_start="a" * 64, stop_now="working")
    assert result["interrupted"] == "working" and keys == [["send-keys", "-t", "$1:", "Escape"]]


def test_a_message_that_comes_back_to_the_input_is_kept_and_explained(monkeypatch, server):
    marks = []
    monkeypatch.setattr(server, "_stop_present_turn", lambda *_: True)
    monkeypatch.setattr(server, "_pending_exit_gone", lambda _: False)
    monkeypatch.setattr(server, "_pending_exit_state", lambda _: "draft")
    monkeypatch.setattr(server, "_pending_exit_launch", lambda _: ("$1", "a" * 32, ""))
    monkeypatch.setattr(server, "_mark_pending_exit", lambda *args: marks.append(args) or True)
    draft = server._runtime_tmux_api()["EXIT_DRAFT_PRESENT"]
    monkeypatch.setattr(server, "do_exit", lambda *_a, **_k: {"ok": False, "error": draft})
    result = server.do_exit_after_turn(NAME, stop_now="working")
    assert result == {"ok": False, "interrupted": "working",
                      "error": "Stopped. Your message is back in the input. Send or clear it, then Exit"}
    assert marks == [("$1", None)]  # It stays open for the person, and new Mail arrives again.
    assert server.do_exit_after_turn(NAME)["error"] == draft


# ---- real tmux, on this test's own server ----

@pytest.mark.parametrize("state", ["gone", "present", "unread"])
def test_exit_when_the_terminal_closes_before_capture(monkeypatch, server, state):
    label = f"exit-{time.time_ns()}"

    def run(args, **_):
        return subprocess.run(["tmux", "-L", label, "-f", "/dev/null", *args],
                              capture_output=True, text=True, timeout=5)

    captured = []

    def before_capture(args, **kwargs):
        if captured and state == "unread" and args[0] == "list-sessions":
            raise subprocess.TimeoutExpired(args, 5)
        if "capture-pane" in args:
            if not captured and state == "gone":
                assert run(["kill-session", "-t", "=" + NAME]).returncode == 0
            captured.append(True)
            if state != "gone":
                return subprocess.CompletedProcess(args, 1, "", "unavailable")
        return run(args)

    monkeypatch.setattr(server, "_agent_program", lambda _: "hermes")
    monkeypatch.setattr(server, "_tmux", lambda args: run(args).stdout)
    monkeypatch.setattr(server, "_tmux_run", before_capture)
    try:
        assert run(["new-session", "-d", "-s", NAME, "sleep 60"]).returncode == 0
        assert run(["new-session", "-d", "-s", "Other", "sleep 60"]).returncode == 0
        result = server.do_exit(NAME)
        assert captured
        if state == "gone":
            assert result == {"ok": True, "session": NAME, "actions": ["exit-sent"]}
        else:
            assert result == {"ok": False, "error": server._runtime_tmux_api()["EXIT_INPUT_UNCONFIRMED"]}
    finally:
        run(["kill-server"])


@pytest.fixture
def tmux():
    directory = str(pathlib.Path(tempfile.mkdtemp(prefix="oet-", dir="/tmp")).resolve())  # A socket path must stay short and resolved.
    def run(*args):
        return subprocess.run(["tmux", "-S", directory + "/s", "-f", "/dev/null", *args],
                              capture_output=True, text=True, timeout=5)
    assert run("new-session", "-d", "-s", NAME, "sleep 60").returncode == 0
    run.directory = directory
    yield run
    run("kill-server")
    shutil.rmtree(directory)


def test_the_mark_is_read_with_the_roster_and_leaves_with_the_session(monkeypatch, server, tmux):
    monkeypatch.setattr(server, "_tmux_run", lambda args, **_k: tmux(*args))
    state = lambda: server._read_tmux_state(lambda args: tmux(*args).stdout)[0].get(NAME)
    assert state()["exit_mark"] == ""
    value = f"{KEY}|{int(time.time()) + 60}"
    assert server._mark_pending_exit(state()["session_id"], value)
    assert state()["exit_mark"] == value
    assert server._mark_pending_exit(state()["session_id"], None) and state()["exit_mark"] == ""
    server._mark_pending_exit(state()["session_id"], value)
    tmux("new-session", "-d", "-s", "Other", "sleep 60")
    tmux("kill-session", "-t", NAME)
    tmux("new-session", "-d", "-s", NAME, "sleep 60")
    assert state()["exit_mark"] == ""


@pytest.fixture
def ask(monkeypatch, server, tmux, tmp_path):
    """POST /api/exit through the tmux consumer that an installed dashboard uses."""
    api = server._runtime_tmux_api()
    consumer = api["LegacyConsumer"](tmp_path, transport=api["Transport"](pathlib.Path(tmux.directory + "/s")))
    monkeypatch.setattr(server, "_legacy_tmux_consumer", lambda: consumer)
    alive = lambda: tmux("has-session", "-t", f"={NAME}").returncode == 0
    monkeypatch.setattr(server, "lookup_agent", lambda name, **_k: None if name != NAME else
                        {"category": "agent" if alive() else "retired", "attached": False, "program": "hermes"})
    monkeypatch.setattr(server, "_agent_program", lambda _: "hermes")
    monkeypatch.setattr(server, "_pending_exit_launch", lambda name, **_k:
                        (tmux("display-message", "-p", "-t", f"={NAME}:", "#{session_id}").stdout.strip(), KEY, "")
                        if name == NAME and alive() else None)
    http = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()

    def post(name=NAME, **fields):
        request = urllib.request.Request(f"http://127.0.0.1:{http.server_port}/api/exit",
                                         data=json.dumps({"session": name, **fields}).encode(),
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    post.alive = alive
    yield post
    http.shutdown()
    http.server_close()


@pytest.mark.parametrize("seen", ["working", "waiting"])
def test_an_agent_that_ended_first_is_answered(tmux, ask, seen):
    tmux("new-session", "-d", "-s", "Other", "sleep 60")
    tmux("kill-session", "-t", NAME)
    plain = ask()
    assert plain[0] == 400 and "only running/finished" in plain[1]["error"]
    assert ask(after_turn=True) == plain  # The same words as an Exit that does not wait.
    # The second press asked for it to close, and it is closed.
    assert ask(after_turn=True, stop_now=seen) == (200, {"ok": True, "session": NAME, "actions": ["exit-sent"]})
    for fields in ({}, {"after_turn": True}, {"after_turn": True, "stop_now": seen}):
        assert ask("NoSuchAgent", **fields) == (400, {"ok": False, "error": "agent 'NoSuchAgent' not found"})


def test_a_roster_that_could_not_be_read_is_not_an_agent_that_ended(monkeypatch, server, ask, tmp_path):
    with sqlite3.connect(tmp_path / "mail.db") as mail:
        mail.executescript(f"""
            CREATE TABLE projects (id INTEGER, human_key TEXT);
            CREATE TABLE agents (id INTEGER, project_id INTEGER, name TEXT, model TEXT, program TEXT, last_active_ts TEXT);
            INSERT INTO projects VALUES (1, 'fixture');
            INSERT INTO agents VALUES (1, 1, '{NAME}', 'm', 'hermes', '2026-01-01');
        """)
    monkeypatch.setattr(server, "_db", lambda *_a, **_k: sqlite3.connect(tmp_path / "mail.db"))
    monkeypatch.setattr(server, "_project_key", lambda *_a, **_k: "fixture")
    monkeypatch.setattr(server, "lookup_agent", server.real_lookup)
    run = server._tmux_run

    def busy(args, **kwargs):
        if args[0] == "list-sessions":
            raise subprocess.TimeoutExpired(args, 5)
        return run(args, **kwargs)

    monkeypatch.setattr(server, "_tmux_run", busy)
    status, reply = ask(after_turn=True, stop_now="working")
    assert ask.alive() and status == 400 and "only running/finished" in reply["error"]
    # The same after a key was sent.
    monkeypatch.setattr(server, "_stop_present_turn", lambda *_: True)
    monkeypatch.setattr(server, "_pending_exit_launch", lambda *_a, **_k: None)
    status, reply = ask(after_turn=True, stop_now="working")
    assert ask.alive() and status == 400 and reply["interrupted"] == "working"


@pytest.mark.parametrize("stopped", [False, True])
def test_a_second_press_while_the_terminal_closes_is_a_finished_exit(monkeypatch, server, tmux, ask, stopped):
    """The clean-up retires the agent first and closes its terminal a moment later."""
    tmux("new-session", "-d", "-s", "Other", "sleep 60")  # The server outlives the agent.
    retired = [True]
    monkeypatch.setattr(server, "lookup_agent", lambda *_a, **_k: {
        "category": "idle" if ask.alive() else "retired", "attached": False, "program": "hermes"})
    monkeypatch.setattr(server, "_retired_just_now", lambda _: retired[0])
    monkeypatch.setattr(server, "_pending_exit_state", lambda _: "unknown")
    monkeypatch.setattr(server, "_stop_present_turn", lambda *_: stopped)
    closing = threading.Timer(0.7, tmux, ("kill-session", "-t", f"={NAME}"))
    closing.start()
    status, reply = ask(after_turn=True, stop_now="working")
    closing.join()
    assert (status, reply["ok"], reply.get("actions")) == (200, True, ["exit-sent"])
    # A terminal without an agent that nobody retired is refused as before.
    retired[0] = False
    tmux("new-session", "-d", "-s", NAME, "sleep 60")
    assert ask(after_turn=True, stop_now="working")[0] == 400 and ask.alive()


def test_a_second_press_before_the_agent_is_retired_waits_a_moment(monkeypatch, server, tmux, ask):
    """The process has ended, and the clean-up has not reached Mail yet."""
    tmux("new-session", "-d", "-s", "Other", "sleep 60")  # The server outlives the agent.
    tmux("respawn-pane", "-k", "-t", f"={NAME}:", "bash --norc --noprofile")
    monkeypatch.setattr(server, "lookup_agent", lambda *_a, **_k: {
        "category": "finished" if ask.alive() else "retired", "attached": False, "program": "hermes"})
    monkeypatch.setattr(server, "_retired_just_now", lambda _: False)
    monkeypatch.setattr(server, "_pending_exit_state", lambda _: "unknown")
    closing = threading.Timer(1, tmux, ("kill-session", "-t", f"={NAME}"))
    closing.start()
    assert ask(after_turn=True, stop_now="working") == (200, {"ok": True, "session": NAME, "actions": ["exit-sent"]})
    closing.join()
    # A shell that really stays gets the same words as before, soon.
    tmux("new-session", "-d", "-s", NAME, "bash --norc --noprofile")
    began = time.monotonic()
    status, reply = ask(after_turn=True, stop_now="working")
    assert status == 400 and "Close the remaining shell" in reply["error"] and time.monotonic() - began < 5


def test_a_terminal_that_closes_while_it_is_checked_is_closed(monkeypatch, server, tmux, ask):
    """Its process ends between the consumer's two looks at it: TMUX_TARGET_CHANGED, not a terminal that stays."""
    tmux("new-session", "-d", "-s", "Other", "sleep 60")
    consumer = server._legacy_tmux_consumer()
    births, looks = consumer.api["process_start"], []

    def closes_before_the_second_look(pid, **kwargs):
        looks.append(pid)
        if len(looks) == 2:
            tmux("kill-session", "-t", f"={NAME}")
            return "absent"
        return births(pid, **kwargs)

    monkeypatch.setattr(consumer, "api", {"process_start": closes_before_the_second_look})
    assert server._has_session(NAME) is False
    assert len(looks) == 2


def test_an_unreadable_process_does_not_end_the_wait(monkeypatch, server, tmux, ask):
    glance = server._PENDING_EXITS.glance
    assert glance(NAME)[0].startswith("$")
    with monkeypatch.context() as unread:  # What a dsh or Hermes process gives while it ends.
        unread.setattr(server, "_pending_exit_launch", lambda *_a, **_k: None)
        with pytest.raises(RuntimeError):
            glance(NAME)
    tmux("kill-session", "-t", f"={NAME}")
    assert glance(NAME) is None
    agent, unread = Agent(["working", "ready"]), [True]

    def sometimes(name):
        if unread:
            unread.pop()
            raise RuntimeError("unread")
        return agent.launch(name)

    agent.events[4] = lambda: setattr(agent, "session", None)
    agent.run(agent.exits(glance=sometimes))
    assert len(agent.left) == 1


def test_an_agent_that_changes_during_the_checks_is_answered(monkeypatch, server, ask):
    def changed(*_a, **_k):
        raise RuntimeError("TMUX_TARGET_CHANGED")

    monkeypatch.setattr(server, "do_exit", changed)
    assert ask(after_turn=True) == (400, {"ok": False, "error": "TMUX_TARGET_CHANGED"})


def test_a_mark_that_could_not_be_removed_is_tried_again(monkeypatch, server):
    def busy(args, **_k):
        raise subprocess.TimeoutExpired(args, 3)

    monkeypatch.setattr(server, "_tmux_run", busy)
    assert server._mark_pending_exit("$1", f"{KEY}|1800000000") is False
    with pytest.raises(subprocess.TimeoutExpired):
        server._mark_pending_exit("$1", None)
    agent = Agent(["ready"], results=[{"ok": False, "error": "old tmux"}])
    mark, failed = agent.mark, []

    def once(session_id, value):
        if value is None and not failed:
            failed.append(True)
            raise subprocess.TimeoutExpired(["tmux"], 3)
        return mark(session_id, value)

    agent.run(agent.exits(mark=once, final=lambda error: error == "old tmux"))
    assert failed and agent.value == ""


def test_a_hermes_that_closes_on_the_key_is_a_finished_exit(tmux, ask, tmp_path):
    (tmp_path / "screen").write_text(_native("hermes-approval-real-footer.txt")[0])
    tmux("new-session", "-d", "-s", "Other", "sleep 60")
    tmux("kill-session", "-t", NAME)
    tmux("new-session", "-d", "-x", "120", "-y", "40", "-s", NAME, f"cat {tmp_path}/screen; exec sleep 60")
    deadline = time.monotonic() + 5
    while (first := ask(after_turn=True))[1].get("error_code") != "exit_waiting" and time.monotonic() < deadline:
        time.sleep(0.1)
    assert first[0] == 400 and first[1]["stop_now"] == "waiting" and ask.alive()
    assert ask(after_turn=True, stop_now="waiting") == (
        200, {"ok": True, "session": NAME, "actions": ["exit-sent"], "interrupted": "waiting"})
    assert not ask.alive()


def test_new_mail_is_held_only_until_the_mark_ends(tmux):
    text = (ROOT / "hooks/watch_agent_mail_signals.sh").read_text()
    body = text[text.index("exit_pending() {"):]
    script = ('TMUX_TIMEOUT=3; run_to() { shift; "$@"; }\n'
              f'tmux() {{ command tmux -S "{tmux.directory}/s" "$@"; }}\n'
              + body[:body.index("\n}\n") + 3] + f'exit_pending {NAME} && echo held || echo open\n')
    ask = lambda: subprocess.run(["bash", "-c", script], capture_output=True, text=True).stdout.strip()
    assert ask() == "open"
    tmux("set-option", "-t", NAME, exit_after_turn.MARK, f"{KEY}|{int(time.time()) + 60}")
    assert ask() == "held"
    tmux("set-option", "-t", NAME, exit_after_turn.MARK, f"{KEY}|{int(time.time()) - 1}")
    assert ask() == "open"
