#!/usr/bin/env python3
"""EXIT must reach the agent even when a shell wrapper is the pane's leader.

`#{pane_current_command}` names the foreground process-group leader. Under a
`bash -lc '… codex …'` wrapper (Linux / WSL2, no job control) that leader is
"bash" while Codex is alive, and do_exit took its zombie-shell branch: it typed
a bare `exit` into Codex, which ignored it (SandyTuring, WSL2, 2026-09-07). The
fix walks the pane's descendants; these pin both the walk and the branch.
"""
from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import shlex
import shutil
import subprocess
import sys
import time

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SERVER = ROOT / "dashboard" / "server.py"


def _load_server():
    backup = dict(os.environ)
    os.environ.setdefault("AGENTSTACK_TERMINAL", "none")
    try:
        spec = importlib.util.spec_from_file_location(
            f"agentstack_server_exit_test_{id(SERVER)}", SERVER
        )
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        module_name = spec.name
        previous = sys.modules.get(module_name)
        sys.modules[module_name] = module
        try:
            spec.loader.exec_module(module)
            return module
        finally:
            if previous is None:
                sys.modules.pop(module_name, None)
            else:
                sys.modules[module_name] = previous
    finally:
        os.environ.clear()
        os.environ.update(backup)


# pane pid 4237 is a bash wrapper; node (codex) is its child, codex a grandchild.
_WSL_TREE = (
    "4237 913 bash\n"
    "4249 4237 node\n"
    "4263 4249 codex\n"
    "5000 1 unrelated\n"
)
_ZOMBIE_TREE = (
    "4237 913 bash\n"
    "5000 1 node\n"      # a node that is NOT under the pane must not count
)
_MAC_TREE = (
    "800 1 zsh\n"
    "801 800 /Applications/Claude.app/Contents/MacOS/claude\n"
)


@pytest.mark.parametrize("stage", ["environment", "provider_pid", "command", "shell_pid"])
def test_exit_refuses_a_disappearing_pane_without_input(monkeypatch, stage):
    server = _load_server()
    native = stage in ("environment", "provider_pid")
    category = "finished" if stage == "shell_pid" else "agent"
    monkeypatch.setattr(server, "lookup_agent", lambda name: {"category": category})
    monkeypatch.setattr(server, "_has_session", lambda name: True)
    monkeypatch.setattr(server, "_agent_program", lambda name: "antigravity" if native else "claude-code")
    monkeypatch.setattr(server, "_tmux", lambda args: "FixtureWorker|11|22|%3")
    reason = "TMUX_TARGET_UNAVAILABLE"

    def probe(args, **kwargs):
        if args[0] == "show-environment" and stage == "provider_pid":
            value = "1" if args[-1] == "AGENTSTACK_RESERVED_IDENTITY" else "0"
            return subprocess.CompletedProcess(args, 0, f"{args[-1]}={value}")
        if args[-1] == "#{pane_current_command}" and stage == "shell_pid":
            return subprocess.CompletedProcess(args, 0, "bash")
        assert args[0] in ("show-environment", "display-message")
        raise RuntimeError(reason)

    monkeypatch.setattr(server, "_tmux_run", probe)
    assert server.do_exit("FixtureWorker") == {"ok": False, "error": reason}
    reason = "TMUX_SOCKET_CHANGED"
    with pytest.raises(RuntimeError, match=reason):
        server.do_exit("FixtureWorker")


def test_descendant_walk_finds_the_agent_under_a_wrapper_shell():
    server = _load_server()
    assert server._pane_agent_process("x", ps_output=_WSL_TREE) == "node"
    assert server._pane_agent_process("x", ps_output=_MAC_TREE) == "claude"
    assert server._pane_agent_process("x", ps_output=_ZOMBIE_TREE) == ""


