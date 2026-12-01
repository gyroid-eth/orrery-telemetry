### Linux で鍵束の項目が読めるとき子を起動できるように直す

Linux で鍵束の credential を使う子を prepare するとき、鍵の状態を入れる変数が子の状態そのものを上書きしていました。項目が `unlocked` でも `TypeError` で起動が止まっていたのを、変数を分けて直しました。macOS では起きません。
