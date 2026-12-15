### agent のセッションから update.sh を実行しても子の窓の自動表示設定が戻らないようにしました

子の起動・再開時に `AGENTSTACK_AUTO_OPEN_CHILD` を子のセッション環境へ渡すのをやめ、tmux server から引き継いだ古い値も起動時に解除し、必要なときは `env.sh` に保存された値を読み直して自動表示だけを決めるようにしました。子の中で `update.sh` を実行しても、保存した `0` がセッション環境の古い `1` で上書きされません。明示した値と、自動表示の既定・Deck の Open tmux の動きは変えず、Claude / Codex / dsh / Hermes / Antigravity の子が対象です。
