### ORRERY Mail の移行前点検と起動待ち・signal 権限・tmux 指定を直す

`agentstack-scope-migrate plan` と `install.sh --dry-run` の読み取り点検を広げ、管理ソケットの一部破損や `LC_ALL=C` の影響を「対象なし」と誤認しないようにしました。あわせて、実行時の次の不具合を直しました。

- launchd の `bootout` 後に同じ GUI ドメインを実測し、`UNLOADED` / `TIMEOUT` / `UNOBSERVABLE` の 3 値で待つようにしました。未解除・観測不能のまま `bootstrap` や `nohup` へ進まず、二重監督を防ぎます。
- ORRERY Mail の起動境界に `umask 077` を固定し、`signals` は検証済みの親ディレクトリからの相対作成で `0700`、signal ファイルは `0600` にしました。
- tmux 3.6 以降でペインを指定するときの `=セッション名:` 形式に修正しました。
