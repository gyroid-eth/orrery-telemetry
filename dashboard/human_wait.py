"""Observe a current human-blocking control and claim one parent Mail per episode."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import logging
import os
import re
import secrets
import time

try:
    from .provider_stalls import locked_events, save_events
    from .question_screen import parse_question
    from .terminal_state import (
        AGY_FILE_APPROVAL_CONTROLS, AGY_FILE_APPROVAL_TITLE,
        AGY_MCP_APPROVAL_CONTROLS, AGY_URL_APPROVAL_TITLE,
        _agy_status_current, agy_command_approval, agy_file_approval,
        agy_mcp_approval, agy_quota_limit, agy_url_approval,
        approval_menu, claude_chrome_question, claude_question_footer,
        current_modal_activity, normalize, pane_fenced_rows,
    )
except ImportError:  # executable dashboard/server.py
    from provider_stalls import locked_events, save_events
    from question_screen import parse_question
    from terminal_state import (
        AGY_FILE_APPROVAL_CONTROLS, AGY_FILE_APPROVAL_TITLE,
        AGY_MCP_APPROVAL_CONTROLS, AGY_URL_APPROVAL_TITLE,
        _agy_status_current, agy_command_approval, agy_file_approval,
        agy_mcp_approval, agy_quota_limit, agy_url_approval,
        approval_menu, claude_chrome_question, claude_question_footer,
        current_modal_activity, normalize, pane_fenced_rows,
    )


WAIT_SECONDS = 20
APPROVAL_WAIT_SECONDS = 120
PARENTLESS_STICKER_WAIT_SECONDS = 240
MAX_CLOSING_PER_KEY = 4
MAX_CLOSING_PER_TICK = 1  # Each close RPC can take five seconds.
STICKER_KEEP_STATUSES = frozenset({"shown", "app_offline", "display_failed", "helper_unavailable", "unconfirmed"})
_INTERACTIVE_WAIT_KINDS = frozenset({"approval", "question"})
_STICKER_KIND_LABELS = {
    "approval": "許可確認", "question": "質問の入力待ち",
    "trust": "フォルダ信頼の確認", "login": "ログイン確認",
    "consent": "同意確認", "choice": "選択肢の確認", "other": "操作確認",
}
_STICKER_DETAIL = "端末または ORRERY の画面で確認してください。この付箋への返信では許可になりません（進んだら自動で閉じます）。"
PROGRAMS = {
    "claude": "claude", "claude-code": "claude", "codex": "codex", "codex-cli": "codex",
    "dsh": "dsh", "hermes": "hermes", "antigravity": "agy",
}


def wait_seconds(kind: str) -> int:
    """Wait longer for mid-task approvals/questions so a watching human can act first."""
    return APPROVAL_WAIT_SECONDS if kind in _INTERACTIVE_WAIT_KINDS else WAIT_SECONDS


@dataclass(frozen=True)
class Screen:
    kind: str
    # Only fixed product UI literals belong here. These are the entire Mail quote.
    lines: tuple[str, ...]
    # The controls as this screen words them, when that can change within one wait.
    shown: str = field(default="", compare=False)

    def message(self, name):
        quote = "\n".join("> " + line for line in ((self.shown,) if self.shown else self.lines))
        if self.lines == ("cli.tui.picker_title_provider",):
            quote = "Hermes のプロバイダーを選択してください。"
        if not quote:
            quote = "端末の選択肢を確認してください。自動応答はしていません。"
        seconds = wait_seconds(self.kind)
        duration = f"{seconds // 60}分" if seconds % 60 == 0 else f"{seconds}秒"
        return (f"{name} が人の操作待ち（{self.kind}）",
                f"ORRERY Dashboard の自動通知です。子 `{name}` が `{self.kind}` の画面で"
                f"{duration}以上待っています。\n\n{quote}")

    def sticker(self, name: str, machine: str = "") -> tuple[str, str]:
        """Short non-sensitive sticker copy: agent name, PC label, wait kind only."""
        label = _STICKER_KIND_LABELS.get(self.kind, "操作確認")
        place = f"（{machine}）" if machine else ""
        question = f"{name}{place} が{label}で待機中"[:120]
        return question, _STICKER_DETAIL


_CODEX_QUIT = "enter continue · esc quit"
_CODEX_BACK = "enter continue · esc back"


def _numbered_menu(rows, options, *, cursor):
    return (sum(row.startswith(cursor) for row in rows) == 1
            and tuple(row.removeprefix(cursor) for row in rows) == options)


def _controls(row):
    return " ".join(row.casefold().split()).replace(" • ", " · ")


_MENU_ROW = re.compile(r"([❯›>→]\s+)?([1-9]\d?)[.)]\s+\S.*")


def _menu_start(rows):
    """A contiguous 1..N menu ending immediately before the controls."""
    selected = 0
    index = len(rows) - 1
    numbers = []
    while index > 0:
        match = _MENU_ROW.fullmatch(rows[index - 1])
        if not match:
            break
        index -= 1
        selected += bool(match[1])
        numbers.append(int(match[2]))
    if selected == 1 and len(numbers) >= 2 and numbers == list(range(len(numbers), 0, -1)):
        return index
    return None


def _unfamiliar_choice(rows):
    # Observation only. No arbitrary text from an unfamiliar menu goes to Mail.
    if len(rows) < 3:
        return None
    footer = _controls(rows[-1])
    if footer != "enter to confirm":
        if not re.fullmatch(r"(?:keyboard: )?(?:↑/?↓|enter|esc|tab)\s+.+", footer):
            return None
        if not re.search(r"\benter\b", footer) or not re.search(r"\besc(?:ape)?\b|↑/?↓", footer):
            return None
    start = _menu_start(rows)
    if start is not None:
        # Do not reinterpret incomplete known approvals as a different wait.
        if any(row.startswith(("Trust this folder?", "Hooks need review", AGY_URL_APPROVAL_TITLE, AGY_FILE_APPROVAL_TITLE, "Allow calling this tool?"))
               for row in rows[max(0, start - 8):start]):
            return None
        return Screen("choice", ())
    return None


def choice_wait(evidence):
    """Only modal choices override the roster's ordinary idle prompt."""
    return isinstance(evidence, Screen) and evidence.kind in {
        "choice", "login", "trust", "consent", "other", "quota_limit",
    }


