### Linux・WSL の Node 26 で動いている dsh を稼働中として判定するようにした

Linux で Node 26 の process 名が `node-MainThread` になるため、dsh の生存判定と入力欄の持ち主確認で `node-mainthread` も受け付けるようにしました。
