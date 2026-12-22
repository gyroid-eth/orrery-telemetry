### `_listener_mail_db()` を共通化し、ポート未指定時の `8765` 推測フォールバックを削除

`dashboard/server.py` と `dashboard/graph_data.py` に重複していた `_listener_mail_db()` を 1 つにまとめ、`AGENTSTACK_MCP_URL` にポート番号がない場合は `8765` を推測せず空文字を返すようにしました。`http://127.0.0.1:8765/mcp` のように明示されたポートや衝突ガードはそのまま維持します。
