### 新規 install を最初から instance scope で開始

新規に ORRERY Mail を install すると、空のデータベースを初期化する時点で単一の canonical project と `namespace_metadata.scope_mode=instance`、`connections/local.json`、`protected-roots.json` を書き込み、最初から `instance` scope で起動します。切替は不要です。明示的な `scope_mode=project` や業務テーブルに 1 件でもデータがある DB は初期化しません。初期化が途中で止まった場合は、次回の実行が不足しているファイルだけを補完します。既存の `project` scope 環境、`--update-mail`、既存の `install-state.json` は変更しません。データのある `instance` DB と設定が食い違う場合は、`project` profile を書かずに停止します。

`instance` DB では、再 install の全経路で `scope_mode`、`expected_server_instance_id`、`canonical_project_key`、profile の alias を DB と照合します。`project` の `PROJECT_KEY` が symlink でも、`env.sh`・DB・`local.json`・Codex App Bridge は入力表記で一致し、`protected-roots.json` だけが解決済み物理パスを記録します。既存の有効な台帳は保持し、不正な台帳は上書きせず停止します。読み取り専用の検査は DB と WAL を複製してから開くため、`storage.sqlite3-shm` を変更しません。複製中に `wal_checkpoint(TRUNCATE)` が走った場合は stat の変化を検知して最大 3 回複製し直し、なお不整合なら読み取り専用 URI からの SQLite Backup API でスナップショットを取得します。

新規環境の `agentstack-scope-migrate plan` は `ready` / `not-needed` を返します。既に `instance` の DB では、Cockpit など移行前提の capability が未記録でも plan を止めず、その旨を `notes` に出します。一方、旧 Mail の再起動ループや危険なディレクトリなど稼働中の異常は `blocked` のままです。

`--dry-run` でも DB と `local.json` の不一致を検査して非 0 で停止し、停止中の空 DB では実際の初期化・再開メッセージを表示し、`plan --json` の入れ子 `preflight_checks.issues` もトップレベルの結果と一致します。

初期化と中断再開は DB commit → `protected-roots.json` のマージ → `connections/local.json` → 自己検証の順で書き、完了後の通常再 install は既存台帳を書き換えません。台帳の読取・検証・マージ・書込は DB commit の前から writer lock 内で行います。空判定は `enrollment_requests` / `enrollment_audits` を含む全業務・履歴テーブルを対象にし、`sqlite_*`・既知のメタデータ・FTS を除きます。`mail_message_id_floor` の正の値や `sqlite_sequence` の正の seq を持つ DB は既使用として初期化しません。symlink と実体パスを切り替えた再 install では、`local.json` がまだ無い未完了 DB も含めて保存済みの `human_key` 表記へ `PROJECT_KEY` を揃えます。
