"""Telemetry contracts to preserve during the PR 3 pane submission core extraction."""

from dataclasses import replace
import itertools
import json
import os
from pathlib import Path
import re
import runpy
import stat
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from test_pane_submission_pickers import (
    FIXTURE_SOCKET, PICKERS, agy_completed_slash, agy_single_slash, capture_reply,
    effect_key, fixture_metadata,
)

LIB = Path(__file__).resolve().parents[1] / "bin/lib"
api = runpy.run_path(str(LIB / "pane_submission.py"))
RULE = "─" * 60
KEY_FORMAT = (
    "#{pane_output_generation}:#{pid}:#{pane_id}:#{pane_pid}:#{cursor_y}:#{cursor_x}"
    ":#{pane_width}:#{pane_height}:#{pane_in_mode}:#{pane_dead}:#{alternate_on}"
)


def screen(editor, lines, y, x, **options):
    return dict(meta=[str(y), "0", str(x), "1", editor], lines=lines, **options)


def reply(snapshot, args=()):
    return capture_reply(args, fixture_metadata(snapshot), snapshot["lines"],
                         width=snapshot.get("width", 60), generation=snapshot.get("generation", "10"),
                         changed=snapshot.get("changed", False))


def view(snapshot):
    metadata, *lines = reply(snapshot).splitlines()
    return api["frame"](metadata, lines, "%1")


def test_metadata_command_and_key_guard_share_the_thirteenth_field():
    fields = [
        "#{socket_path}", "#{pid}", "#{pane_id}", "#{pane_pid}", "#{cursor_y}", "#{pane_in_mode}",
        "#{cursor_x}", "#{bracket_paste_flag}", "#{pane_current_command}", "#{@orrery-agy-mcp-preparing}",
        "#{pane_width}", "#{pane_height}", KEY_FORMAT, "#{session_name}|#{session_id}|#{session_created}",
    ]
    assert api["metadata_command"]("%1") == ["display-message", "-p", "-t", "%1", "\t".join(fields)]
    observed = view(screen("agy", [RULE, "> ", RULE, "plan"], 1, 2))
    assert observed.key_state == "10:100:%1:200:1:2:60:4:0:0:0"
    assert api["observed_key_command"]("%1", observed, "Down") == [
        "if-shell", "-F", "-t", "%1", f"#{{==:{KEY_FORMAT},{observed.key_state}}}",
        "send-keys -t %1 Down", "display-message -p orrery-pane-key-state-changed",
    ]


@pytest.mark.parametrize("proof,valid", [
    ("0:100:%1:200:1:2:80:12:0:0:1", True),
    (":100:%1:200:1:2:80:12:0:0:1", True),
    ("x:100:%1:200:1:2:80:12:0:0:1", False),
])
def test_bad_proof_only_drops_key_state(proof, valid):
    rows = [RULE, "❯ ", RULE] + [""] * 9
    base = f"{FIXTURE_SOCKET}\t100\t%1\t200\t1\t0\t2\t1\tclaude"

    def decode(suffix):
        return api["frame"](base + suffix, rows, "%1")

    legacy = decode("\t1\t80\t12")
    observed = decode("\t1\t80\t12\t" + proof)
    assert observed == replace(legacy, key_state=proof if valid else None)
    assert observed.has_output_generation is (valid and not proof.startswith(":"))
    assert observed.mcp_preparing and observed.claude_viewport == (80, 12)
    assert observed.claude_notice_size == (80, 3)
    assert decode("").claude_viewport is None
    assert decode("\t1") == replace(decode(""), mcp_preparing=True)
    assert decode("\t80\t12") == replace(legacy, mcp_preparing=False)
    assert decode("\t1\t80\t11").claude_viewport == (0, 0)
    assert decode("\t1\t0\t12").claude_viewport == (0, 0)


def test_measured_dsh_exit_with_stale_cell_is_a_complete_legacy_singleton():
    path = Path(__file__).with_name("fixtures") / "pane-frames/dsh-exit-leftover-80/frame.ansi"
    header, *rows = path.read_text(encoding="utf-8").splitlines()
    meta = json.loads(header)
    assert next(row for row in rows if "commands ·" in row).endswith("e")
    snapshot = screen("dsh", rows, meta["cursor_y"], meta["cursor_x"], width=meta["width"], generation="")
    selected = view(snapshot)
    assert selected.selected_command == selected.draft == "/exit"
    assert api["ready"](selected, "/exit")

    def enter(before, after):
        return api["observed_key_command"]("%1", after, "C-m", picker_before=before, picker_text="/exit")

    guard = enter(selected, view(snapshot))
    assert guard[0] == "if-shell" and guard[5] == "send-keys -t %1 C-m"
    # Compare identical frames so only the missing key state can block Enter.
    unproven = replace(selected, key_state=None)
    assert enter(unproven, unproven) is None
    # Even a different stale cell leaves the selection intact but breaks frame equality.
    changed = view(dict(snapshot, lines=[row[:-1] + "f" if "commands ·" in row else row for row in rows]))
    assert changed.selected_command == "/exit" and enter(selected, changed) is None


