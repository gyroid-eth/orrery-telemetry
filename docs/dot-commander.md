# OpenAI dot 連携（dot 司令塔）

## 概要と対応範囲

OpenAI dots を司令塔にして、複数マシン（`@名前@機械`）と 5 ハーネス（Claude Code / Codex CLI / dsh / Hermes / Antigravity）のエージェントに ORRERY Mail で指示を送り、返信を読み、着信を自動通知し、Dashboard に表示できる opt-in 機能だ。導入手順を踏まない利用者への影響はない。

- macOS と Windows WSL2 で同じ実装を使う。着信通知の Unix domain socket は `persistent/<DotName>.sock` の絶対 path が 104 バイト未満（`< 104` バイト）でなければならず、超えると `dot wake socket path too long` で起動に失敗する。状態ディレクトリや runtime ディレクトリが深い場合は短い path にする。
- `project` と `instance` の両スコープ、Mail 接続は `http_bearer_mode: "disabled"`、literal loopback HTTP のみを使える。
- Python 3.11 以上の仮想環境を使う。`agentstack_mail` の import には `sqlalchemy` などの依存が必要で、bare の `python3` では動かない。3 パッケージを `PYTHONPATH` に通す。

```sh
export REPO_ROOT="<checkout-root>"
export PY="$REPO_ROOT/.venv/bin/python"
export PYTHONPATH="$REPO_ROOT/integrations/chatgpt_mcp/src:$REPO_ROOT/integrations/codex_app/src:$REPO_ROOT/packages/agentstack_mail/src"
```

仮想環境はリポジトリの `.venv` などに作り、`packages/agentstack_mail` の依存を入れる（例: `python3 -m venv "$REPO_ROOT/.venv"` と `"$REPO_ROOT/.venv/bin/pip" install -e "$REPO_ROOT/packages/agentstack_mail"`）。

## ChatGPT を別の名前で登録する

Step 2 の `dot_binding init` に `--program orrery-chatgpt` を追加する。名簿の種類と印が変わり、サーバー、ツール、通知、送信許可は dot と共通だ。1 接続につき名前は 1 つなので、接続を共有すると同じ 1 体に見える。別の 1 体にするには、登録、状態ディレクトリ、ポートを分けてもう 1 つ起動する。`scope_policy` を省くと宛先の制限がない。最初は `local` の 1 体だけを指定する。

通常の ChatGPT 会話から共有接続で名簿の取得、受信箱の読み取り、送信を確認した。別接続での運用と MCP Events による自動通知は実機で未確認。

## セキュリティと `scope_policy`

`dot-binding.json` の `scope_policy` は `allowed_recipients` と `allowed_machines` を持つ。これは**送信と自動通知の両方**に効く。

- 許可外の相手から届いた Mail はローカル DB に `quarantined=1` で隔離され、`orrery_read_inbox` にも出ず、OpenAI/ChatGPT 側へ通知されない。ローカル DB のカーソルと ACK は進むが、本文や存在を自動通知で外へ出さない。
- 許可外の宛先への送信は `recipient_not_allowed` で拒否される。`scope_policy` は `orrery_list_agents` の一覧も同じ規則で絞る。
- `allowed_recipients` の bare name（`<recipient-name>`）は `local` 宛てを意味し、遠隔は `@<recipient-name>@<machine-label>` と書く。`allowed_machines` は機械ラベルの許可リストだ（大文字小文字を区別しない）。初回はテスト宛先 1 体と `local` だけに絞る。

```json
"scope_policy": {
  "allowed_recipients": ["<recipient-name>"],
  "allowed_machines": ["local"]
}
```

束縛後の `orrery_list_agents` は既定で稼働中の行だけを返す。再開候補を探すには `{"running_only": false, "query": "review", "limit": 10}` を指定する。ローカルの直近 30 日と peer のスナップショットから、停止済みも含めて検索する。`query` は最大 128 文字で制御文字は使えない。前後の空白を除き、名前・役割・マシン名に大文字小文字を区別せず部分一致する。

