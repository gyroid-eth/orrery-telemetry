### WSL の ego lite の起動条件と Cua Driver の理由表示を修正

Codex と dsh の sandbox・承認設定を ego lite の利用条件から外し、既定の `workspace-write` でも選択できるようにします。Hermes は親付きで管理されたローカル端末を使う場合だけ許可し、Desktop の catalog と `POST /api/spawn` の条件をそろえます。

WSL の interop socket は、画面を使う起動では Windows の Session 0 を避けて利用者の desktop のセッションを選びます。選べないときは、desktop の terminal から WSL を開くよう理由を表示します。

Windows の Cua Driver が「daemon は動いているが答えない」場合は、起動していない場合と区別し、`cua-driver stop` の後に `cua-driver autostart kick` を実行するよう案内します。driver の失敗は覚え続けず、次の catalog 表示で再確認します。WSL のトラブルシューティング（日英）にも同じ手順を追加します。

WSL の Temporary Chrome は、子の環境に `DISPLAY` も `WAYLAND_DISPLAY` も無いとき `--headless` で起動し、画面の無い service 起動でも使えるようにします。
