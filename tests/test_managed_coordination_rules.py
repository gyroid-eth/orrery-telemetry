"""Managed instructions must fail closed instead of inventing coordination paths."""
from __future__ import annotations

import pathlib
import subprocess

from service_teardown import TEST_LABEL_PREFIX


ROOT = pathlib.Path(__file__).resolve().parent.parent


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_claude_and_codex_blocks_state_the_general_fail_closed_rule():
    for path in ("claude/CLAUDE.md", "codex/AGENTS.md"):
        text = _read(path)
        assert "Canonical Coordination Paths Are Fail-Closed".casefold() in text.casefold()
        assert "report the exact failure and stop" in text
        assert "Do not invent a substitute" in text
        for example in (
            "mailbox directories", "storage.sqlite3", "find", "while true",
            "direct database queries", "tmux",
        ):
            assert example in text, (path, example)


def test_delegation_is_an_example_of_the_general_rule_not_an_exception():
    claude = _read("claude/CLAUDE.md")
    codex = _read("codex/AGENTS.md")
    skill = _read("skills/delegate/SKILL.md")

    assert "Delegation is one instance" in claude
    assert "Delegation is one instance" in codex
    assert "Do not substitute Claude" in claude
    assert "direct-mode launcher" in claude
    assert "For fallback direct mode when MCP tools are unavailable" not in skill
    assert "invoke the launcher's direct mode as a" in skill
    assert "report the exact failure and stop delegation" in skill


def test_children_are_created_and_talked_to_through_orrery_not_built_ins():
    """Without the block in context, Sonnet 5 created the child with the
    built-in Agent tool and played shiritori over SendMessage (3/3), and sent
    to an ORRERY child in tmux with ListAgents + SendMessage (3/3). The skill
    description is usually listed outside the block too (it can be cut when the
    skill listing is over budget), so it carries the rule up front; the block
    repeats it for sessions that load it."""
    claude = _read("claude/CLAUDE.md")
    skill = _read("skills/delegate/SKILL.md")
    description = next(
        line for line in skill.splitlines() if line.startswith("description:")
    )

    for name in ("Agent or Task tool", "agent teams", "send_message", "SendMessage"):
        assert name in description, name
    assert "report that exact failure and stop; do not fall back to a built-in agent" in skill
    assert "follows the connection's actual schema" in skill
    assert "Talk to ORRERY agents over ORRERY Mail only." in claude
    assert "`SendMessage` and `ListAgents`" in claude
    assert "Talking to a child is part of the same rule" in claude


def test_both_blocks_carry_the_operational_rules_learned_in_production():
    """Rules that only lived in one maintainer's vault until 2026-09-03.

    Each line below is a lesson with a real incident behind it (short TTLs
    expiring before the edit, a second edit blocked after the hook released
    the first, improvised polling that ate the push notification, tmux
    keystrokes that never submitted). They must reach first-time installs.
    """
    for path in (ROOT / "claude" / "CLAUDE.md", ROOT / "codex" / "AGENTS.md"):
        text = path.read_text(encoding="utf-8")
        for phrase in (
            "`ttl_seconds` must be at least 600",
            "## Messaging Other Agents",
            "Send pointers, not files",
            "`tmux send-keys`",
            "## Waiting For Replies",
            "agentstack-await-reply --agent-name",
            "## Reading Notifications",
            "Body (complete; no inbox fetch needed)",
            "Call the ORRERY Mail fetch_inbox tool to read the rest",
        ):
            assert phrase in text, (path.name, phrase)
    claude = (ROOT / "claude" / "CLAUDE.md").read_text(encoding="utf-8")
    assert "releases its reservation" in claude
    assert "reserving it again first" in claude
    codex = (ROOT / "codex" / "AGENTS.md").read_text(encoding="utf-8")
    assert "Nothing releases for you" in codex


def test_claude_bash_release_guidance_and_codex_manual_release_stay_separate():
    expected = """- **In Claude Code, use `Edit`/`Write` for reserved files.** Its reservation
  hooks neither check nor release reservations for writes through `Bash`,
  scripts, or other tools. If you write that way, release the reserved files
  yourself immediately after writing: bound proxy `release_reservations`,
  raw/direct `release_file_reservations`.
"""
    for path in ("claude/CLAUDE.md", "codex/AGENTS.md"):
        text = _read(path)
        # Restrict the assertion to the reservation section, not another example.
        start = text.lower().index("## file reservations")
        reservations = text[start:].split("\n## ", 1)[0]
        if path.startswith("claude/"):
            assert reservations.count(expected) == 1, path
        else:
            assert "In Claude Code, use `Edit`/`Write` for reserved files." not in reservations
            normalized = " ".join(reservations.split())
            assert "Nothing releases for you after an edit" in normalized
            assert "renew long edits and release the reservation when done." in normalized


