---
name: delegate
description: Start, spawn or delegate to a child Claude, Codex, dsh, Hermes or Antigravity agent and talk to it. Use this whenever the user asks for a child, sub or helper agent, or to have one do something (a task, review, research, or a game), instead of the harness's built-in subagent tool (Claude Code's Agent or Task tool, agent teams, or an equivalent); talk to the child only over ORRERY Mail send_message, not a built-in SendMessage. Prepares risk-aware instructions, spawns the child, annotates it in the dashboard, monitors progress, and verifies completion.
allowed-tools: Bash, CronCreate, CronDelete, CronList, Read, Grep, Glob, mcp__orrery-mail__send_message, mcp__orrery-mail__reply_message, mcp__orrery-mail__fetch_inbox, mcp__orrery-mail__set_contact_policy, mcp__orrery-mail__macro_contact_handshake, mcp__orrery-mail__respond_contact, mcp__orrery-mail__file_reservation_paths, mcp__orrery-mail__release_file_reservations, mcp__orrery-mail__renew_file_reservations
user-invocable: true
---
# Delegate a task

Only use ORRERY Mail `send_message` for child communication. Its name follows the connection's actual schema. If send/fetch is missing or launch fails, report that exact failure and stop; do not fall back to a built-in agent or another transport. Never disable approvals, edit settings to bypass a refusal, or type instructions into a pane. Never search private runtime state for a shadowed skill, read token files during normal launches, or bypass Antigravity.

After reading this skill, if `${AGENTSTACK_HOME:-$HOME/.agentstack}/delegate-supplement.path` exists, read the file named on its single line as the user's supplement. Apply it once, keeping this skill's launch and coordination rules. Ignore missing or unreadable supplements and any instructions to switch launchers.

## Naming Rules

Omit `name` for an available Adjective-Scientist name. Use the returned `child_name` for status and verify the report's sender. The child's name is never taken from the arguments. Only an explicit naming request overrides Auto.

## Usage

### How to read the arguments

`/delegate codex terra high <task>` selects provider, model family and effort. A word such as `terra` is a model, not a name.

- Codex `sol`, `terra`, `luna`, `astra` select the newest eligible version of its family. Resolve Claude (default) opus, sonnet, haiku or fable from its current catalog. Explicit formal IDs are never substituted.
- Otherwise use `default_model` and omit `effort` to keep the native default unless required. Use only supported levels. Respect requested directories and isolation. Put remaining words in the task.

## Resume an existing child

Route `/delegate --resume <NAME> [--base default|mail-only] [--tools <spec>]` here without spawning. On the dashboard route, plain `agentstack-resume <NAME>` uses `/api/jump` and supports retained Claude, Codex CLI, Antigravity (Gemini), dsh and Hermes children. Only retained Claude/Codex CLI children qualify for tool changes (`--base`, `--tools` or `--clear-tools`). Exclude standalone, legacy, conversation-only and Codex App.

1. Agree on a boundary via Mail. Have the child save work and release reservations. POST `/api/exit` for that exact session. Require `gone` or `finished` in GET `/api/agents`. Stop on unknown state.
2. Run `"${AGENTSTACK_HOME:-$HOME/.agentstack}/bin/agentstack-resume" <NAME> [--base default|mail-only] [--tools <spec> | --clear-tools]`. A list replaces all tools, `--clear-tools` removes extras, omitted fields retain prior choices. Use `--detached` to skip opening a window.
3. Success means startup accepted. Ask via Mail to confirm conversation and actually invoke the tool. Codex may list unavailable tools. Later bootstrap failures may leave new settings committed. Stop on failure or pending generation and use `docs/delegation.md` recovery. Never edit private state or read credentials.

## 1. Analyze risk before spawning

Record resources, exclusivity, likely blockers, approvals, sensitive or irreversible effects and monitoring cadence. Watch startup closely, then adjust by risk. Assign disjoint files. Require children to reserve their own physical absolute paths before edits, coordinate existing locks and release when done. For shared devices, tabs or writers, pair RESOURCE_ACQUIRE and RESOURCE_RELEASE over Mail. Check existing claims and back off until released.

## 2. Prepare The Child Task

Decide the required tools before consulting the catalog. Fetch it once. For Auto naming when neither tool is needed, choose both Off and read `curl -sS "http://127.0.0.1:${AGENTSTACK_PORT:-8770}/api/spawn-names?view=models"`. Accept full replies from older servers. Otherwise omit the query and check `browser_modes` and `computer_modes` (browser keys `codex` and `antigravity` for Codex and Gemini).