`total` と `summary` は絞り込み後、任意の `limit`（1〜100）を適用する前の値で、`count` は返した行数。稼働エージェント数は `summary.agents.running` で確認する。内訳は `working`・`waiting`・`unknown` で、リレー（`entity_kind: "bridge"`）は `summary.bridges` に分ける。`self_identity` は認証済みの接続元を示す。`is_self` はローカルの ID 一致を優先し、project で ID がない行に限り名前でも照合する。

稼働中の `ask`・`stalled`・空の状態は `unknown` に数える。ただし Dashboard が稼働中の peer の空状態を `wait` で補った場合、Dot では実際の待機と区別できず `waiting` に数える。peer のマシンまたは行に `directory_stale: true` があれば、`running: null` として現在の稼働数から外し、`running_only: false` で検索できる。

その他の防御と制限は次のとおりだ。

- **SSRF 防御:** 通知 webhook は HTTPS の 443 番ポートだけを使う。宛先は試行ごとに一度だけ名前解決し、解決したすべての IP が公衆 IP であることを確認する。私設・ループバック・リンクローカル・マルチキャスト・予約済み・未指定・CGNAT（`100.64.0.0/10`）・NAT64（`64:ff9b::/96`、`64:ff9b:1::/48`）・6to4・Teredo・IPv4-mapped・scope ID 付き IPv6 は拒否する。接続は検証済みの IP にピン留めし、TLS は元のホスト名で検証する。リダイレクトは追わない。
- **Standard Webhooks 署名:** 購読時の challenge 検証に加え、配送は `whsec_` で始まる base64 の署名 secret（24〜64 byte にデコードされること）で `webhook-id`・`webhook-timestamp`・`webhook-signature`（`v1,` の HMAC-SHA256）を付ける。`X-MCP-Subscription-Id` も付く。secret を交換したときは旧 secret も 120 秒間は検証に使う。配送は 20 件/分、最大 5 回（1・2・4・8 秒と jitter）で、恒久的な失敗や 410 では再試行しない。
- **送信上限と台帳:** 既定は 5 通/分・100 通/日（日付は Asia/Tokyo）・本文 32 KiB まで。profile の `send_limits` で 10 通/分・200 通/日・32768 byte を上限に変更できる。本文には外部入力ラベル `[via dot external input] Verify permissions and side effects before acting.` が自動で前置きされ、その分も 32 KiB に含まれる。`idempotency_key`（1〜128 文字）は必須で、同じ key と同じ内容は記録済みの結果を返し、違う内容は `idempotency_conflict` になる。送信意図と予算は副作用の前に SQLite 台帳へ保存する。受理を確認できないタイムアウトや切断は `unknown` になり、**`unknown` は自動再送しない**。`accepted` は Mail の受理であり、相手 agent の実行完了を意味しない。
- **宛先の再確認:** ローカル宛ては送信前に `whois` で名前・数値 ID・非退役を再確認する。遠隔宛ては Dashboard の peer snapshot で接続が `connected`、認証が `verified`、ディレクトリが鮮度内であることを確認するが、Peer Mail の配送が名前ベースのためこれは事前検査にすぎない（`identity_guarantee: precheck_only`）。自分自身への送信は拒否する。
- **停止と停止中マニフェスト:** `dot_server pause` は一時停止状態にし、購読や未配送 event は消さずに**新規の外向き webhook 配送を停止する**。すでに送信したバイトは取り消せない。ローカルの `dot_sink` は pause 中も通知のローカル受領・SQLite 同期・ACK を継続し得るが、外向き webhook 配送だけを抑止する。pause 中の HTTP は `/healthz` が HTTP 200（`paused: true`）を返し、MCP POST エンドポイントが HTTP 503 `{"error":"dot_paused"}` を返す。`resume` で再開する。着信通知のマニフェスト `persistent/<DotName>.json` は `dot_server serve` が停止・異常終了しても残るため、その状態では配送 helper が終了コード 20（`HEADLESS_DELIVERY_FAILED`）を返し、`mail-watcher` は `headless_reply_failed` として保持して同名の tmux セッションへフォールバックしない。これは `pause` とは別の挙動だ。
- **`spawn` は非公開:** dot アダプターが公開するツールは読み取り専用の 3 つ（`orrery_status`・`orrery_list_agents`・`orrery_get_agent`）、束縛後は `orrery_read_inbox` を含む読み取り系、送信を有効にしたときだけ `orrery_send_message` が加わる。`spawn` や端末操作・設定変更ツールはない。`ORRERY_MCP_ENABLE_SPAWN` と `ORRERY_MCP_ENABLE_MESSAGE` は 0 または未設定にする（非 0 は起動時に拒否される）。
- **loopback と Host/Origin:** `serve` は literal loopback（`127.0.0.1`）だけで待ち受け、Host を固定し、`Origin` 付きリクエストと Transfer-Encoding を拒否する。秘密 URL は `/mcp/<secret>` で、`pair --show-url` を付けたときだけ端末画面に出す。チャット・Mail・ログへ書かない。

