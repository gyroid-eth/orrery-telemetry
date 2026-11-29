### Dashboard と ChatGPT の単一 Mail スコープ対応

Dashboard API は 62 になり、legacy の `/api/version` と `/api/agents` に `scope_mode` を返します。単一 Mail 台帳では、ChatGPT の読み取りツールが照合済みの Mail instance と agent ID でエージェントを取得できます。既存の成果物ログは移行元のルートを引き継げます。手動起動の ChatGPT アダプターは、telemetry 更新後に `serve` を再起動してください。
