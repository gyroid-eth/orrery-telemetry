### 共通指示の更新を Gemini でも `--plan` / `--apply --plan-id` で確認・適用

- `agentstack-gemini-setup` に `--plan` / `--apply --plan-id` / `--json` を追加し、Claude・Codex と同じ 2 段の確認フローで `~/.gemini/config/AGENTS.md` の管理ブロックを更新できるようにしました（既存内容の変更時は端末確認または明示的な `--assume-yes` が必要で、plan ID 不一致や未知編集・不正マーカーは書き換えずに拒否します）。
- `agentstack-gemini-setup --check` / `--check-instructions` が差分検出時にも実行可能な 1 行コマンドを返すようにし、`scripts/install.sh` の更新末尾サマリーで残った harness（dsh と Hermes は起動時に自動追従する旨を含む）と次の 1 行コマンドおよび `--plan` / `--apply --plan-id` 手順を表示するようにしました。
