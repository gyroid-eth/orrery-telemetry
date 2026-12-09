### dashboard が同じ入力の読み直しと compile を繰り返さない

- `~/.claude.json` の解析結果を file の版ごとに共有し、roster のたびの再読をなくしました（`dashboard/server.py`）。WSL の `wslpath -u` も同じ Windows path の成功結果を覚え、失敗は次の観測でやり直します（`hooks/child_tools.py`）。
- `mail_signals.session_names()` は `runtime_tmux.py` を 1 回だけ `runpy` で読み、以後は同じ code を使います。session 一覧や設定判定は毎回取り直します（`dashboard/mail_signals.py`）。