def test_notification_shapes_in_the_blocks_match_the_watcher():
    watcher = (ROOT / "hooks" / "watch_agent_mail_signals.sh").read_text(encoding="utf-8")
    for phrase in (
        "Body (complete; no inbox fetch needed)",
        "Call the ORRERY Mail fetch_inbox tool to read the rest",
        "Please call the ORRERY Mail fetch_inbox tool to read it",
    ):
        assert phrase in watcher, phrase
    for path in ('claude/CLAUDE.md', 'codex/AGENTS.md'):
        section = _read(path).split('## Reading Notifications\n', 1)[1].split('## Showing Files', 1)[0]
        assert 'Body (complete; no inbox fetch needed)' in section
        assert 'Call the ORRERY Mail fetch_inbox tool to read the rest.' in section
        assert 'Please call the ORRERY Mail fetch_inbox tool to read it.' in section
        assert '`FetchInboxMessage` reads the Remote Control `session-inbox`' in section
        assert 'Always use the ORRERY Mail `fetch_inbox` tool' in section

    for path in ('templates/fresh/claude/CLAUDE.md', 'templates/fresh/codex/AGENTS.md'):
        assert '`FetchInboxMessage` reads the Remote Control `session-inbox`' in _read(path)
        assert 'Always use the ORRERY Mail `fetch_inbox` tool' in _read(path)


def test_delegate_skill_reads_bare_model_words_as_models_not_names():
    """2026-09-07: a WSL parent given `/delegate codex terra <task>` registered a
    child literally named "terra" on gpt-5.5, because the skill had no argument
    grammar and its Codex example still said gpt-5.5. The shorthand table and the
    "never a name" rule must ship with the skill."""
    skill = _read("skills/delegate/SKILL.md")
    assert "### How to read the arguments" in skill
    for word in ("`sol`, `terra`, `luna`, `astra`", "newest eligible version of its family", "Explicit formal IDs are never substituted"):
        assert word in skill
    assert "A word such as `terra` is a model, not a name." in skill
    assert "The child's name is never taken from the arguments." in skill
    assert "gpt-5.5" not in skill


def test_codex_coordination_routes_are_ordered_and_do_not_force_raw_recovery():
    codex = _read("codex/AGENTS.md")
    headings = (
        "### 1. Embedded canonical task",
        "### 2. Bound ORRERY proxy",
        "### 3. Raw/direct connection after shell registration",
        "### 4. Recovering an existing identity over raw/direct MCP",
        "### 5. Sessions without an existing identity",
        "### Shared boundaries",
    )
    offsets = [codex.index(heading) for heading in headings]
    assert offsets == sorted(offsets)
    assert "Use only the first matching route below" in codex
    assert "standalone launches can also use embedded-task semantics" in codex
    assert "Always try the token-safe helper first" not in codex
    assert "If you were launched with `agent-start-codex`" not in codex
    assert "Use MCP fallback" not in codex
    assert "do not fall back from a proxy failure to raw registration" in codex
    assert "It proves only the local" in codex
    assert "proxy binding, not ORRERY Mail reachability" in codex
    assert "A generic `register_agent failed` does not by itself prove" in codex
    assert "set `AGENT_NAME` to that exact existing name" in codex


def test_claude_coordination_routes_are_ordered_and_keep_hook_contract():
    claude = _read("claude/CLAUDE.md")
    spawn = _read("hooks/spawn_child.sh")
    headings = (
        "### 1. Embedded canonical task",
        "### 2. Bound ORRERY proxy",
        "### 3. Raw/direct connection after shell registration",
        "### 4. Recovering an existing identity over raw/direct MCP",
        "### 5. Sessions without an existing identity",
        "### Shared boundaries",
        "### Claude Code hook boundary",
    )
    offsets = [claude.index(heading) for heading in headings]
    assert offsets == sorted(offsets)
    assert "Use only the first matching route below" in claude
    assert "standalone launches can also use embedded-task semantics" in claude
    assert "First calls:" not in claude
    assert "If you were launched with `agent-start`" not in claude
    assert "do not fall back from a proxy failure to raw registration" in claude
    assert "It proves only the local" in claude
    assert "proxy binding, not ORRERY Mail reachability" in claude
    assert "A generic `register_agent failed` does not by itself prove" in claude
    assert "set `AGENT_NAME` to that exact existing name" in claude
    assert 'agentstack-reregister "$AGENT_NAME" claude-code' in claude
    assert "proxy use alone does not prove that a flag exists" in claude
    assert "Sessions with a resolved `AGENT_NAME` are separately exempt" in claude
    assert "Follow the child-agent startup procedure in CLAUDE.md" in spawn
    assert "A normal delegated child that was not given a separate" in claude
    assert "must fetch only its own inbox through the selected connection" in claude
    assert "whether embedded or standalone, takes" in claude
    assert "Every successful `Edit`/`Write` releases its reservation" in claude
    assert "reserving it again first" in claude


