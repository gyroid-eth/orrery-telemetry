### スマホの Mail の「全文」を、通知の Mail id で引くようにしました

- 元の Mail が一覧に無いとき、件名と本文の出だしが同じ別の Mail を「全文」として出すことがありました（#949）。
- 「全文」は、通知に付いている Mail id（`message #<id>`）の Mail だけを出します。`/view/message` に `message=<id>` を付けると、relay はその event が同じ Mail のときだけ本文を返し、違う Mail なら `404 mail_message_mismatch` を返します。Mail id そのものは phone へ返しません。
- id の無い card（id を付ける前の通知、送信の記録）と、id・件名が合わない card は「全文」ボタンを出さないか、「Full Mail unavailable.」にします。本文の出だしが近い別の Mail には戻りません。
- 本文の preview が空の通知（「fetch_inbox を呼んでください」だけのもの）も、id があれば全文を出せます。
