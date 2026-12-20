### mail-watcher と名前の似た tmux セッションを誤って閉じる不具合を修正

インストーラーは、設定した watcher 名（既定は `mail-watcher`）と完全に一致する
tmux セッションだけを停止します。サービスが動いていないときも、エージェントの
起動時に `mail-watcher-x` などの別のセッションを稼働中の watcher と誤認しなくなりました。
