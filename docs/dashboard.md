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

## Worktrees（パソコン）

パソコンの **Worktrees** は、名簿と重なっていた人の一覧を省き、リポジトリ選択（**All repos** / **Hidden**）と検索のすぐ下から日付ごとの枝の図を表示します。詳細は「どこから分かれたか → 何の作業か → 関わったエージェント」の順に読め、稼働中のエージェントは顔か名前を押すと会話が開きます。一覧の読み込みに 1 回だけ失敗したときは、表示を消さずに読み直します。

未回答の質問を上に示す `● Your turn` の帯はスマホ・タブレット専用で、パソコンの Worktrees では表示しません。

## New agent の worktree 選択とモデル・権限の切り替え

- **New agent** のフォルダー選択で Git リポジトリを選ぶと、既存の worktree に合流する（**Join**）か、管理用フォルダに新しい worktree を作る（**New worktree**）かを選べます。作れないときは理由が表示されます。
- 稼働中・停止中を問わず管理済み単独セッションは、ローカル PC のみモデルと権限（デスクトップは **Access** / **Browser** / **Screen**、モバイルは **Access** / **Browser** / **Computer use**）をまとめて切り替えられます（[API 86 の `reconfigure_v1`](api.md)）。
- 稼働中の Codex CLI で **Fast** に対応している場合は、推論の強さの横に **Fast** が表示されます。作業中も切り替えでき、Codex が受け付けると次の返事から反映されます。
