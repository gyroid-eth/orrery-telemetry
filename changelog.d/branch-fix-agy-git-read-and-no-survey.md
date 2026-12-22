### Antigravity の管理セッションで `.git` 読み取り確認とアンケート表示による停止を防止

Antigravity の起動時 `--settings` に `showFeedbackSurvey: false` を設定し、作業ディレクトリに実体（非 symlink）の `.git` がある場合のみ `read_file(<cwd>/.git)` を `permissions.allow` へ追加するようにしました。書込権限や `.env` 等の保護パスへの許可は広げず、ユーザーの `permissions.deny` / `permissions.ask` 設定を優先します。
