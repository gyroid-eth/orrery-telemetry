---
name: delegate
description: Start, spawn or delegate to a child Claude, Codex, dsh, Hermes or Antigravity agent and talk to it. Use this whenever the user asks for a child, sub or helper agent, or to have one do something (a task, review, research, or a game), instead of the harness's built-in subagent tool (Claude Code's Agent or Task tool, agent teams, or an equivalent); talk to the child only over ORRERY Mail send_message, not a built-in SendMessage. Prepares risk-aware instructions, spawns the child, annotates it in the dashboard, monitors progress, and verifies completion.
allowed-tools: Bash, CronCreate, CronDelete, CronList, Read, Grep, Glob, mcp__orrery-mail__send_message, mcp__orrery-mail__fetch_inbox, mcp__orrery-mail__set_contact_policy, mcp__orrery-mail__macro_contact_handshake, mcp__orrery-mail__respond_contact, mcp__orrery-mail__file_reservation_paths, mcp__orrery-mail__release_file_reservations, mcp__orrery-mail__renew_file_reservations
user-invocable: true
---
## Explicit global preparation

When `AGENTSTACK_CLIENT_CONFIG` selects global mode, use the fixed client context and stable IDs. Do not apply the legacy project/name/raw-token registration procedure below. Child preparation uses `agentstack-preregister-child --child-client-name child_01 --name ChildAlpha --program codex --model explicit-model --task-description "Task summary" --prepare-only`; repeat the same command to recover its saved registration intent. Registration dispatch remains in `bin/lib/agentstack-register.sh`. Global child execution/proxy/wake uses the fixed launch handoff described in `docs/global-delivery-client.md` / `docs/global-delivery-client.en.md`. Prepare-only never means a running child. Use the normal spawn/resume front door; unknown execution requires explicit operator resolution, never another launcher. Message writes use typed JSON through `agentstack-runtime-client call-json send_message` with `to_agent_ids`; replay saved message bytes with `replay-pending`. Follow the actual bound proxy schema when proxy tools are provided. For global termination use the stable-ID target/end/replay-end path in the delivery guide, never a bare session-name kill; unresolved reporting keeps ownership active. See `docs/global-child-client.md` / `docs/global-child-client.en.md`.



# Delegate A Task

Use this skill when the user asks you to delegate work to another agent, spawn a child agent, or run a parallel implementation/review/research task.

Do not use the harness's built-in subagent tool (Claude Code's Agent or Task tool, or an equivalent), agent teams, or `SendMessage` / `ListAgents` for this: those tools can reach a child's tmux session, but nothing goes through ORRERY Mail, so the child has no inbox record and the dashboard shows no conversation. Every message to the child, and every reply you send it, goes through the ORRERY Mail `send_message` you were given; its exact tool name follows the connection's actual schema (for example `mcp__orrery-mail__send_message`, `mcp__orrery_mail__send_message` or `agentstack.send_message`), and a different prefix is not a missing connection. If the spawn helper or launcher fails, or you have no ORRERY Mail send and fetch tools at all, report that exact failure and stop; do not fall back to a built-in agent or another transport.

The goal is not only to launch a child. The parent agent remains responsible for scoping the task, reducing collision risk, monitoring the child, reading the result, and reporting a verified outcome to the user.

<!-- native-delegate:start -->
In Antigravity CLI, open the installed `delegate` skill from the path shown in
`/skills` and read the full `SKILL.md` before launching a child. Read through the
monitoring, verification, and reuse steps even if the loaded excerpt ends early.

## Active Mail instance

When the installed local Mail connection is in instance scope, give the child
its assigned working directory and the physical absolute paths it will edit.
Use the managed launcher and the actual Mail tool schema. The installed
connection supplies the coordination scope. The legacy project instructions
below apply while the local connection is in project mode.

A bound Gemini/Antigravity proxy names its reservation tools `reserve_files`,
`renew_reservations` and `release_reservations`, not the raw Mail
`file_reservation_paths` / `renew_file_reservations` /
`release_file_reservations`. Use the names the loaded schema shows; a raw-Mail
name that this connection does not publish is not a missing connection.

## Delegating through the dashboard API

Use the dashboard's standard `POST /api/spawn` in the following cases. Explicit global mode still follows the global contract above.

- For a **DeepSeek, Local (Strata), or OpenCode Go child**, whatever the parent, set `provider` to the exact native connection `id` from the catalog and `harness=dsh|hermes`.
- For an **Antigravity child**, use `provider: "gemini"` and the catalog's Antigravity entry. Set `DELEGATE_RESOURCES` to a comma-separated list of repository-relative paths. Set `DELEGATE_EFFORT` to a value offered for the model and leave it unset for a fixed-effort model. The launcher creates a worktree and holds the declared reservations. On macOS the child remains available after sending its report.
- When **you are a managed dsh, Hermes, or Antigravity parent**, use the API for every child. A Claude child uses `provider: "claude"` with `harness: "claude-code"`. A Codex child uses `provider: "codex"` with `harness: "codex-cli"`. dsh's bash may write only its working directory and `/tmp` and stops each command after 60 seconds.

A Claude or Codex parent starting a Claude or Codex child continues with the existing procedure below.

Do the risk/task preparation in sections 1–2, then use this route instead of sections 3–5. Do not preregister separately or call `spawn_child.sh --harness` yourself: the API owns preregistration and its launcher handoff. Do not search private manifests, credentials, child state or `~/.agentstack` to reconstruct a request.

