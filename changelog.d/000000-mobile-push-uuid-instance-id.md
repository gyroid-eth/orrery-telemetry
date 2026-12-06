### ハイフン付き UUID の `mail_instance_id` と非 Mail 行を含む一覧でスマホ通知とスナップショットが失敗しないように

- `dashboard/mobile_projection.py` と `dashboard/mobile_push.py` が、36 文字のハイフン付き小文字 UUID 形式の `mail_instance_id` も受理し、共通の正規化関数で 32 文字の小文字 hex に揃えて扱うようにした（大文字・長さ不正・壊れた形式は引き続き受け付けない）。
- `mail_instance_id` がある一方で `mail_agent_id` が `None` や欠落している非 Mail セッション行、1 行だけ壊れた Mail ID を持つ行、あるいは同じ `(mail_instance_id, mail_agent_id)` が複数行に重複した衝突行が一覧に混在しても、例外で一覧全体を落とさず該当行のみ Mail ID 無し扱いとして安全に隔離するようにした。
- instance scope モードの `/api/graph`・`/api/mobile-mail` 等に DB 検証済みの `mail_instance_id` を含め、`SnapshotStore` が取得順に依存せず一致するインスタンス同士のみを結合するようにした（不一致・未付与の応答は `unavailable` 扱いとし、別インスタンスの `last_active` や履歴が混入しないようにした）。
- 切替前に保存された「Work finished」購読は不透明なダイジェスト鍵で保存されており他インスタンスや同名再利用と安全に区別できないため自動引き継ぎは行わず、端末の通知登録と「Reply needed」は維持したまま必要なエージェントのみ再選択する運用とした。また、対象エージェントの購読を ON/OFF した際に、そのエージェント名に一致し現在のアクティブ一覧に存在しない旧鍵だけを整理するようにし（他エージェントの購読は自動削除しない）、切替前から登録済みだったエージェントの再選択や OFF による枠解放が `agent_limit` で詰まらないようにした。
- 高負荷時に `/api/agents` の応答に数秒かかる環境でスマホ通知の確認・保存がタイムアウトし `400` になる問題を修正した。未登録端末や未監視エージェントの `status` 確認は保存済み状態から即答して `/api/agents` 取得を省き、通知経路の `/api/agents` タイムアウトを 20 秒・クライアントの `status`/`save` 待機を 25 秒に引き上げ、取得タイムアウト・障害時は `503`（`roster_timeout` / `roster_unavailable`）とビジー案内メッセージを返すようにした。
