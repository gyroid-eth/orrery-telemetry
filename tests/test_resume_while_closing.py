"""An exit retires the agent before its terminal closes. A resume in between must not say it is running.

The tmux server is real and has its own socket. The agent is a shell under the name of its CLI.
"""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import time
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
        _db(db, [(NAME, program, "2099-01-01T00:00:00", "2099-01-01T00:00:01" if retired else None)])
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
    start.resumed = resumed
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
