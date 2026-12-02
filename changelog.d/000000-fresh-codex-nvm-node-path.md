### Fresh の Codex 起動で nvm の Node.js を解決

WSL2 などで Fresh の Codex を起動・再開するとき、選択した `codex` やシンボリックリンク先の隣にある nvm の `node` を優先します。nvm 以外の隣接ディレクトリは、継承した `PATH` に実行可能な `node` がない場合に限り末尾に追加します。npm 版の Codex に必要な実行可能な `node` が見つからない場合は、設定確認の前に `FRESH_CODEX_NODE_UNAVAILABLE` で停止します。
