### Mail の知らせが相手の端末に出たかを、1 通ずつ読めるように

`GET /api/mail/terminal-delivery?ids=…` で、端末に出た、端末が無かった、まだ確かめられない、を宛先ごとに返します。記録が無い宛先と、端末を使わない宛先は載せません。既読と ACK の時刻とは別の値で、読んでも変わりません。[使い方](../docs/api.md#get-apimailterminal-delivery)
