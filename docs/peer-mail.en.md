# Opt-In Isolated Peer Mail (peer-mail v1)

> [日本語版](./peer-mail.md)

Reference guide for opt-in isolated 1-pair bidirectional Peer Mail connecting two `instance`-scoped ORRERY Mail endpoints over authenticated HTTPS (`--peer-mail-config` or `AGENTSTACK_MAIL_PEER_CONFIG`).

---

## 1. Default-OFF Guarantees

When neither `--peer-mail-config` nor `AGENTSTACK_MAIL_PEER_CONFIG` is set, ORRERY Mail remains **default-OFF** with zero behavioral changes:

- Published MCP tool list, parameter schemas, tool descriptions, and server `instructions`
- Local SQLite tables (`messages`, `message_recipients`, `agents`) and local `fetch_inbox` / `since_id`
- Live local services (ports `8765`, `8770`, `8791` and `~/.agentstack`)

When opted in, startup fails closed unless the normal Mail authentication DB (`AGENTSTACK_MAIL_DATABASE_URL`) and the Peer Mail storage DB share the exact same canonical SQLite file and `mail_instance_id`.

---

## 2. Prerequisites

- Both endpoints must use an **`instance`-scoped** SQLite database.
- `agentstack-peer-mail prepare-db` is purely additive: it installs the 15 `peer_*` tables and 3 `agents` triggers (`trg_peer_agents_retire_revoke`, `trg_peer_agents_forbid_id_update`, `trg_peer_agents_forbid_delete`) without rebuilding the existing `agents` table. `agents.id` non-reuse is enforced by `INTEGER PRIMARY KEY` plus the forbid-delete and forbid-id-update triggers.
- HTTPS ingress must bind to an explicit non-wildcard IP (for example, a private Tailscale IP or `127.0.0.1`; `0.0.0.0` and `::` are rejected).
- TLS 1.2+ with ECDSA P-256 IP-SAN certificate SHA-256 pinning and separate directional HMAC-SHA-256 keys (`a_to_b` and `b_to_a`) must be exchanged out-of-band.
- Receive approval (`approve-receive`) and auto-wake approval (`approve-wake`) are separate. Approved remote ingests emit metadata-only ORRERY Mail `.signal` files (`peer_<id>.signal`, with zero free-form subject or body) into the existing Claude / Codex wake pipeline.

---

## 3. Operator CLI (`agentstack-peer-mail`)

```bash
# 1. Prepare an isolated instance-scope DB (purely additive: installs peer_* tables and agents triggers without rebuilding agents; --init-fresh creates a new DB)
agentstack-peer-mail prepare-db --db <DB> [--init-fresh]

# 2. Generate a self-signed ECDSA P-256 IP-SAN TLS cert and 0600 private key
agentstack-peer-mail init-tls \
  --cert <CERT_PEM> \
  --key <KEY_PEM> \
  --bind-ip <EXPLICIT_IP> \
  --days 30

# 3. Register directional links (both outbound and inbound; default expiry 30d = 2592000s)
agentstack-peer-mail pair-register \
  --db <DB> \
  --peer-id <PAIR_ID> \
  --direction <a_to_b|b_to_a> \
  --role <outbound|inbound> \
  --remote-instance-id <REMOTE_INSTANCE_ID> \
  --remote-label <REMOTE_LABEL> \
  --remote-principal <REMOTE_PRINCIPAL> \
  --key-id <KEY_ID> \
  --key-hex <KEY_HEX> \
  --expires-in 2592000

# 4. Approve inbound receiving for a fixed local agent (requires contact_policy=open)
agentstack-peer-mail approve-receive \
  --db <DB> \
  --peer-id <PAIR_ID> \
  --direction <a_to_b|b_to_a> \
  --agent <LOCAL_AGENT> \
  --contact-policy open

# 5. (Optional) Approve .signal auto-wake for a fixed (remote sender, local target) pair
agentstack-peer-mail approve-wake \
  --db <DB> \
  --peer-id <PAIR_ID> \
  --direction <a_to_b|b_to_a> \
  --source-instance-id <REMOTE_INSTANCE_ID> \
  --source-agent-id <REMOTE_AGENT_ID> \
  --target-agent <LOCAL_AGENT>

# 6. Inspect readiness and registered links
agentstack-peer-mail status --db <DB> [--config <CONFIG_JSON>]

# 7. Immediately revoke a pair/direction (or --wake-only) and clear pending peer_*.signal files
agentstack-peer-mail revoke \
  --db <DB> \
  --peer-id <PAIR_ID> \
  [--direction <a_to_b|b_to_a>] \
  [--config <CONFIG_JSON>]
```

