# Switch from project scope to instance scope (`agentstack-cutover`)

> 日本語版: [instance-scope-cutover.md](instance-scope-cutover.md)

In this document, the legacy mode is called **project scope** and the new mode is called **instance scope**.

## Who needs this

Only existing installations still running ORRERY Mail in **project scope** (legacy) need this procedure. Fresh installations initialize an empty Mail database directly in **instance scope** (new), so no cutover is required (`agentstack-cutover preflight` / `run` exits `0` with `not-needed` / `FRESH_INSTALL`). Already-migrated installations also exit `0` with `not-needed` (`ALREADY_INSTANCE`) without changing anything.

## Standard cutover steps

1. **Update as usual** (`install.sh` or `update.sh`). Normal updates preserve your existing DB and scope, and install `agentstack-cutover` plus the apply/rollback payload under `~/.agentstack/`.
   - If Mail or Dashboard is not yet on an instance-scope build, run `./scripts/install.sh --mail auto` (or `--update-mail`) and restart Dashboard.
2. **Run preflight and a copy rehearsal (`--dry-run`)** (stops no services and writes no live files):
   ```sh
   HOME_DIR="${AGENTSTACK_HOME:-$HOME/.agentstack}"
   "$HOME_DIR/bin/agentstack-cutover" preflight --home "$HOME_DIR" --json
   "$HOME_DIR/bin/agentstack-cutover" run --home "$HOME_DIR" --dry-run --json
   ```
   - If `database.projects` has more than one project, choose the surviving unarchived numeric ID from `database.canonical_project_ids` and pass `--canonical-project-id <ID>`.
   - If a folder that only appears in live tmux panes (or a legacy Git project folder) should stay protected after cutover, register it before stopping sessions: `"$HOME_DIR/bin/agentstack-protected-roots" add "<absolute-path>"`.
3. **Stop unmanaged writers and release active file reservations**.
   - `agentstack-cutover run` stops and restarts managed services (`mail-autostart`/`.timer`, `dashboard`, `mail-watcher`, `codex-app-bridge`, `mail-server`) automatically, but it **does not stop persistent bots (`*-persistent`), agent sessions, `tmux` sessions, external writers, or remote peers**. If any of these are running, `run` blocks before stopping anything with `CUTOVER_ACTIVE_WRITER`.
   - Release active file reservations and let pending notification signals drain.
4. **Run the cutover from a plain terminal outside `tmux`**:
   ```sh
   "$HOME_DIR/bin/agentstack-cutover" run --home "$HOME_DIR" --json
   # Add --canonical-project-id <ID> when multiple projects exist
   ```
   The command stops managed services, writes `"$HOME_DIR/runtime/cutover-maintenance.json"`, creates a private backup, applies the cutover, restarts **Mail first, then other services, then autostart/timer last**, and removes the maintenance sentinel.

## After a successful cutover

The command returns `status: "CUTOVER_COMPLETE"`, `backup: "<path>"`, and `restarted: [...]`. No rollback command is printed: **once Mail is running again, this tool cannot roll the cutover back.**

1. Start agent sessions and persistent bots again as fresh sessions.
2. Run `"$HOME_DIR/bin/agentstack-cutover" preflight --home "$HOME_DIR" --json` and check **`cutover.result == "not-needed"`** and **`cutover.reason == "ALREADY_INSTANCE"`** (plus `database.scope_mode == "instance"`). **Note**: top-level `result` remains `"ready"` even after cutover—always check `cutover.result` and `cutover.reason`. Then run `agentstack-mailctl status`, `agentstack-doctor`, and `agentstack-selftest`.
3. Previous `project_key` values remain usable as destination qualifiers for agents that belonged to those projects (Mail retains the legacy key mapping).
4. Agents after the cutover behave as follows.
   - An agent that has ended can be resumed from the Dashboard.
   - A child started after the cutover can use Mail even when it calls with an old `project_key`. It receives its task and can send its report.
   - Names on the cutover roster cannot be taken by a new agent. Spellings that differ only in punctuation (`Green-Pond` and `GreenPond`) count as the same name.

   If resume stops with `Claude Mail could not be unretired; refusing resume`, or a child is refused with `The agent does not match the original Mail project.`, Mail and the Dashboard may be an older version. If so, update Mail with `./scripts/install.sh --update-mail` and restart the Dashboard. The current version returns the same text when unretire fails or when the agent's old project does not match.
5. Keep `$HOME_DIR/scope-migration-backups/run-*` private (`0700` / `0600`).

