# Native catalog and effort capabilities

> 日本語: [managed-catalog.md](managed-catalog.md)

## Current combinations

Read the [provider, model and harness definitions](https://github.com/gyroid-eth/orrery/blob/master/docs/en/getting-started.md#provider-model-harness), then choose a route from the table below. The six API combinations can become selectable once configured. This does not confirm that they work with your credentials, endpoint and model.

| Provider ID / connection | Harness | Models and preparation |
| --- | --- | --- |
| `claude` / existing Claude Code route | Claude Code (`claude-code`) | Uses the CLI's login and existing model catalog. This does not configure a new, general-purpose Anthropic API connection |
| `codex` / existing Codex CLI route | Codex CLI (`codex-cli`) | Uses the CLI's login, account access and model catalog for the installed version |
| `gemini` / Google Antigravity | Antigravity CLI (`agy`) | Uses the signed-in account and the models from the catalog. [Gemini setup guide](https://github.com/gyroid-eth/orrery/blob/master/docs/en/antigravity.md) |
| `opencode-go` / displayed as OpenCode Go | `dsh` | Requires a dedicated `credential_ref` and `allowed_workspaces`, plus a paid chat model from the connection's list |
| `opencode-go` / displayed as OpenCode Go | `hermes` | Same requirements, plus a dedicated custom profile in Hermes |
| `deepseek` / configured DeepSeek backend | `dsh` | Requires the pinned DeepSeek adapter, a credential reference and exact model IDs configured for the backend |
| `deepseek` / configured DeepSeek backend | `hermes` | Requires an explicitly configured profile and credential reference. Supported official DeepSeek `/anthropic` routes are mapped to `/v1` Chat Completions while preserving thinking |
| `strata` / displayed as Local | `dsh` | Requires an API compatible with the existing adapter, an explicit authentication choice and exact model IDs configured for the backend. Compatibility with arbitrary Local servers is not guaranteed |
| `strata` / displayed as Local | `hermes` | Requires an explicitly configured Chat Completions or Anthropic Messages route. Listing manual effort levels is separate from confirming that a real Local server accepts and applies them |

For real-machine checks of the six API combinations, on macOS the four DeepSeek / Local combinations have been checked, and OpenCode Go has been checked with a real key on both dsh and Hermes. On real Ubuntu WSL, only `OpenCode Go` × `dsh` has been verified through Secret Service credential lookup, real-key child launch, task execution, ORRERY Mail round-trip and exit. The remaining five combinations (`OpenCode Go` × `Hermes`, `DeepSeek` × `dsh` / `Hermes`, and `Local` × `dsh` / `Hermes`), as well as fresh setup from the standard examples and end-to-end resume, remain unverified; see the next section and [current limitations](#current-limitations). Main and helper models use the exact IDs in the same backend's `models` list, or its single `model` when no list is supplied. Availability is checked for each selected model × harness pair. Credentials from another provider and unconfigured models are never inferred.

[Codex App Bridge](https://github.com/gyroid-eth/orrery/blob/master/docs/en/codex-app.md) is an optional Desktop integration. The table above lists the supported provider and harness combinations.

Choose optional runtime installation with `install.sh --enable-dsh --dsh-node /absolute/node` / `--enable-hermes`. See [installation and removal](https://github.com/gyroid-eth/orrery/blob/master/docs/en/telemetry-install.md).

## Catalog and startup

For Ubuntu WSL, Linux catalog and launcher checks accept explicitly configured Secret Service references. A single `backends.<id>.credential_ref` supplies the credential reference to both harnesses and the balance reader. See the [reference requirements](https://github.com/gyroid-eth/orrery/blob/master/docs/en/telemetry-install.md#ubuntu-wsl-secret-service-references-real-machine-acceptance-pending). On real Ubuntu WSL, only `OpenCode Go` × `dsh` has been verified (Secret Service credential lookup, real-key child launch, task execution, ORRERY Mail round-trip and exit). The remaining five combinations (`OpenCode Go` × `Hermes`, `DeepSeek` × `dsh` / `Hermes`, and `Local` × `dsh` / `Hermes`), fresh setup from the standard examples, and end-to-end resume remain unverified. These checks do not establish general Linux compatibility.

`dashboard.managed_catalog.standard_catalog(config_file, *, mode)` returns choices for standard spawning. It uses the same static checks and configuration generation as `hooks.harness_child.selection()`, returning availability and fixed reason codes for each model. It does not retrieve keys, register agents or contact provider APIs. The common launcher checks the selection again at startup.

The API provider IDs are `deepseek` / `strata` / `opencode-go`, and the harness IDs are `dsh` / `hermes`. Main and helper choices use exact model IDs from the same backend in the manifest, subject to the generator's capabilities. Without explicit enablement, the catalog returns an empty array. Modes other than `legacy` or `fresh` report `unsupported_mode`; platforms other than macOS / Linux report `unsupported_platform`. For connections with keys, Linux requires an explicit Secret Service reference and a reader and runtime that pass static preparation checks. Public catalog output excludes private URLs, account selectors and executable paths.

Appearing in the catalog does not confirm successful startup or work. In cockpit's **New Agent**, you can select a DeepSeek / Local / OpenCode Go model and Harness (dsh or Hermes) marked available in the catalog. To check the whole path, follow the [end-to-end New Agent / Harness / Lineage and Mail check](https://github.com/gyroid-eth/orrery/blob/master/docs/en/getting-started.md#5-play-shiritori-as-an-end-to-end-check). For a launch without the screen, follow the provider, model, harness, parent and authentication requirements in the [API reference](api.en.md).

Managed Hermes runtimes prepare the upstream-pinned `exa` extra during installation. Existing installations receive a new runtime generation; update private runtime references to match the new `current.json` before launching a new child. Exa search then uses the SDK in that fixed environment, without installing it into a separate environment on the first search.

Set `backends.<id>.allowed_workspaces` to physical absolute paths to limit where a connection can launch. A Git repository root also admits registered worktrees with the same Git common directory. An empty list rejects all launches. New agent shows the restriction, and startup and resume check the effective working directory. Runtime tools follow their own permissions.

Add an `opencode-go` connection with `kind: deepseek`, `label: OpenCode Go`, `model_source: opencode-go`, a dedicated `credential_ref`, and the public repository roots in `allowed_workspaces`. On macOS the reference has the form `{"store":"keychain","service":"opencode-go-api","account":"your-account"}`. Add a matching backend to the dsh configuration and a dedicated custom profile to Hermes.

To use it for the first time, store the key in the OS secret store, add the connection to the manifest, then choose it in New agent. On macOS, run `security add-generic-password -U -s opencode-go-api -a your-account -w` and enter the key at the input prompt from the final `-w` (never put the value in the command or a settings file). Keep `allowed_workspaces` to the public repository roots only. After adding the connection, choose OpenCode Go as the provider and the default DeepSeek V4.1 Flash model in New agent.

Pin each trusted primary checkout under `workspace_git_pins`. Use the physical root as the key and the result of `hooks.native_connections.git_workspace_pin(root)` as its value. The pin stores both directory inodes and the physical path of the Git common directory. Device numbers can change at reboot and are omitted. Legacy pins still work for a regular `.git` directory on the same volume as the checkout. You can also pin a primary checkout created with `git init --separate-git-dir`. After replacing the checkout, verify the new repository and set a new pin.

The picker gets the model list from OpenCode Go and defaults to `deepseek-v4.1-flash`. It uses the workspace list when the key is available and can preview the public list while the key is missing. ORRERY launches use paid chat models. dsh also requires tool calls when the server reports that capability. Launch checks the selected model against the workspace list, then uses Anthropic Messages for dsh or OpenAI Chat Completions for Hermes. The usage reader uses the same credential. [OpenCode Go model list](https://opencode.ai/docs/console/api/models/#inference-model-lists)

## Effort capabilities and defaults

Each selected model's harness entry carries `efforts`, `default_effort` and `effort_source`; the picker and validation of explicit POST requests use that same entry. A harness report wins; when it reports unknown, the manifest's connection-wide `efforts` / `default_effort` is the fallback. Per-model overrides use `model_efforts` / `model_effort_defaults`. Accepted words are `none` / `off` / `minimal` / `low` / `medium` / `high` / `xhigh` / `max` / `ultra`; spawn rejects anything not declared. Settings → Connections edits the JSON per connection (only those keys change, and the previous file is kept as a backup).

In cockpit's **New Agent**, leaving the effort control untouched or choosing **Use default** sends the specific default reported by the catalog, if it is valid. When that default is `null`, unknown or outside the available choices, the screen omits effort. It does not treat the first choice as the default. Omitting effort from an API request preserves the harness settings. The provider-level array exists only for compatibility and reflects the default available harness.

**dsh**: During installation or update, the pinned Node and runtime use the local `resolveModelInfo` to obtain levels and defaults for models in the saved or explicitly supplied manifest. This uses no keys, profiles, discovery or model API calls. Results are stored in that runtime generation's `evidence/effort-capabilities.json`. A cache for a changed runtime or model, or a failed extraction, yields unknown metadata (`null` / `null` / `unknown`). Effort choices become unavailable, but a launch that omits effort can still proceed. Extraction and catalog projection are skipped when dsh is disabled.

dsh reports `source=harness`; this is not a report from the Strata server. Its pinned adapter supplies four levels automatically. Strata's public source maps `max` to the same tier as `high`, but that source has not been checked against the deployed version.

**Hermes**: The pinned native source is read statically as data, and capabilities are reported for the effective route. Chat Completions uses `none`, `minimal`, `low`, `medium`, `high`, `xhigh` and `max`. For applicable models, the Anthropic Messages route with manual thinking uses `low`, `medium`, `high` and `xhigh`. These four manual levels do not apply to the separate Claude, Haiku or Kimi policies. Metadata becomes unknown if the relevant native structure changes or cannot be read. See [per-model capabilities](native-capabilities.md).

Hermes reports `default_effort=null`. Leaving effort unspecified or choosing **Use default** sends no `--reasoning` argument, preserving saved global or model-specific settings and the harness defaults. The screen does not guess a particular level. Unlike Chat Completions, `none` on the manual route does not explicitly disable thinking, so it is not offered there.

Experimental `low` / `high` settings left in older manifests or private backend files require migration of the user's configuration. The installer does not rewrite private settings without approval. Standard startup with effort omitted does not advertise those settings as harness defaults.

The legacy dashboard can change effort for a running dsh or Hermes child in the same conversation. The dashboard uses levels shared by the model route and its native adapter. It checks model IDs with documented levels, the capabilities captured at OpenCode Go or Local launch, and declared connection settings. A dsh change goes into the child's `effort.json`. The `agent/request` hook applies it before the next request, and the `llm/stream` observer records the accepted value. Hermes receives the session-scoped `/reasoning` command through the pane submission guard. The agent detail gives a reason when no effort can be selected. The other live commands are `/effort` in Claude Code and Antigravity and `/model --reasoning=` in Codex. Claude Code and Antigravity also update the user's default.

## Native `web_search`

You can configure a shared search provider for dsh and Hermes via `web_search` in the managed spawn manifest. Omitting this section keeps the existing product defaults. It does not depend on the target model or backend ID.

```json
{
  "web_search": {
    "provider": "exa",
    "exa": {
      "credential_ref": {
        "store": "keychain",
        "service": "orrery-web-search-exa",
        "account": "your-account"
      }
    },
    "searxng": {"url": "http://search.example.invalid:8080"}
  }
}
```

On macOS, run `security add-generic-password -U -s orrery-web-search-exa -a your-account -w` in your own terminal and enter the Exa key at the prompt triggered by `-w` (never pass the secret on the command line). On Linux / WSL, use the existing Secret Service format for `credential_ref`: `{"store":"secret-service","attributes":{"service":"orrery-web-search-exa","account":"your-account"}}`.

To choose the search provider per launch, pass `"web_search":"searxng"` or `"web_search":"exa"` in a native `POST /api/spawn` request (or `--web-search searxng|exa` on the internal launcher). The URL and credential reference come from the same manifest configuration, and the selection is persisted for resume.

dsh uses `@deepseek-ai/dsh-web-search-exa` from the pinned runtime alongside a thin SearXNG provider to pin the search destination. Hermes uses its native Exa integration and credential helper (`secrets.command`), copying the non-secret helper reference into the child-only config. Managed Hermes runtimes prepare the upstream-pinned `exa` extra during installation; update existing installations to the new generation and align private runtime references with the updated `current.json` before launching new children instead of installing the SDK on first search. For SearXNG, Hermes adds a thin provider using its native HTTP and formatting helpers; both harnesses report an error naming the failed engines when a response has zero results and `unresponsive_engines`. Hermes with an explicit search provider does not fall back to anonymous search and surfaces the failure reason directly. Secret values are never written to launch plans, config files, or arguments; a missing key or stopped search service does not block child launch and instead fails when a search runs. Automated checks cover fake HTTP and synthetic credentials; real-credential, live-service tool calls across all four combinations are verified separately. Known difference: upstream `dsh-web-search-exa@0.2.1-rc.2` uses `contents:{highlights:{highlightsPerUrl:N}}` and keeps only the first valid highlight as the snippet (Exa recommends `contents:{highlights:true}`, which Hermes follows). Both harnesses search by `query` and do not expose Exa’s recommended `objective` parameter.

## Current limitations

- **Manual setup**: The [English example README](../examples/native-harnesses/README.en.md) ([Japanese](../examples/native-harnesses/README.md)) describes inactive examples with runtime references already filled in (workflow B), and help from an existing agent with non-secret settings (workflow A). After copying, check the references between files; you must enter the secret yourself and approve activation. The full set of DeepSeek / Local × dsh / Hermes combinations on Mac / WSL has not yet been verified end to end with real credentials and the standard examples. There is no common provider login CLI.
- **OS and screens**: Static checks cover macOS and explicitly configured Linux Secret Service references, but on real Ubuntu WSL only `OpenCode Go` × `dsh` has been verified (Secret Service credential lookup, real-key child launch, task execution, ORRERY Mail round-trip and exit). The remaining five combinations (`OpenCode Go` × `Hermes`, `DeepSeek` × `dsh` / `Hermes`, and `Local` × `dsh` / `Hermes`), fresh setup from the standard examples, and end-to-end resume remain unverified, and this does not establish general Linux compatibility. Existing WSL2 instructions for Claude Code / Codex CLI, and choices displayed in New Agent, do not establish that the API routes as a whole work.
- **Local effort**: Hermes's four manual levels describe its ability to build a request. A real Local server has not yet been verified to accept and apply these levels. The pinned version sets temperature to 1 and raises the output limit to at least `budget+4096`, which may cause rejection under the server's context constraints. A conversation continuing through fallback does not prove that the selected effort took effect.
- **Local connections** require a Messages-compatible HTTP/HTTPS endpoint for dsh or a supported HTTPS route for Hermes. Hermes also accepts HTTP on explicitly keyless connections to the literal addresses `127.0.0.1` and `[::1]` only. For a Local server that accepts unauthenticated requests, set `backends.<connection-id>.credential_ref` to `{"store":"none"}` on that connection only. Remove its dsh `keychain` and Hermes `key_cmd`. ORRERY model discovery sends no authentication header. For inference, dsh and Hermes send the public placeholder `no-key-required`. Missing or unreadable credentials never select this mode. See the [setup requirements](https://github.com/gyroid-eth/orrery/blob/master/docs/en/native-setup.md#1-choose-a-provider-and-a-harness).
- **Model loading**: on a keyless Local connection whose server answers llama-swap's `/running`, `Working` in a conversation becomes `Loading <model>` or `Loaded, working`. One lap of the star is an estimate from earlier load times. No amount is shown until two loads of the same model on the same server have been watched from start to finish. The lap closes only when the server reports the model ready. Connections that need a key keep showing `Working`.
- **Memory and resume**: Each new Hermes child uses a stable, separate HOME for its project and canonical agent name. Standard resume checks the saved HOME pin and exact native session ID, then reuses that HOME. Old shared-HOME pins stop with `native_resume_legacy_profile`; old data and pins are not migrated automatically. Checks using the real CLI with a synthetic provider confirmed native storage, restoration with the same HOME / ID, and separation between children. Resume does not reinject the latest memory into the initial system prompt. End-to-end checks with real providers and the full Mail workflow remain incomplete. Resuming conversation history and verifying memory isolation and restoration are separate checks.