1. Read the public catalog with `curl -sS "http://127.0.0.1:${AGENTSTACK_PORT:-8770}/api/spawn-names"`. Select the provider's exact `id` and formal model ID. Model lists can contain IDs directly or rows with an `id`. Use the matching `harnesses[]` entry with `available: true` from the model row or provider. For a dynamic Local row (`dynamic_models: true`), copy both `url_index` and `url_key` from the selected model. Without both fields the API refuses the spawn as `spawn_pair_unavailable`. Report the reason for an unavailable model or harness. If the user's choice is ambiguous, ask which provider and model they intend.
2. Prepare the complete task in a file, including scope, expected result and a completion report to the parent over ORRERY Mail. Set `parent` to **your own `AGENT_NAME`** and stop if your identity is unresolved. Run the request from the parent's working directory. Set `DELEGATE_DIR` to an existing absolute directory only when `--dir` is specified. The example uses the parent's physical working directory by default. Set `DELEGATE_PROVIDER`, `DELEGATE_MODEL`, and `DELEGATE_TASK_FILE`. For a Gemini request use the resource and effort inputs above. For other requests set `DELEGATE_HARNESS` to the selected harness ID. Set `DELEGATE_URL_INDEX` and `DELEGATE_URL_KEY` only for a dynamic Local row.
3. Send a 0600 JSON file using curl. The quoted Python heredoc reads the task as data, preserving quotes, newlines, backticks and `$()` without shell evaluation. This uses only curl and the install prerequisite Python 3; no development fixture/helper is needed.

```bash
(
  set -eu
  : "${AGENT_NAME:?resolved parent identity required}"
  : "${DELEGATE_PROVIDER:?}" "${DELEGATE_MODEL:?}"
  DELEGATE_DIR="${DELEGATE_DIR:-$(pwd -P)}"
  : "${DELEGATE_DIR:?}" "${DELEGATE_TASK_FILE:?}"
  if [[ "$DELEGATE_PROVIDER" == gemini ]]; then
    : "${DELEGATE_RESOURCES:?}"
  else
    : "${DELEGATE_HARNESS:?}"
  fi
  umask 077
  request_file='' response_file=''
  trap 'rm -f -- "$request_file" "$response_file"' EXIT
  request_file="$(mktemp "${TMPDIR:-/tmp}/delegate-request.XXXXXX")"
  response_file="$(mktemp "${TMPDIR:-/tmp}/delegate-response.XXXXXX")"
  python3 - "$request_file" "$DELEGATE_PROVIDER" "${DELEGATE_HARNESS:-}" \
    "$DELEGATE_MODEL" "$DELEGATE_DIR" "$DELEGATE_TASK_FILE" \
    "${DELEGATE_URL_INDEX:-}" "${DELEGATE_URL_KEY:-}" \
    "${DELEGATE_EFFORT:-}" "${DELEGATE_RESOURCES:-}" <<'PY'
import json, os, pathlib, sys
output, provider, harness, model, directory, task_file, url_index, url_key, effort, resources = sys.argv[1:]
payload = {"provider": provider, "model": model,
           "parent": os.environ["AGENT_NAME"], "dir": directory,
           "task": pathlib.Path(task_file).read_text(), "async": True}
if provider == "gemini":
    payload.update(resources=resources, worktree=True)
else:
    payload["harness"] = harness
if effort:
    payload["effort"] = effort
if url_index or url_key:
    payload.update(url_index=int(url_index), url_key=url_key)
pathlib.Path(output).write_text(json.dumps(payload))
PY
  dashboard="http://127.0.0.1:${AGENTSTACK_PORT:-8770}"
  curl -sS --max-time 120 -X POST "$dashboard/api/spawn" \
    -H 'Content-Type: application/json' --data-binary "@$request_file" > "$response_file"
  cat "$response_file"
  child_name="$(python3 - "$response_file" <<'PY'
import json, pathlib, sys
reply = json.loads(pathlib.Path(sys.argv[1]).read_text())
if reply.get("ok") is not True or not reply.get("child_name"):
    raise SystemExit("Spawn not confirmed; inspect the response, do not resend automatically")
print(reply["child_name"])
PY
  )"
  curl -sS --get --data-urlencode "name=$child_name" "$dashboard/api/spawn-status"
)
```

Add optional fields to `payload` only when selected: `name` (omit for Auto), `role`, `group`, `worktree` / `worktree_base`, `effort`, `helper_model`, `base`, `tools`. `effort` must be supported by the selected model × harness; omission keeps the native setting. `helper_model` is `same` or a formal ID in that entry's `helper_models`. Preserve the user's tool selection; do not silently add MCP servers or reduce it to mail-only. Tool choices that native config cannot express fail with a reason. Do not send `attempt_id` or the old managed task/scope fields. Field definitions are in the installed `docs/api.md`, `POST /api/spawn` section.

4. Save the returned `child_name` before continuing. `ok: true, pending: true` means accepted, not ready. Check `GET /api/spawn-status?name=<child_name>`: `launching` is still starting, `ready` confirms startup, and `failed` carries `error` / `detail`. Check the same name again when needed; do not repeat POST to check progress. A transport failure, `registration_retained`, or `cleanup_incomplete` is not permission to create a replacement: report it and use the known child's status, or ask the operator if its name is unknown. An unknown/expired status is not success.
5. Wait for the child's actual work report as an ORRERY Mail notification. A Claude or Codex parent may instead use the bundled `agentstack-await-reply` (section 6). A dsh, Hermes, or Antigravity parent ends its turn and waits for the notification: no foreground `agentstack-await-reply` (the 60-second command limit applies there too), no inbox polling and no scheduled monitor such as cron, which native harnesses do not have. Follow-ups use Mail, never pane injection or inbox polling. Verify the result as in section 7. When truly finished, use standard `POST /api/exit` with `{"session":"<child_name>"}` and confirm its state; common cleanup owns release/retire. Do not read token files or retire another agent. Startup readiness is distinct from task completion.

