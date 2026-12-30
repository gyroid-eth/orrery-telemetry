# Launcher と identity

このページは ORRERY の文書に移りました。[ORRERY でこのガイドを読む](https://github.com/gyroid-eth/orrery/blob/master/docs/launchers.md)。

<a id="起動コマンド"></a><a id="起動-workspace-と-reservation-の保護範囲"></a><a id="codex-と-nodejs-の-path"></a><a id="tmux-session"></a>
<a id="科学者名"></a><a id="name-availability-と-fail-closed"></a><a id="identity-登録"></a><a id="registration-token"></a>
<a id="標準-spawn-の追加-harnessopt-in"></a><a id="以前の版で作った-claude-child-の移行140"></a><a id="mail-を復帰できない-claude-の会話再開"></a><a id="再登録"></a>
<a id="常駐-parentless-agent"></a><a id="claudecode-guard"></a><a id="dashboard-からの-claude-resume"></a><a id="子の-computer-use"></a>
<a id="codex-固有の起動"></a><a id="mail-watcher-と-repl-注入"></a><a id="skills2件と-file-reservation"></a><a id="delegate"></a>
<a id="log"></a><a id="hook-と-reservation-enforcement"></a><a id="関連文書"></a>
<a id="wsl2-の子で-ego-lite-を使う"></a><a id="codex-の予約-hook"></a><a id="agent-start-gemini-の起動引数"></a>

### WSL2 での Claude Code の管理再開

管理再開では保存した ego lite プロファイルを使います。Windows 連携とプロファイルを確認できない場合や、親のいる子でサンドボックスが有効な場合は再開を止めます。ブラウザーが不要なら、ブラウザーを Off にして再開できます。会話のみの再開では ego lite を使えません。
