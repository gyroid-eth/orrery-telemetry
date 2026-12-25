### 動いている版を commit で答える

`GET /api/version` の `commit` と `GET /api/machine-resources` の `commits` で、そのマシンで動いている Telemetry と cockpit の版が分かります。つないだマシンとの版の違いを cockpit に出すための変更で、cockpit の側にも対応版が必要です。手元に変更がある checkout から入れたときは答えません。
