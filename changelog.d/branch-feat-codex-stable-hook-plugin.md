### Codex フックプラグインを薄いランチャー構成に変更し、古いキャッシュ更新を改善

Codex プラグインのスナップショットを静的な `hooks.json` と薄いランチャースクリプトのみにし、`SKILL.md` や内部スクリプトの通常更新で `/hooks` の再承認が不要になるようにしました（移行時に PC あたり 1 回だけ再承認が必要です）。あわせて `coordinate` スキルを `~/.codex/skills/` にリンクして維持します。
また、`install-state.json` と Codex の `config.toml` の有効状態が食い違っている場合でも `config.toml` を基準に古いキャッシュを更新・同期し、設定済み `PATH` で再登録と検証（完全な `payload_digest`・実行権限・stale 警告）を行うようにしました。
