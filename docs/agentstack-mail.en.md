# ORRERY Mail extraction

> 日本語版: [agentstack-mail.md](agentstack-mail.md)

ORRERY Mail is the public installer's coordination service. It
is developed inside this repository as a logically isolated package;
repository extraction remains deferred until the versioned contract and
independent export/test gates are stable.

The implementation is maintained in `packages/agentstack_mail`; its provenance
snapshot remains an audit input rather than a runtime dependency.

The default endpoint is `http://127.0.0.1:18765/mcp`; data lives below
`~/.agentstack/mail`. No test or migration may point legacy and current
services at one writable database or archive.

The caller-derived compatibility surface is versioned in
`packages/agentstack_mail/fixtures/compatibility-tools-v1.json`. Its 25 tools
are the positive union of executable callers and shipped model-facing
contracts, plus what the surface has gained since the cutover (see
`post_cutover_published` in the same fixture). Permission deny entries, negative instructions, and Codex
Bridge-local operations do not become source-extraction roots.

The default loopback MCP server also publishes `show_files` for file preview
chips. The same fixture records it under `direct_local_published`. See
[direct Mail connections](api.en.md#show-files-over-a-direct-mail-connection).

The implementation train was:

1. freeze provenance, live tool schemas, and the caller-derived tool contract;
2. define isolated configuration and an exact-schema database copy/import gate;
3. port identity, messaging/contact, receipt, reservation, and notification
   behavior with differential tests against the live source;
4. port HTTP and lifecycle stability without the machine-specific notify and
   tmux daemons;
5. update installer, doctor, bridge, and hooks atomically to the new endpoint,
   authentication, and `orrery-mail` MCP key;
6. run coexistence, migration, rollback, fault, and real-machine soak evidence
   before the approved authority switch.

The first four gates are executable and hermetic via
[`packages/agentstack_mail/scripts/cutover_gates.py`](../packages/agentstack_mail/scripts/cutover_gates.py).
The automated contract lives in the gate script itself. The real-machine soak
procedure and the handoff runbook were minutes of a one-time event and are not
published; the decisions they recorded are enforced by the decision ledger
fixture and its tests, where drift fails rather than merely disagreeing with a
document.

The provider identity and both client registration keys are `orrery-mail`.
Install-time migrations recognize legacy client keys only to replace same-
endpoint entries without creating a duplicate authority.
Authority is determined by endpoint, data roots, and ownership in addition to
the client-visible key.

## Current core boundary

The core train copies the live data/archive/tool-body seam into the renamed
package and publishes exactly the versioned tools named by the contract
through a fail-closed
FastMCP subclass. MCP resources and non-compatibility upstream tools are not
published. Their bodies have also been removed from the source.

Because no roster resource is published, tool descriptions direct callers to
the identity assigned by the ORRERY Telemetry runtime or returned by
`register_agent`/`macro_start_session`. `list_contacts` returns known links,
`whois` verifies a known identity, and broadcast delivery does not require a
roster response. Tool filtering cannot reduce the public surface: a profile
that removes any contract tool makes server construction fail closed.

All production settings use the `AGENTSTACK_MAIL_*` namespace. With no new
settings present, the resolved port is `18765` and database, archive, and
signals are below `~/.agentstack/mail`; legacy unprefixed variables and a CWD
`.env` are ignored. An installed package now exposes `agentstack-mail`, which
serves the exact boundary on the loopback-only default
`http://127.0.0.1:18765/mcp`. The first entry point rejects non-loopback binds
and bearer/JWT settings rather than pretending to enforce authentication.
`agentstack-mail --help` exits without starting a server; `--host`, `--port`,
and `--path` override the namespaced endpoint settings for that process.
Identity mode behavior remains frozen-source compatible: default `coerce` may
return a generated name for a noncanonical explicit request, and an invalid
mode falls back to `coerce`. The cutover profile must therefore set
`AGENTSTACK_MAIL_AGENT_NAME_ENFORCEMENT_MODE=passthrough` for the fixed runtime
identities; the legacy unprefixed key remains intentionally isolated. The
Claude Code registration hook compares every explicit request with the returned
name before recording success; a mismatch or unreadable response exits nonzero.
This is a caller-side refusal, not a transaction rollback: because it
runs after the tool call, a substituted server row may remain, and sessions with
an existing `AGENT_NAME` are not universally stopped by the success-flag guard.
Codex has no equivalent PostToolUse hook: reserved bootstrap and
reregister paths already stop on mismatch, while direct spawn, raw MCP calls,
and Codex App reauthentication remain follow-up coverage rather than a substitute
for the required cutover setting.
The service helper/controller and copy/verify/rollback-assess migration
commands are implemented. The installer provisions this provider by default
with the fixed `orrery-mail` client key.

### Direct connection and bound proxy tool mapping

Direct loopback connections (such as top-level Claude Code connected directly to ORRERY Mail) publish **26 tools**: the 25 compatibility tools plus `show_files`. The bound proxy (`run-mcp.sh` → `mcp_server.py`) exposes either **11 tools** or **28 tools** (the 26 direct Mail equivalents plus proxy-local `bootstrap` and `runtime_status`) depending on the binding:

- **Parentless standalone direct bindings** (`AGENTSTACK_PROXY_STANDALONE=1` with no parent): expose **28 tools**. `PARENTLESS_APPROVED_TOOLS` auto-approves **23** of them, while **5** (`macro_contact_handshake`, `search_messages`, `summarize_thread`, `retire_agent`, and `unretire_agent`) remain outside automatic approval. Reservation tools keep the `reserve_files` family of names and never duplicate upstream `file_reservation_paths` names.
- **Parented children** (non-empty `AGENTSTACK_PROXY_PARENT_AGENT` or inherited `PARENT_AGENT`, or unmarked) and **Codex App bridge** (both root and child): stay fixed at the **11** narrow tools below. Any parent marker overrides a standalone marker and starts the proxy narrow (11 tools) without failing startup.
- **Pinned arguments and secret redaction**: the proxy hides pinned arguments (`$project`, `$self`, `$token`) from upstream schemas, rejects mismatched values and `register_agent(existing_agent_id=...)` with `ProxyError`, and recursively redacts `registration_token` fields in responses as `[redacted]`.
- **Initial `tools/list` failure**: if the initial upstream schema fetch fails, the proxy returns the 11 narrow tools without caching the fallback and retries on the next `tools/list`; however, a client whose initial tool listing fails stays at 11 tools until reconnected with `/mcp`.

| Direct connection (26) | Bound proxy (28) | Exposure | Auto-approval (28 surface) | Proxy-pinned arguments / constraints |
| --- | --- | --- | --- | --- |
| — | `bootstrap` | 11 / 28 | Auto-approved | Proxy-local |
| `fetch_inbox` | `fetch_inbox` | 11 / 28 | Auto-approved | `project_key`, `agent_name`, `registration_token` |
| `send_message` | `send_message` | 11 / 28 | Auto-approved | `project_key`, `sender_name`, `sender_token` |
| `reply_message` | `reply_message` | 11 / 28 | Auto-approved | `project_key`, `sender_name`, `registration_token` |
| `acknowledge_message` | `acknowledge_message` | 11 / 28 | Auto-approved | `project_key`, `agent_name`, `registration_token` |
| `file_reservation_paths` | `reserve_files` | 11 / 28 | Auto-approved | `project_key`, `agent_name`, `registration_token` |
| `renew_file_reservations` | `renew_reservations` | 11 / 28 | Auto-approved | `project_key`, `agent_name`, `registration_token` |
| `release_file_reservations` | `release_reservations` | 11 / 28 | Auto-approved | `project_key`, `agent_name`, `registration_token` |
| — | `runtime_status` | 11 / 28 | Auto-approved | Proxy-local |
| `show_files` | `show_files` | 11 / 28 | Auto-approved | Proxy-local (loopback-local on direct) |
| `whois` | `whois` | 11 / 28 | Auto-approved | `project_key`, `registration_token` (target `agent_name` selectable) |
| `ensure_project` | `ensure_project` | Parentless 28 only | Auto-approved | `human_key` |
| `register_agent` | `register_agent` | Parentless 28 only | Auto-approved | `project_key`, `name`, `registration_token` (`existing_agent_id` rejected) |
| `macro_start_session` | `macro_start_session` | Parentless 28 only | Auto-approved | `human_key`, `agent_name` |
| `fetch_summary` | `fetch_summary` | Parentless 28 only | Auto-approved | `project_key` |
| `fetch_topic` | `fetch_topic` | Parentless 28 only | Auto-approved | `project_key` |
| `health_check` | `health_check` | Parentless 28 only | Auto-approved | None |
| `list_contacts` | `list_contacts` | Parentless 28 only | Auto-approved | `project_key`, `agent_name` |
| `macro_contact_handshake` | `macro_contact_handshake` | Parentless 28 only | Prompted | `project_key`, `requester`, `agent_name` (target selectable) |
| `macro_file_reservation_cycle` | `macro_file_reservation_cycle` | Parentless 28 only | Auto-approved | `project_key`, `agent_name` |
| `mark_message_read` | `mark_message_read` | Parentless 28 only | Auto-approved | `project_key`, `agent_name` |
| `request_contact` | `request_contact` | Parentless 28 only | Auto-approved | `project_key`, `from_agent` (`to_agent` selectable) |
| `respond_contact` | `respond_contact` | Parentless 28 only | Auto-approved | `project_key`, `to_agent` (`from_agent` selectable) |
| `retire_agent` | `retire_agent` | Parentless 28 only | Prompted | `project_key`, `agent_name`, `registration_token` (self only) |
| `search_messages` | `search_messages` | Parentless 28 only | Prompted | `project_key` |
| `set_contact_policy` | `set_contact_policy` | Parentless 28 only | Auto-approved | `project_key`, `agent_name` |
| `summarize_thread` | `summarize_thread` | Parentless 28 only | Prompted | `project_key` |
| `unretire_agent` | `unretire_agent` | Parentless 28 only | Prompted | `project_key`, `agent_name`, `registration_token` (self only) |

### Repeated recipients

When the same recipient appears in more than one of `to`, `cc` and `bcc` on `send_message` or `reply_message`, Mail keeps the first of `to`, `cc`, `bcc` in that order and delivers one copy. Names that differ only in case are the same recipient, while `Name` and `Name@label` are different recipients. A recipient on another computer cannot be in `bcc` alone; that returns `INVALID_ARGUMENT`.

A database constraint failure returns `DATABASE_INTEGRITY_ERROR` (`recoverable: false`). Retrying with the same arguments does not fix it.

### Mail scope (`instance scope` and legacy `project scope`)

**instance scope** (new) is the standard mode for ORRERY Mail. New installations start in **instance scope**: when the installer initializes an empty Mail database it writes one canonical project and `namespace_metadata.scope_mode=instance`, so no cutover is needed.

- **instance scope (new, default for fresh installs)**:
  - One shared Mail roster per machine (one ORRERY Mail instance). `health_check` returns `capabilities.single_scope_v1` and `scope_mode: "instance"`.
  - `ensure_project` returns the instance-wide public key `/__orrery_global__` as `human_key`, and Mail tools can omit `project_key` (`human_key` on `ensure_project` / `macro_start_session`).
  - On a switched database, `legacy_project_keys_json` records the former project identifiers and `legacy_agent_ids_json` records each identifier's former agent name and persistent agent ID pairs; recipients that specify an old key resolve through that provenance table. Agents registered after cutover are absent from the provenance table and are reachable through any old key, whereas agents recorded under another old project are not reachable through that key. A send containing an unknown recipient is rejected before delivery.
  - Reservation hooks read `$AGENTSTACK_HOME/protected-roots.json` (managed via `agentstack-protected-roots` below) immediately before edits and match physical absolute paths.
- **project scope (legacy, preserved on existing installs)**:
  - Existing **project scope** installations (`install-state.json` present, `--update-mail`, or `connections/local.json` set to `project`) are left unchanged by normal installs and updates and stay in `scope_mode: "project"`.
  - Omitting or passing an empty `project_key` / `human_key` in project scope returns `MIGRATION_REQUIRED`, and legacy explicit project keys and protected-folder settings continue to apply.
  - You can name the project explicitly for an approved contact as `Name@/project/path`. The path may contain periods (`BlueLake@/work/project.v2`). Mail resolves symlinks, matches the path against a registered project, and delivers nothing if any To, CC or BCC recipient cannot be confirmed.
  - To switch an existing `project scope` installation to `instance scope`, use `agentstack-cutover`.

### Protected-folder ledger (`agentstack-protected-roots`)

`agentstack-protected-roots list`, `add <dir>`, `remove <dir>`, and `status --json [--check-path <file>]` inspect and edit the local ledger (`$AGENTSTACK_HOME/protected-roots.json`). `add` records the physical path of an existing directory and rejects `/`. Adding the home directory, install directory, or `/tmp` prints the effective path and a broad-scope warning.

In **instance scope** (new), regular runtime reservation hooks read this ledger immediately before edits. In **project scope** (legacy, pre-cutover), `AGENTSTACK_EXTRA_PROTECTED_ROOTS` and the launch directory continue to apply.

### Cutover from project scope and preflight

To switch an existing **project scope** (legacy) installation to **instance scope** (new), use `agentstack-cutover` (`preflight` / `run --dry-run` / `run` / `rollback`); see [Switch from project scope to instance scope](instance-scope-cutover.en.md) for the runbook and interrupted-run recovery. Low-level read-only inspection is also available directly via `agentstack-scope-migrate plan [--json]`, which checks Mail management mode, project collisions, inherited protection, and writers to stop, returning `ready` / `blocked` / `unknown` (exit code 0 / 2 / 3); see [Preflight and low-level scope migration reference](scope-migration-preflight.en.md).

## Installation and lifecycle

The regular installer provisions the bundled package into an immutable
candidate virtual environment, renders a namespaced service environment, and
starts a supervised-background runner. The runner restarts a crashed server
after five seconds; `agentstack-mail-service foreground` holds the state-root
authority lock so a restart cannot create two writers. The thin lifecycle
controller adds a PID file, exact rendered-runner identity check, endpoint and
database health check, and a short-lived operation lock:

```bash
~/.agentstack/bin/agentstack-mailctl start
~/.agentstack/bin/agentstack-mailctl status
~/.agentstack/bin/agentstack-mailctl stop
~/.agentstack/bin/agentstack-mailctl restart
```

The rendered runner owns crash recovery. A live PID with the wrong command,
a healthy endpoint without the owned PID
file, or an endpoint reporting another database is refused rather than stopped
or reused.

When a running managed runner has its port open but fails the health check,
`start` and `status` add the result of the last probe, as in
`(last probe: timeout)`. Results include `timeout`, an HTTP status such as
`HTTP 503`, `MCP error`, and `database mismatch`. While the port is still
closed, no probe result is added.

### Fetching the inbox and removing old messages

The shared instructions ask agents to call `acknowledge_message` once when starting a task from Mail. This also applies when the notification contains the full request and the agent starts without opening the inbox. **Shown in terminal** only confirms that the notice appeared. It does not confirm acceptance or completion.

- With `since_id`, `fetch_inbox` returns only messages with a greater ID.
  When `include_bodies` is `false` (the default), bodies are not read from the
  database.
- With `before_id`, it returns only messages with a smaller ID, in descending ID
  order. To read everything, start with `9007199254740991`, then pass the
  smallest ID you received until the result is empty. It can be combined with
  `since_id`.
- Set `unread_only` to `true` to get only messages you have not marked read.
  Set `unacked_only` to `true` to get only messages that request an acknowledgement
  (ack) you have not sent, including messages you have already read.
  When both flags are `true`, a message must meet both conditions.
- Each `fetch_inbox` row includes the times you marked it read (`read_ts`) and
  acknowledged it (`ack_ts`) in UTC, or `null` for each unset time.
  Fetching messages does not mark them as read or acknowledged.
- `fetch_inbox` clears only the notifications of the messages it returns.
  Checks made while `agentstack-await-reply` waits clear none.
- By default no message is removed from the database. Pass
  `AGENTSTACK_MAIL_RETENTION_READ_DAYS` (days) to the Mail process to remove,
  a little at a time every hour, messages older than that which everyone has
  read and whose required acknowledgements (acks) are all in. In a database
  whose `messages` table has a `reply_to` column, messages with replies are
  kept. The standard Mail `messages` table has no such column. The Git archive
  keeps the history.
- A newly created SQLite database reclaims free pages a little at a time.

### Daemon logs

Managed service renders default `AGENTSTACK_MAIL_LOG_RICH_ENABLED` and
`AGENTSTACK_MAIL_TOOLS_LOG_ENABLED` to `false`. Inbox responses are omitted
from tool logs. An invalid value for `AGENTSTACK_MAIL_TOOLS_LOG_ENABLED` stops
the installer before writing settings so bodies are not logged unintentionally.
For supervised-background starts and restarts, including the
macOS StartInterval sweep, precedence is the caller environment, installed
`env.sh`, then rendered `service.env`.

A direct launchd service starts `agentstack-mail-service foreground` itself.
Its precedence is the job's `EnvironmentVariables`, then `service.env`, then
`false`. It does not read `env.sh`, and `mailctl restart` cannot forward its
caller environment through `launchctl kickstart`. Enable verbose logging via
the job's environment or its rendered service environment. These artifacts
are ownership-checked: make changes through the documented render and
operator-approved cutover process, rather than editing a sealed live artifact.

For the supervised-background service, the active `agentstack-mail.log` and
three backups each hold up to 5 MiB. Standard output and standard error rotate
as bytes arrive, including output without newlines. Set
`AGENTSTACK_MAIL_LOG_MAX_BYTES` (1,024 through 67,108,864 bytes) and
`AGENTSTACK_MAIL_LOG_BACKUPS` (1 through 10) to change these limits. Out-of-range
or invalid settings use the defaults. At startup, the logger keeps the newest
bytes of oversized logs and removes generations beyond the configured count.
Log files have mode `0600`.

### Recover a hung managed Mail server

Set `AGENTSTACK_MAIL_HEALTH_WATCHDOG=1` for the managed service and restart it
to enable recovery. The default is `0`. The foreground supervisor uses the
same watchdog for a direct launchd job and for background starts from
`agentstack-mailctl`, including the launchd and systemd timers. For a
background start, settings come from the caller environment, installed
`env.sh`, then rendered `service.env`. For a direct launchd job, use the job
environment or the rendered `service.env` through the approved render process.

The watchdog probes the managed child on loopback at `/health/liveness`.
The probe checks HTTP responsiveness without opening the database or sending
credentials. For `localhost`, it shares the timeout across IPv4 and IPv6.
A successful response from the current child resets the
consecutive failure count. On restart the supervisor sends SIGTERM and gives
the child's process group up to 10 seconds to shut down before sending SIGKILL.

| Setting | Default |
| --- | --- |
| `AGENTSTACK_MAIL_HEALTH_WATCHDOG_START_GRACE` | 210 seconds after each child start |
| `AGENTSTACK_MAIL_HEALTH_WATCHDOG_INTERVAL` | 10 seconds between probes |
| `AGENTSTACK_MAIL_HEALTH_WATCHDOG_TIMEOUT` | 2 seconds per probe |
| `AGENTSTACK_MAIL_HEALTH_WATCHDOG_FAILURES` | 3 consecutive failures, with a minimum of 2 |
| `AGENTSTACK_MAIL_HEALTH_WATCHDOG_COOLDOWN` | 60 seconds between automatic restarts |
| `AGENTSTACK_MAIL_HEALTH_WATCHDOG_MAX_RESTARTS` | 3 automatic restarts per incident |

The supervisor logs `mail_health_watchdog` events for failures and recovery
decisions. If the budget runs out, the watchdog keeps probing and resumes
automatic recovery after five minutes of consecutive healthy probes. If a
replacement child exits before the budget resets, the supervisor holds the
service until an operator restarts it. If the operating system refuses to
start a replacement, the supervisor retries after the cooldown within the
same restart budget, then waits for an operator restart if the budget runs out.

### Restart after a reboot

The runner is started with `nohup`, which does not survive a reboot, so the
installer registers a *supervising trigger* — `org.agentstack.mail` as a launchd
job on macOS, or a oneshot service plus a `.timer` on Linux — whose only job is
to run `agentstack-mailctl start` at login and every five minutes thereafter. It is registered on every install,
including when the installer finds a healthy server already running, so
re-running `install.sh` on an existing setup is enough to gain it.

The unit carries only `HOME`, `AGENTSTACK_HOME` and `PATH`: `agentstack-mailctl`
reads `env.sh` for everything else, so the trigger runs exactly the command an
operator runs by hand and picks up a re-rendered service env automatically.
Freezing those paths into the unit instead would silently keep starting the
previous render after a re-install. Each invocation is one-shot on purpose (`KeepAlive` false / `Type=oneshot`): the
controller hands the server to `nohup` and exits, so a restart-always unit would
respawn the *controller* in a loop instead of supervising the server. Repetition
comes from `StartInterval` on launchd and from the timer on systemd. The systemd
unit also sets `KillMode=process`: without it the default control-group cleanup
kills the freshly started server the moment the oneshot controller exits (seen
on WSL2). The launchd plist sets `AbandonProcessGroup` to true for the same
purpose: when a job exits, the processes still in its process group are
subject to launchd's cleanup, and `nohup` does not change the group, so
without the key the runner and server the trigger itself spawned were gone
right after the job exited — by the next 2 s observation, on a rebooted Mac on
2026-09-17 — although "ORRERY Mail started" had been logged. A server already
running in another process group (one an operator started by hand, for
example) is not affected. `start` is
idempotent — it reports "already running" and exits 0 when the owned PID is alive
and healthy — so re-running it costs nothing, and it stays silent when there is
nothing to do. Its output goes to `agentstack-mail-autostart.log` (launchd
`StandardOutPath`, systemd `StandardOutput=append:`), separate from the server's
own log.

**A server that is still starting has not failed.** On the path where the
controller spawns the runner itself (`nohup`), `start` waits up to
`AGENTSTACK_MAIL_START_GRACE` seconds (default 180) for the port to open, then
up to `AGENTSTACK_MAIL_HEALTH_GRACE` seconds (default 30) for health to answer.
Both are wall-clock deadlines. The deadline is checked between probes, so a
wait can overrun by the probe that is in flight when it passes (a probe spawns
Python and then applies a 1 s socket timeout; nothing bounds the whole probe).
0 means a single probe. They are read from the environment the
controller runs in (an operator's shell, or `env.sh`, which the installer
regenerates).

There used to be a single window of **150 probes** — about 48 s with the port
closed on the Mac it was measured on, since each probe spawns a Python
interpreter — after which the controller **killed the runner it had just
started**. A server that takes longer than that to start is killed seconds
before it would listen; a fixture
with a slow runner reproduces the kill. On 2026-09-16 the login-time `start`
after a reboot on the maintainer's Mac ended with this failure and the second
run five minutes later succeeded (that second run took 47 s from runner start
to startup complete). How far the first runner had got when it was killed was
not recorded, so the cold start is the likely cause, not a confirmed one.

Now a runner that is still alive when the grace runs out is left running with
its pidfile in place, and the message says how long the controller waited and
where it got to (`still starting after 180s (endpoint port closed); runner pid
N left running (starting or stuck)`). A live pid does not prove a healthy
start, so the message says "starting or stuck". The next `start` — the timer's
or the operator's — finds that runner; if the port is still closed it reports
so **without waiting** and releases the lifecycle lock (a sweep that held the
lock for a full grace would refuse an operator's `stop` with "another lifecycle
action is active"), and if the port is open it waits the health grace only.
For an existing managed legacy runner, a failing `start` or `status` reports
a short classification of the last probe, such as `timeout` or `HTTP 503`.
Only a runner that has exited loses its pidfile, and the message says that it
exited. Where launchd supervises the server directly the controller never
killed the runner, so that path is unchanged apart from sharing the same
health deadline.

`agentstack-mailctl stop` is honoured. It records the intent in
`runtime/agentstack-mail.stopped`, and the sweep leaves a deliberately stopped
server alone until an explicit `start` or `restart` releases the hold. Without
that record the trigger would quietly undo an operator's stop at the next
firing — measured before the fix: `stop` reported "ORRERY Mail stopped", and
the following sweep reported "ORRERY Mail started".

If neither launchd nor systemd is available, the installer says so explicitly
rather than skipping quietly, because a missing autostart is invisible until the
machine actually reboots. That is not hypothetical: on 2026-08-16 a reboot on the
maintainer's Mac came back with the dashboard running, no mail server, and a
stale legacy service holding port 8765 (new installs default to `18765`, while older installs may still use an explicit `8765` endpoint) — every agent registered afterwards wrote
to the wrong database, and nothing reported an error.

`agentstack-uninstall` removes the trigger — both the launchd/systemd job and the
unit file — along with the other services recorded in the install manifest.

**What it covers.** The rendered runner restarts a crashed *server* after five
seconds. If the *runner itself* is killed the trigger picks it up on its next
sweep (measured before the sweep existed: pidfile present, port closed, nothing
restarting it until the next login). A stale PID with a free port recovers
automatically; a stale PID whose port is held by an unhealthy or foreign listener
is refused with a message rather than fought over — the sweep will retry, but it
will not evict a listener it does not own. Immediate recovery is
`agentstack-mailctl start`.

### The watcher is a service too

Delivery into tmux is done by `hooks/watch_agent_mail_signals.sh`, a separate
long-running process from the Mail server. Since 2026-09-07 the installer
registers it as `org.agentstack.mail-watcher` (launchd, `KeepAlive`) or
`org.agentstack.mail-watcher.service` (systemd user unit, `Restart=always`),
logging to `~/.agentstack/runtime/mail-watcher.log`. Before that, only
`agent-start` and the Codex bootstrap started it, as a detached tmux session, so
a host whose agents were all spawned from the dashboard accumulated signals and
delivered none (observed on WSL2 after `wsl --shutdown`). The watcher holds a
single-instance lock, so the `agent-start` tmux fallback now stands down when
the service already runs; the installer also retires a leftover `mail-watcher`
tmux session when it registers the unit. `/api/mail-watcher-health` reports
`watcher_mode` as `launchd`, `systemd-user` or `pidfile`.

## Manual migration from upstream

Migration is an operator-run procedure, not an installer step. First quiesce
the upstream writer and determine the canonical absolute database, archive,
and signals paths. The destination must not yet exist. From the repository
checkout, copy and then verify all three projections:

```bash
LEGACY_DB=/absolute/path/to/storage.sqlite3
LEGACY_ARCHIVE=/absolute/path/to/git_mailbox_repo
LEGACY_SIGNALS=/absolute/path/to/signals
DESTINATION="$HOME/.agentstack/mail"

uv run --project packages/agentstack_mail agentstack-mail-migrate copy \
  --source-db "$LEGACY_DB" \
  --source-archive "$LEGACY_ARCHIVE" \
  --source-signals "$LEGACY_SIGNALS" \
  --destination-root "$DESTINATION"

uv run --project packages/agentstack_mail agentstack-mail-migrate verify \
  --source-db "$LEGACY_DB" \
  --source-archive "$LEGACY_ARCHIVE" \
  --source-signals "$LEGACY_SIGNALS" \
  --destination-root "$DESTINATION"

./scripts/install.sh
```

This path was used for the 2026-08-12 live switch: the database plus archive,
about 60,000 records in total, were copied and reconciled successfully. Keep
the upstream service stopped between copy and verification so the source
snapshot does not change under the verifier.

## Rollback

The installer does not switch back to an external provider. Stop ORRERY Mail
and use the migration and configuration backups for a deliberate manual
rollback.

## Notification layout compatibility

ORRERY Mail writes one signal per message at
`signals/projects/<project>/agents/<agent>/<message-id>.signal`. The bundled
`hooks/watch_agent_mail_signals.sh` recursively discovers that layout, extracts
the nested `message` metadata, injects the notification, and removes only the
successfully delivered per-message signal. The repository installer regression
test exercises that exact producer-shaped path in an isolated signals/runtime
root with a fake tmux boundary; it never touches the live watcher or ports.

File-reservation activity probes converge on upstream #240's one-pathspec Git
walk, then add a process-global concurrency limit of eight, a three-second
per-probe deadline, and a four-second status-pass budget. A timed-out, failed,
or incomplete filesystem/Git probe is explicit unknown activity and therefore
cannot trigger stale auto-release; TTL expiry is unchanged. The package-local
performance gate repeats 57 concrete tracked paths five times, requires a
six-second-or-better median and at least three fully matched/complete runs, and
reports the maximum separately. Fingerprints exclude mutable activity
timestamps.

## Archive commit latency and startup repair

Archive-writing tools durably update SQLite and write their audit files before
returning. The Git commit for those files is queued asynchronously by default.
If the 100-entry queue fills, the same worker drains the excess commit
requests from memory in arrival order. Asynchronous requests still return
after enqueueing, and the excess can grow while demand exceeds Git throughput.
If shutdown has already closed the queue, a completed asynchronous archive
write leaves its audit files for startup repair and logs the deferral.
Synchronous commits still report a closed queue as an error.
Set
`AGENTSTACK_MAIL_ARCHIVE_COMMIT_ASYNC=false` to restore the old synchronous
behavior; this kill switch remains available if a deployment observes queue or
commit failures.

Archive staging and commits use native Git on macOS and on Linux
(including WSL) running Git 2.30 or later. This avoids reading and
rewriting a large index in Python. Author, committer, message, Agent trailers,
commit order, and existing commit-hook invocation and failure behavior are
preserved. Linux with older Git versions retains the GitPython path.
The asynchronous queue, batching policy, locks, retries, and Windows
behavior stay the same. This does not change the index format or
the user’s global Git configuration.
Staging records original audit bytes and file modes without ignore rules or text/clean filters.

The trade-off is limited to the Git projection. A hard process or machine
shutdown can cancel a commit after the tool has returned. The database remains
committed and the audit files remain as uncommitted files in the archive working
tree. At the next server startup, the existing archive heal pass removes stale
Mail lock artifacts (including stale Git locks only when the GC guard can
be acquired), discovers untracked and modified audit files, and commits them
synchronously before the service starts accepting work. A recovery or
maintenance failure is logged but does not discard the database or files.

Opening either a new or an existing Mail archive sets `maintenance.auto=false`
only in that repository, suppressing implicit maintenance from ordinary Git
commands. A configuration failure is logged without blocking Mail; native
commits also disable implicit maintenance for that command. The user's
global config, development repositories and the
`gc.auto` threshold are unchanged.
`git gc --auto` runs in a background task after the server starts, and once
more every 24 hours while Mail keeps running; a marker under `.git`
rate-limits the check so restarts do not re-check the thresholds. `--auto`
supplies the second gate, so a repack runs only when Git's own loose-object or
pack thresholds say it is warranted. When Git does start maintenance,
`gc.autoDetach=false` keeps completion and failure observable to that task,
which logs them without affecting the server. An archive-wide interprocess
lock protects the due check, execution and success marker update. If another
process holds it, the check skips the duplicate GC. A long repack therefore
never delays opening the port or shutting down.

For scale, the 2026-08-14 Tier-1 measurements were taken on the development
MacBook Pro, with Python 3.12.2, an ephemeral loopback server, an empty scratch
archive, 25 measured iterations after three warmups, and the production-shaped
tool log enabled. With `commit_async=true`, register/send/
reservation p50 values were 32/76/47 ms (p95 41/89/58 ms); on the same machine
and scratch-archive shape with `commit_async=false`, they were 217/310/259 ms
(p95 252/344/271 ms). These are comparison data for that machine and profile,
not universal latency promises. The executable gate and full recorded settings
live in [`bench/tier1_latency.py`](../bench/tier1_latency.py) and
[`bench/README.md`](../bench/README.md).

The dirty patch remains a repository-only audit input, and the Git bundle it
accompanied is no longer distributed
and are excluded from wheels and source distributions. Distribution gates
verify both artifact types still contain the runtime modules, NOTICE, both
licenses, and the versioned fixtures.

## Behavior differential gate

The approved Core base full SHA is owned only by
`fixtures/differential-expected-divergences-v2.json`; prose does not mirror
it. Artifact verification byte-matches the packaged fixture to that checkout
fixture and accepts the base only when its commit object is reachable from a
persistent local branch, remote-tracking branch, or tag. CI fetches full
history so a shallow/unfetched object and an existing-but-unreachable object
produce distinct failures. The approved base is a review anchor, not the
candidate: local and push lanes use the exact checked-out `HEAD`, while a
pull-request lane uses the exact synthetic merge `HEAD` checked out by that
lane. That same full candidate SHA must be supplied to exact-checkout,
`candidate-source-bound`, and every candidate-bound evidence verifier; the
two SHAs are never substituted for one another. Behavior tests authenticate
and reconstruct the frozen live baseline, where the operator supplies it, from a Git bundle and
dirty patch, then start live and Core in separate subprocesses. Worker
environments inherit only
an OS bootstrap allowlist; database, archive, signals, home, temporary files,
Git identity, port, and import roots are explicitly isolated. Test inputs and
outputs are private, symlink escape and source-origin drift fail closed, and no
developer AgentMail checkout is consulted.

The ordered scenarios are:

1. identity, contact, messaging, topic/inbox, mark-read, acknowledgement replay,
   reply, full-text search, and heuristic thread summary;
2. Unicode reservation idempotency/conflict/renew/release plus per-message
   signals and BCC privacy;
3. health, start-session, reservation-cycle, contact-handshake, summary fetch,
   and retirement lifecycle.

Their union is exactly the versioned tools named by the contract. Each operation records a call
window so 300/900/604800-second TTL behavior can be checked without a flaky
wall-clock estimate. The oracle validates public structured/text projections,
SQLite integrity and foreign keys, schema identity, relational IDs, Git fsck
and cleanliness, archive filename/frontmatter/copy/thread derivation, signal
recipients, token non-disclosure, and receipt idempotency before normalizing
absolute clock values. Timestamp normalization preserves chronological order
and equality classes rather than replacing every timestamp with one wildcard.

The versioned divergence manifest is packaged into wheel and sdist and is
validated against the live fixture and Core source. It permits only the exact
tools/concrete resources/resource templates/prompts publication surfaces of
live 40/0/21/0 versus Core 25/0/0/0, renamed/isolation defaults, provenance and
lazy-LLM boundary, and the three roster-resource description rewrites. The
manifest's single `product_decisions` array is the normative decision ledger.
Every entry independently records selection, implementation, and cutover state,
so a selected design cannot be mistaken for implemented or cutover-approved
behavior. This document deliberately does not duplicate entry scopes.
Unselected and selected-but-unimplemented entries retain
`comparator_disposition: fail`; implemented selections are not allowances and
must assert their selected behavior. The current ledger records the approved
authority-cutover selections as `go`; a separately scoped post-cutover
follow-up may remain `no_go` without reversing that approval.

## Decision material

- The normative selections live in the decision manifest fixture and are pinned
  by `test_decision_manifest.py`. The evidence packet that accompanied them was
  cutover-era material and is not published.
- [Claim/enrollment design](agentstack-mail-claim-enrollment-design.en.md) frames
  credential issuance, legacy null-token ownership proof, recovery, macro
  integration, migration, and rollback implications; normative selections stay
  in the manifest ledger.
- [Performance gate design](agentstack-mail-performance-gate.en.md) specifies the
  separate measurement boundary needed to close the timing-normalization blind
  spot. It is a design, not an implemented budget or release gate.

## Measuring latency to the notification terminal

`scripts/measure_mail_notice.py` is a manual measurement utility. It does not change watcher delivery, timers, state schemas, or product defaults. Without calling any model or provider, it records when a notification is submitted to the measurement terminal’s input; it is not a guarantee of live CLI turn-start or response speed. Operators are responsible for preparing live services/identities and running collection.

### Setup and observation points

Register one disposable sender and one disposable recipient via the canonical registration flow, both with `program=mail-notice-measure` (never impersonate Claude or Codex). Prepare the sender’s bound proxy environment the same way the standard launcher does. The utility uses `integrations/codex_app/plugin/scripts/run-mcp.sh`, verifies the program and recipient with `runtime_status` and `whois`, and then calls `send_message`. It does not implement registration, fetching, reading token files, or a custom Mail HTTP transport; if required bindings are unavailable, it stops nonzero with a fixed reason code rather than falling back. Direct proxy handoff uses `AGENTSTACK_PROXY_AGENT_NAME`, `AGENTSTACK_PROXY_TOKEN_FILE`, `AGENTSTACK_PROXY_PROGRAM=mail-notice-measure`, `AGENTSTACK_PROJECT_KEY`, and the canonical `AGENTSTACK_MCP_URL`. Only the proxy reads the sender’s canonically registered token file; the utility passes the file path via environment and never reads the token value or places it in arguments. Do not reuse ordinary Claude/Codex identities or credentials, and do not substitute synthetic proxy tests for operator verification and cleanup.

Pass the same run UUID and clock-domain UUID generated on the same host and boot to both sides, where `MEASURE_SENDER` / `MEASURE_RECIPIENT` are the canonical registered names and `MEASURE_DIR` is a fresh measurement directory. Never pass credential values as arguments.

Start the collector first (390 seconds below is an example for 100 messages, not a product lifetime):

```sh
python3 scripts/measure_mail_notice.py collect \
  --run-id "$MEASURE_RUN" --clock-id "$MEASURE_CLOCK" \
  --sender "$MEASURE_SENDER" --recipient "$MEASURE_RECIPIENT" \
  --fifo "$MEASURE_DIR/notice.fifo" --out "$MEASURE_DIR/receiver.jsonl" --seconds 390
```

After the collector creates the file and FIFO, start the sink inside a measurement tmux session named identically to the recipient, matching the canonical delivery target (this does not start a new watcher):

```sh
python3 scripts/measure_mail_notice.py sink \
  --run-id "$MEASURE_RUN" --clock-id "$MEASURE_CLOCK" \
  --sender "$MEASURE_SENDER" --recipient "$MEASURE_RECIPIENT" \
  --event-fifo "$MEASURE_DIR/notice.fifo"
```

The sink displays `measurement-ready` and an empty input line with raw/no-echo and bracketed paste enabled. Once paste completes, it renders `[Pasted text #1]` in place of the body; the watcher confirms that indicator and sends Enter, and the utility records arrival on the CR following the closed paste frame and clears the line. Notification bodies are never printed to the screen, and stdout is separated from the event FD (`--event-fd` is only for an already-inherited dedicated pipe; do not assume tmux client FDs inherit into panes). After confirming the collector’s `sink_ready` event, send messages:

```sh
python3 scripts/measure_mail_notice.py send \
  --run-id "$MEASURE_RUN" --clock-id "$MEASURE_CLOCK" \
  --sender "$MEASURE_SENDER" --recipient "$MEASURE_RECIPIENT" \
  --receiver-events "$MEASURE_DIR/receiver.jsonl" --out "$MEASURE_DIR/sender.jsonl" \
  --phase normal --count 100 --interval 3 --jitter 0.5 --seed 0
```

`send` requires a matching `sink_ready` event and stops without auto-retrying if a send is unconfirmed. Separate warmup (`--phase warmup --count 5`) and burst (`--phase burst --count 30 --interval 0.25 --jitter 0`) into distinct output files without re-registering. The receiver does not fetch before notification and does not use `agentstack-await-reply` to observe arrival.

After the collector exits, analyze results (always writing to new files without overwriting):

```sh
python3 scripts/measure_mail_notice.py analyze \
  "$MEASURE_DIR/sender.jsonl" "$MEASURE_DIR/receiver.jsonl"
```

The analyzer reports monotonic-clock p50/p95/max separately for call-to-notice and response-to-notice (negative ack deltas are preserved when notice precedes the response; response time is not DB commit time), along with `attempted`, `accepted`, `not_attempted`, `unconfirmed`, `missing-at-deadline`, `late`, and `duplicate` counts. Missing collector completion evidence marks observation incomplete rather than reporting 0 seconds; nonzero exit indicates either latency regression or insufficient evidence. Raw MCP responses, bodies, tokens, and full pane contents are never saved.

### Synthetic seed and JSON I/O volume

`seed --root NEW_ROOT --epoch T` creates a fresh directory containing 61 signals across 4 recipients (20 `session_not_found` past retry expiry, 15 within cooldown, 15 `success`, 11 pending) plus synthetic success history totaling at least 4,900,000 UTF-8 bytes, recording exact counts, byte totals, and a normalized digest in `seed.json`. `--empty` creates an empty control, and `verify-seed --root ROOT` verifies both content and stored byte size (rejecting one-sided JSON compaction). This is a historical fixture, not live counts, and never copies real runtime state.

Create before/after arms from separate fresh roots with epoch-normalized digests, run warmup in a separate empty root, keep initial and follow-up scans in distinct phases, and avoid runs that straddle cooldown boundaries.

`io-wrappers --root ROOT --phase first --python PYTHON` generates isolated fixture Python wrappers that observe only inline state helpers under the target root and `exec` all other Python invocations unchanged. Point the fixture’s leading `PATH` to the returned `path_prefix` and `AGENTSTACK_PERSISTENT_DELIVER` to `persistent_deliver`. Mark phase boundaries around worker completion with `io-mark --root ROOT --phase first --edge begin/end` and aggregate with `io-summary --root ROOT --phase first`. Runs remain incomplete if `begin`/`end` are unmatched, helpers end past `end`, inline observations are unfinished (`observations_unfinished`) or mismatched (`observation_pair_invalid`), or the initial scan observes zero candidates. Because `io-worker` observes only handoff entry before the persistent helper, runs with observed worker starts (`worker_unconfirmed`) or unconfirmed dispatches (`worker_dispatch_unconfirmed`) remain incomplete and must not be used as complete before/after I/O reduction evidence; latency measurement is independent.

This I/O probe targets the fixed baseline inline helpers; if the watcher source hash changes, it stops with `io_coverage_requires_new_helper_probe`. It counts logical state reads and pre-atomic temp writes (excluding rename, lock, signal, log, and source bytes; this is not physical disk I/O). Keep mode, source, Python/OS, signal watcher backend, consumer, terminal, notification settings, body length, and seed fixed across before/after runs, and have the operator run canonical cleanup/retire afterward. The utility itself never creates or removes real identities or services.
