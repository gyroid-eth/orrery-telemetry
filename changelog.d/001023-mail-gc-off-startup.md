### Mail の起動が archive の GC を待たなくなりました

- 起動時の lock 回復から `git gc --auto` を外し、port を開いた後に background で実行するようにしました。Mail の稼働中は 24 時間ごとに再確認します。
- 大きな repack が走っても、Mail の起動・応答・終了は待たされません。
