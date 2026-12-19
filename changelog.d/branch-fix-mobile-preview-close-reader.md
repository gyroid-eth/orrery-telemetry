### スマホの Reader でファイル preview を閉じた際に元の Reader へ戻る

グラフ拡大表示中に Reader のファイル preview を戻るとき、`popstate` の登録順によりグラフ側の handler が Reader ごと閉じる不具合と、preview 表示中にヘッダーの `×` や `Escape` が Reader 全体を閉じる不具合を修正した。preview を閉じると同じ agent とスクロール位置の Reader に戻る。
