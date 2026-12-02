# project → instance のスコープ移行を調べる

事前検査は既存の Mail を読み、複数の project 名前空間を一つの instance に
統合できるかを調べます。人向けの要約または JSON を出します。通常の updater は
導入済みのスコープを維持します。バックアップ、変換、候補の起動、中断復旧は
専用の writer を持つ隔離 runner で検証します。

install 済みの `~/.agentstack/bin/agentstack-scope-migrate` は `env.sh` を
source しません。`AGENTSTACK_PYTHON` は literal に読み、無ければ `python3` を
使います。複数 project の plan に必要な `namespace_plan.py` と `utils.py` も
install に含まれるため、checkout を消しても動きます。

## 使い方

```sh
# 人が読む形
~/.agentstack/bin/agentstack-scope-migrate plan

# 機械が読む形
~/.agentstack/bin/agentstack-scope-migrate plan --json

# 検査対象を明示する（ふだんは不要）
~/.agentstack/bin/agentstack-scope-migrate plan \
  --home ~/.agentstack --mail-db ~/.agentstack/mail/storage.sqlite3
```

checkout からは `bin/agentstack-scope-migrate` をそのまま実行できます。install 済み
なら `~/.agentstack/bin/agentstack-scope-migrate` です。通常の installer と updater の
dry-run にも、この計画が表示されます。
新規導入の場合だけ installer の解決済み Mail 接続先を参照します。既存導入は
現在の保存済み接続先を確認し、別の接続先で既存 Mail の観測を隠しません。

## 終了コードと結果

| 終了コード | `result` | 意味 |
|---:|---|---|
| 0 | `ready` | 停止条件がない。切り替えが必要な場合は止める writer と引き継ぐ保護の一覧が出る |
| 2 | `blocked` | 直せば進める停止条件がある。`reasons` の `fix` を見る |
| 3 | `unknown` | 読めない入力があり、安全と言えない。まずそれを直す |

`blocked` の主な理由:

| code | 何が起きているか | どうするか |
|---|---|---|
| `MAIL_KEEP_EXPLICIT` | その回だけ明示的に Mail を keep した | 停止を受け入れて `--mail auto` で再実行する |
| `MAIL_EXTERNAL` | 動いている Mail をこの install が管理していない | 外部の Mail を自分で止めるか、今の build のままにする |
| `MAIL_DB_MISMATCH` | 動いている Mail と設定の DB が違う | `AGENTSTACK_MAIL_DB` を実際の DB に合わせる |
| `SCOPE_STATE_INVALID` | scope marker、project 構成、または旧キーの対応情報が無効 | 妥当な scope 情報を持つ検証済み DB を復元する |
| `AGENT_NAME_COLLISION` | 名前が衝突したグループに現役 agent がいる | 元の project で全メンバーを確認し、名前を一意にするか所有者の承認を得て現役メンバー全員を退役させ、再計画する |
| `AGENT_NAME_COLLISION_UNRESOLVED` | 退役済みの同名に付ける接尾辞も衝突する | 退役済みの片方を改名する |
| `WINDOW_MAPPING_REQUIRED` | 複数 project で同じ window が生きている | 片方の window を閉じるか agent を retire する |
| `PROTECTION_SETTINGS_INVALID` | 保護設定が literal な絶対 path ではない | 該当する設定ファイルを直す |
| `PROTECTION_SETTINGS_INCOMPLETE` / `CONFLICT` | 保護設定が `install-state.json` にしかない、または `env.sh` と食い違う | 移行前に両方に同じ値を書く |
| `PROTECTION_PROJECT_KEY_MISSING` | project key が無い（`scope_mode=project` のとき） | 絶対 path の project folder を設定する |
| `PROTECTED_ROOTS_STATE_INVALID` | `protected-roots.json` が壊れている／途中状態 | 明示的に直すか消す。計画は上書きしない |
| `PROTECTION_SOURCE_MISSING` | 引き継ぐはずの folder が無い／未マウント | 接続し直すか、その項目を明示的に外す |

`unknown` の主な理由は `MAIL_DB_MISSING`、`MAIL_DB_UNREADABLE`、
`MAIL_UNREACHABLE`、`MAIL_STATE_UNVERIFIED`、`MAIL_BUILD_UNKNOWN`、
`INSTALL_STATE_INVALID`、`NAMESPACE_PLAN_UNAVAILABLE`、`WRITER_STATE_UNVERIFIED`、
`PROTECTION_SOURCE_MISSING`（常駐 agent の作業 folder）です。
project scope の移行時は、writer の一覧を確認できない場合も `unknown` になります。

## 何を見ているか

