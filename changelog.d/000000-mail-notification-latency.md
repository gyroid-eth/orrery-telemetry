### Mail 通知の待ち時間を短縮

- watcher は一時ファイルから signal への rename を検出し、pane を確認して通知を貼り付けます。Linux では受信者フォルダを配送後も残し、次の通知から既存の inotify watch を使います。
