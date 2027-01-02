"""Human-wait notification: native screen evidence and the legacy Mail route."""

import json
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

from dashboard import harness_activity, human_wait, server


FIXTURES = Path(__file__).parent / "fixtures"
APPROVALS = json.loads((FIXTURES / "native_activity/approval-captures.json").read_text())["cases"]
NATIVE_WAITS = json.loads((FIXTURES / "native_activity/human-wait-captures.json").read_text())
TRUST = (FIXTURES / "codex-0.158-trust-frame.txt").read_text()


def test_bypass_confirmation_is_an_approval_without_exposing_screen_text():
    text = """WARNING: Claude Code running in Bypass Permissions mode
In Bypass Permissions mode, Claude Code will not ask for your approval before running potentially dangerous commands.
This mode should only be used in a sandboxed container/VM that has restricted internet access and can easily be restored if damaged.
By proceeding, you accept all responsibility for actions taken while running in Bypass Permissions mode.
 ❯ No, exit
   Yes, I accept
 Enter to confirm · Esc to cancel"""
    assert server._runtime_activity(text, unknown=None)[0] == "ask"
    assert observed(text, "claude") == human_wait.Screen("approval", ("Bypass Permissions mode",))
    assert observed(text + "\n❯ ", "claude") != human_wait.Screen("approval", ("Bypass Permissions mode",))


def observed(text, program):
    activity = (harness_activity.parse_activity(text, program) if program in {"dsh", "hermes"}
                else server._runtime_activity(text, unknown=None)[0])
    return human_wait.observe(text, program, activity)


def sample(capture, evidence, **changes):
    return {**dict(name="ChildCurie", program="codex", agent_id=2, project_key="/fixture",
                   generation="101:$1:17:23", parent="ParentNewton", capture_id=capture,
                   human_wait=evidence), **changes}


MAC_STARTUP = json.loads((FIXTURES / "native_activity/startup-macos.json").read_text())["cases"]


def _capture(monkeypatch, program, text):
    for attr in ("_rt_cache", "_NATIVE_CONTEXT_CACHE", "_human_wait_captures", "_provider_captures"):
        monkeypatch.setattr(server, attr, {})
    name = "ChildCurie"
    registered = "antigravity" if program == "agy" else program
    runtime = server._roster_runtime(name, dict(created=101, session_id="$1"), registered, {name: text})
    return runtime["act_state"], server._human_wait_captures[name][2][program]


@pytest.mark.parametrize("program", ["codex-cli", "antigravity"])
def test_roster_uses_only_registered_program_for_cached_choice(monkeypatch, program):
    text = next(case["active"] for case in MAC_STARTUP if case["program"] == "claude")
    state, evidence = _capture(monkeypatch, "claude", text)
    assert state == "ask" and human_wait.choice_wait(evidence)
    session = dict(created=101, session_id="$1")
    name = "ChildCurie"
    monkeypatch.setattr(server, "_runtime_screen", lambda *_: pytest.fail("unexpected recapture"))
    for alias in (program, "claude-code", program):
        runtime = server._roster_runtime(name, session, alias, {})
        native = human_wait.PROGRAMS[alias]
        mail = server._human_wait_captures[name][2][native]
        assert (runtime["act_state"] == "ask") == human_wait.choice_wait(mail) == (native == "claude")


@pytest.mark.parametrize("case", MAC_STARTUP, ids=lambda case: case["program"])
def test_isolated_macos_startup_capture(monkeypatch, case):
    state, evidence = _capture(monkeypatch, case["program"], case["active"])
    if case["kind"] is None:
        assert state != "ask" and not isinstance(evidence, human_wait.Screen)
    else:
        assert state == "ask" and evidence.kind == case["kind"]


@pytest.mark.parametrize("program,cursor", [
    ("claude", "❯"), ("codex", "›"), ("dsh", "❯"), ("hermes", "→"), ("agy", ">"),
])
@pytest.mark.parametrize("heading,extra", [("Private prompt?\n", ""), ("", ""), ("", "  3. Other\n")])
def test_unfamiliar_menu_is_visible_and_notifies_once_without_quoting(tmp_path, monkeypatch, program, cursor, heading, extra):
    text = f"{heading}{cursor} 1. Private option\n  2. Alternative\n{extra}ENTER choose • ESC return"
    state, evidence = _capture(monkeypatch, program, text)
    assert state == "ask" and evidence == human_wait.Screen("choice", ())
    sent = []
    monitor = human_wait.Monitor(tmp_path / "human-waits.json",
        lambda row, screen: sent.append((row["capture_id"], screen.message(row["name"]))) or "sent")
    for capture in (0, 10, 19, 20, 30, 40):
        monitor.tick([sample(capture, evidence, program=program)])
    assert len(sent) == 1 and sent[0][0] == 20 and "Private" not in str(sent)
    for bad in (text.replace(cursor, " "), text.replace("  2.", f"{cursor} 2."),
                text.replace("  2.", "  3."), text.rsplit("\n", 1)[0], text + "\nLater output"):
        assert not isinstance(observed(bad, program), human_wait.Screen)


def test_codex_wrapped_numbered_choice_is_visible(monkeypatch):
    # Codex 0.179.0 wraps descriptions in a second column.
    text = """  Approaching rate limits
  Switch models?

› 1. Switch models        Alternative for
                          short tasks
  2. Keep current model
  3. Keep and hide        Hide future
                          reminders

  enter select · esc back"""
    for menu in ("› 1. first\n     2. second\n  enter select · esc back",
                 text, text.replace("Approaching rate limits", "Another choice")
                           .replace("› 1.", "  1.").replace("  2.", "› 2.")):
        assert _capture(monkeypatch, "codex", menu) == ("ask", human_wait.Screen("choice", ()))
    for bad in (text.replace("  2.", "  4."), text.replace("›", " "),
                text.replace("  2.", "› 2."), text.replace("      reminders", "\noutput"),
                text + "\n› draft", "```text\n" + text):
        assert not isinstance(observed(bad, "codex"), human_wait.Screen)


def test_unknown_menu_fallback_preserves_hook_review_checks():
    text = """Hooks need review
1 hook is new or changed.
Hooks can run outside the sandbox after you trust them.
› 1. Review hooks
  2. Trust all and continue
  3. Continue without trusting (hooks won't run)
enter confirm · esc skip"""
    assert observed(text, "codex").kind == "trust"
    incomplete = text.replace("  3. Continue without trusting (hooks won't run)\n", "")
    assert not isinstance(observed(incomplete, "codex"), human_wait.Screen)


@pytest.mark.parametrize("program", ["claude", "codex", "dsh", "hermes", "agy"])
def test_unnumbered_output_is_not_a_generic_choice(monkeypatch, program):
    pane = "Settings prompt\n  ❯ Allow\n    Deny\n  Enter to confirm"
    state, evidence = _capture(monkeypatch, program, pane)
    assert state != "ask" and not isinstance(evidence, human_wait.Screen)


@pytest.mark.parametrize("case_id,changes", [
    ("claude-folder-trust", [("Enter to confirm · Esc to cancel", "enter confirm • esc exit")]),
    ("claude-login", [("Claude account with subscription", "Subscription"), ("Esc to cancel", "esc cancel")]),
    ("codex-update", [("npm install -g", "npm update"), ("enter continue", "ENTER select")]),
    ("codex-login", [("Device Code", "browser"), ("Press enter", "Press Enter")]),
    ("dsh-onboarding-credentials", [("Step 1 of 4", "Step 1 of 5"), ("Check again", "Retry"),
                                    ("act on this step / go next", "next")]),
    ("hermes-setup", [("Run:  hermes setup", "Try hermes setup"), ("Run setup now?", "Start setup?")]),
    ("hermes-metrics-consent", [("Help improve Hermes?", "Improve Hermes"),
                                 ("No thanks", "Decline"), ("ENTER/SPACE", "Enter")]),
    ("agy-login", [("Welcome to the Antigravity CLI. You are currently not signed in.", ""),
                   ("Google OAuth", "Continue with Google"), ("enter Select", "ENTER Confirm")]),
])
def test_startup_copy_changes_do_not_hide_the_choice(case_id, changes, monkeypatch):
    case = next(item for item in NATIVE_WAITS["cases"] if item["id"] == case_id)
    text = case["active"]
    for old, new in changes:
        assert old in text
        text = text.replace(old, new)
    state, evidence = _capture(monkeypatch, case["program"], text)
    assert state == "ask" and evidence.kind == case["kind"]
    assert not isinstance(observed(text + "\nLater output", case["program"]), human_wait.Screen)


def test_compact_hermes_question_is_a_human_wait_without_quoting_the_body():
    capture = (FIXTURES / 'native_activity/hermes-clarify-compact.txt').read_text()
    assert harness_activity.parse_activity(capture,'hermes')=='question'
    evidence=observed(capture,'hermes')
    assert evidence.kind=='question'
    assert evidence.lines==('↑/↓ to select, Enter to lock, Tab next question',)
    assert not isinstance(observed(capture.replace('Tab next question',''), 'hermes'),human_wait.Screen)
    assert not isinstance(observed(capture + '\n❯ A new ordinary draft\n', 'hermes'),human_wait.Screen)
    assert not isinstance(observed(capture.replace('2. Detailed report','3. Detailed report'), 'hermes'),human_wait.Screen)


@pytest.mark.parametrize("case", APPROVALS, ids=lambda c: c["id"])
def test_real_approval_notifies_once_and_dismissed_or_stale_does_not(case, tmp_path):
    program = case["program"]
    evidence = observed(case["active"], program)
    assert evidence.kind == "approval"
    assert observed(case["dismissed"], program) == "clear"
    assert observed(case["active"] + "\n" + case["dismissed"], program) == "clear"

    mail = []
    monitor = human_wait.Monitor(tmp_path / "human-waits.json",
                                lambda row, screen: mail.append((row["parent"], screen)) or "sent")
    wait = human_wait.wait_seconds(evidence.kind)
    assert wait == human_wait.APPROVAL_WAIT_SECONDS
    for second in (*range(0, wait, 10), wait - 1):
        monitor.tick([sample(second, evidence)])
    assert not mail
    for second in (wait, wait + 10, wait + 20):
        monitor.tick([sample(second, evidence)])
    assert mail == [("ParentNewton", evidence)]
    for second in (wait + 30, wait + 40, wait + 50):
        monitor.tick([sample(second, observed(case["dismissed"], program))])
    assert mail == [("ParentNewton", evidence)]


@pytest.mark.parametrize("case", NATIVE_WAITS["cases"], ids=lambda c: c["id"])
def test_native_choices_require_the_current_complete_frame(case, tmp_path):
    text, program = case["active"], case["program"]
    screen = observed(text, program)
    assert screen.kind == case["kind"] and len(screen.lines) in (1, 2)
    assert all(line in text for line in screen.lines)
    if case["id"] == "hermes-provider-picker":
        body = screen.message("Child")[1]
        assert "プロバイダー" in body and "cli.tui" not in body
    assert observed(text + "\n" * 60, program) == screen
    assert not isinstance(observed("\n".join(text.splitlines()[:-1]), program), human_wait.Screen)
    idle = next(row["dismissed"] for row in APPROVALS if row["program"] == program)
    assert not isinstance(observed(text + "\n" + idle, program), human_wait.Screen)

    sent = []
    monitor = human_wait.Monitor(tmp_path / "human-waits.json", lambda *args: sent.append(args) or "sent")
    wait = human_wait.wait_seconds(screen.kind)
    for capture in range(0, wait + 20, 10):
        monitor.tick([sample(capture, screen)])
    monitor.tick([sample(wait + 20, "clear")])
    assert len(sent) == 1 and sent[0][0]["capture_id"] == wait