def test_claude_setup_renders_routes_and_reservations_once_in_an_isolated_home(
    tmp_path: pathlib.Path,
):
    home = tmp_path / "home"
    claude_home = home / ".claude"
    project = tmp_path / "project"
    claude_home.mkdir(parents=True)
    project.mkdir()
    target = claude_home / "CLAUDE.md"
    target.write_text("# Personal project instructions\n", encoding="utf-8")
    env = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(home),
        "CLAUDE_HOME": str(claude_home),
        "AGENTSTACK_HOME": str(tmp_path / "installed-agentstack"),
        "AGENTSTACK_LABEL_PREFIX": TEST_LABEL_PREFIX,
        "AGENTSTACK_TEMPLATE_HOME": str(ROOT),
        "AGENTSTACK_PROJECT_KEY": str(project),
        "AGENTSTACK_CLAUDE_MD_SCOPE": "global",
    }

    for _ in range(2):
        result = subprocess.run(
            ["/bin/bash", str(ROOT / "bin" / "agentstack-claude-setup"), "--assume-yes"],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, result.stderr
        assert "instruction migration: complete" in result.stdout

    generated = target.read_text(encoding="utf-8")
    assert generated.count("<!-- >>> claude-agent-stack") == 1
    assert generated.count("<!-- <<< claude-agent-stack -->") == 1
    assert generated.count("# Personal project instructions") == 1
    assert "### 1. Embedded canonical task" in generated
    assert "### 2. Bound ORRERY proxy" in generated
    assert "Bound proxy: follow its actual schema and use `reserve_files`" in generated
    assert "Renew with `renew_reservations`" in generated
    assert "release with `release_reservations`" in generated
    assert "Raw/direct MCP: acquire with `macro_file_reservation_cycle`" in generated
    assert "Renew with `renew_file_reservations`" in generated
    assert "`release_file_reservations`" in generated
    assert str(project) in generated
    assert str(tmp_path / "installed-agentstack") in generated
    assert "__AGENTSTACK_" not in generated


def test_codex_setup_renders_the_routes_once_in_an_isolated_home(
    tmp_path: pathlib.Path,
):
    home = tmp_path / "home"
    codex_home = home / ".codex"
    codex_home.mkdir(parents=True)
    target = codex_home / "AGENTS.md"
    target.write_text("# Personal instructions\n", encoding="utf-8")
    env = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(home),
        "CODEX_HOME": str(codex_home),
        "AGENTSTACK_HOME": str(tmp_path / "installed-agentstack"),
        "AGENTSTACK_LABEL_PREFIX": TEST_LABEL_PREFIX,
        "AGENTSTACK_TEMPLATE_HOME": str(ROOT),
        "AGENTSTACK_PROJECT_KEY": "/fixture/canonical-project",
    }

    for _ in range(2):
        result = subprocess.run(
            ["/bin/bash", str(ROOT / "bin" / "agentstack-codex-setup"), "--assume-yes"],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, result.stderr
        assert "instruction migration: complete" in result.stdout

    generated = target.read_text(encoding="utf-8")
    assert generated.count("<!-- >>> claude-agent-stack") == 1
    assert generated.count("<!-- <<< claude-agent-stack -->") == 1
    assert generated.count("# Personal instructions") == 1
    assert "### 1. Embedded canonical task" in generated
    assert "### 2. Bound ORRERY proxy" in generated
    assert "Bound proxy: follow its actual schema and use `reserve_files`" in generated
    assert "Renew with `renew_reservations`" in generated
    assert "release with `release_reservations`" in generated
    assert "Raw/direct MCP: acquire with `macro_file_reservation_cycle`" in generated
    assert "Renew with `renew_file_reservations`" in generated
    assert "`release_file_reservations`" in generated
    assert "/fixture/canonical-project" in generated
    assert str(tmp_path / "installed-agentstack") in generated
    assert "__AGENTSTACK_" not in generated


def test_own_reregistration_and_child_preregistration_are_told_apart():
    """2026-09-29 (WSL): a Codex parent on a bound proxy read "Do not run the
    helper" and "if its ORRERY Mail tools are unavailable, stop" and refused to
    delegate because its proxy had no register_agent / ensure_project / contact
    tools. Another parent, reading the same skill, used the preregistration
    helper and succeeded. The helper registers a separate identity; the rules
    against re-registering are about the agent's own identity."""
    skill = _read("skills/delegate/SKILL.md")
    assert "### Who does what" in skill
    assert "not a re-registration of\nyourself" in skill
    assert "is the normal case and is **not** a reason to\nstop" in skill
    assert "does not use your proxy" in skill
    # The model is never asked to call the registration tools itself.
    frontmatter = skill.split("---", 2)[1]
    assert "mcp__orrery-mail__register_agent" not in frontmatter
    assert "mcp__orrery-mail__ensure_project" not in frontmatter
    assert "If the required ORRERY Mail tools or preregistration helper are unavailable" not in skill
    assert "treat the inbox task as canonical" not in skill
    for path in ("codex/AGENTS.md", "claude/CLAUDE.md"):
        text = _read(path)
        assert "Do not run the helper, register again" not in text, path
        assert "Do not run `agentstack-reregister` for yourself" in text, path
        assert "Pre-registering a **child** with `agentstack-preregister-child`" in text, path
        assert "that is not\n  re-registering yourself" in text or "that is not re-registering yourself" in text.replace("\n  ", " "), path
        assert "A bound proxy without them is normal." in text.replace("\n  ", " "), path
    codex = _read("codex/AGENTS.md")
    assert "If its ORRERY Mail tools are unavailable" not in codex


def test_standalone_prompt_says_registration_is_done_but_children_are_allowed():
    spawn = _read("hooks/spawn_child.sh")
    phrase = ("do not re-register yourself (no agentstack-reregister), and do not "
              "fetch the inbox as a startup ritual. Starting child agents of your "
              "own later is allowed.")
    assert spawn.count(phrase) == 2  # Codex and Claude standalone prompts


def test_delegate_skill_says_what_to_do_when_contact_policy_is_unknown():
    skill = _read("skills/delegate/SKILL.md")
    assert "you usually **cannot confirm** either side's policy" in skill
    assert "**Unknown (the usual case), or both open:** proceed with the spawn." in skill
    assert "Do not change your own or the child's `contact_policy` on your own" in skill


def test_delegate_naming_checklist_does_not_expect_a_startup_inbox_read():
    skill = _read("skills/delegate/SKILL.md")
    assert "inbox-read startup" not in skill
    assert "there is no startup fetch to check" in skill


def test_children_report_approval_refusals_without_editing_configuration():
    expected = """## MCP tool approval refusals

If an MCP tool returns a refusal message (for example, Codex's
`approval policy is never`, a Claude tool missing from `--allowed-tools`, or
a denied browser or OS permission), stop the blocked work and report it.
Do not use another tool, a shell command, or another application to carry out
the refused action.
A pending Allow prompt blocks the tool call. If a person presses Allow, the
call continues; if permission is denied and a refusal message returns,
report that message then. Do not attempt to report while the call is waiting.
Do not edit configuration files such as `~/.codex/config.toml` or
`~/.claude/settings.json` to bypass it, and do not grant permission on the
user's behalf.
Send your parent one line through ORRERY Mail `send_message`, following the
selected connection's actual schema:

`MCP tool <tool-name> is blocked: <exact message>.`

Replace `<tool-name>` with the exact blocked tool name and `<exact message>`
with the verbatim refusal message. Report facts only;
the parent chooses the documented recovery. Do not resume yourself or create
a replacement child.
If you have no parent (standalone), tell the user the same line and stop.
If `send_message` is also refused or unavailable, show the line to the user
and stop; do not change settings or invent another messaging path.

"""
    for path in ("codex/AGENTS.md", "claude/CLAUDE.md"):
        assert _read(path).count(expected) == 1, path


def test_delegate_skill_refreshes_the_dashboard_role_with_new_work():
    skill = _read("skills/delegate/SKILL.md")
    assert "rewrite its `role` (and `emoji` when useful) in the same turn" in skill
    assert "Give a child that has finished and is waiting a role that makes the wait visible, such as `waiting`." in skill
    assert '"role":"review-auth"' in skill
