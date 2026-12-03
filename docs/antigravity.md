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
Antigravity の標準ディレクトリ `~/.gemini/config/skills/<name>` へ symlink
します。CLI の `/skills` で読み込まれたパスを確認できます。Antigravity は
`SKILL.md` の `name` と `description` を読み、slash command も提供します。

symlink の配置先は `AGENTSTACK_GEMINI_SKILLS_DIR` で変更できます。標準の
探索先以外に置く場合は、配置先を Antigravity の探索用 manifest に追加します。
[Antigravity の探索ルール](https://antigravity.google/docs/customization-discovery?tab=cli)を参照してください。

個人用 `skills.json` の項目や `inherits` で読み込む manifest から、同名の
`delegate` や `log` が追加される場合があります。Google はスコープ間の優先順を
定めています。同じ個人スコープ内の探索元どうしの優先順は未規定です。
`/skills` で該当スキルを開いてパスを確認します。意図しない重複がある場合は、該当する
manifest 項目を `include_only` や `exclude` で絞るか、スキル名を変更します。
`/skills reload` で一覧を更新し、パスを再確認してください。

installer は既存の同名ファイルやディレクトリを保持します。uninstall は記録と
同一の同梱 skill への symlink を削除します。再インストール前の配置先も対象です。
旧形式の manifest にある、リンクの同一性を確認できない項目は保持します。

CLI の既定値を `AGENTSTACK_GEMINI_MODEL` / `AGENTSTACK_GEMINI_EFFORT` で明示すると、core installer が env.sh に保存し、再インストールでも引き継ぎます。
共有の effort に保存できるのは `low`、`medium`、`high` です。従来の `xhigh` が保存されている場合は、有効な値を指定するか、installer を `AGENTSTACK_GEMINI_EFFORT=` 付きで再実行してこの設定だけをクリアできます。空欄なら通常の CLI は既定の `high` を使います。`--reset-settings` は保存済みの既定値をまとめて初期化します。
起動コマンドで指定した有効な値は保存値より優先します。対応モデルで事前登録済み adapter に明示的に渡す `xhigh` は利用できます。

## 稼働中のターンへの入力証明

管理ランチャーは起動・終了時にペイン固有の `@orrery-agy-steer-state` を削除します。状態フックでも配送状態を確認できないときに削除します。ホストが受け付ける形式は `v1:<editor-pid>:<queue|send-immediately>:defaults:0:<expiry-unix-ms>` です。対象エディタが稼働していてキューが空であり、期限が最大 5 秒先であることを要求します。

公開されている [ステータスラインの入力](https://antigravity.google/docs/cli/statusline) からは稼働状態とキューの有無を確認できます。実効配送モードと送信キー割り当ては公開されていません。設定ファイルの値から証明を発行することはありません。この 2 点を確認できる入力源が得られるまで、Antigravity の Current turn 送信は利用できません。

<a id="dashboard-new-agent"></a>
## Dashboard の親なし起動で使う権限

Dashboard から親なしで起動する Antigravity は、既定で
`~/.gemini/antigravity-cli/settings.json` のモードと端末サンドボックス設定を
引き継ぎます。`enableTerminalSandbox` が未設定なら Antigravity の既定値が
使われます。ORRERY が追加で許可するのは、管理対象の ORRERY Mail・画面・
ブラウザーのツールだけです。ユーザーの `allow`・`deny`・`ask` は保持されます。

`scripts/install.sh --gemini-standalone-sandbox MODE` で Dashboard の親なし起動と
再開に使う端末サンドボックスを設定できます。

- `on` は `auto` モードで端末サンドボックスを有効にします。
- `off` は `accept-edits` モードで端末サンドボックスを無効にし、`command(*)` を追加で許可します。`AGENTSTACK_CHILD_SANDBOX=on` はこの指定より優先します。
- `inherit` は上書きをクリアし、Antigravity 自身の設定を使います。初回インストール時の既定値です。

installer はオプション、実行時の `AGENTSTACK_GEMINI_STANDALONE_SANDBOX`、既存の
`env.sh`、既定値の順に参照します。`AGENTSTACK_GEMINI_STANDALONE_SANDBOX=` で
この設定だけをクリアできます。`--reset-settings` は保存済みの設定をまとめて初期化します。
設定はインストール先の `env.sh` と Dashboard のサービス環境に保存され、再インストール、
更新、`agentctl.sh restart` で引き継がれます。
起動と再開の両方で、Dashboard プロセスの環境変数が優先され、空または
未設定の場合はインストール先の `env.sh` の `export` 設定を参照します。

このページは ORRERY の文書に移りました。[ORRERY でこのガイドを読む](https://github.com/gyroid-eth/orrery/blob/master/docs/antigravity.md)。

<a id="prerequisites"></a><a id="gemini-を使うための設定"></a><a id="usage-left-に利用枠を表示"></a><a id="top-level-launcher"></a>
<a id="reader"></a><a id="delegated-child"></a><a id="dashboard-controls"></a>
<a id="headless-permission-caveat"></a><a id="credential-boundary"></a><a id="design-boundary"></a><a id="measured-macos-e2e"></a>
