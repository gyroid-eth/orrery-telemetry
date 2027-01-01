### Demo 判定を共通部品へ集約し、Worktrees から自前判定を削除

`dashboard/worktrees.js` と `dashboard/spawn_worktrees.js` にあった自前の Demo 状態判定・伏せ処理を削除し、共通部品（`demo_mask.js`・`demo_mode.js`）に一本化しました。あわせて、`AGENTS.md` と `CONTRIBUTING.md` に方針を明記し、機能側へ新しい Demo 判定が追加されたり既存ファイルの件数が増えたりした場合に失敗するラチェット試験（`tests/test_no_feature_demo_checks.py`）を追加しました。`?demo=1` の見本データ表示は変更していません。
