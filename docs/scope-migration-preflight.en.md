# Preflight and low-level scope migration reference

> 日本語版: [scope-migration-preflight.md](scope-migration-preflight.md)
>
> **For normal cutovers, use the [`agentstack-cutover` guide (`instance-scope-cutover.en.md`)](instance-scope-cutover.en.md).** This document is the low-level reference for `agentstack-scope-migrate plan` and direct manual `agentstack-scope-migrate apply`.

The preflight reads a legacy **project scope** Mail installation and checks whether it can consolidate several project namespaces into a single **instance scope** (new). It prints a human summary or JSON. The ordinary updater preserves the installed scope. An isolated runner exercises the backup, conversion, candidate activation, and recovery with fixture-owned writers.

A new installation starts in **instance scope** (new): when the installer initializes an empty Mail database it writes one canonical project and `namespace_metadata.scope_mode=instance`, so no cutover is needed (the plan reports `ready` / `not-needed`). Existing **project scope** (legacy) installations are left unchanged. To switch one, run `agentstack-cutover` as described in [Switch from project scope to instance scope](instance-scope-cutover.en.md).

The installed `~/.agentstack/bin/agentstack-scope-migrate` never sources
`env.sh`. It reads `AGENTSTACK_PYTHON` as literal data and falls back to
`python3`. The planner files (`namespace_plan.py`, `utils.py`) are installed
with it, so a multi-project plan works without the source checkout.

## Usage

```sh
# human summary
~/.agentstack/bin/agentstack-scope-migrate plan

# machine-readable
~/.agentstack/bin/agentstack-scope-migrate plan --json

# point at another installation (normally unnecessary)
~/.agentstack/bin/agentstack-scope-migrate plan \
  --home ~/.agentstack --mail-db ~/.agentstack/mail/storage.sqlite3
```

From a checkout, run `bin/agentstack-scope-migrate` directly. After installation
it is `~/.agentstack/bin/agentstack-scope-migrate`. The regular installer and
updater dry runs print the inspection plan.
For a fresh installation the installer passes its resolved Mail endpoint.
For an existing installation the installed endpoint remains authoritative.

## Exit codes and results

| Exit | `result` | Meaning |
|---:|---|---|
| 0 | `ready` | The plan sees no stop condition. When a migration is needed, it lists the writers to stop and protections to carry |
| 2 | `blocked` | A stop condition is fixable. Read `fix` in `reasons` |
| 3 | `unknown` | An input could not be read, so the plan will not call it safe |

Common `blocked` reasons:

| code | What happened | What to do |
|---|---|---|
| `MAIL_KEEP_EXPLICIT` | Mail was explicitly kept for this run | Accept the short stop and re-run with `--mail auto` |
| `MAIL_EXTERNAL` | This installation does not manage the running Mail | Stop the external Mail yourself, or keep the current build |
| `MAIL_DB_MISMATCH` | The running Mail uses another database | Point `AGENTSTACK_MAIL_DB` at the database it uses |
| `SCOPE_STATE_INVALID` | The scope marker, project layout, or legacy aliases are invalid | Restore a verified database with valid scope metadata |
| `AGENT_NAME_COLLISION` | A collision group has at least one live member | Review every member in its original project, give the identities distinct names or retire all live members with owner approval, then replan |
| `AGENT_NAME_COLLISION_UNRESOLVED` | The suffix for retired duplicates also collides | Rename one retired agent |
| `WINDOW_MAPPING_REQUIRED` | The same window is live in several projects | Close one window or retire its agent |
| `PROTECTION_SETTINGS_INVALID` | A protection setting is not a literal absolute path | Fix the setting in the affected file |
| `PROTECTION_SETTINGS_INCOMPLETE` / `CONFLICT` | A protection setting exists only in `install-state.json` or disagrees with `env.sh` | Write the same value to both before migrating |
| `PROTECTION_PROJECT_KEY_MISSING` | No project key while `scope_mode=project` | Set an absolute project folder |
| `PROTECTED_ROOTS_STATE_INVALID` | The ledger is broken or mid-migration | Repair or remove it explicitly; the plan never overwrites it |
| `PROTECTION_SOURCE_MISSING` | A folder to carry is missing or unmounted | Reconnect it, or remove that entry explicitly |

