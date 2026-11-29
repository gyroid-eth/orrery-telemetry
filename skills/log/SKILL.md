---
name: log
description: Create a structured session log, preferably in an Obsidian vault with daily-note and graph integration, or fall back to a local logs directory when Obsidian is unavailable.
argument-hint: <theme> [project]
allowed-tools: Bash, Read, Write, Edit, Glob, Grep
user-invocable: true
maturity: draft
tags:
  - maturity/draft
---

# Session Log

Use this skill when the user asks to create a session log, summarize the current work, preserve decisions, or record what changed.

Always get the current timestamp from the shell. Do not rely on the model's internal clock.

```bash
date '+%Y-%m-%dT%H%M'
date '+%Y-%m-%d'
```

## Global context

In global mode the log destination is an explicit vault/work folder, not a Mail project key. Ask for a destination when it is absent; do not infer it from agent identity or use a Mail scope. Logging itself does not register an agent or fetch an inbox. Existing legacy destination selection below remains available outside global mode.

When the installed local Mail connection is in instance scope, use the vault or
working folder selected for the task to choose the log destination. Use the
physical absolute path for any necessary reservation. The legacy destination
rules below apply to project mode.

## Destination Strategy

Use a two-layer destination strategy.

### 1. Obsidian Mode, Recommended

Use Obsidian mode when both conditions are true:

- `AGENTSTACK_OBSIDIAN_APP` is set and points to an Obsidian-capable launcher or CLI.
- `AGENTSTACK_PROJECT_KEY` points to an Obsidian vault or a project directory managed inside a vault.

In this mode, create the log inside the vault so it benefits from backlinks, tags, graph view, search, and daily-note navigation.

Generic placement:

- If the current project has a `logs/` directory, write there.
- Otherwise create or use a project-level `logs/` directory under the vault or current project.
- Use a generic daily-note location configured by the project if one exists. If the project does not define one, skip the daily-note link rather than inventing a private directory convention.

Use frontmatter suitable for Obsidian:

```yaml
---
tags: [claude]
agent: <agent-name-if-known>
maturity: draft
---
```

If a daily note exists, add a link under its log section. Re-read the daily note immediately before editing because another agent may have updated it.

Daily-note entry format:

```markdown
- HH:mm [[LOG_YYYY-MM-DDTHHmm Theme]]
```

Keep entries sorted by time when there are existing entries.

### 2. Fallback Mode

Use fallback mode when Obsidian is not configured or the current work is outside a vault.

Check each Obsidian-mode condition before choosing fallback, and name only the one that is not met. For example, say that `AGENTSTACK_OBSIDIAN_APP` is unset while `AGENTSTACK_PROJECT_KEY` is set. Do not call a variable unset without checking it.

Destination:

```text
<git-root-or-current-working-directory>/logs/LOG_<timestamp> <theme>.md
```

Fallback mode is intentionally minimal:

- Create `logs/` if needed.
- Write the log file.
- Do not edit daily notes.
- Use normal Markdown links or relative paths.

## Argument Handling

The first argument is the theme and is required. Use a concise filesystem-safe theme.

The second argument is optional. If present, treat it as a project hint and use it to find the most relevant `logs/` directory.

If the destination is ambiguous and a reasonable project `logs/` directory cannot be inferred, ask the user one concise question before writing.

## Related Context Search

Before writing, search for related prior logs and notes:

```bash
rg -n "<keyword>" logs
rg --files | rg '(^|/)LOG_[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{4} .+\.md$'
```

Link prior logs that explain why the current work exists, important earlier decisions, or known failure modes.

When in Obsidian mode, prefer wiki links for notes inside the vault:

```markdown
[[LOG_YYYY-MM-DDTHHmm Previous Theme]]
[[Related Note]]
```

When in fallback mode, use relative Markdown links:

```markdown
[Previous log](logs/LOG_YYYY-MM-DDTHHmm Previous Theme.md)
```

## File Name

Use this format:

```text
LOG_<YYYY-MM-DDTHHmm> <Theme>.md
```

Examples:

```text
LOG_2026-01-15T0930 API Migration.md
LOG_2026-01-15T1412 Test Repair.md
```

## Log Template

```markdown
---
tags: [claude]
agent: <agent-name-if-known>
maturity: draft
---

## Goal

What this session attempted to accomplish.

## Decisions

The important options considered, tradeoffs, and final choices.

## Work Performed

Changed files, created artifacts, commands run, and implementation notes.

## Verification

Tests, checks, screenshots, review steps, or reasons verification was not run.

## Related Notes

- [[Related prior log or note]] - why it matters

## Next Actions

- [ ] Remaining task, if any
```

Omit empty sections only when they do not apply.

## Attachments

If the session includes screenshots, generated images, reports, or other artifacts that matter for later review:

- In Obsidian mode, place attachments in a project-appropriate attachment directory if one exists, then use Obsidian links.
- In fallback mode, place attachments under `logs/assets/` or link to their relative path.
- Do not move user files when a link is enough.

## Editing Existing Logs

When updating an existing log:

- Read the whole note first.
- Integrate new facts into the right section instead of appending scattered fragments.
- Avoid duplicate statements.
- Preserve links and frontmatter unless they are wrong.

## Quality Rules

- Record facts, decisions, and verification, not a transcript.
- Use exact file names and command names where useful.
- State uncertainty and skipped verification explicitly.
- Do not put random child-agent names in prose unless the identity itself matters; prefer roles such as "review child" or "test child".
- Keep the log useful to someone returning weeks later.

## Finish: Show The Log

After writing the log, call ORRERY Mail's `show_files` with the log's path, whichever way the log was written (a file tool, a shell command or the Obsidian CLI). The cockpit's History then shows it as a chip that opens the log drawn as Markdown. The call sends nothing and does not read the log into your context. Skip it when `show_files` is not among your tools.

After telling the user where the log is, add one line about the chip only when all of these hold; otherwise say nothing about it:

1. `AGENT_NAME` is set (an ORRERY-launched session; other sessions never appear in History).
2. The log is inside the session's working folder (under `git rev-parse --show-toplevel`, or `pwd` outside git). A vault outside it is not previewable, so stay silent.
3. The marker `${AGENTSTACK_RUNTIME_DIR:-$HOME/.agentstack/runtime}/hints/log-history-preview` does not exist. After adding the line, create it (`mkdir -p` its directory, then `touch`), so the line appears once per machine.

Write the line in the language the user has been writing in this session, not the locale. For example:

- `cockpit の History で、このログの file chip を押すと Markdown として読めます（この案内は初回だけです）。`
- `In the cockpit's History, select this log's file chip to read it as Markdown (shown once).`
