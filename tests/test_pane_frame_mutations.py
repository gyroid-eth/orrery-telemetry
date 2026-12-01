"""The frame shapes that broke the parser, generated from one clean dsh frame.

The replay cases come from real screens; this matrix multiplies their edges
without another capture: width, the amount of output above the composer, the
one stale cell beyond a border, a scrollbar drawn on the border, truecolor
selection, and OSC 8 hyperlinks with both terminators.
"""
from __future__ import annotations

import runpy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
submission = runpy.run_path(str(ROOT / "bin/lib/pane_submission.py"))
# The width boundaries and the two output sizes that change the y offset.
BOUNDARIES = ((46, 0), (80, 3), (87, 10), (93, 3), (103, 10), (134, 0))
MENU_TITLE = "─ commands · 1 items "


def box(width: int, inner: str, leftover: str = "") -> str:
    return "  ╭" + inner.ljust(width - 4, "─") + "╮" + leftover


def row(width: int, inner: str, leftover: str = "") -> str:
    return "  │" + inner.ljust(width - 4) + "│" + leftover


def frame(width=80, previous=3, *, leftover="", scrollbar="", style="", osc=""):
    body = [f"    Sample output line {index:02d}" for index in range(previous)]
    if osc:
        body[0] = body[0] + osc
    menu_top = box(width, MENU_TITLE, leftover + scrollbar)
    menu_row = row(width, " ❯ exit     Close the example session")
    menu_bottom = "  ╰" + "─" * (width - 4) + "╯"
    editor_top = box(width, "─" * (width - 4), leftover if leftover else "")
    prompt = ("  ⌸ ❯ /exit").ljust(width - 1) + "⛶"
    editor_bottom = "  ╰" + "─" * (width - 4) + "╯"
    if style:
        menu_row = style + menu_row + "\x1b[0m"
    lines = body + [menu_top, menu_row, menu_bottom, editor_top, prompt, editor_bottom]
    cursor_y = previous + 4
    metadata = (f"/private/tmp/tmux-501/default\t1138\t%1\t19281\t{cursor_y}"
                f"\t0\t11\t1\tdsh")
    return metadata, lines


def view(*args, **kwargs):
    metadata, lines = frame(*args, **kwargs)
    return submission["frame"](metadata, lines, "%1")


def accepted(case):
    observed = view(**case)
    assert observed is not None and observed.editor == "dsh"
    assert observed.selected_command == "/exit"
    assert observed.draft == "/exit"
    assert submission["completion_problem"](observed, "/exit", operator=True) is None


@pytest.mark.parametrize("width, previous", BOUNDARIES)
def test_width_and_previous_output_do_not_hide_the_exit_picker(width, previous):
    accepted({"width": width, "previous": previous})


@pytest.mark.parametrize("count", (1, 2, 3))
def test_stale_cells_beyond_the_border_are_not_box_content(count):
    if "_box_edge" not in submission:
        pytest.skip("leftover-outside-box fix is on fix/dsh-exit-slash-menu")
    accepted({"leftover": "e" * count})


@pytest.mark.parametrize("scrollbar", ("━━", " ▾", "─"))
def test_border_scrollbars_are_not_box_content(scrollbar):
    if "_box_edge" not in submission:
        pytest.skip("border-scrollbar handling is on fix/dsh-exit-slash-menu")
    accepted({"scrollbar": scrollbar})


def test_truecolor_selected_row_still_selects_exit():
    accepted({"style": "\x1b[48;2;99;168;248m"})


@pytest.mark.parametrize("osc", (
    "\x1b]8;;https://example.invalid/report\x1b\\link\x1b]8;;\x1b\\",
    "\x1b]8;;https://example.invalid/report\x07link\x1b]8;;\x07",
))
def test_osc8_hyperlinks_do_not_change_the_editor(osc):
    accepted({"osc": osc})


def test_the_clean_control_frame_is_accepted():
    accepted({})
