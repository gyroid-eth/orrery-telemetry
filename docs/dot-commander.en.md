# OpenAI dot integration (dot commander)

## Overview and support scope

This is an opt-in feature that lets you use OpenAI dots as a commander to exchange ORRERY Mail with agents on multiple machines (`@name@machine`) and across five harnesses (Claude Code / Codex CLI / dsh / Hermes / Antigravity), receive automatic arrival notifications, and show the dot on the Dashboard. Environments that do not follow the setup are unaffected.

- macOS and Windows WSL2 use the same implementation. The Unix domain socket for arrival notifications requires the absolute path of `persistent/<DotName>.sock` to be under 104 bytes (`< 104` bytes); otherwise startup fails with `dot wake socket path too long`. Use shorter state and runtime directory paths when the default path is too deep.
- Both `project` and `instance` scopes work, and the Mail connection must use `http_bearer_mode: "disabled"` and literal loopback HTTP.
- Use a Python 3.11+ virtual environment. Importing `agentstack_mail` requires dependencies such as `sqlalchemy`, so a bare `python3` is not enough. Put these three packages on `PYTHONPATH`.

```sh
export REPO_ROOT="<checkout-root>"
export PY="$REPO_ROOT/.venv/bin/python"
export PYTHONPATH="$REPO_ROOT/integrations/chatgpt_mcp/src:$REPO_ROOT/integrations/codex_app/src:$REPO_ROOT/packages/agentstack_mail/src"
```

Create the virtual environment under the repository, for example at `.venv`, and install the `packages/agentstack_mail` dependencies (for example: `python3 -m venv "$REPO_ROOT/.venv"` and `"$REPO_ROOT/.venv/bin/pip" install -e "$REPO_ROOT/packages/agentstack_mail"`).

## Register ChatGPT separately

Add `--program orrery-chatgpt` to `dot_binding init` in Step 2. ChatGPT gets its own roster label and badge and uses the same server, tools, notifications and send permissions as dot. Each connection has one name. Sharing a connection makes both clients appear as one agent. For a separate agent, register another identity and start another instance with its own state directory and port. Omitting `scope_policy` leaves recipients unrestricted. Start with one recipient on `local`.

Roster lookup, inbox reads and sending were verified in an ordinary ChatGPT conversation on a shared connection. Separate connections and automatic MCP Events notifications remain unverified in live use.

## Security and `scope_policy`

`scope_policy` in `dot-binding.json` has `allowed_recipients` and `allowed_machines`. It applies to **both sending and automatic notifications**.

- Mail from an unapproved sender is stored in the local DB with `quarantined=1`, does not appear in `orrery_read_inbox`, and is not notified to OpenAI/ChatGPT. The local DB cursor and ACK still advance, but the automatic notification does not expose the body or the message's existence.
- Sending to an unapproved recipient is rejected with `recipient_not_allowed`. `scope_policy` also filters the roster returned by `orrery_list_agents` with the same rules.
- A bare name in `allowed_recipients` (`<recipient-name>`) means local delivery; write a remote recipient as `@<recipient-name>@<machine-label>`. `allowed_machines` lists permitted machine labels (case-insensitive). Start with one test recipient and `local` only.

```json
"scope_policy": {
  "allowed_recipients": ["<recipient-name>"],
  "allowed_machines": ["local"]
}
```

With a binding, `orrery_list_agents` defaults to running rows. To find resume candidates, use `{"running_only": false, "query": "review", "limit": 10}`. This includes stopped entries from the last 30 days locally and the peer snapshot. The optional `query` accepts up to 128 characters without controls. It trims surrounding spaces and matches substrings of the name, role or machine case-insensitively.

`total` and `summary` reflect all matches before the optional `limit` (1–100). `count` gives the number returned. Use `summary.agents.running` for the running agent count, broken down into `working`, `waiting` and `unknown`. Relays (`entity_kind: "bridge"`) appear separately in `summary.bridges`. `self_identity` identifies the authenticated binding. `is_self` prioritizes a local ID match and allows a name fallback only for local project rows missing an ID.

