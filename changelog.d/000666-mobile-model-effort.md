### スマホの Reader の見出しを、押すと開く 1 行に

- 見出しの下の 1 行に model の表示名・harness・effort の 5 段の目盛りを出し、押すとその場に詳細を開く。詳細には生の model id、context の使用量、Computer use と Browser use の現在値、変更への入口を出す。見出しの長押しは model id のコピー。
- 詳細の行はデスクトップの agent の詳細に合わせ、項目名はアイコンと `title` にだけ置く。説明の文は画面に出さず `title` にする。
- Browser use はデスクトップと同じ語（Off・Temporary Chrome・My Chrome）で出し、投影が `browser_mode` として渡す。Computer use も Off・View・Control のまま。
- effort の行は、SmoothUI の Scrubber（MIT）と同じ形・時間・ばねの目盛りにした（数字は出さず、値の名前だけ）。段は harness と model の一覧から作り（Claude は `claude_models.effort_policy`、Codex は catalog）、見出しの 5 本は同じ一覧を 1+round(index*4/(n-1)) で丸めたもの。口ができるまでは押せない見た目（`aria-disabled`）。
- effort は表示だけ。変えられるのは Computer use と Browser use で、既存のセッション操作の確認と再起動をそのまま使う。承認待ちの間は変更の行をボタンにせず、開けなかったときに詳細を閉じない。
- 表示名はデスクトップと同じ関数の結果を投影に `model_display` として渡し、スマホ側に同じ表を持たない。段も投影が `effort_step` で渡す（`minimal` は 1、`ultra` は 5、`none` と `default` は 0 で値だけ出す。Codex はモデルの段数に応じ、デスクトップと同じ 1+round(index*4/(n-1))）。
- 外側タップで閉じる動きは、Reader が再描画されて行が作り直された後も効く。
- 出す値が 1 つも無いエージェントでは行ごと出さず、見出しの高さも既定の 48px に戻す。
