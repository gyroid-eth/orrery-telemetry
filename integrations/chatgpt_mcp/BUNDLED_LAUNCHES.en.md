# Check a registered launch over MCP and record the request

[日本語](BUNDLED_LAUNCHES.md)

ChatGPT gives the name of a launch that the operator registered and a task. The adapter asks the Dashboard whether that launch would work and records the request in a local ledger. It is off by default. **In this version a recorded request only expires after ten minutes. No tool here can start an agent.**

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

- A name has up to 32 lowercase letters, digits, `-` and `_`. `dir`, `provider` and `model` are required. `worktree`, effort, tools, permissions and so on can be fixed here too.
- `dir` is an absolute path without links, inside `AGENTSTACK_SPAWN_ROOTS`.
- Three things are fixed: no parent, only inside the allowed folders, and check only. Writing `standalone`, `require_spawn_root` or `dry_run` does not change them.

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

## Record a request and read it

1. Call `orrery_spawn_preview` with an idempotency key, a registered name and a task. The adapter checks it with the Dashboard's `dry_run` and records it only if that succeeds. A refusal returns a reason code and records nothing. A task has up to 4,000 characters, the length the Dashboard passes to an agent without a parent. A longer one is refused, not cut. So is one with hidden control characters or controls that change the reading direction.
2. Call `orrery_spawn_status` with the same key to read whether the request is still valid (`previewed`) or has expired (`expired`). After that, ask again with a new key.

ChatGPT chooses only a registered name and a task. It gets back the name, provider, model, task, status and expiry. The folder, the other settings and the Dashboard's error text are not returned.
