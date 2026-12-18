### Dot の binding 使用時に稼働中のエージェントとリレーを分けて確認できます

`orrery_list_agents` は既定で稼働中だけを表示し、本人のリレーを識別してエージェントと別に集計します。再開候補を探すときは `running_only: false` と `query` で停止済みも検索できます。`total` は絞り込み後、`limit` 適用前の件数です。
