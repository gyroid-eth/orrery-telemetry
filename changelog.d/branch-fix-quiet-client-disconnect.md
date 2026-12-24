### dashboard とスマホ中継の log で、書き込み時の接続切断を短い 1 行にまとめました

- 相手が先に接続を閉じて応答の書き込みで起きた `BrokenPipeError`・`ConnectionResetError`・`ConnectionAbortedError` を、長い traceback ではなく 1 行（例: `[DashboardHTTPServer] client disconnected: BrokenPipeError`）で出します。URL や IP は出しません。
- 内部の pipe や別の接続先で起きた `BrokenPipeError`、読み込み中の切断、およびその他の例外は、今までどおり traceback 全体を出します。応答の中身と終了の扱いは変わりません。