### 自動通知ペイロードと本文の扱い

自動通知 `orrery.mail.received` で OpenAI/ChatGPT 側へ送られるのは、送り主（`from`）・機械（`machine`）・件名（`subject`）・`message_id`・`thread_id`・`importance`・`received_at` などのメタデータのみだ。**メール本文は一切通知 webhook に入らない。`preview` は常に空文字 `""` で、`truncated` は本文の有無を示す真偽値になる。** 本文が必要になったときだけ、dot が `orrery_read_inbox`（`message_id` 指定など）を呼んでローカルに同期済みの本文を読む。本文を自動通知へ混ぜる opt-in 設定は設けていない（最小露出設計）。通知 event の購読引数は `machine`・`sender`・`min_importance` で絞れる。

## 段階別・手動導入手順

以下は汎用のプレースホルダだけを使う。`<checkout-root>` はリポジトリの置き場所、`<project-key>` は `project` スコープなら exact project、`instance` スコープなら `canonical_project_key`、`<dot-name>` は ASCII 英字で始まる正規の名前、`<mail-instance-id>` は Mail の固定 ID、`<recipient-name>` と `<machine-label>` はテスト宛先の名前と機械ラベルだ。値は推測せず、運用中の環境で確認したものを使う。

共通の環境変数は次のとおりだ。ポート `8793` は空きポートの例で、live の `8765`（旧来の明示指定 Mail）・`8770`（Dashboard）・`8781`（Mobile Relay）・`8791`（cockpit）・`18765`（新規インストールの既定 Mail）は待受に使わない（`chatgpt_mcp` 自体の `DEFAULT_PORT` は `8792`）。使う前に `lsof -nP -iTCP:8793 -sTCP:LISTEN` などで空きを確認する。

```sh
umask 077
export STATE_DIR="$HOME/.config/orrery-dot"
mkdir -p "$STATE_DIR"
chmod 700 "$STATE_DIR"
export ORRERY_MCP_MODE=legacy
export ORRERY_MCP_STATE_DIR="$STATE_DIR"
export ORRERY_MCP_PORT=8793
export ORRERY_MCP_DASHBOARD_URL=http://127.0.0.1:8770
export ORRERY_MCP_PROJECT_KEY="<project-key>"   # instance スコープでは設定しない
```

`project` スコープでは `ORRERY_MCP_PROJECT_KEY` を exact project に設定する。`instance` スコープでは `unset ORRERY_MCP_PROJECT_KEY` とし、Dashboard の `mail_instance_id` と固定した ID を照合させる。