def _codex_trust_menu(rows, options):
    """Match a two-option Codex menu immediately above the footer, allowing wraps."""
    menu = []
    index = len(rows) - 1
    while index > 0 and len(menu) < 2:
        parts = []
        while index > 0:
            row = rows[index - 1]
            index -= 1
            parts.append(row)
            if re.match(r"^(?:› )?[12]\. ", row):
                break
        else:
            return None
        menu.append(" ".join(reversed(parts)))
    if len(menu) != 2:
        return None
    menu.reverse()
    return index if _numbered_menu(menu, options, cursor="› ") else None


def _codex_choice(rows):
    # The quit shortcut varies across terminals. Keep only fixed UI text
    # for Mail, even if a new footer prevents automatic confirmation.
    footer = re.sub(r"\s+·\s+(?!esc\s)\S+\s+quit$", "", rows[-1])
    controls = _controls(footer)
    if len(rows) >= 4 and controls.startswith("enter "):
        # The folder heading may already have scrolled off a short pane.
        for expected, close in ((_CODEX_QUIT, "2. Quit"), (_CODEX_BACK, "2. Back to Agent Command Center")):
            start = _codex_trust_menu(rows, ("1. Trust and continue", close))
            if start is not None and any(row.startswith("Trust this folder?") for row in rows[:start]):
                hint = expected if controls == expected else "1. Trust and continue"
                return Screen("trust", ("Trust this folder?", hint))
        if controls == _CODEX_BACK:
            start = _codex_trust_menu(rows, ("1. Open restricted", "2. Back to Agent Command Center"))
            if (start is not None and "Folder access" in rows[:start]
                    and "Config, hooks, and exec policies from untrusted folders stay disabled."
                    in " ".join(rows[:start])):
                return Screen("trust", ("Folder access", "Open restricted"))

    if controls == "enter/esc confirm" and _menu_start(rows):
        return Screen("choice", ())
    if (re.fullmatch(r"enter (?:continue|select) · esc skip", controls)
            and (start := _menu_start(rows)) and any(row.startswith("Update available") for row in rows[:start])
            and any("skip" in row.casefold() for row in rows[start:-1])):
        return Screen("other", ("Update available",))

    login = "Choose how you want to use Codex."
    if controls.rstrip(".…") == "press enter to continue" and login in rows[:-1]:
        options = [row for row in rows[rows.index(login) + 1:-1] if re.match(r"^(?:[>›❯] )?\d+\. ", row)]
        if (len(options) >= 2 and sum(row.startswith(("> ", "› ", "❯ ")) for row in options) == 1
                and all(re.match(rf"^(?:[>›❯] )?{i}\. sign in\b", row, re.I) for i, row in enumerate(options, 1))):
            return Screen("login", (login,))

    model = "Select Model and Effort"
    if controls == "enter select · esc back" and model in rows[:-1]:
        options = [row for row in rows[rows.index(model) + 1:-1] if row not in {"↑", "↓"}]
        if (len(options) >= 2 and sum(row.startswith("› ") for row in options) == 1
                and all(re.fullmatch(r"(?:› )?[1-9]\d*\. \S.*", row) for row in options)):
            return Screen("other", (model,))
    return None


