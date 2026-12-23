### 移行の準備中に DB が一瞬だけ書き込み中なら待ち、続くときは分かりやすく止めるようにした

移行の `prepare()` が `PRAGMA data_version` を読む接続を `timeout=0` から有限の待ち（`PREPARE_SQLITE_TIMEOUT=2.0`）に変更し、ロックが続くときは生の `OperationalError` ではなく `BackupError` で分かりやすく断るようにしました。準備中の変更検知（`before != after`）と停止後の `timeout=0` はそのまま維持しています。
