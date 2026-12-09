### 1 つの Mail トピックを、宛先ごとの既読・確認つきで読む API を追加

Dashboard API 80 で `GET /api/mail/topic?topic=&limit=&before_id=|after_id=` を追加しました。トピックのメッセージを message id で前後に送り、各メッセージに宛先全員の種類（to・cc・bcc）、既読と確認の時刻、`thread_id` を付けて返します。`after_id` は古い順に返すので、`limit` を超える新着も取りこぼしません。この機械の Mail だけを読み、bcc の宛先を含むため接続先への中継からは読めません。トピックごとに掲示板を持つアドオンが、二者間の `/api/edge-messages` を組ごとに集めずに済みます。

関連: #958
