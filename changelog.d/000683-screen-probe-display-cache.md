### 表示のための screen relay 確認を cache し、許可の確認は毎回行う

dashboard の roster は、screen 付き Antigravity の行を 10 秒ごとの forecast で確かめるたびに、Mail の venv python を `-I -c "from agentstack_mail import screen_mcp"` で起動していました。1 回の import は隔離測定で CPU 約 1.49 秒で、Mac の実測では 51 回/分（約 8〜9 行と推定）に達していました。

表示の forecast だけが明示的に cache を使えるようにし、既定は毎回確認のままにします。cache の key は候補 interpreter の列、選択に使う env、interpreter と `agentstack_mail` の stat、Mail env / deployment の stat です。成功は 300 秒、失敗は 30 秒だけ保持し、probe は lock で直列化します。

実際に launch・binding を作る経路と権限変更は `allow_cached=False`（既定）で、cache が温まっていても毎回 probe します。したがって interpreter が壊れた場合や grant を撤回した場合は、表示が古くても実行は拒否されます。

表示経路の probe は 51 回/分から 5 分に 1 回程度（推定）になり、隔離した 1.49 秒/回で計算すると約 76 秒 CPU/分が約 0.3 秒/分になります。Mac 実機で CPU が下がることと、行数 8〜9 はまだ確認していません。