def _claude_choice(rows):
    footer = rows[-1]
    controls = _controls(footer)
    if (re.fullmatch(r"enter (?:to )?confirm(?: · esc (?:to )?(?:cancel|exit))?", controls)
            and any(_controls(row).startswith(("quick safety check", "trust this folder?")) for row in rows[:-3])):
        options = rows[-3:-1]
        if (sum(row.startswith("❯ ") for row in options) == 1
                and {re.sub(r"^(?:❯ )?(?:[12]\. )?", "", _controls(row)) for row in options}
                == {"no, exit", "yes, i trust this folder"}):
            title = ("Quick safety check" if any(_controls(row).startswith("quick safety check") for row in rows[:-3])
                     else "Trust this folder?")
            return Screen("trust", (title,))
    if (len(rows) >= 3 and rows[-2:] == ["Yes", "No"]
            and re.fullmatch(r"Do you trust .*folder[?]", rows[-3])):
        return Screen("trust", ("Do you trust",))
    if claude_chrome_question(rows):
        return Screen("other", ("Claude in Chrome",))
    if (controls.startswith("syntax theme:") and any("/theme" in row for row in rows[:-1])
            and any("text style" in row.casefold() for row in rows[:-1])
            and any(row.startswith("❯ ") for row in rows[:-1])):
        return Screen("other", ("/theme",))
    if (re.search(r"press enter to continue[.…]*$", controls)
            and any(row.startswith(("Security notes", "Login successful")) for row in rows)):
        return Screen("other", ("Press Enter to continue",))
    if controls in {"esc to cancel", "esc cancel"} and (start := _menu_start(rows)):
        if re.fullmatch(r"(?:select|choose) (?:a )?login method:?", _controls(rows[start - 1])):
            return Screen("login", ("login method",))

    if (controls == "s to use this session only · enter to save · esc to cancel"
            and "Select model" in rows[:-1]
            and any(re.match(r"^❯ [1-9]\d*\. ", row) for row in rows[:-1])):
        return Screen("other", ("Select model",))
    return None


