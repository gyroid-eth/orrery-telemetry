### `ORRERY_MCP_DISABLE_EVENTS=1` 向けに汎用着信通知 Webhook 送信口を追加しました

Meta Muse などの MCP Events webhook 非対応クライアント向けに、`ORRERY_MCP_NOTIFY_WEBHOOK_URL` と `ORRERY_MCP_NOTIFY_WEBHOOK_TOKEN_FILE` を両方指定したときだけ有効になる opt-in の Bearer Webhook 送信口を追加しました。`scope_policy` 適用済みの `outbox_records` から本文を含まない着信メタデータだけを SSRF 防御付きで非同期配送し、`dot_server pause` による即時遮断や 20 件/分の上限・有限リトライを備えます。既定では無効であり、既存の dot / muse の動作は変わりません。
