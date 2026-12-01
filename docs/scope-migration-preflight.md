# project → instance の移行を先に調べる（PR5a）

Telemetry の Mail は、いまは `scope_mode="project"`（project ごとの宛先）で動いて
います。#213 の最終段階では、`update` の一度だけで `scope_mode="instance"`（機械
全体で 1 つの宛先）へ切り替えます。この頁の事前検査は、その切り替えが可能かを
**読むだけ**で調べ、人が読む要約と JSON を出します。切り替え、停止、バックアップ、
DB の書換えは行いません。

PR5a の範囲は計画までです。実際の停止・DB 統合は PR5b、`update` への接続と復旧は
PR5c で入ります。この事前検査を merge しても、普段の `update` の動きは変わりません。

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
なら `~/.agentstack/bin/agentstack-scope-migrate` です。`install.sh --dry-run` と
Cockpit の `scripts/update.sh --dry-run` も、この計画をそのまま表示します。
新規導入の場合だけ installer の解決済み Mail 接続先を参照します。既存導入は
現在の保存済み接続先を確認し、別の接続先で既存 Mail の観測を隠しません。

## 終了コードと結果

| 終了コード | `result` | 意味 |
|---:|---|---|
| 0 | `ready` | 計画上は切り替え可能。止める writer と引き継ぐ保護の一覧が出る |
| 2 | `blocked` | 直せば進める停止条件がある。`reasons` の `fix` を見る |
| 3 | `unknown` | 読めない入力があり、安全と言えない。まずそれを直す |

`blocked` の主な理由:

| code | 何が起きているか | どうするか |
|---|---|---|
| `MAIL_KEEP_EXPLICIT` | その回だけ明示的に Mail を keep した | 停止を受け入れて `--mail auto` で再実行する |
| `MAIL_EXTERNAL` | 動いている Mail をこの install が管理していない | 外部の Mail を自分で止めるか、今の build のままにする |
| `MAIL_DB_MISMATCH` | 動いている Mail と設定の DB が違う | `AGENTSTACK_MAIL_DB` を実際の DB に合わせる |
| `AGENT_NAME_COLLISION` | 複数 project に同名の生存 agent がいる | 元の project で片方を retire か改名する |
| `AGENT_NAME_COLLISION_UNRESOLVED` | 退役済みの同名に付ける接尾辞も衝突する | 退役済みの片方を改名する |
| `WINDOW_MAPPING_REQUIRED` | 複数 project で同じ window が生きている | 片方の window を閉じるか agent を retire する |
| `PROTECTION_SETTINGS_INVALID` | 保護設定が literal な絶対 path ではない | `env.sh` の設定を直す。空として扱わない |
| `PROTECTION_SETTINGS_INCOMPLETE` / `CONFLICT` | 保護設定が `env.sh` と `install-state.json` で片方だけ／食い違う | 両方に同じ値を書く。片方だけなら黙って落とさず止める |
| `PROTECTION_PROJECT_KEY_MISSING` | project key が無い（`scope_mode=project` のとき） | 絶対 path の project folder を設定する |
| `PROTECTED_ROOTS_STATE_INVALID` | `protected-roots.json` が壊れている／途中状態 | 明示的に直すか消す。計画は上書きしない |
| `PROTECTION_SOURCE_MISSING` | 引き継ぐはずの folder が無い／未マウント | 接続し直すか、その項目を明示的に外す |

`unknown` の主な理由は `MAIL_DB_MISSING`、`MAIL_DB_UNREADABLE`、
`MAIL_UNREACHABLE`、`MAIL_STATE_UNVERIFIED`、`MAIL_BUILD_UNKNOWN`、
`INSTALL_STATE_INVALID`、`NAMESPACE_PLAN_UNAVAILABLE`、`WRITER_STATE_UNVERIFIED`、
`PROTECTION_SOURCE_MISSING`（常駐 agent の作業 folder）です。
読めないものを「空」や「問題なし」と解釈しないための区別です。tmux が無い、
service の一覧が取れない、bridge/persistent の記録が壊れている場合も `unknown` に
なります。

## 何を見ているか

- **Mail の管理形態**: `install-state.json`、Mail の pidfile、render の
  `deployment.json`、MCP URL への到達。管理下か管理外か、動いている build の
  `source_id`、既定の keep と明示の keep を分けて出します。
- **project と衝突**: Mail DB の本体と `-wal` を一時ディレクトリへ写してから、
  `projects`・`agents`・`window_identities` を `namespace_plan.py` の
  `plan_agent_names()` / `plan_windows()` に通します。退役済みだけの同名は `<name>__retired_p<id>` の
  案を作り、もう一度 plan に通して二次衝突が無いことを確かめます。
- **保護の引き継ぎ**: 明示の `AGENTSTACK_EXTRA_PROTECTED_ROOTS`（空も区別）、
  保存された旧 `AGENTSTACK_PROTECTED_ROOTS`、`protected-roots.json`、旧 project
  key、いま動いている tmux pane の cwd（harness は pane の command と session 名から
  推定し、cwd は harness が分からなくても候補にします）、常駐 agent の作業 folder。
  Git か非 Git かも出します。既定では
  EXTRA・旧保護・非 Git の cwd を残し、Git 側は
  `--keep-legacy-project-protected` を付けたときだけ残します。消える項目は `drop`
  に並びます。`protected.extra_state` / `legacy_state` で「未設定」と「空」を
  区別します。project key が無い、実体が無い、ディレクトリでない場合は `blocked`
  （常駐 agent の作業 folder は `unknown`）です。
- **止める writer**: `install-state.json` の service（launchd / systemd / nohup）、
  `~/Library/LaunchAgents` と `~/.config/systemd/user` の unit、Mail の pidfile、
  mail watcher（service・tmux・`runtime/mail-watcher.lock/watcher.pid`）、
  `launchctl list` / `systemctl --user` の一覧、Codex App bridge、
  `runtime/persistent/*.json` の常駐 agent、tmux の harness session。
  **止めはしません**。一覧に出すだけです。

## 読むだけであること

計画は次のものを書き換えません。

- Mail DB（本体と `-wal` を一時ディレクトリへ byte コピーし、`quick_check` と `query_only` で読む。元の `-wal` はコピーのため読み、`-shm` は開かず、SQLite は元 DB を開かない）
- `env.sh`、`install-state.json`、`protected-roots.json`、`connections/local.json`
- launchd / systemd の unit、pidfile、tmux の状態

試験では、計画の前後で `AGENTSTACK_HOME` と `HOME` の全ファイルの SHA-256 が同じ
ことを固定しています。DB の byte 列も同じです。一時的な `AGENTSTACK_HOME` と合成の
Mail DB だけを使い、実の `~/.agentstack` や実の port には触れません。

## いまの限界

- 5 harness の起動記録は tmux の pane から読みます。tmux が無い／server が無い
  場合は `WRITER_STATE_UNVERIFIED` の `unknown` にします。custom socket の tmux は
  拾えないため、既定 socket の範囲です。
- Mail の到達確認は loopback の MCP URL だけです。remote の Mail は対象外です。
- 停止時間の見積り、DB の統合、window の再採番、thread の分離、予約の絶対 path 化は
  PR5b で行います。この計画はそれらの対象を数えるだけで、変換はしません。
- WAL 以外の rollback journal（`-journal`）はコピーしません。実 Mail は WAL なので
  通常は問題ありませんが、`--mail-db` に非 WAL の DB を渡す場合は対象外です。
- dry-run は `blocked` でも終了コード 0 のままです。止めるのは PR5c で入ります。
