### Gemini の子を worktree なしで起こす手順と断り文を明確化

`/delegate` の手順に `DELEGATE_WORKTREE=false`（既定は `true`）を添え、git リポジトリでないフォルダーでも `dir` をそのまま使って起動できること、および `AGENTSTACK_CHILD_SANDBOX=off` 時は宣言した範囲の外も編集できること（保護対象・`.git`・管理ファイルは引き続き保護）を明記しました。起動時・編集時の断り文にも `worktree: false`（`--no-worktree`）で起動し直す案内を追加し、`docs/api.md`・`docs/api.en.md` もそろえました。
