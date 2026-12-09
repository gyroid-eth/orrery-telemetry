### スマホの Reader で DEMO 中も inline code の絶対 path を開ける

DEMO 表示が on のとき、返信本文の絶対 path を link にしていませんでした。3 条件（inline code・空白入り folder・DEMO on）を 1 つずつ変えると、DEMO on だけで link が消えていました。表示は伏せ字のまま、`path-probe` には元の path を送り、押すと元の path で既存の preview を開くようにしました。inline code の見た目と、実在しない `/compact` などの code はそのままです。
