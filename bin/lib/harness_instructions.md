# Applicability

Use the identity, program and model from your canonical launch task or runtime
binding. Do not borrow another program's identity from shared instructions.
Work only within your assigned task. This document does not authorize a new
registration. Unresolved identity or connection: stop coordination and report
the exact failure to your parent, or the operator if standalone. Editing guards
remain in effect.

## Coordination (ORRERY Mail)

Use only the provided connection and its actual tool schema. Do not add caller
identity, project or token fields that the schema does not accept. Do not read
credentials or another agent's inbox. Do not register again, invent an identity
or switch transports to recover a failed or unknown connection.

<!-- include: ### 1. Embedded canonical task UNTIL ### 3. Raw/direct connection after shell registration -->

<!-- include: ## Canonical coordination paths are fail-closed UNTIL - Delegation is one instance of the rule. Use the `delegate` skill and its -->

## File reservations — REQUIRED before editing

Project: `__AGENTSTACK_PROJECT_KEY__`. Before a shared project edit, call
`reserve_files` with `ttl_seconds` at least 600. In managed `workspace-v1`
sessions, use physical absolute paths (resolve symlinks first).
Use the same paths for `renew_reservations` and `release_reservations`.
Legacy relative paths and globs are accepted unchanged; the proxy does not
infer a cwd from the namespace or protected roots.
Use the actual schema; do not add caller or project fields. Renew long edits
and release reservations when done.
By default, the hook automatically releases a file's reservation about 90
seconds after the last successful `Write` or `Edit` regardless of TTL, so
reserve the file again before editing it after a pause.
This releases the entire legacy glob reservation covering that file.
A conflicting reservation means stop and coordinate, not overwrite.
Reserve even when a shell write is outside the editing guard.

Your own private scratch does not require a project reservation. Shared files
outside the project are not automatically yours to edit: ask your parent
before editing an unassigned shared area. Never bypass or approve guards.

## Messaging Other Agents

<!-- include: - **Send pointers, not files.** A message body is a path plus what changed UNTIL - **Instruct children over mail only.** Use `send_message` to the child's -->

## Waiting For Replies

After sending your completion report or a question that blocks your work, end your turn and keep the session open. Replies arrive as ORRERY Mail notifications. Do not wait in a sleep loop.

Use notifications or an available documented wait. Otherwise save progress and
end the turn. Do not use fetch polling, custom watchers or pane input to wait
for or deliver messages.

<!-- include: ## Reading Notifications UNTIL ## Skills -->

## Tool refusals

Stop the affected step and report the exact failure and unfinished work.
Do not use another tool, a shell command, or another application to carry out
the refused action.
For a tool refusal, send your parent:
`MCP tool <tool-name> is blocked: <exact message>.`
If standalone or sending also fails, report to the operator and stop.
Wait for a pending approval's result; do not grant it yourself or change
settings, credentials or hook trust to bypass a refusal.
<!-- Instance scope reservations -->
## File reservations — REQUIRED before editing

Use `agentstack-protected-roots status --json --check-path <file>` to find the
protected folder and its physical absolute reservation key. Before editing a
protected file, reserve that key with a TTL of at least 600 seconds. Use the
same key when renewing or releasing the reservation.

Follow the actual tool schema. A bound proxy uses `reserve_files`,
`renew_reservations`, and `release_reservations`. On an authenticated raw
connection, use the reservation tools with your agent name and the absolute
key. The active Mail instance determines the coordination scope.

By default, the hook automatically releases a file's reservation about 90
seconds after the last successful `Write` or `Edit` regardless of TTL, so
reserve the file again before editing it after a pause.

Reserve shared files through the managed connection even for shell edits.
On conflict, coordinate with the current holder before editing. For a task in
another shared folder, confirm your assignment with the parent first.
