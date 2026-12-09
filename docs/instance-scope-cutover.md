# project scope から instance scope へ切り替える（`agentstack-cutover`）

> English version: [instance-scope-cutover.en.md](instance-scope-cutover.en.md)

この文書では、これまでの方式を **project scope**（古い方式）、切り替え先を **instance scope**（新しい方式）と呼びます。

## 対象

すでに **project scope**（古い方式）で ORRERY Mail を使っている install だけが対象です。新しく install した場合は、installer が空の Mail DB を最初から **instance scope**（新しい方式）で初期化するため、切り替えは不要です（`agentstack-cutover preflight` / `run` は `not-needed`（`FRESH_INSTALL`）を返して終わります）。すでに **instance scope** の環境でも `not-needed`（`ALREADY_INSTANCE`）で何も変更せず終了します。

## 切り替えの基本手順

1. **普段どおり更新する**（`install.sh` または `update.sh`）。通常の更新は既存の DB と scope を維持し、`agentstack-cutover` と apply / rollback モジュールを `~/.agentstack/` へ配置します。
   - Mail や Dashboard が instance scope 対応版でない場合は、`./scripts/install.sh --mail auto`（または `--update-mail`）で Mail build を更新し、Dashboard を再起動します。
2. **事前検査とコピーでの予行演習を行う**（サービスは止めず、live ファイルも書き換えません）。
   ```sh
   HOME_DIR="${AGENTSTACK_HOME:-$HOME/.agentstack}"
   "$HOME_DIR/bin/agentstack-cutover" preflight --home "$HOME_DIR" --json
   "$HOME_DIR/bin/agentstack-cutover" run --home "$HOME_DIR" --dry-run --json
   ```
   - `database.projects` に project が複数ある場合は、残す未アーカイブ project の数値 ID を `database.canonical_project_ids` から選び、`--canonical-project-id <ID>` を付けます。
   - 稼働中の pane にしか出てこない作業フォルダや旧 Git project フォルダを切り替え後も保護したい場合は、session を止める前に `"$HOME_DIR/bin/agentstack-protected-roots" add "<絶対パス>"` で登録します。
3. **未管理の writer を止め、有効なファイル予約を解放する**。
   - `agentstack-cutover run` は管理下のサービス（`mail-autostart` / `.timer`、`dashboard`、`mail-watcher`、`codex-app-bridge`、`mail-server`）を自動で停止・再起動しますが、**常駐 bot（`*-persistent`）、agent session、tmux、外部 writer、リモート peer は止めません**。これらが動いていると `CUTOVER_ACTIVE_WRITER` で停止前に止まります。
   - 有効なファイル予約を解放し、未処理の通知シグナルを消化します。
4. **tmux 外の通常の端末から実行する**。
   ```sh
   "$HOME_DIR/bin/agentstack-cutover" run --home "$HOME_DIR" --json
   # 複数 project の場合は --canonical-project-id <ID> を追加
   ```
   管理下のサービスを止め、`"$HOME_DIR/runtime/cutover-maintenance.json"` にメンテナンス印を書き、バックアップを作成して切り替え、**Mail を最初、他サービス、autostart/timer を最後** の順で再起動して印を消します。

## 成功したとき

`status: "CUTOVER_COMPLETE"`、`backup: "<パス>"`、`restarted: [...]` が返ります。rollback コマンドは表示されず、**Mail が再び動き出した後は、このツールでは元に戻せません**（`Once Mail is running again, this tool cannot roll the cutover back.`）。

