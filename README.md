# ORRERY Telemetry

[English](README.en.md)

ORRERY Telemetry は installer、agent の状態と履歴、ORRERY Mail を受け持ちます。
最初の導入と日常の操作は、ブラウザーの cockpit から始めます。[クイックスタートと使い方](https://github.com/gyroid-eth/orrery/blob/master/README.md#始める)

- [Telemetry 単体の導入と使い方](https://github.com/gyroid-eth/orrery/blob/master/docs/getting-started.md)
- [開発者向けの文書](docs/README.md) · [Dashboard API](docs/api.md)
- [開発と試験](CONTRIBUTING.md) · [変更履歴](CHANGELOG.md)
- [ライセンス](LICENSE) · [第三者コンポーネントと同梱 Mail の来歴](docs/third-party.md)

## Claude Code の context バーと USAGE

Claude Code の `statusLine` に同梱の helper を 1 行設定すると、ORRERY のダッシュボードとスマホの context バー、および USAGE の 5h・7d が表示されます。設定は任意です。

`~/.claude/settings.json` に次を足します。

```json
"statusLine": {"type": "command", "command": "python3 ~/.agentstack/dashboard/claude_quota_observe.py"}
```

install 先を変えた場合（`AGENTSTACK_HOME`）は、その install 先の `dashboard/claude_quota_observe.py` を指してください。Mac と WSL で同じ書き方です。自分の statusLine を既に使っている場合は、そのコマンドを `claude_quota_observe.py --exec` で包むと表示はそのまま残ります。会話の紐づけを確認できる場合、context バーは Claude の JSON から値を取得します。JSON の値を使えない場合は、ペインに `ctx: N% used` があればその値を使います。