def _run_exit(monkeypatch, server, pane_cmd, tree, category, **terminal_options):
    from _exit_terminal import ExitTerminal
    terminal = ExitTerminal(monkeypatch, server, "SandyTuring", pane_command=pane_cmd, **terminal_options)
    original = server._pane_agent_process
    monkeypatch.setattr(server, "_pane_agent_process", lambda pane: original(pane, tree))
    monkeypatch.setattr(server, "lookup_agent", lambda _: {"category": category, "attached": False})
    return server.do_exit("SandyTuring"), terminal.mutations


def test_exit_sends_slash_exit_to_codex_behind_a_bash_wrapper(monkeypatch):
    server = _load_server()
    result, sent = _run_exit(monkeypatch, server, "bash", _WSL_TREE, "agent")
    assert result["ok"], result
    assert "exit-sent" in result["actions"] and "shell-exit-sent" not in result["actions"], result
    assert sent == [("paste", "/exit"), ("send-keys", "-t", "%41", "C-m")]


@pytest.mark.parametrize(('value', 'expected'), [
    ('3.6', False), ('3.7c', False), ('3.6a', False),
    ('3.8', True), ('3.8-rc', True), ('next-3.9', True), ('tmux 3.10', True),
    ('3.8.1', True), ('unknown-2', None), ('3', None), ('unknown', None), ('', None),
])
def test_tmux_version_comparison_uses_the_numeric_part(value, expected):
    server = _load_server()
    runtime = server._runtime_tmux_api()
    assert runtime["tmux_version_at_least_38"](value) is expected


def test_exit_explains_tmux_38_requirement_before_pasting(monkeypatch, caplog):
    server = _load_server()
    runtime = server._runtime_tmux_api()
    result, sent = _run_exit(monkeypatch, server, "bash", _WSL_TREE, "agent",
                             empty_generation_after=0, version="3.6")
    assert not result["ok"]
    assert result["error"] == runtime["EXIT_NEEDS_TMUX_38"]
    assert "reason=completion_generation_unavailable" in caplog.text
    assert sent == []


def test_exit_unknown_server_version_uses_the_unreadable_message(monkeypatch):
    server = _load_server()
    runtime = server._runtime_tmux_api()
    result, sent = _run_exit(monkeypatch, server, "bash", _WSL_TREE, "agent",
                             empty_generation_after=0, version="not-a-version")
    assert not result["ok"] and sent == []
    assert result["error"] == runtime["EXIT_GENERATION_UNREADABLE"]


@pytest.mark.parametrize('options', [
    {'empty_generation_after': 0},
    {'legacy_metadata': True},
], ids=['missing-generation', 'missing-key-state'])
def test_exit_new_tmux_without_a_generation_uses_the_unreadable_message(monkeypatch, options):
    server = _load_server()
    runtime = server._runtime_tmux_api()
    result, sent = _run_exit(monkeypatch, server, "bash", _WSL_TREE, "agent",
                             version="3.8", **options)
    assert not result["ok"] and sent == []
    assert result["error"] == runtime["EXIT_GENERATION_UNREADABLE"]


def test_exit_new_tmux_with_a_lost_generation_uses_the_unreadable_message(monkeypatch):
    # The first capture reports a generation, then it disappears. The server
    # is new, so the missing field is not evidence of an old tmux.
    server = _load_server()
    runtime = server._runtime_tmux_api()
    result, sent = _run_exit(monkeypatch, server, "bash", _WSL_TREE, "agent",
                             empty_generation_after=1, version="3.8")
    assert not result["ok"] and sent == []
    assert result["error"] == runtime["EXIT_GENERATION_UNREADABLE"]


def test_exit_transport_gap_on_new_tmux_uses_the_unreadable_message(monkeypatch):
    # The first two captures lack the generation and a later one would return
    # it. The server is 3.8, so this is an observation gap, not old tmux.
    from _exit_terminal import ExitTerminal
    server = _load_server()
    terminal = ExitTerminal(monkeypatch, server, "SandyTuring", pane_command="bash",
                            generation_missing_before=2, version="3.8")
    runtime = server._runtime_tmux_api()
    error, interrupted = runtime["submit_terminal_exit"](
        lambda *args, **kwargs: terminal.command(list(args), **kwargs),
        lambda: True, "%41", interrupt_key=None)
    assert not interrupted and terminal.mutations == []
    assert error == runtime["EXIT_GENERATION_UNREADABLE"]


