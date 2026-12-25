### ORRERY Mail の使われていない内部コードを削除する

`packages/agentstack_mail/src/agentstack_mail/app.py` から、公開している tool や他の処理から呼ばれない兄弟プロジェクト候補の補助関数・未使用の登録 decorator・未使用の型定義を削除しました。公開する MCP tool の一覧・説明・schema とデータベースの表（`project_sibling_suggestions` を含む）は変えていません。
