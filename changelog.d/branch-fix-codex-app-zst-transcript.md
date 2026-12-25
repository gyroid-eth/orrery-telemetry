### Codex 0.180 の圧縮済み記録（`rollout-*.jsonl.zst`）がある会話を retire しないようにした

`doctor-codex-app-integration --cleanup-orphan-bindings` と既存 binding の更新（`reconcile_bindings`・既存 binding のイベント判定）で、外部の `zstd` 依存を増やさずに `sessions` 配下の正規ファイル `rollout-*.jsonl.zst` があれば記録が残っているとみなします。新規の未確認セッションは引き続き平文の `.jsonl` で `Codex Desktop` を検証します。
