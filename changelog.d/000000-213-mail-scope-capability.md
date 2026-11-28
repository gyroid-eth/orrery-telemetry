### Mail スコープの互換準備と保護フォルダ台帳

- Mail の `health_check` が単一スコープ対応と現在の稼働モードを返すようになりました。既存環境は従来の project モードで動き、project の指定がない要求には `MIGRATION_REQUIRED` を返します。
- `agentstack-protected-roots` で保護フォルダ台帳を確認・編集できます。台帳の設定が編集フックに反映されるのは、単一スコープを有効化する後続の更新からです。
