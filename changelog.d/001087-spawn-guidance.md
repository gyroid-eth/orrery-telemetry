### New agent の起動設定を直す手掛かりを表示

起動先の作業場所、モデル、ego lite、親や依頼文の指定で拒否された場合に画面と API に修正方法を表示します。従来の API で未知の項目を送ると綴りが近い候補だけを案内します。

ego lite でログイン用プロファイルが複数あり選択が必要な場合、API の `error` は `ego_profile_required:` に続く説明を `tools.browser_profile` での指定方法に変更しました。
