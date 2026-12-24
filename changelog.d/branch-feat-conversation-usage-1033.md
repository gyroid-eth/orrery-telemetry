### Added
- `GET /api/agents/<name>/history-binding` の応答に、1 人分の会話の要求回数・入力 token の累計（`usage`）と、子起動時の `efficient-file-io` 設定（`efficient_file_io`）を追加しました。名簿（`/api/agents`）には追加せず、要求された時だけ読みます。読めない時や未対応 harness（Hermes・Antigravity）は `0` ではなく `null` と理由コードを返します。
