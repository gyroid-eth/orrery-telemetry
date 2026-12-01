"""The redaction tool keeps geometry and drops prose, including wide text."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load():
    spec = importlib.util.spec_from_file_location("pane_frame_redact", ROOT / "scripts/pane_frame_redact.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


redactor = load()


def redact(line, keep=()):
    counts = {"tokens": 0, "kept": 0, "redacted": 0}
    return redactor.redact_line(line, set(redactor.KEEP_DEFAULT) | set(keep), counts), counts


def test_prose_is_replaced_by_same_width_x_and_ui_words_stay():
    line = "  │ ❯ exit     Close the private session  │"
    redacted, counts = redact(line, {"exit"})
    assert redactor.width(redactor.plain(line)) == redactor.width(redactor.plain(redacted))
    assert "❯ exit" in redacted
    assert "private session" not in redacted
    assert "xxxxxxx xxxxxxx" in redacted
    assert counts["redacted"] > 0 and counts["kept"] > 0


def test_wide_text_is_measured_as_two_cells():
    line = "  日本語の会話"
    redacted, _ = redact(line)
    assert redacted == "  " + "x" * 12
    assert redactor.width(redactor.plain(line)) == redactor.width(redacted)


def test_escape_sequences_survive_and_osc8_targets_are_redacted():
    line = ("\x1b[38;5;102m前\x1b[39m  \x1b]8;;https://example.invalid/a\x1b\\click\x1b]8;;\x1b\\")
    redacted, _ = redact(line)
    assert "\x1b[38;5;102m" in redacted and "\x1b[39m" in redacted
    assert "\x1b]8;" in redacted and redacted.endswith("\x1b]8;;\x1b\\")
    assert "https://example.invalid" not in redacted
    assert "click" not in redacted
    assert redactor.width(redactor.plain(line)) == redactor.width(redactor.plain(redacted))


def test_one_stale_cell_beyond_a_corner_survives_even_after_a_color_reset():
    line = "  ╭─ commands · 1 items ─╮\x1b[39me"
    redacted, _ = redact(line, {"commands", "items"})
    assert redacted.endswith("╮\x1b[39me")


def test_check_reports_prose_and_accepts_a_redacted_row(tmp_path, capsys):
    original = tmp_path / "original.ansi"
    original.write_text(json.dumps({"pane": "%1"}) + "\n  private draft\n", encoding="utf-8")
    assert redactor.main([str(original), "--check"]) == 1
    assert "private" in capsys.readouterr().out
    assert redactor.unfiltered_tokens("  private draft", set()) == ["private", "draft"]
    redacted, _ = redact("  private draft")
    assert redactor.unfiltered_tokens(redacted, set()) == []


def test_a_frame_round_trip_keeps_metadata_and_line_count(tmp_path):
    frame = tmp_path / "frame.ansi"
    frame.write_text(json.dumps({"pane": "%1", "width": 20}) + "\n  hello\n  ╭─ commands · 1 items ─╮e\n",
                     encoding="utf-8")
    out = tmp_path / "redacted.ansi"
    assert redactor.main([str(frame), "--write", str(out), "--keep", "commands,items"]) == 0
    metadata, _, body = out.read_text(encoding="utf-8").partition("\n")
    assert json.loads(metadata)["pane"] == "%1"
    assert len(body.splitlines()) == 2
    assert "hello" not in body and "commands" in body
