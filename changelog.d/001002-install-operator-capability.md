### 新規 install で operator capability を作成

新しい機械で Computer use の子が「computer use の権限を照会できません。」で失敗する問題を修正しました。`scripts/install.sh` が install root と `runtime` を自分が所有していれば 0700 にそろえ、`runtime/http-operator.json` が無ければ `agentstack-http-operator configure` を 1 回だけ実行して 0600 で作成します。既存の capability は変更しません。作成できなかった場合も install は止めず、理由と手で打つコマンドを 1 行出します。

`agentstack-http-operator configure` は install root の権限で断るとき、traceback ではなく `chmod 700 <path>` してから再実行する案内を 1 行出して非 0 で終了します。
