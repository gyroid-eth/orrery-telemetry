### `LC_ALL=C` の環境で起こした子が起動直後に消えないように

tmux 3.8 は UTF-8 でない client に TAB を `_` で返すため、`LC_ALL=C` の shell から起こした子は生きているのに「session が無い」と判定され、launcher が片付けていました。tmux を呼ぶときの client の locale を UTF-8 にそろえました（子の session と tmux server の locale は変えません）。
