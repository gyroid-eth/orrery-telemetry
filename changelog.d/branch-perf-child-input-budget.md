### Claude と Codex の子が起動時に読む量を削減

委任時に Workflow、Artifact 関連、ScheduleWakeup、ReportFindings、ListAgents を省きます。必要な場合は `--tools claude-extras` または API の `tools.claude_extras: true` で戻せます。単独起動には適用しません。

専用の Mail 接続で起こす Claude と Codex の子は、利用者の指示ファイルが現行の自動生成文だけの場合に短い共通指示を読みます。個人の追記や上書きがあれば、元のファイルをそのまま使います。