def test_exit_reports_tmux_38_without_a_refusal_callback(monkeypatch):
    # The cockpit/fresh-target path calls submit_terminal_exit without a
    # callback, so the generation check must not depend on on_refusal.
    from _exit_terminal import ExitTerminal
    server = _load_server()
    terminal = ExitTerminal(monkeypatch, server, "SandyTuring",
                            pane_command="bash", empty_generation_after=0, version="3.6")
    runtime = server._runtime_tmux_api()
    error, interrupted = runtime["submit_terminal_exit"](
        lambda *args, **kwargs: terminal.command(list(args), **kwargs),
        lambda: True, "%41")
    assert not interrupted and terminal.mutations == []
    assert error == runtime["EXIT_NEEDS_TMUX_38"]


def test_unavailable_exit_capture_is_reported_without_sending_keys(monkeypatch, tmp_path, caplog):
    server = _load_server()
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    result, sent = _run_exit(monkeypatch, server, "bash", _WSL_TREE, "agent", fail_capture=True)
    runtime = server._runtime_tmux_api()
    assert not result["ok"] and not sent
    assert result["error"] == runtime["EXIT_INPUT_UNCONFIRMED"]
    assert "Exit refused session=SandyTuring reason=input_not_found frame unavailable" in caplog.text
    assert not list(tmp_path.rglob("*.ansi"))


# What a person reads when Exit is refused, written out so a changed sentence fails here.
VIEW_OPEN = "A status or selection screen is open. Close it manually (Esc), then try Exit again."
DRAFT_PRESENT = "An unsent input is still present. Save or clear it manually, then try Exit again."
APPROVAL_WAITING = ("An approval or question is waiting for your response. "
                    "Review it in the terminal, then try Exit again.")
UNKNOWN_REASON = ("Cannot confirm an empty agent input (reason unknown). Check the terminal, "
                  "then try Exit again only when the input is empty.")


@pytest.mark.parametrize(("screen", "expected"), [
    (("› /status\n? for shortcuts\n", 0, 2), DRAFT_PRESENT),
    (("› /status\n\n  >_ Session status                 v0.177.1\n"
      "  Overview   Configuration   Session\n  Model: fixture\n"
      "  Context window: fixture\n"
      "  ←/→ tabs · ↑/↓/j/k select · c copy all · esc close\n", 6, 1),
     VIEW_OPEN),
    (("Would you like to run the following command?\n"
      "  $ printf fixture\n› 1. Yes, proceed (y)\n"
      "  2. No, and tell Codex what to do differently (esc)\n"
      "  Press enter to confirm or esc to cancel\n", 4, 1),
     APPROVAL_WAITING),
    (("Select Model and Effort\n› 1. fixture\nenter select · esc back\n", 1, 1),
     VIEW_OPEN),
    (("Unknown screen\n", 0, 0), UNKNOWN_REASON),
    # Codex marks the choice of a numbered menu like its input row.
    (("  Choose a fixture\n\n  1. First\n› 2. Second\n\n  enter default · s session · esc back\n", 5, 38), VIEW_OPEN),
    (("› 1. first\n  2. second\n\n? for shortcuts\n", 1, 11), DRAFT_PRESENT),
])
def test_exit_explains_captured_refusal_without_sending_keys(monkeypatch, screen, expected):
    server = _load_server()
    result, sent = _run_exit(monkeypatch, server, "bash", _WSL_TREE, "agent", screen=screen)
    assert not result["ok"] and sent == []
    assert result["error"] == expected, result