def _hermes_choice(rows):
    if len(rows) >= 5 and any("hermes" in row.casefold() for row in rows[:-4]):
        choices = rows[-3:]
        if (re.fullmatch(r"↑/?↓ navigate enter(?:/space)? select esc cancel", _controls(rows[-4]))
                and sum(row.startswith(("→ ", "❯ ")) for row in choices) == 1
                and all(re.fullmatch(r"(?:[→❯]\s+)?\([○●]\)\s+\S.*", row) for row in choices)):
            if any("collect" in row.casefold() for row in choices):
                return Screen("consent", ("Hermes",))
            return Screen("choice", ())
    if (len(rows) >= 2 and re.search(r"\bhermes setup\b", rows[-2], re.I)
            and re.fullmatch(r".*\bsetup\b.*\?\s*\[y/n\]", rows[-1], re.I)):
        return Screen("login", ("hermes setup",))

    if len(rows) >= 8 and rows[-2] == "❯" and rows[-3] == rows[-1] and re.fullmatch(r"─{8,}", rows[-1]):
        panel = rows[-18:-3]
        title = "cli.tui.picker_title_provider"
        if (re.fullmatch(r"╰─{8,}╯", panel[-1])
                and any(re.fullmatch(rf"╭─ {re.escape(title)} ─+╮", row) for row in panel)
                and any(row.startswith("│ ❯ ") for row in panel)
                and any(row.lstrip("│ ").removeprefix("❯ ").startswith("cli.shared.cancel ") for row in panel)):
            return Screen("other", (title,))
    return None


def _dsh_choice(rows):
    if (re.fullmatch(r"←/?→ step .*?\benter\b.+\besc\b.+", _controls(rows[-1]))
            and any(re.search(r"\bdsh(?:-tui)?\b.*\bstep \d+(?: of |\s*/\s*)\d+", _controls(row)) for row in rows[:-1])
            and any(row.startswith("❯ ") for row in rows[-5:-1])):
        if any(re.search(r"no .*(?:credential|api.key)", row, re.I) for row in rows[:-1]):
            return Screen("login", ("Enter", "Esc"))
        return Screen("choice", ())

    controls = "Tab / Shift+Tab providers · ↑/↓ model · Enter select · Esc cancel"
    # The picker sits directly above the input box, on both welcome and chat.
    welcome = (len(rows) >= 8 and rows[-1].startswith("Codex · ") and rows[-2].startswith("Claude · ")
               and re.fullmatch(r"▸ DSH · dsh-core v\S+", rows[-3])
               and re.fullmatch(r"╭─{8,}╮", rows[-8]) and rows[-6] == "╰" + rows[-8][1:-1] + "╯"
               and rows[-7].startswith("│ ❯ Say something, or type / for commands…"))
    if welcome:
        panel = rows[-22:-8]
    else:
        panel = []
        for index in range(len(rows) - 4, max(-1, len(rows) - 8), -1):
            top, prompt, bottom = rows[index:index + 3]
            if (re.fullmatch(r"╭─{8,}╮", top) and bottom == "╰" + top[1:-1] + "╯"
                    and re.fullmatch(r"⌸\s+❯\s+⛶", prompt)
                    and re.search(r"\bctx \d+(?:\.\d+)?% \([^)]*\)$", rows[-1])):
                panel = rows[max(0, index - 14):index]
                break
    for index, row in enumerate(panel[:-1]):
        if (row == "Model" and _controls(panel[index + 1]).startswith(_controls(controls))
                and any(_controls(item) == "reasoning effort ←/→ adjust" for item in panel[index + 2:])
                and any(row.startswith("❯ ") for row in panel[index + 2:])):
            return Screen("other", ("Model",))
    return "clear" if welcome else None


def _agy_choice(rows):
    if (re.fullmatch(r"↑/?↓ navigate (?:· )?enter (?:select|confirm)", _controls(rows[-1]))
            and (start := _menu_start(rows))
            and re.fullmatch(r"(?:select|choose) (?:a )?login method:?", _controls(rows[start - 1]))):
        return Screen("login", ("login method",))
    return None


