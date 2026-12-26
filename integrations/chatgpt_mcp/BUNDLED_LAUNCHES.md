# ChatGPT から起動を頼み、手元の端末で承認する

[English](BUNDLED_LAUNCHES.en.md)

ChatGPT が、運用者の登録した起動の名前と仕事の文を渡すと、アダプターは起動できるかを Dashboard に確かめ、依頼として手元の台帳に残します。このコンピューターの前の人が、端末で依頼の全文を読んで `y` と答えた時だけ、1体が起動します。ChatGPT の側に、承認や起動をする道具はありません。既定は OFF です。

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

- 名前は英小文字、数字、`-`、`_` で32字までで、英小文字か数字で始めます。`dir`、`provider`、`model` は必ず書きます。`worktree`、effort、道具、権限なども、ここで決めておけます。
- `dir` は、`AGENTSTACK_SPAWN_ROOTS` の中にある、リンクを含まない絶対パスにします。
- 次の4つは、登録に何と書いても変わりません。親なし（`standalone`）、許可されたフォルダーの中だけ（`require_spawn_root`）、確認か起動か（`dry_run`）、起動の完了を待たない事（`async`）です。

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

## 依頼する

1. `orrery_spawn_preview` に idempotency key、登録した名前、仕事の文を渡します。Dashboard の `dry_run` で確かめ、通った時だけ残します。断られた時は、理由のコードを返し、何も残しません。仕事の文は4000字までです。Dashboard が親なしのエージェントに渡す長さと同じで、長い文は切らずに断ります。見えない制御文字の一部（文字の並ぶ向きを変える物など）が混ざった文も断ります。
2. `orrery_spawn_status` に同じ key を渡すと、依頼の状態を返します。

| 状態 | 意味 |
| --- | --- |
| `previewed` | 承認を待っています。期限は10分です |
| `expired` | 承認されないまま期限が過ぎました。新しい key で頼み直します |
| `accepted` | 承認され、Dashboard が起動を受け付けました。`agent` が名前です。動いているかは `orrery_get_agent` で見ます |
| `refused` | 承認されましたが、Dashboard が断りました。`reason` が理由のコードです |
| `unknown` | 承認されましたが、送信の有無または結果が分かりません。もう一度は送りません |

ChatGPT が選べるのは、登録した名前と仕事の文だけです。ChatGPT に返すのは、名前、provider、model、仕事の文、期限と、上の表の物です。この2つの道具は、フォルダーの場所、ほかの設定、Dashboard のエラーの文を返しません。

承認を待てる依頼は20件までです。期限が切れた依頼は、次の依頼を残す時に、仕事の文も一緒に消します。消えた後に状態を聞くと、`not_found` になります。承認した依頼は消しません。

## 端末で承認する

アダプターと同じ環境変数を設定した端末で実行します。macOS、Linux、WSL2 で同じコマンドです。WSL2 の実機では、まだ試していません。

```sh
.venv/bin/python -m orrery_chatgpt_mcp.spawn_approve
```

待っている依頼が、古い順に1件ずつ出ます。登録した項目（フォルダー、モデル、道具、権限など）と、仕事の全文を読んでから答えます。`y` か `Y` のほかの答えでは起動しません。起動しなかった依頼は、期限まで残ります。

- 仕事の文は、画面のどの行にも、頭に `|` が付きます。長い行は、画面の幅で折り返します。`|` の無い行が、このコマンドの文です。
- 質問のすぐ上に、仕事の文の行数（`rows in the task`）が出ます。画面に入りきらない時は、上に戻って、頭から読んでください。頭まで戻れない時は、`y` と答えないでください。
- 依頼の時に断らない見えない制御用の文字（`U+200B`、向きの印の `U+200E` と `U+200F` など）は、`\u200b` のようにコードで出ます。組み合わせた絵文字の中には、`\u200d` が出る事があります。絵文字や漢字の形を選ぶ文字（異体字セレクター）などは、コードにせず、元の文のまま出します。
- 1つの依頼で起動するのは1回だけです。答えが届かなかった時は `unknown` と残し、もう一度は送りません。Dashboard の一覧で確かめてください。
- 端末で使います。入力や出力をパイプやファイルにした時は、起動せずに終わります。

**この承認が止めるのは、ChatGPT がこの道具で残した依頼だけです。** このコンピューターの中で動いているエージェントやプログラムは、今までどおり Dashboard の `/api/spawn` を直接呼べます。それを止める物ではありません。ChatGPT から Mail で頼まれたエージェントが、自分で別のエージェントを起動する時も同じです。
