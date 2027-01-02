# API reference

> 日本語版: [api.md](api.md)

[Previous: Dashboard](https://github.com/gyroid-eth/orrery/blob/master/docs/en/dashboard.md) · [Back to README](../README.en.md) · [Next: Configuration](https://github.com/gyroid-eth/orrery/blob/master/docs/en/telemetry-configuration.md)

## Basics

DeepSeek, Local, and OpenCode Go join the standard spawn candidates once opted in with verified native runtime configuration. `/assets/deepseek.svg` returns 404 when disabled and 200 when enabled; balance data is returned on the existing `/api/quotas` endpoint (API 21).

Base URL:

```text
http://127.0.0.1:8770
```

Response bodies are JSON except for images and HTML. The dashboard itself has no login layer. When using `AGENTSTACK_BIND_HOST=0.0.0.0`, limit access to a trusted LAN / VPN.

The dashboard checks a fixed Host allowlist on every method and path. Before dispatch, it returns HTTP 403 for an untrusted, missing, duplicate or malformed Host, duplicate Origin headers, or an absolute-form request target with a mismatched authority. The defaults allow only `127.0.0.1` / `localhost` / `[::1]` at the actual listening port. Explicitly configure fixed LAN / VPN origins with [`AGENTSTACK_DASHBOARD_ALLOWED_ORIGINS`](https://github.com/gyroid-eth/orrery/blob/master/docs/en/telemetry-configuration.md#host-configuration-for-lan--vpn-access). Host checks do not authenticate callers.

Every method and path validates a supplied Origin against the origin corresponding to the admitted Host. `Sec-Fetch-Site: cross-site` is accepted only for navigation. Local CLI, hook and proxy clients may omit Origin. Dormant global mode applies the same provenance check to public static GET/HEAD resources and retains operator capability admission for other routes. See also [local HTTP trust boundaries](local-http-security.md).

Every POST endpoint requires `Content-Type: application/json` and a JSON object body. Browser requests receive HTTP 403 unless `Origin` / `Sec-Fetch-Site` are same-origin; CLI requests may omit both headers. This is the common guard that rejects simple-form CSRF.

A POST Origin must match a fixed origin corresponding to its validated Host. Scheme, host and port are compared, normalizing host case and omitted HTTP `80` / HTTPS `443` ports. An origin belonging to another allowed Host is still rejected. Host admission failures may return an HTTP error body rather than the usual API JSON.

Failures generally return:

```json
{"ok":false,"error":"reason"}
```

with HTTP 400. A media-type mismatch is HTTP 415, a cross-origin POST is HTTP 403, an unknown route is HTTP 404, and an unreadable spawn-catalog source is HTTP 503.

## Route list

| Method | Path | Request | Response |
| --- | --- | --- | --- |
| GET | `/` | optional `?embed=1` | dashboard HTML |
| GET | `/api/version` | none | `{name, version, api, session_action_revision, resume_target_proof, reconfigure_v1, effort_change, connection_efforts, machine_resources, scope_mode, mail_instance_id?, commit?}` |
| GET | `/api/spawn-names` | none | name / dir / provider catalog |
| GET | `/api/spawn-worktrees` | `path` (`X-Orrery-Worktrees: 1`) | existing worktrees for a Git repo and managed creation eligibility (`create`, `create_reason`) |
| GET | `/api/model-load` | optional `name` | with `name`: the load that agent waits for, `{supported, load}`; without: models being loaded, `{loads}`. Keyless Local connections only |
| GET | `/api/name-status` | `name` | exact identity status |
| GET | `/api/suggest-name` | `scientist` | verified `Adjective-Scientist` (requested form; read-back from the registration response is authoritative for the actual registered name) |
| GET | `/api/fs/dirs` | optional `path` | root-scoped child directories |
| GET | `/api/fs/dir-search` | `q`, optional `under` | work folder name search (API 41) |
| GET | `/api/agents` | none | `{ts, agents}` |
| GET | `/api/machine-resources` | none | [Machine resources and browsers](#machine-resources) |
| POST | `/api/machine-resources/browsers/close` | `{id}` | Request local automation browser termination (`machine_resources: true`) |
| GET | `/api/peer-snapshot` | none | Peer machines, agents, messages, and `parent_party` (API 73) |
| GET | `/api/peer-waiting` | none | `{version, machines}` for notifications includes connection state, identifiers, stickers, activity and supported model results. Unreachable peers have `fresh: false` and `agents: []`. |
| GET / POST | `/api/computer-use` | Operator capability | [Launch permission](#computer-use-api) |
| GET | `/api/agents/<name>/history-binding` | none | `{ok, agent}` (one agent's conversation-record binding, API 36). With a `record` returned by `/api/find` as `<name>`, the binding of an ended conversation |
| POST | `/api/find` | `{words, next?}` | `{ok, hits, next, back, unnamed, unread}` (searches this computer's recorded conversations. Loopback only. Stops after about 4 seconds; continue with `next`) |
| GET | `/api/unpushed-work` | `name` | [unpushed work in each work folder](#get-apiunpushed-work). Readable only from this machine |
| POST | `/api/switch` | JSON | continues an agent under the same name on another provider |
| GET | `/api/graph` | `days`, `all`, `reader`, `similarity`, `similar_to` | `{nodes, edges, spawn, timestamp_diagnostics, degraded, ts}` |
| GET | `/api/history` | `session`, `limit` | transcript events |
| GET | `/api/agent-history` | `name` or `names`, `hours`, `include_pane_states` | agent event timeline |
| GET | `/api/edge-messages` | `a`, `b`, `limit` | messages between two agents |
| GET | `/api/mail/topic` | `topic`, `limit`, `before_id` or `after_id` | one topic's messages with every recipient (API 80) |
| GET | `/api/mail/terminal-delivery` | `ids` | whether a Mail's notice appeared in the recipient's terminal |
| GET | `/api/messages-since` | `since`, `limit` | live mail events |
| GET | `/api/annotations` | none | role / group / task map, plus `waits` while [declared waits](#declared-waits) are on |
| GET | `/api/deliverables` | `agent` | vault deliverables |
| GET | `/api/custom-portraits` | none | custom portrait map |
| GET | `/api/term` | `session`, `lines` | tmux capture |
| GET | `/api/mail-watcher-health` | none | watcher / signal health |
| GET | `/portrait` | `name`, `hi` | PNG or fallback SVG |
| GET | `/assets/<file>` | `.svg` / `.png` basename | static asset |
| POST | `/api/jump` | `{session, open?, model?, base?, tools?, resume_expected?}` or `{session, speed, expected_start}` | open / focus / resume action, or switch a running Codex session's speed |
| POST | `/api/exit` | `{session}` | graceful exit action. With `interrupt:false`, a working dsh or Hermes agent is refused instead of interrupted |
| POST | `/api/kill` | `{session, mode}` | kill / retire action |
| POST | `/api/annotate` | `{name, role?, group?, task?}` or `{name, wait}` | saved annotation, or a [declared wait](#declared-waits) |
| POST | `/api/peer-relay/<machine>/api/agent-role` | `{name, role}` | save or clear a peer agent's role (API 73) |
| GET | `/api/peer-relay/<machine>/api/machine-resources` | none | read peer pressure and automation browsers (`machine_resources: true`) |
| POST | `/api/peer-relay/<machine>/api/machine-resources/browsers/close` | `{id}` | request peer automation browser termination (`machine_resources: true`) |
| GET | `/api/peer-relay/<machine>/api/model-inventory` | none | read peer local model inventory and usage (direct discovery, `model-profiles.json`, and `ORRERY_MODEL_COMMAND` coexist; on the same connection `ORRERY_MODEL_COMMAND` takes priority) |
| POST | `/api/peer-relay/<machine>/api/model-control` | `{token}` | request peer local model load or unload (512-byte limit) |
| GET | `/api/peer-relay/<machine>/voice/status` | `X-Orrery-Voice: 1` (WebSocket, `orrery-voice-v1`) | peer voice relay status (loopback, no `Origin`) |
| GET | `/api/peer-relay/<machine>/voice/ws` | `X-Orrery-Voice: 1` (WebSocket, `orrery-voice-v1`) | peer voice WebSocket relay (loopback, no `Origin`) |
| GET | `/api/worktrees` | optional (`X-Orrery-Worktrees: 1`) | Worktrees list (same header applies to `/detail`, `/history`, `/inventory`, `/revision`, `/peers`, `/peers/revision`) |
| GET | `/api/worktrees/export` | optional (`X-Orrery-Worktrees-Export: 1`) | Worktrees export (same header applies to `/export/revision`; `Origin`, `Referer`, `Cookie`, and `Sec-Fetch-*` are refused with 403) |
| POST | `/api/worktrees/title` | JSON (max 4096 bytes, `X-Orrery-Worktrees: 1`) | save a worktree title or manage repository selection (`repos`) |
| POST | `/api/worktrees/translate` | JSON (max 65536 bytes, `X-Orrery-Worktrees: 1`) | Worktrees title translation settings and batch translation |
| POST | `/api/spawn` | spawn payload | child launch result |

## Machine resources

The standard Dashboard advertises `machine_resources: true` in `GET /api/version` on macOS and Linux/WSL. Cockpit enables this feature when that flag is `true`. Direct requests apply to the host running that Dashboard.

`GET /api/machine-resources` shares each sample for about 4.5 seconds. During a refresh, it returns the last sample immediately when one is available. The `ts` field is the sample time in Unix seconds. The `pressure` object contains `cores`, the one-minute `load1`, `load_per_core`, `memory_available_bytes`, `memory_total_bytes`, `tmp_free_bytes`, and `tmp_total_bytes`. Unavailable values are `null`. macOS estimates available memory from free, inactive and speculative pages. Linux uses `MemAvailable`.

`pressure.gpu_utilization_percent` is returned when a GPU reading is available. The value is an integer from 0 to 100. With multiple GPUs, it is the highest available reading. macOS uses `IOAccelerator`, and Linux/WSL uses `nvidia-smi`. Peer relay includes the same field. Saturation thresholds depend on load, memory, and `/tmp` space.

`pressure.tmp_in_memory` is `true` when `/tmp` is mounted as tmpfs on Linux or WSL, and `false` otherwise.

`commits` holds the versions running on that machine. `telemetry` is the same value as `commit` in `GET /api/version`, and `cockpit` is the commit the cockpit recorded when it started. An unknown value is omitted, and `commits` is absent when neither is known. Peer relay includes the same field, so connected machines can be compared.

Each `browsers` row contains `id`, `pid`, `kind` (`headless` or `automation`), `agent`, `owner_active`, `age_seconds`, `cpu_percent`, `rss_bytes`, and `can_close`. The list includes headless Chromium browsers and browsers with `--remote-debugging-port`, `--remote-debugging-pipe`, or `--enable-automation`. Observed process ancestry takes precedence when identifying the owner. If ancestry is unavailable, the browser's working directory can identify the agent's worktree. Age, CPU and RSS are the main browser process's `ps` values. Unknown ownership, owner liveness or age is `null`. A failed process scan returns `browsers: null`.

Send the displayed `{"id":"…"}` to `POST /api/machine-resources/browsers/close` over a loopback connection. The browser must have been observed as a descendant of a registered agent, and its owner must have been confirmed to have exited. The browser's current parent must be PID 1 or, on Linux/WSL, `systemd --user` running under the Dashboard's UID. The endpoint rechecks the owner and the current process identity, then sends one SIGTERM to the automation browser. HTTP 200 with `{"ok":true,"state":"signal_sent"}` acknowledges the signal. A non-loopback connection returns 403, and a vanished process returns 404. Unverified ownership, an unavailable roster, and other unmet cleanup conditions return 409. Unavailable process or signal facilities return 503.

Prefix either endpoint path with `/api/peer-relay/<machine>` on the local Dashboard over loopback to query or close browsers on a peer. Use the peer's `peer_id` from `/api/peer-snapshot` as `<machine>`. Peer Mail authenticates the connection with mTLS, and the destination Dashboard supplies the measurements and checks whether the browser can be closed. Use an `id` from the same peer's GET. An unsupported peer relay or machine-resources endpoint returns 404 `machine_resources_unsupported`. Unreachable Peer Mail returns 503 `peer_relay_unavailable`, and an unavailable destination Dashboard returns 503 `dashboard_unavailable`. A vanished browser returns 404 `browser_not_found`.

If a relayed close returns 503, refresh the browser list before retrying because the destination may have processed the request.

`saturation_reasons` lists active thresholds. `load` requires a per-core load of at least 1.5, `memory` requires less than 5% available memory, and `tmp` requires less free space than the smaller of 1 GiB or 5% of capacity. After 60 seconds of sustained pressure, the host sends one Mail alert to a parentless local agent with a running child. A definite Mail rejection lets the host try the next candidate. The host can send a new alert after five continuous minutes of healthy measurements for every threshold. The Mail lists processes with the highest CPU or RSS and their agent owners where known.

## Computer use API

API 42 adds explicit computer use for standard children launched with `orrery-screen`. [Setup and verification](https://github.com/gyroid-eth/orrery/blob/master/docs/computer-use.md)

On macOS, `list_windows` returns active `displays` with a `display_id` and bounds in desktop points (`x`, `y`, `width`, `height`). With Control, call `move_window(pid, window_id, display_id)` to center an existing window at its current size. Refresh the list after disconnecting a display. Launch placement stays unchanged. If moving fails and `on_current_space` is `false`, the error explains that the window is on another Space and can be moved after showing that Space once; otherwise check the resulting bounds if app constraints prevent movement. These additions are unavailable on Windows and Linux.

A permission request with the same `computer_use` or `browser_mode` value is treated as a restart without changing it.
On macOS, `POST /api/spawn` maps `tools.screen` with `read` or `operate` to the existing `orrery-screen` relay for generated Claude Code, Codex CLI, dsh, Hermes, and Antigravity CLI children. Omitting the server, using `orrery-screen`, and using the earlier `cua-driver` name select the same route. Use `tools.mcp:["orrery-screen"]` to start in Off.

| Method | Path | Credential | Request and response |
| --- | --- | --- | --- |
| GET | `/api/computer-use` | Operator | With no query, returns `{launches: [...]}`. With all four target fields, returns that launch’s permission. |
| POST | `/api/computer-use` | Operator | The four target fields and `computer_use: off / view / control` in JSON. Returns the updated permission. |
| GET | `/api/computer-use/events` | Operator | The four target fields in the query. Returns `{calls: [...]}`. |
| GET | `/api/computer-use/child` | Launch-bound child | With no query, returns its own `project`, `runtime`, `generation`, `computer_use` and `source`. |
| POST | `/api/computer-use/child/events` | Launch-bound child | Records a relay call’s start or finish. Permission changes require the operator credential. |

The target fields are `project`, `runtime`, `agent` and `generation`. The `source` is `default` for initial Off, `launch` for an explicit initial permission, or `operator` after a human changes it. Send the credential as `Authorization: Bearer …`. A mismatched target returns HTTP 404 and a mismatched credential returns HTTP 403. The service keeps up to 200 recent calls across targets. Each entry includes `call_id`, `agent`, `tool`, `started`, `finished` and `result`. The last two fields are null until a finish arrives.

When arguments do not match an `orrery-screen` tool's definition, or exceed 64 KiB in total, the tool answers in Japanese with the argument name and the rule to follow (type, range, count, required argument and so on). The closing sentence 「許可の問題ではありません。」 means that the arguments need fixing and approval is not the problem. The answer never repeats the strings passed in or the names of undefined arguments. The recorded `result` is still `denied`.

## GET `/api/version`

```bash
curl -s http://127.0.0.1:8770/api/version
```

```json
{"name":"orrery-telemetry","version":"2026.09.16.1","session_action_revision":true,"resume_target_proof":true,"effort_change":true,"connection_efforts":true,"machine_resources":true,"scope_mode":"instance","mail_instance_id":"<mail-instance-id>","api":<api-generation>}
```

See [Installation](https://github.com/gyroid-eth/orrery/blob/master/docs/en/telemetry-install.md#version) for version resolution order.

- `version`: when the release was made (`YYYY.MM.DD`, or `YYYY.MM.DD.N` for another release on the same date; see the [CHANGELOG](../CHANGELOG.md)). It is not a compatibility promise
- `api`: the **compatibility generation** for the programs that use this API ([ORRERY cockpit](https://github.com/gyroid-eth/orrery) and others). It goes up by one only when an existing endpoint or field **changes meaning or is removed**, and a [changelog fragment](../changelog.d/) records it (collected into the CHANGELOG at release; see [Contributing](../CONTRIBUTING.md#changelog-fragments-and-releases)); it does not go up with every release, nor for an addition. When the cockpit or another program must tell that an older version lacks an added feature, add a named flag such as `effort_change` to this response. A program should decide whether a feature it needs is there from its named flag, not from the date in `version`; for older features without a flag, use `api` (the cockpit warns at startup when `api` is lower than it needs). This scheme starts at `api` 2; every earlier release reports 1, whatever it can do
- `commit`: the full orrery-telemetry commit that the running dashboard was installed from. The field is absent when it was installed from a checkout with local changes or from an archive that is not a Git checkout itself. It is also absent when an install stopped between starting to copy the files and recording the commit, and the dashboard started after that

- `scope_mode` (since API 62) reports the Mail scope of the standard Dashboard. **`instance`** (new, default for fresh installs) identifies a single Mail roster with `mail_instance_id`; **`project`** (legacy, preserved on existing installs) uses per-project namespaces. Clients can treat a missing `scope_mode` field on older responses as `project` (legacy). Use `scope_mode` to select scope. An instance descriptor that disagrees with the Mail database yields `503 mail_instance_scope_unavailable`. It does not return `runtime_mode` or `capabilities`.

API 86 supports local changes only when both `reconfigure_v1` on /api/version and the row's `reconfigure_v1.enabled` are true. Only managed standalone sessions qualify. Peer requests are disabled.

Send session, runtime_mode=legacy, open=false, expected_start (stopped for a stopped session), check_only=true and permission={history_session_id,reconfigure} to `POST /api/jump`. Omit unchanged model, effort, access, browser_mode or computer_use fields. Review before, after and expands before widening permissions. Within 90 seconds submit the same request with check_only=false and permission.review. For a running agent pass the returned operation to `POST /api/exit`, then repeat the reviewed request with permission.operation and permission.stop_proof. Stopped agents resume directly. Never retry an uncertain launch automatically.

Each step requires loopback and an operator Bearer capability. An unrestricted process under the same UID can use this secret. This boundary does not isolate same-UID processes or prove human presence.

API 85 adds two loopback cockpit WebSocket routes over the existing authenticated Peer Mail relay, `/api/peer-relay/{machine}/voice/status` and `/api/peer-relay/{machine}/voice/ws`. Both require the `orrery-voice-v1` subprotocol. Update the sending dashboard, receiving Mail service and both cockpits. Phone access can stay off.

The API generations the ChatGPT read-only adapter supports are listed in [`SUPPORTED_APIS`](../integrations/chatgpt_mcp/src/orrery_chatgpt_mcp/model.py). It checks the generation before reading the selected scope.

Before upgrading the Dashboard, update and restart the bundled MCP adapter. An older adapter stops even read-only roster access on a newer API generation it does not support.

| Adapter and Dashboard | Result |
|---|---|
| Updated adapter, `scope_mode: instance` (new) | Unset `ORRERY_MCP_PROJECT_KEY` to read the matching Mail instance |
| Updated adapter, `scope_mode: project` (legacy) | Reads the explicitly selected project |
| Updated adapter, older Dashboard without `scope_mode` (legacy) | Reads the explicitly selected project |
| Older adapter, new Dashboard in either scope | Stops on the unsupported API generation. Update the checkout and restart `serve` |

### Bundled Mail identity (API 12)

In API 12 distributions, bundled ORRERY Mail's MCP `health_check` returns `server_instance_id`, the same persistent UUID as management-socket inspect. It is neither a secret nor authentication. Daemons compare both transports with the operator-pinned connection UUID, refusing older builds without the field or mismatches. Existing `status`, `environment`, `http_host`, and `http_port` fields remain. This adds no dashboard HTTP route. See [daemon bindings and notifications](daemon-agents.en.md).

### Show files over a direct Mail connection

Sessions connected directly to loopback ORRERY Mail can discover `show_files` via MCP `tools/list`. Pass one to eight absolute paths as `paths`. The tool rejects relative paths with a reason. The response's `files` gives existence, kind, and size metadata. `present` lists regular files that the OS allows the tool to read. Paths denied by OS permissions include a `reason`.

The cockpit and the phone can preview text and images outside the working folder from absolute paths in recorded `show_files` calls. Previews check OS read permissions, file type, size, and symbolic links. See the [Codex App tool contract](https://github.com/gyroid-eth/orrery/blob/master/docs/en/codex-app.md#agent-usage) for how bound proxies handle relative paths.

## GET `/api/quotas` — Optional DeepSeek balance (API 21)

When dsh opt-in is enabled, `providers` includes an entry with `provider: "dsh"`. When disabled, no fetch runs and the existing quota response shape stays unchanged. Balance entries use `measurement_kind: "balance"`, `buckets: []`, and a `balance` object with `currency: "USD"`, `total_balance` (a monetary string, or `null` when no USD balance exists), and `is_available`. CNY is not returned, and original numeric precision is preserved. `is_available: false` represents a successful read reporting unavailability, distinct from a network failure. On failure or missing reads, the response returns `status: "unavailable"`, `balance: null`, and a fixed reason code—never replacing it with `0` or a percentage bucket. Observation timestamps are reported in `observed_at` / `last_observed_at` / `checked_at` with a 4-minute cache. Keys, Keychain responses, and raw HTTP errors are never returned.

Only the reader worker accesses `deepseek-api` in Keychain; keys are never injected into the dashboard environment. Existing same-origin checks and global operator admission apply unchanged. See the [official DeepSeek balance API](https://api-docs.deepseek.com/api/get-user-balance/) and [verification notes (Japanese)](dsh-stage-a.md).

## GET `/api/quotas` — Usage for several Codex homes

Set `AGENTSTACK_CODEX_HOMES` to pairs of a name and an existing `CODEX_HOME` folder, and the response lists the usage of each one. It is unset by default, and then only one is read, as before. **The setting only reads usage. It does not change which account an agent starts with.**

Write the value as JSON in `env.sh`, or pass it as an environment variable, and run `scripts/install.sh`. The installer also hands it to the Dashboard service and keeps it on later runs. To go back, run it with an empty value (`AGENTSTACK_CODEX_HOMES=''`).

```sh
AGENTSTACK_CODEX_HOMES='{"work":"/demo/work","personal":"/demo/personal"}' scripts/install.sh
```

- The current home (`CODEX_HOME`, or `~/.codex` without it) is always included, even when it is not listed. Its name is `default`. If the setting lists the same folder, it appears once, under that name.
- A folder must already exist, given as an absolute path or a path starting with `~`. When the configuration loads, two entries cannot point to the same folder, including through a link. The Dashboard service matches names to folders at startup. If you change a link target, restart the Dashboard service before checking usage. Reloading the browser alone does not update the mapping.
- A name cannot be empty, start or end with a space, or contain `/`, `\`, `:` or unprintable characters. Only the current home can be named `default`.
- If the JSON, a name or a folder cannot be used, none of the added homes are read and only the current home is returned. The response then has `codex_homes_error: "invalid_config"`. It does not repeat what was written.

Two fields identify a Codex row. Other rows are unchanged.

| Field | Value |
|---|---|
| `provider` | `codex` for the current home, `codex:<name>` for an added one |
| `account_name` | The given name, or `default` when none was given |

- A home that cannot be read does not affect the other rows.
- If another request arrives during a read of the same home, that row immediately returns `status: "unavailable"` and `reason: "refresh_in_progress"` with no previous value. This also applies when the setting is unset.
- After a failed read, the previous value is returned only if the earlier Codex response carried an account identifier and `auth.json` has not changed since then. Its window has `value_status: "previous"`. Once the window passes its reset time, the status becomes `unknown` and the numbers are left out.
- If the response carries no identifier, or if changes to `auth.json` cannot be checked (for example, because the file is missing), only that reading is returned. The next request after it finishes starts a new read.
- Account identifiers and folders do not appear in the response or the log. ORRERY checks only whether `auth.json` has changed. It never reads the file's contents.

## GET `/api/spawn-names`

For delegation with Auto naming and both Browser and Computer use Off, `GET /api/spawn-names?view=models` skips name, folder and tool discovery and returns the same providers. Accept a full catalog on older servers and Fresh. Launch validation stays the same.

API 65 reports `workspace_restricted: true` for connections with working-directory restrictions. `POST /api/spawn` returns `connection_workspace_not_allowed` outside the permitted folders. When OpenCode Go is configured, `GET /api/quotas` reports its `rolling`, `weekly`, and `monthly` buckets under `opencode-go`.

API 66 adds `stalled` to a roster row's nullable `act_state` when the bound conversation's last turn ended at the output limit, with an API error, or at the usage limit (an exhausted plan, session or weekly allowance, or credit balance), the agent is not working, and no Mail activity followed the terminal record. The row also carries `stall_reason` (one short English sentence), `stall_reason_code` (`max_tokens`, `api_error`, or `usage_limit`), and `stall_at` (UTC epoch seconds), plus `stall_reset` (a short reset-time string) when the record has one. Only a running child at its prompt (`act_state: wait`) is marked; a finished child is not. Normal completion, approval (`ask`), and question (`question`) rows are unchanged; an unreadable or unbound record stays unknown. The suppression uses the existing `mail_active`, which is any Mail activity, not necessarily a send to the parent. Local command records (such as a successful `/effort`) are not treated as a new turn or instruction, so they do not clear `stalled` by themselves.

Same-origin `GET /api/spawn-workspace?provider=…&dir=…` returns only `{"allowed":true}` or `{"allowed":false}` for the selected folder. Connections marked `relayed: true` default Computer use and Browser to Off.

API 49 adds per-harness `browser_modes` to `GET /api/spawn-names`. Set `tools.browser_mode` to `off`, `temporary`, or `personal` when launching. This selection is exclusive with legacy browser options.

When Temporary is available, `GET /api/spawn-names` can include `browser.temporary_browser_name` with the selected browser's display name. The mobile launch catalog includes the same field on eligible harnesses. Display “Temporary” followed by the reported name, or “Temporary Chrome” when the name is absent or empty. Launch with `browser_mode: "temporary"` and omit the personal browser ID. An invalid executable override is reported in `browser.temporary.override_reason` while automatic discovery continues.

When the catalog offers ego lite, send `tools.browser_mode: "ego"` with `tools.browser_auth` (`public` or `login`) or a catalog profile ID in `tools.browser_profile`. Supply the exact profile ID when selecting `login` with multiple login profiles.

API 81 reports unavailability in `browser.temporary.reason`, `browser.harness_reasons`, and `computer_use_reason` where applicable. Fresh delegated launches accept explicit Off for Browser and Computer use.

API 58 can return a `personal_browser_status` entry `{reason, unavailable}` per harness that uses Chrome DevTools MCP for My Chrome on macOS or WSL. When the entry carries a reason, cockpit's launch form defaults to Temporary if offered, or Off otherwise. The form only disables My Chrome when `unavailable: true` confirms that Chrome is stopped or its debugging endpoint is unreachable. On macOS, when Chrome is stopped, the check looks for Google Chrome in `/Applications` and `~/Applications` and shows installation guidance if neither contains it. A new check preserves any mode the user has selected.

API 72 adds `browser.personal` to `GET /api/spawn-names` on macOS and WSL2 in standard project and Mail instance scopes. The object has `id` (the saved preference), `choices` (all supported browser IDs and labels on both hosts), and `status_by_harness`. Each status has `state`, `reason`, and `unavailable`. States are `absent`, `stopped`, `debugging`, `approval`, `ready`, `permission`, `interop`, `timeout`, and `unknown`. Approval allows the launch and asks the operator to respond in the browser. Use the capability to show My Browser. API 58's catalog and requests without a browser ID retain their legacy behavior.

`GET /api/browser-prefs` returns `personal_browser`, `public_profile`, `login_profiles`, and the read-only `managed_personal_browser` capability. Existing-session permission changes send a browser ID for a new personal-browser selection only when this capability is `true`. The browser defaults to `chrome`. Same-origin `POST /api/browser-prefs` accepts partial JSON updates and returns the saved fields with `ok: true` and `version: 3`. The supported IDs are `chrome`, `brave`, and `edge`. Updates to the browser preference work when ego lite is offline. Ego profile updates still validate against live profiles.

Send `tools: {"browser_mode":"personal","personal_browser":"brave"}` to select the displayed browser for `POST /api/spawn`. The server rejects a stale ID or an unavailable browser before launch. This selection uses the shared DevTools MCP for Claude Code, Codex, dsh, Hermes and Antigravity. Managed permission changes use the same `personal_browser` field in `permission` with `browser_mode: "personal"`. An existing conversation reuses the browser ID in its launch record even if Settings changes later. Mobile New agent shows the same selected browser and per-harness readiness, and launches with the browser ID from the reviewed catalog. Manage the browser selection in Settings.

On macOS, the API 53 catalog lists `off`, `view`, and `control` in `computer_modes`. View uses `tools.screen.access: "read"` and Control uses `tools.screen.access: "operate"`. For Off, omit the screen selection from the explicit `tools` object. Mobile `/view/spawn` sends one of the modes as `computer` and still accepts the boolean from older clients. See `browser_modes.antigravity` for the available Antigravity browser modes.

API 49 also adds `native_browser_dirs`, a list of launch folders from `dirs` whose Chrome DevTools definition can be copied into a dsh or Hermes child. The phone shows Browser for these harnesses when the selected folder appears in the list. The launcher checks the settings again at launch.

API33 adds dynamic Local providers with `dynamic_models: true` / `model_source: server`. The picker explicitly reads each configured endpoint's `/v1/models`; static validation and spawn POST do not discover models. Each model retains its raw `id`, optional `display_name`, zero-based `url_index`, opaque `url_key`, `model_state` (`loaded`, `available`, `unloaded`), `context` and `context_source` (`server`, `override`, `default`). Valid IDs remain selectable with missing, unknown or explicit `unloaded` status. From API 82, `unloaded` is a candidate for inference-server loading on its first request; Phone labels it `Loads on first request`. Enable automatic loading on the inference server. `Available` is not a loaded claim. Per-URL failure appears in `endpoints[].reason`; a failed discovery publishes no stale model rows. URLs and credential references are not in the public catalog. Dynamic effort is unreported and helper is Same as main. Actual command generation/exact resume makes one selected-URL lookup and refuses ID absence or lookup failure. It does not continuously lock the server model.

API 27 separates a native connection's `id` from its `kind`. The `id` identifies the configured connection (for example, `strata` and `strata-epyc`); `kind` is `deepseek` or `strata` (the OpenCode Go connection `opencode-go` is `deepseek`). Send the catalog's exact `id` as `provider` in `POST /api/spawn`, together with the selected `model` and `harness`. Equal model IDs on different connections still select different servers. `label` and `server` are display metadata, never routing selectors. Existing `deepseek`/`strata` IDs remain valid. See [multiple connections](https://github.com/gyroid-eth/orrery/blob/master/docs/en/telemetry-configuration.md#native-connections).

API 23 includes explicitly configured DeepSeek (`provider=deepseek`) and Local (`provider=strata`, `locality=local`) in standard spawn. Use the model's `harnesses` availability and `efforts` / `default_effort` / `effort_source`. Capabilities come from checked local evidence, never trial effort settings. The normal catalog does not require managed task modes or attempt IDs. Missing runtimes and disabled opt-ins are unavailable.

The Claude provider exposes `model_source` (`override`, `local_cache`, or `bundled`) and `model_error` for explicit-setting diagnostics. Invalid overrides return an empty Claude `models` list without disabling other providers. Top-level `models` / `default_model` mirror the same Claude candidates. See [Claude model catalog](https://github.com/gyroid-eth/orrery/blob/master/docs/en/telemetry-configuration.md#claude-model-catalog) for discovery and authorization boundaries.

There is no query.

```bash
curl -s http://127.0.0.1:8770/api/spawn-names
```
For browser requests, this endpoint requires a same-origin context (like
`/api/quotas`), because discovery of Antigravity models may start an authenticated
`agy models` CLI. Cross-origin browser requests are rejected before CLI access;
non-browser local clients can still use the example above.

For Antigravity, `model_source` is `override` (`AGENTSTACK_GEMINI_MODELS`), `cli` (`agy models`) or `bundled`. `default_model` is the first candidate, and `model_efforts` comes from the endings of the candidate model IDs.


```json
{
  "names": [
    {"name":"Curie","portrait":true,"status":"available"}
  ],
  "adjectives":["Windy","Curious"],
  "naming":"adjective-scientist",
  "dirs":["~","/path/to/project"],
  "models":[
    "claude-opus-5-5",
    "claude-sonnet-5-5",
    "claude-haiku-4-5-20251001",
    "claude-fable-5-1",
    "claude-sonnet-5",
    "claude-opus-5"
  ],
  "default_model":"claude-opus-5-5",
  "providers":[
    {
      "id":"claude",
      "label":"Claude",
      "program":"claude-code",
      "models":["claude-opus-5-5","claude-sonnet-5-5","claude-haiku-4-5-20251001","claude-fable-5-1","claude-sonnet-5","claude-opus-5"],
      "default_model":"claude-opus-5-5",
      "efforts":["low","medium","high","xhigh","max"],
      "effort_default":"",
      "model_efforts":{"claude-opus-5-5":["low","medium","high","xhigh","max"]},
      "model_effort_defaults":{"claude-opus-5-5":"medium"}
    },
    {
      "id":"codex",
      "label":"Codex",
      "program":"codex-cli",
      "models":["gpt-6.1-sol","gpt-6-sol","gpt-6-astra","gpt-5.6-sol","gpt-5.6-terra","gpt-5.6-luna","gpt-6-luna"],
      "default_model":"gpt-6.1-sol",
      "model_source":"bundled",
      "model_error":"",
      "model_note":"",
      "efforts":["low","medium","high","xhigh","max","ultra"],
      "effort_default":"xhigh"
    }
  ]
}
```

The scientist rail's `status` indicates whether at least one pairing of that scientist with the 134 adjectives is available. It becomes `occupied` when every combination is occupied and `unknown` when the database is missing or the query fails. It is not based only on whether the bare surname is registered.

The adjectives are synchronized word-for-word with ORRERY Mail's canonical `SIMPLE_ADJECTIVES` Round 3 list, and the launcher, catalog, and suggestion API use the same source. Custom additions are prohibited because they diverge from name validation in strict deployments.

Codex augments bundled candidates with the entries its local CLI cache lists publicly (`visibility=list`). Entries fetched more than 300 seconds ago still count for the model list and aliases, but not for effort choices or for hiding bundled candidates. Explicit `AGENTSTACK_CODEX_MODELS` restricts candidates to that allowlist; invalid configuration appears in `model_error`. `model_source` is `bundled`, `local_cache`, or `override`. With no configured default and no allowlist, and with selected CLI 0.159.0+ or an unknown version, omission uses the first publicly listed model in the cache (by its `priority`), even from an expired snapshot. When no model is listed, the CLI is older, or an allowlist is set, the initial default is `gpt-6.1-sol` with CLI 0.159.0+, otherwise `gpt-6-sol`; unknown versions use fresh catalog evidence. If that ID is absent from the selected `CODEX_HOME` cache, choose the next cached candidate in order: `gpt-6.1-sol` → `gpt-6-sol` → `gpt-6-luna` → `gpt-5.6-terra` → `gpt-5.6-luna`. Expired snapshots can lower the default too, but an older CLI never moves up to GPT-6.1 Sol. Without a usable cache or next candidate, the existing default remains. Explicit formal IDs are never substituted. Provider `model_note` is empty when the preferred default is unchanged, otherwise it reports both IDs and the reason; a stale snapshot also supplies its timestamp and guidance to start `codex` to refresh it. Cache `identity` is not checked against the current login, and fallback does not prove account authorization. Provider dictionaries `model_efforts` and `model_effort_defaults`, keyed by model ID, take precedence in the UI. New effort levels in a fresh cache are added to the lists. An empty effort list means omit effort and use the CLI default. See [configuration](https://github.com/gyroid-eth/orrery/blob/master/docs/en/telemetry-configuration.md#codex-model-catalog).

Providers that support speed selection return `model_speeds` (choices) and `model_speed_defaults` (initial values), both keyed by model ID. Codex currently offers `["standard", "fast"]` for public models that list `priority`. The child overlay takes precedence over the saved setting, then the model default applies. An empty string means the initial value is unknown. Omit `speed` when the choices are empty or the field is absent, including on older servers.

When opening the picker, call `GET /api/spawn-names?view=models&refresh=1` from the same origin. This asks the selected Codex CLI for missing speed information or information older than 300 seconds. Ordinary reads and launches skip that query. Models and Effort remain available if the refresh fails.

## GET `/api/name-status`

Performs an exact check of a complete identity name.

```bash
curl -s 'http://127.0.0.1:8770/api/name-status?name=WindyFermi'
```

```json
{"name":"WindyFermi","status":"available"}
```

`status` is `available / occupied / unknown`. A missing database, query error, or empty name fails closed as `unknown`. This endpoint does not itself validate name syntax; `POST /api/spawn` validates it separately. HTTP status is 200 for every result.

## GET `/api/suggest-name`

The server attaches a confirmed-available adjective to the suffix selected on the scientist rail.

```bash
curl -s 'http://127.0.0.1:8770/api/suggest-name?scientist=Fermi'
```

```json
{"name":"WindyFermi"}
```

The server checks up to 20 randomly ordered candidates from the canonical adjectives and returns only the first name confirmed as `available`. When the scientist is outside the roster or all checked candidates are occupied / unknown, it returns:

```json
{"error":"no available name found"}
```

with HTTP 409. A name put together locally may already be taken, so check with this endpoint every time before using one.

## GET `/api/fs/dirs`

Suggests working directories. Used by cockpit's New Agent and the phone's folder picker.

```bash
curl -s 'http://127.0.0.1:8770/api/fs/dirs?path=/Users/me/code'
```

```json
{
  "path":"/Users/me/code",
  "dirs":[
    {"name":"project-a","path":"/Users/me/code/project-a"}
  ],
  "truncated":false
}
```

When `path` is omitted, the first `AGENTSTACK_SPAWN_ROOTS` entry is used. For a path outside allowed roots, containing `..`, or naming a nonexistent directory, it returns:

```json
{"path":null,"dirs":[]}
```

Hidden directories and symlinks that leave the root are excluded. Up to 500 entries are returned in name order because the page filters the complete list by the typed prefix. With 501 or more entries, `truncated` is `true`.

## GET `/api/fs/dir-search`

Available from API 41. Matches the trimmed query against folder names case-insensitively, with prefix matches first. An empty query returns an empty list. Missing or repeated `q`, values longer than 255 characters, and unknown parameters return HTTP 400.

```json
{"dirs":[{"name":"Project-A","path":"/workspace/experiments/Project-A"}],"truncated":false}
```

Search covers up to four levels under `AGENTSTACK_SPAWN_ROOTS` and presets explicitly listed in `AGENTSTACK_SPAWN_DIRS`. It skips hidden directories, `Library`, `node_modules`, `__pycache__`, `venv`, `vendor`, and symlinks encountered during discovery. The server inspects up to 12,000 directory entries and reuses the index for 20 seconds. It returns up to 30 matches and sets `truncated: true` when either entry or result limits omit items.

The optional `under` parameter sets the starting directory. It accepts an existing directory within the roots allowed by `/api/fs/dirs` and searches up to four levels below it. Results exclude the starting directory. An empty, repeated, oversized (over 4,096 characters), disallowed, or nonexistent `under` returns HTTP 400. Starting inside an excluded directory returns no matches. The result `path` is absolute.

## GET `/api/agents`

The mobile relay sends `X-Orrery-Mobile-Roster: 1` on loopback requests without a query string. The Dashboard returns the same rows in the same order with only the fields needed for the list and notifications. For example, it keeps only `role` in `annot` and omits `task`, `transcript_path` and resume details. Omit the header for full rows. Older dashboards ignore the header and older relays omit it. Update both components if the full response exceeds the relay's 4 MiB limit.

`last_active` is the time of the last recorded activity. From API 57, running tmux agents use the newest of the tmux session, Mail activity, and verified conversation timestamps. Claude, Codex, dsh and Antigravity use the bound transcript file's modification time. Hermes uses the latest recorded message in the bound SQLite session. Without a verified, readable timestamp, the tmux and Mail timestamps still apply. `last_active_rel` gives the relative age. Use `running` and nullable `act_state` to read the current state. Running rows report `act_state=work` even when elapsed time and context usage are unavailable. The last event can stay old while a long operation writes no record.

`act_disp` is the state to show in a list. It normally equals `act_state`. When a Codex screen gives no answer, `act_state` falls back to `wait`; `act_disp` is then `work` if the terminal title starts with Codex's working mark (such as `⠋`) and the Codex process is alive. Keep using `act_state` to decide whether to send, interrupt or exit. `GET /api/graph` nodes and rows from other computers carry it too. Phone snapshots include it only when it differs from `act_state`. Older versions omit it, so show `act_state` then.

`?name=<name>` builds and returns the row of that one agent. The row is the same as that agent's row in the full response with the same `days`. The top level repeats the requested name as `name`. If `name` is present and `agents` is empty, the roster has no agent with that name. Only an exact match is returned, and `scope` is ignored when `name` is given. An empty name, or more than one `name`, returns 400 `QUERY_INVALID`. An older Dashboard ignores `name` and returns everyone, without `name` in the response, so always select the row by its name.

<a id="agent-runtime-details-legacy-api-41"></a>
### Agent runtime details (API 41)

Agent rows include these display fields in both the full roster and `scope=live`. Values without evidence are `null`. Read the existing `annot.role` for the role and `ctx_used` for context usage.

For running Claude Code and Codex CLI, the roster and graph prefer an observation tied to the verified conversation and launch. Claude's status-line sample must match the current transcript version. Codex reads the latest valid `token_count` from the current launch and discards earlier counts after compaction or rollback. The pane remains the fallback when provider context is unavailable.

| Field | Value | Source |
|---|---|---|
| `cwd` | Absolute path or `null` | The active tmux pane takes priority. Verified history and launch records provide fallbacks. |
| `model_id` | Canonical ID or `null` | Claude Code uses the last assistant record from the bound transcript. Codex CLI uses the footer below the composer and resolves a display name only when it has one match in the local catalog. dsh and Hermes use their verified launch records. |
| `effort` | String or `null` | Claude Code uses the last recorded turn or session effort. A successful local `/effort` command in the same session supplies the value until the next assistant response, including before the first response. Codex CLI and dsh use the current footer when legible. Hermes does not report its current effort here. |
| `effort_unavailable` (API 74) | `unsupported`, `unreported`, or absent | `unsupported` means the model and harness offer no selectable effort. `unreported` means the available choices are unknown. Launch-only choices appear in `efforts` with `effort_live` disabled. |
| `speed_live`, `speed` | `true` with `fast`, `standard` or `null`, or absent | `speed_live: true` marks a running Codex CLI conversation whose speed can be switched. It requires both the running CLI and the CLI that wrote the fresh model list to be 0.175.0 or newer, with Fast supported for the model and enabled. `speed` is read from the footer under the composer and is `null` when it cannot be read. |
| `harness_kind` | `claude`, `codex`, `antigravity`, `dsh`, `hermes`, or `null` | Normalized CLI name from the registered `program`. |
| `ctx_window_tokens` | Positive integer or `null` | The window size from the verified conversation when available. Otherwise, the observed `ctx_window` converted to tokens at the precision of the reported count. |
| `computer_use` | `off`, `view`, `control`, or `null` | The current `orrery-screen` launch permission for a running Claude session, or a recorded screen selection or standard Cua Driver configuration for other screen tools. |
| `browser_use` | Boolean or `null` | Recorded browser selection or an enabled Chrome MCP configuration. Conversation-only Claude sessions use the choice for that launch. |
| `parent_state` | `child`, `top`, or `null` | Explicit tmux parent metadata, records tied to the launch, or a verified persistent profile. |
| `parent_agent` | Parent name or `null` | Populated for a child with a verified parent name. |
| `open_stickers` | `{count, since}` or `null` | Unanswered stickers this agent sent, and the UTC epoch second of the oldest one. None waiting is `count: 0`, `since: null`. `null` means unreadable, not zero. Running rows carry it; a stopped row carries it only while a sticker is waiting. The sticker text is not included. If a running row from a paired computer lacks this field, that computer runs an earlier version. |

The next roster refresh reports permission changes for `orrery-screen`. Other permissions describe launch configuration. Connection status and OS grants are outside this check.

In API 52, a running Claude Code or Codex CLI agent without a launch record can report its current observation in `GET /api/agents` with `permission_source: "process"`. The reader checks the agent's arguments and descendant processes for local Cua Driver and Codex Chrome DevTools, and reads an explicit Claude `--chrome` or `--no-chrome` flag. A `null` in `computer_use` or `browser_use` carries a short English `computer_use_reason` or `browser_use_reason` when the process, its arguments, the screen relay's mode, or the Claude Chrome flag cannot be verified. The mobile Reader receives the current values and those reasons. This describes recognized local tools and launch flags. Connection status, OS access grants, and other MCP servers are outside the observation.

In API 53, Antigravity reports permissions with `permission_source: "launch"`. For a running session with a verified launch generation, computer use reports the current relay mode with `computer_use_source: "relay"`. A saved ORRERY selection carries `computer_use_source: "launch"` or `browser_use_source: "launch"` for the corresponding tool. Unknown values are `null` and carry a reason.

API 60 adds `session_action_revision` to `GET /api/agents` rows with a verified launch and `session_action_pane` to eligible rows. Supporting versions advertise `session_action_revision: true` in `GET /api/version`. Cockpit sends the confirmed revision as `expected_start` to `POST /api/exit` or a permission-changing `POST /api/jump`. Telemetry checks the running launch before acting. For permission changes where Cockpit confirmed that the tmux session is absent, it can send `expected_start: "stopped"`.

On a row with `speed_live: true`, `POST /api/jump` with `session`, `speed` (`fast` or `standard`) and `expected_start` (that launch's `session_action_revision`) switches that conversation's speed. Telemetry types Codex's `/model --speed=…` into the composer, so the composer must be empty and no question, approval, selection screen or paste may be in progress. It can be sent while Codex is working; once Codex accepts it, it applies from the next reply. `pending: true` means only that the command was sent. Read `speed` to see whether it changed. When Codex answers right away that the model has no such speed, the result is `error_code: "speed_unavailable"`. When the command could not be sent, or was sent but not confirmed, it is `speed_not_live` with the reason.

When Cockpit supports it, Phone Reader's `GET /view/terminal` includes `session_speed: true`, and `POST /view/terminal/session` accepts `action: "speed"` with `epoch`, a one-use `ticket` and `value` (`fast` or `standard`).

In API 63, roster rows advertise `permission_batch: true` when both settings can be changed. `POST /api/jump` accepts `computer_use` and `browser_mode` together with the `history_session_id` in `permission`. Telemetry validates the joint selection and applies it in one resume. Single-setting requests and the older `browser_use` field are still accepted.

<a id="output-throughput-legacy-api-67"></a>
### Output throughput (API 67)

A verified conversation with a recent reading returns `decode_tps`,
`decode_avg_tps`, `decode_source` (`stream`, `engine`, or `request`),
`decode_at` (UTC epoch seconds), `decode_active`, and `decode_estimated`.
The roster omits all six fields when the reading is missing, unbound,
non-finite, from the future, or older than 300 seconds. If only the
average is unavailable, `decode_avg_tps` is `null`.

- dsh measures the current session's output stream. It estimates from
  character counts before usage arrives. A completed stream without usage
  also carries `decode_estimated: true`. A reported engine rate takes
  precedence. The average includes only streams with usage evidence in
  the current launch and session.
- Claude Code uses the span between the first and last assistant blocks and
  discards spans under 0.5 seconds. For a single block, it measures from the
  preceding user message or tool result. Codex CLI uses token count timestamps
  and skips quota rebroadcasts whose cumulative usage has not advanced.
  Both averages divide total output tokens by the total elapsed seconds of
  usable requests in the last 64 KiB of the log. Their `decode_active` is `false`.

- API 69 also covers running Hermes and Antigravity agents. Hermes uses the
  reported output tokens and duration of completed model requests. Interactive
  Antigravity uses the observed model response's output tokens and elapsed
  invocation time. Both read a sidecar bound to the verified conversation
  and current launch and report `decode_source: "request"` and
  `decode_active: false`. Antigravity reports `decode_estimated: true` because
  its timing is observed. Headless samples are saved separately from the
  interactive roster.

<a id="context-rotation-evidence-legacy-envelope-version-1"></a>
### Context rotation evidence (envelope version 1)

`GET /api/agents?scope=live` accepts the optional `X-Orrery-Context-Rotation: 1` header on the POSIX dashboard. It adds `context_rotation_evidence_version: 1` to the response. Without the exact opt-in header, the roster keeps its ordinary fields and observation path. The envelope advertises its version independently of the dashboard API generation. Dormant global mode leaves this envelope unavailable.

A row carries `context_rotation_evidence` only when the dashboard can verify a live, managed temporary child, its current parent, Mail owner, process generation, and a local declaration of a safe checkpoint for unfinished work. Persistent agents, independent sessions, and parents with descendants are excluded. Busy, stopped, retired, stalled, compacting, approval and question states exclude a child. A waiting prompt by itself supplies no checkpoint or assignment evidence.

| Fields | Meaning |
| --- | --- |
| `managed_ephemeral_child`, `has_children` | `true` and `false` respectively. A known descendant invalidates the declaration. |
| `mail_instance_id`, `mail_agent_id` | Current Mail instance and the positive numeric registration ID in that instance. |
| `assignment_id`, `assignment_state` | Operator-supplied stable ID and `unfinished`. |
| `generation` | The current row's `session_action_revision`. |
| `checkpoint_safe`, `checkpoint_at` | `true` and the declaration's Unix timestamp. The checkpoint expires after 15 seconds. A change to the native transcript or withdrawal of the receipt also invalidates it. |
| `context` | `source` (`claude_statusline` or `codex_rollout`), `used_percent` equal to `ctx_used`, original Unix `observed_at`, bound `session_id`, and matching `generation`. Samples expire after 120 seconds. |
| `git`, `reservation_paths` | Optional Git snapshot with `branch`, `head`, and `has_uncommitted_changes`, and absolute active reservation paths or patterns verified for the current Mail owner. An empty reservation list means there are none. Unverified fields are omitted. |

Pane fallback can still populate the ordinary `ctx_used` field while the envelope is absent. Repeated polling preserves the original native observation time. An idle harness such as Codex CLI can keep returning the same last sample, so consumers that require two distinct observations can remain without a candidate.

An operator records a checkpoint after confirming that the assignment is still needed, the child has no descendants, and there is no active work, pending question, approval, or unconfirmed external write. Use the current row's `session_action_revision`, `history_session_id`, and bound `transcript_path`. Get the Mail instance and agent ID from the instance roster or authorized Mail reads such as `health_check` and `whois` in project mode. Keep the same assignment ID for the same work.

```bash
python3 -m dashboard.context_rotation_evidence \
  --runtime-dir "$TELEMETRY_RUNTIME_DIR" \
  --mail-instance-id "$MAIL_INSTANCE_ID" --mail-agent-id "$MAIL_AGENT_ID" \
  --generation "$SESSION_ACTION_REVISION" --session-id "$NATIVE_SESSION_ID" \
  --assignment-id "$ASSIGNMENT_ID" --transcript "$NATIVE_TRANSCRIPT" \
  --confirm-safe-unfinished-leaf
```

Run this from the checkout or installed package root. Use the physical absolute path of the existing runtime directory. The helper atomically records a mode-`0600` receipt in the owner-only `context-rotation-checkpoints` subdirectory of the runtime. Deleting that numeric-agent receipt withdraws the checkpoint. Pass `--workdir` with a trusted local Git working directory to include its Git snapshot. The Git flag covers worktree and index changes. Unsaved editor buffers require separate confirmation. The roster request only reads evidence.

### Instance-scope reads (API 62)

`/api/agents` reports `scope_mode` in the full response and with `scope=live`. Instance responses carry `mail_instance_id` at the top level and on each row. Rows also carry `mail_agent_id` and `observation`. The full response includes unregistered tmux rows with `mail_agent_id: null`. A same-name pane leaves a registered ID visible. Its observation remains `unknown` until the pane is linked to that registration. The live roster and per-agent `history-binding` check the same launch evidence. Read clients check that the roster and `/api/version` identify the same Mail instance and look up a numeric ID only when it identifies a unique registration. The `days` query still selects the history window.

### Project-scope read metadata (legacy project scope, API 37)

Legacy responses add top-level project_key, identifying the Dashboard project used to select historical registrations without tmux. It does not mean every roster row belongs to that project. Each agent row adds nullable project_key. Live tmux rows use the existing single registration-index read; names shared by projects, missing registrations and unavailable registration indexes yield null. Historical rows identify the project already selected by the exact-project SQL query. A Mail project is a coordination namespace, not a working-directory claim.

Read-only clients restricting exposure must verify the top-level project separately from every row and never treat null as an allowed project. Existing row selection/order, liveness, UI and write authorization are unchanged. Scope=live also carries the same top-level project key. Fresh retains its instance/agent-ID contract without adding legacy projects.

<a id="conversation-history-binding-legacy-api-35"></a>
### Conversation history binding (API 35)

Claude / Claude Code, dsh and Hermes return only verified own conversations through these common fields. Determine the storage format from the existing `program` and provider conditions; no separate format field is added.

| Field | Type and meaning |
| --- | --- |
| `history_binding` | `bound` (own record verified), `unbound` (unverified), or `stale` (own record predates the current launch) |
| `transcript_path` | Absolute physical file path only when bound; otherwise null |
| `history_binding_reason` | Short human-readable reason; empty when bound |
| `history_binding_reason_code` | Stable machine-readable code, including provider-specific conditions |
| `history_session_id` | Provider-native session ID (required for Hermes database reads), or null if unverified |
| `history_receipt_ts` | Original receipt timestamp (ISO 8601 string), or null if unavailable; preserve offset-free values as written |
| `history_workspace` | API 56. A bound Antigravity row includes the absolute workspace from the verified launch receipt. The Reader uses it to resolve relative paths for image steps. |

Cwd, timestamps and latest-session scans never establish ownership. Binding does not prove process liveness. Existing Codex fields and states and the protected fresh `/api/history` path remain unchanged.

#### Claude / Claude Code

Existing Claude receipts use host local time without an offset; the original value is preserved for display. Authority comes from the current project's Mail agent ID and its `session_index/<id>.json` receipt (schema 2, `binding_kind:self`), written by SessionStart or the self-registration hook. Agent ID, name, project and registering caller must agree. A regular transcript directly inside a Claude projects project directory must have the receipt's session ID as its filename and as the first native user/assistant record's `sessionId`. Names in message text, cwd and modification times never establish binding.

Reason codes are `binding_missing` (no receipt), `invalid_binding` (invalid self-registration, project or format, or a receipt changed during verification), `ambiguous_binding` (another agent's self receipt claims this conversation), `no_transcript` (file type/location requirements failed), and `id_mismatch` (session ID mismatch or unverified metadata). Prefix inspection is limited to 64 lines / 256 KiB. Empty or partial files, a native ID absent within that limit, symlinks, subagent files and storage outside standard Claude projects remain unbound.

A receipt timestamp older than the current tmux `session_created` returns `stale` / `receipt_predates_session`, retaining native ID and receipt time with a null path. Offset-free timestamps are compared in dashboard host local time, assuming its timezone has not changed. Hook receipt replacements are reflected by the next roster computation, without restoring a cached old path. This comparison cannot distinguish CLI replacement inside the same tmux session, same-second restarts or a missing receipt time: until a new hook completes, the last self-registered conversation may remain visible. Retirement alone preserves exact archival binding. Binding identifies the last self-registered conversation; it does not prove process liveness. Existing Codex states and the protected fresh `/api/history` path are unchanged.

#### Codex CLI

In API 70, Telemetry's `GET /api/history` verifies the `.jsonl.zst` representation at the exact location and basename recorded in the receipt, decompresses it on the server, and returns normalized events. Clients that read `transcript_path` directly handle their own decompression. When both forms exist, the plain `.jsonl` takes precedence and the session appears once. The reader uses the first available decoder among Python's `compression.zstd`, `zstandard`, and the `zstd` command. `history_binding_reason_code` and `resume_capability` report `zstd_unavailable` when no decoder is available and `compressed_history_invalid` when the archive is damaged or unreadable.

A verified Codex rollout supplies `history_session_id` while `history_binding` is `bound`. During a resume awaiting its own hook, the ID comes from the exact prior receipt and rollout verified for that resume.

#### dsh (DeepSeek Harness)

`history_receipt_ts` is the callback's UTC ISO 8601 timestamp. A launch expectation prepared after this update and the child's own `agent/created` callback bind the current project's Mail ID to the native persistence backend's `locate(header)` address and its device/inode after flush. Current default storage is Zstd-framed JSONL at the child's private `DSH_HOME/sessions/<workspace>/<session>/session.v4.jsonl.zstd`; `DSH_TUI_DATA_DIR` holds TUI settings. Root IDs are recorded before locator, flush or receipt publication. Observing another root in the same launch permanently conflicts that launch even if later persistence fails; a repeated callback from the original root cannot restore binding before a new formal launch. A failed root-observation write retains the acquired lock; a failed contender marker also prevents the owner from publishing or releasing its lock. I/O recovery alone cannot restore binding: a new formal launch nonce is required. A receipt older than the current terminal returns `stale` / `receipt_predates_session`, keeping native ID and original timestamp with a null path. Terminal-free retired archives keep the same exact verification. Resume rotates the launch nonce and withholds the old receipt until a new callback arrives. Retirement preserves exact archival binding while the same registration and receipts remain. Changed registration, removed proof, multiple root sessions in one launch, file replacement or symlinks remain unbound. Old launches without these receipts and custom storage locations never fall back to cwd, timestamps or latest-session scans. This raw-path contract applies to legacy. Cockpit needs a separate dsh Zstd/native-event parser.

#### Hermes

Only `history_binding: bound` publishes `transcript_path` (the absolute child-owned `HERMES_HOME/state.db` path). Bound/stale rows include the evidence's `history_session_id` (native ID) and `history_receipt_ts` (the callback's original ISO timestamp, with UTC offset). Existing `program: hermes` identifies the format. Readers must verify **both the database path and session ID** and filter `messages.session_id`: multiple sessions share one HOME/database. This path is not a JSONL transcript.

Binding verifies the project/agent registration, child-specific launch/input, pinned private HOME, self `on_session_start` callback, and exact CLI session in SQLite. It never selects by cwd, newest session, or modification time. Missing/mismatched proof or a launch/resume in preparation yields `unbound`; a receipt older than a new terminal launch without explicit exact resume yields `stale`. Neither publishes a path; `history_binding_reason` / `history_binding_reason_code` explain why. Success uses an empty explanation and code `bound`. Retired children remain readable while proof is retained; removal/purge unbinds them. Provider-internal switching/compression without a new callback can leave this binding on the earlier recorded segment; it never guesses descendant sessions or emergency diverted JSONL. Fresh Hermes TUI history uses the protected `/api/history` route described above.

#### Antigravity (API 48)

For managed interactive launches, the official hook binds the conversation UUID and its `transcript.jsonl` or `transcript_full.jsonl` path to the current Mail registration and tmux launch. The ordinary binding fields publish the path only when bound. The top-level TUI statusLine is authoritative: when `/new`, a fresh login, or `/resume` changes the top-level UUID, it rebinds the receipt to the new conversation. A subagent SessionStart/PreInvocation carrying another UUID does not replace or poison a status-bound receipt. Before any statusLine binding, a hook-only launch that receives more than one UUID still returns `unbound` with `session_conflict`. Headless result logs are outside this binding.

### Other agent display fields

API generation 24 lets running dsh/Hermes agent rows and `/api/graph` nodes return `work`, `question` or `ask` in `act_state` from supported current operation controls. A complete current input frame with no work/question/approval evidence returns `wait`. Hidden, incomplete or unsupported shapes return `null` (unknown); absence alone never implies waiting. Activity does not determine liveness, completion or stop eligibility. Existing Claude/Codex classification is unchanged. See [supported native displays and limits](native-capabilities.md#activity-classification-boundary).

API generation 19 adds nullable `provider_stall` to live Codex CLI agent rows and graph nodes: `{kind: "model_capacity", since: <UTC epoch seconds>, error: <one error line>, notification_status: <status>}`. Status is `sent`, `no_parent`, `parent_unverified`, `delivery_unknown`, or `failed`. It does not change `act_state`. The dashboard observes two distinct current capacity-error captures and sends one notice from the existing child identity to its verified parent. Observed work rearms it; a proven append of "previous stop → newly submitted input → new capacity error" in the same pane also produces a new notice after two captures confirm that boundary. Ambiguous history retains the current episode. GET requests never send messages. An uncertain delivery is not retried. Global mode is not supported yet; see [provider stops](https://github.com/gyroid-eth/orrery/blob/master/docs/en/dashboard.md#provider-stop-notifications-legacy).

There is no query. The cockpit and dashboard fetch it every few seconds.

Response:

```json
{
  "ts":1785480000,
  "agents":[
    {
      "name":"WindyFermi",
      "session":"WindyFermi",
      "running":true,
      "category":"agent",
      "model":"gpt-5.6-sol",
      "provider":"openai",
      "task":"README を更新",
      "resume_capability":"not_required",
      "last_active":1785480000
    }
  ]
}
```

Actual rows also include display fields such as pane title, state, elapsed, context, attach, and latest message. The frontend ignores unknown fields.

Each row's `resume_capability` is a fixed reason code decided by the backend. A pre-verified row is `ready`. When a finished Claude row has neither an exact index nor a confirmed cache entry matching the transcript-directory mtime, display APIs return `verification_required` without reading every transcript. This code is excluded from NETWORK bulk resume, but one `/api/jump` call from the detail panel action performs the full check and continues through resume in the same request if it becomes `ready`. The confirmed result is reused until the directory mtime changes. A live row that needs no resume is `not_required`; an unconfirmed provider is `unsupported_provider`; failures to verify history, cwd, CLI, formal registration, Codex launch provenance, credential, identity, or configuration are `no_history`, `cwd_missing`, `cli_missing`, `registration_missing`, `provenance_missing`, `credential_missing` / `credential_permission`, `identity_mismatch`, and `config_unrestorable`, respectively. Codex provenance accepts only product-launched `child` or `standalone`; older rows with unknown origin fail closed. Expired retained material reports `retention_expired`; an explicitly purged entry reports `purged`. Display APIs share a short cache, but `/api/jump` bypasses it and rechecks immediately before acting.

API 70 rosters also report `legacy_state_incomplete` for a child record in the current project that lacks metadata required for resume. Where there is no matching Mail registration or terminal, the record appears as a `gone` row with `display_only: true` and an empty `program`. The history window uses the file's modification time for these rows. The read-only MCP adapter excludes display-only rows from registration counts, lists, and lookups. Existing Claude migration remains available when its normal checks pass.

Conversation-only resume returns `resume_mode: conversation_only`, `mail_status: unavailable`, a fixed `mail_reason` (`credential_absent` / `retention_expired` / `mail_schema_unsupported`), and `mail_message` stating that this agent cannot send or receive ORRERY Mail. The NETWORK label/details and an initial terminal line show the warning. `resume_capability: ready` verifies conversation-resume prerequisites; it does not prove successful Mail owner authentication.

API generation 4 adds these fields. GET `/api/agents` and `/api/graph` Claude rows also carry `mail_status`, `mail_reason` and `mail_message`. Missing fields mean Mail reachability is unreported, not authenticated. Explicit purge still refuses; safely validated expired Claude material permits conversation-only resume. Codex expiry refusal is unchanged.

API generation 5 adds `resume_mode` to finished Claude rows that can be resumed (`ready` or `verification_required`), before any resume. `mail` means the resume authenticates the owner and unretires its Mail row, or refuses without launching; it never falls back to a conversation-only resume. `conversation_only` means the conversation resumes without touching Mail, and the row also carries `mail_status: unavailable` with `mail_reason` / `mail_message`. The `/api/jump` response reports the same `resume_mode`; a Claude resume that restores Mail now returns `resume_mode: mail`. `resume_capability` keeps its codes and meaning, so a caller that resumes on `ready` is unaffected. Codex rows, rows that cannot be resumed and running rows carry no `resume_mode`.

Rows and responses with `mail_reason: mail_schema_unsupported` also carry `mail_remedy`: update the ORRERY Mail this installer deployed with `./scripts/install.sh --update-mail`, let the conversation-only session exit, then resume again; if the dry run refuses, follow [the Mail update guide](https://github.com/gyroid-eth/orrery/blob/master/docs/en/agentstack-mail-update.md) instead. The same text ends `mail_message`, so a caller that shows `mail_message` gets it without reading the new field (the API generation is unchanged). `credential_absent` and `retention_expired` cannot be fixed from the dashboard and carry no remedy. A running conversation-only session reports `mail_status` / `mail_reason` / `mail_message` even when its retired Mail row leaves `program` empty.

## GET `/api/agents/<name>/history-binding`

The binding of one agent, which the cockpit's conversation-history reader confirms before it shows content (API 36). It is the same verdict as that agent's row of `/api/agents?scope=live` (running judgement by `lookup_agent`, the 30-day window, binding by the same functions as the roster), without reading any pane or building any other agent's row.

```bash
curl -s http://127.0.0.1:8770/api/agents/AgentName/history-binding
curl -s 'http://127.0.0.1:8770/api/agents/AgentName/history-binding?usage=1'
```

Response (without `?usage=1`):

```json
{"ok":true,"agent":{"name":"AgentName","program":"claude-code","category":"agent","running":true,"created":1793775600,
 "history_binding":"bound","transcript_path":"/abs/path.jsonl","history_binding_reason":"","history_binding_reason_code":"bound",
 "history_session_id":"…","history_receipt_ts":"…","history_workspace":null}}
```

- An agent that was switched from another provider also has `past_conversations`, its earlier conversations, oldest first. Each has an `id` and the binding fields above.
- Without `?usage=1`, the response contains the existing fields only and does not scan the conversation. API 56 adds `history_workspace`, which is `null` when no verified Antigravity workspace is available. See [conversation history binding](#conversation-history-binding-legacy-api-35) for field definitions
- Only when `?usage=1` is passed, `efficient_file_io` and `usage` are added (not added to `/api/agents`):
  - `efficient_file_io`: the child launch selection (`true` / `false`), or `null` when absent, standalone, or unreadable
  - `usage`: `{"available":true,"requests":12,"input_tokens":48567,"cache_read_tokens":12000,"cache_creation_tokens":2000,"source":"claude_transcript","reason":null}`. Supported: Claude (`claude_transcript`), Codex (`codex_rollout`), dsh (`dsh_session`), and Hermes (`hermes_state`; sums compression ancestors up to 64 links while excluding branches, resets, and subagents). Antigravity returns `unsupported_harness`
  - `input_tokens` always **includes cache tokens** across all supported harnesses (`cache_read_tokens` and `cache_creation_tokens` give the breakdown). Claude subagent conversations live in separate files and are excluded
  - When unbound, unsupported, unreadable, mismatched, oversized, or timed out, `available` is `false`, numeric fields are `null`, and `reason` holds a short code (`not_bound`, `unsupported_harness`, `unreadable`, `session_mismatch`, `too_large`, `timeout`). `0` only means confirmed zero, never unknown. Failed reads are not cached. Conversation text is never returned
- A name that is not a live-roster row (retired, gone, warm-up, unregistered) or is malformed returns 404 `{"ok":false,"error":"agent_unavailable"}`
- A read-only GET with the same Host/Origin handling as `/api/agents` (loopback). Fresh and global answer 404 `agent_unavailable` without a legacy judgement (in global, a failed operator admission before any route answers 503). The protected fresh history path is unchanged
- Use it only when `api` is 36 or later; on any other failure (another 404, a 5xx, a transport failure) or with an older dashboard, confirm with `/api/agents?scope=live` as before

## GET `/api/unpushed-work`

For each folder one agent worked in, returns how many commits are not pushed and whether there are uncommitted changes. Folders come from the agent's file reservations, including released ones, so a worktree other than the launch folder is found too. It checks once, when asked by name, and never fetches. The roster and graph responses do not include it.

```bash
curl -s -H 'X-Orrery-Unpushed-Work: 1' 'http://127.0.0.1:8770/api/unpushed-work?name=AgentName'
```

```json
{"ok":true,"name":"AgentName","known":true,"source":"file_reservations",
 "places":[{"folder":"topic","state":"git","unpushed":2,"uncommitted":true,"repository":null,"shared_with":[],"shared_more":0}],
 "more":0,"unchecked":false,"checked_at":"2026-12-26T08:56:05+00:00"}
```

- `known`: `false` when no folder could be identified. `places` is then empty
- `places`: up to 5, most recently reserved first. `more` counts the rest
- `unchecked`: `true` when any reservation was skipped because its folder could not be checked. The folder is not named
- `state`: `git` (counted), `no_remote` (no remote is configured), `no_remote_refs` (no remote branch has been recorded yet), `unavailable` (Git could not check), `missing` (the folder is gone), `not_git` (not a Git folder)
- `unpushed`: commits in the current HEAD that no locally recorded remote branch contains. An integer only when `state` is `git`, otherwise `null`
- `uncommitted`: `true` when there are changes, staged or not, or untracked files. `null` when unknown, for example when a folder cannot be read. Submodule contents are not checked. Also `null` when a file uses an external filter such as Git LFS
- `repository`: a repository name that tells apart listed folders with the same name, otherwise `null`
- `shared_with`: other agents in the same project that reserved the same place, newest first, up to 3. `shared_more` counts the rest. They are not necessarily the ones who made the changes or who use the folder now
- `checked_at`: when the check finished (UTC)

`null` means unknown, not that nothing remains. Folders outside `AGENTSTACK_SPAWN_ROOTS` (the home directory when unset), paths through symbolic links, relative reservations, and clones that borrow objects from elsewhere appear in neither `places` nor `more` and set `unchecked` to `true`. Folders written to without a reservation are not known at all. Even when every row is `0` and `false`, some of the agent's work may still be unpushed.

Paths, file names, commit messages, and remote URLs are never returned. Each Git command stops after 2 seconds. Once the whole check, including reading the reservations, has taken 5 seconds, the remaining folders are not checked and are reported as unknown.

| Failure | When |
| --- | --- |
| 400 `invalid_request` | `name` is missing, repeated, or malformed, or another parameter is present |
| 403 `local_browser_required` | the request is not from this machine's loopback, has another origin, was forwarded, or lacks `X-Orrery-Unpushed-Work: 1` |
| 404 `agent_unavailable` | the name is not on the roster, belongs to an agent on a connected machine, or exists in more than one project |
| 503 `work_unavailable` | the reservations could not be read, or reading them took too long |

## GET `/api/graph`

`reader=1` is for the phone relay. It skips work the phone does not use, so `edges` can be empty, each row's `act` can be 0, and `resume_capability` is absent. It also leaves out `declared_wait` from [declared waits](#declared-waits). Everything else is the same.

`similarity=1` adds `similarity` to the response. `similarity=only` returns that field alone. Both leave out the test agent `agentstack-selftest`. `eligible` lists the running names that can be compared, `pairs` holds `[name, name, cosine similarity]` for each pair with a positive value, and `version` identifies a result so clients can reuse it. When two `eligible` names have no entry in `pairs`, their value is 0. A name that cannot be compared, such as one with an empty description, has no value. Ordinary requests and `spawn_only=1` skip the calculation.

`GET /api/graph?similar_to=UnitA` returns up to five matches, highest value first, as `{"name":"UnitA","eligible":true,"matches":[["UnitB",0.23]]}`. If the name cannot be compared, `eligible` is false and `matches` is empty.

Telemetry on each computer normalizes the first 512 characters of the role and of the task description (annotations take priority), then compares the log frequencies of consecutive two- and three-character sequences. The provider makes no difference. Agents on other computers are included only from a peer snapshot less than 30 seconds old, and only if they are running, shareable and current. They appear as `name@computer-slug`. A similarity request never contacts another computer. Older versions omit these fields.

API generation 26 adds the unnormalized `model_raw` field to `/api/graph` nodes. The dashboard displays `provider=strata` / `locality=local` with the existing Local hexagon and prefers `model_raw` when selecting a maker such as Qwen. Unknown makers keep an empty hexagon. Provider and locality meanings are unchanged.

Query:

| Field | Default | Meaning |
| --- | --- | --- |
| `days` | `4` | Period for mail / spawn history |
| `all` | `0` | Include every agent with `1` / `true` |
| `similarity` | none | `1` adds `similarity` to the response. `only` returns `similarity` alone |
| `similar_to` | none | Agent name. Returns up to five agents doing similar work |

```bash
curl -s 'http://127.0.0.1:8770/api/graph?days=4&all=0'
```

Response:

```json
{
  "nodes":[{"id":"WindyFermi","name":"WindyFermi","resume_capability":"not_required"}],
  "edges":[{"source":"Parent","target":"WindyFermi","count":3}],
  "spawn":[{"parent":"Parent","child":"WindyFermi"}],
  "timestamp_diagnostics":{"invalid_count":0,"fields":{}},
  "degraded":false,
  "ts":1785480000
}
```

ORRERY Mail timestamps are normalized to epoch seconds before comparison, whether they are legacy ISO 8601 text or integer microseconds from the Rust implementation. If an unparseable value other than NULL or empty text is present, the response reports `timestamp_diagnostics.invalid_count` and affected `fields` and sets `degraded` to `true`. An unparseable value is never treated as epoch 0.

`/api/agents` and `/api/graph` run at most one computation per query at a time. A request that arrives during one receives the next computation, which starts right after it, so nothing shown gets older. A request that has waited 30 seconds for another request's computation without a result is answered `503` with `Retry-After: 1` and `{"error":"busy","retry":true}`; keep the previous view and poll again. The 30 seconds bound the wait only: a request that starts the computation itself is not limited, and one that waited and then computes can take longer than 30 seconds in total. This response exists from API generation 6.

When the Mail data source cannot be read, the response is HTTP 200 with an `error`, `degraded: true`, and empty `edges / spawn`. `nodes` can still include display-only rows from local legacy child records.

## GET `/api/history`

Query:

- `session`: tmux / agent name
- `limit`: maximum number of events; default `220`

```bash
curl -s 'http://127.0.0.1:8770/api/history?session=WindyFermi&limit=220'
```

The response includes `ok`, the source file, `shown` / `total`, and normalized `events`. Each event has `role`, `kind`, `text`, and `ts`, hiding Claude / Codex transcript differences from the frontend.

## GET `/api/agent-history`

Single agent:

```text
/api/agent-history?name=WindyFermi&hours=24
```

Union for REPLAY:

```text
/api/agent-history?names=Parent,WindyFermi&include_pane_states=1
```

| Field | Meaning |
| --- | --- |
| `name` | Single agent |
| `names` | Multiple comma-separated agents. Takes precedence over `name` when specified |
| `hours` | Lookback. Auto-fits to the event range when omitted |
| `include_pane_states` | Include ask / pane-state events for `1 / true / yes / on` |

The response is `{ok, events, ...}`. Each event includes the timestamp, kind, agent, counterpart, state, and message metadata needed by replay, when applicable.

## GET `/api/edge-messages`

```bash
curl -s 'http://127.0.0.1:8770/api/edge-messages?a=Parent&b=WindyFermi&limit=60'
```

- `a`, `b`: agent names
- `limit`: default `60`

The response is `{ok, messages}`. Each message includes direction, subject, body, importance, and timestamp and is used by the NETWORK edge drawer.

## GET `/api/mail/topic`

```bash
curl -s 'http://127.0.0.1:8770/api/mail/topic?topic=board-demo&limit=50'
curl -s 'http://127.0.0.1:8770/api/mail/topic?topic=board-demo&limit=50&before_id=8410'
curl -s 'http://127.0.0.1:8770/api/mail/topic?topic=board-demo&after_id=8452'
```

Since API 80, one Mail topic's messages can be read with every recipient's kind and read and ack times. An add-on that keeps a board per topic no longer has to gather `/api/edge-messages` pair by pair.

- `topic`: required; 1-64 letters, digits, `-` or `_`, as Mail allows for a topic; matched without regard to case, as Mail's `fetch_topic` does
- `limit`: default `50`, clamped to `1`-`200`
- `before_id`: messages older than this id, newest first (without it, from the newest)
- `after_id`: messages newer than this id, oldest first; asking again with the last id read skips none beyond `limit`
- `before_id` and `after_id` do not go together. Numbers are non-negative decimal integers; an unknown key, a repeated key, an empty value or a number out of range is HTTP 400 `QUERY_INVALID`
- When Mail cannot be read (an instance mismatch, for example) the answer is HTTP 503

The response is `{ok, topic, order, count, has_more, messages, next_before_id | next_after_id}`. `order` is `newest_first` or `oldest_first`. When the page has messages, the last id is returned as `next_before_id` (`next_after_id` with `after_id`), and `has_more` is `true` when there are more. Each message has `id`, `ts`, `ts_unix`, `sender`, `subject`, `body_md`, `importance`, `ack_required`, `thread_id`, `reply_to` and `recipients`, which lists each recipient's `name`, `kind`, `read_ts` and `ack_ts`, `to` first, then `cc` and `bcc`.

- Read and ack times change on older messages too, so `after_id` alone does not show them: re-read the page being shown.
- Mail does not store a reply's direct parent, so `reply_to` is `null`; `thread_id` groups a conversation.
- It reads this machine's Mail only. Because it lists bcc recipients, it is not available through the peer relay (`/api/peer-relay/`). The fresh and global runtimes do not serve it yet.

## GET `/api/mail/terminal-delivery`

```bash
curl -s 'http://127.0.0.1:8770/api/mail/terminal-delivery?ids=8452,8453'
```

Tells whether a Mail's notice appeared in the recipient's terminal, from the watcher's own record. `ids` takes any number of Mail ids separated by `,`; anything else in it is HTTP 400.

The response has the form `{"ok":true,"deliveries":{"8452":{"WindyFermi":{"state":"no_session","ts_unix":1785480000}},"8453":{}}}`: for each Mail id, only the recipients that have a record. `ts_unix` is the time of the last attempt.

| `state` | Meaning |
| --- | --- |
| `shown` | The notice was typed into the terminal and its submission was confirmed |
| `no_session` | No tmux session had the recipient's name. It is not sent again |
| `unconfirmed` | It was attempted, but nothing has confirmed yet that it appeared |

- A recipient that is not listed means that nothing is known. **It does not mean undelivered.** A record goes about 7 days after the last attempt. Recipients that use no terminal (`orrery-daemon`, `codex-app`, `orrery-dot`, `orrery-muse` and `orrery-chatgpt`), recipients of an unknown kind, recipients in another project or on another computer, a Mail that was read before its notice appeared, a terminal that ended after Enter was pressed but before the notice was confirmed, and a success recorded by a watcher older than this endpoint are not listed either.
- `shown` does not mean the Mail was read or the work started. Read (`read_ts`) and ACK (`ack_ts`) are separate values; none is inferred from another, and this endpoint changes neither.
- It reads this computer's record only. It is not available through the peer relay (`/api/peer-relay/`) or to phones.

## GET `/api/messages-since`

```bash
curl -s 'http://127.0.0.1:8770/api/messages-since?since=1785480000&limit=80'
```

- `since`: Unix epoch, default `0`
- `limit`: default `80`

The response contains the message list and watermark for live comet. Missing configuration is represented by an empty list and diagnostics so HTTP polling can continue.

## GET `/api/annotations`

```json
{
  "ok":true,
  "annotations":{
    "WindyFermi":{"role":"docs","group":"release","task":"Review release documentation"}
  }
}
```

Annotations are read and written through `GET /api/annotations` and `POST /api/annotate`.

## GET `/api/deliverables`

```bash
curl -s 'http://127.0.0.1:8770/api/deliverables?agent=WindyFermi'
```

```json
{
  "ok":true,
  "agent":"WindyFermi",
  "vault":"",
  "items":[
    {
      "title":"LOG_2026-08-01T0900 Release audit",
      "rel":"LOG_2026-08-01T0900 Release audit.md",
      "vault":"",
      "mtime":1785542400
    }
  ]
}
```

At most 25 items are returned. If `AGENTSTACK_DELIVERABLE_ROOTS` is set, its `:`-separated roots are scanned recursively. Otherwise project mode looks for `logs/` under the project, vault, or working directory / Git root, in that order. Instance mode uses the existing roots supplied by `AGENTSTACK_LEGACY_DELIVERABLE_ROOT` or stored as `legacy_deliverable_roots` in `connections/local.json`. If the old project is still configured, its `logs/` is a fallback. With no candidates the result is empty. Only items whose `LOG_*.md` frontmatter `agent:` matches the query agent are returned.

An item's `vault` is the vault name only when the file is inside `AGENTSTACK_VAULT`. In that case `rel` is a vault-relative path and the UI can create an Obsidian link. Outside the vault, `vault` is empty, `rel` is relative to the scan root, and the UI displays a non-link item. Top-level `vault` is a compatibility field returning the configured vault name.

## GET `/api/custom-portraits`

There is no query.

```json
{"mybot":"mybot","windyfermi":"Fermi"}
```

If the configuration file is unspecified or unreadable, an empty mapping is returned.

## GET `/api/term`

```bash
curl -s 'http://127.0.0.1:8770/api/term?session=WindyFermi&lines=500'
```

- `session`: required
- `lines`: capture line count; default `500`

The response is `{ok, session, text, ...}`. The session name is validated before running `tmux capture-pane`.

## GET `/api/mail-watcher-health`

There is no query.

The response includes at least these diagnostics:

```json
{
  "status":"green",
  "watcher_running":true,
  "signal_count":0,
  "actionable_signal_count":0,
  "orphan_signal_count":0,
  "signal_sessions_known":true,
  "blocked_recipients":[],
  "stuck_recipients":[],
  "stalled_recipients":[],
  "last_success_age_s":4,
  "recent_results":{"success":3}
}
```

The header indicator uses the watcher process, signal backlog, most recent success time, and delivery results from the last ten minutes.

API 11 keeps `signal_count` as the total, including legacy signals, and adds `actionable_signal_count`, `orphan_signal_count` and `signal_sessions_known`. Only signals at least 24 hours old with a confirmed absent tmux recipient and no persistent headless runtime manifest are orphans. Measurement failures keep all signals actionable. A stopped watcher or more than 50 actionable signals is `red`; a pending actionable signal with no success in the last 120 seconds is `yellow`; otherwise health is `green`.

`blocked_recipients` lists recipients whose terminal notification has remained unresolved for at least three minutes and still has a corresponding signal. These delays turn the health indicator `yellow` even when other recipients are receiving notifications. The `red` conditions take precedence. The dashboard Mail indicator shows the affected recipients.

Starting with API 59, `stuck_recipients` lists recipients whose same terminal editor still contains a watcher-owned draft after three minutes. A recipient leaves the list when the match expires, the original pane is replaced, or the signal disappears. Dashboard and Cockpit use this list in their Mail displays.

`stalled_recipients` lists recipients whose same notification failed at least three times, was retried within the last ten minutes, and still has a corresponding signal. Read notifications are excluded. It also covers drafts whose ownership could not be verified. The dashboard uses it for the `yellow` status and the Mail indicator, and the sender (parent) is told once per recipient per unresolved episode.

## GET `/portrait`

```text
/portrait?name=Curie&hi=1
```

- `name`: portrait key
- `hi`: prefer high resolution with `1 / true`

PNG files are searched in the order overlay, high-resolution bundle, then 64px bundle. A safe unregistered name gets a fallback SVG; an invalid path gets 404.

## GET `/assets/<file>`

Only basenames immediately under `dashboard/assets` are served. Allowed extensions are `.svg` and `.png`. `/`, `..`, and other extensions return 404.

## POST `/api/jump`

File reservations end when the agent exits, and a resume does not bring them back. The first Mail notice after a resume ends with one line that asks the agent to reserve its files again.

### Resume on another model

With `model`, a stopped child resumes the same conversation under the same name on another model of its harness: Claude Code, Codex, Antigravity, dsh or Hermes. The command is `agentstack-resume <name> --model <model>`.

- An open agent is refused. Close it with `/api/exit` first.
- A model that cannot be chosen is refused before the start, by the same checks as New Agent.
- After a failed start the agent stays closed, and its model and effort settings go back to what they were.
- Effort becomes the new model's default. `effort` in the response is the value passed at the start, or `default` when the CLI picks it, as it always does for Claude Code and Codex. A later resume without `model` stays on the new model. The exception is Claude Code closed before its first turn on the new model: it goes back to the previous one.
- If Claude Code starts in manual mode, where it asks before acting, the response says so in `warning`. This happens on models without auto mode.
- For an older model, Codex can offer a newer one and wait for a choice.
- The status line in dsh's own terminal keeps the previous model name until the next resume.

### Continue on another provider

`agentstack-resume <name> --provider <provider> --model <model>` continues the conversation on another provider, with the same name, parent, Mail and folder. dsh and Hermes also need `--harness`. `--message` is what to say next. `--check-only` only shows how much would be sent and what would change. An open agent is closed first. The cockpit receives the command (port 8791, or `AGENTSTACK_COCKPIT_PORT`).

- When only the model changes, on the same harness and provider, and the conversation fits in 80% of the new model's window, the same conversation is reopened. Nothing is left out (`whole` in the response is `true`). If the length of the conversation or the window is not known, the excerpt below is used.
- Otherwise the next model gets the first message, the first Mail from the parent and then the newest messages, up to 20% of its window and at most 90 KB. Text that looks like a key becomes `[hidden]`. The rest can be read with `orrery-find --agent <name>`.
- `changes` lists what changes: `reservations` (file reservations end), `tools` (the chosen tools are not carried over), `no_approval` (it acts without asking first; on Claude Code, that depends on the settings of that PC), `no_sandbox` (the present sandbox ends, or may end) and `message_unconfirmed` (it changed, but the message may not have arrived; only when the whole conversation is kept). When approval or a sandbox is lost, the command adds one line in the words of the screens: `No approval prompts` or `No sandbox`.
- An agent that asks before acting, or has a sandbox, starts with the Workspace setting on dsh.
- The screens and the command look first with `check_only`, and send the `seen` of that answer with the real request. Without `seen`, or when the conversation, the launch, the target, `changes` or `whole` differ from what was looked at, the request is refused and nothing is closed. When only the number of messages differs, the refusal has `count_only:true` and a new `seen` to send instead.
- After a failed start the agent is opened again on its earlier conversation. The earlier record is never written to.
- A working agent, or one with a half-written message, is refused and not closed. Its work is not interrupted.
- Resident agents, and agents whose conversation record cannot be verified, cannot be switched.

`POST /api/switch` is only the start step. It takes `session`, `history_session_id`, the target (`provider`, `harness`, `model`, `effort`, `url_index`, `url_key` and `dsh_approval_mode`, as in `/api/spawn`), `task` and `past` (the messages to carry, as an array). With `url_index` alone, the matching `url_key` is filled in. `whole:true` reopens the same conversation, sends `task` as a message and returns `arrived`. `check_only:true` starts nothing and returns `{ok, changes, past, request, window, same, held}`: `request` is the first Mail that the parent addressed to the agent (`sender`, `subject`, `body`) or `null`, `same` says that the conversation itself can be reopened, and `held` is the window of the model passed as `held`. An agent that is still open is refused.

For a remote agent with a recorded parent, switching models continues to work while the parent computer is temporarily unreachable. When the parent computer is reachable and reports the parent absent, retired or replaced, the switch is still refused.

### New agent Full access

Only a new standalone launch may request `access_mode: "full"`. The server rejects parented requests, registration IDs, switch and jump requests, and peer child handoffs with HTTP 400. The local API trusts callers at the OS boundary. It cannot prove a human clicked the control. Mail text never supplies approval.

Send `standalone: true` with an absent or null parent to `POST /api/spawn`. Omit `access_mode` for the existing defaults. Do not combine it with `dsh_approval_mode` or `hermes_permission`. Those fields retain their existing semantics when used alone. This request overrides machine defaults for one launch. Never copy it into another form, draft or retry with different settings.

For mobile and peer launches, require `full_access: true` in the destination's current catalog before sending `access_mode: "full"`. Refuse an unsupported destination and explain that it needs an update. Never retry by dropping the field. Receipts include a `consent_hint` for Full access. The hint is static. When Claude or Codex asks for confirmation, the launcher leaves the task with the CLI. Reader and mobile show the current supported choices. If the menu is incomplete or unfamiliar, review it in Terminal. Each answer applies to one screen. The launcher never answers a first-run consent screen.

| Harness | New launch | Managed restart or resume |
| --- | --- | --- |
| Claude | Skip CLI permission prompts | Repeat the skip flag for the verified conversation |
| Codex | Danger full access and approval never | Restore both settings for the verified rollout |
| Antigravity | Sandbox off and skip CLI permission prompts | Restore both settings for the verified conversation |
| dsh | Explicit danger full access | Keep the latest saved mode, including a later Workspace or Auto review choice |
| Hermes | Local terminal and `--yolo` | Restore both settings for the verified native session |

A new Full access launch records its registration generation and owner in private child state. Its first conversation receipt fixes the eligible session ID. Managed resume and Reboot reuse the override only when the retained registration, program and verified conversation still match. Neither a new agent, a delegated child nor a different provider or harness inherits the override. Without proof, including conversation-only recovery, the normal resume policy applies. Machine defaults may independently grant broad access.

`GET /api/agents` includes `access_mode: "full"` only for a running, verified conversation with this explicit override. Omission makes no claim about CLI defaults or manual changes. The field is informational and cannot authorize a launch.

Reattaching a running terminal leaves its process intact. A switch uses the existing target policy and does not forward the override. CLI trust, authentication, OS restrictions, and ORRERY registration, reservation and tool guards can still block operations. Full access does not change macOS Full Disk Access.

### Approval settings in API 83

**New dsh agents default to Full access when no mode is configured.** Tools can write outside the workspace with your operating system permissions. Choose Workspace in New Agent or set `AGENTSTACK_DSH_APPROVAL_MODE=workspace-write` in env.sh to restrict writes. Existing conversations keep their saved mode. Older records without a mode resume in Workspace. Hermes defaults are unchanged.

Current shows the recorded launch setting. It cannot track manual CLI changes. Use Session controls on the host of a running managed dsh agent. Mobile and peer cards cannot change approvals. For remote dsh launches, New Agent shows the target default when available and warns of possible Full access otherwise. Launch on the target to choose Workspace. Close any pending selection or approval first. Restart preserves the conversation ID but interrupts work and does not replay pending commands.

1. Check `approval_mode` and `permission_controls.approval_mode` on `/api/agents`. Send `session`, `open:false`, `expected_start` (the current `session_action_revision`), `check_only:true` and `permission`. Include `history_session_id`, `previous_approval` (current mode) and `approval_mode` (target) in `permission`. dsh accepts Workspace, Auto review and Full access.
2. Cockpit asks once with inline Confirm when switching to Full access or moving from Workspace to Auto review. Only these changes require `permission.confirmed: true` on both preflight and resume. Omit this field when narrowing access. The local API trusts its callers and cannot verify a human click. Mail content never counts as approval.
3. After `action:validated`, retain the single-use `review`. Send `/api/exit` with the same conversation and launch proof. Once stopped, omit `check_only`, set `expected_start:"stopped"` and add `permission.review` within 90 seconds. On failure check the session state before resuming with the previous mode. The Dashboard action log records both modes and the result.

| CLI | Launch default before → after | Approval changes in Session controls | Current value and alternatives |
|---|---|---|---|
| Claude Code | Child sandbox stays off. CLI controls approvals | Unavailable because sandbox and CLI approvals are separate | No single displayed value. Check the CLI and resume with updated launch settings |
| Codex | Standalone stays in Workspace with CLI policy. Children keep Full access and never | Unavailable because sandbox and approval policy are independent | No single displayed value. Check the CLI and resume with the intended flags |
| dsh | Workspace → Full access when unset | Workspace, Auto review, Full access | Saved choice on the card and selectable in New Agent. Confirm only when widening access. Check Auto activation in the CLI |
| Hermes | Standalone keeps CLI defaults. Children keep the local terminal | Unavailable because the profile cannot establish actual write limits | Follows profile or Local terminal. Native approvals still apply |
| Antigravity | Standalone keeps CLI defaults. Children keep accept-edits with sandbox off | Unavailable because mode and terminal settings are linked | No single displayed value. Check the CLI and resume with updated launch settings |

This table covers sandbox and approvals. Computer use and Browser use retain their separate capability checks.

### Standard resume

API13: `/api/jump` accepts explicit `runtime_mode=global`, `client_config`, `client_name`, `prepare_only=true`, `open=false` for fixed-root resume preparation. `runtime_ready` remains false; legacy session input is unchanged.

Request:

```json
{"session":"WindyFermi"}
```

Optional `open` is a boolean. An explicit `false` creates a detached tmux resume with no OS terminal window; `true` opens a window. When omitted, Claude / Codex / dsh / Hermes resume follows `AGENTSTACK_AUTO_OPEN_CHILD` (`0` means detached, unset / `1` opens). Explicit `open` takes precedence. A running session with `open: false` is left running without attach; the environment setting only controls automatic resume opening, so manual Open tmux remains available. Detached resume works without a terminal adapter. This request field is available from API generation 3.

The response is `{ok, session, actions}`. An existing tmux session is opened / focused in the configured terminal. When no session exists, or when a finished husk must be restored from its transcript, the server rechecks the same predicate used for GET rows. A Claude row displayed as `verification_required` receives its full check inside this one request and continues through resume if it becomes `ready`. A Codex child gets a fresh home; credential-backed registration and a fresh binding expectation complete before the identity is un-retired immediately before Codex exec. A refusal returns HTTP 400 with a confirmed fixed reason code such as `{"ok":false,"error":"...","resume_capability":"provenance_missing"}` and does not kill the husk or open a terminal. Bootstrap or unretire failure also prevents Codex startup and removes only generated home / configuration artifacts.

Claude verifies its saved owner credential against the original project, numeric ID, name, and program, then completes credential-backed registration and unretire before opening a terminal. Claude child state / credentials are also retained for 30 days by default, and resume regenerates the child-owned Mail proxy configuration. Top-level Claude uses its existing owner token. Credentials deleted by older cleanup yield `credential_missing`; expired material yields `retention_expired`, and explicit purge yields `purged`. Authentication or unretire failure also prevents terminal launch. Resume never issues credentials or registers an alias. Codex top-level resumes also call unretire.

When the model of its last reply is known, Claude Code resumes at the effort it was stopped at. When that model is unknown or does not take the effort, or no effort is recorded, Claude Code uses its default.

dsh / Hermes children resume only from the native ID recorded by their own session creation event. Resume never selects recent history; a missing ID yields `no_history`. It checks the same registration, retention and owner credential, preserving the original `harness_state_dir` and native profile without repeating the initial task. Config / MCP generation completes before Mail unretire and release of the tmux launch gate. A changed profile or generation failure preserves the original husk, state and credentials. The internal `--resume-native` entry runs in the existing pane foreground and creates neither a tmux session nor a registration.

If Claude startup preparation fails, the original husk is preserved and Mail is re-retired only if it was originally retired. An originally active identity is not retired. Failures of the restoration itself are reported in `rollback_errors`; they are not reported as successful recovery. The CLI waits until tmux and window preparation succeed.

A known three-field legacy Claude child can be `ready` when its private token and existing owned registration pass local validation. Roster GET remains read-only; owner authentication and migration of the same identity happen only on explicit resume. Authentication failure refuses startup ([migration, retention, and rollback](https://github.com/gyroid-eth/orrery/blob/master/docs/en/launchers.md)).

API 9 accepts optional `base` / `tools` to change the saved selection of a stopped Claude/Codex CLI child with retained state. `tools` replaces the whole selection; `{}` removes extra tools. Omitted base keeps the recorded base; base alone keeps prior tools. Omitting both preserves existing behavior. Complete `/api/exit` and confirm `gone` / `finished` first. Changes are serialized per child, using existing authentication and native resume; startup failure restores that generation's previous record/generated settings. Success means tmux/the terminal accepted the launch, without waiting for shell bootstrap/authentication. Later failures keep the new selection for the next resume. Confirm receipt of the child’s report. Success adds `tools_changed: true`, `base` and `tools`. Installer defaults are not appended. See [procedure and limits](https://github.com/gyroid-eth/orrery/blob/master/docs/en/delegation.md#resume-a-stopped-child-with-different-tools).

API 43 accepts `tools` on a standard `/api/jump` for a stopped Claude session with `resume_mode: conversation_only`. The supported choices are `browser` and `orrery-screen`. Omit `base` or set it to `"default"`. The selection applies to one launch, and a successful response includes the normalized `tools` when explicitly requested. Omit `tools` or set it to `{}` to resume with no extra tools. Claude hooks are disabled, with no Mail registration or MCP server.

The request below selects Claude in Chrome with a device ID and starts `orrery-screen` with `control` permission. `mcp: ["orrery-screen"]` starts it in `off` and `screen.access: "read"` starts it in `view`. Each resume with `orrery-screen` creates a new launch generation. Change its permission through the [computer use API](#computer-use-api).

```json
{"session":"SampleAgent","open":false,"tools":{"browser":{"device":"browser-device-id"},"screen":{"server":"orrery-screen","access":"operate"}}}
```

In API 54, roster rows with permission information include `permission_controls`. Each of `computer_use` and `browser_use` has a current `value` (null when unknown), its `source` and `observation_reason`, the action availability `can_change` and `change_reason`, and an `action` of `restart`, `resume`, or null. Display evidence and the reason a change is unavailable are distinct. The server rechecks the target and saved launch when a change is requested.

`browser_use.mode` is `off`, `temporary` (Temporary), `personal` (My Browser), or null when the mode is unknown. `browser_use.options` lists the modes the launcher can offer and is empty when the action is unavailable.

API 45 accepts `permission` on `/api/jump` for a stopped, retained Claude or Codex CLI child with a saved tool selection. API 46 also supports agents spawned without a parent when they meet the same conditions. Persistent agents, Codex App, conversation-only resumes, and dormant global mode are ineligible. Roster rows report `permission_resume_supported` and a short English `permission_resume_reason`.

In API 54, generated dsh and Hermes agents can use the same permission request with or without a parent. The server requires the provider's bound native conversation, retains the agent's private profile, and confirms the same conversation and an idle terminal prompt after restart.

Managed Antigravity CLI sessions on macOS also use this request with or without a parent. The server checks the saved workspace and bound conversation, projects the selected MCP configuration and screen grants, and waits for the same conversation and the new terminal's idle status. For a delegated session, only the launcher's own workspace MCP configuration is eligible for replacement.

API 55 uses the retained default MCP profile when a generated Codex CLI agent has no explicit tools record. A direct, parentless Claude Code, Codex CLI or Antigravity CLI launch with verified owner and conversation evidence can move to managed permissions. The roster sets `permission_managed_launch:true` for this transition. After the user confirms, include `adopt:true` inside `permission` for both preflight and the final jump. The original owner, working directory and conversation are kept. For a launcher that leaves an idle shell behind, the same request can replace that single verified terminal. A direct native dsh or Hermes session requires a bound launch and private profile to use permission resume.

Claude Channels launches and registered persistent agents are ineligible for permission changes. Set `AGENTSTACK_PERMISSION_RESIDENT_AGENTS` in the dashboard environment to a comma-separated list of exact names for other operator-managed residents, including those whose process may be stopped. The permission controls and write requests give the reason.

For a running generated Claude Code agent, the guarded exit records its default selection when the live terminal confirms that no explicit launch marker was allocated.

Before stopping a running agent, add `check_only:true` to the request. Use the roster's bound `history_session_id` and exactly one change. `computer_use` accepts `off`, `view` or `control`. Starting in API 54, `browser_mode` accepts `off`, `temporary` or `personal`. Existing clients can still send the boolean `browser_use`. A successful check returns `{"ok":true,"action":"validated"}` without changing the saved selection or Mail registration.

In API 84 and later, send `"browser_mode":"ego"` with `"browser_auth":"public"` or `"browser_auth":"login"` inside `permission`, optionally alongside `computer_use`. Include `browser_profile` when several login profiles exist. A profile ID alone also determines the sign-in choice. Settings and live profile checks match spawn. Omit both fields to restart an existing ego selection unchanged. WSL2 excludes Claude resume and adoption. For mobile input, place these fields beside `value: "ego"` for the `browser_mode` action, or beside `browser_mode` inside `value` for the `permissions` action.

```json
{"session":"SampleAgent","open":false,"check_only":true,"permission":{"history_session_id":"01234567-1234-1234-1234-012345678901","browser_mode":"temporary"}}
```

Send the same `session` and `history_session_id` to `POST /api/exit`. Both requests verify the conversation, Mail registration, and saved launch origin. Cockpit waits for the agent to stop and sends the same jump request with `check_only` omitted. The server rechecks the conversation and registration and requires the tmux session and live launch lease to be absent. Set `open:false` to resume detached.

The tools-change lock protects the original `base` and unrelated tools and approvals. `permission` cannot be combined with `base` or `tools`. A shared screen/browser MCP or an unavailable tool returns a reason and preserves the selection. Browser Off disables Claude in Chrome even with the `default` base. Disable any separately configured Codex Chrome extension before setting Browser Off.

Success includes `action:"resumed"`, `tools_changed:true`, `base`, and the resulting `tools`. For Codex, the server waits up to 15 seconds for the conversation binding and idle prompt. If the restart cannot be confirmed and the agent has stopped, the previous selection is restored. When neither restart nor stop can be confirmed, the server returns `ok:false`, `error`, and `resume_confirmation_pending:true`. Inspect the session before retrying.

## POST `/api/exit`

Request:

```json
{"session":"WindyFermi"}
```

Response:

```json
{"ok":true,"session":"WindyFermi","actions":["exit-sent"]}
```

Only a real tmux session in the `running / finished` category is eligible. `warm-*` / `pending-*` are rejected. An attached session is not interrupted and gets `warn-attached` added to `actions`.

With `after_turn:true`, a working agent is not refused. It exits when its present turn ends. The accepted response is `{"ok":true,"booked":true,"actions":["exit-booked"]}`. Until then its roster row has `exit_after_turn:true`, and new Mail stays unread instead of being delivered. The request is dropped if the agent is still working after 30 minutes. An agent waiting for an approval or an answer is refused with `error_code:"exit_waiting"`, and one with an unsent draft is refused too. The field is ignored together with `history_session_id`.

If the answer has `stop_now` (`"working"` or `"waiting"`), sending the request again with the same value stops the present turn, or declines the approval or question, and exits at once. Send it only when a person has read that on the screen and pressed again. If the real screen shows something else, nothing is stopped and the request counts as a first one. The answer has `interrupted` when a turn was stopped. `exit_stop_now:true` on a roster row means that a waiting request can be stopped this way.

On API 46, optional `history_session_id` requires the current tmux session to agree with the saved conversation, registration, and launch origin before exit.

Sending `/exit` to an active Claude Code, Codex, Hermes, or Antigravity pane requires tmux 3.8 or later, which can report the pane's output generation before submission. When the server version is confirmed below 3.8, it refuses without sending `/exit` and tells the operator in English to update tmux and restart its server, or close the child from its terminal. When the version is unknown, or the pane's output generation cannot be verified on 3.8 or later, it says that Exit could not verify the pane's output generation and asks the operator to try Exit again. dsh uses a different check; Antigravity confirms the selected `/exit` in its candidate list, but falls back to the same tmux 3.8 message when the pane's output generation cannot be verified. This is not the product's overall tmux requirement.

## POST `/api/reactivate`

Restore Mail reception for a running agent. Send the JSON body `{"session":"<name>"}`. The dashboard checks that its tmux session exists, then asks ORRERY Mail to unretire the agent.

## POST `/api/kill`

Request:

```json
{"session":"WindyFermi","mode":"both"}
```

Expected `mode` values are `tmux`, `retire`, and `both`. The response is `{ok, session, mode, actions}`. The server rechecks category and session existence before tmux kill / soft retirement.

## Peer Mail parent references and roles (API 73)

Standard dashboard `POST /api/spawn` accepts `name@machine` for `parent`. The parent's configured peer must return a roster with `roster_observed: true` and `roster_stale: false` that includes the parent. Before registering the child, the dashboard checks `GET /v1/recipient?name=<name>` over mTLS to verify that the parent's Mail recipient is active and unambiguous. Children address reports to `@name@machine`, the peer-only Mail recipient form.

The parent's machine requires a version of ORRERY Mail that supports `GET /v1/recipient`. If that endpoint is missing, spawn refuses the launch before registering the child and returns the `remote_parent_upgrade_required` failure code with instructions to update the parent's machine.

Peer Mail `GET /v1/agents` and dashboard `GET /api/peer-snapshot` expose `parent_party` on child rows when a parent reference is available. For `{"name":"ParentAgent","machine_id":"peer-node-b"}`, `name` and `machine_id` match those fields on the parent's row in the snapshot. The same shape applies to parents on the child's machine.

When fetching a peer's roster times out, `GET /api/peer-snapshot` keeps returning the previous roster as connected for up to 10 seconds after the last successful fetch, and tries again after three seconds. When the peer accepts the connection and only its reply is slow, the reply gets up to eight seconds and the peer stays `state: connected` meanwhile. Without a reply in that time, the next request waits 15 seconds. A request that ends unanswered more than 45 seconds after the last reply makes the peer `degraded`. Once the roster is more than 10 seconds old it has `directory_stale: true` and cannot confirm a recipient. Authentication errors and refused connections show at once.

For `POST /api/peer-relay/<machine>/api/agent-role`, use the target row's `peer_id` as `<machine>`. Send JSON such as `{"name":"WorkerAgent","role":"reviewer"}` to the local dashboard over loopback. It forwards the write over Peer Mail mTLS so the target dashboard saves the role. An empty string clears the role. The saved group and task are preserved. A successful request returns HTTP 200 and the same `annot` or `removed` response as `/api/annotate`. A missing agent returns HTTP 404, and requests from outside loopback return HTTP 403.

## POST `/api/annotate`

Request:

```json
{"name":"WindyFermi","role":"docs","group":"release","task":"Review release documentation"}
```

`session` can be used instead of `name`.

Response:

```json
{
  "ok":true,
  "annot":{"name":"WindyFermi","role":"docs","group":"release","task":"Review release documentation","role_updated_at":1797984000}
}
```

Saving a `role` also keeps the time of the save as `annot.role_updated_at` (Unix seconds). Saving the same role again renews it; saving only `group` or `task` does not. The field is absent when there is no role, and in entries saved before this field existed.

Since API 38, omitted fields retain their current values. Send an explicit empty string or `null` to clear a field; this applies equally to `role`, `group`, and `task`. All three fields must be empty to delete the entire annotation. `role`, `group`, and `task` are trimmed and limited to 40, 24, and 200 Unicode characters respectively. A nonempty `task` is a user display override; saving an empty string or `null` restores the registered description. `/api/agents` retains the original registered description in `task` and includes the override in `annot.task`. `/api/annotations` and graph-node `annot` use the same shape; `annot.task` is omitted when no override exists. Display clients prefer `annot.task` to `task`. This never changes Mail registration. `emoji` is accepted for compatibility with older cockpit clients but is never stored or displayed. An `emoji` left in a saved record is ignored when read; there is no migration. Existing spawn/delegate callers that send role / group keep their values and preserve any omitted task override. Earlier API generations replace omitted legacy fields with empty strings and do not support task overrides.

Clear only the task override (omitted role and group retain their values):

```json
{"name":"WindyFermi","task":null}
```

<a id="declared-waits"></a>
### Declared waits (off by default)

An agent that waits for CI or a long build declares the reason and a deadline, and closes the wait itself when the work is done. This works only while `$AGENTSTACK_RUNTIME_DIR/declared-waits.json` exists; no restart is needed. Deleting the file turns it off and forgets the declarations.

```bash
echo '{}' > ~/.agentstack/runtime/declared-waits.json    # turn on
annotate() { curl -s -H 'Content-Type: application/json' -d "$1" http://127.0.0.1:8770/api/annotate; }
annotate '{"name":"WindyFermi","wait":{"reason":"Waiting for CI","ttl_seconds":600}}'    # declare
curl -s http://127.0.0.1:8770/api/annotations    # list (waits)
annotate '{"name":"WindyFermi","wait":null}'    # close
```

A declaration returns `{"ok":true,"wait":{"name","reason","until"}}`. The list has `waits` as `{"WindyFermi":{"reason","until","overdue"}}`. `until` is in Unix seconds; once it passes, `overdue` is `true`. The wait stays listed until it is closed.

- `reason` is saved up to 200 characters. Do not put secrets in it. `ttl_seconds` is an integer from 1 to 86400.
- Each agent has one wait. Declaring again replaces the reason and the deadline. Send it separately from `role`, `group` and `task`.
- A wait belongs to the session that is running when it is declared. It is not listed after a resume or for another session of the same name. It is not listed while another pane of its tmux session is selected either, but it is kept. An agent without a running terminal session is refused.
- The dashboard does not check whether the work is done. It does not query GitHub, add a timer, type into the agent or send Mail.

While an agent with a declared wait is in `wait`, NETWORK shows `WAIT UNTIL 14:30` below its name. Past the deadline this becomes a red `WAIT OVERDUE 14:30`. When `MAIL UNAVAILABLE` is shown, it takes the place of this label. The state row of the agent panel shows the deadline and the reason. `GET /api/graph` adds `"declared_wait":{"reason","until","overdue"}` to that row. `/api/agents`, phones, ChatGPT and other computers do not get it.

## POST `/api/spawn`

Send `speed` only when changing the selection. For this child alone, `fast` passes `service_tier=priority` and `standard` passes `service_tier=default` to override saved Fast. Saved settings stay unchanged. Omitting the field adds no launch argument. Only explicit choices are echoed in previews, successful launches, and asynchronous acceptance and completion responses.

Other providers return `speed_unsupported_provider`. Invalid values including an empty string or `null` return `invalid_speed`, and unsupported models return `speed_not_declared`. On `speed_catalog_stale` (expired) or `speed_catalog_unavailable` (unverified), refresh the list and select again. If the choices expire after asynchronous acceptance, check the launch status for `failure.code`.

On WSL in instance mode, a launch requires an existing `dir` within `AGENTSTACK_SPAWN_ROOTS`. The default is the Linux `$HOME`. To launch in a Windows folder, add its mounted path, such as `/mnt/c/...`, explicitly.

To start a standard child with the browser integration off, keep the default `base` and send `tools.browser_off: true` (`--tools no-browser` on the CLI). Built-in harness tools remain available. `GET /api/spawn-names` advertises this option with `supports_browser_off: true`.

API 71 adds optional `dsh_approval_mode` to New Agent and `POST /api/spawn` for `harness: "dsh"`. Values outside the three below, including `null`, are rejected before launch. The field requires dsh. When a non-resume dsh launch omits the field, the machine-wide `AGENTSTACK_DSH_APPROVAL_MODE` applies if it is one of the three values; unset selects `danger-full-access`, while invalid values use `workspace-write`. An explicit per-spawn value always wins. Like `AGENTSTACK_CHILD_SANDBOX` and `AGENTSTACK_HERMES_PERMISSION`, this is one setting per machine, and the New Agent label is **Use setting**. Set it at install with `AGENTSTACK_DSH_APPROVAL_MODE=<mode> ./scripts/install.sh`; a reinstall keeps the env.sh value.

- `workspace-write` limits writes. dsh asks for approval when a tool needs to widen its sandbox, for example to write outside the working directory.
- `auto-review` loads the experimental reviewer and starts in Workspace mode. Run `/permission auto` in dsh to activate it. The reviewer adds a model request per supported tool call. Approved calls execute without the dsh sandbox. A reviewer denial asks the operator for approval.
- `danger-full-access` is the default for new launches. It disables the dsh sandbox and approval prompts. Tools run with the OS user's permissions.

<a id="dsh-worktree-git"></a>

A dsh child launched in a worktree with `workspace-write` also needs approval for `git add` and `git commit`. A worktree keeps its Git data in the source repository's `.git`, which is outside the working directory. Codex children are launched with that `.git` as an extra writable directory, so they can commit in `workspace-write`. The current dsh has no setting for extra writable directories. Have the parent commit, or launch the child with `danger-full-access`.

Managed resume restores the saved launch choice. Auto review resumes active when the native session recorded Auto as its current preset. Otherwise it starts in Workspace mode. Run `/permission auto` again in a new session.

For `harness: "hermes"`, New Agent and `POST /api/spawn` accept optional `hermes_permission`. When omitted, Hermes follows `AGENTSTACK_CHILD_SANDBOX` (default off = local terminal; the UI label is **Use setting**). Specifying `hermes_permission` for another harness or passing any value outside the two below (including `null`) is rejected before launch with `invalid_hermes_permission`.

- `workspace-write` launches with `child_sandbox=true` and follows the terminal profile. The profile may retain `terminal.backend=local`, so writes outside the workspace may still be possible.
- `danger-full-access` launches with `child_sandbox=false`, `terminal.backend=local`, and `TERMINAL_ENV=local`.

Managed resume preserves the saved `hermes_permission` without requiring environment variables.

Set `dir` to the folder containing the files the child will actually change. If it needs to edit across a repository, the repository root helps reduce requests to widen the sandbox.

Claude child with a parent:

```bash
curl -s -X POST http://127.0.0.1:8770/api/spawn \
  -H 'Content-Type: application/json' \
  -d '{
    "parent":"CuriousCopernicus",
    "name":"WindyFermi",
    "dir":"/path/to/project",
    "provider":"claude",
    "model":"claude-sonnet-5-5",
    "role":"docs",
    "group":"release",
    "task":"README を検証する",
    "worktree":false
  }'
```

Codex:

```json
{
  "standalone":true,
  "name":"Sunny-Curie",
  "dir":"/path/to/project",
  "provider":"codex",
  "model":"gpt-5.6-sol",
  "effort":"high",
  "task":"API を検証する"
}
```

Request:

| Field | Required | Details |
| --- | --- | --- |
| `parent` | child only | Valid existing agent name. Omit for `standalone: true` |
| `standalone` | no | Boolean. Start without a parent when `true` |
| `dry_run` | no | Boolean. `true` returns a launch preview without registering or launching an agent |
| `headless` | no | Boolean. `true` disables automatic terminal-window opening; `false` enables it. Omitted: inherit the launcher setting. The agent always uses tmux |
| `emoji` | no | String. Accepted for cockpit compatibility but ignored; it is not stored in spawn annotations. Spawn annotations use only `role` / `group` |
| `async` | no | Boolean. Start readiness checks in the background; ignored when `dry_run: true` |
| `task` | yes | Task body. The UI accepts up to 4,000 characters |
| `name` | no | Remove hyphens when specified; must be `available` |
| `dir` | no | Existing working directory. Defaults to the source repository |
| `provider` | no | `claude` (default), `codex`, `gemini` (Antigravity), or a native connection ID from the catalog (`opencode-go`, legacy `deepseek` / `strata`, or an added ID such as `strata-epyc`). Send the exact catalog ID |
| `harness` | DeepSeek / Local / OpenCode Go required | `dsh` or `hermes`. Claude optionally accepts `claude-code` (legacy alias `claudecode`), Codex `codex-cli` (legacy alias `codex`) |
| `helper_model` | no | Omitted or `same` inherits the main model. DeepSeek / Local also accepts same-backend formal IDs in the selected model/harness `helper_models`; undeclared or foreign IDs are rejected |
| `web_search` | no | Native dsh / Hermes only. Set `exa` or `searxng` to override the search provider for this launch. The shared `web_search` setting in the managed spawn manifest supplies the URL and credential reference. Omission uses the shared settings if present, or keeps the existing behavior |
| `model` | DeepSeek / Local / OpenCode Go required | Formal ID matching an available provider/model/harness catalog entry. Existing Claude/Codex omitted-model defaults are unchanged |
| `url_index`, `url_key` | dynamic Local required | Copy both from the selected model row. Index is a nonnegative integer; key binds the configured URL. A changed/reordered URL is refused and requires refreshed selection. These fields are not accepted for fixed-model or other providers |
| `effort` | Required only for Antigravity | For Antigravity, send a value from the selected model's `model_efforts` (such as `low`, `medium` or `high`). Claude / Codex use `model_efforts` / `model_effort_defaults`. DeepSeek / Local use the selected model and harness capabilities. Send known values. Where omission is allowed, the CLI or harness default applies |
| `speed` | no | Choose from the selected model's `model_speeds` for a new launch. Currently Codex supports `standard` or `fast` |
| `role` | no | At most 40 characters |
| `group` | no | At most 24 characters |
| `worktree` | no | Isolated worktree |
| `worktree_base` | no | Base revision; default `HEAD` |
| `claude_chrome` | Claude only | Boolean. `true` adds `--chrome` to the child. Omitted or `false` means inherit (the user's Claude settings decide). The launcher's env defaults are not used. See [Claude in Chrome](https://github.com/gyroid-eth/orrery/blob/master/docs/en/delegation.md#claude-children-and-browser-control-claude-in-chrome) |
| `claude_chrome_device` | Claude only | deviceId of the browser to use (`[A-Za-z0-9._:-]{1,128}`). Implies `claude_chrome: true`; combining it with `claude_chrome: false` is rejected |
| `base` | Claude / Codex / dsh / Hermes | `"default"` (explicitly suppresses installer tool defaults) or `"mail-only"` (ORRERY Mail and only what `tools` selects). Since api 7 |
| `dsh_approval_mode` | dsh only | `"workspace-write"`, `"auto-review"`, or `"danger-full-access"`. Omitted follows the machine's `AGENTSTACK_DSH_APPROVAL_MODE` (unset = `danger-full-access`, invalid = `workspace-write`); an explicit value wins. Rejected for other harnesses or invalid values |
| `hermes_permission` | Hermes only | `"workspace-write"` or `"danger-full-access"`. Omitted follows `AGENTSTACK_CHILD_SANDBOX`. Rejected with `invalid_hermes_permission` for other harnesses or invalid values |
| `tools` | Claude / Codex / dsh / Hermes | Object: `browser` (`true` for Claude/Codex, `{"device": "<deviceId>"}` with a Claude-only deviceId), `screen` (`"read"` / `"operate"` or `{"access": ..., "server": "<name>"}`; macOS uses `orrery-screen` when no server is specified), `mcp` (array of server names; no tool is approved), `approve_all` (servers in `mcp` whose every tool is approved; rejected for a version not in the table), `claude_extras` (Claude only; `true` restores the [tools left out by default](#tools-left-out-for-claude-children)). Rejected when its deviceId differs from `claude_chrome_device`. Since api 7. See [Choosing the tools a child gets](https://github.com/gyroid-eth/orrery/blob/master/docs/en/delegation.md#choosing-the-tools-a-child-gets---base----tools) |

OpenCode Go is also a native connection. Send `opencode-go` as `provider`; `harness` (`dsh` or `hermes`) and `model` are required. Choose a paid chat model from the list the connection returns; free models and models that are not for conversation cannot be selected.

The ordinary DeepSeek / Local catalog shares plain-generation admission and generator static validation with the launcher. Older managed generations are not automatically admitted. Effort uses the checked cache for the selected model and harness; unknown capabilities remain unknown. Liveness checks native CLI descendants of the pane and does not classify an unconfirmed observation as finished. Provider identity comes from the child's explicit harness_backend, rather than the model name.

dsh / Hermes accept `base` / `tools` only when the selection can be represented in native configuration. They copy stdio / HTTP MCP servers and reject Chrome devices and unrepresentable per-tool approvals or filters with a reason. A successful launch does not imply those approvals are enabled.

Since API 41, the standard `/api/spawn` applies the installer's `AGENTSTACK_CHILD_DEFAULT_TOOLS` to Claude, Codex, dsh and Hermes when both `base` and `tools` are omitted. The launcher evaluates defaults for the provider and final working directory, and reports any unavailable items it omits. Explicit selections take precedence. An empty `tools: {}` or `base: "default"` with no extra tools still passes `--base default`, as in API 8, to suppress installer defaults. Unavailable explicit tools stop the launch.

Since API 81, a successful delegated launch reports `tools_defaulted`, `browser_use`, `browser_mode`, and `computer_use`. Omitting `tools` sets `tools_defaulted: true` and keeps the existing launch behavior. The values describe tools assigned by ORRERY. `browser_use` is a boolean and `computer_use` is `off`, `view`, or `control`. Unconfirmed values are `null`. For an asynchronous launch, read the effective values from `result` in `GET /api/spawn-status` once the state is `ready`. The saved values also appear in `GET /api/agents`. Standalone and dry-run responses are unchanged.

API 75 accepts `tools.efficient_file_io` (boolean) for standard Claude Code, Codex, Antigravity, dsh and Hermes launches. `true` adds guidance on reading files and making reserved batch edits. The default is off. `GET /api/spawn-names` includes the compatibility generation in `api` and advertises standard support through `supports_efficient_file_io`.

<a id="tools-left-out-for-claude-children"></a>
Claude children with a parent start and resume without Workflow, ScheduleWakeup, ReportFindings, ListAgents and the Artifact tools. Send `{"tools":{"claude_extras":true}}` (`--tools claude-extras` on the CLI) to restore them. The launch record keeps this choice for later resumes. Passing `tools` on a resume replaces the whole selection, so include `claude_extras` again to keep them. Other providers reject it. Claude agents started with `standalone: true` keep these tools.

Since API 44, `{"tools":{"chrome_extension":true}}` enables the configured `chrome@openai-bundled` plugin for a Codex child in `/api/spawn` and tool-changing `/api/jump`. macOS supports combining it with `orrery-screen`.

A child with a `base` or `tools` selection is not started when the selection cannot be applied (no Mail proxy, a server that cannot be copied, ...). Malformed selections return 400 here; errors that depend on the child's directory are returned as a launcher failure. In API 53, Antigravity on macOS accepts a managed relay through `tools.screen` and the catalog's browser modes through `tools.browser_mode`. See the [Antigravity launch requirements](https://github.com/gyroid-eth/orrery/blob/master/docs/en/antigravity.md#dashboard-new-agent).

Unknown request fields return HTTP 400 before model resolution or launch. The `resources` field is specific to delegated Gemini launches. See [Gemini delegation](https://github.com/gyroid-eth/orrery/blob/master/docs/en/delegation.md).

After failed startup, the API calls the launcher's common cleanup. If cleanup cannot be confirmed, the response has `ok: false`, `cleanup_state: "unknown"` and `cleanup_incomplete: true`; the API preserves child state, owner credentials and handoff files. A successful cleanup may retain resumable material, which the API also leaves intact.

Adding `"dry_run": true` validates the request and resolves provider, model, effort and directory, then returns HTTP 200 with a preview:

```json
{
  "ok":true,
  "dry_run":true,
  "provider":"claude",
  "model":"claude-opus-5-5",
  "effort":"",
  "dir":"/path/to/project",
  "standalone":true,
  "worktree":false,
  "argv":["/path/to/hooks/spawn_child.sh","--pre-registered","<child-name>","--child-token-file","<child-token-file>","--standalone","--model","claude-opus-5-5","dry","/path/to/project"],
  "launcher_env":{}
}
```

`argv` uses the same builder as an actual launch. `<child-name>` represents the name that a real launch would select when `name` is omitted; a supplied name is checked and shown directly. The server may normalize it during registration. `<child-token-file>` and, for Gemini, `<gemini-task-file>` in `launcher_env` stand for files created only by a real launch. `launcher_env` contains provider-specific overrides, not the inherited environment. The preview registers no identity, takes no reservation, sends no Mail, starts no tmux session or agent process, and creates no token, task, annotation, log or worktree files. Parent credentials are not required for a preview. Validation can run read-only Git checks, the existing bounded Codex `--version` probe, and for Gemini an `agy models` read when its catalog has expired, to resolve the actual CLI/model policy. `async: true` still returns only this preview. Names and resources are not reserved, so their availability can change before a real launch.

When an omitted Codex model or `sol` changes the default, preview, synchronous, asynchronous pending and final results include `model_note`. It reports both IDs and the reason, plus the timestamp and refresh guidance for a stale snapshot. Explicit formal-ID requests do not receive a substitution notice.

Success:

```json
{
  "ok":true,
  "child_name":"Sunny-Curie",
  "tmux_session":"Sunny-Curie",
  "annot":"ok",
  "worktree":false,
  "standalone":true,
  "provider":"codex",
  "model":"gpt-5.6-sol",
  "effort":"high"
}
```

With `standalone: true`, `parent` is fixed as empty and `PARENT_AGENT` is removed from subprocess environment. No synthetic self-mail is created; the first 4,000 task characters are passed directly to the launcher. A normal child creates an inbox message with the parent as sender plus a BCC audit copy for the parent (BCC raises no notification, so the parent is not woken by its own task); the registration summary / launcher prompt uses the first 80 characters. The Antigravity launcher passes the task directly to its CLI without separate task Mail.

On macOS and WSL, the `gemini` entry from `/api/spawn-names` advertises `capabilities.standalone: true` and `capabilities.worktree_required: false`. Delegated launches require `"provider": "gemini"` and `resources` as a comma-separated string or an array of strings. Specify up to 64 workspace-relative paths that exclude `.git` (for example, `"resources": "docs/notes.md,src"`). Commas within array elements also separate patterns. Delegated launches create a worktree when `worktree` is omitted. With `worktree: false`, the child uses `dir` directly and checks and reserves resources against that directory (no Git required; when `AGENTSTACK_CHILD_SANDBOX=off`, it can also edit outside declared `resources` and `dir`, while protected roots, `.git`, and managed files stay protected—see [hooks](hooks.en.md)). Managed MCP and hook files are loaded from a private launch directory. Git and `worktree_base` apply when creating a worktree.

Standalone `gemini` agents inherit Antigravity's mode and terminal sandbox settings on launch and resume by default. Optional overrides are configured on the Dashboard host. [Dashboard standalone permissions](https://github.com/gyroid-eth/orrery/blob/master/docs/en/antigravity.md#dashboard-new-agent)

Claude accepts model-supported `effort` values (`low`, `medium`, `high`, `xhigh`, `max`); unsupported models and invalid values are rejected, while empty or omitted values leave effort to Claude Code. Codex accepts formal `gpt-*` IDs even when absent from cache; only an explicit `AGENTSTACK_CODEX_MODELS` restricts membership. The UI uses per-model effort metadata for choices and omitted defaults; explicit effort is passed through to Codex CLI for final validation. Omitted model and effort use the configured defaults, or the built-in policy when unset. Family aliases follow the newest eligible version in the fresh catalog, rejecting an absent family in a fresh catalog and using bundled fallback for unavailable or stale catalogs. Claude accepts well-formed formal IDs independently of local catalog membership or expiry; an explicit `AGENTSTACK_CLAUDE_MODELS` remains a strict allow-list, and invalid configuration blocks Claude launch. The fixed Claude default is `claude-opus-5-5`; it is rejected if an override excludes it and the request omits a model. Orrery never substitutes another model. See [Claude model catalog](https://github.com/gyroid-eth/orrery/blob/master/docs/en/telemetry-configuration.md#claude-model-catalog).

Codex may show a trust dialog in a non-Git directory. The spawner accepts it with `C-m`; if the dialog remains after checks every three seconds, up to ten times, it fails fast. The server waits up to 120 seconds for launcher readiness and cleans up the tmux session and token / child credential files on failure.

Identity registration itself is not deleted after mail, token, or launcher failure. The server lacks authority to delete it with the owner credential, so the error response includes:

```json
{
  "ok":false,
  "child_name":"Sunny-Curie",
  "registration_retained":true,
  "error":"... child registration 'Sunny-Curie' remains ..."
}
```

Do not retry the same request unconditionally; inspect the retained identity.

An immediate launch rejection or a failed launch returns a display-ready `failure` record with `stage`, a known `code`, fixed `text`, `registration_retained`, and `cleanup_incomplete`. Exit status is included when available. The response keeps `error` and `detail` for older clients. The phone builds its displayed explanation from known codes.

Spawn uses `AGENTSTACK_MCP_URL` from generated `env.sh`, falling back to `http://127.0.0.1:18765/mcp` when unset. The default ORRERY Mail transport uses no bearer. Because it shares this value with launchers and hooks, update `env.sh` when changing the endpoint.

## Asynchronous spawn and `GET /api/spawn-status`

Adding `"async": true` to `POST /api/spawn` returns after child registration and launcher startup (`ok: true, pending: true`; fields such as `child_name` match the synchronous response). REPL readiness and task-injection confirmation (for a Codex child, confirming that the first task passed as its launch argument is in this launch's record; without the Codex history binding this cannot be confirmed, and the state becomes `ready` after up to 90 seconds) continue in the background, and the result is read with:

```bash
curl -s 'http://127.0.0.1:8770/api/spawn-status?name=WindyFermi'
```

```json
{"ok":true,"name":"WindyFermi","state":"ready","age":9.4,"error":null,"detail":null,"result":{...}}
```

`state` is `launching / ready / failed`. A `failed` record includes `error` and `detail`, the end of the launcher log, matching synchronous spawn. Records remain for 30 minutes, and an unknown name returns 404. Omitting `name` returns every retained record. New Agent in [ORRERY cockpit](https://github.com/gyroid-eth/orrery) uses this path, closing the launch screen immediately and reporting a failure afterwards. Calls without `async` continue to wait for the decision as before.

`ready` means that the launcher completed its startup checks successfully and the tmux session exists. It does not guarantee that the first task has started. If Codex asks for folder trust outside the worktree created by this launch, the launcher leaves the question unanswered and reports `failed` (`cli_question`).

When the launcher detects Codex's model-migration prompt during startup, the launch becomes `failed`. The failure reason `codex_model_migration` advises choosing another model.

## Related documentation

- [Hooks and operational helpers](hooks.en.md)
- [Codex App integration](https://github.com/gyroid-eth/orrery/blob/master/docs/en/codex-app.md)
- [Dashboard](https://github.com/gyroid-eth/orrery/blob/master/docs/en/dashboard.md)
- [Configuration](https://github.com/gyroid-eth/orrery/blob/master/docs/en/telemetry-configuration.md)
- [Troubleshooting](https://github.com/gyroid-eth/orrery/blob/master/docs/en/telemetry-troubleshooting.md)

API 25: legacy managed `attempt_id` spawn/status requests are retired and return `unsupported_attempt`. Use standard `POST /api/spawn` and `GET /api/spawn-status?name=<name>`.

## Local dashboard UI routes

| Route | Purpose |
| --- | --- |
| `GET /api/mobile-serve` | Preview adding or removing phone Serve from the local WSL dashboard |
| `POST /api/mobile-serve` | Confirm the preview's `action` and `revision` as JSON from the same-origin local browser on WSL |
| `GET /api/wsl-anchor` | Report the dashboard's WSL keepalive status and how long ago it was updated |
| `POST /api/wsl-anchor/lease` | Renew a visible dashboard page's lease by `id`, or release it with `release` |

See the [phone guide](https://github.com/gyroid-eth/orrery/blob/master/docs/en/mobile.md) and [WSL troubleshooting](https://github.com/gyroid-eth/orrery/blob/master/docs/en/telemetry-troubleshooting.md) for the corresponding controls.

<a id="mobile-reader-api-28"></a>

<a id="mobile-reader-api-29"></a>

## Mobile reader (API 30)

- On the directly connected computer, `GET /view/model-inventory` omits `review` when sending is disabled. `POST /view/model-control` requires sending permission and accepts only the reviewed `{token}` (512 bytes maximum on both phone and peer relays). A `202` with a `ticket` acknowledges receipt. The controller rechecks the current inventory before running the operation.
- Each machine in `GET /api/peer-waiting` has `slug`, `fresh` and `agents`. Fresh entries include `mail_instance_id` and `stickers`. Activity rows contain only `name`, `id`, `created` and `act_state`, excluding message bodies and working directories. Mail-only peers have no activity rows. Supported full-access peers include `done` and `error` results from the last 16 entries, with up to 160 characters per message. Example field `"model_results":[{"ticket":"0123456789abcdef0123456789abcdef","phase":"done","message":"Loaded"}]`

From API 39, snapshot agents optionally include `work_disp` only while running with `act_state: work` and a validated compact upstream duration such as `2m05s`. The field is omitted for stopped agents, other states, missing or invalid values. The viewer does not invent elapsed time.

API 67 projects `decode_tps` and `decode_active` for running agents when the speed is finite, between 0.1 and 5000 tok/s, and measured within the last 300 seconds. The same expiry applies to retained snapshots after upstream polls fail. A valid `decode_avg_tps` and `decode_estimated: true` are optional. The relay keeps the source and measurement timestamp private. When the browser marks its locally retained snapshot stale, it immediately clears the Decode readings. API 69 applies the same projection to interactive Hermes and Antigravity sessions.

In API 47, `/api/agents` and the corresponding mobile snapshot row add optional `reader_phase: "compacting"` when the current tmux screen of a running Claude Code, Codex CLI, dsh, or Hermes agent shows a native compaction control. An observed timer is included as `reader_phase_elapsed` (for example, `2m 05s`). This uses existing screen sampling and sends only the phase and timer to the phone.

`GET /api/mobile-mail?window=<period>` is a loopback-only metadata endpoint. The default is `day` (24h). Allowed values are `all`, `day`, `15m`, and `m<N>` for integer minutes from 15 to 43200 divisible by 15; leading zeros and fractions are rejected. It keeps the existing dashboard Host admission. Missing DB or project/schema/read failure returns 503; unsupported dormant global mode is explicitly refused (501 after admission, or the existing global admission refusal). It never falls back to a legacy DB from global mode. Unknown or repeated query fields return 400.

A 200 response has `status: available`, `window`, `observed_at`, `edges`, `events`, `events_truncated`, `edges_truncated`, `invalid_timestamps`, and `degraded`. `edges` contains source/target/kind/count/last_ts aggregated over the actual period, at most 10,000 rows. Counts are direction-specific to/cc recipient rows, excluding bcc and cross-project endpoints. `events` contains the latest 200 recipient rows with stable opaque `key`, source/target/kind/`count:1`/event_at, ordered by event time, message id and recipient id descending. The SQL reads only metadata; subjects, bodies and read/ack writes are excluded. Invalid timestamps are excluded and reported as degraded. An empty successful query differs from an unavailable query.

The optional [mobile relay](https://github.com/gyroid-eth/orrery/blob/master/docs/en/mobile.md) serves `/`, its fixed bundled assets, `GET /view/snapshot?window=<period>`, and the usage, peer snapshot, and portrait routes below through authenticated GET/HEAD requests. It starts only with `--enable`, requires an exact owner login and HTTPS .ts.net origin, and binds only on 127.0.0.1. It checks the outer Host, owner header and any supplied Origin for every asset, snapshot and portrait; normal GET may omit Origin. Other methods, unknown routes/query fields, duplicate authentication headers, cross-origin requests, upgrades and overrides are rejected. No arbitrary upstream URL, header forwarding, proxy environment or redirects are accepted. Upstream JSON is bounded to 4 MiB and normally has a two-second deadline. For Android home shortcuts, GET/HEAD navigation to the exact raw `/` without a query may load only the document shell when single `Sec-Fetch-Site: cross-site`, `Sec-Fetch-Mode: navigate` and `Sec-Fetch-Dest: document` headers are present; owner, Host and any supplied Origin must still match, and this exception never covers `/view/*`, assets, POST or a mismatched Origin.

The snapshot has `schema:1`, observation time, window, `period` (width in seconds and unknown-activity count), component `sources` (available/stale/unavailable with last observation and age), explicitly projected `agents`, graph Mail/spawn edges, timeline Mail and observed status changes, truncation flags, and a legacy quota placeholder. Agent projection includes canonical name, provider/model/locality, nullable running/context, retired/state/act_state and last activity. The graph/agents union is filtered against current time using the greatest valid last-active timestamp from either source or canonical Mail time. Future/unknown activity is never replaced by now; unknowns are excluded from finite periods with a count. Recently active retired agents remain; running alone does not bypass the period. Graph edges retain only endpoints in that set. Status changes have `observed_at` and null `event_at`; the latest200 retained changes are filtered by period and agent set, with `states_truncated` on overflow. Context sampling time remains null. Failed polls retain stale observations without turning unavailable into healthy zero. At most4 metadata periods are cached, evicting parts and published snapshots together. The logarithmic15min–30d slider rounds to15minutes and debounces200ms; all-history is explicit. The PC period contract is unchanged.

`GET /view/quotas` is a separate, owner-authenticated read using the same relay on macOS and WSL2. It takes no parameters and asks the local dashboard’s existing `GET /api/quotas` for usage with a 30-second deadline. The no-store response contains `server_time`, `fresh_seconds`, and `providers`. Provider records contain only a fixed provider key, status, and windows with a numeric duration, percentage, observation time, reset time, and status. DeepSeek may include a USD balance and observation time when its existing dashboard setting enables it. For each duration the relay prefers a current reading and the ordinary account window when available. Provider labels, account names, email, tokens, and upstream diagnostics stay out of the response, including in Demo. An upstream failure returns 503. The Reader labels previous, reset, or at least five-minute-old readings as stale. This route is bundled with the Reader and uses the existing dashboard API generation.

`GET /view/peer-snapshot` returns the local dashboard's `GET /api/peer-snapshot` response with a nine-second upstream deadline and `Cache-Control: no-store`. Query parameters return 400 and upstream failures return 503. The relay keeps up to 200 valid remote agent names from the latest snapshot for portrait lookups.

`GET /view/portrait?name=<NAME>&window=<period>` accepts a canonical name from that period's published roster or the relay's latest peer snapshot. The fixed loopback `GET /api/mobile-portrait?name=<NAME>` first uses the existing case-insensitive custom map/overlay resolver, then falls back to the longest matching bundled scientific suffix if missing or invalid. Private maps and paths are not returned. PNG images are limited to 512 KiB and dimensions 1–1024, checked for signature/IHDR, with a 2-second upstream deadline. Arbitrary SVG/HTML is rejected; fetch/decode failure falls back to initials. Images are no-store. The loopback portrait API is unavailable in dormant global mode; invalid name/query returns 400, missing/invalid image 404, and global mode is explicitly refused.

Activity can opt into `preview=1` on `/view/mail` for the first or a subsequent page. Eligible deliveries include `subject` (up to 160 characters) and `excerpt` (up to 120 characters of the first line within the initial 1024 characters, skipping blanks, Markdown fences and heading markers). This sends no read receipt or ACK. Older readers show participants and time. Default pages and snapshots remain metadata only.

API 30 adds opaque `scope` and `next_cursor` to metadata. `GET /view/mail?window=<period>&cursor=<token>` returns the next 200 recipient rows, without content. Graph pair lists add `a=<NAME>&b=<NAME>&direction=both|forward|reverse` to the same route; only their first page may omit the cursor. Both names must belong to that period's published roster. SQL filters pair/direction before LIMIT. Keysets sort by time/message id/recipient id descending. Cursors bind scope/period/pair/direction/boundary for 10 minutes, capped at 256; the relay retains at most 2000 issued events. Invalid/duplicate queries return 400, unknown/expired events or cursors 410, and unavailable reads 503. The browser holds 200 current rows and at most 20 positions; polling does not overwrite older pages.

`GET /view/message?window=<period>&event=<key>` returns the subject and body for a single tapped message after authentication. It matches issued metadata against the current project, to/cc delivery, period and canonical event. With `&message=<Mail id>` (the notification's `message #<id>`), the relay returns the body only when that event is the same Mail; a different Mail gets `404 mail_message_mismatch` without a body (Mail ids are never returned). The phone's full-Mail action uses only this form and is not offered on cards without an id. The new loopback-only `/api/mobile-message` accepts the same query plus `mode=content|revision|subject`, performing canonical admission before either read. Internal results use a 512-character subject,64 KiB UTF-8 body, truncation flags and opaque fingerprint/revision. The phone receives only event/subject/body/truncation flags. Revision hashes cover the visible bounded content and original byte length; they do not guarantee detection of same-length edits beyond the truncated view. Content is literal text, with no read/ACK writes, attachments, replies or operations. All responses are no-store and content is neither logged nor persisted. Close/new tap/period/view/background/pagehide clear DOM and abort requests; request generations discard late results.

Starting with API 61, the graph requests the same route with `mode=subject` for new deliveries. The owner and issued delivery are checked before the handler reads and returns up to 160 subject characters and the message importance. Snapshots and Mail lists carry delivery metadata.

The loopback metadata page route is `/api/mobile-mail-page`. The internal fixed 24 h cache route is `/api/mobile-cache-page?cursor=<token>` (no cursor initially); it has no external relay route. Only an authenticated snapshot starts the single worker. It reads up to 32 distinct messages per batch, with actual serialized responses below 4 MiB, a 120-second sweep budget,25 ms yields and at least 60 seconds after completion before retry. Bounds are 63 nonempty pages,2000 distinct messages and 32 MiB of logical JSON bytes. Incomplete 24 h coverage is partial/unavailable. JSON-escaped batches shrink to fit. Snapshot `mail_cache` returns only status/messages/logical_bytes/bounds/reason, never the cache dictionary or content.

Bodies and their metadata expire together under 24 h/LRU/byte limits. Scope changes invalidate everything. Every cache hit rechecks the current canonical revision; failure never returns stale content. 24 h limits caching, not detail viewing: published 30 d/all-history events remain readable one at a time, outside the cache. Reader shutdown stops/joins the worker and clears all content. All new loopback APIs return 501 in dormant global mode, without legacy DB fallback. The ordinary viewing relay does not read terminals or deliverables. Terminal access is the separate opt-in below. Browser polling pauses in the background. Authentication and phone restriction remain separate; deployment requires the real-device checks in the guide.

## Mobile launch folder picker (API 68)

With Send from phone enabled, `GET /view/spawn` advertises `folder_picker: true`. Both owner-authenticated folder reads require the 32-character `catalog` token from that response and the current mobile session epoch.

- `GET /view/spawn/dirs?catalog=<token>&directory=<index>` lists `roots`, `breadcrumbs` from the selected root through the current folder, and child `directories`. Omit `directory` to browse the first allowed root.
- `GET /view/spawn/dir-search?catalog=<token>&directory=<index>&q=<name>` searches beneath an issued directory. The search term is a nonempty folder name fragment of up to 255 characters, encoded as a UTF-8 URL query value.

Folder rows contain `index`, `label` and the canonical `path` inside an allowed root, including when Demo mode is on. The phone displays these folder names and breadcrumbs while applying the usual Demo screen masking to usernames, hostnames and custom terms. An authorized canonical folder retains its catalog index and `native_browser: true` wherever it appears. The limits are 32 roots, 64 breadcrumbs, 500 browse results, 30 search matches and 2,048 discovered folders per catalog. The response sets `truncated` when a limit cuts the list short. Malformed queries and unknown indices return 400, expired or mismatched catalogs 409, unavailable folders 404 and upstream failure 503. The relay reads only the local Dashboard folder APIs. `/api/fs/dirs` optionally accepts `mode=browse` to include the authorized `roots`, or `mode=scope` to resolve a path and read those roots without listing children. Requests without `mode` retain their existing response fields.

Only entries for the actual home directory include `home: true` in presets, roots, breadcrumbs, browse and search results, and `last_directory`. The phone displays those entries as `~`. A folder named `~` has the usual path and tooltip.

`POST /view/spawn` continues to accept an integer `directory`. The catalog lists available presets in their original order, and all indices are scoped to the catalog. The relay revalidates the selected canonical directory and then checks the session epoch before forwarding the launch. It sets `require_spawn_root: true` on its local `POST /api/spawn` call. That option requires a canonical absolute directory within the Dashboard's current spawn roots, including in dry runs. When the desktop accepts a launch with `remember_directory: true`, the relay remembers one folder in memory. The next catalog in the same session epoch offers the revalidated folder as `last_directory`, including in Demo mode. Session rotation or revocation clears it. The phone saves no paths to browser storage. The first available preset is selected initially.

### Launch choices from another machine (`launch_choices`)

In an API 31 session (`configurable: true`), `GET /view/spawn` returns `launch_choices: 1` and `naming` (`scientists` and `adjectives`; scientists in use are left out). New agent in ORRERY on another machine shows the harness, Computer use, Browser, name, and role fields only when this marker is present. To an older relay without it, it keeps sending `computer: false`, `browser: false`, and `role: ""`. Besides the existing `browser_modes`, `computer_modes`, `personal_browser`, `browser_ego_reason`, and `computer_use_reason`, each harness route carries `browser_temporary_reason` on a machine that cannot offer Temporary. `computer_use_reason` is also set on a machine that cannot offer Computer use (`computer_use: false`).

`POST /view/spawn` accepts an optional `name` and passes it to the Dashboard's `POST /api/spawn`. The `name` takes the same form as in `POST /api/spawn`: 2–64 letters starting with a capital (such as `BoldCurie`). One hyphen may join a second part of the same form (`Bold-Curie`). That launch settles a name collision. Before it creates a receipt, the relay checks the choices against its own catalog. A harness, effort, Computer use mode, or Browser mode it does not offer, an unavailable My Browser, an ego lite sign-in without a profile, the older `browser: true` for a harness that offers neither Temporary nor My Browser, and a name, role, or tools with `configurable: false` are refused with 400 `{"error": "invalid_launch", "reason": "<reason>"}`. The `reason` is that machine's catalog sentence, and nothing is launched. Older clients read only `error`. When a relayed model chooses Computer use `off`, the relay passes `tools.screen_off: true` to the Dashboard.

### Launching a child on another machine as its parent

New agent and `spawn_peer_child` work between paired PCs even when the destination has no `mobile.json`. After mutual TLS authentication, Mail forwards the launch catalog, folder queries, launch and receipt lookup to the destination's loopback Dashboard. Mail and Dashboard must share a HOME. Phone access stays off.

Configured machines keep using the mobile relay. If Phone access or Send from phone is off, or the settings cannot be read, check Settings → Phone access on the destination. To launch without phone setup, update both Mail and Dashboard on the destination.

Read `GET /api/peer-relay/{machine}/view/spawn` on the parent dashboard. Build the selection above with a new receipt, omit `parent`, and call the bound Mail tool `spawn_peer_child(peer=machine, launch=selection)`. It returns `status` (HTTP status) and `result` (launch receipt). If the response is lost, check `GET /api/peer-relay/{machine}/view/spawn/status?receipt=...` with the same receipt.

For direct calls Mail verifies `sender_name` and mandatory `sender_token` against an active registration. The proxy supplies both from its binding. The sending Mail attests the name and registration ID over mTLS at `POST /v1/spawn-child`. The receiver derives the machine from the certificate. The ordinary relay cannot address this endpoint. On the receiving machine Mail and mobile share a HOME. A single-use empty file named by the SHA-256 digest of the entire request including a random nonce prevents browsers from asserting parentage. This trusts the paired machine's private key and the local OS account.

Only agents authenticated by Mail on a paired machine can launch children through this route. Children receive the same permissions as local children on the destination (Codex uses `danger-full-access` with approval `never` by default, and the same local child rules apply to Claude sandboxing and Hermes Docker), while parentless launches keep their existing permissions.

The destination applies the usual write permission, catalog, directory, tools and receipt checks. It also requires a freshly observed parent roster and a unique Mail recipient. The child's registration pins the parent's machine, name and registration ID. Delivery fails if the ID changes, even when another project has the only active agent with that name after the parent retires. Older versions fail without a parentless fallback.

## Mobile Terminal (API 31)

The viewing contract remains; a separate pane adapter is opt-in. Preview and input are off by default and require reader opt-in plus the operator's `--phone-policy-reviewed` declaration (device restriction is recommended, allows multiple devices, and is not verified by the product). `GET /view/terminal` returns capability. POST is limited to 16 routes: `/view/terminal/{targets,preview,prepare,commit,cancel,status,image,file,keys,interrupt,steer,queue,approve,answer,escape,session}`. Every POST, including targets/preview, requires the owner, fixed outer Host, exactly one matching Origin and finite JSON; queries and arbitrary proxying are refused. Phone JSON cannot supply owner/reader identity. The reader adds contract `orrery-mobile-pane-v1`, owner and reader epoch to fixed loopback `/_mobile/terminal/<operation>` calls and checks the API 31 capability. An adapter restart invalidates old handles/intents.

External JSON is `targets:{epoch,name}`, `preview:{epoch,choice}`, `prepare:{epoch,choice,revision,text}`, `commit:{epoch,intent,confirmation}` and `cancel/status:{epoch,intent}`. Targets use an exact existing manager session-name match. At most 128 candidates fit within the actual 16 KiB serialized response; omissions are explicit. The user chooses among panes. Aliases and the active pane are not guessed. Owner/reader/bridge/pane-bound handles live in memory for 30 seconds, with at most 16 selected proofs. Foreground previews can renew that selection lease, never a prepared confirmation's text, proof or 30 second expiry.

Preview uses fresh shared-helper legacy admission and kernel birth, comparing socket/server/session/pane/UID/bridge incarnation before and after capture. Unknown helpers, OS facts or targets are refused; no Codex launch binding or registration DB is used. Fixed capture is limited to the last 120 lines/12 KiB displayed UTF-8, 64 KiB collected and 3 seconds overall. The actual serialized JSON response is capped at 16 KiB. ANSI/OSC/C0/C1/directional controls are removed; literal text, observation time and removal/truncation flags are returned. No preview body is cached. Collection overflow discards the body while preserving the ACK queue position. Missing termination after 3 seconds quarantines that control stream rather than reusing uncertain synchronization.

Expanded terminal previews require `X-ORRERY-Mobile-Preview: <lines>/<bytes>` (at most 200 lines/16384 bytes, with `bytes` at least 4) on the loopback request. If either side is older, previews keep the 40-line/6-KiB limits; the newer reader validates text against the declared limits. A tail whose body carries `lines` or `bytes` also carries `history` (whether the pane has scrollback). A page request with `offset` (starting at 0) and, from the second page, the previous reply's `snapshot` returns `text`, `snapshot`, `offset`, `at_top`, `clipped`, and `truncated` from the copy taken when the reader first asked. If `snapshot` changes, the copy was rebuilt and the reader rebuilds its view. `clipped` means the copy dropped older rows. Expanded responses still fit within 16 KiB of serialized JSON, shortening the tail further when quote escaping requires it. The relay sends UTF-8 without expanding non-ASCII characters into `\uXXXX`.

### Mobile current-turn input

The reader opts in with `X-ORRERY-Mobile-Steer: 1` (or `2` for composed attachments, multi-line text and queue promotion) on `GET /view/terminal`. It offers **Current turn** when the response contains `enabled: true` and `steer: true`, the selected pane is verified, and the roster identifies a supported running editor. **Queue** remains the default. A Current turn review adds `mode: "steer"` to `prepare` and accepts an intent only when the response echoes that mode. With `X-ORRERY-Mobile-Steer: 2`, composed attachments, document notes and multi-line text are supported, and queued items can be promoted to the current turn with `action: "promote"` and `queueId` when the target is verified. Queue requests include `X-ORRERY-Mobile-Queue-Reason: 1`.

When submitting shared ink strokes, `commit` or `queue` (`action: "queue"`) may include the 48-lowercase-hex `X-ORRERY-Ink-Ticket` header.

#### Pasted images and shared ink routes

With History enabled, owner authentication and send permission:

- `POST /view/conversation/pasted-image` (14,000,000-byte body limit): shares pasted screenshots and their annotations/comments across devices connected to the same computer.
- `POST /view/conversation/ink` (550,000-byte body limit): shares pen strokes drawn on the same image or PDF in the same conversation.

Both require an eligible active target agent (and pasted-image sharing requires the active paste target) and return `403 {"ok":false,"error":"forbidden"}` when denied.

#### Mobile Worktrees routes

With History enabled, phones and tablets can call `GET /view/worktrees`, `/view/worktrees/detail?id=<32-hex>`, `/view/worktrees/history?repo=<32-hex>[&(before|page|entry)=<32-hex>]`, `/view/worktrees/peers` (same query shape), `/view/worktrees/peers/revision`, `/view/worktrees/revision`, and `/view/worktrees/inventory`. `POST /view/worktrees/title` (4096-byte body limit) requires send permission and same-origin verification.

The relay accepts and forwards the single opt-in header only for capability, prepare, commit, status and cancel. A Steer intent retains its mode through commit, receipt checks and cancellation. The host verifies the live pane before attempting delivery. A refusal keeps the draft. An unknown outcome can be checked by receipt. Neither outcome automatically sends the text again.

Prepare binds an unchanged UTF-8 line of at most 4 KiB. Limits are 16 pending confirmations, 256 result metadata entries/10 minutes, one simultaneous send per pane and 6 sends/minute per pane. Commit claims once and holds the same write lock from fresh pane validation through every chunk/Enter write, then releases it before awaiting all tmux ACKs. All ACKs within 5 seconds mean accepted; partial failure/timeout/error means unknown with no retries or remaining-chunk compensation. Status only queries. Program identity or task completion is not guaranteed: return to a shell, existing input, external writers and races after the final check remain possible. See the [mobile guide](https://github.com/gyroid-eth/orrery/blob/master/docs/en/mobile.md#inspect-a-pane-and-send-input-from-your-phone) for UI, enabling and disabling.

Conversation history and file and image previews are read-only and on by default once `--phone-policy-reviewed` is given (in Settings, Phone access with I reviewed the policy). `--disable-history` turns them off; `--enable-history` is an older flag kept for existing launch commands. `GET /view/history` always returns `{enabled, page_events}`, plus `reason` (`policy_not_reviewed` or `disabled`) when off. Only when enabled, `GET /view/conversation?name=<NAME>[&page=<token>]` exists; otherwise it is 404. The name must be in a published roster, and `page` must be a 32-hex token issued by this reader for the same name (one token per name and cursor; tokens do not lapse with time, and beyond 2048 the least recently served are dropped; a dropped token returns 410). Paths, cursors and other query fields return 400 before any upstream call. The reader makes an originless fixed loopback `GET /telemetry/conversation?agent=<NAME>&limit=40[&before=<cursor>]` to the cockpit port, where cockpit resolves and rechecks the API 35 bound row; text is not masked. Upstream JSON is limited to 8 MiB and 15 seconds; running out of time returns 503 with the fixed code `history_slow` (retrying later helps). The phone receives `{ok, agent, provider, events, older, limited, omitted, tail_only}`; each event has `id/kind(text|tool|mail)/role(user|assistant)/text/ts/truncated` plus optional `mail` (`direction/sender/recipients/subject/importance/coverage/body/truncated`) and `files` (`label/kind`, plus `ref` only when previewable). API 41 also preserves `variant: "update"` on assistant text events that carry it upstream. Text and Mail bodies are cut at 16 KiB, tool names at 160 characters, and a page at 40 events/512 KiB. Responses are UTF-8 JSON without `\u` escapes, at most 640 KiB on the wire. Events trimmed to fit a page are not skipped: `older` then continues from the oldest kept event's own `cursor_before`. A single event that cannot fit is shortened further; `omitted` is true only when events could not be shown or reached, and the phone marks that place. Tool output and paths, diffs, cockpit reference IDs and cursors are dropped. Unbound/stale/unconfirmed returns `{ok:false, error, reason_code}` with fixed codes; the human-readable reason is not forwarded.

When cockpit issues Markdown image references, the event includes an optional `markdown_images: [{target, ref}]` field with up to eight entries. The target spelling is already present in the projected assistant or recorded Mail body. The ref is an opaque 32-hex ID issued by the relay and uses the same preview route. Cockpit rechecks the bound record and applies its image-only preview policy, including a no-follow open of the resolved path and type, size and pixel limits. This policy also covers images outside the working folder.

Only while History is on, `GET /view/conversation/preview?name=<NAME>&ref=<id>` exists. A `files` entry gets a `ref` only when cockpit attached a well-formed reference to it: a 32-hex ID issued by this reader, one per name and cockpit reference; IDs do not lapse with time, and beyond 16384 the least recently served are dropped. A `.md` file among them also carries `file`, its absolute path on that computer, when cockpit supplied it. A cockpit on another computer uses it to find the note in its own vault of the same name; it grants no read access. The query requires `name` and `ref` and accepts `thumbnail=1` for an inline image. A `ref` issued for another name, or an expired one, returns 410 `preview_expired` without an upstream call, and invalid queries return 400.

For ordinary text and images, the reader makes an originless fixed loopback `GET /telemetry/conversation/preview?ref=<cockpit reference>&mobile=1` and adds `thumbnail=1` for inline images. If an older bridge returns `invalid_query`, the reader retries with the reference alone. Cockpit rechecks the record, binding, root, canonical path, type, size and pixel count on every read; it refuses nothing by name and does not mask text. Upstream JSON is limited to about 5.4 MiB and 15 seconds; a larger Content-Length is refused as `preview_too_large` without reading. The phone receives `{ok, kind:"text", label, text, truncated, notice}` (the first 32 KiB of UTF-8 for ordinary text, potentially more for Markdown with a document reference) or `{ok, kind:"image", label, width, height, data, notice}`. Images pass only as PNG with valid chunk order and CRCs, IHDR dimensions equal to cockpit's, at most 8192 px a side, 8 Mpx and 4 MiB; `data` is its standard base64. The reader accepts indexed and animated PNGs. Animations allow up to 300 frames and 16 million pixels across all frames, counting the full canvas each time. Failures return `{ok:false, error}`. The reader passes through known codes such as `preview_not_found`, `preview_not_text` and `preview_text_too_large`. It maps unknown codes and `history_unavailable` to `preview_unavailable` and omits the original error text. Cockpit's `reference_expired` becomes 410, and its `record_too_large` (the record holding the reference exceeds 1 MiB) becomes `preview_too_large`. An upstream body whose length differs from its Content-Length is refused.

Other preview responses depend on the format.

- PDFs (including Word and PowerPoint conversions) and videos return `kind` set to `pdf` or `video` and a `media_ref` for fetching the bytes. Excel returns a `workbook` with `sheets`. STL and OBJ return a `mesh` with `format`, `mesh_version` and `data`. Workbooks and meshes also include `document_path`. Markdown with a document reference can exceed the ordinary 32 KiB text preview.
- For HTML, add `html=1`. The relay calls `POST /telemetry/conversation/html-document` with the bound reference and returns `kind: "html"`, `text` (up to 8 MiB of source HTML) and `document_path`. For a related image, also pass `image` with the hex-encoded UTF-8 bytes of its relative name. Omit `thumbnail=1`.
- If an older local cockpit lacks the HTML route but the existing viewer can read the file, the relay returns `html_update_required`. Open `GET /view/conversation/html` locally with the same `name` and `ref`. When an older peer rejects the HTML request with `400 invalid_preview_query` or `html_update_required`, the phone retries once on that peer without `html=1` to display the source.

With History enabled, ordinary previews use `ref`. For paths, use `POST /view/conversation/path`. Given `{name,texts}` (up to 32 candidates, 2,000 characters each and 32,768 total), it returns the longest displayed prefix `shown` matched by `POST /telemetry/conversation/path-probe` and the absolute `path`. The `{name,path}` form applies desktop path checks. Markdown uses `POST /telemetry/conversation/path-image?mobile=1`, giving vault notes a conversation-bound document reference. Older versions return text. Unanswered stickers omit the document reference and `document_path`.

`POST /view/conversation/image-region` verifies `name`, `image_version` and one of `ref`, `path` or `{document,target,wiki}`. Success returns `{"ok":true}`. Only requests with `box` include a cropped PNG, original and crop dimensions, and pixel coordinates in the response.

Phone access exposes recorded step details to the authenticated owner when Terminal is enabled. Cockpit verifies the conversation reference, selects display fields for Shell, Edit, Read, MCP and Web, and applies masking and size limits. The relay verifies the owner, agent, reference, response shape and size, then forwards the prepared display content.

When History and Terminal are enabled, steps with recorded details carry a `detail_ref`. `GET /view/conversation/detail?name=<NAME>&ref=<id>` accepts an ID issued for that agent. General tool details return `{ok, kind:"tool", input, output, truncated}`, with `output: null` when the result was unavailable in the record. Cockpit bounds input to 8 KiB and output to 64 KiB and 400 lines.

Codex Read details cover completed native MCP Read records. Ordinary `function_call` records are outside this scope.

API 64 adds `session_resume: true` to `GET /view/terminal` when Cockpit supports Phone Reader Resume. With owner authentication and Send from phone enabled, send `resume: true` with `action: "view"` to `POST /view/terminal/session` to get `can_resume` and `resume_reason` for a stopped conversation. The view can also include `permission_batch: true`. Reader uses one Resume confirmation and applies any selected permissions, or uses the saved permissions if none changed. For a resume with saved permissions, send `action: "resume"` with the same `epoch` and one-use `ticket` after confirmation.

Telemetry advertises `resume_target_proof: true` in `GET /api/version`. Cockpit sends `open: false` and `resume_expected: {program, category, history_session_id, session_action_revision}` to the same `POST /api/jump` used by desktop. The launch revision is a hash for a `finished` terminal and `null` for a `gone` or `retired` conversation. Telemetry checks the current conversation and launch, and only replaces the verified terminal. The proof stays between Cockpit and Telemetry.

Phone access replaces a cockpit document grant with a relay-issued `document` ID in the file preview. Cockpit selects the nearest enclosing Obsidian vault, the Git repository, or the starting file’s folder, in that order. Linked previews inherit this scope and support Markdown, PNG, JPEG, GIF, WebP, PDF and supported video files. With owner authentication and History enabled, `POST /view/conversation/document` takes `name` and `document`, plus `links` for resolution, `target` to open a file, or `target/wiki/media` for an attachment. The `links` array takes wiki targets as strings and relative Markdown targets as `{"target":"../guide.md"}` objects. To open a relative target, include `"wiki":false` with `target`. The relay resolves wiki and relative targets in separate requests, so wiki links work with older Cockpit versions. Notes and PNGs retain the preview limits. PDFs and videos use an agent-scoped `media_ref` through `GET /view/conversation/document-media?name=…&ref=…`, which relays HEAD and single byte ranges. The relay holds up to 256 document and media IDs and expires them after 600 seconds. Cockpit checks the source conversation binding and verifies the attached file against the original grant before streaming.

## Worktrees repository selection

`POST /api/worktrees/title` accepts selection requests with the same-origin, `X-Orrery-Worktrees: 1` and JSON (4096 bytes maximum) checks used for title edits. Mobile `/view/worktrees/title` requires Reader and send permission. Devices viewing the same dashboard share preferences in the dashboard user's runtime.

- `{"repos":"list"}` returns `rows` including hidden repositories and a `machines` list of eligible peers for local requests. Omit `machine` for local requests or specify a connected full-access peer.
- `{"repos":"folders","query":"app"}` returns up to 48 allowed candidates. Use an optional substring `query`, a returned `folder` to descend and `offset` for pagination.
- Send `repos` equal to `add` with the candidate's `folder` and `key`, or `hide` or `restore` with a listed `key`. The owner checks the Git common directory against its allowed roots. The 12-repository limit and unsupported peers return 409. Hiding leaves Git and running agents alone.

### Worktrees titles and pending replies

Use `Task: short goal` as the first file reservation's `reason` (up to 72 characters in the user's language, no newlines, secrets or paths). Matching managed Git updates retain this title. Manual titles take precedence. Git subjects stay unchanged. Other reasons are ignored. Managed instructions also guide agents to set the first reservation `reason` to `Task: <short goal in the user's language>` and tell delegated children which language to use.
Authenticated Worktrees exports include optional `task`, manual precedence flag `manual` and per-sender pending count `waiting` (null when unavailable) only for clients requesting `X-Orrery-Worktree-Tasks: 1`. No question body is exported.

### Worktree choices for New agent (`GET /api/spawn-worktrees`)

Call `GET /api/spawn-worktrees?path=<dir>` with `X-Orrery-Worktrees: 1` to list existing worktrees for a Git repository and check whether a new worktree can be created under the managed root (`AGENTSTACK_WORKTREE_ROOT`, default `<install_root>/worktrees`). When unavailable, the response includes `create: false` and `create_reason` (unsupported platform, `..`, relative path, symlinks, not a directory, `Syncthing` / `Obsidian`, or not writable). Selections are revalidated before launching.

### Worktrees title translation (`POST /api/worktrees/translate`)

Desktop uses `POST /api/worktrees/translate` with same-origin checks, `X-Orrery-Worktrees: 1`, `Content-Type: application/json`, and a **65,536-byte** body cap. Mobile relays `POST /view/worktrees/translate` with History enabled, owner auth, the same **65,536-byte** limit, and a **55-second** upstream timeout (only `op: "select"` requires send permission).

- `{"op":"state"}`: returns `{"version":1,"selected":"..."}` (empty string means off by default).
- `{"op":"choices"}`: returns selectable `groups`, current `selected`, and any active `paused` reason (empty when running directly on native Windows).
- `{"op":"select","id":"<key-or-empty>"}`: persists only a server-resolved route and clears its pause record (unknown IDs return `409`).
- `{"op":"batch","translate":"ja"|"en","id":"<selected>","rows":[[oid,title],...],"sources":[[repo,token],...],"cache_only":false}`: accepts 1–40 items and returns translations in the same order. `cache_only: true` returns cached hits only. Malformed input returns `400`, mismatched `selected` or unavailable models return `409`, and paused or failed requests return `503`. When a workspace-restricted connection permits none of the rows, it records pause reason `workspace` and returns `200` with `null` entries.