# Pre-fix baselines for PR 3. Keep the current Telemetry decisions through extraction.
def test_busy_hermes_clipped_help_has_no_selection_proof():
    rows = [" ☤ fixture │ ⏱ 4s", RULE, "❯ /help", RULE]
    observed = view(screen("hermes", rows, 0, 0))
    assert observed.editor == "hermes" and observed.draft == "/help"
    assert observed.bottom_clipped and not observed.scrolled
    assert observed.hermes_busy and observed.running
    assert observed.allows_paste("/help") and not observed.allows_paste("plain text")
    assert api["completion_problem"](observed, "/help") == "completion-unverified"
    assert not api["ready"](observed, "/help")


def test_busy_hermes_help_slash_menu_is_not_misread_as_clipped_draft():
    # Exact layout from hermes slash-busy capture: busy prompt `☤ ❯ /help`
    # above the lower rule and styled `/help` menu below it.
    rows = [
        "\x1b[2;3mInitializing agent...\x1b[0m",
        "",
        "\x1b[38;5;250m\x1b[48;5;234m ☤ \x1b[1m\x1b[38;5;220mgpt-4o-mini\x1b[0m"
        "\x1b[38;5;101m\x1b[48;5;234m │ ctx -- │ [░░░░░░░░░░] -- │ 53s │ ⏲ 0s"
        "\x1b[38;5;250m \x1b[39m\x1b[49m",
        "\x1b[38;5;173m" + "─" * 112,
        "\x1b[3m\x1b[38;5;136m☤ ❯ \x1b[0m/help",
        "\x1b[38;5;173m" + "─" * 112,
        "\x1b[38;5;230m\x1b[48;5;234m /help \x1b[38;5;136m Show available commands"
        " (/help skills lists skill commands, /help <text> filters) (usage: /help [sk..."
        " \x1b[38;5;230m\x1b[48;5;238m",
    ]
    observed = view(screen("python3.14", rows, 4, 9, width=112))
    assert observed.editor == "hermes" and observed.draft == "/help"
    assert observed.selected is True and observed.selected_command == "/help"
    assert observed.hermes_busy is True
    assert observed.bottom_clipped is False and observed.scrolled is False
    assert api["completion_problem"](observed, "/help") is None
    assert api["ready"](observed, "/help")


def codex_status(row):
    """Style one status row as Codex draws it: the elapsed time is dim."""
    return re.sub(r"\(([^()•]+ • )esc( to interrupt\).*)", "\x1b[2m(\\1\x1b[0;1mesc\x1b[0;2m\\2\x1b[0m", row)


@pytest.mark.parametrize("status", [
    "• Working (3s • esc to interrupt)", "◦ Working (3s • esc to interrupt)",
    "• Working (1m 02s • esc to interrupt) · 1 background terminal running · /ps to view",
    "• Reconnecting... 3/5 (1s • esc to interrupt)",
    "• Reconnecting to server… (25h 02m 03s • esc to interrupt)",
    "• Planning the next change (12s • esc to interrupt)",
    "• Starting MCP servers (1/3): alpha, beta (2s • esc to interrupt)"])
def test_codex_status_row_is_work_but_a_quote_of_it_is_not(status):
    def running(row):
        # The error under "Reconnecting" wraps, so the row is not next to the editor.
        lines = [row, "  └ Unexpected status 503: url: ws://127.0.0.1/v1/", "    responses", "", RULE,
                 "› Ask Codex to do anything", RULE, "  GPT-6.3-Astra low · ~/work · A title"]
        observed = view(screen("codex", lines, 5, 2))
        assert observed.editor == "codex"
        return observed.running

    assert running(codex_status(status))
    # An answer: Codex dims only its bullet. Its later lines are indented.
    assert not running("\x1b[2m• \x1b[0m" + status[2:])
    assert not running("  " + status)
    assert not running("\x1b[2m• \x1b[0mThe screen showed " + status[2:])
    assert not running("  " + codex_status(status))
    assert not running(re.sub(r"\([\dhms ]+ •", "(ctrl c •", codex_status(status)))
    assert not running(status.split(" (")[0])


