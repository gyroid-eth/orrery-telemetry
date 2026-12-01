# Inspect the project → instance migration first (PR5a)

Telemetry's Mail currently runs with `scope_mode="project"` (one destination per
project). The last step of #213 switches it to `scope_mode="instance"` (one
destination for the whole machine) on a single `update`. The preflight on this
page checks whether that switch is possible by **reading only**; it prints a
human summary and JSON. It does not switch, stop, back up or rewrite anything.

PR5a stops at the plan. PR5b performs the stop and the database merge; PR5c wires
the switch into `update`, adds recovery, and enforces the gate. Merging this
preflight does not change any ordinary `update` behavior.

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
it is `~/.agentstack/bin/agentstack-scope-migrate`. `install.sh --dry-run` and the
Cockpit's `scripts/update.sh --dry-run` print the same plan.
For a fresh installation the installer passes its resolved Mail endpoint.
For an existing installation the installed endpoint remains authoritative.

## Exit codes and results

| Exit | `result` | Meaning |
|---:|---|---|
| 0 | `ready` | The plan sees no stop condition. Writers to stop and protections to carry are listed |
| 2 | `blocked` | A stop condition is fixable. Read `fix` in `reasons` |
| 3 | `unknown` | An input could not be read, so the plan will not call it safe |

Common `blocked` reasons:

| code | What happened | What to do |
|---|---|---|
| `MAIL_KEEP_EXPLICIT` | Mail was explicitly kept for this run | Accept the short stop and re-run with `--mail auto` |
| `MAIL_EXTERNAL` | This installation does not manage the running Mail | Stop the external Mail yourself, or keep the current build |
| `MAIL_DB_MISMATCH` | The running Mail uses another database | Point `AGENTSTACK_MAIL_DB` at the database it uses |
| `AGENT_NAME_COLLISION` | A live agent name exists in several projects | Retire or rename one in its original project |
| `AGENT_NAME_COLLISION_UNRESOLVED` | The suffix for retired duplicates also collides | Rename one retired agent |
| `WINDOW_MAPPING_REQUIRED` | The same window is live in several projects | Close one window or retire its agent |
| `PROTECTION_SETTINGS_INVALID` | A protection setting is not a literal absolute path | Fix `env.sh`; it is never treated as empty |
| `PROTECTION_SETTINGS_INCOMPLETE` / `CONFLICT` | A protection setting exists in only one file or differs between them | Write the same value to both; never drop it silently |
| `PROTECTION_PROJECT_KEY_MISSING` | No project key while `scope_mode=project` | Set an absolute project folder |
| `PROTECTED_ROOTS_STATE_INVALID` | The ledger is broken or mid-migration | Repair or remove it explicitly; the plan never overwrites it |
| `PROTECTION_SOURCE_MISSING` | A folder to carry is missing or unmounted | Reconnect it, or remove that entry explicitly |

`unknown` reasons include `MAIL_DB_MISSING`, `MAIL_DB_UNREADABLE`,
`MAIL_UNREACHABLE`, `MAIL_STATE_UNVERIFIED`, `MAIL_BUILD_UNKNOWN`,
`INSTALL_STATE_INVALID`, `NAMESPACE_PLAN_UNAVAILABLE`, `WRITER_STATE_UNVERIFIED`
and `PROTECTION_SOURCE_MISSING` (persistent workdir). A missing tmux, an
unavailable service list, or an unreadable bridge/persistent record is also
`unknown`.

## What it inspects

- **Mail management**: `install-state.json`, the Mail pidfile, the render's
  `deployment.json`, and whether the MCP URL answers. It distinguishes managed
  from external, reports the running build's `source_id`, and separates the
  default keep from an explicit keep.
- **Projects and collisions**: copies the Mail database and `-wal` to a temporary
  directory, then passes `projects`, `agents` and `window_identities` through
  `namespace_plan.py`'s
  `plan_agent_names()` / `plan_windows()`. Retired-only duplicates get a
  `<name>__retired_p<id>` proposal that is planned a second time to prove the
  suffix does not collide.
- **Protection handover**: explicit `AGENTSTACK_EXTRA_PROTECTED_ROOTS` (empty is
  distinct), the saved legacy `AGENTSTACK_PROTECTED_ROOTS`, the
  `protected-roots.json` ledger, the old project key, the cwd of live tmux
  panes (the harness is inferred from the pane command and session name, and
  the cwd is a candidate even when the harness is not recognised), and the
  working directory of persistent agents. Git and non-Git are reported. By
  default it keeps EXTRA, legacy protections and non-Git cwds; Git folders are
  kept only with `--keep-legacy-project-protected`. Anything not kept is listed
  under `drop`. `protected.extra_state` / `legacy_state` separate unset from
  empty. A missing project key, a missing path or a non-directory is `blocked`
  (a persistent agent's workdir is `unknown`).
- **Writers to stop**: services recorded in `install-state.json` (launchd,
  systemd, nohup), units under `~/Library/LaunchAgents` and
  `~/.config/systemd/user`, `launchctl list` / `systemctl --user`, the Mail
  pidfile, the mail watcher (service, tmux, or
  `runtime/mail-watcher.lock/watcher.pid`), the Codex App bridge,
  `runtime/persistent/*.json` agents, and tmux harness sessions. It **does not
  stop them**; it only lists them.

## Read-only guarantee

The plan writes none of the following:

- the Mail database (the main file and `-wal` are byte-copied to a temporary directory, then read with `quick_check` and `query_only`; the original `-wal` is read only for the copy, `-shm` is not opened, and SQLite never opens the source database)
- `env.sh`, `install-state.json`, `protected-roots.json`, `connections/local.json`
- launchd / systemd units, pidfiles, or tmux state

The tests fix this by hashing every file under the isolated `AGENTSTACK_HOME`
and `HOME` before and after the plan, including the database bytes. They use only
a temporary `AGENTSTACK_HOME` and a synthetic Mail database, never the real
`~/.agentstack` or the real ports.

## Current limits

- Harness launch records come from tmux panes. A missing tmux or server is
  `unknown` (`WRITER_STATE_UNVERIFIED`). A custom tmux socket is out of scope;
  only the default socket is read.
- Mail reachability probes the loopback MCP URL only; a remote Mail is out of
  scope.
- Outage estimation, the database merge, window re-numbering, thread separation
  and absolute-path reservations belong to PR5b. The plan only counts their
  targets.
- A non-WAL rollback journal (`-journal`) is not copied. Real Mail is WAL; a
  non-WAL database passed with `--mail-db` is out of scope.
- A dry run still exits 0 when the plan is `blocked`. PR5c turns that into the
  gate.
