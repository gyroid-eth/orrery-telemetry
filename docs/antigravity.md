# Google Antigravity / Gemini provider

<a id="gemini-consumer-terms"></a>
## Antigravity の規約と ORRERY の使い方

Antigravity の追加規約（第 6 条、2026-12-01 改訂）では、手を加えていない
Antigravity の harness を別の harness から道具やサブエージェントとして呼ぶこと、
CLI を headless で使うこと、MCP・skills・rules・hooks・plugins などの決められた口で
設定や拡張をすることが許されています。ORRERY はこの範囲だけを使います。

- Claude / Codex などの親から Gemini の子へ仕事を委任できます（`spawn_gemini_child.sh`、Dashboard の委任起動）。
- 親や他の agent からの Mail を Gemini の子へ渡せます。
- 利用枠は、手を加えていない `agy` を headless で呼んで読みます（`agy -p /usage`）。
- ORRERY は Antigravity の OAuth トークンを読んだり、runtime を改変・迂回したりしません。

禁止のまま: Antigravity の資格を公式 runtime の外の第三者のソフトで直接使うこと、
runtime を改変・迂回すること、harness をただのモデルの中継に使うこと、1 人分の契約を
複数人で分けること。違反は Antigravity の利用停止になり得ます。

出典: [Antigravity Additional Terms](https://antigravity.google/terms)（第 6 条） ·
[Antigravity FAQ](https://antigravity.google/docs/faq)

<a id="bundled-skills"></a>
## 同梱する skill

installer は同梱の `delegate` と `log` を `~/.agentstack/skills` から
`~/.gemini/config/skills/<name>` へ symlink します。置き場所は
`AGENTSTACK_GEMINI_SKILLS_DIR` で変更できます。既に同名の skill があれば
触りません。uninstall は `~/.agentstack/skills/<name>` を指す link を外し、
別の場所を指す同名の skill・directory・file は残します。
Antigravity は `SKILL.md` の `name` と `description` を読み、skill を slash
command としても表示します。

CLI の既定値を `AGENTSTACK_GEMINI_MODEL` / `AGENTSTACK_GEMINI_EFFORT` で明示すると、core installer が env.sh に保存し、再インストールでも引き継ぎます。
共有の effort に保存できるのは `low`、`medium`、`high` です。従来の `xhigh` が保存されている場合は、有効な値を指定するか、installer を `AGENTSTACK_GEMINI_EFFORT=` 付きで再実行してこの設定だけをクリアできます。空欄なら通常の CLI は既定の `high` を使います。`--reset-settings` は保存済みの既定値をまとめて初期化します。
起動コマンドで指定した有効な値は保存値より優先します。対応モデルで事前登録済み adapter に明示的に渡す `xhigh` は利用できます。

## 稼働中のターンへの入力証明

管理ランチャーは起動・終了時にペイン固有の `@orrery-agy-steer-state` を削除します。状態フックでも配送状態を確認できないときに削除します。ホストが受け付ける形式は `v1:<editor-pid>:<queue|send-immediately>:defaults:0:<expiry-unix-ms>` です。対象エディタが稼働していてキューが空であり、期限が最大 5 秒先であることを要求します。

公開されている [ステータスラインの入力](https://antigravity.google/docs/cli/statusline) からは稼働状態とキューの有無を確認できます。実効配送モードと送信キー割り当ては公開されていません。設定ファイルの値から証明を発行することはありません。この 2 点を確認できる入力源が得られるまで、Antigravity の Current turn 送信は利用できません。

このページは ORRERY の文書に移りました。[ORRERY でこのガイドを読む](https://github.com/gyroid-eth/orrery/blob/master/docs/antigravity.md)。

<a id="prerequisites"></a><a id="gemini-を使うための設定"></a><a id="usage-left-に利用枠を表示"></a><a id="top-level-launcher"></a>
<a id="reader"></a><a id="delegated-child"></a><a id="dashboard-new-agent"></a><a id="dashboard-controls"></a>
<a id="headless-permission-caveat"></a><a id="credential-boundary"></a><a id="design-boundary"></a><a id="measured-macos-e2e"></a>
