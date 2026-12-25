### Hermes の単線選択画面（/model・Command Palette）表示中の誤送信を防ぐ

`bin/lib/pane_submission_core.py` の `_slash_view` で、未翻訳キー（`cli.tui.picker_title_provider`）だけでなく、翻訳済みの Hermes Model Picker（プロバイダー選択・モデル選択・推論強度選択）と Command Palette（`Ctrl+P`）の単線丸角枠（`╭─ ⚙ ... ─╮`〜`╰─...─╯`、縦長端末・作業中・別 profile・下枠切れを含む）を選択画面として認識するようにしました。通常の会話本文内の枠（`☤` ステータス行の上や Claude フッター付き）は誤検知しません。選択画面が開いている間は、通常の送信に加えて Exit も画面が開いている状態として拒否します。
