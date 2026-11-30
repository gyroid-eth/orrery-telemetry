# Google Antigravity / Gemini provider

<a id="gemini-consumer-terms"></a>
## Consumer plans: Gemini in another agent

On a consumer plan (signing in to `agy` with a Google Account, such as Google AI Pro or Ultra),
Google's Additional Terms §6 and FAQ prohibit accessing Antigravity through third-party software,
tools, or services. In ORRERY, these uses fall under that rule:

- Delegating work from a parent agent such as Claude or Codex to a Gemini child (`spawn_gemini_child.sh`, Dashboard delegation).
- Injecting Mail from a parent or another agent into a Gemini child's input.
- Calling `agy -p` from a third-party application, including read-only quota (`/usage`, `/credits`).

These uses are not supported on consumer plans. To keep delegating, use a `GEMINI_API_KEY`
(Google AI Studio) or Gemini Enterprise authentication instead of the consumer sign-in.
Google has announced a change for 2026-12-02. Check the current FAQ and Terms before changing
your setup.

Sources: [Antigravity FAQ](https://antigravity.google/docs/faq) ·
[Antigravity Additional Terms](https://antigravity.google/terms) ·
[read-only `/usage` answer (2026-11-23)](https://discuss.ai.google.dev/t/tos-clarification-read-only-agy-p-usage-credits-from-acp-clients-or-native-quota-surface/203283) ·
[delegation from another agent answer (2026-11-23)](https://discuss.ai.google.dev/t/clarifying-headless-agy-cli-usage-with-gemini-subs-not-api/203835)

<a id="bundled-skills"></a>
## Bundled skills

The installer symlinks the bundled `delegate` and `log` skills from
`~/.agentstack/skills` into `~/.gemini/config/skills/<name>`. Set
`AGENTSTACK_GEMINI_SKILLS_DIR` to use a different destination. An existing skill
with the same name is left untouched. Uninstall removes links that point at
`~/.agentstack/skills/<name>` and keeps a same-named skill, directory, or file
that does not. Antigravity reads `name` and `description` from `SKILL.md`
and also lists the skill as a slash command.

This guide moved to the ORRERY documentation. [Read this guide in ORRERY](https://github.com/gyroid-eth/orrery/blob/master/docs/en/antigravity.md).

<a id="prerequisites"></a><a id="set-up-gemini-in-orrery"></a><a id="show-account-quota-in-usage-left"></a><a id="top-level-launcher"></a>
<a id="reader"></a><a id="delegated-child"></a><a id="dashboard-new-agent"></a><a id="dashboard-controls"></a>
<a id="headless-permission-caveat"></a><a id="credential-boundary"></a><a id="design-boundary"></a><a id="measured-macos-e2e"></a>
