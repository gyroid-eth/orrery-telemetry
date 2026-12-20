"""Codex work-state regressions for queued inputs and model footers."""

from __future__ import annotations

from pathlib import Path
from time import perf_counter
from types import SimpleNamespace

import pytest

import dashboard.server as server


_WORK = "• Working (26m 32s • esc to interrupt)\n"
_TRUNCATED = "• Working (26m 32s • esc to interrupt) · 1 background terminal running · /ps to…\n"
_QUEUE = (
    "• Queued follow-up inputs\n"
    "  ↳ Continue the synthetic task\n"
    "    ⇧← edit last queued message\n"
)


def _composer(model="GPT-6.1-Sol", *, context=False):
    usage = "Context 70% left · " if context else ""
    return (
        "\n› Ask Codex to do anything\n\n"
        f"  {model} max · {usage}~/project · task\n"
        "  ← for agents · ? for shortcuts\n"
    )


def _activity(parsed):
    return parsed["act_state"], parsed["work_secs"], parsed["work_disp"]


def test_queued_input_keeps_live_work():
    parsed = server._parse_runtime(_WORK + "\n" + _QUEUE + _composer())
    assert _activity(parsed) == ("work", 1592, "26m32s")
    assert parsed["pane_model"] == "GPT-6.1-Sol"


@pytest.mark.parametrize(("width", "elapsed"), [(200, 34), (120, 36)], ids=["200", "120"])
def test_codex_0172_capture_keeps_work_with_queued_inputs(width, elapsed):
    capture = Path(__file__).with_name("fixtures") / f"codex-0.172-queue-{width}.txt"
    parsed = server._parse_runtime(capture.read_text(encoding="utf-8"))
    assert _activity(parsed) == ("work", elapsed, f"{elapsed}s")


def test_space_separated_model_footer_keeps_work_and_context():
    parsed = server._parse_runtime(_WORK + _composer("GPT-6.1 Terra", context=True))
    assert _activity(parsed) == ("work", 1592, "26m32s")
    assert parsed["pane_model"] == "GPT-6.1-Terra"
    assert parsed["ctx_used"] == 30


def test_truncated_work_above_queue_is_live():
    parsed = server._parse_runtime(_TRUNCATED + "\n" + _QUEUE + _composer("GPT-6.1 Terra"))
    assert _activity(parsed) == ("work", 1592, "26m32s")


def test_wrapped_multi_item_queue_preserves_work():
    queue = (
        "• Queued follow-up inputs\n"
        "  ↳ First synthetic request\n"
        "    • Wrapped bullet\n"
        "    …\n"
        "  ↳ Another synthetic request\n"
        "    ⇧← edit last queued message\n"
    )
    assert _activity(server._parse_runtime(_WORK + "\n" + queue + _composer())) == (
        "work", 1592, "26m32s"
    )


def test_queue_without_spinner_is_waiting():
    assert _activity(server._parse_runtime(_QUEUE + _composer())) == ("wait", None, None)


def test_reply_after_queue_is_waiting():
    text = _WORK + "\n" + _QUEUE + "\n• Finished the task.\n" + _composer()
    assert _activity(server._parse_runtime(text)) == ("wait", None, None)


def test_quoted_work_is_not_revived_by_queue():
    text = "  " + _WORK + "\n" + _QUEUE + _composer()
    assert _activity(server._parse_runtime(text)) == ("wait", None, None)


def test_incomplete_queue_does_not_expose_old_work():
    queue = _QUEUE.replace("edit last queued message", "edit queued message")
    assert _activity(server._parse_runtime(_WORK + "\n" + queue + _composer())) == (
        "wait", None, None
    )


def test_claude_composer_cannot_remove_codex_queue():
    text = _WORK + "\n" + _QUEUE + "\n❯\nfixture | Sonnet 5 | ctx: 30% used\n"
    assert _activity(server._parse_runtime(text)) == ("wait", None, None)


def test_current_approval_overrides_queued_work():
    approval = (
        "Would you like to run this command?\n"
        "› 1. Yes\n"
        "  2. No\n"
        "Press enter to confirm or esc to cancel\n"
    )
    parsed = server._parse_runtime(_WORK + "\n" + _QUEUE + "\n" + approval)
    assert _activity(parsed) == ("ask", None, None)


def test_current_question_overrides_queued_work():
    question = "Choose a result\n❯ 1. Option\nEnter to select · Esc to cancel\n"
    parsed = server._parse_runtime(_WORK + "\n" + _QUEUE + "\n" + question)
    assert _activity(parsed) == ("question", None, None)


