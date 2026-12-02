### Antigravity のトップレベル会話切替で Reader の session_conflict を防ぐ

Antigravity の管理起動でトップレベル TUI の `statusLine` 通知を正本として扱い、同一プロセス内の再ログイン・`/new`・`/resume` で会話 UUID が切り替わった際に新しい会話へ安全に再結合できるようにしました。サブエージェントや旧会話のフック発火では既存の `status` 結合を上書き・`session_conflict` 化せず、hook のみの起動では従来の複数 UUID 拒否を維持します。
