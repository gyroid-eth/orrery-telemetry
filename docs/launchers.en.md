# Launchers and identity

This guide moved to the ORRERY documentation. [Read this guide in ORRERY](https://github.com/gyroid-eth/orrery/blob/master/docs/en/launchers.md).

<a id="launch-commands"></a><a id="launch-workspace-and-reservation-protection"></a><a id="codex-and-the-nodejs-path"></a><a id="tmux-session"></a>
<a id="scientist-names"></a><a id="name-availability-and-fail-closed-behavior"></a><a id="identity-registration"></a><a id="registration-token"></a>
<a id="additional-harnesses-through-standard-spawn-opt-in"></a><a id="migrating-claude-children-created-by-older-releases-140"></a><a id="resuming-a-claude-conversation-when-mail-cannot-be-restored"></a><a id="reregistration"></a>
<a id="persistent-parentless-agents"></a><a id="claudecode-guard"></a><a id="dashboard-claude-resume"></a><a id="computer-use-for-children"></a>
<a id="codex-specific-startup"></a><a id="mail-watcher-and-repl-injection"></a><a id="skills-2-and-file-reservations"></a><a id="delegate"></a>
<a id="log"></a><a id="hooks-and-reservation-enforcement"></a><a id="related-documentation"></a>
<a id="ego-lite-for-children-on-wsl2"></a><a id="codex-reservation-hooks"></a><a id="agent-start-gemini-launch-flags"></a>

### Managed Claude Code resume on WSL2

Managed resume keeps the saved ego lite profile. Resume stops if Windows interop or the profile cannot be verified, or if a parented child has its sandbox enabled. Choose Browser Off to resume without browser access. Conversation-only resume cannot use ego lite.
