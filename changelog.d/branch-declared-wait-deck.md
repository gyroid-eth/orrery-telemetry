### 待ちを登録したエージェントの期限を、NETWORK と詳細パネルに出すように

[待ちの登録](../docs/api.md#declared-waits)（既定は OFF）をしたエージェントが `wait` の間、名前の下に `WAIT UNTIL 14:30` と出ます。期限を過ぎると、赤い `WAIT OVERDUE 14:30` に変わります。待つ理由は、詳細パネルの state の行に出ます。登録の無い `wait` の見え方は変わりません。
