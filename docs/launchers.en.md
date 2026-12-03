# Launchers and identity

This guide moved to the ORRERY documentation. [Read this guide in ORRERY](https://github.com/gyroid-eth/orrery/blob/master/docs/en/launchers.md).

<a id="launch-commands"></a><a id="launch-workspace-and-reservation-protection"></a><a id="codex-and-the-nodejs-path"></a><a id="tmux-session"></a>
<a id="scientist-names"></a><a id="name-availability-and-fail-closed-behavior"></a><a id="identity-registration"></a><a id="registration-token"></a>
<a id="additional-harnesses-through-standard-spawn-opt-in"></a><a id="migrating-claude-children-created-by-older-releases-140"></a><a id="resuming-a-claude-conversation-when-mail-cannot-be-restored"></a><a id="reregistration"></a>
<a id="persistent-parentless-agents"></a><a id="claudecode-guard"></a><a id="dashboard-claude-resume"></a><a id="computer-use-for-children"></a>
<a id="codex-specific-startup"></a><a id="mail-watcher-and-repl-injection"></a><a id="skills-2-and-file-reservations"></a><a id="delegate"></a>
<a id="log"></a><a id="hooks-and-reservation-enforcement"></a><a id="related-documentation"></a>

## Codex reservation hooks

Managed Codex CLI launches use the optional ORRERY plugin to check reservations before native `apply_patch` and supported shell writes. After updating the core and refreshing the plugin, have a human review and approve the updated definitions in Codex `/hooks`, then start a new Codex process. See [supported shell operations and reservation behavior](hooks.en.md#managed-codex-cli-shell-writes).
