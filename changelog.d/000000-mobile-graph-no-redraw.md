### スマホのミニマップを snapshot のたびに作り直さない

- 名前と状態が変わらない agent の node は、snapshot が届いても同じ SVG 要素のまま更新します。文脈残量の変化は arc の dash だけを描き直し、並びが変わっただけの spawn や同じ内容の peer snapshot では再構築しません。
- 似顔絵のない agent は、画像の読み込みが失敗するまで `image.pimg` を表示しません。似顔絵のある agent の表示は変わりません。