This product skill is installed at `${AGENTSTACK_HOME:-$HOME/.agentstack}/skills/delegate/SKILL.md`; read it there, without searching private runtime state. As for a Claude child, a personal skill with the same name can take its place in the native skill list. Use the native bash/terminal tool for curl and keep its normal guard/approval behavior. If an approval or hook denies it, report the reason; do not disable approvals or change transports.

検索先を今回だけ切り替える場合、上の `payload` に `web_search: "exa"` または `web_search: "searxng"` を追加します。URL・資格は共通の managed spawn manifest の設定を使います。省略時はその設定、共通設定も無ければ従来の動作です。内部 launcher の指定は `--web-search exa|searxng` ですが、delegate は上の API を使ってください。

Antigravity's Additional Terms (revised 2026-12-01) allow delegating to the unmodified `agy` harness, including headless use and Mail handoff. Do not read or reuse Antigravity OAuth credentials outside its runtime, modify or bypass the runtime, or use it as a mere model relay. See `docs/antigravity.md#gemini-consumer-terms` and https://antigravity.google/terms.
<!-- native-delegate:end -->
## Environment

Use these variables instead of hard-coded personal paths:

- `AGENTSTACK_HOME`, defaulting to `$HOME/.agentstack`
- `AGENTSTACK_PROJECT_KEY`, the project or vault path shared by all cooperating agents
- `PROJECT_KEY`, usually injected by `spawn_child.sh` and expected to match `AGENTSTACK_PROJECT_KEY`
- `AGENTSTACK_PORT`, used by the dashboard annotation API
- `AGENTSTACK_PREREGISTER_CHILD`, defaulting to `${AGENTSTACK_HOME}/bin/agentstack-preregister-child`
- `AGENTSTACK_SPAWN_SCRIPT`, defaulting to `${AGENTSTACK_SPAWN_SCRIPT:-$AGENTSTACK_HOME/hooks/spawn_child.sh}`
- `AGENTSTACK_RUNTIME_DIR`, used by monitor state

If the child runs outside the project directory, explicitly tell it to use `$PROJECT_KEY` or `$AGENTSTACK_PROJECT_KEY` wherever an ORRERY Mail call takes a project key, and in its completion message. Do not let the child infer the project from its current working directory. (A child launched with `--embed-task` is already registered and does not call `ensure_project` or `register_agent` at all.)
`AGENTSTACK_PROJECT_KEY` must be set before spawning. It is the ORRERY Mail project identity and may be different from the code worktree or the child's current working directory.

## Naming Rules

- Do not use `create_agent_identity` for delegate children.
- Delegate children are registered by the preregistration helper (`agentstack-preregister-child`, section 3), which calls `ensure_project` and `register_agent(name=<Adjective-Scientist>, program=...)` itself. You do not call those tools. The name has no `cc-` or `cx-` prefix; the program type is recorded in `program`.
- Generate names through the stack picker (`bin/lib/agentstack-register.sh` or `spawn_child.sh`) so the suffix matches a bundled dashboard scientist portrait.
- After spawning, verify that the name the helper returned, the tmux session name and the dashboard entry all match, and later that the completion message comes from that name. A child started with `--embed-task` does not read its inbox at startup, so there is no startup fetch to check.

## Usage

```bash
/delegate "<task>"
/delegate "<task>" --dir <working-directory>
/delegate "<task>" --codex
/delegate "<task>" --codex --codex-mcp orrery-only
/delegate "<task>" --model <model-name> [--effort <level>]
/delegate "<task>" --worktree
/delegate "<task>" --worktree --worktree-base <rev>
/delegate "<task>" --claude-chrome-device <deviceId>
/delegate "<task>" --base mail-only --tools screen:read:windows-mcp
```

### How to read the arguments

Users type this skill tersely, often without flags: `/delegate codex terra fix the flaky test`. Read the words in this order, and never invent a child name from them.

| Word in the arguments | Meaning |
| --- | --- |
| `codex` | `--codex` (a Codex child) |
| `claude` | a Claude child (the default) |
| `sol`, `terra`, `luna`, `astra` | Codex model shorthand: `--codex --model <word>`. each follows the newest eligible version of its family in the fresh local catalog; see the Codex model catalog guide |
| `opus`, `sonnet`, `haiku`, `fable` | Claude model shorthand for the current model of that family: `--model <word>` |
| `Sonnet 5.5`, `sonnet-5-5`, `Opus 5.5`, `sonnet-5`, `haiku-4-5`, `fable-5-1` | A specific Claude version: `--model sonnet-5-5` and so on (the version with `-` between its numbers). It pins that version; the bare family name follows the newest |
| `low`, `medium`, `high`, `xhigh`, `max`, `ultra` | `--effort <word>` (Codex reasoning effort) |
| `--codex-mcp inherit` | Keep the user's configured MCP servers and plugins in a Codex child (the default) |
| `--codex-mcp orrery-only` | Keep authenticated ORRERY Mail and the session-binding plugin, and disable other inherited MCP servers and plugins |
| `--claude-chrome` | Start a Claude child with `--chrome` (Claude in Chrome). Claude children only |
| `--claude-chrome-device <deviceId>` | Same, and tell the child which connected browser to use |
| `--base mail-only` | Give the child ORRERY Mail and only what `--tools` selects (Claude also gets `--no-chrome` unless a browser is selected; Codex gets the `orrery-only` profile) |
| `--tools <spec>` | Add a tool; repeatable or comma separated: `browser[:<deviceId>]` (Claude in Chrome on Claude; chrome-devtools on Codex), `screen` / `screen:operate` (macOS Control via `orrery-screen`), `screen:read` (macOS View via `orrery-screen`), `screen:<read\|operate>:<server>`, `mcp:<server>` (copied, no tool approved), `mcp:<server>:all` (every tool approved, including arbitrary code on that host; only when the user asked for it) |
| anything else | part of the task text |