def test_unknown_footer_is_not_a_composer_statusline():
    text = (
        _WORK + "\n" + _QUEUE
        + "\n› Ask Codex to do anything\n\n  GPT-6.1 Terra unknown · ~/project\n"
    )
    parsed = server._parse_runtime(text)
    assert _activity(parsed) == ("wait", None, None)
    assert parsed["pane_model"] is None


def test_variant_without_allowlist_and_effort_without_variant():
    variant = server._parse_runtime("›\n  GPT-6.1 custom_2 max · ~/project\n")
    unsuffixed = server._parse_runtime("›\n  GPT-6.1 max · ~/project\n")
    assert variant["pane_model"] == "GPT-6.1-custom_2"
    assert unsuffixed["pane_model"] == "GPT-6.1"


def test_existing_hyphenated_footer_and_context():
    parsed = server._parse_runtime("›\n  gpt-5.6-terra medium · Context 46% left\n")
    assert parsed["pane_model"] == "gpt-5.6-terra"
    assert parsed["ctx_used"] == 54


@pytest.mark.parametrize("draft_prompt", ["› Ask Codex to do anything", "❯"])
def test_unsent_draft_does_not_count_as_work_or_override_model(draft_prompt):
    text = (
        "■ Selected model is at capacity. Please try a different model.\n\n"
        "› Repro:\n"
        "  • Working (26m 32s • esc to interrupt)\n"
        f"  {draft_prompt}\n"
        "  GPT-6.1 Terra max · ~/snippet\n\n"
        "  GPT-6.1-Sol max · ~/project · task\n"
    )
    parsed = server._parse_runtime(text)
    assert _activity(parsed) == ("wait", None, None)
    assert parsed["pane_model"] == "GPT-6.1-Sol"


@pytest.mark.parametrize("draft", [
    "  ```text\n  Claude Opus 4.6 and Gemini 4 Neon\n  ```\n",
    "  ```text\n  Claude Opus 4.6 and Gemini 4 Neon\n",
    "".join(f"  Continuation {index}: Claude Opus 4.6\n" for index in range(12)),
], ids=["closed-fence", "open-fence", "long-draft"])
@pytest.mark.parametrize("controls", ["", "  ← for agents · ? for shortcuts\n"])
def test_multiline_draft_leaves_model_and_work_in_the_current_footer(draft, controls):
    text = _WORK + "\n› Repro:\n" + draft + "  GPT-6.1 Terra max · ~/snippet\n"
    assert server._parse_runtime(text)["pane_model"] is None
    parsed = server._parse_runtime(text + "\n  GPT-6.1-Sol high · Context 40% left · ~/project\n" + controls)
    assert _activity(parsed) == ("work", 1592, "26m32s")
    assert parsed["pane_model"] == "GPT-6.1-Sol"
    assert parsed["codex_card_effort"] == "high"


