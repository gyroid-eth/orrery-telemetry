# 委任と child agent

このページは ORRERY の文書に移りました。[ORRERY でこのガイドを読む](https://github.com/gyroid-eth/orrery/blob/master/docs/delegation.md)。

Telemetry の `delegate` スキルは、すべてのハーネスで [`POST /api/spawn`](api.md#post-apispawn) を使います。親は起動前に `GET /api/spawn-names` で使える選択肢を確認し、Browser（`off`、`temporary`、`personal`、`ego`）と Computer use（`off`、`view`、`control`）を理由とともに記録します。ego lite を選ぶときはカタログのサインイン方式かプロフィールを指定します。必要な道具が使えない場合は Off を選び、カタログの理由を利用者と子に伝えます。別の許可済みの手段で確認できる場合はその手段を使い、確認できなかった項目は子の報告に記載します。

<a id="一言でいうと"></a><a id="違い"></a><a id="見分け方"></a><a id="なぜ黙って入れ替わるのか"></a>
<a id="codex-child-と-mcp-承認"></a><a id="worktree-の-codex-child-と-hook-の信頼"></a><a id="codex-child-の-mcp-を最小化する"></a><a id="途中で必要な-mcp-が増えたとき"></a>
<a id="claude-child-とブラウザ操作claude-in-chrome"></a><a id="claude-child-がタスクを受け取る仕組み"></a><a id="子に渡す道具を選ぶ--base----tools"></a><a id="dshhermes-の既定ブラウザ"></a>
<a id="mcp-tool-が承認の方針で拒否されたとき"></a><a id="分類表と読むだけ操作も"></a><a id="chrome-devtools-の分類codex-の---tools-browser"></a><a id="installer-の既定の道具"></a>
<a id="承認"></a><a id="写せる-server-と検査claude"></a><a id="止める条件fail-closed"></a><a id="wsl-の画面とwindows-のセッション"></a>
<a id="停止した子の道具を変更して-resume-する"></a><a id="記録と-resume"></a><a id="約束の水準"></a><a id="ブラウザと-computer-use-何が届くか人がやること"></a>
<a id="人がやること事前の設定と接続操作時の許可"></a><a id="使い分け"></a><a id="通知が会話に割り込むとき"></a><a id="関連"></a>
<a id="5-ハーネスの権限対応表"></a><a id="hermes--dsh-の子の-path"></a>
