"""The shared /exit guard refuses every condition the dashboard refuses."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import runpy
import pytest

ROOT = Path(__file__).resolve().parents[1]
runtime = runpy.run_path(str(ROOT / "bin/lib/runtime_tmux.py"))
guard = runtime["terminal_exit_guard"]


def frame(**changes):
    values = {"editor": "dsh", "scrolled": False, "draft_continues": False, "running": False}
    values.update(changes)
    return SimpleNamespace(**values)


def test_a_clean_idle_editor_may_receive_exit():
    assert guard(frame(), ["  ⌸ ❯ /exit"]) is None


@pytest.mark.parametrize("view, expected", [
    (frame(editor=None), "input-not-found"),
    (frame(scrolled=True), "editor-scrolled"),
    (frame(draft_continues=True), "draft-continues"),
])
def test_geometry_refusals(view, expected):
    assert guard(view, [""]) == expected


def test_modal_and_activity_refusals():
    assert guard(frame(), [""], modal_activity=lambda plain: "question") == "modal-open"
    assert guard(frame(), [""], activity=lambda text: "ask") == "agent-waiting"
    assert guard(frame(), [""], activity=lambda text: "question") == "agent-waiting"
    assert guard(frame(), [""], activity=lambda text: "work") == "agent-working"


def test_a_running_turn_may_only_be_interrupted_once_before_exit():
    busy = frame(running=True)
    assert guard(busy, [""], interrupt_key="Escape", prepared=False) is None
    assert guard(busy, [""], interrupt_key="Escape", prepared=True) == "agent-working"
    assert guard(busy, [""]) == "agent-working"