def test_agy_generating_spinner_sets_running():
    observed = view(screen("agy", ["⣷  Generating...", RULE, "> ", RULE, "plan"], 2, 2))
    assert observed.editor == "agy" and observed.empty and observed.running is True

    # Also verify the slash-busy agy layout with `⣾  Generating...` sets running.
    slash_busy = [
        "⣾  Generating...",
        "└ Tip: To disable tips, toggle Show Tips in /settings.",
        "─" * 112,
        "> /help",
        "─" * 112,
        "> /help  \x1b[2mShow available commands and keybindings\x1b[0m",
        "",
        "  \x1b[1m↑/↓\x1b[0m Navigate · \x1b[1menter\x1b[0m Select · \x1b[1mtab\x1b[0m Complete",
        "esc to cancel" + " " * 72 + "auto\x1b[2m · Gemini 4 Neon · high",
    ]
    busy = view(screen("agy", slash_busy, 3, 7, width=112))
    assert busy.editor == "agy" and busy.draft == "/help" and busy.selected_command == "/help"
    assert busy.running is True


def test_agy_spinner_guards_picker_navigation_and_effect(submit):
    case = next(item for item in PICKERS["agy"]["cases"] if item["case"] == "log-navigation")
    working = view(screen("bash", ["⣷  Working...", *case["view"]["lines"]], 2, 6))
    assert working.has_output_generation and working.running
    assert api["picker_key"](working, "/log") is None

    def timed(snapshot, seconds):
        return screen("bash", [f"⣷  Running command... {seconds}s", *snapshot["lines"]], 2, 6)

    # Timed spinners now set running=True, so Telemetry refuses picker navigation
    # while allow_running_agy_nav=False.
    picker = timed(case["view"], 4)
    before = view(picker)
    moved = timed(case["moves"][0], 5)
    assert before.running is True
    assert api["picker_key"](before, "/log") is None
    assert not api["picker_effect_matches"](before, view(timed(case["moves"][0], 4)), "Down")
    assert not api["picker_effect_matches"](before, view(moved), "Down")
    result, waits, effects, _ = submit("/log", picker, [("", moved)])
    assert result == "unknown" and waits == ["completion_mismatch"]
    assert effects == ["load-buffer", "paste-buffer", "delete-buffer"]

    # When running-agy navigation is opted in, the unnormalized spinner stays literal.
    core = api["_core"]
    assert core.slash_navigation_matches(before, view(timed(case["moves"][0], 4)), "Down",
                                         allow_running_agy_nav=True)
    assert not core.slash_navigation_matches(before, view(moved), "Down",
                                             allow_running_agy_nav=True)

    # Non-running picker navigation and effect matching remain intact.
    idle_before = view(case["view"])
    assert not idle_before.running
    assert api["picker_key"](idle_before, "/log") == "Down"
    assert api["picker_effect_matches"](idle_before, view(case["moves"][0]), "Down")


@pytest.mark.parametrize("preview,matches", [("A🧪   B…", True), ("A🧪 C…", False)])
def test_dsh_preview_utf16_units_and_trailing_lf(preview, matches):
    text = "A🧪\nB\n"

    def ready(lines, chars):
        card = f"\x1b[38;5;145m▸ {lines} lines・{chars} chars・{preview}・hover to peek\x1b[39m"
        dsh = view(screen("dsh", [RULE, "⌸ ❯ ", card, "", RULE], 3, 4))
        return api["ready"](dsh, text)

    # Six UTF-16 units, five code points. dsh counts the final empty row.
    assert ready(3, 6) is matches
    assert not ready(3, 5)
    assert not ready(2, 6)


def test_legacy_picker_completed_requires_the_observed_tab_separator():
    completed = agy_completed_slash(PICKERS["agy"]["before"], "/log")
    observed = view(dict(completed, generation=""))
    assert not api["ready"](observed, "/log")
    assert api["ready"](observed, "/log", picker_completed=True)
    assert not api["ready"](observed, "/logout", picker_completed=True)
    for unproven in (replace(observed, command_after_separator=False), replace(observed, key_state=None),
                     replace(observed, running=True), view(completed)):
        assert not api["ready"](unproven, "/log", picker_completed=True)


def test_both_loaders_defer_fcntl_until_lock_acquisition(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "fcntl", None)
    direct = runpy.run_path(str(LIB / "pane_submission.py"))
    runtime = runpy.run_path(str(LIB / "runtime_tmux.py"))
    cached = runtime["module_api"]("pane_submission")
    assert runtime["module_api"]("pane_submission") is cached

    socket = Mock()
    socket.resolve.return_value = socket
    socket.parent = tmp_path
    socket.lstat.return_value = SimpleNamespace(st_uid=os.getuid(), st_mode=stat.S_IFSOCK, st_dev=1, st_ino=2)
    observed = SimpleNamespace(socket=socket, server=100, pane="%1")
    flock = Mock(side_effect=[None, BlockingIOError])
    monkeypatch.setitem(sys.modules, "fcntl", SimpleNamespace(LOCK_EX=2, LOCK_NB=4, flock=flock))

    # The first owner loses admission after locking. Contention stops before admission.
    admit = Mock(return_value=False)
    reasons = []
    for loaded in (direct, cached):
        submit = loaded["submit"]
        monkeypatch.setitem(submit.__globals__, "capture", lambda command, pane: observed)
        assert submit(pytest.fail, admit, "%1", "notice", on_wait=reasons.append) == "refused"
    assert reasons == ["pane_changed", "pane_locked"]
    admit.assert_called_once_with()


