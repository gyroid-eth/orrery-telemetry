### スマホの Reader の見出しを、押すと開く 1 行に

- 見出しの下の 1 行に model の表示名・harness・effort の 5 段の目盛りを出し、押すとその場に詳細を開く。詳細には生の model id、context の残り、Computer use と Browser use の現在値、変更への入口を出す。生の id は行の長押しでも札で出る。
- effort は表示だけ。変えられるのは Computer use と Browser use で、既存のセッション操作の確認と再起動をそのまま使う。
- 表示名はデスクトップと同じ関数の結果を投影に `model_display` として渡し、スマホ側に同じ表を持たない。目盛りの段も投影が `effort_step`（minimal は 1、ultra は 5）で渡す。
- 出す値が 1 つも無いエージェントでは行ごと出さず、見出しの高さも既定の 48px に戻す。
