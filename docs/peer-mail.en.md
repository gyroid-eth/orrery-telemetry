<a id="peer-mail-cross-machine-mtls-mail-delivery"></a>

# Peer Mail (Cross-Computer mTLS Mail Delivery)

> [日本語版](./peer-mail.md)

Peer Mail connects the ORRERY Mail servers on two or more computers over **mutual TLS (mTLS) with SHA-256 certificate pinning**. Once they are connected, agents on every harness ORRERY can start (Claude Code, Codex, Antigravity, dsh and Hermes) send mail to an agent on another computer by writing `name@label` as the recipient of a normal `send_message`. They read and answer it with the normal `fetch_inbox` and `reply_message`. A label is the name you give to a computer.

- [Connect two computers](#connect): from what you need to checking that mail arrived, in order.
- [Reference](#spec): configuration resolution, endpoints, certificate matching, deduplication, the verification harness, which features need which updates, and limitations.

---

<a id="connect"></a>

## Connect two computers

The steps use a Mac (label `mac`) and WSL2 (label `wsl`) joined by an SSH tunnel. On the same LAN or over Tailscale, substitute the IP addresses.

Neither the installer nor the cockpit has an action for registering another computer. You create the certificates and write `peer-mail.json` by hand.

### What you need

- ORRERY on both computers, with ORRERY Mail running. Bring both up to date ([Update a running ORRERY Mail service](agentstack-mail-update.en.md)).
- A network path on which each computer can reach a TCP port of the other (you choose it in step 1).

Check: run this on both and confirm that it prints `ORRERY Mail running`.

```bash
~/.agentstack/bin/agentstack-mailctl status
```

`agentstack-peer-mail`, which creates the certificates, is not on `PATH`; it is inside ORRERY Mail's Python environment. The steps below use it, so put its folder in a variable on both computers (run this again in a new terminal).

```bash
MAIL_BIN="$(. ~/.agentstack/env.sh && dirname "$AGENTSTACK_MAIL_ENROLL_BIN")"
"$MAIL_BIN/agentstack-peer-mail" --help
```

Check: you can go on when the usage text lists `init-tls`.

<a id="5-resilient-ssh-tunnel-on-macos-mac--wsl2-nat"></a>

### Step 1: Choose the network path

Decide the IP address and port each computer listens on. Addresses must be numeric (host names are not accepted).

| Path | Listening IP of each computer (`bind_ip`) | Address the other computer connects to (`base_url`) |
| --- | --- | --- |
| Same LAN | That computer's LAN IP | `https://<other computer's LAN IP>:<port>` |
| Tailscale | That computer's Tailscale IP (`tailscale ip -4`) | `https://<other computer's Tailscale IP>:<port>` |
| SSH tunnel (when there is no direct path, such as WSL2 behind NAT) | `127.0.0.1` | `https://127.0.0.1:<other computer's port>` |

- On a LAN or Tailscale, make the TCP port (`18766` in the examples) reachable from the other computer, and open it in your firewall if you use one. You cannot listen on `0.0.0.0` or `::`.
- A certificate is tied to its IP address. If the address changes, start again from step 2.

For an SSH tunnel, first make sure you can `ssh` from the Mac into WSL2 (setting that up is outside this document), then run this on the Mac. The Mac's `18766` and WSL2's `18767` become reachable from each other. Keep the command running while you are connected.

```bash
ssh -N -o ExitOnForwardFailure=yes \
  -L 127.0.0.1:18767:127.0.0.1:18767 \
  -R 127.0.0.1:18766:127.0.0.1:18766 \
  <wsl-ssh-host>
```

Check: in another terminal on the Mac, run `lsof -nP -iTCP:18767 -sTCP:LISTEN`. If it lists `ssh`, the tunnel is open.

<details>
<summary>Keep the tunnel running on macOS (LaunchAgent)</summary>

Create `~/Library/LaunchAgents/org.orrery.peer-mail-tunnel.plist`. `<remote-ssh-host>` must be a destination you can log in to without typing a passphrase.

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

Stop the `ssh` you started by hand, then load it.

```bash
launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/org.orrery.peer-mail-tunnel.plist
```

Check: the `lsof` command above lists `ssh`.

</details>

### Step 2: Create a certificate on each computer

Give `--bind-ip` the listening IP you chose in step 1 **for that computer**. In the SSH tunnel example it is `127.0.0.1` on both.

```bash
"$MAIL_BIN/agentstack-peer-mail" init-tls \
  --cert ~/.agentstack/mail/peer-tls/peer.pem \
  --key ~/.agentstack/mail/peer-tls/peer.key \
  --bind-ip 127.0.0.1 \
  --days 90 \
  --common-name peer-mail-mac
```

- On WSL2, use `--common-name peer-mail-wsl`.
- `--days` sets the validity period (default 90, at most 3650). Mail stops arriving once the certificate expires.
- Running it again overwrites the certificate and key. Repeat the exchange in step 3 afterwards.

Check: it prints JSON containing `cert_sha256`, a 64-character fingerprint. You use it in steps 3 and 4.

### Step 3: Exchange public certificates and fingerprints

Give the other computer only the public certificate `peer.pem`. Never copy the private key `peer.key`. On the receiving side, name the file after the sender's label. In the example, run this on the Mac.

```bash
scp ~/.agentstack/mail/peer-tls/peer.pem <wsl-ssh-host>:.agentstack/mail/peer-tls/mac.pem
scp <wsl-ssh-host>:.agentstack/mail/peer-tls/peer.pem ~/.agentstack/mail/peer-tls/wsl.pem
```

Check: on the receiving side, compute the fingerprint and confirm that it equals the `cert_sha256` the other computer printed in step 2 (use `mac.pem` on WSL2).

```bash
openssl x509 -in ~/.agentstack/mail/peer-tls/wsl.pem -outform der | openssl dgst -sha256
```

### Step 4: Write `peer-mail.json`

Create `~/.agentstack/mail/peer-mail.json` on both computers (if you moved the Mail database, put it in the database's folder).

Mac:

```json
{
  "enabled": true,
  "self_label": "mac",
  "bind_ip": "127.0.0.1",
  "https_port": 18766,
  "tls_cert_path": "./peer-tls/peer.pem",
  "tls_key_path": "./peer-tls/peer.key",
  "peers": {
    "wsl": {
      "base_url": "https://127.0.0.1:18767",
      "ca_cert_path": "./peer-tls/wsl.pem",
      "cert_sha256": "<64 characters printed by step 2 on WSL2>"
    }
  }
}
```

WSL2:

```json
{
  "enabled": true,
  "self_label": "wsl",
  "bind_ip": "127.0.0.1",
  "https_port": 18767,
  "tls_cert_path": "./peer-tls/peer.pem",
  "tls_key_path": "./peer-tls/peer.key",
  "peers": {
    "mac": {
      "base_url": "https://127.0.0.1:18766",
      "ca_cert_path": "./peer-tls/mac.pem",
      "cert_sha256": "<64 characters printed by step 2 on the Mac>"
    }
  }
}
```

- Use the same names for `self_label` and the `peers` labels on both computers. A label starts with a letter or digit and has at most 64 letters, digits, `_`, `.` and `-`.
- Write `cert_sha256` as 64 characters without `:`. If you omit it, it is computed from the certificate at `ca_cert_path`.
- For three or more computers, add each one to `peers` and exchange certificates for every pair.

Check: run this on each computer and confirm that it prints `ok mac ['wsl']` (`ok wsl ['mac']` on WSL2). A JSON mistake or a missing file fails here.

```bash
"$MAIL_BIN/python" -c 'import sys; from agentstack_mail.peer_mail import load_peer_mail_config as load; c = load(sys.argv[1]); print("ok", c.self_label, sorted(c.peers))' ~/.agentstack/mail/peer-mail.json
```

### Step 5: Restart ORRERY Mail on both computers

Mail is briefly unavailable to every agent on a computer while it restarts.

```bash
~/.agentstack/bin/agentstack-mailctl restart
```

ORRERY Mail cannot start if `bind_ip` does not belong to the computer, the port is already in use, or the configuration is wrong. In that case, set `enabled` to `false` in `peer-mail.json`, restart, and look for the cause in `~/.agentstack/mail-service/runtime/agentstack-mail.log`.

Check: after restarting both, run this on the Mac. `200` means that the path, the certificates and the registration on the other side are all in place.

```bash
curl -sS -o /dev/null -w '%{http_code}\n' \
  --cacert ~/.agentstack/mail/peer-tls/wsl.pem \
  --cert ~/.agentstack/mail/peer-tls/peer.pem \
  --key ~/.agentstack/mail/peer-tls/peer.key \
  https://127.0.0.1:18767/v1/agents
```

Check WSL2 the same way with `mac.pem` and `https://127.0.0.1:18766/v1/agents`.

### Step 6: Send mail and confirm that it arrived

Find the name of an agent on WSL2 (`Beta` here), then ask an agent on the Mac:

> Use send_message to send `Beta@wsl` "Please reply when this arrives."

Check:

- The sender's `send_message` result contains `"status": "Delivered"` and `"peer_label": "wsl"`.
- `Beta` on WSL2 is woken by the usual notification and receives mail from `<Mac agent name>@mac`.
- When `Beta` replies, the Mac agent receives it from `Beta@wsl`.
- The cockpit's **Agents** list also shows the other computer's agents, grouped by computer (the other computer's cockpit server must be running too).

### If it does not connect

| What you see | What to check |
| --- | --- |
| `PEER_UNREACHABLE` | The other computer is on, the path works (tunnel, firewall, port), and its ORRERY Mail is running |
| `RECIPIENT_NOT_FOUND` | An active agent with that name exists on the other computer |
| The `curl` in step 5 fails | The path, the `peer.pem` exchange, both `peer-mail.json` files, and the certificates' expiry and IP addresses |

---

<a id="spec"></a>

## Reference

<a id="1-default-off-guarantee--auto-discovery"></a>

### Default-OFF Guarantee & Auto-Discovery

Peer Mail is **default-OFF** and adds zero MCP tools, parameters, or description changes.

Configuration resolution order:

1. Explicit CLI flag `--peer-mail-config <FILE>`
2. Environment variable `AGENTSTACK_MAIL_PEER_CONFIG`
   - Setting `0`, `false`, or `off` (case-insensitive) explicitly disables Peer Mail, including auto-discovery.
3. Auto-discovery: if `<db_dir>/peer-mail.json` next to the Mail SQLite database exists as a regular JSON file with `"enabled": true`, ORRERY Mail loads it automatically.

<a id="2-generate-mtls-certificates-agentstack-peer-mail-init-tls"></a>

### mTLS Certificates (`agentstack-peer-mail init-tls`)

No shared HMAC keys, per-agent approval tables, or database preparation steps (`prepare-db`) are needed. Generate one ECDSA P-256 certificate per computer (carrying both `serverAuth` and `clientAuth` extended key usages, with a `0600` private key), then exchange the public `.pem` files and SHA-256 fingerprints. Place the printed `cert_sha256` into the other computer's `peer-mail.json` (if omitted, it is computed from `ca_cert_path`). The certificate's SAN is the `--bind-ip` address, and the sender checks that the IP in `base_url` matches it.

<a id="3-minimal-peer-mailjson"></a>

### `peer-mail.json` and Endpoints

See [step 4](#connect) for an example of every entry. Save the file as `<db_dir>/peer-mail.json` (for example `~/.agentstack/mail/peer-mail.json`). Wildcard bind addresses (`0.0.0.0`, `::`) are rejected. `base_url` has the form `https://<IP>:<port>`.

- Four HTTPS endpoints are exposed: **`POST /v1/deliver`** (mail delivery), **`GET /v1/agents`** (agent listing), **`GET /v1/recipient`** (recipient lookup), and **`GET/HEAD/POST /v1/relay/<tail>`** (Dashboard relay).
- Inbound requests require a valid client certificate (`CERT_REQUIRED`) and identify `peer_label` strictly by matching the client cert DER SHA-256 against configured `peers`. A certificate that does not chain to a configured peer certificate (or no certificate) fails the TLS handshake, with no HTTP response. HTTP 403 `NOT_AUTHORIZED` is returned only for a certificate that chains to a configured peer certificate but whose SHA-256 does not match.
- Delivery deduplication uses a single auto-created table `peer_deliveries(peer_label, delivery_id, local_message_id, created_at)` in the Mail SQLite database.

<a id="4-using-peer-mail-from-any-agent"></a>

### Using Peer Mail from Any Agent

No extra tools or special arguments are required:

- **Send**: Call normal `send_message` with `to: ["Beta@wsl"]` (or `["@Beta@wsl"]`).
  - Only labels present in configured `peers` route remotely; any `Name@other-project` with an unknown label falls straight through to existing local qualified-project routing untouched.
- **Receive & Wake**: The receiving Mail server records the message in normal `messages` / `message_recipients` under a shadow sender row `Alpha@mac` (`program="peer-mail"`, excluded from `broadcast=true` and local dashboard agent lists). Normal `.signal` notifications fire automatically, and the recipient reads the message with normal `fetch_inbox`.
- **Reply**:
  - `reply_message(message_id=...)` replies directly to `Alpha@mac` and routes back to `mac`. `reply_message` is available to directly connected agents and to agents that use the bound proxy (child Claude, Codex, Antigravity, dsh and Hermes).
  - Normal `send_message(to=["Alpha@mac"], thread_id=..., ...)` also replies (including for deterministic daemons that do not expose `reply_message`).
- **Remote delivery results**. Mail delivers to local recipients first and sends to remote computers in parallel. Each computer receives one recipient at a time, with a shared five-second budget for remote delivery. Transient connection errors before the POST are retried once with the same `delivery_id` if time remains. If the connection fails, Mail also returns `PEER_UNREACHABLE` for the remaining recipients on that computer. Recipients whose POST cannot start before the deadline get `PEER_DELIVERY_NOT_SENT`. If the POST starts and the sender cannot confirm receipt, it returns `PEER_DELIVERY_UNCONFIRMED` without retry advice because the message may have arrived. Missing or retired remote recipients return `RECIPIENT_NOT_FOUND` or `AGENT_RETIRED`.

<a id="6-isolated-loopback-verification-harness"></a>

### Isolated Loopback Verification Harness

Run a self-contained two-server mTLS loopback check (never touching `~/.agentstack`, repo root, or live ports `8765`/`8770`/`8791`). Run it from the ORRERY Telemetry source folder:

```bash
./scripts/peer-mail-isolated-pair.sh self-test-loopback
```

<a id="7-operating-agents-on-another-machine-and-what-needs-updating"></a>

### Operating agents on another computer, and what needs updating

These features need the other computer's Mail to allow the relay they use. Update ORRERY Telemetry on both computers to a version that includes the feature, and restart Mail ([Update a running ORRERY Mail service](agentstack-mail-update.en.md)). When the other computer is older, the right-hand column applies.

| Feature | Computers to update | When the other computer is older |
| --- | --- | --- |
| Make an agent on another computer the parent of a child (`parent` set to `name@computer` in the launch API) | The computer that starts the child and the parent computer's Mail | The launch is refused (`remote_parent_upgrade_required`) |
| Change the role of an agent on another computer | Both | The relay is refused and the role stays as it was |
| Exit an agent on another computer | Both | As before, it cannot be stopped from another computer. The agent's own computer decides whether it may stop, with the same one-use permission as the phone |
| Send Tab, Backspace, Ctrl-C and characters to a terminal on another computer; a refused key comes back with its reason | The agent's computer | Only arrows, Enter and Esc arrive |
| Fit a terminal on another computer to the viewer's size, and scroll back with PageUp, PageDown and the wheel | ORRERY and Telemetry on the agent's computer, ORRERY on the viewer's computer | As before, the size is not fitted and the scroll keys are not sent |
| Open Mail from the line between two agents on the same other computer, in the network graph or the phone graph | Both | That Mail does not open |

<a id="8-known-limitations"></a>

### Known limitations

A Reader on another computer cannot open PDFs or videos larger than 16 MiB.
