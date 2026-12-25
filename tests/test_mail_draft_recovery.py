"""The recipient may read a notice while a busy editor draws the paste."""
import itertools
import json
import os
from pathlib import Path
import runpy
import shlex
from subprocess import CompletedProcess
from types import SimpleNamespace

import pytest

LIB = Path(__file__).resolve().parents[1] / "bin/lib"
legacy = runpy.run_path(str(LIB / "legacy_consumer.py"))
adapter = runpy.run_path(str(LIB / "runtime_tmux_consumer.py"))
submission = runpy.run_path(str(LIB / "pane_submission.py"))
RULE = "─" * 100
LAYOUT = {
    "claude": ([RULE], "❯ ", [RULE]),
    "codex": ([], "› ", ["", "  GPT-6.2-Sol high · Context 32% left"]),
    "hermes": ([" ☤ fixture-model │ 2K/20K", RULE], "❯ ", [RULE]),
    "dsh": ([RULE], "│ ❯ ", [RULE]),
    "agy": ([RULE], "> ", [RULE, "Gemini 4 Argon · high"]),
}


@pytest.mark.parametrize("editor", LAYOUT)
@pytest.mark.parametrize("race", ["read", "before", "prefix", "suffix", "other", "moved", "unknown", "replaced", "editor"])
def test_read_after_paste(monkeypatch, tmp_path, editor, race):
    monkeypatch.setenv("AGENTSTACK_RUNTIME_DIR", str(tmp_path))
    scope = submission["submit"].__globals__
    monkeypatch.setitem(scope, "try_lock", lambda _: os.open(tmp_path/"lock", os.O_CREAT | os.O_RDWR, 0o600))
    ticks = itertools.count()
    monkeypatch.setitem(scope, "time", SimpleNamespace(monotonic=lambda: next(ticks)*.05, sleep=lambda _: None))
    signal = tmp_path / "8752.signal"
    signal.write_text("{}")
    notice = adapter["_NotificationHandoff"](signal, adapter["_signal_identity"](signal), "Fixture:8752")
    target = "100|$1|Fixture|123|%1|200"
    text = "ORRERY Mail notification: message #8752 from Fixture [normal]: Example"
    draft, effects = "", []

    def command(*args, input=None):
        nonlocal draft
        out = ""
        if args[-1] == legacy["MAIL_TARGET"]:
            out = target
        elif args[0] == "display-message":
            current = ("codex" if editor == "claude" else "claude") if draft and race == "editor" else editor
            upper, prompt, lower = LAYOUT[current]
            lines = [f"Working {next(ticks)}s", *upper, prompt+draft, *lower]
            meta = f"/tmp/fixture.sock\t100\t%1\t200\t{len(upper)+1}\t0\t{len(prompt+draft)}\t1\tzsh"
            assert submission["frame"](meta, lines, "%1").editor == current
            out = "\n".join([meta, *lines, ""])
        elif args[0] == "load-buffer":
            assert input == text
            if race == "before":
                signal.unlink()
        elif args[0] == "if-shell":
            assert target in args[4]
            effect = shlex.split(args[5])
            effects.append(effect[0])
            if effect[0] == "paste-buffer":
                draft = {"prefix": "人"+text, "suffix": text+"人", "other": "/logout"}.get(race, text)
                signal.unlink()  # fetch_inbox removed the signal before the next admission.
                if race == "replaced":
                    signal.write_text('{"different":true}')
            else:
                assert effect == ["send-keys", "-t", "%1", "C-m"] and draft == text
                if race == "unknown":
                    return CompletedProcess(args, 1, "", "")
                draft = ""
        else:
            assert args[0] in {"delete-buffer", "show-options"}
        return CompletedProcess(args, 0, out, "")

    client = legacy["LegacyConsumer"](tmp_path, transport=SimpleNamespace(command=command),
                                    api={}, transport_api={"module_api": lambda _: submission})
    client._session_flag = lambda *_: False
    client.admission = lambda *_: {"state_sha256": "changed" if race == "moved" and effects else "same"}
    status = client.submit_text("%1", text, notice=notice, mail_target=target)
    assert (status == "accepted") == (race == "read")
    assert effects == ([] if race == "before" else ["paste-buffer", "send-keys"]
                       if race in ("read", "unknown") else ["paste-buffer"])
    assert notice.enter_attempted() == (race in ("read", "unknown"))
    assert not notice.current()


def test_hermes_notice_echo_without_rules(monkeypatch, tmp_path):
    # Hermes 0.22.2 can echo the paste without its status row or borders.
    frames = json.loads((Path(__file__).parent / "fixtures/hermes-wrapped-rule.json").read_text())
    text = "ORRERY Mail notification: message #71 from Test: ready"
    frames["echo"]["lines"][0] = frames["echo"]["lines"][0].replace("Fixture prompt 1A", text)
    frames["echo"]["meta"][2] = str(len(text) + 2)
    scope = submission["submit"].__globals__
    monkeypatch.setitem(scope, "try_lock", lambda _: os.open(tmp_path/"lock", os.O_CREAT | os.O_RDWR, 0o600))
    ticks = itertools.count()
    monkeypatch.setitem(scope, "time", SimpleNamespace(monotonic=lambda: next(ticks)*.05, sleep=lambda _: None))
    effects = []

    def command(*args, input=None):
        out = ""
        if args[0] == "display-message":
            frame = frames["echo" if effects == ["paste-buffer"] else "idle"]
            meta = "\t".join(["/tmp/fixture.sock", "100", "%1", "200", *frame["meta"]])
            out = "\n".join([meta, *frame["lines"], ""])
        elif args[0] in ("paste-buffer", "send-keys"):
            effects.append(args[-1] if args[0] == "send-keys" else args[0])
        return CompletedProcess(args, 0, out, "")

    assert submission["submit"](command, lambda: True, "%1", text) == "accepted"
    assert effects == ["paste-buffer", "C-m"]
