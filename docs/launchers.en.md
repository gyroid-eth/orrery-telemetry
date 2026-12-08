# Launchers and identity

This guide moved to the ORRERY documentation. [Read this guide in ORRERY](https://github.com/gyroid-eth/orrery/blob/master/docs/en/launchers.md).

<a id="launch-commands"></a><a id="launch-workspace-and-reservation-protection"></a><a id="codex-and-the-nodejs-path"></a><a id="tmux-session"></a>
<a id="scientist-names"></a><a id="name-availability-and-fail-closed-behavior"></a><a id="identity-registration"></a><a id="registration-token"></a>
<a id="additional-harnesses-through-standard-spawn-opt-in"></a><a id="migrating-claude-children-created-by-older-releases-140"></a><a id="resuming-a-claude-conversation-when-mail-cannot-be-restored"></a><a id="reregistration"></a>
<a id="persistent-parentless-agents"></a><a id="claudecode-guard"></a><a id="dashboard-claude-resume"></a><a id="computer-use-for-children"></a>
<a id="codex-specific-startup"></a><a id="mail-watcher-and-repl-injection"></a><a id="skills-2-and-file-reservations"></a><a id="delegate"></a>
<a id="log"></a><a id="hooks-and-reservation-enforcement"></a><a id="related-documentation"></a>

## ego lite for children on WSL2

Install and open ego lite on Windows with WSL interop enabled. Register the public or login profile in Dashboard Settings (`dashboard/index.html`). Select **ego lite** and the sign-in choice in **New agent** or **Mobile**. For `POST /api/spawn`, set `tools.browser_mode` to `"ego"` and provide `tools.browser_profile` or `tools.browser_auth`. The launcher checks the selected profile against the running app before starting the child.

In Desktop **New agent**, select a parent to enable eligible Hermes launches, or select **Full access** under dsh approvals to enable eligible dsh launches. Mobile launches standalone with the default approval mode, so the Hermes and dsh ego lite choices on WSL2 are available from Desktop **New agent** or the API.

WSL2 supports the following managed launches in legacy mode. Unmanaged, fresh, and global paths reject the Windows shim. macOS uses the native ego lite CLI.

| Harness | Required launch policy | Managed resume |
| --- | --- | --- |
| Claude Code | Standalone, or a parented child with `AGENTSTACK_CHILD_SANDBOX=off` | Start a new child to use ego lite |
| Codex | `danger-full-access`. The `read-only` and `workspace-write` sandboxes block Windows interop | Reuses the saved profile with the same policy check |
| dsh | Explicit `dsh_approval_mode: "danger-full-access"` | Reuses the saved profile with the same policy check |
| Hermes | Parented with `AGENTSTACK_CHILD_SANDBOX=off` to select the managed local terminal backend | Reuses the saved profile with the same policy check |
| Antigravity | Managed interactive launch with the effective terminal sandbox off. Standalone requires explicit `AGENTSTACK_GEMINI_STANDALONE_SANDBOX=off` and no enabled child sandbox | Reuses the saved profile with the same policy check |

The selected child runs `ego-browser` from a private launch directory. When a script saves a file or screenshot, convert the Linux path with `wslpath -w` before passing it to ego lite. You can also omit `path` and convert the returned Windows path with `wslpath -u`. A raw `/tmp/...` or `/mnt/c/...` path can resolve to `C:\tmp\...` or `C:\mnt\c\...`. On Windows, CLI version and `nodejs` output can appear on stderr.

## Codex reservation hooks

Managed Codex CLI launches use the optional ORRERY plugin to check reservations before native `apply_patch` and supported shell writes. After updating the core and refreshing the plugin, have a human review and approve the updated definitions in Codex `/hooks`, then start a new Codex process. See [supported shell operations and reservation behavior](hooks.en.md#managed-codex-cli-shell-writes).

## `agent-start-gemini` launch flags

Even on a plain launch, `agent-start-gemini` passes `--settings` containing the managed Mail tool allowlist and `statusLine` (without forwarding `~/.gemini/antigravity-cli/settings.json` wholesale). Under the default `inherit` policy, it omits `--mode` so the user's mode and terminal sandbox settings apply. It passes `--mode` only when `AGENTSTACK_GEMINI_STANDALONE_SANDBOX=off` is selected (`--mode accept-edits` plus `command(*)` in `permissions.allow`), and passes `--sandbox` alone (without `--mode`) when `on` is selected. It never uses `--dangerously-skip-permissions`, and top-level `agent-start-gemini` ignores `AGENTSTACK_CHILD_SANDBOX`. See also [Antigravity standalone permissions](antigravity.en.md#dashboard-new-agent).