`unknown` reasons include `MAIL_DB_MISSING`, `MAIL_DB_UNREADABLE`,
`MAIL_UNREACHABLE`, `MAIL_STATE_UNVERIFIED`, `MAIL_BUILD_UNKNOWN`,
`INSTALL_STATE_INVALID`, `NAMESPACE_PLAN_UNAVAILABLE`, `WRITER_STATE_UNVERIFIED`
and `PROTECTION_SOURCE_MISSING` (persistent workdir). During project-scope
migration, an unavailable writer inventory is also `unknown`.

## What it inspects

- **Mail management**: `install-state.json`, the Mail pidfile, the render's
  `deployment.json`, and whether the MCP URL answers. It distinguishes managed
  from external, reports the running build's `source_id`, and separates the
  default keep from an explicit keep.
- **Projects and collisions**: copies the Mail database and `-wal` to a temporary
  directory, then passes `projects`, `agents` and `window_identities` through
  `namespace_plan.py`'s
  `plan_agent_names()` / `plan_windows()`. Retired-only duplicates get a
  `<name>__retired_p<id>` proposal. The planner validates all proposals
  together, removes groups whose proposed suffix still collides, and checks
  the remaining proposals again. The same rules run during conversion. Mixed
  live and retired groups block as long as they contain a live member. The
  plan lists the original project, numeric agent ID and retirement state of
  each member. It never chooses a live winner or retires agents.
  Preflight validates the scope marker, the single project row and alias
  metadata using the same rules as Mail. An invalid instance layout returns
  `SCOPE_STATE_INVALID` in strict mode.
