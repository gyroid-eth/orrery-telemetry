### スマホの待機中に 50 ms を超える long task を出さない

- Activity の一覧は行ごとに要素を使い回し、同じ snapshot や同じ Mail 応答では描き直しません。新しい Mail や状態変化があった行だけを足します。
- Graph の作業中／待機中メニューは、文脈残量が変わったときに行を作り直さず meter だけを更新します。
- node を作り直さない poll では、ring animation の位相を読み取りません。
- 時刻表示は `Intl.DateTimeFormat` を 1 つだけ作り、行を組み立てるたびに作り直しません。
