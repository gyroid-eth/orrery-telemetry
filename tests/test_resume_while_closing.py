"""An exit retires the agent before its terminal closes. A resume in between must not say it is running.

The tmux server is real and has its own socket. The agent is a shell under the name of its CLI.
"""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import pytest
from dashboard import server
from test_agent_lookup import PROJECT, _db

NAME = "ClosingAgent"
HARNESSES = [("claude-code", "claude"), ("codex", "codex"), ("antigravity", "agy")]


@pytest.fixture
def terminal(monkeypatch, tmp_path):
    if not shutil.which("tmux"):
        pytest.skip("tmux unavailable")
    base = Path(tempfile.mkdtemp(prefix="closing-", dir="/private/tmp" if Path("/private/tmp").is_dir() else None))
    db = tmp_path / "storage.sqlite3"

    def tmux(args, **kwargs):
        return subprocess.run(["tmux", "-S", str(base / "s"), "-f", "/dev/null", *args], **kwargs)

    def start(program, executable, script, *, retired):
        _db(db, [(NAME, program, "2099-01-01T00:00:00", (
            retired if isinstance(retired, str) else "2026-01-01T00:00:01") if retired else None)])
        (tmp_path / executable).symlink_to("/bin/bash")
        path = tmp_path / "pane.sh"
        path.write_text(script.format(agent=tmp_path / executable))
        tmux(["new-session", "-d", "-s", NAME, f"/bin/bash {path}"], check=True)

    resumed = []
    monkeypatch.setattr(server, "_tmux_run", tmux)
    monkeypatch.setattr(server, "DB_PATH", str(db))
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(server, "_project_key", lambda: PROJECT)
    monkeypatch.setattr(server, "_resume_capability", lambda *_a, **_k: "ready")
    monkeypatch.setattr(server, "do_resume", lambda name, **_k: resumed.append(server._has_session(name)) or {
        "ok": True, "action": "resumed"})
    start.resumed, start.tmux, start.db = resumed, tmux, db
    try:
        yield start
    finally:
        tmux(["kill-server"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


@pytest.mark.parametrize("program,executable", HARNESSES)
def test_a_resume_waits_for_the_terminal_of_a_retired_agent(terminal, program, executable):
    terminal(program, executable, "sleep 1.5\n:\n", retired=True)
    row = {row["name"]: row for row in server.build_agents(30)}[NAME]
    assert row["running"] is False and row["category"] != "finished"  # What the cockpit takes for stopped.
    assert server.do_jump(NAME, open_terminal=False) == {"ok": True, "action": "resumed"}
    assert terminal.resumed == [False]  # The old terminal was gone before the new one started.


def test_the_process_list_from_before_the_exit_is_not_used(terminal, monkeypatch):
    terminal("codex", "codex", "{agent} -c 'sleep 1; :'\nsleep 1.5\n:\n", retired=False)
    time.sleep(0.3)
    monkeypatch.setitem(server._PROCESS_TREE_CACHE, "ts", 0.0)
    assert server.lookup_agent(NAME)["running"] is True  # This fills the cache.
    time.sleep(1)
    assert server.lookup_agent(NAME)["running"] is True  # Dead by now; the cache is older.
    assert server.do_jump(NAME, open_terminal=False)["action"] == "resumed"


@pytest.mark.parametrize("retired", [False, True])
@pytest.mark.parametrize("program,executable", HARNESSES)
def test_a_running_agent_is_still_left_alone(terminal, monkeypatch, program, executable, retired):
    """Mail can also retire an idle agent that still runs."""
    terminal(program, executable, "{agent} -c 'sleep 30; :'\n:\n", retired=retired)
    time.sleep(0.3)
    monkeypatch.setattr(server, "_terminal_closed", lambda _name: pytest.fail("waited for a running agent"), raising=False)
    monkeypatch.setitem(server._PROCESS_TREE_CACHE, "ts", 0.0)
    assert server.do_jump(NAME, open_terminal=False)["action"] == "already_running"
    assert terminal.resumed == []


def test_a_terminal_that_stays_open_is_not_called_running(terminal, monkeypatch):
    terminal("codex", "codex", "sleep 30\n:\n", retired=True)
    monkeypatch.setattr(server, "_TERMINAL_CLOSE_SECONDS", 0.3, raising=False)
    result = server.do_jump(NAME, open_terminal=False)
    assert result["ok"] is False and "terminal is still open" in result["error"]
    assert terminal.resumed == [] and server._has_session(NAME)


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")


@pytest.mark.parametrize("reader", ["lookup_agent", "tmux_state"])
def test_a_terminal_that_closes_during_the_check_counts_as_closed(terminal, monkeypatch, reader):
    """On a busy machine the last steps of the clean-up fall between two reads."""
    terminal("codex", "codex", "sleep 30\n:\n", retired=_now())
    read, calls = getattr(server, reader), []

    def closes_after_this(*args, **kwargs):
        value = read(*args, **kwargs)
        calls.append(1)
        if len(calls) == (1 if reader == "lookup_agent" else 2):  # The second list is the one of the new check.
            terminal.tmux(["kill-session", "-t", f"={NAME}"], check=True)
        return value

    monkeypatch.setattr(server, reader, closes_after_this)
    assert server.do_jump(NAME, open_terminal=False)["action"] == "resumed"
    assert terminal.resumed == [False]


@pytest.mark.parametrize("program,executable", HARNESSES)
def test_an_agent_that_ends_after_it_was_retired(terminal, monkeypatch, program, executable):
    terminal(program, executable, "{agent} -c 'sleep 1; :'\nsleep 0.5\n:\n", retired=_now())
    time.sleep(0.3)
    monkeypatch.setitem(server._PROCESS_TREE_CACHE, "ts", 0.0)
    assert server.do_jump(NAME, open_terminal=False)["action"] == "resumed"
    assert terminal.resumed == [False]


def test_an_idle_agent_that_mail_retired_just_now_is_still_running(terminal, monkeypatch):
    terminal("codex", "codex", "{agent} -c 'sleep 30; :'\n:\n", retired=_now())
    time.sleep(0.3)
    monkeypatch.setitem(server._PROCESS_TREE_CACHE, "ts", 0.0)
    monkeypatch.setattr(server, "_TERMINAL_CLOSE_SECONDS", 0.3)
    assert server.do_jump(NAME, open_terminal=False)["action"] == "already_running"
    assert terminal.resumed == []


def test_many_terminals_that_close_at_different_moments_of_a_slow_check(terminal, monkeypatch):
    names = [f"Closing{i:02d}" for i in range(12)]
    _db(terminal.db, [(name, "codex", "2099-01-01T00:00:00", _now()) for name in names])
    quick = server._tmux_run
    monkeypatch.setattr(server, "_tmux_run", lambda *a, **k: (time.sleep(0.05), quick(*a, **k))[1])
    terminal.tmux(["new-session", "-d", "-s", "keeper", "sleep 60"], check=True)
    for i, name in enumerate(names):
        terminal.tmux(["new-session", "-d", "-s", name, f"/bin/bash -c 'sleep {0.3 + i * 0.05:.2f}; :'"], check=True)
    with ThreadPoolExecutor(len(names)) as pool:
        answers = list(pool.map(lambda name: server.do_jump(name, open_terminal=False), names))
    assert [answer.get("action") for answer in answers] == ["resumed"] * len(names)
    assert terminal.resumed == [False] * len(names)


@pytest.mark.parametrize("program,executable", [("dsh", "node"), ("hermes", "python3")])
def test_an_agent_that_ends_during_a_roster_read_does_not_look_like_another_launch(monkeypatch, program, executable):
    """The process list still has the agent, but its command can no longer be read."""
    session = {"session_id": "$1", "server_pid": "5", "created": 100, "pane_pid": 10}
    tree = ({10: "bash", 11: executable}, {10: [11]})
    monkeypatch.setattr(server, "_NATIVE_COMMAND_CACHE", {11: (time.monotonic(), None)})
    assert server._agent_process_alive(10, tree, program) is None
    assert server._action_launch_fields(session, program, tree) is None
    # A terminal without the agent keeps its own launch.
    assert server._action_launch_fields(session, program, ({10: "bash"}, {}))[4] == 10
