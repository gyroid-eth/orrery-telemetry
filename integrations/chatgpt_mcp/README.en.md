# Optional ORRERY MCP adapter (read only)

This guide moved to the ORRERY documentation. [Read this guide in ORRERY](https://github.com/gyroid-eth/orrery/blob/master/docs/en/chatgpt-mcp.md).

The read-only adapter supports legacy API generations 37–50, 52, 53 and 55–85, and fresh generations 34–50, 52, 53 and 55–85.

Before upgrading the Dashboard to API 85, update and restart the bundled MCP adapter. Older adapters that only support up to API 84 stop even read-only roster access on API 85.

<a id="compatibility-and-exposed-scope"></a><a id="public-fields"></a><a id="manual-operation"></a><a id="secure-mcp-tunnel-configuration"></a>
<a id="prove-the-connected-endpoint-is-read-only"></a><a id="tests-and-verification-boundaries"></a>

For instructions to a test fresh Mail instance, see the separate [phase-two adapter](FRESH_MESSAGES.en.md). The original entrypoint remains read-only.

To send to bundled Mail in project or instance scope, see [Send MCP instructions to bundled ORRERY Mail](BUNDLED_MESSAGES.en.md).

For manual setup of OpenAI dot integration, see the [dot commander guide](../../docs/dot-commander.en.md).

For manual setup of Meta Muse Custom Connector integration, see the [Meta Muse integration guide](../../docs/muse-connector.en.md).
