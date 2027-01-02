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

Desktop **Worktrees** shows who is working on what and how far each task has come. A worktree is another working folder created from the same Git repository on its own branch, so multiple agents can work at the same time without overwriting each other's files. Use **All repos** / **Hidden** in the header to choose which repositories appear. Select a row to read where it started → what the task is → who took part; select a live agent's face or name to open its conversation.

- Active work is grouped by state (**Needs you**: waiting for you, **Working**: in progress, **Idle**: waiting, **Uncommitted**: uncommitted changes, **First changes**: changes before the first commit). Outside search, unassigned items and overflow rows fold into one per-day **`<N> more branches`** button (expanding to **Show fewer branches**). Assigned worktrees stay visible, and rows with uncommitted changes leave the time column blank.
- The right edge shows where each commit stands with an icon and label:
  - **Local**: uncommitted changes, a repository with no remote, or a commit not yet pushed to a remote.
  - **Pushed**: a commit pushed to a non-default branch or unmerged PR on the remote (such as GitHub) and not yet in the default branch.
  - **Default branch name** (**Main** for `main`, **Master** for `master`): a commit already in the remote default branch or a merged PR.
  - **Unknown**: a commit whose remote state cannot be fetched or lies outside the history walk limit.
- Active rows add **Needs you** / **Working**, and committed rows with a PR add `#<N>` (or `#<N> open` while open).
- Manual titles take precedence, followed by the task goal and other details (falling back to **Untitled work**). `exp/` branch prefixes are omitted from row labels, and duplicate commit subjects in the same repository show an 8-character short SHA. Live agents keep their current portrait on past rows; open **Git details** on any row to inspect branch, merge, and commit details.

The `● Your turn` banner is shown on phones and tablets only.

### Worktrees title translation (off by default)

- **Off by default.** On phone or tablet, open **⋯** → **Settings** → **Worktrees**, turn on **Translate titles**, pick a model (`Claude`, `Codex`, `DeepSeek`, `OpenCode Go`, `Local`), and tap **Use model**. The choice is shared with desktop viewers on the same dashboard. `Local` lists keyless running models and running `strata` servers with OS keychain/secret-service credentials. No choices appear only when running directly on native Windows (WSL works normally).
- **Translation uses quota from the selected service.** Even opening on a view-only phone runs once when untranslated titles are visible.
- Runs only when the browser language starts with `ja` or `en`. Cached translations appear first, then up to 40 untranslated visible titles are sent per batch. Settings shows where titles go (`Stays on this PC`, `Sends titles to another model server`, or `Sends titles to <provider>`).
- Manual titles, internal names, file/path patterns, titles over 240 characters, and raw remote titles are skipped. When `OpenCode Go` or `DeepSeek` restricts workspaces, only allowed rows are translated; if none are allowed, it pauses with `This connection is unavailable for these workspaces.`
- Errors pause automatic requests for 10 minutes on credential/permission failures or 1 minute otherwise; saving the model again clears the pause.

## Worktree picking in New agent and inline switches

- Choosing a Git repository in **New agent** lets you **Join** an existing worktree or create a **New worktree** under the managed root. If creation is unavailable, the reason is shown inline.
- Managed standalone sessions (running or stopped) on the local computer support combined model and permission switches (desktop: **Access** / **Browser** / **Screen**; mobile: **Access** / **Browser** / **Computer use**) via [`reconfigure_v1`](api.en.md).
- For running Codex CLI conversations that support Fast, **Fast** appears beside the effort control. It can be toggled while Codex is working and applies from the next reply once accepted.
