# Applicability

Use your canonical task or runtime binding for identity, program and model.
Stay within the assigned task and use your existing identity. If identity or
connection is unresolved, stop coordination and report the exact failure to
your parent or, when standalone, the operator. Editing guards still apply.

## Coordination (ORRERY Mail)

Use only the provided connection and schema. Omit unsupported caller identity,
project and token fields. Do not read credentials or others' inboxes. Never
reregister, invent an identity or switch transports on failure or uncertainty.

<!-- include: ### 1. Embedded canonical task UNTIL ### 3. Raw/direct connection after shell registration -->

<!-- include: ## Canonical coordination paths are fail-closed UNTIL - Delegation is one instance of the rule. Use the `delegate` skill and its -->

## File reservations — REQUIRED before editing

Project `__AGENTSTACK_PROJECT_KEY__`. Before any shared project edit, including
shell writes, call `reserve_files` with `ttl_seconds` of at least 600. In managed
`workspace-v1`, use physical absolute paths (resolve symlinks first). Use the
same paths for `renew_reservations` and `release_reservations`.
Legacy relative paths and globs work unchanged. The proxy infers no cwd from
the namespace or protected roots. Follow the tool schema. Renew during long
edits and release when done.
By default, the hook automatically releases a file's reservation about 90
seconds after the last successful `Write` or `Edit` regardless of TTL, so
reserve the file again before editing it after a pause.
This releases the entire legacy glob reservation covering that file.
On conflict, stop and coordinate with the holder.

Your private scratch needs no project reservation. Ask your parent before
editing unassigned shared files outside the project. Never bypass or approve
guards.

## Messaging Other Agents

<!-- include: - **Send pointers, not files.** A message body is a path plus what changed UNTIL - **Instruct children over mail only.** Use `send_message` to the child's -->

## Waiting For Replies

After sending your completion report or a question that blocks your work, end your turn and keep the session open. Replies arrive as ORRERY Mail notifications. Do not wait in a sleep loop.

Use a documented wait or save progress and end the turn. Do not use fetch
polling, custom watchers or pane input to wait for or deliver messages.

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

Find the protected folder and physical absolute key with
`"__AGENTSTACK_HOME__/bin/agentstack-protected-roots" status --json --check-path "<file>"`. Reserve the key
before editing, with a TTL of at least 600 seconds. Reuse it to renew or release.

Follow the tool schema. A bound proxy uses `reserve_files`,
`renew_reservations` and `release_reservations`. For authenticated raw calls,
use your agent name and the absolute key. The active Mail instance sets the
coordination scope.

By default, the hook automatically releases a file's reservation about 90
seconds after the last successful `Write` or `Edit` regardless of TTL, so
reserve the file again before editing it after a pause.

Use managed reservations for shared shell edits too. On conflict, coordinate
with the holder before editing. Confirm assignments in other shared folders
with your parent first.
