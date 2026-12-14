---
name: delegate
description: Start, spawn or delegate to a child Claude, Codex, dsh, Hermes or Antigravity agent and talk to it. Use this whenever the user asks for a child, sub or helper agent, or to have one do something (a task, review, research, or a game), instead of the harness's built-in subagent tool (Claude Code's Agent or Task tool, agent teams, or an equivalent); talk to the child only over ORRERY Mail send_message, not a built-in SendMessage. Prepares risk-aware instructions, spawns the child, annotates it in the dashboard, monitors progress, and verifies completion.
allowed-tools: Bash, CronCreate, CronDelete, CronList, Read, Grep, Glob, mcp__orrery-mail__send_message, mcp__orrery-mail__fetch_inbox, mcp__orrery-mail__set_contact_policy, mcp__orrery-mail__macro_contact_handshake, mcp__orrery-mail__respond_contact, mcp__orrery-mail__file_reservation_paths, mcp__orrery-mail__release_file_reservations, mcp__orrery-mail__renew_file_reservations
user-invocable: true
---
# Delegate A Task

Use this skill when the user asks you to delegate work to another agent, spawn a child agent, or run a parallel implementation/review/research task.

Do not use the harness's built-in subagent tool (Claude Code's Agent or Task tool, or an equivalent), agent teams, or `SendMessage` / `ListAgents` for this: those tools can reach a child's tmux session, but nothing goes through ORRERY Mail, so the child has no inbox record and the dashboard shows no conversation. Every message to the child, and every reply you send it, goes through the ORRERY Mail `send_message` you were given; its exact tool name follows the connection's actual schema (for example `mcp__orrery-mail__send_message`, `mcp__orrery_mail__send_message` or `agentstack.send_message`), and a different prefix is not a missing connection. If the spawn API fails, or you have no ORRERY Mail send and fetch tools at all, report that exact failure and stop; do not fall back to a built-in agent or another transport.

The goal is not only to launch a child. The parent agent remains responsible for scoping the task, reducing collision risk, monitoring the child, reading the result, and reporting a verified outcome to the user.

## Naming Rules

Omit `name` for an available Adjective-Scientist name. Use the returned `child_name` for status checks and verify that the completion message comes from that name.

## Usage

```bash
/delegate "<task>"
/delegate codex terra "<task>"
/delegate claude sonnet "<task>"
/delegate "<task> in a worktree based on main"
```

### How to read the arguments

Users type this skill tersely, often without flags: `/delegate codex terra fix the flaky test`. Read the words in this order, and never invent a child name from them.

| Word in the arguments | Spawn API fields |
| --- | --- |
| `codex` | `provider: "codex"`, `harness: "codex-cli"` |
| `claude` | `provider: "claude"`, `harness: "claude-code"` (the default) |
| `sol`, `terra`, `luna`, `astra` | Set `model` to the formal ID for the newest eligible version of its family in the Codex catalog. Select the Codex provider and harness. |
| `opus`, `sonnet`, `haiku`, `fable` | Set `model` to the formal ID for the current version of that Claude family. |
| A specific model version or formal ID | Set `model` to the exact catalog ID for that version. |
| `low`, `medium`, `high`, `xhigh`, `max`, `ultra` | Set `effort` when the selected model and harness offer that value. |
| A requested working directory or worktree | Set `dir` for the directory or `worktree: true` for isolation. Use `worktree_base` for a requested revision. |
| Anything else | Include it in `task`. |

The child's name is never taken from the arguments. Set `name` only when the user explicitly requests a child name. A word such as `terra` is a model, not a name.

Resolve model shorthands against the selected provider's current catalog. Use its `default_model` when the user leaves the model open and omit `effort` to keep the native default. Explicit formal IDs are never substituted.

