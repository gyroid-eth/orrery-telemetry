### Muse 通知 webhook の `X-Event-Type` 修正と `MuseKnock` 設定手順の追記

- `dot_notify.py` が送る `X-Event-Type` ヘッダを `orrery-mail-received` に変更し、`MuseKnock` の形式検査（`.` を含めると `http_400` で拒否）に通るようにしました。JSON 本文の `event` フィールドは互換性維持のため `orrery.mail.received` のままです。
- `docs/muse-connector.md` と `docs/muse-connector.en.md` に、個人情報を除いた `MuseKnock` リアルタイム Push の最短セットアップ手順と `notify_webhook.last_error` の主な値・対処を追加しました。
