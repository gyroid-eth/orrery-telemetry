### ORRERY Mail の常駐ログの肥大化を防止

管理下の Mail では Rich ログとツールログを既定で無効にし、明示的に有効にした場合も受信箱の応答内容は記録しません。監視付きバックグラウンドサービスの `agentstack-mail.log` は実行中にローテーションし、既定で各 5 MiB のログを使用中の 1 本とバックアップ 3 世代まで保持します。

直接 launchd が管理するサービスはジョブの `EnvironmentVariables` または render 済み `service.env` でログ設定を指定します。`env.sh` や `mailctl restart` の呼び出し元環境変数は直接 launchd には渡りません。