def test_exit_model_picker_diagnostic_requires_current_complete_menu():
    from types import SimpleNamespace
    runtime = _load_server()._runtime_tmux_api()
    view = SimpleNamespace(slash_view=False, editor=False)
    diagnostic = runtime["exit_input_diagnostic"]
    picker = ["Select a model", "> 1. Model A", "2. Model B",
              "Enter to select · Esc to cancel"]
    assert diagnostic(view, picker, lambda _: "ask") == VIEW_OPEN
    for screen in (picker[1:], picker[:-1], picker + ["› "],
                   [picker[0], picker[1], picker[-1]],
                   [picker[0], "1. Model A", picker[2], picker[-1]]):
        assert diagnostic(view, screen, lambda _: None) is None


def test_exit_keeps_slash_exit_for_a_live_agent_the_classifier_called_finished(monkeypatch):
    # #19 made the "finished" category authoritative for Codex, but Claude is
    # still classified from pane_current_command + title glyph, and every
    # Claude session on macOS is `zsh > claude`. A glyph-less live Claude
    # reaches do_exit as "finished"; the descendant walk must still see the
    # agent below the shell and send /exit instead of typing `exit` into it.
    server = _load_server()
    live_mac_tree = "4237 913 zsh\n4250 4237 claude\n5000 1 unrelated\n"
    result, sent = _run_exit(monkeypatch, server, "zsh", live_mac_tree, "finished", editor="claude")
    assert result["ok"], result
    assert "wrapper-shell:zsh>claude" in result["actions"], result
    assert "exit-sent" in result["actions"] and "shell-exit-sent" not in result["actions"], result
    assert sent == [("paste", "/exit"), ("send-keys", "-t", "%41", "C-m")]


def test_exit_leaves_a_finished_shell_for_the_operator(monkeypatch):
    server = _load_server()
    result, sent = _run_exit(monkeypatch, server, "bash", _ZOMBIE_TREE, "finished")
    assert result["ok"] is False
    assert "remaining shell" in result["error"]
    assert not sent


def test_refused_exit_diagnostics_are_private_and_keep_three_frames(monkeypatch, tmp_path, caplog):
    server = _load_server()
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    for index in range(4):
        server._write_exit_refusal_frame("ExitProbe", "completion_unverified", {
            "pane": "%41", "width": 80, "height": 24, "cursor_x": 6, "cursor_y": 17,
            "ansi": f"\x1b[31mfixture private draft {index}\x1b[0m",
        })
    directory = tmp_path / "child-agents/ExitProbe.exit-refusals"
    files = sorted(directory.glob("*.ansi"))
    assert directory.stat().st_mode & 0o777 == 0o700
    assert len(files) == 3 and all(path.stat().st_mode & 0o777 == 0o600 for path in files)
    metadata, ansi = files[-1].read_bytes().split(b"\n", 1)
    assert json.loads(metadata) == dict(
        pane="%41", width=80, height=24, cursor_x=6, cursor_y=17,
        reason="completion_unverified", truncated=False,
        harness=None, redaction="full-private")
    assert ansi == b"\x1b[31mfixture private draft 3\x1b[0m"
    assert f"reason=completion_unverified frame={files[-1]}" in caplog.text
    assert "fixture private draft" not in caplog.text


def test_pane_failure_metadata_keeps_geometry_and_harness(monkeypatch, tmp_path):
    server = _load_server()
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    server._write_pane_failure_frame(
        "ExitProbe", "completion_unverified",
        {"pane": "%41", "width": 30, "height": 24, "cursor_x": 11, "cursor_y": 4,
         "pane_in_mode": 0, "ansi": "  ⌸ ❯ /exit"},
        harness="dsh")
    evidence = next((tmp_path / "child-agents/ExitProbe.exit-refusals").glob("*.ansi"))
    metadata = json.loads(evidence.read_bytes().split(b"\n", 1)[0])
    assert metadata == {"pane": "%41", "width": 30, "height": 24, "cursor_x": 11,
                        "cursor_y": 4, "pane_in_mode": 0, "reason": "completion_unverified",
                        "truncated": False, "harness": "dsh", "redaction": "full-private"}


