"""Antigravity's first inputs reach a real tmux pane even when an Enter is lost.

A small stand-in CLI draws Antigravity's editor, slash picker and MCP manager.
It can swallow an Enter, or keep drawing so that the guarded Enter is refused.
Nobody waits out a real time limit here: see HELPER and `person_kept_draft`.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

TMUX = shutil.which("tmux")
pytestmark = pytest.mark.skipif(TMUX is None, reason="tmux is not installed")
ROOT = Path(__file__).resolve().parents[1]
TASK = "Begin the ORRERY task 0123456789ab"

CLI = r'''
import json, os, re, select, sys, termios, time, tty
folder, fault = sys.argv[1:]
rule = "─" * 100
draft, menu, pastes, sent, dropped, busy_until = "", False, [], [], [], 0
tick = 0

def save():
    with open(folder + "/log.tmp", "w") as out:
        json.dump({"pastes": pastes, "sent": sent, "dropped": dropped, "draft": draft, "menu": menu}, out)
    os.replace(folder + "/log.tmp", folder + "/log")

def draw():
    if menu:
        rows = ["MCP Servers", "", "> ✓ orrery-mail  Tools: send_message", "",
                "Keyboard: ↑/↓ Navigate  enter Actions  esc Exit", "",
                "? for shortcuts      auto · Gemini Fixture · high"]
        caret = (len(rows), 1)
    else:
        above = [" ┃ A new model is here. " + "." * (tick % 3), " ┃ esc to dismiss", rule]
        rows = above + ["> " + draft, rule]
        caret = (len(above) + 1, 3 + len(draft))
        if draft == "/mcp":
            rows += ["> /mcp  \x1b[2mManage MCP servers\x1b[0m", "",
                     "  \x1b[1m↑/↓\x1b[0m Navigate · \x1b[1menter\x1b[0m Select · \x1b[1mtab\x1b[0m Complete"]
        rows += ["? for shortcuts      auto · Gemini Fixture · high"]
    sys.stdout.write("\x1b[?25l\x1b[H\x1b[2J" + "\r\n".join(rows) + "\x1b[%d;%dH\x1b[?25h" % caret)
    sys.stdout.flush()

def enter():
    global draft, menu
    if menu or not draft:
        return
    text = draft.strip()
    wanted = {"menu": "/mcp", "task": "Begin"}.get(fault.split("-")[-1], "?")
    if fault.startswith("drop") and text.startswith(wanted) and not dropped:
        dropped.append(text)
    elif fault.startswith("person") and text.startswith(wanted) and not dropped:
        dropped.append(text)
        draft += " and my own words"
    else:
        sent.append(text)
        draft, menu = "", text == "/mcp"
        if text.startswith("Begin"):
            open(folder + "/acknowledged", "w").close()

saved = termios.tcgetattr(0)
tty.setraw(0)
sys.stdout.write("\x1b[?2004h")
draw(); save()
pending = ""
while True:
    if select.select([0], [], [], .01)[0]:
        pending += os.read(0, 65536).decode()
        while pending:
            if match := re.match(r"\x1b\[200~(.*?)\x1b\[201~", pending, re.S):
                pastes.append(match[1])
                if not menu:
                    draft += match[1]
                wanted = {"menu": "/mcp", "task": "Begin"}.get(fault.split("-")[-1], "?")
                if fault.startswith("busy") and match[1].startswith(wanted):
                    busy_until = time.monotonic() + 1.5
                pending = pending[match.end():]
            elif pending.startswith("\x1b[200~"):
                break
            else:
                key, pending = pending[0], pending[1:]
                if key == "\r": enter()
                elif key == "\x1b": menu = False
                elif key == "\t" and draft == "/mcp": draft += " "
        draw(); save()
    elif time.monotonic() < busy_until:
        tick += 1
        draw()
'''

# The real input helper with one change: once Enter is out, three of its five
# seconds are already gone. The time to find the draft and press Enter is whole.
HELPER = r'''
import runpy, sys, time
from types import SimpleNamespace
skipped, load = 0, runpy.run_path

def run_path(path, *args, **options):
    api = load(path, *args, **options)
    if path.endswith("/pane_submission.py"):
        module = api["submit"].__globals__

        class Confirmation(module["SubmissionConfirmation"]):
            def __init__(self, *args, **options):
                global skipped
                skipped = 3
                super().__init__(*args, **options)

        module["SubmissionConfirmation"] = Confirmation
        module["time"] = SimpleNamespace(monotonic=lambda: time.monotonic() + skipped, sleep=time.sleep)
    return api

runpy.run_path = run_path
sys.argv = sys.argv[1:]
load(sys.argv[0], run_name="__main__")
'''


@pytest.fixture
def agy(monkeypatch):
    spec = importlib.util.spec_from_file_location("agy_first_input", ROOT / "hooks/gemini_interactive.py")
    module = importlib.util.module_from_spec(spec)
    monkeypatch.syspath_prepend(str(ROOT / "hooks"))
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "INPUT_RETRY_DELAY", .5)
    monkeypatch.setattr(module, "INPUT_RETRY_MARGIN", 2)
    run, module.answers = subprocess.run, []

    def helper(command, **options):
        if "submit-input" not in command:
            return run(command, **options)
        result = run([command[0], "-c", HELPER, *command[1:]], **options)
        module.answers.append(result)
        return result

    monkeypatch.setattr(module, "subprocess", SimpleNamespace(**{**vars(subprocess), "run": helper}))
    return module


@pytest.fixture
def pane(monkeypatch):
    base = "/private/tmp" if Path("/private/tmp").is_dir() else None
    with tempfile.TemporaryDirectory(prefix="ai-", dir=base) as directory:
        root = Path(directory).resolve()
        for key in list(os.environ):
            if key.startswith("AGENTSTACK_") or key in ("TMUX", "TMUX_PANE"):
                monkeypatch.delenv(key)
        monkeypatch.setenv("TMUX_TMPDIR", str(root))
        (root / "cli.py").write_text(CLI, encoding="utf-8")
        for name, text in (("menu", "/mcp"), ("task", TASK)):
            (root / name).write_text(text, encoding="utf-8")

        def tmux(*args, check=True):
            return subprocess.run([TMUX, "-L", "first-input", "-f", os.devnull, *args],
                                  capture_output=True, text=True, check=check).stdout.strip()

        def start(fault):
            command = shlex.join([sys.executable, str(root / "cli.py"), str(root), fault])
            tmux("new-session", "-d", "-x", "110", "-y", "30", "-s", "Agy", command)
            deadline = time.monotonic() + 5
            while not (root / "log").exists():
                assert time.monotonic() < deadline
                time.sleep(.02)
            target, endpoint = tmux("display-message", "-p", "-t", "=Agy:",
                                    "#{pane_id} #{socket_path},#{pid},0").split(" ", 1)
            monkeypatch.setenv("TMUX", endpoint)
            monkeypatch.setenv("TMUX_PANE", target)
            return target

        try:
            yield SimpleNamespace(root=root, start=start, tmux=tmux,
                                  log=lambda: json.loads((root / "log").read_text(encoding="utf-8")))
        finally:
            tmux("kill-server", check=False)


def deliver(agy, pane, fault, *, resume=False, poll=lambda: None):
    target = pane.start(fault)
    identity = pane.tmux("display-message", "-p", "-t", target, agy.TMUX_FORMAT)
    task, receipt = (None, None) if resume else (pane.root / "task", pane.root / "acknowledged")
    agy._deliver_first_task(SimpleNamespace(poll=poll), target, identity, task, pane.root / "menu",
                            receipt, {"orrery-mail"}, time.monotonic() + 25)


@pytest.mark.parametrize("resume", [False, True], ids=["new", "resume"])
@pytest.mark.parametrize("fault", ["none", "drop-menu", "busy-menu"])
def test_mcp_manager_opens_after_a_lost_enter(agy, pane, fault, resume):
    deliver(agy, pane, fault, resume=resume)
    time.sleep(.2)
    log = pane.log()
    assert log["sent"] == ["/mcp"] + ([] if resume else [TASK])
    assert log["pastes"] == log["sent"]  # The visible draft was sent, never pasted again.
    assert (log["draft"], log["menu"]) == ("", False)


@pytest.mark.parametrize("fault", ["drop-task", "busy-task"])
def test_first_task_is_pasted_once_when_its_enter_is_lost(agy, pane, fault):
    deliver(agy, pane, fault)
    assert pane.log()["pastes"] == pane.log()["sent"] == ["/mcp", TASK]


@pytest.mark.parametrize("fault,sent,draft", [
    ("person-menu", [], "/mcp and my own words"),
    ("person-task", ["/mcp"], TASK + " and my own words"),
])
def test_a_draft_that_a_person_changed_is_left_alone(agy, pane, fault, sent, draft):
    def person_kept_draft():
        # The input was refused twice in a row, so end the start here.
        return 0 if [answer.returncode for answer in agy.answers[-2:]] == [3, 3] else None

    with pytest.raises(ValueError, match=r"input=\S*editor_not_empty$"):
        deliver(agy, pane, fault, poll=person_kept_draft)
    assert (pane.log()["sent"], pane.log()["draft"]) == (sent, draft)


def test_a_helper_that_runs_out_of_time_is_not_a_failed_start(agy, pane, monkeypatch):
    run, stuck = agy.subprocess.run, []

    def slow_once(command, **options):
        if "submit-input" in command and not stuck:
            stuck.append(command)
            raise subprocess.TimeoutExpired(command, options["timeout"])
        return run(command, **options)

    monkeypatch.setattr(agy.subprocess, "run", slow_once)
    deliver(agy, pane, "none")
    assert stuck and pane.log()["sent"] == ["/mcp", TASK]
