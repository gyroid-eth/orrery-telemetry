<a id="peer-mailマシン間-mtls-メール配送"></a>

# Peer Mail（コンピューター間 mTLS メール配送）

> [English version](./peer-mail.en.md)

2 台以上のコンピューターで動く ORRERY Mail を **相互 TLS（mTLS）＋証明書 SHA-256 ピン留め** で結ぶ機能です。つなぐと、ORRERY で起こせるすべての harness（Claude Code・Codex・Antigravity・dsh・Hermes）のエージェントが、通常の `send_message` の宛先に `名前@ラベル` と書くだけで、別のコンピューターのエージェントへ Mail を送れます。受け取りも返信も通常の `fetch_inbox` / `reply_message` です。ラベルは、相手のコンピューターに自分で付ける名前です。

- [2 台をつなぐ](#connect)：用意するものから、届いたことの確認まで、上から順に進みます。
- [仕様](#spec)：設定の解決順、endpoint、照合、重複排除、検証ハーネス、機能ごとに要る更新、制限です。

---

<a id="connect"></a>

## 2 台をつなぐ

この手順は、Mac（ラベル `mac`）と WSL2（ラベル `wsl`）を SSH トンネルでつなぐ例で書いています。同じ LAN や Tailscale でつなぐ場合は、IP を読み替えてください。

installer にも cockpit にも、相手のコンピューターを登録する操作はありません。証明書を作り、`peer-mail.json` を手で置きます。

### 用意するもの

- 両方のコンピューターに ORRERY が入り、ORRERY Mail が動いていること。両方とも新しい版にそろえてください（[稼働中の ORRERY Mail を更新する](agentstack-mail-update.md)）。
- 2 台の間でお互いの TCP port に届く経路（次の手順 1 で選びます）。

確かめ方：両方で次を実行し、`ORRERY Mail running` と出ることを確かめます。

```bash
~/.agentstack/bin/agentstack-mailctl status
```

証明書を作る `agentstack-peer-mail` は、`PATH` ではなく ORRERY Mail の Python 環境の中にあります。以下の手順で使うので、両方のコンピューターで場所を変数に入れておきます（端末を開き直したら、もう一度実行します）。

```bash
MAIL_BIN="$(. ~/.agentstack/env.sh && dirname "$AGENTSTACK_MAIL_ENROLL_BIN")"
"$MAIL_BIN/agentstack-peer-mail" --help
```

確かめ方：`init-tls` を含む使い方が出れば進めます。

<a id="5-macos--wsl2nat-越しの常時-ssh-トンネル例"></a>

### 手順 1: 経路を決める

各コンピューターが待ち受ける IP と port を決めます。IP は数字で指定します（ホスト名は使えません）。

| 経路 | 各コンピューターの待ち受け IP（`bind_ip`） | 相手の接続先（`base_url`） |
| --- | --- | --- |
| 同じ LAN | そのコンピューターの LAN の IP | `https://<相手の LAN の IP>:<port>` |
| Tailscale | そのコンピューターの Tailscale の IP（`tailscale ip -4`） | `https://<相手の Tailscale の IP>:<port>` |
| SSH トンネル（WSL2 の NAT など、直接は届かないとき） | `127.0.0.1` | `https://127.0.0.1:<相手の port>` |

- LAN と Tailscale では、相手からその TCP port（例では `18766`）に届くようにします。firewall を使っている場合は開けてください。`0.0.0.0` や `::` では待ち受けできません。
- 証明書は IP に結び付きます。IP が変わったら、手順 2 から作り直します。

SSH トンネルを使う場合は、Mac から WSL2 へ `ssh` で入れる状態にしてから（その設定はこの文書の対象外です）、Mac で次を実行します。Mac の `18766` と WSL2 の `18767` が、お互いに届くようになります。このコマンドは、つないでいる間は動かし続けます。

```bash
ssh -N -o ExitOnForwardFailure=yes \
  -L 127.0.0.1:18767:127.0.0.1:18767 \
  -R 127.0.0.1:18766:127.0.0.1:18766 \
  <wsl-ssh-host>
```

確かめ方：Mac の別の端末で `lsof -nP -iTCP:18767 -sTCP:LISTEN` を実行し、`ssh` が出れば、トンネルは開いています。

<details>
<summary>macOS でトンネルを常駐させる（LaunchAgent）</summary>

`~/Library/LaunchAgents/org.orrery.peer-mail-tunnel.plist` を作ります。`<remote-ssh-host>` は、パスフレーズの入力なしで入れる接続先にしてください。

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

手で動かしている `ssh` を止めてから、読み込みます。

```bash
launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/org.orrery.peer-mail-tunnel.plist
```

確かめ方：上の `lsof` で `ssh` が出ることを確かめます。

</details>

### 手順 2: 各コンピューターで証明書を作る

`--bind-ip` には、手順 1 で決めた**そのコンピューターの**待ち受け IP を書きます。SSH トンネルの例では、両方とも `127.0.0.1` です。

```bash
"$MAIL_BIN/agentstack-peer-mail" init-tls \
  --cert ~/.agentstack/mail/peer-tls/peer.pem \
  --key ~/.agentstack/mail/peer-tls/peer.key \
  --bind-ip 127.0.0.1 \
  --days 90 \
  --common-name peer-mail-mac
```

- WSL2 では、`--common-name` を `peer-mail-wsl` にします。
- 有効期間は `--days`（省略時 90、最大 3650）です。期限が切れると届かなくなります。
- もう一度実行すると、証明書と鍵を上書きします。そのときは手順 3 の交換もやり直します。

確かめ方：`cert_sha256`（64 桁の指紋）を含む JSON が出ます。この値は手順 3 と 4 で使います。

### 手順 3: 公開証明書と指紋を交換する

相手に渡すのは公開証明書の `peer.pem` だけです。秘密鍵の `peer.key` は渡しません。受け取った側では、相手のラベルを file 名にして置きます。例では Mac から次を実行します。

```bash
scp ~/.agentstack/mail/peer-tls/peer.pem <wsl-ssh-host>:.agentstack/mail/peer-tls/mac.pem
scp <wsl-ssh-host>:.agentstack/mail/peer-tls/peer.pem ~/.agentstack/mail/peer-tls/wsl.pem
```

確かめ方：受け取った側で指紋を計算し、相手の手順 2 で出た `cert_sha256` と同じことを確かめます（WSL2 では `mac.pem`）。

```bash
openssl x509 -in ~/.agentstack/mail/peer-tls/wsl.pem -outform der | openssl dgst -sha256
```

### 手順 4: `peer-mail.json` を置く

両方のコンピューターで `~/.agentstack/mail/peer-mail.json` を作ります（Mail の database の場所を変えている場合は、database と同じフォルダー）。

Mac：

```json
{
  "enabled": true,
  "self_label": "mac",
  "bind_ip": "127.0.0.1",
  "https_port": 18766,
  "tls_cert_path": "./peer-tls/peer.pem",
  "tls_key_path": "./peer-tls/peer.key",
  "peers": {
    "wsl": {
      "base_url": "https://127.0.0.1:18767",
      "ca_cert_path": "./peer-tls/wsl.pem",
      "cert_sha256": "<WSL2 の手順 2 で出た 64 桁>"
    }
  }
}
```

WSL2：

```json
{
  "enabled": true,
  "self_label": "wsl",
  "bind_ip": "127.0.0.1",
  "https_port": 18767,
  "tls_cert_path": "./peer-tls/peer.pem",
  "tls_key_path": "./peer-tls/peer.key",
  "peers": {
    "mac": {
      "base_url": "https://127.0.0.1:18766",
      "ca_cert_path": "./peer-tls/mac.pem",
      "cert_sha256": "<Mac の手順 2 で出た 64 桁>"
    }
  }
}
```

- `self_label` と `peers` のラベルは、両方のコンピューターで同じ呼び名にそろえます。使えるのは英数字で始まる 64 文字以内の英数字・`_`・`.`・`-` です。
- `cert_sha256` は `:` を入れず 64 桁で書きます。省くと `ca_cert_path` の証明書から計算します。
- 3 台以上をつなぐときは、`peers` に相手を増やし、すべての組で証明書を交換します。

確かめ方：各コンピューターで次を実行し、`ok mac ['wsl']`（WSL2 では `ok wsl ['mac']`）と出ることを確かめます。JSON の誤りや file の置き忘れは、ここでエラーになります。

```bash
"$MAIL_BIN/python" -c 'import sys; from agentstack_mail.peer_mail import load_peer_mail_config as load; c = load(sys.argv[1]); print("ok", c.self_label, sorted(c.peers))' ~/.agentstack/mail/peer-mail.json
```

### 手順 5: 両方の ORRERY Mail を再起動する

再起動の間、そのコンピューターのすべてのエージェントの Mail が一時止まります。

```bash
~/.agentstack/bin/agentstack-mailctl restart
```

`bind_ip` がそのコンピューターに無い、port がほかで使われている、設定が誤っているといった場合は、ORRERY Mail が起動できません。そのときは `peer-mail.json` の `enabled` を `false` にして再起動し、`~/.agentstack/mail-service/runtime/agentstack-mail.log` で原因を確かめます。

確かめ方：両方を再起動した後、Mac で次を実行して `200` が出れば、経路・証明書・相手側の登録がそろっています。

```bash
curl -sS -o /dev/null -w '%{http_code}\n' \
  --cacert ~/.agentstack/mail/peer-tls/wsl.pem \
  --cert ~/.agentstack/mail/peer-tls/peer.pem \
  --key ~/.agentstack/mail/peer-tls/peer.key \
  https://127.0.0.1:18767/v1/agents
```

WSL2 でも、`mac.pem` と `https://127.0.0.1:18766/v1/agents` で同じように確かめます。

### 手順 6: Mail を送り、届いたことを確かめる

WSL2 にいるエージェントの名前を確かめ（例では `Beta`）、Mac のエージェントにこう頼みます。

> `Beta@wsl` に send_message で「届いたら返信して」と送って。

確かめ方：

- 送った側の `send_message` の結果に `"status": "Delivered"` と `"peer_label": "wsl"` が入ります。
- WSL2 の `Beta` は通常どおり通知で起こされ、差出人が `<Mac のエージェント名>@mac` の Mail を受け取ります。
- `Beta` が返信すると、Mac のエージェントに差出人 `Beta@wsl` で届きます。
- cockpit の **Agents** 一覧には、相手のコンピューターのエージェントもコンピューターごとに分かれて出ます（相手の cockpit のサーバーも動いている必要があります）。

### つながらないとき

| 出るもの | 見直すところ |
| --- | --- |
| `PEER_UNREACHABLE` | 相手が起動しているか、経路（トンネル・firewall・port）、相手の ORRERY Mail が動いているか |
| `RECIPIENT_NOT_FOUND` | 相手にその名前の現役のエージェントがいるか |
| 手順 5 の `curl` がエラー | 経路、`peer.pem` の交換、両方の `peer-mail.json`、証明書の期限と IP |

---

<a id="spec"></a>

## 仕様

<a id="1-既定オフdefault-offと自動読み込み"></a>

### 既定オフ（Default-OFF）と自動読み込み

ORRERY Mail は既定で Peer Mail が **オフ** であり、MCP ツール一覧・スキーマ・説明文・ローカル挙動は一切変わりません。

設定の解決順序は次のとおりです。

1. CLI フラグ `--peer-mail-config <FILE>`
2. 環境変数 `AGENTSTACK_MAIL_PEER_CONFIG`
   - `0` / `false` / `off`（大文字小文字不問）を指定すると、自動検出を含めて明示的に無効化されます。
3. 自動検出: Mail SQLite DB と同じディレクトリの `<db_dir>/peer-mail.json` が存在し、かつ JSON 内で `"enabled": true` が設定されている場合のみ自動で読み込みます。

<a id="2-mtls-証明書の生成agentstack-peer-mail-init-tls"></a>

### mTLS 証明書（`agentstack-peer-mail init-tls`）

共有 HMAC 鍵やエージェントごとの承認テーブル、DB 事前準備（`prepare-db`）は不要です。各コンピューターで ECDSA P-256 証明書（`serverAuth` と `clientAuth` の両方の EKU を付与、秘密鍵は `0600`）を 1 組だけ生成し、公開証明書（`.pem`）と SHA-256 フィンガープリントを相互に交換します。出力 JSON の `cert_sha256` を相手のコンピューターの `peer-mail.json` に設定します（省略時は `ca_cert_path` から自動計算されます）。証明書の SAN は `--bind-ip` の IP で、送る側は `base_url` の IP がこれと一致することを確かめます。

<a id="3-peer-mailjson-の最小構成"></a>

### `peer-mail.json` と endpoint

項目の例は[手順 4](#connect) にあります。`<db_dir>/peer-mail.json`（例: `~/.agentstack/mail/peer-mail.json`）に配置します。ワイルドカード（`0.0.0.0` / `::`）へのバインドは拒否されます。`base_url` は `https://<IP>:<port>` の形です。

- 公開 HTTPS エンドポイントは **`POST /v1/deliver`**（メール配送）、**`GET /v1/agents`**（エージェント一覧）、**`GET /v1/recipient`**（宛先確認）、**`GET/HEAD/POST /v1/relay/<tail>`**（Dashboard 中継）の 4 経路です。
- 受信時はクライアント証明書の DER SHA-256 を設定済み `peers` と照合して送信元のコンピューター（`peer_label`）を厳密に特定します。`peers` の証明書でつながらない証明書（または証明書なし）は TLS の handshake で切れ、HTTP の応答はありません。HTTP 403 `NOT_AUTHORIZED` になるのは、`peers` の証明書でつながったが SHA-256 が一致しない証明書だけです。
- 再送重複排除は Mail DB 内に自動作成される単一テーブル `peer_deliveries(peer_label, delivery_id, local_message_id, created_at)` のみで行います。

<a id="4-エージェントからの利用方法"></a>

### エージェントからの利用方法

追加のツールや特別な引数は不要です。

- **送信**: 通常の `send_message` で `to: ["Beta@wsl"]`（または `["@Beta@wsl"]`）を指定します。
  - `label` が設定済み `peers` に含まれる場合のみリモート配送され、それ以外の `Name@other-project` は既存のローカルプロジェクト修飾ルーティングにそのまま流れます。
- **受信・起床**: 受信側では通常の `messages` / `message_recipients` に書き込まれ、送信者はシャドウ行 `Alpha@mac`（`program="peer-mail"`、`broadcast` とダッシュボードのローカルエージェント一覧からは除外）として記録されます。通知が有効なら通常の `.signal` ファイルが生成され、通常の `fetch_inbox` で読めます。
- **返信**:
  - `reply_message(message_id=...)` は元送信者 `Alpha@mac` を自動でリモート配送します。直接接続のエージェントにも、バインドプロキシを使うエージェント（子 Claude / Codex / Antigravity / dsh / Hermes）にも `reply_message` があります。
  - 通常の `send_message(to=["Alpha@mac"], thread_id=..., ...)` でも返信できます（`reply_message` を公開しない決定的 daemon を含む）。
- **別のコンピューターへの配送結果**。手元への配送を先に済ませ、別のコンピューターへは並行して送信します。同じコンピューターの宛先へは順に 1 件ずつ送り、リモート配送全体の待ち時間は最大 5 秒です。POST 前の一時的な接続エラーは、残り時間があれば同じ `delivery_id` で 1 回再試行します。接続できなければ、そのコンピューターの残りの宛先にも `PEER_UNREACHABLE` を返します。期限までに POST を開始できなかった宛先は `PEER_DELIVERY_NOT_SENT` になります。POST 後に受領を確認できなければ `PEER_DELIVERY_UNCONFIRMED` を返します。相手に届いている可能性があるため、この状態では再送案内を出しません。存在しない宛先は `RECIPIENT_NOT_FOUND`、引退済み宛先は `AGENT_RETIRED` を返します。

<a id="6-隔離ループバック検証ハーネス"></a>

### 隔離ループバック検証ハーネス

稼働中の `~/.agentstack` やライブポート（`8765` / `8770` / `8791`）に一切触れず、一時ディレクトリ上で 2 台の隔離 Mail サーバーを起動して送受信・`.signal`・返信を一貫検証できます。ORRERY Telemetry のソースフォルダーで実行します。

```bash
./scripts/peer-mail-isolated-pair.sh self-test-loopback
```

<a id="7-別の機械の-agent-を操作する機能と要る更新"></a>
<a id="7-別のコンピューターの-agent-を操作する機能と要る更新"></a>

### 別のコンピューターの agent を操作する機能と、要る更新

次の機能は、相手のコンピューターの Mail がその中継を許している必要があります。両方のコンピューターの ORRERY Telemetry を、その機能が入った版に更新し、Mail を再起動してください（[稼働中の ORRERY Mail を更新する](agentstack-mail-update.md)）。相手が古いときは、右の列のとおりになります。

| 機能 | 更新が要るコンピューター | 相手が古いとき |
| --- | --- | --- |
| 別のコンピューターの agent を子の親にする（起動 API の `parent` に `名前@コンピューター`） | 子を起こすコンピューターと、親のコンピューターの Mail | 起動を断ります（`remote_parent_upgrade_required`） |
| 別のコンピューターの agent の role を変える | 両方 | 中継が断られ、role は変わりません |
| 別のコンピューターの agent を Exit する | 両方 | 今まで通り、別のコンピューターからは止められません。止めてよいかは agent のいるコンピューターが決め、スマホと同じ 1 回限りの許可を取ります |
| 別のコンピューターの端末へ Tab・Backspace・Ctrl-C・文字を送る。断ったときは理由を返す | agent のいるコンピューター | 矢印・Enter・Esc だけが届きます |
| 別のコンピューターの端末を見る側の大きさに合わせ、PageUp・PageDown・wheel で遡る | agent のいるコンピューターの ORRERY と Telemetry、見る側の ORRERY | 今まで通り、大きさは合わせず遡りのキーも送りません |
| ネットワーク図やスマホのグラフで、同じ別のコンピューターの 2 人を結ぶ線から Mail を開く | 両方 | その Mail は開けません |

<a id="8-既知の制限"></a>

### 既知の制限

別のコンピューターの Reader では、16 MiB を超える PDF・動画は開けません。
