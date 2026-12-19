### 鍵を見せずに shell から付箋を出す `agentstack-sticker`

raw/direct で Mail につながる常駐の担当は、自分の鍵ファイルを読めないため `send_sticker` を呼べませんでした。`~/.agentstack/bin/agentstack-sticker` を足し、shell の1行で自分の付箋を出して閉じられるようにしました。Mail の台帳に載るので、スマホの一覧と返信が使えます。鍵は表示せず、送り主は `AGENT_NAME` だけ、送り先は install 済みの設定にあるこの機械の Mail だけです。
