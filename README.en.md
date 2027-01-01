<div align="center">

# ORRERY Telemetry

**The local observation engine, ORRERY Mail server, and multi-harness launcher behind ORRERY.**

This repository provides the core local backend for ORRERY: agent state and history tracking,<br>
autonomous inter-agent messaging (**ORRERY Mail**), the mobile relay, and the installer.

[日本語](README.md) · [ORRERY Cockpit](https://github.com/gyroid-eth/orrery) · [Quick start](https://github.com/gyroid-eth/orrery/blob/master/README.en.md#get-started) · [Dashboard API](docs/api.en.md) · [Developer docs](docs/README.en.md) · [Changelog](CHANGELOG.md)

</div>

<br>

> **New to ORRERY?**
> For installation and day-to-day use, start with the main browser cockpit repository [**gyroid-eth/orrery**](https://github.com/gyroid-eth/orrery)—its one-line installer sets up both the Cockpit and Telemetry together.
> → [**Quick start and guides (ORRERY README)**](https://github.com/gyroid-eth/orrery/blob/master/README.en.md#get-started)

> **Updating an existing installation: switching from project scope to instance scope**
> A new ORRERY Mail installation starts in **instance scope** (new), so no cutover is needed. Existing **project scope** (legacy) installations stay unchanged by normal installs and updates. Switch them only with [`agentstack-cutover`](docs/instance-scope-cutover.en.md) (`agentstack-scope-migrate plan` is read-only inspection).

---

## What this repository does

ORRERY spans two repositories. [`gyroid-eth/orrery`](https://github.com/gyroid-eth/orrery) delivers the browser **cockpit**; **ORRERY Telemetry** runs the local runtime and observation stack underneath.

![The cockpit and Telemetry are two views of the same agents](https://raw.githubusercontent.com/gyroid-eth/orrery/master/docs/images/cockpit_telemetry_relation.svg)

| Component | Responsibility | Default bind |
| --- | --- | --- |
| **Dashboard & API** | Observes live agent state, history, lineage graphs, usage windows, and context bars, serving the local HTTP API consumed by Cockpit and CLI tools | `127.0.0.1:8770` |
| **ORRERY Mail** | Local MCP server for direct agent-to-agent requests, reports, wake notifications, and file reservations to prevent edit collisions | loopback (default `127.0.0.1:18765`, `/mcp`) |
| **Multi-harness Launcher & Hooks** | Unified launch, restart, permission switching, session resume, and mid-conversation model/speed switching across Claude Code, Codex, Gemini (Antigravity), dsh, and Hermes | Local `tmux` |
| **Mobile Relay** | Serves the phone/tablet web view (home, Activity, Worktrees, Settings, usage rings) and relays live snapshots and mid-turn Steer instructions privately over Tailscale | `127.0.0.1:8781` (optional Tailscale Serve) |
| **Installer & Diagnostics** | Cross-platform setup (`scripts/install.sh`), health diagnostics (`agentstack-doctor`), and self-checks (`agentstack-selftest`) for macOS, Ubuntu, and WSL2 | Local CLI |

---

## Repository layout

| Directory | Responsibility |
| --- | --- |
| `dashboard/` | Local HTTP API, Dashboard UI, and Mobile Relay (`8770` / `8781`) |
| `packages/agentstack_mail/` | Bundled ORRERY Mail server and CLI (default `18765`) |
| `hooks/` | Launchers and event hooks for Claude Code, Codex, Gemini (Antigravity), dsh, and Hermes |
| `scripts/` | `install.sh`, update, preflight, and diagnostic scripts (`doctor.sh`, `selftest.py`, etc.) |
| `bin/` | User CLIs including `agentstack-mailctl`, `agentstack-mobile`, `agentstack-peer-mail`, `agentstack-resume`, `orrery-find`, and `agent-start` |
| `tests/` | Isolated pytest regression suites (see [CONTRIBUTING.md](CONTRIBUTING.md) for how to run them) |

---

## Where to go next

| Goal | Link |
| --- | --- |
| **Start using ORRERY end to end** (recommended) | [Quick start and guides (ORRERY README)](https://github.com/gyroid-eth/orrery/blob/master/README.en.md#get-started) |
| **Install and use Telemetry standalone** | [Install and use Telemetry on its own](https://github.com/gyroid-eth/orrery/blob/master/docs/en/getting-started.md) |
| **Explore the HTTP API, hooks, Peer Mail, and log search** | [Developer documentation](docs/README.en.md) · [Dashboard API reference](docs/api.en.md) · [Hooks & helpers (including `orrery-find`)](docs/hooks.en.md) · [Peer Mail (including mail-only mode)](docs/peer-mail.en.md) |
| **Connect an external AI commander** (opt-in) | [OpenAI dot integration (dot commander)](docs/dot-commander.en.md) · [Meta Muse integration (Custom Connector)](docs/muse-connector.en.md) |
| **Build, run tests, and contribute** | [Build, test, and contribute (CONTRIBUTING)](CONTRIBUTING.md) · [Changelog](CHANGELOG.md) |
| **Check licensing and bundled Mail provenance** | [License](LICENSE) · [Third-party components and bundled Mail provenance](docs/third-party.md) |

---

## License

ORRERY Telemetry is released under the **Apache License 2.0 with the "Commons Clause" License Condition v1.0** ([LICENSE](LICENSE)). It is source-available, not open source in the OSI sense.

- **Allowed without permission**: use it (including for work), change it, port it, fork it, distribute it free of charge, and build plug-ins or services.
- **Permission required (selling)**: selling the software, or a product or service whose value derives entirely or substantially from the software (including paid hosting, paid support, or consulting).
- **No warranty**: the software is provided as is, without any express or implied warranty.

Earlier releases remain under the PolyForm Perimeter License 1.0.1. For permission to sell, contact the maintainer (gyroid) on GitHub.