### Step 1: 読み取りと Events の疎通

1. 秘密 URL を作る。画面に出る URL は端末でだけ確認する。

```sh
"$PY" -m orrery_chatgpt_mcp.dot_server pair --show-url
```

`pair` は `$STATE_DIR/pairing.json`（0600）に secret を保存する。既に pair 済みなら `pair --rotate` で旧 URL を失効させて作り直す。表示した URL・secret をチャット、Mail、ログ、スクリーンショットへ出さない。

2. 非秘密の事前確認をする。

```sh
"$PY" -m orrery_chatgpt_mcp.dot_server check
```

JSON で `mode`・`api`・`port`・`dashboard.reachable`・`events.subscription_state`・`paused`（と `event_sink.configured`）を確認する。secret は出力しない。

3. `serve` を隔離した tmux ソケットで常駐させる。同じ環境変数を渡し、`instance` スコープでは `ORRERY_MCP_PROJECT_KEY` を外す（例: `env -u ORRERY_MCP_PROJECT_KEY ...`）。

```sh
tmux -L dot-bridge new-session -d -s dot-bridge \
  "env PYTHONPATH='$PYTHONPATH' ORRERY_MCP_MODE=legacy ORRERY_MCP_PROJECT_KEY='<project-key>' ORRERY_MCP_PORT='$ORRERY_MCP_PORT' ORRERY_MCP_STATE_DIR='$STATE_DIR' ORRERY_MCP_DASHBOARD_URL='$ORRERY_MCP_DASHBOARD_URL' '$PY' -m orrery_chatgpt_mcp.dot_server serve"
```

