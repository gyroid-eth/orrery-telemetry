# ORRERY Mail extraction

> English version: [agentstack-mail.en.md](agentstack-mail.en.md)

ORRERY Mail は public installer の coordination service です。この
repository の中で論理的に隔離された package として開発されており、
versioned contract と独立した export/test gate が安定するまで、repository
からの extraction（切り出し）は先送りしています。

実装は `packages/agentstack_mail` で保守されています。その provenance
snapshot は runtime dependency ではなく、あくまで audit の入力として残ります。

既定の endpoint は `http://127.0.0.1:18765/mcp` で、data は
`~/.agentstack/mail` 以下に置かれます。legacy と current の service を、
同じ書き込み可能な database や archive に同時に向けることは、どの test や
migration でも許していません。

caller-derived の compatibility surface は
`packages/agentstack_mail/fixtures/compatibility-tools-v1.json` で
version 管理されています。その 25 個の tool は、実行可能な caller と
出荷済みの model-facing contract の union（和集合）に、cutover 以降に
surface が獲得したもの（同じ fixture の `post_cutover_published` を参照）を
足したものです。Permission deny entry、negative instruction、Codex
Bridge-local の operation は source-extraction の root にはなりません。

標準の loopback MCP server は、ファイルの chip を表示する `show_files` も公開します。
同じ fixture の `direct_local_published` に含まれます。[直接接続での使い方](api.md#mail-に直接つないでファイルを表示する)を参照してください。

実装は次の順で進めました。

1. provenance、live tool schema、caller-derived tool contract を freeze する。
2. 隔離された configuration と、exact-schema な database copy/import gate を
   定義する。
3. identity、messaging/contact、receipt、reservation、notification の
   挙動を、live source に対する differential test 付きで port する。
4. machine-specific な notify daemon と tmux daemon を除いた HTTP と
   lifecycle の安定性を port する。
5. installer、doctor、bridge、hooks を、新しい endpoint、authentication、
   `orrery-mail` という MCP key へ一括で更新する。
6. 承認された authority switch の前に、coexistence、migration、rollback、
   fault、実機 soak の証跡を揃える。

最初の 4 つの gate は
[`packages/agentstack_mail/scripts/cutover_gates.py`](../packages/agentstack_mail/scripts/cutover_gates.py)
によって実行可能かつ hermetic です。automated contract 自体もこの gate
script の中にあります。実機 soak の手順と handoff runbook は一度限りの
event の議事メモであり、公開されていません。そこで記録された決定は
decision ledger fixture とその test によって強制され、drift は文書と
食い違うだけでなく test が落ちる形になっています。

provider identity と両方の client registration key は `orrery-mail` です。
install 時の migration は、同一 endpoint の entry を重複した authority を
作らずに置き換えるためだけに、legacy な client key を認識します。
authority は client から見える key に加えて、endpoint、data root、
ownership によって決まります。

## 現在の Core boundary

core の実装は、live の data/archive/tool-body の境界をそのまま renamed
package へ copy し、fail-closed な FastMCP subclass を通して contract が
名指す versioned tool だけを厳密に publish します。MCP resource と
compatibility 対象外の upstream tool は publish されません。それらの本体は
source からも削除済みです。

roster resource を publish していないため、tool の description は caller に、
ORRERY Telemetry runtime が割り当てた identity か `register_agent`/
`macro_start_session` が返した identity を使うよう指示します。
`list_contacts` は既知の link を返し、`whois` は既知の identity を検証し、
broadcast の配信は roster の応答を必要としません。Tool filtering で
public surface を減らすことはできません。contract の tool を 1 つでも
取り除く profile は、server の構築が fail closed します。

すべての production 設定は `AGENTSTACK_MAIL_*` の namespace を使います。
新しい設定が何もない状態では、解決される port は `18765` で、database、
archive、signals は `~/.agentstack/mail` 以下です。legacy の unprefixed
変数と CWD の `.env` は無視されます。install された package は今や
`agentstack-mail` を公開し、loopback-only な既定 `http://127.0.0.1:18765/mcp`
で厳密な boundary を配信します。最初の entry point は、authentication を
実施しているふりをするのではなく、non-loopback な bind と bearer/JWT の
設定を拒否します。`agentstack-mail --help` は server を起動せずに exit し、
`--host`、`--port`、`--path` はその process 限りで namespaced な endpoint
設定を上書きします。Identity mode の挙動は frozen source と互換のままです。
既定の `coerce` は非 canonical な明示 request に対して生成した name を
返すことがあり、不正な mode は `coerce` に fallback します。したがって
cutover profile は、固定された runtime identity のために
`AGENTSTACK_MAIL_AGENT_NAME_ENFORCEMENT_MODE=passthrough` を設定する必要が
あり、legacy の unprefixed key は意図的に隔離されたままです。Claude Code の
registration hook は、成功を記録する前に、明示された各 request を返された
name と比較します。不一致や読み取れない応答は非 0 で exit します。これは
transaction の rollback ではなく caller 側の拒否であり、tool call の後に
実行されるため、置き換わった server row が残る場合があり、既存の
`AGENT_NAME` を持つ session は success-flag guard によって一律に止められる
わけではありません。Codex には相当する PostToolUse hook がありません。
reserved な bootstrap と reregister の path はすでに不一致で止まりますが、
direct spawn、raw MCP call、Codex App の再認証は、cutover に必須の設定を
代替するものではなく、今後の課題として残っています。
Service helper/controller と copy/verify/rollback-assess の migration
command は実装済みです。Installer は既定でこの provider を、固定された
`orrery-mail` の client key で provision します。

### 直接接続と bound proxy の tool 対応表

loopback の直接接続（Claude の top-level 直接接続など）は、互換 25 個＋`show_files` の **26 個**を公開します。一方、bound proxy（`run-mcp.sh` → `mcp_server.py`）は binding に応じて **11 個**または **28 個**（直接接続 26 個相当＋proxy local の `bootstrap` / `runtime_status`）を公開します。

- **親なし standalone の direct binding**（`AGENTSTACK_PROXY_STANDALONE=1` かつ親なし）: **28 個**を公開します。うち自動承認対象は `PARENTLESS_APPROVED_TOOLS` の **23 個**で、`macro_contact_handshake` / `search_messages` / `summarize_thread` / `retire_agent` / `unretire_agent` の **5 個**は自動承認から外します。予約 tool は `reserve_files` 系の名前を維持し、上流の `file_reservation_paths` 等は二重に出しません。
- **親のある子**（`AGENTSTACK_PROXY_PARENT_AGENT` または継承された `PARENT_AGENT` あり、あるいは未明示）と **Codex App bridge**（root・child とも）: 下表の **11 個**に固定します。親の指定があれば standalone 印があっても起動を止めず 11 個で立ち上がります。
- **binding 引数の固定と秘密保護**: 下表で固定する引数（`$project` / `$self` / `$token`）は上流 schema から隠し、固定値と異なる値や `register_agent` の `existing_agent_id` は `ProxyError` で拒否します。応答中の `registration_token` 系は再帰的に `[redacted]` に伏せます。
- **初回 `tools/list` 失敗時の扱い**: 最初の上流 schema 取得に失敗した場合、proxy 自体は 11 個を cache せず次の `tools/list` で再試行しますが、最初の道具の一覧に失敗した client は `/mcp` でつなぎ直すまで 11 個のままです。

| 直接接続（26 個） | bound proxy（28 個） | 公開範囲 | 自動承認（28 面） | proxy が固定する引数・制約 |
| --- | --- | --- | --- | --- |
| — | `bootstrap` | 11 / 28 | 自動承認 | proxy local |
| `fetch_inbox` | `fetch_inbox` | 11 / 28 | 自動承認 | `project_key`, `agent_name`, `registration_token` |
| `send_message` | `send_message` | 11 / 28 | 自動承認 | `project_key`, `sender_name`, `sender_token` |
| `reply_message` | `reply_message` | 11 / 28 | 自動承認 | `project_key`, `sender_name`, `registration_token` |
| `acknowledge_message` | `acknowledge_message` | 11 / 28 | 自動承認 | `project_key`, `agent_name`, `registration_token` |
| `file_reservation_paths` | `reserve_files` | 11 / 28 | 自動承認 | `project_key`, `agent_name`, `registration_token` |
| `renew_file_reservations` | `renew_reservations` | 11 / 28 | 自動承認 | `project_key`, `agent_name`, `registration_token` |
| `release_file_reservations` | `release_reservations` | 11 / 28 | 自動承認 | `project_key`, `agent_name`, `registration_token` |
| — | `runtime_status` | 11 / 28 | 自動承認 | proxy local |
| `show_files` | `show_files` | 11 / 28 | 自動承認 | proxy local（直接接続は loopback local） |
| `whois` | `whois` | 11 / 28 | 自動承認 | `project_key`, `registration_token`（対象 `agent_name` は選択可） |
| `ensure_project` | `ensure_project` | 親なし 28 のみ | 自動承認 | `human_key` |
| `register_agent` | `register_agent` | 親なし 28 のみ | 自動承認 | `project_key`, `name`, `registration_token`（`existing_agent_id` は拒否） |
| `macro_start_session` | `macro_start_session` | 親なし 28 のみ | 自動承認 | `human_key`, `agent_name` |
| `fetch_summary` | `fetch_summary` | 親なし 28 のみ | 自動承認 | `project_key` |
| `fetch_topic` | `fetch_topic` | 親なし 28 のみ | 自動承認 | `project_key` |
| `health_check` | `health_check` | 親なし 28 のみ | 自動承認 | なし |
| `list_contacts` | `list_contacts` | 親なし 28 のみ | 自動承認 | `project_key`, `agent_name` |
| `macro_contact_handshake` | `macro_contact_handshake` | 親なし 28 のみ | 自動承認外 | `project_key`, `requester`, `agent_name`（相手選択可） |
| `macro_file_reservation_cycle` | `macro_file_reservation_cycle` | 親なし 28 のみ | 自動承認 | `project_key`, `agent_name` |
| `mark_message_read` | `mark_message_read` | 親なし 28 のみ | 自動承認 | `project_key`, `agent_name` |
| `request_contact` | `request_contact` | 親なし 28 のみ | 自動承認 | `project_key`, `from_agent`（`to_agent` は相手） |
| `respond_contact` | `respond_contact` | 親なし 28 のみ | 自動承認 | `project_key`, `to_agent`（`from_agent` は相手） |
| `retire_agent` | `retire_agent` | 親なし 28 のみ | 自動承認外 | `project_key`, `agent_name`, `registration_token`（自分のみ） |
| `search_messages` | `search_messages` | 親なし 28 のみ | 自動承認外 | `project_key` |
| `set_contact_policy` | `set_contact_policy` | 親なし 28 のみ | 自動承認 | `project_key`, `agent_name` |
| `summarize_thread` | `summarize_thread` | 親なし 28 のみ | 自動承認外 | `project_key` |
| `unretire_agent` | `unretire_agent` | 親なし 28 のみ | 自動承認外 | `project_key`, `agent_name`, `registration_token`（自分のみ） |

### 宛先の重複

`send_message` と `reply_message` で同じ宛先を `to`・`cc`・`bcc` の複数に入れると、`to`、`cc`、`bcc` の順で先にあるものだけを残し、1 通だけ配送します。大文字と小文字の違いは同じ宛先とみなし、`名前` と `名前@ラベル` は別の宛先として扱います。別のコンピューターの宛先は `bcc` だけに指定できず、`INVALID_ARGUMENT` を返します。

DB の制約違反は `DATABASE_INTEGRITY_ERROR`（`recoverable: false`）で返します。同じ引数で再試行しても直りません。

### Mail のスコープ（instance scope と旧 project scope）

ORRERY Mail は **instance scope**（新しい方式）を本線とします。新規 install では、installer が空の Mail DB を初期化する時点で単一の canonical project と `namespace_metadata.scope_mode=instance` を書き込み、最初から **instance scope** で始まります（切り替え作業は不要です）。

- **instance scope（新しい方式・新規 install の既定）**:
  - 1 台のコンピューター（1 つの ORRERY Mail instance）で単一の共有名簿を扱います。`health_check` は `capabilities.single_scope_v1` と `scope_mode: "instance"` を返します。
  - `ensure_project` はインスタンス全体を指す公開キー `/__orrery_global__` を `human_key` として返し、Mail ツールは `project_key`（`ensure_project` / `macro_start_session` は `human_key`）を省略できます。
  - 切り替え済み DB では、旧 project の識別子一覧を `legacy_project_keys_json`、各識別子の旧 agent 名と永続 agent ID の組を `legacy_agent_ids_json` に記録し、旧キーを明示した宛先は由来表で解決します。切り替え後に登録した agent は由来表に無いためどの旧キーでも届きますが、由来表にある別の旧 project の agent にはそのキーから届きません。未知の宛先を含む送信は配送前に拒否されます。
  - ファイル予約の保護範囲は `$AGENTSTACK_HOME/protected-roots.json`（下の `agentstack-protected-roots`）を編集フックが編集直前に読み、物理絶対パスで判定します。
- **project scope（古い方式・既存環境で維持）**:
  - 既存の **project scope** 環境（`install-state.json` がある、`--update-mail`、`connections/local.json` が `project`）は通常の installer / updater では変更せず、`scope_mode: "project"` のまま維持します。
  - project scope で `project_key` / `human_key` を省略または空にすると `MIGRATION_REQUIRED` を返します。従来の明示指定と従来の保護フォルダ設定が引き続き適用されます。
  - 承認済みの相手には、`名前@/project のパス` で project を明示して送れます。パスにピリオドがあってもかまいません（`BlueLake@/work/project.v2`）。Mail は symlink を解決して登録済みの project と照合し、宛先・CC・BCC のどれかを確かめられなければ配送しません。
  - 既存の project scope 環境を instance scope へ切り替えるには `agentstack-cutover` を使います。

### 保護フォルダ台帳（`agentstack-protected-roots`）

`agentstack-protected-roots list`、`add <dir>`、`remove <dir>`、`status --json [--check-path <file>]` でローカル台帳（`$AGENTSTACK_HOME/protected-roots.json`）を確認・編集できます。`add` は実在するディレクトリの物理パスを記録し、`/` を拒否します。ホーム、インストール先、`/tmp` を追加すると実効パスと広い範囲の警告が出ます。

**instance scope**（新しい方式）では通常ランタイムの予約フックがこの台帳を編集直前に参照します。**project scope**（古い方式・切替前）では従来の `AGENTSTACK_EXTRA_PROTECTED_ROOTS` と起動ディレクトリの保護設定が引き続き適用されます。

### project scope からの切り替えと事前検査

既存の **project scope**（古い方式）から **instance scope**（新しい方式）へ切り替えるには、`agentstack-cutover`（`preflight` / `run --dry-run` / `run` / `rollback`）を使います。手順と中断時の復旧は [project scope から instance scope へ切り替える](instance-scope-cutover.md) を参照してください。低レベルの読み取り専用検査は `agentstack-scope-migrate plan [--json]` でも直接実行でき、Mail の管理形態、project の衝突、引き継ぐ保護、止める writer を確認して `ready` / `blocked` / `unknown`（終了コード 0 / 2 / 3）を返します（[事前検査と低レベル仕様](scope-migration-preflight.md)）。

## Install と lifecycle

通常の installer は、bundled package を immutable な candidate virtual
environment へ provision し、namespaced な service environment を
render して、supervised-background な runner を起動します。runner は
crash した server を 5 秒後に再起動します。
`agentstack-mail-service foreground` は state-root の authority lock を
保持するため、restart が 2 つの writer を作ることはありません。薄い lifecycle controller が、
PID file、rendered-runner identity の厳密な照合、endpoint と database の
health check、短命な operation lock を追加します。

```bash
~/.agentstack/bin/agentstack-mailctl start
~/.agentstack/bin/agentstack-mailctl status
~/.agentstack/bin/agentstack-mailctl stop
~/.agentstack/bin/agentstack-mailctl restart
```

クラッシュ後の再起動は、render された runner が担当します。
command の異なる live な PID、owned PID file のない健全な endpoint、
別の database を報告する endpoint は、止められたり再利用されたりせず、
拒否されます。

動いている管理下の runner が port を開いているのに health の確認に失敗したとき、
`start` と `status` は最後の確認の結果を `(last probe: timeout)` のように添えます。
結果は `timeout`、`HTTP 503` などの HTTP status、`MCP error`、`database mismatch`
などです。port がまだ閉じているときは添えません。

### 受信箱の取得と古い message の削除

共通の指示では、Mail の依頼に取りかかるときに `acknowledge_message` を 1 回呼んで受領を知らせます。通知に本文がすべてあり、受信箱を開かずに始める場合も同じです。端末に通知が出たことを示す **Shown in terminal** だけでは、受領や作業の完了は分かりません。

- `fetch_inbox` に `since_id` を渡すと、その ID より大きい message だけを返します。
  `include_bodies` が `false`（既定）のときは、本文を DB から読みません。
- `before_id` を渡すと、その ID より小さい message だけを、ID の大きい順に返します。
  すべてをたどるときは、最初に `9007199254740991` を渡し、次からは受け取った中で
  いちばん小さい ID を渡します。空の結果が返れば終わりです。`since_id` と併用できます。
- `unread_only` を `true` にすると、自分がまだ既読にしていない message だけを返します。
  `unacked_only` を `true` にすると、確認応答（ack）を求められていて、
  自分がまだ返していない message だけを返します。既読のものも含みます。
  両方を `true` にすると、両方の条件に当てはまるものだけを返します。
- `fetch_inbox` の各行には、自分が既読にした時刻（`read_ts`）と ack を返した時刻（`ack_ts`）が
  UTC で付きます。まだのときは `null` です。取得しても、既読や ack は付きません。
- `fetch_inbox` は、返した message の通知だけを消します。`agentstack-await-reply` で
  待っている間の確認では、どの通知も消しません。
- 既定では message を DB から消しません。Mail の process に
  `AGENTSTACK_MAIL_RETENTION_READ_DAYS`（日数）を渡すと、それより古く、全員が既読にし、
  要る確認応答（ack）もそろった message を 1 時間ごとに少しずつ消します。`messages` に
  `reply_to` 列がある DB では、返信が付いた message は残します。標準の Mail の
  `messages` にはこの列がありません。Git の archive には履歴が残ります。
- 新しく作った SQLite DB は、空いたページを少しずつ回収します。

### 常駐サービスのログ

管理下の service.env では `AGENTSTACK_MAIL_LOG_RICH_ENABLED` と
`AGENTSTACK_MAIL_TOOLS_LOG_ENABLED` の既定値は `false` です。受信箱の応答内容は
ツールログに記録しません。`AGENTSTACK_MAIL_TOOLS_LOG_ENABLED` に無効な値を指定した
場合は、本文の意図しない記録を防ぐため、設定を書き込む前にインストーラーが停止します。
supervised-background の起動・再起動では、macOS の
StartInterval による定期起動も含め、呼び出し元の環境変数、インストール済みの
`env.sh`、render 済み `service.env` の順に優先します。

直接 launchd が管理するサービスは `agentstack-mail-service foreground` を起動し、
ジョブの `EnvironmentVariables`、`service.env`、既定値 `false` の順に優先します。
`env.sh` は読み込まず、`mailctl restart` の呼び出し元環境変数も
`launchctl kickstart` には渡りません。詳細ログを有効にするにはジョブの環境または
render 済み service environment に値を設定します。これらは所有権を検証するため、
封印済みの稼働中ファイルを直接編集せず、文書化された render と人が承認する
切り替え手順を使ってください。

supervised-background サービスの `agentstack-mail.log` は、使用中の 1 本と
バックアップ 3 世代をそれぞれ 5 MiB に制限します。標準出力と標準エラーは改行が
なくても、受信したバイト数に応じてローテーションします。
`AGENTSTACK_MAIL_LOG_MAX_BYTES`（1,024〜67,108,864 バイト）と
`AGENTSTACK_MAIL_LOG_BACKUPS`（1〜10 世代）で上限を変更できます。無効な値や
範囲外の値には既定値を使います。起動時には上限を超えたログの末尾を残し、世代数を
超えたバックアップを削除します。ログファイルのパーミッションは `0600` です。

### 応答しなくなった管理下の Mail を自動復旧する

`AGENTSTACK_MAIL_HEALTH_WATCHDOG=1` を設定してサービスを再起動すると、
自動復旧が有効になります。既定値は `0` です。直接 launchd が起動する場合も、
launchd や systemd のタイマーを含め `agentstack-mailctl` がバックグラウンドで
起動する場合も、foreground supervisor が同じ監視を行います。
バックグラウンド起動では、呼び出し元の環境変数、インストール済みの `env.sh`、
render 済みの `service.env` の順に優先します。直接 launchd が起動する場合は、
承認済みの render 手順を通じてジョブの環境または `service.env` に設定します。

監視は loopback の `/health/liveness` で管理下の子プロセスの HTTP 応答を確認します。
データベースへのアクセスや認証情報の送信は行いません。`localhost` では IPv4 と
IPv6 に確認時間を配分します。現在の子プロセスから正常な
応答があれば連続失敗回数をリセットします。再起動時は子プロセスグループに
SIGTERM を送り、最大 10 秒待ってから、終了していなければ SIGKILL を送ります。

| 設定 | 既定値 |
| --- | --- |
| `AGENTSTACK_MAIL_HEALTH_WATCHDOG_START_GRACE` | 子プロセス起動後 210 秒 |
| `AGENTSTACK_MAIL_HEALTH_WATCHDOG_INTERVAL` | 確認間隔 10 秒 |
| `AGENTSTACK_MAIL_HEALTH_WATCHDOG_TIMEOUT` | 1 回の確認につき 2 秒 |
| `AGENTSTACK_MAIL_HEALTH_WATCHDOG_FAILURES` | 連続 3 回の失敗（最小 2 回） |
| `AGENTSTACK_MAIL_HEALTH_WATCHDOG_COOLDOWN` | 自動再起動の間隔 60 秒 |
| `AGENTSTACK_MAIL_HEALTH_WATCHDOG_MAX_RESTARTS` | 障害ごとに 3 回まで自動再起動 |

失敗と復旧判断は `mail_health_watchdog` イベントとしてログに記録されます。
再起動回数が上限に達した後も確認を続け、5 分間正常な応答が続けば自動復旧を再開します。
回数がリセットされる前に再起動した子プロセスが終了した場合は、運用者が手動で
サービスを再起動するまで待機します。OS が子プロセスの起動を拒否した場合は、
同じ再起動回数の上限内で間隔を空けて再試行し、上限に達したら手動再起動を待ちます。

### reboot 後の再起動

runner は `nohup` で起動されるため reboot を生き延びません。そのため
installer は *supervising trigger* を登録します——macOS では launchd job
`org.agentstack.mail`、Linux では oneshot service と `.timer` の組で、
その仕事はただ 1 つ、login 時とその後 5 分おきに `agentstack-mailctl
start` を実行することです。これはインストールのたびに、installer が
すでに健全な server を見つけた場合を含めて登録されるため、既存の
setup に対して `install.sh` を再実行するだけで得られます。

unit が持つのは `HOME`、`AGENTSTACK_HOME`、`PATH` だけです。
`agentstack-mailctl` はそれ以外のすべてを `env.sh` から読むため、
trigger は operator が手で打つのと全く同じ command を実行し、
再 render された service env を自動的に取り込みます。これらの path を
unit に固めて焼き込んでしまうと、再インストール後も静かに以前の render を
起動し続けてしまいます。それぞれの起動は意図的に one-shot です
（`KeepAlive` false / `Type=oneshot`）。controller は server を `nohup`
に渡して終了するため、restart-always な unit だと server ではなく
*controller* をループで再起動してしまいます。繰り返しは launchd の
`StartInterval` と systemd の timer から来ます。systemd の unit は
`KillMode=process` も設定します。これがないと、既定の control-group
cleanup が、oneshot controller が終了した瞬間に起動したばかりの server を
kill してしまいます（WSL2 で確認）。launchd の plist は同じ目的で
`AbandonProcessGroup` を true にします。launchd は job が終了すると、job の
process group に残っているプロセスを終了処理の対象にし、`nohup` は
process group を変えません。この key が無いと、trigger 自身が spawn した
runner と server は「ORRERY Mail started」と log に書かれたあと、job の
終了直後（reboot 直後の Mac での 2026-09-17 の観測では、次の 2 秒刻みの
観測まで）に消えていました。別の process group で既に動いている server
（operator が手で `start` したものなど）にはこの終了処理は及びません。`start` は冪等です——owned PID が
生きていて健全なら "already running" と報告して 0 で exit するため、
再実行のコストはなく、何もすることがなければ静かなままです。その出力は
`agentstack-mail-autostart.log`（launchd の `StandardOutPath`、systemd の
`StandardOutput=append:`）に書かれ、server 自体の log とは分かれています。

**起動中の server は失敗ではありません。** controller が自分で runner を
spawn する経路（`nohup`）では、`start` は port が開くまで
`AGENTSTACK_MAIL_START_GRACE` 秒（既定 180）、開いてから health が返る
まで `AGENTSTACK_MAIL_HEALTH_GRACE` 秒（既定 30）待ちます。どちらも壁時計
の期限で、期限は probe と probe の間で判定するため、期限を過ぎた時点で
進行中だった probe が終わるまでは超過しえます（probe は Python を起動
してから 1 秒の socket timeout を使い、probe 全体の上限はありません）。
0 は probe 1 回だけを意味します。値は controller が動く環境（operator の
shell、または installer が再生成する `env.sh`）から読みます。

以前は probe **150 回**という 1 つの窓しかなく（probe ごとに Python を
起動するため、計測した Mac では port が閉じたまま約 48 秒）、切れると
controller は**自分が起動したばかりの runner を kill** していました。
起動にそれ以上かかる server は、listen する直前に殺されます。遅い runner を使った fixture で
この kill は再現します。2026-09-16 に maintainer の Mac で reboot 直後の
login 時 `start` がこの失敗文で終わり、5 分後の 2 回目で立ち上がった
（その 2 回目は runner 開始から startup complete まで 47 秒）事象が
ありますが、1 回目の runner が何秒目で殺されたかは記録が無く、cold start
が原因かどうかは確定していません。

今は grace を使い切っても生きている runner は kill せず pidfile を残し、
メッセージに経過秒と port の状態（`still starting after 180s (endpoint
port closed); runner pid N left running (starting or stuck)`）を出します。
pid が生きていることは正常な起動中の証明ではないので、「起動中か stuck」
と言います。次の `start`（timer または operator）は同じ runner を見つけ、
port がまだ閉じていれば **待たずに**そう報告して lock を手放します
（sweep が lifecycle lock を長く握ると、operator の `stop` が
「another lifecycle action is active」で拒否されるため）。port が開いて
いれば health grace だけ待ちます。稼働中の legacy runner で `start` または
`status` が health 失敗を報告するときは、最後の probe の結果
（`timeout` や `HTTP 503` など）を添えます。runner が exit した場合だけ pidfile を
消し、そう報告します。launchd が server を直接 supervise する経路では
controller は runner を kill しないので、この変更の対象外です（health の
待ちは同じ deadline を使います）。

`agentstack-mailctl stop` は尊重されます。その意図を
`runtime/agentstack-mail.stopped` に記録し、sweep は明示的な `start` や
`restart` がその hold を解除するまで、意図的に止められた server を
そのままにします。この記録がなければ、trigger は次の発火時に operator の
stop を静かに取り消してしまいます——修正前に実測したところ、`stop` は
「ORRERY Mail stopped」と報告し、続く sweep は「ORRERY Mail started」と
報告しました。

launchd も systemd も使えない場合、installer は黙って skip するのでは
なく明示的にそう伝えます。autostart の欠落は、machine が実際に reboot
するまで見えないからです。これは仮定の話ではありません。2026-08-16、
maintainer の Mac で reboot した後、dashboard は動いているのに mail
server はなく、古い legacy service が port 8765 を握ったままでした（新規インストールでは既定ポートは `18765` で、旧来の環境では明示指定の `8765` が残る場合があります）——
その後に登録されたすべての agent は間違った database に書き込み、何も
error を報告しませんでした。

`agentstack-uninstall` は、install manifest に記録された他の service と
一緒に、この trigger（launchd/systemd の job と unit file の両方）を
削除します。

**この仕組みがカバーする範囲。** render された runner は、crash した
*server* を 5 秒後に再起動します。*runner 自体* が kill された場合は、
trigger が次の sweep で拾います（sweep が存在する前に実測: pidfile は
残り、port は閉じたまま、次の login まで何も再起動しませんでした）。
port が空いている stale な PID は自動的に回復しますが、port を
unhealthy な、または無関係な listener が握っている stale な PID は、
奪い合うのではなくメッセージ付きで拒否されます——sweep は再試行します
が、自分が所有していない listener を追い出すことはしません。即時の
回復は `agentstack-mailctl start` です。

### watcher も 1 つの service

tmux への配信は `hooks/watch_agent_mail_signals.sh` が行い、Mail server
とは別の長時間稼働 process です。2026-09-07 以降、installer はこれを
`org.agentstack.mail-watcher`（launchd、`KeepAlive`）または
`org.agentstack.mail-watcher.service`（systemd user unit、
`Restart=always`）として登録し、`~/.agentstack/runtime/mail-watcher.log`
へ log します。それ以前は `agent-start` と Codex bootstrap だけが、
detached な tmux session としてこれを起動していたため、agent がすべて
dashboard から spawn された host では signal が溜まる一方で何も配信され
ませんでした（`wsl --shutdown` 後の WSL2 で確認）。watcher は
single-instance lock を保持するため、`agent-start` の tmux fallback は
service がすでに動いている場合は手を引くようになりました。installer は
unit を登録する際、残っていた `mail-watcher` tmux session も退役させます。
`/api/mail-watcher-health` は `watcher_mode` として `launchd`、
`systemd-user`、`pidfile` のいずれかを報告します。

## upstream からの手動 migration

Migration は installer の step ではなく、operator が手で行う手続きです。
まず upstream の writer を静止させ、canonical な絶対 path で database、
archive、signals を特定します。移行先はまだ存在してはいけません。
repository checkout から、3 つの projection すべてを copy し、その後
verify します。

```bash
LEGACY_DB=/absolute/path/to/storage.sqlite3
LEGACY_ARCHIVE=/absolute/path/to/git_mailbox_repo
LEGACY_SIGNALS=/absolute/path/to/signals
DESTINATION="$HOME/.agentstack/mail"

uv run --project packages/agentstack_mail agentstack-mail-migrate copy \
  --source-db "$LEGACY_DB" \
  --source-archive "$LEGACY_ARCHIVE" \
  --source-signals "$LEGACY_SIGNALS" \
  --destination-root "$DESTINATION"

uv run --project packages/agentstack_mail agentstack-mail-migrate verify \
  --source-db "$LEGACY_DB" \
  --source-archive "$LEGACY_ARCHIVE" \
  --source-signals "$LEGACY_SIGNALS" \
  --destination-root "$DESTINATION"

./scripts/install.sh
```

この手順は 2026-08-12 の実際の切替で使われました。database と archive、
合計約 6 万件の record が、無事に copy され照合されました。source
snapshot が verifier の下で変化しないよう、copy と verification の間は
upstream の service を止めたままにしてください。

## Rollback

installer は external provider へ自動で切り戻すことはしません。ORRERY
Mail を停止し、migration と configuration の backup を使って、意図的に
手動で rollback してください。

## Notification layout の互換性

ORRERY Mail は、message ごとに 1 つの signal を
`signals/projects/<project>/agents/<agent>/<message-id>.signal` に
書き込みます。bundled の `hooks/watch_agent_mail_signals.sh` はこの
layout を再帰的に発見し、入れ子になった `message` の metadata を抽出し、
notification を注入し、正常に配信できた message 単位の signal だけを
削除します。Repository installer の regression test は、隔離された
signals/runtime root と fake tmux boundary の中で、まさにこの
producer-shaped な path を検証します。live の watcher や port には
一切触れません。

File-reservation の activity probe は upstream #240 の one-pathspec な
Git walk に収束させたうえで、process-global な concurrency limit 8、
probe ごとの 3 秒の deadline、status-pass 全体の 4 秒の budget を
追加しています。timeout した、失敗した、または不完全な filesystem/Git
probe は明示的に unknown な activity として扱われるため、stale な
auto-release を引き起こすことはできません。TTL の失効は変わりません。
package-local な performance gate は、57 個の具体的な tracked path を
5 回繰り返し、6 秒以下の median と、完全に一致・完了した run を最低 3 回
要求し、最大値は別に報告します。Fingerprint は可変な activity
timestamp を除外します。

## Archive commit の latency と startup 時の修復

archive を書く tool は、返る前に SQLite を確実に更新し、audit file を
書き込みます。それら file の Git commit は既定で非同期に queue されます。
queue が上限の100件に達すると、超過分をメモリに保持し、同じワーカーが
投入順に処理します。非同期モードでは投入後に応答を返し、要求が Git の
処理能力を上回る間はメモリ上の超過分が増えることがあります。
終了処理がキューの受付を閉じた場合、非同期の書き込みは監査ファイルを残し、
起動時の修復へ回すことをログに記録します。同期 mode では受付終了をエラーとして返します。
`AGENTSTACK_MAIL_ARCHIVE_COMMIT_ASYNC=false` を設定すると旧来の同期的な
挙動に戻せます。この kill switch は、deployment で queue や commit の
失敗が観測された場合に備えて残してあります。

macOS と Git 2.30 以降の Linux（WSL を含む）では archive の stage と commit に native Git を使い、大きな index を
Python で読み書きする CPU 負荷を減らします。author・committer・message・
Agent trailer と commit の順序、既存の commit hook の呼び出しと失敗の扱いは
維持します。古い Git の Linux では従来の GitPython 経路を使います。
非同期 queue・batch のまとめ方・lock・retry と Windows の処理は変わりません。
index の形式や利用者の global Git 設定は変更しません。
監査fileはignoreやtext/clean filterを通さず、生bytesとfile modeをindexへ登録します。

trade-off は Git の projection に限られます。process や machine の
hard shutdown は、tool が返った後で commit を取り消してしまうことが
あります。database は commit されたままで、audit file は archive の
working tree に uncommitted な file として残ります。次に server が
起動したとき、既存の archive heal pass が stale な Mail lock artifact（Git 自身の stale lock は GC の排他を取得できた場合のみ）を
除去し、untracked かつ modified な audit file を発見して、service が
work を受け付け始める前に同期的に commit します。recovery や
maintenance の失敗は log されますが、database や file を破棄することは
ありません。

新規・既存の Mail archive を開くとき、その repository に限って
`maintenance.auto=false` を設定し、通常の Git commit などに付随する
自動メンテナンスを抑止します。設定に失敗した場合は log して処理を続け、
native commit でもコマンド単位で自動メンテナンスを無効化します。
開発対象 repository と global config、
`gc.auto` のしきい値は変更しません。
`git gc --auto` は server の起動後に background task で実行し、Mail の
稼働中は 24 時間ごとに再確認します。`.git` 以下の marker により、restart
のたびにしきい値を確認することはありません。`--auto` が第 2 の gate を
担うため、repack が走るのは Git 自身の loose-object や pack のしきい値が
それを必要だと判断したときだけです。Git が実際に maintenance を始めた
ときは、`gc.autoDetach=false` により、完了と失敗がその task から観測可能
なままになり、server に影響せず log されます。同一 archive では GC の
期限判定・実行・成功 marker の更新をプロセス間の排他で保護し、別の
process が実行中なら重複起動せずに終了します。そのため、長い repack が
走っても port を開く時間や終了する時間が遅れることはありません。

規模感として、2026-08-14 の Tier-1 計測は、開発用 MacBook Pro、Python
3.12.2、ephemeral な loopback server、空の scratch archive、3 回の
warmup 後の 25 回の計測、production 相当の tool log を有効にした状態で
取得しました。`commit_async=true` では、register/send/reservation の
p50 はそれぞれ 32/76/47 ms（p95 は 41/89/58 ms）でした。同じ machine・
同じ scratch-archive 形状で `commit_async=false` の場合は、217/310/259
ms（p95 252/344/271 ms）でした。これはその machine とその profile に
限った比較 data であり、普遍的な latency の約束ではありません。実行
可能な gate と記録済みの全設定は
[`bench/tier1_latency.py`](../bench/tier1_latency.py) と
[`bench/README.md`](../bench/README.md) にあります。

dirty patch は repository だけの audit 入力のままであり、それに付随して
いた Git bundle はもう配布されておらず、wheel と source distribution
からは除外されています。Distribution gate は、両方の artifact 種別が
runtime module、NOTICE、両方の license、versioned な fixture を確かに
含んでいることを検証します。

## Behavior differential gate

承認された Core base の full SHA は
`fixtures/differential-expected-divergences-v2.json` だけが所有し、
prose はそれを反映しません。Artifact verification は、packaged fixture
をその checkout の fixture と byte-match させ、その commit object が
永続的な local branch、remote-tracking branch、または tag から到達可能な
場合に限って base として受け入れます。CI は full history を fetch する
ため、shallow / unfetched な object と、存在はするが到達不能な object は
異なる失敗として区別されます。承認された base は review の anchor で
あって candidate ではありません。Local と push の lane は checkout された
まさにその `HEAD` を使い、pull-request の lane は、その lane が checkout
した synthetic merge の `HEAD` をそのまま使います。同じ full な
candidate SHA を、exact-checkout、`candidate-source-bound`、そして
candidate-bound なすべての evidence verifier に渡す必要があり、この
2 つの SHA が互いに取り違えられることはありません。Behavior test は、
operator が供給する場合、frozen された live baseline を Git bundle と
dirty patch から authenticate・再構築し、live と Core を別々の
subprocess として起動します。Worker environment が継承するのは OS の
bootstrap allowlist だけで、database、archive、signals、home、
temporary file、Git identity、port、import root は明示的に隔離されます。
Test の入出力は private で、symlink escape と source-origin drift は
fail closed し、developer の AgentMail checkout は一切参照されません。

順序付けられた scenario は次のとおりです。

1. identity、contact、messaging、topic/inbox、mark-read、acknowledgement
   replay、reply、full-text search、heuristic な thread summary。
2. Unicode reservation の idempotency/conflict/renew/release と、
   message 単位の signal、BCC の privacy。
3. health、start-session、reservation-cycle、contact-handshake、
   summary fetch、retirement の lifecycle。

これらの union は、contract が名指す versioned tool と正確に一致します。
それぞれの operation は call window を記録するため、300/900/604800 秒の
TTL の挙動を、不安定な wall-clock 推定なしに検証できます。oracle は、
公開される structured/text projection、SQLite の integrity と foreign
key、schema identity、relational ID、Git の fsck と cleanliness、
archive の filename/frontmatter/copy/thread derivation、signal の
recipient、token の非開示、receipt の idempotency を、絶対 clock 値を
正規化する前に検証します。Timestamp の正規化は、すべての timestamp を
1 つの wildcard に置き換えるのではなく、時系列順と等価類を保存します。

versioned な divergence manifest は wheel と sdist に packaging され、
live fixture と Core source に対して検証されます。許容するのは、
live 40/0/21/0 対 Core 25/0/0/0 という exact な tool/concrete
resource/resource template/prompt の publication surface、renamed と
isolation の既定値、provenance と lazy-LLM boundary、3 件の
roster-resource description の書き換えだけです。manifest の単一の
`product_decisions` array が normative な decision ledger です。各
entry は selection、implementation、cutover の各状態を独立に記録する
ため、selected な design が implemented や cutover-approved な挙動と
取り違えられることはありません。この文書は entry の scope を意図的に
重複記載しません。unselected な entry と selected だが unimplemented な
entry は `comparator_disposition: fail` のままです。実装済みの
selection は allowance ではなく、選択された挙動を必ず assert しなければ
なりません。現在の ledger は、承認済みの authority-cutover の選択を
`go` として記録しています。別 scope の post-cutover の follow-up が
`no_go` のままであっても、その承認を覆すことはありません。

## Decision material

- normative な選択は decision manifest fixture にあり、
  `test_decision_manifest.py` によって pin されています。それに付随した
  evidence packet は cutover 当時の資料であり、公開されていません。
- [Claim/enrollment design](agentstack-mail-claim-enrollment-design.md)
  は、credential 発行、legacy な null-token の ownership 証明、
  recovery、macro との統合、migration、rollback への影響を扱います。
  normative な選択は manifest ledger に留まります。
- [Performance gate design](agentstack-mail-performance-gate.md) は、
  timing-normalization の blind spot を埋めるために必要な、独立した
  measurement boundary を規定します。これは design であって、実装済みの
  budget や release gate ではありません。

## 通知端末までの遅延を採取する

`scripts/measure_mail_notice.py` は手動の計測器です。watcherの配送・timer・
state schemaや製品の既定は変更しません。モデルやproviderを使わず、通知が
測定用端末の入力へsubmitされた時刻を記録します。実CLIのターン開始や応答の
速さの保証ではありません。実サービス・identityの準備と採取はoperatorが行います。

### 準備と観測点

正規の登録手順で使い捨ての送信者・受信者を1体ずつ用意し、programを両方とも
`mail-notice-measure` にします。Claude/Codexとして偽装登録しません。送信者の
既存bound proxyへ接続する環境を正規のlauncherと同じ方法で準備してください。
計測器は製品の `integrations/codex_app/plugin/scripts/run-mcp.sh` を使い、
`runtime_status`・`whois`でprogramと宛先を照合してから `send_message` を呼びます。
登録・fetch・token file読取・独自のMail HTTP transportは実装していません。
必要なbindingが用意できない場合は固定reasonと非0で止まり、別経路へ切り替えません。
既存direct proxyのhandoffは `AGENTSTACK_PROXY_AGENT_NAME`、
`AGENTSTACK_PROXY_TOKEN_FILE`、`AGENTSTACK_PROXY_PROGRAM=mail-notice-measure`、
`AGENTSTACK_PROJECT_KEY` と、正規の接続先 `AGENTSTACK_MCP_URL` です。
token fileは正規登録が保存した送信者本人のものをproxyだけが読みます。計測器へは
fileのpathを環境で引き継ぎ、tokenの値を読んだり引数へ写したりしません。
programも正規登録時に一致させます。通常のClaude/Codexの名前・資格を流用しないでください。
この準備の実運用での確認とcleanupはoperatorが担当し、合成proxy試験の成功では代替しません。

同じhost・bootで作成したrun UUIDとclock-domain UUIDを両側へ渡します。
`MEASURE_SENDER` / `MEASURE_RECIPIENT` は正規登録が返した名前、`MEASURE_DIR` は
自分の新しい測定用directoryです。資格情報の値を引数へ渡さないでください。

まずcollectorを起動します（下の390秒は100通の採取例であり、製品の寿命ではありません）。

```sh
python3 scripts/measure_mail_notice.py collect \
  --run-id "$MEASURE_RUN" --clock-id "$MEASURE_CLOCK" \
  --sender "$MEASURE_SENDER" --recipient "$MEASURE_RECIPIENT" \
  --fifo "$MEASURE_DIR/notice.fifo" --out "$MEASURE_DIR/receiver.jsonl" --seconds 390
```

collectorがfile/FIFOを作った後、正しい受信者名の測定用tmux session内でsinkを起動します。
sessionとconsumerの設定は正規の配送先に合わせます。新しいwatcherを起動する手順ではありません。

```sh
python3 scripts/measure_mail_notice.py sink \
  --run-id "$MEASURE_RUN" --clock-id "$MEASURE_CLOCK" \
  --sender "$MEASURE_SENDER" --recipient "$MEASURE_RECIPIENT" \
  --event-fifo "$MEASURE_DIR/notice.fifo"
```

画面に `measurement-ready` と空の入力欄を表示します。raw/no-echoとbracketed pasteを有効にし、
貼り付けが完了したら本文の代わりに `[Pasted text #1]` を表示します。watcher はこの表示を
確認して Enter を送り、計測器は閉じた paste frame の後の CR で到達を記録して入力欄を空にします。
通知本文は画面に出さず、画面stdoutとevent FDを分離しています。
`--event-fd` は既に継承できている専用pipe用です。tmux clientのFDがpaneへ自動継承されるとは
仮定しないでください。collectorのready eventを確認してから送信します。

```sh
python3 scripts/measure_mail_notice.py send \
  --run-id "$MEASURE_RUN" --clock-id "$MEASURE_CLOCK" \
  --sender "$MEASURE_SENDER" --recipient "$MEASURE_RECIPIENT" \
  --receiver-events "$MEASURE_DIR/receiver.jsonl" --out "$MEASURE_DIR/sender.jsonl" \
  --phase normal --count 100 --interval 3 --jitter 0.5 --seed 0
```

sendは対応するsink_readyを要求します。送信が未確認なら自動再送せず停止します。
warmupは別の出力fileで `--phase warmup --count 5`、burstは `--phase burst --count 30
--interval 0.25 --jitter 0` として通常分布から分離します。phaseを変えても登録をやり直しません。
receiverは通知前にfetchせず、`agentstack-await-reply`も到達の観測には使いません。

collector終了後に集計します。全て新しいfileへ書き、既存のfileは上書きしません。

```sh
python3 scripts/measure_mail_notice.py analyze \
  "$MEASURE_DIR/sender.jsonl" "$MEASURE_DIR/receiver.jsonl"
```

同hostの単調時計によるcall→通知と、成功応答→通知のp50/p95/maxを別々に出します。
通知が応答より先ならack差は負値のまま残します。成功応答時刻はDB commit時刻ではありません。
attempted/accepted/not_attempted/unconfirmed、missing-at-deadline、late、duplicateも残します。
unconfirmedは明示の未確認markerに加え、callだけが残り成功応答の無い送信も1件として数えます。
送信途中の中断とmarkerの両方があっても重複して数えず、再送はしません。
collectorの終了証拠がなければ観測未完了で、到達なしを0秒にしません。非0は遅延の退行だけでなく
証拠不足も表すため、内訳を読んでください。raw MCP応答・本文・token・pane全文は保存しません。

### 合成seedとJSON処理量

`seed --root NEW_ROOT --epoch T` は新規directoryだけに、4宛先61signalと状態を生成します。
retry期限後のsession_not_found 20件、cooldown内15件、success15件、未判定11件です。
追加の合成success履歴で状態を4,900,000 UTF-8 byte以上にし、正確な件数・byte数と正規化digestを
seed.jsonへ記録します。`--empty` は空の対照、`verify-seed --root ROOT` は開始状態の照合です。
内容に加えて開始時の保存byteも照合するため、片側だけJSONをcompact化したseedは拒否します。
旧観測を模すfixtureであり、現在のliveの件数ではありません。実runtimeをコピーしません。

対になる前後armは別の新規rootから作り、epochを相対ageへ正規化したdigestを揃えます。
warmupは別の空rootで行い、初回scanと次scanを別phaseにします。cooldownの境界を跨いだrunは
同条件と呼びません。連続する2identityの運用採取とseed復元する隔離比較は別runです。

`io-wrappers --root ROOT --phase first --python PYTHON` は隔離fixture用のPython wrapperを作ります。
指定rootのinline state helperだけを観測し、他のPython呼出しは同じinterpreterへexecします。
返却したpath_prefixをfixtureのPATH先頭へ、persistent_deliverをfixtureの
AGENTSTACK_PERSISTENT_DELIVERへ設定します。wrapperは既存の製品helperを実行し、配送を代替しません。
`io-mark --root ROOT --phase first --edge begin/end` で、全workerの完了を挟んでphaseを区切り、
`io-summary --root ROOT --phase first` で候補・除外・worker・JSON read/write回数と論理byteを集計します。
begin/endが揃わない場合や、記録済みhelperの終了がendを超える場合はcompleteになりません。
inline観測は開始を実行前に残し、終了と同じIDで対応付けます。開始後の中断や終了の未記録は
`observations_unfinished`、不整合な対応は `observation_pair_invalid` に残してincompleteとします。
初回はseedの候補件数を観測したことも要求し、wrapperの設定漏れによる0件を完了としません。
次scanは同じrootでphaseをnextにして作成・記録し、初回の結果と分離します。

`io-worker` の口で分かるのはpersistent helperへ移る前の開始だけです。そのhelperの終了や
後続のstate書込は、lease解放等を含む配送worker全体の終了証拠には読み替えません。
現在はworker開始を観測したrunを `worker_unconfirmed` に数えてincompleteのまま残します。
eligible判定後でworkerの入口をまだ観測していない場合も、
`worker_dispatch_unconfirmed` に宛先/messageの組数を残してincompleteとします。
operatorがendを記録しても解除されず、このrunのI/Oを完全な前後比較や削減の証拠に使えません。
全inline観測が終了しworkerの未確認が無いrunだけがcompleteの候補です。
latencyの採取・集計は別の観測なので、この制約から成功や失敗を推測しないでください。

このI/O probeは固定baselineのinline helper用です。watcherのsource hashが変わった場合は
`io_coverage_requires_new_helper_probe` で止め、新しい候補helperの観測範囲を整えてから比較します。
ゼロ件の未観測を削減と報告しません。対象stateの反復readとatomic保存前のtemp writeを数え、
rename・lock・signal/log/sourceのbyteは混ぜません。これは物理ディスクI/Oではありません。
latencyしか採れなかったrunでJSON処理量の削減や支配要因を確定しないでください。

前後はmode、source、Python/OS、signal の監視方式、consumer、端末、通知設定、本文長、seedを固定し、
同時にtimerやlog/state/guardのcleanupを変えません。最後にoperatorが正規のcleanup/retireを確認します。
この計測器自身は実identityや実サービスを作成・撤去しません。
