# Dashboard

このページは ORRERY の文書に移りました。[ORRERY でこのガイドを読む](https://github.com/gyroid-eth/orrery/blob/master/docs/dashboard.md)。

<a id="やりたいことから探す"></a><a id="deck"></a><a id="人の操作待ちを親へ通知legacy"></a><a id="provider-停止の自動通知legacy"></a>
<a id="カードを上から読む"></a><a id="ヘッダのカウンタとカードの状態を分ける"></a><a id="残量left"></a><a id="人の介入待ちを見逃さない"></a>
<a id="該当-terminal-を開く"></a><a id="分類"></a><a id="lifecycle-exit-の後に-finished-と-gone-のどちらへ行くか"></a><a id="検索"></a>
<a id="カード操作"></a><a id="child-完了後の表示"></a><a id="output--deliverables"></a><a id="codex-app-runtime"></a>
<a id="network"></a><a id="node"></a><a id="edge-と-mail"></a><a id="表示制御"></a>
<a id="select-と一括操作"></a><a id="digest-replay"></a><a id="new-agent"></a><a id="identity"></a>
<a id="engine"></a><a id="deepseek--local-と-dsh--hermes"></a><a id="directory"></a><a id="task-と-advanced"></a>
<a id="spawn-順序"></a><a id="isolated-worktree"></a><a id="embed-mode"></a><a id="theme-axis-bridge"></a>
<a id="terminal-bridge"></a><a id="デモサーバー不要"></a><a id="関連文書"></a><a id="隔離-global-mode-の-mail-表示"></a>
<a id="global-network-の稼働状態"></a><a id="対応能力の確認"></a><a id="global-mail-view"></a><a id="global-runtime-observation"></a>
<a id="global-runtime-proof"></a><a id="native-models-and-harnesses"></a>

## New agent の Full access

**Full access** をオンにすると、エージェントはその都度確認を求めずにコマンドを実行し、ファイルを編集できます。新規起動のたびにスイッチはオフから始まります。オンにした設定は、自分でそのとき単独起動した 1 体だけに適用され、子エージェントや別のプロバイダーへの切り替えには引き継がれません。同じ会話と確認できた場合は、再開時にも設定が維持されます。

Claude の初回起動で警告が出たら、会話画面で内容を読んで自分で回答してください。ORRERY は自動で回答しません。警告の全文や選択肢が見えない場合は Terminal を開いてください。
