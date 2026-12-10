# Delegation and child agents

This guide moved to the ORRERY documentation. [Read this guide in ORRERY](https://github.com/gyroid-eth/orrery/blob/master/docs/en/delegation.md).

The Telemetry `delegate` skill uses [`POST /api/spawn`](api.en.md#post-apispawn) for every harness. Before launch, the parent checks availability in `GET /api/spawn-names` and records a reason for its Browser (`off`, `temporary`, `personal`, `ego`) and Computer use (`off`, `view`, `control`) choices. Choosing ego lite requires a sign-in mode or profile from the catalog. If a required tool is unavailable, select Off and share the catalog reason with the user and child. The child can verify the work through another authorized method and reports any visual checks it could not perform.

<a id="in-one-sentence"></a><a id="differences"></a><a id="how-to-tell-them-apart"></a><a id="why-they-are-silently-substituted"></a>
<a id="codex-children-and-mcp-approvals"></a><a id="codex-children-in-a-worktree-and-hook-trust"></a><a id="minimizing-mcp-for-a-codex-child"></a><a id="when-another-mcp-is-needed-partway-through-a-task"></a>
<a id="claude-children-and-browser-control-claude-in-chrome"></a><a id="how-a-claude-child-receives-its-task"></a><a id="choosing-the-tools-a-child-gets---base----tools"></a><a id="the-default-browser-for-dsh-and-hermes"></a>
<a id="when-an-mcp-tool-is-refused-by-the-approval-policy"></a><a id="the-classification-table-read-only-and-operate"></a><a id="the-chrome-devtools-classes-codex---tools-browser"></a><a id="installer-defaults"></a>
<a id="approval"></a><a id="which-servers-can-be-copied-claude"></a><a id="when-the-launch-stops-fail-closed"></a><a id="screen-on-wsl-and-the-windows-session"></a>
<a id="resume-a-stopped-child-with-different-tools"></a><a id="records-and-resume"></a><a id="what-is-promised"></a><a id="browser-and-computer-use-what-is-reachable-and-what-a-person-does"></a>
<a id="what-a-person-does-setup-and-permission-for-connections-and-operations"></a><a id="choosing-between-them"></a><a id="when-notifications-interrupt-the-conversation"></a><a id="related-documentation"></a>
<a id="permission-matrix-across-the-five-harnesses"></a><a id="path-for-hermes-and-dsh-children"></a>
