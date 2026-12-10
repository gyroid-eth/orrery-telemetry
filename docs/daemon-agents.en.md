# Canonical bindings and notifications for deterministic daemons

[Japanese source](daemon-agents.md). Local implementation. This CLI is not deployed by the general installer. Run `bin/agentstack-daemon` from a pinned source release using the development Python. Ordinary Claude/Codex profiles, proxy schemas and startup rituals remain unchanged.

## One-time operator creation of a dedicated identity

The connection is an owner-private copy of `orrery-mail-connection-v1`, with a UUID verified and pinned by the operator via [enrollment inspect/pin](https://github.com/gyroid-eth/orrery/blob/master/docs/en/persistent-agents.md). Only literal loopback HTTP and `http_bearer_mode=disabled` are supported. A newer Mail build that advertises HTTP `health_check.server_instance_id` is required; older builds fail closed. There is no ambient credential or alternate URL fallback.

```bash
<dev-python> <helper-release>/bin/agentstack-daemon create \
  --connection <0600-connection.json> --project-key <exact-project> \
  --name <operator-confirmed-free-canonical-name> \
  --journal <private-directory/create.json> --operator
```

The parent checks a free canonical name through bound `whois`; the operator confirms its name, purpose and project. Never reuse an existing identity, alias or LLM provider. `create` is not in the MCP/proxy catalog. The `--operator` flag is not proof of a human: it is a local boundary trusting the same OS user and an operator procedure.

`create` generates an owner token, fsyncs a mode-0600 journal, then calls canonical `register_agent` once (`program=orrery-daemon`, `model=deterministic`). It verifies the returned name, positive numeric ID and token match, and saves `agent_token_<name>` exclusively in the connection's `runtime_dir`. Existing credentials are never overwritten, and stdout contains only a non-secret receipt.

On unknown outcomes, partial saves or mismatches, stop immediately. Never delete the journal, invent an alias or retry `register_agent`. Only after the operator confirms the numeric ID for the exact project and name through canonical `whois`, recover using the same journal:

```bash
<dev-python> <helper-release>/bin/agentstack-daemon finalize-create \
  --connection <same-connection.json> --journal <same-create.json> \
  --agent-id <operator-confirmed-id> --operator
```

`finalize-create` verifies management UUID/row/name/project/retirement/fingerprint and HTTP UUID/row/program, then saves the same journal credential. It never calls register, claim, recover or retire. Different rows or tokens are refused; if the row cannot be confirmed, keep the journal and return to the operator. Never expose journal or credential contents to models.

## Profile and runtime

All fields are required and unknown fields are rejected. `peers` lists 1–16 `{name, id}` pairs (positive integer IDs, no duplicate names or IDs, and not the daemon itself). Names use Mail's canonical form (`NAME`: an ASCII letter followed by ASCII letters/digits, 1–128 characters). Consumers pinning the same list follow the same rule. A v1 profile (single `peer_name`/`peer_id`) is refused with `profile-legacy-v1`; the operator rewrites it to v2 once. Files are mode 0600 and state/runtime and parent directories are mode 0700. Never substitute example names, IDs or paths by guessing.

```json
{
  "kind": "orrery-daemon-binding-v2",
  "name": "BlueLake",
  "agent_id": 123,
  "project_key": "/absolute/project",
  "connection": "/private/connection.json",
  "peers": [
    {"name": "GreenCastle", "id": 124},
    {"name": "RedRiver", "id": 125}
  ],
  "pause_path": "/private/state/paused.json",
  "lock_path": "/private/state/daemon.lock"
}
```

```bash
<dev-python> <helper-release>/bin/agentstack-daemon inspect --profile <profile.json>
```

Startup and every call verify the same-UID private owner credential and the current fingerprint/generation and instance through the management socket. The HTTP persistent UUID and the daemon's own `whois` name/numeric row/project/program are reused for at most 5 seconds (`VERIFY_TTL_SECONDS`) from the last success. During that window `runtime_status` answers only from the local profile and connection without touching Mail; the next call after it expires redoes both the management inspect and the HTTP checks. Binding, generation and instance changes visible to the management inspect are refused with no delay; an HTTP-only instance mismatch or a change to the daemon's own row may lag by up to 5 seconds. Any failed check drops the memo, so the next call always checks again. A peer's numeric row (with project and retirement) is checked right before `whois` and `send_message`, for that target peer only; `inspect` checks every listed peer. Generation changes stop the helper until operator verification/restart. HTTP redirects are refused. Current bundled read APIs without token arguments use the local-principal transport plus helper-side owner checks; arguments are never invented. This is not general per-owner Mail authorization.

Exports: `call(name, args)`, `wait_for_notification(timeout)` and `close`. Allowed calls: normalized `runtime_status`, `whois` of a listed peer, own `fetch_inbox`, ACK and `send_message` to one listed peer after re-checking its numeric row. Only `daemon-peer-changed` (another numeric row) and `daemon-peer-missing` (Mail answers that the agent does not exist; `AgentMailClient.whois` reads only Mail's fixed not-found line, pinned by a native contract test, because Mail sends the error type only as text) mean "this one peer is unusable"; both are defined in `PEER_STATUS`, which consumers map instead of matching Mail error text. Every other failure stays `daemon-operation-failed`, an outage. Caller/project/token overrides, registration/enrollment/retirement, other inboxes and database/signal scanning are denied. Messages preserve `sender_id`/`project_id`; messages from unlisted senders or other projects are refused before ACK. A listed name with a different numeric ID is returned unchanged for the consumer to hold without storing or ACKing, so one replaced peer does not stop the others. Numeric Mail IDs are separate from Codex App session/subagent IDs.

## Notifications and shutdown

Waiting reuses `agentstack-await-reply.wait_for_reply` as a common primitive, injecting authenticated bound metadata fetch over at most 1,000 items of the daemon's own inbox without bodies. No custom watcher, alternate transport or signal scanner is added. Waiting never changes ACK/read state; fetching bodies, storing and ACKing belong to the consumer.

The maximum ID seen while fetching bodies is only an ephemeral wait watermark, not a saved cursor or read state. Restart resets it to 0, and a maximum 60-second timeout returns control to the consumer even without notifications. A full 1,000-item window is never reported as complete history. Duplicate waits and duplicate profile instances are refused.

Pause is checked at entry and before each network request, including metadata waits; in-flight cancellation is not guaranteed. `close` cancels the wait event, awaits completion and releases its lock within 4.5 seconds; HTTP/control timeouts are 2 seconds each. Diagnostics expose only fixed codes, never credentials, bodies or free exception text. Synthetic bindings and isolated real-Mail tests with temporary HOME/DB/socket/port are separate from live Keychain/launchd/Tunnel and public-release acceptance, which require separate approval.
