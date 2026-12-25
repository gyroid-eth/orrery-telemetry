# 登録した起動を MCP から確かめて、依頼として残す

[English](BUNDLED_LAUNCHES.en.md)

ChatGPT が、運用者の登録した起動の名前と仕事の文を渡すと、アダプターは起動できるかを Dashboard に確かめ、依頼として手元の台帳に残します。既定は OFF です。**この版では、残した依頼は10分で期限切れになるだけです。ここの道具では、エージェントを起動できません。**

## 起動を登録する

所有者だけが読める実ファイル（0600）に、名前ごとに [`POST /api/spawn` の項目](../../docs/api.md#post-apispawn)を書きます。

```json
{
  "kind": "orrery-mcp-spawn-v1",
  "launches": {
    "review": {
      "dir": "/absolute/path/to/project",
      "provider": "claude",
      "model": "claude-sonnet-5-5",
      "worktree": true
    }
  }
}
```

- 名前は英小文字、数字、`-`、`_` で32字までです。`dir`、`provider`、`model` は必ず書きます。`worktree`、effort、道具、権限なども、ここで決めておけます。
- `dir` は、`AGENTSTACK_SPAWN_ROOTS` の中にある、リンクを含まない絶対パスにします。
- 親なし、許可されたフォルダーの中だけ、確認だけ、の3つは固定です。`standalone`、`require_spawn_root`、`dry_run` を書いても変わりません。

登録を変えたら、アダプターを起動し直します。前の登録で残した依頼は使えなくなります。

## アダプターを起動する

管理する checkout のルートで、開発用 venv を使います。下のパスとポートを確認済みの値に置き換えてください。state は、専用に用意するディレクトリ（0700）です。

```sh
export PYTHONPATH="$PWD/integrations/chatgpt_mcp/src"
export ORRERY_MCP_MODE=legacy
export ORRERY_MCP_SPAWN_PROFILE=/absolute/private/launches.json
export ORRERY_MCP_STATE_DIR=/absolute/private/mcp-launch
export ORRERY_MCP_DASHBOARD_URL=http://127.0.0.1:8770
export ORRERY_MCP_PORT=8792
ORRERY_MCP_ENABLE_SPAWN=0 .venv/bin/python -m orrery_chatgpt_mcp pair --show-url
export ORRERY_MCP_ENABLE_SPAWN=1
.venv/bin/python -m orrery_chatgpt_mcp.bundled_server check
.venv/bin/python -m orrery_chatgpt_mcp.bundled_server serve
```

project scope では、`ORRERY_MCP_PROJECT_KEY` に Dashboard の project も設定します。`check` の `spawn_authority` で、登録した名前とモデルを確かめます。停止は Ctrl+C です。

[Mail の送信](BUNDLED_MESSAGES.md)とは別のスイッチです。片方だけでも、両方でも使えます。両方使う時は、送信の手順の `PYTHONPATH` と profile も設定し、`pair` は両方のスイッチを 0 にして実行します。

## 依頼と結果

1. `orrery_spawn_preview` に idempotency key、登録した名前、仕事の文を渡します。Dashboard の `dry_run` で確かめ、通った時だけ残します。断られた時は、理由のコードを返し、何も残しません。仕事の文は4000字までです。Dashboard が親なしのエージェントに渡す長さと同じで、長い文は切らずに断ります。見えない制御文字や、文字の並ぶ向きを変える制御文字が混ざった文も断ります。
2. `orrery_spawn_status` に同じ key を渡すと、有効（`previewed`）か期限切れ（`expired`）かを返します。切れた後は、新しい key で頼み直します。

ChatGPT が選べるのは、登録した名前と仕事の文だけです。ChatGPT に返すのは、名前、provider、model、仕事の文、状態、期限です。フォルダーの場所、ほかの設定、Dashboard のエラーの文は返しません。