@pytest.fixture
def submit(monkeypatch, tmp_path):
    """Replay captures and guarded key responses without a tmux server or real delays."""
    scope = api["submit"].__globals__
    ticks = itertools.count()
    monkeypatch.setitem(scope, "time", SimpleNamespace(monotonic=lambda: next(ticks) * .01, sleep=lambda _: None))
    monkeypatch.setitem(scope, "try_lock", lambda _: os.open(tmp_path / "pane.lock", os.O_RDWR | os.O_CREAT, 0o600))

    def run(text, echo=None, responses=(), **options):
        current = PICKERS["agy"]["before"]
        moves = iter(responses)
        effects, waits, trace = [], [], []

        def command(*args, input=None):
            nonlocal current
            action = args[0]
            if action == "display-message":
                return subprocess.CompletedProcess(args, 0, reply(current, args), "")
            output = ""
            if action == "load-buffer":
                assert input == text
            elif action == "paste-buffer":
                current = echo
            elif action == "if-shell":
                proof = reply(current).splitlines()[0].split("\t")[-1]
                assert args[4] == f"#{{==:{KEY_FORMAT},{proof}}}"
                action += " " + effect_key(args)
                output, current = next(moves, ("", None))
            else:
                assert action == "delete-buffer"
            effects.append(action)
            return subprocess.CompletedProcess(args, 0, output, "")

        result = api["submit"](command, lambda: True, "%1", text, on_wait=waits.append,
                               on_trace=lambda *event: trace.append(event), **options)
        return result, waits, effects, trace

    return run


@pytest.mark.parametrize("update,again,attempts,result,waits", [
    ({"width": 60}, False, 2, "sent", []),
    ({}, False, 2, "sent", []),
    ({}, True, 3, "sent", []),
    ({"generation": ""}, False, 1, "unknown", ["completion_generation_unavailable"]),
    ({"generation": None}, False, 1, "unknown", ["completion_generation_unavailable"]),
    ({"changed": True}, False, 1, "unknown", ["pane_changed"]),
])
def test_refused_exit_verifies_the_same_draft_and_retries(submit, update, again, attempts, result, waits):
    picker = agy_single_slash("/exit")
    resized = dict(picker, generation="11", width=61)
    resized.update(update)
    refused = "orrery-pane-key-state-changed\n"
    responses = [(refused, resized)]
    if again:
        responses.append((refused, dict(resized, width=62)))
    outcome, reasons, effects, trace = submit("/exit", picker, responses, discard_unsubmitted=True)
    assert (outcome, reasons) == (result, waits)
    assert effects == ["load-buffer", "paste-buffer", *(["if-shell C-m"] * attempts), "delete-buffer"]
    assert trace.count(("submit", "C-m:failed")) == attempts - (result == "sent")


@pytest.mark.parametrize("rows", [
    ["────────────────────", "> /exit when you are done", "────────────────────", "? for shortcuts    auto"],
    ["Do you want to run this command?", "> 1. Yes", "  2. No", "↑/↓ Navigate · enter Select"],
], ids=["person-typed", "approval"])
def test_a_refused_key_is_never_tried_on_another_draft_or_question(submit, rows):
    picker = agy_single_slash("/exit")
    changed = {"meta": ["1", "0", str(len(rows[1])), "1", "agy"], "lines": rows, "generation": "11"}
    outcome, reasons, effects, _ = submit(
        "/exit", picker, [("orrery-pane-key-state-changed\n", changed)], discard_unsubmitted=True)
    assert (outcome, reasons) == ("unknown", ["screen_changed_before_key"])
    assert effects == ["load-buffer", "paste-buffer", "if-shell C-m", "delete-buffer"]


def test_empty_pane_after_prior_enter_remains_unconfirmed(submit):
    handoff = SimpleNamespace(enter_attempted=lambda: True)
    result, waits, effects, trace = submit("notice", enter_handoff=handoff, retry_pending=True)
    assert result == "unknown" and waits == ["prior_delivery_unconfirmed"]
    assert effects == []
    assert trace == [("confirm", "empty_unconfirmed")]
