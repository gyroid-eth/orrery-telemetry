# API reference

> English version: [api.en.md](api.en.md)

[前: Dashboard](https://github.com/gyroid-eth/orrery/blob/master/docs/dashboard.md) · [README に戻る](../README.md) · [次: 設定](https://github.com/gyroid-eth/orrery/blob/master/docs/telemetry-configuration.md)

## 基本

DeepSeek / Local と OpenCode Go は、opt-in と検証済みの native runtime 設定が揃うと標準 spawn の候補に加わります。
`/assets/deepseek.svg` は無効時404・有効時200。残高型はAPI 21の既存 `/api/quotas` に載せる。

base URL:

```text
http://127.0.0.1:8770
```

response body は、画像と HTML を除き JSON です。dashboard 自体に login layer はありません。`AGENTSTACK_BIND_HOST=0.0.0.0` を使うときは trusted LAN / VPN に限定してください。

全メソッド・全パスで固定の `Host` を検査し、不信・欠落・重複・不正な Host や重複 Origin、絶対形式 request-target の authority 不一致を dispatch 前に HTTP 403 で拒否します。既定の許可先は実待受ポートの `127.0.0.1` / `localhost` / `[::1]` です。LAN / VPN 向けの固定 origin は [`AGENTSTACK_DASHBOARD_ALLOWED_ORIGINS`](https://github.com/gyroid-eth/orrery/blob/master/docs/telemetry-configuration.md#lan--vpn-から使う場合の-host-設定) に明示します。Host は認証の代わりにはなりません。

全メソッド・全パスで、存在する Origin は検証済み Host に対応する origin と照合します。`Sec-Fetch-Site: cross-site` は navigation 以外を拒否します。CLI・hook・proxy は Origin を送らず利用できます。休眠中の global mode の公開 static GET/HEAD にも同じ要求元検査を適用し、その他の global route は既存の operator capability 検査を継続します。[ローカル HTTP の信頼境界](local-http-security.md)も参照してください。

すべての POST endpoint は `Content-Type: application/json` と JSON object body が必須です。browser request は `Origin` / `Sec-Fetch-Site` が same-origin でなければ HTTP 403、CLI は両 header を送らない場合に利用できます。simple-form CSRF を受け付けないための共通 guard です。

POST の Origin は、検証済み Host に対応する固定 origin とだけ照合します。scheme・host・port を照合し、HTTP `80` / HTTPS `443` の省略と大文字小文字を正規化します。別の許可済み Host の origin を送っても拒否します。Host 検査の拒否応答は、通常の API JSON ではなく HTTP error body の場合があります。

失敗は原則:

```json
{"ok":false,"error":"reason"}
```

で HTTP 400 です。media type 不一致は HTTP 415、cross-origin POST は HTTP 403、存在しない route は HTTP 404、spawn catalog source が読めない場合は HTTP 503 です。

## Route 一覧

| Method | Path | Request | Response |
| --- | --- | --- | --- |
| GET | `/` | optional `?embed=1` | dashboard HTML |
| GET | `/api/version` | なし | `{name, version, api, session_action_revision, resume_target_proof, reconfigure_v1, effort_change, connection_efforts, machine_resources, scope_mode, mail_instance_id?, commit?}` |
| GET | `/api/spawn-names` | なし | name / dir / provider catalog |
| GET | `/api/spawn-worktrees` | `path`（`X-Orrery-Worktrees: 1`） | Git リポジトリの既存 worktree・新規作成可否（`create`・`create_reason`） |
| GET | `/api/model-load` | `name`（任意） | `name` あり: その子が待つモデル `{supported, load}`。なし: 読み込み中のモデル `{loads}`。鍵の要らない Local の接続だけ |
| GET | `/api/name-status` | `name` | exact identity status |
| GET | `/api/suggest-name` | `scientist` | verified `Adjective-Scientist`（要求形。実登録名は register 応答の read-back が正） |
| GET | `/api/fs/dirs` | optional `path` | root-scoped child directories |
| GET | `/api/fs/dir-search` | `q`, `under`（任意） | 作業フォルダ名の検索（API 41） |
| GET | `/api/agents` | なし | `{ts, agents}` |
| GET | `/api/machine-resources` | なし | [マシンの状態とブラウザー](#machine-resources) |
| POST | `/api/machine-resources/browsers/close` | `{id}` | 自動化ブラウザーへのローカル終了要求（`machine_resources: true`） |
| GET | `/api/peer-snapshot` | なし | 接続コンピューター・エージェント・メッセージと `parent_party`（API 73） |
| GET | `/api/peer-waiting` | なし | `{version, machines}`。通知用の接続状態、識別情報、付箋、活動状況、対応先のモデル操作結果。未到達なら `fresh: false`、`agents: []` |
| GET / POST | `/api/computer-use` | operator capability | [起動世代の権限](#computer-use-api) |
| GET | `/api/agents/<name>/history-binding` | なし | `{ok, agent}`（1人分の会話の記録の binding、API 36）。`<name>` に `/api/find` が返す `record` を渡すと、終わった会話の binding |
| POST | `/api/find` | `{words, next?}` | `{ok, hits, next, back, unnamed, unread}`（この機体の会話の記録を探す。loopback だけ。約 4 秒で止め、`next` で続ける） |
| GET | `/api/unpushed-work` | `name` | [作業フォルダーごとの、push していない作業](#get-apiunpushed-work)。この PC の中からだけ読める |
| POST | `/api/switch` | JSON | 同じ名前のまま別のプロバイダーで続ける |
| GET | `/api/graph` | `days`, `all`, `reader`, `similarity`, `similar_to` | `{nodes, edges, spawn, timestamp_diagnostics, degraded, ts}` |
| GET | `/api/history` | `session`, `limit` | transcript events |
| GET | `/api/agent-history` | `name` または `names`, `hours`, `include_pane_states` | agent event timeline |
| GET | `/api/edge-messages` | `a`, `b`, `limit` | 二者間 messages |
| GET | `/api/mail/topic` | `topic`, `limit`, `before_id` または `after_id` | 1 つの topic の messages と全宛先（API 80） |
| GET | `/api/mail/terminal-delivery` | `ids` | Mail の知らせが、宛先の端末に出たか |
| GET | `/api/messages-since` | `since`, `limit` | live mail events |
| GET | `/api/annotations` | なし | role / group / task map。[待ちの登録](#declared-waits)が有効なら `waits` も |
| GET | `/api/deliverables` | `agent` | vault deliverables |
| GET | `/api/custom-portraits` | なし | custom portrait map |
| GET | `/api/term` | `session`, `lines` | tmux capture |
| GET | `/api/mail-watcher-health` | なし | watcher / signal health |
| GET | `/portrait` | `name`, `hi` | PNG または fallback SVG |
| GET | `/assets/<file>` | `.svg` / `.png` の basename | static asset |
| POST | `/api/jump` | `{session, open?, model?, base?, tools?, resume_expected?}` または `{session, speed, expected_start}` | open / focus / resume action、または稼働中の Codex の速さの切り替え |
| POST | `/api/exit` | `{session}` | graceful exit action。`interrupt:false` は dsh・Hermes の作業を中断せず、作業中なら断ります |
| POST | `/api/kill` | `{session, mode}` | kill / retire action |
| POST | `/api/annotate` | `{name, role?, group?, task?}` または `{name, wait}` | saved annotation、または[待ちの登録](#declared-waits) |
| POST | `/api/peer-relay/<machine>/api/agent-role` | `{name, role}` | 接続先の role を保存または解除（API 73） |
| GET | `/api/peer-relay/<machine>/api/machine-resources` | なし | 接続先の負荷と自動化ブラウザー（`machine_resources: true`） |
| POST | `/api/peer-relay/<machine>/api/machine-resources/browsers/close` | `{id}` | 接続先の自動化ブラウザーへの終了要求（`machine_resources: true`） |
| GET | `/api/peer-relay/<machine>/api/model-inventory` | なし | 接続先のローカルモデル一覧と利用状況（直接検出・`model-profiles.json`・`ORRERY_MODEL_COMMAND` を併用可。同一接続では `ORRERY_MODEL_COMMAND` を優先） |
| POST | `/api/peer-relay/<machine>/api/model-control` | `{token}` | 接続先のローカルモデルの載せる・降ろす要求（512 byte 上限） |
| GET | `/api/peer-relay/<machine>/voice/status` | `X-Orrery-Voice: 1`（WebSocket・`orrery-voice-v1`） | 接続先の音声リレー状態（loopback・`Origin` なし） |
| GET | `/api/peer-relay/<machine>/voice/ws` | `X-Orrery-Voice: 1`（WebSocket・`orrery-voice-v1`） | 接続先の音声 WebSocket 中継（loopback・`Origin` なし） |
| GET | `/api/worktrees` | 任意（`X-Orrery-Worktrees: 1`） | Worktrees 一覧（`/detail`・`/history`・`/inventory`・`/revision`・`/peers`・`/peers/revision` も同様） |
| GET | `/api/worktrees/export` | 任意（`X-Orrery-Worktrees-Export: 1`） | Worktrees の共有用出力（`/export/revision` も同様。`Origin`・`Referer`・`Cookie`・`Sec-Fetch-*` は 403 で拒否） |
| POST | `/api/worktrees/title` | JSON（最大 4096 byte・`X-Orrery-Worktrees: 1`） | 仕事名の保存または表示対象リポジトリ設定（`repos`） |
| POST | `/api/worktrees/translate` | JSON（最大 65536 byte・`X-Orrery-Worktrees: 1`） | Worktrees の題の翻訳設定・バッチ翻訳 |
| POST | `/api/spawn` | spawn payload | child launch result |

## Machine resources

標準 Dashboard は macOS と Linux／WSL で `GET /api/version` に `machine_resources: true` を返します。Cockpit はこのフラグが `true` のときに本機能を有効にします。直接呼ぶ場合はその Dashboard が動くホストが対象です。

`GET /api/machine-resources` は約 4.5 秒間サンプルを共有します。更新中に最後のサンプルがあれば、その結果をすぐ返します。`ts` は観測時刻の Unix 秒です。`pressure` は `cores`、1 分平均の `load1`、`load_per_core`、`memory_available_bytes`、`memory_total_bytes`、`tmp_free_bytes`、`tmp_total_bytes` を返します。取得できない値は `null` です。macOS の利用可能メモリは free、inactive、speculative ページからの推定値です。Linux は `MemAvailable` を使います。

GPU 使用率を取得できた場合は `pressure.gpu_utilization_percent` を返します。0〜100 の整数で、複数の GPU では取得できた値の最大を返します。macOS は `IOAccelerator`、Linux／WSL は `nvidia-smi` を使います。この値は中継の応答にも含まれ、飽和の判定には使いません。

Linux／WSL で `/tmp` が tmpfs としてマウントされている場合、`pressure.tmp_in_memory` は `true` です。その他の場合は `false` です。

`commits` は、そのマシンで動いている版です。`telemetry` は `GET /api/version` の `commit` と同じ値、`cockpit` は cockpit が起動時に記録した commit です。分からない方は省き、どちらも分からなければ `commits` もありません。この値は中継の応答にも含まれるので、つないだマシンの版を比べられます。

`browsers` の各行は `id`、`pid`、`kind`（`headless`／`automation`）、`agent`、`owner_active`、`age_seconds`、`cpu_percent`、`rss_bytes`、`can_close` を持ちます。対象はヘッドレスの Chromium 系ブラウザーと、`--remote-debugging-port`、`--remote-debugging-pipe`、`--enable-automation` のいずれかが付いたブラウザーです。持ち主は観測したプロセスの親子関係を優先し、そこから判定できない場合はブラウザーの作業ディレクトリが属するエージェントの worktree を使います。稼働時間、CPU、RSS はブラウザー本体の `ps` 値です。持ち主、稼働時間、または所有者の生存状態が不明なら該当する値は `null`、プロセス一覧の取得に失敗すると `browsers` が `null` です。

`POST /api/machine-resources/browsers/close` はループバック接続から一覧の `{"id":"…"}` を受け付けます。登録済みエージェントの子孫として観測された自動化ブラウザーが対象です。PID 1、または Linux／WSL で Dashboard と同じ UID の `systemd --user` に引き取られ、持ち主の終了を確認できた場合に閉じられます。終了要求の直前に持ち主とプロセスの実体を再確認し、対象に SIGTERM を一度送ります。HTTP 200 の `{"ok":true,"state":"signal_sent"}` はシグナルの送信結果です。ループバック以外の接続は 403、対象が消えた場合は 404、持ち主やその終了を確認できない場合など、停止条件を満たさない場合は 409 を返します。プロセス一覧やシグナル送信を利用できない場合は 503 を返します。

手元の Dashboard のループバック接続から `/api/peer-relay/<machine>` を両方のパスの先頭に付けて呼べます。`<machine>` は `/api/peer-snapshot` の `peer_id` です。Peer Mail が mTLS で接続を認証し、接続先の Dashboard が自身の計測結果を返し、終了条件を再確認します。POST には同じ peer の GET で得た `id` を使います。接続先のマシンリソース API または中継が未対応なら 404 `machine_resources_unsupported`、接続先の Peer Mail に接続できなければ 503 `peer_relay_unavailable`、接続先の Dashboard に接続できなければ 503 `dashboard_unavailable` を返します。対象が消えた場合は 404 `browser_not_found` を返します。

中継した終了要求が 503 を返した場合は、宛先で処理済みの可能性があるため、再試行する前にブラウザー一覧を取得し直してください。

`saturation_reasons` は `load`（コアあたり 1.5 以上）、`memory`（利用可能量が総量の 5% 未満）、`tmp`（空き容量が 1 GiB と総量の 5% の小さい方を下回る）の該当項目です。飽和が 60 秒続くと、親がおらず稼働中の子を持つローカルエージェントに Mail を 1 通送ります。Mail が送信を明示的に拒否した場合は次の候補に送ります。すべての閾値を評価できる正常な状態が 5 分続くと、次の飽和で再び通知できます。本文に CPU または RSS の大きいプロセスと分かる範囲の持ち主を載せます。

## computer use API

API 42 の computer use は、標準の子が `orrery-screen` を選択したときに利用できます。[準備と確認手順](https://github.com/gyroid-eth/orrery/blob/master/docs/computer-use.md)

macOS では `list_windows` の `displays` に接続中の画面の `display_id` と範囲（左上の `x`、`y` と `width`、`height`、単位はポイント）が入ります。Control では `move_window(pid, window_id, display_id)` で指定した窓を同じ大きさのまま画面中央に移せます。画面を外したら一覧を取り直してください。起動時の位置は変わりません。移動に失敗し `on_current_space` が `false` の場合は、別の Space にあるためその Space を 1 回表示すれば移せる旨を返します。その他の理由やアプリの制約で移せない場合は、一覧で位置を確認してください。Windows と Linux にはこの追加機能はありません。

同じ `computer_use`／`browser_mode` の値を送る permission は、値を変えずに再起動する要求として扱います。
macOS の `POST /api/spawn` は、生成する Claude Code、Codex CLI、dsh、Hermes、Antigravity CLI で `tools.screen` の `read`／`operate` を既存の `orrery-screen` に割り当てます。サーバー名省略、`orrery-screen`、従来の `cua-driver` 指定で同じ経路を使います。`tools.mcp:["orrery-screen"]` は初期値 Off です。

| Method | Path | 資格 | Request と Response |
| --- | --- | --- | --- |
| GET | `/api/computer-use` | operator | クエリなしで `{launches: [...]}`。対象の4項目を指定すると、その起動の権限を返す。 |
| POST | `/api/computer-use` | operator | JSON の対象4項目と `computer_use: off / view / control`。変更後の値を返す。 |
| GET | `/api/computer-use/events` | operator | 対象4項目をクエリで指定。`{calls: [...]}`。 |
| GET | `/api/computer-use/child` | 世代の子資格 | クエリなし。自身の `project`、`runtime`、`generation`、`computer_use`、`source`。 |
| POST | `/api/computer-use/child/events` | 世代の子資格 | relay が開始と終了を記録する。権限の変更には使えない。 |

対象4項目は `project`、`runtime`、`agent`、`generation` です。`source` は初期 Off の `default`、起動時に指定した `launch`、人が変更した `operator` のいずれかです。資格は HTTP `Authorization: Bearer …` に渡します。対象が一致しなければ HTTP 404、資格が異なれば HTTP 403 です。operator に返す直近の記録は全体で200件までで、各行は `call_id`、`agent`、`tool`、`started`、`finished`、`result` を含みます。終了が受信できなければ `finished` と `result` は null になります。

`orrery-screen` の道具は、引数が定義に合わないときと合計 64 KiB を超えるときに、引数名と守る条件（型・範囲・件数・必須の引数など）を返します。文末の「許可の問題ではありません。」は、承認ではなく引数を直せばよいという意味です。渡した文字列や定義に無い引数の名前は応答に含めません。記録の `result` はこれまでどおり `denied` です。

## GET `/api/version`

```bash
curl -s http://127.0.0.1:8770/api/version
```

```json
{"name":"orrery-telemetry","version":"2026.09.16.1","session_action_revision":true,"resume_target_proof":true,"effort_change":true,"connection_efforts":true,"machine_resources":true,"scope_mode":"instance","mail_instance_id":"<mail-instance-id>","api":<api-generation>}
```

version の解決順は [インストール](https://github.com/gyroid-eth/orrery/blob/master/docs/telemetry-install.md#version)を参照してください。

- `version`: いつの配布物か（`YYYY.MM.DD`、同日の追加リリースは `YYYY.MM.DD.N`。[CHANGELOG](../CHANGELOG.md)）。互換性の約束ではありません
- `api`: この API を使う側（[ORRERY cockpit](https://github.com/gyroid-eth/orrery) など）との**互換の世代**です。今ある endpoint や field の**意味を変える・消す**ときだけ 1 つ上げ、[changelog の断片](../changelog.d/)に書きます（release 時に CHANGELOG へ集約。[貢献・release 手順](../CONTRIBUTING.md#changelog-fragments-and-releases)）。release のたびにも、足すだけのときにも上げません。足すだけの機能を、cockpit などが古い版と見分ける必要があるときは、`effort_change` のような名前の印をこの返事に足します。利用者は、必要な機能があるかを `version` の日付ではなく、名前の印で判定してください。印の無い以前からの機能は `api` で判定します（cockpit は、`api` が必要な世代に足りないと起動時に警告します）。この運用は `api` 2 からで、それより前の版はどれも、中身にかかわらず 1 を返します
- `commit`: 動いている dashboard を入れた orrery-telemetry の commit（40桁）。手元に変更がある checkout や、それ自体が Git の checkout ではない配布物から入れたときは、この項目がありません。install がファイルを写し始めてから commit を記録するまでの間に止まり、その後に dashboard が起動したときも同じです

- `scope_mode` は API 62 から通常 Dashboard が返す Mail のスコープです。**`instance`（新しい方式・新規 install の既定）** は `mail_instance_id` で識別する単一の Mail 台帳、**`project`（古い方式・既存環境で維持）** は従来の project 単位の台帳です。`scope_mode` が無い旧応答は `project`（古い方式）として扱えます。範囲の判定には `scope_mode` を使います。instance 設定と Mail DB が一致しない場合は `503 mail_instance_scope_unavailable` を返します。`runtime_mode` と `capabilities` は返しません。

API 86 のローカル一括変更は、/api/version の `reconfigure_v1` と対象行の `reconfigure_v1.enabled` がともに真の場合のみ利用できます。管理済みの親なしセッションが対象です。別 PC には転送しません。

`POST /api/jump` に session、runtime_mode=legacy、open=false、expected_start（停止済みなら stopped）、check_only=true、permission={history_session_id,reconfigure} を送ります。reconfigure の model、effort、access、browser_mode、computer_use は省略すると維持されます。拡大時は before、after、expands を明示して確認します。90 秒以内に check_only=false と permission.review で予約します。稼働中は返された operation を `POST /api/exit` に添え、元の要求に permission.operation と permission.stop_proof を追加して再開します。停止済みは予約と同時に再開します。再送はできません。

各段階でループバックと operator Bearer を検証します。同一 UID で無制限に動くプロセスはこの秘密を利用でき、本人操作と区別できません。OS レベルのプロセス分離は提供しません。

API 85 では、既存の Peer Mail 中継に、手元の cockpit 用の WebSocket 経路 `/api/peer-relay/{machine}/voice/status` と `/api/peer-relay/{machine}/voice/ws` が加わります。どちらも `orrery-voice-v1` サブプロトコルが必要です。送信側の dashboard、受信側の Mail サービス、両側の cockpit を更新してください。スマホからのアクセスはオフのまま使えます。

ChatGPT の読み取りアダプターが対応する API 世代は、[`SUPPORTED_APIS`](../integrations/chatgpt_mcp/src/orrery_chatgpt_mcp/model.py) にあります。API 世代を検証してから次の範囲で読みます。

Dashboard を更新する前に、同梱 MCP アダプターを先に更新し、再起動してください。旧アダプターは、対応していない新しい API 世代に接続すると、一覧の読み取りも停止します。

| アダプターと Dashboard | 結果 |
|---|---|
| 更新済みアダプター、`scope_mode: instance`（新しい方式） | `ORRERY_MCP_PROJECT_KEY` を外し、一致する Mail instance を読み取り |
| 更新済みアダプター、`scope_mode: project`（古い方式） | 明示した project で読み取り |
| 更新済みアダプター、`scope_mode` がない旧 Dashboard（古い方式） | 明示した project で読み取り |
| 旧アダプター、新 Dashboard（両方の範囲） | 未対応の API 世代として停止。checkout を更新して `serve` を再起動 |

### 同梱 Mail の識別子（API 12）

API 12の配布物では、同梱 ORRERY Mail の MCP `health_check` が `server_instance_id` を返します。これは管理 socket の inspect と同じ永続 UUID で、秘密や認証の代わりにはなりません。常駐 daemon は両方の transport の UUID と確認済みの connection pin を照合し、field の無い旧 build や不一致では停止します。既存の `status` / `environment` / `http_host` / `http_port` は維持します。これは dashboard の新しい HTTP route ではありません。[専用 binding と通知](daemon-agents.md)を参照してください。

### Mail に直接つないでファイルを表示する

loopback の ORRERY Mail に直接つないだセッションは、MCP の `tools/list` で `show_files` を確認できます。`paths` に絶対パスを1〜8個渡します。相対パスは理由付きで拒否します。応答の `files` はファイルの有無・種類・サイズを示し、`present` には OS の権限で読み取れる通常ファイルのパスが入ります。読み取り権限がないパスには `reason` が付きます。

cockpit とスマホは記録された `show_files` の絶対パスについて、作業フォルダーの外にあるテキストや画像も preview できます。プレビューは OS の権限・ファイルの種類・サイズ・シンボリックリンクを検査します。束縛済み proxy での相対パスの扱いは [Codex App のツール契約](https://github.com/gyroid-eth/orrery/blob/master/docs/codex-app.md#agent-の利用手順)を参照してください。

## GET `/api/quotas` — 任意のDeepSeek残高（API 21）

dsh opt-inが有効な時だけ `providers` に `provider: "dsh"` を加える。
無効時は取得せず、既存のquota応答の形も変えない。
残高型は `measurement_kind: "balance"`、`buckets: []` とし、
`balance` に `currency: "USD"`、`total_balance`（金額文字列又はUSDなしのnull）、
`is_available` を持つ。CNYは返さない。金額の原精度を保持する。
`is_available: false` は取得成功で利用不可という意味であり、通信失敗とは区別する。
失敗・未取得では `status: "unavailable"`、`balance: null`、固定の理由codeを返す。
0円や百分率bucketへ置き換えない。`observed_at` / `last_observed_at` / `checked_at`
で取得時刻を示し、4分cacheを使う。鍵・Keychainの応答・HTTPの生エラーは返さない。

取得workerだけがKeychainの `deepseek-api` を読み、dashboardのenvへ鍵を入れない。
既存の同一origin検査とglobal operator admissionはそのまま使う。
[公式の残高API](https://api-docs.deepseek.com/api/get-user-balance/) と
[取得・実確認の手順](dsh-stage-a.md)も参照。

## GET `/api/quotas` — Codex を複数の場所で使い分けている時の使用量

`AGENTSTACK_CODEX_HOMES` に、名前と、既にある `CODEX_HOME` の場所を組にして書くと、場所ごとの使用量を並べて返します。既定は未設定で、そのときに読むのは、今までどおり1つだけです。**使用量を読むだけの設定で、エージェントを起動するアカウントは変わりません。**

`env.sh` の値を JSON で書くか、環境変数で渡して、`scripts/install.sh` を流します。常駐のダッシュボードにも渡り、次に流し直したときも残ります。空の値（`AGENTSTACK_CODEX_HOMES=''`）を渡して流すと、元に戻ります。

```sh
AGENTSTACK_CODEX_HOMES='{"work":"/demo/work","personal":"/demo/personal"}' scripts/install.sh
```

- 今使っている場所（`CODEX_HOME`、無ければ `~/.codex`）は、書かなくても、いつも一緒に返します。名前は `default` です。同じ場所が書いてあれば、その名前で1回だけ返します。
- 場所は、既にあるフォルダーの絶対パスか、`~` で始まるパスです。設定を読む時に、リンク先も含めて同じ場所が2回あれば、書き間違いとします。名前と場所の対応は Dashboard サービスの起動時に決まります。リンク先を変更したら、使用量を確認する前に Dashboard サービスを再起動してください。ブラウザの再読み込みだけでは、名前と場所の対応は更新されません。
- 名前は空にできず、前後の空白、見えない文字、`/`・`\`・`:` は使えません。`default` は、今使っている場所にだけ付けられます。
- 書き方、名前、場所のどれか1つでも使えない時は、足した分を全部読まずに、今使っている場所だけを返します。このとき、応答に `codex_homes_error: "invalid_config"` が付きます。書いた内容は、応答に入れません。

Codex の行の2つの項目は、次のとおりです。ほかの行は変わりません。

| 項目 | 値 |
|---|---|
| `provider` | 今使っている場所は `codex`、足した場所は `codex:<名前>` |
| `account_name` | 付けた名前。付けていない時は `default` |

- 1つの場所が読めなくても、ほかの行は返します。
- 同じ場所を読み取り中に別の問い合わせが来ると、その行は待たずに `status: "unavailable"`、`reason: "refresh_in_progress"` を返します。前回の値は付けません。設定を書いていない時も同じです。
- 読めなかった時に前回の値を返すのは、前の Codex の返事にアカウントの識別子があり、`auth.json` がその時から変わっていない時だけです。その枠の `value_status` は `previous` になります。枠がリセットの時刻を過ぎたら `unknown` にして、数字は返しません。
- 返事に識別子が無い時と、`auth.json` が無いなどで変わったかどうかを確かめられない時は、その回の値だけを返します。読み取りが終わった後の問い合わせでは、もう一度読みます。
- アカウントの識別子と場所は、応答とログに出しません。`auth.json` は、変わったかどうかだけを見て、中身は読みません。

## GET `/api/spawn-names`

標準のダッシュボードで名前が Auto、Browser と Computer use が両方 Off の場合は `GET /api/spawn-names?view=models` を使えます。名前・フォルダ・道具の探索を省き、通常と同じ providers を返します。旧版や Fresh では通常の応答も受け入れてください。起動時の検証は共通です。

API 65 は作業フォルダを制限した接続に `workspace_restricted: true` を返します。許可フォルダの外での `POST /api/spawn` は `connection_workspace_not_allowed` を返します。`GET /api/quotas` は OpenCode Go が設定されている場合に `opencode-go` の `rolling`・`weekly`・`monthly` の枠を返します。

API 66 は、紐づけを確認済みの会話の最後の turn が出力上限・API エラー・利用上限（契約・セッション・週次などの枠やクレジットの枯渇）で終わり、agent が作業中でなく、その終端の後に Mail の活動が無いとき、roster row の nullable な `act_state` に `stalled` を返します。row は `stall_reason`（短い英語1文）、`stall_reason_code`（`max_tokens`・`api_error`・`usage_limit`）、`stall_at`（UTC epoch 秒）も持ちます。記録に回復時刻があれば `stall_reset`（短い文字列）も付きます。stalled を付けるのは稼働中で入力待ち（`act_state: wait`）の子だけで、終了した子には付けません。正常終了・承認待ち（`ask`）・質問中（`question`）は変わりません。読めない記録や紐づけの無い記録は stalled にせず unknown のままです。抑制には既存の `mail_active` を使うため、親への送信とは限らず、何らかの Mail 活動で消えます。ローカルコマンドの記録（`/effort` の成功など）は新しい turn や指示として扱わないため、それだけでは stalled を解除しません。

同一 origin の `GET /api/spawn-workspace?provider=…&dir=…` は選んだフォルダの可否だけを `{"allowed":true}` または `{"allowed":false}` で返します。`relayed: true` の接続は Computer use と Browser の初期値を Off にします。

API 49 は `GET /api/spawn-names` にハーネス別の `browser_modes` を追加します。起動時に `tools.browser_mode` へ `off`、`temporary`、`personal` のいずれかを指定します。従来の Browser 指定との併用はできません。

Temporary を使えるとき、`GET /api/spawn-names` の `browser.temporary_browser_name` に選択したブラウザーの表示名が入ります。スマホの起動カタログは対応するハーネスに同じ項目を返します。「Temporary」に表示名を続け、名前が無いか空のときは「Temporary Chrome」を表示します。起動時は `browser_mode: "temporary"` を指定し、個人用ブラウザーの ID は省略します。実行ファイルの設定が無効な場合は `browser.temporary.override_reason` に理由を返し、自動探索を続けます。

カタログで ego lite を使える場合は、`tools.browser_mode: "ego"` とし、`tools.browser_auth`（`public` または `login`）か、カタログにあるプロフィールの ID を `tools.browser_profile` に指定します。ログイン用プロフィールが複数あるときは、使用する ID も指定します。

API 81 では、利用できない場合に `browser.temporary.reason`、`browser.harness_reasons`、`computer_use_reason` に理由を返します。Fresh の委任では Browser と Computer use の Off を明示できます。

API 58 は、Mac と WSL で Chrome DevTools MCP の My Chrome を使うハーネスに応じて、`personal_browser_status` に `{reason, unavailable}` を返します。理由がある間、cockpit の起動画面の自動選択は一時ブラウザー、利用できなければ Off になります。`unavailable: true` は接続先の Chrome が停止中か、リモートデバッグに接続できないことを示し、その場合だけ My Chrome を無効にします。Mac で Chrome が停止中の場合は `/Applications` と `~/Applications` を確認し、どちらにも Google Chrome が見つからなければインストール方法を案内します。確認の結果が更新されても、利用者が選んだ方式は保持します。

API 72 は、macOS と WSL2 の通常運用で、project と Mail instance の両方の `GET /api/spawn-names` に `browser.personal` を追加します。`id` は保存済みの設定、`choices` は両ホストで選べるブラウザー ID と表示名、`status_by_harness` はハーネスごとの状態です。状態は `{state, reason, unavailable}` で、`absent`、`stopped`、`debugging`、`approval`、`ready`、`permission`、`interop`、`timeout`、`unknown` を返します。`approval` では起動でき、接続は利用者がブラウザー上で許可します。My Browser の表示にはこの項目を使います。従来のカタログと ID を省略した起動リクエストは従来どおりです。

`GET /api/browser-prefs` は `personal_browser`、`public_profile`、`login_profiles` と、読み取り専用の対応フラグ `managed_personal_browser` を返します。既存セッションの権限変更で新たに My Browser を選ぶ場合、このフラグが `true` のときだけブラウザー ID を送ります。ブラウザーの既定は `chrome` です。同一オリジンの `POST /api/browser-prefs` は JSON の部分更新を受け付け、保存した値を `ok: true`、`version: 3` とともに返します。ID は `chrome`、`brave`、`edge` です。ego lite が停止中でもブラウザーの設定は保存できます。ego lite のプロフィールを更新するときは、起動中の ego lite に照会します。

`POST /api/spawn` の `tools: {"browser_mode":"personal","personal_browser":"brave"}` で、画面で確認したブラウザーを指定します。保存済みの設定と異なる場合や接続できない場合は起動を拒否します。Claude Code、Codex、dsh、Hermes、Antigravity は共通の DevTools MCP を使います。権限変更では、`permission` の `browser_mode: "personal"` と併せて `personal_browser` を指定します。会話の再開では、その後設定が変わっても起動記録の ID を使います。 スマホの New agent は同じハーネス別の状態とブラウザーを表示し、発行済みのカタログに対応する ID で起動します。ブラウザーは PC の Settings で選びます。

API 53 の macOS カタログは `computer_modes` に `off`、`view`、`control` を返します。View は `tools.screen.access: "read"`、Control は `tools.screen.access: "operate"` を使います。Off は明示した `tools` から画面の指定を外します。スマホの `/view/spawn` は選択を `computer` に渡し、旧クライアントの真偽値も受け付けます。Antigravity で利用できるブラウザーのモードは `browser_modes.antigravity` を参照します。

API 49 は dsh・Hermes の子へ Chrome DevTools を渡せる起動フォルダを、`dirs` と同じ表記の `native_browser_dirs` で返します。スマホは選択したフォルダが含まれる場合に Browser を表示します。起動時にも設定を検証します。

API33では `dynamic_models: true` / `model_source: server` の動的Localを追加します。pickerは設定した各endpointの `/v1/models` を明示取得し、静的検証・spawn POSTではmodel探索しません。各modelは生の `id`、任意の `display_name`、0始まり `url_index`、opaqueな `url_key`、`model_state`（`loaded` / `available` / `unloaded`）、`context` と由来 `context_source`（`server` / `override` / `default`）を持ちます。status欠損・未知・明示`unloaded`でも有効IDは選択できます。API 82から、`unloaded`は推論サーバーが最初のリクエスト時にロードする候補として扱い、Phoneは`Loads on first request`と表示します。自動ロードは推論サーバー側で有効にしてください。`Available` はロード済みの証明ではありません。URL別失敗は `endpoints[].reason` へ出し、取得失敗時に旧model行を現在値として返しません。URL・資格参照は公開catalogへ含めません。動的effortは未報告、helperはSame as mainです。実command生成・exact resumeでは選択URLだけを1回照合し、ID消失・取得失敗を拒否します。server modelの継続lockではありません。

API 27ではnative接続の`id`と`kind`を分けます。`id`は設定した接続先そのもの（例：`strata`と`strata-epyc`）、`kind`は`deepseek`または`strata`です（OpenCode Go の接続 `opencode-go` は `deepseek`）。catalogが返した`id`を`POST /api/spawn`の`provider`へそのまま送り、選んだ`model`と`harness`も送ります。同じmodel IDでも接続IDが異なれば別の接続先です。`label`と`server`は表示用で、経路の判定には使いません。旧`deepseek`/`strata`はそのまま使えます。[複数接続の設定](https://github.com/gyroid-eth/orrery/blob/master/docs/telemetry-configuration.md#native-connections)を参照してください。

API 23 では、明示設定された DeepSeek (`provider=deepseek`) と Local (`provider=strata`, `locality=local`) も標準 spawn の候補です。モデルの `harnesses` にある `available` と `efforts` / `default_effort` / `effort_source` を使います。能力はローカルの検証済み cache 由来で、試運転の effort 設定を既定値へ転用しません。通常の catalog は managed task mode や attempt ID を要求しません。runtime 未準備や opt-in 無効の候補を起動可能とは表示しません。

Claude provider の `model_source` は `override` / `local_cache` / `bundled`、`model_error` は明示設定の診断です。不正な明示指定ではClaudeの `models` は空になり、他providerは残ります。top-levelの `models` / `default_model` は同じClaude候補を返します。探索規則と権限の境界は [Claude model catalog](https://github.com/gyroid-eth/orrery/blob/master/docs/telemetry-configuration.md#claude-model-catalog) を参照してください。

query はありません。

```bash
curl -s http://127.0.0.1:8770/api/spawn-names
```
この GET は Antigravity のモデル候補を読む際に認証済みの `agy models` CLI を
起動する場合があります。そのため `/api/quotas` と同様、ブラウザー経由の
cross-origin 呼び出しは CLI を起動する前に拒否します。上記のローカル `curl`
は従来どおり利用できます。

Antigravity の `model_source` は `override`（`AGENTSTACK_GEMINI_MODELS`）/ `cli`（`agy models`）/ `bundled` です。`default_model` は候補の先頭で、`model_efforts` は候補の model ID の末尾から作ります。


```json
{
  "names": [
    {"name":"Curie","portrait":true,"status":"available"}
  ],
  "adjectives":["Windy","Curious"],
  "naming":"adjective-scientist",
  "dirs":["~","/path/to/project"],
  "models":[
    "claude-opus-5-5",
    "claude-sonnet-5-5",
    "claude-haiku-4-5-20251001",
    "claude-fable-5-1",
    "claude-sonnet-5",
    "claude-opus-5"
  ],
  "default_model":"claude-opus-5-5",
  "providers":[
    {
      "id":"claude",
      "label":"Claude",
      "program":"claude-code",
      "models":["claude-opus-5-5","claude-sonnet-5-5","claude-haiku-4-5-20251001","claude-fable-5-1","claude-sonnet-5","claude-opus-5"],
      "default_model":"claude-opus-5-5",
      "efforts":["low","medium","high","xhigh","max"],
      "effort_default":"",
      "model_efforts":{"claude-opus-5-5":["low","medium","high","xhigh","max"]},
      "model_effort_defaults":{"claude-opus-5-5":"medium"}
    },
    {
      "id":"codex",
      "label":"Codex",
      "program":"codex-cli",
      "models":["gpt-6.1-sol","gpt-6-sol","gpt-6-astra","gpt-5.6-sol","gpt-5.6-terra","gpt-5.6-luna","gpt-6-luna"],
      "default_model":"gpt-6.1-sol",
      "model_source":"bundled",
      "model_error":"",
      "model_note":"",
      "efforts":["low","medium","high","xhigh","max","ultra"],
      "effort_default":"xhigh"
    }
  ]
}
```

scientist rail の `status` は、その scientist と134語の adjective の組み合わせに少なくとも1件の空きがあるかを表します。全組み合わせが埋まると `occupied`、DB がない、または query に失敗すると `unknown` です。bare surname の登録有無だけでは決めません。

adjective は ORRERY Mail の正典 `SIMPLE_ADJECTIVES` Round 3 と逐語同期し、launcher・catalog・suggestion API が同じ source を使います。独自追加は strict deployment の name validation と乖離するため禁止です。

Codex は同梱候補にCLIローカルcacheの公開候補（visibility=list）を追加します。取得から300秒を過ぎても公開IDを一覧と別名の解決に使います。既定に astra などの別名を設定した場合も、許可された公開候補のうち版番号が最大のものを選びます。期限切れの情報で推論の段の指定、同梱候補の非表示は行いません。`AGENTSTACK_CODEX_MODELS` 明示時はその許可リストだけを使い、不正設定は `model_error` に返します。`model_source` は `bundled` / `local_cache` / `override` です。既定設定も許可リストもなく、起動対象 CLI が 0.159.0 以上か版不明なら、省略時のモデルは cache の公開候補の先頭（cache の `priority` 順）です。期限切れの cache でも同じです。公開候補が無い、CLI が古い、または許可リストがある場合は、CLI が 0.159.0 以上なら `gpt-6.1-sol`、古い版なら `gpt-6-sol`、版不明なら新鮮な catalog で初期判定します。その ID が選択された `CODEX_HOME` の cache に無ければ、`gpt-6.1-sol` → `gpt-6-sol` → `gpt-6-luna` → `gpt-5.6-terra` → `gpt-5.6-luna` の順で次の掲載候補へ下げます。既定を下げる判断には期限切れの cache も使いますが、古い CLI を GPT-6.1 Sol へ上げることはありません。使える cache や次の候補が無ければ従来の既定を維持します。正式 ID の明示要求は置き換えません。provider の `model_note` は優先する既定から変更が無ければ空文字列で、変更があれば変更前後と理由を伝え、期限切れの場合は取得日時と `codex` 起動による更新案内も含みます。cache の `identity` は現在のログインと照合しておらず、fallback は利用権限の証明ではありません。provider の `model_efforts` と `model_effort_defaults` はモデルIDをkeyとする辞書で、UIはこちらを優先します。新鮮な cache に新しい effort の段があれば、それも一覧に加えます。空のeffort一覧はCLI既定を使うため、effortを省略してください。詳細は [設定](https://github.com/gyroid-eth/orrery/blob/master/docs/telemetry-configuration.md#codex-model-catalog) を参照してください。

対応する provider は、モデル ID ごとの選択肢を `model_speeds`、初期値を `model_speed_defaults` で返します。現在は Codex の公開一覧に `priority` があるモデルで `["standard", "fast"]` を選べます。初期値は子向けの上書き、保存した設定、モデルの既定の順に決まります。空文字列なら初期値は不明です。選択肢が空の配列、または旧版などで欄がない場合は `speed` を送らないでください。

起動画面を開くときは同一オリジンから `GET /api/spawn-names?view=models&refresh=1` を呼びます。速度情報がないか、取得から300秒を過ぎている場合に、選択した Codex CLI に問い合わせます。通常の取得や起動時には問い合わせません。更新に失敗しても従来のモデルと Effort を選べます。

## GET `/api/name-status`

完全な identity 名を exact check します。

```bash
curl -s 'http://127.0.0.1:8770/api/name-status?name=WindyFermi'
```

```json
{"name":"WindyFermi","status":"available"}
```

`status` は `available / occupied / unknown` です。DB がない、query error、空の名前は fail-closed の `unknown` になります。この endpoint 自体は name syntax を検証せず、`POST /api/spawn` が別途検証します。HTTP status は結果にかかわらず 200 です。

## GET `/api/suggest-name`

scientist rail で選んだ suffix に、空きが確認できた adjective を server が付与します。

```bash
curl -s 'http://127.0.0.1:8770/api/suggest-name?scientist=Fermi'
```

```json
{"name":"WindyFermi"}
```

server は正典 adjective から最大20候補をランダム順で検査し、`available` を確認した最初の名前だけを返します。scientist が roster 外、または検査した候補がすべて occupied / unknown の場合:

```json
{"error":"no available name found"}
```

を HTTP 409 で返します。名前を手元で組み立てただけでは空きは分からないので、使う前に毎回この endpoint で確かめてください。

## GET `/api/fs/dirs`

作業フォルダの入力候補用です。cockpit の New Agent とスマホのフォルダ選びが使います。

```bash
curl -s 'http://127.0.0.1:8770/api/fs/dirs?path=/Users/me/code'
```

```json
{
  "path":"/Users/me/code",
  "dirs":[
    {"name":"project-a","path":"/Users/me/code/project-a"}
  ],
  "truncated":false
}
```

`path` を省略すると `AGENTSTACK_SPAWN_ROOTS` の先頭を使います。許可 root 外、`..` を含む path、存在しない directory には:

```json
{"path":null,"dirs":[]}
```

を返します。hidden directory と root 外へ出る symlink は除外し、名前順に最大 500 件を返します（page 側が入力中の prefix で絞るので、一覧全体が要ります）。501 件以上なら `truncated: true` です。

## GET `/api/fs/dir-search`

API 41 から利用できます。前後の空白を除いた `q` をフォルダ名に部分一致させます。大文字と小文字を区別せず、先頭一致を優先します。空の検索語には空の一覧を返します。`q` の省略、重複、255 文字超過、未知のパラメーターは HTTP 400 です。

```json
{"dirs":[{"name":"Project-A","path":"/workspace/experiments/Project-A"}],"truncated":false}
```

`AGENTSTACK_SPAWN_ROOTS` と、`AGENTSTACK_SPAWN_DIRS` に明示したプリセットを起点に、最大 4 階層を検索します。隠しフォルダ、`Library`、`node_modules`、`__pycache__`、`venv`、`vendor`、探索中に見つけたシンボリックリンクは除きます。最大 12,000 件のディレクトリエントリを調べ、探索結果を 20 秒間再利用します。候補は最大 30 件で、探索または候補の件数上限に達して一部を省いた場合は `truncated: true` を返します。

任意の `under` で起点のフォルダを指定できます。`/api/fs/dirs` と同じ許可範囲にある実在のフォルダから、その配下を最大 4 階層検索します。起点自身は候補に含めません。空、重複、4,096 文字超過、許可範囲外、または存在しない `under` は HTTP 400 です。除外対象のフォルダ配下からは候補を返しません。検索結果の `path` は絶対パスです。

## GET `/api/agents`

スマホの中継は、このマシンからクエリなしで一覧を取るときに `X-Orrery-Mobile-Roster: 1` を付けます。Dashboard は通常と同じ範囲・順序で、一覧と通知に使う欄だけを返します。たとえば `annot` は `role` だけで、`task`、`transcript_path`、再開用の情報は省きます。通常の全項目が必要な場合はこのヘッダーを付けないでください。旧版の Dashboard はこのヘッダーを無視し、旧版の中継は送信しません。どちらかが旧版の場合は従来の応答が中継の 4 MiB を超えることがあるため、両方を更新してください。

`last_active` は最後に記録された活動の時刻です。API 57 から、稼働中の tmux agent では tmux session、Mail の活動、紐づけを確認済みの会話記録のうち最も新しい時刻を返します。Claude・Codex・dsh・Antigravity は履歴ファイルの更新時刻、Hermes は該当する SQLite session の最後のメッセージ時刻を使います。会話記録の時刻を確認できないときは tmux と Mail の時刻を使います。`last_active_rel` はその相対表示です。現在の作業状態は `running` と nullable な `act_state` で確認できます。稼働中の行は `act_state=work` を所要時間やコンテキスト使用率が無い場合も返します。長い処理の間に記録が書き込まれないと、最終活動時刻は進まない場合があります。

`act_disp` は一覧に見せる状態です。ふだんは `act_state` と同じです。Codex の画面から状態を読めず `act_state` が `wait` になった時だけ、端末の題が作業中の印（`⠋` など）で始まり、Codex の process が動いていれば `work` になります。送信・割り込み・終了の判断には `act_state` を使ってください。`GET /api/graph` の node と、別のコンピューターの行にも付きます。スマホの snapshot には、`act_state` と違う時だけ付きます。旧版の応答には無いので、その時は `act_state` を見せてください。

`?name=<名前>` を付けると、その 1 人の行だけを作って返します。行の内容は、同じ `days` の全体の応答にあるその人の行と同じです。応答のトップレベルには、尋ねた名前が `name` として入ります。`name` があって `agents` が空なら、その名前の agent は一覧に居ません。名前は完全に一致した時だけ返し、`name` を付けた時の `scope` は無視します。空の名前と、2 つ以上の `name` は 400 `QUERY_INVALID` です。古い Dashboard は `name` を読み飛ばして全員分を返し、応答に `name` が付きません。利用者は、返った行から必ず名前で選んでください。

<a id="エージェントの実行情報legacyapi-41"></a>
### エージェントの実行情報（API 41）

各エージェント行に以下の表示用フィールドを追加します。`scope=live` にも含まれます。根拠のない値は `null` です。既存の担当ラベルは `annot.role`、使用率は `ctx_used` を使います。

稼働中の Claude Code と Codex CLI では、現在の起動に紐づく会話を確認できた場合、Claude の同梱 statusLine helper が現行 transcript に対して記録した使用率、または Codex の現在の起動・compact・rollback 以降にある直近の有効な `token_count` を優先します。取得できない場合はペインの表示を使います。`/api/graph` でも同じ情報源を使います。

| フィールド | 値 | 取得元 |
|---|---|---|
| `cwd` | 絶対パスまたは `null` | tmux のアクティブペインを優先し、検証済みの会話や起動記録で補完します。 |
| `model_id` | 正式 ID または `null` | Claude Code は本人の最後の assistant 記録、Codex CLI は入力欄直下の footer。Codex の表示名はローカルの catalog に一意な対応がある場合に変換します。dsh と Hermes は本人の起動記録を使います。 |
| `effort` | 文字列または `null` | Claude Code は最後の assistant 記録のターン値かセッション値です。同じセッションでローカルの `/effort` が成功すると、次の応答まではその設定値を返します。初回応答の前も同様です。Codex CLI と dsh は判読できる現在の footer を使います。Hermes の現在値は未確認です。 |
| `effort_unavailable`（API 74） | `unsupported`、`unreported`、または省略 | `unsupported` はモデルとハーネスの組み合わせに選べる段がない場合、`unreported` は能力を確認できない場合に返します。起動時のみ指定できる組み合わせは `efforts` に候補を返し、`effort_live` は有効になりません。 |
| `speed_live`、`speed` | `true` と `fast`、`standard`、`null`、または省略 | 稼働中の Codex CLI の会話で速さを切り替えられる行に `speed_live: true` が付きます。稼働中の CLI と新しいモデル一覧を書いた CLI がともに 0.175.0 以上で、そのモデルに Fast があり、Fast が有効な場合に限ります。`speed` は入力欄の下の footer を読んだ値で、読めない場合は `null` です。 |
| `harness_kind` | `claude`、`codex`、`antigravity`、`dsh`、`hermes` または `null` | 登録 `program` の CLI 名を正規化します。 |
| `ctx_window_tokens` | 正の整数または `null` | 会話に紐づく JSON にウィンドウサイズがあればその値を使います。ほかの場合は観測できた `ctx_window` を省略表示の精度で換算します。 |
| `computer_use` | `off`、`view`、`control` または `null` | 稼働中の Claude が `orrery-screen` を使う場合は現在の世代の権限を確認します。ほかの画面操作は記録された選択と標準構成の Cua Driver を確認します。 |
| `browser_use` | 真偽値または `null` | 記録されたブラウザー選択や有効な Chrome 用 MCP の設定を確認します。会話だけで再開した Claude は、その起動での指定を使います。 |
| `parent_state` | `child`、`top` または `null` | tmux の明示的な親名、現在の起動に対応した記録、永続プロファイルを使います。 |
| `parent_agent` | 親の名前または `null` | 親名を確認できた子にだけ返します。 |
| `open_stickers` | `{count, since}` または `null` | 本人が出した未回答の付箋の数と、いちばん古い付箋を出した UTC epoch 秒です。無ければ `count: 0`、`since: null`。`null` は 0 ではなく、読めないという意味です。稼働中の行に付き、停止中の行には未回答の付箋がある時だけ付きます。付箋の文は含みません。ペア機の稼働中の行にこの項目が無い時は、相手がまだ対応版ではありません。 |

`orrery-screen` の権限を変更すると、次回の一覧取得時に現在の値を返します。ほかの権限は起動時の設定を示します。サーバーの接続状況や OS の許可は検査しません。

API 52 の旧運用の `GET /api/agents` は、起動記録のない稼働中の Claude Code／Codex CLI の状態を `permission_source: "process"` とともに返します。対象の引数と子孫プロセスからローカルの Cua Driver と Codex の Chrome DevTools を確認し、Claude では明示の `--chrome`／`--no-chrome` を読みます。プロセスや引数、画面 relay のモード、Claude の Chrome フラグを確認できない場合、`computer_use` または `browser_use` が `null` になり、短い英語の `computer_use_reason`／`browser_use_reason` が付きます。スマホの Reader にも現在値と理由が届きます。観測の対象は指定のローカルの道具と起動フラグです。接続状態、OS の許可、他の MCP サーバーは観測の対象外です。

API 60 の `GET /api/agents` は、起動を照合できる行に `session_action_revision` を返します。対応する `GET /api/version` には `session_action_revision: true` が付きます。`session_action_pane` で停止後に残った同じ端末も照合できます。Cockpit が確認した `session_action_revision` を `expected_start` として `POST /api/exit` または権限変更の `POST /api/jump` に渡すと、実行側が現在の起動を照合します。権限変更で tmux セッションのない停止状態を確認した場合は `expected_start: "stopped"` を渡せます。

`speed_live: true` の行は、`POST /api/jump` に `session`、`speed`（`fast` または `standard`）、`expected_start`（その起動の `session_action_revision`）を渡すと、その会話の速さを切り替えます。Codex の `/model --speed=…` を入力欄から送るので、入力欄が空で、質問・承認・選択の画面や貼り付けの途中でないときに送ります。作業中でも送れて、Codex が受け付けると次の返事から効きます。`pending: true` はコマンドを送ったことだけを示します。切り替わったかは `speed` で確かめます。送った直後に Codex がそのモデルの速さは使えないと返した場合は `error_code: "speed_unavailable"`、送れなかった場合と、送ったが確認できなかった場合は `speed_not_live` と理由を返します。

Cockpit が対応している場合、Phone Reader の `GET /view/terminal` に `session_speed: true` が付き、`POST /view/terminal/session` の `action: "speed"` に `epoch`、一度だけ使える `ticket`、`value`（`fast` または `standard`）を渡せます。

API 63 の roster は、両方の権限を変更できる行に `permission_batch: true` を返します。`POST /api/jump` の `permission` に `history_session_id` とともに `computer_use` と `browser_mode` を渡すと、1回の検証と1回の再開で両方を適用します。片方の変更と旧形式の `browser_use` も引き続き使えます。

API 53 の Antigravity は `permission_source: "launch"` とともに権限を返します。稼働中で現在の起動世代と照合できたときの画面権限は relay の実効値で、`computer_use_source: "relay"` が付きます。保存した選択を使う場合は `computer_use_source: "launch"`、ブラウザーの選択には `browser_use_source: "launch"` が付きます。値を確定できない場合は `null` と理由を返します。

<a id="生成速度legacyapi-67"></a>
### 生成速度（API 67）

照合済みの会話に新しい測定値があれば、`decode_tps`、`decode_avg_tps`、
`decode_source`（`stream`、`engine`、`request`）、`decode_at`（UTC epoch 秒）、
`decode_active`、`decode_estimated` を返します。測定値が未来、非有限、
300 秒より古い、または欠損・照合不能の場合は一式を省略します。平均だけが
未計測なら `decode_avg_tps` は `null` です。

- dsh は現在のセッションの出力 stream を計測します。usage が来るまでは文字数
  から推定し、usage が無い完了値も `decode_estimated: true` になります。
  エンジンから速度が届けば優先します。平均には現在の起動・セッションで
  usage を確認できた要求だけを含めます。
- Claude Code は複数の assistant block があれば最初と最後の時刻差を使い、
  0.5 秒未満の区間は計測対象から外します。block が 1 つの場合は直前の
  user メッセージまたは tool result から計測します。Codex CLI は token count
  の時刻差を使い、累積使用量が増えていないクォータ情報の再通知は除外します。
  両方の平均はログ末尾 64 KiB に含まれる有効な要求の出力 token 合計を、
  それらの所要秒数の合計で割った値です。`decode_active` は `false` です。

- API 69 は稼働中の Hermes と Antigravity も対象にします。Hermes は完了した
  モデル要求の出力 token と所要時間、Antigravity の対話セッションは観測できた
  モデル応答の出力 token と呼び出しの経過時間を使います。どちらも照合済みの
  会話と現在の起動に属するサイドカーのみを読み、`decode_source: "request"` と
  `decode_active: false` を返します。Antigravity の時間は観測値のため
  `decode_estimated: true` です。ヘッドレスの記録は保存され、
  対話 roster には含まれません。

<a id="コンテキスト交代の根拠データlegacyenvelope-version-1"></a>
### コンテキスト交代の根拠データ（envelope version 1）

POSIX の Dashboard では、`GET /api/agents?scope=live` に `X-Orrery-Context-Rotation: 1` ヘッダーを付けると、応答のトップレベルに `context_rotation_evidence_version: 1` を返します。このヘッダーがなければ、従来の応答フィールドと観測経路を使います。根拠データの version は Dashboard 全体の API 世代とは独立しています。fresh と global ではこの根拠データは利用できません。

`context_rotation_evidence` は、稼働中で管理下にある一時的な子、その現在の親・Mail 所有者・プロセス世代、および未完了の担当に対する安全な区切りの明示記録を照合できた行に付きます。常駐、独立セッション、子孫のいる親、作業中・停止済み・退役済み・停止状態・圧縮中・承認待ち・質問中は対象外です。入力待ちの表示だけでは担当の状態や区切りを確認できません。

| フィールド | 意味 |
| --- | --- |
| `managed_ephemeral_child`、`has_children` | それぞれ `true` と `false`。子孫を確認した場合は記録を採用しません。 |
| `mail_instance_id`、`mail_agent_id` | 現在の Mail インスタンスと、同インスタンス内の正の整数の登録 ID。 |
| `assignment_id`、`assignment_state` | 操作者が指定した安定した担当 ID と `unfinished`。 |
| `generation` | 現在の行の `session_action_revision`。 |
| `checkpoint_safe`、`checkpoint_at` | `true` と申告の時刻（Unix 秒）。15 秒で失効し、ネイティブ transcript が変化した場合や記録を取り消した場合も無効になります。 |
| `context` | `source`（`claude_statusline` または `codex_rollout`）、`ctx_used` と一致する `used_percent`、元の `observed_at`（Unix 秒）、照合済み `session_id` と `generation`。観測は 120 秒で失効します。 |
| `git`、`reservation_paths` | 任意の Git スナップショット（`branch`、`head`、`has_uncommitted_changes`）と現在の Mail 所有者について確認した有効な予約の絶対パスまたはパターン。空リストは予約なしを示し、確認できない項目は省略します。 |

ペイン由来の使用率は通常の `ctx_used` に引き続き表示できます。根拠データには検証済みのネイティブ観測だけを使います。ポーリングで同じ値を読み直しても元の観測時刻は変わりません。Codex CLI など、待機中に追加の観測が出ないハーネスでは、異なる時刻の 2 観測を要求する利用側に候補が現れない場合があります。

操作者は、担当が引き続き必要で、子孫・進行中の作業・質問・承認待ち・未確定の外部書き込みがないことを確認した時点で区切りを記録します。現在の行の `session_action_revision`、`history_session_id`、照合済みの `transcript_path` を使います。Mail インスタンス ID と登録 ID は instance の一覧、または project モードでは認証済みの Mail 読み取り（`health_check`、`whois` など）で確認します。同じ担当には同じ ID を使います。

```bash
python3 -m dashboard.context_rotation_evidence \
  --runtime-dir "$TELEMETRY_RUNTIME_DIR" \
  --mail-instance-id "$MAIL_INSTANCE_ID" --mail-agent-id "$MAIL_AGENT_ID" \
  --generation "$SESSION_ACTION_REVISION" --session-id "$NATIVE_SESSION_ID" \
  --assignment-id "$ASSIGNMENT_ID" --transcript "$NATIVE_TRANSCRIPT" \
  --confirm-safe-unfinished-leaf
```

checkout またはインストール先のルートで実行します。runtime には既存ディレクトリの物理絶対パスを指定します。helper は runtime 配下の所有者専用ディレクトリ `context-rotation-checkpoints` に権限 `0600` の記録をアトミックに保存します。数値のエージェント ID に対応する記録を削除すると取り消せます。信頼できる Git の作業ディレクトリを `--workdir` に渡すと Git の状態を記録します。変更フラグはワークツリーとインデックスが対象です。未保存のエディタ編集は別に確認してください。一覧 API は根拠を読み取るだけです。

### instance scope の読み取り（標準ランタイム、API 62）

`/api/agents` は全体と `scope=live` の両方に `scope_mode` を返します。`instance` では top-level と各行に `mail_instance_id`、各行に `mail_agent_id` と `observation` を返します。全体の応答では、未登録の tmux 行も `mail_agent_id: null` で確認できます。同名 pane があっても登録 ID を返し、pane と登録の結び付きを確かめられるまで観測は `unknown` です。`scope=live` と個別の `history-binding` は同じ起動証跡で照合します。読み取り側は `/api/version` と roster の Mail ID が完全一致することを照合し、正の数値 ID が一意に一致する登録だけを ID で取得します。`days` の期間指定は引き続き使えます。

### 所属 project の読み取りメタデータ（古い方式・project scope、API 37）

legacyの応答全体に `project_key` を追加します。これはtmuxのない履歴登録を抽出するDashboardのprojectであり、一覧全体がそのprojectに限定されるという意味ではありません。各agent行にもnullableな `project_key` を追加します。tmux行は既存の1回の登録index読取りで所属を確認し、同名が別projectにも存在する場合、未登録、登録indexが読めない場合はnullです。履歴行は既存のproject完全一致SQLから得た所属を示します。projectはMailの名前空間で、作業フォルダではありません。

対象projectを絞る読み取り利用側は、応答全体と各行を別々に照合し、nullを許可対象として扱わないでください。既存の行の採否・並び・生存判定・UI・書込み認可は変えません。scope=liveでも同じ応答全体のproject keyを返します。freshはinstance/agent IDの既存契約のままで、legacy projectを加えません。

<a id="会話の記録の-bindinglegacyapi-35"></a>
### 会話の記録の binding（API 35）

Claude / Claude Code・dsh・Hermes は、検証した本人の会話だけを次の共通 field で返します。記録の形式は既存の `program` と provider の条件で判断し、別の format field は追加しません。

| field | 型・意味 |
| --- | --- |
| `history_binding` | `bound`（本人の記録を検証済み）/ `unbound`（未確認）/ `stale`（本人の記録だが現在の起動より古い） |
| `transcript_path` | `bound` のときだけ物理 file の絶対 path。それ以外は null |
| `history_binding_reason` | 人向けの短い理由。bound は空文字 |
| `history_binding_reason_code` | 機械向けの固定 code。provider 固有の事情もこの値で表す |
| `history_session_id` | provider の native session ID。Hermes の DB 読取では必須。未確認なら null |
| `history_receipt_ts` | receipt の元時刻（ISO 8601 string）。未確認なら null。offset がなければ元の表記を保つ |
| `history_workspace` | API 56。Antigravity の bound 行では、起動 receipt と照合した作業フォルダの絶対 path。Reader の画像を読む段で相対 path の解決に使う |

cwd・時刻・最新履歴だけから所有を推測しません。binding はプロセス生存の証明ではありません。既存 Codex の field・状態と、fresh の保護された `/api/history` 経路は変更しません。

#### Claude / Claude Code

Claude の既存 receipt の時刻は offset なしの host local time なので、そのまま表示用に返します。根拠は現在の project に属する Mail の agent ID と、SessionStart または自己登録 hook が書いた `session_index/<id>.json`（schema 2・`binding_kind:self`）です。ID・名前・project・登録者を照合し、Claude projects 直下の project directory にある通常 file の名前と先頭の native user/assistant record の `sessionId` が receipt の session ID に一致する必要があります。本文の名前・cwd・更新時刻からは推測しません。

reason code は `binding_missing`（receipt なし）、`invalid_binding`（自己登録・project・形式が不正、または検証中に receipt が変更）、`ambiguous_binding`（別 agent の自己登録 receipt と会話が競合）、`no_transcript`（通常 file・場所の条件を満たさない）、`id_mismatch`（session ID の不一致・metadata 未確認）です。先頭の検査は最大64行・256 KiBで、空・書きかけ・上限内に native ID がない file、symlink・subagent file・標準 Claude projects 外の保存先は unbound です。

receipt の時刻が現在の tmux `session_created` より古ければ `stale` / `receipt_predates_session` とし、native ID・receipt 時刻だけを残して path は null にします。offset のない時刻は dashboard host の local time として比較するため、host の timezone が変わらない前提です。hook による receipt 置換は次の roster 計算で反映し、旧 path の cache には戻りません。同じ tmux の中の CLI 交換・秒単位で同時刻の再起動・receipt 時刻の欠落はこの比較で区別できず、新しい hook 完了まで最後の自己登録済み会話が見える可能性があります。退役だけでは正確な過去の会話の binding を消しません。binding は最後に自己登録した会話との対応であり、プロセス生存の証明ではありません。Codex の既存状態と fresh の保護された `/api/history` 経路は変更しません。

ダッシュボードから Claude の会話だけを再開した場合も、同じ会話の自己登録 receipt と今回の tmux 起動証跡が一致すれば、Reader は `bound` の transcript を読めます。

#### Codex CLI

API 70 の Telemetry `GET /api/history` は、既存 receipt と同じ場所・basename の `.jsonl.zst` を検証し、サーバー側で展開して正規化したイベントを返します。`transcript_path` を直接読むクライアントは圧縮ファイルの展開を担当します。両形式があれば `.jsonl` を優先し、会話は一件として扱います。展開には Python の `compression.zstd`、`zstandard`、`zstd` コマンドの順で利用できるものを使います。展開手段がなければ `zstd_unavailable`、圧縮履歴が壊れているか読めなければ `compressed_history_invalid` を `history_binding_reason_code` と `resume_capability` に返します。

Codex の `history_binding` が `bound` のときは、照合済みの `history_session_id` を返します。再開時に新しいフックを待っている間は、その再開に使った旧 receipt と会話ログを照合して同じ ID を返します。

#### dsh（DeepSeek Harness）

`history_receipt_ts` は callback が発行した UTC ISO 8601 時刻です。更新後に準備した子の起動証跡と、本人の `agent/created` callback が native persistence の `locate(header)` から得た場所・flush 後の device/inode を、現在の project の Mail ID と照合します。会話本体は子専用 `DSH_HOME/sessions/<workspace>/<session>/session.v4.jsonl.zstd`（現行版・既定の圧縮設定）です。`DSH_TUI_DATA_DIR` は TUI 設定用です。root ID の観測は locator / flush / receipt 保存に先行し、同一起動で別 root を観測すれば、その後の保存処理が失敗しても競合を保持します。元の root の callback が再び来ても、新しい正式な起動まで bound に戻しません。root 観測自体の書込み失敗でも取得済み lock を保持し、競合側の marker 保存が失敗した場合も所有側が公開・lock 解除を止めます。書込みの回復だけでは復活させず、新しい正式な起動 nonce を必要とします。receipt の時刻が現在の terminal の生成より古い場合は `stale` / `receipt_predates_session` とし、native ID・元時刻を残して path を null にします。terminal のない退役 archive は同じ条件で検証します。resume は起動証跡の nonce を更新し、新しい callback が届くまで古い記録を公開しません。退役後も同じ登録と証跡が残れば閲覧でき、登録の変更・証跡の削除・同一起動で複数の root session・ファイルの差し替え・symlink は未確認になります。古い起動で証跡が無い場合や保存先を変更した場合、cwd・時刻・最新履歴から補いません。raw path を使うこの契約は legacy 専用です。cockpit は dsh 用の Zstd / native event parser を別途必要とします。

#### Hermes

`history_binding: bound` のときだけ `transcript_path`（子専用 `HERMES_HOME/state.db` の絶対 path）を返します。根拠の `history_session_id`（native session ID）と `history_receipt_ts`（callback の元の ISO 時刻、UTC offset 付き）は bound/stale に付けます。形式は既存の `program: hermes` で判断します。reader は **DB path と session ID の両方**を照合し、`messages.session_id` を必ず絞ってください。同じ HOME の別 session は同じ DB を共有します。JSONL reader へ渡せません。

正式な project/agent 登録、子固有の launch/input、固定された専用 HOME、`on_session_start` の本人 callback、DB 内の exact な CLI session を検証します。cwd・最新 session・更新時刻で探しません。証拠の欠落・不一致・起動/resume の準備中は `unbound`、明示 exact resume ではない新 terminal より callback が古い場合は `stale` です。bound 以外は path を返さず、`history_binding_reason` / `history_binding_reason_code` で理由を示します。正常時の理由は空文字 / `bound`。退役後も対応付けの証拠が残れば読めますが、削除・purge 後は unbound です。callback が更新されない provider 内の session 切替・圧縮では古い記録を指す可能性があり、子孫 session や緊急退避 JSONL を推測して追いません。fresh Hermes の TUI 履歴は前述の保護された `/api/history` 経路で読みます。

#### Antigravity（API 48）

管理された対話型起動は、公式 hook による会話 UUID と `transcript.jsonl` または `transcript_full.jsonl` の path を、現在の Mail 登録と tmux 起動に結びます。通常の binding field を使い、path は bound のときだけ返します。top-level TUI の statusLine は authoritative で、`/new`・再ログイン・`/resume` などで top-level の UUID が変わると receipt を新しい会話へ rebind します。subagent の SessionStart/PreInvocation が別 UUID を送っても、statusLine が bound した receipt を置き換えたり `session_conflict` にしたりしません。statusLine による binding がまだ無い hook-only の起動で複数の UUID を受けた場合は、従来どおり `unbound` と `session_conflict` を返します。headless の結果ログはこの binding の対象外です。

### その他の agent 表示 field

API 世代24では dsh/Hermes の稼働中 row と `/api/graph` node の `act_state` が、確認できた現在の操作表示から `work`・`question`・`ask` を返します。完全な入力欄の形があり、作業・質問・承認の印が無い場合は `wait` です。非表示・不完全・未対応の形は `null`（不明）とし、単なる表示の欠如を入力待ちにしません。生存・終了・停止可能性の判定には使いません。既存 Claude/Codex の分類は不変です。[対応する native 表示と制限](native-capabilities.md#activity-classification-boundary)を参照してください。

API 世代19では稼働中の Codex CLI row と `/api/graph` node に nullable な `provider_stall` を追加します。停止中は `{kind: "model_capacity", since: <UTC epoch秒>, error: <エラー1行>, notification_status: <状態>}`。通知状態は `sent`、`no_parent`、`parent_unverified`、`delivery_unknown`、`failed` です。停止しても `act_state` の既存の意味は変えません。provider での停止は独立した field です。

dashboard の常駐 worker が現在の capacity エラーを別の capture で2回確認し、検証済みの子 identity から `PARENT_AGENT` へ1回だけ通知します。GET に送信の副作用はありません。作業再開、または同じ pane で「前の停止→提出済みの新入力→新しい容量エラー」の追記を特定して2回確認した場合に、次の停止を通知します。履歴の境界が曖昧なら元の停止を維持します。送達不明なら再送せず `delivery_unknown` を保持します。global は未対応・後続です。詳しくは [provider 停止](https://github.com/gyroid-eth/orrery/blob/master/docs/dashboard.md#provider-停止の自動通知legacy) を参照してください。

query はありません。cockpit と dashboard が数秒ごとに取得します。

response:

```json
{
  "ts":1785480000,
  "agents":[
    {
      "name":"WindyFermi",
      "session":"WindyFermi",
      "running":true,
      "category":"agent",
      "model":"gpt-5.6-sol",
      "provider":"openai",
      "task":"README を更新",
      "resume_capability":"not_required",
      "last_active":1785480000
    }
  ]
}
```

実際の row には pane title、state、elapsed、context、attach、latest message などの表示用 field も含まれます。frontend は未知 field を無視します。

各 row の `resume_capability` は backend が判定した固定 reason code です。事前検証済みなら `ready` です。終了済み Claude row に exact index も transcript directory mtime と一致する確定済み cache もない場合、表示 API は transcript を全読みせず `verification_required` を返します。この code は NETWORK の一括 resume 対象にはなりませんが、詳細パネルの action から `/api/jump` を1回呼ぶと full 検証し、`ready` なら同じ request で resume まで続けます。確定結果は directory mtime が変わるまで再利用します。稼働中など resume が不要な row は `not_required`、確認できない provider は `unsupported_provider`、履歴・cwd・CLI・正式登録・Codex launch provenance・credential・設定の検査に失敗した row はそれぞれ `no_history`、`cwd_missing`、`cli_missing`、`registration_missing`、`provenance_missing`、`credential_missing` / `credential_permission`、`identity_mismatch`、`config_unrestorable` になります。Codex の provenance は製品起動の `child` または `standalone` だけを受け入れ、origin 不明の旧 row は fail-closed です。期限切れの retained material は `retention_expired`、明示 purge 後は `purged` です。表示 API 間の値は短期 cache されますが、`/api/jump` はそれを使わず操作直前に再検査します。

会話だけの再開は `resume_mode: conversation_only`、`mail_status: unavailable`、固定 `mail_reason`（`credential_absent` / `retention_expired` / `mail_schema_unsupported`）と「この agent は ORRERY Mail を送受信できない」旨の `mail_message` を返します。NETWORK のラベル・詳細パネルにも表示し、起動端末にも1行出します。`resume_capability: ready` は会話再開の検査結果であり、Mail の owner 認証成功を意味しません。

API 70 の一覧では、現在の project に属する旧子状態が resume に必要な metadata を欠く場合、`legacy_state_incomplete` を返します。対応する Mail 登録と terminal がなければ、状態ファイルの更新時刻を使って過去表示の期間を適用し、`display_only: true` の `gone` 行を返します。その行の `program` は空です。MCP 読み取りアダプターの登録件数・一覧・個別取得は、この参照用行を除外します。既存の Claude 移行は、登録・会話・資格の確認を満たす場合に適用されます。

API 世代4からの追加 field です。GET `/api/agents` / `/api/graph` の Claude row にも `mail_status` / `mail_reason` / `mail_message` を表示します。field が無い旧 client/row の Mail 到達性は未報告であり、認証成功を保証しません。明示 purge は拒否のまま、保持期限切れの Claude は安全性検査後に会話だけ再開可能です。Codex の期限切れ拒否は変わりません。

API 世代5からの追加 field です。resume できる（`ready` または `verification_required`）終了済み Claude row には、resume の前に `resume_mode` を出します。`mail` は、resume が owner を認証して Mail の row を unretire すること（できなければ起動せずに拒否し、会話だけの再開に切り替えないこと）を、`conversation_only` は Mail に触れずに会話だけを再開することを示し、このときは `mail_status: unavailable` と `mail_reason` / `mail_message` も付きます。`/api/jump` の応答の `resume_mode` はこの見込みと同じ値で、Mail まで戻した Claude の resume も `resume_mode: mail` を返します。`resume_capability` の code と意味は変えていないので、`ready` で resume を許す利用側はそのまま動きます。Codex row と、resume できない row・稼働中の row には `resume_mode` を出しません。

`mail_reason: mail_schema_unsupported` の row と応答には `mail_remedy` も付きます。この installer が入れた ORRERY Mail を `./scripts/install.sh --update-mail` で更新し、会話だけのセッションを終えてから再開し直す手順で、dry-run が拒否したら [Mail の更新手順](https://github.com/gyroid-eth/orrery/blob/master/docs/agentstack-mail-update.md) に従うよう案内します。同じ文は `mail_message` の末尾にも入るので、`mail_message` を表示する利用側には新しい field を読まなくても届きます（API 世代は変えていません）。`credential_absent` と `retention_expired` は dashboard から直せないので付きません。稼働中の会話だけのセッションは、Mail の row が retired で `program` が空でも `mail_status` / `mail_reason` / `mail_message` を出します。

## GET `/api/agents/<name>/history-binding`

cockpit の会話の履歴の表示が、中身を見せる前に確かめる 1 人分の binding です（API 36）。`/api/agents?scope=live` のその人の行と同じ判断（稼働の判定は `lookup_agent`、30 日の窓、binding は roster と同じ関数）で、pane の読み取りも、他の agent の行も作りません。

```bash
curl -s http://127.0.0.1:8770/api/agents/AgentName/history-binding
curl -s 'http://127.0.0.1:8770/api/agents/AgentName/history-binding?usage=1'
```

response（`?usage=1` なし）:

```json
{"ok":true,"agent":{"name":"AgentName","program":"claude-code","category":"agent","running":true,"created":1793775600,
 "history_binding":"bound","transcript_path":"/abs/path.jsonl","history_binding_reason":"","history_binding_reason_code":"bound",
 "history_session_id":"…","history_receipt_ts":"…","history_workspace":null}}
```

- 別のプロバイダーから替わった agent には、前の会話の一覧 `past_conversations` が付きます（古い順。`id` と、上と同じ binding の項目）
- `?usage=1` が無い時は従来の項目だけを返し、会話全体は読みません。API 56 から `history_workspace` が加わり、確認済みの Antigravity の作業フォルダがなければ `null` になります。各 field の意味は [会話の記録の binding](#会話の記録の-bindinglegacyapi-35) と同じです
- `?usage=1` を付けた時だけ、`efficient_file_io` と `usage` を追加します（`/api/agents` には追加しません）。
  - `efficient_file_io`: 子の起動時の選択（`true` / `false`）。未記録・standalone・読めない時は `null`
  - `usage`: `{"available":true,"requests":12,"input_tokens":48567,"cache_read_tokens":12000,"cache_creation_tokens":2000,"source":"claude_transcript","reason":null}` の形。対応は Claude（`claude_transcript`）・Codex（`codex_rollout`）・dsh（`dsh_session`）・Hermes（`hermes_state`、圧縮の鎖は最大 64 段まで合算・branch/reset/subagent は除外）。Antigravity は非対応（`unsupported_harness`）
  - `input_tokens` は全 harness で**キャッシュを含む入力の合計**に統一しています（内訳は `cache_read_tokens`・`cache_creation_tokens`）。Claude の子の会話は別 file のため含みません
  - 読めない時・未対応・未 bind 時は `available: false`、数値はすべて `null`、`reason` に理由コード（`not_bound`・`unsupported_harness`・`unreadable`・`session_mismatch`・`too_large`・`timeout`）が入ります。`0` は確認済みの 0 件だけです。失敗した結果は控えず、次回の要求で再試行します。会話の本文は返しません
- live roster の行でない名前（retired・gone・warm-up・未登録）と、形式の不正な名前は 404 `{"ok":false,"error":"agent_unavailable"}` です
- 読むだけの GET で、Host・Origin の扱いは `/api/agents` と同じです（loopback）。fresh と global では 404 `agent_unavailable` を返し、legacy の判断はしません（global では、それより前の operator admission に失敗すると、どの route も 503 です）。fresh の保護された history 経路は変わりません
- 利用者は `api` が 36 以上のときだけ使い、`agent_unavailable` 以外の失敗（他の 404・5xx・通信の失敗）や古い dashboard では、従来の `/api/agents?scope=live` で確かめてください

## GET `/api/unpushed-work`

1 人のエージェントが作業したフォルダーごとに、push していない commit の数と、commit していない変更の有無を返します。場所はファイルの予約の記録（解放した分も）から探すので、起動したフォルダーとは別の worktree も分かります。名前を付けて聞いた時に 1 回だけ調べ、fetch はしません。名簿や graph の応答には含めません。

```bash
curl -s -H 'X-Orrery-Unpushed-Work: 1' 'http://127.0.0.1:8770/api/unpushed-work?name=AgentName'
```

```json
{"ok":true,"name":"AgentName","known":true,"source":"file_reservations",
 "places":[{"folder":"topic","state":"git","unpushed":2,"uncommitted":true,"repository":null,"shared_with":[],"shared_more":0}],
 "more":0,"unchecked":false,"checked_at":"2026-12-26T08:56:05+00:00"}
```

- `known`: 場所が 1 つも分からない時は `false`。`places` は空です
- `places`: 新しく予約した順に最大 5 件。入らなかった件数は `more`
- `unchecked`: 調べられずに飛ばした予約が 1 つでもあれば `true`。その場所の名前は返しません
- `state`: `git`（数えられた）、`no_remote`（リモートの設定が無い）、`no_remote_refs`（リモートの branch の記録がまだ無い）、`unavailable`（Git で調べられなかった）、`missing`（フォルダーがもう無い）、`not_git`（Git のフォルダーではない）
- `unpushed`: 今の HEAD にあって、手元に記録のあるどのリモートの branch にも無い commit の数。`state` が `git` の時だけ整数で、ほかは `null`
- `uncommitted`: 変更（stage した分も）か、追跡していない新しいファイルがあれば `true`。読めないフォルダーがあるなど、分からない時は `null`。submodule の中は見ません。Git LFS など、外部の filter を使うファイルがある時も `null`
- `repository`: 同じ名前のフォルダーが並んだ時だけ、見分けるためのリポジトリの名前。分からなければ `null`
- `shared_with`: 同じ場所を予約した、同じプロジェクトのほかのエージェント。新しい順に最大 3 人で、残りの人数は `shared_more`。変更した人や、今使っている人とは限りません
- `checked_at`: 調べ終えた時刻（UTC）

`null` は「残っていない」ではなく「分からない」です。`AGENTSTACK_SPAWN_ROOTS`（指定が無ければホーム）の外、symbolic link の先、相対パスの予約、object をほかの場所から借りている clone は、`places` にも `more` にも入らず、`unchecked` が `true` になります。予約せずに書いた場所は、分かりません。全部の行が `0` と `false` でも、そのエージェントの作業が全部 push 済みとは限りません。

パス、ファイル名、commit の文、リモートの URL は返しません。Git の命令は 1 つ最大 2 秒で止めます。記録の読み取りと合わせて 5 秒を過ぎたら、残りのフォルダーは調べず、分からない扱いにします。

| 失敗 | いつ |
| --- | --- |
| 400 `invalid_request` | `name` が無い、2 つある、形が違う、ほかの引数がある |
| 403 `local_browser_required` | この PC の loopback 以外、別の origin、転送されたリクエスト、`X-Orrery-Unpushed-Work: 1` が無い |
| 404 `agent_unavailable` | 名簿に無い、つないだほかの PC のエージェント、同じ名前が複数のプロジェクトにある |
| 503 `work_unavailable` | 予約の記録を読めない、または読むのに時間がかかりすぎた |

## GET `/api/graph`

`reader=1` はスマホの中継用です。スマホが使わない `edges`、行ごとの `act`、停止中の行の再開の可否を調べないので、これらは空・0・無しの事があります。[待ちの登録](#declared-waits)の `declared_wait` も付けません。ほかの項目は同じです。

`similarity=1` は応答に `similarity` を追加します。`similarity=only` は同じ `similarity` 項目だけを返します。どちらも試験用の `agentstack-selftest` を比較対象から除きます。`eligible` は比較できる稼働中の名前、`pairs` は正の値がある組の `[名前, 名前, コサイン類似度]`、`version` は同じ結果を再利用するための文字列です。`eligible` にある 2 体の組が `pairs` に無ければ、値は 0 です。空の説明など比較できない相手には値がありません。通常の取得と `spawn_only=1` では計算しません。

`GET /api/graph?similar_to=UnitA` は `{"name":"UnitA","eligible":true,"matches":[["UnitB",0.23]]}` の形で、正の値が高い順に最大 5 件を返します。指定名が比較対象外なら `eligible` は false で `matches` は空です。

各端末の Telemetry 内で、役割と作業説明（注釈を優先）の各先頭 512 文字を正規化し、連続する 2・3 文字の対数頻度で比較します。provider による区別はありません。他の端末は直近 30 秒以内の peer snapshot に含まれる共有可能な稼働中の行だけを、古い情報を除いて `名前@端末slug` で区別します。類似度の取得から他の端末への問い合わせは発生しません。旧版では追加項目がありません。

API 世代26では `/api/graph` の node に正規化前の `model_raw` を追加します。`provider=strata` / `locality=local` を既存の Local 六角形で表示し、`model_raw` を優先して Qwen などの maker を選びます。未知の maker は空の六角形です。provider / locality の意味は変わりません。

query:

| Field | Default | 意味 |
| --- | --- | --- |
| `days` | `4` | mail / spawn history の期間 |
| `all` | `0` | `1` / `true` で全 agent を含める |
| `similarity` | なし | `1` は応答に `similarity` を追加、`only` は `similarity` だけを返す |
| `similar_to` | なし | agent 名。仕事が近い相手を最大 5 件返す |

```bash
curl -s 'http://127.0.0.1:8770/api/graph?days=4&all=0'
```

response:

```json
{
  "nodes":[{"id":"WindyFermi","name":"WindyFermi","resume_capability":"not_required"}],
  "edges":[{"source":"Parent","target":"WindyFermi","count":3}],
  "spawn":[{"parent":"Parent","child":"WindyFermi"}],
  "timestamp_diagnostics":{"invalid_count":0,"fields":{}},
  "degraded":false,
  "ts":1785480000
}
```

ORRERY Mail の timestamp は、legacy の ISO 8601 text と Rust 実装の integer microseconds のどちらも epoch seconds に正規化してから比較します。NULL と空文字以外の解釈不能値がある場合は `timestamp_diagnostics.invalid_count` と該当する `fields` を返し、`degraded` を `true` にします。解釈不能値を epoch 0 として扱うことはありません。

`/api/agents` と `/api/graph` は、同じ query の計算を同時に 1 本だけ走らせます。計算中に来た request は、その計算が終わった直後に始まる次の計算の結果を受け取るので、表示が古くなることはありません。ほかの request の計算を 30 秒待っても結果が無いときは、`503`、`Retry-After: 1`、`{"error":"busy","retry":true}` を返します。前の表示を残して取り直してください。この 30 秒は待ちの上限で、自分で計算を始めた request の計算時間は含みません（待った後に自分が計算する場合、request 全体は 30 秒を超えることがあります）。API 世代6からの応答です。

Mail の data source が読めない場合は、HTTP 200 で `error`、`degraded: true` と空の `edges / spawn` を返します。`nodes` にローカルの旧子状態から作った参照用 row が入ることがあります。

## GET `/api/history`

query:

- `session`: tmux / agent name
- `limit`: 最大 event 数。既定 `220`

```bash
curl -s 'http://127.0.0.1:8770/api/history?session=WindyFermi&limit=220'
```

response は `ok`、source file、`shown` / `total`、正規化した `events` を含みます。event は `role`、`kind`、`text`、`ts` を持ち、Claude / Codex の transcript 差を frontend から隠します。

## GET `/api/agent-history`

単一 agent:

```text
/api/agent-history?name=WindyFermi&hours=24
```

REPLAY 用 union:

```text
/api/agent-history?names=Parent,WindyFermi&include_pane_states=1
```

| Field | 意味 |
| --- | --- |
| `name` | 単一 agent |
| `names` | comma-separated 複数 agent。指定時は `name` より優先 |
| `hours` | lookback。省略時は event range に auto-fit |
| `include_pane_states` | `1 / true / yes / on` で ask / pane state event を含める |

response は `{ok, events, ...}` です。各 event は replay が使う timestamp、kind、agent、相手、状態、message metadata を必要に応じて持ちます。

## GET `/api/edge-messages`

```bash
curl -s 'http://127.0.0.1:8770/api/edge-messages?a=Parent&b=WindyFermi&limit=60'
```

- `a`, `b`: agent 名
- `limit`: 既定 `60`

response は `{ok, messages}` です。message item は direction、subject、body、importance、timestamp を含み、NETWORK の edge drawer が使います。

## GET `/api/mail/topic`

```bash
curl -s 'http://127.0.0.1:8770/api/mail/topic?topic=board-demo&limit=50'
curl -s 'http://127.0.0.1:8770/api/mail/topic?topic=board-demo&limit=50&before_id=8410'
curl -s 'http://127.0.0.1:8770/api/mail/topic?topic=board-demo&after_id=8452'
```

API 80 から、1 つの Mail トピックのメッセージを、宛先ごとの種類と既読・確認の時刻つきで読めます。トピックごとに掲示板を持つアドオンなどが、二者間の `/api/edge-messages` を組ごとに集めずに済みます。

- `topic`: 必須。Mail の topic と同じく英数字・`-`・`_` の 1〜64 文字。大文字・小文字は区別しません（Mail の `fetch_topic` と同じ）
- `limit`: 既定 `50`。`1`〜`200` の範囲に丸めます
- `before_id`: この id より古いメッセージを新しい順に返す（省略時は最新から）
- `after_id`: この id より新しいメッセージを古い順に返す。最後に読んだ id で問い合わせ直せば、`limit` を超える新着も取りこぼさない
- `before_id` と `after_id` は同時に指定できない。数値は 0 以上の 10 進の整数だけで、知らない key・同じ key の重複・空の値・範囲外の数値は HTTP 400 `QUERY_INVALID`
- Mail を読めないとき（instance の不一致など）は HTTP 503

response は `{ok, topic, order, count, has_more, messages, next_before_id | next_after_id}` です。`order` は `newest_first` か `oldest_first` です。messages が 1 件以上あれば、末尾の id を `next_before_id`（`after_id` のときは `next_after_id`）として返し、さらに続きがあるときは `has_more` が `true` になります。message item は `id`、`ts`、`ts_unix`、`sender`、`subject`、`body_md`、`importance`、`ack_required`、`thread_id`、`reply_to`、`recipients` を含みます。`recipients` は `to`・`cc`・`bcc` の順に、各宛先の `name`、`kind`、`read_ts`、`ack_ts` を並べます。

- 既読・確認の時刻は古いメッセージでも後から変わるので、`after_id` だけでは分かりません。表示中のページを読み直してください。
- Mail は返信の直接の親を保存していないため、`reply_to` は `null` です。まとまりは `thread_id` で分かります。
- このコンピューターの Mail だけを読みます。bcc の宛先も返すので、接続先への中継（`/api/peer-relay/`）からは読めません。休眠中の global mode では使えません。

## GET `/api/mail/terminal-delivery`

```bash
curl -s 'http://127.0.0.1:8770/api/mail/terminal-delivery?ids=8452,8453'
```

Mail の知らせが、宛先の端末に出たかを、watcher が残した記録から返します。`ids` は Mail の番号で、`,` で区切っていくつでも渡せます。番号以外が混ざると HTTP 400 です。

response は `{"ok":true,"deliveries":{"8452":{"WindyFermi":{"state":"no_session","ts_unix":1785480000}},"8453":{}}}` の形で、Mail の番号ごとに、記録のある宛先だけを並べます。`ts_unix` は最後に試した時刻です。

| `state` | 意味 |
| --- | --- |
| `shown` | 知らせを端末に入れて、送信できた事を確かめた |
| `no_session` | 宛先の名前の tmux session が無かった。送り直しはしない |
| `unconfirmed` | 試したが、出た事をまだ確かめられていない |

- 載っていない宛先は、分からないという意味です。**届いていないという意味ではありません。** 記録は、最後に試してから約 7 日で消えます。端末を使わない宛先（`orrery-daemon`、`codex-app`、`orrery-dot`、`orrery-muse`、`orrery-chatgpt`）、種類が分からない宛先、別の project や別のコンピューターの宛先、先に読まれて知らせを出さなかった時、Enter を押してから出た事を確かめるまでに端末が終わった時、この口より前の watcher の成功の記録も、載せません。
- `shown` は、読んだ事や、仕事を始めた事を表しません。既読（`read_ts`）と ACK（`ack_ts`）は別の値で、互いに推測せず、この口を読んでも変わりません。
- このコンピューターの記録だけを読みます。接続先への中継（`/api/peer-relay/`）とスマホからは読めません。

## GET `/api/messages-since`

```bash
curl -s 'http://127.0.0.1:8770/api/messages-since?since=1785480000&limit=80'
```

- `since`: Unix epoch、既定 `0`
- `limit`: 既定 `80`

response は live comet 用の message list と watermark を含みます。設定不足は空 list と診断情報で表し、HTTP polling 自体は継続できます。

## GET `/api/annotations`

```json
{
  "ok":true,
  "annotations":{
    "WindyFermi":{"role":"docs","group":"release","task":"Review release documentation"}
  }
}
```

annotation は `GET /api/annotations` と `POST /api/annotate` を通じて読み書きします。

## GET `/api/deliverables`

```bash
curl -s 'http://127.0.0.1:8770/api/deliverables?agent=WindyFermi'
```

```json
{
  "ok":true,
  "agent":"WindyFermi",
  "vault":"",
  "items":[
    {
      "title":"LOG_2026-08-01T0900 Release audit",
      "rel":"LOG_2026-08-01T0900 Release audit.md",
      "vault":"",
      "mtime":1785542400
    }
  ]
}
```

最大25件です。`AGENTSTACK_DELIVERABLE_ROOTS` が設定されていれば、その `:` 区切り root 群を再帰走査します。project モードの未設定時は project、vault、cwd / git root の順で base を決め、その `logs/` を使います。instance モードでは `AGENTSTACK_LEGACY_DELIVERABLE_ROOT` または `connections/local.json` の `legacy_deliverable_roots` に保存した既存の root 群を使います。移行元の project がまだ設定されている場合は、その `logs/` も代替の候補になります。候補がなければ空です。`LOG_*.md` の frontmatter `agent:` が query の agent と一致する item だけを返します。

各 item の `vault` は、その file が `AGENTSTACK_VAULT` 内にある場合だけ vault 名になります。その場合の `rel` は vault-relative path で、UI は Obsidian link を作れます。vault 外では `vault` は空、`rel` は走査 root からの relative path となり、UI は非リンク項目として表示します。top-level `vault` は設定された vault 名を返す compatibility field です。

## GET `/api/custom-portraits`

query はありません。

```json
{"mybot":"mybot","windyfermi":"Fermi"}
```

設定 file が未指定または読めない場合は空 mapping を返します。

## GET `/api/term`

```bash
curl -s 'http://127.0.0.1:8770/api/term?session=WindyFermi&lines=500'
```

- `session`: 必須
- `lines`: capture 行数、既定 `500`

response は `{ok, session, text, ...}` です。session 名を検証してから `tmux capture-pane` を実行します。

## GET `/api/mail-watcher-health`

query はありません。

response は少なくとも次の診断を返します。

```json
{
  "status":"green",
  "watcher_running":true,
  "signal_count":0,
  "actionable_signal_count":0,
  "orphan_signal_count":0,
  "signal_sessions_known":true,
  "blocked_recipients":[],
  "stuck_recipients":[],
  "stalled_recipients":[],
  "last_success_age_s":4,
  "recent_results":{"success":3}
}
```

watcher process、signal backlog、直近成功時刻、直近10分の配送結果を header indicator が使います。

API 11 から、`signal_count` は残っている全 signal（legacy を含む）の数、`actionable_signal_count` は health 判定に使う数、`orphan_signal_count` は24時間以上古く、tmux session の不在を確認できた数です。headless runtime manifest がある宛先と新しい signal は常に判定に残します。tmux の測定失敗時は `signal_sessions_known: false` とし、除外しません。watcher 不在か actionable が50件を超えると `red`、actionable が残り直近成功が120秒以上前（または成功なし）なら `yellow`、それ以外は `green` です。

`blocked_recipients` は、入力欄への通知が3分以上未解決で、対応する signal が残っている宛先の一覧です。この診断があると、ほかの宛先への通知が届いていても `yellow` になります（`red` の条件は優先します）。dashboard の Mail 表示から宛先を確認できます。

API 59 から、`stuck_recipients` は watcher が貼り付けた通知を照合でき、同じ端末の入力欄に3分以上残っている宛先を返します。照合が途切れるか、端末が置き換わるか、対応する signal が消えると一覧から外れます。dashboard と cockpit の Mail 表示がこの一覧を使います。

`stalled_recipients` は同じ通知の配送が3回以上失敗し、直近10分以内に再試行されていて、対応する signal が残っている宛先を返します。既読になった通知は含みません。下書きの所有者を確認できなかった場合も含みます。dashboard はこの一覧を `yellow` と Mail 表示に使い、送り主（親）への通知は宛先ごとに、同じ未解決の期間につき1回だけ行います。

## GET `/portrait`

```text
/portrait?name=Curie&hi=1
```

- `name`: portrait key
- `hi`: `1 / true` で高解像度を優先

overlay、高解像度 bundle、64px bundle の順で PNG を探します。安全な未登録名には fallback SVG、無効 path には 404 を返します。

## GET `/assets/<file>`

`dashboard/assets` 直下の basename だけを配信します。許可 extension は `.svg` と `.png` です。`/`、`..`、その他 extension は 404 です。

## POST `/api/jump`

ファイルの予約は終了したときに外れ、再開しても戻りません。再開後の最初の Mail 通知の末尾に、取り直すよう 1 行付きます。

### 別のモデルで再開する

終了した子を `model` 付きで再開すると、同じ名前と会話のまま、同じハーネスの別のモデルで始まります。Claude Code・Codex・Antigravity・dsh・Hermes で使えます。コマンドは `agentstack-resume <名前> --model <モデル>` です。

- 開いている agent は断ります。先に `/api/exit` で終了します
- 選べないモデルは、起動の前に断ります。New Agent と同じ検査です
- 起動に失敗したときは閉じたままで、モデルと effort の設定は元に戻ります
- effort は新しいモデルの既定になります。応答の `effort` に、起動に渡した値が出ます。CLI の既定に任せたときは `default` で、Claude Code と Codex はいつもこちらです。次に `model` なしで再開しても、新しいモデルのままです。ただし Claude Code は、切り替えた後に一度も話さずに閉じると、前のモデルに戻ります
- Claude Code が確認を求める設定（manual mode）で始まったときは、応答の `warning` に書きます。auto に対応しないモデルで起こります
- Codex は、古いモデルを指定すると新しいモデルを勧める画面を出し、選ぶまで待つことがあります
- dsh の端末の下の行は、次に再開するまで前のモデル名のままです

### 別のプロバイダーで続ける

`agentstack-resume <名前> --provider <プロバイダー> --model <モデル>` で、同じ名前・親・Mail・作業フォルダのまま、別のプロバイダーで会話を続けます。dsh と Hermes は `--harness` も付けます。`--message` は次に伝える文、`--check-only` は渡す量と変わる物を見るだけです。開いている agent は自動で閉じます。命令は cockpit（既定 8791、`AGENTSTACK_COCKPIT_PORT` で変更）が受けます。

- 同じハーネスの同じプロバイダーでモデルだけを替え、会話が新しいモデルの窓の 80% までに収まるときは、同じ会話をそのまま開き直します。会話は全部残ります（応答の `whole` が `true`）。会話の長さか窓の大きさが分からないときは、次の抜粋を使います
- それ以外では、次のモデルに、最初のメッセージ、親から届いた最初の Mail、新しいメッセージの順に、窓の 20%（上限 90 KB）まで渡します。鍵らしい文字は `[hidden]` に替えます。残りは `orrery-find --agent <名前>` で読めます
- `changes` に変わる物が出ます。`reservations` はファイルの予約が外れる、`tools` は選んだ道具が付かない、`no_approval` は操作の前に確認しない（Claude Code に替えるときは、その PC の設定によっては確認しない）、`no_sandbox` は今ある sandbox が外れるか、外れるかもしれない、`message_unconfirmed` は替わった後に文が届いたか確かめられない（全部残すときだけ）。命令は、確認や sandbox が外れるとき、画面と同じ `No approval prompts`・`No sandbox` を別の 1 行に出します
- 確認する agent か sandbox のある agent を dsh に替えるときは、Workspace の設定で起動します
- 画面と命令は、先に `check_only` で確かめ、その答えの `seen` を本要求に付けます。`seen` が無いか、会話・起動・替える先・`changes`・`whole` が確かめた時と違えば、何も閉じずに断ります。件数だけが違うときは、断る答えに `count_only:true` と新しい `seen` が付き、それで送り直せます
- 起動に失敗したときは、元の会話で開き直します。元の会話の記録は書き換えません
- 作業中の agent と、書きかけの文がある agent は、閉じずに断ります。作業は中断しません
- 常駐の agent と、会話の記録を確かめられない agent は替えられません

`POST /api/switch` はこの処理の中の「起動」だけを受け持ちます。`session`、`history_session_id`、起動先（`/api/spawn` と同じ `provider`・`harness`・`model`・`effort`・`url_index`・`url_key`・`dsh_approval_mode`）、`task`、`past`（渡す会話の配列）を受け取ります。`url_index` だけを渡すと、対応する `url_key` を補います。`whole:true` は同じ会話を開き直し、`task` を文として送って `arrived` を返します。`check_only:true` は起動せず、`{ok, changes, past, request, window, same, held}` を返します。`request` は親から本人に宛てた最初の Mail（`sender`・`subject`・`body`）で、無ければ `null` です。`same` は同じ会話を開き直せること、`held` は `held` で渡したモデルの窓です。閉じていない agent は断ります。

記録済みの親を持つ別 PC のエージェントは、親の PC が一時的に到達不能でもモデルの切り替えを続けられます。親の PC に接続できて親が不在・引退・別人と確認できた場合は従来どおり断ります。

### New agent の Full access

新規の単独起動のみ `access_mode: "full"` を要求できます。親ありの要求、登録 ID 付きの要求、switch・jump 要求、別 PC の子の引き継ぎでは HTTP 400 で拒否します。ローカル API は OS 境界で呼び出し元を信頼し、人のクリック自体は検証しません。Mail 本文は承認になりません。

`POST /api/spawn` に `standalone: true`（親は未指定または `null`）とともに送ります。既定を使うときは `access_mode` を省略します。`dsh_approval_mode` や `hermes_permission` とは併用できません。この指定はその 1 回の起動だけで機体の既定を上書きし、別のフォームや下書き、設定を変えた再試行へはコピーしません。

モバイルや別 PC の起動では、送信先の現在のカタログに `full_access: true` がある場合だけ `access_mode: "full"` を送ります。非対応なら拒否し、更新が必要であることを伝えます。項目を外して再送しません。Full access の受領には静的な `consent_hint` が付きます。Claude や Codex が確認を求めたときは、ランチャーは自動回答せず CLI に委ねます。

| ハーネス | 新規起動 | 管理再起動・再開 |
| --- | --- | --- |
| Claude | CLI の許可プロンプトをスキップ | 確認済みの同じ会話に同じスキップ指定を再適用 |
| Codex | danger full access と approval never | 確認済みの rollout に両設定を復元 |
| Antigravity | サンドボックス無効＋CLI の許可プロンプトをスキップ | 確認済みの会話に両設定を復元 |
| dsh | 明示的な danger full access | 後の Workspace・Auto review 選択を含む最新の保存モードを維持 |
| Hermes | local terminal と `--yolo` | 確認済みの native セッションに両設定を復元 |

新規 Full access 起動は登録世代と所有者を非公開の子状態に記録し、最初の会話受領で対象セッション ID を確定します。管理再開と Reboot では、登録・プログラム・確認済みの会話がすべて一致する場合だけ上書きを再利用します。新しいエージェント、委譲された子、別プロバイダー／ハーネスへは引き継ぎません。`GET /api/agents` は、この明示上書きを持つ稼働中かつ確認済みの会話にだけ `access_mode: "full"` を返します。

### API 83 の承認設定

**新しい dsh は設定がなければ Full access で起動します。** OS ユーザーの権限で作業フォルダ外にも書き込めます。制限するには New Agent で Workspace を選ぶか、env.sh に `AGENTSTACK_DSH_APPROVAL_MODE=workspace-write` を設定します。既存の会話は保存値を維持し、古い記録に値がなければ Workspace を使います。Hermes の既定は変わりません。

Session controls の Current は起動時に記録した値です。CLI 内の手動変更は追跡しません。対象機の管理下にある実行中の dsh でのみ変更できます。スマホや別の機械からは変更できません。別の機械での New Agent は対象機の既定を表示し、取得できない場合は Full access の可能性を案内します。Workspace を選ぶには対象機で起動してください。承認・選択画面は先に利用者が閉じてください。再開は同じ会話 ID を使いますが、実行中の処理は中断され、保留中のコマンドは自動実行されません。

1. `/api/agents` の `approval_mode` と `permission_controls.approval_mode` を確認します。変更できるときは `session`、`open:false`、`expected_start`（現在の `session_action_revision`）、`check_only:true` と `permission` を送ります。`permission` には `history_session_id`、`previous_approval`（現在値）、`approval_mode`（変更先）を指定します。dsh は Workspace、Auto review、Full access を選べます。
2. Full access への変更と Workspace から Auto review への変更は、cockpit 内の Confirm で一度だけ確認します。API はこの場合だけ事前検証・再開の両方で `permission.confirmed: true` を必須とし、縮小時はこの項目を省きます。ローカル API は呼び出し元を信頼し、クリックの有無は検証しません。Mail 本文は承認になりません。
3. `action:validated` と一回限りの `review` を受け取ったら、同じ会話と起動世代を指定して `/api/exit` を実行します。停止後は `check_only` を外し、`expected_start:"stopped"` に変え、`permission.review` に取得値を入れて再送します。期限は90秒です。失敗時は状態を再確認し、停止中なら元の設定で再開してください。変更前後と結果は Dashboard の操作ログに残ります。

| CLI | 起動時の既定（変更前 → 変更後） | Session controls での承認変更 | 現在値と代替手段 |
|---|---|---|---|
| Claude Code | 子の sandbox はオフのまま。承認は CLI 設定 | 不可。sandbox と CLI の承認は別設定 | 共通の現在値なし。CLI で確認し、必要なら起動設定を変えて会話を再開 |
| Codex | 単独は Workspace と CLI 設定、子は Full access と never のまま | 不可。sandbox と承認ポリシーが独立 | 共通の現在値なし。CLI で確認し、起動オプションを指定して再開 |
| dsh | 未設定時は Workspace → Full access | Workspace、Auto review、Full access | 保存値を表示。拡大時だけ Confirm。New Agent でも選択可能。Auto review の有効化は CLI で確認 |
| Hermes | 親なしは CLI 既定、親ありはローカル端末のまま | 未対応。プロファイルから実際の書き込み制限を確認できないため | プロファイルに従うかローカル端末かを表示。Hermes 自身の承認は別途適用 |
| Antigravity | 単独は CLI 既定、子は sandbox オフで accept-edits のまま | 不可。実行モードと端末設定が連動 | 共通の現在値なし。CLI 側で確認し、起動設定を変えて再開 |

表は承認と sandbox が対象です。Computer use と Browser use は従来どおり、それぞれの対応状況に従います。

### 通常の再開

API13: `/api/jump` は明示 `runtime_mode=global`・`client_config`・`client_name`・`prepare_only=true`・`open=false` で固定 root の再開準備を受け取ります。返り値の runtime_ready は false、旧 session 入力は不変です。

request:

```json
{"session":"WindyFermi"}
```

`open` は任意の boolean です。`false` は OS の窓を開かず detached tmux で resume、`true` は窓を開きます。省略時、Claude / Codex / dsh / Hermes resume は `AGENTSTACK_AUTO_OPEN_CHILD` に従います（`0` は detached、未設定 / `1` は窓を開く）。明示した `open` が設定より優先します。稼働中の session に `open: false` を渡すと attach せず、そのままにします。環境設定は resume 時の自動表示だけに適用され、手動の Open tmux は使えます。detached resume には terminal adapter は不要です。この field は API 世代3から使えます。

response は `{ok, session, actions}` です。既存 tmux session は configured terminal で open / focus します。session が無い場合と finished husk を transcript から復元する場合は、GET row と同じ判定を server が再検査します。表示が `verification_required` だった Claude row も、この1回の request 内で full 検証して `ready` になれば、そのまま resume します。Codex child は fresh home を生成し、credential 付き再登録と fresh binding expectation を作成した後、Codex exec の直前に unretire します。拒否時は HTTP 400 で `{"ok":false,"error":"...","resume_capability":"provenance_missing"}` のように確定した固定 reason code を返し、husk の kill や terminal 起動は行いません。bootstrap / unretire が失敗した場合も Codex は起動せず、生成した home / config だけを片付けます。

Claude は保存済み owner credential で同じ project・数値 ID・name・program の登録を検証し、credential 付き再登録と unretire が成功してから端末を起動します。Claude child の state / credential も既定30日保持し、resume 時は子専用 Mail proxy config を再生成します。top-level Claude は既存 owner token を使います。旧 cleanup で credential が消えた場合は `credential_missing`、期限切れは `retention_expired`、明示 purge 後は `purged` で起動を拒否します。認証・unretire の失敗でも端末を開きません。credential を自動発行したり別名で登録したりはしません。Codex top-level resume も unretire の対象です。

Claude Code は、最後の返事のモデルを確かめられたとき、止める前の effort で再開します。モデルを確かめられないとき、そのモデルで使えない effort のとき、effort が記録に無いときは、Claude Code の既定になります。

dsh / Hermes の子は、本人の session 作成イベントで保存した native ID だけで再開します。最新の履歴を探すことはせず、ID が無ければ `no_history` です。同じ登録・保持期限・owner credential を検査し、元の `harness_state_dir` と native profile を維持します。元の task は再送しません。Mail の再開と tmux の起動ゲートの解放より先に config / MCP を生成し、profile の変更や生成失敗では元の husk・state・資格を残します。内部の `--resume-native` は既存 pane の foreground で実行し、新しい tmux や登録は作りません。

Claude の起動準備が失敗した場合、元の husk を残し、元が retired だった Mail を再 retire します。元から active の identity は retire しません。復元にも失敗した場合は `rollback_errors` を返し、成功したようには報告しません。CLI は tmux と窓の準備が成功するまで待機します。

旧3項目形式の Claude child は、private token と既存の正式 owner 登録が検証できれば `ready` になります。表示 GET は読み取りだけです。実際の認証・同じ identity の新形式への移行は明示 resume 時に行い、認証失敗では起動しません（[移行条件・保持期限・失敗時の復元](https://github.com/gyroid-eth/orrery/blob/master/docs/launchers.md)）。

API 9 から、retained state がある停止済みの Claude/Codex CLI child は任意の `base` / `tools` で保持している選択を変更できます。`tools` は全置換、`{}` は追加の道具の解除です。base 省略は既存 base、base だけの指定は既存 tools を維持し、両方省略した呼び出しは従来の動作です。まず `/api/exit` を終え、`gone` / `finished` を確認します。変更は子ごとに直列化し、既存の認証と native resume を使い、起動失敗時に当該世代の旧記録・生成設定へ戻します。成功は tmux／terminal の起動受理であり、shell 内の bootstrap／認証の完了は待ちません。後発失敗でも新しい選択は保持し、次の resume に使います。子からの受信確認が必要です。成功応答に `tools_changed: true`, `base`, `tools` を追加します。installer の既定は追加しません。[手順と制限](https://github.com/gyroid-eth/orrery/blob/master/docs/delegation.md#停止した子の道具を変更して-resume-する)。

API 43 から、停止した Claude の `resume_mode: conversation_only` でも、通常の `/api/jump` に `tools` を渡せます。利用できる項目は `browser` と `orrery-screen` です。`base` は省略するか `"default"` を指定します。選択は一回の起動に適用され、明示した場合は成功応答に正規化した `tools` が付きます。`tools` の省略または `{}` で追加の道具を付けずに再開します。ORRERY Mail の登録と MCP サーバー、Claude の hook は無効です。

次の指定で Claude in Chrome と初期権限 `control` の `orrery-screen` が使えます。`browser.device` には使用するデバイスの ID を指定します。`mcp: ["orrery-screen"]` の初期値は `off`、`screen.access: "read"` の初期値は `view` です。`orrery-screen` を指定した再開ごとに新しい起動世代を作り、実行中は [computer use API](#computer-use-api) で権限を変更できます。

```json
{"session":"SampleAgent","open":false,"tools":{"browser":{"device":"browser-device-id"},"screen":{"server":"orrery-screen","access":"operate"}}}
```

API 54 の roster は、権限を表示する行に `permission_controls` を返します。`computer_use` と `browser_use` のそれぞれに、現在の `value`（不明時は null）、根拠の `source` と `observation_reason`、操作可否の `can_change` と `change_reason`、反映方法の `action`（`restart`・`resume`・null）があります。サーバーは操作時に対象と起動設定を改めて検証します。

`browser_use.mode` は `off`、`temporary`（Temporary）、`personal`（My Browser）、または方式が不明な場合の null です。`browser_use.options` は起動時に選べる方式を返し、操作できない行では空になります。

API 45 の旧運用の `/api/jump` では、道具の選択を保存済みで、停止を確認できる Claude／Codex CLI の子に `permission` を指定できます。API 46 は、同じ条件を満たす親なしで生成されたエージェントにも対応します。常駐、Codex App、会話のみの再開、fresh／global は対象外です。旧運用の一覧は `permission_resume_supported` と短い英語の `permission_resume_reason` を返します。

API 54 では、生成された dsh と Hermes も親の有無にかかわらず同じリクエストを利用できます。プロバイダーが記録した本人の会話を照合し、専用プロファイルを引き継いで、再起動後に会話 ID と端末の入力待ちを確認します。

macOS の管理起動による Antigravity CLI も、親の有無にかかわらず同じリクエストを利用できます。保存済み workspace と会話を照合し、選択した MCP 設定と個別の画面操作権限で起動して、新しい端末の会話 ID と入力待ちを確認します。委任されたセッションに適用できるのは、起動時に生成された workspace MCP 設定です。

API 55 は、道具の選択を省略して生成された Codex CLI の保存済み MCP プロファイルを引き継ぎます。親なしで直接起動した Claude Code、Codex CLI、Antigravity CLI は、所有者と元の会話を確認できれば管理起動に移行できます。一覧の `permission_managed_launch:true` に対し、利用者が確認した後、事前確認と再開の両方で `permission` 内に `adopt:true` を付けます。元の所有者・作業ディレクトリ・会話を引き継ぎ、端末に単一の待機シェルだけが残った場合はその端末を置き換えます。dsh／Hermes の権限付き再開には、対応する起動記録と専用プロファイルが必要です。

Claude Channels で起動したエージェントと、登録済みの常駐エージェントは権限変更の対象外です。運用者が管理するその他の常駐は、ダッシュボードの環境変数 `AGENTSTACK_PERMISSION_RESIDENT_AGENTS` に正確なエージェント名をカンマで区切って指定すると、停止中でも対象外になります。権限欄と書き込みリクエストの応答に理由を返します。

生成済みで稼働中の Claude Code は、端末に明示選択の起動マーカーがないことを確認してから、権限付きの終了時に既定を記録します。

稼働中の対象には、まず `check_only:true` を付けてリクエストします。`history_binding: bound` の `history_session_id` と変更欄を一つ指定します。`computer_use` は `off`、`view`、`control`、API 54 の `browser_mode` は `off`、`temporary`、`personal` です。従来のクライアントは引き続き真偽値の `browser_use` を指定できます。この確認に成功すると、起動設定や Mail 登録を変更せずに `{"ok":true,"action":"validated"}` を返します。

API 84 以降では、単独変更と一括変更のどちらでも、`permission` に `"browser_mode":"ego"` と `"browser_auth":"public"` または `"browser_auth":"login"` を指定できます。ログイン候補が複数ある場合は `browser_profile` に ID も指定します。ID だけでも認証種別を解決できます。設定と実在の照合は起動時と同じです。既存の ego を同じ設定で再起動する場合は両方省略できます。WSL2 の Claude 再開や新規の管理下への移行には使えません。モバイル入力の `browser_mode` アクションでは `value: "ego"` と同じ階層に、`permissions` では `value` 内の `browser_mode` と同じ階層に認証種別と ID を置きます。

```json
{"session":"SampleAgent","open":false,"check_only":true,"permission":{"history_session_id":"01234567-1234-1234-1234-012345678901","browser_mode":"temporary"}}
```

次に `POST /api/exit` へ同じ `session` と `history_session_id` を渡します。両方のリクエストで、対象の会話、Mail 登録、保存された起動経路を照合します。Cockpit は停止を待ち、同じ `/api/jump` を `check_only` を省いて送ります。サーバーは会話・登録を再検証して、対象の tmux セッションと稼働中の lease がないことを確認します。`open:false` は端末ウィンドウを開かずに再開します。

設定変更ロック内で元の `base` と変更対象以外の道具・承認を維持します。`permission` と `base`／`tools` の併用は拒否します。画面とブラウザーが同じ MCP を共有する場合や選んだ構成を用意できない場合は理由を返し、元の設定を維持します。Claude の Browser Off は元の `base` が `default` でも適用します。Codex の Chrome 拡張を別に設定している場合は先に解除してください。

成功応答には `action:"resumed"`、`tools_changed:true`、`base`、変更後の `tools` が含まれます。Codex の再開では会話の binding と待機プロンプトを最大15秒待ちます。確認できず停止を確認した場合は設定を戻します。再開も停止も確認できない場合は `ok:false`、`error`、`resume_confirmation_pending:true` を返します。この場合は再試行前にセッションの状態を確認してください。

## POST `/api/exit`

request:

```json
{"session":"WindyFermi"}
```

response:

```json
{"ok":true,"session":"WindyFermi","actions":["exit-sent"]}
```

`running / finished` category かつ実在 tmux session だけが対象です。`warm-*` / `pending-*` は拒否します。attached session は処理を止めず `warn-attached` を actions に加えます。

`after_turn:true` を付けると、作業中の相手を断らず、今の作業が終わった所で終了します。受け付けた時の応答は `{"ok":true,"booked":true,"actions":["exit-booked"]}` です。待っている間、名簿の行に `exit_after_turn:true` が付き、新しい Mail は渡さず未読のまま残します。30 分たっても作業が終わらなければ取り消します。承認や質問を待っている相手は `error_code:"exit_waiting"` で断り、書きかけの文がある相手も断ります。`history_session_id` を付けた時は無視します。

応答に `stop_now`（`"working"` か `"waiting"`）があれば、同じ値を付けてもう一度送ると、今の作業を止めて（`waiting` なら承認や質問を断って）すぐ終了します。人が画面でその説明を見て押した時だけ付けてください。実際の画面がその値と違う時は何も止めず、1 回目と同じ扱いにします。止めた時は応答に `interrupted` が付きます。名簿の行の `exit_stop_now:true` は、待っている相手をこの方法で止められる印です。

API 46 の旧運用では `history_session_id` を指定できます。指定すると、稼働中の tmux セッションと保存された会話・登録・起動経路の一致を確認してから終了します。

活動中の Claude Code・Codex・Hermes・Antigravity の pane に `/exit` を送る Exit は、送信前に pane の出力世代を確認できる tmux 3.8 以上を必要とします。server の版が 3.8 未満と確かめられた場合は `/exit` を送らずに拒否し、tmux 3.8 以上へ更新して server を再起動するか、その端末から子を閉じるよう英語で案内します。版が分からない場合や、3.8 以上なのに出力世代を検証できない場合は、出力世代を検証できなかったためもう一度 Exit を試すよう案内します。dsh は別の確認を通り、Antigravity は候補一覧で選択中の `/exit` を確認しますが、pane の出力世代を検証できない場合は同じ tmux 3.8 の案内になります。これは製品全体の tmux 要件ではありません。

## POST `/api/reactivate`

稼働中の agent の Mail 受信を戻します。JSON body に `{"session":"<name>"}` を指定します。dashboard は tmux session の生存を確認してから ORRERY Mail で退役を解除します。

## POST `/api/kill`

request:

```json
{"session":"WindyFermi","mode":"both"}
```

`mode` は `tmux`、`retire`、`both` を想定します。response は `{ok, session, mode, actions}` です。server が category と session 実在を再確認してから tmux kill / soft retire を行います。

## Peer Mail の親子関係と role（API 73）

標準ダッシュボードの `POST /api/spawn` は、`parent` に `名前@コンピューター` を受け付けます。親は、設定済み peer が `roster_observed: true` と `roster_stale: false` を返した roster に載り、そのコンピューターの Mail で有効かつ一意な宛先に解決できる必要があります。親のコンピューターの `GET /v1/recipient?name=<name>` を mTLS で照会してから、子を登録します。子から親へ送る場合は、Peer Mail 専用宛先 `@名前@コンピューター` を使います。

親のコンピューターには `GET /v1/recipient` に対応した ORRERY Mail が必要です。このエンドポイントが無い peer には子を登録せず、spawn の失敗コード `remote_parent_upgrade_required` で親のコンピューターの更新を案内します。

Peer Mail の `GET /v1/agents` とダッシュボードの `GET /api/peer-snapshot` は、親の参照がある子の行に `parent_party` を返します。`{"name":"ParentAgent","machine_id":"peer-node-b"}` の `name` と `machine_id` は、snapshot 内の親の行の同名フィールドに対応します。同じコンピューターの親にもこの形を使います。

`GET /api/peer-snapshot` は、接続先の名簿の取得が時間切れになっても、最後に取得してから 10 秒までは前の名簿を接続中として返し、3 秒後から取り直します。接続はできて返事だけが遅い時は、返事を 8 秒まで待ち、その間も接続中（`state: connected`）のままです。8 秒でも返事がなければ、15 秒空けて聞き直し、最後の返事から 45 秒を過ぎた後の頼みにも返事がなければ `degraded` にします。名簿が 10 秒より古くなると `directory_stale: true` が付き、宛先の確認には使えません。認証エラーや接続拒否はすぐに反映します。

`POST /api/peer-relay/<machine>/api/agent-role` の `<machine>` は対象行の `peer_id` です。手元のダッシュボードの loopback から `{"name":"WorkerAgent","role":"reviewer"}` を JSON で送ると、Peer Mail の mTLS 経由で相手のダッシュボードが role を保存します。空文字で role を解除でき、group と task は保持されます。成功時は HTTP 200 と `/api/annotate` と同じ `annot` または `removed` を返します。対象が見つからない場合は HTTP 404、loopback 外の要求は HTTP 403 です。

## POST `/api/annotate`

request:

```json
{"name":"WindyFermi","role":"docs","group":"release","task":"Review release documentation"}
```

`name` の代わりに `session` も使えます。

response:

```json
{
  "ok":true,
  "annot":{"name":"WindyFermi","role":"docs","group":"release","task":"Review release documentation","role_updated_at":1797984000}
}
```

`role` を指定して保存すると、保存した時刻を `annot.role_updated_at`（Unix 秒）に残します。同じ role の保存でも更新し、`group` や `task` だけの保存では変えません。role がない記録と、この時刻を残す前の記録にはこの項目がありません。

API 38から、省略した欄は現在の値を維持します。`role`・`group`・`task`は、明示的な空文字または`null`でその欄だけを外し、3欄がすべて空のときだけannotation全体を削除します。`role`・`group`・`task`は前後の空白を除き、それぞれ40・24・200 Unicode文字まで保存します。空でない`task`は利用者による表示の上書きで、空文字または`null`で保存すると登録時の説明へ戻ります。`/api/agents`の`task`は元の登録値を維持し、上書きは`annot.task`で返します。`/api/annotations`とgraphの`annot`も同じ形式で、上書きがなければ`annot.task`を省略します。表示側は`annot.task`を優先します。Mailの登録値は変えません。`emoji`は旧cockpitとの互換のため受け付けますが、保存も表示もしません。保存済みの記録に残る`emoji`は読み取り時に無視し、移行は行いません。既存のspawn・delegateからrole / groupを送る呼び出しはその値を保存し、省略したtask上書きは維持します。以前のAPI世代では省略した旧欄は空で置き換わり、task上書きは扱えません。

taskの上書きだけを外す例（省略したrole・groupは維持）:

```json
{"name":"WindyFermi","task":null}
```

<a id="declared-waits"></a>
### 待ちの登録（既定は OFF）

CI や長いビルドの終わりを待つエージェントが、理由と期限を登録し、終わったら自分で閉じます。`$AGENTSTACK_RUNTIME_DIR/declared-waits.json` を置いた時だけ動き、再起動は要りません。消すと OFF に戻り、登録も消えます。

```bash
echo '{}' > ~/.agentstack/runtime/declared-waits.json    # 有効にする
annotate() { curl -s -H 'Content-Type: application/json' -d "$1" http://127.0.0.1:8770/api/annotate; }
annotate '{"name":"WindyFermi","wait":{"reason":"CI の終了待ち","ttl_seconds":600}}'    # 登録
curl -s http://127.0.0.1:8770/api/annotations    # 一覧（waits）
annotate '{"name":"WindyFermi","wait":null}'    # 閉じる
```

登録の応答は `{"ok":true,"wait":{"name","reason","until"}}`、一覧の `waits` は `{"WindyFermi":{"reason","until","overdue"}}` です。`until` は Unix 秒で、過ぎると `overdue` が `true` になります。閉じるまでは一覧に残ります。

- `reason` は 200 文字まで保存します。秘密を書かないでください。`ttl_seconds` は 1〜86400 の整数です。
- 1 人に 1 件です。もう一度登録すると、理由と期限が置き換わります。`role`・`group`・`task` とは別に送ります。
- 登録は、その時に動いているセッションだけの物です。再開した後や、同じ名前の別のセッションでは一覧に出ません。同じ tmux の別のペインを選んでいる間も出ませんが、登録は残ります。動いている端末のセッションが無ければ登録を断ります。
- dashboard は、終わったかどうかを調べません。GitHub への照会、新しい timer、エージェントへの入力、Mail の送信もしません。

登録したエージェントが `wait` の間は、NETWORK の名前の下に `WAIT UNTIL 14:30` と出ます。期限を過ぎると、赤い `WAIT OVERDUE 14:30` に変わります。`MAIL UNAVAILABLE` が出ている時は、そちらだけを出します。待つ理由は、期限と一緒に詳細パネルの state の行に出ます。`GET /api/graph` では、その行に `"declared_wait":{"reason","until","overdue"}` が付きます。`/api/agents`、スマホ、ChatGPT、別のコンピューターには渡しません。

## POST `/api/spawn`

速さを変更したときだけ `speed` を送ります。`fast` はその1体に `service_tier=priority`、`standard` は保存済みの Fast より優先する `service_tier=default` を渡します。保存設定は変更しません。省略時は起動引数を追加せず、指定時だけプレビュー、起動成功、非同期の受付と完了に指定値を返します。

別の provider は `speed_unsupported_provider`、空文字列・`null` を含む不正な値は `invalid_speed`、モデルが対応しない場合は `speed_not_declared` で拒否します。`speed_catalog_stale`（期限切れ）または `speed_catalog_unavailable`（確認不能）の場合は一覧を更新して選び直してください。非同期の受付後に期限が切れた場合も、起動結果の `failure.code` を確認できます。

WSL の instance モードでは、`dir` が `AGENTSTACK_SPAWN_ROOTS` 内の実在ディレクトリであることを確認してから起動します。既定は Linux の `$HOME` です。Windows 側で起動する場合は、`/mnt/c/...` のようなマウント済みパスを明示してください。

通常起動の Browser を外すには、既定の `base` のまま `tools.browser_off: true`（CLI の `--tools no-browser`）を指定します。ハーネスの標準の道具は使えます。`GET /api/spawn-names` の `supports_browser_off: true` で対応を確認できます。

API 71 では、New Agent または `POST /api/spawn` で `harness: "dsh"` を選ぶと、`dsh_approval_mode` を指定できます。値は次の3つです。ほかのハーネスでの指定や、`null` を含む不正な値は起動前に拒否します。resume 以外の dsh 起動でこのフィールドを省略したときは、マシンごとの `AGENTSTACK_DSH_APPROVAL_MODE` が3つの値のいずれかならそれを使い、未設定なら `danger-full-access`、不正なら `workspace-write` です。起動ごとに明示した値が常に優先します。`AGENTSTACK_CHILD_SANDBOX` や `AGENTSTACK_HERMES_PERMISSION` と同じく、マシンごとに1つの設定で、New Agent の表示は **Use setting** です。インストール時は `AGENTSTACK_DSH_APPROVAL_MODE=<mode> ./scripts/install.sh` で設定でき、env.sh の値は再インストールでも保持されます。

- `workspace-write`は作業フォルダ外への書き込みなど、sandbox の拡張が必要な操作に承認を求めます。
- `auto-review` は実験的な reviewer を読み込み、Workspace で開始します。dsh 内で `/permission auto` を実行すると、対象 tool 呼び出しごとにモデルへのリクエストを追加します。許可された操作は dsh の sandbox なしで実行され、reviewer が拒否した操作は人に承認を求めます。
- `danger-full-access` （新規起動の既定）は dsh の sandbox と承認プロンプトを外します。操作は OS ユーザーの権限で実行されます。

<a id="dsh-worktree-git"></a>

`workspace-write` の dsh の子を worktree で起動すると、`git add` と `git commit` にも承認が必要です。worktree の git の記録は元のリポジトリの `.git` にあり、作業フォルダの外への書き込みになるためです。Codex の子はこの `.git` を書き込み先に加えて起動するので、`workspace-write` でも commit できます。現在の dsh には、書き込み先を加える設定がありません。commit は親が行うか、子を `danger-full-access` で起動してください。

managed resume では保存した起動モードを復元します。Auto review は native 履歴に Auto が記録されていればそのセッションで復元し、それ以外は Workspace から開始します。新しいセッションでは改めて `/permission auto` を実行します。

`harness: "hermes"` では任意フィールド `hermes_permission` を指定できます。値は次の 2 つです。省略時は `AGENTSTACK_CHILD_SANDBOX` の設定に従います（既定は off = ローカル端末、New Agent の表示は「Use setting」）。ほかのハーネスでの指定や、`null` を含む不正な値は起動前に `invalid_hermes_permission` で拒否します。

- `workspace-write` は `child_sandbox=true` で起動し、端末はプロファイルに従います。`terminal.backend=local` が残る場合があり、作業フォルダ外への書き込みを制限できるとは限りません。
- `danger-full-access` は `child_sandbox=false`、`terminal.backend=local`、`TERMINAL_ENV=local` で起動します。

managed resume でも保存した `hermes_permission` を環境変数なしで維持します。

`dir` には子が実際に変更するファイルを含むフォルダを選ぶと、作業フォルダ外への拡張要求を減らせます。子がリポジトリ全体を変更するなら、そのリポジトリのルートを指定します。

parent ありの Claude child:

```bash
curl -s -X POST http://127.0.0.1:8770/api/spawn \
  -H 'Content-Type: application/json' \
  -d '{
    "parent":"CuriousCopernicus",
    "name":"WindyFermi",
    "dir":"/path/to/project",
    "provider":"claude",
    "model":"claude-sonnet-5-5",
    "role":"docs",
    "group":"release",
    "task":"README を検証する",
    "worktree":false
  }'
```

Codex:

```json
{
  "standalone":true,
  "name":"Sunny-Curie",
  "dir":"/path/to/project",
  "provider":"codex",
  "model":"gpt-5.6-sol",
  "effort":"high",
  "task":"API を検証する"
}
```

request:

| Field | 必須 | 内容 |
| --- | --- | --- |
| `parent` | child のみ | 有効な既存 agent 名。`standalone: true` では省略 |
| `standalone` | no | boolean。`true` なら parentless 起動 |
| `dry_run` | no | boolean。`true` なら登録・起動せず起動プレビューを返す |
| `headless` | no | boolean。`true` は端末ウィンドウの自動表示を無効、`false` は有効にする。省略時は launcher 設定を継承。agent はいずれも tmux で動く |
| `emoji` | no | string。cockpit 互換として受け付けるが、annotation には保存せず無視する。spawn annotation は `role` / `group` だけを使用 |
| `async` | no | boolean。readiness 確認をバックグラウンドで行う。`dry_run: true` では無視 |
| `task` | yes | task 本文。UI は最大4000文字 |
| `name` | no | 指定時は hyphen を除去し、`available` 必須 |
| `dir` | no | 存在する working directory。既定は source repo |
| `provider` | no | `claude`（既定）、`codex`、`gemini`（Antigravity）、または catalog が返した native 接続 ID（`opencode-go`、旧 `deepseek` / `strata`、追加例 `strata-epyc`）。catalog の ID をそのまま送る |
| `harness` | DeepSeek / Local / OpenCode Go 必須 | `dsh` または `hermes`。Claude は `claude-code`（従来 alias `claudecode`）、Codex は `codex-cli`（従来 alias `codex`）を省略可 |
| `helper_model` | no | 省略または `same` は主モデルを継承。DeepSeek / Local は選択した model × harness の `helper_models` にある同 backend の正式 ID も指定可。未提供・別 backend の ID は拒否 |
| `web_search` | no | native の dsh / Hermes だけ。`exa` または `searxng` で今回の検索先を上書きする。URL・資格の参照は managed spawn manifest の共通 `web_search` を使う。省略時は共通設定、共通設定も無ければ従来どおり。既存 API 世代の任意 field |
| `model` | DeepSeek / Local / OpenCode Go 必須 | 正式 ID。DeepSeek / Local は選択した provider と harness の有効な catalog entry と一致必須。Claude / Codex は既存の省略時の既定を維持 |
| `url_index`, `url_key` | 動的Local必須 | 選択model行の両値をそのまま送る。indexは0以上の整数、keyは設定URLと束縛。URL変更・並べ替えは拒否し、再取得・再選択が必要。固定model・他providerには指定不可 |
| `effort` | Antigravity のみ必須 | Antigravity は選択したモデルの `model_efforts` にある値（`low`、`medium`、`high` など）を明示する。Claude / Codex は `model_efforts` / `model_effort_defaults`、DeepSeek / Local は選択した model × harness の能力に従う。値が確かめられないときは推測しない。省略できる provider では省略時に CLI や harness の既定を使う |
| `speed` | no | 新規起動するモデルの `model_speeds` から選ぶ。現在は Codex の `standard` または `fast` |
| `role` | no | 最大40文字 |
| `group` | no | 最大24文字 |
| `worktree` | no | isolated worktree |
| `worktree_base` | no | base revision。既定 `HEAD` |
| `claude_chrome` | Claude only | boolean。`true` で child に `--chrome` を付ける。省略・`false` は inherit（利用者の Claude 設定に従う）。launcher の env 既定は使わない。[Claude in Chrome](https://github.com/gyroid-eth/orrery/blob/master/docs/delegation.md#claude-child-とブラウザ操作claude-in-chrome) |
| `claude_chrome_device` | Claude only | 使うブラウザーの deviceId（`[A-Za-z0-9._:-]{1,128}`）。指定すると `claude_chrome: true` と同じ。`claude_chrome: false` との併用は拒否 |
| `base` | Claude / Codex / dsh / Hermes | `"default"`（明示すると installer の道具の既定を適用しない）または `"mail-only"`（ORRERY Mail と `tools` で選んだものだけ）。api 7 から |
| `dsh_approval_mode` | dsh only | `"workspace-write"`、`"auto-review"`、または `"danger-full-access"`。省略時はマシンごとの `AGENTSTACK_DSH_APPROVAL_MODE`（未設定なら `danger-full-access`、不正なら `workspace-write`）に従い、明示値が優先。他ハーネスや不正値は拒否 |
| `hermes_permission` | Hermes only | `"workspace-write"` または `"danger-full-access"`。省略時は `AGENTSTACK_CHILD_SANDBOX` に従う。他ハーネスや不正値は `invalid_hermes_permission` で拒否 |
| `tools` | Claude / Codex / dsh / Hermes | object。`browser`（`true` は Claude/Codex、`{"device": "<deviceId>"}` の deviceId は Claude only）、`screen`（`"read"` / `"operate"` または `{"access": ..., "server": "<name>"}`。macOS で server を省くと `orrery-screen`）、`mcp`（server 名の配列。tool は承認しない）、`approve_all`（`mcp` のうち全 tool を承認する server。表に無い版は拒否）、`claude_extras`（Claude only。`true` で[省いた道具](#claude-の子で省く道具)を戻す）。`claude_chrome_device` と deviceId が食い違えば拒否。api 7 から。[子に渡す道具を選ぶ](https://github.com/gyroid-eth/orrery/blob/master/docs/delegation.md#子に渡す道具を選ぶ--base----tools) |

OpenCode Go も native 接続です。`provider` に `opencode-go` を送り、`harness`（`dsh` / `hermes`）と `model` を必須にします。model は接続先が返す一覧の有料の会話 model から選び、無料の model と会話用でない model は選べません。

DeepSeek / Local の通常 catalog は、plain 世代の識別と generator の静的検査を launcher と共用します。旧 managed 世代を自動で利用可能にはしません。effort は選択した model × harness の検証済み cache を使用し、不明は不明のまま返します。生存判定は pane の子プロセスに native CLI があるかを確認し、確認不能を終了済みにはしません。provider は子の明示的な harness_backend から読み、モデル名から推測しません。

dsh / Hermes では、選択を native config で表せる場合だけ `base` / `tools` を受け付けます。stdio / HTTP の MCP server を写し、Chrome device・表せない tool 単位の承認やフィルターは理由つきで拒否します。起動できたことを、それらの承認が有効になった意味にはしません。

API 41 から、標準の `/api/spawn` で `base` と `tools` を両方省略すると、Claude・Codex・dsh・Hermes に installer の `AGENTSTACK_CHILD_DEFAULT_TOOLS` を適用します。launcher は最終の作業フォルダと provider に合わせて使えない既定の項目を外し、通知します。明示した選択を優先し、追加の道具を指定しない `tools: {}` や `base: "default"` は API 8 と同じく `--base default` を渡して installer の既定を抑止します。明示した道具が使えなければ起動を止めます。

API 81 から、親付きの起動の成功応答は `tools_defaulted`、`browser_use`、`browser_mode`、`computer_use` を返します。`tools_defaulted` は `tools` を省略したときに `true` となり、従来の起動設定を適用します。値は ORRERY が渡した道具を示します。`browser_use` は真偽値、`computer_use` は `off` / `view` / `control` です。判定できない値は `null` で、非同期起動では `GET /api/spawn-status` の `ready` 時の `result` で確認できます。記録した値は `GET /api/agents` にも反映します。親なしの起動応答と dry-run は従来どおりです。

API 75 から、Claude Code・Codex・Antigravity・dsh・Hermes の標準起動で `tools.efficient_file_io`（真偽値）を指定できます。`true` でファイルの読み方と予約を伴う一括編集の指示を追加します。既定はオフです。`GET /api/spawn-names` の `api` が互換の世代を返し、`supports_efficient_file_io` が標準起動での対応を示します。

<a id="claude-の子で省く道具"></a>
親のある Claude の子は、起動と再開のどちらでも Workflow、ScheduleWakeup、ReportFindings、ListAgents と Artifact 関連の道具を省きます。使わせるときは `{"tools":{"claude_extras":true}}`（CLI は `--tools claude-extras`）を指定します。選択は起動記録に残り、再開後も使えます。`tools` を渡して再開すると全置換になるため、続けて使う場合は `claude_extras` も含めます。Claude 以外では拒否します。`standalone: true` で起動した Claude では、これらの道具を省きません。

API 44 から、Codex child の `/api/spawn` と道具を変更する `/api/jump` で `{"tools":{"chrome_extension":true}}` を指定すると、設定済みの `chrome@openai-bundled` を有効にします。macOS では `orrery-screen` と併用できます。

`base` か `tools` で選択した child は、選択どおりにできなければ（Mail の proxy が無い、server を写せないなど）起動しません。形の誤りはここで 400、child の起動ディレクトリで決まる誤りは launcher の失敗として返ります。API 53 では macOS の Antigravity が管理 relay の `tools.screen` と、catalog が示す `tools.browser_mode` を受け付けます。[Antigravity の起動条件](https://github.com/gyroid-eth/orrery/blob/master/docs/antigravity.md#dashboard-new-agent)を参照してください。

未知の request field はモデル解決や起動の前に HTTP 400 で拒否します。`resources` を受け付けるのは Gemini の委任起動です。[Gemini の委任](https://github.com/gyroid-eth/orrery/blob/master/docs/delegation.md)を参照してください。

起動失敗後は launcher と同じ共通 cleanup を呼びます。cleanup が確認に失敗した場合、応答は `ok: false`・`cleanup_state: "unknown"`・`cleanup_incomplete: true` となり、API は子の state・owner credential・handoff を消しません。cleanup が正常に完了した場合も、保持期間内の再開に必要な state と資格を API が追加で削除することはありません。

`"dry_run": true` を付けると request を検証し、provider・model・effort・directory を解決した起動プレビューを HTTP 200 で返します。

```json
{
  "ok":true,
  "dry_run":true,
  "provider":"claude",
  "model":"claude-opus-5-5",
  "effort":"",
  "dir":"/path/to/project",
  "standalone":true,
  "worktree":false,
  "argv":["/path/to/hooks/spawn_child.sh","--pre-registered","<child-name>","--child-token-file","<child-token-file>","--standalone","--model","claude-opus-5-5","dry","/path/to/project"],
  "launcher_env":{}
}
```

`argv` は実起動と同じ builder で組み立てます。`name` を省略した場合の `<child-name>` は実起動で選ぶ名前の仮置きです。指定名は検証してそのまま表示しますが、登録時にサーバーが正規化する場合があります。`<child-token-file>` と Gemini の `launcher_env` にある `<gemini-task-file>` は、実起動でだけ作るファイルの仮置きです。`launcher_env` は provider 固有の上書き値で、継承する環境全体は含みません。プレビューでは identity 登録・予約・Mail・tmux・agent process 起動を行わず、token・task・annotation・log・worktree のファイルも作りません。parent の認証情報も不要です。検証では read-only の Git 確認、実際の CLI/model の組を解決するため既存の時間制限付き Codex `--version` probe、Gemini では期限の切れた catalog を読み直す `agy models` を実行する場合があります。`async: true` を併用してもプレビューだけを返します。名前や resources は予約しないため、実起動までに使用状況が変わる場合があります。

Codex のモデル省略または `sol` で既定を変更した場合、preview・同期結果・非同期の pending と最終結果に `model_note` を含みます。変更前後の ID と理由を伝え、期限切れの cache の場合は取得日時と更新方法も示します。正式 ID を指定した要求にはこの置換通知を付けません。

成功:

```json
{
  "ok":true,
  "child_name":"Sunny-Curie",
  "tmux_session":"Sunny-Curie",
  "annot":"ok",
  "worktree":false,
  "standalone":true,
  "provider":"codex",
  "model":"gpt-5.6-sol",
  "effort":"high"
}
```

`standalone: true` では `parent` を空に固定し、`PARENT_AGENT` を subprocess environment から削除します。synthetic self-mail は作らず、task の先頭4000文字を launcher へ直接渡します。通常 child は parent を sender とする inbox message と、parent 自身への BCC の audit trail を作り（BCC には通知が出ないので、parent が自分の依頼で起こされない）、登録 summary / launcher prompt は先頭80文字です。Antigravity の依頼は別に task Mail を作らず、専用 launcher が CLI へ渡します。

macOS と WSL の `gemini` は `/api/spawn-names` に `capabilities.standalone: true` と `capabilities.worktree_required: false` を返します。親付きの起動には `"provider": "gemini"` と `resources` が必要です。作業フォルダ内の相対パスを最大 64 件指定し、`.git` を含む範囲は除いてください（例 `"resources": "docs/notes.md,src"`）。カンマ区切りの文字列または文字列の配列を指定します。配列内のカンマも区切りとして扱います。`worktree` を省略すると worktree を作成します。`worktree: false` では `dir` を作業フォルダとし、そのフォルダに対して resources を検証・予約します（Git 不要。`AGENTSTACK_CHILD_SANDBOX=off` の場合は宣言した `resources` や `dir` の外も編集できますが、保護対象・`.git`・管理ファイルは引き続き保護されます。詳細は [hooks](hooks.md)）。管理下の MCP と hooks は子専用の起動用フォルダから読み込みます。`worktree_base` と Git は worktree を作成するときに使います。

親なしの `gemini` は起動・再開時に、既定で Antigravity 自身のモードと端末サンドボックス設定を引き継ぎます。上書きする場合は Dashboard 側で設定します。[Dashboard の親なし起動で使う権限](https://github.com/gyroid-eth/orrery/blob/master/docs/antigravity.md#dashboard-new-agent)

Claude provider はモデルが対応する `effort`（`low` / `medium` / `high` / `xhigh` / `max`）を受け付けます（対応しないモデルや不正値は拒否し、空または省略時は Claude Code の既定に従います）。Codex は正式な `gpt-*` IDをcacheにないという理由では拒否せず、明示 `AGENTSTACK_CODEX_MODELS` がある場合だけmembershipを制限します。UI はモデル別 effort 情報を候補表示と無指定時の既定に使い、明示 effort はそのまま Codex CLI へ渡して最終判定を任せます。無指定の model と effort は設定された既定を使い、未設定なら従来規則に従います。系統別の短縮名は新鮮な catalog の候補の最新版に追従し、新鮮な catalog に該当がなければ拒否し、未取得・期限切れでは同梱値を使います。Claude は local catalog の有無や期限とは独立して、正しい形式の正式IDを受け付けます。明示的な `AGENTSTACK_CLAUDE_MODELS` は厳格な許可リストとして扱い、不正な設定ではClaudeの起動を拒否します。Claude の固定既定は `claude-opus-5-5` で、許可リストから除外した状態でモデルを省略すると拒否します。別モデルへは置き換えません。詳細は [Claude model catalog](https://github.com/gyroid-eth/orrery/blob/master/docs/telemetry-configuration.md#claude-model-catalog) を参照してください。

non-git directory では Codex が trust dialog を出すことがあります。spawner は `C-m` で受理し、3秒ごと・最大10回を超えて dialog が残る場合は fail-fast します。server は launcher readiness を最大120秒待ち、失敗時は tmux session と token / child credential file を cleanup します。

登録後の mail、token、launcher failure では identity registration 自体は削除されません。server は owner credential で削除する権限を持たないため、error response に:

```json
{
  "ok":false,
  "child_name":"Sunny-Curie",
  "registration_retained":true,
  "error":"... child registration 'Sunny-Curie' remains ..."
}
```

を含めます。同じ request を無条件 retry せず、残った identity を確認してください。

起動要求の即時拒否と起動中の失敗は、表示用の `failure` を返します。`stage`、固定コードの `code`、固定文の `text`、`registration_retained`、`cleanup_incomplete`、必要に応じて終了コードなどが入ります。旧クライアント用の `error` と `detail` は引き続き返ります。スマホの表示には固定コードから組み立てた理由を使います。

spawn は generated `env.sh` の `AGENTSTACK_MCP_URL`（未設定時は `http://127.0.0.1:18765/mcp` に fallback）を使います。既定の ORRERY Mail transport は bearer を使いません。launcher / hook と同じ値を共有するので、endpoint を変更する場合は `env.sh` 側を更新してください。

## 非同期 spawn と `GET /api/spawn-status`

`POST /api/spawn` に `"async": true` を付けると、child の登録と launcher の起動まで済ませた時点で応答を返します（`ok: true, pending: true`、`child_name` 等は同期時と同じ field）。REPL の readiness 判定と task 注入の確認（Codex の子では、起動引数で渡した最初の task がこの起動の記録に入ったかの確認。Codex の history binding が無い環境では確かめられず、最大90秒待ってから `ready` になります）は background で続き、結果は次で読みます。

```bash
curl -s 'http://127.0.0.1:8770/api/spawn-status?name=WindyFermi'
```

```json
{"ok":true,"name":"WindyFermi","state":"ready","age":9.4,"error":null,"detail":null,"result":{...}}
```

`state` は `launching / ready / failed`。`failed` のとき `error` と `detail`（launcher の末尾ログ）が入り、同期 spawn が返すものと同じ内容です。記録は 30 分保持し、未知の名前は 404 です。`name` を省略すると保持中の全件を返します。[ORRERY cockpit](https://github.com/gyroid-eth/orrery) の New Agent はこの経路を使い、起動画面をすぐに閉じて、失敗したときは後から知らせます。`async` を付けない呼び出しは従来どおり判定まで待ちます。

`ready` は launcher の起動チェックが正常に終わり、tmux セッションの存在を確認できた状態です。最初の仕事を開始したことまでは保証しません。今回の起動で作成した worktree 以外で Codex がフォルダの信頼確認を求めた場合は、自動応答せず `failed`（`cli_question`）になります。

launcher が起動時に Codex のモデル移行画面を検出すると、`failed` になります。失敗理由 `codex_model_migration` は別のモデルを選ぶよう案内します。

### 非同期の子の起動失敗を確認する

`pending: true` は受付を表します。利用者に起動完了を伝えられるのは `state: ready` の時点です。通常の dashboard では Claude、Codex、dsh、Hermes、Antigravity のすべてに次の表が適用されます。

| 止まった箇所 | 親への通知 | 利用者が確認できる場所 |
|---|---|---|
| 受付前の入力検査、登録、依頼送信、launcher 作成 | 呼び出し元に直接エラーを返す | POST の応答 |
| 起動結果を待つスレッドを作成できない | リクエスト内で同じ判定を行い、失敗時に通知 | POST が最終結果を返す |
| 受付後の checkout、CLI 準備、初回タスク、時間切れ、異常終了、tmux 確認失敗 | 子から親へ高優先度の Mail を 1 通送る。別の機械の親にも送る | spawn-status の `failure` と名簿の `spawn_failure` |
| 後片付けを確認できない | 同じ通知に注意を追記 | `failure.cleanup_incomplete` |
| Mail が `sender_token` に対応しない、または対応を確認できない | 認証なしでの送信を防ぐため送らない | `result.parent_notice: unconfirmed`、名簿、dashboard のログ |
| Mail が拒否、応答なし、送信者や配送件数を確認できない | 重複を避けて再送しない | `result.parent_notice: unconfirmed`、名簿、dashboard のログ |
| 親なしの起動失敗 | 送信先なし | spawn-status と名簿 |
| 起動成功後の停止 | 起動失敗通知の対象外 | 各 agent の稼働状態 |
| 判定前に dashboard が強制終了 | 通知とメモリ上の記録を保証できない | launcher が残したログを確認 |

名簿は履歴を含む `GET /api/agents` で確認します。登録 ID と名前が一致する行に 30 分間、固定文とコードを表示します。再起動や同名の次の非同期起動で記録は消えます。`parent_notice` は送信中が `sending`、Mail の応答が `verified_sender: true`、配送 1 件、エラーなしの場合だけ `sent` です。既読は保証しません。

Codex の `codex_trust_aborted` はフォルダーの信頼確認待ちが終わり、起動を中止したことを示します。待機中に通知済みでも中止を別途知らせます。Antigravity の `mcp_not_ready` は初回タスク前のツール確認失敗です。起動ログでメニュー初回認識までの秒数、最後の Mail 表示、画面取得エラー数、時間切れかプロセス終了かを確認できます。

## 関連文書

- [Hooks と運用 helper](hooks.md)
- [Codex App 統合](https://github.com/gyroid-eth/orrery/blob/master/docs/codex-app.md)
- [Dashboard](https://github.com/gyroid-eth/orrery/blob/master/docs/dashboard.md)
- [設定](https://github.com/gyroid-eth/orrery/blob/master/docs/telemetry-configuration.md)
- [トラブルシューティング](https://github.com/gyroid-eth/orrery/blob/master/docs/telemetry-troubleshooting.md)

API 25: 旧 managed の `attempt_id` による起動・状態照会は廃止しました。`POST /api/spawn` と `GET /api/spawn-status?name=<name>` の標準の経路を使います。旧要求には `unsupported_attempt` を返します。

## dashboard のローカル操作用 route

| Route | 用途 |
| --- | --- |
| `GET /api/mobile-serve` | WSL のローカル dashboard でスマホ用 Serve の追加・解除を preview |
| `POST /api/mobile-serve` | preview の `action` と `revision` を JSON で確認。WSL の同一 origin のローカルブラウザーが対象 |
| `GET /api/wsl-anchor` | dashboard の WSL 保持状態と更新経過時間を表示 |
| `POST /api/wsl-anchor/lease` | 表示中の dashboard ページが `id` で保持を更新し、`release` で解放 |

画面での操作は [スマホ用画面](https://github.com/gyroid-eth/orrery/blob/master/docs/mobile.md) と [WSL の診断](https://github.com/gyroid-eth/orrery/blob/master/docs/telemetry-troubleshooting.md) を参照してください。

<a id="スマホ閲覧用api-28"></a>

<a id="スマホ閲覧用api-29"></a>

## スマホ閲覧用（API 30）

- スマホの直結先では `GET /view/model-inventory` で一覧を取得します。送信不可なら `review` は付きません。`POST /view/model-control` は送信可能なときだけ、確認時の `{token}` を受け取ります（スマホ・PC 間の中継とも上限 512 バイト）。`202` と `ticket` は受付を示し、最新の一覧と再照合してから実行します。
- `GET /api/peer-waiting` の各 PC は `slug`、`fresh`、`agents` を持ち、最新なら `mail_instance_id` と `stickers` も返します。活動行は `name`、`id`、`created`、`act_state` のみで、本文や作業フォルダは含みません。「メールだけ」では活動行は空です。対応する「全部」の接続では直近 16 件のうち `done` と `error` を返します（`message` は 160 文字まで）。例　`"model_results":[{"ticket":"0123456789abcdef0123456789abcdef","phase":"done","message":"Loaded"}]`

API 39から、snapshotのagentに任意の`work_disp`を含めます。稼働中かつ`act_state: work`で、上流の短い経過表示（例`2m05s`）を検証できたときだけです。停止・別状態・欠損・不正値では欄を付けず、表示側で経過を推測しません。

API 67 では、稼働中の agent の速度が有限の 0.1〜5000 tok/s で、測定から 300 秒以内なら `decode_tps` と `decode_active` を投影します。上流の取得に失敗して保持したスナップショットにも同じ期限を適用します。有効な `decode_avg_tps` と `decode_estimated: true` は任意です。測定元と測定時刻はリレー内部に留めます。ブラウザーが手元に保持したスナップショットを stale と判定した時点で、Decode の測定値を取り除きます。API 69 では Hermes と Antigravity の対話セッションにも同じ投影を適用します。

API 47 の旧運用では、稼働中の Claude Code・Codex CLI・dsh・Hermes の現在の tmux 画面に compact の操作表示を確認できた場合、`/api/agents` とスマホの snapshot の該当行に `reader_phase: "compacting"` を含めます。経過表示があれば `reader_phase_elapsed`（例 `2m 05s`）も含めます。既存の画面観測を使い、スマホには状態と経過表示だけを渡します。

`GET /api/mobile-mail?window=<period>`はloopback専用metadata endpointです。期間の既定は`day`（24h）。`all`、`day`、`15m`と、15〜43200の15の倍数を表す`m<N>`（分）だけを受け付け、先頭ゼロや小数は拒否します。既存のHost admissionを維持します。DB不在・project/schema/読取失敗は503、休眠中のglobal modeは明示拒否（admission通過後501、または既存global admissionの拒否）です。globalから旧DBへfallbackしません。不明・重複queryは400です。

200応答は`status: available`、`window`、`observed_at`、`edges`、`events`、`events_truncated`、`edges_truncated`、`invalid_timestamps`、`degraded`を返します。`edges`は実際の期間で集計したsource/target/kind/count/last_tsで最大10,000行。件数は方向別のto/cc宛先行数で、bcc・別projectの端点を除きます。`events`は最新200宛先行までで、安定した不透明`key`とsource/target/kind/count1/event_atを持ち、時刻・message id・recipient idの降順です。SQLはmetadataだけを読み、件名・本文・read/ack更新を含みません。不正時刻は除外してdegradedとして報告します。正常な空結果と取得不能は別です。

任意の[mobile relay](https://github.com/gyroid-eth/orrery/blob/master/docs/mobile.md)は、`/`、固定の同梱asset、`GET /view/snapshot?window=<period>`、後述の使用量、ピアのスナップショット、肖像を認証付きGET/HEADで返します。起動には`--enable`・正確な本人login・HTTPS .ts.net originが必要で、待受は127.0.0.1だけです。全asset/snapshot/肖像で外側Host・本人header・指定されたOriginを照合します。通常GETのOrigin欠損は許容します。他method、不明route/query、認証header重複、別Origin、upgrade、overrideは拒否。任意upstream URL・header転送・proxy環境・redirectは使わず、固定GETのJSONは4MiBを上限とし、通常の制限時間は2秒です。Androidホームショートカット向けに、単一の`Sec-Fetch-Site: cross-site`・`Sec-Fetch-Mode: navigate`・`Sec-Fetch-Dest: document`を伴う、queryなしのraw `/`へのGET/HEADだけは画面の殻を返しますが、本人・Host・存在時Originの一致は必須で、`/view/*`・asset・POSTや不一致Originの例外にはしません。

snapshotは`schema:1`・観測時刻・window・`period`（秒幅、活動時刻不明件数）、componentごとの`sources`（available/stale/unavailableと最終観測/age）、明示投影した`agents`、graphのMail/親子線、Mail/観測Statusのtimeline、切詰めflag、互換用のquota欄を返します。agentには正規名・provider/model/locality・nullable running/context・retired/state/act_state・最終活動を含めます。graph/agentsのunionを、両sourceの有効な最終活動とMail時刻の最大値で現在からの期間へ絞ります。未来/不明時刻を現在に置き換えず、有限期間では不明を除外し件数を示します。最近活動した退役済みは含み、runningだけで期間外を含めません。親子/Mail線は期間内端点だけです。Statusは`observed_at`とnullの`event_at`を持ち、relay開始後の最新200変化のうち期間・agent集合に該当するものを返します（超過は`states_truncated`）。文脈sampling時刻はnull。失敗時は古い値をstaleとして保持し、未取得を正常0に変えません。metadataのperiod cacheは最大4期間でpart/publishedを同時に破棄します。ブラウザーは15m〜30dの対数sliderを15分単位に丸め、200ms debounceし、全履歴は明示操作だけです。PCの期間契約は変更しません。

`GET /view/quotas` は macOS と WSL2 が共用する relay の、所有者認証済みの読み取り口です。引数は受け付けず、手元の dashboard の既存 `GET /api/quotas` を最大30秒で読みます。キャッシュ禁止の応答は `server_time`、`fresh_seconds`、`providers` を返します。各 provider は固定の識別子、状態、期間・残量・観測時刻・リセット時刻・状態だけを含みます。DeepSeek を dashboard で有効にしている場合は、米ドル残高と観測時刻を返せます。同じ期間では現在の値を優先し、通常のアカウント枠があればそちらを選びます。Demo を含め、provider が返すラベル、アカウント名、メール、トークン、診断情報は応答に含めません。取得に失敗した場合は503を返します。Reader は以前の値、リセット時刻を過ぎた値、観測から5分以上経った値を Stale と表示します。この読み取り口は Reader に同梱され、既存世代の dashboard API を使います。

`GET /view/peer-snapshot`は、手元のdashboardの`GET /api/peer-snapshot`を最大9秒で読み取り、no-storeで返します。引数があれば400、上流から取得できなければ503を返します。リレーは肖像の取得に使うリモートエージェントの有効な名前を、直近のスナップショットから最大200件保持します。

`GET /view/portrait?name=<NAME>&window=<period>`は、同期間の公開済rosterに含まれる正規名と、直近のピアのスナップショットから保持した有効名を受け付けます。固定loopbackの`GET /api/mobile-portrait?name=<NAME>`で既存のcase-insensitive custom map/overlay解決を試し、無効/欠落なら最長一致する同梱科学者suffixへfallbackします。私有pathやmapは返しません。PNGは512KiB・幅高1〜1024・signature/IHDRを検査し、2秒を上限にします。任意SVG/HTMLは返さず、取得/decode失敗はイニシャルへ。画像もno-store。loopback肖像APIはglobalでは利用できず、不正名/queryは400、画像なし/無効は404、globalは明示拒否です。

Activity は `/view/mail` に `preview=1` を指定して先頭ページまたは指定ページの各配信に件名（最大160字）と冒頭（本文の先頭1024字から空行・コードフェンス・先頭の見出し記号を除いた最初の行、最大120字）を取得します。既読・ACK は送信しません。旧版で未対応の場合は経路と時刻を表示します。通常のページとスナップショットに本文は含みません。

API30ではmetadataに不透明な`scope`と`next_cursor`を追加します。`GET /view/mail?window=<period>&cursor=<token>`は200宛先行の次ページで、内容を含みません。Graphのpair一覧は`a=<NAME>&b=<NAME>&direction=both|forward|reverse`を同経路へ追加し、最初だけcursorを省略できます。2名は同期間の公開済みrosterに必要です。方向/pairはSQLのLIMIT前に絞ります。keysetは時刻/message id/recipient idの降順。cursorはscope/period/pair/direction/boundaryと10分期限へ結び、最大256、relayの発行済eventは最大2000です。不正・重複queryは400、未知/失効event・cursorは410、取得不能は503です。ブラウザーは現在200行・最大20位置を保持し、定期pollで古いページを上書きしません。

`GET /view/message?window=<period>&event=<key>` は、認証後の1件タップに対応する件名と本文を返します。relayの発行済metadataと、現在project・to/cc宛先・期間・eventを照合します。`&message=<Mail id>`（通知の`message #<id>`）を付けると、relayはそのeventが同じMailのときだけ本文を返し、別のMailなら本文なしで`404 mail_message_mismatch`を返します（Mail idは返しません）。スマホの「全文」はこの形だけを使い、idの無いcardでは出しません。新しいloopback限定`/api/mobile-message`は同queryに`mode=content|revision|subject`を受け、改訂確認でもcanonical照合を先に行います。512文字のsubject、64KiB UTF-8のbodyと切詰めflag、opaque fingerprint/revisionを内部で使い、スマホへはevent/subject/body/切詰めflagだけを返します。revisionは公開する範囲の文字列と元byte長に対するdigestで、切詰め範囲外の同じ長さの変更を識別する保証はありません。本文はliteral textのみ。read/ACK・添付・返信・操作はありません。no-store、本文のログ/永続保存なし。close/別tap/期間/画面/背景/pagehideでDOMとrequestを消し、世代番号で遅延応答を捨てます。

API 61 から、グラフの新着表示は同じ経路に `mode=subject` を指定します。所有者認証と発行済み配信の照合を通った件名（最大160文字）と重要度だけを読み取り、返します。スナップショットと Mail 一覧は配信メタデータを返します。

metadata pageのloopback経路は`/api/mobile-mail-page`、固定24hの内部cache batchは`/api/mobile-cache-page?cursor=<token>`（初回cursorなし）です。後者は外部relayのroute mapには存在しません。認証済みsnapshot取得後にだけ単一workerを開始し、最大32通ずつ、実JSON応答4MiB未満、120秒のsweep予算、25ms yield、完了後60秒以上の再試行間隔で読みます。最大63非空page・2000 distinct message・32MiBのJSON論理byte量に制限し、全24hの収録が終わらない場合はpartial/unavailableです。JSON escapeで大きくなるbatchは縮小します。`mail_cache`には進捗status/messages/logical_bytes/上限/reasonだけを返し、cache辞書や本文は含めません。

本文と対応metadataは一緒に24h期限/LRU/byte予算で破棄します。scope変更で全失効、tapのcache hitも現在のcanonical revisionを再照合し、失敗時は古い本文を返しません。24hはcache範囲だけで、30d/全履歴の公開済eventも単件取得でき、古い本文はcache外です。reader停止でworkerをstop/joinして全内容を消します。新loopback APIもglobalでは501で、旧DBにfallbackしません。通常の閲覧ではターミナルや成果物は読みません。Terminalは下記の別opt-inです。本人認証と指定端末の制限は別で、配備時にはguideの実端末確認が必要です。

## スマホの起動フォルダ選択（API 68）

「Send from phone」が有効な場合、`GET /view/spawn` は `folder_picker: true` を返します。所有者認証付きのフォルダ取得経路は、どちらも同じ応答の32文字の `catalog` トークンと、現在のモバイルセッションの世代を照合します。

- `GET /view/spawn/dirs?catalog=<token>&directory=<index>` は `roots`、ルートから現在地までの `breadcrumbs`、直下の `directories` を返します。`directory` の省略時は先頭の認可済みルートを開きます。
- `GET /view/spawn/dir-search?catalog=<token>&directory=<index>&q=<name>` は発行済みフォルダの配下を検索します。検索語は255文字以内の空でないフォルダ名の一部を UTF-8 の URL クエリとして渡します。

フォルダ行は Demo モードでも `index`、`label`、許可ルート内の正規化済み `path` を返します。スマホにはフォルダ名とパンくずが表示され、ユーザー名・ホスト名・カスタム伏字語には通常の Demo モードの画面マスクが適用されます。同じ正規化済みフォルダはカタログの番号と `native_browser: true` の許可を引き継ぎます。ルート32件、パンくず64件、直下500件、検索30件、カタログ内の追加登録2,048件を上限とし、切り詰め時は `truncated` を返します。不正なクエリや未発行の番号は400、カタログの失効や世代不一致は409、利用できないフォルダは404、上流の障害は503です。relay は手元の Dashboard のフォルダ API を使用します。`/api/fs/dirs` は `mode=browse` で認可済み `roots` を追加し、`mode=scope` で子フォルダを列挙せずにパスを解決して `roots` を返します。`mode` を省略した場合の応答項目は従来どおりです。

既定候補、ルート、パンくず、一覧・検索結果、`last_directory` では、実際のホームディレクトリを指す項目だけが `home: true` を含みます。スマホはその項目を `~` と表示し、名前が `~` のフォルダでは通常どおりパスとツールチップを表示します。

`POST /view/spawn` の `directory` は従来どおり整数です。利用可能な既定候補は元の順番で並び、番号は発行元のカタログでのみ使用できます。relay は選択先の正規化パスを再検証し、その後でセッション世代を照合してから起動を転送します。ローカルの `POST /api/spawn` には `require_spawn_root: true` を付けます。この指定では dry-run を含め、Dashboard の現在の許可ルート内にある正規化済みの絶対パスが必要です。`remember_directory: true` を指定した起動が受理されると、relay はフォルダ1件をメモリに保持します。Demo モードでも、同じセッション世代の次のカタログは再確認済みの `last_directory` を返します。世代の変更や失効で記録を消します。ブラウザーのストレージには実パスを保存しません。利用可能な先頭の既定候補が初期選択です。

### 別の機械からの起動の選択（`launch_choices`）

API 31 のセッション（`configurable: true`）では、`GET /view/spawn` が `launch_choices: 1` と `naming`（`scientists` と `adjectives`。使用中の scientist は除きます）を返します。別の機械の ORRERY の New agent は、この印があるときだけ harness・Computer use・Browser・名前・role の欄を出し、印のない古い relay には従来どおり `computer: false`・`browser: false`・`role: ""` を送ります。各 harness の候補には、従来の `browser_modes`・`computer_modes`・`personal_browser`・`browser_ego_reason`・`computer_use_reason` に加え、Temporary を出せない機械では `browser_temporary_reason` が付きます。`computer_use_reason` は、Computer use を出せない機械（`computer_use: false`）でも付きます。

`POST /view/spawn` は省略可能な `name` を受け付け、Dashboard の `POST /api/spawn` に渡します。`name` の形は `POST /api/spawn` と同じで、大文字で始まる英字2〜64文字です（`BoldCurie` のように）。同じ形の部分をハイフン1つでつなぐこともできます（`Bold-Curie`）。名前の衝突はその起動で決まります。relay は受付票を作る前に、選択を自分のカタログと照合します。出せない harness・effort・Computer use・Browser の種類、使えない My Browser、profile のない ego lite の sign-in、Temporary も My Browser も出さない harness への古い形の `browser: true`、`configurable: false` での名前・role・道具の指定は、400 の `{"error": "invalid_launch", "reason": "<理由>"}` で断ります。`reason` はその機械のカタログの文で、起動はしません。古いクライアントは `error` だけを読みます。relay 経由の model が Computer use `off` を選んだときは、Dashboard に `tools.screen_off: true` を渡します。

### 自分を親にして別の機械に子を起こす

接続済みの PC からの New agent と `spawn_peer_child` は、起動先に `mobile.json` がない場合も使えます。相互 TLS で確認した Mail が、起動先のループバックにある Dashboard へ起動候補・フォルダ検索・起動・受付票の照会だけを渡します。Mail と Dashboard は同じ HOME を使います。スマホからのアクセスは有効になりません。

設定済みなら従来の mobile relay を使います。Phone access または Send from phone がオフの場合や設定を読めない場合は起動できません。起動先の Settings → Phone access を確認してください。未設定のまま使うには起動先の Mail と Dashboard を両方更新してください。

親の Dashboard で `GET /api/peer-relay/{machine}/view/spawn` を読み、上記の選択と新しい receipt を組み立てます。束縛済みの Mail で `spawn_peer_child(peer=machine, launch=選択)` を呼びます。`parent` は渡しません。応答は `status`（HTTP 状態）と `result`（受付結果）です。応答が途切れたら同じ receipt で `GET /api/peer-relay/{machine}/view/spawn/status?receipt=...` を確認します。

直接接続では Mail が `sender_name` と必須の `sender_token` を有効な登録と照合します。proxy は両方を束縛から補います。送り側の Mail だけが認証済みの名前と登録 ID を mTLS の `POST /v1/spawn-child` で伝え、受け側は証明書で機体を決めます。通常の relay からはこのパスを呼べません。受け側の Mail と mobile は同じ HOME を使い、乱数を含む要求全体の SHA-256 に対応する空ファイルを一度だけ消費します。これでブラウザーによる親の自己申告を拒みます。機体の秘密鍵や同じ OS ユーザーの権限を奪われると、この保証は失われます。

この経路で親付きの起動ができるのは、接続済みの機械で Mail が認証したエージェントだけです。子には起動先で直接起こした子と同じ権限が適用され（Codex は既定では `danger-full-access` と承認 `never`、Claude の sandbox と Hermes の Docker も手元の子と同じ）、親なしの起動の権限は変わりません。

起動先では通常と同じ書き込み許可、カタログ、フォルダ、道具、受付票の検査に加え、親の新しい名簿と Mail 宛先の一意性を確認します。子の登録に親の機体名・名前・登録 ID を固定し、配送時に ID が一致しなければ報告を拒否します。親の退役後に同名のエージェントが別のプロジェクトで唯一の宛先になっても、報告は引き継ぎません。旧版で失敗しても親なしの起動には切り替えません。

## スマホのTerminal（API 31）

通常の閲覧契約は維持し、別opt-inのpane adapterを追加します。previewとwriteは既定オフで、readerの有効化と`--phone-policy-reviewed`による運用者の申告が必要です（端末限定は複数可の推奨で、製品によるpolicy検証ではありません）。`GET /view/terminal`はcapability、POSTは固定`/view/terminal/{targets,preview,prepare,commit,cancel,status,image,file,keys,interrupt,steer,queue,approve,answer,escape,session}`の16本です。targets/previewを含む全POSTに本人・固定外側Host・単一の一致Origin・有限JSONを要求し、queryや任意proxyは受けません。本文へowner/reader identityを渡せません。readerが固定loopback `/_mobile/terminal/<operation>`へcontract `orrery-mobile-pane-v1`、owner、reader epochを付与し、両側capability/API31を照合します。起動epochが変われば旧handle/intentは失効します。

外側JSONは`targets:{epoch,name}`、`preview:{epoch,choice}`、`prepare:{epoch,choice,revision,text}`、`commit:{epoch,intent,confirmation}`、`cancel/status:{epoch,intent}`です。targetsは既存manager上でsession名が厳密一致するpane候補を最大128件、serialized16KiB以内に収まる件数まで返し、切詰めを明示します。複数は利用者が選び、別名/active paneへ推測しません。候補handleはowner/reader/bridge/paneへ束縛してメモリに30秒、選択後proofは最大16件です。前面previewは同じ選択leaseを更新できますが、preparedの本文・proof・30秒期限を延長しません。

previewは既存shared helperのfresh legacy admissionとkernel birthを使い、socket/server/session/pane/UID/bridge incarnationを取得前後に照合します。未知helper/OS/対象は拒否し、Codex launch bindingや登録DBを使いません。固定captureは末尾120行・表示12KiB、収集64KiB・全体3秒、返却JSON全体は実serialized byteで16KiB以内です。ANSI/OSC/C0/C1/方向制御を除去し、literal textと観測時刻・除去/切詰めを返します。本文はcacheしません。収集上限超過では本文を破棄してACK位置を維持し、3秒で終端未着ならそのcontrol streamを隔離して再利用しません。

端末の拡張previewは`X-ORRERY-Mobile-Preview: <lines>/<bytes>`（最大200行・16384 byte、`bytes`は4以上）をloopback側で要求したときだけ有効です。新旧どちらかが古い場合は40行・6KiBを使い、新しいreaderは応答が宣言した上限で検証します。bodyに`lines`または`bytes`を入れたtailには`history`（履歴の有無）が付きます。`offset`（最初は0）と、2回目からは前の応答の`snapshot`を付けたpageは、押した時の写しから`text`・`snapshot`・`offset`・`at_top`・`clipped`・`truncated`を返します。`snapshot`が変わったら写しが作り直されたので表示を作り直します。`clipped`は写しが古い行を落としたことを示します。拡張時もJSON全体は16KiBまでで、引用符のescape等で収まらない場合は末尾をさらに短くします。relayはUTF-8で応答し、非ASCII文字を`\uXXXX`へ膨らませません。

### モバイルから稼働中のターンに送信

Reader は `GET /view/terminal` に `X-ORRERY-Mobile-Steer: 1`（添付・複数行・待ち列の促進を使う場合は `2`）を付けます。応答が `enabled: true` と `steer: true` を返し、選択中のペインと対応エディタの稼働状態を確認できた場合は **Current turn** を表示します。既定は **Queue** です。Current turn の確認では `prepare` に `mode: "steer"` を付け、応答に同じモードがある場合だけ確認を進めます。`X-ORRERY-Mobile-Steer: 2` では添付・資料への書き込み・複数行の文も対象になり、待ち列の項目は送信先を確認できたときだけ `action: "promote"`（`queueId` 指定）で現在のターンへ送れます。`queue` 要求には `X-ORRERY-Mobile-Queue-Reason: 1` を添えます。

共有線のチケットを使う送信では、`commit` または `queue`（`action: "queue"`）に 48 桁小文字 16 進の `X-ORRERY-Ink-Ticket` ヘッダーを渡せます。

#### 貼ったスクショと共有線のモバイル経路

History が有効かつ本人認証・送信許可がある場合、以下の 2 つの経路を利用できます。

- `POST /view/conversation/pasted-image`（上限 14,000,000 byte）: 会話に貼ったスクリーンショットの画像と注釈・コメントを、同じ PC に接続された端末間で共有します。
- `POST /view/conversation/ink`（上限 550,000 byte）: 同じ会話で同じ画像や PDF に描いたペン線を共有します。

どちらも active な対象エージェント（貼付画像共有は稼働中かつ対応エージェント）のみ受け付け、拒否時は `403 {"ok":false,"error":"forbidden"}` を返します。

#### モバイルの Worktrees 経路

History が有効な場合、`GET /view/worktrees`、`/view/worktrees/detail?id=<32桁hex>`、`/view/worktrees/history?repo=<32桁hex>[&(before|page|entry)=<32桁hex>]`、`/view/worktrees/peers`（同じクエリ形式）、`/view/worktrees/peers/revision`、`/view/worktrees/revision`、`/view/worktrees/inventory` を利用できます。`POST /view/worktrees/title`（上限 4096 byte）は送信許可と同一オリジン確認が必要です。

relay は capability・prepare・commit・status・cancel に限り、単一の opt-in ヘッダーを受け付けて転送します。確定・照会・取消でも Steer のモードを保持し、ホストが送信前に実際のペインを再照合します。拒否時は下書きを保持します。結果が不明な場合は送信結果を照会できます。いずれの場合も自動再送は行いません。

prepareは1行4KiB UTF-8を改変せず束縛します。pending最大16件、結果metadataは最大256件/10分、同pane同時送信1件・6件/分です。commitは一回claimし、同write lock内でfresh同一pane検査から全chunk/Enterのwriteまでを行い、lock解放後に全tmux ACKを待ちます。5秒以内の全ACKでaccepted、部分失敗/timeout/errorはunknownで再送・残chunk補送0です。statusは照会のみ。プログラムの同一性や実行完了は保証せず、shell化/既存buffer/外部writer/最終検査後raceは残ります。UIと有効化・停止手順は[mobile guide](https://github.com/gyroid-eth/orrery/blob/master/docs/mobile.md#スマホからpaneを確認して送る)を参照してください。

会話の記録とfile・画像のpreviewは読み取り専用で、`--phone-policy-reviewed`（SettingsではPhone accessとI reviewed the policy）があれば既定でオンです。`--disable-history`で切れ、`--enable-history`は以前の起動コマンドのために残した旧flagです。`GET /view/history`は常に`{enabled, page_events}`を返し、オフのときは`reason`（`policy_not_reviewed`か`disabled`）も返します。有効時だけ`GET /view/conversation?name=<NAME>[&page=<token>]`があり、無効なら404です。nameは公開済み名簿にある名前に限り、`page`は同じ名前にこのreaderが発行した32桁hexの印に限ります（名前とcursorごとに1つ。時間では切れず、2048件を超えると長く返していない物から消える。消えた印は410）。path・cursor・その他のqueryは上流を呼ぶ前に400です。readerはOriginなしの固定loopback `GET /telemetry/conversation?agent=<NAME>&limit=40[&before=<cursor>]`をcockpitのportへ送り、API 35のboundの行の解決・再確認はcockpitが行います。本文は伏せません。上流JSONは8 MiB・15秒までで、時間切れは503の固定code `history_slow`（待てば直る）です。スマホへは`{ok, agent, provider, events, older, limited, omitted, tail_only}`を返し、eventは`id/kind(text|tool|mail)/role(user|assistant)/text/ts/truncated`と、任意の`mail`（`direction/sender/recipients/subject/importance/coverage/body/truncated`）と`files`（`label/kind`と、previewできるときだけ`ref`）を含みます。API 41 では、上流で `variant: "update"` が付いた assistant のテキストイベントに同じフィールドを付けます。本文とMail本文は16 KiB、tool名は160文字、1 pageは40件・512 KiBで切ります。応答は`\u`のescapeを使わないUTF-8のJSONで、送る大きさは最大640 KiBです。pageに収めるために外した発言は飛ばさず、`older`は残した中で一番古い発言の`cursor_before`から続けます。1件で収まらない発言はさらに短く切ります。`omitted`は、出せない・たどれない発言があったときだけ真で、スマホはその位置に印を出します。toolの出力とpath、diff、cockpitの参照IDとcursorは落とします。unbound/stale/未確認は固定codeの`{ok:false, error, reason_code}`で、人向けの理由文は渡しません。

新しい cockpit が付けた Markdown 画像参照は、event の任意の `markdown_images: [{target, ref}]` で返ります。1 event に最大8件で、`target` は発言か記録された Mail 本文に現れる画像パスの表記、`ref` は reader が発行した32桁hexです。画像も既存の preview を使います。cockpit は画像専用の読取で記録と binding を再確認し、解決済みの path を no-follow で開いて種類と大きさの上限を確認します。作業フォルダ外の対応画像も対象です。

Historyがオンの間だけ`GET /view/conversation/preview?name=<NAME>&ref=<id>`があります。`files`の要素のうち、cockpitが付けた形の正しい参照を持つものだけに`ref`（このreaderが発行した32桁hex。名前とcockpitの参照ごとに1つ。時間では切れず、16384件を超えると長く返していない物から消える）が付きます。そのうち`.md`のfileには、cockpitが場所を渡していれば`file`（そのPCでの絶対パス）も付きます。別のPCのcockpitが、手元の同じ名前のvaultにあるノートを探すための値で、読み取りの許可にはなりません。queryは`name`と`ref`に加えて、画像の縮小表示用に`thumbnail=1`を受け付けます。別の名前に発行した`ref`・期限切れは上流を呼ばずに410 `preview_expired`、不正なクエリは400です。

通常のテキストと画像の場合、readerはOriginなしの固定loopback `GET /telemetry/conversation/preview?ref=<cockpitの参照>&mobile=1`を送り、縮小表示には`thumbnail=1`も付けます。旧版が`invalid_query`を返した場合は参照だけで再取得します。記録・binding・root・canonical path・種類・大きさ・画素数の確認はcockpitが毎回行います。名前では断らず、textも伏せません。上流JSONは約5.4 MiB・15秒までで、Content-Lengthがこれを超えると読まずに`preview_too_large`です。スマホへは`{ok, kind:"text", label, text, truncated, notice}`（通常の text は UTF-8 で先頭 32 KiB。文書参照のある Markdown はこれより長く表示可能）か`{ok, kind:"image", label, width, height, data, notice}`を返します。画像はチャンクの順序と CRC が正しく、IHDRの幅と高さがcockpitの値と一致し、1辺8192 px・8 Mpx・4 MiB以内のPNGだけで、dataはその標準base64です。パレット付き PNG とアニメーション PNG にも対応します。アニメーションは 300 コマまでで、幅 × 高さ × コマ数は 1,600 万までです。失敗時は `{ok:false, error}` を返します。`preview_not_found`、`preview_not_text`、`preview_text_too_large` など既知のコードはそのまま返し、未定義のコードと `history_unavailable` は `preview_unavailable` に置き換えます。cockpit のエラー本文は渡しません。cockpitの`reference_expired`は410、`record_too_large`（参照を持つ記録が1 MiBを超える）は`preview_too_large`です。Content-Lengthと長さが違う上流の本文は拒みます。

ファイル形式によっては別の応答を返します。

- PDF（Word・PowerPoint の変換後も含む）と動画は `kind` が `pdf` または `video` で、データ取得用の `media_ref` を返します。Excel の `workbook` は `sheets`、STL・OBJ の `mesh` は `format`・`mesh_version`・`data` を含みます。 表と 3D には `document_path` も付きます。文書参照付き Markdown は通常の 32 KiB を超えて表示できます。
- HTML には `html=1` を付けます。中継が同じ参照で `POST /telemetry/conversation/html-document` を呼び、`kind: "html"` と `text`（元の HTML は 8 MiB まで）・`document_path` を返します。関連画像はさらに `image` に相対名の UTF-8 バイトを 16 進数で渡します。`thumbnail=1` とは併用できません。
- 手元の旧版で HTML 専用の経路がなく、従来の閲覧経路で読める場合は `html_update_required` を返します。手元では `GET /view/conversation/html` に同じ `name` と `ref` を渡します。旧版の接続先が専用の要求を `400 invalid_preview_query` または `html_update_required` で断ったときは、同じ接続先に `html=1` を付けずに一度だけ要求し、原文を表示します。

History がオンのとき、通常のプレビューは `ref`、パス指定は `POST /view/conversation/path` を使います。`{name,texts}`（32 件、各 2,000 文字、計 32,768 文字まで）に対し、`POST /telemetry/conversation/path-probe` が照合した最長の表示部分 `shown` と絶対パス `path` を返します。`{name,path}` は PC と同じ検査で開きます。Markdown は `POST /telemetry/conversation/path-image?mobile=1` を使い、vault 内のノートに会話の文書参照が付きます。旧版は本文を返します。未回答の付箋では文書参照と `document_path` を除きます。

`POST /view/conversation/image-region` は `name`、`image_version` と、`ref`・`path`・`{document,target,wiki}` のいずれかで画像を確認します。成功時は `{"ok":true}` を返し、`box` 指定時だけ切り抜いた PNG、原寸、切り抜き寸法と画素位置を含めます。

Phone access の Agent step 詳細は Terminal を有効にした本人に公開します。cockpit が会話参照を検証し、Shell・Edit・Read・MCP・Web の表示フィールドの選択、伏せ字、上限を適用します。relay は本人認証、agent と参照の対応、応答の型とサイズを検証し、その表示内容を中継します。

History と Terminal が有効な場合、詳細のある操作に `detail_ref` が付きます。`GET /view/conversation/detail?name=<NAME>&ref=<id>` はその agent に発行した ID で開きます。一般の操作は `{ok, kind:"tool", input, output, truncated}` を返し、結果が記録されていない場合は `output: null` です。cockpit の上限は入力 8 KiB、出力 64 KiB・400 行です。

Codex の Read 詳細は native MCP の Read 完了記録が対象です。通常の `function_call` は今回の対象外です。

API 64 では、Resume 対応の Cockpit に接続した Phone Reader の `GET /view/terminal` に `session_resume: true` が付きます。本人認証と Send from phone が有効なら、`POST /view/terminal/session` の `action: "view"` に `resume: true` を渡すと、停止済み会話の `can_resume` と `resume_reason` を受け取れます。同じ応答に `permission_batch: true` が付く場合もあります。Reader では一度の確認で、変更を選んだ権限か、変更のない場合は保存済みの権限で再開します。保存済みの権限で再開する場合、確認後の `action: "resume"` に同じ `epoch` と一度だけ使える `ticket` を渡します。

対応する Telemetry は `GET /api/version` に `resume_target_proof: true` を返します。Cockpit は desktop と同じ `POST /api/jump` に `open: false` と `resume_expected: {program, category, history_session_id, session_action_revision}` を渡します。起動の照合値は端末が残る `finished` ではハッシュ、端末がない `gone` と `retired` では `null` です。Telemetry は現在の会話と起動を照合し、確認済みの端末に限り置き換えます。照合情報は Cockpit と Telemetry の間で扱います。

Phone access のファイル preview は、cockpit が発行した文書参照を relay の `document` ID に置き換えます。cockpit は起点の Markdown を含む最寄りの Obsidian vault、Git リポジトリ、ファイルのあるフォルダの順で閲覧範囲を決めます。リンク先にも同じ範囲が適用され、Markdown、PNG、JPEG、GIF、WebP、PDF、対応動画を開けます。本人認証と History を通った `POST /view/conversation/document` は `name` と `document` に加え、`links` の解決、`target` の閲覧、または `target/wiki/media` の添付指定を受け付けます。`links` には Wiki 形式の宛先を文字列で、通常の相対リンクの宛先を `{"target":"../guide.md"}` の形で入れます。相対リンクを開くときは `target` に `"wiki":false` を添えます。relay は Wiki 形式と相対リンクの解決を別々に問い合わせるので、旧版の cockpit でも Wiki リンクを使えます。ノートと PNG の返却には既存 preview の上限を使います。PDF・動画には agent に紐づく `media_ref` が付き、`GET /view/conversation/document-media?name=…&ref=…` が HEAD と単一 Range を中継します。文書 ID と media ID は relay の上限256件の表で保持し、600秒で失効します。cockpit が元の会話の紐付けを照合し、配信前に添付が発行時と同じファイルかを確認します。

## Worktrees の表示対象

`POST /api/worktrees/title` はタイトル保存と同じ同一オリジン・`X-Orrery-Worktrees: 1`・JSON（最大4096バイト）で表示設定も扱います。モバイルの `/view/worktrees/title` では Reader と送信許可が必要です。設定は接続先の利用者の runtime に保存され、同じダッシュボードを開いた端末で共有します。

- `{"repos":"list"}` の `rows` は非表示も含みます。`machine` を省くとローカル、指定時は接続済みのフルアクセス peer を照会します。
- `{"repos":"folders","query":"app"}` は許可範囲内の候補を最大48件返します。`query` は任意の部分一致、階層移動には返された `folder`、続きには `offset` を使います。
- `repos` が `add` なら候補の `folder` と `key`、`hide` と `restore` なら一覧の `key` を渡します。所有機で Git 共通先まで確認し、12件の上限や未対応の相手では 409 を返します。非表示は Git や稼働中のエージェントを変更しません。

### Worktrees の題と返信待ち

最初のファイル予約の `reason` を `Task: 短い目的`（目的は利用者の言葉で 72 文字以内、改行・秘密・パスなし）にすると、予約と照合できた管理下 Git 更新に題が残ります。手動の題を優先し、Git の件名は変えません。通常の理由は題に使いません。管理指示でも最初の予約の `reason` に `Task: <short goal in the user's language>` を入れ、子エージェントに使う言語を伝えるよう案内します。
認証済みの Worktrees 共有では、新しい受信側が `X-Orrery-Worktree-Tasks: 1` を要求した場合だけ、任意の `task`、手動優先の印 `manual`、送信者別の未回答件数 `waiting`（取得不能時は null）を返します。質問本文は含めません。

### New agent の worktree 候補（`GET /api/spawn-worktrees`）

`X-Orrery-Worktrees: 1` を付けて `GET /api/spawn-worktrees?path=<dir>` を呼ぶと、そのフォルダーが Git リポジトリの場合に既存 worktree と管理用ルート（`AGENTSTACK_WORKTREE_ROOT`、既定 `<install_root>/worktrees`）での新規作成可否を返します。作成不可のときは `create: false` と理由文字列 `create_reason`（非対応 OS、`..`、相対パス、symlink、非ディレクトリ、`Syncthing` / `Obsidian`、書き込み不可）を返します。起動前には対象が変化していないか再検証します。

### Worktrees の題の翻訳（`POST /api/worktrees/translate`）

PC では `POST /api/worktrees/translate`（同一オリジン、`X-Orrery-Worktrees: 1`、`Content-Type: application/json`、最大 **65,536 byte**）を使います。スマホ中継の `POST /view/worktrees/translate` は History 有効・本人認証が必要で、同じ **65,536 byte** 上限・上流タイムアウト **55 秒**です（`op: "select"` のみ送信許可が必須）。

- `{"op":"state"}`: `{"version":1,"selected":"..."}`（空文字は初期オフ）を返します。
- `{"op":"choices"}`: 選択可能な `groups`、現在の `selected`、停止理由 `paused` を返します（ネイティブの Windows 上で直接動かす場合は空）。
- `{"op":"select","id":"<key-or-empty>"}`: サーバー側で解決できたモデルのみ保存し、停止記録を消します（未知の `id` は `409`）。
- `{"op":"batch","translate":"ja"|"en","id":"<selected>","rows":[[oid,title],...],"sources":[[repo,token],...],"cache_only":false}`: 1〜40 件を受け取り同順の訳文配列を返します。`cache_only: true` は保存済みの訳だけ即座に返します。不正形式は `400`、`selected` 不一致・モデル未提供は `409`、停止中・失敗は `503` です。作業フォルダー制限のある接続で許可外の行だけの場合は、停止理由 `workspace` を記録し `null` 配列で `200` を返します。
