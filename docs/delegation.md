# 委任と child agent

このページは ORRERY の文書に移りました。[ORRERY でこのガイドを読む](https://github.com/gyroid-eth/orrery/blob/master/docs/delegation.md)。

Gemini の子への委任は、手を加えていない Antigravity CLI を呼ぶ形で行えます。規約の範囲は [Antigravity の注意](antigravity.md#gemini-consumer-terms)を参照してください。

<a id="一言でいうと"></a><a id="違い"></a><a id="見分け方"></a><a id="なぜ黙って入れ替わるのか"></a>
<a id="codex-child-と-mcp-承認"></a><a id="worktree-の-codex-child-と-hook-の信頼"></a><a id="codex-child-の-mcp-を最小化する"></a><a id="途中で必要な-mcp-が増えたとき"></a>
<a id="claude-child-とブラウザ操作claude-in-chrome"></a><a id="claude-child-がタスクを受け取る仕組み"></a><a id="子に渡す道具を選ぶ--base----tools"></a><a id="dshhermes-の既定ブラウザ"></a>
<a id="mcp-tool-が承認の方針で拒否されたとき"></a><a id="分類表と読むだけ操作も"></a><a id="chrome-devtools-の分類codex-の---tools-browser"></a><a id="installer-の既定の道具"></a>
<a id="承認"></a><a id="写せる-server-と検査claude"></a><a id="止める条件fail-closed"></a><a id="wsl-の画面とwindows-のセッション"></a>
<a id="停止した子の道具を変更して-resume-する"></a><a id="記録と-resume"></a><a id="約束の水準"></a><a id="ブラウザと-computer-use-何が届くか人がやること"></a>
<a id="人がやること事前の設定と接続操作時の許可"></a><a id="使い分け"></a><a id="通知が会話に割り込むとき"></a><a id="関連"></a>

## 5 ハーネスの権限対応表

| 選択 | Claude top-level | Codex top-level | dsh | Hermes | Gemini 親なし（top-level / New agent） |
| --- | --- | --- | --- | --- | --- |
| 何も選ばない既定 | `claude`（追加 flag なし。`~/.claude` の設定） | `--sandbox workspace-write --ask-for-approval on-request` | `workspace-write`（既定） | `AGENTSTACK_CHILD_SANDBOX` に従う（既定 off = local terminal）。UI は「Use setting」 | `agy --settings`（利用者の `permissions` と `enableTerminalSandbox` に、管理の Mail 等の allow と `statusLine` を足す。`--mode` なし、`settings.json` の mode を継承。`settings.json` の残りは渡さない） |
| Workspace / 承認あり | child: `--settings {"sandbox":{"enabled":true}}`、top-level は設定依存 | 既定と同じ | `workspace-write` | `hermes_permission=workspace-write` → `child_sandbox=true`（Hermes の workspace terminal backend）。resume も保存値を維持 | top-level: `--sandbox` のみ（`AGENTSTACK_GEMINI_STANDALONE_SANDBOX=on`、`--mode` なし）。Dashboard 親なし: `auto` モードで `--sandbox` |
| Sandbox off（既存の選択） | child: sandbox 無効。top-level は設定依存 | `--sandbox danger-full-access --ask-for-approval never`（child の off） | `danger-full-access` | `hermes_permission=danger-full-access` → `child_sandbox=false`、`terminal.backend=local`、`TERMINAL_ENV=local` | `--mode accept-edits` + `permissions.allow` に `command(*)`（`AGENTSTACK_GEMINI_STANDALONE_SANDBOX=off`）。`--dangerously-skip-permissions` は使わない |
| Browser off / temporary / personal | `--chrome` / `--no-chrome` / 選択した MCP | `chrome-devtools` MCP | `tools` の選択 | `tools` の選択 | `browser_mode` + `mcp(chrome-devtools/...)` の許可 |
| Computer use off / view / control | `orrery-screen`（macOS は cua-driver） | `orrery-screen` | `orrery-screen` | `orrery-screen` | `orrery-screen` |

- New agent の親なし Gemini では `AGENTSTACK_CHILD_SANDBOX=on` が `AGENTSTACK_GEMINI_STANDALONE_SANDBOX=off` より優先します。シェルの top-level `agent-start-gemini` は `AGENTSTACK_CHILD_SANDBOX` を参照しません。
- 表の Gemini の列は親なしの起動です。Gemini の子は、`AGENTSTACK_CHILD_SANDBOX` が off（既定）なら `--mode accept-edits` と `command(*)`、on なら `--mode auto --sandbox` で起動します。
- Antigravity（`agy`）は、道具の範囲を絞っても全部を一覧に出します。ORRERY は許可を足すだけで隠せないため、自動承認しない 5 つも見えますが、呼ぶときは agy の権限の確認に従います。Claude は `--disallowed-tools`、Codex は `enabled_tools` で隠します。
- fresh モードでは `hermes_permission` を `FRESH_SPAWN_FIELDS_INVALID` で拒否し、UI でも選択肢を隠します。

## Hermes / dsh の子の `PATH`

dsh と Hermes の管理起動・再開では、子プロセスの `PATH` の先頭に `<install>/bin`（`~/.agentstack/bin` など）を前置します。`agentstack-protected-roots` や `agentstack-await-reply` などの同梱コマンドをそのまま呼び出せます。
