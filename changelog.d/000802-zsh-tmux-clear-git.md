### zsh で起動した tmux セッションの Git 環境変数をクリア

ログインシェルが zsh の環境でも、新しい tmux セッションで古い
`GIT_DIR`、`GIT_WORK_TREE`、`GIT_COMMON_DIR` を引き継がず、選択した作業ディレクトリでエージェントを起動できます。
