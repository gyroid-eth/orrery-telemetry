### CI やビルドを待っている事を、エージェントが登録できるように（既定は OFF）

待つ理由と期限を `POST /api/annotate` の `wait` で登録し、終わったら自分で閉じます。一覧は `GET /api/annotations` の `waits` です。`$AGENTSTACK_RUNTIME_DIR/declared-waits.json` を置いた時だけ動き、再開した後や同じ名前の別のセッションには引き継ぎません。[使い方](../docs/api.md#declared-waits)
