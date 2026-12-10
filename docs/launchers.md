# Launcher と identity

このページは ORRERY の文書に移りました。[ORRERY でこのガイドを読む](https://github.com/gyroid-eth/orrery/blob/master/docs/launchers.md)。

<a id="起動コマンド"></a><a id="起動-workspace-と-reservation-の保護範囲"></a><a id="codex-と-nodejs-の-path"></a><a id="tmux-session"></a>
<a id="科学者名"></a><a id="name-availability-と-fail-closed"></a><a id="identity-登録"></a><a id="registration-token"></a>
<a id="標準-spawn-の追加-harnessopt-in"></a><a id="以前の版で作った-claude-child-の移行140"></a><a id="mail-を復帰できない-claude-の会話再開"></a><a id="再登録"></a>
<a id="常駐-parentless-agent"></a><a id="claudecode-guard"></a><a id="dashboard-からの-claude-resume"></a><a id="子の-computer-use"></a>
<a id="codex-固有の起動"></a><a id="mail-watcher-と-repl-注入"></a><a id="skills2件と-file-reservation"></a><a id="delegate"></a>
<a id="log"></a><a id="hook-と-reservation-enforcement"></a><a id="関連文書"></a>

## WSL2 の子で ego lite を使う

WSL interop を有効にし、Windows に ego lite をインストールして起動します。Dashboard の設定（`dashboard/index.html`）で公開用またはログイン用のプロファイルを登録します。**New agent** または **Mobile** で **ego lite** とログインの有無を選びます。`POST /api/spawn` では `tools.browser_mode` に `"ego"` を指定し、`tools.browser_profile` または `tools.browser_auth` を渡します。子を起動する前に、選んだプロファイルが実行中のアプリにあることを確認します。

Desktop の **New agent** では、Codex と dsh は sandbox・承認設定にかかわらず ego lite を選択できます。Hermes は親を指定し、有効な端末 backend が `local`（`AGENTSTACK_CHILD_SANDBOX=off`、または親付きの `hermes_permission: "danger-full-access"`）の場合だけ選択できます。`workspace-write` では選択できません。Mobile はスタンドアロンで起動するため、WSL2 の Hermes で ego lite を使う場合は Desktop の **New agent** または API を利用してください。

WSL2 では次の legacy 管理起動で利用できます。管理外・fresh・global の起動では Windows shim を使えません。macOS ではネイティブの ego lite CLI を使用します。

| ハーネス | 必要な起動設定 | 管理再開 |
| --- | --- | --- |
| Claude Code | standalone、または `AGENTSTACK_CHILD_SANDBOX=off` の親付き子 | ego lite を使うには新規起動 |
| Codex | すべての `--sandbox`。Windows shim は起動時に選んだ interop socket を使う | 保存済みのプロファイルを再検証して使用 |
| dsh | すべての `dsh_approval_mode`（`danger-full-access` は不要） | 保存済みのプロファイルを再検証して使用 |
| Hermes | 親付きで、有効な端末 backend が `local`（`AGENTSTACK_CHILD_SANDBOX=off`、または親付きの `hermes_permission: "danger-full-access"`） | 保存済みのプロファイルを再検証して使用 |
| Antigravity | 管理された対話起動で端末 sandbox が無効。standalone では `AGENTSTACK_GEMINI_STANDALONE_SANDBOX=off` を明示し、子 sandbox も無効にする | 保存済みのプロファイルを再検証して使用 |

選択された子は、起動専用ディレクトリの `ego-browser` を使います。ファイルやスクリーンショットの保存先を指定するには、Linux 側のパスを `wslpath -w` で Windows のパスに変換してください。`path` を省略し、返された Windows のパスを `wslpath -u` で変換することもできます。生の `/tmp/...` や `/mnt/c/...` は `C:\tmp\...` や `C:\mnt\c\...` として解釈される場合があります。Windows では、CLI のバージョンと `nodejs` の出力が stderr に出ることがあります。

## Codex の予約 hook

管理された Codex CLI 起動では、optional ORRERY plugin が native `apply_patch` と対応する shell 書き込みの前にファイル予約を確認します。core と plugin を更新したら、人が Codex の `/hooks` で更新後の定義を確認して承認し、Codex を起動し直してください。[対象となる shell 操作と予約の扱い](hooks.md#管理された-codex-cli-の-shell-書き込み)を参照してください。

## `agent-start-gemini` の起動引数

`agent-start-gemini` は素の起動でも、管理対象の Mail ツール許可と `statusLine` を含む `--settings` を渡します（`~/.gemini/antigravity-cli/settings.json` を丸ごとは渡しません）。既定（`inherit`）では `--mode` を付けずに利用者の mode と端末 sandbox 設定を継承します。`--mode` を付けるのは `AGENTSTACK_GEMINI_STANDALONE_SANDBOX=off` を選んだときだけ（`--mode accept-edits` と `permissions.allow` の `command(*)`）で、`on` では `--sandbox` のみを渡します。`--dangerously-skip-permissions` は使わず、top-level の `agent-start-gemini` は `AGENTSTACK_CHILD_SANDBOX` を参照しません。[Antigravity の親なし起動権限](antigravity.md#dashboard-new-agent)も参照してください。