@pytest.mark.skipif(shutil.which("tmux") is None, reason="requires tmux")
@pytest.mark.parametrize("screen", ["model", "approval", "composer", "hermes", "hermes-wrong", "hermes-edited"])
def test_exit_keys_on_a_private_tmux_server(monkeypatch, tmp_path, screen):
    # Keep the Unix socket path below the platform limit even under xdist.
    import tempfile

    server = _load_server()
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    received = tmp_path / "input"
    tui = r"""
import os, pathlib, sys, tty
capture, screen = pathlib.Path(sys.argv[1]), sys.argv[2]
tty.setraw(0)
options = {
    "model": "Select a model\r\n> 1. Gemini 4 Neon\r\n  2. Gemini 4 Flash\r\nEnter to select · Esc to cancel",
    "approval": "Do you want to make this edit to demo.txt?\r\n❯ 1. Yes\r\n  2. No\r\nEsc to cancel",
    "composer": "› ",
}
draft = ""
def show_hermes():
    menu = ""
    if draft.startswith("/"):
        candidate = "/exit-other" if screen == "hermes-wrong" else "/exit"
        menu = f"\r\n\x1b[48;5;234m {candidate} description...\x1b[0m"
    text = " ☤ fixture-model · 42s\r\n" + "─" * 46 + "\r\n❯ " + draft + menu
    os.write(1, (f"\x1b[2J\x1b[H{text}\x1b[3;{3 + len(draft)}H").encode())

os.write(1, b"\x1b[?2004h")
if screen.startswith("hermes"):
    show_hermes()
else:
    os.write(1, options[screen].encode())
if screen == "composer":
    os.write(1, b"\r\n? for shortcuts\x1b[1;3H")
capture.touch()
while True:
    data = os.read(0, 4096)
    if not data:
        break
    with capture.open("ab") as output:
        output.write(data)
    if screen == "composer":
        if b"\r" in data:
            os.write(1, b"\x1b[1;3H\x1b[K")
        else:
            os.write(1, data.replace(b"\x1b[200~", b"").replace(b"\x1b[201~", b""))
    elif screen.startswith("hermes"):
        if b"\r" in data:
            draft = ""
        elif b"\x7f" in data:
            draft = draft[:-data.count(b"\x7f")]
        else:
            draft += data.replace(b"\x1b[200~", b"").replace(b"\x1b[201~", b"").decode()
            if screen == "hermes-edited" and draft == "/exit":
                draft += " user draft"
        show_hermes()
"""
    with tempfile.TemporaryDirectory(prefix="exit-test-", dir=pathlib.Path("/tmp").resolve()) as directory:
        tmux = ["tmux", "-S", str(pathlib.Path(directory) / "s"), "-f", "/dev/null"]
        env = {k: v for k, v in os.environ.items() if k not in {"TMUX", "TMUX_PANE", "LC_ALL"}}
        env["LC_CTYPE"] = "C.UTF-8"
        subprocess.run([*tmux, "new-session", "-d", "-s", "ExitProbe", "-x", "46" if screen.startswith("hermes") else "80", "-y", "27",
                        shlex.join([sys.executable, "-I", "-c", tui, str(received), screen])],
                       env=env, check=True, capture_output=True, text=True, timeout=5)
        try:
            api = server._runtime_tmux_api()
            transport = api["Transport"](pathlib.Path(directory) / "s")
            generation = transport.command("display-message", "-p", "-t", "ExitProbe",
                                           "#{pane_output_generation}")
            generation.check_returncode()
            generation_available = bool(generation.stdout.strip())
            server_version = transport.command("display-message", "-p", "-t", "ExitProbe",
                                               "#{version}")
            server_version.check_returncode()
            old_tmux = api["tmux_version_at_least_38"](server_version.stdout) is False
            generation_refusal = (api["EXIT_NEEDS_TMUX_38"] if old_tmux
                                  else api["EXIT_GENERATION_UNREADABLE"])
            consumer = api["LegacyConsumer"](pathlib.Path(directory), transport=transport,
                                              proof_reader=lambda *a, **kw: [])
            monkeypatch.setattr(server, "_legacy_tmux_consumer", lambda: consumer)
            monkeypatch.setattr(server, "lookup_agent", lambda _: {"category": "agent", "attached": False})
            monkeypatch.setattr(server, "_agent_program", lambda _: "hermes" if screen.startswith("hermes") else "codex")
            end = time.monotonic() + 5
            while not received.exists() and time.monotonic() < end:
                time.sleep(.02)
            assert received.exists()
            result = server.do_exit("ExitProbe")
            evidence = list((tmp_path / "child-agents/ExitProbe.exit-refusals").glob("*.ansi"))
            assert len(evidence) == (0 if result["ok"] else 1)
            if screen in ("composer", "hermes", "hermes-wrong", "hermes-edited") and not generation_available:
                # Old tmux rejects before pasting: no /exit in the pane, and
                # the message names the actual requirement.
                assert not result["ok"] and result["error"] == generation_refusal, result
                assert received.read_bytes() == b""
                if evidence:
                    metadata, ansi = evidence[0].read_bytes().split(b"\n", 1)
                    observed = json.loads(metadata)
                    assert observed["height"] == 27 and observed["width"] == (
                        46 if screen.startswith("hermes") else 80)
                    assert observed["reason"] == "completion_generation_unavailable"
                return
            if evidence:
                metadata, ansi = evidence[0].read_bytes().split(b"\n", 1)
                observed = json.loads(metadata)
                assert observed["height"] == 27 and observed["width"] == (46 if screen.startswith("hermes") else 80)
                if screen == "hermes-wrong":
                    assert b"/exit-other" in ansi and observed["reason"] == "completion_mismatch"
            if screen in ("composer", "hermes"):
                assert result["ok"], result
                assert received.read_bytes() == b"\x1b[200~/exit\x1b[201~\r"
            elif screen in ("hermes-wrong", "hermes-edited"):
                assert result["error"] == api["EXIT_COMMAND_UNCONFIRMED"], result
                restored = screen == "hermes-wrong"
                keys = b"\x7f" * 5 if restored else b""
                assert received.read_bytes() == b"\x1b[200~/exit\x1b[201~" + keys
                capture = subprocess.run([*tmux, "capture-pane", "-p", "-t", "ExitProbe"],
                                         env=env, check=True, capture_output=True, text=True, timeout=5)
                assert ("❯ /exit user draft" in capture.stdout) is (screen == "hermes-edited")
                assert ("/exit" in capture.stdout) is not restored
            else:
                expected = APPROVAL_WAITING if screen == "approval" else VIEW_OPEN
                assert result["error"] == expected, result
                assert received.read_bytes() == b""
        finally:
            subprocess.run([*tmux, "kill-server"], env=env, capture_output=True, timeout=5)


