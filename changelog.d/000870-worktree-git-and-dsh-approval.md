### worktree の子の Git 共有ディレクトリと dsh の承認待ち表示を修正

分離 worktree で起動した Codex の子に、その worktree の Git 共通ディレクトリだけを書き込み可能な場所として渡すようにしました。子が自分の branch に `git add` / `git commit` するときに、workspace の外への書き込みとして承認待ちで止まりません。worktree でない起動や、リポジトリ全体・ホームは広げません。

dsh の承認パネルが短い pane で切れ、見出しの下に本文が 1 行以上あり、ほかが本文か status footer だけの場合も、dashboard が `ask` と判定するようにしました。選択肢や `Allow this operation?` が見えなくても、見出しの下に字下げの無い出力や composer が無ければ現在の承認待ちとして扱います。広い pane の既存の判定は変わりません。
