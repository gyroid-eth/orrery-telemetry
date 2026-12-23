# トラブルシューティング

このページは ORRERY の文書に移りました。[ORRERY でこのガイドを読む](https://github.com/gyroid-eth/orrery/blob/master/docs/telemetry-troubleshooting.md)。

<a id="バグを報告するとき"></a><a id="mcp-tool-call-requires-approval-but-approval-policy-is-never"></a><a id="mail-の-fixture-digest-mismatch"></a><a id="windows-mail-archive-の-max_path-超過"></a>
<a id="not-configured"></a><a id="output-が空または-link-にならない"></a><a id="launchd-が起動しない"></a><a id="linux--wsl-で-service-がない"></a>
<a id="wsl2-で-ubuntu-の窓を閉じたとき"></a><a id="macos-で-eperm"></a><a id="codex-に通知-text-は入るが送信されない"></a><a id="mail-watcher-が-yellow--red"></a>
<a id="dashboard-spawn-がすぐ消える"></a><a id="claude-の子が起動の途中で止まるreadiness"></a><a id="codex-の子の最初の-task-が始まったか分からない"></a><a id="spawn-名が拒否される"></a>
<a id="要求した名前と違う名前で登録される"></a><a id="別名で登録されたときに何が起きるか"></a><a id="registration--inbox-の認証に失敗する"></a><a id="常駐-claude-channels-が-config-検査で停止する"></a>
<a id="hook-が-agent-not-registered-で-block-する"></a><a id="最初の-editwritebash-が-block-されるlauncher-を経由しない-client--service-停止中"></a><a id="service-が応答していない場合"></a><a id="service-が応答している場合"></a>
<a id="installer-を再実行したら外したはずの-hook-が戻ってきた"></a><a id="hook-が-file-reservation-required-で-block-する"></a><a id="spawned-child-が自分の-inbox-を読めない"></a><a id="codex-app-bridge--cold-wake-が動かない"></a>
<a id="dashboard-に-agent-が二重表示される"></a><a id="history-が見つからない"></a><a id="pc-の再起動強制終了の後に-resume-が拒否される"></a><a id="terminal-が開かない"></a>
<a id="tmux-の-scrollback-が使えない"></a><a id="uninstall-が止まる"></a><a id="関連文書"></a><a id="nvm-の-codex-で-node-が見つからない"></a><a id="wsl-で起動画面の画面操作が-off-のまま"></a>

## WSL で起動画面の画面操作が Off のまま

cockpit の起動画面（New Agent）の画面操作（View / Control）が Off のままになるのは、次の 2 つのどちらかです。利用者の desktop のセッションで動く socket を dashboard が選べないとき、起動画面にその理由が出ます。

**原因**

- **WSL に Windows の service や SSH 経由で入った。** WSL から起こす Windows の process は Session 0（画面なし）で動き、画面操作と Windows 側のブラウザーが使えません。
- **Windows の Cua Driver の daemon が固まっている。** `cua-driver.exe status` が「daemon is running」と出ても、画面操作が返らないことがあります。

**利用者がやること**

1. Windows の desktop から WSL の terminal を 1 つ開きます（service や SSH の接続だけでは画面は使えません）。
2. 開いた terminal で `cua-driver.exe status` を確認します。
3. daemon が固まっていれば、desktop の terminal から `cua-driver stop` を実行し、その後 daemon を起こし直します（`cua-driver autostart kick` など）。
