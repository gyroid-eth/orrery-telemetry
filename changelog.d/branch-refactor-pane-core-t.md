### 端末送信の共通部品へ Codex 稼働判定と前景プロセス識別を集約する

`bin/lib/pane_submission.py` にあった Codex の稼働行判定（`CODEX_STATUS_ROW`・`CODEX_DIM_CLOCK`・`codex_status`・`codex_status_running`）と、5 つの harness の前景プロセス識別（`process_columns`・`process_argv`・`image_for_match`・`editor_process`・`editor_has_terminal_input`・`foreground_group_candidates`）を `bin/lib/pane_submission_core.py` へ移しました。送信判定や色付き行の扱いは変えていません。
