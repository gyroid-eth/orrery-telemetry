# Dashboard

This guide moved to the ORRERY documentation. [Read this guide in ORRERY](https://github.com/gyroid-eth/orrery/blob/master/docs/en/dashboard.md).

<a id="find-an-action"></a><a id="deck"></a><a id="parent-notifications-for-human-input-legacy"></a><a id="provider-stop-notifications-legacy"></a>
<a id="reading-a-card-from-top-to-bottom"></a><a id="separating-header-counters-from-card-states"></a><a id="usage-left-left"></a><a id="do-not-miss-human-intervention"></a>
<a id="opening-the-corresponding-terminal"></a><a id="categories"></a><a id="search"></a><a id="card-actions"></a>
<a id="after-a-child-completes"></a><a id="output--deliverables"></a><a id="codex-app-runtime"></a><a id="network"></a>
<a id="nodes"></a><a id="edges-and-mail"></a><a id="display-controls"></a><a id="select-and-bulk-actions"></a>
<a id="digest-replay"></a><a id="new-agent"></a><a id="identity"></a><a id="engine"></a>
<a id="deepseek--local-with-dsh--hermes"></a><a id="directory"></a><a id="task-and-advanced"></a><a id="spawn-sequence"></a>
<a id="isolated-worktree"></a><a id="embed-mode"></a><a id="theme-axis-bridge"></a><a id="terminal-bridge"></a>
<a id="demo-no-server-required"></a><a id="related-documentation"></a><a id="mail-in-isolated-global-mode"></a><a id="activity-in-the-global-network"></a>
<a id="checking-supported-capabilities"></a><a id="global-mail-view"></a><a id="global-runtime-observation"></a><a id="global-runtime-proof"></a>
<a id="native-models-and-harnesses"></a>

## Full access in New agent

**Full access** lets the agent run commands and edit files without asking each time. The switch starts off for every new launch. Turning it on applies only to the standalone agent you start here. Child agents and switches to another provider do not inherit it. Reopening the same verified conversation can retain it.

Claude may show a warning on first use. Read it and answer it yourself in the conversation. ORRERY never answers automatically. If the full warning or choices are missing, open Terminal.

## Worktrees (desktop)

Desktop **Worktrees** starts directly at the dated branch graph beneath the repository picker (**All repos** / **Hidden**) and search, omitting the roster list that duplicated the sidebar. Details read from origin → task → involved agents, and selecting a live agent opens its conversation directly. A transient list failure retries once before clearing the view.

The `● Your turn` banner is shown on phones and tablets only; desktop Worktrees does not show it.

## Worktree picking in New agent and inline switches

- Choosing a Git repository in **New agent** lets you **Join** an existing worktree or create a **New worktree** under the managed root. If creation is unavailable, the reason is shown inline.
- Managed standalone sessions (running or stopped) on the local computer support combined model and permission switches (desktop: **Access** / **Browser** / **Screen**; mobile: **Access** / **Browser** / **Computer use**) via [`reconfigure_v1`](api.en.md).
- For running Codex CLI conversations that support Fast, **Fast** appears beside the effort control. It can be toggled while Codex is working and applies from the next reply once accepted.
