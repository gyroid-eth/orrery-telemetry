# Troubleshooting

This guide moved to the ORRERY documentation. [Read this guide in ORRERY](https://github.com/gyroid-eth/orrery/blob/master/docs/en/telemetry-troubleshooting.md).

<a id="reporting-a-bug"></a><a id="mcp-tool-call-requires-approval-but-approval-policy-is-never"></a><a id="windows-mail-archives-exceed-max_path"></a><a id="not-configured"></a>
<a id="output-is-empty-or-not-linked"></a><a id="launchd-does-not-start"></a><a id="no-service-on-linux--wsl"></a><a id="on-wsl2-closing-the-ubuntu-windows"></a>
<a id="eperm-on-macos"></a><a id="notification-text-enters-codex-but-is-not-submitted"></a><a id="mail-watcher-is-yellow--red"></a><a id="dashboard-spawn-disappears-immediately"></a>
<a id="a-claude-child-stops-during-startup-readiness"></a><a id="whether-a-codex-childs-first-task-started-is-unknown"></a><a id="spawn-name-is-rejected"></a><a id="registered-under-a-different-name-than-requested"></a>
<a id="consequences-of-registration-under-another-name"></a><a id="registration--inbox-authentication-fails"></a><a id="persistent-claude-channels-stops-during-config-inspection"></a><a id="hook-blocks-with-agent-not-registered"></a>
<a id="first-editwritebash-is-blocked-client-bypassed-launcher--service-stopped"></a><a id="when-the-service-does-not-respond"></a><a id="when-the-service-responds"></a><a id="a-removed-hook-returns-after-rerunning-the-installer"></a>
<a id="hook-blocks-with-file-reservation-required"></a><a id="spawned-child-cannot-read-its-own-inbox"></a><a id="codex-app-bridge--cold-wake-does-not-work"></a><a id="agent-appears-twice-on-the-dashboard"></a>
<a id="history-cannot-be-found"></a><a id="resume-is-refused-after-a-reboot-or-a-forced-shutdown"></a><a id="terminal-does-not-open"></a><a id="tmux-scrollback-does-not-work"></a>
<a id="uninstall-stops"></a><a id="related-documentation"></a><a id="screen-operation-stays-off-in-wsl"></a>

## Screen operation stays Off in WSL

When screen operation on cockpit's launch screen (New Agent), View / Control, stays Off, it is one of two things. The launch screen shows the reason when the dashboard cannot choose a socket in the user's desktop session.

**Causes**

- **You entered WSL through a Windows service or SSH.** Windows processes started from WSL then run in Session 0 (no screen), so screen operation and Windows-side browsers are unavailable.
- **The Windows Cua Driver daemon is stuck.** `cua-driver.exe status` can report "daemon is running" while screen calls still do not return.

**What to do**

1. Open one WSL terminal from the Windows desktop (a service or SSH connection alone cannot use the screen).
2. In that terminal, check `cua-driver.exe status`.
3. If the daemon is stuck, run `cua-driver stop` from the desktop terminal, then start the daemon again (`cua-driver autostart kick`).
