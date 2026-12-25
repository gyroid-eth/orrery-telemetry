### Codex アプリの会話宛ての Mail 合図を、見張りが先に消さないようにした

tmux の画面が無い Codex アプリの会話でも、`codex-app` の binding が残っている間は `watch_agent_mail_signals.sh` が合図の file を消さず Bridge に渡します。Bridge が止まっているときは合図を残したまま `codex_app_bridge_stopped` を記録して log に出します。binding が消えた後（retire 後）は従来どおり片付けます。
