### SQLite ジャーナル削除時の誤検出と macOS CI の起動テストを修正

- `journal_mode=delete` で、`lstat` が削除直後の `-journal` を取得してリンク数 0 を返した場合は、同じパスを再確認します。残っているファイルの所有者・権限・リンク数を引き続き検証しながら、`SQLITE_SIDECAR_UNSAFE` の誤検出を防ぎます。
- `test_mailctl_launchd.py` では、初回の PID 台帳にランナーと子プロセスの記録が揃ってから、後続の起動が既存ランナーを再利用することを検証します。
