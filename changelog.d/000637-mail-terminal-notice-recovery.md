### Claude Code の圧縮後に Mail 通知の送信を再開する

Claude Code の会話圧縮中は Mail 通知を待機させます。圧縮後に残った通知は、watcher が貼り付けた内容を照合して送信を再試行します。更新前に折りたたまれた通知や、末尾しか表示されない通知は、端末で本文を確かめてから手動で送信できます。

watcher が貼り付けた通知が端末入力欄に3分以上残ると、dashboard と cockpit の Mail 表示に宛先が出ます。親エージェントには ORRERY Mail で、親に送れない場合はデスクトップ通知で知らせます。どちらも失敗したと確認できた場合は間隔をあけて再試行します。API generation 59 で `GET /api/mail-watcher-health` に `stuck_recipients` を追加しました。

端末への送信試行ごとに、貼り付け・送信キー・入力欄の確認結果を watcher log に記録します。
