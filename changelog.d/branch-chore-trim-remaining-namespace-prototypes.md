### 残存していた未使用 namespace 試作コード・fixture・旧設計文書を削除

未参照だった `namespace_store.py`・`namespace_replies.py`・未使用 fixture JSON 3 件・候補専用 `002_namespace_candidate.sql`・旧設計文書（`namespace-state-migration` / `project-removal-plan`）を削除し、`namespace_transform.py`・`namespace_plan.py`・`namespace_state_io.py` から呼び出し元のない試作コードを取り除きました。
実行中の移行・事前検査で使われている関数とファイル構成、および `read_source_signal_envelopes` の検証契約はそのまま維持し、後者の直接単体テストを追加しています。