@pytest.mark.parametrize("case", NATIVE_WAITS["negative"], ids=lambda c: c["id"])
def test_working_waiting_and_drafts_do_not_send(case, tmp_path):
    evidence = observed(case["active"], case["program"])
    assert not isinstance(evidence, human_wait.Screen)
    monitor = human_wait.Monitor(tmp_path / "human-waits.json", lambda *args: pytest.fail("unexpected Mail"))
    for capture in (0, 10, 20, 30):
        monitor.tick([sample(capture, evidence)])
    assert not monitor.path.exists()


def test_agy_browser_approval_survives_wrapped_choices_without_quoting_the_host():
    capture = next(case["active"] for case in NATIVE_WAITS["cases"] if case["id"] == "agy-url-approval")
    wrapped = capture.replace(" access to 'example.com'", "\n    access to 'example.com'")
    screen = observed(wrapped, "agy")
    assert screen == human_wait.Screen("approval", ("Allow access to this URL?", "↑/↓ Navigate · tab Amend"))
    assert "example.com" not in screen.message("ChildCurie")[1]
    incomplete = wrapped.replace("6. No, and always deny", "6. No, and never deny")
    assert not isinstance(observed(incomplete, "agy"), human_wait.Screen)


@pytest.mark.parametrize("program,transcript", [
    ("agy", "⎿  Interrupted · What should Antigravity CLI do instead?"),
    ("claude", "⎿  Interrupted · What should Claude do instead?"),
    ("codex", "■ Conversation interrupted. Tell the model what to do differently."),
    ("dsh", "● Cancelled fixture r"),
    ("hermes", "[Interrupted]"),
])
def test_a_user_interruption_does_not_create_an_episode(program, transcript, tmp_path):
    idle = next(case["dismissed"] for case in APPROVALS if case["program"] == program)
    monitor = human_wait.Monitor(tmp_path / "human-waits.json", lambda *args: pytest.fail("unexpected Mail"))
    for capture in (0, 10, 20, 30):
        monitor.tick([sample(capture, observed(transcript + "\n" + idle, program))])
    assert not monitor.path.exists()


def test_agy_mcp_approval_keeps_tool_name_out_of_the_notice():
    text = next(case["active"] for case in NATIVE_WAITS["cases"] if case["id"] == "agy-mcp-approval")
    assert server._parse_runtime(text)["act_state"] == "ask"
    approval = observed(text, "agy")
    assert approval.kind == "approval"
    assert observed(text.replace("> 1.", "  1.").replace("  6.", "> 6."), "agy") == approval
    for broken in (text.replace("'orrery-mail/whois'", "'other/tool'", 1),
                   text.replace("Allow calling this tool?", "Call the tool"),
                   text.replace("  4. No, deny tool call\n", "")):
        assert observed(broken, "agy") is None
    assert all("orrery-mail/whois" not in part for part in approval.message("ChildCurie"))


# Sanitized real captures: only the MCP panel, with the pane width changed.
AGY_MCP_NARROW = {
    "80": """MCP
────────────────────────────────────────────────────────────────────────────────

orrery-mail/summarize_thread

Allow calling this tool?
> 1. Yes, allow tool call
  2. Yes, and always allow tool 'orrery-mail/summarize_thread' in this
conversation
  3. Yes, and always allow tool 'orrery-mail/summarize_thread' (Persist to
settings.json)
  4. No, deny tool call
  5. No, and always deny tool 'orrery-mail/summarize_thread' in this
conversation
  6. No, and always deny tool 'orrery-mail/summarize_thread' (Persist to
settings.json)

  ↑/↓ Navigate · tab Amend
accept-edits · Gemini 4 Neon (Medium) · medium""",
    "50": """MCP
──────────────────────────────────────────────────

orrery-mail/summarize_thread

Allow calling this tool?
> 1. Yes, allow tool call
  2. Yes, and always allow tool 'orrery-
mail/summarize_thread' in this conversation
  3. Yes, and always allow tool 'orrery-
mail/summarize_thread' (Persist to
settings.json)
  4. No, deny tool call
  5. No, and always deny tool 'orrery-
mail/summarize_thread' in this conversation
  6. No, and always deny tool 'orrery-
mail/summarize_thread' (Persist to
settings.json)

  ↑/↓ Navigate · tab Amend
accept-edits · Gemini 4 Neon (Medium) · medium""",
    "36": """MCP
────────────────────────────────────

orrery-mail/summarize_thread

Allow calling this tool?
> 1. Yes, allow tool call
  2. Yes, and always allow tool
'orrery-mail/summarize_thread' in
this conversation
  3. Yes, and always allow tool
'orrery-mail/summarize_thread'
(Persist to settings.json)
  4. No, deny tool call
  5. No, and always deny tool
'orrery-mail/summarize_thread' in
this conversation
  6. No, and always deny tool
'orrery-mail/summarize_thread'
(Persist to settings.json)

  ↑/↓ Navigate · tab Amend
accept-edits · Gemini 4 Neon (Medium""",
}


def test_agy_mcp_approval_detects_wrapped_real_screens():
    expected = human_wait.Screen(
        "approval", ("Allow calling this tool?", human_wait.AGY_MCP_APPROVAL_CONTROLS))
    for width, text in AGY_MCP_NARROW.items():
        assert server._parse_runtime(text)["act_state"] == "ask", width
        assert observed(text, "agy") == expected, width
        assert "orrery-mail/summarize_thread" not in expected.message("ChildCurie")[1]
        for broken in (
            text.replace("1. Yes, allow tool call", "1. Yes, allow this tool call"),
            text.replace("\norrery-mail/summarize_thread\n", "\norrery-mail/other\n"),
            text + "\n● later output after the current prompt",
        ):
            assert not isinstance(observed(broken, "agy"), human_wait.Screen), width


# Sanitized real question cards. The 36-column pane clips controls and status.
AGY_QUESTION_NARROW = {
    "80": """? Which option? A / B

Question
────────────────────────────────────────────────────────────────────────────────

Question 1/1: Which option? A / B

> 1. A
  2. B
  3. Write-in...

  ↑/↓ Navigate · enter Select · esc Skip
accept-edits · Gemini 4 Neon (Low) · low""",
    "36": """? Which option? A / B

Question
────────────────────────────────────

Question 1/1: Which option? A
/ B

> 1. A
  2. B
  3. Write-in...

  ↑/↓ Navigate · enter Select · esc
accept-edits · Gemini 4 Neon (Low) ·""",
}


def test_agy_question_card_detects_wrapped_real_screens():
    for width, text in AGY_QUESTION_NARROW.items():
        assert server._parse_runtime(text)["act_state"] == "question", width
        screen = observed(text, "agy")
        assert screen.kind == "question", width
        assert screen.lines == ("↑/↓ Navigate · enter Select · esc Skip",)
        assert not isinstance(observed(text + "\nnew output after the card", "agy"),
                              human_wait.Screen), width


@pytest.mark.parametrize("lower", [False, True])
def test_agy_question_hints_of_a_dialog_with_several_questions(lower):
    """The hint depends on the question and on the focused row."""
    single, multiple, editor = (
        "↑/↓ Navigate · enter Select · esc Skip",
        "↑/↓ Navigate · space Toggle · enter Submit · esc Skip",
        "enter Submit · esc Back")
    text = AGY_QUESTION_NARROW["80"]
    boxes = text.replace(". A\n", ". [ ] A\n").replace(". B\n", ". [x] B\n")
    typed = text.replace("> 1.", "  1.").replace("  3. Write-in...", "> 3. Write-in...\n\n  Your answer:\n  Both")
    for place, screen, hint, kind in (
        ("1/2", text, "↑/↓ Navigate · → Next · enter Select · esc Skip", single),
        ("2/3", text, "↑/↓ Navigate · ← Back · → Next · enter Select · esc Skip", single),
        ("2/2", text, "↑/↓ Navigate · ← Back · enter Submit All · esc Skip", single),
        ("1/1", text, "↑/↓ Navigate · enter Select · esc Later", single),
        ("1/1", text, "↑/↓ Navigate · enter Select · esc Skip · ctrl+r Review artifact", single),
        # The same key clipped at the edge of an 80-column pane.
        ("2/3", boxes, "↑/↓ Navigate · ← Back · → Next · space Toggle · enter Submit · esc Skip · ctrl", multiple),
        ("1/2", boxes, "↑/↓ Navigate · → Next · space Toggle · enter Submit · esc Skip", multiple),
        ("2/2", boxes, "↑/↓ Navigate · ← Back · space Toggle · enter Submit All · esc Skip", multiple),
        ("1/2", boxes, "↑/↓ Navigate · → Ne", multiple),
        ("2/2", typed, "enter Submit All · esc Back", editor),
    ):
        screen = screen.replace("Question 1/1", f"Question {place}").replace(single, hint.lower() if lower else hint)
        assert server._parse_runtime(screen)["act_state"] == "question", hint
        evidence = observed(screen, "agy")
        assert evidence == human_wait.Screen("question", (kind,)), hint
        # The parent reads the keys of this screen, without the words out of sight.
        keys = {"↑/↓ Navigate · → Ne": "↑/↓ Navigate · → Next · space Toggle · enter Submit"}.get(
            hint, hint.partition(" · ctrl")[0])
        assert evidence.message("FixtureChild")[1].endswith(f"\n\n> {keys}"), hint
    # The hint must agree with the boxes, the place of the question and the focused row.
    for place, screen, hint in (
        ("1/2", boxes, "↑/↓ Navigate · → Next · enter Select · esc Skip"),
        ("1/2", text, "↑/↓ Navigate · ← Back · → Next · enter Select · esc Skip"),
        ("2/2", text, "↑/↓ Navigate · → Next · enter Select · esc Skip"),
        ("2/2", text, "↑/↓ Navigate · ← Back · enter Select · esc Skip"),
        ("1/2", text, "↑/↓ Navigate · → Next · enter Write-in · esc Skip"),
        ("1/1", text, "↑/↓ Navigate · enter Select · esc Skip · x Erase"),
        ("1/2", typed, "enter Submit All · esc Back"),
    ):
        screen = screen.replace("Question 1/1", f"Question {place}").replace(single, hint.lower() if lower else hint)
        assert server._parse_runtime(screen)["act_state"] != "question", (place, hint)
        # It can still be reported as a menu that is not known.
        assert getattr(observed(screen, "agy"), "kind", None) != "question", (place, hint)


def test_agy_question_with_a_wrapped_option_label_stays_a_question():
    for indent in ("", "     "):
        text = AGY_QUESTION_NARROW["36"].replace(
            "> 1. A\n  2. B\n", f"> 1. Keep the current layout and\n{indent}add a note\n  2. B\n")
        assert server._parse_runtime(text)["act_state"] == "question"
        assert observed(text, "agy").kind == "question"
        for broken in (text.replace("  2. B", "  3. B"),
                       text.replace(f"{indent}add a note", "> add a note")):
            assert not isinstance(observed(broken, "agy"), human_wait.Screen)


