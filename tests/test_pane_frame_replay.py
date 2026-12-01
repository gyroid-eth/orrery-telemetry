"""Replay geometry-redacted real pane frames through the production parser.

Each case is an actual dashboard refusal frame whose prose was replaced by
same-width neutral text. The case therefore keeps the width, cursor, colors,
box corners, stray cell beyond a border and OSC 8 runs that broke the parser,
without keeping any conversation. ``case.json`` records the expected view and
whether ``/exit`` should have been accepted or refused.
"""
from __future__ import annotations

import importlib.util
import json
import runpy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "tests/fixtures/pane-frames"
PARSER = ROOT / "bin/lib/pane_submission.py"
EDITORS = {"claude", "codex", "dsh", "hermes", "agy"}

submission = runpy.run_path(str(PARSER))


def spec(name):
    path = ROOT / "scripts/pane_frame_redact.py"
    module_spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    return module


redactor = spec("pane_frame_redact")


def cases():
    return sorted(path for path in CASES.glob("*/case.json"))


def load(case_path):
    case = json.loads(case_path.read_text(encoding="utf-8"))
    frame = (case_path.parent / "frame.ansi").read_text(encoding="utf-8")
    meta_line, separator, body = frame.partition("\n")
    assert separator
    metadata = json.loads(meta_line)
    return case, metadata, body.splitlines()


def metadata_line(case):
    return (f"/private/tmp/tmux-501/default\t1138\t{case['pane']}\t19281\t{case['cursor_y']}"
            f"\t0\t{case['cursor_x']}\t1\tagent")


def view(case, lines):
    return submission["frame"](metadata_line(case), lines, case["pane"])


def exit_outcome(case, lines):
    frame = view(case, lines)
    if frame is None or frame.editor not in EDITORS:
        return "refuse", "input-not-found"
    if frame.waiting:
        return "refuse", "editor-waiting"
    if frame.running:
        return "refuse", "agent-working"
    if frame.mcp_preparing:
        return "refuse", "mcp-preparing"
    if frame.draft:
        if frame.draft == "/exit":
            problem = submission["completion_problem"](frame, "/exit", operator=True)
            return ("refuse", problem.removeprefix("completion-")) if problem else (
                "accept", "exit-selected")
        return "refuse", "draft-present"
    return "accept", "empty-idle-composer"


@pytest.mark.parametrize("case_path", cases(), ids=lambda path: path.parent.name)
def test_real_frame_replays_through_the_production_parser(case_path):
    case, metadata, lines = load(case_path)
    if case.get("requires") == "leftover-outside-box" and "_box_edge" not in submission:
        pytest.skip("dsh leftover-outside-box fix is on fix/dsh-exit-slash-menu, not merged here")
    assert metadata["pane"] == case["pane"]
    assert (metadata["width"], metadata["height"]) == (case["width"], case["height"])
    assert (metadata["cursor_x"], metadata["cursor_y"]) == (case["cursor_x"], case["cursor_y"])
    assert metadata.get("redaction") == "geometry-public"

    frame = view(case, lines)
    actual = {
        "editor": None if frame is None else frame.editor,
        "draft": bool(frame and frame.draft),
        "draft_lines": len((frame.draft or "").splitlines()) if frame else 0,
        "slash": bool(frame and (frame.draft or "").startswith("/")),
        "selected": None if frame is None else frame.selected_command,
        "empty": bool(frame and frame.empty),
        "running": bool(frame and frame.running),
        "waiting": bool(frame and frame.waiting),
        "menu": bool(frame and frame.slash_picker),
        "clipped": bool(frame and frame.dsh_clipped),
        "scrolled": bool(frame and frame.scrolled),
        "mcp": bool(frame and frame.mcp_preparing),
    }
    assert actual == case["view"]
    assert exit_outcome(case, lines) == (case["expected"], case["expected_reason"])


@pytest.mark.parametrize("case_path", cases(), ids=lambda path: path.parent.name)
def test_the_public_frame_carries_no_unredacted_prose(case_path):
    case, _, lines = load(case_path)
    keep = set(case["keep"])
    leftovers = sorted({token for line in lines for token in redactor.unfiltered_tokens(line, keep)})
    assert leftovers == []
    assert case["redaction"] == "geometry-public"
    assert len(case["parser_version"]) == 12
    assert all(char in "0123456789abcdef" for char in case["parser_version"])


def test_case_ids_are_unique_and_cover_both_outcomes():
    ids = [load(path)[0]["id"] for path in cases()]
    assert len(ids) == len(set(ids))
    outcomes = {load(path)[0]["expected"] for path in cases()}
    assert outcomes == {"accept", "refuse"}
    assert len(ids) >= 8


def test_bridge_copy_is_the_same_parser_when_a_cockpit_checkout_is_given():
    import os
    root = os.environ.get("ORRERY_BRIDGE_ROOT")
    if not root:
        pytest.skip("set ORRERY_BRIDGE_ROOT to a cockpit checkout")
    bridge = Path(root) / "bridge/pane_submission.py"
    if not bridge.is_file():
        pytest.skip("cockpit checkout has no bridge/pane_submission.py")
    assert bridge.read_bytes() == PARSER.read_bytes()
