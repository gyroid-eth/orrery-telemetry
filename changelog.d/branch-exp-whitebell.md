### OpenCode Go の起動先の許可を再起動後も維持

再起動でデバイス番号が変わっても、許可済みの通常の Git リポジトリと登録済み worktree で起動できます。従来の設定もそのまま使えます。`git init --separate-git-dir` で作成した主 checkout も登録できます。