def _wrap_pane(text, width, *, clip_footer=False):
    lines = []
    for line in text.splitlines():
        if not line.strip():
            lines.append("")
            continue
        if set(line.strip()) <= {"─"}:
            lines.append("─" * min(len(line), width))
            continue
        if clip_footer and line.startswith(
                ("  ↑/↓", "esc to cancel", "auto ·", "plan ·", "accept-edits ·")):
            lines.append(line[:width])
            continue
        indent = len(line) - len(line.lstrip(" "))
        chunks = textwrap.wrap(line[indent:], width=max(1, width - indent),
                               break_long_words=True, break_on_hyphens=True) or [""]
        lines.append(line[:indent] + chunks[0])
        lines.extend(chunks[1:])
    return "\n".join(lines)


def test_agy_url_approval_survives_50_and_36_column_wraps():
    capture = next(case["active"] for case in NATIVE_WAITS["cases"] if case["id"] == "agy-url-approval")
    expected = human_wait.Screen(
        "approval", (human_wait.AGY_URL_APPROVAL_TITLE, human_wait.AGY_MCP_APPROVAL_CONTROLS))
    for width in (50, 36):
        wrapped = _wrap_pane(capture, width)
        assert observed(wrapped, "agy") == expected, width
        assert not isinstance(observed(wrapped + "\nlater output", "agy"),
                              human_wait.Screen), width


def test_agy_command_approval_survives_clipped_50_and_36_column_footers():
    capture = next(case["active"] for case in APPROVALS if case["id"] == "agy-command")
    expected = human_wait.Screen("approval", ("Run this command?",))
    for width in (50, 36):
        clipped = _wrap_pane(capture, width, clip_footer=True)
        assert server._parse_runtime(clipped)["act_state"] == "ask", width
        assert observed(clipped, "agy") == expected, width
        assert not isinstance(observed(clipped + "\n● later output", "agy"),
                              human_wait.Screen), width
        assert not isinstance(observed(clipped.replace("4. No, cancel", "4. No, cancel now"), "agy"),
                              human_wait.Screen), width


def test_codex_folder_trust_requires_the_complete_current_choice():
    expected = human_wait.Screen("trust", ("Trust this folder?", "enter continue · esc quit"))
    assert observed(TRUST, "codex") == expected
    assert observed(TRUST.replace("› 1.", "  1.").replace("  2.", "› 2."), "codex") == expected
    for incomplete in ("Trust this folder?", TRUST.replace("› 1.", "  1."),
                       TRUST.replace("  2. Quit", "  2. Continue"),
                       TRUST + "\n› Draft input\n\n  gpt-5.4 medium · /fixture"):
        assert not isinstance(observed(incomplete, "codex"), human_wait.Screen)


@pytest.mark.parametrize("name,footer", [
    ("codex-0.158-trust-frame.txt", "enter continue · esc quit"),
    ("codex-0.167-trust-frame.txt", "enter continue · esc back"),
    ("codex-0.172-trust-frame.txt", "enter continue · esc back"),
    ("codex-0.174-trust-frame.txt", "enter continue · esc back"),
    ("codex-0.174-trust-frame-wrapped.txt", "enter continue · esc back"),
    ("codex-0.177-trust-frame.txt", "enter continue · esc back"),
], ids=["0.158", "0.167", "0.172", "0.174", "0.174-wrapped", "0.177"])
def test_codex_trust_frames_are_a_trust_wait(name, footer):
    text = (FIXTURES / name).read_text()
    assert observed(text, "codex") == human_wait.Screen("trust", ("Trust this folder?", footer))


@pytest.mark.parametrize("footer", ["enter continue · esc back · ^c quit", "enter review · esc return · private"])
def test_trust_wait_reaches_roster_and_parent_once(tmp_path, monkeypatch, footer):
    pane = (FIXTURES / "codex-0.177-trust-frame.txt").read_text().replace(
        "enter continue · esc back · ^c quit", footer)
    monkeypatch.setattr(server, "_rt_cache", {})
    monkeypatch.setattr(server, "_human_wait_captures", {})
    monkeypatch.setattr(server, "_provider_captures", {})
    runtime = server._roster_runtime("ChildCurie", dict(created=101, session_id="$1"),
                                     "codex-cli", {"ChildCurie": pane})
    assert runtime["act_state"] == "ask"
    evidence = server._human_wait_captures["ChildCurie"][2]["codex"]
    mail = []
    monitor = human_wait.Monitor(tmp_path / "human-waits.json",
                                 lambda row, screen: mail.append(screen.message(row["name"])) or "sent")
    for second in (0, 10, 20, 30):
        monitor.tick([sample(second, evidence)])
    assert len(mail) == 1
    assert "trust" in mail[0][1] and "private" not in mail[0][1]


def test_codex_restricted_trust_frame_is_unchanged():
    text = (FIXTURES / "codex-0.172-restricted-frame.txt").read_text()
    assert observed(text, "codex") == human_wait.Screen(
        "trust", ("Folder access", "Open restricted"))


NARROW_CODEX_TRUST = """\
  Trust this folder? Codex can
  read, edit, and run files
  here, subject to your
  permission settings. Folder
  settings can run code
  automatically, even without
  a model request. Continue
  only if you trust these
  files. Your trust decision
  will be saved.
› 1. Trust and continue
  2. Back to Agent Command
     Center
  enter continue · esc back
"""

NARROW_CODEX_RESTRICTED = """\
  Folder access
  /fixture/workspace

  Config, hooks, and exec
  policies from untrusted
  folders stay disabled.
  Trusted project folders can
  still contribute settings.
  Skills still load, and tools
  follow your permission
  settings. Opening will not
  change saved trust.

› 1. Open restricted
  2. Back to Agent Command
     Center

  enter continue · esc back
"""


@pytest.mark.parametrize("activity", [None, "wait", "ask"])
def test_codex_narrow_trust_frame_is_a_trust_wait(activity, monkeypatch):
    expected = human_wait.Screen("trust", ("Trust this folder?", "enter continue · esc back"))
    assert human_wait.observe(NARROW_CODEX_TRUST, "codex", activity) == expected
    alt_cursor = NARROW_CODEX_TRUST.replace("› 1.", "  1.").replace("  2.", "› 2.")
    assert human_wait.observe(alt_cursor, "codex", activity) == expected
    if activity == "wait":
        state, evidence = _capture(monkeypatch, "codex", NARROW_CODEX_TRUST)
        assert state == "ask" and evidence == expected


def _rows(text):
    return [line.strip() for line in human_wait.normalize(text).splitlines() if line.strip()][-45:]


def test_codex_narrow_trust_frame_rejects_incomplete_or_stale():
    wrapped_first = NARROW_CODEX_TRUST.replace(
        "› 1. Trust and continue\n  2. Back to Agent Command\n     Center\n",
        "› 1. Trust and\n     continue\n  2. Back to Agent\n     Command Center\n",
    )
    assert human_wait.observe(wrapped_first, "codex", "wait") == human_wait.Screen(
        "trust", ("Trust this folder?", "enter continue · esc back"))
    missing_center = NARROW_CODEX_TRUST.replace("     Center\n", "")
    assert human_wait._codex_choice(_rows(missing_center)) is None
    assert getattr(human_wait.observe(missing_center, "codex", "wait"), "kind", None) != "trust"
    for bad in (
        NARROW_CODEX_TRUST.replace("     Center\n", "     Center\n  extra line\n"),
        NARROW_CODEX_TRUST.replace("› 1.", "  1."),
        NARROW_CODEX_TRUST.replace("  2.", "› 2."),
        NARROW_CODEX_TRUST.replace("  enter continue · esc back\n", ""),
        NARROW_CODEX_TRUST + "\n› Draft input\n  gpt-5.4 medium · /fixture\n",
    ):
        assert not isinstance(human_wait.observe(bad, "codex", "wait"), human_wait.Screen)


@pytest.mark.parametrize("activity", [None, "wait", "ask"])
def test_codex_narrow_restricted_frame_is_a_trust_wait(activity, monkeypatch):
    expected = human_wait.Screen("trust", ("Folder access", "Open restricted"))
    assert human_wait.observe(NARROW_CODEX_RESTRICTED, "codex", activity) == expected
    alt_cursor = NARROW_CODEX_RESTRICTED.replace("› 1.", "  1.").replace("  2.", "› 2.")
    assert human_wait.observe(alt_cursor, "codex", activity) == expected
    if activity == "wait":
        state, evidence = _capture(monkeypatch, "codex", NARROW_CODEX_RESTRICTED)
        assert state == "ask" and evidence == expected
    for broken in (
        NARROW_CODEX_RESTRICTED.replace("     Center\n", ""),
        NARROW_CODEX_RESTRICTED.replace("  Config, hooks, and exec\n", ""),
        NARROW_CODEX_RESTRICTED.replace("esc back", "esc quit"),
    ):
        assert human_wait._codex_choice(_rows(broken)) is None
        assert getattr(human_wait.observe(broken, "codex", activity), "kind", None) != "trust"
    for bad in (
        NARROW_CODEX_RESTRICTED.replace("     Center\n", "     Center\n  extra line\n"),
        NARROW_CODEX_RESTRICTED.replace("› 1.", "  1."),
        NARROW_CODEX_RESTRICTED.replace("  2.", "› 2."),
        NARROW_CODEX_RESTRICTED + "\n› Draft input\n  gpt-5.4 medium · /fixture\n",
    ):
        assert not isinstance(human_wait.observe(bad, "codex", activity), human_wait.Screen)


@pytest.mark.parametrize("width", [34, 44, 70, 140])
@pytest.mark.parametrize("activity", [None, "wait", "ask"])
def test_codex_trust_and_restricted_wide_widths_unchanged(width, activity):
    trust_fixture = (FIXTURES / "codex-0.177-trust-frame.txt").read_text()
    if width < 40:
        # Narrow Codex panes drop the trailing "· ^c quit" hint so the footer stays on one line.
        trust_fixture = trust_fixture.replace(" · ^c quit", "")
    trust_text = _wrap_pane(trust_fixture, width)
    assert human_wait.observe(trust_text, "codex", activity) == human_wait.Screen(
        "trust", ("Trust this folder?", "enter continue · esc back"))
    restricted_text = _wrap_pane((FIXTURES / "codex-0.172-restricted-frame.txt").read_text(), width)
    assert human_wait.observe(restricted_text, "codex", activity) == human_wait.Screen(
        "trust", ("Folder access", "Open restricted"))


def test_legacy_display_approval_heuristics_alone_do_not_send_mail():
    for program in ("claude", "codex", "agy"):
        for weak in ("Do you want to continue? (y/n)", "Press enter to confirm or esc to cancel"):
            assert server._parse_runtime(weak)["act_state"] == "ask"
            assert observed(weak, program) is None


def test_confirmed_clear_rearms_and_restart_or_unknown_delivery_does_not_duplicate(tmp_path):
    path = tmp_path / "human-waits.json"
    sent = []

    def send(row, screen):
        sent.append(row["capture_id"])
        return "delivery_unknown"

    evidence = observed(TRUST, "codex")
    first = human_wait.Monitor(path, send)
    second = human_wait.Monitor(path, send)
    for monitor in (first, second):
        for capture in range(0, 31, 10):
            monitor.tick([sample(capture, evidence)])
    assert sent == [20]
    for capture in range(40, 61, 10):
        second.tick([sample(capture, None if capture == 40 else evidence)])
    assert sent == [20]

    second.tick([sample(70, "clear")])
    for capture in range(80, 111, 10):
        second.tick([sample(capture, evidence)])
    assert sent == [20, 100]