- **Mail の管理形態**: `install-state.json`、Mail の pidfile、render の
  `deployment.json`、MCP URL への到達。管理下か管理外か、動いている build の
  `source_id`、既定の keep と明示の keep を分けて出します。
- **project と衝突**: Mail DB の本体と `-wal` を一時ディレクトリへ写してから、
  `projects`・`agents`・`window_identities` を `namespace_plan.py` の
  `plan_agent_names()` / `plan_windows()` に通します。退役済みだけの同名は `<name>__retired_p<id>` の
  案を作ります。全グループの案をまとめて検証し、接尾辞が衝突したグループを
  除いて再検証します。変換にも同じ規則を使います。現役と退役が混じった場合、
  現役のメンバーが残る間はブロックします。計画には各メンバーの元の project、
  数値 agent ID、退役状態を出します。計画が現役の勝者を選んだり退役を実行したりすることはありません。
  scope marker、単一の project 行、旧キーの対応情報は Mail と同じ規則で検証します。
  instance の構成が無効な場合、厳格な事前検査は `SCOPE_STATE_INVALID` を返します。
- **保護の引き継ぎ**: 明示の `AGENTSTACK_EXTRA_PROTECTED_ROOTS`（空も区別）、
  保存された旧 `AGENTSTACK_PROTECTED_ROOTS`、`protected-roots.json`、旧 project
  key、いま動いている tmux pane の cwd（harness は pane の command と session 名から
  推定し、cwd は harness が分からなくても候補にします）、常駐 agent の作業 folder。
  Git か非 Git かも出します。既定では
  EXTRA・旧保護・非 Git の cwd を残し、Git 側は
  `--keep-legacy-project-protected` を付けたときだけ残します。消える項目は `drop`
  に並びます。`protected.extra_state` / `legacy_state` で「未設定」と「空」を
  区別します。project scope で project key が無い場合と、パスの実体が無いか
  ディレクトリでない場合は `blocked`（常駐 agent の作業 folder は `unknown`）です。
  設定が食い違った場合は、両方に記録された候補を `protected.keep` に残します。
  `protected.current[].sources` に `extra:env.sh` や
  `project-key:install-state.json` のように出所を記録します。
  読み取れた DB がすでに `scope_mode=instance` なら、設定の欠落や食い違いは
  `notes` に記録します。無効なパスや壊れた台帳などは引き続き検査します。
- **止める writer**: `install-state.json` の service（launchd / systemd / nohup）、
  `~/Library/LaunchAgents` と `~/.config/systemd/user` の unit、Mail の pidfile、
  mail watcher（service・tmux・`runtime/mail-watcher.lock/watcher.pid`）、
  `launchctl list` / `systemctl --user` の一覧、Codex App bridge、
  `runtime/persistent/*.json` の常駐 agent、tmux の harness session。
  **止めはしません**。一覧に出すだけです。
  Mail と Codex App の対応する PID ファイルを読めた場合は
  `writers[].authority` に観測結果を添えます。隔離 runner はこの観測を
  自身が管理する supervisor と照合し、全対象の所有を確認してから停止します。
  DB が妥当な instance なら、この一覧は観測情報です。tmux や service の一覧を
  取得できない場合は `notes` に記録し、`ALREADY_INSTANCE` を返します。

## 読むだけであること

計画は次のものを書き換えません。

- Mail DB（本体と `-wal` を一時ディレクトリへ byte コピーし、`quick_check` と `query_only` で読む。元の `-wal` はコピーのため読み、`-shm` は開かず、SQLite は元 DB を開かない）
- `env.sh`、`install-state.json`、`protected-roots.json`、`connections/local.json`
- launchd / systemd の unit、pidfile、tmux の状態

試験では、計画の前後で `AGENTSTACK_HOME` と `HOME` の全ファイルの SHA-256 が同じ
ことを固定しています。DB の byte 列も同じです。一時的な `AGENTSTACK_HOME` と合成の
Mail DB だけを使い、実の `~/.agentstack` や実の port には触れません。

## 統合後の enrollment

移行済み DB でも、配布版の `agentstack-enroll` は既存の project key を使えます。
管理 socket は指定された agent ID を、その旧キーに保存された所属情報と照合します。
統合先 project の旧キーにも同じ照合を適用します。inspect と receipt には要求時の
キーを返すため、既存のローカル identity ファイルと処理待ちの要求は同じ組を使い
続けられます。claim と recover には引き続き Mail instance の pin と credential
世代の照合が必要です。

## 隔離 runner の中断復旧

