### 再開した standalone の Codex CLI でも Mail のツールを使えるように

Dashboard から親の無い standalone の Codex CLI の会話を再開すると、`reserve_files` や `send_message` が `Bridge has not observed this runtime; identity is unavailable` で失敗していました。エージェント専用の `CODEX_HOME` を起動時だけ作っていたためです。

再開時にも起動時と同じ home を作るようにしました。この home の `sessions` は共有の Codex home に繋がるので、`codex resume` は元の会話を見つけられます。子として起動した Codex の扱いは変わりません。