def test_missed_capture_restarts_timer_without_creating_a_journal(tmp_path):
    path = tmp_path / "human-waits.json"
    sent = []
    monitor = human_wait.Monitor(path, lambda row, _: sent.append(row["capture_id"]) or "sent")
    evidence = observed(TRUST, "codex")
    monitor.tick([sample(0, evidence)])
    monitor.tick([sample(10, evidence)])
    monitor.tick([])
    for capture in (30, 30, 40):
        monitor.tick([sample(capture, evidence)])
    assert not sent and not path.exists()
    monitor.tick([sample(50, evidence)])
    assert sent == [50]


def test_another_dashboard_observing_clear_restarts_the_full_timer(tmp_path):
    path = tmp_path / "human-waits.json"
    sent = []
    send = lambda row, _: sent.append(row["capture_id"]) or "sent"
    first = human_wait.Monitor(path, send)
    second = human_wait.Monitor(path, send)
    evidence = observed(TRUST, "codex")
    for capture in (0, 10, 20):
        first.tick([sample(capture, evidence)])
    second.tick([sample(25, "clear")])
    for capture in (30, 40, 50):
        first.tick([sample(capture, evidence)])
    assert sent == [20, 50]


@pytest.mark.parametrize("program", ["claude", "codex-cli", "dsh", "hermes", "antigravity"])
def test_shared_legacy_sweep_observes_children_before_the_first_turn(monkeypatch, program):
    native = human_wait.PROGRAMS[program]
    text = next(case["active"] for case in NATIVE_WAITS["cases"] if case["program"] == native)
    session = dict(created=101, session_id="$1", pane_pid=17, server_pid="23")
    # Without this, a tmux server on the machine answers in place of tmux_state.
    monkeypatch.setattr(server, "_display_tmux_identity", lambda: None)
    monkeypatch.setattr(server, "tmux_state", lambda: {"ChildCurie": session, "Standalone": session})
    monkeypatch.setattr(server, "agentmail_state", lambda: ({
        name: {"program": program} for name in ("ChildCurie", "Standalone")}, {}))
    monkeypatch.setattr(server, "_process_tree_snapshot", lambda: {})
    monkeypatch.setattr(server, "_tmux_row_state", lambda *args: (program, "agent", True, None))
    monkeypatch.setattr(server, "_stall_parent", lambda name, gen: "ParentNewton" if name == "ChildCurie" else "")
    monkeypatch.setattr(server, "_resume_registration", lambda *args: {"agent_id": 2, "project_key": "/fixture"})
    monkeypatch.setattr(server, "_rt_cache", {})
    monkeypatch.setattr(server, "_NATIVE_CONTEXT_CACHE", {})
    monkeypatch.setattr(server, "_provider_captures", {})
    monkeypatch.setattr(server, "_human_wait_captures", {})
    captures = []
    monkeypatch.setattr(server, "_tmux_run", lambda args, **kw: captures.append(args)
                        or SimpleNamespace(returncode=0, stdout=text))

    waits = []
    server._provider_stall_samples(waits)

    by_name = {row["name"]: row for row in waits}
    assert set(by_name) == {"ChildCurie", "Standalone"}
    assert by_name["ChildCurie"]["human_wait"] == observed(text, native)
    assert by_name["ChildCurie"]["parent"] == "ParentNewton"
    assert by_name["Standalone"]["human_wait"] == observed(text, native)
    assert by_name["Standalone"]["parent"] == ""
    assert sum("ChildCurie" in " ".join(args) for args in captures) == 1
    assert sum("Standalone" in " ".join(args) for args in captures) == 1
    assert server._human_wait_live_generations == {
        "ChildCurie": "101:$1:17:23", "Standalone": "101:$1:17:23",
    }


@pytest.mark.parametrize("parent, owner, disabled, generation_ok", [
    ("ParentNewton", "fixture-owner", "", True), ("DifferentParent", "fixture-owner", "", True),
    ("ParentNewton", "other-owner", "", True), ("ParentNewton", "fixture-owner", "1", True),
    ("ParentNewton", "fixture-owner", "", False),
])
def test_sender_revalidates_the_child_parent_and_mail_enabled(tmp_path, monkeypatch,
                                                             parent, owner, disabled, generation_ok):
    state_dir = tmp_path / "child-agents"
    state_dir.mkdir()
    state = state_dir / "ChildCurie.json"
    state.write_text(json.dumps(dict(agent_id=2, agent_name="ChildCurie", project_key="/fixture",
                                     program="codex", launch_origin="child", parent_agent=parent,
                                     registration_token=owner)))
    state.chmod(0o600)
    owner_file = tmp_path / "agent_token_ChildCurie"
    owner_file.write_text("fixture-owner")
    owner_file.chmod(0o600)
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("AGENTSTACK_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AGENTSTACK_CHILD_RESUME_HELPER", str(Path(__file__).resolve().parents[1] / "hooks/child_resume.py"))
    session = dict(created=101, session_id="$1", pane_pid=17, server_pid="23" if generation_ok else "24",
                   mail_disabled=disabled)
    monkeypatch.setattr(server, "tmux_state", lambda: {"ChildCurie": session})
    monkeypatch.setattr(server, "_tmux", lambda argv: "PARENT_AGENT=ParentNewton\n")
    monkeypatch.setattr(server, "_resume_registration", lambda name, programs: {
        "agent_id": 2 if name == "ChildCurie" else 1, "project_key": "/fixture"})
    calls = []
    monkeypatch.setattr(server, "_mcp_call", lambda tool, args, **kw: calls.append((tool, args)) or {
        "ok": True, "data": {"count": 1, "deliveries": [{"payload": {"id": 1}}], "verified_sender": True}})

    screen = observed(TRUST, "codex")
    result = server._human_wait_send(sample(20, screen), screen)

    allowed = parent == "ParentNewton" and owner == "fixture-owner" and not disabled and generation_ok
    assert result == ("sent" if allowed else "parent_unverified")
    if allowed:
        [(tool, args)] = calls
        assert tool == "send_message" and args["to"] == ["ParentNewton"]
        assert args["sender_name"] == "ChildCurie" and args["sender_token"] == "fixture-owner"
        assert "Trust this folder?" in args["body_md"] and "自動通知" in args["body_md"]
        assert "/home/example" not in args["body_md"] and "fixture-owner" not in args["body_md"]
    else:
        assert not calls


def test_failed_launch_suppresses_only_its_own_late_wait(tmp_path, monkeypatch):
    session = dict(created=101, session_id="$1", pane_pid=17, server_pid="23", codex_launch_id="a" * 32)
    monkeypatch.setattr(server, "tmux_state", lambda: {"ChildCurie": session})
    monkeypatch.setattr(server, "_failed_codex_launches", {})
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    calls = []
    monkeypatch.setattr(server, "_tmux", lambda args: calls.append(args) or "")
    binding = tmp_path / "codex_launches" / "2.json"
    binding.parent.mkdir()
    binding.write_text(json.dumps(dict(agent_name="ChildCurie", agent_id=2,
                                       launch_id=session["codex_launch_id"], expected_at=101)))
    binding.chmod(0o600)
    server._remember_failed_codex_launch("ChildCurie", 2, 102)
    assert not server._failed_codex_launches
    server._remember_failed_codex_launch("ChildCurie", 2, 100)
    screen = observed(TRUST, "codex")
    assert server._human_wait_send(sample(20, screen), screen) == "launch_failed"
    assert not calls
    session["codex_launch_id"] = "b" * 32
    assert server._human_wait_send(sample(20, screen), screen) == "parent_unverified"
    assert len(calls) == 1


@pytest.mark.parametrize("changes, status", [
    ({"error": {"code": "rejected"}}, "failed"),
    ({"errors": [{"code": "rejected"}]}, "failed"),
    ({"deliveries": [{"payload": {"error": {"code": "blocked"}}}]}, "failed"),
    ({"count": 0, "deliveries": []}, "delivery_unknown"),
    ({"deliveries": [{}, {}]}, "delivery_unknown"),
    ({"deliveries": [{}]}, "delivery_unknown"),
    ({"verified_sender": False}, "delivery_unknown"),
])
def test_unconfirmed_wait_mail_warns_once_without_retry(tmp_path, monkeypatch, caplog, changes, status):
    session = dict(created=101, session_id="$1", pane_pid=17, server_pid="23")
    monkeypatch.setattr(server, "tmux_state", lambda: {"ChildCurie": session})
    monkeypatch.setattr(server, "_tmux", lambda args: "PARENT_AGENT=ParentNewton")
    monkeypatch.setattr(server, "_resume_registration", lambda *args: dict(agent_id=2, project_key="/fixture"))
    monkeypatch.setattr(server, "_runtime_agent_token", lambda name: "fixture-owner")
    monkeypatch.setattr(server, "_child_resume_module", lambda: SimpleNamespace(
        _load_state=lambda path: dict(parent_agent="ParentNewton", launch_origin="child",
                                      registration_token="fixture-owner"),
        _validate_identity=lambda *args, **kwargs: None))
    calls = []
    data = {"count": 1, "deliveries": [{"payload": {"id": 1}}], "verified_sender": True, **changes}
    monkeypatch.setattr(server, "_mcp_call", lambda *args, **kwargs: calls.append(1) or {"ok": True, "data": data})
    monitor = human_wait.Monitor(tmp_path / "human-waits.json", server._human_wait_send)
    for capture in (0, 10, 20, 30, 40):
        monitor.tick([sample(capture, observed(TRUST, "codex"))])
    assert calls == [1]
    assert caplog.text.count("Human-wait Mail for ChildCurie: " + status) == 1


def test_one_notification_reaches_only_the_parent_on_isolated_mail(tmp_path, monkeypatch):
    import asyncio
    asyncio.run(_isolated_mail_scenario(tmp_path, monkeypatch))


