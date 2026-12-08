### Antigravity の Exit と既定のモデルを直す

入力欄に `/exit` が残って候補一覧が開いたままの Antigravity は、画面の Exit をやり直しても終了できませんでした。選択中の候補がちょうど `/exit` のときは、貼り直さずに確定します。

Gemini の既定と予備のモデルを `gemini-4-neon-{high,medium,low}` にしました。`agy models` が読めるときは、一覧にないモデルでの起動を拒否します（黙って別のモデルで動かさない）。
