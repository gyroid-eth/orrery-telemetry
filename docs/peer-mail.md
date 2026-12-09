# Peer Mail（マシン間 mTLS メール配送）

> [English version](./peer-mail.en.md)

2 台以上のマシン上で稼働する ORRERY Mail インスタンス間を **相互 TLS（mTLS）＋証明書 SHA-256 ピン留め** で結び、すべてのエージェント（Claude、バインドプロキシ子 Claude、Codex、Antigravity / Gemini）が通常の `send_message` / `fetch_inbox` / `reply_message` と通常の `.signal` 起床経路のままやり取りできる機能です。

---

## 1. 既定オフ（Default-OFF）と自動読み込み

ORRERY Mail は既定で Peer Mail が **オフ** であり、MCP ツール一覧・スキーマ・説明文・ローカル挙動は一切変わりません。

設定の解決順序は次のとおりです。

1. CLI フラグ `--peer-mail-config <FILE>`
2. 環境変数 `AGENTSTACK_MAIL_PEER_CONFIG`
   - `0` / `false` / `off`（大文字小文字不問）を指定すると、自動検出を含めて明示的に無効化されます。
3. 自動検出: Mail SQLite DB と同じディレクトリの `<db_dir>/peer-mail.json` が存在し、かつ JSON 内で `"enabled": true` が設定されている場合のみ自動で読み込みます。

---

## 2. mTLS 証明書の生成（`agentstack-peer-mail init-tls`）

共有 HMAC 鍵やエージェントごとの承認テーブル、DB 事前準備（`prepare-db`）は不要です。各マシンで ECDSA P-256 証明書（`serverAuth` と `clientAuth` の両方の EKU を付与、秘密鍵は `0600`）を 1 組だけ生成し、公開証明書（`.pem`）と SHA-256 フィンガープリントを相互に交換します。

```bash
agentstack-peer-mail init-tls \
  --cert ~/.agentstack/mail/peer-tls/peer.pem \
  --key ~/.agentstack/mail/peer-tls/peer.key \
  --bind-ip 127.0.0.1 \
  --days 90 \
  --common-name peer-mail-machine-a
```

出力 JSON の `cert_sha256` を相手マシンの `peer-mail.json` に設定します（省略時は `ca_cert_path` から自動計算されます）。

---

## 3. `peer-mail.json` の最小構成

`<db_dir>/peer-mail.json`（例: `~/.agentstack/mail/peer-mail.json`）に配置します。ワイルドカード（`0.0.0.0` / `::`）へのバインドは拒否されます。

```json
{
  "enabled": true,
  "self_label": "machine-a",
  "bind_ip": "127.0.0.1",
  "https_port": 18766,
  "tls_cert_path": "./peer-tls/peer.pem",
  "tls_key_path": "./peer-tls/peer.key",
  "peers": {
    "machine-b": {
      "base_url": "https://127.0.0.1:18767",
      "ca_cert_path": "./peer-tls/machine-b.pem",
      "cert_sha256": "<machine-b の 64 桁 hex SHA-256>"
    }
  }
}
```

- 公開 HTTPS エンドポイントは **`POST /v1/deliver`** の 1 本のみです。
- 受信時はクライアント証明書の DER SHA-256 を設定済み `peers` と照合して送信元マシン（`peer_label`）を厳密に特定します（未登録証明書は拒否 / HTTP 403 `NOT_AUTHORIZED`）。
- 再送重複排除は Mail DB 内に自動作成される単一テーブル `peer_deliveries(peer_label, delivery_id, local_message_id, created_at)` のみで行います。

---

## 4. エージェントからの利用方法

追加のツールや特別な引数は不要です。

- **送信**: 通常の `send_message` で `to: ["Beta@machine-b"]`（または `["@Beta@machine-b"]`）を指定します。
  - `label` が設定済み `peers` に含まれる場合のみリモート配送され、それ以外の `Name@other-project` は既存のローカルプロジェクト修飾ルーティングにそのまま流れます。
- **受信・起床**: 受信側では通常の `messages` / `message_recipients` に書き込まれ、送信者はシャドウ行 `Alpha@machine-a`（`program="peer-mail"`、`broadcast` とダッシュボードのローカルエージェント一覧からは除外）として記録されます。通知が有効なら通常の `.signal` ファイルが生成され、通常の `fetch_inbox` で読めます。
- **返信**:
  - `reply_message(message_id=...)` は元送信者 `Alpha@machine-a` を自動でリモート配送します。
  - `reply_message` を持たないバインドプロキシ経由のエージェント（子 Claude / Codex / Antigravity）は、通常の `send_message(to=["Alpha@machine-a"], thread_id=..., ...)` でそのまま返信できます。
- **別マシンへの配送結果**。手元への配送を先に済ませ、別マシンへは並行して送信します。同じマシンの宛先へは順に 1 件ずつ送り、リモート配送全体の待ち時間は最大 5 秒です。POST 前の一時的な接続エラーは、残り時間があれば同じ `delivery_id` で 1 回再試行します。接続できなければ、そのマシンの残りの宛先にも `PEER_UNREACHABLE` を返します。期限までに POST を開始できなかった宛先は `PEER_DELIVERY_NOT_SENT` になります。POST 後に受領を確認できなければ `PEER_DELIVERY_UNCONFIRMED` を返します。相手に届いている可能性があるため、この状態では再送案内を出しません。存在しない宛先は `RECIPIENT_NOT_FOUND`、引退済み宛先は `AGENT_RETIRED` を返します。

---

## 5. macOS → WSL2（NAT 越し）の常時 SSH トンネル例

WSL2 NAT 環境など直接到達できない対向マシンへは、macOS 側の `LaunchAgent` でポート転送を常駐させます（`~/Library/LaunchAgents/org.orrery.peer-mail-tunnel.plist`）。

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>org.orrery.peer-mail-tunnel</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/ssh</string>
    <string>-N</string>
    <string>-o</string><string>ExitOnForwardFailure=yes</string>
    <string>-o</string><string>ServerAliveInterval=15</string>
    <string>-o</string><string>ServerAliveCountMax=3</string>
    <string>-L</string><string>127.0.0.1:18767:127.0.0.1:18767</string>
    <string>-R</string><string>127.0.0.1:18766:127.0.0.1:18766</string>
    <string>&lt;remote-ssh-host&gt;</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>ThrottleInterval</key>
  <integer>5</integer>
</dict>
</plist>
```

---

## 6. 隔離ループバック検証ハーネス

稼働中の `~/.agentstack` やライブポート（`8765` / `8770` / `8791`）に一切触れず、一時ディレクトリ上で 2 台の隔離 Mail サーバーを起動して送受信・`.signal`・返信を一貫検証できます。

```bash
./scripts/peer-mail-isolated-pair.sh self-test-loopback
```

---

## 7. 既知の制限

別のコンピューターの Reader では、16 MiB を超える PDF・動画は開けません。
