# Delegation and child agents

This guide moved to the ORRERY documentation. [Read this guide in ORRERY](https://github.com/gyroid-eth/orrery/blob/master/docs/en/delegation.md).

Delegating to a Gemini child is supported by calling the unmodified Antigravity CLI. See the [Antigravity notice](antigravity.en.md#gemini-consumer-terms) for the terms boundary.

<a id="in-one-sentence"></a><a id="differences"></a><a id="how-to-tell-them-apart"></a><a id="why-they-are-silently-substituted"></a>
<a id="codex-children-and-mcp-approvals"></a><a id="codex-children-in-a-worktree-and-hook-trust"></a><a id="minimizing-mcp-for-a-codex-child"></a><a id="when-another-mcp-is-needed-partway-through-a-task"></a>
<a id="claude-children-and-browser-control-claude-in-chrome"></a><a id="how-a-claude-child-receives-its-task"></a><a id="choosing-the-tools-a-child-gets---base----tools"></a><a id="the-default-browser-for-dsh-and-hermes"></a>
<a id="when-an-mcp-tool-is-refused-by-the-approval-policy"></a><a id="the-classification-table-read-only-and-operate"></a><a id="the-chrome-devtools-classes-codex---tools-browser"></a><a id="installer-defaults"></a>
<a id="approval"></a><a id="which-servers-can-be-copied-claude"></a><a id="when-the-launch-stops-fail-closed"></a><a id="screen-on-wsl-and-the-windows-session"></a>
<a id="resume-a-stopped-child-with-different-tools"></a><a id="records-and-resume"></a><a id="what-is-promised"></a><a id="browser-and-computer-use-what-is-reachable-and-what-a-person-does"></a>
<a id="what-a-person-does-setup-and-permission-for-connections-and-operations"></a><a id="choosing-between-them"></a><a id="when-notifications-interrupt-the-conversation"></a><a id="related-documentation"></a>

## Permission matrix across the five harnesses

| Selection | Claude top-level | Codex top-level | dsh | Hermes | Gemini parentless (top-level / New agent) |
| --- | --- | --- | --- | --- | --- |
| Default (nothing selected) | `claude` (no extra flags; uses `~/.claude` settings) | `--sandbox workspace-write --ask-for-approval on-request` | `workspace-write` (default) | Follows `AGENTSTACK_CHILD_SANDBOX` (default off = local terminal); UI shows **Use setting** | `agy --settings` (your `permissions` and `enableTerminalSandbox` plus the managed Mail and related allow rules and `statusLine`; no `--mode`, inherits mode from `settings.json`, the rest of `settings.json` is not passed) |
| Workspace / with approval | child: `--settings {"sandbox":{"enabled":true}}`; top-level follows user settings | Same as default | `workspace-write` | `hermes_permission=workspace-write` → `child_sandbox=true` (Hermes workspace terminal backend); preserved on resume | top-level: `--sandbox` only (`AGENTSTACK_GEMINI_STANDALONE_SANDBOX=on`, no `--mode`); Dashboard standalone: `auto` mode with `--sandbox` |
| Sandbox off (existing choice) | child: sandbox disabled; top-level follows user settings | `--sandbox danger-full-access --ask-for-approval never` (child off) | `danger-full-access` | `hermes_permission=danger-full-access` → `child_sandbox=false`, `terminal.backend=local`, `TERMINAL_ENV=local` | `--mode accept-edits` + `command(*)` in `permissions.allow` (`AGENTSTACK_GEMINI_STANDALONE_SANDBOX=off`); `--dangerously-skip-permissions` is never used |
| Browser off / temporary / personal | `--chrome` / `--no-chrome` / selected MCP | `chrome-devtools` MCP | `tools` selection | `tools` selection | `browser_mode` + `mcp(chrome-devtools/...)` approvals |
| Computer use off / view / control | `orrery-screen` (cua-driver on macOS) | `orrery-screen` | `orrery-screen` | `orrery-screen` | `orrery-screen` |

- For a standalone Gemini launch from Dashboard New Agent, `AGENTSTACK_CHILD_SANDBOX=on` takes precedence over `AGENTSTACK_GEMINI_STANDALONE_SANDBOX=off`. Top-level shell launches via `agent-start-gemini` do not read `AGENTSTACK_CHILD_SANDBOX`.
- The Gemini column describes parentless launches. A Gemini child starts with `--mode accept-edits` and `command(*)` when `AGENTSTACK_CHILD_SANDBOX` is off (the default), and with `--mode auto --sandbox` when it is on.
- Antigravity (`agy`) lists every tool even when the tool set is narrowed: ORRERY can only add allow rules, not hide tools. The five tools that are not auto-approved stay visible, and calling them follows agy's own permission check. Claude hides tools with `--disallowed-tools` and Codex with `enabled_tools`.
- In **fresh** mode, `hermes_permission` is rejected with `FRESH_SPAWN_FIELDS_INVALID` and the UI hides the selector.

## `PATH` for Hermes and dsh children

Managed dsh and Hermes launches and resumes prepend `<install>/bin` (for example `~/.agentstack/bin`) to the child's `PATH`, so installed commands such as `agentstack-protected-roots` and `agentstack-await-reply` are directly reachable.
