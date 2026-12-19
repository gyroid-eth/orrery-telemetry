### macOS の再起動後に Mail が起動できないことがあるのを直した

再起動前の pidfile が残り、その PID が別のプロセスに使われていると、`agentstack-mailctl start` が起動を断り、5 分ごとの自動起動でも戻りませんでした。macOS でも、プロセスの開始より古い pidfile は捨てて起動します。それでも断る場合の文言は `start`・`status`・`stop` で同じにし、確認と復旧の手順を入れました。
