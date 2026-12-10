### dashboard の ps と tmux の読み取りを軽く

- macOS で、表示のための ps と tmux の読み取りを fork ではなく posix_spawn で起こせるようにし、dashboard の CPU を減らしました。