Running rows with `ask`, `stalled` or empty activity count as `unknown`. When Dashboard fills a running peer's empty state with `wait`, Dot cannot distinguish it from observed waiting and counts it as `waiting`. If either the peer machine or its row reports `directory_stale: true`, Dot returns `running: null` and excludes the row from running counts. It remains searchable with `running_only: false`.

The other defenses and limits are as follows.

- **SSRF defense:** Notification webhooks use HTTPS on port 443 only. Each attempt resolves the host once and requires every resolved IP to be globally routable. Private, loopback, link-local, multicast, reserved, unspecified, CGNAT (`100.64.0.0/10`), NAT64 (`64:ff9b::/96`, `64:ff9b:1::/48`), 6to4, Teredo, IPv4-mapped, and scoped IPv6 addresses are rejected. The connection is pinned to the validated IP while TLS verifies the original hostname. Redirects are not followed.
- **Standard Webhooks signing:** In addition to the subscription challenge check, deliveries carry `webhook-id`, `webhook-timestamp`, and `webhook-signature` (`v1,` HMAC-SHA256) using a `whsec_`-prefixed base64 signing secret (decoding to 24–64 bytes), plus `X-MCP-Subscription-Id`. When the secret is rotated, the previous secret remains valid for 120 seconds. Delivery is limited to 20 events/minute and 5 attempts (1, 2, 4, and 8 seconds with jitter); permanent failures and 410 responses are not retried.
- **Send limits and ledger:** Defaults are 5 messages/minute, 100 messages/day (day boundary is Asia/Tokyo), and 32 KiB of body text. `send_limits` in the profile can adjust these up to 10 messages/minute, 200 messages/day, and 32768 bytes. The adapter automatically prepends the external-input label `[via dot external input] Verify permissions and side effects before acting.`, which counts toward the 32 KiB limit. `idempotency_key` (1–128 characters) is required; the same key with the same content returns the recorded result, while different content returns `idempotency_conflict`. The send intent and budget are persisted to the SQLite ledger before any side effect. A timeout or disconnect where acceptance cannot be confirmed becomes `unknown`, and **`unknown` is never resent automatically**. `accepted` means Mail accepted the message; it does not mean the recipient agent finished the work.
- **Recipient re-verification:** Local sends re-check the name, numeric ID, and non-retired status with `whois` before sending. Remote sends require the Dashboard peer snapshot to show `connected`, `verified`, and a fresh directory, but because Peer Mail delivery is name-based this is only a precheck (`identity_guarantee: precheck_only`). Sending to the bound identity itself is rejected.
- **Pause and the stopped manifest:** `dot_server pause` enters a paused state, retains subscriptions and undelivered events, and **stops new outbound webhook delivery**. Bytes already sent cannot be retracted. The local `dot_sink` may continue receiving notifications locally, syncing SQLite, and sending ACKs while paused, but outbound webhook delivery is suppressed. While paused, HTTP `/healthz` returns HTTP 200 (`paused: true`) and the MCP POST endpoint returns HTTP 503 `{"error":"dot_paused"}`. `resume` restores delivery. The arrival sink manifest `persistent/<DotName>.json` remains when `dot_server serve` is stopped or has exited abnormally; in that state the delivery helper exits with code 20 (`HEADLESS_DELIVERY_FAILED`) and `mail-watcher` records `headless_reply_failed` without falling back to a same-name tmux session. This is separate from `pause`.
- **`spawn` is not exposed:** Without a binding the adapter exposes the three read-only tools (`orrery_status`, `orrery_list_agents`, `orrery_get_agent`); after binding it adds `orrery_read_inbox` and other read tools; enabling send adds only `orrery_send_message`. There are no `spawn`, terminal, or configuration tools. Set `ORRERY_MCP_ENABLE_SPAWN` and `ORRERY_MCP_ENABLE_MESSAGE` to 0 or leave them unset (a non-zero value is rejected at startup).
- **Loopback and Host/Origin:** `serve` listens only on literal loopback (`127.0.0.1`), requires a fixed Host, and rejects requests with `Origin` or Transfer-Encoding. The secret URL is `/mcp/<secret>` and is printed to the local terminal only when `pair --show-url` is used. Do not write it to chat, Mail, or logs.

