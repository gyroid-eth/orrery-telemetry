### Claude Code の statusLine helper が context 使用率も表示

同梱の `claude_quota_observe.py` を statusLine に設定すると、`ctx: N% used` を表示し、cockpit とスマホの context バーが出るようになりました。`--exec` で自分の statusLine を包む場合の出力は変わりません。詳細は ORRERY の `docs/dashboard.md` を参照してください。
