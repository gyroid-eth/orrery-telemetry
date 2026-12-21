### 未完成の `global` クライアント / ランタイム / ダッシュボード UI プロトタイプを削除

- `AGENTSTACK_RUNTIME_MODE=global` 向けのクライアント・ランタイム・ダッシュボード UI/バックエンド（`bin/agentstack-runtime-client`、`bin/agentstack-ui-client`、`bin/lib/global-client-loader.sh`、`bin/lib/runtime_*.py`、`dashboard/global_*`、`integrations/codex_app/src/agentstack_codex_app/global_*.py` など）と関連テスト（`tests/r2_tb_v3/` を含む）を削除しました。
- `legacy` モードおよびダッシュボード API 世代 `85` はそのまま維持しています（`dashboard/http_operator.py` の `Admission` / `configure` / `read_capability`、`bin/agentstack-http-operator configure|show`、`bin/lib/runtime_tmux.py` の `legacy` 経路、`scripts/lib/fresh_instance_scope.py` は保持）。
- ランチャー、フック、インストーラー、Codex App 連携、DSH ツール、CI スコープ設定から `global-client-loader.sh` / `runtime_client.py` / `GLOBAL_MODE` 分岐を取り除きました。`packages/agentstack_mail/` およびドキュメントの整理は後続 PR で行います。
