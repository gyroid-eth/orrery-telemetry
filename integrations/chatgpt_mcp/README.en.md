# Optional ORRERY MCP adapter (read only)

This guide moved to the ORRERY documentation. [Read this guide in ORRERY](https://github.com/gyroid-eth/orrery/blob/master/docs/en/chatgpt-mcp.md).

The API generations the read-only adapter supports are listed in [`SUPPORTED_APIS`](src/orrery_chatgpt_mcp/model.py).

Before upgrading the Dashboard, update and restart the bundled MCP adapter. An older adapter stops even read-only roster access on a newer API generation it does not support.

<a id="compatibility-and-exposed-scope"></a><a id="public-fields"></a><a id="manual-operation"></a><a id="secure-mcp-tunnel-configuration"></a>
<a id="prove-the-connected-endpoint-is-read-only"></a><a id="tests-and-verification-boundaries"></a>

To add each agent's role and the time it was written to the list and to single lookups, start the adapter with `ORRERY_MCP_ENABLE_ROLE=1`. They are not returned by default. A role may describe the work itself, so first check that everyone who can connect may see it.

- `role`: the role, up to 40 characters. From where a local path seems to start, the rest is replaced with `[path]`. URLs are replaced too.
- `role_updated_at`: when the role was written (Unix seconds). It is `null` for a role written before this time was kept.

The group and the task description are not returned even with this setting.

To send to bundled Mail in project or instance scope, see [Send MCP instructions to bundled ORRERY Mail](BUNDLED_MESSAGES.en.md).

To let ChatGPT check a registered launch and record it as a request, see [Check a registered launch over MCP](BUNDLED_LAUNCHES.en.md). In this version a recorded request only expires after ten minutes; no agent is started.

For manual setup of OpenAI dot integration, see the [dot commander guide](../../docs/dot-commander.en.md).

For manual setup of Meta Muse Custom Connector integration, see the [Meta Muse integration guide](../../docs/muse-connector.en.md).

To start the adapter with the computer, check that it works by hand, stop it, then run `python3 -m orrery_chatgpt_mcp.autostart on chatgpt` in a shell with the same environment variables (`on dot` for dot and Muse). `off` stops and removes it; `status` shows it. [How it behaves](../../docs/muse-connector.en.md#start-with-the-computer-macos-linux-and-wsl2)