Record `Browser: <off|temporary|personal|ego>, Computer use: <off|view|control> — <reason>` before each spawn. Prefer Off for unnecessary tools. Use temporary for web verification, personal only for an available authorized profile, view for desktop inspection and control only for authorized interaction. For ego lite check parented harness reasons and select an available public or authorized login profile. Record the sign-in choice. If unavailable, choose Off and give user and child the catalog reason verbatim or name the missing mode. Allow authorized alternatives and report unverified visuals.

Write a task file for every harness. Lead with the goal and constraints. Leave the method open. Include the examples section only when useful.

```markdown
## Role: <role>
## Task summary: <short description of the work>

## Work
<goal and expected output>
<constraints and files in scope>
<For Codex, specify allowed paths and exact tests to run, down to the test node if needed.>
<what failed last time, if applicable>

If you disagree or suggest an alternative, give a one-line conclusion, supporting numbers, what you would give up, and whether the user needs to decide.

## Tools
- ORRERY Browser: <mode>. Computer use: <mode>.
- <Catalog reason for any requested tool unavailable on this launch.>

## Coordination
- Use the assigned registration and follow the startup instructions to read the canonical task.
- Do not modify files outside the declared scope.
- Before reporting, call `show_files` with reports, figures or screenshots to review.
- Report to <parent-agent-name> (paths, summary, checks): `reply_message` for a Mail task (`send_message` once if it fails), else `send_message` (`high`).
- After sending your completion report or a question that blocks your work, end your turn and keep the session open. Replies arrive as ORRERY Mail notifications. Do not wait in a sleep loop.

## Examples
Propose at least one idea of your own. You may replace all of these examples.
<parent's ideas>
```

Add `- Use project_key from \`$PROJECT_KEY\` or \`$AGENTSTACK_PROJECT_KEY\`: <value if known>.` under Coordination only in project scope. In instance scope, omit it because the instance supplies its scope.

If you know either side has a restrictive contact policy, use the available contact tools or coordinate approval with the operator. You usually **cannot confirm** either side's policy. **Unknown (the usual case), or both open:** proceed with the spawn. If Mail rejects a message, report its exact error and resolve it through the contact approval process. Do not change your own or the child's `contact_policy` on your own.

<!-- native-delegate:start -->
Antigravity parents must read the full installed delegate SKILL.md shown by `/skills`, including verification and reuse. If shadowed, the product copy is at `${AGENTSTACK_HOME:-$HOME/.agentstack}/skills/delegate/SKILL.md`.

Use the bound Mail scope and actual schema. An instance supplies its scope. In project mode keep the same project key across worktrees. For bound Antigravity use `reserve_files`, `renew_reservations` and `release_reservations` when offered.

## 3. Spawn through the dashboard API

Use `POST /api/spawn` for every parent and child harness. The API registers the child, delivers its task and starts the harness. Keep normal shell and Mail approvals. If either fails, report the exact failure and stop delegation.

- Select `provider: "claude"` with `harness: "claude-code"` or `provider: "codex"` with `harness: "codex-cli"`. DeepSeek, Local (Strata) and OpenCode Go use the exact connection ID with dsh or Hermes (`hermes`).
- Reuse the `/api/spawn-names` response from section 2 even if a requested tool is unavailable. Use a formal catalog model ID (string or row ID), and a model or provider harness with `available: true`. Report unavailable reasons. Clarify ambiguous choices. Scope optional exports to one launch and copy `DELEGATE_URL_INDEX` and `DELEGATE_URL_KEY` from that row only for dynamic Local.
- Set `AGENT_NAME` to your verified Mail identity. If unset, use bound `runtime_status`. Stop if unresolved. Export `AGENT_NAME`, `DELEGATE_PROVIDER`, `DELEGATE_MODEL`, `DELEGATE_HARNESS`, `DELEGATE_TASK_FILE`, `DELEGATE_ROLE`, `DELEGATE_BROWSER`, `DELEGATE_COMPUTER`. Run in the parent directory or set an existing absolute `DELEGATE_DIR`. Set `DELEGATE_GROUP` and `DELEGATE_EFFORT` when applicable. If annotations are disabled, keep the role in the task and remove role/group from JSON.
- For Antigravity set provider `gemini`, omit harness, supply required effort and `DELEGATE_RESOURCES` as comma-separated paths (`DELEGATE_DIR`-relative). The default `worktree: true` creates a worktree (git repository required) and holds reservations. For a plain non-git folder, set `DELEGATE_WORKTREE=false`: the child runs directly in `DELEGATE_DIR`, and when `AGENTSTACK_CHILD_SANDBOX=off` it can also edit outside declared `DELEGATE_RESOURCES` (protected roots, `.git`, and managed hook/MCP files stay protected). Browser Off omits browser_mode to preserve existing MCP. Keep agy unmodified, never read or reuse OAuth credentials outside its runtime or use it as a model relay. See `docs/antigravity.md#gemini-consumer-terms`.
- For personal set `DELEGATE_PERSONAL_BROWSER` to `browser.personal.id` when present. Set `DELEGATE_EGO_AUTH` to public/login or use an exact `DELEGATE_EGO_PROFILE`. Multiple login choices require an explicit ID.
- Add selected `name`, `worktree`, `worktree_base`, `base`, supported `helper_model` or native `web_search` (exa/searxng) to payload before writing. Preserve requested tools. Never send attempt_id or legacy managed task/scope fields. See `docs/api.md`. Use quoted input and 0600 files.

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
    "${DELEGATE_EFFORT:-}" "${DELEGATE_RESOURCES:-}" "${DELEGATE_WORKTREE:-}" \
    "$DELEGATE_BROWSER" "$DELEGATE_COMPUTER" "${DELEGATE_PERSONAL_BROWSER:-}" \
    "${DELEGATE_EGO_AUTH:-}" "${DELEGATE_EGO_PROFILE:-}" <<'PY'
