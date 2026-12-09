### 別の機械の cockpit から、端末の大きさ合わせと遡りを中継する

端末の preview が見る側の桁と行（`cols` / `rows`）を運べるようにし、キー送信に PageUp / PageDown と wheel を足しました。同じ機械の cockpit が対応しているときだけ capability に `viewport` が付き、見る側はそのときだけ新しい項目を送ります。取得の回数は増えません。
