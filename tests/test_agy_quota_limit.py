"""Antigravity CLI quota-limit screen detection, reporting, and exit cleanup."""
from __future__ import annotations

import os
import pathlib
import runpy
import signal
import subprocess
from types import SimpleNamespace

import pytest

from dashboard import human_wait, server, spawn_failure
from hooks import gemini_interactive as agy

ROOT = pathlib.Path(__file__).resolve().parents[1]
GEMINI_SPAWN = ROOT / "hooks" / "spawn_gemini_preregistered.sh"
IDENTITY = "FixtureAgy|$1|1|2"

QUOTA_SCREEN = (
    "Antigravity CLI quota limit reached\n"
    "Quota limit reached (Google AI Ultra) … Wait until quota resets 11:25 AM\n"
    "> 1. Wait until quota resets\n"
    "  2. Switch model\n"
    "↑/↓ Navigate · enter Select\n"
)

QUOTA_SCREEN_NO_RESET = (
    "Antigravity CLI quota limit reached\n"
    "Quota limit reached (Google AI Ultra)\n"
    "> 1. Retry\n"
    "  2. Exit\n"
    "↑/↓ Navigate · enter Select\n"
)

QUOTA_SCREEN_WRAPPED = (
    "Antigravity CLI quota limit reached\n"
    "Quota limit reached (Google AI Ultra) … Wait until quota resets\n"
    "11:25 AM\n"
    "↑/↓ Navigate · enter Select\n"
)


def _bash_function(name: str, path: pathlib.Path = GEMINI_SPAWN) -> str:
    text = path.read_text(encoding="utf-8")
    start = text.index(f"\n{name}() {{") + 1
    return text[start:text.index("\n}\n", start) + 3]


def _capture_exit_kills(monkeypatch, killed) -> None:
    monkeypatch.setattr(server, "os", SimpleNamespace(**{
        **vars(server.os), "kill": lambda pid, sig: killed.append((pid, sig)),
    }))


def test_terminal_state_detects_quota_screen_and_reset_time() -> None:
    api = runpy.run_path(str(ROOT / "dashboard" / "terminal_state.py"))
    detect = api["agy_quota_limit"]
    assert detect(QUOTA_SCREEN) == {"reset": "11:25 AM"}
    assert detect(QUOTA_SCREEN_NO_RESET) == {"reset": ""}
    assert detect(QUOTA_SCREEN_WRAPPED) == {"reset": "11:25 AM"}
    assert detect("\x1b[1;31m" + QUOTA_SCREEN + "\x1b[0m") == {"reset": "11:25 AM"}


@pytest.mark.parametrize("screen", [
    "? for shortcuts  Gemini 4 Helium · high\n",
    "MCP Servers\n✓ orrery-mail  Tools: send_message\nKeyboard: ↑/↓ Navigate  esc Exit\n",
    "```\n" + QUOTA_SCREEN + "```\n",
    QUOTA_SCREEN + "────────────────────────────────\n>\n────────────────────────────────\n? for shortcuts\n",
    QUOTA_SCREEN + "esc to interrupt  auto · Gemini 4 Helium · high\n",
    "Quota limit reached is mentioned in docs.\n",
])
def test_terminal_state_ignores_non_modal_or_normal_screens(screen: str) -> None:
    api = runpy.run_path(str(ROOT / "dashboard" / "terminal_state.py"))
    assert api["agy_quota_limit"](screen) is None


def test_spawn_failure_parses_quota_limit_and_validates_reset() -> None:
    fields = spawn_failure.from_log("[launch-failure] code=quota_limit cli=Antigravity reset=11:25_AM")
    assert fields == {"code": "quota_limit", "cli": "Antigravity", "reset": "11:25 AM"}
    failure = spawn_failure.describe({"ok": False, "error": "spawn launcher exited with status 1",
                                      "launch_failure": fields})
    assert failure["code"] == "quota_limit"
    assert failure["stage"] == "startup"
    assert failure["reset"] == "11:25 AM"
    assert failure["text"] == "Antigravity hit its quota limit (resets 11:25 AM)."
    assert spawn_failure.public(failure)["text"] == failure["text"]

    no_reset = spawn_failure.describe({
        "launch_failure": spawn_failure.from_log("[launch-failure] code=quota_limit cli=Antigravity")
    })
    assert no_reset["code"] == "quota_limit"
    assert no_reset["text"] == "Antigravity hit its quota limit."
    assert "reset" not in no_reset

    unsafe = spawn_failure.from_log(
        "[launch-failure] code=quota_limit cli=Antigravity reset=/fixture/private"
    )
    assert unsafe == {"code": "quota_limit", "cli": "Antigravity"}
    assert "reset" not in spawn_failure.describe({"launch_failure": unsafe})


