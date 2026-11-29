### 通知が入力欄で止まったまま送られない不具合を直す

全角文字の折り返しで Hermes の入力欄の最終行が枠外になると、watcher は貼った文を読み返せず Enter を押さないまま再試行を続けていました。caret に頼らず枠の位置から下書きを読み、watcher 自身が貼った通知だと確認できたときだけ送信します。3 回続けて届かない場合は、送り主への通知と dashboard の `/api/mail-watcher-health`（`stalled_recipients`）で 1 回だけ知らせます。
