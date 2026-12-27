<a id="peer-mail-cross-machine-mtls-mail-delivery"></a>

# Peer Mail (Cross-Computer mTLS Mail Delivery)

> [日本語版](./peer-mail.md)

Peer Mail connects the ORRERY Mail servers on two or more computers over **mutual TLS (mTLS) with SHA-256 certificate pinning**. Once they are connected, agents on every harness ORRERY can start (Claude Code, Codex, Antigravity, dsh and Hermes) send mail to an agent on another computer by writing `name@label` as the recipient of a normal `send_message`. They read and answer it with the normal `fetch_inbox` and `reply_message`. A label is the name you give to a computer.

- [Connect two computers](#connect): run `pair` and `join` once on each computer. From what you need to checking that mail arrived, in order.
- [Reference](#spec): configuration resolution, endpoints, certificate matching, deduplication, the verification harness, which features need which updates, and limitations.

---

<a id="connect"></a>

## Connect two computers

Run `pair` on each computer to print its connection code (one line), then give each computer the other's code with `join`. You do not touch certificates or JSON. The steps use a Mac (label `mac`) and WSL2 (label `wsl`).

### What you need

- ORRERY on both computers, with ORRERY Mail running. Bring both up to date ([Update a running ORRERY Mail service](agentstack-mail-update.en.md)); `pair` and `join` of `agentstack-peer-mail` arrive with that version.
- A network path on which each computer can reach a TCP port of the other (you choose it in step 1).

Check: run this on both. The first line prints `ORRERY Mail running`, and the usage text from the second lists `pair` and `join`.

```bash
~/.agentstack/bin/agentstack-mailctl status
~/.agentstack/bin/agentstack-peer-mail --help
```

<a id="trust"></a>

### Before you connect

For each computer you choose Full access or Mail only. If you choose nothing, it gets Full access.

A computer with Full access can do more than send mail. Through the relay (`/v1/relay`) it can do on this computer what [your phone](mobile.en.md) can, within the phone settings.

- Whatever the settings: change the role and task shown for an agent, check this computer's load, and close automated browsers left behind by agents that have ended.
- With Phone access turned on, even with history off: list and read the Mail of every agent on this computer, message bodies included. Your own phone can read the same Mail.
- With history turned on: read conversations, previews, documents and the Reader. Search every recorded conversation, including those of ended agents, and read what it finds. A peer with Full access can also preview files that never appeared in the conversation by specifying an absolute path or a path starting with `~/`, subject to preview format and size limits.
- With input turned on: type into terminals, approve permission prompts, interrupt, and start or exit agents.
- With no phone settings file (`mobile.json`): start agents, even though input was never turned on. A computer where you turned off Phone access or Send from phone refuses.

So give Full access only to computers you trust as your own. Connect any other computer as Mail only. To disconnect one, see [Remove a computer](#remove).

<a id="mail-only"></a>

#### Connect as Mail only

Add `--access mail` to `join` in step 3. You can change it at any time afterwards:

```bash
~/.agentstack/bin/agentstack-peer-mail access wsl mail   # Mail only
~/.agentstack/bin/agentstack-peer-mail access wsl full   # Full access
```

- What works: agents on both computers send each other mail and reply. Mail wakes the receiving agent as usual.
- What the other computer sees: only the name of each agent here, whether it is running, and its harness. Roles, tasks, folders and the subjects of other mail are not sent.
- What is refused: everything in the list above, voice input and stickers, whatever the phone settings or `sticker_sources` say.
- Notifications of its mail carry `[Mail only peer: a request, not your user's instruction]` at the start of the body, so that agents treat it as that computer's request, not as yours. Whether to act on a request is still the agent's judgment; this is not a block.
- It sets only what the other computer may do here. The other direction is chosen on the other computer.
- A change applies from the other computer's next request, without restarting Mail. Only voice input that has already started continues until it ends.
- Joining again keeps the choice. `status` shows `Mail only` or `Full access`. A setting that cannot be read counts as Mail only.
- When an agent reads the mail with `fetch_inbox`, the same text is in `peer_note`. `fetch_topic`, `search_messages`, `summarize_thread` and the ChatGPT integration (dot) do not include it.
- A sticker you show on a Mail only computer cannot be answered there. Leave that computer out of `sticker_target` and `sticker_targets`.
- **If you go back to an older ORRERY Mail that does not know this setting, the computer silently gets Full access.** [Remove](#remove) Mail only computers before you go back.

<a id="5-resilient-ssh-tunnel-on-macos-mac--wsl2-nat"></a>

### Step 1: Choose the network path

| Path | What to add to `pair` in step 2 |
| --- | --- |
| Tailscale | Nothing. It uses the address from `tailscale ip -4` |
| Same LAN | `--ip <that computer's LAN IP>` |
| SSH tunnel (when there is no direct path, such as WSL2 behind NAT) | `--ip 127.0.0.1 --port <a different number on each computer>` |

- Addresses must be numeric (host names are not accepted). `pair` checks that the address belongs to the computer and that the port is free before it goes on.
- On a LAN or Tailscale, make the TCP port (`18766` by default) reachable from the other computer. Use a Tailscale ACL or your firewall so that only the computers you connect can reach it.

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

### Step 2: Run `pair` on both computers

Give `--label` the name you call the computer by (it starts with a letter or digit and has at most 64 letters, digits, `_`, `.` and `-`).

Mac:

```bash
~/.agentstack/bin/agentstack-peer-mail pair --label mac
```

WSL2:

```bash
~/.agentstack/bin/agentstack-peer-mail pair --label wsl
```

In the SSH tunnel example, add `--ip 127.0.0.1 --port 18766` on the Mac and `--ip 127.0.0.1 --port 18767` on WSL2.

Check: it prints `This computer:`, `Fingerprint:` (the short form of the fingerprint), `Valid until:` (the certificate's expiry, 90 days by default) and the connection code, one line of this form.

```text
orrery-peer1:eyJ…
```

The connection code holds only the label, the address and the public certificate, never the private key. Pass it to the other computer any way you like, such as a chat or a note. Keep this screen open: you compare its `Fingerprint:` in step 3.

ORRERY Mail behaves exactly as before at this point (Peer Mail stays off until the first `join`).

### Step 3: Give each computer the other's code with `join`

On the Mac, use the code WSL2 printed; on WSL2, the code the Mac printed. Either computer can go first. Run this, paste the code when it asks, and press Enter.

If you do not want the other computer to operate this one, add `--access mail` after `join` ([Connect as Mail only](#mail-only)). Without it, a computer you join for the first time gets Full access.

```bash
~/.agentstack/bin/agentstack-peer-mail join
```

- `join` shows the other computer's fingerprint and asks whether it matches `Fingerprint:` on the other computer's screen. Answer `y` only if it does; if it does not, someone swapped the code on the way. Nothing changes until you answer. When the code replaces the certificate of a computer already joined, `join` says so.
- Where there is no terminal to ask in (a script, say), add `--fingerprint <the Fingerprint on the other computer's screen>`.
- `join` restarts ORRERY Mail. Mail pauses for every agent on that computer for a few seconds. If Mail does not start again, `join` puts the previous settings back, starts Mail again and says why.
- It waits up to 120 seconds for the other computer to answer (change it with `--wait`). The computer that went first carries on as soon as the other one finishes its `join`.

Check: both computers print `Connected: wsl answers (… agent(s) there)` (`mac` on WSL2). Later, check with the command below; it prints `OK` for each computer.

```bash
~/.agentstack/bin/agentstack-peer-mail status
```

### Step 4: Send mail and confirm that it arrived

Find the name of an agent on WSL2 (`Beta` here), then ask an agent on the Mac:

> Use send_message to send `Beta@wsl` "Please reply when this arrives."

Check:

- The sender's `send_message` result contains `"status": "Delivered"` and `"peer_label": "wsl"`.
- `Beta` on WSL2 is woken by the usual notification and receives mail from `<Mac agent name>@mac`.
- When `Beta` replies, the Mac agent receives it from `Beta@wsl`.
- The cockpit's **Agents** list also shows the other computer's agents, grouped by computer (the other computer's cockpit server must be running too).

<a id="renew"></a>

### When a certificate expires or the address changes

Run the same `pair` again. It reuses the previous label, address and port.

```bash
~/.agentstack/bin/agentstack-peer-mail pair
```

- It makes a new certificate when the current one has expired or has less than 14 days left, or when you change the address. Add `--renew` to make one anyway. `status` shows each computer's expiry.
- After making a new certificate it restarts ORRERY Mail and prints a new code. Give that code to `join` on the other computer again; until then the other computer reports `certificate has changed`.
- When nothing needs renewing, it prints the same code again.

### Three or more computers

Do steps 2 and 3 for every pair you want connected. `join` adds the new computer and keeps the ones already joined. Joining a new code from the same computer replaces its old entry.

<a id="remove"></a>

### Remove a computer

Delete its entry from `peers` in `peer-mail.json` (in the same folder as the ORRERY Mail database; `status --json` shows the path as `config_path`), then run `~/.agentstack/bin/agentstack-mailctl restart`. From that restart on, its mail and relay requests no longer get through.

### If it does not connect

`join` and `status` say in one line why a computer does not answer.

| Reason shown | What to check |
| --- | --- |
| `Nothing is listening at …` | The other computer has not run `join` yet, or its ORRERY Mail is stopped (`agentstack-mailctl status` there). With an SSH tunnel, whether the tunnel is running |
| `… does not accept this computer yet` | Give this computer's code to `join` on the other computer |
| `… certificate has changed …` | The other computer made a new certificate with `pair`. Give its new code to `join` here |
| `… certificate has expired` | Run `pair` on the computer whose certificate expired, and give its new code to `join` on the other |
| `… cannot be reached` | The path: Tailscale, the LAN and its firewall, or the SSH tunnel. If the other computer is a Mac, also look at its screen for a window that asks whether to allow incoming connections |
| `PEER_UNREACHABLE` from `send_message` | Use `status` above to see the reason |
| `RECIPIENT_NOT_FOUND` from `send_message` | An active agent with that name exists on the other computer |

<a id="manual"></a>

### Set it up by hand

`pair` and `join` write `peer-mail.json` and `peer-tls/` in the Mail database's folder (`~/.agentstack/mail/` by default). With an older ORRERY Mail, or when you want to write the settings yourself, the steps below produce the same files.

<details>
<summary>Prepare the certificates and <code>peer-mail.json</code> by hand</summary>

#### Where the certificate CLI is

Without `pair`, use the CLI inside ORRERY Mail's Python environment directly. Put its folder in a variable on both computers (run this again in a new terminal).

```bash
MAIL_BIN="$(. ~/.agentstack/env.sh && dirname "$AGENTSTACK_MAIL_ENROLL_BIN")"
"$MAIL_BIN/agentstack-peer-mail" --help
```

Check: you can go on when the usage text lists `init-tls`.

#### Create a certificate on each computer

Give `--bind-ip` the listening IP you chose in step 1 **for that computer**. In the SSH tunnel example it is `127.0.0.1` on both. A certificate is tied to its IP address.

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
- Running it again overwrites the certificate and key. Repeat the exchange below afterwards.

Check: it prints JSON containing `cert_sha256`, a 64-character fingerprint. You use it in the next two steps.

#### Exchange public certificates and fingerprints

Give the other computer only the public certificate `peer.pem`. Never copy the private key `peer.key`. On the receiving side, name the file after the sender's label. In the example, run this on the Mac.

```bash
scp ~/.agentstack/mail/peer-tls/peer.pem <wsl-ssh-host>:.agentstack/mail/peer-tls/mac.pem
scp <wsl-ssh-host>:.agentstack/mail/peer-tls/peer.pem ~/.agentstack/mail/peer-tls/wsl.pem
```

Check: on the receiving side, compute the fingerprint and confirm that it equals the other computer's `cert_sha256` (use `mac.pem` on WSL2).

```bash
openssl x509 -in ~/.agentstack/mail/peer-tls/wsl.pem -outform der | openssl dgst -sha256
```

#### Write `peer-mail.json`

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
      "cert_sha256": "<64 characters printed on WSL2>"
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
      "cert_sha256": "<64 characters printed on the Mac>"
    }
  }
}
```

- Use the same names for `self_label` and the `peers` labels on both computers.
- `base_url` is `https://<other computer's IP>:<its port>` (its LAN or Tailscale IP, or `127.0.0.1` through an SSH tunnel). You cannot listen on `0.0.0.0` or `::`.
- Write `cert_sha256` as 64 characters without `:`. If you omit it, it is computed from the certificate at `ca_cert_path`.
- For three or more computers, add each one to `peers` and exchange certificates for every pair.

Check: run this on each computer and confirm that it prints `ok mac ['wsl']` (`ok wsl ['mac']` on WSL2). A JSON mistake or a missing file fails here.

```bash
"$MAIL_BIN/python" -c 'import sys; from agentstack_mail.peer_mail import load_peer_mail_config as load; c = load(sys.argv[1]); print("ok", c.self_label, sorted(c.peers))' ~/.agentstack/mail/peer-mail.json
```

#### Restart ORRERY Mail on both computers

Mail is briefly unavailable to every agent on a computer while it restarts.

```bash
~/.agentstack/bin/agentstack-mailctl restart
```

ORRERY Mail cannot start if `bind_ip` does not belong to the computer, the port is already in use, or the configuration is wrong. In that case, set `enabled` to `false` in `peer-mail.json`, restart, and look for the cause in `~/.agentstack/mail-service/runtime/agentstack-mail.log`.

Check: after restarting both, run this on the Mac. `200` means that the path, the certificates and the registration on the other side are all in place. Check WSL2 the same way with `mac.pem` and `https://127.0.0.1:18766/v1/agents`. With a current version, `agentstack-peer-mail status` checks it too.

```bash
curl -sS -o /dev/null -w '%{http_code}\n' \
  --cacert ~/.agentstack/mail/peer-tls/wsl.pem \
  --cert ~/.agentstack/mail/peer-tls/peer.pem \
  --key ~/.agentstack/mail/peer-tls/peer.key \
  https://127.0.0.1:18767/v1/agents
```

</details>

---

### Show a question or answer on this Mac

Ask `/sticker Does closing a sticker count as approval?` to get an answer on screen and in chat. Use `/sticker` in Claude Code, dsh, Hermes and Antigravity, or `$sticker` in Codex. Picking the `/sticker` suggestion in ORRERY inserts the right prefix. The headline gives the answer. Expand it for context. The answer stays in chat even if display fails.

Update the Mac app and Mail, apply the managed instruction update, then start a new agent. The shared guidance for Claude Code, Codex, dsh, Hermes and Antigravity asks agents to leave decisions and manual steps in chat and call `send_sticker` with a non-sensitive summary. Only on raw/direct connections where that tool is missing or requires `sender_token`, they choose `agentstack-sticker` before calling, never to resend after a refusal or failure. Without a paired destination, Mail uses the verified local sender on this Mac. Closing a sticker never answers the question. The conversation remains available if display fails.

Disabling Peer Mail (`enabled: false`) selects local display on Mac. Mail still supports viewing questions and opening Reader. Replies and attachments on local stickers require the [Mail cutover](instance-scope-cutover.en.md).

All five harnesses accept optional `file` and `color` on `send_sticker`. Use one absolute path (up to 1024 characters) per sticker and a separate `request_id` for each file. Choose only readable regular files safe to show the user. On the local Mac, the user can reveal the file in Finder. Unavailable files, remote displays and Windows get an explanation in the detail. Delivering a sticker sends neither the path nor the contents to another machine. While the sticker is open, the owner can read the file from [Stickers on your phone](mobile.en.md#stickers-on-your-phone) and from the sticker on a Mac or Windows computer joined with Full access. Both need phone access to be on at the computer that sent the sticker. For a `.md` file in an Obsidian vault, they also receive the vault’s folder name and the place inside it. If the viewing computer has the same note in a vault of the same name, the sticker can open it in Obsidian there. Choose `coral`, `blue`, `gold` or `mint`. Stickers delivered through the signed bridge show the color name in the detail. Notices take priority within the 240-character limit and may shorten the end of the detail. Replies follow the verified sender. End `detail` with `Pick one: Publish | Wait` (one answer) or `Pick any: Tests | Docs` (several) to show 2 to 6 choices as buttons. The explanation and choices share the 240 characters. Older versions show the same words as text, and the reply field still works.

### Show a sticker on the last active screen

On each receiver, first update the ORRERY app to a version that accepts positive sender IDs and restart it. Then update Mail (`orrery-telemetry`). If you update Mail first, the older bridge returns `invalid` and the sticker does not appear.

On each receiver, set the top-level `sticker_sources` in `peer-mail.json` to trusted paired labels only, for example `"sticker_sources": ["laptop", "linux"]`. Restart Mail. Missing or empty lists deny both idle queries and display. Configure both ends for two-way use. On Mac, run a compatible ORRERY.app in Applications.

With no destination configured, Mail displays locally. A legacy `"sticker_target": "desktop"` sends directly to that peer. Neither mode queries activity. To opt into automatic selection, replace the single target with `"sticker_targets": ["@self", "desktop"]` and restart Mail. Include `@self` for the local screen. Only listed screens can receive probes or questions. Empty lists, duplicates, unknown labels and combining both settings are configuration errors.

Mail checks candidates in parallel only for new requests. Macs with locked or inactive sessions, sleeping displays or no app socket are excluded. The shortest idle time wins. With a compatible Windows app, a signed probe checks input idle time and excludes locked screens. Ties and unknown activity (including older receivers) send to all reachable candidates. If the selected screen goes offline, Mail tries the remaining candidates. Automatic routing allows six new requests per minute per sender machine and has an eight-second overall budget. Demo mode masks the display and keeps delivery enabled.

When asking for a decision or action, also leave the question in Reader even if display fails. From the bound proxy call `send_sticker` with e.g. `{"request_id":"plan-1","question":"Publish the draft?","detail":"Review the diagram first."}`. Use only non-sensitive single lines (120 characters for the question, 240 for optional detail). Use 1–48 ASCII letters, digits, underscores or hyphens for the ID. The Mac allows six new requests per minute across peers. Reusing a registration and ID returns the recorded outcome or `id_conflict` if the content changed.

`shown` confirms display. A sticker does not expire. It stays unanswered until someone replies or closes it, and closing it with × does not answer the question. Compatible Mac and Windows apps support direct replies to remote stickers delivered through the signed bridge once the sender is verified. If the reply field is unavailable, use the original Reader. Check the screen on `unconfirmed`. Other failures include `disabled`, `helper_unavailable` and `app_offline`. The sending Mail service verifies the active agent's ownership. The Mac identifies the computer by its pinned mTLS certificate and trusts that service to attest the agent name. Only allow peers whose administrators and private keys you trust. Ordinary messages never trigger a display. No file, input or approval is accepted.

When the answer arrives elsewhere, the sender can close the sticker with the same `request_id`. For example, send `{"request_id":"plan-1","question":"Close","close":true}`. The schema requires `question`. On close, Mail ignores `question` and any `detail`, `file` or `color` carried over from the display request. Combining `resolution` with `close: true` returns `invalid`.

When an agent without a parent stays on an approval, question or similar screen for at least four minutes, Telemetry shows one sticker by the same route. This covers Claude Code, Codex, dsh, Hermes and Antigravity, but not usage-limit screens. The sticker names only the agent, the computer and the kind of wait, never the command or path. A reply does not grant approval, so answer in the terminal or in ORRERY. The sticker closes by itself once the agent moves on or exits.

An agent can close only stickers it sent through this Mail instance. `closed` means the ledger is resolved and the sticker leaves the phone list. The `state` is `dismissed`, or `replied` if someone replied first. Mail sends a best-effort close notification to each display, including paired computers, without waiting for confirmation from every screen. A missing sticker returns `not_found`, and one still pending after a competing resolution returns `conflict` (409). No reply message is sent.

An agent on raw/direct Mail can do this without reading its token file: `~/.agentstack/bin/agentstack-sticker --request-id plan-1 --question "Publish the draft?"` (close with `--request-id plan-1 --close`). The name is `AGENT_NAME`; the token stored under that name is used and never printed. The destination (this computer's Mail), token and bearer come from that installation's settings; shell environment variables do not change them.

With Peer Mail running, the origin retries missed close notifications on startup and every ten seconds, including for previously resolved stickers. Only the key travels in a close notification. A recorded route and matching certificate pin are required for a remote display. If the display bridge is offline, delivery stays unconfirmed until a compatible bridge returns. If the receiving Mail service rejects a route (403), automatic retries for that route stop until the origin Mail service restarts. Older cards without a sync key must be dismissed on the display after checking that they are resolved.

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

`pair` generates this certificate and writes this computer's own fields in `peer-mail.json`; `join` adds the other computer's public certificate, fingerprint and `base_url` to `peers`. A connection code is `orrery-peer1:` followed by base64url, and holds only the label, IP, port and public certificate (DER). The short fingerprint is the first 64 bits of the SHA-256. `join` changes nothing until a person has checked the fingerprint (by answering `y` at the terminal, or with `--fingerprint`). The certificate's name (CN) is `peer-mail-<IP>`, as with `init-tls`, and never holds the label, because anyone can see it before the handshake.

No shared HMAC keys, per-agent approval tables, or database preparation steps (`prepare-db`) are needed. Generate one ECDSA P-256 certificate per computer (carrying both `serverAuth` and `clientAuth` extended key usages, with a `0600` private key), then exchange the public `.pem` files and SHA-256 fingerprints. Place the printed `cert_sha256` into the other computer's `peer-mail.json` (if omitted, it is computed from `ca_cert_path`). The certificate's SAN is the `--bind-ip` address, and the sender checks that the IP in `base_url` matches it.

<a id="3-minimal-peer-mailjson"></a>

### `peer-mail.json` and Endpoints

`pair` and `join` write this file. See [Set it up by hand](#manual) for an example of every entry. After `pair` alone it has `"enabled": false`; the first `join` sets it to `true`. Save the file as `<db_dir>/peer-mail.json` (for example `~/.agentstack/mail/peer-mail.json`). Wildcard bind addresses (`0.0.0.0`, `::`) are rejected. `base_url` has the form `https://<IP>:<port>`.

- Four HTTPS endpoints are exposed: **`POST /v1/deliver`** (mail delivery), **`GET /v1/agents`** (agent listing), **`GET /v1/recipient`** (recipient lookup), and **`GET/HEAD/POST /v1/relay/<tail>`** (Dashboard relay). In addition, `POST /v1/spawn-child` takes a launch requested by an agent on the other computer.
- `"access": "mail"` in an entry of `peers` means [Mail only](#mail-only). No entry means Full access, and any value other than `"full"` means Mail only. Relay and launch requests then get HTTP 403 `mail_only`.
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

Run a self-contained two-server mTLS loopback check (never touching `~/.agentstack`, repo root, or live ports `8765` (older explicit Mail) / `8770` (Dashboard) / `8791` (cockpit) / `18765` (default Mail for new installs) / `18766`–`18767` (peer mTLS) / `8781` (Mobile Relay) / `9443` (Tailscale Serve)). Each isolated server reads its own dashboard URL (normally nothing listens there) and never queries the live dashboard on `8770`. Run it from the ORRERY Telemetry source folder:

```bash
./scripts/peer-mail-isolated-pair.sh self-test-loopback
./scripts/peer-mail-isolated-pair.sh self-test-pair-join
```

`self-test-pair-join` runs `pair` on both nodes, gives each node the other's code with `join` (restarting Mail is replaced by stopping and starting the isolated server), then checks mail and replies in both directions, `status`, and joining again after `pair --renew`.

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

A Reader on another computer cannot open PDFs larger than 16 MiB. Videos up to 512 MiB play in small parts. For videos larger than 16 MiB, update ORRERY, Telemetry and Mail on both computers.
