"""History events read from Claude and Codex JSONL transcripts."""

from __future__ import annotations

import json
import os


def _block_text(content) -> list[tuple[str, str]]:
    """message.content (str or block list) → [(kind, text)] に正規化。"""
    if isinstance(content, str):
        return [("text", content)] if content.strip() else []
    rows: list[tuple[str, str]] = []
    for b in content or []:
        if not isinstance(b, dict):
            continue
        t = b.get("type")
        if t == "text" and b.get("text", "").strip():
            rows.append(("text", b["text"]))
        elif t == "thinking" and b.get("thinking", "").strip():
            rows.append(("thinking", b["thinking"]))
        elif t == "tool_use":
            inp = b.get("input", {})
            s = json.dumps(inp, ensure_ascii=False)
            if len(s) > 240:
                s = s[:240] + "…"
            rows.append(("tool_use", f"{b.get('name', '?')}  {s}"))
        elif t == "tool_result":
            c = b.get("content", "")
            if isinstance(c, list):
                c = " ".join(
                    x.get("text", "") for x in c if isinstance(x, dict)
                )
            c = str(c).strip()
            if len(c) > 400:
                c = c[:400] + "…"
            if c:
                rows.append(("tool_result", c))
    return rows


def _codex_line_events(line: str) -> list[dict]:
    """The history events of one Codex rollout line (see _events_from_codex_jsonl)."""
    line = line.strip()
    if not line:
        return []
    try:
        o = json.loads(line)
    except (ValueError, RecursionError):
        return []
    if not isinstance(o, dict) or o.get("type") != "response_item":
        return []
    payload = o.get("payload")
    if not isinstance(payload, dict) or payload.get("type") != "message":
        return []
    role = payload.get("role")
    if role not in ("user", "assistant"):
        return []
    ts = o.get("timestamp", "")
    content = payload.get("content")
    if isinstance(content, str):
        return [{"role": role, "kind": "text", "text": content, "ts": ts}] if content.strip() else []
    if not isinstance(content, list):
        return []
    events = []
    for blk in content:
        if not isinstance(blk, dict):
            continue
        btype = blk.get("type", "text")
        txt = blk.get("text", "") or ""
        # Codex は input_text / output_text を使う (Claude の text と等価)
        if btype in ("text", "input_text", "output_text") and isinstance(txt, str) and txt.strip():
            events.append({"role": role, "kind": "text", "text": txt, "ts": ts})
        elif btype in ("image", "image_url", "input_image"):
            events.append({"role": role, "kind": "image", "text": "", "ts": ts})
    return events


def _claude_line_events(line: str) -> list[dict]:
    """The history events of one Claude Code transcript line."""
    line = line.strip()
    if not line:
        return []
    try:
        o = json.loads(line)
    except ValueError:
        return []
    if not isinstance(o, dict):
        return []
    typ = o.get("type")
    if typ not in ("user", "assistant"):
        return []
    msg = o.get("message") or {}
    role = msg.get("role", typ)
    ts = o.get("timestamp", "")
    return [{"role": role, "kind": kind, "text": txt, "ts": ts}
            for kind, txt in _block_text(msg.get("content"))]


_HISTORY_TAIL_BLOCK = 1 << 20


def _tail_events(path: str, line_events, limit: int) -> tuple[list[dict], bool]:
    """The last `limit` events of a JSONL transcript, read from the end.

    A transcript can be hundreds of megabytes; reading it whole on every
    HISTORY open took seconds. This reads backwards a block at a time and
    stops once more than `limit` events are known (or the file starts), so
    `has_more` is exact: True only when an older event exists. Events keep
    their order within a line; a line is decoded only when it is complete.
    """
    collected: list[list[dict]] = []  # per line, newest first
    count = 0

    def take(raw: bytes) -> bool:
        """Add one complete line; True once more than `limit` events are known."""
        nonlocal count
        try:
            events = line_events(raw.decode("utf-8"))
        except UnicodeDecodeError:
            return False
        if events:
            collected.append(events)
            count += len(events)
        return count > limit

    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        position = f.tell()
        # The line that starts before the block just read and continues into
        # newer bytes, kept as pieces (oldest first): a line of many blocks is
        # joined once, when its start is found, never re-copied per block.
        partial: list[bytes] = []
        done = False
        while position > 0 and not done:
            start = max(0, position - _HISTORY_TAIL_BLOCK)
            f.seek(start)
            block = f.read(position - start)
            position = start
            pieces = block.split(b"\n")
            if len(pieces) == 1:  # no line starts inside this block
                partial.insert(0, block)
                continue
            # pieces[-1] begins after the last newline: it completes the line
            # held in `partial`. pieces[0] may continue in an older block.
            complete = [pieces[-1] + b"".join(partial), *reversed(pieces[1:-1])]
            partial = [pieces[0]]
            for raw in complete:
                if take(raw):
                    done = True
                    break
        if not done and position == 0 and partial:
            take(b"".join(partial))  # the file's first line
    ordered = [event for events in reversed(collected) for event in events]
    return ordered[-limit:], count > limit