1. 切り替え前の agent session や常駐 bot は新しく起動し直します。
2. `"$HOME_DIR/bin/agentstack-cutover" preflight --home "$HOME_DIR" --json` を実行し、**`cutover.result == "not-needed"`** と **`cutover.reason == "ALREADY_INSTANCE"`**（および `database.scope_mode == "instance"`）を確認します（**注意**: 切り替え後も JSON 最上位の `result` は `"ready"` のままです。必ず `cutover.result` と `cutover.reason` を見てください）。続けて `agentstack-mailctl status`・`agentstack-doctor`・`agentstack-selftest` で疎通を確かめます。
3. 切り替え後も、切り替え前の `project_key` は元の project に属していた agent の宛先として引き続き使えます（Mail が旧キーの由来表を保持します）。
4. 切り替え後の agent は次のように動きます。
   - 終了した agent を Dashboard から再開（resume）できます。
   - 切り替え後に起動した子は、旧 `project_key` を付けて呼んでも Mail を使えます。task を受け取り、報告を送れます。
   - 切り替え時の名簿にある名前は、新しい agent に使えません。記号だけが違う綴り（`Green-Pond` と `GreenPond`）も同じ名前です。

   resume が `Claude Mail could not be unretired; refusing resume` で止まる、または子が `The agent does not match the original Mail project.` で断られるときは、Mail と Dashboard が古い版かもしれません。その場合は `./scripts/install.sh --update-mail` で Mail を更新し、Dashboard を再起動します。今の版でも、unretire に失敗したときや、旧 project の由来が合わないときは同じ文を返します。
5. `$HOME_DIR/scope-migration-backups/run-*` は非公開（`0700` / `0600`）のまま保管します。

## 失敗したとき

- **バックアップがあり、ロールバックできる失敗**（公開途中で止まった `CUTOVER_RECOVERY_REQUIRED` など）では、次の 1 行が表示されます:
  ```text
  rollback: bin/agentstack-cutover rollback --home <home> --backup <backup>
  ```
  `bin/agentstack-cutover` はインストール先（既定 `$HOME/.agentstack`）からの相対パスです。`$HOME/.agentstack` へ移動して実行するか、`"$HOME_DIR/bin/agentstack-cutover" rollback --home "$HOME_DIR" --backup "<backup>" --json` として実行します。
- **バックアップが無い失敗、または切り替え・ロールバック完了後の再起動失敗**では、rollback 行は出ず `recovery_steps` が表示されます。上から順にそのまま実行します。
- **`CUTOVER_ROLLED_BACK`** は、すでに元へ戻してサービスも再起動済みです。出力に rollback 行が付いていても **再実行しません**。

---

## 切り替えが途中で止まったとき・agent がこの文書だけで完了する手順

この節は、**途中で中断・失敗しても、別の agent がこの文書だけを読んで状態を判別し、安全に切り替え（または復旧）を終えられる**ように書いています。

### 守ること（agent の権限境界）

- **常に `--json` と `--home "$HOME_DIR"` を付ける。**
- **Mail に頼らない。** 切り替えの最中は Mail が止まるため、普通の shell で進め、Mail での報告は Mail が戻ってから行う。
- **agent が自分で実行してよい操作は次の 4 つだけ**:
  1. 読み取り専用の確認（`cutover-maintenance.json`、`run-*/manifest.json` の `phase`、`preflight --json`、`run --dry-run --json`、`mailctl status`、`doctor`、`selftest`）
  2. `run --json` の実行・再実行（利用者の承認と writer 停止後）
  3. ツールが表示した `rollback_command`（または `manifest.json` が `phase=publishing` の場合の `rollback --json`）の実行
  4. ツールが表示した `recovery_steps`（または下の「サービス復旧手順」）の順次実行
- **次の操作は自分でやらず、必ず人へ渡す（確認・操作を依頼する）**:
  - **利用者の常駐 bot・agent session・tmux・外部 writer を止めること**（`CUTOVER_ACTIVE_WRITER` が出たら、停止対象の一覧とコマンドを示して人へ止めてもらう。自分自身が停止対象 tmux 内にいる場合も同様）
  - 現役 agent の名前衝突（`AGENT_NAME_COLLISION`）での改名・retire、複数 project の `--canonical-project-id` の決定
  - バックアップの削除・改変、`storage.sqlite3` や token ファイルの直接読み書き、`-wal` / `-shm` / `-journal` の手動削除
  - `tmux kill-server`（`-L` / `-S` なし）や `pkill tmux`
  - 本番 `run` の初回実行前の停止時間帯・戻せない制約の承認

### 最初に必ず行う状態判別（中断・session 切断後の再開入口）

作業を始める前、または前の実行が途中で落ちた・出力を失った場合は、**`preflight` やサービス起動の前に** 次の 2 箇所だけを読み取り専用で調べます。

