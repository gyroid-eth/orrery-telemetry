### dashboard から再開した Codex の子が、名簿で gone のままになる不具合を直した

Codex の子を dashboard から再開すると、名簿では gone のままで、cockpit の Exit の対象にもなりませんでした。dashboard は tmux の session に入っている launch id で pane を Mail の登録に結び付けます。起動のときはこれを session に入れていましたが、再開のときは新しい launch id を shell の中にしか置いていなかったためです。

再開のときも、照合した pane の session に launch id を入れるようにしました。入れられなかったときは、再開だけを止めて理由を出します。そのほかの起動は、これまでどおり警告を出して続けます。再開の環境には、起動のときと同じく agent の名前と、子なら記録した親の名前も入れます。
