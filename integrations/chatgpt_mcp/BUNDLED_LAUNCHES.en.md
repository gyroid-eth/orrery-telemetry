# Request a launch from ChatGPT and approve it in a local terminal

[日本語](BUNDLED_LAUNCHES.md)

ChatGPT gives the name of a launch that the operator registered and a task. The adapter asks the Dashboard whether that launch would work and records the request in a local ledger. One agent starts only when the person at this computer reads the whole request in a terminal and answers `y`. ChatGPT has no tool to approve or start it. It is off by default.

## Register launches

In an owner-private regular file (0600), write the [`POST /api/spawn` fields](../../docs/api.en.md#post-apispawn) for each name.

```json
{
  "kind": "orrery-mcp-spawn-v1",
  "launches": {
    "review": {
      "dir": "/absolute/path/to/project",
      "provider": "claude",
      "model": "claude-sonnet-5-5",
      "worktree": true
    }
  }
}
```

- A name has up to 32 lowercase letters, digits, `-` and `_`, and starts with a letter or digit. `dir`, `provider` and `model` are required. `worktree`, effort, tools, permissions and so on can be fixed here too.
- `dir` is an absolute path without links, inside `AGENTSTACK_SPAWN_ROOTS`.
- Four things are fixed, whatever the registration says: no parent (`standalone`), only inside the allowed folders (`require_spawn_root`), whether it is a check or a launch (`dry_run`), and not waiting until the agent is ready (`async`).

After changing the registration, restart the adapter. Requests recorded under the earlier registration can no longer be used.

## Start the adapter

From the root of a trusted checkout, use its development venv. Replace the paths and port with verified local values. The state directory is a new dedicated one (0700).

```sh
export PYTHONPATH="$PWD/integrations/chatgpt_mcp/src"
export ORRERY_MCP_MODE=legacy
export ORRERY_MCP_SPAWN_PROFILE=/absolute/private/launches.json
export ORRERY_MCP_STATE_DIR=/absolute/private/mcp-launch
export ORRERY_MCP_DASHBOARD_URL=http://127.0.0.1:8770
export ORRERY_MCP_PORT=8792
ORRERY_MCP_ENABLE_SPAWN=0 .venv/bin/python -m orrery_chatgpt_mcp pair --show-url
export ORRERY_MCP_ENABLE_SPAWN=1
.venv/bin/python -m orrery_chatgpt_mcp.bundled_server check
.venv/bin/python -m orrery_chatgpt_mcp.bundled_server serve
```

In project scope, also set `ORRERY_MCP_PROJECT_KEY` to the Dashboard's project. Use `spawn_authority` in the `check` output to verify the registered names and models. Stop with Ctrl+C.

This switch is separate from [sending Mail](BUNDLED_MESSAGES.en.md). Use either one or both. For both, also set the `PYTHONPATH` and profile from the sending guide, and run `pair` with both switches at 0.

## Request a launch

1. Call `orrery_spawn_preview` with an idempotency key, a registered name and a task. The adapter checks it with the Dashboard's `dry_run` and records it only if that succeeds. A refusal returns a reason code and records nothing. A task has up to 4,000 characters, the length the Dashboard passes to an agent without a parent. A longer one is refused, not cut. So is one with certain hidden control characters, such as those that change the reading direction.
2. Call `orrery_spawn_status` with the same key to read the state of the request.

| Status | Meaning |
| --- | --- |
| `previewed` | Waiting for approval. It expires after ten minutes |
| `expired` | Not approved in time. Ask again with a new key |
| `accepted` | Approved, and the Dashboard accepted the launch. `agent` is its name; `orrery_get_agent` shows whether it is running |
| `refused` | Approved, but the Dashboard refused it. `reason` is the reason code |
| `unknown` | Approved, but it is not known whether it was sent or what the result was. It is never sent again |

ChatGPT chooses only a registered name and a task. It gets back the name, provider, model, task and expiry, and what the table above shows. These two tools do not return the folder, the other settings or the Dashboard's error text.

At most 20 requests can wait for approval. An expired request is removed, together with its task, when the next one is recorded; its status is then `not_found`. An approved request is not removed.

## Approve it in a terminal

Run this in a terminal with the same environment variables as the adapter. The command is the same on macOS, Linux and WSL2. It has not been tried on a real WSL2 machine yet.

```sh
.venv/bin/python -m orrery_chatgpt_mcp.spawn_approve
```

It shows the waiting requests one at a time, oldest first. Read the registered fields (folder, model, tools, permissions and so on) and the whole task before you answer. Any answer other than `y` or `Y` starts nothing, and that request stays until it expires.

- Every row of the task on the screen begins with `|`; a long line is folded at the width of the terminal. A row without `|` comes from this command.
- The length of the task is shown right above the question (`rows in the task`). When the task does not fit on the screen, scroll up and read it from the top. If you cannot get back to the top, do not answer `y`.
- Invisible control characters that a request may contain (`U+200B`, the direction marks `U+200E` and `U+200F`, and others) are shown as codes such as `\u200b`. A combined emoji can show `\u200d`. Others, such as the selectors for the form of an emoji or a kanji, are not turned into codes: the text is shown as it is.
- One request starts an agent at most once. If the answer never arrives, the result is recorded as `unknown` and the request is not sent again. Check the agent list in the Dashboard.
- Use it in a terminal. When its input or output is a pipe or a file, the command ends without starting anything.

**This approval only holds back the requests that ChatGPT records with these tools.** Agents and programs already running on this computer can still call the Dashboard's `/api/spawn` directly. It does not stop them. The same goes for an agent that ChatGPT asked by Mail and that starts another agent itself.