The child's name is never taken from the arguments. Only an explicit `--name <Adjective-Scientist>` names a child; otherwise the registration helper picks one. A word such as `terra` is a model, not a name.

Model defaults: Claude children use the current Opus, the same model `--model opus` resolves to. Codex omission uses the configured model and effort defaults, or the existing built-in policy when unset.

For Codex, when no default is configured, the initial default is `gpt-6.1-sol` with selected CLI 0.159.0+, or `gpt-6-sol` on an older CLI; unknown versions use fresh catalog evidence for the initial decision. If that ID is absent from the selected `CODEX_HOME/models_cache.json`, choose the next cached candidate in order: `gpt-6.1-sol` → `gpt-6-sol` → `gpt-6-luna` → `gpt-5.6-terra` → `gpt-5.6-luna`. Expired caches can lower the default, while candidate additions and effort metadata still require a cache fetched within 300 seconds. An older CLI never moves up to GPT-6.1 Sol. Missing, corrupt, unreadable or future-dated caches, and snapshots without a next candidate, preserve the existing default. Explicit formal IDs are never substituted. Report both IDs and the reason to the operator when the default changes; stale-cache notices also include `fetched_at` and guidance to start `codex` once to refresh the list. Cache `identity` is not checked against the current login, so retained snapshots after an account switch may differ from current access; fallback does not prove authorization.

Resolve the CLI and model together before registration with the public `resolve` command below (use `""` for omission). It uses the same environment → saved `env.sh` → usable PATH selection and child login shell as the spawner. Pass the returned formal ID to both the registration helper and `spawn_child.sh`, so the roster and running process agree, and pin the returned `AGENTSTACK_CODEX_BIN` for the spawn. Pass `--effort` only when explicitly requested. Do not derive the omitted default from candidate order.

Claude models: the launcher resolves `opus` / `sonnet` / `haiku` / `fable` (and omission) to the model the local Claude Code catalog names as current for that family, or its bundled table when the catalog cannot be used, and prints which one it chose. When the user names a version ("Sonnet 5.5"), pass that version (`sonnet-5-5` or the formal `claude-sonnet-5-5`), not the bare family name: a family name follows whatever is newest, which is not always the version the user asked for. To get the formal IDs for the registration helper, run:

```bash
python3 "$AGENTSTACK_HOME/dashboard/claude_models.py" aliases   # family<TAB>model<TAB>source<TAB>note
```

Register the formal ID, and pass the same ID to `spawn_child.sh` with `--model`.

MCP defaults are deliberately backward-compatible: omit `--codex-mcp` or use `--codex-mcp inherit` to preserve the user's configured MCP/plugin surface. Use `--codex-mcp orrery-only` for a Codex child whose task needs shell/files plus ORRERY coordination but no inherited browser, application, or account tools. This is an explicit capability reduction: do not select it when the task depends on a plugin skill or any non-ORRERY MCP server.

## Resume an existing child with different tools

A tools-changing resume succeeds when tmux/the terminal accepts startup; it does not wait for shell bootstrap/authentication. A later failure keeps the committed tools record for the next resume. The final child report/receipt confirmation in this procedure must not be skipped.

Route `/delegate --resume <NAME> [--base default|mail-only] [--tools <spec>]` here **before preregistration**. This changes an existing child, so do not name, register or spawn a new agent.

1. Agree on a work boundary over ORRERY Mail, let the child save its work, and release its reservations. Send instructions through Mail; never through its tmux pane.
2. Use the dashboard `POST /api/exit` for that exact child, then confirm its category is `gone` or `finished` using `GET /api/agents`. Do not change tools while it is running or its state is unknown.
3. Run `"${AGENTSTACK_HOME:-$HOME/.agentstack}/bin/agentstack-resume" <NAME> --tools <spec>` (same repeated/comma grammar as spawn). `--clear-tools` removes extra tools; `--base` alone retains existing tools. `--detached` avoids opening a terminal. A provided tools list replaces the whole list, so include choices you want to keep. Omitted base retains the child's base; omitting both preserves its selection. Installer defaults are never added on resume.
4. Require a successful API response, then ask the resumed child over ORRERY Mail to confirm the same conversation and actually call the needed tool. API success confirms startup, not a successful MCP call. Report an unavailable tool without claiming it works or launching a substitute child silently.

Only retained Claude/Codex CLI children are supported; standalone/legacy/conversation-only entries and Codex App refuse changes. The native session ID and directory stay the same. The API serializes changes and restores that generation's previous selection/generated settings when startup fails. A crash leaves a pending generation fail-closed; use the documented recovery in `docs/delegation.md` rather than editing private state or reading tokens. Claude resume with newly attached Chrome MCP was verified on 2.1.289; Codex 0.159.2 did not reflect changed tools in calls on resume: native `/mcp` connected inventory was visible but the model reported the tool unavailable. This is an unresolved known limitation; do not claim Codex mid-task tool addition works.

## 1. Analyze Risk Before Spawning

Before starting the child, write down a brief risk profile:

