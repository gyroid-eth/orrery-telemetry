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


def test_check_reports_counts_only_and_accepts_a_redacted_row(tmp_path, capsys):
    original = tmp_path / "original.ansi"
    original.write_text(json.dumps({"pane": "%1"}) + "\n  private draft\n", encoding="utf-8")
    assert redactor.main([str(original), "--check"]) == 1
    output = capsys.readouterr().out
    assert "private" not in output
    report = json.loads(output)
    assert report["unfiltered_count"] == 2 and report["metadata_error_count"] > 0
    assert redactor.unfiltered_tokens("  private draft", set()) == ["private", "draft"]
    redacted, _ = redact("  private draft")
    assert redactor.unfiltered_tokens(redacted, set()) == []


def test_four_digit_identifiers_are_redacted_and_counted(tmp_path, capsys):
    line = "ORRERY Mail delivered the acknowledgment (message 42471) at 2026-12-01."
    redacted, _ = redact(line)
    assert "42471" not in redacted and "2026" not in redacted
    assert redactor.width(redactor.plain(line)) == redactor.width(redactor.plain(redacted))
    original = tmp_path / "original.ansi"
    original.write_text(json.dumps({"pane": "%1"}) + "\n  id 42471\n", encoding="utf-8")
    assert redactor.main([str(original), "--check"]) == 1
    output = capsys.readouterr().out
    assert "42471" not in output
    assert json.loads(output)["digit_id_count"] == 1


def test_write_drops_private_metadata_to_the_public_allowlist(tmp_path):
    frame = tmp_path / "frame.ansi"
    frame.write_text(json.dumps({
        "pane": "%428", "width": 20, "height": 3, "cursor_x": 2, "cursor_y": 1,
        "reason": "completion_unverified", "harness": "dsh", "expected": "accept",
        "pane_in_mode": 0, "reviewer": "A Person", "label_reason": "free text",
        "harness_version": "1.2.3", "redaction": "full-private",
    }) + "\n  hello\n", encoding="utf-8")
    out = tmp_path / "redacted.ansi"
    assert redactor.main([str(frame), "--write", str(out)]) == 0
    metadata = json.loads(out.read_text(encoding="utf-8").splitlines()[0])
    assert metadata == {"pane": "%1", "width": 20, "height": 3, "cursor_x": 2,
                        "cursor_y": 1, "reason": "completion_unverified", "harness": "dsh",
                        "expected": "accept", "pane_in_mode": 0,
                        "redaction": "geometry-public"}


def test_check_rejects_private_metadata_even_when_the_body_is_redacted(tmp_path, capsys):
    frame = tmp_path / "frame.ansi"
    frame.write_text(json.dumps({"pane": "%1", "width": 20, "height": 3,
                                 "cursor_x": 2, "cursor_y": 1,
                                 "reviewer": "A Person", "redaction": "geometry-public"})
                     + "\n  xxxxx\n", encoding="utf-8")
    assert redactor.main([str(frame), "--check"]) == 1
    output = capsys.readouterr().out
    assert "A Person" not in output
    assert json.loads(output)["metadata_error_count"] == 1


def test_width_change_fails_the_write(tmp_path, monkeypatch):
    frame = tmp_path / "frame.ansi"
    frame.write_text(json.dumps({"pane": "%1", "width": 20, "height": 3, "cursor_x": 2,
                                 "cursor_y": 1, "redaction": "geometry-public"}) + "\n  hello\n",
                    encoding="utf-8")
    monkeypatch.setattr(redactor, "redact_line", lambda line, keep, counts: "x")
    assert redactor.main([str(frame), "--write", str(tmp_path / "out.ansi")]) == 1


def test_a_frame_round_trip_keeps_metadata_and_line_count(tmp_path):
    frame = tmp_path / "frame.ansi"
    frame.write_text(json.dumps({"pane": "%1", "width": 20}) + "\n  hello\n  ╭─ commands · 1 items ─╮e\n",
                     encoding="utf-8")
    out = tmp_path / "redacted.ansi"
    assert redactor.main([str(frame), "--write", str(out), "--keep", "commands,items"]) == 0
    metadata, _, body = out.read_text(encoding="utf-8").partition("\n")
    assert json.loads(metadata)["pane"] == "%1"
    assert json.loads(metadata)["redaction"] == "geometry-public"
    assert len(body.splitlines()) == 2
    assert "hello" not in body and "commands" in body
