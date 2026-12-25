"""Antigravity uses the shared process matcher and preserves child cleanup on EXIT."""
from __future__ import annotations

import os
import signal
import sys
from types import SimpleNamespace

import pytest

from dashboard import server


ROOT = 73000
TREE = (
    {ROOT: "bash", 73010: "agy"},
    {ROOT: [73010]},
)


def _capture_exit_kills(monkeypatch, killed) -> None:
    # os is shared with subprocess/finalizers. Replace only this module's
    # reference so unrelated cleanup keeps its original kill implementation.
    monkeypatch.setattr(server, "os", SimpleNamespace(**{
        **vars(server.os), "kill": lambda pid, sig: killed.append((pid, sig)),
    }))


def test_antigravity_process_pid_uses_shared_program_matcher() -> None:
    assert server._agent_process_pid(ROOT, TREE, "antigravity") == 73010
    assert server._agent_process_pid(ROOT, TREE, "gemini") is None


def test_dashboard_exit_interrupts_only_delegated_antigravity_runtime(monkeypatch) -> None:
    killed: list[tuple[int, signal.Signals]] = []
    sent: list[list[str]] = []

    monkeypatch.setattr(
        server,
        "lookup_agent",
        lambda name, _rows=[
            {
                "name": "GrayKepler",
                "category": "agent",
                "attached": False,
            }
        ]: next((r for r in _rows if r['name'] == name), None),
    )
    monkeypatch.setattr(server, "_has_session", lambda _name: True)
    monkeypatch.setattr(server, "_agent_program", lambda _name: "antigravity")
    monkeypatch.setattr(
        server,
        "_tmux_session_env",
        lambda _name, key: "1" if key == "AGENTSTACK_RESERVED_IDENTITY" else "",
    )
    monkeypatch.setattr(server, "_fresh_agent_process_pid", lambda *_args: 73010)
    _capture_exit_kills(monkeypatch, killed)

    class _Done:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(argv, **_kwargs):
        if argv[:2] == ["tmux", "send-keys"]:
            sent.append(argv)
        return _Done()

    monkeypatch.setattr(server.subprocess, "run", fake_run)
    from _legacy_dashboard_transport import install_legacy_transport
    install_legacy_transport(monkeypatch, None, server, fake_run)

    result = server.do_exit("GrayKepler")

    assert result["ok"] is True
    assert killed == [(73010, signal.SIGINT)]
    assert not sent
    assert "interrupt-sent" in result["actions"]
    assert "provider-headless:antigravity" in result["actions"]


def test_exit_kill_capture_rejects_shared_mock_contamination_and_extra_exit_signals(monkeypatch) -> None:
    original_os, original_kill = server.os, os.kill
    original_exit, scoped_capture = server.do_exit, _capture_exit_kills
    cleanup_signals = [(84001, signal.SIGTERM), (84002, signal.SIGTERM)]

    for mode in ("scoped", "shared-mutant", "extra-exit-signal"):
        with monkeypatch.context() as case:
            cleanup_calls: list[tuple[int, signal.Signals]] = []
            captures: list[list[tuple[int, signal.Signals]]] = []
            # A synthetic shared os keeps this control from ever replacing
            # real os.kill or sending a signal to any real process.
            cleanup_os = SimpleNamespace(**{
                **vars(original_os), "kill": lambda pid, sig: cleanup_calls.append((pid, sig)),
            })
            case.setattr(server, "os", cleanup_os)

            def capture(patch, killed):
                captures.append(killed)
                if mode == "shared-mutant":
                    # Exact old aliasing shape: external cleanup holds the
                    # same os object and therefore hits the EXIT recorder.
                    patch.setattr(server.os, "kill", lambda pid, sig: killed.append((pid, sig)))
                else:
                    scoped_capture(patch, killed)

            def exit_with_cleanup(session):
                assert os.kill is original_kill
                for pid, sig in cleanup_signals:
                    cleanup_os.kill(pid, sig)
                if mode == "extra-exit-signal":
                    server.os.kill(73010, signal.SIGTERM)
                return original_exit(session)

            case.setattr(sys.modules[__name__], "_capture_exit_kills", capture)
            case.setattr(server, "do_exit", exit_with_cleanup)
            if mode == "scoped":
                test_dashboard_exit_interrupts_only_delegated_antigravity_runtime(case)
            else:
                # Exercise the original test's full-signal assertion, not a
                # separate SIGINT-only filter or a different expected oracle.
                with pytest.raises(AssertionError):
                    test_dashboard_exit_interrupts_only_delegated_antigravity_runtime(case)
            expected = [(73010, signal.SIGINT)]
            if mode == "shared-mutant":
                expected = cleanup_signals + expected
            elif mode == "extra-exit-signal":
                expected = [(73010, signal.SIGTERM)] + expected
            assert captures == [expected]
            assert cleanup_calls == ([] if mode == "shared-mutant" else cleanup_signals)
            assert os.kill is original_kill
        assert server.os is original_os


