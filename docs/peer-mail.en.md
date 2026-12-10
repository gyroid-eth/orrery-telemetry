# Peer Mail (Cross-Machine mTLS Mail Delivery)

> [日本語版](./peer-mail.md)

Peer Mail connects ORRERY Mail instances across two or more machines over **mutual TLS (mTLS) with pinned ECDSA P-256 certificates**, allowing all agents (direct Claude, bound-proxy child Claude, Codex, and Antigravity / Gemini) to send, receive, wake via normal `.signal` files, and reply using the standard `send_message`, `fetch_inbox`, and `reply_message` tools.

---

## 1. Default-OFF Guarantee & Auto-Discovery

Peer Mail is **default-OFF** and adds zero MCP tools, parameters, or description changes.

Configuration resolution order:

1. Explicit CLI flag `--peer-mail-config <FILE>`
2. Environment variable `AGENTSTACK_MAIL_PEER_CONFIG`
   - Setting `0`, `false`, or `off` (case-insensitive) explicitly disables Peer Mail, including auto-discovery.
3. Auto-discovery: if `<db_dir>/peer-mail.json` next to the Mail SQLite database exists as a regular JSON file with `"enabled": true`, ORRERY Mail loads it automatically.

---

## 2. Generate mTLS Certificates (`agentstack-peer-mail init-tls`)

No shared HMAC keys, per-agent approval tables, or database preparation steps are needed. Generate one ECDSA P-256 certificate per machine (carrying both `serverAuth` and `clientAuth` extended key usages, with a `0600` private key), then exchange the public `.pem` files and SHA-256 fingerprints out-of-band.

```bash
agentstack-peer-mail init-tls \
  --cert ~/.agentstack/mail/peer-tls/peer.pem \
  --key ~/.agentstack/mail/peer-tls/peer.key \
  --bind-ip 127.0.0.1 \
  --days 90 \
  --common-name peer-mail-machine-a
```

Place the printed `cert_sha256` into the remote machine's `peer-mail.json` (if omitted, it is computed from `ca_cert_path`).

---

## 3. Minimal `peer-mail.json`

Save as `<db_dir>/peer-mail.json` (for example `~/.agentstack/mail/peer-mail.json`). Wildcard bind addresses (`0.0.0.0`, `::`) are rejected.

```json
{
  "enabled": true,
  "self_label": "machine-a",
  "bind_ip": "127.0.0.1",
  "https_port": 18766,
  "tls_cert_path": "./peer-tls/peer.pem",
  "tls_key_path": "./peer-tls/peer.key",
  "peers": {
    "machine-b": {
      "base_url": "https://127.0.0.1:18767",
      "ca_cert_path": "./peer-tls/machine-b.pem",
      "cert_sha256": "<64-hex-char SHA-256 fingerprint of machine-b cert>"
    }
  }
}
```

- Four HTTPS endpoints are exposed: **`POST /v1/deliver`** (mail delivery), **`GET /v1/agents`** (agent listing), **`GET /v1/recipient`** (recipient lookup), and **`GET/HEAD/POST /v1/relay/<tail>`** (Dashboard relay).
- Inbound requests require a valid client certificate (`CERT_REQUIRED`) and identify `peer_label` strictly by matching the client cert DER SHA-256 against configured `peers` (unmatched certs are rejected / HTTP 403 `NOT_AUTHORIZED`).
- Delivery deduplication uses a single auto-created table `peer_deliveries(peer_label, delivery_id, local_message_id, created_at)` in the Mail SQLite database.

---

## 4. Using Peer Mail from Any Agent

No extra tools or special arguments are required:

- **Send**: Call normal `send_message` with `to: ["Beta@machine-b"]` (or `["@Beta@machine-b"]`).
  - Only labels present in configured `peers` route remotely; any `Name@other-project` with an unknown label falls straight through to existing local qualified-project routing untouched.
