### 停止した子の復旧で、tmux の一覧を 1 pass 1 回にする

dashboard の 30 秒ごとの復旧は、保持している子 state 1 件ごとに `tmux list-sessions` を起動して生存を確かめていました。資格情報が欠けているなどで毎回やり直しになる state が多いホストでは、この確認だけで pass ごとに state 数分の subprocess が発生します。

復旧の最初のふるい分けは、pass につき 1 回の session 一覧で答えます。ただし、状態を書く直前に lock の中で行う再確認は、従来どおりその時点の tmux と process を読み直します。pass の途中で再開された子を、古い一覧で retired / resume_cleared にしないためです。毎時の retention 削除も同じく直前の確認を変えません。

資格情報が欠けた 1,180 state を 3 pass 続けた隔離計測では、subprocess 3,540 回・8.24 秒（親 CPU 1.27 秒）から 3 回・0.44 秒（0.44 秒）になりました。

ただし Mac の実測は state 873 件のうち candidate 19 件（live session 16、毎回やり直し 3、いずれも pending / journal あり）で、この変更が減らすのは 30 秒あたり十数回の subprocess です。Mac の `provider_server.py` が 37〜80% まで跳ねる件の主因ではありません。
