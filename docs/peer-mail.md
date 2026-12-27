<a id="peer-mailマシン間-mtls-メール配送"></a>

# Peer Mail（コンピューター間 mTLS メール配送）

> [English version](./peer-mail.en.md)

2 台以上のコンピューターで動く ORRERY Mail を **相互 TLS（mTLS）＋証明書 SHA-256 ピン留め** で結ぶ機能です。つなぐと、ORRERY で起こせるすべての harness（Claude Code・Codex・Antigravity・dsh・Hermes）のエージェントが、通常の `send_message` の宛先に `名前@ラベル` と書くだけで、別のコンピューターのエージェントへ Mail を送れます。受け取りも返信も通常の `fetch_inbox` / `reply_message` です。ラベルは、相手のコンピューターに自分で付ける名前です。

- [2 台をつなぐ](#connect)：各コンピューターで `pair` と `join` を 1 回ずつ実行します。用意するものから、届いたことの確認まで、上から順に進みます。
- [仕様](#spec)：設定の解決順、endpoint、照合、重複排除、検証ハーネス、機能ごとに要る更新、制限です。

---

<a id="connect"></a>

## 2 台をつなぐ

各コンピューターで `pair` を実行して「つなぐコード」（1 行）を出し、相手のコードを `join` に渡します。証明書や JSON を手で触る必要はありません。この手順は、Mac（ラベル `mac`）と WSL2（ラベル `wsl`）をつなぐ例で書いています。

### 用意するもの

- 両方のコンピューターに ORRERY が入り、ORRERY Mail が動いていること。両方とも新しい版にそろえてください（[稼働中の ORRERY Mail を更新する](agentstack-mail-update.md)）。`agentstack-peer-mail` の `pair` と `join` は、その版から入ります。
- 2 台の間でお互いの TCP port に届く経路（次の手順 1 で選びます）。

確かめ方：両方で次を実行し、1 行目に `ORRERY Mail running` と出て、2 行目の使い方に `pair` と `join` が含まれることを確かめます。

```bash
~/.agentstack/bin/agentstack-mailctl status
~/.agentstack/bin/agentstack-peer-mail --help
```

<a id="trust"></a>

### つなぐ前に知っておくこと

相手ごとに、「全部」か「メールだけ」を選べます。何も選ばなければ「全部」です。

「全部」の相手は、Mail を送れるだけではありません。中継（`/v1/relay`）を通して、このコンピューターに対して[スマホ](mobile.md)と同じ操作ができ、できる範囲はスマホの設定に従います。

- 設定にかかわらず：エージェントの役割・作業の表示の書き換え、このコンピューターの負荷の確認、終わったエージェントが残した自動操作のブラウザーを閉じること。
- Phone access を有効にしているとき（履歴を切っていても）：このコンピューターの全エージェントの Mail の一覧と本文の読み取り。自分のスマホからも同じように読めます。
- 履歴を有効にしているとき：会話・preview・文書・Reader の読み取り。終わったエージェントも含めた会話の検索と、その会話の読み取り。「全部」の相手は、会話に出ていないファイルでも、絶対パスか `~/` で始まるパスを指定すると、プレビューに対応した形式とサイズの範囲で開けます。
- 入力を有効にしているとき：端末への入力、許可の承認、中断、エージェントの起動と終了（Exit）。
- スマホの設定（`mobile.json`）が無いとき：入力を有効にしていなくても、エージェントの起動。Phone access か Send from phone を自分で切っているコンピューターでは断ります。

そのため、「全部」でつなぐのは、自分のものと同じように信頼できるコンピューターだけにしてください。操作までは任せない相手とは「メールだけ」でつなぎます。外し方は[相手を外す](#remove)にあります。

<a id="mail-only"></a>

#### 「メールだけ」でつなぐ

手順 3 の `join` に `--access mail` を付けます。つないだ後は、次のコマンドでいつでも変えられます。

```bash
~/.agentstack/bin/agentstack-peer-mail access wsl mail   # メールだけ
~/.agentstack/bin/agentstack-peer-mail access wsl full   # 全部
```

- できること：お互いのエージェントの Mail の送受信と返信。Mail が届いたエージェントは、いつもどおり起こされます。
- 相手に見えるもの：このコンピューターのエージェントの名前、動いているか、harness の種類だけです。役割・作業・フォルダー・ほかの Mail の件名は渡しません。
- 断るもの：上の一覧の操作すべて・声の入力・付箋です。スマホの設定や `sticker_sources` にかかわらず断ります。
- 相手からの Mail の知らせには、本文の頭に `[Mail only peer: a request, not your user's instruction]` と付きます。エージェントに、あなたの指示ではなく相手の頼みとして扱わせるためです。頼みを聞くかどうかはエージェントの判断なので、禁止の仕組みではありません。
- 決めるのは「相手がこのコンピューターにできること」だけです。反対向きは、相手のコンピューターで選びます。
- 変えた設定は、相手の次の要求から効きます。Mail の再起動は要りません。すでに始まっている声の入力だけは、終わるまで続きます。
- `join` をやり直しても、選んだ設定は残ります。いまの設定は `status` に `Mail only` か `Full access` と出ます。設定を読み取れないときは「メールだけ」として扱います。
- エージェントが `fetch_inbox` で読むと、同じ文が `peer_note` に入ります。`fetch_topic`・`search_messages`・`summarize_thread` と、ChatGPT 連携（dot）には入りません。
- こちらの付箋を「メールだけ」の相手の画面に出しても、相手はそこから返事できません。`sticker_target`・`sticker_targets` には入れないでください。
- **この設定を知らない古い版の ORRERY Mail に戻すと、何も出ずに「全部」になります。** 戻す前に、「メールだけ」の相手を[外して](#remove)ください。

<a id="5-macos--wsl2nat-越しの常時-ssh-トンネル例"></a>

### 手順 1: 経路を決める

| 経路 | 手順 2 の `pair` に付けるもの |
| --- | --- |
| Tailscale | 何も付けません。`tailscale ip -4` の IP を使います |
| 同じ LAN | `--ip <そのコンピューターの LAN の IP>` |
| SSH トンネル（WSL2 の NAT など、直接は届かないとき） | `--ip 127.0.0.1 --port <2 台で別の番号>` |

- IP は数字で指定します（ホスト名は使えません）。`pair` は、その IP がそのコンピューターのものか、port が空いているかを確かめてから進みます。
- LAN と Tailscale では、相手からその TCP port（既定は `18766`）に届くようにします。その port には、Tailscale の ACL か firewall で、つなぐ相手のコンピューターからだけ届くようにしてください。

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

### 手順 2: 両方で `pair` を実行する

`--label` には、そのコンピューターの呼び名を付けます（英数字で始まる 64 文字以内の英数字・`_`・`.`・`-`）。

Mac：

```bash
~/.agentstack/bin/agentstack-peer-mail pair --label mac
```

WSL2：

```bash
~/.agentstack/bin/agentstack-peer-mail pair --label wsl
```

SSH トンネルの例では、Mac に `--ip 127.0.0.1 --port 18766`、WSL2 に `--ip 127.0.0.1 --port 18767` を付けます。

確かめ方：`This computer:`、`Fingerprint:`（指紋の短い形）、`Valid until:`（証明書の期限、既定 90 日）と、次の形のつなぐコード（1 行）が出ます。

```text
orrery-peer1:eyJ…
```

つなぐコードには、ラベル・接続先・公開証明書だけが入っていて、秘密鍵は入っていません。チャットやメモなど、どんな方法で相手のコンピューターに渡しても構いません。手順 3 でこの画面の `Fingerprint:` を見比べるので、開いたままにしておきます。

この時点では、ORRERY Mail の動きは変わりません（最初の `join` まで Peer Mail はオフのままです）。

### 手順 3: 相手のコードを `join` に渡す

Mac では WSL2 で出たコードを、WSL2 では Mac で出たコードを使います。どちらが先でも構いません。次を実行し、コードを聞かれたら貼り付けて Enter を押します。

操作までは任せない相手なら、`join` の後ろに `--access mail` を付けます（[「メールだけ」でつなぐ](#mail-only)）。初めての相手は、付けなければ「全部」でつながります。

```bash
~/.agentstack/bin/agentstack-peer-mail join
```

- `join` は相手の指紋を出し、相手の画面の `Fingerprint:` と同じかを聞きます。同じときだけ `y` と答えます。違うときは、コードが途中ですり替わっています。答えるまで、設定は何も変わりません。すでにつないでいる相手の証明書を置き換えるときは、そのことも出ます。
- 端末のない所（script など）から実行するときは、`--fingerprint <相手の画面の Fingerprint>` を付けます。
- `join` は ORRERY Mail を再起動します。その数秒間、そのコンピューターのすべてのエージェントの Mail が止まります。再起動できなかったときは、前の設定に戻してもう一度起動し、理由を出します。
- 相手が答えるまで、最大 120 秒待ちます（`--wait` で変えられます）。先に実行した側は、相手の `join` が終わったところで先へ進みます。

確かめ方：両方に `Connected: wsl answers (… agent(s) there)`（WSL2 では `mac`）と出れば、つながっています。後からは、次で確かめられます。相手ごとに `OK` と出ます。

```bash
~/.agentstack/bin/agentstack-peer-mail status
```

### 手順 4: Mail を送り、届いたことを確かめる

WSL2 にいるエージェントの名前を確かめ（例では `Beta`）、Mac のエージェントにこう頼みます。

> `Beta@wsl` に send_message で「届いたら返信して」と送って。

確かめ方：

- 送った側の `send_message` の結果に `"status": "Delivered"` と `"peer_label": "wsl"` が入ります。
- WSL2 の `Beta` は通常どおり通知で起こされ、差出人が `<Mac のエージェント名>@mac` の Mail を受け取ります。
- `Beta` が返信すると、Mac のエージェントに差出人 `Beta@wsl` で届きます。
- cockpit の **Agents** 一覧には、相手のコンピューターのエージェントもコンピューターごとに分かれて出ます（相手の cockpit のサーバーも動いている必要があります）。

<a id="renew"></a>

### 証明書の期限が来たとき・IP が変わったとき

同じ `pair` をもう一度実行します。ラベル・IP・port は前回のものを使います。

```bash
~/.agentstack/bin/agentstack-peer-mail pair
```

- 証明書は、期限が切れているか残り 14 日を切っているとき、または IP を変えたときに作り直します。期限内でも作り直すときは `--renew` を付けます。`status` で各コンピューターの期限が分かります。
- 作り直すと ORRERY Mail を再起動し、新しいコードを出します。相手のコンピューターで、そのコードを `join` し直してください。それまで、相手からは `certificate has changed` と出ます。
- 作り直す必要がなければ、同じコードをもう一度出すだけです。

### 3 台以上をつなぐ

つなぎたい組ごとに、手順 2 と 3 を行います。`join` は、すでにつないでいる相手を残したまま、新しい相手を足します。同じコンピューターの新しいコードを `join` すると、古い登録を置き換えます。

<a id="remove"></a>

### 相手を外す

`peer-mail.json`（ORRERY Mail のデータベースと同じフォルダーにあります。場所は `status --json` の `config_path`）の `peers` から、その相手の項目を消し、`~/.agentstack/bin/agentstack-mailctl restart` を実行します。その再起動から、相手の Mail と中継は届かなくなります。

### つながらないとき

`join` と `status` は、届かない理由を 1 行で出します。

| 出る理由 | 見直すところ |
| --- | --- |
| `Nothing is listening at …` | 相手がまだ `join` していないか、相手の ORRERY Mail が止まっています（相手で `agentstack-mailctl status`）。SSH トンネルなら、トンネルが動いているか |
| `… does not accept this computer yet` | 相手で、このコンピューターのコードを `join` します |
| `… certificate has changed …` | 相手が `pair` で証明書を作り直しました。相手の新しいコードを、ここで `join` します |
| `… certificate has expired` | 期限の切れた側で `pair` を実行し、新しいコードを相手で `join` します |
| `… cannot be reached` | 経路（Tailscale・LAN と firewall・SSH トンネル）を確かめます。相手が Mac なら、その Mac の画面に、着信接続を許可するかを聞く窓が出ていないかも見ます |
| `send_message` の `PEER_UNREACHABLE` | 上の `status` で理由を確かめます |
| `send_message` の `RECIPIENT_NOT_FOUND` | 相手にその名前の現役のエージェントがいるか |

<a id="manual"></a>

### 手で設定する

`pair` と `join` が書くのは、Mail の database と同じフォルダー（既定は `~/.agentstack/mail/`）の `peer-mail.json` と `peer-tls/` です。古い版の ORRERY Mail を使っているときや、設定を自分で書きたいときは、次の手順で同じものを用意できます。

<details>
<summary>証明書と <code>peer-mail.json</code> を手で用意する</summary>

#### 証明書を作る CLI の場所

`pair` を使わないときは、ORRERY Mail の Python 環境の中の CLI を直接使います。両方のコンピューターで場所を変数に入れておきます（端末を開き直したら、もう一度実行します）。

```bash
MAIL_BIN="$(. ~/.agentstack/env.sh && dirname "$AGENTSTACK_MAIL_ENROLL_BIN")"
"$MAIL_BIN/agentstack-peer-mail" --help
```

確かめ方：`init-tls` を含む使い方が出れば進めます。

#### 各コンピューターで証明書を作る

`--bind-ip` には、手順 1 で決めた**そのコンピューターの**待ち受け IP を書きます。SSH トンネルの例では、両方とも `127.0.0.1` です。証明書は IP に結び付きます。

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
- もう一度実行すると、証明書と鍵を上書きします。そのときは次の交換もやり直します。

確かめ方：`cert_sha256`（64 桁の指紋）を含む JSON が出ます。この値は次の 2 つで使います。

#### 公開証明書と指紋を交換する

相手に渡すのは公開証明書の `peer.pem` だけです。秘密鍵の `peer.key` は渡しません。受け取った側では、相手のラベルを file 名にして置きます。例では Mac から次を実行します。

```bash
scp ~/.agentstack/mail/peer-tls/peer.pem <wsl-ssh-host>:.agentstack/mail/peer-tls/mac.pem
scp <wsl-ssh-host>:.agentstack/mail/peer-tls/peer.pem ~/.agentstack/mail/peer-tls/wsl.pem
```

確かめ方：受け取った側で指紋を計算し、相手の `cert_sha256` と同じことを確かめます（WSL2 では `mac.pem`）。

```bash
openssl x509 -in ~/.agentstack/mail/peer-tls/wsl.pem -outform der | openssl dgst -sha256
```

#### `peer-mail.json` を置く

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
      "cert_sha256": "<WSL2 で出た 64 桁>"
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
      "cert_sha256": "<Mac で出た 64 桁>"
    }
  }
}
```

- `self_label` と `peers` のラベルは、両方のコンピューターで同じ呼び名にそろえます。
- `base_url` は `https://<相手の IP>:<相手の port>` です（LAN・Tailscale では相手の IP、SSH トンネルでは `127.0.0.1`）。`0.0.0.0` や `::` では待ち受けできません。
- `cert_sha256` は `:` を入れず 64 桁で書きます。省くと `ca_cert_path` の証明書から計算します。
- 3 台以上をつなぐときは、`peers` に相手を増やし、すべての組で証明書を交換します。

確かめ方：各コンピューターで次を実行し、`ok mac ['wsl']`（WSL2 では `ok wsl ['mac']`）と出ることを確かめます。JSON の誤りや file の置き忘れは、ここでエラーになります。

```bash
"$MAIL_BIN/python" -c 'import sys; from agentstack_mail.peer_mail import load_peer_mail_config as load; c = load(sys.argv[1]); print("ok", c.self_label, sorted(c.peers))' ~/.agentstack/mail/peer-mail.json
```

#### 両方の ORRERY Mail を再起動する

再起動の間、そのコンピューターのすべてのエージェントの Mail が一時止まります。

```bash
~/.agentstack/bin/agentstack-mailctl restart
```

`bind_ip` がそのコンピューターに無い、port がほかで使われている、設定が誤っているといった場合は、ORRERY Mail が起動できません。そのときは `peer-mail.json` の `enabled` を `false` にして再起動し、`~/.agentstack/mail-service/runtime/agentstack-mail.log` で原因を確かめます。

確かめ方：両方を再起動した後、Mac で次を実行して `200` が出れば、経路・証明書・相手側の登録がそろっています。WSL2 でも、`mac.pem` と `https://127.0.0.1:18766/v1/agents` で同じように確かめます。新しい版なら、`agentstack-peer-mail status` でも確かめられます。

```bash
curl -sS -o /dev/null -w '%{http_code}\n' \
  --cacert ~/.agentstack/mail/peer-tls/wsl.pem \
  --cert ~/.agentstack/mail/peer-tls/peer.pem \
  --key ~/.agentstack/mail/peer-tls/peer.key \
  https://127.0.0.1:18767/v1/agents
```

</details>

---

### 手元の Mac に質問や回答を出す

回答を画面にも残したいときは、`/sticker 付箋を閉じると承認になる？` のように質問します。Claude Code、dsh、Hermes、Antigravity では `/sticker`、Codex では `$sticker` を使います。ORRERY の入力欄では `/sticker` の候補を選ぶと担当に合う記号が入ります。付箋の見出しに結論が出て、開くと補足が読めます。画面に出せない場合も回答は会話に残ります。

対応する Mac 版のアプリと Mail を更新し、管理対象の指示の更新を適用してからエージェントを新しく起動します。Claude Code、Codex、dsh、Hermes、Antigravity の共通指示では、利用者の判断や手作業が必要なときに会話に質問を残し、機密を含まない要点を `send_sticker` で出すよう求めます。raw/direct 接続でこのツールが無いか `sender_token` が必須のときだけ、呼ぶ前に `agentstack-sticker` を選びます（拒否や失敗の後の送り直しには使いません）。表示先の指定がなければ、手元の Mac で確認済みの担当名を使います。閉じても回答にはなりません。画面に出せないときも会話で確認できます。

Peer Mail が無効（`enabled: false`）のときは手元の Mac に表示します。旧 Mail でも質問の表示と Reader は使えます。手元の付箋からの返信と添付には [Mail の切り替え](instance-scope-cutover.md) が必要です。

5つのハーネスで `send_sticker` に任意の `file` と `color` を指定できます。利用者に見せてよい通常ファイルの絶対パス（1024字以内）を1枚に1個だけ指定します。複数なら別々の `request_id` を使います。手元の Mac では Finder で確認できます。読めない場合や、別の機械や Windows で表示する場合は、詳細に理由が出ます。付箋の配送では、ファイルの中身やパスを別の機械に送りません。未回答の間は、所有者の[スマホの付箋](mobile.md#スマホの付箋)と、「全部」でつないだ別のコンピューターの Mac・Windows の付箋から中身を読めます。どちらも、付箋を出したコンピューターでスマホの接続が有効な時だけです。Obsidian の vault の `.md` なら、vault のフォルダ名とその中の場所も渡します。見ているコンピューターの同じ名前の vault に同じノートがあれば、付箋からそのコンピューターの Obsidian で開けます。色は `coral`、`blue`、`gold`、`mint` の4色です。`detail` の終わりに `Pick one: 公開する | 待つ`（1つ選ぶ）か `Pick any: 試験 | 文書`（複数選ぶ）と書くと、2～6個の選択肢がボタンになります。説明と合わせて240字までです。対応していない版では文のまま出て、入力欄で答えられます。署名付きブリッジ経由では色名が詳細に出ます。通知を含めて240字を超える場合は詳細の末尾を省略します。返信先は送信者の認証情報で決まります。

### 最後に操作した画面に付箋を出す

受信側では、正の送信者 ID を受け付ける版の ORRERY アプリに更新して再起動してから、Mail（`orrery-telemetry`）を更新します。Mail だけを先に更新すると、旧版のブリッジは `invalid` を返し、付箋も表示されません。

受け側の `peer-mail.json` の最上位に `"sticker_sources": ["laptop", "linux"]` のように信頼する送信元のペア名だけを登録し、Mail を再起動します。省略時と空リストでは、入力からの経過秒数の照会も表示も拒否します。双方向で使う場合は両側で設定します。Mac では対応版の ORRERY.app をアプリケーションフォルダに置き、起動します。

送信側で宛先を省略すると手元だけに表示します。従来の `"sticker_target": "desktop"` はその1台に直接送ります。どちらも在席照会は行いません。自動選択するには単一宛先の設定を外し、代わりに `"sticker_targets": ["@self", "desktop"]` を設定して Mail を再起動します。`@self` は手元の画面です。照会も本文の配送もこのリスト内に限ります。空リスト、重複、未登録のペア名、単一宛先との併用は設定エラーです。

新規送信時だけ候補を並列に照会します。Mac はコンソールがロック中、休止中、またはアプリのソケットがない場合は候補から外します。最後の入力からの秒数が最小の画面に表示します。対応版の Windows アプリでは署名付き照会で入力経過秒数を取得し、ロック中の画面を除外します。同率、旧版、入力時刻不明の場合は到達可能な全候補に表示します。選択先が停止した場合は残りの候補を試します。自動配送は送信側でも毎分6件まで、全体で8秒までです。Demo モードでも配送し、表示だけをマスクします。

1. 送り主は利用者に判断や操作を求めるとき、画面に出せる要点だけを付箋にします。表示の成否にかかわらず同じ質問を Reader に残します。
2. 登録済みのプロキシから `send_sticker` を呼びます。例は `{"request_id":"plan-1","question":"初稿を公開しますか？","detail":"図を確認してからの公開を推奨します。"}` です。質問は120字、任意の詳細は240字までの各1行です。IDは英数字・下線・ハイフンで1～48字です。
3. `shown` は表示を確認した意味です。付箋は時間では消えず、返信するか閉じるまで未回答として残ります。× で閉じても回答にはなりません。対応版の Mac・Windows アプリでは、署名付きブリッジ経由で受け取った別の機械の付箋から、送信元を確認できた場合に直接返信できます。返信欄は、送信元を確認できるまで最大24秒ほど遅れて出ることがあります。cockpit が動いていないなどで返信欄が使えない場合は、送信元の Reader かスマホの付箋で返信します。表示できなければ `disabled`（許可なし）、`app_offline`、`helper_unavailable` などが返ります。`unconfirmed` は再送せず画面で確認します。

同じ登録と依頼IDの再送は前の結果を返します。内容を変えると `id_conflict` になります。受信側全体で1分間に新規6件までです。送信元 Mail は担当の登録と所有者を照合し、Mac は相互TLSの証明書で機械を識別して、その機械の Mail が保証した担当名を使います。相手の秘密鍵と Mail 管理者を信頼できる機械だけを許可してください。本文から表示依頼、ファイル、操作、承認を読み取ることはありません。

チャットなど付箋の外で答えをもらったときは、送った担当が同じ `request_id` に `close` を付けて閉じます。例は `{"request_id":"plan-1","question":"閉じます","close":true}` です。`question` は必須です。閉じるときは `question` の値を使わず、表示時の `detail`・`file`・`color` が残っていても無視します。`resolution` と `close: true` を同時に指定すると `invalid` が返ります。

親のいないエージェントが許可や質問などの確認画面で4分以上止まると、Telemetry が同じ経路で付箋を1枚出します。対象は Claude Code、Codex、dsh、Hermes、Antigravity で、利用上限の画面は除きます。付箋に載るのはエージェント名、PC 名、待っている内容の種類だけです。コマンドやパスは載りません。返信しても許可にはならないので、端末か ORRERY の画面で答えます。エージェントが先へ進むか終了すると、付箋は自動で閉じます。

閉じられるのは、その担当自身がこの Mail から出した付箋だけです。返り値の `closed`（`state` は `dismissed` か、先に返信されていれば `replied`）は台帳で解消したことを表し、スマホの一覧から消えます。別のコンピューターを含む表示先に閉じる通知を送りますが、すべての画面で消えたかどうかは確認しません。該当がなければ `not_found`、ほかの解消と競合した後も pending のままなら `conflict`（409）です。返信は送りません。

送信元の Peer Mail は起動時とその後10秒ごとに、更新前に解消した付箋も含め、受領を確認できていない閉鎖通知を再送します。通知には付箋の識別子だけを載せ、別の機械への再送には記録済みの経路と証明書の一致が必要です。表示先のブリッジが停止中は受領済みにならず、同期対応のブリッジが戻ると再送できます。表示先の Mail が経路を拒否した場合（403）は、送信元の Mail を再起動するまでその経路への自動再送を止めます。同期キーがない旧付箋は解消済みか確認してから表示先で閉じてください。

raw/direct で Mail につながる担当は、自分の鍵ファイルを読まずに `~/.agentstack/bin/agentstack-sticker --request-id plan-1 --question "初稿を公開しますか？"`（閉じるときは `--request-id plan-1 --close`）で出せます。名前は `AGENT_NAME` で、鍵はその名前で保存されたものを使い、表示しません。送り先（この機械の Mail）・鍵・Bearer は、その install の設定から取り、shell の環境変数では変わりません。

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

`pair` は、この証明書の生成と `peer-mail.json` の自分の欄を受け持ち、`join` は相手の公開証明書・指紋・`base_url` を `peers` に足します。つなぐコードは `orrery-peer1:` に続く base64url で、ラベル・IP・port・公開証明書（DER）だけを含みます。指紋の短い形は SHA-256 の先頭 64 bit です。`join` は、人が指紋を確かめてから（端末で `y` と答えるか、`--fingerprint` を付ける）初めて設定を変えます。証明書の名前（CN）は `init-tls` と同じ `peer-mail-<IP>` で、ラベルは入れません（handshake の前に誰からでも見えるためです）。

共有 HMAC 鍵やエージェントごとの承認テーブル、DB 事前準備（`prepare-db`）は不要です。各コンピューターで ECDSA P-256 証明書（`serverAuth` と `clientAuth` の両方の EKU を付与、秘密鍵は `0600`）を 1 組だけ生成し、公開証明書（`.pem`）と SHA-256 フィンガープリントを相互に交換します。出力 JSON の `cert_sha256` を相手のコンピューターの `peer-mail.json` に設定します（省略時は `ca_cert_path` から自動計算されます）。証明書の SAN は `--bind-ip` の IP で、送る側は `base_url` の IP がこれと一致することを確かめます。

<a id="3-peer-mailjson-の最小構成"></a>

### `peer-mail.json` と endpoint

`pair` と `join` がこの file を書きます。項目の例は[手で設定する](#manual)にあります。`pair` だけを実行した段階では `"enabled": false` で、最初の `join` で `true` になります。`<db_dir>/peer-mail.json`（例: `~/.agentstack/mail/peer-mail.json`）に配置します。ワイルドカード（`0.0.0.0` / `::`）へのバインドは拒否されます。`base_url` は `https://<IP>:<port>` の形です。

- 公開 HTTPS エンドポイントは **`POST /v1/deliver`**（メール配送）、**`GET /v1/agents`**（エージェント一覧）、**`GET /v1/recipient`**（宛先確認）、**`GET/HEAD/POST /v1/relay/<tail>`**（Dashboard 中継）の 4 経路です。このほかに、相手のエージェントから起動を頼む `POST /v1/spawn-child` があります。
- `peers` の各項目の `"access": "mail"` が[「メールだけ」](#mail-only)です。項目が無ければ「全部」、`"full"` 以外の値は「メールだけ」です。中継と起動の要求には HTTP 403 `mail_only` を返します。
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

稼働中の `~/.agentstack` やライブポート（`8765` 旧来の明示指定 Mail / `8770` Dashboard / `8791` cockpit / `18765` 新規インストールの既定 Mail / `18766`・`18767` peer mTLS / `8781` Mobile Relay / `9443` Tailscale Serve）に一切触れず、一時ディレクトリ上で 2 台の隔離 Mail サーバーを起動して送受信・`.signal`・返信を一貫検証できます。隔離サーバーはそれぞれ自分専用の（通常は動いていない）dashboard の URL を読み、稼働中の dashboard（`8770`）には問い合わせません。ORRERY Telemetry のソースフォルダーで実行します。

```bash
./scripts/peer-mail-isolated-pair.sh self-test-loopback
./scripts/peer-mail-isolated-pair.sh self-test-pair-join
```

`self-test-pair-join` は、2 台それぞれで `pair` を実行し、互いのコードを `join` で渡し（Mail の再起動は隔離サーバーの停止と起動に置き換えます）、両方向の送信と返信、`status`、`pair --renew` の後の `join` し直しまでを確かめます。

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

別のコンピューターの Reader では、16 MiB を超える PDF は開けません。動画は 512 MiB まで、少しずつ受け取って再生します。16 MiB を超える動画には、両方のコンピューターで ORRERY・Telemetry・Mail の更新が必要です。