```sh
HOME_DIR="${AGENTSTACK_HOME:-$HOME/.agentstack}"
if [ -f "$HOME_DIR/runtime/cutover-maintenance.json" ]; then
  cat "$HOME_DIR/runtime/cutover-maintenance.json"
else
  echo "sentinel: absent"
fi
for m in "$HOME_DIR"/scope-migration-backups/run-*/manifest.json; do
  [ -f "$m" ] || continue
  printf '%s: ' "$m"
  python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print("phase=", d.get("phase"), "home=", d.get("home"))' "$m"
done
```

観測結果に応じて、下の表どおりに分岐します（**`cutover-maintenance.json` に `backup` が書かれていても、必ずその `<backup>/manifest.json` の `phase` を確認する**ことが重要です。`committed` 後の再起動失敗でも sentinel に `phase: "recovery_required"` と `backup` が残ります）。

| 観測された状態 | 起きていたこと | 次の 1 手 |
| --- | --- | --- |
| sentinel があり、記録された `pid` が生存中で `agentstack-cutover` / `cutover_wrapper.py` である（`ps -p <pid>` で確認） | 別の切り替え／ロールバックが実行中 | **二重実行しない。** 終了を待ってからもう一度状態判別を行う。 |
| いずれかの `run-*/manifest.json` が `phase=publishing` | 公開の途中で中断され、ファイルが途中状態の可能性がある | **サービスを起動しない。** そのまま次を実行してロールバックする:<br>`"$HOME_DIR/bin/agentstack-cutover" rollback --home "$HOME_DIR" --backup "<その run-* の絶対パス>" --json`<br>成功後（`CUTOVER_ROLLED_BACK` / `ALREADY_ROLLED_BACK`）に `preflight --json` で確認し、原因を直して `run --dry-run --json` からやり直す。 |
| sentinel があり、対象（または最新）の `manifest.json` が `phase=committed` で、サービスが停止中または一部未起動 | **切り替え自体はディスク上で完了**したが、サービス再起動中（`RESTART_FAILED` 等）に止まった | **ロールバックしない。** 下の「サービス復旧手順」で **Mail を最初に** 起動し、残りのサービスを起動して sentinel を消す。続けて `preflight --json` で `ALREADY_INSTANCE` を確認して完了とする。 |
| sentinel があり、`run-*/manifest.json` が 1 件も無い（バックアップ空または未作成） | `apply` が live ファイルを書き換える前に止まった（`STOP_RESTORE_FAILED`、停止中の中断、`APPLY_BLOCKED` 後の再起動失敗など） | **ディスク上の DB・設定は無傷。** 下の「サービス復旧手順」で Mail から順にサービスを起動し、sentinel を消してから `preflight --json` → `run --dry-run --json` へ進む。 |
| sentinel があり、対象の `manifest.json` が `phase=rolled-back` | ロールバック自体は完了したが、再起動中（`ROLLBACK_RESTART_FAILED`）に止まった | **再ロールバックしない。** 下の「サービス復旧手順」で Mail から順にサービスを起動し、sentinel を消してから `preflight --json` へ進む。 |
| sentinel があるが `scope-migration-backups` が読めない、または新旧 manifest の判別がつかない | 状態が曖昧 | **その場で止まり、人へ報告する。** `cutover-maintenance.json` の内容と `run-*/manifest.json` の `phase` 一覧をそのまま渡す。 |
| sentinel が無い | 中断中の切り替えは無い | `"$HOME_DIR/bin/agentstack-cutover" preflight --home "$HOME_DIR" --json` を実行し、**最上位の `result` ではなく `cutover.result` と `cutover.reason` を見る**:<br>- `cutover.result == "not-needed"`（`cutover.reason` が `"ALREADY_INSTANCE"` または `"FRESH_INSTALL"`。最上位の `result` は `"ready"` のまま）→ すでに完了（または不要）。稼働確認をして終了。<br>- `cutover.result == "ready"` → `run --dry-run --json` へ進む。<br>- `cutover.result` が `"blocked"` / `"unknown"` → `reasons[]` の `fix` を見て対処（人の判断が要るものは人へ）。 |

### サービス復旧手順（sentinel が残っており、ロールバック不要な場合）

