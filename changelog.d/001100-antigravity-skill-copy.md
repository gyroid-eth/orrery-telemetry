### Antigravity の同梱スキルを実ファイルで配置

Antigravity がリンク先の読み取りを拒否する問題（#1098）に対応し、delegate と log の SKILL.md を既定で ~/.gemini/config/skills 以下にコピーします。再インストール時は所有を確認できる旧リンクを移行し、未編集のコピーを更新します。既存の個人スキルは保持します。doctor はリンクや同梱版との差異を警告します。
