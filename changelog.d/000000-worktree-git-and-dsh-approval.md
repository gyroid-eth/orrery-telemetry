### worktree の子の Git 共有ディレクトリと dsh の承認待ち表示を修正

分離 worktree で起動した Codex の子に、その worktree の Git 共通ディレクトリだけを書き込み可能な場所として渡すようにしました。子が自分の branch に `git add` / `git commit` するときに、workspace の外への書き込みとして承認待ちで止まりません。worktree でない起動や、リポジトリ全体・ホームは広げません。

dsh の承認パネルが 80×24 の pane で選択肢より上で切れ、見出しの `Awaiting approval` と `Allow this operation?` だけが見える場合も、dashboard が `ask` と判定するようにしました。広い pane の既存の判定は変わりません。
