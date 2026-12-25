### 端末の画面を読む部分を `screen_activity.py` に分けた（動きは変わらない）

- 画面の文字から、作業中・返事待ち・質問中を見分ける部分を、`dashboard/server.py` から `dashboard/screen_activity.py` へ、形を変えずに移した。表示、API、設定は変わらない
