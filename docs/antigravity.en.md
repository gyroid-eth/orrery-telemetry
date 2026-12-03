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

Explicit CLI defaults in `AGENTSTACK_GEMINI_MODEL` / `AGENTSTACK_GEMINI_EFFORT` are persisted in env.sh by the core installer and retained on reinstall.
The shared effort default can be `low`, `medium`, or `high`. If you already saved `xhigh`, rerun the installer with a supported value or with `AGENTSTACK_GEMINI_EFFORT=` to clear just this setting. An empty value lets the ordinary CLI use its default of `high`. `--reset-settings` clears saved defaults together.
A supported value set on the launch command takes precedence over the saved value. The preregistered adapter still accepts an explicit `xhigh` for a compatible model.

## Current-turn input proof

The managed launcher clears the pane-local `@orrery-agy-steer-state` option on entry and exit. The status hook also clears it when it cannot verify the delivery state. The host accepts `v1:<editor-pid>:<queue|send-immediately>:defaults:0:<expiry-unix-ms>` only for a live editor with no queued messages and an expiry at most five seconds ahead.

The documented [status-line payload](https://antigravity.google/docs/cli/statusline) reports activity and the presence of queued messages. It does not report the effective delivery mode or submit keybindings. A managed launch does not issue this proof from settings files. Antigravity current-turn input remains unavailable until a live source can attest both facts.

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

This guide moved to the ORRERY documentation. [Read this guide in ORRERY](https://github.com/gyroid-eth/orrery/blob/master/docs/en/antigravity.md).

<a id="prerequisites"></a><a id="set-up-gemini-in-orrery"></a><a id="show-account-quota-in-usage-left"></a><a id="top-level-launcher"></a>
<a id="reader"></a><a id="delegated-child"></a><a id="dashboard-controls"></a>
<a id="headless-permission-caveat"></a><a id="credential-boundary"></a><a id="design-boundary"></a><a id="measured-macos-e2e"></a>
