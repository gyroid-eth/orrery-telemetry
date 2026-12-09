### Gemini も Claude・Codex と同じ管理指示と Mail 設定を使う

tier1 install は `agentstack-gemini-setup` で `~/.gemini/config/mcp_config.json` の
`orrery-mail`、利用者 hook、共通の管理指示 `~/.gemini/config/AGENTS.md` を設定します。
Claude と Gemini の両方が未設定なら Claude の MCP 登録の 1 回の承認で両方に適用し、
Gemini だけ未設定なら Gemini の承認を求めます。設定済みの Gemini は承認なしで更新します。
別の `--configure-mcp` は要りません。
指示 block は project scope でも書き、cutover で instance scope に変わったときは
既知の block を置き換えます。中身は Claude・Codex と同じ共通指示で、子の Gemini も
この全体 file から読むため、workspace の rule には重ねません。

install 後の案内、`agentstack-doctor`、子の起動は同じ block を確認します。空の
`mcp_config.json` でも設定でき、他の server と top-level key は保ち、uninstall は
管理分だけを消します。

`codex/AGENTS.md` の `delegate` の説明は harness 共通にし、`$delegate` などの
Codex だけの書き方は Codex の節へ移しました。更新前の template は
`instruction_templates.json` に残すため、既存の管理 block は編集扱いにならず
legacy として更新できます。