async def _isolated_mail_scenario(tmp_path, monkeypatch):
    import asyncio
    from agentstack_mail import app, config, db
    from fastmcp import Client

    database = tmp_path / "mail.sqlite3"
    project = str(tmp_path / "project")
    for key, value in {
        "AGENTSTACK_MAIL_ENV_FILE": str(tmp_path / "missing.env"),
        "AGENTSTACK_MAIL_DATABASE_URL": "sqlite+aiosqlite:///" + str(database),
        "AGENTSTACK_MAIL_DB": str(database),
        "AGENTSTACK_MAIL_STORAGE_ROOT": str(tmp_path / "archive"),
        "AGENTSTACK_MAIL_NOTIFICATIONS_ENABLED": "false",
        "AGENTSTACK_MAIL_TOOLS_LOG_ENABLED": "false",
    }.items():
        monkeypatch.setenv(key, value)
    db.reset_database_state()
    config.clear_settings_cache()

    try:
        async with Client(app.build_mcp_server()) as client:
            await client.call_tool("ensure_project", {"human_key": project})
            agents = []
            for role in ("child", "parent", "sibling"):
                result = await client.call_tool("register_agent", dict(
                    project_key=project, program="codex", model="gpt-5.4", registration_token=f"fixture-{role}"))
                agents.append(result.structured_content or result.data)
            child, parent, _ = agents
            child_name, parent_name = child["name"], parent["name"]
            await client.call_tool("set_contact_policy", dict(project_key=project, agent_name=parent_name, policy="open"))

            state_dir = tmp_path / "child-agents"
            state_dir.mkdir()
            state = state_dir / f"{child_name}.json"
            state.write_text(json.dumps(dict(agent_id=child["id"], agent_name=child_name, project_key=project,
                                             program="codex", launch_origin="child", parent_agent=parent_name,
                                             registration_token="fixture-child")))
            state.chmod(0o600)
            owner = tmp_path / f"agent_token_{child_name}"
            owner.write_text("fixture-child")
            owner.chmod(0o600)
            monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
            monkeypatch.setenv("AGENTSTACK_HOME", str(tmp_path / "home"))
            monkeypatch.setenv("AGENTSTACK_CHILD_RESUME_HELPER", str(Path(__file__).resolve().parents[1] / "hooks/child_resume.py"))
            monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
            monkeypatch.setattr(server, "DB_PATH", str(database))
            monkeypatch.setattr(server, "_project_key", lambda: project)
            session = dict(created=101, session_id="$1", pane_pid=17, server_pid="23")
            monkeypatch.setattr(server, "tmux_state", lambda: {child_name: session})
            monkeypatch.setattr(server, "_tmux", lambda args: f"PARENT_AGENT={parent_name}\n")
            monkeypatch.setattr(server, "_mcp_tool_parameters", lambda tool: None)
            loop = asyncio.get_running_loop()
            deliveries = []

            async def deliver(params):
                result = await client.call_tool(params["name"], params["arguments"])
                payload = result.structured_content or result.data
                deliveries.extend(payload["deliveries"])
                return {"ok": True, "result": {"structuredContent": payload}}

            def rpc(method, params, timeout):
                assert method == "tools/call"
                return asyncio.run_coroutine_threadsafe(deliver(params), loop).result(timeout=15)

            monkeypatch.setattr(server, "_mcp_jsonrpc", rpc)
            screen = observed((FIXTURES / "codex-0.177-trust-frame.txt").read_text(), "codex")
            journal = tmp_path / "human-waits.json"
            for captures in ((0, 10, 20, 30), (40, 50, 60)):
                monitor = human_wait.Monitor(journal, server._human_wait_send)
                for capture in captures:
                    await asyncio.to_thread(monitor.tick, [sample(capture, screen, project_key=project,
                                                                  name=child_name, parent=parent_name,
                                                                  agent_id=child["id"])])

            [delivery] = deliveries
            assert delivery["payload"]["to"] == [parent_name]
            assert delivery["payload"]["from"] == child_name
    finally:
        db.reset_database_state()
        config.clear_settings_cache()

def test_codex_question_uses_fixed_controls_for_notification():
    from dashboard.terminal_state import activity

    screen="""  Question 1/1 (1 unanswered)
  A private question
  › 1. First              This is a private option.
    2. None of the above  Optionally, add details in notes (tab)
  tab to add notes | enter to submit answer | esc to interrupt"""
    assert activity(screen)=="question"
    evidence=human_wait.observe(screen,"codex","question")
    assert evidence.lines==("tab to add notes | enter to submit answer | esc to interrupt",)
    assert human_wait.observe(screen+"\n› New task", "codex", "wait")=="clear"


@pytest.mark.parametrize("footer,expected_control", [
    ("Enter to select · ↑/↓ to navigate · Esc to cancel",
     "Enter to select · ↑/↓ to navigate · Esc to cancel"),
    ("Enter to select · ↑/↓ to navigate · Esc to\ncancel",
     "Enter to select · ↑/↓ to navigate · Esc to cancel"),
])
def test_claude_question_notifies_with_fixed_controls_including_narrow_wrap(footer, expected_control):
    from dashboard.terminal_state import activity

    screen = (
        "Private question text?\n\n"
        "❯ 1. Private option A\n"
        "  2. Private option B\n\n"
        + footer
    )
    assert activity(screen) == "question"
    evidence = human_wait.observe(screen, "claude", "question")
    assert evidence == human_wait.Screen("question", (expected_control,))
    msg = evidence.message("ChildCurie")[1]
    assert "Private question" not in msg and "Private option" not in msg
    assert human_wait.observe(screen + "\n❯ New task", "claude", "wait") == "clear"


@pytest.mark.parametrize("control,tail", [
    ("↑/↓ to navigate · enter to select · esc to cancel", "──────── fixture ─"),
    ("enter to select · esc to cancel", ""),
    ("↑/↓ to navigate · ←/→ to switch · space to toggle · esc to cancel", "────────"),
    ("space to toggle · esc to cancel", ""),
])
def test_claude_ask_panel_exposes_only_controls(control, tail):
    options = ("❯ 1. [ ] A\n  2. [ ] Type something else\n     Next" if "toggle" in control
               else "❯ 1. A\n     Private detail\n  2. Type something else")
    panel = f"────────────\n  Ask · 項目\n\n  非公開の質問？\n{options}\n\n  {control}\n{tail}"
    assert server._parse_runtime(panel)["act_state"] == "question"
    assert observed(panel, "claude") == human_wait.Screen("question", (control,))
    for quoted in (control, panel + "\n❯ New task", "~~~text\n" + panel + "\n~~~",
                   panel.replace("❯ ", "  "), panel.replace("Ask ·", "Example")):
        assert server._parse_runtime(quoted)["act_state"] != "question"
        assert not isinstance(observed(quoted, "claude"), human_wait.Screen)


@pytest.mark.parametrize("first", [
    "Yes, and use auto mode", "Yes, auto-accept edits", "Yes, and bypass permissions",
    "Yes, clear context (50% used)\n  2. Yes, auto-accept edits",
])
def test_claude_plan_approval_never_quotes_editor_or_path(first):
    manual = len(first.splitlines()) + 1
    panel = (f"Would you like to proceed?\n❯ 1. {first}\n"
             f"  {manual}. Yes, manually approve edits\n  {manual + 1}. Tell Claude what to change\n"
             "     shift+tab to approve with this feedback\n"
             " ctrl+g to edit in Editor · private.md ·\n esc to cancel")
    assert server._parse_runtime(panel)["act_state"] == "ask"
    assert observed(panel, "claude") == human_wait.Screen("approval", ("Would you like to proceed?",))
    assert server._parse_runtime(panel + "\n❯ New task")["act_state"] != "ask"
    assert not isinstance(observed("~~~text\n" + panel + "\n~~~", "claude"), human_wait.Screen)


@pytest.mark.parametrize("focus,control", [
    ("❯    Next", "↑/↓ to navigate · enter to confirm · esc to cancel"),
    ("❯ 3. [ ] Type something else", "enter to confirm · ctrl+g to edit in Editor · esc to cancel"),
    ("❯ 1. Submit answers", "↑/↓ to navigate · ←/→ to switch · enter to select · esc to cancel"),
])
def test_claude_ask_other_stages_keep_waiting(focus, control):
    rows = (f"{focus}\n    2. Cancel" if "answers" in focus else
            f"    1. [✔] A\n    2. [ ] B\n  {focus}")
    panel = f"────────────\n  Ask  色   数   Submit\n\n  非公開\n  {rows}\n\n  {control}"
    assert server._parse_runtime(panel)["act_state"] == "question"
    evidence = observed(panel, "claude")
    assert evidence.kind == "question" and "Editor" not in evidence.lines[0]


def test_installed_claude_still_has_ask_panel_labels():
    """Release smoke check for the native CLI. Never launch it or read its settings."""
    import mmap
    import shutil

    binary = shutil.which("claude")
    if not binary:
        pytest.skip("Claude Code not installed")
    with open(binary, "rb") as stream:
        if stream.read(2) == b"#!":
            pytest.skip("launcher script, not the native CLI")
        with mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as image:
            for label in (b"Type something else", b"Submit answers", b"Tell Claude what to change",
                          b"Yes, manually approve edits"):
                assert image.find(label) >= 0, f"Check current Claude question and plan screens for {label!r}"


def test_claude_approval_footer_accepts_report_clause_and_rejects_unknown():
    footer = "Esc to cancel · Tab to amend · ctrl+x r to report unwanted prompt"
    body = "Do you want to proceed?\n❯ 1. Yes\n  2. No\n"
    assert observed(body + footer, "claude") == human_wait.Screen("approval", (footer,))
    lower = "tab to amend · ctrl+x r to report unwanted prompt · esc to cancel"
    assert observed(body + lower, "claude") == human_wait.Screen("approval", (lower,))
    assert server._parse_runtime(body + lower)["act_state"] == "ask"
    assert observed(body + "Esc to cancel · Tab to amend · unknown clause", "claude") is None
    assert observed(body + "Esc to cancel · esc to cancel", "claude") is None


def test_claude_2_1_355_folder_trust_screen_is_detected(monkeypatch):
    screen = (
        "────────────────────────────────────────────────────────────\n"
        " Trust this folder?\n"
        " /fixture/private/workspace\n"
        " Files here can run code without asking. Learn more\n"
        " ❯ No, exit\n"
        "   Yes, I trust this folder\n"
        " enter to confirm · esc to cancel\n"
    )
    state, evidence = _capture(monkeypatch, "claude", screen)
    assert state == "ask"
    assert evidence == human_wait.Screen("trust", ("Trust this folder?",))
    assert "/fixture/private/workspace" not in evidence.message("ChildCurie")[1]


AGY_FILE_APPROVAL = (
    "● Explored 1 file (HEAD) (ctrl+o to expand)\n"
    "File access\n"
    "────────────────────────────────────────────────────────────\n"
    "Read: /fixture/secret-repo/worktree/.git/HEAD\n"
    "Allow access to this file?\n"
    "> 1. Yes, allow access\n"
    "  2. No, deny access\n"
    "  ↑/↓ Navigate\n"
    "accept-edits · Gemini Fixture (High) · high\n"
)


def test_agy_file_approval_detects_wide_and_wrapped_without_quoting_path():
    expected = human_wait.Screen(
        "approval", (human_wait.AGY_FILE_APPROVAL_TITLE, human_wait.AGY_FILE_APPROVAL_CONTROLS))
    for width in (None, 50, 36):
        capture = AGY_FILE_APPROVAL if width is None else _wrap_pane(AGY_FILE_APPROVAL, width)
        assert server._parse_runtime(capture)["act_state"] == "ask", width
        screen = observed(capture, "agy")
        assert screen == expected, width
        assert "/fixture/secret-repo" not in screen.message("ChildCurie")[1]
        assert not isinstance(observed(capture + "\n● later output", "agy"), human_wait.Screen), width
    assert observed(AGY_FILE_APPROVAL.replace("> 1.", "  1.").replace("  2.", "> 2."), "agy") == expected
    for broken in (
        AGY_FILE_APPROVAL.replace("File access\n", ""),
        AGY_FILE_APPROVAL.replace("  2. No, deny access\n", ""),
        AGY_FILE_APPROVAL.replace("  ↑/↓ Navigate\n", ""),
    ):
        assert not isinstance(observed(broken, "agy"), human_wait.Screen)


# While it waits for an answer, Antigravity 1.6.5 adds this count behind the model, or in a
# narrow pane in its place. Copied from one real question at these widths.
AGY_WAITING_STATUS = {
    "100": "esc to cancel                        accept-edits · Gemini Neon · low · ⚑ 1 needs you · alt+[ agents",
    "72": "esc to cancel                               ⚑ 1 needs you · alt+[ agents",
    "60": "esc to cancel\t\t\t⚑ 1 needs you · alt+[ agents",
    "40": "esc to can  ⚑ 1 needs you · alt+[ agents",
    "36": "esc to  ⚑ 1 needs you · alt+[ agents",
    "several": "accept-edits · Gemini 4 Neon (Low) · low · ⚑ 2 need you · alt+[ agents",
}


