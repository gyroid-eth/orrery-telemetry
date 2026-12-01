#!/usr/bin/env python3
"""Measure or geometrically redact a captured pane frame.

A frame file is one JSON metadata line followed by ANSI screen rows, exactly
like the private ``*.exit-refusals/*.ansi`` evidence. Redaction keeps every
escape sequence, box glyph, space and digit, and replaces words that are not
on the keep list with ``x`` runs of the same display width. Conversation prose
therefore never reaches the public repository, while width, line count,
cursor, colors, OSC 8 runs and the box/composer geometry stay intact.

Usage:
    pane_frame_redact.py FRAME --stats
    pane_frame_redact.py FRAME --write OUT --keep commands,items,exit
    pane_frame_redact.py FRAME --check --keep commands,items,exit

The tool never prints the original text. ``--stats`` reports only counts and
geometry, and both modes print a JSON diff of token counts.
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
        if (token.isdigit() or token.lower() in keep or leftover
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
                             and set(token) <= set("0123456789xX./:-"))
        if (set(filler.lower()) <= {"x"} or numeric_redaction
                or not token.isascii() and all(char in STRUCTURAL for char in token)
                or token.isdigit() or token.lower() in keep
                or core.lower() in keep or core.isdigit()
                or len(token) == 1 and before in "╮╯"):
            continue
        result.append(token)
    return result

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("frame", type=Path)
    parser.add_argument("--stats", action="store_true", help="print geometry only")
    parser.add_argument("--write", type=Path, help="write a redacted frame here")
    parser.add_argument("--check", action="store_true",
                        help="fail when a redacted frame still has prose tokens")
    parser.add_argument("--keep", default="",
                        help="comma-separated UI words that stay readable")
    options = parser.parse_args(argv)
    keep = set(KEEP_DEFAULT)
    keep.update(word.strip().lower() for word in options.keep.split(",") if word.strip())
    metadata, lines = split_frame(options.frame.read_text(encoding="utf-8"))
    report = stats(lines)
    report["pane"] = metadata.get("pane")
    if options.check:
        leftovers = sorted({token for line in lines for token in unfiltered_tokens(line, keep)})
        report["unfiltered"] = leftovers
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
        return 1 if leftovers else 0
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
            json.dumps(metadata, ensure_ascii=False) + "\n" + "\n".join(redacted) + "\n",
            encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
        return 0
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