- Target resources: exact files, directories, APIs, databases, browser tabs, or external tools the child may touch.
- Exclusivity: whether each resource must be reserved exclusively.
- Likely stuck points: startup, inbox read, dependency setup, long tests, ambiguous decisions, permission prompts, or external services.
- Sensitivity and reversibility: whether the task could overwrite data, delete files, publish content, spend money, or call outside services.
- Monitoring interval: high risk should be watched more frequently than low risk.

Suggested monitoring cadence:

| Risk | Startup checks | Steady-state checks |
| --- | --- | --- |
| high | every 1 minute until stable | every 2 minutes |
| medium | every 1 minute until stable | every 3 minutes |
| low | every 1 minute until stable | every 5 minutes |

For file edits in a shared project, reserve the relevant paths before spawning when an ORRERY Mail reservation tool is available.

## 2. Prepare The Child Task

Give the child a short role label and a concrete task description. Keep them separate:

| Field | Purpose |
| --- | --- |
| `role` | Short dashboard label, such as `api-migrate`, `review`, `tests`, or `docs` |
| `task` | Concrete instruction stored in a task file and embedded in the launch prompt |
| `group` | Shared cluster name for a set of related child agents |

Use the following task template for every harness, including tasks sent through the dashboard API. Include the same completion and waiting instructions when adapting the template.

```markdown
## Role: <role>
## Task summary: <same task text used for register_agent.task_description>

## Work
<specific request, constraints, files, and expected output>

## Coordination
- Use project_key from `$PROJECT_KEY` or `$AGENTSTACK_PROJECT_KEY`: <value if known>.
- Registration is already complete; do not call ensure_project, register_agent, or fetch_inbox.
- Treat the launch prompt and its embedded task as canonical. There is no task mail.
- Do not modify files outside the declared scope.
- Before reporting, call `show_files` with the reports, figures or screenshots the parent or the person should look at.
- Report completion to <parent-agent-name> with `send_message` at importance `high`, including changed paths, summary, and verification.
- After sending your completion report or a question that blocks your work, end your turn and keep the session open. Replies arrive as ORRERY Mail notifications. Do not wait in a sleep loop.
```

Use generic task examples such as code review, API migration, test-suite repair, documentation cleanup, or data import validation. Avoid embedding organization-specific project lore in the delegated task unless the current user request requires it.

## 3. Register, Open Contact, Reserve, And Spawn

### Who does what

Registering a child is a separate identity's lifecycle, not a re-registration of
yourself. The rules against running a helper, registering again or reading a
token file are about **your own** identity; they never forbid pre-registering a
child.

| Operation | Route |
| --- | --- |
| Your own messages, `whois` and reservations | The ORRERY Mail connection you were given. With a bound proxy, use its tools exactly as their schema says; do not add caller identity, project or token fields |
| Registering the new child identity | The shell helper `agentstack-preregister-child` (below). It registers the child with its own new token inside the helper; you never see or pass a token, and it does not use your proxy |
| Starting the child | `spawn_child.sh --pre-registered <name> --child-token-file ... --embed-task --task-file ...` |
| Re-registering yourself | Never as part of delegation. If your own proxy fails, report that; do not switch to a helper or raw tools for yourself |
| Contact approval for a restrictive policy | Only when it is actually needed (step 4), through the contact tools you have or the operator |

**What this skill needs:** a shell (for the helper and the launcher) and your
own send/fetch connection. A bound proxy that has no `register_agent`,
`ensure_project` or contact tools is the normal case and is **not** a reason to
stop: the helper does the registration.

This is the canonical flow, not one option among interchangeable transports.
If the preregistration helper or the launcher is missing or fails,
report the exact failure and stop delegation. Do not inspect mailbox files or
the ORRERY Mail database, start an ad hoc watcher/poll loop, inject the task into
tmux, use a built-in child tool, or invoke the launcher's direct mode as a
substitute.

For a Codex child, resolve the model before step 3 in the same shell environment that will run the launcher. Use `resolve ""` by default. Replace the empty argument with the requested model only when the user specifies one.

```bash
CODEX_LAUNCH_POLICY="$(python3 "$AGENTSTACK_HOME/dashboard/codex_models.py" resolve "")" || exit 1
CODEX_MODEL="$(printf '%s' "$CODEX_LAUNCH_POLICY" | python3 -c 'import json,sys; print(json.load(sys.stdin)["model"])')" || exit 1
CODEX_BIN="$(printf '%s' "$CODEX_LAUNCH_POLICY" | python3 -c 'import json,sys; print(json.load(sys.stdin)["codex_bin"])')" || exit 1
```

The JSON also reports `cli_version` and `default_source` for diagnosis, plus `model_note` when the implicit default changes. The same notice is printed to stderr, so capturing the JSON does not hide it. Preserve that output and relay the change to the operator; do not silently discard it. An empty `codex_bin` means resolution did not find a usable CLI within its short budget; the version-unknown initial decision then uses fresh catalog evidence, and a valid older snapshot can still lower the default. The launcher retains its own usability checks and reports a missing CLI before starting a child.