def _agy_menus_with(status):
    """Every known menu, and the same menu above another bottom line."""
    menus = [*AGY_QUESTION_NARROW.values(), *AGY_MCP_NARROW.values(), AGY_FILE_APPROVAL,
             *(case["active"] for case in NATIVE_WAITS["cases"]
               if case["id"] in {"agy-url-approval", "agy-mcp-approval"}),
             next(case["active"] for case in APPROVALS if case["id"] == "agy-command")]
    return [(text, text.rstrip("\n").rsplit("\n", 1)[0] + "\n" + status) for text in menus]


@pytest.mark.parametrize("status", AGY_WAITING_STATUS.values(), ids=AGY_WAITING_STATUS)
def test_agy_count_of_waiting_conversations_does_not_hide_the_menu(status):
    for text, waiting in _agy_menus_with(status):
        assert server._parse_runtime(waiting)["act_state"] == server._parse_runtime(text)["act_state"], text
        screen = observed(waiting, "agy")
        assert isinstance(screen, human_wait.Screen) and screen == observed(text, "agy"), text
        assert not isinstance(observed(waiting + "\nnew output after the menu", "agy"), human_wait.Screen), text


@pytest.mark.parametrize("row", [
    "⚑ archived", "e ⚑ done", "esc ⚑ 1 needs you · alt+[ agents", "⚑ 1 needs you · alt+[ agents",
    "esc to cancel   ⚑ 0 need you · alt+[ agents", "esc to cancel   ⚑ 1 needs you · alt+[ agents soon",
    "esc to cancel   done · ⚑ 1 needs you · alt+[ agents"])
def test_agy_other_text_with_a_flag_is_not_the_line_under_a_menu(row):
    # A command approval already takes any words behind "esc to cancel".
    for text, other in _agy_menus_with(row)[:-1]:
        assert server._parse_runtime(other)["act_state"] not in {"ask", "question"}, text
        assert not isinstance(observed(other, "agy"), human_wait.Screen), text


def test_agy_status_tool_confirmation_pending_reaches_roster_and_parent_once(tmp_path, monkeypatch):
    session = dict(created=101, session_id="$1", pane_pid=17, server_pid="23", tmux_pid=23)
    status_path = tmp_path / "child-agents" / "ChildCurie.agy-status.json"
    status_path.parent.mkdir(parents=True)
    status_path.write_text(json.dumps({
        "tmux": "ChildCurie|$1|101|23",
        "activity": "ask",
        "tool_confirmation_pending": True,
    }))
    status_path.chmod(0o600)

    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(server, "_display_tmux_identity", lambda: None)
    monkeypatch.setattr(server, "tmux_state", lambda: {"ChildCurie": session})
    monkeypatch.setattr(server, "agentmail_state", lambda: ({"ChildCurie": {"program": "antigravity"}}, {}))
    monkeypatch.setattr(server, "_process_tree_snapshot", lambda: {})
    monkeypatch.setattr(server, "_tmux_row_state", lambda *args: ("antigravity", "agent", True, None))
    monkeypatch.setattr(server, "_stall_parent", lambda name, gen: "ParentNewton")
    monkeypatch.setattr(server, "_resume_registration", lambda *args: {"agent_id": 2, "project_key": "/fixture"})
    for attr in ("_rt_cache", "_NATIVE_CONTEXT_CACHE", "_provider_captures", "_human_wait_captures"):
        monkeypatch.setattr(server, attr, {})

    unrecognized_modal = (
        "● Working on step\n"
        "New confirmation prompt\n"
        "  secret-token-should-never-appear\n"
        "accept-edits · Gemini Fixture (High) · high\n"
    )
    monkeypatch.setattr(server, "_tmux_run", lambda args, **kw: SimpleNamespace(returncode=0, stdout=unrecognized_modal))

    rt = server._roster_runtime("ChildCurie", session, "antigravity", {"ChildCurie": unrecognized_modal})
    assert rt["act_state"] == "ask"

    waits = []
    server._provider_stall_samples(waits)
    [child] = waits
    assert child["human_wait"] == human_wait.Screen("approval", ("Tool confirmation pending",))
    assert "secret-token" not in child["human_wait"].message("ChildCurie")[1]

    # Wrong tmux identity must not trigger ask or approval.
    status_path.write_text(json.dumps({
        "tmux": "ChildCurie|$99|101|23",
        "activity": "ask",
        "tool_confirmation_pending": True,
    }))
    server._rt_cache.clear()
    server._human_wait_captures.clear()
    waits_wrong = []
    server._provider_stall_samples(waits_wrong)
    assert not isinstance(waits_wrong[0]["human_wait"], human_wait.Screen)

    # Idle composer clears even if status file lagged.
    status_path.write_text(json.dumps({
        "tmux": "ChildCurie|$1|101|23",
        "activity": "ask",
        "tool_confirmation_pending": True,
    }))
    idle_agy = next(case["dismissed"] for case in APPROVALS if case["program"] == "agy")
    server._rt_cache.clear()
    server._human_wait_captures.clear()
    monkeypatch.setattr(server, "_tmux_run", lambda args, **kw: SimpleNamespace(returncode=0, stdout=idle_agy))
    rt_idle = server._roster_runtime("ChildCurie", session, "antigravity", {"ChildCurie": idle_agy})
    assert rt_idle["act_state"] == "wait"
    waits_idle = []
    server._provider_stall_samples(waits_idle)
    assert waits_idle[0]["human_wait"] == "clear"


@pytest.mark.parametrize("case_id, program, active, dismissed, secret", [
    (
        "claude-2.1.355-hook",
        "claude",
        " │ Hook PreToolUse:Bash requires confirmation for this command:\n"
        " │ PRIVATE_SECRET_TOKEN_CLAUDE\n"
        " Do you want to proceed?\n"
        " ❯ 1. Yes\n"
        "   2. No\n"
        " tab to amend · ctrl+x r to report unwanted prompt · esc to cancel\n",
        next(c["dismissed"] for c in APPROVALS if c["program"] == "claude"),
        "PRIVATE_SECRET_TOKEN_CLAUDE",
    ),
    (
        "codex-command",
        "codex",
        next(c["active"] for c in APPROVALS if c["program"] == "codex"),
        next(c["dismissed"] for c in APPROVALS if c["program"] == "codex"),
        "ORRERY_FIXTURE",
    ),
    (
        "agy-file-access",
        "agy",
        AGY_FILE_APPROVAL,
        next(c["dismissed"] for c in APPROVALS if c["program"] == "agy"),
        "secret-repo",
    ),
    (
        "dsh-approval",
        "dsh",
        next(c["active"] for c in APPROVALS if c["program"] == "dsh"),
        next(c["dismissed"] for c in APPROVALS if c["program"] == "dsh"),
        "fixture",
    ),
    (
        "hermes-approval",
        "hermes",
        next(c["active"] for c in APPROVALS if c["program"] == "hermes"),
        next(c["dismissed"] for c in APPROVALS if c["program"] == "hermes"),
        "fixture",
    ),
], ids=lambda v: v if isinstance(v, str) and "-" in v else "")
def test_all_five_harnesses_approval_wait_notifies_parent_after_threshold(
        tmp_path, monkeypatch, case_id, program, active, dismissed, secret):
    state, evidence = _capture(monkeypatch, program, active)
    assert state == "ask"
    assert isinstance(evidence, human_wait.Screen) and evidence.kind == "approval"
    sent = []
    monitor = human_wait.Monitor(
        tmp_path / "human-waits.json",
        lambda row, screen: sent.append((row["capture_id"], screen.message(row["name"]))) or "sent",
    )
    wait = human_wait.APPROVAL_WAIT_SECONDS
    for capture in range(0, wait, 10):
        monitor.tick([sample(capture, evidence, program=program)])
    assert not sent
    monitor.tick([sample(wait, evidence, program=program)])
    monitor.tick([sample(wait + 10, evidence, program=program)])
    assert len(sent) == 1 and sent[0][0] == wait
    subject, body = sent[0][1]
    assert "2分以上" in body and secret not in subject and secret not in body
    monitor.tick([sample(wait + 20, observed(dismissed, program), program=program)])
    assert len(sent) == 1


@pytest.mark.parametrize("parent, expected_to, expected_timeout", [
    ("PeerParent@remote", "@PeerParent@remote", 15),
    ("ParentNewton", "ParentNewton", 3),
])
def test_peer_parent_observation_mail_uses_longer_timeout(
        tmp_path, monkeypatch, parent, expected_to, expected_timeout):
    state_dir = tmp_path / "child-agents"
    state_dir.mkdir()
    state = state_dir / "ChildCurie.json"
    state.write_text(json.dumps(dict(agent_id=2, agent_name="ChildCurie", project_key="/fixture",
                                     program="claude", launch_origin="child", parent_agent=parent,
                                     registration_token="fixture-owner")))
    state.chmod(0o600)
    owner_file = tmp_path / "agent_token_ChildCurie"
    owner_file.write_text("fixture-owner")
    owner_file.chmod(0o600)
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("AGENTSTACK_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AGENTSTACK_CHILD_RESUME_HELPER", str(Path(__file__).resolve().parents[1] / "hooks/child_resume.py"))
    session = dict(created=101, session_id="$1", pane_pid=17, server_pid="23")
    monkeypatch.setattr(server, "tmux_state", lambda: {"ChildCurie": session})
    monkeypatch.setattr(server, "_tmux", lambda argv: f"PARENT_AGENT={parent}\n")
    monkeypatch.setattr(server, "_resume_registration", lambda name, programs: {
        "agent_id": 2 if name == "ChildCurie" else 1, "project_key": "/fixture"})
    recorded = []
    monkeypatch.setattr(server, "_mcp_call", lambda tool, args, **kw: recorded.append((tool, args, kw)) or {
        "ok": True, "data": {"count": 1, "deliveries": [{"payload": {"status": "Delivered"}}], "verified_sender": True}})

    screen = human_wait.Screen("approval", ("tab to amend · esc to cancel",))
    row = sample(120, screen, program="claude", parent=parent)
    assert server._human_wait_send(row, screen) == "sent"
    [(tool, args, kw)] = recorded
    assert tool == "send_message" and args["to"] == [expected_to]
    assert kw["timeout"] == expected_timeout