停止を指示したプロセスが終了しても、別の fixture runner が同じ隔離ディレクトリの
記録を読み直せます。記録されたプロセスと起動ファイルを使い、両 supervisor を
再照合してから復旧します。停止要求を保存した後で、実プロセスの終了と PID 記録の
削除を確認できれば、停止完了を書き込む前の中断でも復旧できます。Bridge だけが
停止した場合、Mail は同じ PID で稼働を続けます。両方が停止した場合、旧 Mail、
旧 Bridge の順で起動します。

隔離 runner は `backup-N` の公開前に、バックアップのハッシュと元 DB の識別子を
ジャーナルの `stopped` 段階で保存します。公開直後に中断しても、保存済みの記録で
バックアップと元 DB を確認してから旧 writer を再開できます。

隔離 runner は候補を `migrated` へ rename する前に、ディレクトリの識別子、DB 2本の
SHA-256、参照される旧添付、移行済み通知のパスとハッシュを永続化します。
`candidate_status()` は、準備中または記録どおりに staged に残った候補を
`incomplete`、記録と一致して `migrated` にある候補を `verified`、
候補と記録の欠落・不一致や両方の場所に候補がある場合を `ambiguous` とします。

旧 DB と旧 supervisor の証明が揃えば、rename の直前・直後どちらでも旧 writer を
復旧できます。復旧中に再び中断した場合は、元の `publishing` 記録を残し、
起動元と現在のプロセスが照合できた writer を引き継ぎます。
結果が `ambiguous` のときは復旧を保留し、候補と journal を残します。

候補が検証できた場合、隔離 runner は別の書き込み用ディレクトリに候補をコピーし、
Mail を起動する前に書き込み先として記録します。各 writer の起動前に、起動元と
専用 PID 記録のディレクトリを永続化します。候補 writer は書き込みを受け付ける前に
自分の PID 記録を公開します。コーディネーターが PID を記録する前に終了しても、
後継 runner はこの証跡を検証し、同じ writer と受け付けた書き込みを引き継げます。
証跡を確認できない場合は、ジャーナルと候補を維持して復旧を保留します。

Bridge は配信 lease に記録した通知ディレクトリを完全に走査できた場合に、通知の
欠落を消費済みと判断します。ディレクトリが差し替わった場合や走査が不完全な場合は
lease を保持し、通知が戻ったときに再試行します。
既読で通知が消費済みの lease は、元の通知ディレクトリの世代が一致し、空の
ディレクトリも含めてコピーを検証できた場合に、切替先の世代へ引き継ぎます。

## updater からの接続

```sh
scripts/install.sh --scope-migration-preflight --mail auto
bin/agentstack-scope-migrate plan --json --for-cutover --mail-mode auto
```

どちらも installer のファイルコピー、設定の変更、writer の停止より前に終了
します。通常の dry-run は、スコープ計画が `blocked` でもプレビューとして成功します。
厳格な事前検査は JSON の `cutover.exit_code` を終了コードに使います。

| 終了コード | `cutover.result` | 意味 |
|---:|---|---|
| 0 | `ready` | 管理下の project scope が明示の `auto` で事前検査を通過 |
| 0 | `not-needed` | 新規導入、または既に instance scope |
| 2 | `blocked` | `reasons` を確認するか、明示的に `--mail auto` を選ぶ |
| 3 | `unknown` | 導入済み DB または writer の証明を確立してから再検査する |

`ready` は読み取り時点の結果です。隔離 runner は計画を読み直して DB 2 本と
supervisor の識別情報に結び付け、停止直前に再検証します。複数 project の
変換には、アーカイブされていない統合先 project を明示します。既存ファイルの予約は
元 project を基準に物理絶対 path へ引き継ぎます。glob・ディレクトリ・未作成パスや、
末尾空白など legacy の照合が別の名前として解釈する予約が有効な間は、
`ACTIVE_RESERVATION_PATTERN_UNSUPPORTED` で切替を保留します。対象の予約を解放するか
期限が切れてから再試行してください。
通常の updater は導入済みのスコープを維持します。

## いまの限界

- 5 harness の起動記録は既定の tmux socket から読みます。project scope の移行時は、
  tmux が無いか応答しない場合に `WRITER_STATE_UNVERIFIED` の `unknown` を返します。
- Mail の到達確認は loopback の MCP URL だけです。remote の Mail は対象外です。
- 隔離 runner は DB の統合、window の再採番、thread の分離、予約の絶対 path 化を
  検証します。本番サービスの切替と停止時間の確認には、担当者立ち会いの実装・検証が必要です。
- WAL 以外の rollback journal（`-journal`）はコピーしません。実 Mail は WAL なので
  通常は問題ありませんが、`--mail-db` に非 WAL の DB を渡す場合は対象外です。
