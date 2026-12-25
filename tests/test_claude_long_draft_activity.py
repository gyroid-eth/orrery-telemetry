"""A Claude draft of several rows neither hides live work nor makes an idle screen busy."""
import pytest

from dashboard import server

_WORK = "✻ Computing… (48s)\n  ⎿  Tip: Use /btw to ask a side question\n     without interrupting Claude\n"
_DONE = "● Stored.\n\n✻ Brewed for 1s · done 1:44 AM\n"


def _screen(above, draft, top="─" * 45):
    return f"❯ Start.\n\n{above}\n{top}\n❯ {draft}\n{'─' * 45}\n  ⏵⏵ auto mode on (shift+tab to cycle)\n"


@pytest.mark.parametrize("top", ["─" * 45, "─" * 30 + " Fixture " + "─" * 6], ids=["plain", "named"])
@pytest.mark.parametrize("draft", [
    "one row",
    "half a thought that is not sent, and that\n  goes on for a while so that it needs two\n  rows",
    "a list\n\n" + "\n".join(f"  - item {n}" for n in range(20)),
    "a quoted spinner\n  ✻ Computing… (9s)",
], ids=["one-row", "three-rows", "long", "quoted-spinner"])
def test_the_rows_above_the_box_decide(draft, top):
    assert server._runtime_activity(_screen(_WORK, draft, top)) == ("work", "✻ Computing… (48s)")
    assert server._runtime_activity(_screen(_DONE, draft, top))[0] == "wait"
    assert server._runtime_activity(_screen(_WORK + "\n" + _DONE, draft, top))[0] == "wait"