@pytest.mark.parametrize("case_id, program, active, dismissed, secret", [
    (
        "claude-parentless",
        "claude",
        " │ Hook PreToolUse:Bash requires confirmation for this command:\n"
        " │ SECRET_PARENTLESS_CLAUDE\n"
        " Do you want to proceed?\n"
        " ❯ 1. Yes\n"
        "   2. No\n"
        " tab to amend · ctrl+x r to report unwanted prompt · esc to cancel\n",
        next(c["dismissed"] for c in APPROVALS if c["program"] == "claude"),
        "SECRET_PARENTLESS_CLAUDE",
    ),
    (
        "codex-parentless",
        "codex",
        next(c["active"] for c in APPROVALS if c["program"] == "codex"),
        next(c["dismissed"] for c in APPROVALS if c["program"] == "codex"),
        "ORRERY_FIXTURE",
    ),
    (
        "agy-parentless",
        "agy",
        AGY_FILE_APPROVAL,
        next(c["dismissed"] for c in APPROVALS if c["program"] == "agy"),
        "secret-repo",
    ),
    (
        "dsh-parentless",
        "dsh",
        next(c["active"] for c in APPROVALS if c["program"] == "dsh"),
        next(c["dismissed"] for c in APPROVALS if c["program"] == "dsh"),
        "fixture",
    ),
    (
        "hermes-parentless",
        "hermes",
        next(c["active"] for c in APPROVALS if c["program"] == "hermes"),
        next(c["dismissed"] for c in APPROVALS if c["program"] == "hermes"),
        "fixture",
    ),
], ids=lambda v: v if isinstance(v, str) and "-parentless" in v else "")
def test_all_five_harnesses_parentless_sticker_shows_after_4m_and_autocloses(
        tmp_path, monkeypatch, case_id, program, active, dismissed, secret):
    state, evidence = _capture(monkeypatch, program, active)
    assert state == "ask" and isinstance(evidence, human_wait.Screen)
    question, detail = evidence.sticker("SoloAgent", "WSL")
    assert "SoloAgent" in question and "WSL" in question and "許可確認" in question
    assert "返信では許可になりません" in detail
    assert secret not in question and secret not in detail
    assert "\n" not in question and "\n" not in detail and len(question) <= 120 and len(detail) <= 240

    opened, closed = [], []
    monitor = human_wait.Monitor(
        tmp_path / "human-waits.json",
        lambda *args: pytest.fail("parentless must not send parent Mail"),
        sticker_send=lambda row, screen, req_id: opened.append((row["capture_id"], req_id, screen)) or "shown",
        sticker_close=lambda proj, name, req_id: closed.append((proj, name, req_id)) or "closed",
    )
    wait = human_wait.PARENTLESS_STICKER_WAIT_SECONDS
    for capture in (*range(0, wait, 10), wait - 1):
        monitor.tick([sample(capture, evidence, name="SoloAgent", parent="", program=program)])
    assert not opened and not closed
    monitor.tick([sample(wait, evidence, name="SoloAgent", parent="", program=program)])
    monitor.tick([sample(wait + 10, evidence, name="SoloAgent", parent="", program=program)])
    assert len(opened) == 1 and opened[0][0] == wait
    first_id = opened[0][1]
    # Progress auto-closes the opened sticker.
    monitor.tick([sample(wait + 20, observed(dismissed, program), name="SoloAgent", parent="", program=program)])
    assert closed == [("/fixture", "SoloAgent", first_id)]
    # A new wait episode later gets a new request_id after another full 4 minutes.
    for capture in range(wait + 30, wait + 30 + wait + 10, 10):
        monitor.tick([sample(capture, evidence, name="SoloAgent", parent="", program=program)])
    assert len(opened) == 2 and opened[1][1] != first_id


def test_parentless_startup_trust_also_waits_full_four_minutes(tmp_path):
    evidence = observed(TRUST, "codex")
    assert evidence.kind == "trust"
    opened = []
    monitor = human_wait.Monitor(
        tmp_path / "human-waits.json",
        lambda *args: pytest.fail("unexpected parent Mail"),
        sticker_send=lambda row, screen, req_id: opened.append(row["capture_id"]) or "shown",
        sticker_close=lambda *args: "closed",
    )
    for capture in (0, 10, 20, 30, 60):
        monitor.tick([sample(capture, evidence, name="SoloAgent", parent="")])
    assert not opened


def test_parentless_quota_limit_never_opens_sticker_and_closes_prior_sticker(tmp_path):
    quota = human_wait.Screen("quota_limit", ("Antigravity CLI quota limit reached",))
    approval = observed(AGY_FILE_APPROVAL, "agy")
    mail_sent, opened, closed = [], [], []
    monitor = human_wait.Monitor(
        tmp_path / "human-waits.json",
        lambda row, screen: mail_sent.append((row["name"], screen.kind)) or "sent",
        sticker_send=lambda row, screen, req_id: opened.append((row["name"], screen.kind, req_id)) or "shown",
        sticker_close=lambda proj, name, req_id: closed.append((name, req_id)) or "closed",
    )
    wait = human_wait.PARENTLESS_STICKER_WAIT_SECONDS
    # Parentless quota_limit never triggers a sticker even well past 4 minutes.
    for capture in range(0, wait + 60, 10):
        monitor.tick([sample(capture, quota, name="SoloAgent", parent="", program="antigravity")])
    assert not opened and not mail_sent
    # Child quota_limit continues to notify the parent via Mail at 20s.
    for capture in (0, 10, 20):
        monitor.tick([sample(capture, quota, name="ChildAgy", parent="ParentNewton", program="antigravity")])
    assert mail_sent == [("ChildAgy", "quota_limit")]
    # Moving from an open approval sticker into quota_limit closes the approval sticker.
    for capture in range(wait + 70, 2 * wait + 80, 10):
        monitor.tick([sample(capture, approval, name="SoloAgent", parent="", program="antigravity")])
    assert len(opened) == 1
    monitor.tick([sample(2 * wait + 90, quota, name="SoloAgent", parent="", program="antigravity")])
    assert closed == [("SoloAgent", opened[0][2])]


def test_parentless_sticker_dismissed_by_user_does_not_reopen_or_fail_close(tmp_path):
    journal = tmp_path / "human-waits.json"
    evidence = observed(AGY_FILE_APPROVAL, "agy")
    # Simulate server-side sticker ledger states: pending -> dismissed (user clicked x) -> closed.
    ledger = {}
    opened, closed = [], []

    def send(row, screen, req_id):
        opened.append(req_id)
        ledger[req_id] = "pending"
        return "app_offline"

    def close(proj, name, req_id):
        closed.append((req_id, ledger.get(req_id)))
        if req_id not in ledger:
            return "not_found"
        # Matches Mail's _close_own_sticker: already-dismissed stickers return status="closed".
        if ledger[req_id] == "pending":
            ledger[req_id] = "dismissed"
        return "closed"

    make = lambda: human_wait.Monitor(
        journal,
        lambda *args: pytest.fail("unexpected parent Mail"),
        sticker_send=send,
        sticker_close=close,
    )
    wait = human_wait.PARENTLESS_STICKER_WAIT_SECONDS
    first = make()
    for capture in range(0, wait + 10, 10):
        first.tick([sample(capture, evidence, name="SoloAgent", parent="", program="antigravity")],
                   live_generations={"SoloAgent": "101:$1:17:23"})
    assert len(opened) == 1
    req_id = opened[0]

    # User dismisses the sticker with x while the agent stays on the exact same confirmation.
    ledger[req_id] = "dismissed"
    for capture in range(wait + 10, 2 * wait + 20, 10):
        first.tick([sample(capture, evidence, name="SoloAgent", parent="", program="antigravity")],
                   live_generations={"SoloAgent": "101:$1:17:23"})
    # Even after a Dashboard restart while still stuck, no second sticker is emitted.
    restarted = make()
    for capture in range(2 * wait + 20, 3 * wait + 40, 10):
        restarted.tick([sample(capture, evidence, name="SoloAgent", parent="", program="antigravity")],
                       live_generations={"SoloAgent": "101:$1:17:23"})
    assert opened == [req_id] and closed == []

    # When the agent finally moves on, close=True succeeds cleanly on the dismissed row and re-arms.
    restarted.tick([sample(3 * wait + 50, "clear", name="SoloAgent", parent="", program="antigravity")],
                   live_generations={"SoloAgent": "101:$1:17:23"})
    assert closed == [(req_id, "dismissed")]
    saved = json.loads(journal.read_text())["events"]
    assert all("sticker" not in entry for entry in saved.values())


def test_sticker_replacement_backlog_is_bounded_and_drains(tmp_path, caplog):
    journal = tmp_path / "human-waits.json"
    opened, attempts = [], []
    healthy = False

    def close(project, name, req):
        attempts.append(req)
        return "closed" if healthy else "unconfirmed"

    worker = human_wait.Monitor(
        journal, None, sticker_close=close,
        sticker_send=lambda row, screen, req: opened.append(req) or "shown")
    limit = human_wait.MAX_CLOSING_PER_KEY
    budget = human_wait.MAX_CLOSING_PER_TICK
    wait = human_wait.PARENTLESS_STICKER_WAIT_SECONDS

    def tick(rows):
        before = len(attempts)
        worker.tick(rows)
        assert len(attempts) - before <= budget

    def rows(t, title):
        return [sample(t, human_wait.Screen("approval", (str(title),)), name=name,
                       agent_id=i, parent="")
                for i, name in enumerate(("SoloAgent", "OtherAgent"), 1)]

    for title in range(limit + 3):
        start = title * (wait + 10)
        for t in range(start, start + wait + 1, 10):
            tick(rows(t, title))
    assert len(opened) == 2 * (limit + 1)
    assert all(req in journal.read_text() for req in opened)
    assert set(attempts) == set(opened[:-2])
    assert caplog.text.count("Human-wait sticker close for") == 2 * limit

    healthy = True
    attempts.clear()
    for _ in range(2 * limit):
        tick([])
    assert sorted(attempts) == sorted(opened[:-2])
    assert all("closing" not in e for e in json.loads(journal.read_text())["events"].values())
    for t in range(start + wait + 10, start + 2 * wait + 20, 10):
        tick(rows(t, title))
    assert len(opened) == 2 * (limit + 2)
    tick([])
    assert sorted(attempts) == sorted(opened[:-2])


@pytest.mark.parametrize("retired", [False, True])
def test_current_and_superseded_stickers_share_one_close_budget(tmp_path, retired):
    journal = tmp_path / "human-waits.json"
    rows = [sample(100, "clear", name=name, agent_id=i, parent="")
            for i, name in enumerate(("SoloAgent", "OtherAgent"), 1)]
    events = {}
    for row in rows:
        key = json.dumps([row["project_key"], row["agent_id"], row["generation"], ""])
        events[key] = dict(screen=["approval", "B"], capture=90,
                           sticker=[row["name"], f"hw-{row['agent_id']}"])
    next(iter(events.values()))["closing"] = [["SoloAgent", "hw-old"]]
    journal.write_text(json.dumps(dict(version=1, events=events)))
    journal.chmod(0o600)
    attempts = []

    def close(project, name, req):
        attempts.append(req)
        return "unconfirmed" if len(attempts) <= 3 else "closed"

    worker = human_wait.Monitor(journal, None, sticker_send=lambda *args: pytest.fail(), sticker_close=close)
    if retired:
        worker.tick([], live_generations={})
    else:
        worker.tick(rows)
    assert attempts == ["hw-old"]
    for count in range(2, 7):
        worker.tick([])
        assert len(attempts) == count
    worker.tick([])
    assert attempts == ["hw-old", "hw-1", "hw-2"] * 2
    assert all("closing" not in entry and "sticker" not in entry
               for entry in json.loads(journal.read_text())["events"].values())