_AGY_MODEL_PICKER = ("Select a model\n> 1. Gemini 4 Neon\n  2. Gemini 4 Flash\nEnter to select · Esc to cancel\n", 1, 2)
_CLAUDE_APPROVAL = ("Do you want to make this edit to test.txt?\n❯ 1. Yes\n  2. No\nEsc to cancel\n", 1, 2)


@pytest.mark.parametrize(("screen", "after_paste", "mutates", "error"), [
    (None, None, True, None),
    (_AGY_MODEL_PICKER, None, False, "A status or selection screen is open"),
    (_CLAUDE_APPROVAL, None, False, "An approval or question is waiting"),
    (("› user draft\n? for shortcuts\n", 0, 12), None, False, "Save or clear it manually"),
    (None, _CLAUDE_APPROVAL, True, "Cannot confirm /exit"),
])
def test_interactive_exit_requires_an_empty_composer_and_verified_command(
        monkeypatch, screen, after_paste, mutates, error):
    from _exit_terminal import ExitTerminal
    terminal = ExitTerminal(monkeypatch, server, "GrayHopper", editor="agy",
                            screen=screen, after_paste=after_paste)
    monkeypatch.setattr(server, "lookup_agent", lambda _: {"category": "agent", "attached": False})
    monkeypatch.setattr(server, "_agent_program", lambda _: "antigravity")
    monkeypatch.setattr(server, "_tmux_session_env", lambda *_: "")

    result = server.do_exit("GrayHopper")

    if error is None:
        assert result["ok"] is True
        assert "exit-sent" in result["actions"]
        assert terminal.mutations == [("paste", "/exit"), ("send-keys", "-t", "%41", "C-m")]
    else:
        assert result["ok"] is False
        assert error in result["error"]
        assert terminal.mutations == ([("paste", "/exit")] if mutates else [])


def test_antigravity_resume_fails_closed_without_claude_lookup(monkeypatch) -> None:
    monkeypatch.setattr(server, "_agent_program", lambda _name: "antigravity")

    def forbidden_lookup(_session):
        raise AssertionError("Antigravity resume must not search Claude transcripts")

    monkeypatch.setattr(server, "_transcript_path", forbidden_lookup)
    result = server.do_resume("GrayHopper")

    assert result["ok"] is False
    assert "Antigravity" in result["error"]
    assert "resume" in result["error"]


def test_antigravity_history_fails_closed_without_cross_provider_lookup(monkeypatch) -> None:
    monkeypatch.setattr(server, "_agent_program", lambda _name: "antigravity")

    def forbidden_lookup(_session):
        raise AssertionError("Antigravity history must not search another provider transcript")

    monkeypatch.setattr(server, "_transcript_path", forbidden_lookup)
    monkeypatch.setattr(server, "_codex_transcript_path", forbidden_lookup)
    result = server.history_payload("GrayHopper", 20)

    assert result["ok"] is False
    assert "Antigravity" in result["error"]
    assert "history" in result["error"]


def test_jump_preserves_finished_antigravity_shell_instead_of_resuming(monkeypatch) -> None:
    opened: list[list[str]] = []

    monkeypatch.setattr(server, "_agent_program", lambda _name: "antigravity")
    monkeypatch.setattr(server, "_terminal_adapter", lambda: "terminal")
    monkeypatch.setattr(server, "_focus_existing_terminal", lambda _name: False)
    monkeypatch.setattr(
        server,
        "lookup_agent",
        lambda name, _rows=[{"name": "GrayHopper", "category": "finished"}]: next((r for r in _rows if r['name'] == name), None),
    )

    def forbidden_resume(_session):
        raise AssertionError("finished Antigravity shell must remain attachable")

    monkeypatch.setattr(server, "do_resume", forbidden_resume)

    class _Done:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(argv, **_kwargs):
        if argv[:2] == ["tmux", "has-session"]:
            return _Done()
        if argv[:2] == ["tmux", "kill-session"]:
            raise AssertionError("finished Antigravity shell must not be killed on jump")
        raise AssertionError(f"unexpected command: {argv}")

    def fake_open(argv, title):
        opened.append(argv)
        return {"ok": True, "adapter": "terminal"}

    monkeypatch.setattr(server.subprocess, "run", fake_run)
    from _legacy_dashboard_transport import install_legacy_transport
    install_legacy_transport(monkeypatch, None, server, fake_run, sessions={"$1": "GrayHopper"})
    monkeypatch.setattr(server, "_open_terminal_tmux", fake_open)

    result = server.do_jump("GrayHopper")

    assert result["ok"] is True
    assert opened == [["tmux", "attach", "-d", "-t", "=GrayHopper"]]
