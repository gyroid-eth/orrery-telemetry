# ORRERY Telemetry

[日本語](README.md)

ORRERY Telemetry runs the installer, agent state and history, and ORRERY Mail.
Start with the ORRERY cockpit in your browser. [Quick start and guides](https://github.com/gyroid-eth/orrery/blob/master/README.en.md#get-started)

- [Install and use Telemetry on its own](https://github.com/gyroid-eth/orrery/blob/master/docs/en/getting-started.md)
- [Developer documentation](docs/README.en.md) · [Dashboard API](docs/api.en.md)
- [Build, test, and contribute](CONTRIBUTING.md) · [Changelog](CHANGELOG.md)
- [License](LICENSE) · [Third-party components and bundled Mail provenance](docs/third-party.md)

## Claude Code context bar and USAGE

Point Claude Code's `statusLine` at the bundled helper with one line to show the context bar in the ORRERY dashboard and on the phone, plus the 5h and 7d USAGE windows. The helper is optional.

Add this to `~/.claude/settings.json`:

```json
"statusLine": {"type": "command", "command": "python3 ~/.agentstack/dashboard/claude_quota_observe.py"}
```

If you installed elsewhere (`AGENTSTACK_HOME`), point at that install's `dashboard/claude_quota_observe.py`. The same line works on macOS and WSL. If you already use your own statusLine, wrap its command with `claude_quota_observe.py --exec` to keep its output unchanged. The context bar reads Claude's JSON when the conversation binding is verified. If the JSON value is unavailable, it uses `ctx: N% used` when present in the pane.
