### Fixed
- Hermes と Antigravity の子エージェントが利用上限で止まった時も、親への停止通知を「API のエラー」ではなく「利用上限」（`usage_limit`）として分類するようにしました。一時的な 429・過負荷・未確認の billing エラーは引き続き「API のエラー」のままにし、Antigravity が画面に利用上限の選択欄（`quota_limit`）を出している間は二重通知を避けます。
