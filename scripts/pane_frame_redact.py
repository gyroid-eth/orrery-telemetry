#!/usr/bin/env python3
"""Measure or geometrically redact a captured pane frame.

A frame file is one JSON metadata line followed by ANSI screen rows, exactly
like the private ``*.exit-refusals/*.ansi`` evidence. Redaction keeps every
escape sequence, box glyph and space, replaces words that are not on the keep
list with ``x`` runs of the same display width, and replaces any run of four or
more digits (Mail ids, timestamps) with same-width ``x``. Conversation prose
and identifiers therefore never reach the public repository, while width,
line count, cursor, colors, OSC 8 run shapes and the box/composer geometry stay
intact. ``--write`` also reduces metadata to a small public allowlist.

Usage:
    pane_frame_redact.py FRAME --stats
    pane_frame_redact.py FRAME --write OUT --keep commands,items,exit
    pane_frame_redact.py FRAME --check --keep commands,items,exit

The tool never prints the original text. ``--check`` reports counts only, so a
mistaken run against a private frame cannot echo its words into a log.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from pathlib import Path

# CSI, OSC (with BEL or ST), and one-character escapes. Anything else that
# starts with ESC is carried through unchanged rather than guessed at.
ESCAPE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-_])")
TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./:-]*|[^\x00-\x7f\s]+")
DIGITS_ID = re.compile(r"[0-9]{4,}")
METADATA_FIELDS = ("pane", "width", "height", "cursor_x", "cursor_y", "reason",
                   "harness", "expected", "pane_in_mode")
# Box drawing and UI punctuation are geometry, not prose. They are never
# redacted; a wide CJK glyph is measured as two cells like tmux does.
STRUCTURAL = set("╭╮╰╯│─━┌┐└┘├┤┬┴┼╔╗╚╝╠╣╦╩╬❯›»‹>⌸☤⛶⌘↑↓←→·…—●•○⏳⚠⚡✻✳█░▸▾▴⏱✓✗")
KEEP_DEFAULT = {
    "commands", "items", "exit", "esc", "interrupt", "enter", "allow", "deny",
    "high", "low", "tab", "for", "to", "agents", "queue", "model", "effort", "select", "review",
    "approved", "denied", "mcp", "servers", "shortcuts", "confirm", "cancel",
    "yes", "no", "true", "false", "error", "warning", "ready", "working",
}


def width(value: str) -> int:
    return sum(2 if unicodedata.east_asian_width(char) in ("F", "W") else 1 for char in value)


def split_frame(text: str) -> tuple[dict, list[str]]:
    meta_line, separator, body = text.partition("\n")
    if not separator:
        raise SystemExit("frame: missing metadata line")
    try:
        metadata = json.loads(meta_line)
    except ValueError as exc:
        raise SystemExit(f"frame: invalid metadata: {exc}") from None
    if not isinstance(metadata, dict):
        raise SystemExit("frame: metadata must be an object")
    return metadata, body.splitlines()


def plain(line: str) -> str:
    return ESCAPE.sub("", line)


def stats(lines: list[str]) -> dict:
    escapes = [match.group(0) for line in lines for match in ESCAPE.finditer(line)]
    return {
        "lines": len(lines),
        "width_cells": max((width(plain(line)) for line in lines), default=0),
        "escape_count": len(escapes),
        "osc8_count": sum(1 for escape in escapes if escape.startswith("\x1b]8;")),
        "non_ascii_cells": sum(width(char) for line in lines for char in plain(line)
                               if ord(char) > 127),
        "plain_characters": sum(len(plain(line)) for line in lines),
    }


def redact_escape(escape: str, counts: dict) -> str:
    """Keep an OSC 8 link's shape but not its id or target."""
    match = re.fullmatch(r"\x1b\]8;([^;]*);(.*?)(\x07|\x1b\\)", escape, re.S)
    if match is None:
        return escape
    params, target, terminator = match.groups()
    counts["redacted"] += bool(params) + bool(target)
    return "\x1b]8;" + "x" * width(params) + ";" + "x" * width(target) + terminator


def redact_line(line: str, keep: set[str], counts: dict) -> str:
    output: list[str] = []
    position = 0
    previous = ""
    for escape in ESCAPE.finditer(line):
        chunk = line[position:escape.start()]
        output.append(redact_text(chunk, keep, counts, previous))
        if chunk:
            previous = chunk[-1]
        output.append(redact_escape(escape.group(0), counts))
        position = escape.end()
    output.append(redact_text(line[position:], keep, counts, previous))
    return "".join(output)


