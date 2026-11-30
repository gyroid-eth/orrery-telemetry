### Mail 通知に message id を付け、古い形も読めるようにする

通知の先頭を `ORRERY Mail notification: message #<id> from …` にし、Reader が本文を引けるようにします。id のない古い通知と 3 つの本文の形はそのまま読め、短い形でも id を残します。
