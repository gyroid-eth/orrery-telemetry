### Antigravity の利用枠を取得しない

Antigravity（Gemini）の利用枠は、消費者のプランで third-party のアプリから `agy -p /usage` を呼ぶ形が Google にサポートされていないため、取得をやめました。目印の `antigravity-quota.enabled` があっても `agy` を起動せず、Usage left の Antigravity は理由つきの値なしになります。利用枠は公式の Antigravity の画面で確認してください。

また、消費者のプランで Gemini を他の agent に委任する・Mail を代理で注入する・`agy -p` を third-party のアプリから呼ぶ（`/usage` の読み取りを含む）ことがサポート外であることと、Google が 2026-12-02 に変更を予告していることを docs に明記しました。続ける場合は `GEMINI_API_KEY` か Gemini Enterprise を使ってください。
