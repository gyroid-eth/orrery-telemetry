### worktree・Mail archive・配備候補の容量を手動で確認できる

`python3 scripts/storage-report.py --repo /path/to/repository --json` で、容量・Gitの状態・配備候補の作成日時を読み取り専用で確認できます。ローカルDashboardのURLを明示した場合は、稼働中エージェントの作業場所も一度だけ照合します。取得できない情報は不明のまま残し、削除可否は判定しません。Gitの外部フィルターがある場合は状態確認を保留し、サブモジュール内部の変更は検査対象外として明示します。自動実行や設定変更は行いません。
