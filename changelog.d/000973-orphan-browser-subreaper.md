### Linux／WSL で孤児になった自動化ブラウザを閉じる

Linux／WSL では、持ち主の終了を確認できると、Dashboard と同じ UID の `systemd --user` に引き取られた自動化ブラウザも閉じられます。