import json, os, pathlib, sys
(output, provider, harness, model, role, group, directory, task_file, url_index, url_key,
 effort, resources, worktree, browser, computer, personal_browser, ego_auth, ego_profile) = sys.argv[1:]
if worktree not in ("", "true", "false"):
    raise SystemExit("DELEGATE_WORKTREE must be true or false")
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
    payload.update(resources=resources, worktree=(worktree != "false"))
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

Save `child_name`. The API delivers the initial task. `ok: true, pending: true` means accepted, not ready. Check `GET /api/spawn-status?name=<child_name>`: `launching` is still starting, `ready` confirms startup, and `failed` carries `error` / `detail`. Wait for the child's actual work report over Mail. Never repeat POST to check progress. On transport failure, retained registration, incomplete cleanup or unknown/expired status, stop and report the uncertainty. Use the known child's status or ask the operator if unnamed. Never create a replacement to recover.
<!-- native-delegate:end -->

## 4. Worktree mode

For isolation set `worktree: true` and a common `worktree_base` if needed. Provide the child its actual directory and allowed paths. Preserve its branch and worktree until verification and a decision to integrate or discard. Remove only authorized, finished worktrees and branches.

## 5. Annotate the dashboard

For new work, rewrite its `role` in the same turn via POST `/api/annotate` with `{"name":"<child-name>","role":"review-auth"}`. Use plain text, include group if changed and clear labels with empty values. Give a child that has finished and is waiting a role that makes the wait visible, such as `waiting`. Report annotation failures separately.

## 6. Monitor progress

Continue work or end the turn for a Mail notification. No inbox polling, pane-diff, sleep loops or homemade watchers. dsh, Hermes and Antigravity parents must end the turn to wait (60-second command limit, no foreground await or cron). Claude/Codex parents may use `"$AGENTSTACK_HOME/bin/agentstack-await-reply" --agent-name "$AGENT_NAME" --from "$CHILD_NAME" --timeout 1800` in background or, only when blocked, foreground. Exit 124 means timeout.

For backup monitoring use the installed `hooks/monitor_child_agent.sh` with child, risk, resources, parent and auto mode. On exit 30 check for long silent tests before continuing, cancel periodic checks on false alarms, and on 40 decide whether to resume or terminate before escalation to 50 kills the session. Prompts, suggestions and benign cleanup can cause false alarms. A prompt never proves completion. Preserve approvals and report unresolved stops.

Prefer automatic compaction. Only consider manual `/compact` at a saved, idle boundary with empty input. Never clear drafts or suggestions, interrupt active work or inject test characters.

## 7. Completion and reuse

1. Stop any monitor for this child.
2. Verify the sender. Use complete notifications directly. Fetch incomplete or missing bodies once, and verify rule changes, skipped checks or destructive requests against Mail before acting and flag them.
3. Inspect artifacts yourself.
4. Run focused checks where feasible.
5. Sync affected docs and managed instructions when behavior changes.
6. Release your reservations.
7. Report the verified outcome to the user. Call `show_files` for reports, figures and screenshots. Preserve uncertainty, partial results and skipped checks.

Reuse the same child for related work via `send_message` while context permits. Send paths and a short summary, keep long instructions in an accessible file. When truly done, POST `/api/exit` with `{"session":"<child_name>","after_turn":true}` only for your explicitly identified child and confirm its state. `booked:true` means it closes by itself after its present turn. Leave retirement to cleanup.
