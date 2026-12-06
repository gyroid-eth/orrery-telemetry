# オプトイン隔離 Peer Mail（peer-mail v1）

> [English version](./peer-mail.en.md)

2 台のマシン上で動作する `instance` スコープの ORRERY Mail インスタンス同士を、明示的オプトイン（`--peer-mail-config` または `AGENTSTACK_MAIL_PEER_CONFIG`）で結ぶ隔離 1 ペア双方向 Peer Mail 機能のリファレンスです。

---

## 1. 既定オフ（Default-OFF）の保証

`--peer-mail-config` も `AGENTSTACK_MAIL_PEER_CONFIG` も指定しない通常の ORRERY Mail は **既定オフ** であり、以下は一切変化しません。

- 公開ツール一覧・入力スキーマ・ツール説明・サーバー `instructions`
- ローカル SQLite テーブル（`messages`・`message_recipients`・`agents`）と `fetch_inbox` / `since_id` の挙動
- 稼働中サービス（既定ポート `8765` / `8770` / `8791` や `~/.agentstack`）

オプトイン起動時は、通常 Mail の認証 DB（`AGENTSTACK_MAIL_DATABASE_URL`）と Peer Mail ストレージ DB・`mail_instance_id` が完全に一致する場合のみ起動を許可します（不一致時は fail-closed）。

---

## 2. 前提条件

- 両エンドポイントの SQLite DB が **`instance` スコープ** であること
- `agentstack-peer-mail prepare-db` は既存の `agents` テーブルを再構築せず、15 個の `peer_*` テーブルと 3 個の `agents` トリガー（`trg_peer_agents_retire_revoke` / `trg_peer_agents_forbid_id_update` / `trg_peer_agents_forbid_delete`）を追加する純粋な追加操作です。`agents.id` の非再利用は `INTEGER PRIMARY KEY` と削除・ID 変更禁止トリガーの組み合わせで保証されます。
- 明示的な非ワイルドカード IP（例: Tailscale IP や `127.0.0.1`）にバインドすること（`0.0.0.0` / `::` は拒否）
- TLS 1.2 以上・ECDSA P-256 IP-SAN 証明書ピン留め（SHA-256）と方向別単一 HMAC-SHA-256 鍵（`a_to_b` / `b_to_a`）を帯域外で交換すること
- 受信承認（`approve-receive`）と自動起床承認（`approve-wake`）は分離されています。自動起床が承認された受信メッセージは、既存の ORRERY Mail `.signal` 経路（`peer_<id>.signal`、件名・本文を含まないメタデータ通知）を通じて Claude / Codex パイプラインへ通知されます。

---

## 3. オペレーター CLI（`agentstack-peer-mail`）

```bash
# 1. 隔離 instance-scope DB を準備（純粋な追加操作で peer_* テーブルと agents トリガーを追加、新規作成時は --init-fresh）
agentstack-peer-mail prepare-db --db <DB> [--init-fresh]

# 2. IP-SAN 自己署名 TLS 証明書と 0600 秘密鍵を生成
agentstack-peer-mail init-tls \
  --cert <CERT_PEM> \
  --key <KEY_PEM> \
  --bind-ip <EXPLICIT_IP> \
  --days 30

# 3. 方向リンクを登録（outbound / inbound をそれぞれ登録、既定有効期限 30 日 = 2592000 秒）
agentstack-peer-mail pair-register \
  --db <DB> \
  --peer-id <PAIR_ID> \
  --direction <a_to_b|b_to_a> \
  --role <outbound|inbound> \
  --remote-instance-id <REMOTE_INSTANCE_ID> \
  --remote-label <REMOTE_LABEL> \
  --remote-principal <REMOTE_PRINCIPAL> \
  --key-id <KEY_ID> \
  --key-hex <KEY_HEX> \
  --expires-in 2592000

# 4. 固定ローカル宛先の受信承認（contact_policy=open が必須）
agentstack-peer-mail approve-receive \
  --db <DB> \
  --peer-id <PAIR_ID> \
  --direction <a_to_b|b_to_a> \
  --agent <LOCAL_AGENT> \
  --contact-policy open

# 5. （任意）固定ペアに対する .signal 自動起床承認
agentstack-peer-mail approve-wake \
  --db <DB> \
  --peer-id <PAIR_ID> \
  --direction <a_to_b|b_to_a> \
  --source-instance-id <REMOTE_INSTANCE_ID> \
  --source-agent-id <REMOTE_AGENT_ID> \
  --target-agent <LOCAL_AGENT>

# 6. 状態確認
agentstack-peer-mail status --db <DB> [--config <CONFIG_JSON>]

# 7. 即時失効（リンク全体または --wake-only、保留中の peer_*.signal も削除）
agentstack-peer-mail revoke \
  --db <DB> \
  --peer-id <PAIR_ID> \
  [--direction <a_to_b|b_to_a>] \
  [--config <CONFIG_JSON>]
```