### Automatic notification payload and message body handling

Automatic notifications for `orrery.mail.received` send only metadata to OpenAI/ChatGPT: the sender (`from`), machine (`machine`), subject (`subject`), `message_id`, `thread_id`, `importance`, `received_at`, and similar fields. **The email body never enters the notification webhook. `preview` is always the empty string `""`, and `truncated` is a boolean indicating whether the message has a body.** Only when the body is needed does the dot call `orrery_read_inbox` (for example with `message_id`) to read the locally synced body. There is no opt-in setting to include the body in automatic notifications (minimal-exposure design). Subscriptions can filter events with `machine`, `sender`, and `min_importance`.

## Staged manual setup

Use generic placeholders only. `<checkout-root>` is the repository location, `<project-key>` is the exact project for `project` scope or `canonical_project_key` for `instance` scope, `<dot-name>` is a canonical name starting with an ASCII letter, `<mail-instance-id>` is the pinned Mail ID, and `<recipient-name>` and `<machine-label>` are the test recipient's name and machine label. Never guess values; use those confirmed in the running environment.

The shared environment variables follow. Port `8793` is an example free port; do not use the live ports `8765` (older explicit Mail), `8770` (Dashboard), `8781` (Mobile Relay), `8791` (cockpit), or `18765` (default Mail for new installs) for listening (`chatgpt_mcp` itself uses `DEFAULT_PORT = 8792`). Check availability first, for example with `lsof -nP -iTCP:8793 -sTCP:LISTEN`.

```sh
umask 077
export STATE_DIR="$HOME/.config/orrery-dot"
mkdir -p "$STATE_DIR"
chmod 700 "$STATE_DIR"
export ORRERY_MCP_MODE=legacy
export ORRERY_MCP_STATE_DIR="$STATE_DIR"
export ORRERY_MCP_PORT=8793
export ORRERY_MCP_DASHBOARD_URL=http://127.0.0.1:8770
export ORRERY_MCP_PROJECT_KEY="<project-key>"   # do not set this for instance scope
```

For `project` scope, set `ORRERY_MCP_PROJECT_KEY` to the exact project. For `instance` scope, `unset ORRERY_MCP_PROJECT_KEY` so the adapter matches the Dashboard's `mail_instance_id` against the pinned ID.

### Step 1: Read access and Events connectivity

1. Create the secret URL. Read the URL only on the local terminal.

```sh
"$PY" -m orrery_chatgpt_mcp.dot_server pair --show-url
```

`pair` stores the secret in `$STATE_DIR/pairing.json` (0600). If already paired, use `pair --rotate` to revoke the old URL and create a new one. Do not put the displayed URL or secret in chat, Mail, logs, or screenshots.

2. Run the non-secret preflight.

```sh
"$PY" -m orrery_chatgpt_mcp.dot_server check
```

Check the JSON fields `mode`, `api`, `port`, `dashboard.reachable`, `events.subscription_state`, and `paused` (and `event_sink.configured`). No secret is printed.

3. Run `serve` in an isolated tmux socket. Pass the same environment variables; for `instance` scope drop `ORRERY_MCP_PROJECT_KEY` (for example with `env -u ORRERY_MCP_PROJECT_KEY ...`).

```sh
tmux -L dot-bridge new-session -d -s dot-bridge \
  "env PYTHONPATH='$PYTHONPATH' ORRERY_MCP_MODE=legacy ORRERY_MCP_PROJECT_KEY='<project-key>' ORRERY_MCP_PORT='$ORRERY_MCP_PORT' ORRERY_MCP_STATE_DIR='$STATE_DIR' ORRERY_MCP_DASHBOARD_URL='$ORRERY_MCP_DASHBOARD_URL' '$PY' -m orrery_chatgpt_mcp.dot_server serve"
```