def test_live_elapsed_time_disappears_after_reply(monkeypatch):
    active = _TRUNCATED + "\n" + _QUEUE
    footer = _composer("GPT-6.1 Terra")
    captures = iter([
        SimpleNamespace(returncode=0, stdout=active + footer),
        SimpleNamespace(returncode=0, stdout=active + "\n• Finished the task.\n" + footer),
    ])
    ticks = iter((0.0, 10.0))
    monkeypatch.setattr(server.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(server, "_tmux_run", lambda *args, **kwargs: next(captures))
    monkeypatch.setattr(server, "_rt_cache", {})
    monkeypatch.setattr(server, "_provider_captures", {})
    first = server._agent_runtime("FixtureAgent", session_created=101, session_id="$1")
    second = server._agent_runtime("FixtureAgent", session_created=101, session_id="$1")
    assert _activity(first) == ("work", 1592, "26m32s")
    assert _activity(second) == ("wait", None, None)


def test_long_invalid_footer_parses_in_bounded_time():
    text = (
        _WORK + "\n" + _QUEUE + "\n›\n  gpt-"
        + "x" * 16000 + " " * 16000 + "Terra unknown · ~/project\n"
    )
    start = perf_counter()
    parsed = server._parse_runtime(text)
    assert _activity(parsed) == ("wait", None, None)
    assert perf_counter() - start < 0.25


# 2026-12-13 real Astra pane: generated activity label, clipped background
# terminal suffix, deferred question queue, framed composer and task footer.
_NAMED_WORK = "• Refining delegation naming filter (22m 53s • esc to interrupt) · 1 background terminal running · /ps to v…\n"
_QUESTION_QUEUE = "• Queued follow-up inputs\n  ? 1 question\n    ⇧← to answer\n"
_FRAME = "─" * 108
_FRAMED_COMPOSER = (f"\n{_FRAME}\n» Ask Codex to do anything\n{_FRAME}\n"
                    "  GPT-6.3-Astra ultra · ~/project · synthetic task\n"
                    "  ← for agents · ? for shortcuts                                                  ⚠ 2 warnings · f2 to view\n")


@pytest.mark.parametrize("status,seconds,display", [
    (_NAMED_WORK, 1373, "22m53s"),
    (_WORK, 1592, "26m32s"),
    ("◦ Reviewing changes (17s • esc to interrupt)\n", 17, "17s"),
])
@pytest.mark.parametrize("queue", ["", _QUESTION_QUEUE, _QUESTION_QUEUE.replace("1 question", "12 questions")])
def test_named_status_and_deferred_question_remain_work(status, seconds, display, queue):
    assert _activity(server._parse_runtime(status + "\n" + queue + _FRAMED_COMPOSER)) == (
        "work", seconds, display)


@pytest.mark.parametrize("history", [
    "",
    "  " + _NAMED_WORK,
    _NAMED_WORK + "• Finished the task.\n",
    _NAMED_WORK.replace("/ps to v…", "/ps to nonsense…"),
    "```text\n" + _NAMED_WORK + "```\n",
    _NAMED_WORK.replace("(22m 53s", "(999s"),
])
def test_question_queue_cannot_revive_noncurrent_or_malformed_named_status(history):
    assert _activity(server._parse_runtime(history + "\n" + _QUESTION_QUEUE + _FRAMED_COMPOSER)) == (
        "wait", None, None)


def test_unrecognized_question_queue_does_not_expose_old_status():
    queue = _QUESTION_QUEUE.replace("⇧← to answer", "⇧← answer later")
    assert _activity(server._parse_runtime(_NAMED_WORK + "\n" + queue + _FRAMED_COMPOSER)) == (
        "wait", None, None)


def test_visible_approval_overrides_named_work_and_deferred_question():
    approval = ("Would you like to run this command?\n› 1. Yes\n  2. No\n"
                "Press enter to confirm or esc to cancel\n")
    assert _activity(server._parse_runtime(_NAMED_WORK + "\n" + _QUESTION_QUEUE + "\n" + approval)) == (
        "ask", None, None)


@pytest.mark.parametrize("queue", [_QUEUE, _QUESTION_QUEUE])
@pytest.mark.parametrize("status", [
    "• Working (17s • esc to interrupt) is old output\n",
    "• Thinking (17s • esc to interrupt) is old output\n",
])
def test_queue_does_not_restore_rejected_fixed_status_prefix(queue, status):
    assert _activity(server._parse_runtime(status + "\n" + queue + _FRAMED_COMPOSER)) == (
        "wait", None, None)


@pytest.mark.parametrize("queue", [_QUEUE, _QUESTION_QUEUE])
@pytest.mark.parametrize("status,seconds", [
    ("• Working (17s • esc to interrupt)\n", 17),
    ("• Thinking (17s • esc to interrupt)\n", 17),
    ("• Working (17s)\n", None),
])
def test_exact_fixed_status_above_queue_still_counts(queue, status, seconds):
    parsed = server._parse_runtime(status + "\n" + queue + _FRAMED_COMPOSER)
    assert (parsed["act_state"], parsed["work_secs"]) == ("work", seconds)


@pytest.mark.parametrize("queue", [_QUEUE, _QUESTION_QUEUE], ids=["message", "question"])
@pytest.mark.parametrize("label", ["Working", "Thinking"])
@pytest.mark.parametrize("suffix,expected", [
    ("", ("work", 17, "17s")),
    ("\n  └ python -m pytest -q…", ("work", 17, "17s")),
    (" is old output", ("wait", None, None)),
    ("\n  is old output", ("wait", None, None)),
], ids=["native-wrap", "native-wrap-with-detail", "inline-old-output", "continued-old-output"])
def test_queue_requires_the_complete_wrapped_status(queue, label, suffix, expected):
    status = f"• {label} (17s • esc to\n  interrupt){suffix}\n"
    assert _activity(server._parse_runtime(status + "\n" + queue + _FRAMED_COMPOSER)) == expected