前のエラー出力に `recovery_steps` が残っていれば、その番号どおりに実行します。出力を失っている場合は、`install-state.json`（および導入済みなら `integrations/codex_app/install-state.json`）に記録されたサービスを **Mail 最初・autostart/timer 最後** の順で起動します。

1. **Mail を最初に起動し、応答を待つ**（stop marker の解除も兼ねる）:
   ```sh
   AGENTSTACK_HOME="$HOME_DIR" "$HOME_DIR/bin/agentstack-mailctl" start
   AGENTSTACK_HOME="$HOME_DIR" "$HOME_DIR/bin/agentstack-mailctl" status
   ```
2. **残りの管理サービスを起動する**（該当するもののみ）:
   - supervised-background の Dashboard: `AGENTSTACK_HOME="$HOME_DIR" "$HOME_DIR/dashboard/agentctl.sh" start`
   - macOS launchd（記録された plist）: `launchctl bootstrap "gui/$(id -u)" "<plistパス>"`（`*.mail` 等の autostart は最後）
   - Linux / WSL2 systemd-user（記録された unit）: `systemctl --user start -- "<unit名>"`（`.timer` は最後）
3. **メンテナンス sentinel を削除する**:
   ```sh
   rm -f "$HOME_DIR/runtime/cutover-maintenance.json"
   ```

### 停止後の `status` 9 種類と次の 1 手

切り替えまたはロールバックを開始した後に止まったときの JSON `status` は次の 9 種類です。

| `status` | いまの状態 | 次の 1 手 | 戻せるか |
| --- | --- | --- | --- |
| `STOP_FAILED` | 何も公開していない。止めたサービスは再起動済み・sentinel 削除済み | `error` を直して `run --json` をやり直す | 不要（backup なし） |
| `STOP_RESTORE_FAILED` | 停止に失敗し、復旧起動にも失敗。サービス停止中・sentinel 残存・backup なし | `recovery_steps`（または上の「サービス復旧手順」）を順に実行する | 不可（backup なし） |
| `CUTOVER_ROLLED_BACK` | 公開・検証に失敗し、自動で元に戻してサービス再起動済み・sentinel 削除済み | 原因を直して人へ確認後に `run --json` をやり直す。**表示される rollback 行は再実行しない** | 既に戻っている |
| `CUTOVER_RECOVERY_REQUIRED` | 公開の途中で止まった。サービス停止中・sentinel は `recovery_required` | `rollback_command` があれば `rollback --json`（checkout 外なら `"$HOME_DIR/bin/agentstack-cutover" rollback ...`）、無ければ `recovery_steps` を順に実行する。どちらも無ければ上の「状態判別」へ | backup（`phase=publishing`）があれば可 |
| `RESTART_FAILED` | 切り替え（または `APPLY_BLOCKED` 等）後のサービス再起動に失敗。一部サービス停止中・sentinel 残存 | **ロールバックしない。** `recovery_steps`（または上の「サービス復旧手順」）を順に実行し、最後に `preflight --json` で状態確認。手順が出ていなければ人へ相談 | 不可（rollback は勧めない） |
| `ROLLBACK_STOP_FAILED` | rollback がサービスを止められなかった。sentinel 残存 | 原因を確認（writer 停止が要れば人へ）し、同じ `rollback` をやり直す | 可（rollback 行） |
| `ROLLBACK_STOP_RESTART_FAILED` | rollback が書き込み前に拒否され、その後の再起動にも失敗。切り替えは残っている | `recovery_steps` を順に実行してサービスを戻し、人へ相談する | 不可（rollback は勧めない） |
| `ROLLBACK_FAILED` | rollback に失敗。サービス停止中・sentinel 残存 | `error` を確認。writer 停止が要る・manifest 不一致なら人へ渡す。解消できれば同じ `rollback` を再実行 | 可（rollback 行） |
| `ROLLBACK_RESTART_FAILED` | rollback は終わったが再起動に失敗。サービス停止中・sentinel 残存 | **再ロールバックしない。** `recovery_steps`（または上の「サービス復旧手順」）を順に実行する | 不可（既に戻っている） |

### `BLOCKED` の `reason` 6 種類（事前検査以外の停止）

