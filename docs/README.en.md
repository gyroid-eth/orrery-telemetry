# ORRERY Telemetry Developer Documentation

[日本語](README.md) · [Telemetry README](../README.en.md) · [ORRERY User Guides](https://github.com/gyroid-eth/orrery/blob/master/docs/en/README.md) · [Contributing](../CONTRIBUTING.md) · [Changelog](../CHANGELOG.md)

> **New to ORRERY?** End-user setup, daily workflow guides, and mobile access live in the [ORRERY user guides](https://github.com/gyroid-eth/orrery/blob/master/docs/en/README.md). This index covers **ORRERY Telemetry’s internal APIs, runtime contracts, hooks, and architecture notes**.

---

## Start Here: Active Reference (APIs & Runtime Contracts)

The active specifications and contracts to consult first when developing, integrating, or debugging Telemetry.

| Document | Covers |
| --- | --- |
| [Remove old generations](cleanup-generations.en.md) | Inspect and remove managed harnesses and Mail candidates |
| [API reference](api.en.md) | Dashboard HTTP API (`8770`) endpoints, response contracts, and API generation bump rules |
| [Hooks and operational helpers](hooks.en.md) | Harness hooks, launchers, and operational helper scripts |
| [ORRERY Mail extraction](agentstack-mail.en.md) | Bundled ORRERY Mail service (`18765`) architecture, `instance scope` (new) vs. `project scope` (legacy), and operation contract |
| [Switch from project scope to instance scope](instance-scope-cutover.en.md) | User and resumable agent runbook for switching legacy `project scope` installs to `instance scope` with `agentstack-cutover` |
| [Peer Mail (ORRERY Mail between computers)](peer-mail.en.md) | Connecting two computers with `agentstack-peer-mail pair` and `join` and sending mail between them, and the reference for mTLS with SHA-256 certificate pinning |
| [OpenAI dot integration (dot commander)](dot-commander.en.md) | Opt-in OpenAI dots integration with ORRERY Mail: `scope_policy`, staged manual setup, teardown, and known limitations |
| [Meta Muse integration (Custom Connector)](muse-connector.en.md) | Opt-in Meta Muse integration with ORRERY Mail via Custom Connector (Bearer `/mcp` + public HTTPS tunnel), setup, and teardown |
| [ローカル HTTP の信頼境界 (Japanese)](local-http-security.md) | Local HTTP loopback binding, authentication, and trust boundaries |
| [Shared boundary for tmux consumers](runtime-tmux.en.md) | Shared boundary between `tmux` sessions and telemetry consumers |
| [Canonical bindings and notifications for deterministic daemons](daemon-agents.en.md) | Deterministic daemon registration bindings and notification contracts |
| [Native catalog and effort capabilities](managed-catalog.en.md) | Native model catalog, effort controls, and [OpenCode Go connection and usage](managed-catalog.en.md#current-combinations) |
| [Native context and helper models](native-capabilities.md) | Native context tracking and helper model behavior |
| [Embedded interaction notifications](embedded-tour-events.md) | Event notification contract for the embedded first-run tour |

---

## Architecture, Design & Provenance

Background architecture notes, provider/platform design decisions, and third-party provenance.

### Design & Provenance
- [Design language](design.en.md) — Visual tokens, typography, and UI principles for the Telemetry dashboard
- [第三者コンポーネント (Japanese)](third-party.md) — Provenance and licenses for bundled ORRERY Mail and third-party components

### ORRERY Mail Design Notes
- [ORRERY Mail claim and enrollment design](agentstack-mail-claim-enrollment-design.en.md) — Agent claim and enrollment protocol design
- [ORRERY Mail performance gate design](agentstack-mail-performance-gate.en.md) — Performance regression gates and measurement criteria
- [Replacing the ORRERY Mail build: design note](agentstack-mail-update-design.en.md) — Preparing a new Mail build online and swapping across a brief stop/start

### Harness & Platform Design
- [dsh の標準 CLI 起動 (Japanese)](dsh-thin.md) — Standard CLI launch path for `dsh`
- [DeepSeek の表示と残高 (Japanese)](dsh-stage-a.md) — DeepSeek balance and model display design
- [Codex plugin 導入処理の再利用 (Japanese)](codex-plugin-lifecycle.md) — Reusing the Codex plugin installation lifecycle
- [Native Windows launch boundary](windows-spawn.en.md) — Launch boundary for native Windows environments
- [Windows Codex child launcher (PR1)](windows-codex-launcher.en.md) — Native Windows Codex child launcher design

---

## Migration Plans & Legacy Guide URLs

<details>
<summary>Migration and acceptance plans (14 internal history docs)</summary>

Internal rollout plans, low-level preflight reference, and acceptance contracts from the `project scope` (legacy) → `instance scope` (new) transition and isolated global testing. For the standard cutover procedure, see [Switch from project scope to instance scope](instance-scope-cutover.en.md) above.

- [Project removal contract and migration plan (PR1)](project-removal-plan.en.md)
- [Preflight and low-level scope migration reference](scope-migration-preflight.en.md)
- [Switch to an empty Mail instance (in preparation)](fresh-global-update.en.md)
- [Candidate migration of Mail and delivery state](namespace-state-migration.en.md)
- [Absolute reservation candidate (PR2)](absolute-reservations.en.md)
- [Global server S1 / S2a preparation](global-server.en.md)
- [Isolated global messages and notifications (S2b)](global-messages.en.md)
- [Isolated global reservations and contact welcome (S2c)](global-reservations.en.md)
- [Global runtime client PR4a preparation](global-runtime-client.en.md)
- [Isolated global client launch and delivery](global-delivery-client.en.md)
- [Preparing global child clients and resume](global-child-client.en.md)
- [global 子 client の契約表 (Japanese)](global-child-client-contract.md)
- [R2-Tb v3: 起動・終了 lifecycle と red fixture (Japanese)](r2-tb-lifecycle-plan-v3.md)
- [Storage-origin B1 (unpublished)](storage-origin-b1.en.md)

</details>

<details>
<summary>Previous guide URLs (moved to ORRERY · 18 redirect stubs)</summary>

These end-user guides moved to `gyroid-eth/orrery`. Each file redirects to its canonical page.

- [Update and recover ORRERY Mail](agentstack-mail-update.en.md)
- [Use Gemini](antigravity.en.md)
- [Connect Codex App](codex-app.en.md)
- [View and control the screen](computer-use.en.md)
- [Telemetry settings](configuration.en.md)
- [Inspect status and history in Telemetry](dashboard.en.md)
- [Delegate work to agents](delegation.en.md)
- [Get started with Telemetry on its own](getting-started.en.md)
- [Migrate ORRERY instructions](instruction-migration.en.md)
- [Install, update, or remove Telemetry on its own](install.en.md)
- [Start and resume agents](launchers.en.md)
- [Read and send prompts from a phone](mobile.en.md)
- [Set up OpenCode Go, DeepSeek, and local LLMs](native-setup.en.md)
- [Use ORRERY with Obsidian](obsidian.en.md)
- [Set up persistent agents](persistent-agents.en.md)
- [Troubleshoot Telemetry](troubleshooting.en.md)
- [Try the native Windows development launcher](windows-local.en.md)
- [Store an API key in the WSL keyring](wsl-keyring.en.md)

</details>
