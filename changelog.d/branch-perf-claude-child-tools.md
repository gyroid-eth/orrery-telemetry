### Claude の子が起動時に読む道具の説明を削減

委任時に Workflow、Artifact 関連、ScheduleWakeup、ReportFindings、ListAgents を省きます。必要な場合は `--tools claude-extras` または API の `tools.claude_extras: true` で戻せます。単独起動には適用しません。
