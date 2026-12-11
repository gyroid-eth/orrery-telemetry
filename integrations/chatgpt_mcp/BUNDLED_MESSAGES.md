# 従来の ORRERY Mail に MCP から追加指示を送る

[English](BUNDLED_MESSAGES.en.md)

運用者が指定した1人に、本文を確認してから送るための手動起動アダプターです。既定の MCP は読み取り専用です。送信には、専用の登録と所有者資格、固定した Mail 接続、宛先 ID と期待名を列挙した v2 profile を用意します。[専用登録と profile の準備](../../docs/daemon-agents.md)

## 起動

管理する checkout のルートで、開発用 venv を使います。下のパスとポートを確認済みの値に置き換えてください。profile と接続記述子は所有者だけが読める実ファイル（0600）、state は送信用に新しく用意する専用ディレクトリ（0700）です。接続記述子には Mail の UUID、loopback URL、管理 socket、資格のディレクトリを指定します。専用登録を使うプロセスは1つだけ起動できます。

```sh
export PYTHONPATH="$PWD/integrations/chatgpt_mcp/src:$PWD/integrations/codex_app/src:$PWD/packages/agentstack_mail/src"
export ORRERY_MCP_MODE=legacy
export ORRERY_MCP_DAEMON_PROFILE=/absolute/private/daemon.json
export ORRERY_MCP_STATE_DIR=/absolute/private/mcp-send
export ORRERY_MCP_DASHBOARD_URL=http://127.0.0.1:8770
export ORRERY_MCP_PORT=8792
```

- **project scope** では `ORRERY_MCP_PROJECT_KEY` に profile と同じ project を設定します。Dashboard の project と照合し、Mail の UUID は専用接続と管理 socket で確認します。
- **instance scope** では `unset ORRERY_MCP_PROJECT_KEY` を実行します。profile の project には instance の接続記述子の `canonical_project_key` を使います。Dashboard が返す UUID も固定先と照合します。

```sh
ORRERY_MCP_ENABLE_MESSAGE=0 .venv/bin/python -m orrery_chatgpt_mcp pair --show-url
export ORRERY_MCP_ENABLE_MESSAGE=1
.venv/bin/python -m orrery_chatgpt_mcp.bundled_server check
.venv/bin/python -m orrery_chatgpt_mcp.bundled_server serve
```

`check` で意図した送信者・instance・許可先を確認します。専用 URL と Tunnel へのアクセスを持つクライアントには、許可先への送信権限が付与されます。URL と state は運用者の管理下に置きます。停止は Ctrl+C。読み取り専用に戻すには送信を停止し、`ORRERY_MCP_ENABLE_MESSAGE=0` で再起動します。

## 送信と結果

1. `orrery_message_preview` に idempotency key、固定 instance の ID、宛先 ID と期待名、件名と本文を渡します。表示された宛先・全文を確認します。有効期間は5分です。
2. `orrery_message_commit` に同じ key、preview ID、digest を渡します。アダプターは送信前に専用 SQLite 台帳に claim を保存します。runtime は宛先の ID と退役を再照合し、固定の送信者資格で1回だけ送ります。
3. `orrery_message_status` に同じ key を渡すと、台帳に保存した結果を返します。`accepted` は Mail の受理を表し、エージェントによる実行は未観測です。受理を確認できない timeout や中断は `unknown` になります。運用者が元の要求を確認するまで台帳を保持してください。同じ key の再 commit では再送しません。別の key の発行や台帳の削除は重複送信の原因になります。
