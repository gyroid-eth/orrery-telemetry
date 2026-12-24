"""A working Codex reads as working at any width, and an idle one never does.

The rows below the input box wrap at any field and change with a draft, so the
box itself is the evidence. The shapes follow Codex 0.179 and 0.180 captures;
every name and folder here is made up.
"""
import pytest

from dashboard import server

_SPINNER = "• Working (1m 02s • esc to interrupt)\n"
_CONTROLS = "  ← for agents · ? for shortcuts\n"
_PATH_110 = ("  GPT-6.3 Astra low · ~/projects/a-rather-long-name/worktrees/another-long-folder-name/and-more · Tidy\n"
             "  the synthetic notes and say so…\n")
_PATH_60 = ("  GPT-6.3 Astra low · ~/projects/a-rather-long-name/\n"
            "  worktrees/another-long-folder-name/and-more · Tidy the\n"
            "  synthetic notes…\n")
_PATH_45 = ("  GPT-6.3 Astra low · ~/projects/a-rather-\n"
            "  long-name/worktrees/another-long-folder-\n"
            "  name/and-more · Tidy the synthetic notes…\n")
_STEER = ("• Messages to be submitted after next tool call (press esc to interrupt and send immediately)\n"
          "  ↳ Check the notes next\n")
_STEER_45 = ("• Messages to be submitted after next tool\n"
             "  call (press esc to interrupt and send\n"
             "  immediately)\n"
             "  ↳ Check the notes next, and tell me what is\n"
             "    in there please.\n"
             "  ↳ And one more.\n")
_REJECTED = "• Messages to be submitted at end of turn\n  ↳ Check the notes next\n"
_QUEUE = "• Queued follow-up inputs\n  ↳ Then the last one\n    shift+← edit last queued message\n"


def _screen(above, width, draft="Ask Codex to do anything", below=_PATH_45 + _CONTROLS):
    border = "─" * width
    return f"› Start.\n\n{above}\n{border}\n› {draft}\n{border}\n{below}"


_BOXES = [
    pytest.param(110, "Ask Codex to do anything", _PATH_110 + _CONTROLS, id="110"),
    pytest.param(60, "Ask Codex to do anything", _PATH_60 + _CONTROLS, id="60-path-wraps"),
    pytest.param(45, "Ask Codex to do anything", _PATH_45 + "  ← for agents      ⚠ 1 warning · f2 to view\n",
                 id="45-path-wraps"),
    pytest.param(110, "half a thought", _PATH_110 + "  tab to queue message\n", id="draft"),
    pytest.param(45, "half a thought that needs a second row\n  of the box\n\n  and a second part",
                 _PATH_45 + "  tab to queue message\n", id="draft-of-several-rows"),
]


@pytest.mark.parametrize("width,draft,below", _BOXES)
@pytest.mark.parametrize("waiting", [
    "", _STEER, _STEER_45, _REJECTED, _QUEUE, _STEER_45 + "\n" + _QUEUE, _STEER + "\n" + _REJECTED + "\n" + _QUEUE,
], ids=["nothing", "steer", "steer-wrapped", "end-of-turn", "queue", "steer-and-queue", "all-three"])
def test_work_is_read_at_every_width(width, draft, below, waiting):
    parsed = server._parse_runtime(_screen(_SPINNER + "\n" + waiting, width, draft, below))
    assert (parsed["act_state"], parsed["work_secs"]) == ("work", 62)


@pytest.mark.parametrize("width,draft,below", _BOXES)
@pytest.mark.parametrize("above", [
    "• Done.\n",
    _SPINNER + "\n• Done.\n",
    _SPINNER + "\n• Done.\n\n" + _STEER,
    "  " + _SPINNER,
    "■ Conversation interrupted - use /feedback if\nsomething went wrong\n",
], ids=["reply", "reply-after-work", "steer-after-reply", "quoted-work", "interrupted"])
def test_an_idle_box_stays_waiting(width, draft, below, above):
    assert server._parse_runtime(_screen(above, width, draft, below))["act_state"] == "wait"


@pytest.mark.parametrize("draft", [
    "a draft that quotes a spinner\n  " + _SPINNER.rstrip(),
    "a draft that quotes a box\n  " + "─" * 45 + "\n  › text\n  " + "─" * 45,
])
def test_a_draft_is_never_the_work_row(draft):
    assert server._parse_runtime(_screen("• Done.\n", 45, draft))["act_state"] == "wait"
    assert server._parse_runtime(_screen(_SPINNER, 45, draft))["act_state"] == "work"


@pytest.mark.parametrize("change", [
    lambda text: text.replace("after next tool call", "after the next tool call"),
    lambda text: text.replace("  ↳ Check the notes next\n", ""),
    lambda text: text + "• Said later.\n",
], ids=["other-words", "no-message", "text-after"])
def test_only_the_native_block_uncovers_the_work_row(change):
    assert server._parse_runtime(_screen(_SPINNER + "\n" + change(_STEER), 110))["act_state"] == "wait"


def test_text_after_the_box_means_it_is_history():
    screen = _screen(_SPINNER, 45) + "$ ls\nnotes.md\n"
    assert server._runtime_activity(screen, unknown=None)[0] != "work"
