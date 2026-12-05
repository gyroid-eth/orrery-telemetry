### 再開した standalone の Codex CLI でも Mail のツールを使えるように

Dashboard から親の無い standalone の Codex CLI の会話を再開すると、`reserve_files` や `send_message` が `Bridge has not observed this runtime; identity is unavailable` で失敗していました。エージェント専用の `CODEX_HOME` を起動時だけ作っていたためです。

再開時にも起動時と同じ home を作るようにしました。この home の `sessions` は共有の Codex home に繋がるので、`codex resume` は元の会話を見つけられます。再開した shell の `CODEX_HOME` が起動時と違っても、前の home の `sessions` が指す共有の home を引き継ぎます。

`archived_sessions` も同じく共有の home に繋ぎます。再開前の home にある実体の `archived_sessions` は、1 ファイルずつ共有側へ移します。同名がある、別のボリュームで移せない、共有側が作り直す home の中を指す、のいずれかなら作り直しを止めて前の home を残します。共有側に `archived_sessions` を作れないだけの場合は、警告を出して繋がずに起動を続けます。子として起動した Codex の扱いは変わりません。