def test_sticker_close_distinguishes_missing_from_empty_token(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    args = ("/fixture", "SoloAgent", "hw-001")
    assert server._human_wait_sticker_close(*args) == "sender_unavailable"
    (tmp_path / "agent_token_SoloAgent").touch()
    assert server._human_wait_sticker_close(*args) == "unconfirmed"


@pytest.mark.parametrize("failure", ["replacement", "token_io"])
def test_sticker_close_survives_transient_failure(tmp_path, monkeypatch, failure):
    journal = tmp_path / "human-waits.json"
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    owner = tmp_path / "agent_token_SoloAgent"
    owner.write_text("fixture-owner")
    opened, calls = [], []

    def rpc(tool, payload, **kwargs):
        calls.append(payload["request_id"])
        if failure == "replacement" and len(calls) == 1:
            raise TimeoutError
        return {"ok": True, "data": {"status": "closed"}}

    monkeypatch.setattr(server, "_mcp_call", rpc)
    def monitor():
        return human_wait.Monitor(
            journal, None, sticker_close=server._human_wait_sticker_close,
            sticker_send=lambda row, screen, req: opened.append(req) or "shown")

    worker = monitor()
    wait = human_wait.PARENTLESS_STICKER_WAIT_SECONDS
    def show(start, title):
        for capture in range(start, start + wait + 1, 10):
            worker.tick([sample(capture, human_wait.Screen("approval", (title,)),
                                name="SoloAgent", parent="")])

    show(0, "A")
    if failure == "replacement":
        show(wait + 10, "B")
        assert len(opened) == 2 and calls == [opened[0]]
    else:
        original = server.os.open
        def unavailable(path, *args, **kwargs):
            if path == str(owner):
                raise OSError("temporary read failure")
            return original(path, *args, **kwargs)
        with monkeypatch.context() as patch:
            patch.setattr(server.os, "open", unavailable)
            worker.tick([], live_generations={})
        assert not calls
    assert opened[0] in journal.read_text()
    recovered = monitor()
    recovered.tick([])
    assert opened[0] not in journal.read_text()
    recovered.tick([])
    assert calls == [opened[0]] * (2 if failure == "replacement" else 1)
    if failure == "replacement":
        assert opened[1] in journal.read_text()


def test_parentless_sticker_survives_dashboard_restart_without_duplicate_or_leak(tmp_path):
    journal = tmp_path / "human-waits.json"
    evidence = observed(AGY_FILE_APPROVAL, "agy")
    opened, closed = [], []
    make = lambda: human_wait.Monitor(
        journal,
        lambda *args: pytest.fail("unexpected parent Mail"),
        sticker_send=lambda row, screen, req_id: opened.append(req_id) or "shown",
        sticker_close=lambda proj, name, req_id: closed.append((name, req_id)) or "closed",
    )
    wait = human_wait.PARENTLESS_STICKER_WAIT_SECONDS
    first = make()
    for capture in range(0, wait + 10, 10):
        first.tick([sample(capture, evidence, name="SoloAgent", parent="", program="antigravity")],
                   live_generations={"SoloAgent": "101:$1:17:23"})
    assert len(opened) == 1
    req_id = opened[0]

    # Dashboard restarts while still stuck: no duplicate, no premature close.
    second = make()
    for capture in range(wait + 10, 2 * wait + 20, 10):
        second.tick([sample(capture, evidence, name="SoloAgent", parent="", program="antigravity")],
                    live_generations={"SoloAgent": "101:$1:17:23"})
    assert opened == [req_id] and closed == []

    # Incomplete tmux inventory must not close an open sticker.
    second.tick([], live_generations=None)
    assert closed == []

    # Another restart, then the agent clears: closes the original persisted sticker.
    third = make()
    third.tick([sample(2 * wait + 30, "clear", name="SoloAgent", parent="", program="antigravity")],
               live_generations={"SoloAgent": "101:$1:17:23"})
    assert closed == [("SoloAgent", req_id)]

    # Open a second sticker, then the session exits across a Dashboard restart -> auto-close.
    for capture in range(2 * wait + 40, 3 * wait + 50, 10):
        third.tick([sample(capture, evidence, name="SoloAgent", parent="", program="antigravity")],
                   live_generations={"SoloAgent": "101:$1:17:23"})
    assert len(opened) == 2
    req_id_2 = opened[1]
    fourth = make()
    fourth.tick([], live_generations={})
    assert req_id_2 not in journal.read_text()
    fourth.tick([], live_generations={})
    assert closed == [("SoloAgent", req_id), ("SoloAgent", req_id_2)]


@pytest.mark.parametrize("terminal_status", ["closed", "not_found", "sender_unavailable"])
def test_parentless_sticker_close_retries_until_confirmed_or_sender_gone(tmp_path, terminal_status, caplog):
    journal = tmp_path / "human-waits.json"
    evidence = observed(AGY_FILE_APPROVAL, "agy")
    responses = ["unconfirmed", "unconfirmed", "unconfirmed", "unconfirmed", terminal_status]
    close_calls = []
    monitor = human_wait.Monitor(
        journal,
        lambda *args: pytest.fail("unexpected parent Mail"),
        sticker_send=lambda row, screen, req_id: "shown",
        sticker_close=lambda proj, name, req_id: close_calls.append(req_id) or responses.pop(0),
    )
    wait = human_wait.PARENTLESS_STICKER_WAIT_SECONDS
    for capture in range(0, wait + 10, 10):
        monitor.tick([sample(capture, evidence, name="SoloAgent", parent="", program="antigravity")])
    monitor.tick([sample(wait + 20, "clear", name="SoloAgent", parent="", program="antigravity")])
    for capture in range(wait + 30, wait + 80, 10):
        monitor.tick([sample(capture, "clear", name="SoloAgent", parent="", program="antigravity")])
    assert len(close_calls) == 5
    assert caplog.text.count("Human-wait sticker close for SoloAgent") == 1
    # Once settled, later ticks stop calling sticker_close.
    monitor.tick([], live_generations={})
    assert len(close_calls) == 5


@pytest.mark.parametrize("send_status, stored, expected_calls, expect_kept", [
    ("shown", True, 1, True),
    ("app_offline", True, 1, True),
    ("display_failed", True, 1, True),
    ("helper_unavailable", True, 1, True),
    ("unconfirmed", False, 1, True),
    ("disabled", True, 2, False),
    ("disabled", False, 1, False),
    ("unconfigured", True, 2, False),
    ("mac_required", True, 2, False),
])
def test_parentless_sticker_send_keeps_offline_for_phone_and_closes_disabled(
        tmp_path, monkeypatch, send_status, stored, expected_calls, expect_kept):
    owner_file = tmp_path / "agent_token_SoloAgent"
    owner_file.write_text("fixture-owner")
    owner_file.chmod(0o600)
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(server, "_load_peer_snapshot_config", lambda: {"self_label": "pro"})
    monkeypatch.setattr(server.sys, "platform", "darwin")
    session = dict(created=101, session_id="$1", pane_pid=17, server_pid="23")
    monkeypatch.setattr(server, "tmux_state", lambda: {"SoloAgent": session})
    monkeypatch.setattr(server, "_tmux_observed", lambda argv: "-PARENT_AGENT\n")
    monkeypatch.setattr(server, "_resume_registration", lambda name, programs: {
        "agent_id": 2, "project_key": "/fixture"})

    calls = []

    def fake_mcp(tool, args, **kw):
        calls.append((tool, args, kw))
        assert tool == "send_sticker" and kw.get("require_sender_token") is True
        if args.get("close"):
            return {"ok": True, "data": {"status": "closed", "verified_sender": True}}
        return {"ok": True, "data": {"status": send_status, "stored": stored}}

    monkeypatch.setattr(server, "_mcp_call", fake_mcp)
    screen = human_wait.Screen("approval", ("tab to amend · esc to cancel",))
    journal = tmp_path / "human-waits.json"
    monitor = human_wait.Monitor(
        journal,
        lambda *args: pytest.fail("unexpected parent Mail"),
        sticker_send=server._human_wait_sticker_send,
        sticker_close=server._human_wait_sticker_close,
    )
    wait = human_wait.PARENTLESS_STICKER_WAIT_SECONDS
    for capture in range(0, wait + 20, 10):
        monitor.tick([sample(capture, screen, name="SoloAgent", parent="", program="claude-code")],
                     live_generations={"SoloAgent": "101:$1:17:23"})

    assert len(calls) == expected_calls
    first_args = calls[0][1]
    assert first_args["sender_name"] == "SoloAgent"
    assert "SoloAgent（pro）" in first_args["question"]
    assert "許可確認" in first_args["question"]
    assert "返信では許可になりません" in first_args["detail"]
    assert "tab to amend" not in first_args["question"] and "tab to amend" not in first_args["detail"]

    # When kept (shown/app_offline/display_failed/unconfirmed), clearing auto-closes it.
    # When disabled/unconfigured, it was already dropped so clearing makes no extra MCP call.
    before_clear = len(calls)
    monitor.tick([sample(wait + 30, "clear", name="SoloAgent", parent="", program="claude-code")],
                 live_generations={"SoloAgent": "101:$1:17:23"})
    if expect_kept:
        assert len(calls) == before_clear + 1 and calls[-1][1].get("close") is True
    else:
        assert len(calls) == before_clear


@pytest.mark.parametrize("platform,wsl,label,expected", [
    ("darwin", False, "node-a", "node-a"),
    ("linux", True, "node-b", "node-b"),
    ("darwin", False, "", "Mac"),
    ("linux", True, "", "WSL"),
    ("linux", False, "", "Linux"),
])
def test_local_sticker_machine_label_uses_name_or_os_tag(monkeypatch, platform, wsl, label, expected):
    monkeypatch.setattr(server.sys, "platform", platform)
    monkeypatch.setattr(server, "_is_wsl", lambda: wsl)
    monkeypatch.setattr(server, "_load_peer_snapshot_config", lambda: {"self_label": label})
    assert server._local_sticker_machine_label() == expected


def test_parentless_sticker_send_rejects_child_or_unverified_session(tmp_path, monkeypatch):
    owner_file = tmp_path / "agent_token_SoloAgent"
    owner_file.write_text("fixture-owner")
    owner_file.chmod(0o600)
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    session = dict(created=101, session_id="$1", pane_pid=17, server_pid="23")
    monkeypatch.setattr(server, "tmux_state", lambda: {"SoloAgent": session})
    monkeypatch.setattr(server, "_resume_registration", lambda *args: {"agent_id": 2, "project_key": "/fixture"})
    calls = []
    monkeypatch.setattr(server, "_mcp_call", lambda *args, **kw: calls.append(1) or {})
    screen = human_wait.Screen("approval", ("tab to amend · esc to cancel",))
    row = sample(240, screen, name="SoloAgent", parent="", program="claude-code")

    monkeypatch.setattr(server, "_tmux_observed", lambda argv: "PARENT_AGENT=ParentNewton\n")
    assert server._human_wait_sticker_send(row, screen, "hw-0001") == "parent_unverified"
    assert not calls


def test_agy_lowercase_controls_keep_native_menu_structure():
    from dashboard import question_screen, screen_activity

    for original, _ in _agy_menus_with("auto · Fixture · low"):
        body, marker, tail = original.partition("↑/↓")
        assert marker
        hint, newline, rest = tail.partition("\n")
        current = body + marker + hint.lower() + newline + rest
        expected = observed(original, "agy")
        assert expected.kind in {"question", "approval"}
        assert observed(current, "agy") == expected
        broken = observed(current.replace(marker, "↑↓"), "agy")
        assert getattr(broken, "kind", None) not in {"question", "approval"}
    for hint in (question_screen.AGY_SINGLE, question_screen.AGY_MULTIPLE,
                 "↑/↓ Navigate · enter Select · tab Complete", "↑/↓ Navigate · tab Amend"):
        for control in (hint, hint.lower()):
            assert screen_activity._AGY_MENU_CONTINUATION_RE.fullmatch(control)
            assert not screen_activity._AGY_MENU_CONTINUATION_RE.fullmatch(control.replace("·", "-"))
    assert question_screen.question_candidate(question_screen.AGY_SINGLE.lower())