1. Verify `AGENTSTACK_PROJECT_KEY` is set to the shared project key, not a random cwd.
2. Let the helper name the child. Omit `--name` and it draws a free `Adjective-Scientist` name from the same picker top-level registration uses, so the name always has a dashboard portrait. Only pass `--name` when the caller needs a specific existing identity; an off-list name is accepted with a warning (no portrait), or rejected outright under `AGENTSTACK_STRICT_AGENT_NAMES=1`.
3. Pre-register the child with a child-owned token and write that token to a temporary 0600 file. Prefer the helper so the parent LLM never sees the token:

   ```bash
   CHILD_TOKEN_FILE="$(mktemp "${TMPDIR:-/tmp}/agentstack-child-token.XXXXXX")"
   chmod 600 "$CHILD_TOKEN_FILE"
   trap 'rm -f "$CHILD_TOKEN_FILE"' EXIT

   CHILD_NAME="$("${AGENTSTACK_PREREGISTER_CHILD:-$AGENTSTACK_HOME/bin/agentstack-preregister-child}" \
     --project-key "$AGENTSTACK_PROJECT_KEY" \
     --program "claude-code" \
     --model "<model-name>" \
     --task-description "<task summary>" \
     --token-file-out "$CHILD_TOKEN_FILE")"
   ```

   The helper prints the registered name; use `$CHILD_NAME` from here on rather than a name you chose yourself.
   For a Codex child, pass `--program "codex" --model "$CODEX_MODEL"`, using the resolved formal ID above. Do not pass `--name` just because the user typed a word you do not recognize.
   Do not paste the token into the inbox message, prompt text, shell history, or a command-line argument.
4. Contact policy. The registration helper sets the child's `contact_policy` to `open` by default, but that is best effort and an environment override can change it, and `whois` does not show policies. So you usually **cannot confirm** either side's policy before spawning. That is not a reason to stop:
   - **You know a side is restrictive** (the user or operator said so, or an earlier message to or from this child was rejected by contact policy): complete a contact handshake or approval before spawning, with the contact tools you have or through the operator.
   - **Unknown (the usual case), or both open:** proceed with the spawn. Missing contact tools are not a reason to stop.
   - **A message is actually rejected by contact policy** (the child reports it cannot reach you, or your send fails with a contact-policy error): report that exact error to the operator and resolve it through a handshake or approval. Do not change your own or the child's `contact_policy` on your own, and do not switch to another transport.
5. Reserve file paths if the task edits shared resources.
6. Write the complete task to a mode `0600` temporary file without shell interpolation. A quoted heredoc delimiter keeps backticks and `$()` literal:

   ```bash
   TASK_FILE="$(mktemp "${TMPDIR:-/tmp}/agentstack-task.XXXXXX")"
   chmod 600 "$TASK_FILE"
   trap 'rm -f "$CHILD_TOKEN_FILE" "$TASK_FILE"' EXIT
   cat > "$TASK_FILE" <<'AGENTSTACK_TASK'
   <complete task text>
   AGENTSTACK_TASK
   ```

   Do not also call `send_message` with a task request. In embedded mode the launch prompt is the sole canonical task; task mail would create a second, potentially divergent source of authority. The child still uses `send_message` for its **completion report** at `importance="high"`. Leave routine progress notes and non-urgent questions at the default importance.

Then spawn the pre-registered child:

```bash
PARENT_AGENT="<parent-name>" bash "${AGENTSTACK_SPAWN_SCRIPT:-$AGENTSTACK_HOME/hooks/spawn_child.sh}" \
  --pre-registered "<child-name>" \
  --child-token-file "$CHILD_TOKEN_FILE" \
  --embed-task --task-file "$TASK_FILE" \
  "<working-directory>"
```

For a Claude child with a chosen model, add `--model "<formal Claude ID>"` (the same ID you registered) before the working directory.

For a Codex child, pass the same resolved formal model ID used for registration. Pass `--effort` only when explicitly requested; otherwise the launcher resolves the configured default. Without `--model`, the launcher resolves the configured default or the built-in CLI compatibility and cache policy regardless of what was registered. Resolve omission before registration with `resolve ""`, relay any fallback notice to the operator, pass `$CODEX_MODEL` to both steps, and pass `$CODEX_BIN` to this launch:

```bash
AGENTSTACK_CODEX_BIN="$CODEX_BIN" PARENT_AGENT="<parent-name>" bash "${AGENTSTACK_SPAWN_SCRIPT:-$AGENTSTACK_HOME/hooks/spawn_child.sh}" \
  --pre-registered "<child-name>" --codex --model "$CODEX_MODEL" \
  --child-token-file "$CHILD_TOKEN_FILE" \
  --embed-task --task-file "$TASK_FILE" \
  "<working-directory>"
```

When the user selected `/delegate --codex-mcp orrery-only`, add the same `--codex-mcp orrery-only` to that launcher command. Omit it for the backward-compatible `inherit` default.

When the user selected `/delegate --base` or `--tools`, add exactly the same flags to the launcher command, for Claude or Codex. Never add a tool, a server name or `mail-only` the user did not ask for. With a selection the launcher stops before tmux when it cannot apply it (no Mail proxy, a server it cannot copy, `mail-only` where the macOS computer use is enabled, read only for a server not in the table); report that error to the user instead of retrying without the flags. See docs/delegation.en.md (Choosing the tools a child gets).

When the user selected `/delegate --claude-chrome` or `--claude-chrome-device <deviceId>` for a Claude child, add the same flag to the launcher command. Never pick a deviceId yourself: pass only the one the user gave. Without either flag the launch is unchanged and the child inherits the user's Claude settings. The deviceId is an instruction the child follows, not a lock on other browsers; see docs/delegation.en.md.

`spawn_child.sh --embed-task` requires `--pre-registered`, and `--task-file` takes precedence over a positional task. The launcher reads the file before starting tmux, adds the child and parent names, spawn time, project key, and completion-report instruction, then injects the same canonical prompt into Claude or Codex. It warns on stderr not to send task mail.

`spawn_child.sh --pre-registered` will refuse to start without a child-owned token file or existing `AGENTSTACK_RUNTIME_DIR/child-agents/<child-name>.json` state. It intentionally ignores any ambient `CHILD_REGISTRATION_TOKEN` from the parent so the parent's owner token is not forwarded to the child.

## 4. Worktree Mode

