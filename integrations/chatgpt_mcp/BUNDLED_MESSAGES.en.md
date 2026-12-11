# Send MCP instructions to bundled ORRERY Mail

[日本語](BUNDLED_MESSAGES.md)

Use this foreground adapter to preview and send one instruction to a fixed recipient. The default MCP is read-only. Prepare a dedicated registration and owner credential, a pinned Mail connection and a v2 profile listing each allowed agent ID and expected name. [Operator registration and profile setup](../../docs/daemon-agents.en.md)

## Start the adapter

From the root of a trusted checkout, use its development venv. Replace the paths and ports with verified local values. Use owner-private regular files (0600) for the profile and connection and a new dedicated state directory (0700) for sending. The connection identifies the Mail UUID, loopback URL, management socket and credential directory. Only one process can hold the dedicated profile lock.

```sh
export PYTHONPATH="$PWD/integrations/chatgpt_mcp/src:$PWD/integrations/codex_app/src:$PWD/packages/agentstack_mail/src"
export ORRERY_MCP_MODE=legacy
export ORRERY_MCP_DAEMON_PROFILE=/absolute/private/daemon.json
export ORRERY_MCP_STATE_DIR=/absolute/private/mcp-send
export ORRERY_MCP_DASHBOARD_URL=http://127.0.0.1:8770
export ORRERY_MCP_PORT=8792
```

- **Project scope** requires setting `ORRERY_MCP_PROJECT_KEY` to the sender profile's project. The adapter checks the Dashboard project. The dedicated connection and management socket establish the Mail UUID.
- **Instance scope** requires `unset ORRERY_MCP_PROJECT_KEY`. Use the instance connection descriptor's `canonical_project_key` in the sender profile. The adapter also checks the UUID reported by the Dashboard.

```sh
ORRERY_MCP_ENABLE_MESSAGE=0 .venv/bin/python -m orrery_chatgpt_mcp pair --show-url
export ORRERY_MCP_ENABLE_MESSAGE=1
.venv/bin/python -m orrery_chatgpt_mcp.bundled_server check
.venv/bin/python -m orrery_chatgpt_mcp.bundled_server serve
```

Use `check` to verify the sender, instance and allowed recipients. A client with the paired URL and Tunnel access has delegated permission to send to those recipients. Keep the URL and state private. Stop with Ctrl+C. To restore read-only access, stop the sending process and restart with `ORRERY_MCP_ENABLE_MESSAGE=0`.

## Send and check an instruction

1. Call `orrery_message_preview` with an idempotency key, the pinned instance ID, recipient ID and expected name, subject and body. Review the recipient and full text. The preview expires after five minutes.
2. Call `orrery_message_commit` with the same key, preview ID and digest. The adapter saves a durable claim in its private SQLite ledger before sending. The runtime rechecks the recipient ID and retirement and sends once with the dedicated sender credential.
3. Call `orrery_message_status` with the same key to read the saved outcome. An `accepted` receipt confirms Mail acceptance. Agent execution remains unobserved. An interruption or timeout without conclusive evidence leaves the claim `unknown`. Preserve the ledger for operator review. Repeating commit with the same key cannot resend. Deleting the ledger or using a new key can cause duplicate delivery.
