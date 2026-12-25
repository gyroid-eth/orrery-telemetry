# ORRERY ChatGPT MCP（読み取り専用・任意導入）

このページは ORRERY の文書に移りました。[ORRERY でこのガイドを読む](https://github.com/gyroid-eth/orrery/blob/master/docs/chatgpt-mcp.md)。

読み取りアダプターが対応する API 世代は、[`SUPPORTED_APIS`](src/orrery_chatgpt_mcp/model.py) にあります。

Dashboard を更新する前に、同梱 MCP アダプターを先に更新し、再起動してください。旧アダプターは、対応していない新しい API 世代に接続すると、一覧の読み取りも停止します。

<a id="互換性と公開範囲"></a><a id="公開するfield"></a><a id="手動起動"></a><a id="secure-mcp-tunnelの設定"></a>
<a id="接続先での実証"></a><a id="テストと検証範囲"></a>

一覧と個別取得に、各エージェントの担当と、それを書いた時刻を足すには、`ORRERY_MCP_ENABLE_ROLE=1` を付けて起動します。既定では返しません。担当の文には仕事の中身が書かれる事があるので、接続できる人に見せてよいかを先に確かめてください。

- `role`: 担当（40字まで）。手元のパスに見える所から後ろは `[path]` に置き換えます。URL も置き換わります。
- `role_updated_at`: 担当を書いた時刻（Unix 秒）。時刻を残す前に書かれた担当では `null` です。

グループと仕事の説明は、この設定でも返しません。

従来の Mail（project scope と instance scope）に送る場合は、[専用登録を使う送信アダプターの手順](BUNDLED_MESSAGES.md)を参照してください。

登録した起動を ChatGPT から確かめ、依頼として残す場合は、[登録した起動を確かめる手順](BUNDLED_LAUNCHES.md)を参照してください。この版では、残した依頼は10分で期限切れになるだけで、エージェントは起動しません。

OpenAI dots を司令塔にした Mail 連携の手動導入は [dot 司令塔ガイド](../../docs/dot-commander.md) を参照してください。

Meta Muse の Custom Connector 連携の手動導入は [Meta Muse 連携ガイド](../../docs/muse-connector.md) を参照してください。

PC と一緒に自動で起動するには、手で起動できるのを確かめて止めた後、同じ環境変数の端末で `python3 -m orrery_chatgpt_mcp.autostart on chatgpt` を実行します（dot と Muse は `on dot`）。止めて外すのは `off`、状態は `status` です。[動作の詳細](../../docs/muse-connector.md#pc-と一緒に自動で起動するmacoslinuxwsl2)
