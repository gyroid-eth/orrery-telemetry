### Antigravity を利用量の表示から外す

利用枠を読む手段がない provider は `/api/quotas` に出さず、Dashboard・スマホ・cockpit の利用量にも表示しないようにしました。Antigravity の provider は登録から外したため、`Antigravity Unavailable` の行は出ません。一時的に読めない provider は、これまでどおり「?」と理由を表示します。
