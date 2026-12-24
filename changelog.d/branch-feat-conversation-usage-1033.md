### Added
- `GET /api/agents/<name>/history-binding?usage=1` を追加し、頼まれた時だけ 1 人分の会話の要求回数・キャッシュ込みの入力 token 累計（`usage`、内訳に `cache_read_tokens`・`cache_creation_tokens`）と `efficient_file_io` を返します。`?usage=1` なしの応答と名簿（`/api/agents`）は従来どおり変わりません。Claude・Codex・dsh・Hermes に対応し（Antigravity は `unsupported_harness`）、読めない時は `0` ではなく `null` と理由コードを返します。失敗した読み取りは控えません。