@pytest.mark.parametrize("stage", ["opening", "confirming"])
def test_first_task_fails_fast_on_quota_limit_screen(monkeypatch, tmp_path, stage: str) -> None:
    menu, task, receipt = tmp_path / "menu", tmp_path / "task", tmp_path / "acknowledged"
    clock = [0.0]
    if stage == "opening":
        screens = iter([QUOTA_SCREEN])
    else:
        screens = iter([
            "? for shortcuts  Gemini 4 Helium · high",
            "MCP Servers\n✓ orrery-mail  Tools: send_message\nKeyboard: ↑/↓ Navigate  esc Exit",
            "MCP Servers\n✓ orrery-mail  Tools: send_message\nKeyboard: ↑/↓ Navigate  esc Exit",
            "? for shortcuts  Gemini 4 Helium · high",
            QUOTA_SCREEN,
        ])

    def tmux(argv, **kwargs):
        operation = argv[1] if argv[0] == "tmux" else argv[2]
        if operation == "display-message":
            return SimpleNamespace(returncode=0, stdout=IDENTITY)
        if operation == "capture-pane":
            return SimpleNamespace(returncode=0, stdout=next(screens, QUOTA_SCREEN))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(agy.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(agy.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    monkeypatch.setattr(agy.subprocess, "run", tmux)
    with pytest.raises(ValueError, match=r"Antigravity CLI quota limit reached \(resets 11:25 AM\)\."):
        agy._deliver_first_task(
            SimpleNamespace(poll=lambda: None), "%4", IDENTITY,
            task, menu, receipt, {"orrery-mail"}, 45.0,
        )
    assert clock[0] < 2.0


@pytest.mark.parametrize(("ready_text", "expected"), [
    ("Antigravity CLI quota limit reached (resets 11:25 AM).",
     {"code": "quota_limit", "cli": "Antigravity", "reset": "11:25 AM"}),
    ("Antigravity CLI quota limit reached.",
     {"code": "quota_limit", "cli": "Antigravity"}),
])
def test_gemini_spawn_script_emits_quota_limit_launch_failure(ready_text: str, expected: dict) -> None:
    template = GEMINI_SPAWN.read_text(encoding="utf-8")
    start = template.index('if [[ "$INTERACTIVE" == 1 ]]; then\n  identity=')
    readiness = template[start:template.index('\nmkdir -p "$(dirname "$MANAGED_FILE")"', start)]
    script = (
        "LAUNCH_NOTE='' INTERACTIVE=1 CHILD_NAME=FixtureChild RUNTIME_DIR=/fixture\n"
        "PYTHON_BIN=check_ready INTERACTIVE_HELPER=fixture PROG=fixture\n"
        "tmux() { echo fixture; }\n"
        'check_ready() { printf "%s\\n" "$READY_TEXT"; return 2; }\n'
        + _bash_function("report_start_failure")
        + readiness
    )
    done = subprocess.run(
        ["/bin/bash", "-eu", "-c", script],
        env={**os.environ, "READY_TEXT": ready_text},
        capture_output=True, text=True, timeout=5,
    )
    assert done.returncode == 1
    assert spawn_failure.from_log(done.stderr) == expected


def test_human_wait_reports_quota_limit_once_with_reset_time(tmp_path) -> None:
    evidence = human_wait.observe(QUOTA_SCREEN, "agy", "wait")
    assert isinstance(evidence, human_wait.Screen)
    assert evidence.kind == "quota_limit"
    assert human_wait.choice_wait(evidence) is True

    sent = []
    monitor = human_wait.Monitor(
        tmp_path / "human-waits.json",
        lambda row, screen: sent.append(screen.message(row["name"])) or "sent",
    )
    sample = {
        "name": "FixtureHelium",
        "program": "antigravity",
        "agent_id": 7,
        "project_key": "/fixture",
        "generation": "101:$1:17:23",
        "parent": "FixtureParent",
        "human_wait": evidence,
    }
    for capture in (0, 10, 20, 30, 40):
        monitor.tick([{**sample, "capture_id": capture}])
    assert len(sent) == 1
    subject, body = sent[0]
    assert "quota_limit" in subject
    assert "Antigravity CLI quota limit reached" in body
    assert "11:25 AM" in body


def test_do_exit_terminates_interactive_antigravity_at_quota_screen(monkeypatch, tmp_path) -> None:
    from _exit_terminal import ExitTerminal

    killed: list[tuple[int, signal.Signals]] = []
    terminal = ExitTerminal(
        monkeypatch, server, "FixtureHelium", editor="agy",
        screen=(QUOTA_SCREEN, 2, 0),
    )
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(server, "lookup_agent", lambda _: {"category": "agent", "attached": False})
    monkeypatch.setattr(server, "_agent_program", lambda _: "antigravity")
    monkeypatch.setattr(server, "_tmux_session_env", lambda _s, k: "1" if k in {
        "AGENTSTACK_RESERVED_IDENTITY", "AGENTSTACK_GEMINI_INTERACTIVE"} else "")
    monkeypatch.setattr(server, "_fresh_agent_process_pid", lambda *_: 73010)
    _capture_exit_kills(monkeypatch, killed)

    result = server.do_exit("FixtureHelium")

    assert result["ok"] is True
    assert killed == [(73010, signal.SIGTERM)]
    assert "quota-limit" in result["actions"]
    assert "terminate-sent" in result["actions"]
    assert terminal.mutations == []


def test_do_exit_refuses_quota_termination_when_pid_missing(monkeypatch, tmp_path) -> None:
    from _exit_terminal import ExitTerminal

    killed: list[tuple[int, signal.Signals]] = []
    terminal = ExitTerminal(
        monkeypatch, server, "FixtureHelium", editor="agy",
        screen=(QUOTA_SCREEN, 2, 0),
    )
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(server, "lookup_agent", lambda _: {"category": "agent", "attached": False})
    monkeypatch.setattr(server, "_agent_program", lambda _: "antigravity")
    monkeypatch.setattr(server, "_tmux_session_env", lambda *_: "")
    monkeypatch.setattr(server, "_fresh_agent_process_pid", lambda *_: None)
    _capture_exit_kills(monkeypatch, killed)

    result = server.do_exit("FixtureHelium")

    assert result["ok"] is False
    assert "could not be revalidated" in result["error"]
    assert killed == []
    assert terminal.mutations == []
