### 稼働中 Mail の health probe 失敗理由を記録

legacy の管理下にある runner の health 確認が失敗したとき、`agentstack-mailctl start` と `status` が最後の probe の結果（タイムアウト、HTTP ステータス、MCP エラーなど）を報告します。`isError: true` は `status: ok` を伴っていても失敗として優先し、installer の既存 listener 採用判定も同じ順序で status・database を確認します。