`tmux -L dot-bridge` のソケットは既存の tmux と分離されている。`serve` は `127.0.0.1:<port>` だけで待ち受ける。

   PC と一緒に自動で起動するには、手で動くのを確かめて `serve` を止めた後、同じ環境変数の端末で `"$PY" -m orrery_chatgpt_mcp.autostart on dot` を実行する。止めて外すのは `off`、状態は `status`。[詳しくは Muse 連携ガイド](muse-connector.md#pc-と一緒に自動で起動するmacoslinuxwsl2)（dot でも同じ）。

4. **人が行う:** OpenAI Secure MCP Tunnel を `http://127.0.0.1:<port>/mcp/<secret>` へ向けて用意する。Tunnel のログも秘密 URL を含み得るので owner-private に保つ。手順は[公式の Secure MCP Tunnels](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels)に従う。

5. **人が行う:** ChatGPT の Plugin 登録と Rescan を行い、`orrery.mail.received` を購読する。event の購読は [MCP Events](https://developers.openai.com/plugins/build/mcp-events) の手順に従い、必要なら `machine`・`sender`・`min_importance` で絞る。購読には期限があり（最大 24 時間）、切れる前に更新する。`check` や `orrery_status` の `subscription_state` が `expired` なら再購読する。

6. テストイベントを 1 回配送し、ChatGPT 側に届くことを確認する。

```sh
"$PY" -m orrery_chatgpt_mcp.dot_server emit-test-event \
  --sender "<sender-name>" --machine "<machine-label>" \
  --subject "<subject>" --body "<body>"
```

出力の `delivered` が `true` なら届いている。これは一度きりのローカル試験で、購読や本番の event 状態を変えない。pause 中は `error: dot_paused` を返す。

7. 停止と再開を確かめる。

```sh
"$PY" -m orrery_chatgpt_mcp.dot_server pause
"$PY" -m orrery_chatgpt_mcp.dot_server resume
```

`pause` 中は `/healthz` が HTTP 200（`paused: true`）を返し、MCP POST エンドポイントが HTTP 503 `{"error":"dot_paused"}` を返す。新規の外向き webhook 配送は停止する（すでに送信したバイトは取り消せない）。`dot_sink` が有効な場合もローカル受領・SQLite 同期・ACK は継続し得るが、外向き webhook 配送だけを抑止する。`resume` で戻る。`pause` は `serve` を止めないため、`serve` 停止・異常終了による残存マニフェストの `exit 20` とは別だ。

### Step 2: 専用 identity 束縛と限定 1 宛先の送受信

1. Step 1 の `serve` をペインで Ctrl+C して止める（`dot_binding check` と `serve` は同じ binding lock を使うため同時に開けない）。専用の runtime と接続記述子を用意する。`~/.agentstack` 配下には書かず、専用の `$STATE_DIR` と `$STATE_DIR/runtime`（0700）を使う。

```sh
mkdir -p "$STATE_DIR/runtime"
chmod 700 "$STATE_DIR" "$STATE_DIR/runtime"
```

`$STATE_DIR/dot-connection.json`（0600）に Mail 接続を書く。`kind` は `orrery-mail-connection-v1`、`mcp_url` は literal loopback HTTP、`http_bearer_mode` は `"disabled"`、`runtime_dir` は `$STATE_DIR/runtime` の絶対 path、`expected_server_instance_id` は確認済みの Mail ID を固定する。`instance` スコープでは `"scope_mode": "instance"` と `"canonical_project_key": "<project-key>"` を加える（`project` スコープは `scope_mode` 省略可）。既存の検証済み接続記述子（enrollment inspect/pin で確認した値）から作る。

```json
{
  "kind": "orrery-mail-connection-v1",
  "mcp_url": "http://127.0.0.1:<mail-port>/mcp",
  "management_socket": "<absolute-path-to-mail-management.sock>",
  "runtime_dir": "<absolute-state-dir>/runtime",
  "http_bearer_mode": "disabled",
  "expected_server_instance_id": "<mail-instance-id>"
}
```

2. **人の承認:** live の enrollment（専用 identity の登録）は人が承認してから 1 回だけ実行する。

```sh
"$PY" -m orrery_chatgpt_mcp.dot_binding init \
  --connection "$STATE_DIR/dot-connection.json" \
  --project-key "<project-key>" \
  --name "<dot-name>" \
  --journal "$STATE_DIR/dot-create-journal.json" \
  --profile "$STATE_DIR/dot-binding.json"
```

`init` は journal（`$STATE_DIR/dot-create-journal.json`）を保存してから正規の登録を 1 回だけ呼び、資格情報を `$STATE_DIR/runtime/agent_token_<dot-name>`（0600）へ保存する。標準出力に返る receipt（`orrery-dot-created-v1`）は非秘密の要約だが、**journal には生の `registration_token` が記録される秘密ファイルだ**。receipt と混同せず、journal は共有・貼付せず、退役（`retire`）後も絶対に共有・貼付せず、撤去時に安全に削除する。**`creation_outcome_unknown` が出たら再試行しない。** 調査中は journal を消さずに残して止まり、運用者が whois などで実 ID を確認する。journal を消したり別名で作り直したりしない。`creation_already_attempted` も再試行のサインなので止まる。

3. 生成された `$STATE_DIR/dot-binding.json`（0600 を維持）に、テスト宛先 1 体と `local` だけの `scope_policy` を追加する。

```json
"scope_policy": {
  "allowed_recipients": ["<recipient-name>"],
  "allowed_machines": ["local"]
}
```

4. 束縛を非秘密で確認する。

```sh
"$PY" -m orrery_chatgpt_mcp.dot_binding check \
  --profile "$STATE_DIR/dot-binding.json" \
  --dashboard "$ORRERY_MCP_DASHBOARD_URL"
```

`binding` の name・agent_id・project_key・scope_mode・server_instance_id が意図どおりであることを確認する。secret や token は出力されない。profile や connection を後から変えた場合、動作中の runtime は `binding_changed` で止まるので、変更後は再起動する。

5. 送信を有効にして `serve` を再起動する。`ORRERY_MCP_ENABLE_SPAWN` と `ORRERY_MCP_ENABLE_MESSAGE` は未設定か 0 にする。

```sh
export ORRERY_MCP_ENABLE_SEND=1
export ORRERY_DOT_BINDING_PATH="$STATE_DIR/dot-binding.json"
```

同じ隔離 tmux で `serve` を起動し直し、ChatGPT 側で Rescan する。ツールが 4 つ（`orrery_status`・`orrery_list_agents`・`orrery_read_inbox`・`orrery_send_message`）に見えることを確認する。送信を止めて読み取り専用へ戻すときは `ORRERY_MCP_ENABLE_SEND=0` にして再起動する（ツールは 3 つに戻る）。

6. 限定 1 宛先で 1 通送る。`orrery_list_agents` で許可済みの宛先を探し、返る `recipient_ref`（machine・name・expected_agent_id・synced_at）をそのまま `orrery_send_message` に渡す。`subject`・`body` と一意な `idempotency_key` を指定する。相手はローカルなら `local`、遠隔なら `@<name>@<machine-label>` として扱われる。送信前に宛先 ID と状態が再確認され、変わっていれば `recipient_changed` などで拒否される。`unknown` になった送信を自動で再送しない。

7. 相手からの返信を `orrery_read_inbox` で読む。`message_id` 指定、`since_id`、`thread_id`、`machine`、`sender`、`limit`（1〜50）が使える。返信の本文を読み、必要なら `thread_id` を付けて次の送信へつなぐ。

### Step 3: `mail-watcher` の自動通知と Dashboard 表示

1. 束縛と送信を有効にしたまま、着信通知の runtime ディレクトリを指定して `serve` を再起動する。値は `mail-watcher` が使う runtime ディレクトリと同じにし、絶対 path で所有者専用（0700）にする。

```sh
export ORRERY_DOT_RUNTIME_DIR="${AGENTSTACK_RUNTIME_DIR:-$HOME/.agentstack/runtime}"
```

起動時に自分の環境へ `ORRERY_DOT_RUNTIME_MANIFEST=<manifest の realpath>` を載せるため 1 回だけ `execve` で再実行し、`persistent/<DotName>.json` と `persistent/<DotName>.sock`（0600）を自動で作る。手でマニフェストやソケットを書かない。`persistent` とファイルは所有者専用で、Unix socket path が 104 バイト未満（`< 104` バイト）であることを確認する。lock ファイル `.<DotName>.sink.lock` は終了後も残り、異常終了時は socket も残ることがある。

2. 許可済みの宛先から Mail を 1 通送ってもらい、人手なしで OpenAI/ChatGPT へ `orrery.mail.received` が届くことを確認する。`mail-watcher` はシグナルを受けると `bin/agentstack-persistent-deliver` を呼び、helper はマニフェストで event-sink を確認して、通知 JSON オブジェクト（`message`）を `0600` の Unix socket へ渡し、最大 2 秒で応答を待つ。`dot_sink` は通知を受け取り、SQLite に最大 `message_id` を永続化してから `accepted` を返し、その後に受信箱の同期・ACK・webhook 配送を非同期で進める。tmux ペインは起動しない。許可外の送信者からの Mail は `quarantined=1` になり通知されないことを合わせて確認する。`orrery_status` で `event_sink.enabled`・`events.subscription_state`・`quarantined_count` を確認できる。

3. Dashboard を開く。名簿・Planetarium・Lineage・cockpit の小地図に dot が 1 体の agent として出て、専用アイコン `dot.svg`（OpenAI dot）が表示される。Dashboard は `persistent/<DotName>.json` の名前・agent_id・project・server_instance_id・プロセス生存・環境の `ORRERY_DOT_RUNTIME_MANIFEST` を検証してから実行中として表示する。停止中や不正なマニフェストは実行中として扱わず、登録済みの行は `gone` などとして残る場合がある。任意の PNG を使うときは `AGENTSTACK_PORTRAITS_DIR` に `<DotName>.png` を置くか、`AGENTSTACK_CUSTOM_PORTRAITS` の JSON で `{"<DotName>": "<png-stem>"}` を対応付け、Dashboard を再起動して反映する。

dot は端末を持たない（`terminal=false`）。Dashboard から Exit できず、端末操作・effort 変更・resume は非対応だ（`effort_unavailable: unsupported`、`resume_capability: unsupported_provider`）。Exit を呼んでも tmux に触れず拒否される。文字のチップは追加せず、アイコンだけで示す。

### エージェントに読ませて導入するプロンプト例

次の文をエージェントに渡し、`<...>` を確認済みの値に置き換える。2 段階で進め、人の明示承認ゲートを越えるまで live の Mail 登録や `~/.agentstack` への書込みをさせない。

```text
リポジトリ <checkout-root> と project <project-key> で、docs/dot-commander.md を読んで OpenAI dot 連携を手動導入して。作業は Phase A → 人の承認ゲート → Phase B の順で進める。

Phase A（隔離段階・Step 1 のみ）:
- 専用 STATE_DIR は $HOME/.config/orrery-dot（0700）。~/.agentstack 配下へは書かない。live のサービス、live Mail、live のポート（8765/8770/8781/8791/18765）に触らない。live Mail への登録も行わない。
- 待受は空きポート <port>、tmux は -L dot-bridge の隔離ソケットだけを使う。
- ORRERY_MCP_DASHBOARD_URL には確認済みの隔離 Dashboard を指定する。隔離 Dashboard が無く、稼働中の 127.0.0.1:8770 への read-only GET 接続が必要になる場合は、dot_server pair までで停止し、dot_server check / serve の前に接続先 Dashboard URL について人の明示承認を待つ。
- 隔離 Dashboard が確認済みのときだけ、Step 1 のうち、隔離状態 dir の準備、pair、check、隔離 tmux での serve 起動までを行い、そこで一旦停止して報告する。秘密 URL は端末画面だけで確認し、チャットや Mail やログへ書かない。
- Phase A では dot_binding init と ORRERY_DOT_RUNTIME_DIR の有効化を行わない。

人の承認ゲート:
- 人が Secure MCP Tunnel の設定と ChatGPT Plugin の登録・Rescan を行い、次の承認を与えるまで待つ。
- 明示承認の対象は、接続先 Mail、scope_policy（最初はテスト宛先 1 体と local だけ）、書込み先（$ORRERY_DOT_RUNTIME_DIR として ~/.agentstack/runtime 配下の persistent/ にマニフェストを置くことを含む）、live enrollment の実行可否だ。
- 明示承認を受けるまで ~/.agentstack 配下へ書かず、dot_binding init も実行しない。秘密 URL・token・実 ID をチャットや Mail やログへ書かない。

Phase B（承認後の Step 2–3）:
- 人の明示承認を受けた後だけ、Step 1 の購読確認・emit-test-event・pause/resume を確認する。
- 承認済みの接続先 Mail で $STATE_DIR/runtime（0700）と $STATE_DIR/dot-connection.json（0600、expected_server_instance_id を固定）を用意し、dot_binding init を 1 回だけ実行する。creation_outcome_unknown なら再試行せず停止して報告する。dot-create-journal.json は registration_token を含む秘密なので共有・貼付せず、撤去時に安全に削除する。
- scope_policy は承認された内容（最初はテスト宛先 1 体と local だけ）に設定する。dot_binding check の後に ORRERY_MCP_ENABLE_SEND=1 と ORRERY_DOT_BINDING_PATH を設定して serve を再起動し、4 ツールと 1 通の送信・返信読取を確認する。
- 書込み先が承認済みなら、ORRERY_DOT_RUNTIME_DIR="${AGENTSTACK_RUNTIME_DIR:-$HOME/.agentstack/runtime}" で serve を再起動し、persistent/<DotName>.json と .sock の自動生成、許可済み宛先からの自動通知、Dashboard の表示を確認する。
- 実行したコマンド、確認結果、止まった箇所をそのまま報告する。未完了を完了と書かない。
```

## 止め方・完全撤去・公式 URL・既知の制約

### 止め方と完全撤去

- 即時に止める: `"$PY" -m orrery_chatgpt_mcp.dot_server pause`。一時停止状態になり、`/healthz` は HTTP 200（`paused: true`）、MCP POST エンドポイントは HTTP 503 `{"error":"dot_paused"}` を返す。新規の外向き webhook 配送は停止する（すでに送信したバイトは取り消せない）。`dot_sink` はローカル受領・SQLite 同期・ACK を継続し得るが、外向き webhook 配送だけを抑止する。`resume` で戻る。残存マニフェストによる `exit 20` は `serve` が停止・異常終了している状態の挙動で、`pause` とは別だ。
- 送信だけ止める: `ORRERY_MCP_ENABLE_SEND=0` にして `serve` を再起動する。読み取りと通知は残り、`orrery_send_message` は非公開になる。
- 完全に撤去する順序:
  1. `serve` を Ctrl+C または隔離 tmux のセッション停止で止める。
  2. `"$PY" -m orrery_chatgpt_mcp.dot_binding retire --profile "$STATE_DIR/dot-binding.json"` で専用 identity を退役させる。token と binding profile と lock が消える（既に退役済みなら `already_retired`）。
  3. runtime ディレクトリの `persistent/<DotName>.json`・`persistent/<DotName>.sock`・`persistent/.<DotName>.sink.lock` を手動で削除する（停止中もマニフェストが残るため）。正確な `<DotName>` だけを対象にする。
  4. `tmux -L dot-bridge kill-server` で隔離ソケットのサーバーを止める。**`-L dot-bridge` を省いて `tmux kill-server` を実行しない。** 既定の tmux サーバーと無関係なセッションまで止まる。
  5. 専用 `$STATE_DIR` が不要なら、pairing secret・作成 journal（`dot-create-journal.json` は生の `registration_token` を含む秘密で、`dot_binding retire` は消さない。退役後も共有・貼付せず、ここで安全に削除する）・ローカル DB を含めて削除する。ChatGPT 側の Plugin 登録と Secure MCP Tunnel も人が削除・停止する。

### 公式 URL

- [MCP Events](https://developers.openai.com/plugins/build/mcp-events)
- [Secure MCP Tunnels](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels)

### 既知の制約

- 対応は `project` / `instance` スコープ、`http_bearer_mode: "disabled"`、loopback HTTP のみ。
- 遠隔宛先への送信は Peer Mail が名前ベースのため、Dashboard の peer snapshot と数値 ID による事前検査にとどまる（`identity_guarantee: precheck_only`）。受理は相手の実行完了を保証しない。
- 受信箱の同期は 1 回の fetch が `limit=1000` の窓を使う。窓が満杯なら `window_overflow` と `gap_count` に記録され、取りこぼしの可能性を表す。`orrery_read_inbox` の 1 回の返却は最大 50 件だ。
- 終了処理の `close` はバックグラウンドの同期・配送スレッドの join を待つ（event worker は最大 12 秒の timeout 付き、event-sink のスレッドは終了まで join）。処理中のネットワーク呼び出しがあると終了が待つ。
- event-sink への配送 helper（`agentstack-persistent-deliver`）は、event-sink のとき待ち時間を最大 2 秒に制限する。2 秒以内に `accepted` を確認できないと終了コード 20 になり、`mail-watcher` は再試行用に保持して tmux へフォールバックしない。
- 自動通知の購読は最大 24 時間で期限切れになる。本文は通知に含まれないため、dot が必要に応じて `orrery_read_inbox` で読む。
