# 委任と child agent

このページは ORRERY の文書に移りました。[ORRERY でこのガイドを読む](https://github.com/gyroid-eth/orrery/blob/master/docs/delegation.md)。

Telemetry の `delegate` スキルは、すべてのハーネスで [`POST /api/spawn`](api.md#post-apispawn) を使います。親は起動前に `GET /api/spawn-names` で使える選択肢を確認し、Browser（`off`、`temporary`、`personal`、`ego`）と Computer use（`off`、`view`、`control`）を理由とともに記録します。ego lite を選ぶときはカタログのサインイン方式かプロフィールを指定します。必要な道具が使えない場合は Off を選び、カタログの理由を利用者と子に伝えます。別の許可済みの手段で確認できる場合はその手段を使い、確認できなかった項目は子の報告に記載します。

<a id="一言でいうと"></a><a id="違い"></a><a id="見分け方"></a><a id="なぜ黙って入れ替わるのか"></a>
<a id="codex-child-と-mcp-承認"></a><a id="worktree-の-codex-child-と-hook-の信頼"></a><a id="codex-child-の-mcp-を最小化する"></a><a id="途中で必要な-mcp-が増えたとき"></a>
<a id="claude-child-とブラウザ操作claude-in-chrome"></a><a id="claude-child-がタスクを受け取る仕組み"></a><a id="子に渡す道具を選ぶ--base----tools"></a><a id="dshhermes-の既定ブラウザ"></a>
<a id="mcp-tool-が承認の方針で拒否されたとき"></a><a id="分類表と読むだけ操作も"></a><a id="chrome-devtools-の分類codex-の---tools-browser"></a><a id="installer-の既定の道具"></a>
<a id="承認"></a><a id="写せる-server-と検査claude"></a><a id="止める条件fail-closed"></a><a id="wsl-の画面とwindows-のセッション"></a>
<a id="停止した子の道具を変更して-resume-する"></a><a id="記録と-resume"></a><a id="約束の水準"></a><a id="ブラウザと-computer-use-何が届くか人がやること"></a>
<a id="人がやること事前の設定と接続操作時の許可"></a><a id="使い分け"></a><a id="通知が会話に割り込むとき"></a><a id="関連"></a>
<a id="5-ハーネスの権限対応表"></a><a id="hermes--dsh-の子の-path"></a>

## Hermes の個人スキル

管理下の Hermes は子プロファイルの生成・再開時に一度、起動元の `HOME` 配下の `.hermes/skills` を調べます。子専用の `HERMES_HOME` は参照元にしません。子の `skills/` にある製品スキルが同名の個人スキルより優先されます。

`HOME`、`.hermes`、`skills` とその中身は実行ユーザーの所有で、グループや他のユーザーが書き込めない通常のディレクトリ・ファイルに限ります。リンクが含まれる場合や置き場がない場合は自動追加を見送ります。子の `config.yaml` の `skills.external_dirs` では `${HOME}/.hermes/skills` だけを自動で追加・削除します。別途指定した参照先はそのまま残り、この検査の対象外です。

WSL などで `umask 0002` を使うと、ディレクトリが `0775`、ファイルが `0664` になることがあります。その場合は `chmod -R go-w ~/.hermes/skills` でグループと他のユーザーの書き込み権限を外し、`$HOME` と `~/.hermes` の権限も別途確認してください。

<a id="personal-delegate"></a>
## 同名の個人スキルを使う場合

管理指示を更新した Claude Code、Codex、dsh、Hermes、Antigravity では、委任時にインストール先の `skills/delegate/SKILL.md` を先に読みます。同名の個人スキルを選択した場合だけ、そのファイルを確認します。Codex では `$delegate` または `/skills` を使います。

`agentstack-doctor` または `agentstack-delegate-skill audit` で現在の環境の候補を調べられます。Claude、Codex、Antigravity の設定先、dsh の個人スキル、環境変数で指定された dsh・Hermes のプロファイルが対象です。個別に確認するには、ハーネスが実際に選んだパスを指定します。

```sh
entry="$HOME/.claude/skills/delegate/SKILL.md"
agentstack-delegate-skill check "$entry"
agentstack-delegate-skill migrate "$entry"
agentstack-delegate-skill restore "$entry"
```

- `check` が終了値 3 を返すと、管理指示に従うエージェントはその委任を止めます。対象は `name: delegate` と説明を持ち、ORRERY のインストール先を示すパスで旧 `hooks/spawn_child.sh` を `--pre-registered`、`--embed-task`、`--task-file` のいずれかで直接呼び、正本や起動 API に誘導しないファイルです。読めない場合や選択先が不明な場合は製品手順を使います。診断は静的なため、間接呼び出しや独自の書式は見落とすことがあります。シェルの直接実行は制限しません。
- `migrate` は差分を表示し、`yes` で同意すると入口のディレクトリ全体をスキル探索先の隣の `.orrery-delegate-backups` に退避し、正本を案内するファイルを置きます。リンクの場合はリンクだけを移します。作業中は同期を一時停止してください。同じファイルシステム内での移動が必要です。
- 元に戻すときだけ `restore` を実行してください。現在の入口も別途保管します。元のリンク先に `SKILL.md` がなければ、現在の入口を動かさずに警告します。復元中に同期などで入口が再作成された場合は上書きせずに停止します。同期を止め、表示された `original`、`replaced` と新しい入口を確認してください。変更するコマンドは非対話では明示的な `--yes` が必要です。移行後はハーネスでスキルを再読み込みしてください。

外部同期で管理中の入口は移行せず、同期元の補足だけを `agentstack-delegate-skill supplement "$HOME/notes/delegate.md"` で登録できます。全ハーネス共通で、正本を読んだ後に指定ファイルの最新の内容を適用し、起動・連携には製品手順を使います。信頼するファイルを指定してください。`agentstack-delegate-skill clear` で登録を解除できます。自動修復や移行の再質問はしません。同期で旧手順が戻った場合は同期元を更新してください。
