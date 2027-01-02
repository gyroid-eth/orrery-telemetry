# Configuration

This guide moved to the ORRERY documentation. [Read this guide in ORRERY](https://github.com/gyroid-eth/orrery/blob/master/docs/en/telemetry-configuration.md).

<a id="explicit-fresh-settings-cutover-preparation"></a><a id="save-prepared-fresh-references-for-normal-startup"></a><a id="dashboard-service-logs-and-restarts"></a><a id="dashboard--serverpy"></a>
<a id="host-configuration-for-lan--vpn-access"></a><a id="without-a-project-key"></a><a id="keep-multiple-deepseek-or-local-connections"></a><a id="output--deliverables"></a>
<a id="installer"></a><a id="reservation-protection-and-migration"></a><a id="launcher"></a><a id="child-spawn"></a>
<a id="skill"></a><a id="advanced-helper-overrides"></a><a id="internal-values"></a><a id="mcp-endpoint-notes"></a>
<a id="spawn-directory"></a><a id="claude-model-catalog"></a><a id="codex-model-catalog"></a><a id="portrait-overlay"></a>
<a id="annotations"></a><a id="security-boundary"></a><a id="related-documentation"></a><a id="agentstack_mail_launchd_label"></a>
<a id="native-connections"></a>

## Search earlier conversations as an agent

`orrery-find design change --since 7d` finds messages containing both words on this computer in the last week. Tool output is excluded. The default is the latest 20 hits in 30 days. Use `--since all` for all dates or `--agent NAME` for one agent. Pass a hit ID to `orrery-find --open ID --around 3` for context. If the search stops after 45 seconds, run the printed command with `--continue`.

## Control local models

Keyless Local connections (llama.cpp router, llama-swap, and Ollama) appear in **Machine resources** with no extra config file. Ollama is detected automatically via `/api/tags` and `/api/ps`, showing installed models only.

For custom launch commands or model setups, add `model-profiles.json` in the runtime directory on the computer hosting the models (typically `~/.agentstack/runtime/model-profiles.json`). The minimal form uses four fields (`name`, `id`, `load`, `unload`). Commands must be fixed absolute argv arrays and run without a shell.

```json
{"provider":"studio","models":[{"name":"Harbor","id":"harbor-8b",
 "load":["/opt/bin/modelctl","start","harbor-8b"],
 "unload":["/opt/bin/modelctl","stop","harbor-8b"]}]}
```

Optional fields include `gpus`, `members` (composite setups), `exclusive` (swap the whole connection), `estimate_seconds`, `previous_seconds`, `before_load`, `on_stop`, `status` (JSON reader command), and `check` (exit 0 means ready, `stopped_codes` means idle). Direct discovery, `model-profiles.json`, and `ORRERY_MODEL_COMMAND` appear in the same list; on the same connection `ORRERY_MODEL_COMMAND` wins, and duplicate action definitions are flagged as disabled.

**Prompt for an agent**: "Add Harbor on this computer to ORRERY. Check the current connection and start/stop commands, then show me the draft config and what will stop. Do not run it."

### Using `ORRERY_MODEL_COMMAND`

To use an external controller, set the variable below in the dashboard startup environment on the computer hosting the models and restart the dashboard. Use an absolute executable path. Direct discovery still runs for other connections, and actions on directly discovered models are still sent directly to them; on the same connection `ORRERY_MODEL_COMMAND` takes priority without falling back on errors. Unset the variable and restart to restore direct discovery.

To run one Ollama server via an external command, you can also use the [Python standard library example](../examples/ollama_control.py). Substitute the absolute paths to Python and the script.

```sh
export ORRERY_MODEL_COMMAND='["/usr/bin/python3", "/opt/orrery-telemetry/examples/ollama_control.py"]'
```

To enable the buttons, match `OLLAMA_CONTROL_PROVIDER` (default `ollama`) to the registered Local provider ID and `OLLAMA_CONTROL_URL` (default `http://127.0.0.1:11434`) to its first URL (`url_index=0`) without the trailing `/v1`.
Ollama does not report active request counts, so the confirmation warns that external activity cannot be checked.

The following generic example shows the command and its expected stdout for `{"operation":"status"}` on stdin.

```sh
export ORRERY_MODEL_COMMAND='["/opt/example/model-control", "--json"]'
```

```json
[{"provider":"example","url_index":0,"revision":"v1","busy":false,"inflight":0,"models":[{"id":"sample","phase":"idle","load":{"drops":[]}}]}]
```

List every model to evict in `drops`. For a loaded model use phase `ready` and include its own ID in `unload.drops`. After confirmation the controller receives `operation` (`load` or `unload`), `provider`, `url_index`, `model`, `revision` and `drops`. Recheck the revision and impact immediately before acting and reject changes. Return `{"ok":true}` on success and reflect the result in the next status response. Full access peers can also request actions.

## Worktree titles

In Graph → Worktrees, select a title to edit it for the local dashboard instance. Save an empty title to restore the automatic title. Mobile editing requires Reader and permission to send. Git history and configuration stay unchanged.

While this view is open, an authenticated `gh` can query GitHub every 15 minutes for up to 1,000 pull requests targeting the identified default branch of each GitHub origin. It requests titles, states, base branches and head commit IDs. Manual titles stay local. Local history remains available if the query fails.

All five harnesses use the same request. Find the intended row in `GET /api/worktrees` with the header `X-Orrery-Worktrees: 1` and set `ID` and `REV` from its `id` and `revision`. Use a JSON encoder for free-form input.

```sh
curl -fsS --noproxy '*' -H 'X-Orrery-Worktrees: 1' -H 'Content-Type: application/json' -d "{\"id\":\"$ID\",\"revision\":\"$REV\",\"title\":\"Full access\"}" "http://127.0.0.1:${AGENTSTACK_PORT:-8770}/api/worktrees/title"
```

- **Repository selection (`All repos` / `Hidden`)**: Add local or connected full-access peer repositories from `All repos` (up to 12 repositories). Repositories hidden with the eye button can be restored from `Hidden`. Preferences live in the dashboard user's runtime and are shared across devices viewing the same dashboard.
- **Reservation task titles and retention**: Using `Task: short goal` as the first file reservation's `reason` (up to 72 characters, no newlines, secrets or paths) retains that title on matching managed Git updates (manual titles take precedence). Local reservation and visit records per worktree are kept for up to 30 days on this machine.

## Managed worktree creation root (`AGENTSTACK_WORKTREE_ROOT`)

When choosing a Git repository in **New agent**, you can **Join** an existing worktree or create a **New worktree** under the managed root. The default root is `<install_root>/worktrees` (typically `~/.agentstack/worktrees`), configurable via `AGENTSTACK_WORKTREE_ROOT`. Computers that restrict spawn folders can still create new worktrees under the managed root when it passes validation.

Creation is disabled and its reason (`create_reason`) is shown when `AGENTSTACK_WORKTREE_ROOT` is on an unsupported platform (outside Linux / macOS), contains `..`, is not an absolute path, contains symlinks, is not a directory, contains `Syncthing` or `Obsidian`, or is not writable.
