# Google Antigravity / Gemini provider

<a id="gemini-consumer-terms"></a>
## Antigravity terms and how ORRERY uses it

Antigravity's Additional Terms §6 (revised 2026-12-01) allow calling the
unmodified Antigravity harness from another harness as a tool or subagent,
using the CLI headlessly, and configuring or extending it through the
documented MCP, skills, rules, hooks and plugins surfaces. ORRERY stays inside
that boundary.

- A parent such as Claude or Codex may delegate work to a Gemini child (`spawn_gemini_child.sh`, Dashboard delegation).
- A parent or another agent may pass Mail to a Gemini child.
- Quota is read by calling the unmodified `agy` headlessly (`agy -p /usage`).
- ORRERY does not read Antigravity OAuth tokens or modify or bypass its runtime.

Still prohibited: using Antigravity credentials directly in third-party
software outside the official runtime, modifying or bypassing the runtime,
using the harness as a mere model relay, or sharing one subscription among
several people. A violation can suspend Antigravity access.

Sources: [Antigravity Additional Terms](https://antigravity.google/terms) (§6) ·
[Antigravity FAQ](https://antigravity.google/docs/faq)

<a id="bundled-skills"></a>
## Bundled skills

The installer links `delegate` and `log` from `~/.agentstack/skills` into
Antigravity's standard `~/.gemini/config/skills/<name>` directory. Check their
paths in the CLI with `/skills`. Antigravity reads the `name` and `description`
from `SKILL.md` and makes the skills available as slash commands.

Set `AGENTSTACK_GEMINI_SKILLS_DIR` to place the links in another directory. For
a location outside the standard skill directories, add that directory to an
Antigravity discovery manifest. See [Antigravity customization discovery](https://antigravity.google/docs/customization-discovery?tab=cli).

Personal `skills.json` entries and manifests loaded through `inherits` can
introduce another `delegate` or `log`. Google documents precedence between
scopes. The order between sources in the same personal scope is unspecified.
Open the skill in `/skills` and check its path. If a manifest entry loads an
unintended duplicate, narrow that entry with `include_only` or `exclude`, or
rename one of the skills. Use `/skills reload` and check the path again.

The installer preserves existing same-named files and directories. Uninstall
verifies each recorded link's identity before removing it, including links at
earlier destinations. It leaves links from older manifests that lack identity
information in place.

<a id="mail-mcp-and-instructions"></a>
## Mail MCP and managed instructions

The tier1 installer runs `agentstack-gemini-setup` to configure the `orrery-mail`
entry in `~/.gemini/config/mcp_config.json`, the user hooks, and the managed
block in `~/.gemini/config/AGENTS.md`. No separate `--configure-mcp` is needed.
When both Claude and Gemini are new, one Claude MCP approval covers both; when
only Gemini is new, it asks for Gemini. The pre-consent preview (`--print-entry`)
shows only the managed `orrery-mail` entry and kept server names without
exposing existing server URLs or credentials. A configured Gemini is updated without
another approval, and the instruction block uses the same managed-setup review
as Claude and Codex. An empty
`mcp_config.json`, other servers, and other top-level keys are preserved;
`agentstack-gemini-setup --uninstall` removes only the entry, hooks, and block
owned by this install and leaves another install's configuration intact.

The block is the same common instruction Claude and Codex receive. It is
written in both project and instance scope, and Antigravity reads it for every
session, including children, so the workspace does not carry a second copy.

Explicit CLI defaults in `AGENTSTACK_GEMINI_MODEL` / `AGENTSTACK_GEMINI_EFFORT` are persisted in env.sh by the core installer and retained on reinstall.
The shared effort default can be `low`, `medium`, or `high`. If you already saved `xhigh`, rerun the installer with a supported value or with `AGENTSTACK_GEMINI_EFFORT=` to clear just this setting. An empty value lets the ordinary CLI use its default of `high`. `--reset-settings` clears saved defaults together.
A supported value set on the launch command takes precedence over the saved value. The preregistered adapter still accepts an explicit `xhigh` for a compatible model.
On the CLI, without `AGENTSTACK_GEMINI_MODEL`, `gemini-4-neon-high` is used. The Dashboard offers the list in `AGENTSTACK_GEMINI_MODELS` when it is set, otherwise the list from `agy models` when it can be read, and otherwise `gemini-4-neon-high`, `gemini-4-neon-medium` and `gemini-4-neon-low`. When `agy` fails for a moment, the last list it returned stays in use. A Dashboard launch without a model uses the first model offered. When there is a list, a launch with a model that is not on it is refused, so that Antigravity does not quietly run another model.

## Current-turn input proof

Managed launches and resumes of `agy` 1.5.21, 1.5.22, and 1.5.27 can enable current-turn input with the default prompt editor and submit keys. The launcher reads `queuedMessages` from `~/.gemini/antigravity-cli/settings.json` and passes it as a session setting. When the setting is absent, it uses `queue`. The host uses `Alt+M` in `queue` mode and `Enter` in `send-immediately` mode. It checks the foreground editor and the rendered input field before sending either key. [Antigravity CLI settings and keybindings](https://antigravity.google/docs/settings)

The launcher renews the pane-local `@orrery-agy-steer-state` option while it has a status-line observation less than five seconds old that reports an active turn without queued input or a tool confirmation. The proof is `v1:<editor-pid>:<queue|send-immediately>:defaults:0:<expiry-unix-ms>` and expires by the observation deadline. During a quiet turn, current-turn input becomes unavailable when that deadline passes and can resume with the next eligible observation. A `keybindings.json` file, Vim editing mode, or an unreadable or ambiguous configuration disables proof publication. Equivalent settings rewrites preserve eligibility. A change to the effective delivery mode or prompt editor withdraws the proof on the next check and requires a new managed launch or resume. The launcher clears the option at exit. [Antigravity CLI status-line payload](https://antigravity.google/docs/cli/statusline)

The host requires tmux 3.8 or later to verify that the option belongs to the pane before sending input. [tmux 3.8 changes](https://github.com/tmux/tmux/blob/3.8/CHANGES)

<a id="dashboard-new-agent"></a>
## Dashboard standalone permissions

Dashboard standalone launches inherit the mode and terminal sandbox settings
from `~/.gemini/antigravity-cli/settings.json` by default. Antigravity uses its
own default when `enableTerminalSandbox` is unset. ORRERY adds approvals only for
managed Mail, screen, and browser tools. The user's `allow`, `deny`, and `ask`
rules are preserved.

Run `scripts/install.sh --gemini-standalone-sandbox MODE` to configure the
terminal sandbox for standalone Dashboard launches and resumes.

- `on` enables the terminal sandbox in `auto` mode.
- `off` disables the terminal sandbox in `accept-edits` mode and adds the `command(*)` allow rule. `AGENTSTACK_CHILD_SANDBOX=on` takes precedence over this setting.
- `inherit` clears the override and uses Antigravity's own settings. This is the default for a new installation.

The installer checks the option first, then `AGENTSTACK_GEMINI_STANDALONE_SANDBOX`
in the installer process, then the existing `env.sh`, and finally the default.
Use `AGENTSTACK_GEMINI_STANDALONE_SANDBOX=` to clear this setting or
`--reset-settings` to reset saved defaults together. The installer saves the
setting in `env.sh` and the Dashboard service environment. It persists through
reinstalls, updates, and `agentctl.sh restart`.
Both launch and resume use the Dashboard process environment first and fall
back to the literal `export` settings in `env.sh` when the variables are empty or unset.

Top-level shell launches through `agent-start-gemini` also default to `inherit`.
Even on a plain launch, `agent-start-gemini` passes `--settings` carrying your
`permissions` and `enableTerminalSandbox` plus the managed Mail allow rules and
`statusLine` (the rest of `~/.gemini/antigravity-cli/settings.json` is not
passed, and `--mode` is omitted so user mode settings are inherited). It adds `--sandbox` alone (without `--mode`) when
`AGENTSTACK_GEMINI_STANDALONE_SANDBOX=on`, and adds `--mode accept-edits` plus
`command(*)` in `permissions.allow` only when
`AGENTSTACK_GEMINI_STANDALONE_SANDBOX=off`. It never passes
`--dangerously-skip-permissions`. Unlike Dashboard standalone launches,
top-level `agent-start-gemini` does not read `AGENTSTACK_CHILD_SANDBOX`.

This guide moved to the ORRERY documentation. [Read this guide in ORRERY](https://github.com/gyroid-eth/orrery/blob/master/docs/en/antigravity.md).

<a id="prerequisites"></a><a id="set-up-gemini-in-orrery"></a><a id="show-account-quota-in-usage-left"></a><a id="top-level-launcher"></a>
<a id="reader"></a><a id="delegated-child"></a><a id="dashboard-controls"></a>
<a id="headless-permission-caveat"></a><a id="credential-boundary"></a><a id="design-boundary"></a><a id="measured-macos-e2e"></a>
