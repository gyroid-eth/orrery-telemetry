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

パソコンの **Worktrees** は、誰が・何の仕事をして・今どこまで進んだかを見る画面です。worktree は、同じ Git リポジトリから作るもう 1 つの作業フォルダーで、別の branch が割り当てられるため、複数のエージェントが同時に作業しても互いのファイルを上書きしません。見出しの **All repos** / **Hidden** で対象リポジトリを切り替えられます。各行を押すと「どこから始まったか → 何の作業か → 関わったエージェント」の順に確認でき、稼働中の相手は顔か名前を押すと会話が開きます。

- 進行中の作業は状態ごと（**Needs you**：確認待ち、**Working**：作業中、**Idle**：待機中、**Uncommitted**：未コミットの変更あり、**First changes**：初回 commit 前の変更）に並びます。検索中でないとき、担当のいない項目や画面に収まらない項目は日ごとの **`<N> more branches`** にまとまり、押すと **Show fewer branches** になります。担当のいる worktree は常に表示し、未コミットの変更がある行の時刻欄は空です。
- 右端に commit の到達状況をアイコンと文字で示します。
  - **Local**: 未コミットの変更、リモートが無いリポジトリ、またはリモートに未 push の commit。
  - **Pushed**: リモート（GitHub 等）の既定以外の branch や未 merge の PR に push 済みで、既定の branch にはまだ入っていない commit。
  - **既定の branch 名**（`main` なら **Main**、`master` なら **Master**）: リモートの既定 branch や merge 済み PR に入っている commit。
  - **Unknown**: リモート状態を取得できない、または履歴の探索範囲外で判定できない commit。
- 確認待ちや作業中の行には **Needs you** / **Working** を添え、PR がある commit 行には `#<番号>`（進行中は `#<番号> open`）を添えます。
- 題は手で付けた名前を最優先し、次に作業の目的などから決まります（なければ **Untitled work**）。`exp/` で始まる branch 名は一覧の見出しから省き、同じリポジトリで同じ commit 件名が並ぶときは 8 桁の短縮 SHA で区別します。稼働中の担当は過去の行でも今の顔で表示し、branch・merge・commit の詳細は各行の **Git details** から確認できます。

未回答の質問を上に示す `● Your turn` の帯はスマホ・タブレット専用です。

### Worktrees の題の翻訳（初期設定はオフ）

- **初期設定はオフ**です。スマホ・タブレットの **⋯** → **Settings** → **Worktrees** で **Translate titles** をオンにし、モデル（`Claude`・`Codex`・`DeepSeek`・`OpenCode Go`・`Local`）を選んで **Use model** を押すと、同じダッシュボードを見る PC・スマホに共有されます。`Local` は鍵なしの起動済みモデルと、OS のキーチェーン／Secret Service に鍵を保存した `strata` 系の起動済みサーバーが対象です。ネイティブの Windows 上で直接動かす場合だけ候補が出ません（WSL 上では通常どおり使えます）。
- **訳すには、選んだサービスの枠（使用量）を使います。** 見るだけのスマホで開いても、未訳の題があれば 1 回動きます。
- ブラウザーの言語が `ja` または `en` のときだけ動き、訳済みの題を先に出してから未訳の題を最大 40 件ずつ訳します。送信先（`Stays on this PC` / `Sends titles to another model server` / `Sends titles to <provider>`）が設定欄に出ます。
- 手動の題・管理用の名前・ファイル名／パス・240 文字超・別 PC の元の題は訳しません。`OpenCode Go` / `DeepSeek` で作業フォルダー制限がある場合は許可された行だけ訳し、すべて許可外なら `This connection is unavailable for these workspaces.` と出して止まります。
- 失敗時は認証・権限エラーで 10 分、その他で 1 分止まり、モデルを保存し直すと解除されます。

## New agent の worktree 選択とモデル・権限の切り替え

- **New agent** のフォルダー選択で Git リポジトリを選ぶと、既存の worktree に合流する（**Join**）か、管理用フォルダに新しい worktree を作る（**New worktree**）かを選べます。作れないときは理由が表示されます。
- 稼働中・停止中を問わず管理済み単独セッションは、ローカル PC のみモデルと権限（デスクトップは **Access** / **Browser** / **Screen**、モバイルは **Access** / **Browser** / **Computer use**）をまとめて切り替えられます（[API 86 の `reconfigure_v1`](api.md)）。
- 稼働中の Codex CLI で **Fast** に対応している場合は、推論の強さの横に **Fast** が表示されます。作業中も切り替えでき、Codex が受け付けると次の返事から反映されます。
