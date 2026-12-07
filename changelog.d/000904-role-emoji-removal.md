### role の絵文字を廃止

dashboard の role annotation から絵文字を外しました。role はテキストだけで保存・表示し、`/api/annotate` や spawn が受け取った `emoji` は保存も表示もしません。保存済みの `annotations.json` に残る絵文字は読み取り時に無視し、移行は行いません。role 本文に利用者が書いた文字は変更しません。マシンの目印としての絵文字は対象外です。delegate skill と同梱の demo も絵文字を生成しなくなりました。
