### 外部アプリや深い入れ子起動による Claude セッション乗っ取りを防止

`AGENT_NAME` や `TMUX_PANE` を引き継いだ外部アプリや深い入れ子の Claude 起動が、実行中エージェントの `session_index`・live-session lease・identity 通知を上書きしないようにしました。起動元の `tmux` pane PID が祖先にあることと、別の生きている lease PID が同じ名前を保持していないことを確認します。通常の起動・`resume`・`/clear`・`compact` は従来どおり動作します。
