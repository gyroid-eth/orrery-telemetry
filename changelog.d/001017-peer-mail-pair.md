### 2 台のコンピューターを `pair` と `join` でつなぐ

`agentstack-peer-mail pair --label <名前>` が証明書と設定を用意して 1 行のつなぐコードを出し、相手のコンピューターで `join '<コード>'` を実行すると、相手を登録して ORRERY Mail を再起動し、届くことを確かめます。証明書や `peer-mail.json` を手で書く必要はなくなりました。期限が近い証明書は同じ `pair` で作り直せます。installer が `~/.agentstack/bin/agentstack-peer-mail` を置きます。隔離検証ハーネスのサーバーは、稼働中の dashboard ではなく自分専用の URL を読むようになりました。[Peer Mail](../docs/peer-mail.md#connect)
