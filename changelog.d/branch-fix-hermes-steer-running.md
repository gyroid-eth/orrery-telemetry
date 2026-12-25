### Hermes 作業中のステータス行から ⏱/⏲ が省略されても steer できるようにする

Hermes は幅 80 列でセッションタイトル表示により右側が切れた時・幅 76 列未満・`display.status_bar.fields` で `prompt_elapsed` を外した時に `⏱`/`⏲` を描画しません。`bin/lib/pane_submission_core.py` の `_hermes_running(..., steer=True)` で、作業中プロンプト（`☤`）と直上のステータス行（終了印 `✓` なし）が揃っている時は作業中と判定するようにしました。非 steer 経路（`steer=False`）の判定は変えていません。
