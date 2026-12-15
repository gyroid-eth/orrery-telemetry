### 他のエージェントへの配送を止めずに OpenAI dot へ着信を通知

OpenAI dot の常駐アダプター `dot_server` に、`ORRERY_DOT_RUNTIME_DIR` を指定したときだけ有効になる受信口 `orrery-event-sink-v1` を追加しました。`mail-watcher` が `agentstack-persistent-deliver` 経由で通知すると、アダプターは着信 ID を即座に永続化して応答し、ローカルの受信箱の同期、受領確認（ACK）、MCP Events の webhook 配送を非同期で進めます。自動通知の webhook には送り主や件名などのメタデータだけを送り、本文は含めません。未設定時の動作や従来の headless・tmux 配送は変わりません。停止・異常終了後もマニフェストを残し、配送側が終了コード 20 を返すことで同名の tmux セッションへの誤送信を防ぎます。同期のたびに `runtime.verify` で権限を再確認し、名前単位の排他ロックで二重起動を防ぎます。終了時には、自分が作成したソケットとデバイス番号・inode が一致する場合だけ削除します。
