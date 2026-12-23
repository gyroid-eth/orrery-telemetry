### Fixed
- Hermes の失敗した回（`display_kind="failed_turn"` で `finish_reason` が付かない境界行）が正常終了と誤読されて親に通知されない不具合を修正しました。`display_metadata` に失敗情報がある時だけ通知し、ユーザー中断（空の metadata）は通知しません。
- 導入済み Hermes が道具の後に API 失敗で止まり `tool` 行で終わる場合も、画面が入力待ちになった後に「理由不明で停止」として親に通知します。
- Hermes と Antigravity の利用上限停止も「API のエラー」ではなく「利用上限」（`usage_limit`）として分類します。一時的な 429・過負荷・未確認の billing エラーは「API のエラー」のままにします。