### Opt-In Server Startup

```bash
agentstack-mail --host 127.0.0.1 --port <MCP_PORT> --peer-mail-config <CONFIG_JSON>

# Or configure via the Mail .env file or process environment
AGENTSTACK_MAIL_PEER_CONFIG=<CONFIG_JSON> agentstack-mail --host 127.0.0.1 --port <MCP_PORT>
```

As an alternative to `--peer-mail-config`, you can set `AGENTSTACK_MAIL_PEER_CONFIG=<CONFIG_JSON>` in the Mail `.env` file (`AGENTSTACK_MAIL_ENV_FILE` or the default `~/.agentstack/mail/.env`) or in the process environment (when both are unset, Peer Mail remains default-OFF).

---

## 4. Isolated 1-Pair Verification Runbook (`scripts/peer-mail-isolated-pair.sh`)

> **Safety Guards**: Refuses `~/.agentstack` (descendants and ancestors), the repository root (descendants and ancestors), pre-existing state directories (`init` requires atomic `mkdir`), live ports `8765`, `8770`, and `8791`, and wildcard binds `0.0.0.0` or `::`. `cleanup` requires the harness ownership marker and verifies the target PID command line before signalling.

### A. Single-Machine Loopback Self-Test

```bash
./scripts/peer-mail-isolated-pair.sh self-test-loopback
```

### B. Two-Machine Isolated Pair Verification

Example: `machine-a` (`100.64.0.10` / `AgentAlpha`) and `machine-b` (`100.64.0.20` / `AgentBeta`), isolated MCP port `19765` and HTTPS port `19443`.

