### dashboard の起動し直しでも Codex 子の設定 overlay を保つ

`agentctl.sh start`／`restart` が launchd の plist を描き直しても、
`AGENTSTACK_CODEX_CHILD_CONFIG_OVERLAY` が抜けなくなりました。同じ値を
systemd unit と背景起動の環境にも渡します。