_CHOICE = {"codex": _codex_choice, "claude": _claude_choice, "dsh": _dsh_choice,
           "hermes": _hermes_choice, "agy": _agy_choice}


def observe(text, program, activity):
    """Return a safe Screen, positive clear evidence, or unknown (None)."""
    lines = normalize(text).splitlines()
    visible = [line for line in lines if line.strip()][-45:]
    rows = [line.strip() for line in visible]
    if not rows:
        return None
    choice = _CHOICE.get(program)
    if choice and (screen := choice(rows)):
        if not isinstance(screen, Screen) or len(rows) - 1 not in pane_fenced_rows(rows):
            return screen
    if program == "claude" and activity == "question" and (footer := claude_question_footer(rows)):
        return Screen("question", (footer,))
    if question := parse_question(text, program):
        # Controls are fixed native strings. Never include questions or drafts in Mail.
        return Screen("question", (question["control"],), question.get("shown", ""))
    if activity == "ask":
        if program == "dsh":
            title = ("⏳ 等待审批" if any("⏳ 等待审批" in row or "Esc 拒绝" in row for row in rows)
                     else "Awaiting approval")
            return Screen("approval", (title,))
        if program == "hermes":
            hint = "↑/↓ で選択、Enter で確定"
            if not any(hint in row for row in rows[-10:]):
                hint = "↑/↓ to select, Enter to confirm"
            return Screen("approval", (hint,))
        if (approval := approval_menu(lines)) and approval[0] == program and approval[1]:
            return Screen("approval", approval[1])
        if program == "codex" and rows[-1] == "enter confirm · esc skip" and current_modal_activity(lines) == "ask":
            return Screen("trust", ("Hooks need review", "enter confirm · esc skip"))
        if program == "claude":
            if (rows[-1].casefold().endswith("enter to confirm · esc to cancel")
                    and any(row.startswith("Computer use needs macOS permissions") for row in rows[-32:])):
                return Screen("approval", ("Computer use needs macOS permissions",))
        if program == "agy" and len(rows) >= 3:
            if agy_url_approval(rows):
                return Screen("approval", (AGY_URL_APPROVAL_TITLE, AGY_MCP_APPROVAL_CONTROLS))
            if agy_file_approval(rows):
                return Screen("approval", (AGY_FILE_APPROVAL_TITLE, AGY_FILE_APPROVAL_CONTROLS))
            if agy_mcp_approval(rows):
                return Screen("approval", ("Allow calling this tool?", AGY_MCP_APPROVAL_CONTROLS))
            if agy_command_approval(rows):
                return Screen("approval", ("Run this command?",))
    if program == "agy" and (quota := agy_quota_limit(text)) is not None:
        notice = ("Antigravity CLI quota limit reached",)
        if quota["reset"]:
            notice += (f"Wait until quota resets {quota['reset']}",)
        return Screen("quota_limit", notice)
    choice_rows = rows[:-1] if program == "agy" and len(rows) >= 4 and _agy_status_current([rows[-1]]) else rows
    if program == "codex" and _controls(rows[-1]) == "enter select · esc back":
        # Codex wraps descriptions under the second column. Keep the numbered
        # rows, cursor and controls intact for the usual menu checks.
        choice_rows = []
        for line in visible:
            row = line.strip()
            if (line.startswith("     ") and choice_rows and _MENU_ROW.fullmatch(choice_rows[-1])
                    and not _MENU_ROW.fullmatch(row)):
                continue
            choice_rows.append(row)
    if (choice and activity not in {"work", "question"} and (screen := _unfamiliar_choice(choice_rows))
            and len(choice_rows) - 1 not in pane_fenced_rows(choice_rows)):
        return screen
    if activity in {"wait", "work", "question"}:
        return "clear"
    if program == "agy" and len(rows) >= 4 and rows[-1].startswith("? for shortcuts"):
        if (rows[-4] == rows[-2] and re.fullmatch(r"[─━]{8,}", rows[-2])
                and re.fullmatch(r">(?:\s.*)?", rows[-3])):
            return "clear"
    return None