## After a failure

- **Failures with a rollbackable backup** (such as `CUTOVER_RECOVERY_REQUIRED` during publication) print:
  ```text
  rollback: bin/agentstack-cutover rollback --home <home> --backup <backup>
  ```
  `bin/agentstack-cutover` is relative to the install directory (default `$HOME/.agentstack`). Either `cd "$HOME_DIR"` first or run `"$HOME_DIR/bin/agentstack-cutover" rollback --home "$HOME_DIR" --backup "<backup>" --json`.
- **Failures without a backup, or restart failures after cutover/rollback** omit the rollback line and print `recovery_steps`. Run those commands in exact order.
- **`CUTOVER_ROLLED_BACK`** means originals were already restored and services restarted. **Do not re-run** the printed rollback line.

---

## Resuming when cutover stops mid-way (agent runbook)

This section is written so **an agent with no prior context can determine the exact state and finish the cutover or recover safely solely by reading this document**.

### Rules and authority boundary

- **Always pass `--json` and `--home "$HOME_DIR"`.**
- **Do not rely on Mail during cutover.** Mail is stopped mid-run; work from a plain shell and report over Mail only after Mail is back up.
- **Actions an agent may execute on its own**:
  1. Read-only inspection (`cutover-maintenance.json`, `run-*/manifest.json` `phase`, `preflight --json`, `run --dry-run --json`, `mailctl status`, `doctor`, `selftest`)
  2. Running or retrying `run --json` (after human approval and writer shutdown)
  3. Running a printed `rollback_command` (or `rollback --json` when a manifest has `phase=publishing`)
  4. Running printed `recovery_steps` (or “Service recovery order” below) in order
- **Always hand these to the human operator—never do them yourself**:
  - **Stopping the user's persistent bots, agent sessions, `tmux` sessions, or external writers** (on `CUTOVER_ACTIVE_WRITER`, list the `active_writers` and ask the human to stop them; same if you are inside one of those sessions)
  - Renaming or retiring live agents for `AGENT_NAME_COLLISION`, or choosing `--canonical-project-id` when multiple projects exist
  - Deleting or editing backups, reading/editing `storage.sqlite3` or token files directly, or deleting `-wal` / `-shm` / `-journal` files
  - Running `tmux kill-server` (without `-L`/`-S`) or `pkill tmux`
  - Approving the maintenance window and rollback boundary before live `run`

### Mandatory first step: state triage (entry point after any crash or disconnect)

Before starting, or whenever a previous run stopped or lost its terminal output, inspect **only** these two read-only sources **before** calling `preflight` or starting services:

```sh
HOME_DIR="${AGENTSTACK_HOME:-$HOME/.agentstack}"
if [ -f "$HOME_DIR/runtime/cutover-maintenance.json" ]; then
  cat "$HOME_DIR/runtime/cutover-maintenance.json"
else
  echo "sentinel: absent"
fi
for m in "$HOME_DIR"/scope-migration-backups/run-*/manifest.json; do
  [ -f "$m" ] || continue
  printf '%s: ' "$m"
  python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print("phase=", d.get("phase"), "home=", d.get("home"))' "$m"
done
```

