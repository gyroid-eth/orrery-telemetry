# ORRERY ChatGPT MCP（読み取り専用・任意導入）

このページは ORRERY の文書に移りました。[ORRERY でこのガイドを読む](https://github.com/gyroid-eth/orrery/blob/master/docs/chatgpt-mcp.md)。

読み取りアダプターは legacy の API 37–50、52、53、55–84 と fresh の API 34–50、52、53、55–84 に対応します。

Dashboard を API 84 に更新する前に、同梱 MCP アダプターを先に更新し、再起動してください。API 83 までの旧アダプターは API 84 に接続すると、一覧の読み取りも停止します。

<a id="互換性と公開範囲"></a><a id="公開するfield"></a><a id="手動起動"></a><a id="secure-mcp-tunnelの設定"></a>
<a id="接続先での実証"></a><a id="テストと検証範囲"></a>

試験用fresh Mailへの追加指示は、別入口の[第2段階アダプター](FRESH_MESSAGES.md)で明示的に有効化できます。通常の入口は引き続き読み取り専用です。

従来の Mail（project scope と instance scope）に送る場合は、[専用登録を使う送信アダプターの手順](BUNDLED_MESSAGES.md)を参照してください。

OpenAI dots を司令塔にした Mail 連携の手動導入は [dot 司令塔ガイド](../../docs/dot-commander.md) を参照してください。

Meta Muse の Custom Connector 連携の手動導入は [Meta Muse 連携ガイド](../../docs/muse-connector.md) を参照してください。
