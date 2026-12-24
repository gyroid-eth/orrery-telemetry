### ChatGPT・OpenAI dots・Meta Muse の入口を、PC と一緒に自動で起動できます

手で動かしている入口を、`python3 -m orrery_chatgpt_mcp.autostart on dot`（ChatGPT の読み取り・送信アダプターは `on chatgpt`）の 1 回で、ログインしたら自動で起動するサービスにできます。止めて外すのは `off`、状態は `status` です。macOS は launchd、Linux と WSL2 は systemd を使います。実行しなければ、process も設定も増えません。

- ログイン直後で Dashboard の応答が遅い時は、失敗にせず待ちます。
- 異常終了すると起き直し、失敗が続くと止まるか間隔が空きます。手で起動した入口が動いていれば、二重に起動しません。
- `status` は動いている入口に聞くので、固まった時や、別のプログラムが port を使っている時も、異常と分かります。
- 公開トンネルは起動せず、送信の許可も変えません。秘密の値は unit や plist に書きません。
- telemetry を uninstall すると、このサービスも外れます。

[使い方](../docs/muse-connector.md#pc-と一緒に自動で起動するmacoslinuxwsl2)