Choose Browser and Computer use in the [required line in section 2](#2-prepare-the-child-task).

## Resume an existing child with different tools

A tools-changing resume succeeds when tmux/the terminal accepts startup; it does not wait for shell bootstrap/authentication. A later failure keeps the committed tools record for the next resume. The final child report/receipt confirmation in this procedure must not be skipped.

Route `/delegate --resume <NAME> [--base default|mail-only] [--tools <spec>]` here before preparing a spawn request. This changes an existing child, so do not name, register or spawn a new agent.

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

For file edits in a shared project, assign exclusive paths and tell the child to reserve them through ORRERY Mail before editing. Coordinate any reservations you already hold.

## 2. Prepare The Child Task

Decide which tools the task needs **before** looking up candidates. Fetch the catalog once per selection. Use `curl -sS "http://127.0.0.1:${AGENTSTACK_PORT:-8770}/api/spawn-names?view=models"` only for Auto naming when neither tool is needed. Record both as Off. Accept a full reply from older servers. Otherwise omit the query and use the full catalog once, even if the requested tools turn out to be unavailable. Reuse that same response in section 3.

Record `Browser: <off|temporary|personal|ego>, Computer use: <off|view|control> — <reason>` before every spawn. For requested tools check `browser_modes` and `computer_modes` in the full response. The Browser key for `codex-cli` is `codex`, and for Gemini it is `antigravity`. Off is always a choice.

- Choose Browser `temporary` for UI, layout, or web page verification. Use `personal` only when the task needs the authorized browser profile and the catalog shows it is available.
- Choose `ego` when the task calls for ego lite and the catalog offers it for the delegated harness. Check `browser.ego.parented_harness_reasons` when present. Use the catalog's `browser.public_profile` for a no-sign-in task or an authorized entry in `browser.login_profiles` when sign-in is needed. Include the chosen sign-in mode or profile in the reason. If the catalog has no suitable profile, record that reason and choose Off.
- Choose Computer use `view` to inspect desktop apps or `control` when the task needs authorized interaction.
- Choose `off` for each tool the task can do without. When a needed mode is unavailable, choose Off and relay the catalog's reason verbatim to the user and child. Check `browser.harness_reasons`, `browser.temporary.reason`, `browser.personal.status_by_harness`, `personal_browser_status`, or `computer_use_reason` as applicable. If the catalog gives no reason, state which mode it does not offer for the selected harness.

Include the chosen ORRERY tool modes and any catalog reason in the child's task. When visual verification matters, tell the child it may use another available, authorized method. Ask it to report any visual check it could not perform.

Give the child a short role label and a concrete task description. Keep them separate.

| Field | Purpose |
| --- | --- |
| `role` | Short dashboard label, such as `api-migrate`, `review`, `tests`, or `docs` |
| `task` | Concrete instruction read from a local task file and delivered by the API |
| `group` | Shared cluster name for a set of related child agents |

Assume a child on any model may find a better approach than yours. Lead with the goal, constraints and what failed last time. Leave the method open. If you share ideas, put them last under `Examples` and include the invitation below. Otherwise omit that section.

Use the following task template for every harness, including tasks sent through the dashboard API. Include the same completion and waiting instructions when adapting the template.

```markdown
## Role: <role>
## Task summary: <short description of the work>

## Work
<goal and expected output>
<constraints and files in scope>
<what failed last time, if applicable>

If you disagree or suggest an alternative, give a one-line conclusion, supporting numbers, what you would give up, and whether the user needs to decide.

## Tools
- ORRERY Browser: <mode>. Computer use: <mode>.
- <Catalog reason for any requested tool unavailable on this launch.>

## Coordination
- Use project_key from `$PROJECT_KEY` or `$AGENTSTACK_PROJECT_KEY`: <value if known>.
- Use the assigned registration and follow the startup instructions to read the canonical task.
- Do not modify files outside the declared scope.
- Before reporting, call `show_files` with the reports, figures or screenshots the parent or the person should look at.
- Report completion to <parent-agent-name> with `send_message` at importance `high`, including changed paths, summary, and verification.
- After sending your completion report or a question that blocks your work, end your turn and keep the session open. Replies arrive as ORRERY Mail notifications. Do not wait in a sleep loop.

## Examples
Propose at least one idea of your own. You may replace all of these examples.
<parent's ideas>
```

Use generic task examples such as code review, API migration, test-suite repair, documentation cleanup, or data import validation. Avoid embedding organization-specific project lore in the delegated task unless the current user request requires it.

If you know either side has a restrictive contact policy, use the available contact tools or coordinate approval with the operator. You usually **cannot confirm** either side's policy. **Unknown (the usual case), or both open:** proceed with the spawn. If Mail rejects a message, report its exact error and resolve it through the contact approval process. Do not change your own or the child's `contact_policy` on your own.

<!-- native-delegate:start -->
In Antigravity CLI, open the installed `delegate` skill from the path shown in
`/skills` and read the full `SKILL.md` before launching a child. Read through the
monitoring, verification, and reuse steps even if the loaded excerpt ends early.

## Active Mail instance

When the installed local Mail connection is in instance scope, give the child
its assigned working directory and the physical absolute paths it will edit.
Use the dashboard spawn API and the actual Mail tool schema. The installed
connection supplies the coordination scope. The legacy project instructions
below apply while the local connection is in project mode.

A bound Gemini/Antigravity proxy names its reservation tools `reserve_files`,
`renew_reservations` and `release_reservations`, not the raw Mail
`file_reservation_paths` / `renew_file_reservations` /
`release_file_reservations`. Use the names the loaded schema shows; a raw-Mail
name that this connection does not publish is not a missing connection.

## 3. Spawn through the dashboard API

Use `POST /api/spawn` for every parent and child harness. The API registers the child, delivers its task and starts the selected harness. Use the shell with your normal approvals and your existing ORRERY Mail connection. If either fails, report the exact failure and stop delegation.

- For a **Claude or Codex child**, select `provider: "claude"` with `harness: "claude-code"` or `provider: "codex"` with `harness: "codex-cli"`.
- For a **DeepSeek, Local (Strata), or OpenCode Go child**, select the connection's exact catalog `id` and its available `dsh` or `hermes` harness.
- For an **Antigravity child**, select `provider: "gemini"` and the catalog's Antigravity entry. Set `DELEGATE_RESOURCES` to a comma-separated list of repository-relative paths. The launcher creates a worktree and holds those reservations.

Complete sections 1–2 before sending the request.

1. Reuse the `/api/spawn-names` response from section 2 without another GET. Select the provider's exact `id` and formal model ID. Model lists can contain IDs directly or rows with an `id`. Use the matching `harnesses[]` entry with `available: true` from the model row or provider. For a dynamic Local row (`dynamic_models: true`), copy both `url_index` and `url_key` from the selected model. Without both fields the API refuses the spawn as `spawn_pair_unavailable`. Report the reason for an unavailable model or harness. If the user's choice is ambiguous, ask which provider and model they intend.
2. Prepare the complete task in a file, including scope, expected result and a completion report to the parent over ORRERY Mail. Set `parent` to your own ORRERY name. If the shell has no `AGENT_NAME`, use the session's bound `runtime_status` when available and supply its verified name as `AGENT_NAME` to the example. Stop if your identity is unresolved. Run from the parent's working directory and set `DELEGATE_DIR` to an existing absolute directory if the task specifies one. Set `DELEGATE_PROVIDER`, `DELEGATE_MODEL`, and `DELEGATE_TASK_FILE`. For Gemini use the resource and effort inputs above. For other providers set `DELEGATE_HARNESS` to the selected harness ID. Set `DELEGATE_URL_INDEX` and `DELEGATE_URL_KEY` only for a dynamic Local row. Set `DELEGATE_BROWSER` and `DELEGATE_COMPUTER` to the choices recorded in section 2. For `personal`, set `DELEGATE_PERSONAL_BROWSER` to the catalog's `browser.personal.id` when present. For `ego`, set `DELEGATE_EGO_AUTH` to `public` or `login`, or set `DELEGATE_EGO_PROFILE` to an exact catalog profile ID. A `login` choice with more than one available login profile needs the exact ID as well.
   Set `DELEGATE_ROLE` to the initial role from section 2. Set `DELEGATE_GROUP` if the child belongs to a group. If the catalog reports `capabilities.annotations: false`, keep the role in the task file and omit both annotation fields from the JSON.
3. Send a 0600 JSON file using curl. The quoted Python heredoc reads the task as data, preserving quotes, newlines, backticks and `$()` without shell evaluation. This uses only curl and the install prerequisite Python 3; no development fixture/helper is needed.

```bash
(
  set -eu
  : "${AGENT_NAME:?resolved parent identity required}"
  : "${DELEGATE_PROVIDER:?}" "${DELEGATE_MODEL:?}"
  : "${DELEGATE_ROLE:?initial role required}"
  DELEGATE_DIR="${DELEGATE_DIR:-$(pwd -P)}"
  : "${DELEGATE_DIR:?}" "${DELEGATE_TASK_FILE:?}" "${DELEGATE_BROWSER:?}" "${DELEGATE_COMPUTER:?}"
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
    "$DELEGATE_MODEL" "$DELEGATE_ROLE" "${DELEGATE_GROUP:-}" "$DELEGATE_DIR" "$DELEGATE_TASK_FILE" \
    "${DELEGATE_URL_INDEX:-}" "${DELEGATE_URL_KEY:-}" \
    "${DELEGATE_EFFORT:-}" "${DELEGATE_RESOURCES:-}" \
    "$DELEGATE_BROWSER" "$DELEGATE_COMPUTER" "${DELEGATE_PERSONAL_BROWSER:-}" \
    "${DELEGATE_EGO_AUTH:-}" "${DELEGATE_EGO_PROFILE:-}" <<'PY'
import json, os, pathlib, sys
(output, provider, harness, model, role, group, directory, task_file, url_index, url_key,
 effort, resources, browser, computer, personal_browser, ego_auth, ego_profile) = sys.argv[1:]
if browser not in ("off", "temporary", "personal", "ego") or computer not in ("off", "view", "control"):
    raise SystemExit("Choose a Browser and Computer use mode from the catalog")
tools = {}
if provider != "gemini" or browser != "off":
    tools["browser_mode"] = browser
if browser == "personal" and personal_browser:
    tools["personal_browser"] = personal_browser
if browser == "ego":
    if ego_auth not in ("", "public", "login") or not (ego_auth or ego_profile):
        raise SystemExit("Choose an ego lite sign-in mode or profile from the catalog")
    if ego_auth:
        tools["browser_auth"] = ego_auth
    if ego_profile:
        tools["browser_profile"] = ego_profile
if computer == "off":
    tools["screen_off"] = True
else:
    tools["screen"] = {"access": {"view": "read", "control": "operate"}[computer],
                       "server": "orrery-screen"}
payload = {"provider": provider, "model": model,
           "parent": os.environ["AGENT_NAME"], "dir": directory, "role": role,
           "task": pathlib.Path(task_file).read_text(), "async": True, "tools": tools}
if group:
    payload["group"] = group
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

Add optional fields to `payload` only when selected: `name` (omit for Auto), `worktree` / `worktree_base`, `effort`, `helper_model`, `base`. `effort` must be supported by the selected model × harness; omission keeps the native setting. `helper_model` is `same` or a formal ID in that entry's `helper_models`. Preserve the user's tool selection; do not silently add MCP servers or reduce it to mail-only. Tool choices that native config cannot express fail with a reason. Do not send `attempt_id` or the old managed task/scope fields. Field definitions are in the installed `docs/api.md`, `POST /api/spawn` section.

Antigravity's managed Browser defaults to Off when the request omits `browser_mode`. The example uses that form for an Antigravity Off choice to preserve any browser MCP already configured by the user.

4. Save the returned `child_name` before continuing. The API delivers the initial task. Send follow-up instructions over ORRERY Mail. `ok: true, pending: true` means accepted, not ready. Check `GET /api/spawn-status?name=<child_name>`: `launching` is still starting, `ready` confirms startup, and `failed` carries `error` / `detail`. Check the same name again when needed; do not repeat POST to check progress. A transport failure, `registration_retained`, or `cleanup_incomplete` is not permission to create a replacement: report it and use the known child's status, or ask the operator if its name is unknown. An unknown/expired status is not success.
5. Wait for the child's actual work report as an ORRERY Mail notification. A Claude or Codex parent may instead use the bundled `agentstack-await-reply` (section 6). A dsh, Hermes, or Antigravity parent ends its turn and waits for the notification: no foreground `agentstack-await-reply` (the 60-second command limit applies there too), no inbox polling and no scheduled monitor such as cron, which native harnesses do not have. Follow-ups use Mail, never pane injection or inbox polling. Verify the result as in section 7. When truly finished, use standard `POST /api/exit` with `{"session":"<child_name>"}` and confirm its state; common cleanup owns release/retire. Do not read token files or retire another agent. Startup readiness is distinct from task completion.

This product skill is installed at `${AGENTSTACK_HOME:-$HOME/.agentstack}/skills/delegate/SKILL.md`; read it there, without searching private runtime state. As for a Claude child, a personal skill with the same name can take its place in the native skill list. Use the native bash/terminal tool for curl and keep its normal guard/approval behavior. If an approval or hook denies it, report the reason; do not disable approvals or change transports.

検索先を今回だけ切り替える場合、上の `payload` に `web_search: "exa"` または `web_search: "searxng"` を追加します。URL・資格は共通の managed spawn manifest の設定を使います。省略時はその設定、共通設定も無ければ従来の動作です。内部 launcher の指定は `--web-search exa|searxng` ですが、delegate は上の API を使ってください。

Antigravity's Additional Terms (revised 2026-12-01) allow delegating to the unmodified `agy` harness, including headless use and Mail handoff. Do not read or reuse Antigravity OAuth credentials outside its runtime, modify or bypass the runtime, or use it as a mere model relay. See `docs/antigravity.md#gemini-consumer-terms` and https://antigravity.google/terms.
<!-- native-delegate:end -->

## 4. Worktree Mode

Set `worktree: true` when the child should edit in an isolated git worktree instead of the parent's working tree.

Behavior:

- The child runs in a persistent worktree directory below `${AGENTSTACK_WORKTREE_ROOT:-${AGENTSTACK_HOME:-$HOME/.agentstack}/worktrees}`.
- The child uses a new branch such as `exp/<child-name>`.
- The parent decides later whether to merge, cherry-pick, or discard the result.
- The worktree is outside the normal project directory, so the child must be told to use `$PROJECT_KEY` or `$AGENTSTACK_PROJECT_KEY` for ORRERY Mail project identity.

Set the same `worktree_base` revision in each spawn request when several children need a shared baseline.

After verification, clean up from the source repository:

```bash
git worktree remove "${AGENTSTACK_WORKTREE_ROOT:-${AGENTSTACK_HOME:-$HOME/.agentstack}/worktrees}/<child-name>"
git branch -d exp/<child-name>
```

Use `-D` only when intentionally discarding the branch.

## 5. Annotate The Dashboard

Include the initial `role` and optional `group` in the spawn request.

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
     --from "$CHILD_NAME" --timeout 1800
   ```

   It prints the reply as JSON and exits 0, or exits 124 on timeout.
3. **Blocking await**: the same command in the foreground, only when your next step depends on the reply's content.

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
- The API can deliver the initial task through Mail or in the launch prompt depending on the route. The launcher tells the child where to read it. Reservations taken through your proxy belong to you; a child that edits files takes its own.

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
