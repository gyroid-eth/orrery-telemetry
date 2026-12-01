### 実際に断られた pane の画面を、個人情報を伏せて CI で再生する

- dashboard が残した exit の断り画面から、幅・高さ・カーソル・色・候補の箱の形・枠の外にはみ出した 1 文字・OSC 8 の形（終端は残し、リンク先は伏せる）だけを残した fixture を作り、production の `pane_submission.frame` に通して accept / refuse を確かめる。
- 会話の文は同じ幅の中立な文か `x` に置き換える。元の画面は `~/.agentstack/runtime/child-agents/*.exit-refusals/` にだけ置き、repo には入れない。
- dsh の `/exit` の右端の残り文字、スクロールバー、Codex の truecolor、Claude の候補、幅 46〜134・前出力 0〜50 行の変異を、Linux の PR CI で毎回回す。
- 変換は `scripts/pane_frame_redact.py`（`--stats`・`--write`・`--check`）で行い、人が 1 件ずつ確認する。