def _episode_screen(evidence):
    """Deduplication key for a Screen; ignores fluctuating quota reset text."""
    return ["quota_limit"] if evidence.kind == "quota_limit" else [evidence.kind, *evidence.lines]


def _has_stickers(events):
    return any(isinstance(e, dict) and (e.get("sticker") or e.get("closing")) for e in events.values())


class Monitor:
    """Pending timers live in memory. A private journal claims each Mail or sticker before send."""

    def __init__(self, path, send, *, sticker_send=None, sticker_close=None):
        self.path = path
        self.send = send
        self.sticker_send = sticker_send
        self.sticker_close = sticker_close
        self._close_warnings = {}
        self._closing_order = []
        self.pending = {}
        # Check persisted open stickers on the first tick after a restart.
        self._check_open_stickers = sticker_close is not None

    def tick(self, samples, *, live_generations=None):
        ready = []
        pending = {}
        for sample in samples:
            parent = sample["parent"]
            parentless = not parent
            if parentless and self.sticker_send is None:
                continue
            key = json.dumps([sample["project_key"], sample["agent_id"], sample["generation"], parent])
            evidence, capture = sample["human_wait"], sample["capture_id"]
            previous_sample = self.pending.get(key)
            if previous_sample and capture < previous_sample[2]:
                pending[key] = previous_sample
                continue
            if parentless and isinstance(evidence, Screen) and evidence.kind == "quota_limit":
                evidence = "clear"
            if evidence == "clear":
                ready.append((key, sample, None, capture, parentless))
            if not isinstance(evidence, Screen):
                continue
            screen, first, last = self.pending.get(key, (evidence, capture, capture))
            if _episode_screen(evidence) != _episode_screen(screen) or capture - last > WAIT_SECONDS:
                first = capture
                saved_evidence = evidence
            elif evidence.kind == "quota_limit" and len(screen.lines) > len(evidence.lines):
                # Keep the reset-time line if an earlier capture in this episode had it.
                saved_evidence = screen
            else:
                saved_evidence = evidence
            pending[key] = (saved_evidence, first, max(last, capture))
            threshold = PARENTLESS_STICKER_WAIT_SECONDS if parentless else wait_seconds(saved_evidence.kind)
            if capture - first >= threshold:
                ready.append((key, {**sample, "human_wait": saved_evidence},
                              _episode_screen(saved_evidence), first, parentless))
        self.pending = pending
        if not ready and not (self._check_open_stickers and self.sticker_close is not None):
            return
        if not os.path.lexists(self.path) and all(screen is None for _, _, screen, _, _ in ready):
            self._check_open_stickers = False
            return

        claimed, claimed_stickers, to_close = [], [], []
        closing_ids = {}
        with locked_events(self.path) as (events, previous):
            for key, sample, screen, first, parentless in ready:
                capture = sample["capture_id"]
                old = events.get(key)
                if old is None and screen is None:
                    continue
                if old is not None and (capture <= old["capture"] or old["screen"] == screen):
                    continue
                if old is not None and old["screen"] is None and first <= old["capture"]:
                    # Another monitor saw the screen clear. Restart our timer
                    # from our first observation after that recorded boundary.
                    self.pending[key] = (sample["human_wait"], capture, capture)
                    continue
                entry = {"screen": screen, "capture": capture}
                if old and old.get("closing"):
                    entry["closing"] = old["closing"]
                old_sticker = old.get("sticker") if (parentless and old and self.sticker_close is not None) else None
                if parentless and screen is None and old_sticker:
                    entry["sticker"] = old_sticker
                elif parentless and screen is not None:
                    if old_sticker:
                        # Persist before replacing the current ID, even if the process exits before RPC.
                        closing = entry.setdefault("closing", [])
                        if old_sticker not in closing:
                            if len(closing) >= MAX_CLOSING_PER_KEY:
                                # Keep the current claim intact until a retry frees space.
                                continue
                            closing.append(old_sticker)
                    req_id = "hw-" + secrets.token_hex(8)
                    entry["sticker"] = [sample["name"], req_id]
                    claimed_stickers.append((key, sample, req_id))
                elif screen is not None:
                    claimed.append(sample)
                events[key] = entry

            if self.sticker_close is not None:
                claimed_keys = {k for k, _, _ in claimed_stickers}
                for key, entry in events.items():
                    sticker = entry.get("sticker") if isinstance(entry, dict) else None
                    if isinstance(entry, dict) and entry.get("closing"):
                        project = json.loads(key)[0]
                        for name, req in entry["closing"]:
                            closing_ids[key, project, name, req] = None
                    if not sticker or key in claimed_keys:
                        continue
                    proj, _aid, gen, _parent = json.loads(key)
                    if entry.get("screen") is None or (live_generations is not None and live_generations.get(sticker[0]) != gen):
                        entry["screen"] = None
                        to_close.append((key, proj, sticker[0], sticker[1]))
            save_events(self.path, events, previous)
            self._check_open_stickers = _has_stickers(events)

        for sample in claimed:
            try:
                status = self.send(sample, sample["human_wait"])
            except Exception:
                status = "delivery_unknown"
            if status not in {"sent", "launch_failed"}:
                logging.warning("Human-wait Mail for %s: %s", sample["name"], status)

        done = []
        # Retain FIFO order across ticks, rotating failed attempts behind waiting IDs.
        queue = dict.fromkeys(item for item in self._closing_order if item in closing_ids)
        queue.update(closing_ids)
        ordered = list(queue)
        batch = ordered[:MAX_CLOSING_PER_TICK]
        self._closing_order = ordered[MAX_CLOSING_PER_TICK:] + batch
        to_close.extend(batch)
        warnings = {(key, req): self._close_warnings[key, req]
                    for key, _, _, req in queue
                    if (key, req) in self._close_warnings}
        now = time.monotonic()
        for key, project, agent_name, req_id in to_close:
            try:
                status = self.sticker_close(project, agent_name, req_id)
            except Exception:
                status = "unconfirmed"
            if status in {"closed", "not_found", "sender_unavailable"}:
                done.append((key, agent_name, req_id))
                warnings.pop((key, req_id), None)
            else:
                deadline = self._close_warnings.get((key, req_id), now)
                if now >= deadline:
                    logging.warning("Human-wait sticker close for %s: %s", agent_name, status)
                    deadline = now + 900
                warnings[key, req_id] = deadline
        self._close_warnings = warnings

        for key, sample, req_id in claimed_stickers:
            try:
                status = self.sticker_send(sample, sample["human_wait"], req_id)
            except Exception:
                status = "unconfirmed"
            if status not in {"shown", "app_offline", "disabled", "unconfigured"}:
                logging.warning("Human-wait sticker for %s: %s", sample["name"], status)
            if status not in STICKER_KEEP_STATUSES:
                done.append((key, sample["name"], req_id))

        if done:
            with locked_events(self.path) as (events, previous):
                for key, agent_name, req_id in done:
                    entry = events.get(key)
                    if isinstance(entry, dict) and entry.get("sticker") == [agent_name, req_id]:
                        entry.pop("sticker", None)
                    if isinstance(entry, dict) and [agent_name, req_id] in entry.get("closing", []):
                        entry["closing"].remove([agent_name, req_id])
                        if not entry["closing"]:
                            del entry["closing"]
                save_events(self.path, events, previous)
                self._check_open_stickers = _has_stickers(events)