@pytest.mark.parametrize("cursor", ["draft", "menu"])
@pytest.mark.parametrize("program", ["antigravity", "claude-code"])
def test_a_draft_beside_a_limit_screen_does_not_stop_exit(monkeypatch, tmp_path, program, cursor):
    """The limit screen decides what Exit does, whichever refusal the captured input gave."""
    from types import SimpleNamespace
    from _exit_terminal import ExitTerminal
    from test_agy_quota_limit import REAL_QUOTA_PANE
    from test_switch_provider import MENU

    server, rule, killed = _load_server(), "─" * 60, []
    agy = program == "antigravity"
    limit = REAL_QUOTA_PANE[REAL_QUOTA_PANE.index("Antigravity CLI"):] if agy else MENU + "\n"
    screen = f"{rule}\n{'>' if agy else '❯'} keep this draft\n{rule}\n{limit}"
    choice = next(row for row, line in enumerate(screen.splitlines())
                  if row > 2 and line.strip().startswith((">", "❯")))
    terminal = ExitTerminal(monkeypatch, server, "FixtureHelium", editor="agy" if agy else "claude",
                            screen=(screen, 1 if cursor == "draft" else choice, 2))
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(server.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(server, "lookup_agent", lambda _: {"category": "agent", "attached": False})
    monkeypatch.setattr(server, "_agent_program", lambda _: program)
    monkeypatch.setattr(server, "_tmux_session_env", lambda *_: "1")
    monkeypatch.setattr(server, "_fresh_agent_process_pid", lambda *_: 73010)
    monkeypatch.setattr(server, "os", SimpleNamespace(**{
        **vars(server.os), "kill": lambda pid, number: killed.append((pid, number))}))

    result = server.do_exit("FixtureHelium")

    assert result["ok"], result
    if agy:
        assert result["actions"] == ["quota-limit", "terminate-sent"] and [pid for pid, _ in killed] == [73010]
        assert terminal.mutations == []
    else:
        assert terminal.mutations[0] == ("send-keys", "-t", "%41", "Escape")
        assert terminal.mutations[1] == ("paste", "/exit") and not killed


# Codex 0.179 opens these by itself. Words and layout are from its own snapshot tests.
CODEX_LIMIT_MENUS = ["""  Usage limit reached
  Request a limit increase from your owner to continue using codex. Request
  increase?


  1. Yes (y)
› 2. No (default) (n)

  enter select · esc back
""", """  You've reached your workspace credit limit
  Your workspace is out of credits. Ask your workspace owner to add more. Notify
  owner?


  1. Yes (y)
› 2. No (default) (n)

  enter select · esc back
""", """  Approaching rate limits
  Switch to gpt-6-luna for lower credit usage?


› 1. Switch to gpt-6-luna                   Fast and affordable model for easier
                                            tasks.
  2. Keep current model
  3. Keep current model (never show again)  Hide future rate limit reminders
                                            about switching models

  enter select · esc back
"""]
CODEX_DRAFT = "› keep this draft\n? for shortcuts\n"
ESCAPE = ("send-keys", "-t", "%41", "Escape")


def _codex_exit(monkeypatch, screen, row, **options):
    server = _load_server()
    monkeypatch.setattr(server, "_agent_program", lambda _: "codex-cli")
    monkeypatch.setattr(server.time, "sleep", lambda _seconds: None)
    return _run_exit(monkeypatch, server, "bash", _WSL_TREE, "agent", screen=(screen, row, 17), **options)


@pytest.mark.parametrize("menu", CODEX_LIMIT_MENUS, ids=["usage", "credits", "near-limit"])
def test_exit_closes_the_limit_menu_that_codex_opened(monkeypatch, menu):
    result, sent = _codex_exit(monkeypatch, menu, menu.count("\n") - 1)
    assert result["ok"], result
    assert sent == [ESCAPE, ("paste", "/exit"), ("send-keys", "-t", "%41", "C-m")]


@pytest.mark.parametrize(("left", "row", "expected"), [
    (CODEX_DRAFT, 0, DRAFT_PRESENT),        # It was behind the menu.
    (CODEX_LIMIT_MENUS[0], 8, VIEW_OPEN),   # The menu did not close.
], ids=["draft", "menu"])
def test_exit_presses_escape_once_and_keeps_what_the_limit_menu_left(monkeypatch, left, row, expected):
    result, sent = _codex_exit(monkeypatch, CODEX_LIMIT_MENUS[0], 8, after_interrupt=(left, row, 17))
    assert result == {"ok": False, "error": expected} and sent == [ESCAPE]


@pytest.mark.parametrize("menu", CODEX_LIMIT_MENUS, ids=["usage", "credits", "near-limit"])
def test_exit_ignores_the_words_of_a_limit_menu_elsewhere(monkeypatch, menu):
    quoted = "".join("  " + row for row in menu.splitlines(True))
    draft = "› " + "\n  ".join(row.strip() for row in menu.splitlines()) + "\n"  # It holds the words.
    for screen, row in ((menu + "\n" + CODEX_DRAFT, menu.count("\n") + 1),
                        ("• It said:\n\n" + quoted + "\n" + CODEX_DRAFT, menu.count("\n") + 3),
                        (draft, menu.count("\n") - 1)):
        result, sent = _codex_exit(monkeypatch, screen, row)
        assert result == {"ok": False, "error": DRAFT_PRESENT} and sent == []