The `tmux -L dot-bridge` socket is isolated from existing tmux servers. `serve` listens only on `127.0.0.1:<port>`.

   To start it with the computer, first check that it works by hand, stop `serve`, then run `"$PY" -m orrery_chatgpt_mcp.autostart on dot` in a shell with the same environment variables. `off` stops and removes it; `status` shows it. [Details are in the Muse guide](muse-connector.en.md#start-with-the-computer-macos-linux-and-wsl2) and apply to dot as well.

4. **Human step:** Set up an OpenAI Secure MCP Tunnel pointing at `http://127.0.0.1:<port>/mcp/<secret>`. Keep tunnel logs owner-private because they may contain the secret URL. Follow the [Secure MCP Tunnels guide](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels).

5. **Human step:** Register the ChatGPT Plugin, Rescan, and subscribe to `orrery.mail.received`. Follow [MCP Events](https://developers.openai.com/plugins/build/mcp-events) and optionally filter with `machine`, `sender`, and `min_importance`. Subscriptions expire (at most 24 hours); refresh before expiry, and resubscribe when `check` or `orrery_status` reports `subscription_state` as `expired`.

6. Deliver one test event and confirm it reaches ChatGPT.

```sh
"$PY" -m orrery_chatgpt_mcp.dot_server emit-test-event \
  --sender "<sender-name>" --machine "<machine-label>" \
  --subject "<subject>" --body "<body>"
```

The event arrived when the output has `delivered: true`. This is a one-shot local test that does not mutate subscriptions or production event state. While paused it returns `error: dot_paused`.

7. Verify pause and resume.

```sh
"$PY" -m orrery_chatgpt_mcp.dot_server pause
"$PY" -m orrery_chatgpt_mcp.dot_server resume
```

While paused, `/healthz` returns HTTP 200 (`paused: true`) and the MCP POST endpoint returns HTTP 503 `{"error":"dot_paused"}`. New outbound webhook delivery stops (bytes already sent cannot be retracted). If `dot_sink` is enabled, it may continue local receipt, SQLite sync, and ACKs, but only outbound webhook delivery is suppressed. `resume` restores it. Because `pause` does not stop `serve`, this is separate from `exit 20` from a remaining manifest when `serve` is stopped or has exited abnormally.

### Step 2: Dedicated identity binding and one-recipient send/receive

1. Stop the Step 1 `serve` with Ctrl+C in its pane (`dot_binding check` and `serve` use the same binding lock and cannot both be open). Prepare the dedicated runtime and connection descriptor. Do not write under `~/.agentstack`; use the dedicated `$STATE_DIR` and `$STATE_DIR/runtime` (0700).

```sh
mkdir -p "$STATE_DIR/runtime"
chmod 700 "$STATE_DIR" "$STATE_DIR/runtime"
```

Write Mail details to `$STATE_DIR/dot-connection.json` (0600). `kind` is `orrery-mail-connection-v1`, `mcp_url` is literal loopback HTTP, `http_bearer_mode` is `"disabled"`, `runtime_dir` is the absolute path of `$STATE_DIR/runtime`, and `expected_server_instance_id` pins the confirmed Mail ID. For `instance` scope add `"scope_mode": "instance"` and `"canonical_project_key": "<project-key>"` (`scope_mode` can be omitted for `project` scope). Build it from the existing verified connection descriptor (the values confirmed by enrollment inspect/pin).

```json
{
  "kind": "orrery-mail-connection-v1",
  "mcp_url": "http://127.0.0.1:<mail-port>/mcp",
  "management_socket": "<absolute-path-to-mail-management.sock>",
  "runtime_dir": "<absolute-state-dir>/runtime",
  "http_bearer_mode": "disabled",
  "expected_server_instance_id": "<mail-instance-id>"
}
```

2. **Human approval:** live enrollment (creating the dedicated identity) requires human approval and runs exactly once.

```sh
"$PY" -m orrery_chatgpt_mcp.dot_binding init \
  --connection "$STATE_DIR/dot-connection.json" \
  --project-key "<project-key>" \
  --name "<dot-name>" \
  --journal "$STATE_DIR/dot-create-journal.json" \
  --profile "$STATE_DIR/dot-binding.json"
```

`init` saves the journal (`$STATE_DIR/dot-create-journal.json`), makes one normal registration call, and stores the credential at `$STATE_DIR/runtime/agent_token_<dot-name>` (0600). The receipt printed to stdout (`orrery-dot-created-v1`) is a non-secret summary, but **the journal is a secret file containing the raw `registration_token`**. Do not confuse it with the receipt; never share or paste the journal, never share or paste it after retirement (`retire`) either, and delete it safely during removal. **If you get `creation_outcome_unknown`, do not retry.** Keep the journal during investigation and stop; an operator must confirm the real ID with whois or equivalent. Do not delete the journal or create another name. `creation_already_attempted` is also a signal to stop rather than retry.

3. Add a `scope_policy` for the one test recipient and `local` only to the generated `$STATE_DIR/dot-binding.json` (keep mode 0600).

```json
"scope_policy": {
  "allowed_recipients": ["<recipient-name>"],
  "allowed_machines": ["local"]
}
```

4. Verify the binding without secrets.

```sh
"$PY" -m orrery_chatgpt_mcp.dot_binding check \
  --profile "$STATE_DIR/dot-binding.json" \
  --dashboard "$ORRERY_MCP_DASHBOARD_URL"
```

Confirm that `binding` has the intended name, agent_id, project_key, scope_mode, and server_instance_id. No secret or token is printed. If the profile or connection changes later, a running runtime stops with `binding_changed`, so restart after changes.

5. Restart `serve` with send enabled. Leave `ORRERY_MCP_ENABLE_SPAWN` and `ORRERY_MCP_ENABLE_MESSAGE` unset or set to 0.

```sh
export ORRERY_MCP_ENABLE_SEND=1
export ORRERY_DOT_BINDING_PATH="$STATE_DIR/dot-binding.json"
```

Start `serve` again in the isolated tmux and Rescan in ChatGPT. Confirm the four tools (`orrery_status`, `orrery_list_agents`, `orrery_read_inbox`, `orrery_send_message`) are visible. To return to read-only, set `ORRERY_MCP_ENABLE_SEND=0` and restart (the adapter returns to three tools).

6. Send one message to the single allowed recipient. Find the allowed recipient with `orrery_list_agents`, then pass its `recipient_ref` (machine, name, expected_agent_id, synced_at) unchanged to `orrery_send_message` together with `subject`, `body`, and a unique `idempotency_key`. A local recipient is addressed as `local`; a remote recipient as `@<name>@<machine-label>`. Before sending, the adapter re-checks the recipient ID and state and rejects changes with `recipient_changed` or a related error. Never automatically resend a send whose result is `unknown`.

7. Read the reply with `orrery_read_inbox`. It accepts `message_id`, `since_id`, `thread_id`, `machine`, `sender`, and `limit` (1–50). Read the body and, when needed, continue with `thread_id` on the next send.

### Step 3: Automatic `mail-watcher` notifications and Dashboard display

1. Keep binding and send enabled and restart `serve` with the arrival-notification runtime directory. Its value must match the runtime directory used by `mail-watcher` and be an absolute owner-private (0700) path.

```sh
export ORRERY_DOT_RUNTIME_DIR="${AGENTSTACK_RUNTIME_DIR:-$HOME/.agentstack/runtime}"
```

At startup it re-executes itself once via `execve` to put `ORRERY_DOT_RUNTIME_MANIFEST=<realpath of manifest>` into its own environment, then automatically creates `persistent/<DotName>.json` and `persistent/<DotName>.sock` (0600). Do not hand-write the manifest or socket. `persistent` and its files are owner-private; confirm the Unix socket path is under 104 bytes (`< 104` bytes). The lock file `.<DotName>.sink.lock` remains after shutdown, and the socket may also remain after an abnormal exit.

2. Send one Mail message from an allowed recipient and confirm `orrery.mail.received` reaches OpenAI/ChatGPT without human action. When `mail-watcher` sees a signal, it invokes `bin/agentstack-persistent-deliver`; the helper checks the event-sink manifest, passes the notification JSON object (`message`) to the `0600` Unix socket, and waits up to 2 seconds for a response. `dot_sink` receives the notification, persists the maximum `message_id` in SQLite, and then returns `accepted`; afterward it syncs the inbox, sends ACKs, and dispatches webhooks asynchronously. No tmux pane is started. Also confirm that Mail from an unapproved sender is stored with `quarantined=1` and is not notified. `orrery_status` exposes `event_sink.enabled`, `events.subscription_state`, and `quarantined_count`.

3. Open the Dashboard. The dot appears as one agent in the roster, Planetarium, Lineage, and the cockpit's small map, with the dedicated `dot.svg` (OpenAI dot) icon. The Dashboard validates the manifest's name, agent_id, project, server_instance_id, process liveness, and `ORRERY_DOT_RUNTIME_MANIFEST` environment before showing it as running. It is not treated as running when stopped or when the manifest is invalid; an existing registration row may remain as `gone` or similar. For a custom PNG, place `<DotName>.png` in `AGENTSTACK_PORTRAITS_DIR` or map `{"<DotName>": "<png-stem>"}` in the JSON file named by `AGENTSTACK_CUSTOM_PORTRAITS`, then restart the Dashboard.

The dot has no terminal (`terminal=false`). Exit from the Dashboard, terminal operations, effort changes, and resume are unsupported (`effort_unavailable: unsupported`, `resume_capability: unsupported_provider`). Calling Exit is refused without touching tmux. No text chip is added; the icon alone identifies it.

### Example prompt for an agent to read and perform setup

Pass the following to an agent and replace `<...>` with confirmed values. Run it in two phases and do not let the agent register with live Mail or write under `~/.agentstack` before the human's explicit approval gate.

```text
In repository <checkout-root> and project <project-key>, read docs/dot-commander.md and manually set up OpenAI dot integration. Work in the order Phase A -> human approval gate -> Phase B.

Phase A (isolated stage, Step 1 only):
- Use the dedicated STATE_DIR $HOME/.config/orrery-dot (0700). Do not write under ~/.agentstack. Do not touch live services, live Mail, or live ports (8765/8770/8781/8791/18765). Do not register with live Mail.
- Use free port <port> for listening and only the isolated tmux socket -L dot-bridge.
- Set ORRERY_MCP_DASHBOARD_URL to a confirmed isolated Dashboard. If no isolated Dashboard exists and a read-only GET connection to the running 127.0.0.1:8770 is required, stop after dot_server pair and wait for explicit human approval of the Dashboard URL before dot_server check / serve.
- Only when an isolated Dashboard is confirmed, prepare the isolated state directory, run pair, check, and start serve in the isolated tmux as part of Step 1, then stop and report. Show the secret URL on the terminal only; do not write it to chat, Mail, or logs.
- Do not run dot_binding init or enable ORRERY_DOT_RUNTIME_DIR in Phase A.

Human approval gate:
- A human sets up the Secure MCP Tunnel, registers and Rescans the ChatGPT Plugin, and gives the next approval.
- The explicit approval covers the connection Mail, scope_policy (initially one test recipient and local only), write destination (including placing the manifest under ~/.agentstack/runtime/persistent/ as $ORRERY_DOT_RUNTIME_DIR), and whether live enrollment may run.
- Until explicit approval, do not write under ~/.agentstack and do not run dot_binding init. Do not write secret URLs, tokens, or real IDs to chat, Mail, or logs.

Phase B (Step 2-3 after approval):
- After explicit human approval, verify the Step 1 subscription check, emit-test-event, and pause/resume.
- With the approved connection Mail, prepare $STATE_DIR/runtime (0700) and $STATE_DIR/dot-connection.json (0600 with expected_server_instance_id pinned), and run dot_binding init exactly once. If creation_outcome_unknown occurs, stop and report without retrying. dot-create-journal.json contains registration_token, so never share or paste it, and delete it safely during removal.
- Set scope_policy to the approved content (initially one test recipient and local only). After dot_binding check, set ORRERY_MCP_ENABLE_SEND=1 and ORRERY_DOT_BINDING_PATH, restart serve, and verify the four tools plus one send and reply read.
- If the write destination is approved, restart serve with ORRERY_DOT_RUNTIME_DIR="${AGENTSTACK_RUNTIME_DIR:-$HOME/.agentstack/runtime}" and verify automatic generation of persistent/<DotName>.json and .sock, automatic notification from an allowed recipient, and Dashboard display.
- Report the commands run, confirmation results, and any step that stopped. Do not describe unfinished work as complete.
```

## Stopping, full removal, official URLs, and known limitations

### Stopping and full removal

- Stop immediately: `"$PY" -m orrery_chatgpt_mcp.dot_server pause`. This enters the paused state: `/healthz` returns HTTP 200 (`paused: true`) and the MCP POST endpoint returns HTTP 503 `{"error":"dot_paused"}`. New outbound webhook delivery stops (bytes already sent cannot be retracted). `dot_sink` may continue local receipt, SQLite sync, and ACKs, but outbound webhook delivery is suppressed. `resume` restores it. Exit code 20 from the remaining manifest applies when `serve` is stopped or has exited abnormally, which is separate from `pause`.
- Disable sending only: set `ORRERY_MCP_ENABLE_SEND=0` and restart `serve`. Read access and notifications remain, and `orrery_send_message` is no longer exposed.
- Full removal order:
  1. Stop `serve` with Ctrl+C or stop its session in the isolated tmux.
  2. Retire the dedicated identity with `"$PY" -m orrery_chatgpt_mcp.dot_binding retire --profile "$STATE_DIR/dot-binding.json"`. The token, binding profile, and lock are removed (`already_retired` if already retired).
  3. Manually delete `persistent/<DotName>.json`, `persistent/<DotName>.sock`, and `persistent/.<DotName>.sink.lock` under the runtime directory (the manifest remains even while stopped). Target only the exact `<DotName>`.
  4. Run `tmux -L dot-bridge kill-server` to stop the isolated socket's server. **Never omit `-L dot-bridge` and run plain `tmux kill-server`.** It would stop the default tmux server and unrelated sessions.
  5. If the dedicated `$STATE_DIR` is no longer needed, remove it including the pairing secret, the creation journal (`dot-create-journal.json` is a secret containing the raw `registration_token`, and `dot_binding retire` does not remove it; never share or paste it after retirement either, and delete it safely here), and the local DB. A human must also remove or stop the ChatGPT Plugin registration and Secure MCP Tunnel.

### Official URLs

- [MCP Events](https://developers.openai.com/plugins/build/mcp-events)
- [Secure MCP Tunnels](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels)

### Known limitations

- Supports `project` and `instance` scopes, `http_bearer_mode: "disabled"`, and loopback HTTP only.
- Remote delivery is name-based in Peer Mail, so the Dashboard peer snapshot and numeric ID provide only a precheck before sending (`identity_guarantee: precheck_only`). Acceptance does not prove the recipient executed the request.
- Inbox sync fetches a window of `limit=1000` per call. A full window is recorded in `window_overflow` and `gap_count` to show that messages may have been missed. Each `orrery_read_inbox` response returns at most 50 messages.
- `close` waits for background sync and delivery threads to join (the event worker joins with a 12-second timeout; event-sink threads are joined until they exit). Shutdown can wait while a network call is in progress.
- The delivery helper (`agentstack-persistent-deliver`) caps its wait to 2 seconds for an event sink. If `accepted` is not confirmed within 2 seconds it exits with code 20, and `mail-watcher` retains the notification for retry without falling back to tmux.
- Automatic notification subscriptions expire after at most 24 hours. Because the body is not in the notification, the dot reads it with `orrery_read_inbox` when needed.
