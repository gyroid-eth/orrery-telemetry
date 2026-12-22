### Antigravity 子のデフォルト作業ディレクトリを他プロバイダと統一

macOS/Linux で Antigravity 子を起動するとき、`worktree` を省略すると他のプロバイダと同様に指定ディレクトリで直接動作するようになりました。編集やテストを行う場合や、同じリポジトリで複数の子を動かす場合は `worktree: true` を指定して隔離 worktree を使ってください。