### オプトイン起動

```bash
agentstack-mail --host 127.0.0.1 --port <MCP_PORT> --peer-mail-config <CONFIG_JSON>

# または Mail の .env ファイル / プロセス環境変数で指定
AGENTSTACK_MAIL_PEER_CONFIG=<CONFIG_JSON> agentstack-mail --host 127.0.0.1 --port <MCP_PORT>
```

`--peer-mail-config` の代わりに、Mail の `.env` ファイル（`AGENTSTACK_MAIL_ENV_FILE` または既定の `~/.agentstack/mail/.env`）またはプロセス環境変数に `AGENTSTACK_MAIL_PEER_CONFIG=<CONFIG_JSON>` を設定して起動することもできます（両方未設定の場合は既定オフ）。

---

## 4. 隔離 1 ペア検証ランブック（`scripts/peer-mail-isolated-pair.sh`）

> **安全ガード**: `~/.agentstack`（配下・上位）、リポジトリルート（配下・上位）、既存ディレクトリ（`init` は原子的 `mkdir` のみ許可）、ライブポート `8765` / `8770` / `8791`、ワイルドカードバインド `0.0.0.0` / `::` を拒否します。`cleanup` は所有権マーカーと PID コマンドラインを検証してから停止・削除します。

### A. 単機ループバック自己検証

```bash
./scripts/peer-mail-isolated-pair.sh self-test-loopback
```

### B. 2 台マシン間の隔離 1 ペア検証

例: `machine-a`（`100.64.0.10` / `AgentAlpha`）と `machine-b`（`100.64.0.20` / `AgentBeta`）、ポート MCP `19765`・HTTPS `19443`。

```bash
# 1. 各マシンで新規ディレクトリ・DB・TLS 証明書を初期化（init）
./scripts/peer-mail-isolated-pair.sh init \
  --state-dir /tmp/peer-mail-a --label machine-a \
  --bind-ip 100.64.0.10 --https-port 19443 --mcp-port 19765 --agent AgentAlpha

./scripts/peer-mail-isolated-pair.sh init \
  --state-dir /tmp/peer-mail-b --label machine-b \
  --bind-ip 100.64.0.20 --https-port 19443 --mcp-port 19765 --agent AgentBeta

# 2. 双方向ペアリング（証明書 PEM・instance_id・agent_id・鍵を帯域外交換後）
./scripts/peer-mail-isolated-pair.sh pair \
  --state-dir /tmp/peer-mail-a --peer-id pair-ab \
  --outbound-direction a_to_b --inbound-direction b_to_a \
  --remote-instance-id <MACHINE_B_INSTANCE_ID> --remote-label machine-b \
  --remote-url https://100.64.0.20:19443 --remote-cert /tmp/peer-mail-a/machine-b.pem \
  --remote-principal peer:machine-b --remote-agent-id <AGENT_BETA_ID> \
  --key-id-out K-ab-1 --key-hex-out <KEY_HEX_A_TO_B> \
  --key-id-in K-ba-1 --key-hex-in <KEY_HEX_B_TO_A> \
  --expires-in 2592000 --approve-wake

./scripts/peer-mail-isolated-pair.sh pair \
  --state-dir /tmp/peer-mail-b --peer-id pair-ab \
  --outbound-direction b_to_a --inbound-direction a_to_b \
  --remote-instance-id <MACHINE_A_INSTANCE_ID> --remote-label machine-a \
  --remote-url https://100.64.0.10:19443 --remote-cert /tmp/peer-mail-b/machine-a.pem \
  --remote-principal peer:machine-a --remote-agent-id <AGENT_ALPHA_ID> \
  --key-id-out K-ba-1 --key-hex-out <KEY_HEX_B_TO_A> \
  --key-id-in K-ab-1 --key-hex-in <KEY_HEX_A_TO_B> \
  --expires-in 2592000 --approve-wake

# 3. 起動（両マシン）
./scripts/peer-mail-isolated-pair.sh start --state-dir /tmp/peer-mail-a
./scripts/peer-mail-isolated-pair.sh start --state-dir /tmp/peer-mail-b

# 4. 基本送受信と 4 つの障害確認シナリオ
# (1) 宛先確認 + 同一 request-uuid で重複送信しても受信箱は 1 通のみ
./scripts/peer-mail-isolated-pair.sh whois --state-dir /tmp/peer-mail-a --to @AgentBeta@machine-b
./scripts/peer-mail-isolated-pair.sh send --state-dir /tmp/peer-mail-a --to @AgentBeta@machine-b \
  --subject "Pair check" --body "Hello from machine-a" --request-uuid 11111111-1111-4111-8111-111111111111
./scripts/peer-mail-isolated-pair.sh send --state-dir /tmp/peer-mail-a --to @AgentBeta@machine-b \
  --subject "Pair check" --body "Hello from machine-a" --request-uuid 11111111-1111-4111-8111-111111111111
./scripts/peer-mail-isolated-pair.sh inbox --state-dir /tmp/peer-mail-b --include-bodies

# (2) 未承認・誤宛先への送信は拒否され受信箱は増えない
./scripts/peer-mail-isolated-pair.sh send --state-dir /tmp/peer-mail-a --to @UnknownAgent@machine-b \
  --subject "Rejected" --body "Must fail"

# (3) 受信側再起動（stop -> start）後も欠損・重複なく送受信・返信できる
./scripts/peer-mail-isolated-pair.sh stop --state-dir /tmp/peer-mail-b
./scripts/peer-mail-isolated-pair.sh start --state-dir /tmp/peer-mail-b
./scripts/peer-mail-isolated-pair.sh reply --state-dir /tmp/peer-mail-b \
  --message-ref '<PEER_MESSAGE_REF>' --body "Reply from machine-b"

# (4) 失効（revoke）すると保留中 .signal が削除され以降の送信は拒否される
./scripts/peer-mail-isolated-pair.sh revoke --state-dir /tmp/peer-mail-b --peer-id pair-ab

# 5. 後片付け
./scripts/peer-mail-isolated-pair.sh cleanup --state-dir /tmp/peer-mail-a
./scripts/peer-mail-isolated-pair.sh cleanup --state-dir /tmp/peer-mail-b
```

