"""Regression coverage for session-scoped tmux runtime attributes."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from time import perf_counter

import pytest

from dashboard import harness_activity
import dashboard.server as server


@pytest.mark.parametrize("program", ["dsh", "hermes"])
def test_missing_pane_leaves_native_activity_unknown(monkeypatch, program):
    def gone(args, **kwargs):
        assert args[0] == "capture-pane"
        raise RuntimeError("TMUX_TARGET_UNAVAILABLE")

    monkeypatch.setattr(server, "_tmux_run", gone)
    monkeypatch.setattr(server, "_NATIVE_CONTEXT_CACHE", {})
    monkeypatch.setattr(server, "_human_wait_captures", {})
    row = server._roster_runtime("FixtureWorker", {"created": 1, "session_id": "$1"}, program, {})
    assert row == {"ctx_used": None, "ctx_window": None, "act_state": None}


def test_term_loses_pane_after_session_check(monkeypatch):
    reason = "TMUX_TARGET_UNAVAILABLE"

    def capture(args, **kwargs):
        assert args[0] == "capture-pane"
        raise RuntimeError(reason)

    monkeypatch.setattr(server, "_has_session", lambda name: True)
    monkeypatch.setattr(server, "_tmux_run", capture)
    assert server.term_capture("FixtureWorker", 60)["ok"] is False
    reason = "TMUX_SOCKET_CHANGED"
    with pytest.raises(RuntimeError, match=reason):
        server.term_capture("FixtureWorker", 60)


def test_fresh_runtime_recaptures_but_only_reparses_changes(monkeypatch):
    for attr in ("_rt_cache", "_provider_captures", "_human_wait_captures", "_rt_parsed"):
        monkeypatch.setattr(server, attr, {})
    captures = iter(["ctx: 11% used"] * 2 + ["ctx: 22% used"] * 2 + [None])
    parsed = []
    parse = server._parse_runtime

    def record(text, **kwargs):
        parsed.append(text)
        return parse(text, **kwargs)

    monkeypatch.setattr(server, "_runtime_screen", lambda _: next(captures))
    monkeypatch.setattr(server, "_parse_runtime", record)
    with server._fresh_roster_observation_scope():
        def read(created=1):
            return server._agent_runtime("ExampleAgent", created, "$1")["ctx_used"]

        assert read() == read() == 11
        assert len(parsed) == 1
        assert read() == read(2) == 22
        assert len(parsed) == 3
        assert read(2) is None
        assert server._provider_captures["ExampleAgent"][2]["state"] == "unknown"
        assert not server._human_wait_captures["ExampleAgent"][2]
    server._prune_runtime_cache({})


def test_runtime_keeps_attributes_but_not_live_state_across_failed_scrape(
    monkeypatch,
):
    captures = iter([
        SimpleNamespace(
            returncode=0,
            stdout=(
                "✽ Stewing… (7s · ↓ 1.2k tokens)\n"
                "────────────────────────────────────────\n"
                "❯\n"
                "────────────────────────────────────────\n"
                "fixture | Opus 5 (1M context) | ctx: 42% used\n"
            ),
        ),
        SimpleNamespace(returncode=1, stdout=""),
        SimpleNamespace(returncode=1, stdout=""),
    ])
    ticks = iter((0.0, 10.0, 20.0))
    monkeypatch.setattr(server.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(server, "_tmux_run", lambda *args, **kwargs: next(captures))
    server._rt_cache.clear()

    first = server._agent_runtime(
        "TestAgent", session_created=101, session_id="$1"
    )
    assert first == {
        "ctx_used": 42,
        "act_state": "work",
        "ctx_window": "1M",
        "work_secs": 7,
        "work_disp": "7s",
        "last_disp": None,
        "pane_model": "Opus 5",
    }

    missing = server._agent_runtime(
        "TestAgent", session_created=101, session_id="$1"
    )
    assert missing["pane_model"] == "Opus 5"
    assert missing["ctx_window"] == "1M"
    assert missing["ctx_used"] is None
    assert missing["act_state"] is None
    assert missing["work_secs"] is None
    assert missing["work_disp"] is None

    # tmux timestamps are second-resolution. session_id must still distinguish a
    # kill/recreate cycle that happens within the same second.
    restarted = server._agent_runtime(
        "TestAgent", session_created=101, session_id="$2"
    )
    assert all(value is None for value in restarted.values())

    server._prune_runtime_cache({})
    assert "TestAgent" not in server._rt_cache


def test_truncated_model_status_has_bounded_context_window_match():
    parsed = server._parse_runtime(
        "header\nModel: Default (Opus 5 with 1M con…)\nfooter"
    )

    assert parsed["pane_model"] is None
    assert parsed["ctx_window"] == "1M"

    prose = server._parse_runtime("Please test this code with 2M context later")
    assert prose["ctx_window"] is None


def test_fable_statusline_wins_over_model_names_in_conversation():
    # 2026-09-04 実害: Fable 親の会話中に "gpt-5.6-sol" が出ると、statusline の
    # "Fable 5.1" を読めずに gpt を実モデルと誤読し、cockpit で Codex 表示になった。
    parsed = server._parse_runtime(
        "⏺ 英語 docs は gpt-5.6-sol の子に委任した\n"
        "────────────────────────────────────────\n"
        "❯ \n"
        "────────────────────────────────────────\n"
        "  Agents & Obsidian | Fable 5.1 | ctx: 13% used\n"
    )
    assert parsed["pane_model"] == "Fable 5.1"
    assert server._provider_of(parsed["pane_model"]) == "anthropic"
    # A program name stored as the model (a child re-registered by the shell
    # hook without CLAUDE_CHILD_MODEL) still names the vendor. Before this the
    # deck showed a blank LED instead of the logo (WSL2, 2026-09-07).
    assert server._provider_of("claude-code") == "anthropic"
    assert server._provider_of("codex") == "openai"
    assert server._provider_of("gpt-5.6-sol") == "openai"
    assert server._provider_of("something-else") == ""

    codex = server._parse_runtime(
        "• Opus 4.6 との比較を書いた\n"
        "›\n  gpt-5.6 xhigh · Context 46% left · ~/workspace\n"
    )
    assert codex["pane_model"] == "gpt-5.6"

    # statusline が無いペインは None（会話本文からは読まない）。登録側に任せる
    assert server._parse_runtime("running Sonnet 5 here")["pane_model"] is None


def test_pane_model_comes_only_from_a_statusline():
    # 2026-09-07 WSL2 実害: statusline 未設定の Claude Code 親（sonnet-5）が
    # 「gpt-5.6-terra の子に委任」と話しただけで Codex 表示になった。
    chatter = server._parse_runtime(
        "⏺ Spawned StellarNoether on gpt-5.6-terra (medium)\n"
        "❯ \n"
        "  ⏵⏵ auto mode on (shift+tab to cycle)\n"
    )
    assert chatter["pane_model"] is None
    assert server._pane_model_for(None, "claude-code") is None

    # Codex footer before any context is consumed still counts as a statusline
    fresh = server._parse_runtime(
        "› Ask Codex to do anything\n"
        "  gpt-5.6-terra medium · ~/work/wsl-test-project\n"
    )
    assert fresh["pane_model"] == "gpt-5.6-terra"

    # A standalone Model: line is ambiguous without the input box.
    assert server._parse_runtime("Model: Default (Sonnet 5)")["pane_model"] is None

    # A pane reading that contradicts the registered program's vendor is dropped;
    # one that agrees, or has no registered vendor to compare with, is kept.
    assert server._pane_model_for("gpt-5.6", "claude-code") is None
    assert server._pane_model_for("Sonnet 5", "codex") is None
    assert server._pane_model_for("Sonnet 5", "claude-code") == "Sonnet 5"
    assert server._pane_model_for("gpt-5.6", None) == "gpt-5.6"


def test_codex_right_guillemet_prompt_still_reads_the_effort():
    parsed = server._parse_runtime(
        "» Ask Codex to do anything\n\n"
        "  GPT-6.2-Sol xhigh · Context 66% left · ~/work\n"
    )
    assert (parsed["codex_card_model"], parsed["codex_card_effort"]) == ("GPT-6.2-Sol", "xhigh")


@pytest.mark.parametrize("variant", ["Sol", "Terra", "Luna", "Astra", None])
@pytest.mark.parametrize("footer_style", ["workdir", "context"])
def test_codex_statusline_preserves_model_variant_without_effort(variant, footer_style):
    raw = "GPT-6.1" + ("-" + variant if variant else "")
    footer = (raw + " high · /workspace" if footer_style == "workdir"
              else raw + " xhigh · Context 70% left")
    parsed = server._parse_runtime("Compare with gpt-5.6-sol later.\n› \n  " + footer + "\n")

    assert parsed["pane_model"] == raw
    assert server._pane_model_for(parsed["pane_model"], "codex") == raw
    assert server._display_model(parsed["pane_model"]) == raw
    assert server._provider_of(parsed["pane_model"]) == "openai"


def test_stale_claude_approval_outside_current_tail_is_not_ask():
    text = (
        "Do you want to run this command?\n"
        "❯ 1. Yes\n"
        + "\n".join(f"later output {i}" for i in range(20))
        + "\nAPI Error: The response stopped arriving.\n❯\n"
    )

    assert server._parse_runtime(text)["act_state"] == "wait"


def test_stale_codex_approval_outside_current_tail_is_not_ask():
    text = (
        "Press enter to confirm or esc to cancel\n"
        + "\n".join(f"later output {i}" for i in range(20))
        + "\n› Ask Codex to do anything\n"
        "gpt-5.6-terra medium · ~/work\n"
    )

    assert server._parse_runtime(text)["act_state"] == "wait"


def test_fresh_claude_approval_in_current_tail_is_ask():
    text = (
        "tool request\n"
        "Do you want to run this command?\n"
        "❯ 1. Yes\n"
        "  2. Yes, and don't ask again\n"
        "  3. No\n"
    )

    assert server._parse_runtime(text)["act_state"] == "ask"


def test_fresh_codex_approval_in_current_tail_is_ask():
    text = (
        "Would you like to run the following command?\n"
        "› Yes\n"
        "  No\n"
        "Press enter to confirm or esc to cancel\n"
    )

    assert server._parse_runtime(text)["act_state"] == "ask"


_CLAUDE_INPUT = (
    "────────────────────────────────────────\n"
    "❯ \n"
    "────────────────────────────────────────\n"
    "fixture | Sonnet 5 | ctx: 33% used\n"
)
_CODEX_INPUT = "› Ask Codex to do anything\ngpt-5.6-terra medium · Context 70% left\n"
_OLD_WORK = "✽ Stewing… (18s · ↓ 1.2k tokens)\n"
_CLAUDE_USAGE_INPUT = "❯\n[Opus 5.5] | 5h 85% left | 7d 88% left\n"
_CLAUDE_ASK = "Do you want to run this command?\n❯ 1. Yes\n  2. No\n"
_CODEX_ASK = "Would you like to run this command?\n› Yes\n  No\nPress enter to confirm or esc to cancel\n"
_QUESTION = "Choose a result\n❯ 1. Option\nEnter to select · Esc to cancel\n"


_CODEX_FRAMED_INPUT = (
    "────────────────────────────────────────\n"
    "{prompt}\n"
    "────────────────────────────────────────\n"
    "  GPT-6.2-Sol ultra · ~/project · fixture\n"
    "  ← for agents · ? for shortcuts                      ⚠ 2 warnings · f2 to view\n"
)
_CODEX_FRAMED_WORK = "• Working (4m 56s • esc to interrupt)\n"


@pytest.mark.parametrize("marker", ["»", "›"], ids=["guillemet", "chevron"])
@pytest.mark.parametrize("status,seconds,display", [
    (_CODEX_FRAMED_WORK.strip(), 296, "4m56s"),
    ("• Waiting for phase-three retry (10m 38s • esc to interrupt)", 638, "10m38s"),
    ("• Preparing synthetic runtime fixtures (2m 55s • esc to interrupt)", 175, "2m55s"),
    ("─ Worked for 6m 3s ─", None, None),
], ids=["working", "waiting-with-timer", "preparing", "completed"])
def test_codex_framed_prompt_keeps_only_current_work(marker, status, seconds, display):
    tip = "\n  └ Tip: Use /status to see plan limits." if seconds else ""
    input_box = _CODEX_FRAMED_INPUT.format(prompt=f"{marker} Ask Codex to do anything")
    parsed = server._parse_runtime(status + tip + "\n\n" + input_box)
    state = "work" if seconds else "wait"
    assert (parsed["act_state"], parsed["work_secs"], parsed["work_disp"]) == (state, seconds, display)
    assert parsed["last_disp"] == (None if seconds else "6m03s")


@pytest.mark.parametrize("marker", ["»", "›"])
def test_codex_indented_prompt_ends_previous_work(marker):
    screen = (_CODEX_FRAMED_WORK + f"  {marker} newer input\n{marker} Ask Codex to do anything\n"
              "gpt-5.6-terra medium · Context 70% left")
    assert server._parse_runtime(screen)["act_state"] == "wait"


_CODEX_GUILLEMET_INPUT = _CODEX_FRAMED_INPUT.format(prompt="» Ask Codex to do anything")


@pytest.mark.parametrize("screen,state", [
    ("  " + _CODEX_FRAMED_WORK + _CODEX_GUILLEMET_INPUT, "wait"),
    (_CODEX_FRAMED_WORK + _CODEX_FRAMED_INPUT.format(prompt="  » Ask Codex to do anything"), "wait"),
    ("```text\n" + _CODEX_FRAMED_WORK + _CODEX_GUILLEMET_INPUT + "```\n", "wait"),
    (_CODEX_FRAMED_INPUT.format(prompt="» Draft with a spinner:\n  " + _CODEX_FRAMED_WORK.rstrip()), "wait"),
    (_CODEX_FRAMED_WORK + _CODEX_FRAMED_INPUT.format(prompt="» 1. Continue"), "wait"),
    (_CODEX_FRAMED_WORK + "\n• The requested checks passed.\n\n" + _CODEX_GUILLEMET_INPUT, "wait"),
    (_CODEX_FRAMED_WORK + "\n• Waiting for external CI to finish.\n\n" + _CODEX_GUILLEMET_INPUT, "wait"),
    (_CODEX_FRAMED_WORK + _CODEX_GUILLEMET_INPUT + "\n" + _QUESTION, "question"),
    (_CODEX_FRAMED_WORK + _CODEX_GUILLEMET_INPUT + "\n" + _CODEX_ASK, "ask"),
], ids=["indented-spinner", "indented-prompt", "fence", "draft", "numbered-option",
        "completed-reply", "external-ci-reply", "question", "approval"])
def test_codex_guillemet_prompt_preserves_activity_boundaries(screen, state):
    parsed = server._parse_runtime(screen)
    assert (parsed["act_state"], parsed["work_secs"], parsed["work_disp"]) == (state, None, None)


def test_claude_auto_mode_without_statusline_keeps_current_work():
    # Claude Code 2.1.291 screen reported in #465; the tip text is synthetic.
    text = (Path(__file__).parent / 'fixtures/claude-auto-mode-work.txt').read_text()
    assert server._runtime_activity(text) == (
        'work', '· Effecting… (43s · ↓ 3.4k tokens)')
    parsed = server._parse_runtime(text)
    assert (parsed['act_state'], parsed['work_secs'], parsed['work_disp']) == ('work', 43, '43s')
    assert parsed['ctx_used'] is None and parsed['pane_model'] is None


@pytest.mark.parametrize('footer', [
    '⏵⏵ auto mode on',
    '  ⏵⏵ auto mode on (shift+tab to cycle)',
    '  ⏵⏵ accept edits on (shift+tab to cycle)',
    '  ⏵⏵ accept edits on (shift+tab to cycle) · ← 1 agent',
])
@pytest.mark.parametrize('current,state', [
    (_OLD_WORK, 'work'),
    ('', 'wait'),
    (_OLD_WORK + '\n⏺ Finished the requested work.\n', 'wait'),
])
def test_claude_mode_footer_without_statusline_needs_current_work(footer, current, state):
    composer = '────────────────────────────────────────\n❯\n────────────────────────────────────────\n'
    assert server._runtime_activity(current + composer + footer)[0] == state


@pytest.mark.parametrize('footer', [
    'The footer reads ⏵⏵ auto mode on (shift+tab to cycle).',
    '> ⏵⏵ auto mode on (shift+tab to cycle)',
    '⏵⏵ auto mode on is a setting, not a work indicator.',
    '⏵⏵ accept edits on means edits need no approval.',
    '⏵⏵ ordinary conversation',
    '⏵⏵ unknown mode on (shift+tab to cycle)',
    '⏵⏵ auto mode only',
    '⏵⏵ auto mode on (shift+tab to cycle)\nAn ordinary reply follows.',
])
def test_claude_mode_mentions_do_not_identify_a_composer(footer):
    assert server._runtime_activity(_OLD_WORK + '❯\n' + footer) == ('wait', '')


def test_current_claude_usage_footer_keeps_spinner_without_context():
    text = ("⏺ Running a synthetic task · 1m 1s\n"
            "  ⎿  $ synthetic command\n"
            "✻ Herding… (54m 18s · ↓ 134.2k tokens)\n" + _CLAUDE_USAGE_INPUT)
    parsed = server._parse_runtime(text)
    assert parsed['act_state'] == 'work'
    assert parsed['work_secs'] == 3258
    assert parsed['ctx_used'] is None and parsed['pane_model'] is None


@pytest.mark.parametrize('history', [
    _OLD_WORK + '\n⏺ Finished the requested work.\n',
    _OLD_WORK + '\n✻ Worked for 6s · done 6:39 PM\n',
    '```text\n' + _OLD_WORK + '```\n',
])
def test_claude_usage_footer_does_not_revive_history(history):
    parsed = server._parse_runtime(history + _CLAUDE_USAGE_INPUT)
    assert parsed['act_state'] == 'wait'
    assert parsed['work_secs'] is None and parsed['ctx_used'] is None


@pytest.mark.parametrize('footer', [
    '[Opus 5.5] | 5h 101% left | 7d 88% left',
    '[Opus 5.5] | 5h 85% left',
    'Example: [Opus 5.5] | 5h 85% left | 7d 88% left',
])
def test_claude_usage_footer_near_matches_do_not_imply_work(footer):
    parsed = server._parse_runtime(_OLD_WORK + '\n⏺ Finished.\n❯\n' + footer + '\n')
    assert parsed['act_state'] == 'wait'
    assert parsed['work_secs'] is None


@pytest.mark.parametrize("history,current,state", [
    (_OLD_WORK + "\n⏺ Finished the requested work.\n\n", _CLAUDE_INPUT, "wait"),
    (_OLD_WORK + "\n✻ Worked for 6s · done 6:39 PM\n", _CLAUDE_INPUT, "wait"),
    ("• Working (18s • esc to interrupt)\n\n• Finished.\n\n", _CODEX_INPUT, "wait"),
    ("The example mentions esc to interrupt and · 1.2k tokens.\n\n", _CLAUDE_INPUT, "wait"),
    ("```text\n" + _OLD_WORK + "```\n", _CLAUDE_INPUT, "wait"),
    (_OLD_WORK + "\n", _CLAUDE_ASK, "ask"),
    (_OLD_WORK + "\n", "\n".join("  " + row for row in _CLAUDE_ASK.splitlines()), "ask"),
    (_OLD_WORK + "\n", _CODEX_ASK, "ask"),
    (_OLD_WORK + "\n", _QUESTION, "question"),
    (_CLAUDE_ASK + "\n⏺ Permission was granted; the task is complete.\n", _CLAUDE_INPUT, "wait"),
    (_QUESTION + "\n⏺ Your answer was recorded.\n", _CLAUDE_INPUT, "wait"),
])
def test_current_terminal_activity_ignores_history(history, current, state):
    parsed = server._parse_runtime(history + current)
    assert parsed["act_state"] == state
    assert parsed["work_secs"] is None
    assert parsed["work_disp"] is None


@pytest.mark.parametrize("current,footer,seconds", [
    ("✳ Stewing… (7s · ↓ 1.1k tokens)\n", _CLAUDE_INPUT, 7),
    ("✽ Inspecting files…\n", _CLAUDE_INPUT, None),
    ("✽\n Inspecting files…\n", _CLAUDE_INPUT, None),
    ("✽ Inspecting several\n wrapped task labels…\n", _CLAUDE_INPUT, None),
    ("✽ Inspecting several\n wrapped task\n labels…\n", _CLAUDE_INPUT, None),
    ("✽\n", _CLAUDE_INPUT, None),
    ("• Working (2s • esc to interrupt)\n", _CODEX_INPUT, 2),
    ("▌ Thinking (2s • esc to interrupt)\n", _CODEX_INPUT, 2),
    ("● Working (2s • esc to interrupt)\n", _CODEX_INPUT, 2),
    ("• Starting MCP servers (2/3): fixture (0s • esc to interrupt)\n", _CODEX_INPUT, 0),
    ("• Working (5s • esc to interrupt) · 2 background terminals running · /ps to view · /stop to close\n",
     _CODEX_INPUT, 5),
])
def test_current_terminal_activity_keeps_work_with_an_input_prompt(current, footer, seconds):
    # Old completed controls and an old elapsed time must not win either way.
    parsed = server._parse_runtime(_OLD_WORK + _CLAUDE_ASK + _QUESTION + "\n" + current + footer)
    assert parsed["act_state"] == "work"
    assert parsed["work_secs"] == seconds
    assert parsed["work_disp"] == (None if seconds is None else f"{seconds}s")


_CLAUDE_NAMED_INPUT = (
    "──────────────────────────────── FixtureAgent ─\n"
    "❯\xa0\n"
    "────────────────────────────────────────\n"
    "fixture | Opus 5.5 | ctx: 80% used\n"
    "  ⏵⏵ auto mode on (shift+tab to cycle)\n"
)


@pytest.mark.parametrize("current", [
    "✢ Orbiting… (running Stop hook · 7s · ↓ 303 tokens)\n",
    "✢ Orbiting… (running Stop hook · 7s · ↓ 303 tokens)\n"
    "                                  ✔ Update installed · Restart to update\n",
])
def test_claude_work_above_a_named_input_border_is_work(current):
    # Claude Code 2.1.307 puts the session name in the input box's top border.
    parsed = server._parse_runtime("⏺ Earlier reply.\n\n" + current + _CLAUDE_NAMED_INPUT)
    assert parsed["act_state"] == "work"
    assert parsed["work_disp"] == "7s"


def test_reply_above_a_named_input_border_is_not_work():
    parsed = server._parse_runtime(_OLD_WORK + "\n⏺ Finished the requested work.\n\n" + _CLAUDE_NAMED_INPUT)
    assert parsed["act_state"] == "wait"


# Transcribed from a 39-column pane (2026-11-30). The custom status line is
# clipped before "used", which must not hide the live spinner above the input.
_CLAUDE_39_COL_WORK = (
    '     cd "/path/to/some/project" && for f in\n'
    '     models/MODEL_*v1.3.229*.md; d…\n'
    '\n'
    '✶ Determining… (5m 3s · thinking)\n'
    '   ✔ Update installed · Restart to u…\n'
    '─────────────────────── StarryGalileo ─\n'
    '❯ \n'
    '───────────────────────────────────────\n'
    '  Local AI | Sonnet 5.5 | ctx: 36% u…\n'
    '  ⏵⏵ auto mode on · ⧉ 3 · esc to int…\n'
)


def test_narrow_claude_work_survives_a_clipped_statusline():
    parsed = server._parse_runtime(_CLAUDE_39_COL_WORK)
    assert (parsed['act_state'], parsed['work_secs'], parsed['work_disp']) == (
        'work', 303, '5m03s')
    # A clipped "u…" is composer chrome only; it must not invent ctx_used.
    assert parsed['ctx_used'] is None


@pytest.mark.parametrize('status', [
    '✶ Determining… (5m 3s · thinking)',
    '✶ Determining… (5m 3s · ↓ 23.2k tokens)',
    '✶ Determining… (5m 3s · thought for 2s)',
])
@pytest.mark.parametrize('notice', [True, False])
def test_narrow_claude_work_shapes(status, notice):
    lines = _CLAUDE_39_COL_WORK.splitlines()
    lines[3] = status
    if not notice:
        del lines[4]
    parsed = server._parse_runtime('\n'.join(lines) + '\n')
    assert parsed['act_state'] == 'work'
    assert parsed['work_secs'] == 303


def test_wide_claude_work_keeps_the_existing_shape():
    screen = (
        '✶ Determining… (5m 3s · ↓ 23.2k tokens)\n'
        '────────────────────────────────────────────────────────────────────────────────\n'
        '❯ \n'
        '────────────────────────────────────────────────────────────────────────────────\n'
        '  Local AI | Sonnet 5.5 | ctx: 36% used\n'
        '  ⏵⏵ auto mode on (shift+tab to cycle) · ⧉ 3 · esc to interrupt\n'
    )
    parsed = server._parse_runtime(screen)
    assert (parsed['act_state'], parsed['work_secs'], parsed['ctx_used']) == ('work', 303, 36)


@pytest.mark.parametrize('marker', [
    '✻ Cooked for 8s',
    '⏺ The parser keeps the last line…',
])
def test_narrow_claude_completion_and_reply_ellipsis_are_not_work(marker):
    screen = (_CLAUDE_39_COL_WORK
              .replace('✶ Determining… (5m 3s · thinking)', marker)
              .replace('⏵⏵ auto mode on · ⧉ 3 · esc to int…', '⏵⏵ auto mode on'))
    parsed = server._parse_runtime(screen)
    assert parsed['act_state'] == 'wait'
    assert parsed['work_secs'] is None


def test_narrow_claude_clipped_interrupt_hint_is_work_between_spinner_renders():
    screen = (_CLAUDE_39_COL_WORK
              .replace('✶ Determining… (5m 3s · thinking)\n', '⏺ Running the command.\n'))
    parsed = server._parse_runtime(screen)
    assert (parsed['act_state'], parsed['work_disp']) == ('work', None)


@pytest.mark.parametrize('hint', ['type esc to int…', 'esc to cancel…', 'esc to'])
def test_narrow_claude_footer_prose_does_not_invent_work(hint):
    screen = (_CLAUDE_39_COL_WORK
              .replace('✶ Determining… (5m 3s · thinking)\n', '⏺ Finished.\n')
              .replace('esc to int…', hint))
    assert server._parse_runtime(screen)['act_state'] == 'wait'


def test_claude_completion_timestamp_does_not_join_the_update_hint():
    # Reproduce the completion and tip rows from an idle Channels pane.
    current = (
        "✻ Worked for 1s · done 7:15 PM\n"
        "  new task? /clear to save 150.4k to… · ✔ Update installed · /restart to apply\n"
    )
    parsed = server._parse_runtime(_OLD_WORK + "\n" + current + _CLAUDE_NAMED_INPUT)
    assert (parsed["act_state"], parsed["work_secs"], parsed["last_disp"]) == ("wait", None, "1s")


@pytest.mark.parametrize("mode", [
    "auto mode on · 2 shells · ⧉ index{interrupt} · ↓ to manage",
    "auto mode on (shift+tab to cycle) · ⧉ 3{interrupt}",
    "accept edits on (shift+tab to cycle){interrupt}",
])
@pytest.mark.parametrize("interrupt,state", [
    (" · esc to interrupt", "work"),
    (" · type esc to interrupt in the example", "wait"),
    ("", "wait"),
])
def test_claude_mode_footer_reports_work_when_spinner_is_absent(mode, interrupt, state):
    # Between renders, the composer can still offer interruption while the
    # spinner is absent. Background shells also appear in the idle footer.
    screen = (
        "⏺ Bash(synthetic command)\n"
        "  ⎿  Done\n"
        "                                     ✘ Auto-update failed · Run claude doctor\n"
        + _CLAUDE_NAMED_INPUT.rsplit("  ⏵⏵", 1)[0]
        + "  ⏵⏵ " + mode.format(interrupt=interrupt) + "\n"
    )
    assert server._runtime_activity(screen, unknown=None)[0] == state
    assert server._parse_runtime(screen)["work_disp"] is None


def test_long_codex_work_with_background_terminals_and_tip_is_work():
    # Codex appends the exact background-terminal summary after the interrupt
    # hint and may show a tip line under it while work continues for minutes.
    current = (
        "• Working (48m 48s • esc to interrupt) · 1 background terminal running · /ps to view · /stop to close\n"
        "  └ Tip: Use /side to start a side conversation in a temporary fork without polluting the main thread.\n")
    parsed = server._parse_runtime(_OLD_WORK + current + _CODEX_INPUT)
    assert parsed["act_state"] == "work"
    assert parsed["work_secs"] == 2928
    assert parsed["work_disp"] == "48m48s"


_CODEX_WRAPPED_WEEKLY_INPUT = (
    "› Ask Codex to do anything\n\n"
    "  GPT-6.2-Sol high · Context 74% left · ~/workspace ·\n"
    "  weekly 50% left\n"
    "  ← for agents · ? for shortcuts                 ⚠ 3 warnings · f2 to view\n"
)


@pytest.mark.parametrize("status,seconds,display", [
    ("• Working (11s • esc to interrupt)", 11, "11s"),
    ("• Working (10m 58s • esc to interrupt) · 1 background terminal running · /ps to…", 658, "10m58s"),
])
@pytest.mark.parametrize("separator", ["\n", "\n\n"])
def test_codex_work_above_wrapped_weekly_footer(status, seconds, display, separator):
    footer = _CODEX_WRAPPED_WEEKLY_INPUT.replace("anything\n\n", "anything" + separator)
    screen = status + "\n  └ Tip: A synthetic tip.\n\n" + footer
    parsed = server._parse_runtime(screen)
    assert (parsed["act_state"], parsed["work_secs"], parsed["work_disp"]) == ("work", seconds, display)
    assert parsed["ctx_used"] == 26
    assert parsed["pane_model"] == "GPT-6.2-Sol"
    assert parsed["codex_card_effort"] == "high"


def test_wrapped_weekly_footer_without_current_codex_work_is_idle():
    screen = "• Working (10m 58s • esc to…\n\n• Finished.\n\n" + _CODEX_WRAPPED_WEEKLY_INPUT
    assert server._runtime_activity(screen, unknown=None) == ("wait", "")


def test_codex_work_above_three_row_footer_preserves_minutes():
    screen = (
        "• Working (1m 32s • esc to interrupt)\n\n\n"
        "› Ask Codex to do anything\n\n"
        "  GPT-6.2-Sol high · Context 46% left ·\n"
        "  ~/workspace · weekly\n"
        "  50% left\n"
        "  ← for agents         ⚠ 5 warnings · f2 to view\n"
    )
    parsed = server._parse_runtime(screen)
    assert (parsed["act_state"], parsed["work_secs"], parsed["work_disp"]) == ("work", 92, "1m32s")
    assert parsed["ctx_used"] == 54
    assert parsed["pane_model"] == "GPT-6.2-Sol"


@pytest.mark.parametrize("footer", [
    _CODEX_WRAPPED_WEEKLY_INPUT.replace("~/workspace ·", "~/workspace"),
    _CODEX_WRAPPED_WEEKLY_INPUT.replace("weekly 50%", "weekly 101%"),
    _CODEX_WRAPPED_WEEKLY_INPUT.replace("  weekly 50%", "  Example: weekly 50%"),
    _CODEX_WRAPPED_WEEKLY_INPUT.replace("› Ask Codex", "❯ Ask Claude"),
])
def test_unverified_codex_weekly_footer_does_not_admit_truncated_work(footer):
    screen = "• Working (10m 58s • esc to…\n\n" + footer
    assert server._runtime_activity(screen, unknown=None) == (None, "")
    assert server._parse_runtime(screen)["pane_model"] is None


_CODEX_PASTED_INPUT = "› [Pasted Content 2217 chars]\n\n"
_CODEX_TASK_FOOTER = "  GPT-6.2-Sol xhigh · ~/workspace · Read task\n"
_CODEX_STARTUP_ROW = "  Waiting for startup  · esc cancel\n"
_CODEX_SHORTCUT_ROW = "  ← for agents · ? for shortcuts\n"
_CODEX_STARTUP_WORK = "• Working (5m 19s • esc to interrupt)\n\n\n"


@pytest.mark.parametrize("extra_rows", [
    "  instructions\n" + _CODEX_SHORTCUT_ROW,
    "  instructions for the first run and check\n  before running\n" + _CODEX_SHORTCUT_ROW,
    _CODEX_STARTUP_ROW,
    "  instructions\n" + _CODEX_STARTUP_ROW,
    _CODEX_STARTUP_ROW + _CODEX_SHORTCUT_ROW,
    _CODEX_SHORTCUT_ROW + _CODEX_STARTUP_ROW,
    "  instructions\n" + _CODEX_STARTUP_ROW + _CODEX_SHORTCUT_ROW,
])
def test_codex_work_above_task_and_startup_footers(extra_rows):
    screen = _CODEX_PASTED_INPUT + _CODEX_TASK_FOOTER + extra_rows
    parsed = server._parse_runtime(_CODEX_STARTUP_WORK + screen)
    assert (parsed["act_state"], parsed["work_secs"], parsed["work_disp"]) == ("work", 319, "5m19s")
    assert parsed["pane_model"] == "GPT-6.2-Sol"
    assert parsed["codex_card_effort"] == "xhigh"
    assert server._runtime_activity(screen, unknown=None) == ("wait", "")


def test_codex_task_label_can_start_on_the_next_row():
    footer = _CODEX_TASK_FOOTER.replace("Read task\n", "\n  Read task instructions\n")
    screen = _CODEX_STARTUP_WORK + _CODEX_PASTED_INPUT + footer + _CODEX_SHORTCUT_ROW
    assert server._runtime_activity(screen, unknown=None) == ("work", _CODEX_STARTUP_WORK.strip())


def test_codex_task_label_can_wrap_before_digits():
    footer = _CODEX_TASK_FOOTER.replace("Read task\n", "Check v\n  172 follow-up\n")
    screen = _CODEX_STARTUP_WORK + _CODEX_PASTED_INPUT + footer + _CODEX_SHORTCUT_ROW
    assert server._runtime_activity(screen, unknown=None) == ("work", _CODEX_STARTUP_WORK.strip())


@pytest.mark.parametrize("history", [
    _CODEX_STARTUP_WORK + "• Finished.\n\n",
    _CODEX_STARTUP_WORK + "  Command output has finished.\n\n",
    _CODEX_STARTUP_WORK + "  └ Command output has finished.\n\n",
    "  esc to interrupt\n\n",
    "  ✽ Stewing… (5s · ↓ 42 tokens)\n\n",
    "• Working on an unrelated example (5s)\n\n",
    "  " + _CODEX_STARTUP_WORK,
    "> " + _CODEX_STARTUP_WORK,
    "```text\n" + _CODEX_STARTUP_WORK + "```\n\n",
])
def test_codex_task_and_startup_footer_does_not_revive_quoted_work(history):
    screen = history + _CODEX_PASTED_INPUT + _CODEX_TASK_FOOTER + "  instructions\n" + _CODEX_STARTUP_ROW
    assert server._runtime_activity(screen, unknown=None) == ("wait", "")
    assert server._parse_runtime(screen)["work_secs"] is None


def test_codex_native_tip_and_usage_warning_can_follow_current_work():
    screen = (
        _CODEX_STARTUP_WORK.rstrip() + "\n  └ Tip: Use a side conversation.\n\n"
        "      ⚠ weekly limit: only 1% left · /status\n\n"
        + _CODEX_PASTED_INPUT + _CODEX_TASK_FOOTER + "  instructions\n" + _CODEX_STARTUP_ROW
    )
    assert server._runtime_activity(screen, unknown=None) == ("work", _CODEX_STARTUP_WORK.strip())


@pytest.mark.parametrize("fields", [
    "~/workspace", "Context 70% left", "Context 70% left · ~/workspace", "~/workspace · weekly 100% left",
])
def test_codex_startup_accepts_complete_model_fields(fields):
    footer = f"  GPT-6.2-Sol xhigh · {fields}\n" + _CODEX_STARTUP_ROW
    assert server._runtime_activity(_CODEX_STARTUP_WORK + _CODEX_PASTED_INPUT + footer) == (
        "work", _CODEX_STARTUP_WORK.strip())


def test_codex_startup_and_shortcuts_can_follow_the_wrapped_weekly_footer():
    head, shortcuts = _CODEX_WRAPPED_WEEKLY_INPUT.rstrip().rsplit("\n", 1)
    screen = _CODEX_STARTUP_WORK + head + "\n" + _CODEX_STARTUP_ROW + shortcuts + "\n"
    assert server._runtime_activity(screen, unknown=None) == ("work", _CODEX_STARTUP_WORK.strip())


@pytest.mark.parametrize("suffix", [
    _CODEX_STARTUP_ROW,
    "  GPT-6.2-Sol xhigh · ordinary transcript prose\n" + _CODEX_STARTUP_ROW,
    "  GPT-6.2-Sol xhigh · ordinary transcript prose ·\n  weekly 50% left\n" + _CODEX_STARTUP_ROW,
    "  GPT-6.2-Sol xhigh · Context 101% left\n" + _CODEX_STARTUP_ROW,
    "  GPT-6.2-Sol xhigh · ~/workspace · weekly 101% left\n" + _CODEX_STARTUP_ROW,
    "  GPT-6.2-Sol xhigh · ~/workspace · weekly 101% left\n" + _CODEX_SHORTCUT_ROW,
    _CODEX_TASK_FOOTER.replace("~/workspace", "workspace") + "  instructions\n",
    _CODEX_TASK_FOOTER + "  instructions\n",
    _CODEX_TASK_FOOTER + "  instructions\n  before running\n" + _CODEX_SHORTCUT_ROW,
    _CODEX_TASK_FOOTER + "  instructions\n  before\n  running\n",
    _CODEX_TASK_FOOTER + "\n  instructions\n",
    _CODEX_TASK_FOOTER + "    instructions\n",
    _CODEX_TASK_FOOTER + "  > quoted output\n",
    _CODEX_TASK_FOOTER + "  ```text\n",
    _CODEX_TASK_FOOTER + "  2. Continue\n" + _CODEX_STARTUP_ROW,
    _CODEX_TASK_FOOTER + "  2.\n" + _CODEX_STARTUP_ROW,
    _CODEX_TASK_FOOTER + _CODEX_STARTUP_ROW + _CODEX_SHORTCUT_ROW + _CODEX_STARTUP_ROW,
    _CODEX_TASK_FOOTER + "  Waiting for startup  · esc cancel the operation\n",
    _CODEX_TASK_FOOTER + _CODEX_STARTUP_ROW.lower(),
    _CODEX_TASK_FOOTER + _CODEX_STARTUP_ROW + "  Example follows\n",
])
def test_codex_output_resembling_a_task_or_startup_footer_is_unknown(suffix):
    screen = _CODEX_STARTUP_WORK + _CODEX_PASTED_INPUT + suffix
    assert server._runtime_activity(screen, unknown=None) == (None, "")


@pytest.mark.parametrize("control", ["", _CODEX_STARTUP_ROW, _CODEX_SHORTCUT_ROW])
@pytest.mark.parametrize("prose", [
    "This sentence is ordinary transcript text and should stay outside the task footer.",
    "例文 この行は入力欄のフッターから独立した本文です。",
])
def test_codex_task_wrap_rejects_prose_too_wide_for_the_previous_row(control, prose):
    footer = f"  GPT-6.2-Sol xhigh · ~ · Demo\n  {prose}\n"
    screen = _CODEX_STARTUP_WORK + _CODEX_PASTED_INPUT + footer + control
    assert server._runtime_activity(screen, unknown=None) == (None, "")


def test_codex_wide_shortcut_row_rules_out_an_apparent_task_wrap():
    warning = "⚠ 2 warnings · f2 to view"
    shortcut = _CODEX_SHORTCUT_ROW.rstrip().ljust(90 - len(warning)) + warning
    footer = f"  GPT-6.2-Sol xhigh · ~ · Demo\n  This is commentary.\n{shortcut}\n"
    screen = _CODEX_STARTUP_WORK + _CODEX_PASTED_INPUT + footer
    assert server._runtime_activity(screen, unknown=None) == (None, "")


@pytest.mark.parametrize("control", [_CODEX_STARTUP_ROW, _CODEX_SHORTCUT_ROW])
@pytest.mark.parametrize("separator", [" ·  ", "  ·\t"])
@pytest.mark.parametrize("percent,state", [(100, "work"), (101, None)])
def test_codex_weekly_field_validates_even_with_padded_separator(control, separator, percent, state):
    footer = f"{_CODEX_TASK_FOOTER.rstrip()}{separator}weekly {percent}% left\n"
    screen = _CODEX_STARTUP_WORK + _CODEX_PASTED_INPUT + footer + control
    assert server._runtime_activity(screen, unknown=None)[0] == state


@pytest.mark.parametrize("prompt", [
    "  › [Pasted Content 2217 chars]\n\n", "› 1. Continue\n\n", "› 1.\n\n", "❯\n\n", "› Example:\n",
])
def test_codex_task_footer_requires_a_codex_composer_prompt(prompt):
    screen = _CODEX_STARTUP_WORK + prompt + _CODEX_TASK_FOOTER + "  instructions\n" + _CODEX_STARTUP_ROW
    assert server._runtime_activity(screen, unknown=None) == (None, "")


@pytest.mark.parametrize("opening,closing", [
    ("```text\n", "```\n"), ("```\n", "```\n"), ("```text\n", ""),
    ("  ~~~text\n", ""), ("````text\n", "```\n"),
])
def test_fenced_codex_startup_example_does_not_identify_a_composer(opening, closing):
    example = _CODEX_STARTUP_WORK + _CODEX_PASTED_INPUT + _CODEX_TASK_FOOTER + "  instructions\n" + _CODEX_STARTUP_ROW
    assert server._runtime_activity(opening + example + closing, unknown=None) == (None, "")


def test_codex_work_after_a_closed_fence_is_current():
    screen = "```text\nExample output\n```\n\n" + _CODEX_STARTUP_WORK + _CODEX_PASTED_INPUT
    assert server._runtime_activity(screen + _CODEX_TASK_FOOTER + _CODEX_STARTUP_ROW) == (
        "work", _CODEX_STARTUP_WORK.strip())


@pytest.mark.parametrize("working,footer,seconds", [
    (_CODEX_STARTUP_WORK, _CODEX_INPUT, 319),
    (_OLD_WORK, _CLAUDE_INPUT, 18),
    (_CODEX_STARTUP_WORK, _CODEX_PASTED_INPUT + _CODEX_TASK_FOOTER + _CODEX_STARTUP_ROW, 319),
])
def test_current_work_survives_a_closing_fence_from_clipped_history(working, footer, seconds):
    screen = "previous code output\n```\n\n" + working + footer
    parsed = server._parse_runtime(screen)
    assert (parsed["act_state"], parsed["work_secs"]) == ("work", seconds)


def test_current_codex_approval_after_task_and_startup_footer_is_ask():
    screen = _CODEX_STARTUP_WORK + _CODEX_PASTED_INPUT + _CODEX_TASK_FOOTER + "  instructions\n" + _CODEX_STARTUP_ROW
    assert server._runtime_activity(screen + "\n" + _CODEX_ASK, unknown=None) == ("ask", "")


@pytest.mark.parametrize("suffix", [
    " · 0 background terminals running · /ps to view · /stop to close",
    " · 1 background terminal running · /ps to view · /stop to close; arbitrary output",
    " · arbitrary output",
])
def test_long_codex_work_rejects_unknown_trailing_text(suffix):
    current = "• Working (48m 48s • esc to interrupt)" + suffix + "\n"
    assert server._parse_runtime(current + _CODEX_INPUT)["act_state"] == "wait"


# Literal Codex status shapes at 20/28/40/80 columns. The 28-column row is
# transcribed from the reported narrow pane; wider panes retain the full hint.
_NARROW_CODEX_WORK = [
    (20, '• Working (11m 57s …', 717, '11m57s'),
    (28, '• Working (11m 57s • esc to…', 717, '11m57s'),
    (40, '• Working (11m 57s • esc to interrupt)', 717, '11m57s'),
    (80, '• Working (11m 57s • esc to interrupt)', 717, '11m57s'),
]


def _codex_input_at_width(columns):
    rows = ['› Ask Codex to do anything', 'GPT-6.1-Sol high · Context 70% left']
    return '\n'.join(row if len(row) <= columns else row[:columns - 1] + '…' for row in rows) + '\n'


@pytest.mark.parametrize('columns,status,seconds,display', _NARROW_CODEX_WORK)
def test_codex_work_status_at_narrow_widths(columns, status, seconds, display):
    assert len(status) <= columns
    parsed = server._parse_runtime('• Earlier reply.\n\n' + status + '\n\n' + _codex_input_at_width(columns))
    assert parsed['act_state'] == 'work'
    assert parsed['work_secs'] == seconds
    assert parsed['work_disp'] == display


@pytest.mark.parametrize('status,seconds,display', [
    ('• Working…', None, None), ('• Working (…', None, None),
    ('• Working (11…', None, None), ('• Working (11m…', 660, '11m'),
    ('• Working (11m 5…', 660, '11m'),
    ('▌ Thinking (1h 2m…', 3720, '1h02m'),
    ('● Working (1h 2m 3s • esc to inter…', 3723, '1h02m'),
    ('• Working (11m 57s • esc to interrupt) · 1 background termin…', 717, '11m57s'),
    ('• Working (11m 57s • esc to interrupt) · 2 background terminals running · /ps…', 717, '11m57s'),
    ('✻ Working… (12s · esc to…', 12, '12s'),
])
def test_truncated_work_reports_only_readable_elapsed_units(status, seconds, display):
    parsed = server._parse_runtime(status + '\n' + _CODEX_INPUT)
    assert parsed['act_state'] == 'work'
    assert parsed['work_secs'] == seconds
    assert parsed['work_disp'] == display


@pytest.mark.parametrize('columns,status,seconds,display', _NARROW_CODEX_WORK)
@pytest.mark.parametrize('later', ['• Finished the task.\n', '  ⏺ Finished the task.\n',
    'Press enter to confirm or esc to cancel\n• Finished.\n'])
def test_narrow_codex_work_in_scrollback_does_not_revive(columns, status, seconds, display, later):
    parsed = server._parse_runtime(status + '\n\n' + later + _codex_input_at_width(columns))
    assert parsed['act_state'] == 'wait'
    assert parsed['work_secs'] is None
    assert parsed['work_disp'] is None


@pytest.mark.parametrize('text', [
    '', '• Finished the task.\n', '> • Working…\n', 'The pane says • Working…\n',
    '```text\n• Working (11m 57s • esc to…\n```\n',
    '• Working on the documentation…\n', '• Working (finished the task…\n',
    '• Working (11m 57s • arbitrary output…\n',
    '• Working (11m 57s • esc to interrupt) · arbitrary output…\n',
    '• Working (11m 57s • esc to interrupt) · 0 background terminals…\n',
    '• Working (11m 57s • esc to interrupt) · 2 background terminal running…\n',
])
def test_missing_or_quoted_narrow_work_is_wait(text):
    parsed = server._parse_runtime(text + _CODEX_INPUT)
    assert parsed['act_state'] == 'wait'
    assert parsed['work_disp'] is None


def test_runtime_clears_narrow_work_time_after_current_status_disappears(monkeypatch):
    captures = iter([
        SimpleNamespace(returncode=0, stdout='• Working (11m 57s • esc to…\n' + _codex_input_at_width(28)),
        SimpleNamespace(returncode=0, stdout='• Working (11m 57s • esc to…\n• Finished.\n' + _codex_input_at_width(28)),
    ])
    ticks = iter((0.0, 10.0))
    monkeypatch.setattr(server.time, 'monotonic', lambda: next(ticks))
    monkeypatch.setattr(server, '_tmux_run', lambda *args, **kwargs: next(captures))
    monkeypatch.setattr(server, '_rt_cache', {})
    monkeypatch.setattr(server, '_provider_captures', {})
    first = server._agent_runtime('FixtureAgent', session_created=101, session_id='$1')
    assert first['act_state'] == 'work' and first['work_disp'] == '11m57s'
    second = server._agent_runtime('FixtureAgent', session_created=101, session_id='$1')
    assert second['act_state'] == 'wait'
    assert second['work_secs'] is None and second['work_disp'] is None


def test_pathological_codex_elapsed_line_does_not_block_runtime_parser():
    text = '• Working (' + ' ' * 16000 + 'x…\n' + _CODEX_INPUT
    start = perf_counter()
    parsed = server._parse_runtime(text)
    duration = perf_counter() - start
    assert parsed['act_state'] == 'wait'
    assert parsed['work_secs'] is None and parsed['work_disp'] is None
    # The normal parser takes milliseconds here; leave room for slow CI hosts.
    assert duration < 0.25, f'pathological status took {duration:.3f}s'


@pytest.mark.parametrize('status', ['• Working (11m 57s • esc to…', '• Working…'])
@pytest.mark.parametrize('indent', ['', '    '])
@pytest.mark.parametrize('footer', ['❯\n Opus 5 | ctx: 42% used\n', '›\n Opus 5 | ctx: 42% used\n'])
def test_codex_truncated_quote_above_other_provider_footer_is_wait(status, indent, footer):
    parsed = server._parse_runtime('⏺ Captured child status:\n\n' + indent + status + '\n\n' + footer)
    assert parsed['act_state'] == 'wait'
    assert parsed['work_secs'] is None and parsed['work_disp'] is None


@pytest.mark.parametrize('status', ['• Working (11m 57s • esc to…', '• Working…'])
@pytest.mark.parametrize('indent', [' ', '    '])
def test_indented_codex_truncated_quote_above_codex_composer_is_wait(status, indent):
    parsed = server._parse_runtime('• Captured example:\n\n' + indent + status + '\n' + _CODEX_INPUT)
    assert parsed['act_state'] == 'wait'
    assert parsed['work_secs'] is None and parsed['work_disp'] is None


@pytest.mark.parametrize('footer', ['', '›\n', '›\n? for shortcuts\n'])
def test_codex_truncated_status_requires_codex_composer_and_footer(footer):
    parsed = server._parse_runtime('• Working (11m 57s • esc to…\n' + footer)
    assert parsed['act_state'] == 'wait'
    assert parsed['work_disp'] is None

# Transcribed from the operator-supplied hook review screenshot. This is not
# the repository's older folder-access trust fixture.
_HOOK_REVIEW = (
    "Hooks need review\n"
    "1 hook is new or changed.\n"
    "Hooks can run outside the sandbox after you trust them.\n\n"
    "› 1. Review hooks\n"
    "  2. Trust all and continue\n"
    "  3. Continue without trusting (hooks won't run)\n\n"
    "enter confirm · esc skip\n"
)


@pytest.mark.parametrize("history", ["", _OLD_WORK + "\n"])
def test_current_hook_review_is_approval(history):
    parsed = server._parse_runtime(history + _HOOK_REVIEW)
    assert parsed["act_state"] == "ask"
    assert parsed["work_disp"] is None


@pytest.mark.parametrize("text", [
    "The Hooks need review screen offers Review hooks or Trust all and continue.\n",
    "```text\n" + _HOOK_REVIEW + "```\n" + _CLAUDE_INPUT,
    _HOOK_REVIEW.replace("  3. Continue without trusting (hooks won't run)\n", ""),
    _HOOK_REVIEW.replace("enter confirm · esc skip", ""),
])
def test_quoted_or_incomplete_hook_review_is_not_approval(text):
    assert server._parse_runtime(text)["act_state"] == "wait"


def test_current_work_after_hook_review_remains_work():
    parsed = server._parse_runtime(_HOOK_REVIEW + "\n• Working (3s • esc to interrupt)\n" + _CODEX_INPUT)
    assert parsed["act_state"] == "work"
    assert parsed["work_disp"] == "3s"


_COMPUTER_USE_PERMISSIONS_NARROW = '''\
──────────────────────────
  Computer use needs
  macOS permissions


   Accessibility: ✘ not
   granted
   Screen Recording: ✘
   not granted

   Grant the missing
   permissions in
   System Settings,
   then select "Try
   again". macOS may
   require you to
   restart Claude Code
   after granting
   Screen Recording.

   ❯ Open System
     Settings →
     Accessibility
     Open System
     Settings → Screen
     Recording
     Try again


  Enter to confirm · Esc
  to cancel
'''

_COMPUTER_USE_PERMISSIONS_WIDE = '''\
────────────────────────────────────────────────────────────────────────────────
  Computer use needs macOS permissions

   Accessibility: ✘ not granted
   Screen Recording: ✘ not granted

   Grant the missing permissions in System Settings, then select "Try again".
   macOS may require you to restart Claude Code after granting Screen Recording.

     Open System Settings → Accessibility
     Open System Settings → Screen Recording
   ❯ Try again

  Enter to confirm · Esc to cancel
'''


_COMPUTER_USE_SCREEN_RECORDING_ONLY = (
    _COMPUTER_USE_PERMISSIONS_WIDE
    .replace("   Accessibility: ✘ not granted\n", "")
    .replace("     Open System Settings → Accessibility\n", ""))


@pytest.mark.parametrize(
    "screen", [_COMPUTER_USE_PERMISSIONS_NARROW, _COMPUTER_USE_PERMISSIONS_WIDE,
               _COMPUTER_USE_SCREEN_RECORDING_ONLY],
    ids=["narrow", "wide", "one-missing"],
)
def test_current_claude_computer_use_permissions_is_ask(screen):
    assert server._parse_runtime(_OLD_WORK + screen)["act_state"] == "ask"


def test_quoted_claude_computer_use_permissions_in_scrollback_is_wait():
    text = ("⏺ Example terminal output:\n```text\n"
            + _COMPUTER_USE_PERMISSIONS_WIDE + "```\n" + _CLAUDE_INPUT)
    assert server._parse_runtime(text)["act_state"] == "wait"


def test_output_after_claude_computer_use_permissions_is_wait():
    text = _COMPUTER_USE_PERMISSIONS_WIDE + "⏺ Permissions are now granted.\n"
    assert server._parse_runtime(text)["act_state"] == "wait"


@pytest.mark.parametrize("prefix", ["", "  "])
def test_reply_after_old_work_is_not_a_wrapped_task_label(prefix):
    parsed = server._parse_runtime(
        _OLD_WORK + prefix + "⏺ The completed reply contains an ellipsis…\n" + _CLAUDE_INPUT
    )
    assert parsed["act_state"] == "wait"
    assert parsed["work_disp"] is None


def test_current_work_above_an_indented_task_widget_is_retained():
    # The existing parser documents a 25-line work window for task widgets.
    parsed = server._parse_runtime(
        _OLD_WORK + "\n✽ Inspecting files…\n"
        "  Current tasks\n    first task\n    second task\n    third task\n"
        + _CLAUDE_INPUT
    )
    assert parsed["act_state"] == "work"
    assert parsed["work_disp"] is None


def test_newest_indented_work_label_owns_the_elapsed_time():
    parsed = server._parse_runtime(
        _OLD_WORK + "\n  ✳ Stewing… (7s · ↓ 1.1k tokens)\n" + _CLAUDE_INPUT
    )
    assert parsed["act_state"] == "work"
    assert parsed["work_disp"] == "7s"


def test_question_footer_before_numbered_options_remains_question():
    parsed = server._parse_runtime("Enter to select · Esc to cancel\n❯ 1. Option")
    assert parsed["act_state"] == "question"
    assert parsed["work_disp"] is None


_CLAUDE_EDIT_APPROVAL = (
    "Edit file\nfixture.json\n"
    "────────────────────────────────────────\n"
    "Do you want to make this edit to fixture.json?\n"
    "❯ 1. Yes\n"
    "  2. Yes, and allow Claude to edit files in its folder for this session\n"
    "  3. No\n\n"
    "Esc to cancel · Tab to amend\n"
)


@pytest.mark.parametrize("history", ["", _OLD_WORK + "\n"])
@pytest.mark.parametrize("footer", ["Esc to cancel", "Esc to cancel · Tab to amend"])
def test_current_claude_edit_approval_with_cancel_footer_is_ask(history, footer):
    text = history + _CLAUDE_EDIT_APPROVAL.replace("Esc to cancel · Tab to amend", footer)
    parsed = server._parse_runtime(text)
    assert parsed["act_state"] == "ask"
    assert parsed["work_secs"] is None
    assert parsed["work_disp"] is None


@pytest.mark.parametrize("text", [
    "Esc to cancel · Tab to amend\n",
    "❯ 1. Yes\n2. No\nEsc to cancel · Tab to amend\n",
    _CLAUDE_EDIT_APPROVAL + "The tool finished.\n",
    _CLAUDE_EDIT_APPROVAL.replace("Esc to cancel · Tab to amend", "Please use Esc to cancel · Tab to amend"),
    "```text\n" + _CLAUDE_EDIT_APPROVAL + "```\n" + _CLAUDE_INPUT,
    _CLAUDE_EDIT_APPROVAL + _CLAUDE_INPUT,
])
def test_claude_edit_approval_footer_does_not_promote_old_or_incomplete_ui(text):
    assert server._parse_runtime(text)["act_state"] == "wait"


_CLAUDE_SCROLLED_HOOK = (
    "Hook PreToolUse:Bash requires confirmation\n"
    "Do you want to proceed?\n"
    "❯ 1. Yes\n"
    "  2. No\n"
    "↑ 58 more lines\n"
    "Esc to cancel · Tab to amend\n"
)


@pytest.mark.parametrize("text,expected", [
    (_CLAUDE_SCROLLED_HOOK, "ask"),
    (_CLAUDE_SCROLLED_HOOK.replace("↑ 58 more lines", "↓ 1 more line"), "ask"),
    (_CLAUDE_SCROLLED_HOOK + _CLAUDE_INPUT, "wait"),
    (_CLAUDE_SCROLLED_HOOK + "⏺ The command finished.\n", "wait"),
    (_CLAUDE_SCROLLED_HOOK.replace("↑ 58 more lines", "↑ 58 more lines of output"), "wait"),
    (_CLAUDE_SCROLLED_HOOK.replace("❯ 1. Yes\n  2. No\n", ""), "wait"),
])
def test_scrolled_claude_hook_requires_a_current_menu(text, expected):
    assert server._parse_runtime(text)["act_state"] == expected


_APPROVAL_CAPTURES = json.loads(
    (Path(__file__).parent / "fixtures/native_activity/approval-captures.json").read_text()
)["cases"]


@pytest.mark.parametrize("case", _APPROVAL_CAPTURES, ids=lambda case: case["id"])
def test_real_approval_captures_only_mark_a_current_modal(case):
    program = case["program"]
    if program in {"dsh", "hermes"}:
        def activity(text):
            return harness_activity.parse_activity(text, program)
    else:
        def activity(text):
            return server._parse_runtime(text)["act_state"]

    assert activity(case["active"]) == "ask"
    assert activity(case["dismissed"]) == "wait"
    assert activity(case["active"] + "\n" + case["dismissed"]) == "wait"


@pytest.mark.parametrize("missing", [
    "Run this command?",
    "> 1. Yes, run command",
    "  4. No, cancel",
    "  ↑/↓ Navigate · tab Amend · ctrl+g edit/expand command",
])
def test_antigravity_approval_requires_the_native_menu(missing):
    screen = next(case["active"] for case in _APPROVAL_CAPTURES if case["program"] == "agy")
    changed = screen.replace(missing + "\n", "")
    assert changed != screen
    assert server._parse_runtime(changed)["act_state"] == "wait"


def test_current_work_after_claude_edit_approval_remains_work():
    parsed = server._parse_runtime(
        _CLAUDE_EDIT_APPROVAL + "\n✳ Stewing… (7s · ↓ 1.1k tokens)\n" + _CLAUDE_INPUT
    )
    assert parsed["act_state"] == "work"
    assert parsed["work_disp"] == "7s"


@pytest.mark.parametrize("raw,expected", [
    ("GPT-7-Nova", "GPT-7-Nova"),
    ("gpt-7-nova", "GPT-7-Nova"),
    ("gpt-7-nova-preview2", "GPT-7-Nova-Preview2"),
    ("GPT-7-NovaXL", "GPT-7-NovaXL"),
    ("gpt-6.1-sol", "GPT-6.1-Sol"),
    ("gpt-5-codex", "GPT-5-Codex"),
    ("gpt-5-mini", "GPT-5-Mini"),
])
def test_gpt_model_keeps_future_suffixes_and_full_display(raw, expected):
    footer=raw+" xhigh · Context 72% left"
    parsed=server._parse_runtime("›\n  " + footer)
    assert parsed["pane_model"] == raw
    assert server._normalize_model(raw) == raw.lower()
    assert server._display_model(raw) == expected
    assert server._display_model(footer) == expected
    assert server._provider_of(raw) == "openai"


@pytest.mark.parametrize("raw,expected", [
    ("claude-opus-5-5[1m]", "Opus 5.5"),
    ("Opus 5.5", "Opus 5.5"),
    ("qwen3.8-flash-next-iq3_xxs", "Qwen 3.8 flash"),
    ("glm-5.3-flash", "GLM 5.3 flash"),
    ("qwen3.8-gpt-7-nova", "Qwen 3.8"),
])
def test_non_gpt_model_display_keeps_existing_short_labels(raw,expected):
    assert server._display_model(raw) == expected


def test_registered_gpt_model_gets_the_same_display_as_a_pane(monkeypatch):
    import sqlite3
    monkeypatch.setattr(server,'_has_retired_at',lambda:True)
    with sqlite3.connect(':memory:') as con:
        con.row_factory=sqlite3.Row
        con.execute('CREATE TABLE agents (id INTEGER, name TEXT, model TEXT, program TEXT, task_description TEXT, last_active_ts TEXT, retired_at TEXT)')
        con.execute("INSERT INTO agents VALUES (1,'FixtureGPT','gpt-7-nova','codex','','2026-01-01T00:00:00Z',NULL)")
        row=server._mail_registrations(con)['FixtureGPT']
    assert row['model']=='GPT-7-Nova'
    assert row['model_raw']=='gpt-7-nova'


def test_codex_app_gpt_model_uses_full_display_and_retains_raw(monkeypatch):
    monkeypatch.setattr(server,'_codex_app_live',lambda value:dict(live='',running=True,act_state='wait'))
    row={}
    server._apply_codex_app_runtime(row,{'model':'gpt-7-nova'})
    assert row['model']=='GPT-7-Nova'
    assert row['model_raw']=='gpt-7-nova'
