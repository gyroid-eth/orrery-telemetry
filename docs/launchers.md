# Launcher と identity

このページは ORRERY の文書に移りました。[ORRERY でこのガイドを読む](https://github.com/gyroid-eth/orrery/blob/master/docs/launchers.md)。

<a id="起動コマンド"></a><a id="起動-workspace-と-reservation-の保護範囲"></a><a id="codex-と-nodejs-の-path"></a><a id="tmux-session"></a>
<a id="科学者名"></a><a id="name-availability-と-fail-closed"></a><a id="identity-登録"></a><a id="registration-token"></a>
<a id="標準-spawn-の追加-harnessopt-in"></a><a id="以前の版で作った-claude-child-の移行140"></a><a id="mail-を復帰できない-claude-の会話再開"></a><a id="再登録"></a>
<a id="常駐-parentless-agent"></a><a id="claudecode-guard"></a><a id="dashboard-からの-claude-resume"></a><a id="子の-computer-use"></a>
<a id="codex-固有の起動"></a><a id="mail-watcher-と-repl-注入"></a><a id="skills2件と-file-reservation"></a><a id="delegate"></a>
<a id="log"></a><a id="hook-と-reservation-enforcement"></a><a id="関連文書"></a>

## Codex の予約 hook

管理された Codex CLI 起動では、optional ORRERY plugin が native `apply_patch` と対応する shell 書き込みの前にファイル予約を確認します。core と plugin を更新したら、人が Codex の `/hooks` で更新後の定義を確認して承認し、Codex を起動し直してください。[対象となる shell 操作と予約の扱い](hooks.md#管理された-codex-cli-の-shell-書き込み)を参照してください。