**WSL2 NAT ネットワークに関する注意**: WSL2 の既定 NAT ネットワークでは、外部マシンからプライベートネットワーク IP 経由で WSL2 側のピアへ直接接続できません。WSL2 側では HTTPS リスナーを `127.0.0.1` にバインドし、Windows ホスト経由の SSH トンネル（`ssh -L`）で到達するか、WSL2 をミラーリングネットワークへ切り替えてください（macOS 側のピアは Tailscale IP に直接バインドして WSL からの直接接続を受けられます）。

---

## 5. バックアップ復元・DB 複製時の扱い

- SQLite DB をバックアップから復元または別環境へ複製すると、既存の `instance_id` や使用済み nonce・配信 ID が再利用される恐れがあります。
- 復元・複製時は古いピア状態をそのまま再開せず、隔離 DB を新規作成（`prepare-db --init-fresh`）して新しい鍵でペアを再登録してください。
- ローカル専用へ戻す場合は `--peer-mail-config` と `AGENTSTACK_MAIL_PEER_CONFIG` を外して通常の `agentstack-mail` を起動してください。

---

## 6. 既知の限界

- **読み取り専用アーカイブ / 復元再初期化コマンド**: 現行スコープ外（DB 復元時は隔離 DB の再作成とペア再登録で対応）。
- **`Delivery unknown` の `open`/`closed` 運用管理・7 日間の受領証照会ウィンドウ運用**: 現行スコープ外（応答欠落後の `Delivery unknown` に対する同一 `request_uuid` 再送は二重送信を防ぐため保存済み `Delivery unknown` を返却）。
- **バックグラウンド outbox 再送ワーカー**: 現行スコープ外（同期直接 push のみ）。
- **専用の 1 スロット自動起床状態機械・プロセス間ロック**: 現行スコープ外（既存の ORRERY Mail `.signal` パイプラインへ委譲し、同一ミリ秒での並列 `revoke`/受信競合はプロセス間ロックなしの既知の限界）。
- **スコープ**: 隔離された 1 ペア直接通信のみ（マルチピアメッシュや多段リレーは対象外）。
- **project 削除経路**: `trg_peer_agents_forbid_delete` が `agents` 行の削除を禁止するため、このトリガーが入っている間は `agents` 行を削除する project 削除経路（`session.delete`）は中断（abort）します。
