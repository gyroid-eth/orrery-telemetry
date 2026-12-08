### ソケット指定のない `tmux kill-server` を拒否

agent のシェルは `$TMUX` を持つため、`TMUX_TMPDIR` を変えただけの `tmux kill-server` は全 agent が入っている既定の server を止めます。`-L` か `-S` の指定がない `tmux kill-server` を、実行前の hook で拒否するようにしました。隔離した server は `tmux -L <名前>` で作って片付けてください。Codex では、plugin の hook を `/hooks` で承認した場合に効きます。
