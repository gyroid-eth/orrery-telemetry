### Claude Code の圧縮後に Mail 通知の送信を再開する

Claude Code の会話圧縮中は Mail 通知を待機させます。圧縮後に残った通知は、watcher が貼り付けた内容を照合して送信を再試行します。

watcher が貼り付けた通知が端末入力欄に3分以上残ると、dashboard と cockpit の Mail 表示に宛先が出ます。親エージェントには ORRERY Mail で、親がいない場合はデスクトップ通知で知らせます。API generation 59 で `GET /api/mail-watcher-health` に `stuck_recipients` を追加しました。
