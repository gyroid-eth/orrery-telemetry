# Launcher と identity

このページは ORRERY の文書に移りました。[ORRERY でこのガイドを読む](https://github.com/gyroid-eth/orrery/blob/master/docs/launchers.md)。

<a id="起動コマンド"></a><a id="起動-workspace-と-reservation-の保護範囲"></a><a id="codex-と-nodejs-の-path"></a><a id="tmux-session"></a>
<a id="科学者名"></a><a id="name-availability-と-fail-closed"></a><a id="identity-登録"></a><a id="registration-token"></a>
<a id="標準-spawn-の追加-harnessopt-in"></a><a id="以前の版で作った-claude-child-の移行140"></a><a id="mail-を復帰できない-claude-の会話再開"></a><a id="再登録"></a>
<a id="常駐-parentless-agent"></a><a id="claudecode-guard"></a><a id="dashboard-からの-claude-resume"></a><a id="子の-computer-use"></a>
<a id="codex-固有の起動"></a><a id="mail-watcher-と-repl-注入"></a><a id="skills2件と-file-reservation"></a><a id="delegate"></a>
<a id="log"></a><a id="hook-と-reservation-enforcement"></a><a id="関連文書"></a>

## WSL2 の子で ego lite を使う

WSL interop を有効にし、Windows に ego lite をインストールして起動します。Dashboard の設定（`dashboard/index.html`）で公開用またはログイン用のプロファイルを登録します。**New agent** または **Mobile** で **ego lite** とログインの有無を選びます。`POST /api/spawn` では `tools.browser_mode` に `"ego"` を指定し、`tools.browser_profile` または `tools.browser_auth` を渡します。Claude Code を起動する前に、選んだプロファイルが実行中のアプリにあることを確認します。

WSL2 の legacy モードでは、standalone の Claude Code エージェントと、`AGENTSTACK_CHILD_SANDBOX=off` の親付き Claude Code 子を新規起動するときに利用できます。再開・再起動、fresh／global モード、Codex・dsh・Hermes・Antigravity では、WSL2 の ego lite を利用できません。macOS ではネイティブの ego lite CLI を使用します。

選択された Claude 子は、起動専用ディレクトリの `ego-browser` を使います。ファイルやスクリーンショットの保存先を指定するには、Linux 側のパスを `wslpath -w` で Windows のパスに変換してください。`path` を省略し、返された Windows のパスを `wslpath -u` で変換することもできます。生の `/tmp/...` や `/mnt/c/...` は `C:\tmp\...` や `C:\mnt\c\...` として解釈される場合があります。Windows では、CLI のバージョンと `nodejs` の出力が stderr に出ることがあります。

## Codex の予約 hook

管理された Codex CLI 起動では、optional ORRERY plugin が native `apply_patch` と対応する shell 書き込みの前にファイル予約を確認します。core と plugin を更新したら、人が Codex の `/hooks` で更新後の定義を確認して承認し、Codex を起動し直してください。[対象となる shell 操作と予約の扱い](hooks.md#管理された-codex-cli-の-shell-書き込み)を参照してください。