Use `--worktree` when the child should edit in an isolated git worktree instead of the parent's working tree.

Behavior:

- The child runs in a persistent worktree directory below `${AGENTSTACK_WORKTREE_ROOT:-${AGENTSTACK_HOME:-$HOME/.agentstack}/worktrees}`.
- The child uses a new branch such as `exp/<child-name>`.
- The parent decides later whether to merge, cherry-pick, or discard the result.
- The worktree is outside the normal project directory, so the child must be told to use `$PROJECT_KEY` or `$AGENTSTACK_PROJECT_KEY` for ORRERY Mail project identity.

Use `--worktree-base <rev>` when spawning several children that must share the same baseline:

```bash
/delegate "approach A" --worktree --worktree-base main
/delegate "approach B" --worktree --worktree-base main
```

After verification, clean up from the source repository:

```bash
git worktree remove "${AGENTSTACK_WORKTREE_ROOT:-${AGENTSTACK_HOME:-$HOME/.agentstack}/worktrees}/<child-name>"
git branch -d exp/<child-name>
```

Use `-D` only when intentionally discarding the branch.

## 5. Annotate The Dashboard

After registering the child, add role metadata to the dashboard. This is best-effort; spawning can continue if the dashboard is down.

When you give the child new work — a follow-up task, a fix, or a review — rewrite its `role` in the same turn so the roster shows the current assignment. Give a child that has finished and is waiting a role that makes the wait visible, such as `waiting`. Roles are text-only; do not attach an emoji to one.

```bash
curl -s -f --max-time 2 -X POST "http://127.0.0.1:${AGENTSTACK_PORT:-8770}/api/annotate" \
  -H "Content-Type: application/json" \
  -d '{"name":"<child-name>","role":"review-auth"}' \
  || echo "[warn] dashboard annotation skipped" >&2
```

Endpoint:

```text
http://127.0.0.1:${AGENTSTACK_PORT:-8770}/api/annotate
```

Single child:

```bash
curl -s -f --max-time 2 -X POST "http://127.0.0.1:${AGENTSTACK_PORT:-8770}/api/annotate" \
  -H "Content-Type: application/json" \
  -d '{"name":"<child-name>","role":"api-migrate","group":"api-v2"}' \
  || echo "[warn] dashboard annotation skipped" >&2
```

Several children in the same group:

```bash
for spec in \
  'BlueLake|schema|api-v2' \
  'GreenStone|client|api-v2' \
  'RedField|tests|api-v2'
do
  IFS='|' read -r name role group <<< "$spec"
  curl -s -f --max-time 2 -X POST "http://127.0.0.1:${AGENTSTACK_PORT:-8770}/api/annotate" \
    -H "Content-Type: application/json" \
    -d "$(printf '{"name":"%s","role":"%s","group":"%s"}' "$name" "$role" "$group")" \
    || echo "[warn] annotation skipped for $name" >&2
done
```

You may also annotate the parent so the dashboard groups the parent and children together:

```bash
curl -s -f --max-time 2 -X POST "http://127.0.0.1:${AGENTSTACK_PORT:-8770}/api/annotate" \
  -H "Content-Type: application/json" \
  -d '{"name":"<parent-name>","role":"lead","group":"api-v2"}' \
  || true
```

If you need to clear a label, send an empty value to `http://127.0.0.1:${AGENTSTACK_PORT:-8770}/api/annotate`.

## 6. Monitor Progress

Primary completion signal: the child sends an ORRERY Mail message to the parent. It reaches you as a notification in your session; if the notification says the body is complete, act on it without a `fetch_inbox`.

### Waiting for the child

Do not improvise a wait. A `fetch_inbox` polling loop consumes the push notification's dirty bit (the reply then sits unread), and a pane-diff or `sleep` loop keeps firing after the child is done. Choose one of three patterns:

1. **Send and move on** (default): keep working; the completion report arrives as a notification.
2. **Background await**: when you must be woken by the reply but have other work, run the bundled primitive in the background and let its completion wake you. A dsh, Hermes or Antigravity parent must not run it in the foreground; end the turn instead and wait for the notification.

   ```bash
   "$AGENTSTACK_HOME/bin/agentstack-await-reply" --agent-name "$AGENT_NAME" \
     --from "$CHILD_NAME" --after-id <id of the task message you sent> --timeout 1800
   ```

   It prints the reply as JSON and exits 0, or exits 124 on timeout.
3. **Blocking await**: the same command in the foreground, only when your next step depends on the reply's content.

### Startup race

This applies only when the task travels by mail (a child launched without the embedded task). Such a child can start before its task message is committed and see an empty inbox. Tell it in the launch prompt to wait ten seconds and fetch once more before reporting "no task"; if you still receive that report, resend the task with `send_message` rather than letting the child guess from its cwd.

### Backup monitor

Schedule monitor checks with the installed monitor script:

```bash
bash "$AGENTSTACK_HOME/hooks/monitor_child_agent.sh" \
  --child "<child-name>" \
  --risk "<low|medium|high>" \
  --resources "<resource-csv>" \
  --parent "<parent-name>" \
  --mode auto
```

Monitor exit codes:

| Code | Meaning | Parent response |
| --- | --- | --- |
| 0 | healthy | keep watching |
| 10 | shell prompt returned | fetch inbox and verify completion |
| 11 | session missing | inspect inbox and tmux history |
| 20 | warning only | report or intervene if repeated |
| 30 | soft stop sent | inspect the child before continuing |
| 40 | process group frozen | decide whether to resume or terminate |
| 50 | session killed | report failure and recover manually |

Dangerous command detection in the monitor is passive by default. It runs only when `AGENTSTACK_MONITOR_DANGER_CHECK=1`.

