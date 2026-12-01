### 子のブラウザに ego lite を選べるように

- New agent の Browser に ego lite を追加。ego を選んだときだけ「ログインなし／あり」を出し、設定の public/login profile から明示の id を渡す。profile の省略は拒否する。
- ego の子には ego の skill と使い方だけを渡し、選んでいない Claude の子には `skillOverrides`、dsh の子には個人 skill の farm から ego を外して見せない。
- WSL は Linux 版が出るまで非表示。Go の既定は「ログインなし」。
- spawn 時に live の `profiles()` で id を確かめ、消えた profile では起動しない。ego が使えない理由は catalog に載せる。
- dsh は personal root が使えなくても空の farm を必ず作り、`~/.agents` への fallback を閉じる。`AGENTS.md` は farm に symlink する。
- スマホの New agent にも ego が使えない理由を 1 行出し、選択中の sign-in に ✓ を付ける。
- Claude の ego skill 隠しは、その skill が実際にインストールされている時だけ `--settings` を足す（CI の ego 無し環境を変えない）。
- 古い child_tools stub（`ego_state` なし）でも spawn catalog が壊れないようにする。
