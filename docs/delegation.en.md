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

## Personal skills in Hermes

When creating or resuming a managed child profile, Hermes checks the launcher's `HOME/.hermes/skills` once. The child's private `HERMES_HOME` stays separate. Product skills in the child's local `skills/` take precedence over personal skills with the same name.

The launching user must own `HOME`, `.hermes`, `skills` and everything under `skills`. Only regular files and directories without group or other write access qualify. A missing directory or a symlink anywhere in the tree skips automatic discovery. The launcher adds or removes only the literal `${HOME}/.hermes/skills` entry in `skills.external_dirs` in the child's `config.yaml`. Other explicitly configured locations remain unchanged and outside this check.

On WSL and other systems with `umask 0002`, directories may have mode `0775` and files `0664`. To remove group and other write access from your personal skills, run `chmod -R go-w ~/.hermes/skills`. Check the permissions on `$HOME` and `~/.hermes` separately.

<a id="personal-delegate"></a>
## Personal skills named delegate

With updated managed instructions, Claude Code, Codex, dsh, Hermes and Antigravity read the installed `skills/delegate/SKILL.md` first. They check a personal entry only when the harness selects one. In Codex use `$delegate` or `/skills`.

Run `agentstack-doctor` or `agentstack-delegate-skill audit` to inspect candidates in the configured Claude, Codex and Antigravity roots, dsh personal skills and any dsh or Hermes profiles specified in the environment. For an individual check, use the path the harness actually selected.

```sh
entry="$HOME/.claude/skills/delegate/SKILL.md"
agentstack-delegate-skill check "$entry"
agentstack-delegate-skill migrate "$entry"
agentstack-delegate-skill restore "$entry"
```

- Exit 3 from `check` tells an agent following managed instructions to stop that delegation. The file must declare `name: delegate` and a description, directly invoke the old `hooks/spawn_child.sh` under a recognized ORRERY installation path with `--pre-registered`, `--embed-task` or `--task-file`, and avoid directing the agent to the product skill or spawn API. Unknown selections and unreadable files leave the product workflow available. Static checks can miss indirect calls or unusual formatting. They do not intercept shell commands.
- `migrate` shows a diff. Type `yes` to move the whole entry into `.orrery-delegate-backups` beside the skills root and replace it with a file pointing to the product instructions. A directory symlink moves intact. Pause sync during the move. Both locations must share a filesystem.
- Run `restore` only to undo migration. It also saves the current entry separately. If the original link target lacks `SKILL.md`, the tool warns and leaves the current entry in place. If sync recreates the entry during restore, the tool stops without overwriting it. Pause sync and inspect the new entry and the reported `original` and `replaced` paths. Changes in noninteractive sessions require explicit `--yes`. Reload skills after migration.

For externally synced entries, leave the entry in place and register a trusted source with `agentstack-delegate-skill supplement "$HOME/notes/delegate.md"`. All five harnesses read its current contents after the product skill. Product rules govern launch and coordination. Use `agentstack-delegate-skill clear` to remove the registration. The tool never automatically repairs the entry or repeats the migration prompt. If sync brings back the old procedure, update the source.