`status` が `"BLOCKED"` のときは `reason` を見ます。

| `reason` | 何が起きたか | 次の 1 手 |
| --- | --- | --- |
| `CUTOVER_ACTIVE_WRITER` | 常駐 bot・agent session・tmux など、コマンドが止めない writer が動いている | `dry-run` の `stage` も確認する（`"ok"` なら変換予行は通過済み）。**`active_writers` 一覧を示して人に止めてもらい**、停止確認後に `run --dry-run --json` → `run --json` を進める。 |
| `CUTOVER_STAGE_FAILED` | コピーでの変換予行（`rehearse`）が失敗した（サービス未停止） | `detail`（例: `CANONICAL_PROJECT_REQUIRED`、`PLAN_BLOCKED (ACTIVE_RESERVATIONS)`、`CUTOVER_SIGNALS_PENDING`）を直してやり直す。 |
| `CUTOVER_SOURCE_REQUIRED` | `~/.agentstack/` の切り替え用ファイルまたは記録済み Mail 仮想環境が不完全 | 対応版の `./scripts/install.sh`（または `update.sh`）をやり直す。 |
| `CUTOVER_SERVICE_UNSUPPORTED` | `agentstack-cutover` が制御できないサービス種別または設定欠落がある | `./scripts/install.sh` で直らなければ人へ相談する。 |
| `CUTOVER_APPLY_BLOCKED` | `apply` が書き込み前・backup 作成前に拒否し、サービス再起動・sentinel 削除済み | `detail` を直して `run --dry-run --json` からやり直す。 |
| `CUTOVER_ROLLBACK_BLOCKED` | 切り替え後の更新や新シグナルにより、rollback が書き込み前に拒否。サービス再起動・sentinel 削除済みで **instance scope への切り替えはそのまま有効** | 無理に戻さず、backup を保持したまま人へ相談する。 |

### 事前検査（`preflight`）が `blocked` / `unknown` のとき

`preflight --json` の `reasons[]` にある `code`・`message`・`fix` を確認します。よく出る理由と対処:

- **`CAPABILITY_MISSING_INSTANCE_ORIGIN_KEY_V1` / `CAPABILITY_MISSING_DASHBOARD_INSTANCE_RESUME_V1`**: 対応版チェックアウトから `./scripts/install.sh --mail auto`（または `--update-mail`）で Mail と Dashboard を更新・再起動する。
- **`CAPABILITY_MISSING_COCKPIT_CLEAN_ENV_V1`**: 稼働中または登録済みの Cockpit を対応版へ更新・再起動するか、未更新の Cockpit を停止してから再検査する（Cockpit 未導入・停止中なら不要）。
- **`MAIL_EXTERNAL` / `MAIL_DB_MISMATCH`**: 稼働中の Mail が管理外または別 DB。推測せず人へ確認する。
- **`AGENT_NAME_COLLISION` / `AGENT_NAME_COLLISION_UNRESOLVED` / `WINDOW_MAPPING_REQUIRED`**: 衝突メンバーを人へ提示し、改名または承認付き retire 後に再検査する。
- **`ACTIVE_RESERVATIONS` / `ACTIVE_RESERVATION_PATTERN_UNSUPPORTED` / `CUTOVER_SIGNALS_PENDING`**: ファイル予約の解放・期限切れ、または通知シグナルの消化を待つ。
- **`PREFLIGHT_SIGNALS_DIRECTORY`**: signals ディレクトリが group/other 書き込み可能（例: `0775`）。本人所有を確認して `chmod 700` する。
- **`PREFLIGHT_TOOL` / `PREFLIGHT_PYTHON` / `BOOTSTRAP_PATH_NOT_SHEBANG_SAFE`**: 安全なツール／Python パスで `./scripts/install.sh` を再実行する。
- **`CUTOVER_SQLITE_JOURNAL_PRESENT`**: 書き込み元を正常終了して SQLite に `-journal` を解消させる（手動削除しない）。

低レベルの `agentstack-scope-migrate plan` / 手動 `apply` の詳細仕様は [project scope → instance scope の事前検査と低レベル仕様](scope-migration-preflight.md) を参照してください。