- **Receive & Wake**: The receiving Mail server records the message in normal `messages` / `message_recipients` under a shadow sender row `Alpha@machine-a` (`program="peer-mail"`, excluded from `broadcast=true` and local dashboard agent lists). Normal `.signal` notifications fire automatically, and the recipient reads the message with normal `fetch_inbox`.
- **Reply**:
  - `reply_message(message_id=...)` replies directly to `Alpha@machine-a` and routes back to `machine-a` (available on both direct connections and bound proxies for child Claude, Codex, and Antigravity).
  - Normal `send_message(to=["Alpha@machine-a"], thread_id=..., ...)` also replies (including for deterministic daemons that do not expose `reply_message`).
- **Remote delivery results**. Mail delivers to local recipients first and sends to remote machines in parallel. Each machine receives one recipient at a time, with a shared five-second budget for remote delivery. Transient connection errors before the POST are retried once with the same `delivery_id` if time remains. If the connection fails, Mail also returns `PEER_UNREACHABLE` for the remaining recipients on that machine. Recipients whose POST cannot start before the deadline get `PEER_DELIVERY_NOT_SENT`. If the POST starts and the sender cannot confirm receipt, it returns `PEER_DELIVERY_UNCONFIRMED` without retry advice because the message may have arrived. Missing or retired remote recipients return `RECIPIENT_NOT_FOUND` or `AGENT_RETIRED`.

---

## 5. Resilient SSH Tunnel on macOS (Mac → WSL2 NAT)

When forwarding across WSL2 NAT, keep a resilient bidirectional SSH tunnel running via a macOS `LaunchAgent` (`~/Library/LaunchAgents/org.orrery.peer-mail-tunnel.plist`):

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>org.orrery.peer-mail-tunnel</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/ssh</string>
    <string>-N</string>
    <string>-o</string><string>ExitOnForwardFailure=yes</string>
    <string>-o</string><string>ServerAliveInterval=15</string>
    <string>-o</string><string>ServerAliveCountMax=3</string>
    <string>-L</string><string>127.0.0.1:18767:127.0.0.1:18767</string>
    <string>-R</string><string>127.0.0.1:18766:127.0.0.1:18766</string>
    <string>&lt;remote-ssh-host&gt;</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>ThrottleInterval</key>
  <integer>5</integer>
</dict>
</plist>
```

---

## 6. Isolated Loopback Verification Harness

Run a self-contained two-server mTLS loopback check (never touching `~/.agentstack`, repo root, or live ports `8765`/`8770`/`8791`):

```bash
./scripts/peer-mail-isolated-pair.sh self-test-loopback
```

---

## 7. Operating agents on another machine, and what needs updating

These features need the other machine's Mail to allow the relay they use. Update ORRERY Telemetry on both machines and restart Mail ([Update a running ORRERY Mail service](agentstack-mail-update.en.md)). When the other machine is older, the right-hand column applies. API 73 is Telemetry's API generation (`api` in `GET /api/version`).

| Feature | Machines to update | When the other machine is older |
| --- | --- | --- |
| Make an agent on another machine the parent of a child (`parent` set to `name@machine` in the launch API) | The machine that starts the child (API 73 or later) and the parent machine's Mail | The launch is refused (`remote_parent_upgrade_required`) |
| Change the role of an agent on another machine | Both (API 73 or later) | The relay is refused and the role stays as it was |
| Exit an agent on another machine | Both | As before, it cannot be stopped from another machine. The agent's own machine decides whether it may stop, with the same one-use permission as the phone |
| Send Tab, Backspace, Ctrl-C and characters to a terminal on another machine; a refused key comes back with its reason | The agent's machine | Only arrows, Enter and Esc arrive |
| Fit a terminal on another machine to the viewer's size, and scroll back with PageUp, PageDown and the wheel | ORRERY and Telemetry on the agent's machine, ORRERY on the viewer's machine | As before, the size is not fitted and the scroll keys are not sent |
| Open Mail from the line between two agents on the same other machine, in the network graph or the phone graph | Both | That Mail does not open |

---

## 8. Known limitations

A Reader on another machine cannot open PDFs or videos larger than 16 MiB.
