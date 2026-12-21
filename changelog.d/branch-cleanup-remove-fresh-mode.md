### 未完成の `fresh` 試作モード（`AGENTSTACK_RUNTIME_MODE=fresh`）を削除

未使用のまま残っていた `fresh` 試作モードのモジュール・テンプレート・テストおよび各入口の分岐を削除しました。`legacy` モードの動作（`scripts/lib/fresh_instance_scope.py` を含む）と API 世代 85 は変わりません。
