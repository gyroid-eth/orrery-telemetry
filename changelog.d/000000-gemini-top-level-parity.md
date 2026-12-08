### Antigravity の top-level を Claude と同じ統括の入り口に

`agent-start-gemini` は、素の起動でも New agent の親なし起動と同じ `--settings`（管理対象の ORRERY Mail tool の許可と statusLine）を渡し、`AGENTSTACK_GEMINI_INTERACTIVE=1` で起動します。`--mode accept-edits` と `command(*)` は端末 sandbox の off を選んだときだけ、`on` は `--sandbox` のみです。`AGENTSTACK_CHILD_SANDBOX` は top-level では見ません。`~/.gemini/antigravity-cli/settings.json` は丸ごと渡さず、Antigravity 自身に読ませます。

New agent の Hermes には権限の選択（Use setting / Workspace / Full access）を追加し、未指定なら従来どおり `AGENTSTACK_CHILD_SANDBOX` に従います。選んだ Workspace / Full access は保存し、resume でも維持します。fresh ではこの選択肢を拒否し、画面も Fresh では隠します。dsh と Hermes の子の PATH にはインストール先の `bin` を前置し、`agentstack-protected-roots` などを Claude / Codex と同じように使えるようにしました。tmux 外の起動で settings を含むコマンドが壊れないよう、生成する INNER の引用も直しています。`delegate` skill の待ち方と予約 tool 名も 5 harness 向けに直しています。
