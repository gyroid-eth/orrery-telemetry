### 別の機械の Mail と installer の取りこぼしを直す

- dashboard の相手機械設定で `cert_sha256` が書かれていて 64 桁の 16 進でない場合は、その相手機械を使わずに飛ばすようにしました。省略時はこれまでどおり証明書から fingerprint を作ります（`dashboard/server.py`）。
- 別の機械の会話では、`@` の無い Mail の相手をまず `名前@その機械` で解決し、`名前@手元の機械` は手元の agent として開きます（`dashboard/mobile/conversation.js`、`dashboard/mobile/mobile.js`）。
- network view の edge drawer は `名前@label` の形だけを追加で受け付け、手元の DB に残る別の機械の相手との Mail を双方向に返します。ほかの API の名前検査は変えていません（`dashboard/server.py`）。
- 別の機械の Reader では 16 MiB を超える PDF・動画を開けない制限を `docs/peer-mail.md` と `.en.md` に書きました。
- スマホの一覧で別の機械の Mail を押したときも relay を保ち、手元と別の機械のペアでは先頭がどちらの機械かで Forward/Reverse を切り替えます（`dashboard/mobile/mobile.js`）。
- installer は `uv` が PATH に無いとき `$HOME/.local/bin/uv` と `$HOME/.cargo/bin/uv` も探し、見つけた path を preflight と provisioning の両方で使います（`scripts/install.sh`）。