def redact_text(text: str, keep: set[str], counts: dict, previous: str = "") -> str:
    text = DIGITS_ID.sub(lambda match: "x" * len(match.group(0)), text)

    def replace(match: re.Match[str]) -> str:
        token = match.group(0)
        counts["tokens"] += 1
        if not token.isascii():
            if all(char in STRUCTURAL for char in token):
                counts["kept"] += 1
                return token
            counts["redacted"] += 1
            return "x" * width(token)
        # One character left beyond a box corner is the stale-cell geometry
        # these frames exist to replay; keep it exactly as captured.
        before = text[match.start() - 1] if match.start() else previous
        leftover = len(token) == 1 and before in "╮╯"
        if (token.isdigit() and len(token) < 4 or token.lower() in keep or leftover
                or all(char in {"x", "X"} for char in token)):
            counts["kept"] += 1
            return token
        counts["redacted"] += 1
        return "x" * width(token)

    return TOKEN.sub(replace, text)


def unfiltered_tokens(line: str, keep: set[str]) -> list[str]:
    text = plain(line)
    result = []
    for match in TOKEN.finditer(text):
        token = match.group(0)
        before = text[match.start() - 1] if match.start() else ""
        core = token.strip("xX").rstrip(".:/-")
        filler = token.rstrip(".:/-")
        numeric_redaction = (any(char.isdigit() for char in token)
                             and not token.isdigit()
                             and set(token) <= set("0123456789xX./:-"))
        if (set(filler.lower()) <= {"x"} or numeric_redaction
                or not token.isascii() and all(char in STRUCTURAL for char in token)
                or token.isdigit() and len(token) < 4 or token.lower() in keep
                or core.lower() in keep or core.isdigit() and len(core) < 4
                or len(token) == 1 and before in "╮╯"):
            continue
        result.append(token)
    return result

def metadata_error_count(metadata: dict) -> int:
    """Count metadata that must not enter a public fixture, without echoing it."""
    if not isinstance(metadata, dict):
        return 1
    errors = len(set(metadata) - set(METADATA_FIELDS) - {"redaction"})
    if metadata.get("pane") != "%1":
        errors += 1
    if metadata.get("redaction") != "geometry-public":
        errors += 1
    for key in ("width", "height"):
        if type(metadata.get(key)) is not int or metadata[key] <= 0:
            errors += 1
    for key in ("cursor_x", "cursor_y"):
        if type(metadata.get(key)) is not int or metadata[key] < 0:
            errors += 1
    if "pane_in_mode" in metadata and type(metadata["pane_in_mode"]) is not int:
        errors += 1
    for key in ("reason", "harness", "expected"):
        value = metadata.get(key)
        if value is not None and (not isinstance(value, str)
                                  or re.fullmatch(r"[A-Za-z0-9_.:-]+", value) is None):
            errors += 1
    return errors


def public_metadata(metadata: dict) -> dict:
    result = {key: metadata[key] for key in METADATA_FIELDS if key in metadata}
    result["pane"] = "%1"
    result["redaction"] = "geometry-public"
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("frame", type=Path)
    parser.add_argument("--stats", action="store_true", help="print geometry only")
    parser.add_argument("--write", type=Path, help="write a redacted frame here")
    parser.add_argument("--check", action="store_true",
                        help="fail when prose, a long digit id or private metadata remains")
    parser.add_argument("--keep", default="",
                        help="comma-separated UI words that stay readable")
    options = parser.parse_args(argv)
    keep = set(KEEP_DEFAULT)
    keep.update(word.strip().lower() for word in options.keep.split(",") if word.strip())
    metadata, lines = split_frame(options.frame.read_text(encoding="utf-8"))
    report = stats(lines)
    if options.check:
        leftovers = sum(1 for line in lines for _ in unfiltered_tokens(line, keep))
        digit_ids = sum(len(DIGITS_ID.findall(plain(line))) for line in lines)
        report["unfiltered_count"] = leftovers
        report["digit_id_count"] = digit_ids
        report["metadata_error_count"] = metadata_error_count(metadata)
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
        return 1 if leftovers or digit_ids or report["metadata_error_count"] else 0
    if options.write:
        counts = {"tokens": 0, "kept": 0, "redacted": 0}
        redacted = [redact_line(line, keep, counts) for line in lines]
        after = stats(redacted)
        report.update(counts)
        report["after"] = after
        report["same_lines"] = len(redacted) == len(lines)
        report["same_width"] = all(width(plain(before)) == width(plain(after))
                                   for before, after in zip(lines, redacted))
        options.write.write_text(
            json.dumps(public_metadata(metadata), ensure_ascii=False) + "\n"
            + "\n".join(redacted) + "\n", encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
        return 0 if report["same_lines"] and report["same_width"] else 1
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
