### 従来の ORRERY Mail で不要なトークン読み取りを回避

Claude Code と Codex の管理指示、および起動時の案内を修正しました。従来の ORRERY Mail の `fetch_inbox` と `whois` は、トークンファイルを読まずに呼び出すよう案内します。接続先のツールが `registration_token` を受け付ける場合に限り、最初の該当する呼び出しでトークンを渡します。