- **Protection handover**: explicit `AGENTSTACK_EXTRA_PROTECTED_ROOTS` (empty is
  distinct), the saved legacy `AGENTSTACK_PROTECTED_ROOTS`, the
  `protected-roots.json` ledger, the old project key, the cwd of live tmux
  panes (the harness is inferred from the pane command and session name, and
  the cwd is a candidate even when the harness is not recognised), and the
  working directory of persistent agents. Git and non-Git are reported. By
  default it keeps EXTRA, legacy protections and non-Git cwds; Git folders are
  kept only with `--keep-legacy-project-protected`. Anything not kept is listed
  under `drop`. `protected.extra_state` / `legacy_state` separate unset from
  empty. A missing project key in project scope, a missing path or a
  non-directory is `blocked` (a persistent agent's workdir is `unknown`).
  When the files disagree, `protected.keep` carries the candidates from both
  records. `protected.current[].sources` identifies their origin with labels
  such as `extra:env.sh` and `project-key:install-state.json`. If the readable
  database already uses `scope_mode=instance`, an incomplete or conflicting
  setting is reported in `notes`. Path and ledger validation still applies.
- **Writers to stop**: services recorded in `install-state.json` (launchd,
  systemd, nohup), units under `~/Library/LaunchAgents` and
  `~/.config/systemd/user`, `launchctl list` / `systemctl --user`, the Mail
  pidfile, the mail watcher (service, tmux, or
  `runtime/mail-watcher.lock/watcher.pid`), the Codex App bridge,
  `runtime/persistent/*.json` agents, and tmux harness sessions. It **does not
  stop them**; it only lists them.
  When the supported Mail and Codex App PID records can be read, the plan
  includes their observed details under `writers[].authority`. The isolated
  runner checks them against its own supervisors before stopping any writer.
  For a valid instance-scoped database, this inventory is observational.
  An unavailable tmux or service inventory is reported in `notes` and does
  not block `ALREADY_INSTANCE`.

## Read-only guarantee

The plan writes none of the following:

- the Mail database (the main file and `-wal` are byte-copied to a temporary directory, then read with `quick_check` and `query_only`; the original `-wal` is read only for the copy, `-shm` is not opened, and SQLite never opens the source database)
- `env.sh`, `install-state.json`, `protected-roots.json`, `connections/local.json`
- launchd / systemd units, pidfiles, or tmux state

The tests fix this by hashing every file under the isolated `AGENTSTACK_HOME`
and `HOME` before and after the plan, including the database bytes. They use only
a temporary `AGENTSTACK_HOME` and a synthetic Mail database, never the real
`~/.agentstack` or the real ports.

## Enrollment after consolidation

The installed `agentstack-enroll` client can use its existing project key
against a migrated database. The management socket checks the numeric agent ID
against the recorded membership for that legacy key, including the old key of
the surviving project. The requested key remains in inspections and receipts
so an existing local identity file or pending request keeps the same binding.
Claim and recovery still require a pinned Mail instance and the expected
credential generation.

## Interrupted migration in the isolated runner

A new fixture runner can reopen the private workspace after the coordinator
exits during the stop sequence. It uses the journal's original process and
launch bindings, and it checks both supervisors before starting either one. A
durable stop request plus a confirmed process exit and removal of the PID
records is enough even if the coordinator never recorded the stop completion.
After a Bridge-only stop, Mail keeps running with the same PID. After both
stops, the old Mail starts first and then the old Bridge.

The backup checksums and original database identities are recorded while the
journal is still `stopped`, before `backup-N` is published. If the coordinator
exits after publication, recovery checks the backup and original sources
against that record before restarting the old writers.

Before renaming the staged result to `migrated`, the isolated runner records
the directory identity, SHA-256 of both databases, the referenced legacy
attachments, and the migrated notification paths and hashes.
`candidate_status()` reports `incomplete` before that record exists or when
the recorded candidate still matches at its staged path. It reports
`verified` when the candidate matches at `migrated`, and `ambiguous` when
evidence is missing, inconsistent, or present at both locations.

Recovery can restore the old writers on either side of the rename once the
original databases and supervisor controls are verified. If recovery itself
is interrupted, it retains the original `publishing` record and reuses a
writer only when its current identity matches the recorded recovery launch.
An ambiguous candidate leaves the journal and candidate in place.

After verification, the fixture runner copies the candidate to a separate
writable directory and records it as the write owner before it starts Mail.
Before each controller starts, the journal records the controller's launch
binding and private PID receipt directory. Controllers publish their own PID
receipts before accepting writes. A successor can verify and retain the same
candidate writer from that receipt even if the coordinator exited before
recording its PID. If the receipt is unavailable or the binding changed,
recovery stops for inspection. Candidate writes stay in the writable copy,
and the published candidate and sealed backups remain available.

The Bridge reconciles an absent notification after a complete scan of the
same signal directories recorded in the delivery lease. If a directory was
replaced or the scan is incomplete, the lease remains eligible for retry when
the signal returns.
For a read message whose signal was consumed, cutover carries the lease to
the copied directory generation after matching the original generation and
verifying the copy, including empty signal directories.

## Updater connection

```sh
scripts/install.sh --scope-migration-preflight --mail auto
bin/agentstack-scope-migrate plan --json --for-cutover --mail-mode auto
```

Both commands exit before copying installation files, rewriting settings or
stopping a writer. The ordinary dry run continues to exit successfully when
it previews a blocked scope plan. The strict commands return the nested
`cutover.exit_code`. Use `cutover.result` as the admission result.

| Exit | `cutover.result` | Meaning |
|---:|---|---|
| 0 | `ready` | The managed project-scope installation passes the read-only check in `auto` mode |
| 0 | `not-needed` | A fresh installation or an already instance-scoped database |
| 2 | `blocked` | Inspect `reasons` or switch to explicitly selected `--mail auto` |
| 3 | `unknown` | Re-establish the installed database or writer evidence before proceeding |

A read-only `ready` result expires with the evidence. The isolated runner
re-reads the plan, binds the DB pair and supervisor identities, and verifies
them again at the stop boundary. A multi-project conversion requires an
explicit unarchived canonical project. Active reservations for existing files are
anchored to the original project and carried over as physical absolute paths.
A glob, a directory, a path that does not exist, or a spelling that legacy
matching interprets differently, such as one with trailing whitespace,
may cover other paths. The conversion is deferred with
`ACTIVE_RESERVATION_PATTERN_UNSUPPORTED`. Release the reservation or
wait for it to expire before retrying. Production updates preserve the
installed scope.

## Low-level manual apply (`agentstack-scope-migrate apply`)

For standard installations, use [`agentstack-cutover`](instance-scope-cutover.en.md) (which stops and restarts managed services automatically; once Mail is running again, `agentstack-cutover` cannot roll back). The manual `apply` / `rollback` commands below are for custom supervision where the operator keeps all writers stopped by hand.

Run the command from the matching Telemetry checkout with its development
virtual environment (including the ORRERY Mail package). The lightweight
installed executable continues to provide `plan`. Update the installed Mail,
Dashboard, launchers and optional Codex App bridge to instance-scope builds before
the maintenance window.

1. Run the strict preflight while managed Mail is up. Review the planned
   canonical project, name and window conflicts, protections and writer
   inventory. Record the absolute working directories whose protection should
   survive the shutdown if they appear only in live panes. Add those folders
   to the installed extra protected roots or ledger before stopping writers.
2. Release active file reservations and drain legacy notification signals and
   delivery leases. Stop all clients and writers, including PeerBridge,
   Dashboard, Mail watcher, the optional Codex App bridge, other agent
   sessions and Mail itself. Unload launchd jobs or stop the systemd units
   and their timers so they cannot relaunch. Include remote peers, other
   tmux sockets and any external supervisors in the stop window. Keep
   configuration and archive changes on hold until verification finishes.
3. Choose the surviving unarchived numeric ID from `database.projects` in the
   plan. Omit `--canonical-project-id` when there is only one project. This
   example selects ID 1.

   ```sh
   AGENTSTACK_PYTHON="$PWD/.venv/bin/python" bin/agentstack-scope-migrate apply \
     --home "$HOME/.agentstack" --writers-stopped --canonical-project-id 1
   ```

   The command verifies physical paths and file ownership before creating a
   backup. It rechecks the managed loopback deployment, writer inventory and
   active reservations before publication, and holds SQLite write exclusion
   across database replacements and final verification. A blocked plan
   leaves the installation and database files untouched. The command leaves
   the existing `env.sh` and installer settings in place. The DB scope marker,
   the pinned `connections/local.json` and the protected-folder ledger activate
   instance scope. When present, the installed Codex App delivery database
   is converted together with Mail. If the integration is installed but its
   delivery database has not been created, it remains absent. A subsequent
   apply on a valid instance installation returns `ALREADY_INSTANCE` without
   creating another backup.
4. After `CUTOVER_COMPLETE`, restore normal supervision and start Mail first.
   Check the pinned instance ID, instance-scope inbox and an existing identity
   using its legacy key. Then start Dashboard, the bridge and the remaining
   clients. Verify message delivery and the physical protected paths before
   ending the maintenance window.

### Recover or roll back

Each attempted publication has a private backup directory under
`scope-migration-backups` in the installation. Its `manifest.json` records
original and candidate SHA-256 hashes, original modes and absent files.
The backup includes both database files when present, their original WAL/SHM
sidecars, the enrollment descriptor, protection ledger and the relevant
installer and service settings. Keep the backup private.

A failed publication or verification restores the originals and reports
`CUTOVER_ROLLED_BACK`. If the process was interrupted during publication, an
apply reports `CUTOVER_RECOVERY_REQUIRED` with the backup path. Keep all writers
stopped and pass that path to the same checkout. Manual rollback is also
available immediately after a successful cutover while the published files
still match the manifest.

```sh
AGENTSTACK_PYTHON="$PWD/.venv/bin/python" bin/agentstack-scope-migrate rollback \
  --home "$HOME/.agentstack" --writers-stopped --backup "$BACKUP"
```

Rollback checks that the manifest covers every installation target and verifies
the checksums before restoring the original bytes and file modes. Changed
files or newly queued notification signals block rollback so later messages
and settings are preserved. If the delivery database was absent at cutover,
rollback removes any delivery database created afterward to restore that absence.
Keep the backup and arrange an attended restore that accounts for those newer
writes. After successful rollback, restore
supervision and verify project-scope Mail before resuming clients.

## Current limits

- The online plan reads the default tmux socket. Offline apply accepts a
  verified absence of that socket. A missing tmux executable, an unverified
  service manager or a failed probe still blocks the operation.
- Apply supports a local, installer-managed Mail deployment with a pinned
  enrollment descriptor. It leaves service supervision and restarts to the
  operator. Use physical, locally owned filesystem paths.
- Drain the signal tree and any generation-bound bridge delivery leases
  before apply. The isolated runner additionally exercises translation of
  outstanding signals and generation-bound receipts.
  `read_source_signal_envelopes` preserves metadata-omitted signals with
  `message=None` / `needs_inbox=True` without enriching sender, subject, or
  body, and requires the filename ID to match `message.id` and belong to the
  target recipient (otherwise migration stops).
- Apply refuses a present SQLite rollback journal (`-journal`). Gracefully
  close the writer and resolve any outstanding journal before retrying.