Known false positives — check the pane before acting on a code:

- **Exit 10 between tool calls.** The shell-return check matches a trailing `❯`, and the Claude Code REPL prompt is also `❯`, so a healthy child can return 10 on every tick. Treat 10 as "verify", not "done": completion is the inbox report plus your own inspection of the output.
- **Exit 30 on a benign `rm -rf`.** Build steps delete `__pycache__`, `dist/`, `node_modules/` and similar. Read the actual command in the pane; if it is a build artifact, delete the cron entry, tell the child to continue, and do not escalate.
- **Text sitting in the child's input box** may be Claude Code's automatic prompt suggestion, which `capture-pane` renders like typed input. Do not diagnose an unsubmitted `Enter` from that alone; if it matters, send one harmless character and see whether it appends.

### Manage the child's context

The child is busy with its task and will not choose a good moment to compact. That is the parent's job. Both Claude Code and Codex auto-compact, so a low `Context NN% left` in the pane footer is not an emergency and is never a reason to interrupt work in progress. Compact deliberately at task boundaries instead: when the child is idle at its prompt, its results are persisted (mail report, files, log), and the next task benefits from a fresh head (new code to review, a different subsystem, after a long trial-and-error). `/compact` is a REPL command, so this is the one case where a keystroke is sent to the pane:

```bash
tmux send-keys -t "$CHILD_NAME" -l "/compact"; sleep 0.3; tmux send-keys -t "$CHILD_NAME" C-m
```

In global mode, use the shared client instead of the legacy keystroke command: `agentstack-runtime-client target --context <parent-context> --agent-id <child-id> --print`, followed by `send-compact` with the returned `--confirm-state-digest`. The child must be positively idle with an empty input box. Work/unknown refuses with `TMUX_TARGET_NOT_IDLE`; any input text, including suggestions and placeholders, refuses with `TMUX_TARGET_INPUT_NOT_EMPTY`. **Known limitation:** Claude compact is often refused because suggestions look like drafts; no color heuristic is used. Wait for a subsequent empty-idle prompt or let automatic compact run. Never clear the input with `send-keys` or inject a harmless character to distinguish suggestions. Exit 3 means submission outcome unknown, not safe-to-retry; inspect target/capture and explicitly reconfirm, accepting possible duplication. Child instructions still go through Mail.

Then send the next task with `send_message`; the child re-orients from the files and mail the task points to.

## 7. Completion Handling

When completion is detected:

1. Stop any cron monitor for the child.
2. Fetch the child's completion message.
3. Read or inspect the changed artifacts yourself.
4. Run focused verification when feasible.
5. For implementation changes, run a doc-sync pass and update README or
   managed docs (`claude/CLAUDE.md`, `codex/AGENTS.md`) when behavior changed.
6. Release file reservations.
7. Report the verified outcome to the user. Call `show_files` with the files or images the user should look at (the child's report, figures, screenshots), so they open from the cockpit's History.

If the child reports uncertainty, partial completion, or skipped tests, preserve that information in your report.

### Reuse before you retire

Do not retire a child the moment it reports. Sending a related follow-up task to the same child with `send_message` skips the spawn cost (tmux window, registration, bootstrap), keeps the context of the previous work, and keeps the parent-child edge on the dashboard. Reuse while the child still has roughly half its context; below that, compact it at the boundary (above) or spawn a fresh child for the next task. Reviewer children in particular stay alive so additional review angles go to the agent that already read the code.

When you send the follow-up, [update the child's dashboard role](#5-annotate-the-dashboard) in the same turn, including for children launched through the dashboard API. Include `group` if the assignment moved to another group.

When a child is truly finished, end its tmux session; `cleanup-child-agent.sh` retires the registration and removes its runtime files. Retire only agents you spawned and named explicitly.

## 8. Codex Child Notes

Codex children differ from Claude Code children in a few operational details:

- Codex may use a different REPL prompt, so monitor logic must avoid treating a visible input prompt as proof of completion.
- Instructions, follow-ups and corrections go to the child over `send_message`, never by typing into its pane: keystrokes can land in the input box without submitting, nothing records that they arrived, and a human then has to press Enter for you. The only pane keystroke the parent sends is `/compact` (section 6), as text and `C-m` in separate calls.
- Codex may be sandboxed differently from Claude Code; include test commands and allowed paths explicitly in the task.
- With `--embed-task` (this skill's flow) the launch prompt is the canonical task, exactly as for a Claude child: there is no startup inbox ritual. The child reads its inbox later only when it is told a message is waiting, or when the task needs it. Reservations taken through your proxy belong to you; a child that edits files takes its own.

## 9. Shared Resource Coordination

For files, prefer ORRERY Mail file reservations.

For non-file resources such as a single browser tab, hardware device, local service, or database writer, use a simple acquire/release protocol over ORRERY Mail:

- Send `<RESOURCE>_ACQUIRE: <key>` to the relevant agents.
- Check recent inbox messages for an unreleased acquire from another agent.
- Back off when the resource is held.
- Send `<RESOURCE>_RELEASE: <key>` when done.

Use acquire/release pairing rather than a short time window. Long legitimate operations should not be mistaken for stale locks.

## Principles

- Delegate only bounded work with clear ownership.
- Keep project identity stable with `$AGENTSTACK_PROJECT_KEY`.
- Messages, never raw tmux injection (the sole exception is `/compact`).
- Wait with `agentstack-await-reply` or not at all; never with a loop of your own.
- A child is reused before it is retired, and compacted at task boundaries, not mid-task.
- Watch startup closely, then adjust cadence by risk.
- Verify the child's output before reporting it as done.
