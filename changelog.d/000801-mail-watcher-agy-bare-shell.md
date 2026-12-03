### Antigravity CLI などへの Mail 通知の誤判定を修正

Antigravity CLI、dsh、Hermes の出力に `%` や `$` で終わる行があっても、Mail watcher はエディターを判別して通知を送ります。シェルプロンプトが入力位置にある場合は通知を保留します。