Branch strictly according to what you observe (**always inspect `<backup>/manifest.json`'s `phase` even when `cutover-maintenance.json` names a `backup`**: a `RESTART_FAILED` after commit also leaves `phase: "recovery_required"` and `backup` in the sentinel):

| Observed state | What happened | Exact next action |
| --- | --- | --- |
| Sentinel exists AND its `pid` is alive running `agentstack-cutover` / `cutover_wrapper.py` (`ps -p <pid>`) | Another cutover/rollback is actively running | **Do not overlap.** Wait for it to exit, then re-run this triage. |
| Any `run-*/manifest.json` has `phase=publishing` | Publication stopped mid-write; live files may be mixed | **Keep services stopped.** Run rollback:<br>`"$HOME_DIR/bin/agentstack-cutover" rollback --home "$HOME_DIR" --backup "<absolute path to run-*>" --json`<br>After `CUTOVER_ROLLED_BACK` / `ALREADY_ROLLED_BACK`, verify with `preflight --json`, fix the root cause, and retry from `run --dry-run --json`. |
| Sentinel exists AND the target/latest `manifest.json` has `phase=committed` while services are stopped or partial | **On-disk cutover succeeded**, but service restart failed (`RESTART_FAILED`) or was interrupted | **Do not roll back.** Follow “Service recovery order” below (start **Mail first**, then remaining services, then remove sentinel), then verify `ALREADY_INSTANCE` with `preflight --json`. |
| Sentinel exists AND no `run-*/manifest.json` exists (backup dir absent or empty) | Run stopped before `apply` wrote any live file (`STOP_RESTORE_FAILED`, crash while stopping, or `RESTART_FAILED` after `APPLY_BLOCKED`) | **Live DB and settings are untouched.** Follow “Service recovery order” below to start Mail first, start remaining services, and remove sentinel; then proceed to `preflight --json` → `run --dry-run --json`. |
| Sentinel exists AND the target `manifest.json` has `phase=rolled-back` | Rollback finished on disk, but service restart failed (`ROLLBACK_RESTART_FAILED`) | **Do not roll back again.** Follow “Service recovery order” below, then proceed to `preflight --json`. |
| Sentinel exists, but `scope-migration-backups` is unreadable or manifests are ambiguous | Ambiguous state | **Stop and escalate to the human operator** with `cutover-maintenance.json` and the list of `run-*/manifest.json` `phase` values. |
| Sentinel is absent | No interrupted cutover recorded | Run `"$HOME_DIR/bin/agentstack-cutover" preflight --home "$HOME_DIR" --json` and **check `cutover.result` and `cutover.reason`** (top-level `result` remains `"ready"` even when already migrated):<br>- `cutover.result == "not-needed"` (`cutover.reason` is `"ALREADY_INSTANCE"` or `"FRESH_INSTALL"`) → Already done; run health checks and finish.<br>- `cutover.result == "ready"` → Proceed to `run --dry-run --json`.<br>- `cutover.result` is `"blocked"` / `"unknown"` → Follow `reasons[].fix` (hand human-judgment items to the operator). |

### Service recovery order (when sentinel exists and rollback is not needed)

If the previous failure printed `recovery_steps`, run them in exact numbered order. Otherwise start the services recorded in `install-state.json` (and `integrations/codex_app/install-state.json` if present) with **Mail first and autostart/timer last**:

1. **Start Mail first and wait for it to answer** (also clears the stop marker):
   ```sh
   AGENTSTACK_HOME="$HOME_DIR" "$HOME_DIR/bin/agentstack-mailctl" start
   AGENTSTACK_HOME="$HOME_DIR" "$HOME_DIR/bin/agentstack-mailctl" status
   ```
2. **Start remaining managed services** (only those installed):
   - Supervised-background Dashboard: `AGENTSTACK_HOME="$HOME_DIR" "$HOME_DIR/dashboard/agentctl.sh" start`
   - macOS launchd (recorded plists): `launchctl bootstrap "gui/$(id -u)" "<plist-path>"` (`*.mail` autostart last)
   - Linux / WSL2 systemd-user (recorded units): `systemctl --user start -- "<unit>"` (`.timer` units last)
3. **Remove the maintenance sentinel**:
   ```sh
   rm -f "$HOME_DIR/runtime/cutover-maintenance.json"
   ```

### The 9 post-stop `status` values and next action

| `status` | Current state | Next action | Can roll back? |
| --- | --- | --- | --- |
| `STOP_FAILED` | Nothing published. Stopped services restarted, sentinel cleared | Fix `error`, retry `run --json` | Not needed (no backup) |
| `STOP_RESTORE_FAILED` | Stop failed and restore start also failed. Services stopped, sentinel active, no backup | Run `recovery_steps` (or “Service recovery order” above) | No (no backup) |
| `CUTOVER_ROLLED_BACK` | Publication/verification failed; automatically restored, services restarted, sentinel cleared | Fix root cause, confirm with human, retry `run --json`. **Do not re-run the printed rollback line** | Already rolled back |
| `CUTOVER_RECOVERY_REQUIRED` | Stopped mid-publication. Services stopped, sentinel `recovery_required` | Run `rollback_command` if present (use `"$HOME_DIR/bin/agentstack-cutover" rollback ...` outside a checkout), otherwise run `recovery_steps`. If neither is present, use “State triage” above | Yes, if `phase=publishing` backup exists |
| `RESTART_FAILED` | Service restart failed after cutover (or after `APPLY_BLOCKED`). Some services stopped, sentinel active | **Do not roll back.** Run `recovery_steps` (or “Service recovery order” above), then verify with `preflight --json`. Escalate if no steps printed | No (rollback not advised) |
| `ROLLBACK_STOP_FAILED` | Rollback could not stop a service. Sentinel active | Inspect `error` (ask human if a writer must stop), retry the same `rollback` | Yes (rollback command) |
| `ROLLBACK_STOP_RESTART_FAILED` | Rollback refused before writing and restart failed. Cutover stays in place | Run `recovery_steps` to bring services back, then consult the human operator | No (rollback not advised) |
| `ROLLBACK_FAILED` | Rollback failed. Services stopped, sentinel active | Inspect `error`; hand writer stops or manifest/checksum failures to the human, otherwise retry the same `rollback` | Yes (rollback command) |
| `ROLLBACK_RESTART_FAILED` | Rollback finished on disk, restart failed. Services stopped, sentinel active | **Do not re-run rollback.** Run `recovery_steps` (or “Service recovery order” above) | No (already rolled back) |

### The 6 `BLOCKED` `reason` values (outside preflight)

| `reason` | What happened | Next action |
| --- | --- | --- |
| `CUTOVER_ACTIVE_WRITER` | Persistent bots, agent sessions, `tmux`, or other unmanaged writers are running | Check `stage` in `--dry-run` (`"ok"` means copy rehearsal passed). **Present `active_writers` to the human to stop them**, then re-run `run --dry-run --json` → `run --json`. |
| `CUTOVER_STAGE_FAILED` | Copy rehearsal (`rehearse`) failed before stopping services | Fix `detail` (e.g. `CANONICAL_PROJECT_REQUIRED`, `PLAN_BLOCKED (ACTIVE_RESERVATIONS)`, `CUTOVER_SIGNALS_PENDING`) and retry. |
| `CUTOVER_SOURCE_REQUIRED` | Installed cutover payload or recorded Mail virtualenv is incomplete | Re-run `./scripts/install.sh` (or `update.sh`) from a matching build. |
| `CUTOVER_SERVICE_UNSUPPORTED` | A managed service cannot be controlled or is missing its controller/plist | Re-run `./scripts/install.sh`, or consult the human operator. |
| `CUTOVER_APPLY_BLOCKED` | `apply` refused before creating a backup or writing; services restarted, sentinel cleared | Fix `detail` and retry from `run --dry-run --json`. |
| `CUTOVER_ROLLBACK_BLOCKED` | Post-cutover writes or new signals blocked rollback before writing; services restarted, sentinel cleared, and **the instance-scope cutover remains active** | Do not force rollback; keep the backup and consult the human operator. |

### When `preflight` returns `blocked` or `unknown`

Inspect `reasons[]` (`code`, `message`, `fix`) from `preflight --json`. Common cases:

- **`CAPABILITY_MISSING_INSTANCE_ORIGIN_KEY_V1` / `CAPABILITY_MISSING_DASHBOARD_INSTANCE_RESUME_V1`**: Update with `./scripts/install.sh --mail auto` (or `--update-mail`) and restart Dashboard.
- **`CAPABILITY_MISSING_COCKPIT_CLEAN_ENV_V1`**: Update and restart Cockpit, or stop Cockpit before preflight/cutover (not required if Cockpit is not installed or running).
- **`MAIL_EXTERNAL` / `MAIL_DB_MISMATCH`**: Running Mail is unmanaged or points at a different DB. Stop and confirm with the human operator.
- **`AGENT_NAME_COLLISION` / `AGENT_NAME_COLLISION_UNRESOLVED` / `WINDOW_MAPPING_REQUIRED`**: Show collision members to the human operator to rename or retire live agents with approval, then re-run `preflight`.
- **`ACTIVE_RESERVATIONS` / `ACTIVE_RESERVATION_PATTERN_UNSUPPORTED` / `CUTOVER_SIGNALS_PENDING`**: Release active file reservations / wait for expiry, or let pending signals drain.
- **`PREFLIGHT_SIGNALS_DIRECTORY`**: Signals directory is group/other writable (e.g. `0775`); verify ownership and `chmod 700`.
- **`PREFLIGHT_TOOL` / `PREFLIGHT_PYTHON` / `BOOTSTRAP_PATH_NOT_SHEBANG_SAFE`**: Re-run `./scripts/install.sh` with safe tool/Python paths.
- **`CUTOVER_SQLITE_JOURNAL_PRESENT`**: Stop the writer gracefully so SQLite resolves `-journal` (never delete it manually).

For low-level `agentstack-scope-migrate plan` and manual `apply` details, see [Preflight and low-level scope migration reference](scope-migration-preflight.en.md).
