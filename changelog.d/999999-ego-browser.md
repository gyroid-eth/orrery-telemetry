### 子のブラウザに ego lite を選べるように

- New agent の Browser に ego lite を追加。ego を選んだときだけ「ログインなし／あり」を出し、設定の public/login profile から明示の id を渡す。profile の省略は拒否する。
- ego の子には ego の skill と使い方だけを渡し、選んでいない Claude の子には `skillOverrides`、dsh の子には個人 skill の farm から ego を外して見せない。
- WSL は Linux 版が出るまで非表示。Go の既定は「ログインなし」。
