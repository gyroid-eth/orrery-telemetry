### オプトイン隔離 Peer Mail の HTTPS 配送・`.signal` 自動起床・最小 CLI と検証ランブックを追加

既定オフのまま既存ローカル ORRERY Mail（ツール一覧・スキーマ・テーブル・`fetch_inbox`/`since_id`・稼働中サービス）を変更せず、明示的オプトイン（`--peer-mail-config`）で 2 台の `instance` スコープ ORRERY Mail 間を結ぶ最小構成の Peer Mail 基盤と公開ドキュメントを追加しました。

- **双方向認証付き HTTPS 直接 push と DB/インスタンス拘束**: 明示的非ワイルドカード IP にバインドする TLS 1.2+ リスナー（ECDSA P-256 IP-SAN 証明書 SHA-256 ピン留め・ワーカー単位のハンドシェイクタイムアウト）上で単一現行 HMAC-SHA-256 鍵と 120 秒リプレイ防止を検証し、通常 Mail と同一の DB・`instance_id` に拘束したうえで `address-confirm`・`push`・`receipt` を処理します。
- **既存 ORRERY Mail `.signal` 経路による自動起床**: 受信承認（`contact_policy=open`）と分離した自動起床承認（`approve-wake`）により、承認済みリモート受信時に件名・本文を含まないメタデータ専用 `.signal` ファイル（`peer_<id>.signal`）を原子的に出力し、失効（`revoke`）時に保留中シグナルを即時削除します。
- **最小オペレーター CLI・隔離 1 ペア検証スクリプト・日英ドキュメント**: `agentstack-peer-mail`（`prepare-db`・`init-tls`・`pair-register`・`approve-receive`・`approve-wake`・`status`・`revoke`）、安全ガード付き 1 ペア検証スクリプト `scripts/peer-mail-isolated-pair.sh`（重複送信・未承認宛先・受信側再起動・失効を検証する `self-test-loopback` 含む）、および日英リファレンス（`docs/peer-mail.md`・`docs/peer-mail.en.md`）を追加しました。
