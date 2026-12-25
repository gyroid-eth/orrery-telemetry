### Codex アプリが会話を開いている間の Mail 通知と既読処理を改善

- アプリが会話を保持中の `already has an active writer` を `dead_letter` にせず待機扱い（指数バックオフ最大 5 分、1 時間上限回数に数えない）にし、黄色の `mail delayed` 印と hover で次の一手を案内します。合図が消えた `dead_letter`（世代違い・`NULL` を含む）も `reconcile_absent` で解消し、`HISTORY_DAYS_DEFAULT`（30 日）より古い記録は健康表示から外します。
- 未読 Mail 通知を `UserPromptSubmit` に広げ（`additionalContext` を読まない `Stop` は除外）、未読が残る間は `UserPromptSubmit` ごとに知らせます（直後の `PostToolUse` は同じ指紋で重複抑制）。instance scope の legacy 登録でも canonical project slug を見るよう `_signal_project_slug` を共通化し、通知文を人の指示を優先する短い文（`Unless the user says otherwise, also check them with agentstack.fetch_inbox.`）に整えました。
- Codex アプリ連携の `fetch_inbox`（`surface`/`program` が `codex-app` の時のみ）で、返された番号の合図 file を Mail の 10 秒猶予を待たずに即座に片付けます（未返却の番号・別 project・symlink・旧単一 file・tmux 子プロセスは触りません）。
