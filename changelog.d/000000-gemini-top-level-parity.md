### Antigravity の top-level を Claude と同じ統括の入り口に

`agent-start-gemini` は、素の起動でも New agent の親なし起動と同じ `--settings`（管理対象の ORRERY Mail tool の許可と statusLine）を渡し、`AGENTSTACK_GEMINI_INTERACTIVE=1` で起動します。`--mode` と `command(*)` は端末 sandbox を明示したときだけです。`~/.gemini/antigravity-cli/settings.json` は丸ごと渡さず、Antigravity 自身に読ませます。

New agent の Hermes には権限の選択（Use setting / Workspace / Full access）を追加し、未指定なら従来どおり `AGENTSTACK_CHILD_SANDBOX` に従います。dsh と Hermes の子の PATH にはインストール先の `bin` を前置し、`agentstack-protected-roots` などを Claude / Codex と同じように使えるようにしました。`delegate` skill の待ち方と予約 tool 名も 5 harness 向けに直しています。