```bash
# 1. Initialize a brand-new isolated state dir, DB, and TLS cert on each machine
./scripts/peer-mail-isolated-pair.sh init \
  --state-dir /tmp/peer-mail-a --label machine-a \
  --bind-ip 100.64.0.10 --https-port 19443 --mcp-port 19765 --agent AgentAlpha

./scripts/peer-mail-isolated-pair.sh init \
  --state-dir /tmp/peer-mail-b --label machine-b \
  --bind-ip 100.64.0.20 --https-port 19443 --mcp-port 19765 --agent AgentBeta

# 2. Register bidirectional pair after exchanging cert PEMs, instance_ids, agent_ids, and keys
./scripts/peer-mail-isolated-pair.sh pair \
  --state-dir /tmp/peer-mail-a --peer-id pair-ab \
  --outbound-direction a_to_b --inbound-direction b_to_a \
  --remote-instance-id <MACHINE_B_INSTANCE_ID> --remote-label machine-b \
  --remote-url https://100.64.0.20:19443 --remote-cert /tmp/peer-mail-a/machine-b.pem \
  --remote-principal peer:machine-b --remote-agent-id <AGENT_BETA_ID> \
  --key-id-out K-ab-1 --key-hex-out <KEY_HEX_A_TO_B> \
  --key-id-in K-ba-1 --key-hex-in <KEY_HEX_B_TO_A> \
  --expires-in 2592000 --approve-wake

./scripts/peer-mail-isolated-pair.sh pair \
  --state-dir /tmp/peer-mail-b --peer-id pair-ab \
  --outbound-direction b_to_a --inbound-direction a_to_b \
  --remote-instance-id <MACHINE_A_INSTANCE_ID> --remote-label machine-a \
  --remote-url https://100.64.0.10:19443 --remote-cert /tmp/peer-mail-b/machine-a.pem \
  --remote-principal peer:machine-a --remote-agent-id <AGENT_ALPHA_ID> \
  --key-id-out K-ba-1 --key-hex-out <KEY_HEX_B_TO_A> \
  --key-id-in K-ab-1 --key-hex-in <KEY_HEX_A_TO_B> \
  --expires-in 2592000 --approve-wake

# 3. Start isolated servers on both machines
./scripts/peer-mail-isolated-pair.sh start --state-dir /tmp/peer-mail-a
./scripts/peer-mail-isolated-pair.sh start --state-dir /tmp/peer-mail-b

# 4. Run baseline exchange and all 4 fault verification scenarios
# (1) Address confirmation + duplicate send with the same request-uuid -> only 1 inbox message
./scripts/peer-mail-isolated-pair.sh whois --state-dir /tmp/peer-mail-a --to @AgentBeta@machine-b
./scripts/peer-mail-isolated-pair.sh send --state-dir /tmp/peer-mail-a --to @AgentBeta@machine-b \
  --subject "Pair check" --body "Hello from machine-a" --request-uuid 11111111-1111-4111-8111-111111111111
./scripts/peer-mail-isolated-pair.sh send --state-dir /tmp/peer-mail-a --to @AgentBeta@machine-b \
  --subject "Pair check" --body "Hello from machine-a" --request-uuid 11111111-1111-4111-8111-111111111111
./scripts/peer-mail-isolated-pair.sh inbox --state-dir /tmp/peer-mail-b --include-bodies

# (2) Wrong or unapproved recipient -> rejected with 0 new messages
./scripts/peer-mail-isolated-pair.sh send --state-dir /tmp/peer-mail-a --to @UnknownAgent@machine-b \
  --subject "Rejected" --body "Must fail"

# (3) Receiver restart (stop -> start) mid-flow -> send and reply succeed with no loss or duplicate
./scripts/peer-mail-isolated-pair.sh stop --state-dir /tmp/peer-mail-b
./scripts/peer-mail-isolated-pair.sh start --state-dir /tmp/peer-mail-b
./scripts/peer-mail-isolated-pair.sh reply --state-dir /tmp/peer-mail-b \
  --message-ref '<PEER_MESSAGE_REF>' --body "Reply from machine-b"

# (4) Revoke -> pending wake signals are cleared and subsequent sends are rejected
./scripts/peer-mail-isolated-pair.sh revoke --state-dir /tmp/peer-mail-b --peer-id pair-ab

# 5. Clean up both machines
./scripts/peer-mail-isolated-pair.sh cleanup --state-dir /tmp/peer-mail-a
./scripts/peer-mail-isolated-pair.sh cleanup --state-dir /tmp/peer-mail-b
```

**WSL2 NAT networking note**: Under WSL2's default NAT networking, external machines cannot connect directly to a WSL2 peer over a private-network IP. On WSL2, bind the HTTPS listener to `127.0.0.1` and reach it via an SSH tunnel (`ssh -L`) through the Windows host, or switch WSL2 to mirrored networking. (A macOS peer can bind directly to its Tailscale IP and receive direct connections from WSL.)

---

## 5. Backup Restore and DB Clone Handling

- Restoring or cloning a SQLite DB can reuse an existing `instance_id`, nonce ledger, or delivery ID sequence.
- If a DB is restored from backup, recreate a fresh isolated DB (`prepare-db --init-fresh`) and re-register the pair with fresh keys rather than resuming copied peer state.
- To return to local-only ORRERY Mail, restart `agentstack-mail` without `--peer-mail-config` and with `AGENTSTACK_MAIL_PEER_CONFIG` unset.

---

## 6. Known Limitations

- **Read-only archive export and restore-reinit CLI**: deferred (recreate the isolated DB and re-register the pair after a backup restore).
- **`Delivery unknown` `open`/`closed` tracking and 7-day receipt query window workflows**: deferred (retrying `send_message` with the same `request_uuid` on `Delivery unknown` returns the saved `Delivery unknown` status without double-pushing).
- **Background outbox retry worker**: deferred (direct synchronous push only).
- **Custom 1-slot auto-wake state machine and cross-process locking**: deferred (delegates wake delivery to the existing ORRERY Mail `.signal` pipeline; a same-millisecond concurrent `revoke`/ingest race without cross-process locking is a known limitation).
- **Topology**: single isolated peer pair only (multi-peer meshes and multi-hop relay routing are out of scope).
- **Project deletion paths**: Because `trg_peer_agents_forbid_delete` blocks deleting rows from `agents`, whole-project deletion paths that delete `agents` rows (`session.delete`) will abort while the trigger is installed.
