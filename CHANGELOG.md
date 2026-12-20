# Changelog

版は日付で付けます（`YYYY.MM.DD`）。同日の追加リリースには `.1` から始まる枝番を付けます（`YYYY.MM.DD.N`）。互換性の約束ではなく、**いつの配布物か**を言えるようにするためのものです。

インストール済みの版は `GET /api/version`、または install root の `VERSION` で確認できます。同じ応答の `api` は日付とは別の、利用者（ORRERY cockpit など）との互換の世代で、利用者が頼る API を足す・意味を変えるときだけ上げ、その版の節に書きます（[docs/api.md](docs/api.md#get-apiversion)）。更新手順は [docs/install.md](https://github.com/gyroid-eth/orrery/blob/master/docs/telemetry-install.md) の Upgrade を参照してください。

**この記録は 2026.09.16 から始めます。** それ以前は `VERSION` が `0.9.0` のまま更新されておらず、版から中身を知ることができませんでした。過去 6 週間分を遡って記載することはせず、ここを新しい基点とします。以前の版を使っていた場合も、上書き更新の手順は変わりません。

未リリースの変更は [changelog.d/](changelog.d/) の断片を参照してください。追加・リリースの手順は [CONTRIBUTING.md](CONTRIBUTING.md#changelog-fragments-and-releases) にまとめています。

---

## 2026.12.20.1

### Claude Code の `/effort` 成功直後にカードの設定値を更新

同じセッションで `/effort` が成功すると、初回応答の前でもエージェントカードに設定値が反映されます。次の応答が記録されると、その応答の値を表示します。

### Claude Code のタスク一覧が表示されても作業中の状態を維持

中断案内の下にメインと子タスクの一覧があるときも、ダッシュボードで Working に集計します。一覧の後に通常の出力が続く場合は、古い中断案内を作業中の根拠にしません。

### 起動時に Git の情報を一時的に取得できない場合の再試行

Git 管理下の作業フォルダで、リポジトリ情報の読み取りに失敗したときだけ最大 2 回再試行します。失敗が続く場合は従来どおり起動を止め、子の起動ログには失敗した照会、Git の終了コード、エラーの分類を残します。パスや Git のエラー原文は記録しません。

### 稼働中の推論設定が未観測のときは「Not observed」と表示

PC のエージェント詳細で、推論設定をまだ取得できていない場合は、表示と読み上げの両方で「Not observed」と伝えます。明示的な既定値と起動フォームの既定値は「Default」のままです。

### スマホのネットワーク設定を開き直したときの接続先の再取得

接続先の取得中にネットワーク設定を開き直した場合、先の取得が失敗するとすぐに一度だけ再取得します。成功すれば次の定期更新を待たずに複数マシン用の項目が表示されます。

### スマホ設定の保存失敗時にも一時ファイルを閉じる

権限の設定や書き込みに失敗したときも、一時ファイルの記述子を閉じてからファイルを削除します。保存済みの設定と元のエラーはそのまま残ります。

### スマホで画面操作とブラウザーの Off の意味を確認できます

Reader で権限アイコンをタップすると、Off が ORRERY の渡す道具に限った表示であることと、シェルからの直接実行は対象外であることを確認できます。

### 表示時の色や詳細が残っていても付箋を閉じられるようにしました

付箋を出した担当が同じ `request_id` で `send_sticker` に `close: true` を指定すると、表示時の `color`・`detail`・`file` が残っていても閉じられます。Mail は付箋をスマホの一覧から外し、別のコンピューターを含む表示先に閉じる通知を送ります。

## 2026.12.20

### Antigravity CLI 1.6.x の正式版で Steer を利用できます

管理下の子エージェントで端末サンドボックスが無効なら、ブラウザ設定が `ego` や `off` でも組み込みの URL 取得を自動許可します。`deny` または `ask` に `execute_url(*)` がある場合は追加しません。

対話型の子を `worktree: false` で起動し、端末サンドボックスが無効の場合、起動ディレクトリ外の編集とコマンド実行ができます。保護対象の予約チェックは引き続き適用されます。

### Antigravity CLI のパッチ更新後も Steer を利用できます

1.5.32 を含む 1.5.21 以降の正式な 1.5.x で Steer を許可します。1.5.20 以前、1.6.0 以降、プレリリース版では引き続き拒否します。

### Dot の binding 使用時に稼働中のエージェントとリレーを分けて確認できます

`orrery_list_agents` は既定で稼働中だけを表示し、本人のリレーを識別してエージェントと別に集計します。再開候補を探すときは `running_only: false` と `query` で停止済みも検索できます。`total` は絞り込み後、`limit` 適用前の件数です。

### Meta Muse 向けの MCP 接続オプションと名簿・図の表示を追加しました

外部の AI エージェント連携向け MCP アダプターで、指定したときだけ Bearer トークン認証、明示した外部ホストの許可、イベント通知の無効化、および Meta Muse 専用の登録種別と送信ラベルを使えるようにしました。また、Dashboard の名簿・ネットワーク図・モバイル表示で Meta Muse を専用のアイコンを持つ 1 体のエージェントとして識別して表示できるようにしました。従来の dot 向けの既定の動作は変わりません。

### `ORRERY_MCP_DISABLE_EVENTS=1` 向けに汎用着信通知 Webhook 送信口を追加しました

Meta Muse などの MCP Events webhook 非対応クライアント向けに、`ORRERY_MCP_NOTIFY_WEBHOOK_URL` と `ORRERY_MCP_NOTIFY_WEBHOOK_TOKEN_FILE` を両方指定したときだけ有効になる opt-in の Bearer Webhook 送信口を追加しました。`scope_policy` 適用済みの `outbox_records` から本文を含まない着信メタデータだけを SSRF 防御付きで非同期配送し、`dot_server pause` による即時遮断や 20 件/分の上限・有限リトライを備えます。既定では無効であり、既存の dot / muse の動作は変わりません。

### 共通指示に `agentstack-sticker` を足す

raw/direct 接続で `send_sticker` が無いか `sender_token` を要る担当は、付箋を Mail に載せられないことがありました。5つのハーネスの共通指示に、そのときは `agentstack-sticker` で出して閉じる一文を足しました。使うには管理対象の指示の更新を適用してから、エージェントを新しく起動します。

### 鍵を見せずに shell から付箋を出す `agentstack-sticker`

raw/direct で Mail につながる常駐の担当は、自分の鍵ファイルを読めないため `send_sticker` を呼べませんでした。`~/.agentstack/bin/agentstack-sticker` を足し、shell の1行で自分の付箋を出して閉じられるようにしました。Mail の台帳に載るので、スマホの一覧と返信が使えます。鍵は表示せず、送り主は `AGENT_NAME` だけ、送り先は install 済みの設定にあるこの機械の Mail だけです。

### チャットで答えた付箋を、出した担当が閉じられる

付箋で聞いたことに会話などで答えても、付箋は「答え待ち」のままスマホに残っていました。`send_sticker` に `close: true` を足し、出した担当が同じ `request_id` の付箋を閉じられるようにしました。スマホの一覧から消え、同期の付いたデスクトップにも閉鎖を通知します（デスクトップの付箋が消えるには、orrery の対応版が要ります）。5つのハーネスの共通指示にも、答えをもらったら閉じる一文を足しました。使うには Mail を更新し、管理対象の指示の更新を適用してからエージェントを新しく起動します。

### macOS の再起動後に Mail が起動できないことがあるのを直した

再起動前の pidfile が残り、その PID が別のプロセスに使われていると、`agentstack-mailctl start` が起動を断り、5 分ごとの自動起動でも戻りませんでした。macOS でも、プロセスの開始より古い pidfile は捨てて起動します。それでも断る場合の文言は `start`・`status`・`stop` で同じにし、確認と復旧の手順を入れました。

### スマホの Reader でファイル preview を閉じた際に元の Reader へ戻る

グラフ拡大表示中に Reader のファイル preview を戻るとき、`popstate` の登録順によりグラフ側の handler が Reader ごと閉じる不具合と、preview 表示中にヘッダーの `×` や `Escape` が Reader 全体を閉じる不具合を修正した。preview を閉じると同じ agent とスクロール位置の Reader に戻る。

### 稼働中のエージェントを ego lite に切り替えられます

API 84 では、legacy の `POST /api/jump` で `permission.browser_auth` と `permission.browser_profile` を指定できます。Computer use と一緒に変更する場合も、起動時と同じ設定でプロファイルを確認します。同梱の ChatGPT MCP アダプターを先に更新し、再起動してください。

dsh と Hermes の管理下の起動で画面操作が未設定の場合、カードに Off と表示します。dsh は再開時の選択に合わせて ego lite のスキルを切り替えます。

### 旧来の経路の予約で、後から glob で頼むと衝突が出なかった不具合を直した

instance の範囲を持たない旧来の経路（相対 path で予約する使い方）では、ある担当が `src/a.py` を排他で持っていても、別の担当が後から `src/*.py` や `src/**` を頼むと、衝突が出ずにそのまま取れていました（逆の順なら出ていました）。原因だった事前の絞り込みを外し、すべての予約と照らし合わせます。instance の範囲を持つ構成で絶対 path を使う予約は、文字どおりの一致で比べるままで、この直しでは変わりません。使うには Mail を更新して起動し直してください。

### 停止の通知が、続けて 2 回の確認を待たずに出ることがあるのを直した

子の停止は、続けて 2 回見えてから親に知らせます。通知の記録がまだ一度も作られていない間は、停止が見えなくなった回をはさんでも前の 1 回が残り、次に同じ停止が 1 回見えただけで通知していました。何も見えない回でも数え直します。使うにはダッシュボードを更新して起動し直してください。

### ローカルモデルの作者ロゴに Meta（Muse Glimmer / Spark）と Mistral（NemoChonk）を追加しました

- `muse-glimmer-1.5-30b` や `muse-glimmer-1.5-30b-uncensored` など Meta の Muse 系（`muse-glimmer` / `muse-spark`）のローカルモデルに、公式の Meta ロゴ（`dashboard/assets/meta.svg`）を表示します。既存の `orrery-muse` provider 用アイコン `muse.svg` は変わりません。
- `nemochonk-nano-95b-heretic` や `mistralai/NemoChonk-Nano-95B-A7B-Preview`、`mistral-*` など Mistral のローカルモデルに、公式の Mistral ロゴ（`dashboard/assets/mistral.svg`）を表示します。
- HTTP 許可一覧とスマホ画面は `dashboard/local_model_makers.js` から派生して自動で対応し、デモ配布（`dashboard/demo/build.sh`）は `local_model_makers.js` と `dashboard/assets/*.svg` をコピーして含めます。出典・加工・確認した利用規約と運営者の判断（2026-12-19）は `dashboard/assets/README.md` と `docs/third-party.md` に記録しています。

## 2026.12.17

### ライトモードでのプロバイダーロゴの表示

macOS の WebKit でライトモードを使うと、Planetarium とミニマップのプロバイダーロゴが消える問題を修正しました。デモにも同じ修正を適用しました。

### 動的 Local の Effort 選択と起動時のエラー表示

動的 Local の New Agent で、dsh と Hermes が起動時に使える Effort を選べます。対象の Qwen4 では設定がなくても対応する段を選べ、起動できないときは Effort と接続先のどちらを見直すか分かります。

### dsh の承認設定を同じ会話で変更

dsh の承認設定を広げた場合も狭めた場合も、再開の確認に時間がかかるときは、名簿の更新時に同じ会話の再開を確認して変更を確定します。dsh・Hermes・Antigravity のブラウザやコンピュータ操作の権限変更にも対応します。

API 83 では承認設定を変えて同じ会話を再開できます。権限拡大時だけローカル API に `permission.confirmed: true` が必要です。確認は cockpit 内で完結します。スマホや別の機械からは変更できません。Hermes は実際の制限を確認できないため表示のみです。新規 dsh は設定未指定時に Full access で起動し、OS ユーザーの権限で作業フォルダ外にも書き込めます。制限するには New Agent で Workspace を選んでください。保存済みの値と Hermes の既定は維持します。同梱の読み取り用 MCP アダプターも先に更新してください。

### 子の起動時に正しい provider 名と Gemini の対象パスの指定例を表示

`POST /api/spawn` で未知の provider を指定すると、候補の一覧を表示します。`antigravity` には `gemini` を案内し、Gemini の子の `resources` が不足または不正な場合は、指定例とパスの制約を表示します。

### 付箋から手元の Mac で画像やファイルを確認できます

Claude、Codex、dsh、Hermes、Antigravity の `send_sticker` に `file` と `color` を追加しました。手元の Mac では付箋から Finder でファイルを確認できます。別の機械にはパスを送らず、開けない理由を付箋に表示します。色は4色から選べ、Windows では詳細に色名が出ます。

## 2026.12.16

### OpenAI dot を ORRERY の agent として名簿とグラフに表示する

OpenAI dots の常駐イベントシンクを ORRERY の 1 体の agent として、DECK の名簿・Planetarium・Lineage・cockpit の小地図に表示し、ほかの agent との ORRERY Mail のやり取りもグラフ上で確認できるようにしました。既存のメダリオンに専用の小さなアイコン（`dot.svg`）を表示し、カスタムプロフィール画像にも対応しています。文字のチップは追加していません。dot は端末を持たないため Exit・端末操作・effort・resume は非対応として扱い、生存確認は既存の永続ブリッジ検査に同乗して行うので、新規の `ps`・ポーリング・タイマーは増えません。dot がいないときはマニフェスト候補を先に絞って DB 照会をスキップします。

### 未ロードの Local モデルも選択して起動できる

モデル一覧に unloaded と報告されるモデルを選択できるようにし、Phone の一覧では「Loads on first request」と表示します。選んだモデルが一覧にあることを起動・再開時に確かめ、実際の読み込みは最初の推論要求を受け取るサーバーに任せます。モデル ID の消失や一覧取得の失敗は従来どおり起動を拒否します。推論サーバー側の自動ロードが必要です。

API 世代を 81 から 82 に更新します。unloaded はロード状態を表す値として残り、起動不可を意味しなくなります。

### worktree・Mail archive・配備候補の容量を手動で確認できる

`python3 scripts/storage-report.py --repo /path/to/repository --json` で、容量・Gitの状態・配備候補の作成日時を読み取り専用で確認できます。ローカルDashboardのURLを明示した場合は、稼働中エージェントの作業場所も一度だけ照合します。取得できない情報は不明のまま残し、削除可否は判定しません。Gitの外部フィルターがある場合は状態確認を保留し、サブモジュール内部の変更は検査対象外として明示します。自動実行や設定変更は行いません。

### Codex の動的な作業名・質問キュー・狭い入力欄でも作業中を表示する

動的な作業名の直後に質問キューがある画面や、80 列で日本語のタスク名が折り返す画面を、待機中と誤判定しないようにしました。入力欄の上下の罫線から幅を読み、モデル表示と活動表示で同じ判定を使います。スピナーの描画の合間も、正規の中断操作が表示されているフレームは作業中として扱います。

### スマホの Open agents で稼働中と履歴を切り替え

スマホのグラフでは終了した agent を既定で隠し、左上の履歴件数を押すと表示・非表示を切り替えられます。

Open agents の一覧を開いたときは稼働中の agent だけを表示します。時計のアイコンから終了した agent を過去 7 日・30 日・全期間で探せます。表示を切り替えても選択は残ります。

### Antigravity の同梱スキルを実ファイルで配置

Antigravity がリンク先の読み取りを拒否する問題（#1098）に対応し、delegate と log の SKILL.md を既定で ~/.gemini/config/skills 以下にコピーします。再インストール時は所有を確認できる旧リンクを移行し、未編集のコピーを更新します。既存の個人スキルは保持します。doctor はリンクや同梱版との差異を警告します。

### WSL で New agent の初回読み込みを短縮

- ブラウザーの状態と利用可能なツールを調べるとき、Windows デスクトップへの接続先の確認を共有し、同じ接続先を二度探す待ち時間を減らしました。

### 画面のないエージェントがいても履歴を再生できるようにしました

tmux の画面が見つからない場合も保存済みの会話ログを探し、ほかのエージェントの履歴と一緒に返します。

### 自分の機械の札を付けた宛先にも ORRERY Mail を届ける

Peer Mail の送信と返信で、自機の札を付けた宛先を札のない手元の宛先と同じように扱います。未知の機械の札で送信を断るときは、使える札の一覧を表示します。

自機の札と既存の project の slug が重なっても Mail は警告を記録して起動します。曖昧な `名前@自機の札` は送信時に拒否します。手元には `名前`、指定の project には `project:<slug>#名前` で送れます。自機の札と同じ slug の project は新規作成できません。

### 画面操作に必要なサーバー名の不足を子の登録前に知らせる

Claude、dsh、Hermes の起動で画面操作を指定してサーバー名が足りない場合、API は子を登録する前に `tools.screen.server` の指定方法を返します。macOS では従来どおり名前を省略できます。

### 別の機械に子エージェントを起こして報告を受け取る

Peer Mail でつないだ別の機械に、`spawn_peer_child` で子エージェントを起こせるようにしました。Mail が認証した呼び出し元が親になり、子からの報告を受け取れます。両方の機械の名簿に親子関係が表示されます。親が退役しても、別のプロジェクトの同名エージェントには報告を届けません。

この経路で親になれるのは接続済みの機械で認証されたエージェントだけです。子には起動先で直接起こした子と同じ権限が適用され（Codex は既定では `danger-full-access` と承認 `never`）、親なしの起動の権限は変わりません。

### New agent の起動設定を直す手掛かりを表示

起動先の作業場所、モデル、ego lite、親や依頼文の指定で拒否された場合に画面と API に修正方法を表示します。従来の API で未知の項目を送ると綴りが近い候補だけを案内します。

ego lite でログイン用プロファイルが複数あり選択が必要な場合、API の `error` は `ego_profile_required:` に続く説明を `tools.browser_profile` での指定方法に変更しました。

### New agent で入力中の作業場所を保持

候補の読み込み中に変更した場所を保存済みの場所で上書きしません。`~/` の入力候補は起動時と同じホームを使います。

### 子への委任手順を短縮

`/delegate` の重複した説明と例を整理しました。起動状態の確認、送信失敗時の停止、結果の検証と子の再利用を同じ手順で確認できます。

### 道具を使わない委任の候補取得を短縮

自動命名で Browser と Computer use がともに Off の場合、委任時に名前一覧と任意ツールの状態確認を省けます。通常の New agent の候補表示は変わりません。

### 起動時の入力待ちを5種類の CLI で検出

- Claude Code、Codex、dsh、Hermes、Antigravity で初回設定やログインの文言が変わっても、選択肢とキー操作の案内から入力待ちを検出します。未知の番号付きメニューは名簿に表示し、20秒以上続くと親に一度通知します。通知に選択肢の本文は含めません。
- Claude Code は通常の作業場所でも従来どおり信頼確認に自動応答します。worktree 起動時は、応答前に端末の作業先が作成した worktree と一致することを確認します。

### Codex 0.177 のフォルダ信頼画面で子が止まる問題を修正

- 終了キーの表示が変わっても、起動時に ORRERY が作成した worktree では信頼確認に自動で応答します。それ以外の場所で信頼確認が必要な場合は起動失敗として報告します。
- 起動失敗が確定していない子に信頼画面の選択肢が残っている場合は名簿に承認待ちと表示し、20 秒以上続くと親に一度通知します。

### 個人の delegate を確認してから製品の手順に移行できる

管理下の5つのハーネスで製品の手順を先に読み、選択された同名スキルに旧起動手順を検出した場合だけ、その委任を止めて対処方法を示します。`agentstack-delegate-skill` で差分を確認し、同意して移行・復元できます。外部で同期する補足は元の場所のまま登録できます。[移行と復元](docs/delegation.md#personal-delegate)

### スマホの Reader でパスから開いたノートの画像やリンクを使えるように

対応する cockpit と組み合わせると、会話のパスから開いた vault 内の Markdown でも、ファイルのチップから開いたときと同じように画像・動画・PDF を表示し、ノート間を移動できます。埋め込み画像をタップすると拡大し、もう一度タップすると原寸で確認できます。

### 委任時に子エージェント独自の案を引き出す

`delegate` の依頼文では、目的・制約・前回うまくいかなかった点を先に伝え、方法は子に任せます。親が例を添える場合は末尾に置き、すべて差し替えてよいと明記して、子自身の案を少なくとも1つ求めます。反対意見や代案には、結論を1行で示し、根拠となる数字、代わりに諦めるもの、利用者の判断が必要かどうかを添えるよう求めます。

### Codex のキャッシュが期限切れになっても New agent の一覧にモデルを残す

Codex CLI がモデル一覧を取得してから5分を過ぎても、キャッシュに公開候補として載っているモデルを New agent で選べるようにしました。既定に `astra` などの別名を設定した場合も、許可された公開候補の中から版番号が最も大きいモデルを選びます。

### macOS の試験範囲を絞った場合の見逃しを比較

PR と push の既存の試験結果を使い、OS 固有の記述に加えて参照先や過去の失敗を考慮した場合の見逃しも表示します。試験の実行範囲と合否判定は変わりません。

### ネイティブ Linux での Mobile Relay 起動
ネイティブ Linux でも Phone access の常駐サービスを systemd --user で起動・更新し、リモート起動の Relay が利用できない問題を修正した。

### Phone と PC Dashboard の主要操作を必須のブラウザ試験で確認

Ubuntu の隔離ブラウザで Phone 8 件・PC Dashboard 3 件を実行し、対象 11 件がそれぞれ成功したことを集約チェックで確認するようにしました。失敗・スキップ・重複・欠落を検出し、JUnit の結果を保存します。

### Codex の新しい推論の段があってもモデルを New agent に出す

Codex のモデル一覧に、ダッシュボードの知らない推論の段（`gpt-6.3-astra` の `persistent` など）を持つモデルがあると、そのモデルが New agent の一覧から消えていました。知らない段だけを選択肢から外し、モデルは一覧に残します。既定の段が知らない段のときは、今までどおりの既定の段に落とします。

### macOS 標準 Python でも Codex App 連携を削除できるように

登録解除が使わない TOML の読み込みを遅らせ、`tomllib` のない Python でも削除を進められるようにしました。インストール時の Python パスが更新で消えた場合や、`python3` として記録されている場合も、削除時にそのパスを要求しません。

### Linux で tmux を起こし直したとき、前の世代と取り違えない

Linux で tmux の server を同じ socket の場所に起こし直すと、ファイルの番号（inode）が再利用され、新しい server を前の世代と同じものと判定することがありました。Linux では、識別に使っている間だけ元の socket への参照を保ち、番号の再利用そのものを防ぎます。比較の方法と保存の形式は変わらず、macOS の動作も従来どおりです。

### Linux でも試験の結果を判定に使えるようにする

Mail の試験で OS ごとに一時ディレクトリの実体を解決し、短いパスに専用のソケットを用意します。起動や監視の試験で使う設定を対応 OS に合わせ、launchd など macOS 固有の機能を必要とする試験は、ほかの OS では理由を表示してスキップします。macOS での試験範囲は従来どおりです。画面試験でブラウザーに接続できなかったときは、終了状態と起動時に検出したエラーの種類を表示します。

### インストール記録の見本と配布物の検査を更新

見本にダッシュボードと Mail の機能、連携先、検出したツールを追加しました。スコープ移行の隔離試験専用ファイルを配布物と誤認する検査を修正し、通常の CI でもインストーラのコピー対象を照合します。アンインストール後は保護対象フォルダーの台帳が変わっていないことを確認します。

### 読むだけの試験で HTTP server を共有

実行時クライアントの試験のうち、状態を変えない 27 件で 1 つの HTTP server を共有し、試験の時間を短くしました。試験の内容は変わりません。

### 古い Codex が共有のモデル一覧を書き換えても、新しいモデルを選べる

更新前から動いている古い Codex が共有のモデル一覧を書き換えても、New agent は起動用の CLI と同じ版で確認した追加の候補を、取得から最長 300 秒保持します。古い版の一覧で、削除・非表示にしたモデルが戻ることはありません。

### 実行環境によって揺れていた試験を安定させる

tmux の pane の起動直後にコマンド名を読む試験は、コマンドが切り替わってから比較します。信頼していないクライアントを拒否する試験は、受信側の処理が終わってから受け取っていないことを確かめ、送信中に接続を切られた場合の結果も受け入れます。Linux の画面試験では Google Chrome を先に探します。

### provider 停滞監視の tmux 一覧取得を周回ごとにまとめる

provider の停滞監視で tmux の一覧取得を共有し、不要な子プロセスの起動を減らします。

### Mail watcher の heartbeat 更新で外部コマンドの反復起動を省く

Mail watcher の heartbeat 更新時に不要な外部コマンドを起動しないようにし、アイドル時の負荷を減らします。

### Claude 使用量の認証拒否フラグ解除を回帰試験で検証する

認証回復後や使用量取得の再有効化後に、古い認証拒否の表示が残らないことを回帰試験で確認します。

### Claude の使用量認証拒否を見失わない

- 認証情報が見つからない場合や使用量APIから拒否された場合も、ヘッダーの残量表示を開けるようにし、CLIのログアウトと断定せず、Claude Codeによる復旧の確認手順を表示します。

### Codex の » 入力欄で作業中を待機中と誤判定しない

dashboard の活動判定で Codex の » 入力欄を認識し、作業中の表示を正しく維持します。

### Mail 更新の停止時間を検証する試験を分割

停止時間の上限値を検証する 6 ケースを別ファイルに移し、macOS の CI でほかの Mail 更新試験と並行して実行できるようにしました。試験の内容と対象 OS は変わりません。

### macOS の試験を絞った場合の見逃し候補を記録

PR の macOS 全件試験で、ファイル名とソースに OS 固有の記述がない試験の失敗を各 shard のサマリーに表示します。既存の試験結果を使い、実行範囲と合否判定は維持します。

### ダッシュボード試験の終了待ちを短縮

初回起動の試験で使う HTTP サーバーが停止要求を確認する間隔を 500 ミリ秒から 20 ミリ秒にしました。実際のダッシュボードや試験のタイムアウトは変わりません。

### 鍵束がロックされているときの案内を製品の手順に揃える

鍵束（secret-service）がロックされて dsh・Hermes の子の起動に失敗したとき、案内が製品に無い私物のスクリプトを指していました。Ubuntu の Passwords and Keys で ORRERY の鍵束を右クリックして Unlock する、という実際の手順に直し、起動に失敗した画面でも「鍵束がロックされている」と分かる文を出すようにしました。

### macOS の runner が付かず cancel された tests を 1 回だけ自動で回し直す

- runner が付かずに cancel された job があり、head が最新のときに限り、`tests` の run を `--failed` で 1 回回し直します。PR の code は checkout しません。

### 利用上限で止まった子への通知

- 子が利用上限で止まったとき、API エラーの再送を促すのではなく、上限が戻るまで「続けて」が効かないことと、記録に回復時刻があればその時刻を伝えるようにしました。
- ダッシュボードの停止理由に `usage_limit` を加えました。

### スマホの Reader のブラウザー回帰試験を更新

- 画面幅に応じたタッチ領域とボタンの端からのタブ切り替え、端末出力の表示領域、送信結果が不明な場合の受領記録、待機中のツールグループを試験します。

### Codex の推論強度の表示

Codex の罫線付き入力欄の下に表示されるモデルと推論強度を、エージェントカードに反映するようにしました。日本語のタスク名がフッター内で折り返された場合も読み取ります。

### ダッシュボードの表示キャッシュ処理を整理

- エージェント一覧とグラフが使う表示キャッシュの処理を、専用のモジュールにまとめました。

### dsh・Hermes の子が指定の作業先から起動・再開するように修正

- tmux の pane 内で指定したディレクトリに移動してから起動します。

### Mail の archive GC 終了試験で対象のチェックアウトを使うように修正

- 開発環境で Mail を別のチェックアウトからインストールしていても、終了試験の子プロセスは試験対象の Mail を読み込むようになりました。

### ローカルの ORRERY Mail に直接接続

- HTTP プロキシが設定された環境でも、Codex App の Mail 接続、ファイル予約確認、instance scope の予約解放、Mail の疎通確認がローカルの Mail に直接届きます。

### 従来の ORRERY Mail に MCP から追加指示を送れるように

- 運用者が送信を有効にすると、本文を確認してから、許可した宛先に1通ずつ送れます。受理を確認できなかった場合は結果を台帳に残し、同じ要求を再送しません。

### dsh の子に Mail の通知が届かず止まる問題を修正

- 幅の狭い pane で、dsh の貼り付けのカードが折り返しても、自分が貼った通知として Enter を送るようにしました。
- 80 桁でプレビュー付きのカードが残っているときも、同じ通知なら送り直すようにしました。別の文の下書きには、今までどおり Enter を送りません。

### スマホの Reader で「Refresh panes」を押すと Terminal に移る問題を修正

- Reader を見ているときに「Refresh panes」を押すと、pane を取り直した後も Reader のままになります。Terminal を見ているときと、pane 名のボタンで pane を切り替えるときの動きは変わりません。
- Reader で pane を選ぶ画面の候補が、入力欄の裏に隠れないようにしました。

### ego lite の子は script をファイルに書かなくなりました

- ego lite を使う子への指示は、script を child runtime dir に保存するのをやめ、`ego-browser nodejs` の標準入力へ quoted here-document で渡します。
- dsh の既定 `workspace-write` など、作業フォルダ外への書き込みを承認制にしているハーネスでも、最初のブラウザ操作で承認を求めません。WSL の `wslpath` 指示はそのままです。

### dsh children can use a per-machine approval mode

`AGENTSTACK_DSH_APPROVAL_MODE` sets a per-machine default approval mode for dsh children and survives reinstalls; unset or invalid keeps `workspace-write`, and an explicit spawn choice still wins.

### 相手がオフラインでも各マシンの自動カラーを保つように

- 学習済みのマシン作成時刻をダッシュボードの状態ファイルに保存し、再起動時に相手がオフラインでも同じ色の割り当てを再現します。証明書や接続先が変わった相手には以前の値を使いません。
- 連携しているマシンの色をこのマシンの画面用に設定・解除できるようにしました。この設定は他のマシンには配りません。

### Codex 0.174 のフォルダ信頼画面で子が止まる問題を修正

- Codex 0.174 の信頼画面の末尾に付く `⌃c quit` を読み飛ばし、管理ランチャーが信頼確認を自動で通過できるようにしました。Dashboard の「人の操作待ち」も同じ画面を検出します。

### Mail の起動が archive の GC を待たなくなりました

- 起動時の lock 回復から `git gc --auto` を外し、port を開いた後に background で実行するようにしました。Mail の稼働中は 24 時間ごとに再確認します。
- 大きな repack が走っても、Mail の起動・応答・終了は待たされません。

### Qwen4 の新しいモデル名でも effort を選べるように

- Abyss 1.3.261 は Qwen4 を `qwen4-35b-a3b` という名前で返します。この名前でも、以前の `yasakani-qwen4-35b-a3b` と同じ effort（off / low / high / xhigh、既定は high）を、起動時のモデルの選択肢とエージェントのカードに出します。これまでは新しい名前だと effort が「報告なし」になっていました。以前の名前も引き続き使えます。

### Peer Mail の守りを強めました

- 別のコンピューターから届いた Mail の本文にある画像のパスを、受け取った側で読まないようにしました。
- 宛先の contact_policy（block_all・contacts_only）を、別のコンピューターからの Mail にも当てはめます。
- 証明書を確かめ終える前の接続を 32 本までにしました。確かめが済んだ接続は数えないので、つないだ相手との通信は制限されません。
- 別のコンピューターから中継で返る内容は、経路ごとに決めた種類だけを通し、スクリプトが動かないようにしました。

### 2 台のコンピューターを `pair` と `join` でつなぐ

`agentstack-peer-mail pair --label <名前>` が証明書と設定を用意して 1 行のつなぐコードを出し、相手のコンピューターで `join '<コード>'` を実行すると、相手を登録して ORRERY Mail を再起動し、届くことを確かめます。証明書や `peer-mail.json` を手で書く必要はなくなりました。期限が近い証明書は同じ `pair` で作り直せます。installer が `~/.agentstack/bin/agentstack-peer-mail` を置きます。隔離検証ハーネスのサーバーは、稼働中の dashboard ではなく自分専用の URL を読むようになりました。[Peer Mail](docs/peer-mail.md#connect)

### 別のコンピューターの NEW AGENT に、そのコンピューターの選択肢を出す

- 別のコンピューターで起動するとき、そのコンピューターで使える Computer use・Browser・名前・役割を cockpit に知らせます。使えない選択肢には、そのコンピューターでの理由を付けます。
- 起動の依頼は、そのコンピューターの一覧と照らしてから受け付けます。合わない選択は、そのコンピューターの理由の文で断ります。

### Antigravity CLI 1.5.28 の現在のターンに追加入力

- 管理ランチャーで起動・再開した Antigravity CLI 1.5.28 でも、標準のキー割り当てで作業中のターンにメッセージを送れます。
- 確認していない版の Antigravity では、ペインに未対応の版であることを出し、ORRERY cockpit が Current turn を断る理由を「ターンが終わった」ではなく「この版は未対応」と示せるようにしました。この表示でキーを送ることはありません。
- 一覧の Antigravity の作業中の判定を直しました。agy はスピナーの後に空白を 2 つ置き、考えている間は思考の見出し、道具の実行中はその名前を出します。これまでは `Working` と `Running command` の 1 空白の形しか読めず、作業中の Antigravity が待機中に見え、cockpit の Current turn のメニューが出ませんでした。スピナーの下に出る `└ Tip:` の行も読み飛ばします。

### 委任時に Browser と Computer use を選ぶ

`delegate` はすべてのハーネスを標準 API で起動します。親はカタログで使える道具を確認し、Browser と Computer use を理由とともに選びます。道具の指定を省く従来の要求も受け付け、Dashboard API 81 は既定を使ったかと ORRERY が実際に渡した道具を返します。子のカードにも記録した値が表示されます。[起動 API](docs/api.md#post-apispawn)

### docs だけの PR で macOS の試験を回さない

`*.md` と `docs/` の画像だけを変える pull request を docs の scope にし、macOS の 4 shard と Windows・Ubuntu の job を回さないようにします。docs の job では README・docs を実際に読む試験（`tests/test_install_examples.py`、`tests/test_delegate_harness.py`）も回します。installer や runtime が入力として読む指示の雛形と skill 定義は、従来どおり全部の試験の対象です。docs の scope には shadow を掛けません。

### 履歴の Replay の初回の読み込みを速くしました

Claude 以外の対応済み CLI では Claude の会話ログを探さず、承認待ちに関係のない行の解析を省きます。Replay に出る承認待ちは今までと同じです。

### Draft PR の試験をレビュー開始まで延期

Draft では文書と整合性だけを確認し、レビュー可能にすると通常の試験を実行します。
変更履歴にはブランチ名を使えるため、PR 番号への改名は不要です。

### 表示や終了の途中で tmux の画面が消えた場合の処理を修正しました

dsh・Hermes の画面を読み取れなくなっても、名簿と図のほかのエージェントを表示します。端末表示と Exit では、対象の画面が消えたときに失敗を応答で知らせます。

### Gemini の委任起動で予約対象を配列でも指定できます

`/api/spawn` の `resources` に、従来のカンマ区切りの文字列に加えて文字列の配列も渡せます。

### 長い依頼文での子エージェント起動

- dsh の長い起動コマンドを専用ファイルで渡し、tmux の長さ制限による起動失敗を防ぎます。
- 別のコンピューターの認証済みの親から、長い依頼文、作業ツリーとその起点、dsh の承認モードを指定できます。

### Chrome DevTools でスクリーンショットを保存できる場所を子に案内

Chrome DevTools を使う子の起動時に、保存先に使える一時フォルダーを `node -p "require('os').tmpdir()"` で調べる方法を案内します。macOS の `/tmp` や子の作業フォルダーには保存できない場合があります。`take_screenshot` で `filePath` を省くと、画像が直接返るか、大きな画像の場合は一時ファイルのパスが返ります。

### 別の機械の親への報告を「報告なし」と誤る通知を修正しました

Claude の子が親名を `@` なしで指定して報告した場合も、launcher は報告済みと確認し、報告なしの通知を送りません。

### OpenCode Go の起動先の許可を再起動後も維持

再起動でデバイス番号が変わっても、許可済みの通常の Git リポジトリと登録済み worktree で起動できます。従来の設定もそのまま使えます。`git init --separate-git-dir` で作成した主 checkout も登録できます。

### OpenCode Go の dsh の子が検索用の鍵なしで Web を検索できます

起動時にも接続設定にも検索先の指定がない場合、`web_search` は検索語と取得件数を [Exa の公開 MCP](https://exa.ai/mcp) に送ります。無料枠の利用制限があります。指定済みの Exa や SearXNG が失敗しても、公開 MCP には切り替えません。

### Claude の子の Web 検索とページ取得を事前に許可します

起動・再開時に `WebSearch` と `WebFetch` を許可します。利用者やプロジェクトの `ask` または `deny` に対象ツールの規則がある場合は、そのツールへの許可を追加しません。どちらの変更も親のない起動には適用しません。

### Antigravity の子が Browser でページを開くたびに承認を求めなくなりました

端末のサンドボックスを無効にし、ORRERY が管理する一時ブラウザーまたは個人ブラウザーを使う子が対象です。明示した `ask` と `deny` の規則は引き続き優先されます。親のない起動の承認設定は変わりません。

### 本体 install で Codex plugin を登録

Codex CLI と既存の Codex home がある環境では、通常の install/update が local marketplace と ORRERY Codex plugin を `codex plugin` 経由で登録・更新し、無い環境では plugin の登録はしません。Bridge の service・env・runtime は導入せず、plugin cache は hook 実行に要るものだけにして MCP/daemon の更新では `/hooks` の再承認を求めず、hook の承認は従来どおり Codex の `/hooks` で人が行います。plugin が無い・無効のまま Codex の子を起動した場合は起動を止めず、警告と Reader の理由表示で知らせます。

### 他のエージェントへの配送を止めずに OpenAI dot へ着信を通知

OpenAI dot の常駐アダプター `dot_server` に、`ORRERY_DOT_RUNTIME_DIR` を指定したときだけ有効になる受信口 `orrery-event-sink-v1` を追加しました。`mail-watcher` が `agentstack-persistent-deliver` 経由で通知すると、アダプターは着信 ID を即座に永続化して応答し、ローカルの受信箱の同期、受領確認（ACK）、MCP Events の webhook 配送を非同期で進めます。自動通知の webhook には送り主や件名などのメタデータだけを送り、本文は含めません。未設定時の動作や従来の headless・tmux 配送は変わりません。停止・異常終了後もマニフェストを残し、配送側が終了コード 20 を返すことで同名の tmux セッションへの誤送信を防ぎます。同期のたびに `runtime.verify` で権限を再確認し、名前単位の排他ロックで二重起動を防ぎます。終了時には、自分が作成したソケットとデバイス番号・inode が一致する場合だけ削除します。

### OpenAI dot 連携の日英手動導入ガイドを追加

OpenAI dots を司令塔に複数マシン・5 ハーネスのエージェントと ORRERY Mail でやり取りし、自動着信通知と Dashboard 表示を使う opt-in 機能の日英ガイド `docs/dot-commander.md` と `docs/dot-commander.en.md` を追加しました。概要・`scope_policy` の送受信と隔離・セキュリティ境界・段階別の手動導入・エージェント向けプロンプト例・停止と撤去・既知の制約をまとめています。参照表と ChatGPT MCP の README から案内します。

### 共通指示の更新を Gemini でも `--plan` / `--apply --plan-id` で確認・適用

- `agentstack-gemini-setup` に `--plan` / `--apply --plan-id` / `--json` を追加し、Claude・Codex と同じ 2 段の確認フローで `~/.gemini/config/AGENTS.md` の管理ブロックを更新できるようにしました（既存内容の変更時は端末確認または明示的な `--assume-yes` が必要で、plan ID 不一致や未知編集・不正マーカーは書き換えずに拒否します）。
- `agentstack-gemini-setup --check` / `--check-instructions` が差分検出時にも実行可能な 1 行コマンドを返すようにし、`scripts/install.sh` の更新末尾サマリーで残った harness（dsh と Hermes は起動時に自動追従する旨を含む）と次の 1 行コマンドおよび `--plan` / `--apply --plan-id` 手順を表示するようにしました。

### WSL の Mail から同じ PC の Windows 版 ORRERY に付箋を出せるようにしました

WSL の Mail で `send_sticker` を呼ぶと、表示先を設定していなくても、同じ PC で起動中の Windows 版 ORRERY に付箋を出せるようになりました。出せるのは、Windows 版 ORRERY がその WSL の backend に検証済みで接続しているときだけです。接続していないときは従来どおり `unconfigured` を返します（古い鍵ファイルが残っていて接続できないときは `app_offline`）。どちらも同じ依頼 ID は後から使えます。

Mail は使用者だけが読める世代別の鍵ファイル（所有者・権限・リンクを確認）を読み、要求本体・世代・一度だけの nonce・短い期限を鍵で認証して、loopback の表示専用の入口に送ります。同じ依頼 ID の再送は 1 回だけ表示し、内容が違えば拒否します。窓が実際に見えたことを確認できたときだけ `shown` を返し、時間切れや応答なしは `unconfirmed` です。Mail は返信・ファイルパス・端末操作を受け付けず、Mac と別の機械への既存の経路は変えていません。

### agent のセッションから update.sh を実行しても子の窓の自動表示設定が戻らないようにしました

子の起動・再開時に `AGENTSTACK_AUTO_OPEN_CHILD` を子のセッション環境へ渡すのをやめ、tmux server から引き継いだ古い値も起動時に解除し、必要なときは `env.sh` に保存された値を読み直して自動表示だけを決めるようにしました。子の中で `update.sh` を実行しても、保存した `0` がセッション環境の古い `1` で上書きされません。明示した値と、自動表示の既定・Deck の Open tmux の動きは変えず、Claude / Codex / dsh / Hermes / Antigravity の子が対象です。

### Mail 通知や終了コマンドが入力欄に残る問題を修正

件名や本文にタブを含む Mail 通知を貼り付けた直後に処理が中断しても、次の試行で通知を識別して送信できるようにしました。端末のサイズ変更で `/exit` の確定が拒否されたときは、未送信であることと、終了コマンドだけが候補に残っていることを確認して、一度だけ確定をやり直します。

### `WSL_DISTRO_NAME` の無い環境から install しても WSL anchor が黙って止まらないようにしました

WSL 上で `WSL_DISTRO_NAME` の無い環境（`env -i` 等）から `install.sh` を実行すると、dashboard の unit にその変数が入らず、WSL anchor が何も言わずに起動しませんでした。dashboard が `wslpath -m /` から distro 名を実行時に補うようにし、それでも確定できないときは dashboard の log に理由を 1 行出します。`doctor.sh` の古い・未作成 status の警告でも、原因の候補として `WSL_DISTRO_NAME` の欠落を案内します。

### install の共通指示の案内に、端末が無い agent 向けの更新手順を追加

「managed instructions differ」の案内に、端末が無い agent やスクリプト向けの行を足しました。各 harness の setup を `--plan --json` で確かめ、`--apply --assume-yes --plan-id <plan_id>` で入れます。`--instructions-only` などの対話用の 1 行コマンドは、これまでどおり案内に残ります。

### 手元やペアの Mac に判断待ちの質問を届ける

手元の Mac でも `send_sticker` を使えます。管理対象の指示を更新すると、新しく起動するエージェントに、判断や手作業が必要な質問を会話と付箋に残すよう伝えます。

許可した別の機械から `send_sticker` で、指定した Mac に担当名付きの付箋を出せます。両側で設定するまで無効です。同じ依頼の再送で付箋は増えません。表示できないときは理由を返し、元の Reader に残した質問はそのままです。

### 再生時の承認待ちの読み取りを速くしました

会話ログをまとめて読み込み、承認待ちの記録になり得る行の判定と時刻の解析を軽くしました。古い記録もこれまでと同じ範囲で探します。

### 質問への回答を付箋で読む

`/sticker` に続けて質問すると、回答の要点が指定した Mac の画面に出ます。全文は会話に残ります。Claude Code、dsh、Hermes、Antigravity では `/sticker`、Codex では `$sticker` を使えます。

## 2026.12.10

### 新規 install で operator capability を作成

新しい機械で Computer use の子が「computer use の権限を照会できません。」で失敗する問題を修正しました。`scripts/install.sh` が install root と `runtime` を自分が所有していれば 0700 にそろえ、`runtime/http-operator.json` が無ければ `agentstack-http-operator configure` を 1 回だけ実行して 0600 で作成します。既存の capability は変更しません。作成できなかった場合も install は止めず、理由と手で打つコマンドを 1 行出します。

`agentstack-http-operator configure` は install root の権限で断るとき、traceback ではなく `chmod 700 <path>` してから再実行する案内を 1 行出して非 0 で終了します。

### Antigravity の使用量を既定で表示する

これまでは目印の file か環境変数で opt-in しないと、Antigravity の使用量が何も言わずに出ませんでした。目印は不要になり、`agy` が入っていてログイン済みなら使用量が表示されます。トークンは読まず、手を加えていない `agy` を headless で呼ぶだけなのは変わりません。

### WSL の ego lite の起動条件と Cua Driver の理由表示を修正

Codex と dsh の sandbox・承認設定を ego lite の利用条件から外し、既定の `workspace-write` でも選択できるようにします。Hermes は親付きで管理されたローカル端末を使う場合だけ許可し、Desktop の catalog と `POST /api/spawn` の条件をそろえます。

WSL の interop socket は、画面を使う起動では Windows の Session 0 を避けて利用者の desktop のセッションを選びます。選べないときは、desktop の terminal から WSL を開くよう理由を表示します。

Windows の Cua Driver が「daemon は動いているが答えない」場合は、起動していない場合と区別し、`cua-driver stop` の後に `cua-driver autostart kick` を実行するよう案内します。driver の失敗は覚え続けず、次の catalog 表示で再確認します。WSL のトラブルシューティング（日英）にも同じ手順を追加します。

WSL の Temporary Chrome は、子の環境に `DISPLAY` も `WAYLAND_DISPLAY` も無いとき `--headless` で起動し、画面の無い service 起動でも使えるようにします。

Windows の Node.js で起動する My Browser の MCP には、画面の道具と同じ対話セッションの `WSL_INTEROP` を渡し、systemd 起動の子でも Windows のブラウザーに接続できるようにします。Codex の `required` MCP が起動時に落ちてセッションが終了する問題も、これで解消します。My Browser の選択肢は macOS と同じく WSL でも Chrome・Brave・Edge の 3 つを表示し、接続できない場合は readiness の理由で案内します。harness の準備に失敗したときは、実際の選択エラーを launcher のログに残します。

### Codex の子で承認した hook を利用者の設定に引き継ぐ

Codex の子は子専用の `CODEX_HOME` を使い、終了時に削除されるため、子で「Hooks need review」を承認しても次の子でまた確認が出ていました。人が子で承認した `hooks.state` だけを利用者の `config.toml` に写し、子の cleanup 直前と新しい子の起動時に引き継ぎます。利用者のコメントや他の表はそのまま残し、変わるのは末尾に足す表と、同じ id で hash が違う表の `trusted_hash` 行だけです。製品が自動で書いた承認は写しません。写せなくても子の起動と cleanup は止めません。

### Codex 0.175 の作業中を「作業中」と表示する

Codex 0.175 は入力欄の上下に罫線を引き、細い画面では状態の行が作業フォルダーの途中で折り返します。この 2 つがあると、`• Working (… esc to interrupt)` が出ていても作業中と判定できず、一覧で待機中に見えていました。入力欄の罫線を状態の行と区別し、作業フォルダーの途中での折り返しも読めるようにしました。待機中の画面は待機中のままです。

### Antigravity CLI 1.5.27 の現在のターンに追加入力

- 管理ランチャーで起動・再開した Antigravity CLI 1.5.27 でも、標準のキー割り当てで作業中のターンにメッセージを送れます。

### Antigravity の初回依頼と ORRERY Mail の送信を改善

- 起動準備の後に初回依頼の受理を待つ時間を確保し、画面操作と Chrome を同時に選んだ場合も ORRERY Mail を送れるようにしました。

### ライセンスを Apache License 2.0 と Commons Clause に変更

- ORRERY Telemetry のライセンスを Apache License 2.0 と "Commons Clause" License Condition v1.0 に変更しました。使う・変える・移植する・fork する・無償で配る・plug-in やサービスを作ることは許可なくでき、ソフトウェアまたはその価値の全部か大部分がソフトウェアから来る製品・サービスを売るには許可が必要です。
- これまでの版は PolyForm Perimeter License 1.0.1 のままです。同梱の AgentMail 由来の部分は元のライセンス（MIT と OpenAI/Anthropic Rider）のままです。

### スマホの Session controls と ego lite を直しました

- スマホの Session controls で ego lite を選べるようになり、ego lite の agent も開けるようになりました。
- 動いている agent の Browser を ego lite に変える操作も受け付けるようになりました。
- Hermes の Telegram で Secret Service の項目が無いとき、起動が落ちなくなりました。

### ego lite の作業スペースを別の実行で閉じる手順を修正

子エージェントへの案内で、作業スペースを作るときに割り当てられたプロファイルを指定し、作業後は同じ名前で開き直して終了する例を示します。開き直すときはプロファイル ID を省くので、既存のスペースを閉じる操作が拒否されません。

### Hermes への Mail が届かない不具合を直しました

- 狭い pane の Hermes で、入力欄の案内文を下書きと見誤り、Mail の配送が拒否されていました。

### 図が動く間の雲を軽くしました

- 図の配置が動いている間は、雲を毎回ぼかし直さず、画像を伸び縮みさせて動かします。GPU の負荷が約半分になり、図が約 4 倍早く落ち着きます。

### dashboard の名簿の取得を軽く

- macOS で process の起動日時を 1 回の呼び出しでまとめて読み、系譜の検索が索引を使うようにしました。

### Mini Graph の雲を画像にして使い回す

- 機械ごとの雲を、形が変わらない間は画像にして使い回し、毎フレームのぼかしの処理を減らしました。

### tmux の一覧を 1 回で読む

- dashboard が表示に使う tmux の session・pane・client の一覧を、1 回の呼び出しで読むようにしました。

### dashboard の定期の取得を軽く

- 画面を更新するたびの tmux の呼び出しを 1 回にまとめ、別の機械との Mail の線を引く query を索引で引くようにしました。

### instance scope での濁点付きファイルの予約

macOS の APFS／HFS+ で同じファイル名の Unicode 表記が変わっても、絶対パスで取得したファイル予約を編集時に照合できます。[絶対パスの予約](docs/absolute-reservations.md)

HFS+ で補助平面の文字を含む別名は個別に予約でき、編集後の遅延解除は親ディレクトリが移動しても予約 ID で処理します。解除件数が合わなければ失敗ログに記録します。

### Codex の追加入力がキューにある間も作業中と表示する

Codex 0.172 が Linux や Windows で表示するキューのキー案内に対応しました。進行中の作業があるときは、名簿と別の機械の Reader に作業中と表示されます。

### スマホの History で HTML のファイルを browser の新しい tab で開く

- History の `.html` のファイルを押すと、文字としてではなく、ページとして browser の新しい tab で開きます。中の script は動きますが、外への通信はできません。

### 委任時の Codex モデル選択と作業フォルダを修正

- Codex の子をモデル指定なしで委任すると、設定済みの既定モデルを解決します。Codex が起動時にモデル移行画面を表示した場合は、起動を失敗として返し、別のモデルを選ぶよう案内します。
- 委任で API を使う場合は、親の作業フォルダを子の既定にします。`--dir` で子のフォルダを指定した場合はその指定を優先します。

### スリープ中の別マシン宛てを含む Mail の送信結果を返す

- 手元の宛先へ先に配送し、別マシンへの送信はマシンごとに並行して最大 5 秒待ちます。混在送信では確認済みの配送だけを `count` に含め、到達不能、未確認、期限内に送信できなかった宛先は `errors` に返します。

### Claude 子エージェントの背景タスク待ちで launcher が誤通知する問題を修正

Claude 子エージェントが背景タスクの完了を待つために応答を区切った場合は、launcher が監視を続けます。報告の送信が失敗した場合や、親以外の宛先にだけ届いた場合も、背景タスクがすべて完了した後の応答まで確認します。親への報告が届かないまま作業が終わったときに未報告を通知します。

### 子の起動に使う親とフォルダーの案内を改善

手元の親の登録トークンを ORRERY Mail で照合してから子を登録します。トークンが失効している場合は、子の名前を予約する前に起動を止めます。指定した名前の親のトークンが手元にない場合は、別のコンピューターの親を `名前@peer` で指定する方法と、設定済みの peer ラベルを案内します。作業フォルダーの指定が許可範囲外の場合は、有効なフォルダーの一覧を返します。

### 待っている prompt を relay とスマホから今の turn に割り込ませる

relay が端末の queue の表示を通すようになり、別の機械の agent の queue も見て割り込ませられます。スマホの Reader にも PC と同じ稲妻が付き、押すとその prompt を今の turn に入れます。古い backend では普通の送信に戻ります。

### Linux／WSL で孤児になった自動化ブラウザを閉じる

Linux／WSL では、持ち主の終了を確認できると、Dashboard と同じ UID の `systemd --user` に引き取られた自動化ブラウザも閉じられます。

### 1 つの Mail トピックを、宛先ごとの既読・確認つきで読む API を追加

Dashboard API 80 で `GET /api/mail/topic?topic=&limit=&before_id=|after_id=` を追加しました。トピックのメッセージを message id で前後に送り、各メッセージに宛先全員の種類（to・cc・bcc）、既読と確認の時刻、`thread_id` を付けて返します。`after_id` は古い順に返すので、`limit` を超える新着も取りこぼしません。この機械の Mail だけを読み、bcc の宛先を含むため接続先への中継からは読めません。トピックごとに掲示板を持つアドオンが、二者間の `/api/edge-messages` を組ごとに集めずに済みます。

関連: #958

### dashboard demo で新規エージェントの一覧が 503 になる問題を一部修正

`scripts/dashboard-demo.py` が複製する payload に `hooks/child_tools.py` と `hooks/child_resume.py` を加えました。demo の `/api/spawn-names` が helper の欠落で 503 を返さなくなります。

### 畳まれた承認の画面を人の操作待ちとして数える

- Claude Code の長い Edit・Write・Bash の承認（footer が「Tab to amend · Esc to cancel」の順で、選択肢が折り返す画面）が「wait」ではなく承認待ちになり、親への通知も届きます。
- 狭いペインで見出しや操作案内が折り返した Codex のコマンド承認も、承認待ちとして表示され、親に通知されます。

### Claude の認証回復後に使用量を再取得する

Claude Code の認証情報が存在していても使用量 API から認証を拒否されることがあるため、認証情報の欠落とは区別します。同じアカウントの認証情報が更新されたことを確認できた場合は、通常の取得間隔を待たずに一度だけ復旧確認を行います。HTTP 429 の待機時間とアカウント切り替え時の分離は維持します。

アカウント切り替え後に拒否された認証が更新され、その再取得が 429 や時間切れで失敗した場合も、新しいアカウントから認証の通った応答を一度受け取るまでは前のアカウントの status line の値を表示しません。

### マシンの負荷と自動化ブラウザ

API 79 で、macOS と Linux／WSL の負荷、メモリ、`/tmp` の空き、自動化ブラウザを取得できます。エージェントの子孫として観測され、PID 1 に引き取られた自動化ブラウザは、持ち主の終了を確認できた場合にローカル接続から閉じられます。飽和が続くと、稼働中の子を持つ統括エージェントに負荷の高いプロセスを Mail で知らせます。送信が明示的に拒否された場合は次の候補に送ります。[API リファレンス](docs/api.md#machine-resources)

### Peer Mail 経由のマシンリソース

API 79 では、手元の Dashboard から Peer Mail で接続した機械の負荷、メモリ、`/tmp` の空き、自動化ブラウザを取得できます。孤立した自動化ブラウザの終了要求も中継し、接続先の機械が終了条件を再確認します。[API リファレンス](docs/api.md#machine-resources)

### マシンの GPU 使用率

API 79 は、取得できる macOS と Linux／WSL の GPU 使用率をマシンリソースに追加します。複数の GPU がある場合は最大の使用率を返します。Peer Mail で接続した機械でも取得できます。[API リファレンス](docs/api.md#machine-resources)

### 自動化ブラウザの持ち主の判定

親プロセスから持ち主を確認できない自動化ブラウザは、作業ディレクトリが属するエージェントの worktree から持ち主を確認します。稼働中のエージェントが起動したブラウザは、PID 1 に引き取られた後も終了対象から外れます。[API リファレンス](docs/api.md#machine-resources)

別の機械へのマシンリソース中継では、宛先 Dashboard に 4 秒、中継全体に 5 秒の期限を設けます。

### Fresh の終了記録を公開直後から安全に読み取る

- 一時ファイルのハードリンクを公開した直後に読み取り側が複数リンクとして拒否する競合を修正します。macOS/Linux の上書き禁止の原子的 rename を使い、既存の記録の保護と所有者・権限・リンク数の検証は維持します。

### 子の生死が分からないときは消さない

`tmux has-session` が不明を返した場合は、生きていないと見なして片付けていた動作をやめました。確かめ直しても不明なら、session・登録・作業 folder を残して `runtime/spawn_incidents.log` に「unknown」と記録します。

### 別の機械の cockpit から、端末の大きさ合わせと遡りを中継する

端末の preview が見る側の桁と行（`cols` / `rows`）を運べるようにし、キー送信に PageUp / PageDown と wheel を足しました。同じ機械の cockpit が対応しているときだけ capability に `viewport` が付き、見る側はそのときだけ新しい項目を送ります。取得の回数は増えません。

### `LC_ALL=C` の環境で起こした子が起動直後に消えないように

tmux 3.8 は UTF-8 でない client に TAB を `_` で返すため、`LC_ALL=C` の shell から起こした子は生きているのに「session が無い」と判定され、launcher が片付けていました。tmux を呼ぶときの client の locale を UTF-8 にそろえました（子の session と tmux server の locale は変えません）。

### Antigravity の New agent を effort high 選択済みで開く

- New agent とスマホの Antigravity 起動フォームは、effort の既定値 `high` が選ばれた状態で開き、そのまま Launch できます。別の effort を選べばその値で起動します。スマホで effort が任意の経路では、未操作のまま起動すると選んだモデルの既定値を使います。
- Antigravity の `effort_default` を `high` にしました。`effort_required` は `true` のままで、effort 無しの API 要求は従来どおり拒否し、`gemini-4-neon-high` / `medium` / `low` を 1 つのモデルとしてまとめる表示も維持します。

### 狭い pane でも Antigravity の承認と質問を「need you」に

- MCP の「Allow calling this tool?」は、見出しから controls までを選択肢番号で区切り、折り返しを含めて 6 択と照合します。50 桁で tool 名が途中で折れる場合も検出します。
- 「Run this command?」も、50・36 桁で controls と status が切れる場合に検出します。
- 36 桁で controls と status の行が切れる場合も、Antigravity の質問カードを question として検出します。

### Claude Code が会話を別の session に移しても、Reader が続きを読む

Claude Code は会話の途中で、続きを新しい session の記録へ移すことがあります。これまでは移る前の記録を読み続けたため、Reader がその時点で止まり、送った message も受け取りの確認が付きませんでした。移った先をたどり、Reader・履歴・再開が続きの会話を使います。起動時に選んだ tool の制限は、移った後の再開にも引き継ぎます。

### スマホの Mail の「全文」が別の Mail を出すのを直しました

- 同じ件名の別の Mail の本文を「全文」として出すことがありました。preview が空、時刻が無い、±600 秒の候補を全部確認できない（20 件超・page の境目）、600 秒より離れた候補しかない、読めない候補がある、一致が 1 つに決まらないときは「Full Mail unavailable.」と出します。
- 一致は preview 全体（正規化後、末尾の省略記号を除く）が本文で始まる場合だけです。
- 件名・本文・切り詰め状態が同じ再送は、同じ Mail として扱います。
- 本文が記録に無い card は、「全文」ボタンを出しません。

### 親のいない session の Mail 道具を Claude と同じにする

親のいない direct binding だけ、session-bound proxy が Claude の直接接続と同じ
ORRERY Mail の道具を出すようにしました。親のある子は今の 11 個のままです。

- `AGENTSTACK_PROXY_STANDALONE=1` を明示した standalone 起動だけが広い面を得ます。
  親の環境変数が無いだけでは広げず、判定できない Codex App bridge も 11 個のままです。
- 固定する引数（自分の名前・project・token）は 1 つの表から dispatch と schema の
  両方に適用し、上流 schema からはその引数を隠します。`reserve_files` などの
  既存名は残し、同じ働きの上流名は二重に出しません。
- `register_agent` / `macro_start_session` / `ensure_project` は、別の名前・project・
  token を渡す呼び方を拒否します。`register_agent` などの返り値からは
  `registration_token` 系を redact します。
- `retire_agent` / `unretire_agent` は自分だけ、contact 系は自分の側だけを固定します。
- standalone の Claude/Codex/Antigravity/永続 profile では 28 個を出したまま、
  `macro_contact_handshake`・`search_messages`・`summarize_thread`・
  `retire_agent`・`unretire_agent` の 5 つだけ自動承認から外します（Claude
  トップレベルと同じく確認を出します）。承認一覧は
  `hooks/child_resume.py` の `PARENTLESS_APPROVED_TOOLS` 1 つが正本です。
  親のある子の承認一覧は変えません。

固定引数の表の全行、別名の拒否、秘密の非表示、起動経路ごとの standalone 判定を
試験で固定しました。Codex App bridge は bootstrap 前には root と child を区別
できないため、狭い方（11 個）に倒しています。

### Antigravity の Exit と既定のモデルを直す

入力欄に `/exit` が残って候補一覧が開いたままの Antigravity は、画面の Exit をやり直しても終了できませんでした。選択中の候補がちょうど `/exit` のときは、貼り直さずに確定します。

Gemini の既定と予備のモデルを `gemini-4-neon-{high,medium,low}` にしました。`agy models` が読めるときは、一覧にないモデルでの起動を拒否します（黙って別のモデルで動かさない）。

### Antigravity の top-level を Claude と同じ統括の入り口に

`agent-start-gemini` は、素の起動でも New agent の親なし起動と同じ `--settings`（管理対象の ORRERY Mail tool の許可と statusLine）を渡し、`AGENTSTACK_GEMINI_INTERACTIVE=1` で起動します。`--mode accept-edits` と `command(*)` は端末 sandbox の off を選んだときだけ、`on` は `--sandbox` のみです。`AGENTSTACK_CHILD_SANDBOX` は top-level では見ません。`~/.gemini/antigravity-cli/settings.json` は丸ごと渡さず、Antigravity 自身に読ませます。

New agent の Hermes には権限の選択（Use setting / Workspace / Full access）を追加し、未指定なら従来どおり `AGENTSTACK_CHILD_SANDBOX` に従います。選んだ Workspace / Full access は保存し、resume でも維持します。fresh ではこの選択肢を拒否し、画面も Fresh では隠します。dsh と Hermes の子の PATH にはインストール先の `bin` を前置し、`agentstack-protected-roots` などを Claude / Codex と同じように使えるようにしました。tmux 外の起動で settings を含むコマンドが壊れないよう、生成する INNER の引用も直しています。`delegate` skill の待ち方と予約 tool 名も 5 harness 向けに直しています。

### Gemini も Claude・Codex と同じ管理指示と Mail 設定を使う

tier1 install は `agentstack-gemini-setup` で `~/.gemini/config/mcp_config.json` の
`orrery-mail`、利用者 hook、共通の管理指示 `~/.gemini/config/AGENTS.md` を設定します。
Claude と Gemini の両方が未設定なら Claude の MCP 登録の 1 回の承認で両方に適用し、
Gemini だけ未設定なら Gemini の承認を求めます。設定済みの Gemini は承認なしで更新します。
別の `--configure-mcp` は要りません。
指示 block は project scope でも書き、cutover で instance scope に変わったときは
既知の block を置き換えます。中身は Claude・Codex と同じ共通指示で、子の Gemini も
この全体 file から読むため、workspace の rule には重ねません。

install 後の案内、`agentstack-doctor`、子の起動は同じ block を確認します。空の
`mcp_config.json` でも設定でき、他の server と top-level key は保ち、uninstall は
管理分だけを消します。

`codex/AGENTS.md` の `delegate` の説明は harness 共通にし、`$delegate` などの
Codex だけの書き方は Codex の節へ移しました。更新前の template は
`instruction_templates.json` に残すため、既存の管理 block は編集扱いにならず
legacy として更新できます。

### Mail を送るたびに、止まった agent の行を全部作り直していたのを直しました

- 止まった agent の行は、Mail の DB の書き込み（`-wal`）が動くたびに全部作り直されていました。agent が 1 通送るだけで、600 体の fixture で 594 体が作り直しになっていました。
- 行の作り直しは、その agent の登録と状態が変わったときだけにしました。Mail を書いた直後の一覧は 268 ms から 127 ms になりました。

### NETWORK を差分更新にし、閉じている間は本当に止め、DECK を外す

NETWORK は poll のたびに全部の node と edge を作り直し、力学も再点火していました。600 体・Mail 4,000 件の fixture では、1 回の更新が平均 224 ms でした。変わった node の属性だけを更新し、edge は組が同じなら数と幅だけを直すようにして、48 ms になりました。全体の作り直しは、node の増減や edge の組が変わったときだけです。

`net-pause` は、これまで poll を止めるだけで、走っている力学・Mail の彗星・CSS の animation は動き続けていました。pause で rAF と彗星を止め、animation も止めます。resume で戻ります。

カード表示（DECK）と、その切り替えを外しました。古い `?view=deck` のリンクは NETWORK を開きます。

### 何もしていないときの dashboard の CPU を下げました

- 終了した agent の履歴は、その会話記録と Mail の DB が変わったときだけ読み直します。
- スマホへの通知の見張りと、止まった turn の見張りは、動いている agent だけを見ます。
- 一覧を作り直す 1 回の中で、同じファイルを何度も確かめないようにしました。

### 別の機械の ORRERY から、この機械の agent を Exit できるように

スマホと同じく一回限りの許可を取ってから止めます。止めてよいかはこの機械が決めます。peer Mail も変わるため、入れるときは Mail の更新が必要です。

### 子エージェントのファイル読み取りと一括編集の指示を選べるように

Claude Code・Codex・Antigravity・dsh・Hermes の標準起動で、ファイルのまとめ読みと予約を取った一括編集の指示を追加できます。既定はオフです。起動 API の世代を 75 に更新しました。

### スマホ Reader の Mail カードで宛先の名前を隠さない

送信者と同じ行に収まらない宛先を、`data-mode=icons` で顔だけにせず、送信者の次の行へ折り返して顔と名前を並べるようにしました。折り返した行にも収まらない場合は宛先ごとに折り返し、1 つの名前が行より長いときだけ末尾を省略します。1 行に収まる場合は従来どおりで、宛先が 1 体のときの表示、時刻の位置、タップで相手の会話を開く動作、Mail の糸の位置は変わりません。`+N` の省略表示は廃止しました。

### スマホのグラフで役割の札が文字に合うようにする

- 拡大時に文字の実寸で枠を合わせ、エージェントの状態が変わっても文字を枠の手前に表示します。長い役割には末尾に「…」を付け、全文は Reader のエージェント詳細で確認できます。

### Change effort for running dsh and Hermes agents

The dashboard applies supported effort changes to the next request in the same conversation. Cards explain when the model offers no selectable effort or its capability data is unavailable. Dashboard API generation 74 adds `effort_unavailable` to the agent roster.

### デスクトップから別の機械のターミナルへ入力

- 別の機械の cockpit から届いたキー（名前付きのキー・文字・制御文字）を検証してから pane に渡し、送信の受領の詳細を返します。キーを断るときは理由を返します。

### エージェント一覧の更新を軽く

- インスタンススコープの Dashboard で、現役一覧の更新時は終了済みエージェントのカード情報を全体一覧が必要になるまで読み込みません。
- Codex のロールアウトは、起動フックと同じバイト上限で先頭のメタデータを確認します。一覧のバインド確認とカード表示は、同じファイル版の読み取り結果を再利用します。
- Claude の保存済みツール設定と dsh／Hermes の接続設定の検証では、同じファイル版の検証コードを再利用します。
- 終了済み行のカードと再開判定でファイルの確認結果を共有し、変更のない補助ファイルの再読み込みを減らしました。
- dsh の履歴照合は、1回の照合で確認済みのランタイムディレクトリを使い、応答前に現在の場所を確認します。

### Codex App bridge と決定的daemonの health_check 連打を止める

Codex App bridge の wake は、binding ごとに delivery DB へ接続するたび `active_instance_id()` で `health_check` を打っていました。旧既定の 0.25 秒 poll と6 session では5秒に240回になります。`AgentMailClient` が直前の成功を最大5秒（`INSTANCE_CACHE_SECONDS`）再利用し、失敗は覚えないようにしました。隔離したMailと6 bindingの実wake tickでは、5秒あたり240回から1回（0.2回/秒）になります。wake の既定 poll も 0.25 秒から1秒へ上げました（coalesce は2秒のまま）。

決定的daemonも、呼ばれるたびに `health_check` と自分の `whois` をHTTPで打っていました。直前の成功から最大5秒（`VERIFY_TTL_SECONDS`）だけ再利用し、`runtime_status` は窓の間、profileとconnectionのlocal値だけを返します。隔離したMailで連続100回の通常呼び出しを数えると、`health_check` は100回から1回になります。

安全のためmanagement socketのinspectは各callで続け、binding・credentialの世代・instanceの変化は待ち時間なしで拒否します。HTTP側だけのinstance不一致と自分のwhois rowの変化は最大5秒遅れます。どの照合失敗でも覚えを捨て、次のcallで必ず照合し直します。peerのwhoisとsend直前のrow確認は変えていません。

### Changed

- The phone can send a message with line breaks. Enter adds a line, and the message is sent as one turn after Review and Send once. Pasted CRLF, CR and Unicode line separators become plain line breaks, and only trailing line breaks are dropped. Answers to a question or an approval, and steering the current turn, stay one line.

### 別の機械のエージェントを親に指定して子を起動

起動 API の `parent` に `名前@機械` を指定すると、Peer Mail で接続した機械のエージェントを親にできます。子からの完了報告や入力待ちの通知は親の機械に届き、両方のダッシュボードのピア一覧から親子関係を参照できます。

別の機械にいるエージェントの role も Peer Mail 経由で更新できます。変更は対象エージェントがいる機械のダッシュボードに保存されます。Telemetry API 73 で role 更新のエンドポイントと `parent_party` を追加しました。

### スマホの Graph で、別の機械どうしの Mail も DEMO 中に光る

別の機械の agent どうしが交わした Mail は、手元の graph の送り手・宛先に居ないため、彗星が飛びませんでした。peer snapshot の配信済み message を同じ彗星の列へ流し、件名はその message のものを使います。DEMO 表示の伏せ字は、件名・agent 名・機械名にもそのまま掛かります。

peer snapshot の取得が返らないまま次を止めないよう、9 秒で打ち切って次の周期で取り直します。Activity を開いていない最初の画面でも、2 台目以降の雲・agent・Mail の光が出ます。

### 他の機械の端末を開いている間もエージェント一覧とグラフを再利用

スマホで他の機械の端末をプレビューしても、中継元のダッシュボードはエージェント一覧とグラフのキャッシュを保持します。プレビューのポーリングが表示の組み立てと重なっても、組み立て済みの結果を使えます。

### 別の機械の Mail と installer の取りこぼしを直す

- dashboard の相手機械設定で `cert_sha256` が書かれていて 64 桁の 16 進でない場合は、その相手機械を使わずに飛ばすようにしました。省略時はこれまでどおり証明書から fingerprint を作ります（`dashboard/server.py`）。
- 別の機械の会話では、`@` の無い Mail の相手をまず `名前@その機械` で解決し、`名前@手元の機械` は手元の agent として開きます（`dashboard/mobile/conversation.js`、`dashboard/mobile/mobile.js`）。
- network view の edge drawer は `名前@label` の形だけを追加で受け付け、手元の DB に残る別の機械の相手との Mail を双方向に返します。ほかの API の名前検査は変えていません（`dashboard/server.py`）。
- 別の機械の Reader では 16 MiB を超える PDF・動画を開けない制限を `docs/peer-mail.md` と `.en.md` に書きました。
- スマホの一覧で別の機械の Mail を押したときも relay を保ち、手元と別の機械のペアでは先頭がどちらの機械かで Forward/Reverse を切り替えます（`dashboard/mobile/mobile.js`）。
- installer は `uv` が PATH に無いとき `$HOME/.local/bin/uv` と `$HOME/.cargo/bin/uv` も探し、見つけた path を preflight と provisioning の両方で使います（`scripts/install.sh`）。

### PC の画面で別の機械どうしの Mail を開く

- ネットワーク図で同じ別の機械の 2 人の線を押したときは、PC の drawer がその機械へ `/api/edge-messages` だけを中継し、`@機械` を外した名前で 1 本のスレッドを開きます。中継は GET だけ、2 つの名前と 80 件までの limit に限ります。

### 機械を表す既定の形の印を消し、色だけで見分ける

- ネットワークの雲・機械の見出し・端末やスマホの機械バッジから既定の ▲ ■ ◆ ● などの形を消し、機械名と色（利用者が自分で選んだ絵文字はそのまま）だけで表示します。

### スマホの New agent で起動する機械を選べるようにする

- 端末の New agent に機械の名前と色の列（選んだ絵文字があればその絵文字）を足し、既定の手元はそのままに、別の機械を選んだときは model・フォルダ・effort の候補をその機械の `/view/spawn` 系から取り直して起動し、結果と確認画面に名前と機械を出して、その機械の会話や terminal をそのまま開けるようにしました。中継で通すのは `/view/spawn` 系の 4 GET と 1 POST だけで、待ち時間を延ばすのもこの経路に限り、途中で切れても receipt の再照会で結果を確かめられます。

### スマホの Reader で DEMO 中も inline code の絶対 path を開ける

DEMO 表示が on のとき、返信本文の絶対 path を link にしていませんでした。3 条件（inline code・空白入り folder・DEMO on）を 1 つずつ変えると、DEMO on だけで link が消えていました。表示は伏せ字のまま、`path-probe` には元の path を送り、押すと元の path で既存の preview を開くようにしました。inline code の見た目と、実在しない `/compact` などの code はそのままです。

### スマホで手元と別の機械のあいだの Mail を 1 本の一覧で開く

- 片方が手元・片方が別の機械の線は、手元の Reader が受信した行と相手の機械の Reader が受信した行を、それぞれの受信の行から取り、時刻順に合わせて表示します。`@機械` の shadow 名は、その線を指定した読み出しだけに通し、ふだんの一覧には出しません。

### スマホの Mail で Older を開いたまま最新に戻らない

ほかの機械の Mail を Older で遡っている間、定期の最新取得が一覧を作り直して最新に戻していました。期間と対象の機械が同じ間は古いページを保ち、Newer で戻り切ってからは今までどおり更新します。

### スマホのグラフに Mail の線とコメットが出ない不具合を修正

- Mail の履歴が多い環境で、一覧の問い合わせが 2 秒の上限で打ち切られていました。表をつなぐ順番を固定します。

### スマホの待機中に 50 ms を超える long task を出さない

- Activity の一覧は行ごとに要素を使い回し、同じ snapshot や同じ Mail 応答では描き直しません。新しい Mail や状態変化があった行だけを足します。
- Graph の作業中／待機中メニューは、文脈残量が変わったときに行を作り直さず meter だけを更新します。
- node を作り直さない poll では、ring animation の位相を読み取りません。
- 時刻表示は `Intl.DateTimeFormat` を 1 つだけ作り、行を組み立てるたびに作り直しません。

### スマホのミニマップを snapshot のたびに作り直さない

- 名前と状態が変わらない agent の node は、snapshot が届いても同じ SVG 要素のまま更新します。文脈残量の変化は arc の dash だけを描き直し、並びが変わっただけの spawn や同じ内容の peer snapshot では再構築しません。
- 似顔絵のない agent は、画像の読み込みが失敗するまで `image.pimg` を表示しません。似顔絵のある agent の表示は変わりません。

### スマホのグラフ描画中に毎フレーム layout を測らない

- マシン名のクラウドラベルは、文字か font が変わったときだけ `getBBox` で測ります。同じ文字列を毎フレーム測ると、同期 layout が発生していました。
- SVG の表示サイズは `ResizeObserver` が知らせるまで保持し、`getBoundingClientRect` を毎フレーム呼びません。
- window の `resize` では、`applyView()` より先に cache を捨てます。回転直後に古い寸法を読んで再配置しない、という穴を塞ぎます。
- 非表示中の 0×0 は覚えません。表示直後に同期で `fit()` しても 354×350 の fallback になりません。
- 同じ `viewBox` と zoom 表示は書き直しません。
- 28 node の DEMO 相当の測定では、グラフが落ち着いた後の long task は CPU を 4 倍に絞っても 0 でした。配置が動いている間は、まれに 50 ms 前後が残ります。実機では未確認です。

### スマホの一覧に別の機械の Mail を混ぜる

- ≡ の一覧は、手元とつながっている機械の `/view/mail` を機械ごとの cursor で読み、受信の行を時刻順に 1 本へ合わせます。行は名前だけを出し、名前ごとにその agent のいる機械の色（手元は手元の機械の色）にし、機械名は title／aria-label に置きます。不通の機械は一覧の上に小さく出します。相手の作業の履歴は混ぜません。

### dashboard が同じ入力の読み直しと compile を繰り返さない

- `~/.claude.json` の解析結果を file の版ごとに共有し、roster のたびの再読をなくしました（`dashboard/server.py`）。WSL の `wslpath -u` も同じ Windows path の成功結果を覚え、失敗は次の観測でやり直します（`hooks/child_tools.py`）。
- `mail_signals.session_names()` は `runtime_tmux.py` を 1 回だけ `runpy` で読み、以後は同じ code を使います。session 一覧や設定判定は毎回取り直します（`dashboard/mail_signals.py`）。

### スマホのグラフから別の機械どうしの Mail を開けるようにする

- 別の機械の 2 人をつなぐ線を押したときは、その機械の Reader に `@機械` を外した名前で問い合わせ、一覧と本文の両方を同じ画面で開きます。中継で読める GET は `/view/mail` と `/view/message` だけを増やします。

### スマホのグラフの右上の操作を goo menu にまとめる

- 選択・検索・設定・全画面の 4 つを 1 つの丸に畳み、押すと液体のように分かれて開くようにしました。

### スマホの Reader で返信の絶対 path と show_files の file を開ける

- `/Users/…`・`/home/…`・`~/…` の絶対 path を PC の cockpit と同じ `path-probe` / `path-image` で link にし、Markdown は読める表示、画像はそのまま開けるようにしました。`show_files` で示した file の chip も既存の preview を開きます。

### スマホの Reader で inline code の長い path を開く

バッククォートで囲んだ path が `、` や `。` などの全角の句読点を含むと、そこで打ち切られて実在しない候補になり、link になっていませんでした。inline code の中身全体が `/` か `~/` で始まるときは中身全体を 1 つの候補にし、実在する一番長い先頭部分を link にします。後ろに引数が続く場合は今までどおりで、地の文と fenced code の扱いは変わりません。

### macOS で旧ユーザー指示ファイルの移行が provenance 属性の付与で止まる問題を直す

macOSで旧ユーザー指示ファイルを更新するとき、OSが新規一時ファイルに付与する `com.apple.provenance` 属性だけが増えても移行を続けられるようにしました。既存の拡張属性、ACL、権限、指示文本文の検査は維持します。

### role の絵文字を廃止

dashboard の role annotation から絵文字を外しました。role はテキストだけで保存・表示し、`/api/annotate` や spawn が受け取った `emoji` は保存も表示もしません。保存済みの `annotations.json` に残る絵文字は読み取り時に無視し、移行は行いません。role 本文に利用者が書いた文字は変更しません。マシンの目印としての絵文字は対象外です。delegate skill と同梱の demo も絵文字を生成しなくなりました。

### 実行中の effort を Claude Code・Codex・Antigravity でも変更

- 画面の effort slider から、実行中の Claude Code は `/effort`、Codex は `/model --reasoning=`、Antigravity は `/effort` を既存の pane 送信ガード経由で送り、次のリクエストから適用します。Hermes は起動時の値のままです。

### スマホからも My Browser を使う

- New agent のブラウザー欄に Settings で選んだブラウザーと接続状態を表示し、選択したブラウザーで起動します。Reader と Session controls の表記も My Browser に揃えます。

### スマホでエージェントのアイコンを再利用

- 取得できたエージェントのアイコンをブラウザーのキャッシュから再利用し、画面を開き直すときの再取得を減らします。

### スマホの Reader から参照付きで送信

- 「参照を付けて送信」で引用付きの入力が端末に届きます。送信を始める前のエラーでは下書きが戻り、端末から受領の応答が時間内に返らない場合は「Outcome unknown」が表示されます。

### Dashboard の起動確認を軽量化

インストールと systemd 起動時の Dashboard 確認に、エージェント一覧の代わりにバージョン API を使います。セッションや履歴が多い環境でも、一覧の生成を待たずにサービスの応答を確認できます。

### Mail 通知の待ち時間を短縮

- tmux の宛先、セッション設定、画面の事前確認をまとめ、通知前のプロセス起動を減らしました。
- Linux では `inotifywait` があれば signal をイベントで検出します。無ければ2秒間隔で確認します。

### Mail 通知の待ち時間を短縮

- watcher は一時ファイルから signal への rename を検出し、pane を確認して通知を貼り付けます。Linux では受信者フォルダを配送後も残し、次の通知から既存の inotify watch を使います。

### Dashboard 起動時のエージェント一覧生成を共有

起動直後の通常の `/api/agents?scope=live` リクエストは、既定の履歴期間で停止監視と一覧の生成を共有します。リクエストが来ない場合も停止監視は自分で一覧を取得し、通常の確認間隔で停止を検出します。

### ソケット指定のない `tmux kill-server` を拒否

agent のシェルは `$TMUX` を持つため、`TMUX_TMPDIR` を変えただけの `tmux kill-server` は全 agent が入っている既定の server を止めます。`-L` か `-S` の指定がない `tmux kill-server` を、実行前の hook で拒否するようにしました。隔離した server は `tmux -L <名前>` で作って片付けてください。Codex では、plugin の hook を `/hooks` で承認した場合に効きます。

### インスタンススコープ移行後の子エージェント登録

`agentstack-preregister-child` は Mail の `whois` が返すエラー種別から名前の空きを判定します。新しい Mail では移行前の別プロジェクトに属する名前を候補から外し、Mail に接続できない場合や認証に失敗した場合は事前登録を中止します。エラー種別を返さない古い Mail では従来どおり文言で判定し、区別できない応答は空きとみなしません。

### Tests

- Reserve the isolated global HTTP fixture socket through child startup to avoid parallel-worker port reuse without weakening real HTTP assertions.

### Tests

- Wait for the asynchronous notification signal before exercising the real Claude PostToolUse hook; retain notification content and delivery-completion assertions.

### オプトイン隔離 Peer Mail の HTTPS 配送・`.signal` 自動起床・最小 CLI と検証ランブックを追加

既定オフのまま既存ローカル ORRERY Mail（ツール一覧・スキーマ・テーブル・`fetch_inbox`/`since_id`・稼働中サービス）を変更せず、明示的オプトイン（`--peer-mail-config`）で 2 台の `instance` スコープ ORRERY Mail 間を結ぶ最小構成の Peer Mail 基盤と公開ドキュメントを追加しました。

- **双方向認証付き HTTPS 直接 push と DB/インスタンス拘束**: 明示的非ワイルドカード IP にバインドする TLS 1.2+ リスナー（ECDSA P-256 IP-SAN 証明書 SHA-256 ピン留め・ワーカー単位のハンドシェイクタイムアウト）上で単一現行 HMAC-SHA-256 鍵と 120 秒リプレイ防止を検証し、通常 Mail と同一の DB・`instance_id` に拘束したうえで `address-confirm`・`push`・`receipt` を処理します。
- **既存 ORRERY Mail `.signal` 経路による自動起床**: 受信承認（`contact_policy=open`）と分離した自動起床承認（`approve-wake`）により、承認済みリモート受信時に件名・本文を含まないメタデータ専用 `.signal` ファイル（`peer_<id>.signal`）を原子的に出力し、失効（`revoke`）時に保留中シグナルを即時削除します。
- **最小オペレーター CLI・隔離 1 ペア検証スクリプト・日英ドキュメント**: `agentstack-peer-mail`（`prepare-db`・`init-tls`・`pair-register`・`approve-receive`・`approve-wake`・`status`・`revoke`）、安全ガード付き 1 ペア検証スクリプト `scripts/peer-mail-isolated-pair.sh`（重複送信・未承認宛先・受信側再起動・失効を検証する `self-test-loopback` 含む）、および日英リファレンス（`docs/peer-mail.md`・`docs/peer-mail.en.md`）を追加しました。

### managed catalog の接続方式と Ubuntu WSL の確認範囲の説明を更新

[managed catalog リファレンス](docs/managed-catalog.md)（[English](docs/managed-catalog.en.md)）で、従来の「`legacy` mode に限る」という表現を通常の接続方式（`legacy` mode。`global` mode ではない方）と明示し、2回目以降は「通常の接続方式」で統一しました。機械向けの値（`legacy`、`unsupported_mode`、`unsupported_platform`）はそのまま残しています。

あわせて実 Ubuntu WSL の確認範囲を現状に合わせ、`OpenCode Go` × `dsh` のみ Secret Service 参照・実キーを使った子の起動、作業実行、ORRERY Mail の往復、終了までを確認済みである旨を記載しました。残りの5組（`OpenCode Go` × `Hermes`、`DeepSeek` × `dsh` / `Hermes`、`Local` × `dsh` / `Hermes`）および標準設定例からの新規導入・resume の通し受け入れは引き続き未確認であり、Linux 全般の動作保証ではない旨も明記しています。

### Peer-Mail v1 の加算的受領取込・ワイヤー契約・共通ツール契約を追加

マルチマシンネイティブ Mail の第一段階として、既存のローカル Mail（`messages`・`message_recipients`・FTS・`since_id`・既定ツール一覧およびローカル応答形）を一切変更せず既定オフのまま維持しつつ、以下の機能を追加しました。

- **v1 機体間ワイヤー契約（`peer_mail_wire.py`）**: 厳密な UTF-8 正規化 JSON、`PM1-REQ` / `PM1-RES` の HMAC-SHA-256 署名（`Peer-Mail-Meta` / `Peer-Mail-Signature`）、`envelope_digest` SHA-256、3 操作（`address-confirm`・`push`・`receipt`）の固定テストベクトル 7 値の検証、および型不正・深ネスト入力（`RecursionError` / `MemoryError` を含む）の安全拒否と認証済み不正本文での nonce 消費を実装しました。
- **加算ストレージ・隔離 DB 準備・有効化前検査（`peer_mail_store.py`）**: 両端の `instance` scope（`health_check.scope_mode`）および加算テーブル・トリガ存在確認を必須化し、`CHECK`・外部キー・他テーブルトリガ・ビューおよびビューの `INSTEAD OF` トリガ・`sqlite_sequence` 採番上限を保った単一トランザクション内の原子的再構築・実動作プローブを実装しました。さらに認可版・現在鍵のコミット点検証、ロック取得後クロックによる厳密期限判定（`now < T` / `now < Q`）、発行記録照合型の不透明参照オブジェクト `{"v": 1, "ref": "<opaque>"}`、主体・ストリーム版束縛署名付き `peer_cursor`、必須 UUID `request_uuid` による参照失効後を含む冪等再試行、固定（遠隔送信者, ローカル宛先）組の wake 承認と取消時即時失効を実装しました。
- **共通ツール契約と主体認証（`peer_mail_service.py`・`app.py`・`tool_descriptions.py`・`mcp_server.py`・`agent_mail_client.py`）**: 両端 `instance` scope かつ事前検査通過時のみ `mail_capability: "peer_mail_v1"` を公開し、呼出しごとの明示 `mail_capability` 指定を必須化（未指定・未対応値はローカルフォールバックせず `PEER_MAIL_UNSUPPORTED` で拒否）しました。直接サーバーは `caller_agent_name` + `sender_token`、bound proxy はセッション結合資格を用いて、`whois`（`@Name@machine` 対応・不透明オブジェクト `peer_recipient_ref` 返却・内部確認 ID 非露出）、単一宛先 Markdown 送信（UUID `request_uuid` 必須）、`fetch_inbox`（`limit` 1..100・ローカル条件混在禁止・単件読取時 `include_bodies=true` 必須・他主体/未知参照の非開示同一エラー）、`reply_message` を提供します。

### ハイフン付き UUID の `mail_instance_id` と非 Mail 行を含む一覧でスマホ通知とスナップショットが失敗しないように

- `dashboard/mobile_projection.py` と `dashboard/mobile_push.py` が、36 文字のハイフン付き小文字 UUID 形式の `mail_instance_id` も受理し、共通の正規化関数で 32 文字の小文字 hex に揃えて扱うようにした（大文字・長さ不正・壊れた形式は引き続き受け付けない）。
- `mail_instance_id` がある一方で `mail_agent_id` が `None` や欠落している非 Mail セッション行、1 行だけ壊れた Mail ID を持つ行、あるいは同じ `(mail_instance_id, mail_agent_id)` が複数行に重複した衝突行が一覧に混在しても、例外で一覧全体を落とさず該当行のみ Mail ID 無し扱いとして安全に隔離するようにした。
- instance scope モードの `/api/graph`・`/api/mobile-mail` 等に DB 検証済みの `mail_instance_id` を含め、`SnapshotStore` が取得順に依存せず一致するインスタンス同士のみを結合するようにした（不一致・未付与の応答は `unavailable` 扱いとし、別インスタンスの `last_active` や履歴が混入しないようにした）。
- 切替前に保存された「Work finished」購読は不透明なダイジェスト鍵で保存されており他インスタンスや同名再利用と安全に区別できないため自動引き継ぎは行わず、端末の通知登録と「Reply needed」は維持したまま必要なエージェントのみ再選択する運用とした。また、対象エージェントの購読を ON/OFF した際に、そのエージェント名に一致し現在のアクティブ一覧に存在しない旧鍵だけを整理するようにし（他エージェントの購読は自動削除しない）、切替前から登録済みだったエージェントの再選択や OFF による枠解放が `agent_limit` で詰まらないようにした。
- 高負荷時に `/api/agents` の応答に数秒かかる環境でスマホ通知の確認・保存がタイムアウトし `400` になる問題を修正した。未登録端末や未監視エージェントの `status` 確認は保存済み状態から即答して `/api/agents` 取得を省き、通知経路の `/api/agents` タイムアウトを 20 秒・クライアントの `status`/`save` 待機を 25 秒に引き上げ、取得タイムアウト・障害時は `503`（`roster_timeout` / `roster_unavailable`）とビジー案内メッセージを返すようにした。

### 新規 install を最初から instance scope で開始

新規に ORRERY Mail を install すると、空のデータベースを初期化する時点で単一の canonical project と `namespace_metadata.scope_mode=instance`、`connections/local.json`、`protected-roots.json` を書き込み、最初から `instance` scope で起動します。切替は不要です。明示的な `scope_mode=project` や業務テーブルに 1 件でもデータがある DB は初期化しません。初期化が途中で止まった場合は、次回の実行が不足しているファイルだけを補完します。既存の `project` scope 環境、`--update-mail`、既存の `install-state.json` は変更しません。データのある `instance` DB と設定が食い違う場合は、`project` profile を書かずに停止します。

`instance` DB では、再 install の全経路で `scope_mode`、`expected_server_instance_id`、`canonical_project_key`、profile の alias を DB と照合します。`project` の `PROJECT_KEY` が symlink でも、`env.sh`・DB・`local.json`・Codex App Bridge は入力表記で一致し、`protected-roots.json` だけが解決済み物理パスを記録します。既存の有効な台帳は保持し、不正な台帳は上書きせず停止します。読み取り専用の検査は DB と WAL を複製してから開くため、`storage.sqlite3-shm` を変更しません。複製中に `wal_checkpoint(TRUNCATE)` が走った場合は stat の変化を検知して最大 3 回複製し直し、なお不整合なら読み取り専用 URI からの SQLite Backup API でスナップショットを取得します。

新規環境の `agentstack-scope-migrate plan` は `ready` / `not-needed` を返します。既に `instance` の DB では、Cockpit など移行前提の capability が未記録でも plan を止めず、その旨を `notes` に出します。一方、旧 Mail の再起動ループや危険なディレクトリなど稼働中の異常は `blocked` のままです。

`--dry-run` でも DB と `local.json` の不一致を検査して非 0 で停止し、停止中の空 DB では実際の初期化・再開メッセージを表示し、`plan --json` の入れ子 `preflight_checks.issues` もトップレベルの結果と一致します。

初期化と中断再開は DB commit → `protected-roots.json` のマージ → `connections/local.json` → 自己検証の順で書き、完了後の通常再 install は既存台帳を書き換えません。台帳の読取・検証・マージ・書込は DB commit の前から writer lock 内で行います。空判定は `enrollment_requests` / `enrollment_audits` を含む全業務・履歴テーブルを対象にし、`sqlite_*`・既知のメタデータ・FTS を除きます。`mail_message_id_floor` の正の値や `sqlite_sequence` の正の seq を持つ DB は既使用として初期化しません。symlink と実体パスを切り替えた再 install では、`local.json` がまだ無い未完了 DB も含めて保存済みの `human_key` 表記へ `PROJECT_KEY` を揃えます。

### ORRERY Mail の移行前点検と起動待ち・signal 権限・tmux 指定を直す

`agentstack-scope-migrate plan` と `install.sh --dry-run` の読み取り点検を広げ、管理ソケットの一部破損や `LC_ALL=C` の影響を「対象なし」と誤認しないようにしました。あわせて、実行時の次の不具合を直しました。

- launchd の `bootout` 後に同じ GUI ドメインを実測し、`UNLOADED` / `TIMEOUT` / `UNOBSERVABLE` の 3 値で待つようにしました。未解除・観測不能のまま `bootstrap` や `nohup` へ進まず、二重監督を防ぎます。
- ORRERY Mail の起動境界に `umask 077` を固定し、`signals` は検証済みの親ディレクトリからの相対作成で `0700`、signal ファイルは `0600` にしました。
- tmux 3.6 以降でペインを指定するときの `=セッション名:` 形式に修正しました。

### ダッシュボードで headless ブリッジの稼働状態を表示

起動記録と実行中プロセスの環境マーカーが一致する常駐 headless ブリッジを DECK と NETWORK に稼働中と表示し、Kill と退役を拒否します。Mail の project scope と instance scope の両方に対応します。

### スマホの Terminal の表示行数を増やし、過去の行を読み込めるようにする

Phone の Terminal の高さを画面に合わせ、preview を残りの高さいっぱいに広げました。表示の高さから最大 200 行・16 KiB を要求し、履歴がある pane では上端のボタンから押した時の写しを上へめくれます。履歴がない pane ではボタンを出しません。過去を読んでいる間も tail の取得は続け、表示だけを止めます。`Latest` で tail に戻り、写しが古い行を落としたときは上端にその旨を出します。

### worktree の子の Git 共有ディレクトリと dsh の承認待ち表示を修正

分離 worktree で起動した Codex の子に、その worktree の Git 共通ディレクトリだけを書き込み可能な場所として渡すようにしました。子が自分の branch に `git add` / `git commit` するときに、workspace の外への書き込みとして承認待ちで止まりません。worktree でない起動や、リポジトリ全体・ホームは広げません。

dsh の承認パネルが短い pane で切れ、見出しの下に本文が 1 行以上あり、ほかが本文か status footer だけの場合も、dashboard が `ask` と判定するようにしました。選択肢や `Allow this operation?` が見えなくても、見出しの下に字下げの無い出力や composer が無ければ現在の承認待ちとして扱います。広い pane の既存の判定は変わりません。

### 再開した standalone の Codex CLI でも Mail のツールを使えるように

Dashboard から親の無い standalone の Codex CLI の会話を再開すると、`reserve_files` や `send_message` が `Bridge has not observed this runtime; identity is unavailable` で失敗していました。エージェント専用の `CODEX_HOME` を起動時だけ作っていたためです。

再開時にも起動時と同じ home を作るようにしました。この home の `sessions` は共有の Codex home に繋がるので、`codex resume` は元の会話を見つけられます。再開した shell の `CODEX_HOME` が起動時と違っても、前の home の `sessions` が指す共有の home を引き継ぎます。

`archived_sessions` も同じく共有の home に繋ぎます。再開前の home にある実体の `archived_sessions` は、1 ファイルずつ共有側へ移します。同名がある、別のボリュームで移せない、共有側が作り直す home の中を指す、のいずれかなら作り直しを止めて前の home を残します。共有側に `archived_sessions` を作れないだけの場合は、警告を出して繋がずに起動を続けます。子として起動した Codex の扱いは変わりません。

### dashboard から再開した Codex の子が、名簿で gone のままになる不具合を直した

Codex の子を dashboard から再開すると、名簿では gone のままで、cockpit の Exit の対象にもなりませんでした。dashboard は tmux の session に入っている launch id で pane を Mail の登録に結び付けます。起動のときはこれを session に入れていましたが、再開のときは新しい launch id を shell の中にしか置いていなかったためです。

再開のときも、照合した pane の session に launch id を入れるようにしました。入れられなかったときは、再開だけを止めて理由を出します。そのほかの起動は、これまでどおり警告を出して続けます。再開の環境には、起動のときと同じく agent の名前と、子なら記録した親の名前も入れます。

### Antigravity の子を dashboard から再開すると、1 回目だけすぐ終わる不具合を直した

worktree を使わない Antigravity の子が途中で止まると、起動の設定を入れる `<agent>.agy-config` フォルダが残ることがありました。その後の 1 回目の再開は、このフォルダを作り直そうとして「すでにある」で失敗し、CLI を起動する前に終わっていました。失敗の後の片付けがフォルダを消すので、2 回目の再開だけが通っていました。

再開のときは、残っているのが自分のフォルダ（symlink でない実のフォルダ）なら消して作り直すようにしました。symlink やフォルダ以外のものは追わずに拒否します。最初の起動は、これまでどおり同じ名前があれば止まります。片付けの処理も、拒否したものや起動の前からあったものは消しません。

### 短い Claude の pane で Mail 通知の先頭が隠れないようにする

Claude Code の入力欄は窓のおよそ 4 分の 1 の行しか使いません。短い窓では、20 行で 5 行、24 行で 6 行を上限として通知の行数を見積もり、入力欄の位置が高くてもその上限を超えた行数を使いません。20 行の窓で 6 行の通知は入力欄に収まらないと判定され、先頭が隠れたまま残る代わりに短い preview で届きます。

### インスタンススコープへの切り替え後に残った 4 点を直す

- インスタンススコープで、子の状態を持たないエージェントを dashboard から再開したとき、終了時の retire が旧 project の名簿で判定されて拒まれ、Mail の行が active のまま残っていました。起動と同じく project key を省いてインスタンス全体として retire します。retire の前には同じ Mail インスタンスと対象の行かを確かめ、確かめられないときは retire せず理由を残します。key を省くのに ID が渡らない場合も retire しません。読み取りの一時的な失敗は短く再試行します。project モードの動作は変わりません。
- 切り替え時の名簿（ID と名前）を scope ごとに一度だけ作るようにしました。宛先の多い送信では、同じ project key の宛先をまとめて解決します。
- broadcast の宛先判定で旧名簿の ID を SQL に展開しないようにしました。数万件の旧名簿でも SQLite の変数上限に当たりません。
- 切り替え時の名前は、新しいエージェントの登録（key 省略・key 明示・自動生成）に使えなくしました。句読点や記号だけが異なる綴り（`Green-Pond` と `GreenPond` など）も同じ名前として扱います。既存エージェントの再登録はこれまでどおり通ります。すでに重複した名前の検出と復旧は含みません。
- 登録済みの名前が `PLACEHOLDER` などを含んでいても、broadcast の宛先として使えます。テンプレート名の拒否は、呼び手が入力した名前にだけ掛かります。

### 旧 tmux の Exit 拒否に理由を示す

活動中の Claude Code・Codex・Hermes の pane に `/exit` を送る Exit は、送信前に pane の出力世代を確認できる tmux 3.8 以上を必要とします。これまでは出力世代を確認できない古い tmux でも「入力欄が空であることを確認できない」と案内していましたが、実際には tmux の対応不足でした。server の版が 3.8 未満と確かめられた場合だけ、tmux 3.8 以上へ更新して server を再起動するか、その端末から子を閉じるよう英語で案内します。版が分からない場合や、3.8 以上なのに出力世代を検証できない場合は、出力世代を検証できなかったためもう一度 Exit を試すよう案内します。終了済みの子の same-pane cleanup は `/exit` を送らないため対象外です。dsh と Antigravity は別の確認を通り、製品全体の tmux 要件は変わりません。送信の判定は変えていません。

### インスタンススコープへの切替の後に起動したエージェントが Mail を使えるように

インスタンススコープへの切替の後に登録したエージェントは、切替前からある project key を付けて Mail を呼ぶと `The agent does not match the original Mail project.` で拒否されていました。子エージェントの Mail 接続や登録の補助スクリプトは、この key を付けて呼び出します。そのため切替の後に起動した子は、タスクを受け取れず、報告も送れませんでした。旧 project の key は、切替時の名簿にあるエージェントだけを指していたためです。

切替の後に登録したエージェントには、どの旧 project の key からも届くようにしました。名簿にない新しい名前の登録も、key を省いた場合と同じく受け付けます。`agentstack-enroll` の確認と復旧も同じ規則に揃えました。切替時の名簿にあるエージェントには、これまでどおりその project の key からしか届きません。別の project の同名のエージェントを取り違えることはありません。project モードの動作は変わりません。

### インスタンススコープで終了したエージェントを再開できるように

Mail がインスタンススコープの環境では、resume が `Claude Mail could not be unretired; refusing resume` で必ず止まっていました。Dashboard は正規の project key を省いて Mail を呼ぶため、応答の `project_key` は `null` になります。この場合に限り `null` を受け付けます。エージェント名と状態の確認は変わらず、別の project key が返れば拒否します。project モードの動作は変わりません。

### エージェント識別情報の回帰試験を隔離

起動時の識別情報を検証する試験を一時環境に隔離し、実際の名前生成を維持したまま外部通信を代替します。呼出元の認証情報や実行ファイル検索パスを継承せず、時間切れの子プロセスも終了させます。

### 配送 DB が未作成の環境でも Mail のスコープを切替可能に

Codex App 連携のサービスが無効で配送 DB がまだ作成されていない場合も、`agentstack-scope-migrate apply` でスコープを切り替えられます。未作成の DB は作成せず、復旧時は切替中や切替後に作成された配送 DB を削除して元の未作成状態へ戻します。既存の配送 DB は引き続き変換・復元します。無効なサービスでも、監視プロセスの記録や起動可能なジョブが残っている場合は切替を止めます。

Mail のサービス設定ディレクトリは `umask` にかかわらず権限 `0700` で作成し、更新や再インストール時には既存のディレクトリも同じ権限へ揃えます。

### native タスクルールを 1,000 語未満に短縮

共通ハーネス指示文を簡潔にし、project・instance の両スコープで native タスクルールを 1,000 語未満に収めました。#848 で追加した編集成功後の約 90 秒での予約自動解放、再編集前の再予約、予約更新・解放、競合時の調整の案内を維持しています。

### Codex の履歴 receipt とコンテキスト表示の検証を強化

#827 の後続として、DECK、`history-binding`、起動由来（provenance）の判定で、履歴 receipt と親ディレクトリの所有者、権限、シンボリックリンクを共通の手順で検証します。macOS の信頼済み標準システム別名は入口でのみ解決します。NETWORK で project-scope の Codex 登録一覧を取得できない場合は、ペインから観測できたコンテキストだけを表示します。

### 管理下 Mail のスコープ切替と復旧コマンドを追加

`agentstack-scope-migrate apply` で停止中の管理下 Mail を project scope から instance scope へ切り替えます。事前検査を通過した場合だけ、SHA-256 付きの非公開の控えを作成して切り替えます。切替に失敗した場合は元の状態を復元し、中断後は `rollback` で復旧できます。移行済みの環境での再実行は変更を加えず終了します。日英の手順書に切替と復旧の流れを記載しました。

関連: #213

### SQLite ジャーナル削除時の誤検出と macOS CI の起動テストを修正

- `journal_mode=delete` で、`lstat` が削除直後の `-journal` を取得してリンク数 0 を返した場合は、同じパスを再確認します。残っているファイルの所有者・権限・リンク数を引き続き検証しながら、`SQLITE_SIDECAR_UNSAFE` の誤検出を防ぎます。
- `test_mailctl_launchd.py` では、初回の PID 台帳にランナーと子プロセスの記録が揃ってから、後続の起動が既存ランナーを再利用することを検証します。

### 警告や下書きが表示されているときの稼働判定を修正

- Claude Code 2.1.336 で、入力欄の下に複数行の警告が出たり、スピナーと入力欄の間に更新通知が出たりしても、作業中と表示します。
- Codex で、未送信の下書きと折り返された使用量警告が同時に表示されていても、バックグラウンド端末の待機などの稼働状態を検出します。
- Antigravity で、上下罫線のある入力欄の周辺にタイマーが表示されていても稼働状態を検出します。下書きに含まれる罫線やスピナー風の文字列は稼働判定から除外します。

### dsh・Hermes の編集後の予約解放を明記

最後に成功した編集から既定で約 90 秒後に予約が自動解放されるため、再編集の前に再予約することを子エージェント向けの指示に追記しました。
従来の glob 予約では、一致するファイルを 1 つ編集すると同じ猶予時間で glob 予約全体が解放されます。

### スマホでエージェント一覧の応答が遅いときも稼働状況を取得する

スマホの中継サーバーがエージェント一覧の応答を最大 6 秒待つようにしました。一覧を待つ間もグラフと Mail の取得を進め、別のリクエストには前回の観測結果を返します。2 秒を超えても応答が間に合えば稼働状況を更新し、作業中のエージェントで停止ボタンや稼働中のターンへの送信オプションを表示できます。

### WSL2 の ego lite を Codex・dsh・Hermes・Antigravity に拡張

Windows interop を利用できる管理起動に、起動ごとに専用の ego lite shim が付きます。対応する管理再開では保存済みのプロファイルを再検証します。起動モードや sandbox が Windows interop を許可しない場合は、起動を止めて理由を表示します。

### 管理下の ORRERY Mail が応答しなくなった場合の自動復旧

`AGENTSTACK_MAIL_HEALTH_WATCHDOG=1` を設定してサービスを再起動すると、HTTP の疎通確認が連続で失敗したときに、管理下の Mail の子プロセスだけを再起動します。起動直後は監視を待機し、再起動の間隔と回数に上限を設けます。再起動の判断は認証情報を含めずにログへ記録します。

関連: #748

### My Browser で使用するブラウザーを選べる

- Telemetry API 72 は、macOS と WSL2 の通常運用で、My Browser の選択と接続状況を返します。Google Chrome が既定で、Brave Browser と Microsoft Edge は動作確認済みの OS で選べます。
- Claude Code、Codex、dsh、Hermes、Antigravity は、明示したブラウザーに同じ DevTools MCP で接続します。接続許可はブラウザー上で行い、会話を再開するときは起動時に選んだブラウザーを使います。

### 単体テストの直接実行を pytest に統一

対象の6ファイルは直接起動時も pytest の収集・fixture・終了コードを使用し、後半のテスト定義も実行対象に含めます。
Mail watcher のテスト用プロセスをシェルの組み込み処理で待機させ、終了時に子プロセスが残らないようにします。

### Mail 自動切替の回帰試験を安定化

正常な切替を確認する隔離試験と既定の停止時間予算を検証する試験を分離しました。製品の既定予算や超過時の切替拒否は変更していません。

### トークンなし起動の回帰試験を安定化

長い作業パスでも短い専用 tmux ソケットを使い、起動失敗を明示的に検出するようにしました。Claude の実行確認は維持しています。

### 同名 Codex エージェントのコンテキスト表示を修正

別の Mail プロジェクトに同名の過去登録があっても、現在のプロジェクトの履歴 receipt と tmux の起動 ID が一致する Codex エージェントは DECK と NETWORK にコンテキスト使用率を表示します。所属を証明できない場合は引き続き未確認として扱い、別プロジェクトの値を表示しません。

### macOS で Claude の子が起動待ちで削除される問題を修正

子ランチャーと、そこから読み込む tmux・グローバル起動・登録・セッション識別の共通シェル処理は、設定済みの `AGENTSTACK_PYTHON` で Python を実行します。準備完了の判定は macOS 標準の Python 3.9 にも対応し、起動済みの Claude の子が誤ってタイムアウト扱いで削除される問題を解消します。

### 退役済みエージェントが多いときの一覧表示を高速化

退役済みのエージェント全種で、カードの表示情報や再開可否、権限コントロールの計算結果を再利用するようになりました。保存済みの起動設定、会話履歴や利用可能なツールの変更は次回の取得時に反映されます。

### Codex の子にユーザーのフック承認を引き継ぐ

Codex の子を起動・再開するとき、共有する `hooks.json` への承認と無効化の設定を、子の `CODEX_HOME` 内で Codex が照合する実パスにも適用します。再生成時は子で個別に行った承認や無効化を保持し、自動で引き継いだ設定は現在のリンク元から再判定します。リンク元の別名で承認状態が食い違うフックは Codex のレビューに委ねます。

### pytest 終了時にテストの子プロセスを回収

pytest の各ワーカーは、固有の環境マーカーまたは子孫系統と一時ディレクトリから所有を確認したプロセスを回収します。Linux（WSL を含む）では pidfd でシグナルを送信します。隔離 tmux サーバーは、専用ソケットの接続先が対象と一致する場合に終了します。macOS と pidfd 非対応の Linux では診断を記録します。Windows では回収処理をスキップします。

### Dashboard の親なし Antigravity の端末サンドボックスをインストーラーで設定できます

`--gemini-standalone-sandbox on|off|inherit` で起動と再開に使う端末サンドボックスを設定できます。設定は再インストール、更新、Dashboard の再起動で引き継がれます。`inherit` で Antigravity 自身の設定に戻せます。[設定方法](docs/antigravity.md#dashboard-new-agent)

### Gemini 子エージェントの起動時に表示される誤った保護設定の移行警告を修正

Gemini 子エージェントを専用の Git ワークツリーで起動するとき、起動元で計算された保護ルートに対する移行警告が表示されなくなりました。未移行の保護設定が検出された場合は、引き続き移行を案内します。

### 従来の ORRERY Mail で不要なトークン読み取りを回避

Claude Code と Codex の管理指示、および起動時の案内を修正しました。従来の ORRERY Mail の `fetch_inbox` と `whois` は、トークンファイルを読まずに呼び出すよう案内します。接続先のツールが `registration_token` を受け付ける場合に限り、最初の該当する呼び出しでトークンを渡します。

### Codex CLI の二重登録と親子関係の誤表示を修正

- `agent-start-codex` で単独起動した Codex CLI は、専用の Codex ホームから登録名にひもづく ORRERY Mail を使います。専用ホームを準備できない場合は、警告を表示して元の Codex ホームで起動します。
- ランチャーから予約済みの識別情報を受け取った Codex CLI とそのサブエージェントは、Codex App Bridge への登録を省きます。
- ダッシュボードは、子エージェントの状態ファイルがある場合に限り、受信メッセージから親を推定します。

### 古いシステム Python でもスマホアクセス設定を操作

macOS の `python3` が 3.11 未満でも、インストール時に選んだ Python など、対応する Python でスマホアクセス設定を読み込み、変更を適用できるようになりました。

### HTTP Bearer トークンがなくても Codex App Bridge を起動

ORRERY Mail のサービス設定に HTTP Bearer トークンがない場合や値が空の場合も、Codex App Bridge が起動するように修正しました。

### Codex の週次残量が折り返されても作業中と表示する

入力欄の週次残量 `weekly N% left` が複数行に折り返されても、作業中の表示と経過時間を維持します。
週次上限の警告バナー自体が折り返された場合も、バックグラウンド端末の待機を含め、作業中の表示を維持します。

### tmux の `NO_COLOR` 設定による通知の重複と滞留を修正

色のない画面でも、Claude Code では通知を送った後のキュー案内を認識し、重複送信を防ぎます。貼り付け前に同じ文が入力欄にある場合は、下書きとして保護します。Antigravity では入力欄のスクロール表示を認識し、長文通知の滞留を防ぎます。起動時にエージェントへ `NO_COLOR` を引き継がず、tmux サーバーのグローバル環境に設定が残っている場合は `agentstack-doctor` が解除コマンドを案内します。

関連: #795

### Mail アーカイブへの Git 記録を集中時にまとめて処理

メッセージ送信が集中したとき、Mail は重複しないアーカイブファイルを受け付け順に小さな組にまとめ、単一の処理タスクで Git に記録します。一時的な Git ロック競合は同じ組から再試行し、通常の終了時にはキューからあふれた記録も書き終えてから停止します。

通常の送信で同じコミットにまとめたメッセージも、通信グラフとタイムラインにはプロジェクトごとに一通ずつ反映されます。

関連: #713

### Antigravity の実行中ターンに追加入力

- 管理ランチャーで起動・再開した対応バージョンの `agy` で、標準のキー割り当てを使用している場合に、デスクトップとモバイルから実行中のターンにメッセージを送れるようにしました。
- 配送設定と実行中の状態を確認できる間だけ送信を許可します。カスタムキーや設定の変更を検出した場合は送信を控えます。

### スマホの生成速度リングを改善

生成速度を測定できないときは、稼働中のリングが 2.8 秒で一周します。測定できるときは、
デスクトップと同じく 4〜256 tok/s の範囲で、回転周期を 4.60〜0.50 秒の間で対数的に調整します。
速度が更新されても、リングはその時点の角度から回転を続けます。

### ダッシュボードで Codex CLI の作業中表示を修正

週間利用上限の警告が入力欄の上に表示される場合や、Codex CLI がバックグラウンドの端末処理を待っている場合も、ダッシュボードに作業中と表示します。

### ORRERY Mail の常駐ログの肥大化を防止

管理下の Mail では Rich ログとツールログを既定で無効にし、明示的に有効にした場合も受信箱の応答内容は記録しません。監視付きバックグラウンドサービスの `agentstack-mail.log` は実行中にローテーションし、既定で各 5 MiB のログを使用中の 1 本とバックアップ 3 世代まで保持します。

直接 launchd が管理するサービスはジョブの `EnvironmentVariables` または render 済み `service.env` でログ設定を指定します。`env.sh` や `mailctl restart` の呼び出し元環境変数は直接 launchd には渡りません。

### 退役したエージェントが多い環境で一覧表示を高速化

退役・終了したエージェントの履歴とカード情報は、参照ファイルが変わるまで再利用します。同じ一覧の取得中に届いたリクエストは、次の取得にまとめて稼働状況を観測し直します。コンテキスト交代用の一覧も、退役したエージェントの詳細を待たずに表示できます。

### ORRERY Mail の受信箱取得と SQLite の保守を改善

- `fetch_inbox` に指定した値より大きい ID のメッセージだけを取得する `since_id` を追加しました。本文を要求しない場合は SQLite から本文を読み込まず、受信箱の絞り込みに複合インデックスを使います。
- 新規の SQLite データベースでは空きページを少しずつ回収します。古いメッセージをデータベースから削除するには保持日数の設定が必要です。削除の対象は、全員が既読にし、必要な確認応答がそろったメッセージに限られます。Git アーカイブには履歴が残ります。

### スマホの「Current turn」が Antigravity に対応

稼働中の Antigravity でも、送信オプションから現在のターンへの送信を選べます。対応するエージェントでは、入力前から送信オプションを開けます。添付、参照返信、複数行、コマンド、状態情報の遅れなどで「Current turn」を選べないときは、メニューに理由が表示されます。送信前の確認画面では、前後の空白を除いた内容を確認できます。

### Fix guarded slash submission on older tmux and Antigravity resume cleanup

On tmux versions without pane output generation, ORRERY can confirm a stable, fully visible single slash choice such as Antigravity's `/mcp` or `/exit`. Antigravity clears its MCP preparation flag when the resume check finishes, including after an error or timeout.

### 動的に取得したモデルを effort 付きで起動できるように修正

NEW AGENT でローカル接続や OpenCode Go のモデルを選ぶときに、接続設定で宣言され、ハーネスが受け付ける effort を指定して起動できるようにしました。effort を省略した場合はハーネスの既定値を使います。

### zsh で起動した tmux セッションの Git 環境変数をクリア

ログインシェルが zsh の環境でも、新しい tmux セッションで古い
`GIT_DIR`、`GIT_WORK_TREE`、`GIT_COMMON_DIR` を引き継がず、選択した作業ディレクトリでエージェントを起動できます。

### Antigravity CLI などへの Mail 通知の誤判定を修正

Antigravity CLI、dsh、Hermes の出力に `%` や `$` で終わる行があっても、Mail watcher はエディターを判別して通知を送ります。シェルプロンプトが入力位置にある場合は通知を保留します。

### dsh の子の承認モードを選択して再開

New Agent と spawn API（API 71）から Workspace、Auto review、Full access を選択できます。managed resume は保存した選択を復元します。Auto review は dsh セッション内で `/permission auto` を実行して有効にします。Full access は明示選択時に dsh の sandbox と承認プロンプトを外し、画面に権限の警告を表示します。

### WSL2 の Claude Code 起動時に ego lite を選べるように

WSL2 の legacy モードで、standalone の Claude Code エージェントと、子のサンドボックスが無効な親付き Claude Code 子の新規起動に Windows の ego lite を選べます。Dashboard の設定でプロファイルを登録し、New agent、Mobile、または `POST /api/spawn` で選択します。起動前にプロファイルを確認し、そのエージェントの PATH に Windows CLI を呼び出すコマンドを追加します。保存先のパス変換と起動条件は [Launcher ガイド](docs/launchers.md#wsl2-の子で-ego-lite-を使う)を参照してください。

### デスクトップブラウザーでスマホ閲覧ページが空白になる問題を修正

Tailscale Serve 経由でデスクトップブラウザーからスマホ閲覧ページを開いた際に、JavaScript や CSS の同時読み込みで一部の接続が切れ、502 エラーで画面が空白になる問題を修正しました。

### 圧縮済み Codex 会話の閲覧と再開

- Codex CLI の `.jsonl.zst` を、既存の会話 receipt と session ID の照合を経て閲覧・再開できます。同じ会話の `.jsonl` が残っていればそちらを使います。
- 旧形式の子状態を一覧に表示し、再開に必要な情報が足りない場合は理由を示します。圧縮履歴の展開手段がない場合や読めない場合も理由を表示します。
- Dashboard API を 70 に更新しました。

### Mail の送信・予約時に不要な失効走査を省略

送信・予約時は、TTL による失効処理のあとに自動解放の候補を確認し、候補がない場合はファイルと Git の詳細調査を省略します。

### 再インストール後も Claude 設定をアンインストールで回収

再インストールで設定に変更がない場合も、以前のインストールで追加したフックと権限の記録を引き継ぎます。アンインストールでは記録された設定を削除し、利用者のフックと権限を保持します。利用者が追加した旧名の権限は、現行名に統合した後も保持します。

設定ファイルを切り替えた場合も、ファイルごとに記録した設定をアンインストールで回収します。アンインストールで回収したフックは、次のインストールで追加されます。

### Gemini 新規エージェント起動テストの WSL 互換性を改善

WSL 環境でも前提環境の違いに左右されず Gemini 新規エージェント起動テストが安定して通過するよう修正しました。

### 常駐プロファイルの起動テストの待機と診断を改善

高負荷時の起動に余裕を持たせるため、準備完了の待機上限を 30 秒に延ばしました。子プロセスが先に終了した場合や待機が時間切れになった場合は、終了状態、標準出力と標準エラー、準備完了ファイルの親ディレクトリの一覧を表示します。

### Dashboard の親なし Antigravity が端末の権限設定を引き継ぐようになりました

起動と再開の両方で、Antigravity 自身のモードと端末サンドボックス設定が既定で使われます。Dashboard 側でサンドボックスを明示的に切り替えられます。[設定方法](docs/antigravity.md#dashboard-new-agent)

### Hermes と Antigravity の生成速度を表示

API 69 の legacy エージェント一覧とモバイルに、Hermes と対話型 Antigravity
の生成速度を追加した。現在の起動と会話に一致する計測値を 300 秒間表示する。
Claude Code、Codex CLI、dsh と同じ速度フィールドを使い、計測値がない場合は省略する。

### Hermes の modern TUI で作業中と待機中を表示する

`hermes --tui` の画面下端にあるステータス行と入力欄から、作業中または待機中を判定します。作業時間や待機中のコンテキスト使用率も、表示から読み取れるときにダッシュボードに反映します。

### 管理ブロックのセッション状態表示を修正

Claude Code と Codex の管理ブロックから、ORRERY に未参加または登録の紐づけが未解決だと示す固定文を削除しました。フックは実際のセッション状態に応じて該当する診断を表示します。
直前の版の管理ブロックも、ブロック外の記述を保持したまま更新できます。

### Fresh の Codex 起動で nvm の Node.js を解決

WSL2 などで Fresh の Codex を起動・再開するとき、選択した `codex` やシンボリックリンク先の隣にある nvm の `node` を優先します。nvm 以外の隣接ディレクトリは、継承した `PATH` に実行可能な `node` がない場合に限り末尾に追加します。npm 版の Codex に必要な実行可能な `node` が見つからない場合は、設定確認の前に `FRESH_CODEX_NODE_UNAVAILABLE` で停止します。

### 配置先を変えた同梱 skill もアンインストール

Codex や Antigravity の `delegate` と `log` の配置先を変えて再インストールしても、元の配置先に残る同梱 skill へのリンクをアンインストールで外せるようになりました。配置先やリンク自体が置き換えられた場合は新しい内容を保持します。dsh と Hermes では、起動時に作成を記録したリンクを外し、子のプロファイルを保持します。

旧形式の記録しかなくリンクの同一性を確認できない場合は、配置先を変更して再インストールした後も、そのパスにあるリンクやファイルを保持します。同梱リンクの作成と他の処理が重なった場合も、既存の項目を保持します。

`delegate` の Antigravity 向け起動例に必要な引数を追加し、既存の子へ追加作業を渡す手順から dashboard のロール更新を参照できるようにしました。

### スマホから稼働中のターンに送信

対応する稼働中のエディタでは、送信ボタン横のメニューから Queue または Current turn を選び、内容を確認して一度だけ送信できます。拒否された下書きは保持します。Antigravity は実効配送モードと送信キーをライブで確認できない場合に安全に拒否します。

### Mail のスコープ統合を隔離環境で検証

project から instance への統合に先立ち、複数の名前衝突グループと supervisor の所有を検証する。隔離 runner は DB 2 本のバックアップ、候補の検証・起動、中断時の再開に対応する。updater は書き込み前に JSON の切替可否を確認できる。通常更新では導入済みのスコープを維持する。

有効なパターン予約の保護範囲を維持できない場合は切替を保留する。バックアップ公開直後や候補 Mail の起動途中で中断しても、保存済みの証跡を確認して復旧する。既存 instance は Mail と同じ条件で検証し、通知ファイルを一時的に読めない場合は配信の再試行を維持する。

### 管理された Codex CLI の shell 書き込みでファイル予約を確認

出力リダイレクト、`tee`、`sed` のインプレース編集に既存のファイル予約チェックを適用します。更新した ORRERY plugin は Codex の `/hooks` で承認が必要です。

### コンテキスト交代に使える観測と安全な区切りを返す

legacy Dashboard のライブ一覧は、オプトインヘッダーを受け取ったとき、現在の管理下の子・ネイティブコンテキスト観測・所有者が記録した未完了の担当の区切りを照合して、version 1 の根拠データを返します。観測時刻や世代を確認できない行は候補の根拠を持ちません。既存の一覧と API 世代は維持します。

### モデルを現在の端末ステータスと登録情報から表示

Claude Code、Codex CLI、Antigravity、Hermes、dsh の会話に別のモデル名が登場しても、エージェント一覧やグラフに自分のモデルとして表示されなくなりました。端末で現在のモデルを確認できない場合は同じセッションで確認済みの情報や登録情報を使い、Hermes と dsh の提供元は接続記録から取得します。

### 5 ハーネスのスキルとスラッシュコマンドの送信を修正

Claude Code、Codex、Hermes、dsh、Antigravity の候補選択で、入力と完全に一致する候補だけを確定します。候補を移動・確定する前に tmux の出力世代を照合し、画面の変更や世代を確認できない場合はキーを送りません。Codex の Mail 通知では、貼り付けの反映が遅れた場合も既存の再試行処理で二重送信を防ぎます。

### 画面操作を指定した子エージェントの起動確認を安定化

負荷が高い環境でも、起動前に画面リレーを読み込めるか確認する時間に余裕を持たせました。確認できない場合は起動を中止し、実行ファイルの解決失敗、終了コード、期限切れなどを個人パスやエラー本文を出さずに診断できます。スマホのブラウザー選択テストは、ego lite を含む候補の組み合わせを確認します。

### エージェントの生成速度を取得

Telemetry の `GET /api/agents` が、dsh の出力 stream と Claude Code／Codex CLI の
最近の要求から求めた生成速度を返します。測定に使った情報、平均、推定かどうかを
確認でき、測定できない行では速度欄を省略します。スマホ画面では稼働中の
生成速度をリングと詳細に表示します。Dashboard API は 67 です。

### Codex の折り返しフッターでも作業中と表示する

Codex 0.172 でタスク名の折り返しや `Waiting for startup` が入力欄の下に表示されても、作業中の表示と読み取れた経過時間を維持します。

### Codex の Bash 実行前にモデル鍵の読み取りを検査

Codex プラグインの shell matcher に `Bash` を追加し、既存のガードでモデル鍵の読み取りを検査します。プラグイン更新後は `/hooks` で変更された定義を確認・承認してください。

### スマホで子フォルダを選んでエージェントを起動

「New agent」の入力画面でルートを切り替え、子フォルダをたどったり名前で検索したりできます。Demo モードでも実際のフォルダ名と階層が表示され、既定のフォルダや利用可能な前回の起動フォルダをワンタップで選べます。起動前にフォルダが許可されたルート内にあることを再確認します。API 世代は 68 です。

### Antigravity の操作前チェックが高負荷時にタイムアウトしにくくなりました

端末の負荷が高いときも、登録やファイル予約の確認に必要な時間を確保します。確認がタイムアウトした場合は操作を止め、どのチェックで時間切れになったかを表示します。

### Phone Reader で Markdown 表の直前の文字と左上の罫線が欠ける問題を修正

表のコピー結果をスクリーンリーダーで通知しながら、全画面表示で直前の行と表の罫線が見えるようにしました。

### Phone Reader で Claude Code の質問に回答できるように修正

自由記述の項目がある質問でも、通常の選択肢を確認して送信でき、ターミナルの方向キー・Enter・Esc も使えます。自由記述の項目には、ターミナルで入力する案内が表示されます。

### Antigravity のトップレベル会話切替で Reader の session_conflict を防ぐ

Antigravity の管理起動でトップレベル TUI の `statusLine` 通知を正本として扱い、同一プロセス内の再ログイン・`/new`・`/resume` で会話 UUID が切り替わった際に新しい会話へ安全に再結合できるようにしました。サブエージェントや旧会話のフック発火では既存の `status` 結合を上書き・`session_conflict` 化せず、hook のみの起動では従来の複数 UUID 拒否を維持します。

### AskUserQuestion 待ち中の Claude 初回起動 180 秒誤タイムアウトを防ぐ

Claude の初回タスク監視で、末尾改行が到着する前でも完全な JSON 行であれば読み取れるようにし、さらに端末に `AskUserQuestion` の入力待ち画面が表示されている間は初回タイムアウトおよび thinking 通知を猶予するようにしました。質問が閉じた後に待機期限をリセットし、ドキュメントと回帰テストを更新しています。

### Windows Chrome の接続判定タイムアウトとエージェントカードのブラウザ切替表示を修正する

WSL から Windows 側 Chrome の DevTools ポートを確認する際の内側タイムアウトを 700ms から 4000ms（外側 8 秒）へ引き上げ、ポート未開放時の接続拒否がタイムアウトへ誤分類されないようにしました。あわせて `/api/agents` の `permission_controls.browser_use` にライブの個人 Chrome 利用可否を反映し、表示ポーリング向けに 15 秒の TTL キャッシュを追加しています。

### 実行中の dsh セッションの effort 変更を修正

一覧で確認した起動を Telemetry が送信時に照合し、同じセッションの次の要求から effort を変更できます。セッションの終了や入れ替わりを検出した場合は変更を拒否します。

### スマホ Reader で承認状態が解消した後に古い承認カードが残らないようにする

スマホ Reader の承認カード描画時に保持していた質問状態（`dataset.question`）を承認カードの更新時にクリアするようにし、後続のプレビュー更新で承認待ちが解消したときに古い承認カードが画面へ残り続けないようにしました。

### 稼働中 Mail の health probe 失敗理由を記録

legacy の管理下にある runner の health 確認が失敗したとき、`agentstack-mailctl start` と `status` が最後の probe の結果（タイムアウト、HTTP ステータス、MCP エラーなど）を報告します。`isError: true` は `status: ok` を伴っていても失敗として優先し、installer の既存 listener 採用判定も同じ順序で status・database を確認します。

### Codex で描画待ちの Mail 通知を二重に貼り付けない

先に貼り付けた通知が表示されるまで、Codex の短い再試行は入力欄を確認します。ORRERY が貼り付けた通知と照合できたら送信します。確認済みの通知が入力欄に残る間は、同じ宛先の後続通知を保留します。

### Dashboard の会話バインディング用キャッシュを切り出す

停止中のエージェントの会話バインディングを表示用に再利用するキャッシュを、独立したモジュールに移しました。キャッシュの有効期間と無効化の条件は引き続き同じです。

### Mail の検索語処理を独立したモジュールに整理

プロジェクト検索と製品横断検索で共通の FTS5 検索語整形と LIKE フォールバック用の語処理を切り出しました。検索結果と既存のインポート経路は引き続き互換です。

### PR の関連テストを対象領域に広げる

Mail、dashboard、MCP、hooks、provider、installer、Windows ヘルパーのレビュー済みパスから、変更先とその利用元の回帰テストを選びます。共有コード、共通のテスト設定やフィクスチャ、複数領域にまたがる変更、ファイルの移動・削除では全件実行を選びます。

### 入力条件が同じテスト実行の待機をまとめる

同じコミットと比較範囲などを持つテストの待機枠を共有します。始まったテストと各回の週次テストは完走させます。

### ターン状態の JSONL 読み直しを短縮

会話ログから端末状態を再判定するときに、標準 JSON デコーダーを再利用します。

### PR の選択テストと全件テストの結果を比較

絞り込みが可能な PR でも既定で全件テストを実行します。macOS では同じ runner の選択結果と全件結果から、選択対象外の失敗件数と所要時間を Actions のサマリーに記録します。スキップのみのケースは比較から除外します。

### PR のダッシュボード利用枠アダプター変更に関連テストを実行

利用枠アダプターだけを変更した PR では、関連テストと Windows の起動テストを選びます。コマンド例や仕様を含む README・ガイドの変更、比較元のコミットを一意に決められない PR、master への push、定期実行、手動実行では全件テストを実行します。

### Codex hook の承認状態を更新後と子の起動前に確認

プラグイン更新後に現在の承認状態を表示します。Codex 子の起動時にレビュー待ちや承認状態の確認不能を検出した場合は、子の tmux セッションを開く前に Codex の `/hooks` を案内します。

### DECK と NETWORK で表示用の tmux 観測を共有

同じ tmux 接続先への近接した表示更新で、セッション、ペイン、クライアントの一覧を再利用します。操作対象は操作時に照合します。

### 成果物一覧の更新で変更箇所を再読込み

- 成果物一覧は更新時に、変更のないディレクトリの一覧と `LOG_*.md` のメタデータを再利用します。変更されたログの先頭を再読込みし、前回の全体照合から 10 分が経過した後の更新で、ディレクトリ全体を再照合します。

### Git コミットキューの飽和・終了時の処理を改善

キュー容量を超えた要求も同じワーカーに渡し、Git コミットの競合を抑えます。非同期モードではキューへの投入後に応答を返します。終了時は保留中の待機を解消し、ネイティブ Git の実行中は排他ロックを保持します。

### 稼働中の Claude Code と Codex CLI のコンテキスト使用率を表示

Claude Code の同梱 statusLine helper が受け取る JSON と Codex CLI の rollout を、稼働中の会話との紐づけを確認してから使用率の表示に使います。カスタム statusLine の表示を保ったまま利用でき、観測値がない場合は従来どおりペインの表示から読み取ります。

### NETWORK の親子関係ポーリングを軽量化

- 親子関係だけを返す `/api/graph?spawn_only=1` では、通信件数、最終通信時刻、参加数の集計を省きます。親子関係の判定と時刻の診断は従来どおりです。

### ライブ一覧取得時の履歴処理を削減

- プロジェクトモードでは、ライブ一覧の取得時に、稼働していない履歴エージェントのカード詳細を省略し、最新の指示を稼働観測の対象に絞ります。履歴一覧が要求された時点で、同じ一覧観測からカード詳細を補います。

### スコープ移行の事前診断で退役済みの同名エージェントを正しく判定

複数の名前衝突があっても、退役済みエージェントに安全な接尾辞を付けられるグループには改名案を表示します。接尾辞を付けても名前が衝突する場合は、該当するグループの改名が引き続き必要です。

### My Chrome に Google Chrome のインストール案内を表示

Mac で Google Chrome が起動しておらず、システムとユーザーの Applications フォルダーのどちらにも見つからない場合は、インストールするか別の場所から開くよう案内します。

### stall 監視のテスト終了時に両方のスレッドを停止

provider と turn の監視スレッドをテストごとに隔離し、設定を元に戻す前に両方を停止します。

### ピリオドを含むパスでも既存の Mail project を宛先に指定できる

従来の Mail で、たとえば `BlueLake@/work/project.v2` のように、承認済みの相手とその project のパスを指定して送信できます。パスはシンボリックリンクを解決して登録済みの project と照合します。

project を明示する送信は、宛先、CC、BCC のすべてを配送前に確認します。確認に失敗した場合は配送や自動承認を行いません。同じ宛先を通常表記と明示表記で指定した場合も、同一の受信者として扱います。通常のローカル宛先に必要な自動承認は、全宛先を確認した後に行います。

### 再インストール時に Gemini CLI のモデルと effort を引き継ぐ

core installer は、明示した `AGENTSTACK_GEMINI_MODEL` と `AGENTSTACK_GEMINI_EFFORT` を保存します。再インストール時は新たな指定を優先し、`--reset-settings` で保存値を初期化できます。

インストール状態の見本にも、installer が作成する `bin/lib/scope_namespace` を追加しました。

### scope移行前検査で対象のMailポートとpersistentディレクトリを正しく調べる

新規導入の事前検査は指定したMailポートを使います。既存の導入先では保存済みの接続先を調べ、persistentディレクトリを読めないときは状態不明として知らせます。 既存環境のdry-runで、保護フォルダーの読み取りに必要な補助モジュールも同じ導入先から読み込みます。

### 古いロックを削除できなかったときは所有者情報を残す

古いロックを削除できなかった場合は、削除失敗を返して所有者情報を残し、次の処理で再試行できるようにしました。

### スマホの停止応答の状態が不正なときも通常のエラーで扱う

スマホの停止応答で状態を読み取れない場合も、Readerで処理できるエラーを返します。

### スマホの graph で exit 済みの agent を暗くする

`finished` / `retired` の node を `gone` と同じ濃さに落とし、動いている子・待機中の子は変えません。graph の `present` も exit 済みを「いる」と数えないようにします。

### Linux で鍵束の項目が読めるとき子を起動できるように直す

Linux で鍵束の credential を使う子を prepare するとき、鍵の状態を入れる変数が子の状態そのものを上書きしていました。項目が `unlocked` でも `TypeError` で起動が止まっていたのを、変数を分けて直しました。macOS では起きません。

### スマホの Reader の入力欄を、作業中で空のときは停止ボタンにする

- 選んでいる agent が作業中で入力欄が空のとき、送信の丸ボタンを四角の停止ボタンにし、押すと cockpit と同じ interrupt を 1 回だけ送る。文字や添付があるとき、質問・承認の確認中は送信のまま。キーの列の Esc はそのまま残す。
- 停止は cockpit の入力欄の Esc と同じ interrupt の経路を通し、宛先の `choice` と画面の `revision` を確かめてから送る。対象が変わっていたら送らない。
- 応答は受け付け・拒否・確かめられないの 3 つ。押した直後は二度押しを受け付けず、停止が通れば次の観測で送信に戻る。
- 見た目は四角の icon だけで、名前は `title` と `aria-label` に置く。
- 試験: 空の作業中は停止・文字があれば送信・止まれば送信、1 回だけ送る、revision が違えば拒否。

### 子のブラウザに ego lite を選べるように

- New agent の Browser に ego lite を追加。ego を選んだときだけ「ログインなし／あり」を出し、設定の public/login profile から明示の id を渡す。profile の省略は拒否する。
- ego の子には ego の skill と使い方だけを渡し、選んでいない Claude の子には `skillOverrides`、dsh の子には個人 skill の farm から ego を外して見せない。
- WSL は Linux 版が出るまで非表示。Go の既定は「ログインなし」。
- spawn 時に live の `profiles()` で id を確かめ、消えた profile では起動しない。ego が使えない理由は catalog に載せる。
- dsh は personal root が使えなくても空の farm を必ず作り、`~/.agents` への fallback を閉じる。`AGENTS.md` は farm に symlink する。
- スマホの New agent にも ego が使えない理由を 1 行出し、選択中の sign-in に ✓ を付ける。
- Claude の ego skill 隠しは、その skill が実際にインストールされている時だけ `--settings` を足す（CI の ego 無し環境を変えない）。
- 古い child_tools stub（`ego_state` なし）でも spawn catalog が壊れないようにする。

### ローカルと OpenCode Go の model の effort を選び、dsh では会話の途中でも変えられるように

- 接続の manifest にある `efforts` / `default_effort` を catalog に出し、harness が effort を報告しない model でも選べるようにした。model ごとの上書きは `model_efforts` / `model_effort_defaults`。
- spawn は、宣言されていない effort をサーバーへ送る前に断る。
- dsh は再起動せずに次の要求から effort を変える。plugin が `agent/request` で次の要求の設定を作り直し、実際に使った値と revision を `effort-applied.json` に返す。返るまでは pending と出す。
- reset は起動時の effort に戻す。Hermes・Claude・Codex・Antigravity は起動時の値を表示するだけ。
- スマホの Phone Reader の scrubber も同じ経路で動かせる。Claude・Codex は effort の段の数から目盛りを出す。
- 接続ごとの effort の宣言を Settings から保存する API を足した（該当のキーだけを書き、直前の manifest を直近 3 個まで残す）。

### tmux の中の agent から子を起こせないのを直す

macOS の許可の見張りが、子を起こす `spawn_child.sh` の中にある AppleScript を見つけて、起動の前に止めていました。iTerm と Terminal の窓は、AppleScript ではなく `open` で 1 回きりの `.command` を開く形にしたので、許可のダイアログは出ず、見張りにも止められません。Ghostty の窓の開き方は変わりません。

### 実際に断られた pane の画面を、個人情報を伏せて CI で再生する

- dashboard が残した exit の断り画面から、幅・高さ・カーソル・色・候補の箱の形・枠の外にはみ出した 1 文字・OSC 8 の形（終端は残し、リンク先は伏せる）だけを残した fixture を作り、production の `pane_submission.frame` に通して accept / refuse を確かめる。
- 会話の文は同じ幅の中立な文か `x` に置き換える。元の画面は `~/.agentstack/runtime/child-agents/*.exit-refusals/` にだけ置き、repo には入れない。
- dsh の `/exit` の右端の残り文字、スクロールバー、Codex の truecolor、Claude の候補、幅 46〜134・前出力 0〜50 行の変異を、Linux の PR CI で毎回回す。
- 変換は `scripts/pane_frame_redact.py`（`--stats`・`--write`・`--check`）で行い、人が 1 件ずつ確認する。

### Antigravity の利用枠と委任を戻す

2026-12-01 の Antigravity 追加規約 6 条に合わせ、手を加えていない `agy` を headless で呼ぶ利用枠の読み取り（opt-in）と、委任・Mail 引き渡しの説明を戻しました。OAuth トークンは読まず、runtime は改変しません。読む手段の無い provider を利用量に出さない一般の決まりは残します。

### dsh の `/exit` が、候補の箱の外に残った 1 文字で「確かめられない」になるのを直す

- 原因: 候補の箱の枠の右端（`╮`）の外に前の画面の文字（`e`）が 1 つ残り、`DSH_COMMAND_MENU` の行全体の一致が崩れて、選択中の `❯ exit` を `selected_command` として読めず `completion-unverified` になっていた。
- 枠を読むときだけ、右端の角より外側を無視する。箱の中の `❯ exit` は今までどおり厳密に読み、欠けや別の command は今までどおり拒否する。
- 同じ読み方をする Claude と Hermes の枠にも同じ扱いを入れる（角のない横罫線だけの枠は、外側かどうかを幅なしでは決められないため変えない）。
- 実際に断られた画面を fixture にして、直す前は `completion-unverified`、直した後は `/exit` を確かめて Enter を 1 回送る試験を足す。

### スマホの承認カードとキーの絵を揃える

Claude の Bash 承認を phone の preview で受け、理由・command・Yes/No を質問と同じ選択肢で出します。押せないときは理由と「Open terminal」だけを出します。「No, and tell Claude…」は選択後に通常の入力欄へ移ります。端末キーは ↑↓←→ と Enter を同じ太さの SVG にし、Esc は文字に、Tab は外しました。

### Codex の Working が待機に見えるのを直す

利用枠の警告行と `· Running hooks` が付いた Working 行を作業中として読みます。同じ警告行がある待機画面は従来どおり待機です。

### 止まった子を親に Mail で知らせる

最後の turn が出力の上限や API のエラーで終わって動かない子について、親へ 1 回だけ Mail を送ります。同じ止まり方では再送せず、動いて再び止まれば新しい 1 回として送ります。

長い turn で記録の末尾 512 KiB に開始行が入らない場合も、終了行から止まったと判定します（dsh・Claude・Codex・Antigravity）。

### dsh の 1 回の出力上限を 65,536 に上げる

dsh の出力の上限を `min(65536, context/4)` にし、OpenCode Go は catalog の `limit.output` でも頭打ちにします。これまでは 8,192 で、考える分だけで上限に届き、講評や直しの途中で turn が止まっていました。local の動的 server も同じ式です。

### スマホの端末にキーの列を足す

ターミナルの入力欄の上に ↑ ↓ ← → Enter Esc Tab のキーを並べ、表示中の pane だけに固定の tmux key を送ります。送信の可否は既存の宛先確認・preview の revision・同じ loopback の口で確かめ、押した直後に端末を読み直します。キーはアイコンで示し、名前は title と aria-label に置きます。

### Claude Code の statusLine helper が context 使用率も表示

同梱の `claude_quota_observe.py` を statusLine に設定すると、`ctx: N% used` を表示し、cockpit とスマホの context バーが出るようになりました。`--exec` で自分の statusLine を包む場合の出力は変わりません。詳細は ORRERY の `docs/dashboard.md` を参照してください。

### Computer use が Off でも Restart できる

スマホと cockpit の Restart を、権限を変えずに押せるようにする。cua-driver の定義が無い環境では View と Control を無効にし、理由と入れ方を出す。

### project → instance の移行を先に調べる CLI を足す

`agentstack-scope-migrate plan [--json]` が、Mail の管理形態、複数 project の名前・window の衝突、引き継ぐ保護、止める writer を読むだけで調べ、`ready` / `blocked` / `unknown` と終了コードを返します。`install.sh --dry-run` は同じ計画を表示し、実際の update の動きは変えません。

### 表示のための screen relay 確認を cache し、許可の確認は毎回行う

dashboard の roster は、screen 付き Antigravity の行を 10 秒ごとの forecast で確かめるたびに、Mail の venv python を `-I -c "from agentstack_mail import screen_mcp"` で起動していました。1 回の import は隔離測定で CPU 約 1.49 秒で、Mac の実測では 51 回/分（約 8〜9 行と推定）に達していました。

表示の forecast だけが明示的に cache を使えるようにし、既定は毎回確認のままにします。cache の key は候補 interpreter の列、選択に使う env、interpreter と `agentstack_mail` の stat、Mail env / deployment の stat です。成功は 300 秒、失敗は 30 秒だけ保持し、probe は lock で直列化します。

実際に launch・binding を作る経路と権限変更は `allow_cached=False`（既定）で、cache が温まっていても毎回 probe します。したがって interpreter が壊れた場合や grant を撤回した場合は、表示が古くても実行は拒否されます。

表示経路の probe は 51 回/分から 5 分に 1 回程度（推定）になり、隔離した 1.49 秒/回で計算すると約 76 秒 CPU/分が約 0.3 秒/分になります。Mac 実機で CPU が下がることと、行数 8〜9 はまだ確認していません。

### 鍵が引けない理由を分けて出す

Secret Service に一致する項目が無いことを確認できたときは `credential_item_missing`、鍵束が locked のときは従来の `credential_keyring_locked`、照会できないときは従来の `credential_unavailable` を出します。確認できない失敗を「項目なし」と断定しません。`ReadAlias` が `/` でも保存済みの項目は読めます。設定した項目が無いことを確認できたときだけ、保存する際に collection の object path を `--collection` で指定するよう、秘密を含まない警告を出します（起動は止めません）。起動に失敗した画面でも、確認できた項目なしをその理由として表示します。残高・利用量では「鍵が無い」と「認証失敗」を別の表示にしました。

### 停止した子の復旧で、tmux の一覧を 1 pass 1 回にする

dashboard の 30 秒ごとの復旧は、保持している子 state 1 件ごとに `tmux list-sessions` を起動して生存を確かめていました。資格情報が欠けているなどで毎回やり直しになる state が多いホストでは、この確認だけで pass ごとに state 数分の subprocess が発生します。

復旧の最初のふるい分けは、pass につき 1 回の session 一覧で答えます。ただし、状態を書く直前に lock の中で行う再確認は、従来どおりその時点の tmux と process を読み直します。pass の途中で再開された子を、古い一覧で retired / resume_cleared にしないためです。毎時の retention 削除も同じく直前の確認を変えません。

資格情報が欠けた 1,180 state を 3 pass 続けた隔離計測では、subprocess 3,540 回・8.24 秒（親 CPU 1.27 秒）から 3 回・0.44 秒（0.44 秒）になりました。

ただし Mac の実測は state 873 件のうち candidate 19 件（live session 16、毎回やり直し 3、いずれも pending / journal あり）で、この変更が減らすのは 30 秒あたり十数回の subprocess です。Mac の `provider_server.py` が 37〜80% まで跳ねる件の主因ではありません。

### Show a child whose last turn did not finish as stalled

A bound conversation whose last turn ended at the output limit or with an API
error is now shown as `stalled` instead of `wait`, with the reason in the
card's title. Normal completion, approval and question states are unchanged.
The check reuses the existing Mail activity timestamp, so a report after the
turn suppresses the marker.

### delegate が新しい仕事を渡したときに dashboard のロールを書き換える

同梱の `delegate` skill が、子へ追加の依頼・直し・講評を渡した同じ turn で `role` を今の担当に書き換えるようになりました。終わって待つ子は「待ち」と分かる role にします。

### Antigravity にも同梱 skill を入れる

installer は同梱の `delegate` と `log` を `~/.gemini/config/skills` にも symlink し、manifest に記録します。既存の同名 skill はそのまま残し、uninstall は installer が作った link だけを外します。置き場所は `AGENTSTACK_GEMINI_SKILLS_DIR` で変更できます。

### Mail 通知に message id を付け、古い形も読めるようにする

通知の先頭を `ORRERY Mail notification: message #<id> from …` にし、Reader が本文を引けるようにします。id のない古い通知と 3 つの本文の形はそのまま読め、短い形でも id を残します。

### Antigravity を利用量の表示から外す

利用枠を読む手段がない provider は `/api/quotas` に出さず、Dashboard・スマホ・cockpit の利用量にも表示しないようにしました。Antigravity の provider は登録から外したため、`Antigravity Unavailable` の行は出ません。一時的に読めない provider は、これまでどおり「?」と理由を表示します。

### Claude の狭い pane で Mail 通知を短くしすぎない

Claude の入力欄の高さを、現在の caret より下の行だけでなく、入力欄が広がれる行まで見積もります。85×32 の 400 字の日本語 Mail は 24 字の preview ではなく 120 字以上の本文 preview（収まる場合は全文）で届きます。

### Antigravity の承認待ちを見落とさない

Antigravity のコマンド承認の画面で、最下行がモデルの状態の行だけになる形でも承認待ちと判定します。これまでは作業中と表示され、承認が要ることに気づけませんでした。

### 試験用の Chrome をキーチェーンの問い合わせなしで起こす

`scripts/test-browser.sh start` が空き port・一時 profile・`--use-mock-keychain --password-store=basic` 付きの headless Chrome を起こし、`ORRERY_TEST_CDP_URL` を出します。`stop` で停止して一時 profile を消し、利用者の Chrome profile には触れません。

### スマホの Reader の見出しを、押すと開く 1 行に

- 見出しの下の 1 行に model の表示名・harness・effort の 5 段の目盛りを出し、押すとその場に詳細を開く。詳細には生の model id、context の使用量、Computer use と Browser use の現在値、変更への入口を出す。見出しの長押しは model id のコピー。
- 詳細の行はデスクトップの agent の詳細に合わせ、項目名はアイコンと `title` にだけ置く。説明の文は画面に出さず `title` にする。
- Browser use はデスクトップと同じ語（Off・Temporary Chrome・My Chrome）で出し、投影が `browser_mode` として渡す。Computer use も Off・View・Control のまま。
- effort の行は、SmoothUI の Scrubber（MIT）と同じ形・時間・ばねの目盛りにした（数字は出さず、値の名前だけ）。段は harness と model の一覧から作り（Claude は `claude_models.effort_policy`、Codex は catalog）、見出しの 5 本は同じ一覧を 1+round(index*4/(n-1)) で丸めたもの。口ができるまでは押せない見た目（`aria-disabled`）。
- effort は表示だけ。変えられるのは Computer use と Browser use で、既存のセッション操作の確認と再起動をそのまま使う。承認待ちの間は変更の行をボタンにせず、開けなかったときに詳細を閉じない。
- 表示名はデスクトップと同じ関数の結果を投影に `model_display` として渡し、スマホ側に同じ表を持たない。段も投影が `effort_step` で渡す（`minimal` は 1、`ultra` は 5、`none` と `default` は 0 で値だけ出す。Codex はモデルの段数に応じ、デスクトップと同じ 1+round(index*4/(n-1))）。
- 外側タップで閉じる動きは、Reader が再描画されて行が作り直された後も効く。
- 出す値が 1 つも無いエージェントでは行ごと出さず、見出しの高さも既定の 48px に戻す。

### Mail アーカイブの Git メンテナンス重複を抑止

新規・既存の Mail アーカイブに限り Git の通常操作に付随する自動メンテナンスを無効にし、既存の24時間間隔の GC チェックをプロセス間で排他します。利用者の global Git 設定、開発対象リポジトリ、GC のしきい値は変更しません。

## 2026.11.30

### Gemini（Antigravity）の利用規約への対応

- Antigravity の利用枠は、目印のファイルがあっても `agy` で読みに行かなくなりました。Google が、消費者のプランの利用枠を第三者のアプリから読むことをサポート外と答えているためです。利用量の行には、取得しない理由を表示します。
- ドキュメントに、消費者のプランで別のエージェントから Gemini に仕事を渡す形はサポート外であることと、その出典を書きました。

### スマホの Reader で文書を読む

- Phone access の Reader で、会話に出てくる Obsidian の Markdown を開けるようにしました。先頭の YAML を Properties として表示し、callout、内部リンク、許可した範囲の添付を cockpit と同じ形で描きます。戻ると読んでいた位置に戻ります。
- vault の外の文書でも、相対リンクや Wiki リンク、見出しをたどれます。閲覧できるのは、起点のファイルを含む vault、Git リポジトリ、フォルダの中だけです。
- 道具の行から、dsh・Hermes・Antigravity の Shell コマンドと編集内容、Read・MCP・web の入力と結び付く出力を表示します。
- Codex の画像は、プレビューを作れないときに「Image unavailable」と表示します。記録されたローカルの file URI は、Reader の画像プレビューで開けます。
- プレビューで選んだ文を、ファイルのパスと近くの見出しが付いた引用カードに入れて返信できます。
- 送信が受け付けられなかったときは、本文と添付、引用を入力欄に戻します。同じ内容を確かめてから送り直せます。結果が不明な間は受領確認を表示します。
- iPhone のホーム画面から開いた Reader では、キーボードの表示中も入力欄が隠れません。閉じた後は最後の行まで読めます。

### スマホからセッションを操作する

- Phone access の Reader の権限アイコンから、Computer use と Browser use の変更と Exit を確認付きで実行できます。Send from phone が有効なときだけ使えます。
- Computer use と Browser use は、デスクトップと Phone access のどちらからでも、1 回の確認と再起動でまとめて切り替えられます。
- 停止したエージェントは、グラフから会話を開いて Session controls の Resume を選ぶと、同じ会話のまま再開できます。デスクトップと同じ復元経路で前回の会話と起動時の権限を引き継ぎ、権限を変えていれば反映します。
- Phone access のグラフは、選んだ期間の Mail の相手を 2 ホップまでたどり、終了した相手も表示します。新着はデスクトップと同じ光の筋と波紋、件名で知らせ、端末の「視差効果を減らす」設定では件名を静止して表示します。作業中の輪は、選択中のエージェントでも回り続けます。
- Demo mode の一時的な取得失敗では、On と確認できていれば画面を保ち、Off と確認できていれば 12 秒間は再取得します。

### Mail の通知が止まらないようにする

- Claude Code の会話圧縮中は Mail の通知を待たせ、圧縮が終わると送信を再開します。折りたたまれた通知は、表示番号を確かめてから送ります。
- watcher が貼った通知が端末の入力欄に 3 分以上残ると、cockpit の Mail 欄とダッシュボードに宛先を表示し、親エージェントにも Mail（送れないときはデスクトップ通知）で知らせます。
- 全角文字の折り返しで入力欄の最終行が枠外になると、watcher は貼った文を読み返せず、以後の通知が止まっていました。カーソルに頼らず枠の位置から下書きを読み、watcher 自身が貼った通知だと確認できたときだけ送信します。3 回続けて届かないときは、送り主への通知と mail health の `stalled_recipients` で 1 回だけ知らせます。
- 低いペインで通知の全文が入らないときは、件名を切り詰め、送り主と受信箱の案内だけの短い形で貼ります。既読になった通知は片付けます。止まったという知らせは宛先ごとに 1 回だけ、理由に合った文で出します。
- 39 列の狭い Claude Code では、ステータス行が `ctx: 36% u…` のように切れます。入力欄の直上のスピナーを作業中の証拠にし、完了マーカーや会話中の `…` は作業中の証拠にしません。
- dsh の承認画面が長いコマンドで切れても、表示中のパネルから要確認と判断します。自動処理中の `Reviewing…` だけでは要確認にしません。
- 配信結果の記録は、通知先の signal が消えて 7 日経った行を書き込み時に整理し、件数にも上限を設けました。signal が残っている行は消さないので、同じ通知が二度届くことはありません。上限の 2 倍に達すると、mail health と `agentstack-doctor` が警告します。

### 起動の失敗と信頼確認

- New agent の起動に失敗したとき、止まった段（起動の設定・登録・作業フォルダー・エージェントの起動など）と決まった文の理由を、スマホ、デスクトップ、ダッシュボードのログに表示します。起動側の出力（パスや資格情報を含みうる文）は渡しません。
- Codex の「Agent Command Center に戻る」信頼画面に対応し、キーを送る直前に画面を取り直して確認します。画面が変わっていればキーを送りません。
- 子の My Chrome と一時ブラウザーに渡す Chrome DevTools MCP の版を 1.10.1 に固定し、新しい版で道具の一覧が変わっても起動が壊れないようにしました。
- Intel 版の git を使う Apple silicon で New agent が起動できない場合の調べ方を、トラブルシューティングに追記しました。

### OpenCode Go と作業フォルダの制限

OpenCode Go を使うには、管理カタログに `opencode-go` の接続を追加し、鍵の参照と許可する作業フォルダを指定します。dsh には対応する backend、Hermes には専用の profile も用意します。手順は [管理カタログ](https://github.com/gyroid-eth/orrery-telemetry/blob/master/docs/managed-catalog.md) にあります。

- New agent は OpenCode Go のモデル一覧を取得し、DeepSeek V4.1 Flash を既定にします。フォルダを変えるたびに起動できるか確かめます。
- ネイティブ接続ごとに、許可する作業フォルダとその Git worktree を指定できます。許可の外で起動しようとすると、理由を返して止まります。
- 利用量に OpenCode Go を加え、5 時間・週・月の枠のうち残りが最も少ないものを表示します。
- Phone access のグラフ、一覧、New agent に OpenCode のマークを付け、表示順を Claude、Codex、Gemini、OpenCode、DeepSeek に揃えました。
- OpenCode Go の接続の手順と、マークの素材・使い方を docs に書き足しました。

### 名簿と起動

- cockpit 左ペインの `Agents` の帯を広げると検索と選択の層になり、過去 7 日・30 日・全期間からエージェントを探して、作業フォルダとモデルを確かめて 1 回で再開できます。
- NEW AGENT のフォルダ検索が「Folder search failed」になる問題を直しました。検索は backend が答え、決めた作業ルートの中だけを再帰し、時間と件数で打ち切ります。
- ダッシュボードのエージェント一覧とグラフは、再取得が終わるまで直近の結果を返します。同じ条件の再取得は 1 つにまとめ、2 秒を超えたらログに記録します。

### 設定と表示

- Settings を 2 列のレールに作り直しました。7 つの区分を左に常に並べ、選んだ区分を右で編集します。レールはドラッグか `Alt+↑` / `Alt+↓` で並べ替えられ、並びはアプリの窓とブラウザーのタブで共有されます。
- macOS のアプリと Safari で、Settings を開くと見出しと検索欄だけが出て中身が見えなかった不具合を直しました。
- 画面の書体をリポジトリに同梱し、Google Fonts を読まないようにしました。backend が無いときも同じ書体で表示されます。
- 利用量の詳細を、provider ごとの計器にまとめました。すべての枠を、名前・バー・残りの %・戻るまでの時間の列をそろえて並べ、残りが最も少ない枠は丸い目盛りにも出します。取れていない値は「?」と理由、古い値は取得した時刻、残高は金額で示します。
- 文字ラベルの無いボタンに、隣のアイコンへ滑りながら形を変える説明（Morph Pill）を付けました。キーボード、長押し、動きを抑える設定、ライトテーマにも対応します。
- Settings › Appearance で、Reader のボタンとアイコンの見た目を A（Quiet Precision）・B（Tactile Instrument）・C（Soft Editorial）から選べます。既定は B で、今は試用中です（1 つに絞る予定）。

### 送信と表示の細かな直し

- 場所を隠す表示で、`/log` のような slash command まで `[path]` と隠していた問題を直しました。
- 端末が受理を返さなかった送信は、黙って入力欄に残さず「届いていないかもしれない」と表示し、同じ文の反射的な再送を止めます。遅れて届いた受理は入力欄を空にします。
- 送信を断られたときは、`Not sent to <名前>` と一緒に短い理由を表示し、詳しい説明は hover で読めます。理由は backend のログに残ります。
- Reader の承認の帯が、番号付きの選択肢と選択中の行を見えている画面から拾い、選択肢をそのままボタンで出します。押す直前に画面が変わっていればキーを送りません。スマホの Reader でも同じです。
- cockpit のミニグラフで「!」「?」がノードから離れて跳ねる表示を直し、名簿が更新されても同じ印のアニメーションが続くようにしました。
- Mail 本文に書かれたホームフォルダ内の Markdown、画像、PDF、動画のパスを押すと、中央の Reader で開けます。プレビューできないパスはファイルマネージャーで開きます。

### Mail の範囲を一つにする準備

Mail の範囲を 1 つに切り替える準備の続きです。既存の環境はこれまでどおり project ごとに動きます。

- 単一の範囲に切り替えた環境では、予約フックが保護フォルダ台帳を参照し、実行済みの編集の予約は事前に確認した ID で解放します。Claude、Codex、DeepSeek、Hermes、Antigravity の履歴・再開・配信と管理指示も、切り替え後に合わせます。
- ダッシュボードの `/api/version` と `/api/agents` が範囲の種類を返し、単一の台帳では ChatGPT の読み取りツールが照合済みの Mail と agent ID でエージェントを取得できます。既存の成果物ログは移行元のルートを引き継げます。
- 手動で起動している ChatGPT アダプターは、telemetry を更新した後に `serve` を再起動してください。手順は [ChatGPT アダプター](https://github.com/gyroid-eth/orrery/blob/master/docs/chatgpt-mcp.md) に追記しました。

## 2026.11.29

### Mail スコープの互換準備と保護フォルダ台帳

- Mail の `health_check` が単一スコープ対応と現在の稼働モードを返すようになりました。既存環境は従来の project モードで動き、project の指定がない要求には `MIGRATION_REQUIRED` を返します。
- `agentstack-protected-roots` で保護フォルダ台帳を確認・編集できます。台帳の設定が編集フックに反映されるのは、単一スコープを有効化する後続の更新からです。

### Claude と Codex の作業中表示を改善

Claude のスピナーが一時的に消えても中断操作が表示されていれば、作業中と表示します。Codex は狭い端末で週次残量や作業ディレクトリの表示が折り返しても、作業中のタイマーを読み取れます。

### dsh のスクロールバーが重なっても Exit を選べるようにする

会話のスクロールバーがコマンド一覧や入力欄の右端に重なっていても、dsh の `/exit` の選択を確認できるようにしました。

### ORRERY の参加状態を共有の指示から誤認しないようにする

Claude Code と Codex の管理ブロックでは、識別情報がない場合と既存登録の紐づけを解決できない場合にフックが表示する文言を、それぞれ条件付きで引用します。

### Antigravity のファイル操作で予約と鍵の保護を適用

Gemini 4 の `write_file` と `edit_file` にも保護対象ファイルの予約確認を適用し、`read_file` からの鍵ファイルの読み取りを拒否します。既存の道具名にも引き続き同じ確認を行います。

### Codex フックのレビュー待ちをインストールと doctor で表示

- ORRERY の Codex フックが変更済みまたは未承認の場合、対象のイベント名と `/hooks` での確認方法を表示します。

### 低速な CI でも fresh 起動試験を安定させる

- 先行プロセスの準備と競合する起動の応答を待ち、低速な runner でも二重起動の拒否を検証します。

## 2026.11.28

### スマホで provider の利用枠を確認

- Mobile Reader のヘッダーに provider ごとの残量を表示します。帯をタップすると観測時刻、各期間の残量、リセットまでの時間を確認できます。取得できない値や古い値は状態を表示します。
- macOS と WSL2 の relay で利用できます。Demo でも残量・残高を表示し、アカウント名やメールアドレスはスマホに送りません。

### Codex 子の起動・再開で現在のフック承認を引き継ぐ

現在の ORRERY プラグインを本人が承認したと Codex が確認できる場合、新規・再開時にその承認を引き継ぎます。古い親 HOME の承認で上書きされ、レビュー画面に戻ることを防ぎます。

### macOS の同意ダイアログを要求する操作を事前に拒否

tmux 内の Claude Code、dsh、Hermes、Antigravity CLI が、画面収録や Automation の同意を要求するコマンドを実行前に止めます。拒否時は Cua Driver とブラウザ用の経路を案内します。

ORRERY が起動・再開する Codex では、macOS の撮影・Automation・Keychain と WSL の Secret Service を呼ぶ指定コマンドを exec policy で拒否します。このルールには hook の承認操作が要りません。

### 親ありの Antigravity を worktree なしで起動・再開する

- `worktree: false` で指定フォルダーを使い、管理設定は起動ごとの専用ディレクトリから渡します。同じ親・会話・フォルダーで権限を切り替えられます。

### デスクトップ app で cockpit backend を自動更新する

- checkout と稼働中の版が変わると、送信・Exit・権限再開が終わるまで待って backend を更新し、agent の tmux を維持します。成功や失敗を帯で表示し、失敗時は `Restart backend` から現時点の版を起動できます。
- Windows app から WSL へ渡す起動スクリプトを LF に揃えます。([orrery #291](https://github.com/gyroid-eth/orrery/pull/291))

### 狭い端末でも Hermes と dsh に Mail の通知を送る

- Hermes の入力欄で先頭の記号が隠れても、見えている本文の末尾を照合して送信します。dsh が長文を行数と文字数だけの表示に縮めた場合も、通知係が貼った内容と確認できれば送信します。
- 狭い Hermes で Exit のコマンド候補を読み取ります。Exit を確認できなかった場合は、今回貼り付けたコマンドが入力欄に残っていると確認できたときだけ消します。

### URL・同時送信・Exit と権限再開の改善

- URL を含む Codex の入力を照合し、幅の狭い端末や Codex の候補・入力記号の違いに対応します。送信と Exit の結果を宛先別に記録します。([orrery #290](https://github.com/gyroid-eth/orrery/pull/290))
- 大きな worktree の checkout は起動確認と別に待ち、同時起動の失敗詳細を起動ごとに分けます。使用中の名を NEW AGENT の候補から外します。
- Codex の権限再開では同じ作業フォルダーと元の Git リポジトリの Trust を引き継ぎます。Antigravity は WSL でも画面・ブラウザーの権限を切り替え、管理 MCP の準備を待ってから会話を再開できます。
- My Chrome の接続可否は DevTools の応答で確かめます。WSL の鍵束ロックや Temporary Chrome に必要なブラウザーも案内します。

## 2026.11.27

### WSL から Windows に届く接続を選ぶ

- 起動画面の Computer use と My Chrome の確認や WSL の維持に使う接続を、Windows のコマンドが応答するものから選びます。新しい接続が使えないときは古い接続も調べ、使っていた接続が壊れたときは選び直します。

### ORRERY から起動する Cua Driver の利用状況送信と自動更新確認を無効にしました

ORRERY の画面操作 relay は、Cua Driver の利用状況送信と自動更新確認を無効にして起動します。Windows で常駐する daemon にも適用するには、その Windows ユーザーで `cua-driver.exe telemetry disable` と `cua-driver.exe config set update_check_enabled false` を実行し、Cua Driver の設定に保存します。

### WSL の Windows drive 上にある指示ファイルの管理ブロックを移行する

DrvFs が Windows の権限から合成したモード表示を区別し、WSL 上で現在の利用者が所有する指示ファイルを確認・更新できるようになりました。更新前に全文をバックアップし、同じファイルに書き込むことで個別の Windows ACL を保持します。読み直して内容が合わない場合はバックアップから復元します。

### 終了操作で選択肢を誤って確定しない

エージェントの入力欄が空であることを確認し、そこに終了コマンドが表示されてから Enter を送ります。選択画面や承認画面が開いていたり、下書きが残っていたりするときは終了を止め、ダッシュボードに理由を表示します。

### WSL の Gemini で My Chrome と Computer use を選べる

WSL で Gemini（Antigravity）を起動するときも、Windows の Chrome を使う My Chrome と、Windows Cua Driver による画面の閲覧・操作を選べます。Mac と WSL の Gemini には、起動時に ORRERY Mail と、選択したブラウザーの MCP ツールの呼び方が伝わります。

Mac と WSL の Gemini は、起動時に選んだ MCP ツールの準備を Antigravity で確認してから、最初のタスクを送ります。

Mac と WSL の NEW AGENT で、My Chrome に接続できないときは起動前に理由と準備手順を表示します。Chrome の停止やリモートデバッグの不通を確認できたときは、一時ブラウザーまたは Off が初期値になります。Telemetry API 58 の起動カタログに My Chrome の状態を追加しました。

WSL の一時ブラウザーは、WSL 内で Google Chrome または Chromium と Node.js を使えるときに選べます。

### 通知の送信後に入力欄が空になったことを確認する

Enter や Tab の直後に一瞬だけ空欄が見えても、通知がまだ入力欄に残っていれば送信済みにはしません。同じ入力欄が空の状態を保ったことを確認してから送信済みとします。

### 手動で送った通知の貼り直しを防ぐ

一度貼り付けを始めた通知は、同じ下書きが端末に残っている場合にだけ再試行します。下書きが消えたあとに送信を確認できないときは、貼り直さず Mail の遅延表示に出します。既読や確認応答で、その通知の待ち状態を解消できます。

### Antigravity の折りたたまれた長い通知を送信する

Antigravity が長い通知を `[Pasted text #N M chars]` と表示したとき、通知係が貼り付けた通知全体の文字数を照合して送信します。同じ下書きが残った場合は、貼り直さず再試行します。

複数行を `[Pasted text #N +L lines]` と表示する場合は、貼り付けた行数を照合します。

### 委任時の Haiku 選択と返信後の待機

- Claude Code のカタログで表示名が省略されていても、メインのモデル ID から `haiku` を解決します。
- 子への依頼と共通の指示に、結果や質問を送ったらセッションを開いたままターンを終え、Mail の通知を待つ手順を明記しました。
- Claude Code の起動時に指示ファイルの移行を案内するときは、対象ファイル、警告の種類、確認手順を表示します。

### My Chrome の接続確認に応じて起動時の設定を選ぶ

Chrome の接続を確認できない間は、NEW AGENT の初期値を一時ブラウザー、利用できなければ Off にします。確認できたときは My Chrome が初期値になり、利用者が選んだ設定は診断の更新後も保持します。

WSL での診断失敗は、PowerShell の起動失敗、タイムアウト、終了コード、interop ソケットの状態をログで確認できます。

### Codex の長い ORRERY Mail 通知

Codex が長い貼り付けを `[Pasted Content N chars]` に縮めたときも、通知係が入れた下書きなら送信できます。作業中にキューの案内が出ていれば Tab でキューへ入れ、入力欄が空になったことを確認します。残った通知は、同じ通知の再試行で送り直せます。

### 入力欄で止まった通知を dashboard に表示する

端末の入力欄への通知が3分以上止まったら、dashboard の Mail 表示が遅延を知らせます。表示にカーソルを合わせると、確認が必要な宛先を見られます。

### 子 agent の sandbox を既定でオフに

更新後に新しく起動・再開する親付きの子は、既定で provider の sandbox を使わず、OS ユーザーの権限でコマンドを実行します。sandbox を使うには installer に `--child-sandbox on` を渡します。Hermes で隔離を使うには、Hermes 側で隔離型の terminal backend を設定します。Codex の一時 Chrome は、既定の承認方針でも選択したブラウザーの既知の道具を使えます。

### すべての子 agent の指示に、道具に拒否された場合の対応を記載

MCP の道具に拒否されたら、作業を止めて理由を報告します。別の道具やシェルで同じ操作を実行したり、権限設定を変えたりしないよう、Claude Code、Codex、dsh、Hermes、Antigravity の子に共通の指示を渡します。

### Claude in Chrome の起動時の質問

- Claude の子が Chrome 拡張機能について一度だけ尋ねる画面を開いた場合は、セッションを残して cockpit の「need you」に表示します。端末で利用者が答えると、Claude が起動時に渡された依頼を続けます。

### Hermes と Antigravity の長い ORRERY Mail 通知

- 従来の Hermes CLI で通知の先頭がスクロールして隠れたときも、入力欄の末尾と送信する通知が一致すれば Enter まで進めます。
- Antigravity CLI の入力欄で `↑ N more lines` が表示されたときも同じ照合を行います。WSL で起動用シェルを経由しているネイティブの `agy` も検出し、複数行の通知を送れます。

### Claude の子のブラウザーの既定を、その機械のブラウザーにする

Claude の「My Chrome」はアカウントでつながるので、ほかの機械の Chrome も見えていました。device を指定しないときは、子が動いている機械と同じ OS のブラウザーがちょうど 1 つなら、それを使います。0 件か 2 件以上のときだけ親に聞きます。device を指定したときは、これまでどおりそれを使います。

### WSL からの複数行の送信

- tmux の貼り付けモードを取得できない場合でも、前面の agent CLI を確認できれば、起動用 shell の下にいる agent へ複数行のメッセージを送れます。shell だけの pane では複数行を拒否します。

### tmux を起こし直したあと、古い pane の名前の記録で子が止まるのを直す

tmux の server を起こし直すと pane の番号が使い回され、前にいた別の agent の名前の記録が残っていると、新しい子の操作が「agent の名乗りが食い違う」として全部止まっていました。記録を tmux の server と照合し、起こし直す前の記録は使わずに片付けるようにしました。今動いている server の中での本当の食い違いは、これまでどおり止めます。

### WSL でも Gemini を対話で起動し、一時ブラウザーを選べる

WSL（Linux）でも、Gemini（Antigravity）を親なし・親ありとも Mac と同じ対話の session で起動するようにしました。これまでは親なしの起動が断られ、親ありの子は 1 回答えると終わっていました。一時ブラウザーの判定で使う Node の見つけ方も共通にし、dashboard の PATH に node が無くても、dsh 用の Node や nvm の Node を使います。WSL の Codex でも一時ブラウザーを選べるようになります。

### provider CLI の導入案内

- NEW AGENT の起動カタログに Claude Code・Codex・Antigravity の CLI の準備状況を載せます。起動口で CLI が見つからないときは、対応する導入ガイドを表示します。
- `agentstack-gemini-setup --check` は、ORRERY Mail の設定が必要なときに確認用と適用用のコマンドを表示します。

### 起こし直したあとも Computer use の Off を名簿に表示

Computer use を Off にして agent を起こし直すと、名簿の `computer_use` が `off` ではなく空になり、cockpit の札がどれも選ばれていない表示になっていました。Off の選択を保存し、名簿と札に `off` を返すようにしました。画面操作の道具を渡さない動きは変わりません。古い版で Off にした agent は、この版で Off を選び直して起こし直した時点から表示が直ります。

### 試験用fresh Mailへ固定宛先の追加指示を送る任意MCPアダプター

[第2段階のfresh送信アダプター](integrations/chatgpt_mcp/FRESH_MESSAGES.md)を追加しました。既定OFFで、運用者が準備した保護clientと最大16件の宛先に固定し、全文preview・digest・永続claimを通して送信します。保存した受領だけをstatusで読み、不明な結果を再送しません。送信権の事前委任、Tunnel共有範囲、無効時の確認と証拠保全を日本語・英語で説明しています。

本番fresh切替の受入前は試験用instance限定です。従来の読み取り入口、通常installer・daemon・UIは維持し、常駐化・spawn・資格移行を含みません。Dashboard API世代とMail公開APIの変更はありません。

### fresh Mail の送信結果を再取得するときに保存内容を照合

同じ request ID の送信を明示的に再実行したとき、以前の受領結果を返す前に、保存された件名・本文・重要度・ACK 要求・topic と元の送信内容を照合します。内容が異なる場合は `RESULT_CONTENT_MISMATCH`、保存された thread と受領結果が異なる場合は `RESULT_REFERENCE_MISSING` で拒否し、既存のメッセージや受領結果を保持します。正しい保存内容では同じ受領結果を返し、重複配送しません。

既存の request ID・intent hash・受領形式と、受信者の退役後にも過去の受領結果を取得できる動作を維持します。既定値を含む送信を対象とし、返信の継承規則、legacy 運用、本番切替、Dashboard API 世代は変更しません。

### 最終活動時刻に会話記録の更新を反映（API 57）

稼働中の tmux agent は、tmux・Mail・紐づけ済みの会話記録のうち最も新しい時刻を最終活動として表示します。Claude・Codex・dsh・Antigravity は履歴ファイルの更新時刻、Hermes は該当する会話の最後のメッセージ時刻を使います。会話記録が無い場合は、従来どおり tmux と Mail の活動時刻を表示します。

### 利用者向けの文書を ORRERY の cockpit に集約

導入・日常の操作・接続先のガイドを ORRERY の日英の文書にまとめました。Telemetry には API・設計などを残し、旧ガイドの URL から移動先を開けます。

### 通常の更新で動作中の常駐を起動し直す

ファイルを更新した後、動作中のスマホ用 relay と Codex App Bridge を起動し直して、新しい画面と同じ版で動かします。対象は、macOS で ORRERY が管理する launchd のジョブと、WSL で有効かつ動作中の systemd ユーザーサービスです。

### 行末に付く Codex のスクロール印を Mail の再試行で認識

空白の数に頼らず、行末の位置と文字の装飾からスクロール印を見分けます。本文の矢印はそのまま扱い、下端に下向きのスクロール印がある間は送信を待ちます。

### Reader の説明と cockpit へのリンクを更新

スマホと Antigravity の日英ガイドを、Reader で agent の作業を把握する手順に合わせました。cockpit のガイドへのリンクと共有の画面画像も更新しました。

### ORRERY を起こし直しても待機中の Claude を正しく表示

Claude の完了行とその下のヒントを、作業中の表示と区別します。dsh と Hermes の状態を読むときは、tmux のセッション名を完全一致で選びます。

### 共通 installer に Gemini の連携を同梱

通常の `install.sh` で Gemini の連携ファイルを導入・更新し、所有記録に追加します。Antigravity CLI の導入・サインインと、手動起動で使う Mail MCP の承認は利用者が行います。

### Reader の画像を読む段からプレビューを開く

スマホの Reader で、画像を読む作業の段をタップすると、ファイル chip と同じプレビューを開きます。API 56 は Antigravity の確認済みの作業フォルダを履歴の binding に加え、画像の相対 path を解決できるようにします。画像は閲覧時点の内容です。

### 文書だけの PR は Ubuntu で文書の検査を実行

README、文書の画像、変更履歴などだけを変えた PR は、文書の整合性・変更履歴・公開前の識別子検査を実行します。コードや実行時に読む指示を含む PR と master への push では全試験を実行します。

### Gemini の初回導入を README から案内

Gemini を Claude Code・Codex・DeepSeek・Local と並べ、Antigravity CLI の設定から NEW AGENT での起動までを日英の README からたどれるようにしました。

### Codex のスクロール印に空白が一つでも Mail を送信

下書きがスクロールしたとき、印の直前の空白が一つでもスクロール印として扱います。通知の再試行では見えている末尾を照合してから送信します。

### Gemini の全モデルと対応する effort を起動欄に表示

`agy models` が返すモデルと effort を組み合わせて選べます。固定の effort は選んだ値を渡し、effort を持たないモデルは指定を省いて起動します。

### 長い Mail の通知を入力欄がスクロールした後も送信

通知の再試行時に、画面に残った下書きの末尾を照合します。同じ Mail の末尾と確認できたら Enter を送り、表示から消えた先頭が原因で通知が止まるのを防ぎます。

### Mail 通知に本文を2000字まで表示

legacy の通知も proxy と同じく本文を2000字まで表示します。上限を超えた通知には、本文の続きがあることを示します。埋め込みタスクでの子の起動時には、登録と受信箱の確認が不要で、後から届いた通知の本文を読むときに `fetch_inbox` を使えることを明示します。

### Agent の権限の状態と変更できる条件を分けて表示

旧運用の agent 一覧に Computer use と Browser の状態・根拠・変更可否・理由を追加しました。生成された Claude Code／Codex CLI では、Browser の Off・Temporary Chrome・My Chrome を選び、確認のうえで同じ会話を再開できます。Telemetry API 世代を 54 に上げました。

生成された dsh／Hermes でも、親の有無にかかわらず左ペインから切り替え、同じ会話を再開できます。

macOS の管理起動による Antigravity CLI にも同じ切り替えと再開を追加しました。変更できない項目には理由を表示します。

道具の選択を省略した生成済みの Codex CLI は、保存済みの既定プロファイルを引き継いで変更できます。親なしの Claude Code／Codex CLI／Antigravity CLI は、本人の会話を確認できれば、承認後に管理起動へ移行して権限を変えられます。Telemetry API 世代を 55 に上げました。

照合済みの Codex CLI の会話 ID を権限の切り替えに使います。Claude Channels と常駐エージェントは再起動による切り替えの対象外になり、直接起動したエージェントの保存設定が期限切れの場合はその理由を表示します。

### スマホのライトテーマを cockpit と同じ配色に

温かい乳白色と ORRERY のオレンジを使い、入力したときに送信ボタンの矢印と縁をオレンジで示します。

### スマホで Antigravity の道具の段とファイルの札を表示

スマホの Reader の段表示を五つのハーネスに広げ、Antigravity の `show_files` で示したファイルを札から開けるようにしました。

### Antigravity の context window を一覧に表示

管理された対話型 Antigravity の statusLine から context window の使用率を取得し、cockpit とスマホの一覧にバーを表示します。親なしの起動と委任した子の両方に対応します。

### Hermes の質問にスマホの Reader から回答

狭い画面の Hermes が出す質問も答え待ちとして表示し、親への通知の対象にします。スマホの Reader では、選択肢と Other から回答できます。

### スマホの入力欄に任意の形式のファイルを添付

画像の上限は 10 MiB で、その他のファイルは 50 MiB まで送れます。上限を超えたときは理由を表示します。

### Inkling のモデルに作者のロゴを表示

DECK、NETWORK、スマホの Reader で、Inkling のモデルに Thinking Machines Lab のロゴを表示します。

### ORRERY Mail に直接つないだセッションでファイルを表示

Claude Code の bot など、loopback の ORRERY Mail に直接つなぐセッションでも `show_files` を使えます。作業フォルダーの外にあるテキストや画像も、絶対パスを明示すれば cockpit とスマホで preview できます。ツールは読み取れる通常ファイルを `present` に入れ、読み取り権限がない場合は理由を返します。

### 幅の狭い Hermes と dsh にも通知と送信が入る

枠の下の線が無い幅の狭い Hermes で、待機中の薄い案内を打ちかけの文と読まず、ORRERY Mail の通知を貼れるようになりました。考え中と道具の実行中は作業中として通知を待ちます。cockpit から複数の agent に同時に送ったときも、幅の狭い dsh と Hermes に届き、受領を確かめられます。

### スマホの Reader 上部で agent 名と権限を読みやすく

DEMO の札を上部の帯の下へ移し、操作ボタンの見た目を小さくしました。押せる範囲を保ちながら、狭い画面で agent 名と権限が収まる幅を広げました。

### 利用ガイドの主な操作画面を更新

DECK、NETWORK、スマホ、Antigravity 起動などの画像と日英の代替テキストを更新しました。`scripts/refresh-docs-media.py` で demo のデータを使って撮り直せます。

### スマホの Reader で Markdown ファイルをプレビュー

ファイルの札から開いた Markdown を見出し、リスト、コード、リンク、表として表示します。幅の広い表は横にスクロールできます。原文表示に切り替え、編集した内容をダウンロードできます。

### 初回導入で詰まる所を直す

Hermes を使うときは、始める前に xz と libatomic を調べ、足りなければ入れる command を 1 行で示して止まるようにしました。
lsof が無い環境でも、自分の dashboard が持つ port を「使用中」と取り違えなくなりました。
Hermes の初回取得は固定 commit だけを浅く取り、進み具合を逐次表示します。
selftest と doctor は、共通部分の合否と Claude の MCP 登録の未承認を分けて示します。
ChatGPT MCP の既定 port を 8792 にして、cockpit の 8791 と分けました。
`--dry-run` が HOME に .pyc を書かなくなりました。

### README と導入ガイドから初回設定をたどりやすく

日英の README と導入ガイドに OS ごとの前提、導入の確認方法、追加機能の入口をまとめました。画面操作の権限、親なしの Antigravity、ChatGPT MCP の既定ポートも現在の動作に合わせました。

### Antigravity で ORRERY Mail の道具を起動時から利用

管理された親なし起動と委任起動の Antigravity で、ORRERY が設定した Mail proxy の `whois` などを起動時から使えます。利用者が Ask や Deny にした道具には、その設定を適用します。

### 人の操作を待っている子を親に知らせる

- Claude、Codex CLI、dsh、Hermes、Antigravity の tmux 子が承認・ログイン・同意・モデル選択などの対応画面で20秒以上待つと、legacy dashboard が ORRERY Mail で親に1回知らせます。Codex のフォルダー信頼と更新の確認、Antigravity の MCP 承認も対象です。

### 画面を切り替える slash command の受領を確認

Enter の後に `/help` や `/model` などの画面が開いたときは、command が受け付けられたと判定します。作業中の Hermes には、通知係が通常文を挿入せず待機します。

### Claude Code の引数案内を slash command の本文と区別

末尾に空白がある slash command で、Claude Code が表示する薄い引数案内を送信確認の対象から外します。Mail の通知係もこの判定を使います。

### すべての harness で、通知と slash command を確かめて送る

Claude Code・Codex・dsh・Hermes・Antigravity のそれぞれの入力欄と候補欄を読み、選ばれた候補が送った command と一致したときだけ Enter を送ります。これまで dsh と Hermes では `/log` を送ると `/login` が、Antigravity では `/logout` が選ばれたまま Enter を送ることがありました。
dsh の入力欄は長い文の先頭を隠すため、通知を貼っても Enter を送らず入力欄に残っていました。見えている末尾が貼った通知と一致すれば送ります。Hermes が送信の直後に描く表示も読み、受領を確かめます。

### slash command の候補欄が出ないときは、そのまま送る

Claude Code が作業中などで `/` の候補欄を出さないと、選ばれた候補を確かめられないとして Enter を送らず、入力欄に command が残っていました。候補欄が出ないままで、入力欄の文が送った command と完全に一致すれば送ります。候補が違うとき・読めないときは、これまでどおり送りません。

### Antigravity とほかのハーネスの道具選択を共通化

- macOS の NEW AGENT で Claude Code、Codex CLI、dsh、Hermes、Antigravity の画面を Off／View／Control から選べます。親なしの Antigravity でも利用できるブラウザのモードを選べます。
- Cockpit とスマホで Antigravity に渡した画面・ブラウザの設定を表示します。設定を確認できないときは Unknown と理由が出ます。
- Antigravity の管理された対話セッションでは、選んだ画面の段に含まれる道具を起動時に許可します。
- Dashboard API 53 は `computer_modes` と Antigravity の権限表示を追加します。

### macOS の NEW AGENT から親なしで Antigravity を起動

Cockpit とスマホから、Git を使っていないフォルダでも親なしの Antigravity を開けます。最初の入力は一度だけ CLI に渡り、起動後は Mail、Reader、Resume が使えます。ORRERY の Mail と hook の設定は起動ごとの専用ディレクトリに置き、終了時に片付けます。Telemetry API 50 は macOS の Antigravity に `capabilities.standalone: true` を返します。

### 起動記録のないエージェントの画面操作・ブラウザーの状態を表示

稼働中の Claude Code／Codex CLI は、起動記録がなくても認識できたローカルの道具と起動フラグを Cockpit とスマホの Reader に表示します。プロセスの引数や画面 relay のモードを確認できない場合は、Unknown とその理由を表示します。

API 52 の `/api/agents` に `permission_source`、`computer_use_reason`、`browser_use_reason` を追加しました。詳しくは [API の権限表示](docs/api.md#get-apiagents) を参照してください。

### 承認待ちの agent に「!」を出す（長い確認でも）

Claude Code の承認の画面が長く、選択肢の下に「↑ N more lines」が出ると、dashboard が承認待ちと判定できず、ORRERY に「!」が出ていませんでした。dashboard の判定を `terminal_state` の判定と共有し、スクロールの印があっても承認待ちとして扱います。通常の権限の確認・hook の確認・MCP の確認で確かめています。

### DeepSeek・Local の dsh の子も Claude の子と同じ利用者の skill を使う

dsh の子は、Claude の子が読む利用者の skill（`$CLAUDE_CONFIG_DIR/skills`、未設定なら `~/.claude/skills`）も読むようになった。dsh が有効と認めた同名の利用者 skill が製品 skill より優先される。利用者の skill の directory が無い環境は従来どおり。Hermes の子は従来どおり製品の skill を使う。詳しくは [launcher の追加 harness](https://github.com/gyroid-eth/orrery/blob/master/docs/launchers.md#標準-spawn-の追加-harnessopt-in) を参照。

- dsh-tui では skill の探索を agent preset が持つので、起動計画の環境に `DSH_AGENTS_HOME`（Claude の設定 dir）を渡す。dsh が認識する frontmatter の名前で一致した製品 skill の link だけを外す。利用者の設定や skill は書き換えない。
- 起動と再開のたびに読み直すので、`CLAUDE_CONFIG_DIR` の変更や利用者の skill の追加・削除が次の起動に反映される。
- 利用者の skill の directory が解決できないか、検査中に消失・変更したり読み取りに失敗したりしたときは、製品の skill だけで起動し、理由を子の `personal-skills.json` に残す。dsh は一つでも読めない skill があると、製品の skill ごと一覧を失うため。
- `DSH_AGENTS_HOME` を変えるので、dsh 既定の `~/.agents` は読まれなくなる。
- 製品の `/log` は、Obsidian モードの条件を満たさないとき、どの条件が欠けているかを確かめて名指すようにした。

### NEW AGENT の task Mail の写しで、親自身に通知を出さない

dashboard から Claude・Codex の子を起こすとき、親への task Mail の写しを CC から BCC に変えた。写しは親の inbox に残るが、ORRERY Mail は BCC に通知を出さないので、親が自分の依頼の通知で起こされない。これまでは、子の完了報告より先にこの長い通知が親の入力欄に入っていた。

### Mail の通知係が待ち続ける理由をログに表示

同じ通知を三度待ったときと、待機理由が変わったときに、宛先、メッセージ ID、理由をログに記録します。入力欄や slash command の候補を確認していることが分かります。

### Antigravity の NEW AGENT で xhigh を選べるように

カタログに `-xhigh` のモデル ID がある系統では、effort の選択肢に `xhigh` が加わります。選んだ段に対応するモデル ID と effort で Antigravity を起動します。effort の付かないモデル ID は従来どおり `low`、`medium`、`high` だけを受け付けます。CLI の launcher（`spawn_gemini_child.sh`、`agent-start-gemini`）は `low`、`medium`、`high` のままです。

### 長い通知で Claude Code の入力欄がスクロールしても送る

Mail の通知が長く、Claude Code の入力欄が中でスクロールして上の枠が「↑ N more」になったときも、見えている末尾が送った文の末尾と一致すれば Enter を送ります。これまでは入力欄を見つけられず、通知が入力欄に残っていました。

### 端末のスラッシュコマンドを確認して送信

Claude Code と Codex の入力欄で候補が開いたときは、選択中の名前と貼り付けたコマンドが一致した場合に Enter を送るようにしました。幅の狭い画面で候補の説明が折り返されても、選択中の名前を読み取ります。
Claude Code が作業中に通常の入力を受け付けたときも、名前付きの入力枠とキューの案内を読み取り、受領を確認します。
作業を終えた Claude Code が次の入力の候補を薄い字で出しているときは、入力欄を空として扱います。
Antigravity の待機画面で、下段にモードが無くモデル名と effort だけが出ているときも、入力待ちと判定します。

### CI の試験とファイル予約を安定化

- macOS の CI で、daemon の相手確認、退役済みエージェントの名簿、Hermes の終了を確認する試験を安定化しました。
- Windows の子ランチャーは、非公開ディレクトリを作る際のユーザー SID を `whoami.exe` で取得します。
- glob 予約は、件数と処理スレッドの CPU 時間で探索量を制限します。OS による実行待ちだけで `GLOB_SCOPE_UNKNOWN` にならなくなりました。

### PR の試験の待ちを短くしました

- PR では macOS の試験を Python 3.12 だけで回します。3.11 と 3.14 は、master に入った後に回します。macOS の試験は同時に少ししか回せず、1 本に約 1 時間かかるため、PR ごとに 3 本回すと待ちが数時間になっていました。

### スマホの Reader で、長い返事もおよそ 1 秒で出しきります

1 語ずつ読む順に出す動きが、1 コマに 1 語ずつしか出さず、長い日本語の返事では数秒かかっていました。その時点で出すべき語をまとめて出し、長い返事でもおよそ 1 秒で出しきります。

### スマホの Reader で返事に書かれた画像パスを開く

agent の返事に画像の絶対パスが単独の行で書かれていると、その行をタップしてプレビューを開けます。更新した cockpit が画像の参照を発行し、スマホはタップしたときにその参照で画像を取得します。

### New Agent のブラウザモード

Browser アイコンから Off、Temporary Chrome、My Chrome を選べます。対応する場合の既定は My Chrome です。Temporary Chrome は子専用の一時プロファイルを使います。Chrome が接続許可を求める場合は Mac で応答するとブラウザ操作が進みます。API 49 で `browser_modes` と `tools.browser_mode` を追加しました。

### スマホの New agent で Local の起動設定と失敗理由を表示

スマホで dsh・Hermes を選ぶと、選択したフォルダで利用できる場合に Browser が表示されます。起動に失敗すると次の操作を英語で案内します。API 49 の `GET /api/spawn-names` に `native_browser_dirs` を追加しました。

dsh・Hermes で Chrome DevTools を明示して選ぶと、Codex と同じブラウザ設定を使えます。

Browser を Off にしても標準の起動設定とハーネス内蔵の道具を保ちます。API 49 の `tools.browser_off` でブラウザ連携だけを外し、`supports_browser_off` で対応を確認できます。

### スマホの Reader で Bash・Shell の記録を開く

Claude Code の Bash と Codex の Shell を押すと、記録されたコマンドと出力が段のすぐ下に開きます。失敗したコマンドは分かっている終了コードを一覧に出します。コマンドと出力は押した操作分だけ取得し、Demo mode では既存の伏せ方を適用します。

### スマホの Graph で親子線と重なる Mail 線をタップできる

親子線が同じ場所にあっても、Mail の線をタップするとその 2 体間の一覧が開きます。

### スマホの入力欄の送り先表示を簡素化

送り先は Reader の見出しの肖像と名前で確認できます。legacy 接続で同じ agent に複数の tmux pane がある場合は、引き続き宛先の pane を選べます。

### スマホの端末プレビューの再接続

端末プレビューが一度途切れても、最後に確認した表示を残し、入力を続けられます。失敗が続いたときは自動で再接続し、同じ pane を確認してから入力を再開します。

### スマホの Reader で編集の差分を表示

Claude Code と Codex の作業の段に追加・削除の行数を表示します。Edit や Write を押すと、その操作の記録だけを取得し、直下に差分を開きます。Demo mode では差分も既存の規則で伏せます。

### スマホの Reader と NEW AGENT の更新を統合

送信直後の表示に添付の縮小図とファイルの札を出し、引用付きの返信は記録が届いても同じ形で表示します。作業の段と、プロバイダー別にモデルを探せる NEW AGENT の画面も同じ更新に入りました。

### スマホの ORRERY をコンピューター名で見分けられるようにした

Tailscale Serve のアドレスからコンピューター名を取り、インストール時のアプリ名とブラウザーのタイトルに `ORRERY · コンピューター名` と表示します。ホーム画面用の短い名前には、コンピューター名を最大 12 文字で表示します。

### WSL2でスマホのReaderを使う

CockpitのPhone accessでWSL2のリレーをsystemd user unitとして管理できます。WSL内にTailscaleがない場合はWindows側を使います。TelemetryのSettingsでHTTPS 9443のServeを追加・削除する前に対象を表示し、確認ボタンで確定します。

### スマホの NEW AGENT にデスクトップと同じモデル選択

プロバイダーのアイコンを選び、そのモデル一覧を検索できます。Local のモデルは接続先を見分けられます。モデルを選ぶと、使えるハーネスと Effort が更新されます。

### スマホの Reader に送信・Mail・返信の動き

送信した発言は引用付きでもすぐ Reader に表示し、同じ発言が履歴に届くと引き継ぎます。新着 Mail は差出人から宛先へ、長い返信は段落・箇条書き・表も画面上の読む順に一語ずつ表示します。視差効果を減らす設定では静止表示になります。

### スマホから送った参照付き返信をカードで表示

スマホの1行形式で記録された参照付き返信を Reader の参照カードで表示します。新しい返信では、引用の改行や空白を選択どおりに保ちます。

### スマホの NEW AGENT に Antigravity のモデルを表示

スマホのモデル一覧に、デスクトップのカタログから届いた Antigravity（Gemini）を表示します。モデルを選ぶと、起動に親エージェントと予約対象の指定が必要だと分かります。

### スマホの Reader が送信した添付を表示

会話に記録された添付を縮小図とファイルの札で表示します。送信直後の控えにも、選んだ画像の縮小図とファイル名が出ます。対応する Cockpit では、スマホで選んだ元のファイル名も保存します。

### スマホの Reader で作業の段をインライン表示

作業中はツール呼び出しを `Working…` の段の中で数えます。完了後は `N tool calls` と所要時間になり、タップで内訳を開けます。作業の段はデスクトップと同じ枠のない表示です。

### Codex の子が起動元の ORRERY 設定を使う

新規起動と再開では、ログインシェルの初期化後に子の runtime・project key・ORRERY Mail の URL を再設定します。別 install の設定を `~/.zshenv` で読み込む環境でも、子は起動元の ORRERY に接続します。

### NEW AGENT の起動通知と後片付けを修正

- Claude Code が「Claude in Chrome」などの起動時の通知を表示すると、NEW AGENT は Enter／Esc の案内から通知を検出し、見出しと端末での再起動手順を表示します。キー操作は利用者が行います。
- 起動失敗の後片付け中に tmux セッションが消えた場合も、dashboard は起動の結果を返します。セッションの不在を確認できた場合は、残りの後片付けを続けます。

### スマホの Demo mode でも返事を順に表示

スマホの Reader でも、Demo mode の返事が一語ずつ現れます。名前、URL、ファイルパスは、表示する語に分ける前に伏せ字にします。

### Antigravity の子が対話画面で動き、報告の後も Mail で次の仕事を受けられます

- macOS の Antigravity の子が対話画面で動き、報告後も Mail で追加の指示を受けられます。
- 子の worktree だけを起動時に信頼し、編集前に予約を確認します。履歴を照合できる子は同じ会話に戻れます。

### Mail 通知と Cockpit の発言の混在を防止

Mail watcher と Cockpit は pane ごとのロックを共有し、貼り付けた文が入力欄に表示されてから Enter を送ります。入力欄が埋まっている場合は自動送信を見送ります。

### Antigravity の対話型 Reader

管理された対話型 Antigravity の発言とツール記録を Desktop・スマホの Reader で読めます。compact の記録を **Context compacted** として表示します。公式フックによる会話の対応付けは API 48 です。

### スマホの Reader にコンテキスト圧縮の進行と完了を表示

- Claude Code・Codex CLI・dsh・Hermes の圧縮中は **Compacting context…** と観測できた経過時間を表示し、完了記録は **Context compacted** の 1 行で表示します。Claude Code の重複する圧縮コマンドと完了出力は畳み、ローカルコマンド出力の色制御文字は取り除きます。
- API 47 の旧運用の `/api/agents` とスマホ用 snapshot に任意の `reader_phase` と `reader_phase_elapsed` を追加しました。

### Mac の子の Computer use を Cua Driver に統一

- NEW AGENT、`/api/spawn`、`--tools` の macOS の画面操作で、Claude Code、Codex CLI、dsh、Hermes、Antigravity CLI は既存の `orrery-screen` を使います。起動ごとの Off／View／Control と呼び出し履歴を引き継ぎます。
- 生成する Codex CLI のホームでは、同梱の GUI 操作経路を外します。Hermes の子は組み込みの Cua Driver toolset と relay の同時読み込みを避けます。

### Antigravity のモデル検出と導入手順を修正

Dashboard のサービス PATH に `~/.local/bin` がなくても、標準の場所に入れた `agy` からモデル一覧を取得します。`agent-start-gemini` は管理された Mail MCP 定義が見つからないときに設定手順を案内します。導入ガイドには、利用枠の有効化、権限モード、公式インストーラーが行うシェル設定の変更を追記しました。

### スマホの Reader から返信の引用元へ移動

返信の上に肖像と引用の書き出しを1行で表示します。押すと同じ会話の引用元へ移動し、必要に応じて古い履歴も読み込みます。人の発言は デスクトップの Reader と同じ右寄せのアンバーの帯と Plex Sans で表示します。

### 親なしで生成した agent の権限を切り替えて再開

- API 46 では、起動時に道具の選択を保存した親なしの Claude Code／Codex CLI でも、元の会話で Computer use または Browser use を変更できます。
- 稼働中は停止前に会話・登録・起動経路と変更後の構成を確かめます。保存設定がない場合などは、一覧に切り替えができない理由を返します。

### 中継で起動した Cua Driver を名簿の詳細に表示

中継コマンドの末尾が標準の `cua-driver mcp` で、ツールのフィルターや `CUA_DRIVER_` の環境変数がない場合も、名簿の詳細の Computer use に `Control` を表示します。

### スマホの Reader で Markdown 画像を表示

発言や記録された Mail の本文に貼られたローカル画像は、cockpit が付けた参照でプレビューし、タップで拡大できます。画像を取得できない場合は説明とパスを表示します。外部の画像はリンクで開けます。

### Mail 本文の Markdown 表示

スマホの Reader と Mail 詳細、PC の二者間 Mail で、本文の表、箇条書き、見出し、強調、コード、リンクを表示します。横長の表は本文の中で横スクロールでき、HTML は文字として表示します。

### 停止済みの子の権限を一つずつ変更して再開できます

Dashboard API 世代 45 の `/api/jump` に `permission` を追加しました。停止と会話の一致を確認できた Claude／Codex CLI の子について、元の `base` と他の道具・承認を維持したまま、Computer use または Browser use を切り替えます。起動に必要な構成を用意できない場合は理由を返します。[再開 API](docs/api.md#post-apijump)

### agent の詳細の role に、設定した役目を出す

- agent の詳細とグラフの説明の role の行は、設定した役目ではなく依頼の関係の中での位置（parent／child）を出していて、役目を変えても更新されないように見えました。role には NETWORK と同じく設定した役目を出し、位置は lineage の行に分けました。

### WSL を agent の作業中に自動で保持する

WSL の従来モードでは、agent が稼働・起動している間や dashboard のページを表示している間、隠れた `wsl.exe` で WSL を保持する。無活動が60秒続くと保持を手放す。状態は dashboard と `agentstack-doctor` で確認でき、`--no-wsl-anchor` で無効にできる。詳しくは [WSL2 のトラブルシューティング](https://github.com/gyroid-eth/orrery/blob/master/docs/telemetry-troubleshooting.md#wsl2-で-ubuntu-の窓を閉じたとき) を参照。

- PowerShell の初回起動が遅い場合や進行表示が混じる場合にも `wsl.exe` の PID を取得する。PowerShell の終了待ちが時間切れになっても、出力済みの PID は利用する。
- 起動の完了時に状態の更新時刻を記録し、保持用プロセスが解放を終えるまで `releasing` と表示する。
- Windows の WMI で保持用プロセスを元の接続から独立させ、同じ起動で Windows PID と Linux 側の準備を確認してから保持成功を表示する。保持を確認できないときは NEW AGENT の通知にも理由と対処を出す。
- systemd user manager と linger が使える WSL では dashboard を user service として登録し、Ubuntu の起動時に dashboard が立ち上がる。linger を確認できない場合は supervised background を使う。

## 2026.11.23

### Hermes の常駐 bot が Telegram の入力を TUI に渡せるように修正

Telegram を設定した常駐 bot の起動時に、同梱の Telegram plugin に TUI への入力許可を設定します。

### WSL・Linux で古い Mail の pidfile から復旧する

ORRERY Mail の起動時、管理対象の runner を記録した pidfile よりも後に同じ PID の別プロセスが始まったと確認できれば、古い pidfile を片付けて起動を続ける。稼働中の runner と判別できない場合や、PID の再利用を確認できない場合の起動保護は維持する。

### 画面操作の中継の試験が遅い CI で落ちないように

- 中継が止まって再送しないことを確かめる試験で、偽の driver の起動にかかる時間を制限時間に含めても足りるように、制限時間を延ばしました。

### Fresh Hermes の会話履歴を表示

確認済みの native receipt で選んだ Hermes の TUI 会話を、ダッシュボードの履歴から読めるようにしました。Telegram への返信が tool の記録にだけ残った場合は、成功した送信の本文を会話に表示します。

### 空の Mail へ切り替える手順に常駐 bot を追加

Claude Channels と Hermes Telegram の指揮引継ぎ、試行、新しい登録での起動と受入、失敗時の復旧を[切替手順](docs/fresh-global-update.md)に追加しました。

### Hermes の Telegram bot が管理設定を読めるように修正

Hermes の既定値を含む設定から、常駐 bot の資格参照と許可リストを読み取ります。

### Hermes の常駐 TUI が待機中に Mail を受け取れるように修正

管理 TUI の準備表示と空の入力欄を確認して、待機中の Hermes に通知を届けます。

### Codex child の Chrome MCP を明示選択に変更

Codex child の生成設定では、`chrome-devtools` と `chrome-devtools-mcp` を直接起動する別名の server を、道具として選んだ場合だけ有効にします。

Chrome 拡張と連携する `chrome@openai-bundled` も、`--tools chrome-extension` で選んだ場合だけ有効にします。Dashboard API 世代 44 では `tools.chrome_extension: true` で選択できます。

### doctor のモデル案内の試験を利用者設定から隔離

- 旧版 Codex CLI の代替モデル案内を、一時ホームと試験用 CLI で検証するようにしました。

### doctor が Codex の予約の確認を誤って「不明」と出さないように

doctor は Codex の plugin の状態を、まず既定の手元の marketplace（`agentstack-local`）だけに問い合わせる。全体の一覧は外の marketplace にも問い合わせるので 1 分以上かかることがあり、5 秒の待ち時間を超えて「不明」になっていた。手元で見つからないときだけ、これまでどおり全体の一覧で確かめる。apply_patch の予約の確認も、子と同じ login shell の PATH で Codex を起動する。

### 稼働中の子を保管期限切れの削除から保護

期限切れの一括削除は tmux、lease、端末上のプロセスを確認し、停止を確認できた子だけを対象にする。端末から保持済みの Claude の子を再開する場合も、Mail の退役解除前に再開中の状態を記録する。

### 保管期限切れの Claude を operator の資格復旧後に DECK から再開

保管期限切れのあとに operator が同じ Mail identity の資格を復旧済みなら、対応する Claude の会話を DECK から Mail 付きで再開できる。DECK は期限切れの記録より新しい復旧 receipt と現在の資格を照合する。[復旧手順](https://github.com/gyroid-eth/orrery/blob/master/docs/persistent-agents.md#期限切れの-claude-を-deck-で再開する)

### スマホ Reader の作業ステップを発言や Mail で区切る

発言、Mail、システム通知の前後にある作業ステップを別々のカードに表示します。履歴を開いたときも、表示中に新着を受け取ったときも同じ順で並びます。

### 作業中の表示と最後の記録時刻を分けて読む

DECK は所要時間や context が取れない作業状態にも `WORKING` を表示します。ライトテーマの作業badge文字は既存の amber token で表示し、背景との区別を保ちます。footer と detail は最後に記録されたイベントを `LAST EVENT` / `last event` と明示し、長い tool 実行中に時刻が古いままでも現在の状態と区別できます。表示用の要約が無い場合は `NO LIVE SUMMARY` と示し、作業中に待機・停止と矛盾する文言を出しません。

既存 provider の状態分類（Codex App の登録中を含む）を表示し、実際の進捗を保証しません。`last_active` の計算・履歴期間・並び順と API 世代34 は変更しません。

### master の試験は連続マージでも実行を継続

- 新しいマージで master の試験が始まっても、実行中の master の試験を中止しません。PR では新しい実行が古い実行を中止します。

### Claude Code の端末再開時にモデルを保持

- 端末で再開したセッションを再登録するとき、起動時のモデル指定が無ければ、SessionStart が報告したモデルか登録済みのモデルを使います。

## 2026.11.21

### Mail を使わずに再開する Claude にブラウザと画面操作を付ける

- API 世代 43 から、`/api/jump` で Claude in Chrome と `orrery-screen` を起動ごとに指定できます。画面操作は新しい起動世代の初期権限を `off`、`view`、`control` から選べます。既定は追加の道具なしで、Mail と hook は無効です。[再開 API](docs/api.md#post-apijump)
- 会話だけで再開した Claude のカードにブラウザの有無と画面操作の権限を表示します。通常の Claude の子も `orrery-screen` の現在の権限を表示します。

### Mail なしで再開した Claude の会話を Reader で表示

ダッシュボードから会話だけを再開した Claude も、既存の自己登録 receipt と今回の起動が同じ会話を指していれば、Reader で履歴を読めます。

### 子 agent に computer use の権限を設定

- `orrery-screen` を明示した子に、版を照合した Cua Driver の12道具を公開します。起動世代ごとの権限と応答上限を適用し、呼び出しの開始と終了を記録します。
- API 42 で operator が Off / View / Control を実行中に変更できます。子の資格で読めるのは自分の起動の権限です。 [準備と確認手順](https://github.com/gyroid-eth/orrery/blob/master/docs/computer-use.md)

### NEW AGENT の作業フォルダ検索

- 作業フォルダ名を、設定済みの検索ルートと明示したプリセットの配下から検索できます。
- `GET /api/fs/dir-search?q=...` を追加し、公開 API 世代を 40 から 41 に更新しました。任意の `under` を渡すと、許可範囲内の指定フォルダの配下だけを検索できます。探索範囲と件数上限は [API リファレンス](docs/api.md#get-apifsdir-search) を参照してください。

### スマホとiPadの閲覧画面を整理

稼働・待機の件数をGraph内に表示し、検索や調整の操作をアイコン化しました。iPadなどの広い画面ではGraphと要確認・Activityを並べて表示します。デスクトップ版と配色を揃え、ダークを既定にしました。ライトへの切り替えはブラウザに保存されます。

### スマホから新規エージェントを起動

**Send from phone** が有効なとき、Graphから新規エージェントを開き、タスクと起動設定を確認してから起動できます。

### Reading Viewの操作に反応する動き

入力欄はテキストに合わせて伸び、送信結果、コードのコピー、参照の追加、新しく届いた返信が操作後に分かりやすく表示されます。

### 非 Claude の親から起動した Claude による登録の上書きを防止

Antigravity などから補助的に Claude を起動しても、内側の SessionStart は親の ORRERY Mail 登録を書き換えません。稼働中の親は DECK と NETWORK に表示され続けます。

### Codex のフック承認状態を新しい保存形式でも正しく判定

Codex CLI がフック定義とプラグイン内容のハッシュを別々に保存する場合も、承認済みの状態を正しく読み取れるようにしました。両方の値が一致しない場合は従来通り起動を拒否し、以前の単一ハッシュ形式との互換性も維持します。また、有効状態には真偽値の true を必須とし、数値の 1 や 1.0 を有効と誤認しないようにしました。

### エージェント一覧で作業場所と実行情報を取得

legacy dashboard の `GET /api/agents` から、作業ディレクトリ、正式モデル ID、effort、harness、context 上限、画面とブラウザの設定上の権限、親子関係を取得できます。確認できない値は `null` です。互換 API 世代は 41 です。[API の仕様](docs/api.md#get-apiagents)

### スマホの Reader に Claude Code の途中経過を渡す

会話の取得元が Claude Code の途中経過に付けた `variant: "update"` を、スマホの Reader が受け取る assistant のテキストイベントにも保持します。通常の発言と同じ表示で読めます。このフィールドの追加に伴い、API 世代は 41 です。

### NEW AGENT と dsh・Hermes に installer の既定の道具を適用

API 41 から、標準の `/api/spawn`（NEW AGENT）で `base` と `tools` を省略すると、Claude・Codex・dsh・Hermes の子に `AGENTSTACK_CHILD_DEFAULT_TOOLS` を適用します。CLI の dsh・Hermes も同じ設定を使います。明示指定を優先し、使えない既定の項目は通知して外します。resume は起動時に記録した選択を使います。[既定の道具](https://github.com/gyroid-eth/orrery/blob/master/docs/delegation.md#installer-の既定の道具)

installer の共通の一覧に `;dsh=` などを付けると、provider ごとの一覧を設定できます。`--child-default-tools 'mcp:cua-driver;dsh='` は dsh 以外に `cua-driver` を渡します。

複数行の依頼を `/api/spawn` から送ったとき、依頼メールの件名を1行に整えます。依頼文はメール本文にそのまま載せます。

### 入れ子の Claude 起動から親セッションの登録と履歴を保護

Claude や Codex の中から別の Claude を起動した場合、内側の SessionStart は親の ORRERY Mail 登録、owner token、会話のセッション索引を更新しません。内側の Claude はそのまま利用できます。

### 異常終了した子を再起動せずに再開

終了処理を通らずに停止した子を、マシンの再起動を待たずに dashboard から再開できるようになりました。通常起動中と再開中の異常終了が対象です。dashboard は別の tmux サーバーに子が残っていないかも含めて停止を確認し、保存済みの認証情報が一致した場合に再開状態を修復します。中断された再開の保持期限は引き継ぎます。

### Claude Code の computer use 権限画面を承認待ちとして表示

Claude Code が macOS の computer use 権限を求めている間は、ダッシュボードの一覧と Reader に返事待ちを表示します。狭いペインで見出しや選択肢が折り返されても判定できます。

### ORRERY で起動する Codex の Full Access 設定

`AGENTSTACK_CODEX_SANDBOX=danger-full-access` を設定すると、legacy mode の Codex CLI の新規起動と dashboard からの再開で Full Access を使えます。既定は `workspace-write` です。設定は通常の再インストールで引き継ぎます。[設定ガイド](https://github.com/gyroid-eth/orrery/blob/master/docs/telemetry-configuration.md#launcher)

### Legacy watcher が interactive persistent agent に Mail 通知を配送

有効な interactive runtime を確認した場合は、agent 名と一致する tmux session に通知を届けます。headless 配送の失敗、不正な manifest、manifest がある状態での配送 helper 不在は再試行に回します。

### Codex の未送信入力による作業中の誤表示を修正

停止中の Codex で、未送信の下書きに字下げした `❯` と `Working` 行が含まれていても、ダッシュボードは待機中と表示します。

### スマホの会話で大きな写真を開けるようにする

スマホの表示上限に合わせた画像を取得し、会話内のサムネイルと拡大プレビューに表示します。

### スマホ用の画面でも山括弧で囲んだリンク先を読む

スマホ用の画面が同梱する Markdown の描画を本体の最新にそろえました。空白を含むパスを `[名前](</path with spaces/file.png>)` と書いたリンクが、スマホでもリンクとして読まれます。ローカルのパスを開くのは、これまでどおり relay が発行したプレビューの参照だけです。

### NEW AGENT から親なしで立てた Codex は、普段の承認設定で起動・再開

NEW AGENT で親を指定しない起動と、その記録があるセッションを dashboard から再開するときは `--ask-for-approval` を省略します。Codex は有効な設定の `approval_policy` か自身の既定値を使います。親付きの起動（delegate の子など）と、親なし起動の記録がないセッションの再開では、既定の `never` または明示した `AGENTSTACK_CODEX_CHILD_APPROVAL` を使います。詳しくは [delegation](https://github.com/gyroid-eth/orrery/blob/master/docs/delegation.md) を参照してください。

### Mail 復旧後の Claude 再登録で現在の会話を記録

Mail の起動前などに開始して shell 登録できなかった Claude session は、SessionStart の情報を後続の Bash に引き継ぎ、同じ identity の `agentstack-reregister` 成功時に現在の会話の receipt を保存します。通常起動の追加待機・Mail 呼び出しはありません。他人の代筆・別 project・古い receipt の拒否は維持し、credential がない identity の自動 enroll は行いません。`CLAUDE_ENV_FILE` がない起動や更新前の session は対象外です。詳しくは [hook reference](docs/hooks.md#record-session-indexpy) を参照してください。

### Codex の追加指示キューや表示名の footer があっても作業中と読む

Codex が現在の `Working` 行と入力欄の間に追加指示のキュー（`Queued follow-up inputs`）を表示していると、そのキューを返答の区切りと読み、作業中の agent を入力待ちと表示していました。入力欄の直上にある完全なキュー表示だけを除いてから現在の操作領域を読み、`Working` 行の作業中と経過時間を保ちます。キューだけでは作業中にせず、キューの後の返答・完了表示・承認・質問や、本文の引用は従来どおり作業中にしません。

footer のモデルが `GPT-6.1 Terra max` のように種類を空白で区切る表示名で、`Context` の表示が無い場合も、入力欄の footer と認めずに入力待ちとしていました。この表示名を footer と認め、モデルは `GPT-6.1-Terra` と種類まで読みます。effort（`max` など）はモデル名に含めません。compact の可否判定と API の世代は変えません。

## 2026.11.16.1

### statusLine 未設定の Claude Code でも作業中の状態を表示

Claude Code の auto mode・accept edits で、statusLine を設定していなくても作業中の表示と経過時間が出るようになりました。入力待ちの画面は引き続き待機中として表示します。

### Dashboard の tmux の起動を減らす

provider の停止を見る 5 秒ごとの確認が、動いている Codex の agent ごとに毎回 tmux で PARENT_AGENT を読み直していたのを、session ごとに 1 回にしました。`/api/graph` の親子の読み取りも、10 秒ごとに全 session へ起動していた tmux を、新しい session だけにしました。`/api/graph` の答えも `/api/agents` と同じく 4 秒だけ使い回し、POST の操作のあとは捨てます。provider の停止を見る間隔は 5 秒から 10 秒にしたので、停止の検知は、停止から通知まで 5〜10 秒だったのが 10〜20 秒になり、最大で約 10 秒遅れます。API の形と各値は変わりません。

### Dashboard の CPU 負荷を下げる

`/api/agents` の答えを、計算を始めてから 4 秒だけ全 scope で使い回します。spawn・kill・exit・annotate・reactivate など POST の操作のあとは、すぐ作り直すので、操作の結果は次の読み取りに出ます。API の形と各行の内容は変わりません。実行中でない行の会話 record の結び付き、Mail の最後の指示、時刻の変換も、変わっていない間は読み直しません。

## 2026.11.16

### Hermes の Mail 起動と Telegram の資格診断

fresh の管理下 agent が使う Mail MCP に、選択済み Python を明示的に渡し、PATH の別の Python で起動する失敗を修正しました。Hermes Telegram の `credential-unavailable` は維持し、設定・参照・資格取得の失敗理由だけを owner 専用の診断に残します。資格の値や helper の出力は記録せず、HOME や Keychain の設定も変更しません。

### 管理下の Hermes に bot 用の TUI を同梱

Hermes の管理 installer は、固定 source と既存 PM の Node/npm で TUI を build し、独立した新世代に収録します。TUI が欠ける・build に失敗する場合は公開せず、以前の世代を保持します。source・lock・tool・出力を receipt で照合し、Telegram bot には検証済みの TUI と Node の path を渡します。通常の子と CLI の起動計画は従来どおりです。起動時の npm 取得や手動での旧世代の修理は必要ありません。

### スマホの会話にも Agent steps を表示

Claude・Codex の完了操作を PC と同じ段で表示し、作業中の経過時間と終了後の折り畳みを追加しました。Demo の既存の伏せ方と reduced motion に対応します。道具の重複ラベルを省き、ファイル・画像・Mail・未対応の道具の表示は保持します。中継は短い投影済み項目だけを追加し、生の引数・出力や preview の許可を追加しません。

### fresh の未終了 run を確認して閉じる

prepared context 共通の `resolve-ended --launch-id --confirm-ended` を追加しました。現在の本人・世代・run と記録済みの process／pane／group を再照合し、終了コード不明の解決記録を実際の終了記録と区別します。観測不能・記録不足・生存は拒否し、旧 run を保持します。

Hermes の wait と子の終了を確認した非0終了は実コード付きの失敗として記録し、次の通常起動へ進めます。閉じた run への配送・hook・session の追記を止め、日英の復旧手順を更新しました。

API の互換の世代を **39 → 40** に上げました。fresh の spawn-status は `resolved-ended` を区別し、この確認終了では過去の receipt があっても `native_ready:false` とします。`ended` の native_ready は起動 receipt の成立を示し、task の成功ではありません。

### Demo中もスマホへ通知し、本文のプレビューを隠す

Demo中も返事待ちとターン終了を通知し、本文のプレビューは端末の設定にかかわらず隠します。通知名はスマホ画面と同じ伏せる規則を使います。ベルから有効化や通知種類の変更ができ、Message previewsの保存済み設定はDemoを切ると戻ります。Demo状態が不明・未対応の場合は引き続き送信しません。

### スマホでReaderを閉じると、読んでいたagentを中心に表示

Graphのagentや検索結果から開いたReaderを×やBackで閉じると、最後に読んでいたagentと関連の強い最大5体をFocusで表示してFitします。Activityなどから開いたReaderは元の画面に戻ります。

### スマホのグラフで全agentの名前を表示する

Focus・Allの両方で、肖像の下に全agentの名前とRoleを表示します。選択中の名前は従来の大きさを保ち、それ以外は小さく表示します。拡大率が75%未満では名前とRoleを隠します。Demoの伏字と、名前から正しいagentのReaderを開く動きを維持しています。デスクトップのNETWORKの表示は変わりません。

### スマホのReaderから通知するagentを選べるようにする

Android ChromeのReader上部にベルを追加し、全agentの返事待ちと、選んだagentのターン終了を端末へ通知できるようにしました。本文previewは端末ごとに既定オフで、明示操作からだけ通知の許可を求めます。Readerの起動完了と同じoriginの最新名簿を待って開き、FreshではMail identityも入力先へ渡します。

`--with-mobile-push` で通知用のoptional依存を正規installerから用意できます。通常installでは追加せず、通知を有効にするまで購読も鍵も作りません。relay側の観測、重複・再試行・件数の上限、本人確認、配送先制限とDemo中の抑止を追加しました。取得・送信の途中でsleepをまたいだ古い観測は捨て、履歴取得は用途や成否によらず最終試行が古い順に回します。同時に作業を始めたagentの履歴を取り切れなければ次巡へ持ち越します。

## 2026.11.13

### スマホのReaderで本文を参照して返信する

発言の本文を選ぶと選択範囲の下にReply with referenceを表示し、入力欄の上に参照カードを置きます。カードを外しても返信は残ります。参照・返信・画像pathを合わせた1行をReviewで確認し、4096 bytesを超える場合や送り先・Readerの参照元が変わった場合は送信を止めます。

選択中のタブスワイプと履歴更新による移動を抑えます。Claudeの本文全体が同じidの単独pasted_contentで包まれていた場合は中身を表示・照合し、混在や不一致は変更しません。送信のrelay・入力検証・API世代は変更しません。

### スマホで末尾の改行を含む貼り付けを確認して送る

入力の末尾にある連続したCR/LFだけを送信文から除き、Reviewと送信で同じ1行を使います。途中の改行は自動で置換せず、4096 bytes超や使えない文字とともに、入力欄の近くへ送れない理由を表示します。ReaderとTerminalの入力・画像pathを足した合計に同じ規則を適用し、relay・cockpit・コードのCopyは変更しません。

### スマホのFocus表示でタップして中心を切り替える

GraphのFocus表示では、周りのagentをタップするとそのagentと関連の強い最大5体へ切り替えてFitし、中心のagentをタップするとReaderを開きます。All表示はこれまでどおりタップでReaderを開きます。Enter・Spaceと読み上げ用の操作名も同じ規則に揃えました。

### スマホのグラフから会話を直接開き、名前と役割で探す

既存のグラフ・ロゴ・書体を保ち、登録されたRoleを表示します。ノードや検索結果からそのagentのReaderへ直接移り、検索結果のFocusで中心を切り替えられます（Focus表示でのタップの規則は上の節）。下部の選択agent・Historyカードと凡例を整理し、拡大操作をグラフ内へまとめました。

Context・状態・Roleだけの更新では該当ノードを描き直し、位置と手動の拡大率、他ノードの肖像を保ちます。モバイル用の限定表示項目だけを追加し、外部Telemetry APIの世代は変更しません。

### デスクトップのDemo表示をスマホへ自動で反映

デスクトップで有効にしたDemo modeと追加の伏せる語へスマホも追従します。画面を再読み込みせず表示だけを切り替え、入力中の文・添付画像とコピー・送信の元の値を保持します。状態を確認できないときは画面を隠して再確認を案内します。通常の閲覧だけを使う構成も維持します。

デスクトップ側とreaderの両方の更新が必要です。内部の表示同期経路だけを追加し、外部向けTelemetry APIの世代は変更しません。手順は[スマホのDemo表示](https://github.com/gyroid-eth/orrery/blob/master/docs/mobile.md#demo-modeのとき)を参照してください。

### スマホから複数の画像をまとめて確認して送れるようにした

画像を合計10枚まで複数選択し、後から追加・1枚ずつ取り外して、既存の確認画面から一度に送れます。画像一覧は高さを抑え、送信後やClose時にプレビューの参照を解放します。既存の保存経路を1枚ずつ使い、途中の失敗や宛先変更で残りの追加を止めます。1枚あたりのサイズ制限と、文・全画像のpathを含む4KiBの入力制限は引き続き適用します。APIの世代変更はありません。

### Hermes の初回依頼で Mail の道具が見つからない問題を軽減

Hermes の接続先を問わず、初回の道具一覧を作る前の MCP 検出待機枠を、対話・単発実行とも45秒に揃えました。起動の遅い Mail が登録される前に初回依頼が始まる事例への補正です。接続が完了すれば直ちに進み、45秒を超える場合は Hermes 本来の起動を続けます。固定時間の sleep や再試行は追加していません。

### Hermes の Exa SDK を固定 runtime に同梱

managed Hermes の install 時に、上流で版が固定された `exa` extra を準備します。Exa の初回検索で SDK が子専用の別環境に入り、再起動しても使えない問題を直します。既存の install も新しい runtime 世代へ更新し、公開前にその環境で SDK を import できることを確認します。私有設定の runtime 参照を更新後の `current.json` に合わせ、新しい子で利用してください。

### スマホの Reader に入力画像を表示

会話に記録された人の入力画像を、小さな preview で表示します。タップすると既存の拡大表示を開きます。画像の取得は PC が発行した既存の reference と relay の許可を使います。

### スマホの Reader の Mail から agent に移動

Mail カードの名簿にある agent の名前・肖像を押すと、その agent の Reader に移ります。本文の開閉とは別のボタンにし、キーボードでも操作できます。送った Mail の記録に送り手が無い場合は、読んでいる会話の本人の名前と肖像を表示します。

### dsh・Hermes の web_search を共通設定で選択

managed spawn manifest の `web_search` に Exa の資格参照と SearXNG の URL を設定し、両 harness の検索先を共通に選べるようにしました。未設定の製品の既定は従来どおりです。起動ごとの `POST /api/spawn` の任意 field `web_search=exa|searxng` と内部 launcher の `--web-search` も保存して引き継ぎます。API 世代は変えません。

鍵の値は既存の Keychain / Secret Service と native の資格 helper で取得し、起動計画・設定ファイル・引数に保存しません。鍵無し・検索先の停止は検索時にエラーを返します。SearXNG の応答が200でも、結果0件かつ応答しなかった engine がある場合はその理由を表示します。[設定方法](docs/managed-catalog.md#native-の-web_search)を参照してください。

### fresh の Hermes TUI で Telegram を使う

準備済みの登録から本物の Hermes TUI と同梱 Telegram plugin を起動し、Telegram の受信・返信、Mail と待機中の通知、端末からの入力を同じ会話で使えます。鍵は非秘密の参照から process 内で読み、通常の子と同じ設定生成・本人照合・予約と鍵の guard を共用します。停止は TUI の終了と終了記録を確認し、異常終了は結果不明として次の起動を止めます。実 Telegram と WSL 実機の受け入れは未完です。

### fresh の登録で Claude Channels を起動

準備済みの fresh context を指定した常駐 profile から、通常の起動・本人照合・予約 hook を共用して Claude Channels を起動できます。停止時は provider の終了を待って終了記録を残し、同じ本人で再起動します。異常終了は結果不明として次の起動を止めます。旧形式の profile の動作は維持します。

### スマホの会話にも、見せた画像を表示

agent が ORRERY Mail の `show_files` で見せた画像を、スマホの Conversation の発言の流れに小さく表示します。タップすると拡大し、元のファイルの chip は tool の折りたたみの中にも残ります。画像以外は名前を表示します。

取得には PC と同じ許可済み参照と、スマホの既存の受け付けを使います。一覧は画面付近の画像だけを取得し、Pillow がある環境では最大320pxへ縮小します。Mac と WSL で同じ処理です。

### 更新の後に agent を起動し直す案内

更新の後は、動いている agent（常駐 bot を含む）を起動し直すまで、新しい指示と ORRERY Mail の道具（`show_files` など）が届かないことを、インストールの手順に書きました。managed merge の preview を承認しなかった場合は、指示も更新されません。

### スマホでORRERYをホーム画面のアプリとして開く

Android Chromeのメニューからインストールすると、ホーム画面のアイコンからURLバーなしで開けます。古いブラウザのショートカットは消して入れ直してください。上の帯と下の入力欄は端末のsafe-areaに収めます。Tailscaleと本人のアクセス条件は今までどおり必要で、offlineで記録を保存する機能は追加しません。

別のアプリを見て戻っても、開いていたagent・Conversation/Terminalのタブ・読む位置・下書きが残り、送り先のpaneを再確認してから入力を有効にします。Androidによるページの破棄などで読み込み直した場合は、その起動中のagent名とタブを戻します。Mailの識別IDが保存にある場合は、送信をOFFにしたりlegacyへ切り替えたりしても、名簿と一致するときだけ戻します。同じ名前の別agentに替わった場合や名簿にIDが無い場合は一覧から選び直します。IDの無い旧保存は名前で戻します。本文や下書きは保存しません。読み込み中に背景で中断したfile previewは、復帰時に同じ参照で取り直します。送信の確認は30秒で期限切れになり、結果不明の場合も自動で再送しません。

## 2026.11.10.1

### スマホの入力欄から画像を1枚送る

スマホの入力欄の＋で画像を1枚選ぶと、送り先の pane の作業 folder の `.orrery-input-images/` に保存し、その置き場所を送る文の末尾に足します。保存の前に画像を描き直し、位置情報などのメタデータを落とします。JPEG・PNG・静止 WebP、10 MiB まで。7日より古い画像は次の保存のときに消え、1つの folder に 50 枚までです。送る前の確認には置き場所を含めた全文が出て、今までどおり Send once で一度だけ送ります。画像の受け口も文字の送信と同じ relay の検査を通り、Tailscale を通らない要求や本人以外からは保存しません。ORRERY 本体の bridge もこの版に更新したときだけ＋が出ます。

### スマホの入力欄を画面の下に常に置き、送る前の確認をその場で行う

スマホの Conversation と Terminal の下に、宛先のチップが付いた入力欄を常に置きます。鉛筆のボタンはなくしました。↑を押すと、同じ欄が「送りますか？」の確認に変わり、宛先・全文・Enter を見てから Send once で一度だけ送ります。Edit で入力に戻れます。宛先のチップを押すと pane を選び直せます。送信前の検証・一度だけの送信・結果不明の照会・30秒の期限は変わりません。

### スマホの Review input からターミナルの末尾を外し、上の帯の i を削除

スマホから agent に打つときの確認（Review input）では、ターミナルの末尾の枠を出さず、送り先と送る全文だけを見せます。送り先の行を押すと pane を選び直せます。上の帯の i ボタンと説明の panel を削除し、取得の上限・更新間隔・表示時刻は Terminal の下端の短い1行に移しました。pane を選ぶ前に鉛筆を押したときは、入力欄の上に案内を出します。送信前の検証・一度だけの送信・結果不明の照会は変わりません。

### Codexの空欄とnative footerを認識して自然通知を届ける

Codex 0.163.0の `GPT-6.1-Sol default · <cwd>` と警告footerを、空欄の下の既知の表示として認識します。未知の行・入力途中・承認待ちは引き続き通知を見送ります。子の起動に必要なsandbox外実行の本人承認を[日英のfresh手順](docs/fresh-global-update.md)に明記しました。Mac の実機で、Codex と Claude の子と親の自然通知の往復を確かめました。

### freshの通知先照合とCodex再開設定を修正

- Codexの既知の空欄placeholderを入力なしと扱い、processの出生を記録・照合ともC localeで取得します。未知のplaceholderとClaudeの色なし提案は引き続き入力ありとして通知を見送ります。既存の別locale記録は自動変換しません。
- fresh Codexの再開では、proxy・plugin MCP無効化等の設定をすべてresumeの後ろに置きます。親のnetwork許可の追加も既存の子launcherと揃え、`AGENTSTACK_CODEX_NETWORK` で追加を止められます。通常のtool承認は維持します。
- fresh Mailの送信・返信schemaに宛先のID／名前・期待名・to/cc/bccと制約を公開します。
- [freshの手順](docs/fresh-global-update.md)にClaude初回画面の人による操作と通知の既知の制限を追記しました。Mac の実機で、Codex の親の再開後の本人照合を確かめました。

## 2026.11.10

### スマホの会話で、開いた Mail に肖像からの線を引く

開いた Mail の左に、送り手の肖像の下から本文の終わりまで細い線を引き、会話の続きとして読めるようにしました。light では、肖像の右下の provider のロゴが黒い丸で表示されていたのを、PC と同じ色にそろえました。

### 子を立てる手順に、サーバーから model を読む Local の指定を足す

delegate skill の DeepSeek・Local の子を立てる手順で、provider には catalog が返した接続の id をそのまま送るようにしました。サーバーから model の一覧を読む Local では、選んだ model 行の `url_index` と `url_key` を写して送ります。これまでの例ではこの2つが無く、起動が `spawn_pair_unavailable` で断られていました。

### スマホの会話で、続いたツールの呼び出しを1行にまとめる

続いたツールの呼び出しを「N tool calls · 名前 ×回数 · 時刻」の1行にまとめ、押すと開閉します。新しい行が届いても、開いたまとめ・focus・見ている位置はそのままです。受け取った Mail の記録に宛先が無いときは、unknown ではなく会話の本人を宛先として肖像付きで出します。

### スマホの会話で発言者と Mail の相手を読みやすく

発言者の見出しを、肖像・provider の小さなロゴ・agent 名・時刻にまとめました。Mail も同じ肖像を使い、色枠を外して送り手から宛先への1行と件名を主役にします。複数の宛先が入りきらなければ丸を重ねた列と残りの人数に切り替え、送り手の名前を優先して残します。high・urgent は小さな点で示し、肖像の頭文字は本文をまたぐコピーに混ぜません。

### 狭い Codex pane の作業中表示を正しく読み取る

現在の `Working` / `Thinking` 行が幅で省略されても作業中と判定し、読み取れた経過時間だけを表示します。過去の状態行や引用を現在の作業とみなさない判定は維持します。

### dsh でサーバーが宣言した画像入力を使えるように

動的 backend の `/v1/models` が返す画像対応を dsh のモデル定義へ渡し、DeepSeek・GLM などで画像を送れるようにしました。`video` なども併記された宣言では対応する種類だけを残し、宣言の欠落・不正・過大、`text` の欠落では text のみを保ちます。固定 backend の宣言と context・出力予算は変更しません。

### GPTのモデル名を省略せず表示
Codexのstatuslineと登録値にある接尾語を、未知の名前も含めて保持し、`GPT-6.1-Sol`のように完全な名前で表示します。effortは含めず、Claude・Localの短い表示は維持します。

### スマホのConversationを本文中心の全画面に

上部を顔・名前と操作の細い帯にまとめ、入力は右下の鉛筆から開く形にしました。説明はiに置き、未確認・通信断・送信失敗は隠しません。Review input → Send onceの確認を残し、キーボード・safe area・Back・previewの重なりに対応します。

assistantのMarkdownに太字・見出し・リスト・表・コードとCOPYを追加し、SHELLのコマンドと出力をまとめます。自動通知は短い活動の要約で出し、送信の仮の行はSHELLとも対応づけ、Dismissか期限で消せます。描画器は既存ソースを無改変で同梱し、同期を確かめる試験を付けました。360px・390pxで本文の面積80%以上を回帰試験にしています。API世代を38→39に上げ、mobileのsnapshotに作業中だけの任意の`work_disp`を追加しました。経過が無いときはWorkingだけを出し、画面を開いてからの時間は数えません。

[スマホの使い方](https://github.com/gyroid-eth/orrery/blob/master/docs/mobile.md)

ReviewはConversationの上の小さな入力panelで送り先と端末末尾を確かめる形にし、送った後は会話と送信の吹き出しへ戻ります。受領と結果不明時の照会は残します。上の帯の操作は44px四方以上にし、mobileのtouchでiの開閉を試験しています。

Terminal tabも枠と常時の注記を外し、短い末尾を画面の下端へ寄せて表示します。長い行は元の字下げを保って折り返し、罫線だけの行は幅で切ります。読み返し中の停止と取得失敗は表に残し、更新時刻・上限などはiで確認できます。

Terminalの末尾を対応する組み合わせでは120行・12KiBまで増やしました。古い取得側・表示側との組み合わせでは40行・6KiBを保ち、JSON全体の16KiB上限に合わせて末尾を短くします。

Conversationの本文を左へ、Terminalの本文を右へスワイプして切り替えられます。縦スクロール・選択・横スクロールが必要な表やコード・画面端の戻る操作を優先し、入力や確認のpanelと送信中は切り替えません。

### agent の役割とタスクの説明を利用者が編集できるようにする

annotationに200字までの`task`を追加しました。Mailへ登録された元の説明を変えずに表示を上書きでき、空文字または`null`で保存すると元の説明へ戻ります。dashboardの一覧とNETWORKでも上書きを表示します。

`POST /api/annotate`は、省略した欄を維持し、明示的な空文字または`null`でその欄を外す部分更新になりました。role・emoji・group・taskに共通で、全欄が空になったときだけannotation全体を削除します。role・emoji・groupの既存の全項目送信は従来どおりです。新しい欄と更新の意味を API の利用側が識別できるよう、`GET /api/version`の互換世代を37から38へ上げました。

読み取り専用MCPアダプターもlegacy・freshの両方式でAPI 38を受け付けます。公開するagentの欄は増やさず、annotationとタスクの説明は返しません。未知のAPI世代は引き続き拒否します。

### Local GLM の表示と DeepSeek の版表記を揃える

Local の GLM を名簿・ネットワーク図で識別できるようにし、`glm-5.3-flash` を `GLM 5.3 flash` と表示します。`deepseek-v4.1-flash` のような `v` 付きの版も正規化します。送信用の元の model ID は保持します。

### MCPの読み取り専用の範囲と一覧APIの説明を明確化

MCPアダプターの[日本語ガイド](https://github.com/gyroid-eth/orrery/blob/master/docs/chatgpt-mcp.md)と[英語ガイド](https://github.com/gyroid-eth/orrery/blob/master/docs/en/chatgpt-mcp.md)に、freshの一覧取得は既存のMailの書き込み用transactionを通り、「読み取り専用」はMCPに書き込み操作を公開しない意味であることを補足しました。DB層で書き込みや書き込み用ロックが一切ないという保証ではありません。

一覧APIのdocstringも、API 37で追加したproject情報を含む現在の応答に合わせました。機能・API世代・認可・transactionの実装は変更していません。

### NETWORKの線の上の数が、cometと同時に増えるようにする

これまで、comet と Mail の card はすぐ出るのに、線の上の数は最大で約13秒遅れて増えていました。今は、新しい message が入るとdashboardがgraphをその場で作り直すので、comet と同時に増えます。新しい message が無い間は、今までどおり8秒に1回だけ作り直すので、負荷は増えません。数は今までどおりgraphの値で、表示の期間の絞りもそのまま効きます。

### agent が作った file や画像を、cockpit の History の chip にする `show_files`

ORRERY Mail の proxy に local の tool `show_files` を足しました（`paths` に 1〜8個）。proxy の中だけで完結し、Mail server へは送らず、何も書かず、file の中身も読みません。`lstat` で在るか・種類・大きさだけを返します。cockpit は記録に残ったこの呼び出しから History に chip を出し、作業 folder の中・種類・大きさの確認は preview の側で従来どおり行います（cockpit 側の対応が要ります）。Claude・Codex・dsh・Hermes の managed な指示に「Showing Files」の節を足し、同梱の `/log` は書いたログを、`/delegate` は報告の前に成果の file を `show_files` で見せます。`/log` は、ログが作業 folder の中にあるとき、その機械で初回に一度だけ chip のことを一行添えます。Claude の設定の雛形はこの tool を確認なしで許可します。詳しくは [Codex App 統合](https://github.com/gyroid-eth/orrery/blob/master/docs/codex-app.md) と [Launchers の `/log`](https://github.com/gyroid-eth/orrery/blob/master/docs/launchers.md#log) を参照してください。

### スマホの会話の記録で、file の tool の行にも file と画像の chip を出す

cockpit は file や画像の参照を、file の tool の呼び出し（Read・Write・Edit・apply_patch・SendUserFile など）の行に付けます。スマホの Conversation は、chip を発言の吹き出しにだけ描き、tool の行では描いていなかったため、実際の記録では preview を開ける chip が出ませんでした。tool の行にも chip を描くようにしました。preview の守り（cockpit の確認・大きさ・PNG の確かめ）は変えていません。

### スマホのfile・画像のpreviewから、表示している中身を端末に保存できるようにする

previewを表示できたときだけ**Save**が出て、表示しているもの（textは表示した範囲、画像はcockpitが描き直したPNG）をbrowserのdownloadとして端末に保存します。新しい経路や読み直しはなく、保存するのはpreviewと同じ物だけです。保存したfileは端末に残ります。詳しくは[スマホで状況を見る](https://github.com/gyroid-eth/orrery/blob/master/docs/mobile.md#スマホでagentの会話の記録を読む)を参照してください。

### スマホの会話の記録で、fileと画像のpreviewを開けるようにする（Phone access の History の中）

Historyがオンのreader（policyの確認があれば既定でオン。SettingsではPhone access）では、Conversationのtoolの呼び出しに出てきたfileと画像のchipを押すと、今の中身をpreviewで開けます。`--disable-history`で会話の記録と一緒に切れます。readerはcockpitの固定のroute `GET /telemetry/conversation/preview`をloopbackで呼び、記録・binding・作業folderの範囲・canonical path・種類・大きさ・画素数の確認は、cockpitがそのたびに行います。名前で隠したり中身を伏せたりはしません。スマホが送るのはagentの名前とreaderが発行した参照のIDだけで、pathもcockpitの参照も送りも受け取りもしません。textは先頭32 KiBを文字として表示し、HTMLやSVGも実行しません。画像は画素だけのPNG（1辺8192 px・8 Mpx・4 MiBまで）に限ります。text・画像に写った鍵や私的な文章はそのまま届くので、それでよい端末に限ってください。Close・背景移行でpreviewを消します。詳しくは[スマホで状況を見る](https://github.com/gyroid-eth/orrery/blob/master/docs/mobile.md#スマホでagentの会話の記録を読む)を参照してください。

### 任意の読み取り専用MCPアダプターと所属確認

ChatGPTなどからORRERYの状態・一覧・個別agentを読み取る任意のアダプターを追加しました。通常のinstaller、サービスの起動設定、UI、hook、Mail操作は変えません。spawn・送信・OAuth・常駐化には対応しません。

legacyは明示した1つのprojectに限定し、agent・finished・gone・retiredと直近30日の履歴という範囲を返します。freshは同一Mail instance全体の安定ID・capability・退役/未観測状態を保持します。未知API世代は拒否し、名前を切り詰めて別名として公開しません。

所属を確認できない旧応答を推測で通さないため、Dashboard APIを36から37へ上げました。legacyの `/api/agents` に応答全体と各行の `project_key` を追加し、曖昧なtmux行の所属はnullにします。既存の行の表示・生存判定・書込み認可は変更しません。アダプターのlegacyはAPI 37、freshは検証済みの34・35・36・37だけを受け付けます。

秘密pathを保持するTunnel転送、Host/Origin検査、接続先の実証、pair時のローカル書込みと公開fieldを日英で説明しました。[日本語ガイド](https://github.com/gyroid-eth/orrery/blob/master/docs/chatgpt-mcp.md)・[English](https://github.com/gyroid-eth/orrery/blob/master/docs/en/chatgpt-mcp.md)を参照してください。

## 2026.11.05.2

### 別の場所の install を uninstall しても、スマホの reader の launchd job を止めない

`scripts/uninstall.sh` は、スマホの reader の job（`org.agentstack.mobile-relay`）を、uninstall する install のものであるときだけ止めて plist を消します。対象は、既定の場所（`~/.agentstack`）の install、manifest がその job を記録している install、job の `--config` がその install の `mobile.json` を指している install、job の reader の script がその install の中にある install の 4 つです。`--install-dir` で別の場所の install を uninstall したときは、job に触れません。

通常の uninstall の動作は変わりません。利用者への影響はありません。

試験の 1 つが、本物の HOME のまま uninstall.sh を走らせていました。そのため、試験を回したコンピューターで動いていた reader の job が消えたことがあります。この試験は一時的な HOME で走るようにしました。また、試験の間に本物の `~/Library/LaunchAgents` から ORRERY の plist（`org.agentstack.*`・`org.orrery.*`）が消えたら、あるいは ORRERY の job が loaded から absent に変わったら、試験全体を失敗させる確認を足しました。増えた側の変化は見ません。この確認は読むだけで、launchd を変えません。

## 2026.11.05.1

### スマホの閲覧画面をcockpitのSettingsからオンにし、会話の記録を既定で読めるようにする

新しい`agentstack-mobile`（`status`・`apply`・`off`）が、スマホのreaderの設定`~/.agentstack/mobile.json`（mode 0600）とlaunchdのjob `org.agentstack.mobile-relay`を管理します。cockpitの**Settings → Phone**はこのcommandを呼びます。Tailscaleのsign in・Serve・Funnelは読むだけで、Serve・Funnel・policyは変えません。policyは本人が**I reviewed the policy**を押した日時を残すだけで、確かめはしません。手で起動したreaderがportを使っていれば、止めずに断ります。installはcommandを置くだけでjobを作らず、uninstallはjobを止めます。readerは`--config`でこのfileを読みます。会話の記録（History）は、policyの確認（`--phone-policy-reviewed`）があれば既定でオンになり、`--disable-history`で切れます。確認がなければオフのまま起動し、`/view/history`が`policy_not_reviewed`を返します。以前の`--enable-history`もそのまま使えます。boundの記録だけを出すこと、pathを出さないことなどの約束は変えていません。詳しくは[スマホで状況を見る](https://github.com/gyroid-eth/orrery/blob/master/docs/mobile.md#cockpitのsettingsからオンにする)を参照してください。

**手で起動しているreaderを更新する人へ:** `--phone-policy-reviewed`を付け、`--enable-history`を付けずに起動していたreaderは、更新後の再起動から会話の記録とfile・画像のpreviewもスマホに出します。出したくなければ、再起動の前に`--disable-history`を足してください。起動時にもこの変更を1行で知らせます。

手で起動したreaderが動いている間、Settingsは**MANUAL**と表示し、オン・オフのどちらも何も変えません（`port_in_use`）。loginかaddressを変えるとpolicyの確認は取り消されます。launchdが起動に失敗したときはPhone accessをオフに戻します。cockpitのdemo modeでは、Phoneの節はlogin・address・ServeのURLを出しません。

### 会話の履歴の確認を軽くする 1 人分の binding

legacy の dashboard に `GET /api/agents/<name>/history-binding` を足します。cockpit の会話の履歴は、中身を見せる前に binding を確かめるたびに roster 全体（稼働中の pane の読み取りを含み、live で約 1.3 秒）を待っていましたが、この route で 1 人分の binding を、`/api/agents?scope=live` のその行と同じ判断で、pane を読まずに得られます（私有の 595 人の bench で約 40ms）。API の互換世代は 35 から 36 へ上げます。fresh と global ではこの route に 404 `agent_unavailable` を返し、fresh の保護された履歴経路は変わりません。[1 人分の route](docs/api.md#get-apiagentsnamehistory-binding)を参照してください。

## 2026.11.05

### スマホの閲覧画面で、agentの会話の記録を読めるようにする（別のopt-in・既定オフ）

readerに`--enable-history`（`--phone-policy-reviewed`も必要）を付けたときだけ、agentのsheetに**Conversation**のtabが出て、cockpitがそのagent自身のものと確認した会話の記録を読み取り専用で表示します。スマホが送るのはagentの名前とreaderが発行したpageの印だけで、fileのpathや記録のcursorは送りも受け取りもしません。readerは固定のloopbackのcockpitのroute `GET /telemetry/conversation`だけを呼び、boundでない記録は理由のcodeだけを示します。1 pageは40件・512 KiBまで、本文は文字としてだけ表示し、Mailはcard、fileと画像は名前だけです。送信は既存のTerminalの**Review input → Send once**のままで、Reviewの画面には必ず端末の末尾（40行・6 KiB）を出します。cockpitのredactは既知の形の鍵だけを隠すので、会話に書かれた他の秘密はそのまま届きます。負荷が高くcockpitの応答が遅いときは15秒まで待ち、それでも返らなければ**Taking longer than usual**と**Retry**を出します。Close・背景移行で表示を消します。詳しくは[スマホで状況を見る](https://github.com/gyroid-eth/orrery/blob/master/docs/mobile.md#スマホでagentの会話の記録を読む)を参照してください。

### Claude・dsh・Hermes の会話記録を本人の証拠から対応付け

legacy の `/api/agents` は Claude / Claude Code・dsh・Hermes の本人の会話を検証し、`history_binding` と理由、native ID の `history_session_id`、元の receipt 時刻 `history_receipt_ts` を共通の契約で返します。`bound` のときだけ `transcript_path` を公開し、不明・競合は `unbound`、現在の起動より古いと分かる証拠は `stale` として path を null にします。cwd・最新履歴・本文の名前からは推測しません。

Claude は自己登録 receipt と JSONL の native ID、dsh は新しい起動の callback と persistence が返した場所・inode、Hermes は子専用 SQLite DB と exact session ID を照合します。dsh の Zstd JSONL と Hermes の SQLite は、それぞれ対応した reader が必要です。Codex の既存の契約と fresh の保護された履歴経路は維持し、API の互換世代は3 provider をまとめて34から35へ1回だけ上げます。[共通契約と provider ごとの条件・限界](docs/api.md#get-apiagents)を参照してください。

dsh は別 root の保存先・flush・receipt 発行が失敗しても起動単位の競合を保持し、古い会話を復活させません。新 terminal より古い receipt は `stale` とし、登録照合は既存のまとめ読取と接続解放を共有して roster の行数分の SQLite 接続を増やしません。

root 観測や競合 marker 自体の書込みが失敗しても lock を保持し、競合側と所有側で失敗状態を共有して旧会話の公開・lock 解除を止めます。書込みの回復だけでは同じ起動を復活させません。

### dsh の最初の作業後に会話記録を表示できない不具合を修正

legacy dsh の TUI が起動時の履歴保存を遅らせる場合も、session の flush と turn 終了で会話記録の receipt 発行を再試行します。発行後の inode と時刻を固定し、launch・root・lock・conflict の照合を維持します。API 世代の変更はありません。

### 共通 bound proxy の予約を managed guard と一致させる

共通 proxy の予約取得・更新・解放が物理絶対 path を受け付け、managed `workspace-v1` の編集 guard と同じ予約を参照できるようになりました。相対 path / glob の既存互換と `..` 拒否は維持します。managed の拒否文と agent 向け案内に必要な path を示し、[更新後の取り直し手順](https://github.com/gyroid-eth/orrery/blob/master/docs/codex-app.md#agent-の利用手順)を日英で追記しました。guard を相対照合へ戻す変更や、既存予約の自動変換はありません。

### dsh・Hermes の子へ Codex と同じ Chrome MCP 定義を渡す

dsh・Hermes の子は既定で Codex の有効な Chrome MCP 定義だけを継承し、`--autoConnect` を含む同じ command・args・env・cwd で普段の Chrome に接続します。`mail-only` は自動追加せず、未設定・無効なら Mail のみです。native で表現できない tool filter/approval は拒否し、明示 browser の承認条件も維持します。[子の道具選択](https://github.com/gyroid-eth/orrery/blob/master/docs/delegation.md)を参照してください。

### fresh Codex の Mail 接続へ必要な環境を渡す

Codex の stdio MCP は provider の環境をそのまま継承しないため、fresh launcher が context・mode・選択済み Python の3変数を明示して転送します。資格本文と旧global contextは転送しません。また、Codex CLI の設定keyをTOMLのheaderと同じように引用すると別のkeyになるため、検証済みplugin IDと旧Mail server名をCLIのkeyとして正しく指定します。hook pluginを有効に保ちながら付属MCPだけを無効化し、同じfresh本人のproxyを使います。安全に指定できない旧Mail名は明示拒否します。

既存の`orrery-mail`定義に非空の環境変数・無効化・URLやcwdなどの未対応項目がある場合は、旧設定をmergeで引き継がず起動前に拒否します。空の定義と上書き対象だけの通常設定は維持します。

起動時に同じnative環境で有限のeffective設定読取を1回行い、project側の旧環境や無効化・旧Mail aliasも検査します。localの固定proxyだけを許容し、読取失敗・未対応schemaは旧設定へfallbackしません。承認済みpayloadを変えずにcoordinate skillだけをCLI設定で除外し、無関係な既存skill設定の順序と有効/無効の意図を保持します。

同じeffective設定でpluginの有効状態を確認し、同一readerのread-only hook一覧を承認済みplanと照合します。無効・不明・未承認は強制有効化せず停止します。reader初期化途中の失敗でもprocess/pipe回収を試みます。

本人のhook承認・通常toolの承認・APIとreadyの意味は変更しません。新しい実providerでの再受入は別途必要です。

### スマホの Terminal で読み返し中に最下部へ戻されない

スマホの Terminal で上へスクロールして読み返している間は、約3秒ごとの更新で表示を最下部へ戻さず、本文・Shown の時刻・注記を同じ snapshot に固定します。新しい出力が届くと New output · paused と表示し、下向きの操作で最下部へ戻した時に最新の末尾へ切り替えて追従を再開します。再開の判断は、次の描画の時点で最後の操作の向きと実際の位置から行い、上向きへの反転・2本指の操作・touch のキャンセルでは再開しません。保留中に表示範囲（40行・6KiB）を超える出力があった場合、その間の出力は表示できないことがあります。

### Codex の起動確認で観測不能を死亡と誤判定しない

Codex 子の起動確認は、その launch の receipt と rollout に記録された task 開始を先に確認します。pane や process の観測が sandbox の権限拒否・timeout 等で取得できない場合は、死亡と断定せず「起動未確認」として同じ子と復旧情報を保持し、固定の理由 code と終了値を残します。明示的な session 不在は引き続き失敗です。確認不能を理由に task 再送・重複 spawn・別 transport への切替は行いません。

### NEW AGENT の Gemini の model の候補を `agy models` に追従させる

Dashboard の NEW AGENT で Antigravity の Gemini モデル候補をローカル `agy models` に自動追従させ、新しい Argon モデルも選べるようにしました。従来モデルと新モデルを併記し、一時障害時も成功済み候補を保持します。明示的な許可リストを優先し、表示可能な effort だけを提示します。モデル候補の読み取りは同一オリジンのブラウザーからに限定します。

### fresh の Claude 子: transcript がまだ無い SessionStart を保留し、同じ session の次の正規の PostToolUse で検査し直せたときに ready にする

実機で、子の SessionStart の hook が `FRESH_CLIENT_UNAVAILABLE` で失敗し、session receipt が作られませんでした。そのため、子が ready にならず、Mail の通知が届かず、API で終了できませんでした。transcript が作られる前に SessionStart が来る場合は、合成の試験で再現した対応ケースです。今回の実機の症状と整合する有力な候補ですが、その hook に渡された path と元の例外は記録が無く、初めの原因は確定していません。

transcript がまだ無い SessionStart は候補として保留します。同じ session で次の正規の PostToolUse が来たときに、本人・現在の起動・nonce・lineage・transcript の参照を全部検査し直し、通ったときだけ receipt を公開します。候補だけでは ready にも通知の完了にも数えないので、正規の PostToolUse が来なければ未 ready のままです。Codex と managed の経路、API の世代は変えていません。実機での受入は別途必要です。

あわせて、SessionStart で通知を渡すのを `source` が文字列 `startup` のときだけにしました。resume・clear・compact・未知・欠落・文字列以外の `source` では、本人・現在の起動・所有者の確認は行いますが、通知の取得・出力・完了はせず、通常の watcher に残します。PostToolUse は従来どおりです。前の版の実機の受入では、子が ready になり API で終了できましたが、子どうしの Mail の往復は成立しませんでした。子の会話が resume された時点で別の子からの通知に相当する内容が SessionStart の文脈として渡り、その後ターンが始まらないまま子が待ち続けました。その通知が完了済みになったか、渡された内容がその Mail と同じものかを ID で照合した記録は無く、未確認です。watcher に残しても起床の成功は保証しません。この変更を入れた版の実機での受入はまだです。

### Claude Code の新しい使用量の footer が出ていても作業中と表示する

Claude Code の入力欄の下に出る使用量の footer（model と 5h/7d の残り）を、入力欄の一部と認識するようにしました。これまでは、spinner が出て作業中のセッションを待機中と表示することがありました。既知の model と 0〜100% の残りに全体が一致する行だけを認め、値は作業中の判定にしか使いません。最終活動時刻の意味、表示、terminal_state は変えていません。

### Codex の表示名の最下行でも、容量エラーで止まった子を検出する

Codex の最下行が「GPT-6.1 Terra high」のような表示名でも、model の容量エラーで止まった子を検出して親へ知らせるようにしました。

### Mail の宛先と本人の確認を機械全体で1つにする仕組み（明示して選んだときだけ）

project ごとに分かれていた Mail の宛先と本人の確認を、機械全体で1つにする新しい仕組みを入れました。明示して選んだ場合だけ使い、既定の動作は変わりません。古いデータは移さず読み取り専用で残し、新しい仕組みは空から始めます。retire した子の元の会話のままの復帰と、App を前面に出す操作は、新しい仕組みでは未対応です。

### dsh の compact の予算を選択した model の context に合わせる

dsh の compact の予算を選択した model の context に合わせました。動的 model の出力上限は context の 1/4 と 8192 の小さい方になり、選択した model の route だけに headroom 10%・閾値 0.8・保持 0.16 の policy を入れます。context 131072 では compact が始まる量が 57344 から 104857 になります。minimal と他の model は変わりません。

### Codex の子の既定 model と effort を設定できるようにする

Codex の子の既定 model と effort を `AGENTSTACK_CODEX_DEFAULT_MODEL` と `AGENTSTACK_CODEX_DEFAULT_EFFORT` で設定できるようにしました。installer で指定した値は `env.sh` と service に保存され、明示した `--model` と `--effort` はそれぞれの既定より優先します。

### 短縮名で Codex の catalog の最新版を選ぶ

`sol` / `terra` / `luna` / `astra` の短縮名は、新しい catalog にある同じ系統の最新版を選ぶようにしました。新しい版が出ても製品の release を待たずに使えます。catalog にその系統が無いときは短縮名を拒否し、catalog が無い・古いときは従来の対応を使います。

### Mail watcher が宛先の無い通知を取り下げる

Mail watcherは、宛先のsessionが無いことを確認した通知を取り下げ、一時的な取得失敗だけを再試行するようにしました。新しい通知やMail本体は保持します。leaseのguard数と標準logの世代サイズにも上限を設けました。

### スマホの Graph に Mail の増加の光を出す

スマホの Graph に、Mail 件数の増加を示す光の表示を追加。タップで既存の2体間の一覧を開き、動きを減らす設定では静止表示にします。件名・本文の自動送信は行いません。

### Local接続のmodelを両NEW AGENTで動的に選択

Local接続へ任意の表示名と1本以上のAPI URLを設定すると、両NEW AGENTが接続別にmodelを列挙します。model追加ごとのORRERY設定・再installは不要です。status欠損・未知の有効IDも選択でき、明示unloadedは選択不可。選択URL・IDを起動直前に1回照合し、不一致時に別modelへ移りません。contextの報告値／既定／任意fallbackを区別し、元URL・modelでのexact resume、従来の固定接続互換を保持します。

API世代は33。動的Localのcatalogに `url_index` / `url_key` / `display_name` / context由来を追加し、spawnへ選択URLの識別値を渡します。[一度のagent支援移行手順](https://github.com/gyroid-eth/orrery/blob/master/docs/native-setup.md)を追加しました。新しいtransport adapter、serverのmodel起動・停止、実機接続の自動移行は含みません。

### ローカル HTTP の要求元検査を強化

ローカルの HTTP/WebSocket の入口で、要求の送り元の検査を強めました。手元の CLI・hook と既存の proxy 経由の利用は継続できます。

使われていない ttyd の端末の入口を削除した。API generation は 32 です。

### スマホTerminalの通常起動設定とagent向け手順を整理

ORRERY側の共有設定`enable_mobile_terminal`で通常の起動時にTerminalを有効にする手順を、[日本語](https://github.com/gyroid-eth/orrery/blob/master/docs/mobile.md)・[英語](https://github.com/gyroid-eth/orrery/blob/master/docs/en/mobile.md)のガイドへ追加しました。既定はオフで、稼働中のbackendには明示的な再起動が必要です。agentが行う設定・送信なしの確認と、本人が行うpolicy・実端末確認を分けています。

操作に使う自分の端末だけへのアクセス制限を推奨し、スマホ・タブレットを複数許可する例と、既存の広いgrant/ACLも整理する必要を説明しました。端末限定は必須条件ではなく、既存の`--phone-policy-reviewed`は運用者の申告のままです。readerの新しい常駐機構・policy自動変更は追加していません。API世代31・既存の本人/Host/Origin照合・入力guardは維持します。

### cockpitのVision profile連携を削除

cockpitで廃止するVision profileのiframeメッセージ受け口・応答・ready通知を削除しました。一般の単一theme-axisメッセージと、その内部で使う描画・計測は維持します。

### スマホでpaneを確認してから1回送信

別途有効にしたTerminal sheetで、選択paneの短い画面を見ながら1行を書き、宛先・全文・Enterを毎回確認して送れます。前面の1paneだけを更新し、閉じる・背景移行で表示と未送信の確認を消します。通常の閲覧は維持し、画面取得も送信も指定スマホの実効policy確認と両側の明示opt-inが必要です。tmux受理とagentの実行完了は区別し、結果不明でも自動再送しません。API世代は31です。[手順と限界](https://github.com/gyroid-eth/orrery/blob/master/docs/mobile.md#スマホからpaneを確認して送る)を参照してください。

GraphのExpandで画面を広く使えます。ブラウザの全画面APIが使えない場合もページ内で全面表示し、縦横切替・Mail一覧・Terminal sheetに対応します。閉じる／戻るで通常表示へ戻り、既存の選択・手動zoomを保ちます。

### 入力欄の枠に名前が出る Claude Code でも作業中を判定する

Claude Code の新しい版（2.1.307 で確認）は、入力欄の上の枠に session の名前を出します（`──── 名前 ─`）。dashboard はこの枠を本文と読んでいたため、その上に作業中のスピナーがあっても待機中と表示していました。名前つきの枠も枠として扱うようにしました。あわせて、`(running Stop hook · 7s · …)` のように経過時間の前に段階の名前が入るスピナーからも、経過時間を読むようにしました。

### 予約の保護範囲を起動先フォルダ基準に変更

新規の top-level agent と対応する delegated child の予約保護範囲を、Git リポジトリ全体ではなく実際に起動した作業フォルダから計算するようにしました。共有フォルダの追加指定は `AGENTSTACK_EXTRA_PROTECTED_ROOTS` で行い、installed `env.sh` の旧保護範囲を更新時に一度だけ引き継ぎます。旧設定が曖昧な場合は更新を停止し、移行の確認と予約解放・関係セッションの再起動を案内します。managed 起動では予約名も作業フォルダ相対から物理絶対パスに変更し、入れ子の作業フォルダが同じファイルを別名で予約する衝突漏れを防ぎます。起動先と追加保護フォルダの物理パスに Mail が glob と解釈する `*`・`?`・`[` や、Mail が `/` に置き換えて比べる `\` を含む managed 起動は、予約の照合が崩れるため起動前に拒否します。Mail の名前空間は変更しません。resume / persistent と warm pool の追加保証は後続の対象です。API 世代は変更しません。

詳細は [保護設定の移行](https://github.com/gyroid-eth/orrery/blob/master/docs/telemetry-configuration.md#reservation-の保護範囲と移行) を参照してください。

### 空の Mail へ向けた project 非依存の接続

旧 Mail を保管したまま別 instance を空から用意し、利用者のagentが日英手順で登録・設定・必要な本文の持越し・復旧を進める経路を追加します。自動の無損失移行や旧資格の継承は行いません。

API世代を33から34へ上げ、明示fresh dashboardのNew Agentと有限rosterにMail instance／agent IDを付けます。standaloneの準備元と論理上の親を分け、一意な親名または明示IDで共通自動子起動へ接続します。旧運用は既定のままで、未接続APIは旧DBへfallbackせず拒否します。切替完了はまだ宣言しません。[移行手順](docs/fresh-global-update.md)の未受入事項を確認してください。

## 2026.10.26

### Androidホーム画面のショートカットからスマホ閲覧画面を開けるよう修正

本人・Hostと指定されたOriginの照合を保ったまま、queryなしの厳密な`/`へのGET/HEADで、単一の`Sec-Fetch-Site: cross-site`・`Sec-Fetch-Mode: navigate`・`Sec-Fetch-Dest: document`が揃う画面遷移だけを受け付けます。画面の殻を返す例外で、`/view/*`、画像・JS・CSS・font、POSTなどの操作、不一致Originや曖昧なpathの許可には広げません。CSP・no-store・既定オフと既存の認証・framing検査を維持し、API世代は変更しません。実Android・Serveの確認は配備後の別受入です。

### スマホ閲覧の設定をエージェントに頼めるようにする

[スマホ閲覧の手順](https://github.com/gyroid-eth/orrery/blob/master/docs/mobile.md)に、agent に渡して設定させるための表を加えました。agent が実行できる段と、Tailscale の管理画面やスマホでの操作が要る本人の段を分けています。Serve 名・本人の login・スマホの IP の調べ方、HTTPS 証明書の前提、Serve を `--bg` で残す方法、macOS での CLI の場所も書きました。

### 指定したスマホからTelemetryの状況を見る閲覧用画面

既定オフのmobile readerを追加しました。英語・darkの要確認一覧とMail metadataの時間軸、PCと共通のNETWORK描画・力学・6設定を使えます。task・private path・操作API・quota更新は含めず（Mail本文は後述の1件ずつの表示だけ）、取得不能/古い観測を正常0へ変えません。

Graphは直近24時間に活動が確認されたagentを既定にし、15分〜30日の細かい期間sliderと明示した全履歴を選べます。Allは選択期間内の全体です。最近活動した退役済みを含め、不明な活動時刻を現在で補いません。専用アイコンは認証後にPCの既存設定から解決し、科学者の肖像・イニシャルへfallbackします。

本人を照合するloopback relayと、指定スマホを絞る実効tailnet policyを分け、Tailscale Serveでの手動有効化/停止手順を[日英guide](https://github.com/gyroid-eth/orrery/blob/master/docs/mobile.md)へ記載しました。通常installでは待受/Serveを開始しません。legacy loopback専用のMail metadata/肖像取得と期間契約を追加します。実Serve・本人スマホの受入は別途必要です。

### スマホのMailを1件ずつ開き、Graphの2体間の履歴を確認

ActivityのMail、またはGraphのMail線から2体間の一覧を開き、選んだ1件の件名と本文を文字として読めます。一覧はmetadataのみで、本文をまとめてスマホへ送りません。方向別の絞込、200宛先行ごとのOlder/Newer、Mac内だけの直近24h・最大2000通/32MiBのメモリcacheを追加しました。上限や失効・取得不能を明示し、read/ACK・返信・添付・操作は追加しません。既定オフと本人認証を維持し、指定スマホの実効policyは別途必要です。単件内容とmetadata pageの契約追加によりAPI世代を30へ更新します（前回のリリース 2026.10.25 は27。間の世代は単独では配布していません）。[手順と制限](https://github.com/gyroid-eth/orrery/blob/master/docs/mobile.md)を参照してください。

## 2026.10.25

### Orbit ロゴを header と favicon に追加

ORRERY Telemetry の名前の左に Orbit ロゴを配置し、favicon にも同じ形を使います。header は既存の dark / light 切替、favicon はブラウザの明暗設定に合わせます。既存の操作と API 世代は変えません。

### dsh / Hermes の起動指示を短く整理

dsh / Hermes の指示を専用の短い文書へ整理し、ORRERY の子作成や raw 認証回復などの手順を省きました。共通の Mail 規則、共有編集の予約と自己専用 scratch の区別、失敗時の停止条件は保持します。初回と同じ ID の再開で同じ生成経路を使い、Claude / Codex の指示本文、native helper 設定、skills の配布は変えません。API 世代の変更はありません。[起動方法](https://github.com/gyroid-eth/orrery/blob/master/docs/launchers.md) / [English](https://github.com/gyroid-eth/orrery/blob/master/docs/en/launchers.md)。

### legacy dashboard で不信な Host を操作前に拒否

全 HTTP メソッド・全パスの Host を固定の許可先と照合し、不信・欠落・重複・不正な Host を dispatch 前に拒否します。POST の Origin は、その Host に対応する固定 origin とだけ照合します。既定の loopback 利用は維持し、LAN / VPN 利用者は更新前に追加の固定 origin を [設定](https://github.com/gyroid-eth/orrery/blob/master/docs/telemetry-configuration.md#lan--vpn-から使う場合の-host-設定) してください。installer が保存し、dashboard の各 service 起動経路へ引き継ぎます。

認証は追加しません。既存の global capability 認証と公開 static resource の扱いは維持します。API の endpoint・field・応答の意味は変わらないため、API generation は据え置きます。

### 公開履歴中のファイル名に含まれる禁止識別子を検出

履歴guardで、本文が無害でもblobのファイル名に禁止識別子があれば拒否するようにしました。従来のpath照合はblob以外に限られており、文字の大小ではなく対象の分岐による漏れでした。既存の禁止pattern・許可list・本文やmetadata・archiveの検査は維持し、合成入力で小文字・大文字・混在の回帰を確認します。

## 2026.10.24

### Hermesの更新で既存の管理sourceを再利用

Hermesの新世代を作るとき、明示したcacheを優先し、指定がなければ所有記録を確認できる既存管理世代のGit repositoryを独立コピーして再利用します。履歴とtagを保ち、未commitの変更はコピーせず、元の世代にも依存しません。利用できる管理sourceがない場合の公式GitHubからのcloneと、固定commit照合・CA修正・PM依存関係の検証は従来どおりです。新規導入の取得量削減、PMの通信不要、実環境での導入時間を保証する変更ではありません（[導入手順](https://github.com/gyroid-eth/orrery/blob/master/docs/telemetry-install.md)）。

### Keep multiple native connections (API 27)

Keep existing `deepseek`/`strata` settings and add explicitly declared connection IDs such as `strata-epyc`. API 27 separates each connection's ID from its DeepSeek/Local kind. Equal wire model IDs on two servers retain their own route, credential reference, limits and helper choices. Catalog, standard API/CLI launch, static admission, Linux credential references and native resume share the selector rules. The existing NEW AGENT tabs show connection labels; bilingual setup/configuration guides explain meaningful server names for cockpit. This does not add global-mode native support or claim live multi-server acceptance.

## 2026.10.23.2

### 管理HermesのCA依存を検証する新世代を構築

Hermesの実行コードは固定したまま、公式更新からcertifi 2026.10.19とPM用uv 0.13.5の依存入力3件だけを取り込みます。旧入力・patch・適用後のhashを照合し、両PM導入と再同期で同じ入力を使います。baseと更新元のcommitを分け、native stampには変更済みsourceであることを記録します。

新世代はrecipeのdigestで識別し、旧v2やprofileを上書きしません。公開前と再利用時には、実際のCA bundle・version・解決済みlock・PM用uvの実行fileとartifactの整合を確認します。静的catalog検査はHermesや資格helperを実行しません。対象はMacとGNU/Linux（WSLを含む）のarm64/x64で、旧artifactが残るBionicなどは停止します。既存の稼働process・手動Hermes・システムCA・呼出し元のpip/uvは変更しません。[導入と検証](integrations/hermes/README.md#installation-and-offline-checks)を参照してください。

### 新しいMail環境で修正版のCA bundleを要求

新しく構築するORRERY Mail環境の依存に`certifi>=2026.10.19`を追加しました。再導入時もこの下限を適用します。2026.10.18でも影響するemSign rootは除去済みですが、影響しないrootとの互換性のため2026.10.19以上を採用します（[Pythonの公式案内](https://discuss.python.org/t/information-for-python-users-regarding-emudhra-emsign-ca-certificate-security-incident/109576)）。

稼働中のMailをそのまま使う通常のkeepでは、既存venvを変更しません。既存Mailへの適用は[通常のbuild切替手順](https://github.com/gyroid-eth/orrery/blob/master/docs/agentstack-mail-update.md#--update-mail-による差し替え)で行います。この変更はmanaged Hermesの固定依存や、pip/uv自身が内蔵するCA bundleの更新を含みません。

### 更新時に保存済みの設定を保持

`env.sh` に保存された非既定値を、`AGENTSTACK_CHOSEN_SETTINGS` の有無や列挙内容にかかわらず引き継ぐようにしました。子のターミナルを自動で開かない設定（`AGENTSTACK_AUTO_OPEN_CHILD=0`）や独自の肖像フォルダーが、更新時に既定値へ戻るのを防ぎます。今回明示した値・空値による個別reset・`--reset-settings` は引き続き優先し、設定の値自体を削除した場合は既定値に戻ります。ORRERY Mail の識別情報と配置を保持する規則も変わりません。

子のターミナル自動表示と肖像フォルダーに実際の変更がある場合は、installer の計画に旧値 → 新値を表示します。[設定の引き継ぎ](https://github.com/gyroid-eth/orrery/blob/master/docs/telemetry-install.md#前回の設定の引き継ぎ)を日英で更新しました（[#354](https://github.com/gyroid-eth/orrery-telemetry/issues/354)）。

### Codex の長い作業中に、背景のターミナルが動いていても作業中と表示する

Codex が1分以上作業していて、背景のターミナルが動いている（「· 1 background terminal running · /ps to view · /stop to close」が続く）とき、作業中ではなく待機中と表示されることがありました。このときも作業中（WORKING）と表示します。この表示の後ろに、ほかの文字が続く場合は、これまでどおり作業中とは判定しません。

### 内部ファイルの安全な置換中にも読取りを継続

設定や実行状態の内部ファイルが安全な別ファイルへ置き換わった場合、読取りを最大2回までやり直すようにしました。所有者・アクセス権・ファイル種類・リンク数の検査とサイズ上限は維持し、安全でないファイルや権限・入出力エラーは再試行で無視しません。

### 保存元を維持する Mail の未公開 B1 核を追加

#213 の S′向けに、全保存元の名前解決、本人資格と対象の分離、純粋な閲覧、本人 read/ack、再試行の固定を隔離して検証する核を追加しました。既定 server・installer・hook・休眠 global mode には接続せず、本番挙動と dashboard API generation は変わりません。send/reply は宛先 decision までで、実配送・予約の絶対 path 化・切替は後続です。[実装範囲](docs/storage-origin-b1.md)を参照してください。

private updater の旧 binding 解決は、資格履歴を反映した私有 index の全検証後に行います。準備不足・整合性破損は owner の要解決と分けて停止します。decision には接続先と解決 revision を含め、実 whois の返値と副作用のない境界も検証します。

## 2026.10.23.1

### tmux終了後に残ったsocketでも新しいセッションを起動

標準のtmux接続先に安全な所有socketだけが残っている場合、tmuxがserver不在を明示すれば、新しいセッションを作成できるようにしました。作成成功後はsocketの識別情報を更新します。権限エラーや不明な応答、socketの差替え、既存の同名セッションやglobalセッションに対する検査は維持します。

### WSL の鍵束の確認で、busctl の実際の表示例に合わせる

WSL の鍵束で既存の項目を確かめる手順の表示例を、`busctl` が実際に出す形（`aoao 0 0`）に直しました（日英）。Unlock 済み・Locked の件数がどちらも0という意味は変わりません。手順と動作は変更していません。

## 2026.10.23

### 同日中の追加リリースに枝番を使えるようにする

変更履歴の正規リリーススクリプトが、日付形式に加えて`YYYY.MM.DD.N`を受け付けます。同日の`.1`から正の整数で増やし、`.9`より`.10`を新しい版として扱います。公開済みの節・VERSION・タグを上書きする処理は追加せず、同じ版の再利用や古い版への巻き戻しは引き続き拒否します。API generationは変更しません。

### DeepSeek・Local LLMもREADMEの冒頭から選べる導入案内

README・ドキュメント索引・単独導入の入口を日英で整理しました。Claude Code・Codex・DeepSeek・Local LLMを最初から示し、共通installのあと、CLIへのログインかdsh/HermesとAPIの初期設定へ分岐します。DeepSeek/Localだけ使う場合にClaude/Codexの導入を前提とせず、APIの初期設定ガイドも新規利用者から開ける説明にしました。共通導入だけでAPI設定まで完了するという保証は加えていません。

agentを使わない人向けに、導入時の設定例を私有フォルダーへコピーし、参照先を合わせて有効化・検査・反映する手順を追加しました。Ubuntu WSLでは標準GUIでの鍵束作成と非表示入力によるキー保存を日英で案内します。新規WSLでの鍵束準備を含む全経路の実機確認は未完了と明記し、保存成功と実接続・Mailの成功を区別しています。

Localのキー参照、dshの対応API、HermesのHTTPSとAPI形式の条件を明示し、詳しい対応範囲にも英語版を追加しました。WSLの実Telemetryを表示したNEW AGENTのPNG・選択GIFを掲載し、科学者の肖像と4系統、dsh/Hermesの選択を示します。録画は起動前の選択で、実API応答の保証ではありません。API generationは変更しません。

### 既存利用者向けにDeepSeek・Localの初期設定を案内

通常更新と初回API追加を区別し、dsh/Hermesの導入、DeepSeek APIキーの取得、Mac/Ubuntuでの非表示保存、設定例の準備、NEW AGENTからの確認までを日英のガイドにまとめました。README・install・設定例から同じ案内へ進めます。APIキーの登録画面や自動ログイン機能を追加する変更ではありません。

### Claudeのファイル編集承認待ちを表示

編集確認の選択肢に「Esc to cancel · Tab to amend」が続く画面もAPPROVALとして表示します。過去の承認画面が残っていても、現在の入力待ちや作業中の状態を優先します。承認操作そのものは利用者が行います。

## 2026.10.22

DeepSeek と Strata（Local/Qwen）を dsh / Hermes から選ぶ標準 NEW AGENT、子ごとの安定した HOME と会話の再開、macOS Keychain / Linux Secret Service の資格参照、設定例と画面付き手順をまとめたリリースです。公開 API は世代26です。

以下は PR 番号の降順に並べた変更の履歴です。途中段階の「managed」専用起動・backend 共有 HOME・当時の API 世代・後続予定は、その後の標準化と子別 HOME に置き換わっています。現在の導入方法と制限は [導入手順](https://github.com/gyroid-eth/orrery/blob/master/docs/telemetry-install.md)、[標準 catalog](docs/managed-catalog.md)、[native 機能の対応範囲](docs/native-capabilities.md) を参照してください。Windows の検証対象は Ubuntu WSL2 であり、Windows native 版とは区別します。

### paneの再利用後にログ保存がidentity不一致で止まる問題を修正

起動時のagent名・現在のtmux session名・同じsession/projectの自己登録がすべて一致するとき、古いpane名のメモだけを理由に編集を拒否しないようにしました。登録が不明な場合や、現在の名前・自己登録どうしが衝突する場合は引き続き拒否します。メモや他agentの登録を自動で書き換えず、予約確認も維持します。

### 親が承認した同じ Codex hook を子へ継承

正式な親を指定した Codex の起動・再開で、同じ project の検証済み親 HOME から hook の承認記録だけを子へ引き継ぎます。親が無効にした hook と承認 hash のない記録は継承対象にせず、source・既存子の明示した無効化を維持します。親の確認に失敗した場合や更新中の場合は承認を追加せず、変更された hook の再 review を維持します。共通 HOME・親の設定や、認証・MCP・履歴の継承元は変更しません。公開 API 世代は変更しません。

### dsh の metrics 表示中も現在の作業状態を読む

context の下に metrics が表示され、interrupt の案内が隠れる場合も、現在の入力枠と隣接する正規の作業表示から生成中を判定します。明示的な入力待ちの案内は待機とし、未対応の表示や証拠不足を待機・終了と推測しません。過去の出力を全画面検索する範囲は広げません。

### 現在の端末表示に合わせて作業中・承認待ちを判定

Claude Code / Codex の過去ログに作業中の表示が残っていても、現在の入力欄や承認画面に合わせて状態を表示するよう修正しました。現在の作業中表示と入力欄が同時に出ている場合は作業中を保ち、経過時間もその作業の表示から読みます。

Codex の「Hooks need review」と正規の選択肢が現在表示されている場合は、既存の承認待ち表示で知らせます。フックの承認操作やエージェントの生存・終了判定は変更しません。

### NEW AGENT の画像を実際の catalog と肖像へ差し替え

同梱 Telemetry の画像と操作 GIF を、全4種類の接続先・正規の科学者名と肖像・dsh / Hermes を表示する実画面へ差し替えました。cockpit の起動画面とは別であることと、DECK / NETWORK の合成表示例との違いを日英の案内に明記しました。

### Model・Harnessの画面ガイドを追加

DeepSeek / Local と dsh / Hermes の選び方を、New Agent・DECK・NETWORK のスクリーンショットと短い操作 GIF で確認できるようにしました。日英の README と画面案内を現在の選択 UI・子別 HOME・資格参照の説明へ同期しました。画像は架空データを製品 UI で表示した操作例で、資格の登録や全組合せの通し受け入れを保証するものではありません。

### Hermes の記憶分離と設定例の案内を更新

Hermes の新しい子が project と正式名ごとの独立した HOME を使うこと、旧共有 HOME の再開を自動移行しないことを日英の導入手順へ反映しました。設定例の README と、会話の再開・記憶の復帰・実環境での受け入れの確認範囲も案内しています。

metadata 更新への耐性を確認する試験の時計を制御し、CI の処理負荷で待機期限をまたぐと誤って失敗する条件を除きました。実際の更新前後の通信と、期限到達時の打ち切りは引き続き検査します。製品の待機期限は変更しません。

### Hermes の Mail tools を標準の MCP discovery につなぐ

Hermes の子で、起動時に Mail が configured と表示されても tools が登録されない問題を修正しました。選んだ MCP 設定を子の overlay に加え、native の起動判定が読む同じ private HOME の config.yaml にも生成します。選ばなかった server は無効にし、再選択・設定更新にも追随します。MCP 節以外の YAML、memory、HOME と resume の session ID は保持します。native 本体・導入世代・資格情報の guard と公開 API 世代は変更しません。

### Linux の dsh が稼働中でも終了済みと表示される問題を修正

Linux で Node の process 名が `MainThread` になる場合も、pane の子孫にある dsh の生存判定を行います。実行引数が正規の dsh entry と一致することを引き続き必須とし、無関係な process や他の provider の判定は変えません。

### dsh・Hermesの非有効な設定例を同梱

install時に日英手順と設定例を配り、導入済みruntimeの検証済み参照を埋めた非有効snapshotを用意します。既存例や私有設定を上書きせず、既存agentがコピー先と非秘密設定の準備を補助できます。MacのKeychain参照とLinuxのSecret Service参照を分け、鍵入力と有効化の承認は本人が行います。uninstallは所有記録とhashが一致する未編集の例だけを削除します。例の配布は、実資格・接続・Mac/WSLの通し受入の成功を意味しません。API世代は変更しません。

### Strata の Local / Qwen 表示を Telemetry でも揃える

Strata の子をメダリオンとカードで Local の六角形として表示し、Qwen のロゴを既存の資源から表示します。未知の maker は空の六角形を維持します。API 世代を26へ上げ、`/api/graph` の node に表示用の正規化前の `model_raw` を追加します。provider / locality の意味は変更しません。

### 同梱の NEW AGENT にモデルとハーネスの選択を追加

同梱ダッシュボードでも、モデルに対応する Harness と Helper model を標準の catalog から選べます。Effort は有効な catalog の既定値を送り、既定が不明な場合はハーネスの設定を使います。Terminal の未操作時の起動方針と、既存の親・作業ツリー・下書きを維持します。

Mail 更新の機能試験を従来の「実停止10秒未満」の性能 smoke から分離し、更新後の PID・runner・同じ DB・manifest・再実行の検証を維持します。既定8秒の停止見込み予算は固定入力で境界を検証します。実測13.3秒の性能不合格と原因未確定の記録は残し、性能改善や10秒以内の達成を意味しません。

### 試験の PID ファイル公開の競合を修正

遅れて現れる PID ファイルの所有元を確かめる試験で、書込み途中の空ファイルを読む競合を防ぎました。試験用のファイルを完成させてから公開し、無関係なプロセスを終了しない検査は維持しています。製品の終了処理は変更していません。

### Ubuntu WSL 向けに非秘密の資格参照を共通化

明示した Secret Service の参照を dsh・Hermes・DeepSeek 残高に共通で渡す内部 reader と、Linux の静的な catalog 検査を追加しました。既存の Mac 設定は維持し、参照の競合や取得失敗で別の資格へ切り替えません。選択資格の直接抽出は既存 guard で拒否します。実 WSL の構築・認証・Mail・終了と再開は受け入れ前です。公開 login CLI、Windows bridge、設定の自動移行は追加しません。

### provider・model・harness から導入方法を選べる文書に整理

既存 agent の観測、API の model での agent 作成、agent 同士の連携の3つの入口を追加しました。DeepSeek / Local と dsh / Hermes の現在の組合せ、手動設定・OS・画面の制限、未完成の機能と未受け入れの Local effort を区別し、既存の英語入口にも反映しました。段Aの文書を歴史記録と明示し、古い Hermes effort の説明を更新しました。製品の機能や設定は変更しません。

### Hermes の子ごとに記憶の保存先を分離

新しい Hermes の子は project と正式な名前で決まる永続 HOME を使い、別の子の
MEMORY/USER を共有しません。同じ identity の標準 resume は保存 HOME と正確な
native session ID を維持します。共通の記憶・認証・利用者設定はコピーせず、
通常の exit で子 HOME を削除しません。

旧共有 HOME の resume は理由付きで停止し、旧データを保持します。適用には旧 resume
中断の明示了承が必要です。HOME/pin の検査は resume 設定の更新より先に行います。
実 CLI での記憶の復帰は、会話履歴とは分けて受け入れ確認します。

### Mail通知が測定用端末へ届くまでの遅延を採取

通常のbound proxyとwatcherを使う手動計測器を追加しました。送信呼出し・成功応答・端末での通知submitを単調時計で区別し、負の応答差、未確認送信、欠測、遅着、重複を残します。合成seedと隔離fixture用のJSON処理量の計数も備えます。watcherの配送・timer・製品の既定は変更しません。実identityとサービスの準備・採取はoperatorの明示操作です。

送信の結果行が残らない中断も未確認に数えます。I/O観測は開始と終了を照合し、未終了のhelperや終了を証明できない配送workerを含むrunは不完全として残します。

[採取手順と観測の境界](docs/agentstack-mail.md#通知端末までの遅延を採取する)を参照してください。

### Local の Hermes で manual thinking の Effort を選択

Anthropic 互換の manual thinking 経路で、ハーネスが異なる budget に変換する
Low・Medium・High・Xhigh を選べるようにしました。選択中のモデルと固定版の
native 構造から能力を読み、別の thinking 方針や未知の構造には適用しません。
未操作と既定に戻す操作では Effort を指定せず、保存設定と既存の Chat 経路を維持します。
Local サーバでの要求の受理・効果は別途確認が必要です。

### DeepSeek・Local の子の委任手順を追加

`delegate` skill に dsh・Hermes の子を標準の spawn API から作る手順を追加しました。公開 catalog の候補を選び、本人を親として登録し、返された子の名前で起動状態を確認します。Claude・Codex の既存手順は維持し、両ハーネスへの skill のリンクも試験で確認します。

### Hermes の effort を選べるように

Hermes の Chat Completions 経路では、固定版から reasoning の選択肢を読み、モデルとハーネスを選んだ時の effort に反映します。他の transport は不明のままです。未操作の時は引数を追加せず、保存済みの設定を含む Hermes の実効設定を使います。公開の既定値は推測しません。dsh・Claude・Codex の選択肢は変わりません。

DeepSeek の正式な thinking 無効化の値 `none` を含め、ハーネスの値をそのまま渡します。`max` に丸められる `ultra` は別の段として表示しません。

### しりとりの通しの確認を DeepSeek・Local の子にも広げる

はじめての通しの確認（しりとり3往復）を、DeepSeek・Local の子（dsh・Hermes）でも行う手順を、getting-started と README に足しました。dsh と Hermes はそれぞれ確かめます。

### Mail の archive commit の CPU 負荷を軽減

- macOS の archive の stage・commit に native Git を使い、大きな index を Python で読み書きする負荷を減らします。既存の履歴・Agent trailer・commit hook・非同期 queue と、失敗時の retry は維持します。macOS 以外の処理は変更しません。

- 監査fileのstageはignore・改行変換・clean filterを通さず、生bytesと実行bit・symlinkを保持します。

### 子へ渡す指示を実際のハーネスにそろえる

dsh・Hermes の子には、特定の別プログラムを自分として扱う記述を含まない指示を渡します。Mail・ファイル予約・待機の共通規則は保ち、共有する節を読み出せない場合は起動前に失敗を返します。既存の Claude・Codex 向けの指示は変わりません。

### Claude の起動時刻を記録する順序を修正

Claude の新規起動で、開始待ちの状態を設定してから時刻を記録し、直ちに子を起動する順序へそろえます。

### Hermes の DeepSeek 接続で thinking をツール呼び出し後も引き継ぐ

固定版の Anthropic 互換 converter が署名付き thinking を除くため、Hermes の DeepSeek 公式接続は `/v1` の chat-completions 経路を使用します。主モデルと補助モデルで同じ経路を使い、effort 未指定でも reasoning を引き継ぎます。Strata・独自の接続先や他のハーネスは変更せず、試し用の effort や token 上限は追加しません。

### dsh の起動時に出る補助表示pluginの警告を抑制

固定版runtimeで依存不足により読み込めない`working-activity`を生成設定で無効にし、起動のたびに出ていた警告とstack traceを抑制します。通常の状態行による作業中の判定は維持し、runtimeのlockや世代を作り直す変更はありません。

### dsh の色付き内部診断を拒否理由から除外

共通hookの拒否理由ではANSI CSIの装飾を除いてから内部診断を判定するようにしました。色付きのTracebackやRuntimeErrorが子へ返る問題を直し、通常の公開拒否理由と2000文字の扱いは維持します。

### Native の作業・質問・承認の表示を判定

dsh/Hermes の現在の操作表示から、作業中・質問待ち・承認待ちを既存の `act_state` に反映します。完全な入力欄があり作業・質問・承認の印が無い場合は入力待ちとします。表示が確認できない場合は不明のままとし、終了と推測しません。Claude/Codex の分類は維持します。API 世代は24です。[対応する表示と制限](docs/native-capabilities.md#activity-classification-boundary)を参照してください。

Hermes の長い承認で見出しが画面外に出ても、現在の承認用入力欄と操作案内が揃えば承認待ちとして表示します。

### Hermes の表示と hook の拒否理由を修正

Hermes の子に同梱の翻訳 catalog を渡し、画面に翻訳 key が出る問題を修正した。hook が exit 2 で拒否したときは、公開の理由を最大 2000 文字で子へ返す。内部診断や成功時の生の出力は表示しない。

MCP は製品の Mail と起動時に明示選択したものだけを子の overlay に写し、以前の profile に残る未選択の server を無効にする。永続 profile の MCP 設定は変更しない。

未回答の telemetry 同意は製品の profile 内で「送らない」を既定にし、再開時に同意画面が入力を塞がないようにした。回答済みの選択と他の設定は維持する。

### dsh の資格サービスと初回画面を修正

標準起動の dsh が Keychain の資格サービスを使うよう、生成設定で bundled の資格サービスを無効にし、専用 plugin を別行で挿入します。既存行の `name` が一致条件として扱われ、変更が読み飛ばされる問題を直しました。

子の TUI は英語で起動し、子ごとの設定領域に言語と初回設定の完了状態を用意します。利用者の TUI 設定は変更しません。偽の Keychain lookup とローカル HTTP 受け側を使い、実 dsh の provider が認証ヘッダーを送る正例、資格 plugin の欠落・lookup 失敗で代替の資格を使わない負例を追加しました。

共通hookがexit 2で拒否した理由を子へ返し、予約が必要な場合にその案内を読めるようにしました。理由は2000文字までとし、他の失敗の内部診断は引き続き固定文にします。

### 旧 managed 経路の削除

- API 25: 旧 `attempt_id` による起動要求と `spawn-status` の attempt 照会を廃止しました。専用の managed controller と、usage 必須・通信先制限を含む旧 dsh/Hermes runtime 層を削除しました。DeepSeek と Local は標準の起動、名前による状態照会、native resume、共通の後片付けを使います。

- 標準のDeepSeek・Local catalogと起動が使うmanifest参照およびNode pathを、通常の更新で引き継ぐ設定として分類しました。既存の設定名と導入optionを維持し、operatorの明示値を保存値で上書きしません。

### DeepSeek・Local を標準の子エージェント起動へ合流

DeepSeek・Local の選択したモデルと harness を catalog の能力で照合し、Claude・Codex と同じ `spawn_child.sh` へ渡します。モデル名から backend を推測せず、harness と backend を明示します。名前・親・作業場所・worktree・端末の選択と、名前による起動状況の確認は共通です。未指定の effort を試運転の値で補わず、helper は選択した model × harness が公開する同 backend の ID だけを受け付けます。native の context は専用の status 表示から読み、非表示・不明を推測で埋めません。

API generation を 22 から 23 へ更新します。標準 `/api/spawn` は DeepSeek・Local でも `child_name` / `tmux_session` を返し、managed attempt の応答を混ぜません。通常の catalog から managed 専用の表示項目を除きます。第1段階の経路の変更であり、runtime の受け入れや tool の開放の完了を示すものではありません。

起動失敗後の後片付けも共通 cleanup の結果に従います。確認に失敗したときは失敗・cleanup unknown を返し、復旧に必要な state・資格・handoff を API が削除しません。

dsh・Hermes の再開は本人の session 作成イベントの native ID を使い、同じ登録・state・profile を保ちます。履歴の推測や初期 task の再送はせず、config 生成に失敗した場合も復旧の資格を残します。

### dsh の子ごとに TUI の model と履歴を分離

dsh の TUI に data dir の env の入口を1行だけ追加し、子ごとの永続 dir と起動時の model 選択を設定します。子Aの `/model` が子Bや利用者の dsh に影響しなくなります。HOME 全体は変えません。専用の `plain-datadir` 世代を作り、旧い世代を上書きしません。[起動と状態の保存](docs/dsh-thin.md)を参照してください。

### dsh の許可された hook の公開警告を表示する

dsh の標準 tool から共通 hook を呼ぶとき、成功した hook の stdout 全体が JSON object で、非空の `systemMessage` を持つ場合だけ警告を表示します。通常の成功では表示を増やさず、生の stderr・JSON でない出力・失敗した hook の出力は表示しません。

### Fixed
- Claude・Codex の直接登録後の起動失敗で、停止と予約解放・retire を確認してから後片付けするようにしました。確認できない場合は復旧用の state・資格・worktree を残し、非0で終了します。
- 作成応答が未確認の子は保持し、自己更新を引き継いだ watch も停止後の Mail cleanup を確認します。失敗した起動は retire 確認後に資格を即削除します。

### Added

- 標準の子起動から上流の Hermes CLI を使い、子ごとの設定 overlay と種類ごとの
  永続 profile で MCP・指示・skills・主と補助の model・明示した session ID を渡す。
  task や session の上限は追加しない。
- native の tool を実作業ディレクトリから共通の鍵読取・登録・予約の hook に通し、
  編集成功後は予約を解放する。既存の owned な Hermes v2 は再検証して plain の識別を付ける。
- 子専用の provider 設定で、永続 profile に残る旧宛先や保存済み認証が選択した
  route・key_cmd に混ざるのを防ぐ。既存 profile と記憶は書き換えない。
- 補助処理と delegation に残る旧宛先・認証の参照も子の overlay 内だけで空にし、
  選択した provider の鍵を旧宛先へ継承しない。

### dsh を標準の CLI と設定で起動する準備

dsh の provider・model・effort・MCP・指示・skill を native profile へ投影し、標準の登録・鍵読取・予約 hook を tool の実行前へ接続します。鍵は credentials plugin が Keychain から一度だけ memory へ取得します。旧 managed の試し用上限・egress・専用の pane 入口は使わず、patch の無い別の固定 runtime 世代を用意します。旧世代と履歴は移行中も保持します。[設定と制限](docs/dsh-thin.md)を参照してください。

### 標準の子の起動へ dsh・Hermes の接続口を追加

- 明示 opt-in の plain 世代に対し、`spawn_child.sh --harness dsh|hermes --backend deepseek|strata` から正規の登録 binding・製品 Mail proxy・実作業dirを引き継ぎ、native CLI の config と argv を生成する基盤を追加しました。各ハーネスの generator の導入は後続 PR です。
- 共通 cleanup は、予約の解放・retire・retired の確認に失敗したときに資格を残して非0を返します。native tool の小文字名と provider/credential file の参照も共通の鍵読取判定へ渡せます。
- 追加 MCP の選択は共通の tool policy を使い、native config に写せない承認は起動前に明示して拒否します。API generation は変更しません。

### Hermes のバージョン読込で Git を起動しないよう修正

Hermes の新しい v2 runtime は、固定版の install stamp を検証して保存し、バージョン読込時の Git 起動を不要にします。既存 v1 は移行せず保持します。導入後は統括が私有 template の runtime 参照を新しい generation に向けてください。installer は template を自動変更しません。

### effortの段と既定を固定runtimeから自動取得

dshのinstall/updateで鍵なし・通信なしの能力cacheを作り、model×harnessごとのefforts/default_effort/effort_sourceをcatalogへ投影します。手書きmanifestのlow/highと試行既定を能力の根拠にせず、未取得・版違いはunknownとして未指定の起動を残します。Strataもharness由来と明記し、Hermesの初版はunknownです。

APIのmodel.harnesses[]へ上記3fieldを追加します。API世代の更新は対話のI0契約拡張とまとめて行います。

### managed の子を継続対話で使う

API 世代を22へ上げ、親と初期入力を省略できる managed 対話を追加します。task の報告後も同じ pane で続け、閉じたときに予約の解放・retire・後片付けを確認します。通常の Mail tool を親なしでも保持し、task の報告と runtime・cleanup の成否を分けます。

追加指示は pane から可能で、受信 Mail の自動配送は後続です。effort を明示しない場合はハーネスの既定を使い、選択肢は固定 runtime の能力 cache を harness ごとに検査します。

### dsh の provider エラーを診断できるようにする

失敗した要求の出力 token 数と、資格情報を伏せた長さ制限付きの構造化エラーを記録します。生成本文は保存しません。adapter の出力既定値より context が小さい経路向けに、Strata のサーバー側設定 `fit_max_tokens` を文書化しました。

### dsh の起動失敗を安全な診断で示す

CLI と起動記録に、失敗した操作・例外の種類・固定の要約を残します。Strata の状態は観測しますが、共有サーバーが使用中または状態不明であることだけを理由に要求を拒否しません。送信先と beta 互換性の検査は維持します。

### dsh の初期化・起動から試運転用の負荷制限を外す

試運転で追加された load 15 以上での拒否を廃止しました。

### Hermes の準備時の失敗と後片付けを修正

installer が所有する永続 profiles へのリンクを正しく検査し、準備時に誤って拒否する問題を修正します。失敗時は鍵や本文を含めず段と固定の理由コードを記録します。起動前・予約前に止まり退役が確認された失敗は、架空の process の消滅を記録せず後片付けを完了できます。

### managed catalogの表示文言を英語へ統一

英語のcockpitに合わせ、helperの表示を「Same as main」、未取得のcontext説明を「Server-reported context not available yet」に統一しました。選択肢とcontextの未取得状態は維持します。

### launchd から managed provider と worker の module を解決する

作業dirが `/` で PYTHONPATH が無い dashboard でも DeepSeek／Strata の catalog を返し、dsh／Hermes の worker が同じインストール先の adapter と core を読み込めるようにした。catalog と worker の失敗時は秘密を含めない診断を1行出す。

### Hermes の任意導入の失敗を修正

Hermes の PM が拒否するオプションの同時指定を避け、標準依存の導入後に Anthropic 用の依存を追加します。導入に失敗した場合は stdout と stderr の末尾をログに残し、失敗理由が欠ける問題を修正します。導入失敗を利用可能な runtime として保存しません。

### managed 子の設定を更新・ログイン後も保持

dshの固定Node参照をenv.shへ保存し、旧導入はcurrent.jsonから補完します。`--managed-spawn-config`で私有manifestの参照を保存し、dashboardのlaunchd/systemd/背景起動へ引き継ぎます。

dshの製品雛形から試し用の要求回数・出力token上限を除去しました。未指定はモデルとハーネスの既定を使い、明示した正の整数の上限だけ適用します。要求timeoutと許可先・usageの検査は維持します。

### Claude の子にも Effort を選べるようにする

起動画面で Claude を選んだときも Effort を選べるようになりました。選べる段階は Claude Code の公式文書にあるモデルごとの表（Opus 4.6 と Sonnet 4.6 は xhigh なし、それ以前の対応外のモデルは無し）に従い、選んだ値は `claude --effort` で渡します。指定しなければ従来どおり何も渡しません。Effort を指定した子は、事前起動の待機セッションを使わずに新しく起動します。Codex の Effort の挙動は変わりません。Helper model は Claude Code に専用の指定手段がないため、対応していません。

### 日本語localeでもshellの表示行で変数名を正しく区切る

macOSのbash 3.2で、日本語localeのときにDeepSeekのopt-in処理や登録失敗の案内が未定義変数エラーで止まる問題を修正しました。非ASCII文字が続く変数参照の終端を明示し、同じ形を検出する静的試験と日本語localeでの回帰試験を追加しました。

### dsh と Hermes の任意導入

`install.sh --enable-dsh --dsh-node /absolute/node` と `--enable-hermes` で、固定版の各runtimeとmanaged adapterを個別に導入できます。既定は取得なし、更新時は保存した選択を継承します。鍵や既存ログインは導入しません。

runtimeは `harnesses/<harness>/<世代>` に配置し、通常uninstallはinstaller所有の世代だけを削除します。利用者のprofiles・記憶・skillsと手動のHermes環境は保持します。[導入手順](https://github.com/gyroid-eth/orrery/blob/master/docs/telemetry-install.md)を参照してください。

### 管理された子の起動を legacy の opt-in に追加

DeepSeek／Strata と dsh／Hermes を分けて選ぶ子の起動を追加。要求 ID による再照会、実 plugin-ready と task の成否の区別、私有作業dir、stop・release・retire 確認後の clean を接続。既定は無効。Hermes の同じ固定profileの同時起動は profile_busy で拒否する。API 世代を 20 から 21 に更新。設定と限界は [現在の標準 catalog](docs/managed-catalog.md)（managed 専用経路は後続の変更で廃止） を参照。

### USAGE の DeepSeek の文言を英語にそろえる

dashboard の USAGE と Settings の DeepSeek の残高まわりの文言を、cockpit と同じ英語にしました。

### agentのshellからモデルの鍵を取り出す操作を止める

ClaudeとCodexの実行前hookで、既存のモデル設定が参照する鍵の値をshellから取り出す操作を拒否します。MacとLinux/WSLで同じ判定を使い、属性照会や設定の検索は許可します。定義が無い場合は何もせず、検査に失敗した場合も通常のshell作業は止めません。Codexは更新後のhookの確認・承認が必要です。

### 明示したprojectを解決できないgraphを正常表示しない

legacy dashboardで明示したproject keyが見つからない場合や、その解決でSQLiteエラーが起きた場合、別の既定projectへ切り替えず、空のgraphと理由・`degraded: true`を返します。通常のgraphとspawn-onlyの両応答で理由を保持します。project keyが未指定の場合の既定動作は変わりません。

### DeepSeekのロゴとUSD残高を明示opt-inにする

段A の前半: 表示と残高。DeepSeek の子の起動は次の版。

installerの `--enable-dsh` でDeepSeekロゴと残高表示だけを有効化し、`--disable-dsh` で無効化できる。
既定は無効、flagなしの更新は選択を保つ。dsh・dsh-TUI・Nodeの取得やspawn候補は含まない。
鍵は短命の取得workerだけがKeychainから読み、既存usageのproviderと4分cacheを使う。
USD総額・利用可否は既存usageへ1行で載せ、金額を百分率quotaから分ける。
LEFTは整数ドル、開いた行は小数第2位でfloorして `$12` / `$12.34` と表示する。
取得失敗は `$?` にし、過去の金額や利用可能を残さない。API/cacheは原精度を保つ。
`/api/quotas` の任意残高型を含むAPI generationは21。

### 予約の更新応答で編集前の衝突を確認

予約 guard が非公開の Mail resource を呼び、自己予約があっても編集を拒否する不具合を修正しました。Mail は予約の更新と他者の有効な排他予約の照合を同じ transaction で行い、Claude と Codex の guard は同じ応答の検査範囲と結果を確認します。hook 側の pattern 判定の写しを削除しました。

Mail の更新を先に行ってから hook を配備してください。新 hook は旧 Mail の検査結果のない応答を拒否します。旧 hook（#269 より前）は新 Mail でも従来どおり動きます。到達した Mail の照会拒否や不正な検査結果は編集前に拒否し、renew は redirect を追わず、HTTP 応答後の本文読取失敗も拒否します。応答前の通信不能は identity の有無によらず既存の outage policy に従います。実サービスの切替は別途行ってください。

### global 起動の nonce を位置引数として保持

global mode の起動・再開で、起動ごとの照合値が `-` で始まると内部 CLI が option と誤認して失敗する問題を修正しました。detached wrapper と provider 起動の両方で option を終端し、owner・起動世代・process の照合は維持します。

### 入力直後に容量エラーで止まり直した子も通知する

作業再開を表示する前に、提出済みの新しい入力に続いて同じ容量エラーで止まった Codex CLI を再び親へ通知します。前の停止からの追記と、同じ入力・エラーの境界を別の capture で2回確認し、同じ行の再描画や未提出の入力では再通知しません。

履歴の重なりが消えた場合や境界が曖昧な場合は、推測せず元の停止を維持するため、再試行を見逃すことがあります。対象は legacy の tmux 型 Codex CLI で、global mode は未対応です。詳細は [dashboard の自動通知](https://github.com/gyroid-eth/orrery/blob/master/docs/dashboard.md) を参照してください。

### 終了した agent を UI の RESUME で再開でき、PC の再起動で止まった子も再開できる状態に戻ります

#263 以降、dashboard の tmux の呼び出しは対象を照合してから実行します。この照合は、存在しない session への `has-session` に「見つからない」と答えず、拒否（`TMUX_TARGET_UNAVAILABLE`）していました。その結果、2つのことが起きていました。

- 終了した agent の RESUME が、例外で応答を返さず「the dashboard's answer was lost」で失敗していました。
- 再起動や強制終了で止まった子は、起動時と1時間ごとの復旧で、tmux session が無いことを確かめられずに飛ばされていました。一度も再開できる状態に戻らず、RESUME は `config_unrestorable` で拒否されていました。

session が無いかどうかは、session の一覧で判定するようにしました。一覧に名前が無ければ「無い」と読みます。一覧に名前があるときだけ従来どおり照合付きで確かめ、一覧を取れないときは「分からない」として子の state を変えません。API generation は変更しません。

### Changed

- 隔離 global client の新規起動を専用 tmux socket と正確な agent 名へ統一し、runner/provider の生存証明を分離しました。
- 終了報告・退役・local cleanup を既存の intent で再開できるようにし、process 終了後と SessionStart 前の失敗にも同じ target/replay-end 入口を追加しました。既定の旧 mode は変更しません。

### dashboard EXIT 試験の signal 捕捉を試験内に限定

Antigravity の EXIT 試験が共有の `os.kill` を置き換えないようにし、別の cleanup の
signal が混ざる不安定さを解消した。旧形での混入と、EXIT 自身の余分な signal を
検出する負対照を追加した。製品の PID 選択・signal・起動経路と API generation は変更しない。

### Codex の apply_patch に予約 guard を追加

optional ORRERY plugin の承認済み PreToolUse hook が、予約の無い patch を編集前に拒否します。全対象 path と移動元・移動先を Claude と共通の guard で検査し、legacy mode の他者 exclusive 予約との重複は予約者を示して拒否します。doctor は guard の導入・有効化・承認状態を報告します。core と plugin を更新後、人が `/hooks` で review・承認し、新しい Codex process を起動してください。shell 経由の書き込みは対象外です。API generation の変更はありません。

### Bash などで書いた予約ファイルの手動解放を案内する

Claude の予約 hook が確認・自動解放するのは Edit / Write だけであることを、Claude Code の配布指示に明記しました。Bash・スクリプト・別ツールで書き込んだ場合は、書き終えた直後に接続経路に合った release を自分で実行します。

### Compact 中の容量停止も親へ知らせる

Codex の remote compact が容量エラーへ前置きを付けると、停止を見逃して親へ通知しない問題を修正しました。ソースで確認した固定の前置きだけを許可し、他の compact エラー・未知の前置き・過去の出力や引用を停止とみなさない条件は維持します。

端末幅に合わせてエラー文が折り返されても検知します。単語間の改行だけを許可し、空行や無関係な出力を連結しません。

### tmux の対象照合と旧配送経路の保護

隔離 global client に、安定した ID から実際の socket・pane・PID を照合する target/capture、operator の attach、証明済みの親による固定 compact を追加しました。旧 UUID と同名・prefix・大文字小文字の別対象へ入力せず、旧 watcher・monitor・dashboard の操作でも共通の照合を使います。専用 socket の起動はまだ有効にしません。

compact は入力欄が空で待機している場合だけ受け付け、Claude の suggestion と placeholder も文字があれば拒否します。提出後の結果不明は自動再送せず、重複の可能性を明示します。既定の旧 mode と、provider の自動 compact は維持します。[対象の読取と復旧](docs/global-delivery-client.md#explicit-tmux-target)を参照してください。

端末・ttyd の実接続と detached resume も共通の対象照合に通し、観測中の PID 再使用や不明な cleanup で他の session に作用しないようにしました。対象の同一性と compact の入力欄の証明を分け、画面の更新だけで capture・attach が止まらないようにしています。人の確認待ちは観測期限に含めません。

文書用の read-only demo も共有 consumer に接続し、合成 pane の観測を明示しました。利用者の tmux server には接続せず、従来の合成データと表示を維持します。

共有 consumer は実際の server 不在を空と区別し、tmux の外の終了でも cleanup が退役を完了します。unsafe・timeout・読取不能は保持します。不在は直接の lstat の ENOENT に限定し、親 directory の権限喪失も不明として保持します。

### Background terminal の表示がある capacity 停止も親へ知らせる

Codex の容量エラーと入力欄の間に background terminal の件数表示があると、停止を見逃して親への通知が出ない問題を修正しました。単数・複数の固定表示1行だけを許し、通常の出力・作業中・引用を停止とみなさない条件は維持します。

### 子の model 容量停止を親へ自動通知

legacy dashboard が Codex CLI の capacity エラーによる入力待ちを継続観測し、停止した子の既存 identity から親へ ORRERY Mail を1回だけ送ります。DECK に `MODEL CAPACITY`、NETWORK に `CAPACITY` を表示します。ブラウザを閉じていても観測し、自動再開はしません。作業再開を観測するまで再通知せず、同じ停止の通知状態は dashboard 再起動後も保持します。

API 世代を18から19へ上げ、legacy agents / graph に nullable な `provider_stall` を追加しました。送達不明時は重複を避けて再送せず `delivery_unknown` を表示します。global mode は未対応・後続です。[詳細](https://github.com/gyroid-eth/orrery/blob/master/docs/dashboard.md#provider-停止の自動通知legacy)。

無変化の巡回では状態ファイルを書き直さず、容量停止の候補が無ければファイルや lock を作りません。Mail の明確な拒否は `failed` として区別します。古い capture で新しい停止を解除・確認することを防ぎ、未観測の終了世代を期限付きで削除します。

### dashboard の明示再起動で選択済み mode/config を反映

macOS の `agentctl.sh restart` が既存の launchd job を kickstart するだけで旧 mode/config を残す問題を修正しました。`start` と同じ描画・再設置の処理を使い、設定が同じ場合も job を再設置します。supervised-background の再起動手順は維持します。 この HOME に plist がなく同じ label の job が load 済みの場合は、別の install を置き換えず明示エラーで停止します。

### client の mutex file を作成途中に読むと壊れて見える race を修正

client root の operation mutex と local mutex は、file を `O_EXCL` で作ってから JSON を書きます。その間に別の caller が同じ file を読むと、空の file を読んで `PRIVATE_JSON_INVALID` で失敗していました（同じ client root を並行して prepare したときなど）。

作成の方法は今までと同じ（同じ path への `O_EXCL`）にしたまま、読む側が、内容が揃うまで最大10秒待つようにしました。一度作られた inode は置き換えないので、更新の途中で旧版の client と重なっても、同じ inode の lock で排他します。作成者が書込みの前に止まって空の file が残った場合は、`MUTEX_INCOMPLETE`（読取専用の観測は `OBSERVATION_BUSY`）で止まります。client はこの file を自動で消しません。その client root を使う process がすべて止まっていることを確かめてから、operator がその file を消してください。手順は[global runtime client](docs/global-runtime-client.md)にあります。

### launchd の dashboard 設定を install・再起動のどちらでも正しく書き出す

installer が runtime mode と global server config の placeholder を未置換で plist に残し、dashboard が `RUNTIME_MODE_INVALID` で再起動を繰り返す問題を修正しました。`agentctl.sh` による書き出しでも、spawn 先、Codex の子の設定・実行ファイル・model catalog、portrait、persistent profile の計 11 項目を正しく引き継ぎます。

template の全 placeholder と両 plist writer の置換集合を照合し、隔離 HOME で実際に生成した launchd plist / systemd unit に未置換 token がないこと、設定値と XML の特殊文字が保たれることを回帰試験で確認します。API generation の変更はありません。

### tmux の接続先と旧 consumer の対象保護を共有

- 固定 client root の既存 launch/live を読取だけで照合する共有 helper を追加しました。旧 consumer が global pane に作用する操作や、所属を確認できない対象への操作を理由つきで拒否できます。
- 対象の拒否と helper 自体の失敗を分け、配置の修復に使う読取診断を提供します。CLI の成功応答も共有 schema で検証します。
- 既定 legacy・activation=false を維持し、専用 global 起動はこの段階では有効にしません。公開 Mail tool と dashboard API の変更はありません。
- [共有境界の契約](docs/runtime-tmux.md) と [English contract](docs/runtime-tmux.en.md) を追加しました。
- 長時間動く consumer は共有コードを一度だけ読み込み、literal 設定の読取結果を file 属性が同じ間だけ再利用します。配置 snapshot は呼出しごとに読み直します。
- window 選択でも現在の全 pane を共通の前後照合で確認し、元 session の証明で別の窓を操作しない契約を追加しました。

### 子が MCP tool の承認拒否を親に報告して停止

Codex・Claude に配布する managed 指示に、MCP tool から承認拒否のメッセージが返った場合の報告手順を追加しました。子は利用者の設定を書き換えず、正確な tool 名と拒否メッセージ原文を ORRERY Mail で親へ1行報告して停止します。親が無い場合や Mail を使えない場合は利用者に伝えて停止します。修復手段は報告で断定せず、[子に渡す道具](https://github.com/gyroid-eth/orrery/blob/master/docs/delegation.md)から既存の承認・overlay・再開の制限・人の許可の手順を参照します。

### mode の選択を client・dashboard・service で共通化

- mode の選択を owner の認証から分離し、context のない operator/service が global 選択後に旧 Mail へ戻らないようにしました。既定の legacy と activation=false は維持します。
- 新規 process は既存の設定から mode を一度選び、稼働中の hook・worker は継承します。明示 mode と context/config の食い違いは理由付きで拒否します。
- context のない watcher は既存の route ごとに共通配送処理を使い、不正な宛先を分離します。詳しくは [global delivery client](docs/global-delivery-client.md) を参照してください。
- system controller の installed default と稼働中の hook の継承を分け、App/直接 bootstrap の partial 配置・設定競合を共通入口で拒否します。一時的な watcher の通信断は再試行します。
- 新しい pane へ mode を渡し、直接 bootstrap の project 設定を保持します。旧 helper の部分配置と watcher の明示 server config も共通選択へ揃えます。
- 起動と子登録の bootstrap に明示 context を引き継ぎ、既定の旧 mode との誤った衝突を防ぎます。
- 未固定の継続で配置済みの既定を確認できない場合は停止し、古い helper から旧登録へ戻ることを防ぎます。説明文中の `--literal` は installer の指定と区別します。

- global service の起動専用の環境は子 process へ直接渡し、起動に失敗しても呼出し元の環境へ設定を残しません。

### 起動時に agent 名を clipboard へ入れる処理を削除

`agent-start`・`agentstack-codex-bootstrap`・`agentstack-gemini-bootstrap` と SessionStart hook の `set-ghostty-title.sh` は、terminal のタブ名に手で貼るために agent 名を `pbcopy` で clipboard へ入れていました。この用途は無くなったので、4か所とも削除しました。opt-in の設定も残していません。起動しても clipboard の内容は変わりません。tmux session の rename、pane metadata、managed agent list の更新は従来どおりです。

### global network の稼働状態を既存の session から読み取る

隔離 global dashboard の network に、本人・binding・PID/start/pane を照合した working / waiting、context 使用率、親子の色を表示します。観測は既存 mutex の共有・非待機読取だけで、ファイルや活動の台帳を作りません。証明できない状態と Codex App は unknown、複数 session の activity は合成しません。

capability・Lock・Mail 表示・登録回復の browser controller を共通化し、API 18 の対応能力と非秘密の operator probe を追加しました。既定の旧 mode と activation=false は維持します。

Mail の視点を選ばない network と deck でも稼働状態を表示し、確認済みの不在と観測不能を区別します。古い launch の不在 slot と退役した祖先が現在の表示を隠さないようにし、operator probe の loopback 通信では環境 HTTP proxy を使用しません。

観測だけが失敗しても Unlock・Mail・登録は維持し、その回の稼働状態を unknown に戻します。認証拒否は引き続き Lock し、観測内部の予期しない例外も unknown として隔離します。

### 登録 pending が無い場合の明示解消

利用者向けの登録解消で root または pending が無いときは、503 ではなく404 `TARGET_UNAVAILABLE` を返します。HTTP の認可、既存 file の検証、digest の一致確認は維持します。

### global dashboard の返信と指示の案内（API 17）

隔離 global mode の既存 Mail 欄に message ID による返信の流れ・一部省略・keyset 継続を表示します。古い指示 block は共通の検出結果を使い、起動時の候補観測と現在の disk 状態を分けて、日英 docs と片付け command のコピーへ案内します。operator 認可・数値の視点・固定 client slot を使い、folder と Mail の scope を分けます。成果物は明示 root のみです。既定の旧 mode と activation=false は維持します。

登録 pending の同 intent 再送を status の操作ボタンから実行し、表示時の digest を照合します。Lock は通信・遅延応答・tab 引継ぎを失効させ、storage が使えない場合は memory のみで Unlock できます。指示の確認は一致した slot だけを照合し、cleanup command は検出時の HOME と install を明示します。global 用 HTML は明示した shell と共通の style/manifest だけを読み込みます。

Lock 時に drawer の見出し・件数も消去します。画面で完結しない Codex trust と daemon の設定は CLI 手順へ案内し、不在の実行 profile は `PERSISTENT_EXECUTION_REQUIRED` で示します。

### 隔離 dashboard の読取と登録の共通入口

API 世代15に、私有 operator capability の HTTP 入場条件と管理 socket の ui_read を追加しました。公開 Mail tool は増やさず、可視集合・MAX・keyset・revision を同じ読取 transaction で確認し、dashboard は global の DB を開きません。登録と子登録は同じ pending・同じ token の再送と finalize を共用し、固定 root の状態・同名の既存 root を読取だけで確認できます。既定は旧 mode・activation=false のままで、画面と cockpit の接続は後続です。

名前の重複は登録前に拒否し、異常な root は個別に診断します。provider の指示が未設定なら設定待ちの状態を返し、登録競合の明示解消は同じ pending と digest の照合を HTTP でも利用できます。operator capability の CLI は隔離 HOME の明示を必須にしました。

### 未リリースの変更を PR ごとの断片に分けました

未リリースの変更は `changelog.d/` に1 PR につき1ファイルを追加します。release 時に `scripts/changelog-release.py` が6桁の PR 番号の降順で版の節にまとめ、使った断片を削除します。`CHANGELOG.md` の同じ節を各 PR が編集して衝突することを避け、直接の Unreleased 追加は検査で拒否します。VERSION と API の互換世代の決め方は変えません。

### 利用者単位の指示 block と移行の復旧

旧 source の hardlink は計画時に拒否し、purge は history を含む全 receipt の未解消 marker を確認します。明示 cleanup は指定した1件だけに限定し、通常 uninstall は異常な file を保持・警告して残りを続けます。同意の説明を1契約へ集約し、移行 notice を参加 session に限り、setup の明示 project key を優先します。

- Claude の既定を利用者の CLAUDE.md へ統一し、Codex と共通の parser・renderer・read-only plan・receipt に接続しました。既知の旧 block は新 target の検証後に marker 間だけ撤去し、複数 source の全文 backup を個別に保持します。
- doctor／SessionStart の祖先検出、記録済み marker の uninstall、未解消時の purge 拒否を追加しました。symlink は固定解決先の CAS、hardlink は固定拒否で手動 copy を案内します。
- identity の無い bare session の raw 自動登録を止め、既存 identity の復旧と非参加の案内を共通 catalog から表示します。編集 guard の block／warn-open は維持します。Mail の既定は旧 mode・activation=false のままです。


履歴も含めた receipt の plan hash 検証を共通化し、破損時は purge 前に停止して backup を保持します。自動検出した marker の無い hardlink は変更せず飛ばし、無関係な利用者の指示で setup が止まる後退を修正しました。

### daemon binding の相手を一覧にする（orrery-daemon-binding-v2）

固定 daemon の profile の単数 `peer_name` / `peer_id` を、name と数値 ID の組の一覧 `peers`（1〜16件）に置き換えました。旧 v1 profile は一覧と並べて読まず `profile-legacy-v1` で止め、operator が1回書き換えます。whois と送信は一覧の相手ごとに数値 row を照合し、一覧外の送り主・別 project は ACK 前に拒否します。一覧の name で数値 ID が違う Mail は保留用にそのまま返し、1人の入替で他の相手を止めません。相手が Mail に無いときは `daemon-peer-missing`、別 ID は `daemon-peer-changed` とし、`PEER_STATUS` だけがこの2つを「その相手だけ使えない」と定めます。他の失敗は障害のままです。name は Mail の正規形（英字で始まる英数字）に揃えました。global client の profile と公開 Mail tool は変わりません。

### 隔離 global client の起動・配送を接続

起動終了の部分保存は同じ解消で完了するまで次起動を拒否します。古い配送 intent と個別の異常は他の通知を止めず、待機中の不要な取得を避けます。通知 event / 2秒 poll と既存 App 設定 reader を共有し、固定 provider 導出設定は gate 内で再生成します。

空になった通知 slot は既存 lock の出口で削除し、以前に残った空 slot も1回の走査で片付けます。並行 prepare の intent を保持し、完了した通知の総数に比例する hook の遅延を取り除きました。数値互換は先頭0のない10進と5境界に限定し、先頭0を旧 watcher は8進、global は10進で扱う差を日英に明記しました。

通知 intent の列挙は候補名だけにし、個別の不正 slot を診断へ出して他の通知を継続します。importance 未満・自己送信の intent は対応待ちと数えず、hint が消えたら片付けます。Claude の生成 hooks を既定 settings.json から分離し、Gemini の既存設定は Mail entry だけ更新します。旧 shell の数値検証との境界比較を追加し、signals directory が未作成なら作らず待機します。

既定の旧 mode と activation=false を維持し、新規 window の owner 束縛、global proxy の bootstrap、provider の起動 receipt と通知 consumer を接続しました。consumer は client 側の固定 layout に置き、既存 server 設定との isolation・binding 照合で分岐を防ぎます。window は context、現在の process は既存 session 記録、配送完了は server の notification fact に統一しました。注入や bot の応答が不明なら同 intent を再試行し、確定後は completion だけを再送します。起動の不明状態は status の digest を使う明示解消へ戻せます。persistent の実行設定は固定 profile の typed execution を operator が指定します。dashboard の明示 global 実行入口に合わせ API 世代を14にしました。

### global client の子登録・再開・hook を準備

既定の旧 mode を維持し、固定 client root を使う明示 prepare-only の子登録・再開を追加しました。登録の中断は同じ name/token の再送と owner 照合で回収し、SessionEnd と cleanup を共通化しました。予約は期限の閾値以下だけ更新し、応答喪失時は次の hook が同じ UUID を再送します。schema・拒否表・message intent は server と共有します。既存 standalone の子への転用を拒否し、global 選択後・owner material の前に Mail 無効化を確認します。解放は旧 grace 設定（既定90秒）と lease ごとの slot を使い、更新された予約を保ちます。次の編集 hook は保存済みの全種類の mutation を再送し、通常の context 判定と partial install の admission は各1か所へ集約しました。context が無いときの mode 判定では Python を起動せず、旧 runtime が select 未対応でも旧経路を保ちます。実行と wake は後続のまま、activation=false・公開 Mail tool31個は不変です。dashboard の明示 global resume 入力に合わせ API 世代を13にしました。

### 未使用の診断 backup と restore を削除

呼出し元のない診断 backup／restore／一覧の3関数と専用 manifest、および空になる節を削除し、SQLite の raw copy を再び利用する入口を減らしました。global server の監査表は、内部 candidate manifest と rehearsal の raw hash も接続の寿命とともに明記しています。公開 tool・既定の旧 mode の動作は変わりません。

### installer の Codex 探索・確認を launcher・doctor と共通化

installer が独自に持っていた Codex の探索 PATH・`--version` 確認・probe の後始末を削除し、同梱の共通処理を読み込んで判定します。候補を実行する PATH も launcher・doctor と同じ文脈（子の login shell・resolve した候補の隣の node）に揃え、nvm・npm-global 配下などで3か所の判定が揃うようにしました。承認の流れ、保存する値と形式、明示 `--codex-bin` が使えないときの失敗は変えません。候補の確認全体（保存済み候補の再確認も含む）に共有の時間上限を設け、同じ候補を二度確認しません。時間切れで確認し切れなかった場合は「何も見つからなかった」とは別の表示にして、値を書かずに止まります。

### global SQLite の POSIX lock を保つ

S1 からの不具合を修正しました。main DB と sidecar の安全確認、および source の形式確認で独立した fd を開閉せず、`lstat` を使います。同じ process の SQLite lock が解除され、並行処理で DB が壊れる経路を取り除きました。別 process が保持中の writer lock を取得できない回帰と、DB/sidecar の raw open を禁止する回帰を追加しました。監査結果は日英の global server ガイドに記録しています。

### 隔離 global server の予約・contact welcome を準備

S2c の schema5 に7つの公開 tool と既存 handshake の welcome を追加しました。予約は SQLite の未解放・期限前の行だけを ACTIVE とし、期限切れ履歴を書き換えません。旧 candidate の別 engine と activity/collector を削除し、共通 normalizer、S2b の transaction/receipt、通知の経路を共有します。更新・解放の省略選択、退役解放、管理 inspect/force/purge、歓迎 message の承認と中断後の再送を固定しました。

path による更新・解放を自己 ACTIVE だけに限定し、他 owner と自己の履歴が選択へ混ざらないようにしました。path・省略による解放は該当0件でも成功し、繰り返し実行できます。明示 ID の不存在・他 owner は全件拒否を維持します。session macro の inbox は共通の metadata 読取を使い、既知の coverage witness と dangling-anchor の回帰を保持します。

完成した receipt を持つ新規 candidate だけを起動し、旧 root は不変で拒否します。時刻の instant・ID・旧長 reason を保存する fresh proof と各保存境界の回帰を追加しました。既定旧 mode・既存 profile・activation=false は維持し、client/hook の結線と切替は後続です。[S2c の契約と移設](docs/global-reservations.md)を参照してください。

### nvm の Codex を dashboard の最小 PATH から起動できます

選んだ Codex の解決先、または npm shim と同じ bin にある node を、確認と起動に共通の PATH 処理で使います。doctor も子の login shell と同じ処理で CLI を確認し、起動失敗の表示は launcher の原因を登録の後始末より先に出します。既存 CLI の版の確認だけを一時 HOME で行う WSL 用 runner を追加しました。API の field と世代は変えません。

### project 廃止に向けた message と通知の server 契約を準備

明示した隔離 schema4 に送信・返信・既読・ack・検索・topic・digest の8 toolを追加しました。本文・添付 blob・FTS・監査 receipt と通知の再照合印を同じ DB transaction で確定し、応答喪失は同 UUID で回収します。外部出力は固定 layout の signal だけに絞り、archive・Git・保存 summary の第二正本を作りません。通知の消費を1列にまとめ、旧 hint と配送 row がない過去の message は時刻を捏造せず消費済みとして import します。可視集合の keyset、巨大な旧添付の metadata 読取、準備・通知の各中断点と明示再照合を追加しました。

未通知の判定と inbox/retire の tool 定義を共通化し、旧保管物を `provenance/` に集約して purge の対象から外しました。返信件名は既存 prefix を維持し、入力だけを制限して旧方式の長い件名も引き継ぎます。再照合の未選択件数、schema keyword の値の型、記録済み MIME 型も検証し、孤立配送の拒否は準備の共通処理に一本化しました。

既定の旧 mode・S1/S2a・activation=false は維持します。新規 BCC も他の宛先と同じ signal を受けます。実 client・watcher の接続と切替は後続です。詳細は[隔離 global message](docs/global-messages.md)を参照してください。

### 隔離 global server の登録更新・window・contact を準備

S2a の明示した schema3 設定に9つの公開 tool と capability を追加しました。program/model を保つ登録更新、read-only の window 照合、単調な活動更新、相手 owner が承認する contact を扱います。request の canonical preimage と結果を同じ transaction に保存し、共通 client は固定 slot の UUID を引き継いで再送します。owner 別 quota、receipt を使わない touch、同じ read snapshot と write tracker を照合します。 mapped reconnect から policy の自動書込みを分け、quota/pending があっても活動更新を継続します。応答 schema は server/client の共通正本で確認し、不適合な応答では pending を消さず同 UUID の replay を待ちます。

確定した拒否は自身の pending を解除し、結果不明だけを保持します。preimage・既定値・DDL・authority/fence の重複を共通の正本へ寄せました。全件検証は起動時と明示 inspect に限り、通常の書込みと replay は対象行だけを検証します。UUID が別の意図と衝突した場合も pending を保持し、明示した operator の解消へ回します。FTS の検証用コピーは candidate 内の私有 directory に限り、成功時も例外時も削除します。次の検査は固定 directory の lock 下で、自分の命名規則と所有条件に一致する強制終了後の残留コピーだけを回収します。installer は共通 schema と fixture の不足を配備前に知らせ、更新試験も同じ配布元を含めます。payload のコピー元の宣言も一か所にまとめ、切り出した配備処理と通常 installer で共有します。

既存 schema2 は SQLite 接続前に不変で拒否し、別 workspace に source から schema3 を新規準備します。in-place upgrade・旧 authority 復帰・epoch repin は含みません。preparation と明示 quarantine は各保存境界の中断から再実行し、旧 root の書込みを自動移行・破棄しません。新 client root へ env/wrapper/hook/profile を向け直す手順と、旧 mode との contact 判定差を日英で記載しました。既定の旧 mode と S1 の契約・activation=false は維持します。送信と通知は S2b、予約は S2c、実切替は PR7 に残します。詳細は[global server の準備](docs/global-server.md#s2a-schema3-の新規準備)を参照してください。

### project 廃止に向けた runtime client の登録・復旧・待機を準備

明示した隔離 context で S1 server に接続する共通 client を追加しました。既定は旧 mode、activation は false のままです。stable ID と credential・instance・candidate・authority epoch を照合し、旧 project/name env を routing に使いません。原子的な名前競合、能力に応じた contact policy、専用 HOME の operator 復旧、window/session index と profile の再接続入口を準備しました。proxy/daemon の実行は4c、子の manifest/skill は4b、実切替と全 writer 停止は PR7 に残します。再接続時は program/model の明示値・保存値を維持し、保存値が無ければ observe のみとします。保存先の役割重複と broken context を拒否し、通信障害の待機を継続します。固定の親の直下にある client 名から layout を導出し、任意の root/role path を登録前に拒否します。provider の HOME や履歴を探索せず、通常のファイル増加で停止しません。明示 operator の復旧は pending・credential・server を照合し、各保存段階の中断から同じ ID を回収します。local credential の無い未 claim の row も、中断後の同じ pending で回収できます。Codex の再登録は環境指定を優先し、Claude の再登録は claude-code を明示します。client の保存先を Mail の状態領域から分け、既存ファイルの形式・owner を network 前と rename 前に検査します。program/model は別ファイルに保存し、observe のみの再登録は表示と終了コードを区別します。詳細は[global runtime client の準備](docs/global-runtime-client.md)を参照してください。

### project 廃止に向けた隔離 global server の登録・復旧能力を準備

明示した一時設定でだけ起動する S1 server を追加しました。実 HTTP の登録・既存 token の再接続・自己 inbox・window owner 照合と管理 socket の enrollment を、stable ID と世代で確認します。candidate 世代、書込みカウンタ、runtime authority epoch を分け、切替中や退役した root の操作を拒否します。既定は旧 mode の25 tool、activation は false のままです。送信・返信・contact・予約・archive/signal writer の結線は S2 に残します。詳細は[global server の準備](docs/global-server.md)を参照してください。

SQLite の main DB と sidecar の symlink・複数 hardlink・owner/mode を初回と各操作の open 前・直後・commit 前に照合し、検査時に見つけた危険な状態を拒否します。起動後の main DB の hardlink も、別名が残っていて検査時に複数 link を検出できる間は拒否し、別名経由で commit した WAL を保持します。別名を削除した後に残った WAL は対象外です。協調 writer の共通 lock を対象とする検査で、同じ UID の非協調 process が検査と open/commit の間に path を変える競合は残ります。起動時の authority lock の inode を固定して差し替えを拒否し、非 ASCII の保存済み credential も同値で認証できます。日英の案内に passthrough の起動前提、実 HTTP・管理 socket の合成 fixture を自分で確かめる手順と、残余競合の境界を追加しました。

### project 廃止に向けた Mail と配送の記録の移行候補を準備

明示した隔離 snapshot から、複数 project の Mail と配送の DB、archive・添付・signal・履歴・window・binding を統合する候補を追加しました。ID・token・read / ack・監査・旧 thread の reply_to・配送の全 status と試行、policy と backoff を保存し、最終差分の反映後にも全内容を照合します。同名 agent・window UUID・曖昧な予約は利用者の決定を要求します。全 phase と pointer 更新直後の強制中断から再実行でき、新しい書込みの後の rollback は拒否します。

metadata を省略した旧 per-message signal も file 名の ID と宛先を照合して移行し、同 ID の旧単一 signal との共存は別の出力で保持します。無効な signal は計画に表示します。予約の Mail 活動は日時を UTC の時点に変換してから最新を選び、offset の表記差で早期解放しません。

永続 candidate で返信と purge、予約、配送の世代確認を試験します。既定の公開 tool・実 DB・installer・hook・daemon は旧方式のままで、activation は false です。切替は private workspace 内の練習のみです。実サービスの writer 制御・managed block・archive と signal の配送配線・非 ASCII path の制限解決は後続に残ります。詳細は[記録の移行と復旧](docs/namespace-state-migration.md)を参照してください。

### Codex plugin の導入処理を共通化

- Codex の専用 installer を再利用できる処理へ分け、共有 HOME・cache の所有情報と対象 hook の承認結果を記録します。
- 承認済みの対象定義だけを公式 API で信頼し、未確認なら `/hooks` へ案内します。Mac/Linux/WSL の隔離確認 script を追加します。本体 install への接続は後続です。
- 解除前に現在の registry と service の所有を照合します。別の root や再利用された PID、確認不能な状態では削除・停止を拒否し、途中の解除を再実行できる情報を保持します。
- Linux/WSL の service は boot ID と kernel の起動 tick で照合し、表示時刻の揺れを比較から除きます。起動途中の command は記録せず、runner の一致を再取得してから所有情報を保存します。
- macOS の終了途中に `ps` が `(bash)` を返す場合は、所有確認を済ませて signal を送った後の待機だけ、同じ UID・起動時刻と実行名の一致を確認して終了を待ちます。全 signal 直前の厳密な所有照合と、未確認時の記録保持は維持します。

### project 廃止に向けた絶対 path 予約の候補を準備

候補の Unicode 比較は対象 filesystem の規則を read-only で確かめ、Mac の未作成 NFC/NFD 別名と glob の活動を見落とさないようにしました。Linux の別 file は区別し、規則が不明なら取得と早期回収を止めます。候補 release hook も失敗・blocked の結果では予約を保ちます。case-insensitive な filesystem の非 ASCII path は case table を保証できないため取得を拒否し、glob の探査も unknown として早期回収を止めます。

共通の path 正規化、認証と owner を確かめる候補 server、bound proxy・hook・CLI の adapter、予約ごとの filesystem/Git 活動と GC を追加しました。別 cwd の同じ相対名を分け、同一 file と glob 内の symlink の先の新規 file は競合させます。未知の探査結果では早期解放せず、TTL と owner release は維持します。候補は明示した隔離 store で試験し、既定の公開 tool・DB・installer・既存 hook は旧 mode のままです。永続化と切替は後続 PR で行います。詳細は[絶対 path の予約候補](docs/absolute-reservations.md)を参照してください。

### project 廃止に向けた契約と移行計画を準備

旧 scope 引数を受けて無視する candidate adapter、message ごとの reply_to と旧数字 thread の変換、名前付き旧値の読取、agent 名と window UUID の衝突・解決を追加しました。返信は元 message ごとの送信者・宛先で照合し、残る子が参照する親は purge から保留します。候補の会話・旧ラベル読取は、可視結果数と探索量の上限を分け、不透明な cursor で続きを取得できます。最終 snapshot の再検証と固定した予定 writer 集合に結び付く receipt/gate も fixture で確かめます。

これは準備の PR で、公開中の tool・project ごとの配送・DB・installer・hook は従来どおりです。新 API は明示した candidate だけで使い、gate が ready でも切替は有効になりません。詳細は[契約と移行計画](docs/project-removal-plan.md)を参照してください。

### 常駐 daemon が Mail の識別子を確認し、共通の通知待機を使えます

同梱 Mail の `health_check` に、管理 socket と同じ永続的な `server_instance_id` を追加します。秘密ではない UUID で、別の Mail への誤接続を拒否できます。利用する側が必要な field を判定できるよう、互換世代を11から12に上げました。API 11の watcher health と古い signal の扱いは保ちます。

`agentstack-await-reply` の認証済み fetch を渡せる待機処理を共通化し、取消しに対応しました。常駐 daemon 用の厳密な binding profile と operator 専用 CLI は、同じ owner・数値ID・project・固定送信先を照合します。待機は本文取得や ACK を行いません。CLI は固定 source から実行する対象で、一般の installer には追加しません。identity 作成と実際の配備は operator が別途確認します。

### session の無い宛先の古い Mail signal で health が red になる誤警報を修正

watcher は `session_not_found` の signal を再試行用に残していました。health は24時間以上古く、tmux session が無いと確認できた signal を残留数として別に報告します。生きている宛先・直近24時間・headless runtime の未配送は従来どおり数え、50件超なら red にします。測定に失敗した場合も除外しません。doctor は残留数と確認・削除のコマンドを warn で示しますが、この残留だけでは終了コードを1にしません。

片付け用の `dashboard/mail_signals.py` は既定で候補を表示し、`--prune` で削除前にも session 不在を確認して、signals 配下の古い通常ファイルだけを削除します。Mail の DB と inbox は変更しません。全数・判定対象数・残留数・session 確認可否を API に追加したため互換世代を11に上げました。

## 2026.10.06

### Codex の既定モデルを、そのアカウントで使えるものに下げます

モデルを省略した Codex の子と NEW AGENT の既定は `gpt-6.1-sol` でした。無料の ChatGPT の plan など、このモデルを使えないアカウントでは、起動の直後に 400 で止まっていました。選択された `CODEX_HOME` の CLI ローカル cache にその ID が無ければ、`gpt-6.1-sol` → `gpt-6-sol` → `gpt-6-luna` → `gpt-5.6-terra` → `gpt-5.6-luna` の順で、掲載されている次の候補へ下げます。既定を下げる判断には期限切れの cache も使い、変更があれば provider の `model_note` に変更前後と理由を返します（API 10）。

正式 ID の明示要求は置き換えません。cache の `identity` は現在のログインと照合しておらず、fallback は利用権限の証明ではありません。2026-10-06、無料の ChatGPT の Codex（`gpt-6-luna` medium）で、Full tour のしりとりが最後まで通ることを確かめました。詳しくは [設定](https://github.com/gyroid-eth/orrery/blob/master/docs/telemetry-configuration.md#codex-model-catalog) を参照してください。

### Codex でも `$delegate` と `$log` を使えます

installer は `delegate` と `log` の skill を、`~/.claude/skills` に加えて Codex の skills（`$CODEX_HOME/skills`、既定は `~/.codex/skills`）にもリンクし、manifest に記録します。Codex の入力欄では `/` から始まる語が Codex 自身のコマンドとして扱われ、skill が無いと `/delegate` は `Unrecognized command` になっていました。Codex では `$delegate` / `$log` と書きます。`~/.codex/AGENTS.md` の managed block もこの書き方に合わせました。

同じ名前の skill がすでにあれば上書きせず、installer が warn を出します。uninstall は ORRERY が作ったリンクだけを取り除きます。

### Codex の子が、選んだ MCP の起動を待つようにしました

ブラウザなどの MCP server が起動中のまま最初の道具一覧から省略され、子が道具を持たずに作業を始める場合がありました。`--tools` と installer の既定で選んだ browser・computer use・`mcp:<name>` の server は、子の生成設定だけで `required = true` とし、起動待ちを最低60秒にします。既存の長い timeout は保ち、初期化に失敗すれば Codex の起動・resume を止めます。

選択しない継承 server と ORRERY Mail の待機設定は変えず、利用者の設定も変更しません。installer の既定で設定を解決できない項目は従来どおり外しますが、採用された server の実行時の初期化失敗は停止として扱います。Chrome 側の接続許可は別で、人が答える必要があります。Codex 0.159.2 の途中の道具追加が呼び出しに反映されない制限は、この変更では解決しません。

### Claude の browser 子の tool を、起動ごとに承認します

Claude in Chrome を付けた子は、既知の22 tool を1本の `--allowed-tools` にまとめ、Claude Code 側で承認します。`javascript_tool`・`computer`・`file_upload`・`upload_image`・`form_input` も含みます。`--tools browser`、installer の browser 既定、旧 `claude_chrome` 指定とその resume に適用し、利用者の設定は変えません。新しい名前の tool は自動承認しません。

Claude in Chrome 自身の操作確認は別です。タブを開く等の操作では **人が Chrome 側の Allow を押す**必要があり、headless の子はその確認で止まります。拡張の接続・アクセス許可も人の操作のままです。2026-10-06、WSL2 の Ubuntu、Claude Code 2.1.290 でも、22 tool の承認後にこの確認で停止することを実測しました。

### Codex の子に chrome-devtools の browser を渡せるようにしました

Codex の `--tools browser` は、利用者の設定にある chrome-devtools MCP server を選び、既知の全30 tool を公開して個別に承認します。Codex と既知固定版の Claude の `screen:operate:<server>` でも、chrome-devtools の同じ30 tool を承認します。任意 JavaScript 実行、ホストへのファイル保存、ローカルファイルの upload を含む許可です。未知の新しい tool は公開・承認しません。

読み取りに絞る `screen:read:<server>` は8 tool を公開し、保存引数を持つ tool や任意 JavaScript・upload は含めません。Claude の chrome-devtools 選択は既知固定版が必要です。browser と別の computer use server は、それぞれの承認範囲で併用できます。詳しくは [delegation](https://github.com/gyroid-eth/orrery/blob/master/docs/delegation.md#子に渡す道具を選ぶ--base----tools) を参照してください。

### 子に渡す道具の既定を installer で選べるようにしました

`--child-default-tools` / `AGENTSTACK_CHILD_DEFAULT_TOOLS` は `--tools` と同じ文法で、既定は空です。明示の `--base` / `--tools` / `--codex-mcp` が優先します。使えない既定の項目だけを外し、起動の出力と子の最初の指示に残します。子の記録には実際の選択を保存し、resume 時に現在の既定を追加しません。

API 8 では `/api/spawn` の `tools: {}` または `base: "default"` がこの既定を抑止します。CLI で base・tools・MCP profile を省略した新規起動に既定を適用します。dashboard/API ではフォームの選択を正とし、installer の env を黙って追加しません。

### 停止した子の道具を変更して同じ会話を再開できます

API 9 の `/api/jump` に `base` / `tools` を追加し、`agentstack-resume` と `/delegate --resume` の手順を用意しました。作業の区切りで EXIT した子を、同じ名前・会話・作業ディレクトリで再開します。`tools` は全置換、`{}` は追加の道具の解除、base 省略は現在の base を維持します。両方省略した resume と UI は従来のままです。動作中・状態不明・道具の記録が無い子などは変更を拒否します。

変更は子ごとに直列化し、端末が起動を受け付ける前の失敗には、その変更の道具記録と生成設定を戻します。API の成功は端末の起動受理を意味し、その後の認証や MCP 呼び出しの成功を保証しません。起動受理後の失敗には新しい選択が残るため、再開した子から同じ会話と実際の道具の呼び出しを報告してもらってください。

Claude Code 2.1.289 では、同じ会話の native resume で新しい chrome-devtools MCP を呼び出せることを実測しました。**Codex 0.159.2 は、途中で追加した道具が呼び出しに反映されない既知の制限が未解決です。** この版の API 世代は、2026.10.05 の 7 から、既定の道具で 8、道具変更 resume で 9、Codex の既定モデルの `model_note` で 10 に上がります。

### ブラウザと computer use の届き方、人が行う許可をまとめました

日英 [delegation](https://github.com/gyroid-eth/orrery/blob/master/docs/delegation.md#ブラウザと-computer-use-何が届くか人がやること) に Claude / Codex × Mac / Windows（WSL2）の8通りと、子・NEW AGENT・resume ごとの届き方をまとめ、README から案内します。「画面全体」「画面操作」の表記は computer use に揃え、WSL 側の道具は Windows-MCP と明記しました。指定名の `screen` は変わりません。

Chrome の接続許可は接続のたびに人が答え、Mac の computer use のアプリ単位の許可も人が出します。Claude の組み込み computer use は Mac 全体で同時に1セッションだけです。ロックは computer use を一度使ったセッションが終わるまで外れず、その間に起動した子は `Computer use is in use by another Claude session` で止まります。Windows-MCP は RDP などの対話セッションで動かす必要があります。英語 README 冒頭の agent の数を限定する表現も直しました。

### Gemini の dry-run テストの不安定な判定を直しました

試験用の Git repository に自動 maintenance の lock が生成されると、dry-run の副作用と誤判定していました。試験用 repository の自動 maintenance と gc を止め、Git のメタデータも含めた副作用の確認を保ちます。製品の Gemini の起動や dry-run の動作は変わりません。

## 2026.10.05

### 新しい環境で、ワークショップのしりとりが「作業フォルダの外を読むか」の確認で止まっていました

しりとりの prompt は、親に installer が置いた `/delegate` skill（`~/.agentstack/skills/delegate/SKILL.md`）を読ませます。この path は作業フォルダの外なので、Claude Code が初回に「外を読んでよいか」を確認し、答えるまで親が止まっていました（Full tour の録画で約 10 分止まった）。

installer は、ORRERY が置いた skill の場所だけを `permissions.additionalDirectories` に足します。対象は `~/.agentstack/skills` と、そこを指す `~/.claude/skills/<name>` の symlink だけで、利用者が置いた同名の skill は入れません。同じ場所への `Edit` は deny にして、読み取りだけに絞っています。uninstall では、manifest にある分だけを外します。

- この deny が止めるのは file の道具（Edit・Write など）と、それと分かる Bash の書き込みです。sandbox なしの Python や Node を通した間接的な書き込みまでは覆いません（[docs/install.md](https://github.com/gyroid-eth/orrery/blob/master/docs/telemetry-install.md)）。
- 既知の制限: 再 install の後に uninstall すると、installer が足した設定が残ります（allow・deny・hooks と同じ既存の構造。gyroid-eth/orrery-telemetry#205 で直します）。

### NEW AGENT の既定の作業フォルダを、project folder にしました

1 行の install（fresh install）は `AGENTSTACK_SPAWN_DIRS` を空で書き、dashboard は空のとき NEW AGENT の候補を `~` だけにしていました。そのため NEW AGENT で起動した agent が home で動き、project folder の `CLAUDE.md`（ORRERY の指示）を読まず、`/delegate` を使わないので親子の線も出ませんでした（2 人目の Mac 利用者の試走で見つかった）。

- `AGENTSTACK_SPAWN_DIRS` が空なら、候補は project folder、`~` の順になります。明示した `--spawn-dirs` は変わりません。

### README の入口を作り直しました

冒頭に 1 行の install を置き、入るもの・置き場所の表、作業フォルダの変え方（Obsidian の vault を project key にする）、完全に消す手順を足しました。Telemetry 単独の install と、cockpit との関係、両方を入れる 1 行の順に並べ、cockpit と Telemetry の関係図を入れました。

### 開いたままの詳細パネルのボタンが、agent の状態に合わせて変わるようにしました

詳細パネルの OPEN IN COCKPIT／RESUME IN COCKPIT と Exit のボタンは、パネルを開いた時点の状態のまま変わりませんでした。パネルを開いたまま子を Resume すると、ボタンは RESUME IN COCKPIT のまま残り、cockpit の Full tour の「Return to your agent」の輪が、パネルの Close に付いていました。ボタンは、Deck の一覧か Network の graph のどちらかを受け取るたびに、新しい方の状態で描き直します（送信中の Exit はそのまま）。どちらにも agent が無くなったときは、ボタンを押せない「NO LONGER LISTED」にします。また、Full tour の「Return」の段は Close を指さなくなりました。running の agent の OPEN IN COCKPIT が無いときは輪を出さず、tour の欄の文で案内します。

### mail watcher の lock を利用者ごとにし、doctor が watcher の停止を検出するようにしました

1 台の Mac に 2 人目の利用者が fresh install すると、既定の lock dir（`/tmp/orrery-mail-watcher.lock`）が全利用者で共通だったため、先にいる利用者の watcher が持つ lock を 2 人目が取れず、`mkdir: ... Permission denied` → 「Stale watcher lock detected; taking ownership」を 5 秒おきに繰り返して一度も動きませんでした。入力待ちの agent に Mail が届いても起こされず、`agentstack-doctor` は全項目 ok のまま watcher の停止を報告しませんでした（dashboard の `/api/mail-watcher-health` は `watcher_running: false`・status red を返していました）。

- watcher の lock の既定を利用者ごと（`$AGENTSTACK_RUNTIME_DIR/mail-watcher.lock`）にしました。既定が利用者ごとになったので、他人の lock に当たるのは `AGENTSTACK_MAIL_WATCHER_LOCK_DIR`・`_PIDFILE`・`_HEARTBEAT` を明示で他人の物に向けたときだけです
- 所有者が自分でない path（lock dir・pidfile・heartbeat の親 dir とそれぞれの既存 file、symlink ならその参照先も）には、何も書かず（別の場所への切り替えもせず）、そのことを一度だけ log に出して止まります。黙って別の場所へ切り替えると、同じ override を見ている dashboard や agent-start が元の（他人の）path を読み続け、watcher は動いているのに「止まっている」と誤って報告するため
- 2026-10-05 より前の既定（`/tmp/orrery-mail-watcher.lock`）に自分の watcher がまだ生きていれば（pid の process が自分の UID で command line が `watch_agent_mail_signals.sh` のときだけ。pid が再利用された無関係の process は stale 扱い）、新しい path では起動せず、旧 watcher を止める案内を出して止まります（二重配送の防止）。update 時、同じ旧既定に自分の物で使われていない lock が残っていれば片付けます。どちらも他人の物には触れません
- 所有者 UID の取得は GNU（Linux/WSL）と BSD（macOS）の両方で UID だけを安全に取れる順に直しました（GNU の `stat -f` は「ファイルシステム情報」を意味し、未知の directive でも stdout を汚してから失敗するため、所有者比較が常に不一致になるおそれがありました）
- `agentstack-doctor` が、dashboard の `/api/mail-watcher-health` と同じ判定で watcher の停止・status の red/yellow・heartbeat の停滞を warn するようになりました（`watcher_running` だけでは、signal が溜まっていたり直近の配送が無かったりする red/yellow な watcher を ok と報告していました）

### EXIT を確定した直後、隣のカードを誤って EXIT しないようにしました

EXIT した agent のカードが LIVE から消えたり finished の区画へ移ったりすると、後ろのカードが詰まり、直前に押した位置へ次のカードの EXIT が来ます。そこをもう一度押すと、別の agent の EXIT を構えてしまいました（Full tour の録画で、子を EXIT した直後に親の EXIT がカーソルの下に来た）。EXIT を確定してから 2 秒間、またその後 30 秒の間にそのカードが動いたり区画が変わったり消えたりしたときはその時点から 2 秒間、EXIT を押しても受け付けません。その間は EXIT ボタンを薄く表示し、カーソルも「押せない」形にして、効かない理由が見えるようにしました。

### cockpit の Full tour の後半で、Telemetry の中の押すボタンを示せるようにしました

cockpit の tour は、次に押す control をシアンの脈打つ輪と HERE の札で示します。Full tour の後半の 7 段（EXIT、Network の edge、Select、Replay、Resume、Network の Settings、Open in cockpit）は、cockpit に埋め込んだ Telemetry の中のボタンを押す段です。cockpit はその中に手を出せないので、これまでは Telemetry の画面全体を指すだけでした。

Telemetry は、cockpit から段の名前（`orrery-tour-cue`）を受け取り、自分の画面の該当するボタンに同じ輪と札を描くようになりました（`dashboard/tour_cue.js`）。

- 段ごとに候補を順に試し、画面に出ていて覆われていない最初のものを指します。ボタンがまだ出ていなければ、そこへ行く手前の操作（Deck／Network の切り替え、card）を指します。
- 受け取るのは埋め込みのときだけで、送り主が親の cockpit・同じ origin の場合に限ります。cockpit の tour の欄がかぶる範囲を受け取れば、札はそこを避けます。
- 指すのは「その種類のボタン」です。どの agent のボタンかまでは分かりません。EXIT なら画面で最初に見つかった EXIT を指すので、段の文が言う「しりとりの子」のものとは限りません。

cockpit 側から段の名前を送る変更は、gyroid-eth/orrery に入っています。

### Full tour の録画で見つかった、Telemetry の中の輪と札の置き場所を直しました

- **Network の edge の段**は、cockpit がしりとりの親と子の名前（`pair`）を送ったときだけ、その 2 人の edge を指します。名前が来ない、またはその edge が画面にないときは、edge は指さずに Deck／Network の切り替えを指します。これまでは画面で最初に見つかった edge を指したので、関係ない 2 人の edge に輪が付くことがありました。
- **HERE の札**は、ほかのボタンや入力欄に重なる側を避けます。どの側も空いていなければ、輪だけを出します。
- **通知（toast）**は、選択の操作バー（selection bar）が出ている間はその上に出ます。Replay の件数の通知が、操作バーの RESUME を隠していました。
- tour の段が進んでいる間は、右側に開いている edge の drawer・agent の詳細・Settings の範囲を cockpit に知らせます（`orrery-tour-cover`）。cockpit の tour の欄は、それに重なる間は自動で畳まれます（cockpit 側は gyroid-eth/orrery に入っています）。

## 2026.10.04

### agent の詳細パネルを開いている間、Help map を押せませんでした

詳細パネルの背景は header より上に重なるため、header の「Help map」は見えていても押せませんでした。help map には、パネルを開いているときにパネルの 3 か所（History と Output、Exit・Open・Close、Role）を注記する機能がありますが、その入口が塞がれていました。

パネルの操作の列に「HELP MAP」を置きました。header の Help map と同じ map を開き、パネルの注記が出ます。閉じると、開いたボタンに focus が戻ります。

### Deck で EXIT した後も、カードが LIVE に数秒残り、もう一度押すと 400 になっていました

EXIT が届いた後も、tmux の session が終わるまでの数秒間、カードは「↩ EXIT」に戻ったまま LIVE に残っていました。もう一度押すと `/api/exit` に再び届き、すでに終わりかけの agent に対して 400 が返っていました。

EXIT が届いたカードは「exiting…」の表示にし、押せないようにしました。この表示は再描画しても続きます。agent が LIVE から外れた時点で状態を外し、30 秒経っても残っている場合は、その旨を知らせて EXIT を押せる状態に戻します。終わった agent への EXIT が 400 になった場合は、サーバーの文面をそのまま出すのではなく「<名前> has already exited」と知らせます。

### 詳細パネルの Exit と、選択の一括 EXIT で、Full tour の「Exit」の段が進みませんでした

cockpit に埋め込んだ Telemetry の Full tour は、EXIT が届いた知らせで「Exit」の段を完了にします。この知らせを出していたのは Deck のカードの EXIT だけで、詳細パネルの「↩ Exit」と、選択した agent の一括 EXIT からは出ていませんでした。

EXIT が届いた時の知らせを 1 つの関数にまとめ、3 つの経路すべてから呼びます。知らせを出す条件は 3 つとも同じで、次のすべてを満たすときです。

- 応答が成功している（`ok`）
- 実際に送られた（`exit-sent`）か、終わった agent が shell に残っていて `exit` を打ち込んだ（`shell-exit-sent`）

### Claude Code の初回設定が終わっていないと、子が理由を告げずに消えていました

初回設定（text style・ログイン・Security notes・フォルダの信頼）を途中で閉じると、`~/.claude.json` に `hasCompletedOnboarding` が付きません。そのまま NEW AGENT で子を起動すると、子は最初の text style の画面で止まっていました。launcher はこの画面を選択画面と見分けられず 60 秒待ってから子を片付け、cockpit には「closed」としか出ませんでした。

- launcher は初回設定の画面（text style・login method・Login successful・Security notes）を見分け、キーを送らずにすぐ止めます。答えは利用者の設定なので、ORRERY は代わりに答えません。
- 止めた理由は `[spawn_child] reason:` の 1 行で出します。dashboard はそれを spawn の error の先頭に入れるので、cockpit の失敗の知らせに「端末で `claude` を一度起動し、入力欄が出るまで進めてから /exit」と表示されます。Claude in Chrome の一度きりの質問も同じ扱いです。
- doctor は `hasCompletedOnboarding` が無いと warn します（値そのものは表示しません）。

あわせて直したこと:

- 子が最初の prompt に返答した後に一度きりの質問（「Try the new fullscreen renderer?」）が出ると、10 秒後に「unrecognised choice screen」として、動いていた子を片付けていました。prompt の echo の下に Claude の返答（`⏺`、WSL では `●`）があれば起動は成功として扱い、質問は子の pane で利用者が答えるものとして残します。返答の前にこの質問が出た場合は、キーを送らずに止め、理由を返します。
- 親のいない（standalone の）子についても最初の turn を見張り、普通に返事をしただけで「declined; could not tell the parent by Mail: no parent to tell」と記録していました。知らせる相手がいないので、standalone では見張りません。

### 「子を作って話して」と頼むと、Claude Code の組み込み Agent と SendMessage で済ませていました

managed block が context に無いセッションでは（block は `--project-key` の dir の CLAUDE.md に入るため、それ以外の dir で起動した場合）、「Start one child agent and play shiritori with it over 3 turns」に対して 3 回とも組み込みの Agent が子を作り、SendMessage でしりとりを最後まで進めていました。ORRERY Mail には何も残らず、dashboard にも出ません。Claude Code 2.1.224 以降の組み込み `SendMessage` / `ListAgents` は、tmux の ORRERY child にも直接届きます。そのため、`/delegate` で作った子と話すときにも、同じ回避の経路がありました。`/delegate` skill の description の先頭に、子を作るのも子と話すのも組み込みの道具ではなく `/delegate` と `send_message` で、と書きました。block の禁止文にも `SendMessage`・`ListAgents`・agent teams を足しました。skill の description は block の外でも context に入ることが多く、その場合は道具を選ぶ手掛かりになります。ただし skill の一覧が予算を超えると description は削られるので、どのセッションでも入るとは限りません。入っているかは `/context` や `/doctor` で確かめられます。確実に通すには、明示の `/delegate` を使います。修正後は同じ条件で、3 回とも `/delegate` から始めました（stub の Mail を使った少数回の比較で、全セッションでの保証ではありません）。tmux の子への送信も 3 回とも `send_message` でした。組み込みの経路を設定で断る deny rule は、組み込み subagent への送信も消すので既定では入れず、[docs/launchers.md](https://github.com/gyroid-eth/orrery/blob/master/docs/launchers.md) に opt-in として書きました。

### Telemetry にも help map を付け、README と docs の索引を画面のガイド中心に作り直しました

- Telemetry の header に「HELP MAP」を置きました。cockpit の help map と同じ見た目（金の角括弧と引き出し線）で、Deck・Network・詳細パネルの主な操作に注記します。置き場所が足りない狭い窓では凡例にします。
- README（日英）を、何ができるか → 1 行の install → 画面のガイド → 退出した agent を再開する、の順に作り直しました。冒頭に Mail が流れる NETWORK の GIF、「退出した agent を再開する」に RESUME の GIF を置きました。
- docs の索引（日英）を目的別に作り、全文書を載せました。索引の漏れと存在しないリンクは検査で止まります。
- 詳細パネルの「HELP MAP」の案内を README と索引に足しました。

## 2026.10.03.1

### Mail を更新した後、前から開いていた端末からの update が止まっていました

`--mail update` で Mail を差し替えると、`env.sh` の `AGENTSTACK_MAIL_ENV` は新しい render を指します。差し替えの前に開いた端末（`env.sh` を読み込む shell）は古い render を export したままで、その端末から update（`./scripts/install.sh`、cockpit の update・setup）を実行すると `AGENTSTACK_MAIL_ENV must equal the native service env` で止まっていました。この installer が `env.sh` に書いた値と等しいときだけ許していたためです。`env.sh` の値も引き継いだ値も、この installation の render の置き場所にある render なら、自分の出力として扱って許します。`AGENTSTACK_MAIL_SERVICE_ENV` で固定した場合や、置き場所の外の path は従来どおり止まります。

## 2026.10.03

### cockpit に埋め込んだ dashboard の RESUME が何もしていませんでした

ORRERY アプリの cockpit に埋め込まれた dashboard では、RESUME（と VERIFY & RESUME）が cockpit に名前を渡すだけで、この server に再開を頼んでいませんでした。cockpit は tmux に session が現れるのを待つだけなので、retire 済み・gone・husk の agent は何も起きずに戻っていました。埋め込みでは、先に `/api/jump` を `open: false`（端末を開かない）で呼び、server が自分の状態で決めます（動いている session はそのまま、動いていなければ再開、husk なら置き換え）。成功したら cockpit に渡し、断られたら理由を表示して渡しません。画面の DECK や NETWORK の古い表示で判断しません。 `/api/jump` に `open: false` を渡したときは、Codex App の agent でも App を前面に出さず `already_running` を返します（埋め込みの cockpit は従来どおり「Codex App で動いている」と表示します。単独の dashboard の OPEN は変わりません）。埋め込みでの bulk の RESUME も `open: false` で頼みます。単独の dashboard の挙動は変わりません。

### 起動時の回復が、子の state でない file にも tmux を呼んでいました

PC の再起動の後に子を再開できる state に戻す処理（前の項目）は、`child-agents/` の JSON を 1 つずつ見て、`*.mcp.json`（proxy の設定）や正常に retire した子にも「session が生きているか」を tmux に尋ねていました（数百回）。動いていた子・再開の途中の子だけに尋ねるようにしました。state を書き換える条件は変わりません。試験の process でこの処理が本物の runtime を読み、後の試験の stub を呼んでいた点も直しました。

### Codex の hook が大きな payload で「Hook failed（exit 141）」になっていました

ORRERY の Codex App plugin の hook（`run-hook.sh`、子の Codex にも入る）は、payload を pipe で Python に渡します。Python 側が 64 KiB の上限を超えた payload や使わない payload を読み切らずに終わると、書いている側が SIGPIPE で死に、`set -o pipefail` によって hook が exit 141 で終わっていました（162nd のセミナーで、digest-paper の実行中にレビュー役の Codex に複数回）。道具の出力を含む PostToolUse の payload は数百 KB〜数 MB になります。`hook_entry.py` と session の索引の recorder は、使わない payload も最後まで読んでから終わります。recorder が読まずに終わったときに出ていた誤った `recorder_process_failed` も出なくなります。

### PC の再起動・強制終了の後に、子の Resume が拒否されていました

`/delegate` の子の state は、正常に終わったときに retire されます。PC が落ちると retire されないまま残り、dashboard の RESUME も端末の `claude --resume` も `retired_at is missing` で拒否していました（162nd のセミナー: 再起動のたびに手で retire してから戻していた）。dashboard は起動時（と 1 時間ごと）に、この machine が起動する前に書かれたまま、session も生きた lease も無い「動作中」の state と、終わらなかった再開を、再開できる state に戻します。拒否の文も「正常に終わらなかった（PC の強制終了など）」と言い、どうすれば戻るかを示します。起動の前に書かれた live-session の lease は、PID が再利用されうるので生きている印に数えません（[troubleshooting](https://github.com/gyroid-eth/orrery/blob/master/docs/telemetry-troubleshooting.md)）。

### agentstack-doctor: 動いている ORRERY Mail に足りない機能を知らせます

Mail が install より古いと、health は通り、ほかの検査もすべて通るのに、dashboard や launcher が頼る機能だけが欠けていました（2026-10-02: `register_agent` に `existing_agent_id` が無く、Claude の再開が Mail の無い会話だけになった）。doctor は動いている Mail の `tools/list` を 1 回読み、`scripts/lib/mail_required_features.json` の機能のうち欠けているものごとに `warn:` と直し方（`--update-mail`）を出します。Mail そのものは動いているので exit status は変えません。最後に `mail-features: status=<ok|missing|unknown> missing=<…> running=<commit>` を 1 行出し、setup.sh はこれを読めます。

install.sh も、この run で差し替えなかった Mail がこの checkout の build より古いと分かるとき（動いている build の commit が checkout の祖先）、結果行の前に同じ案内を出します。動いている Mail の方が新しい・どちらが新しいか分からないときは、そう出すだけで、この checkout からの更新は勧めません。欠けている機能はどの場合も知らせますが、それだけでは「この checkout から更新すれば直る」根拠にしません。案内は、足りない機能、更新の仕方（`--mail update`）、更新のリスク（止まるのは通常は数秒だが、新しい build が起動しないと数分かかりうる。子と Codex は自分で戻るが、top level の Claude Code は戻らないことがあり、Claude Code 2.1.287 の試験では 18 秒と 19 秒の停止で戻らなかった）、戻らなかったときの操作（その session で `/mcp` → orrery-mail → Reconnect）です。文は `scripts/lib/mail_update_notice.py` の 1 か所にあり、差し替えの後の案内もここから出します。cockpit の setup.sh は `install.sh --print-mail-update-advice`（読むだけ）で同じ文を出せます。 更新を承認してもらう前の画面には、リスクと戻し方だけを `scripts/lib/mail_update_notice.py risk`（引数なし・読むだけ・常に exit 0）で出せます。
### install.sh: ORRERY Mail の扱いを 3 値にし、結果を 1 行で出します

再実行で、稼働中の ORRERY Mail をどうするかを選べるようにしました。既定は従来どおり差し替えません。

- `--keep-mail`（既定）: 差し替えず、build が違えば `notice:` で示す
- `--update-mail`: 従来どおり差し替える。できなければ exit 1
- `AGENTSTACK_MAIL_UPDATE=auto`（opt-in）: `agentstack-mailctl` 管理の配置で、検証が通り、止まる時間の見込みが `AGENTSTACK_MAIL_UPDATE_OUTAGE_BUDGET`（既定 8 秒）以内のときだけ差し替える。だめなら今の build を残して exit 0

選び方は `--mail auto|update|keep` で、`--update-mail` / `--keep-mail` はその別名です。option は `AGENTSTACK_MAIL_UPDATE` より優先し、`env.sh` には記録しません。どの場合も最後に `mail-result: <installed|switched|kept|unchanged|refused|rolled-back> mode=… from=… to=… running=… outage_s=… reason=<code>` を 1 行出します（`--dry-run` では `mail-plan:`）。`install.sh --print-mail-plan` は、何をするかを `mail-plan:` の 1 行で出して終わります（読むだけ・project key 不要・常に exit 0）。差し替えや rollback の後には、止まっていた秒数と、動いている Claude Code の session で `/mcp` の接続と小さい呼び出しを確かめる手順、止まっている間に失敗した操作は繰り返す前に実行済みかを確かめること、を出します。`install-state.json` の `agent_mail.update` には mode・reason の code・止まっていた秒数も残ります。setup.sh・update.sh は、文の grep ではなくこの行を読めます。

`auto` を既定にするのは、rollback まで含めた停止時間の上限と、更新後の database で前の build が動くことの確認を入れてからです（[設計メモ](docs/agentstack-mail-update-design.md)）。

### `sonnet` が Sonnet 5.5 を起動するようになりました。別名の行き先を固定しません

「Sonnet 5.5 の子を」と頼まれた agent が `--model sonnet` を渡すと、`claude-sonnet-5` が起動していました。launcher が `opus` / `sonnet` / `haiku` / `fable` の行き先を固定値で持っていたためです（dashboard の一覧は #90 でローカルの catalog に追従していましたが、launcher の別名と warm pool の照合は固定のままでした）。いまは、この 4 つの別名と省略時の既定を、Claude Code のローカル model catalog（`~/.claude/cache/model-catalog/`）がその系統の現行として示すモデル（系統ごとに 1 つの `main` 行）に解決します。手元の Claude Code 2.1.287 が `--model sonnet` などを解決した結果とは一致しました（provider の設定や model の上書きがあると、CLI の解決は変わり得ます）。catalog が無い・読めない・系統の行が 1 つに決まらないとき、子が使う Claude Code がそのモデルに必要な版より古いときは、`dashboard/claude_models.py` の同梱の表を使います。固定の値はこの表 1 か所だけで、warm pool の照合と NEW AGENT の既定も同じ解決の結果を使います。

- どこから解決したか（catalog か同梱の表か、catalog が古いか）を、launcher は起動時に、`agentstack-doctor` は 1 行で出します
- 版つきの別名は世代を固定するためのものなので、追従しません。`sonnet-5-5` / `sonnet55` / `sonnet5.5` / `Sonnet 5.5` を足しました（`claude-sonnet-5-5`）。`sonnet-5` は引き続き `claude-sonnet-5` です。`opus-5-5`・`haiku-4-5`・`fable-5-1` も同じ形で受け付けます
- 省略時の既定は catalog の並び順の先頭ではなく、catalog が現行の Opus として指定したモデルに追従します。`AGENTSTACK_CLAUDE_MODELS` の許可リストの扱いは変わりません
- Claude Code は catalog を取得から 1 時間で古いと印を付けます。新しい catalog だけを使うと、ほとんどの起動が同梱の表に戻ってしまうので、別名の解決には古い catalog も使います。ただし古い catalog が同梱の表より古い世代を示すときは、同梱の表を使います。古い catalog は NEW AGENT の候補を増やすのには使いませんが、別名が今起動するモデルは候補に入れるので、画面の既定と launcher は一致します
- 版の確認と起動は同じ binary で行います。`hooks/claude-child-bin.sh` が子の login shell で `~/.local/bin` を先頭にして `claude` を探し、launcher はその版で別名を決め、子はその path を実行します。dashboard も起動時とモデル省略の起動の前に同じ script を実行するので、dashboard と子で PATH が違っても、既定は子の `claude` が動かせるモデルになります
- warm pool は、status がその種類の行に要求モデルの正式 ID を括弧で示し（例 `opus ready (claude-opus-5-5)`）、`claim-model <種類> <子> <正式 ID>` がそのモデルの session を不可分に claim できたときだけ使います。`claim-model` の無い pool・別のモデルで事前起動した pool は cold start、別のモデルを報告した claim は起動を中止します
- catalog は profile の中で最も新しいものを使い、今ログインしている account のものかは確かめません

### Mail なしの再開で、理由と直し方が見えるようにしました

古い（`existing_agent_id` を受け付けない）ORRERY Mail のもとでは、旧形式の state を持つ Claude は、親の有無にかかわらず会話だけで再開されます（MCP なし・hook 無効・Mail なし）。この判定は変えていません。変えたのは見え方です。これまでは理由（`mail_schema_unsupported`）が出ても、直し方は書かれていませんでした。また再開後は、Mail 側の行が retired で `program` が空になるため、走っている行に MAIL UNAVAILABLE が出ていませんでした。いまは、

- `mail_message` と新しい `mail_remedy` に、`./scripts/install.sh --update-mail --dry-run`、続けて `--update-mail` を実行し、会話だけのセッションを終えてから再開し直す手順が入ります。これはこの installer が入れた Mail に当てはまる手順で、dry-run が拒否したら止まって [Mail の更新手順](https://github.com/gyroid-eth/orrery/blob/master/docs/agentstack-mail-update.md) に従うこと、更新しなければ会話だけの再開のままであることも書きます。再開前の要約、再開の結果、端末に出る notice のどれにも出ます。会話の中の agent には、その更新を自分で実行しないよう伝えます
- 再開の button は、会話だけになる場合 `RESUME WITHOUT MAIL`（確認が要る場合は `VERIFY & RESUME WITHOUT MAIL`）と表示し、title に理由と直し方を出します
- 走っている行は、`program` が空でも、tmux の目印から MAIL UNAVAILABLE を出します。codex など、ほかの program の行は従来どおりです

credential が無い・保持期限切れの場合は dashboard から直せないので、`mail_remedy` は付きません。

### 登録のたびに、contact policy の設定が 1 回失敗していました（#51）

登録の helper は `set_contact_policy` を owner token 付きで先に呼んでいました。同梱の ORRERY Mail の `set_contact_policy` は `registration_token` を受け付けないので、この呼び出しは毎回失敗し、token なしの呼び直しで設定されていました。token なしを先に呼び、失敗したときだけ token 付きで呼び直すようにしました。owner token を求める古い Mail にも、2 回目で設定されます。

### worktree の Codex の子が「hooks need review」で止まっていました

`--worktree` で起動した Codex の子は、利用者が元の checkout で信頼した project の hook を、別の path なので信頼済みと見なされず、Codex の review の画面で止まっていました（2026-10-01 の通しで 4.5 分）。その間は hook も動いていませんでした。launcher は子の `CODEX_HOME` の設定にだけ、元の checkout の hook の信頼を worktree の path でも書き足します。Codex は hook の中身の hash で照合するので、中身が同じ hook だけが信頼されます。利用者の `~/.codex/config.toml` は変えません。dashboard からの再開でも同じです。

## 2026.10.01.1

### 計算の待ちに上限を付け、失敗した計算が重ならないようにしました（#161 のレビュー、API 世代6）

`/api/agents` と `/api/graph` で、ほかの request の計算を待つ時間が 30 秒を超えると `503`（`Retry-After: 1`、`{"error":"busy","retry":true}`）を返します。利用側が扱う新しい応答なので、`/api/version` の `api` を6にしました。共有の計算が失敗したときは、待っていた request がそれぞれ計算し直すのではなく、次の 1 回の計算をまとめて待ちます。失敗し続ける場合も、再試行の途中に新しい request が来た場合も、同時に走る計算は 1 本です。表示の鮮度は変わりません。

### codex の検査が、すぐ終わった失敗も時間切れのように表示していました（#121）

installer・`agentstack-doctor`・子の launcher が `codex --version` を確かめるとき、失敗はすべて「did not succeed within 10s」と表示していました。0.04 秒でエラー終了した場合（PATH の node が Codex を入れた版と違うなど）も、時間切れのように読めました。いまは、時間切れなら `did not finish within Ns and was stopped`、エラー終了なら `exited with status N after Ns:` に続けて stderr の先頭 1 行を表示します。

### vault の外の Claude の子が、渡したタスクを断っていました

launcher はタスクを入力欄に貼り付けていたため、Claude Code はそれを `<pasted_content>` として扱っていました。vault の外の Sonnet 5 の子は、文面によらず断りました（2026-10-01 の測定で 6 回中 6 回）。Claude の子には、タスクを `claude [prompt]` の引数（利用者の最初の発言）で渡し、同じ起動コマンドの `--append-system-prompt` で、誰がこの session を起動したかを運用者の設定として伝えるようにしました。同じ条件で 3 回中 3 回実行しました。

launcher は、子の最初の turn が親への報告で終わったかを transcript で確かめます。文章だけで終わった、tool を呼んだが報告せずに終わった、既定 180 秒（`AGENTSTACK_CHILD_START_WAIT_SECONDS`）の間に応答が無い、のいずれかなら、親に `[launcher]` で始まる Mail を送ります。180 秒の時点でまだ考えている子は分けて知らせ、後で始めたらもう 1 通送ります。子が黙って止まることはなくなりました。1 引数に収まらない長いタスクは、子だけが読める file 経由で渡します。

報告の道具は ORRERY Mail の `send_message` と名前で書くようにしました（Claude Code の SendMessage で報告する子がいたため）。モデルが変わったときに回す `scripts/canary-embed-task.sh` を足しました。

### 製品が起動する Codex で、起動時の更新案内を出さないようにしました（#60）

Codex の起動時の更新案内は、既定の選択が `npm install -g @openai/codex` です。無人の child では断る人がいません。以前の launcher は案内の Enter を sign-in と取り違えて押しており、更新の途中で child を止めると、機体の `codex` が旧版も新版も使えない状態で残りました。Enter の取り違えはすでに直っています（trust 画面だけを全体の配置で見分ける）。今回、child・dashboard の再開・`agent-start-codex`・Windows の launcher の全部で `-c check_for_update_on_startup=false` を付け、案内そのものが出ないようにしました。Codex の更新は利用者が行ってください。また、起動に失敗した child を片付けるとき（launcher の 2 つの経路と dashboard の spawn）、画面に `Updating Codex via` が出ていれば session を止めずに残し、そのことを知らせます。

### 子に渡す道具を起動時に選べるようにしました（API 世代7）

`/delegate` と `spawn_child.sh` に `--base default|mail-only` と `--tools`（`browser[:<deviceId>]`・`screen[:read|:operate]`・`screen:<read|operate>:<server>`・`mcp:<server>`）を、`POST /api/spawn` に `base` と `tools` を足しました。利用者が頼る field を足したため `/api/version` の `api` を7にしました。`--base` も `--tools` も指定しない（道具の選択がない）起動は、コマンドも引数も従来と同じです。

- `mail-only` の child には ORRERY Mail と選んだものだけを渡します。Claude はブラウザを選ばなければ `--no-chrome` も付け、Codex は `orrery-only` と同じ無効化の後で選んだ server だけを有効にします
- 選んだ server は Claude では利用者の定義を strict の設定に写し、Codex では子の `config.toml` で有効にします。承認は child の起動の中だけで、分類表で分かる tool ごとに渡し、server 全体は承認しません。利用者の設定ファイルと全体の承認方針は変えません
- 分類表（今は Windows-MCP 0.8.6）は tool を「読む」「画面を操作する」「画面ではない」に分けます。`screen:read` は読む tool だけを、`screen:operate` は画面の tool だけを公開・承認し、PowerShell・Registry・FileSystem などは `mcp:<server>:all` を別に指定したときだけ承認します。表に無い版では tool を承認しないので、resume の前に server の版が上がっても承認は広がりません
- dashboard の resume の見込み（`resume_capability`）も、道具の選択を戻せるかを見ます。戻せなければ `config_unrestorable` です
- 選択のある child は、指定どおりにできなければ起動しません。Mail の proxy が無い、server を写せない（見つからない・`env` や `headers` を持つ・コマンドが絶対パスでない）、Mac で computer use が有効な project での `mail-only`、などです。選択の無い child の fallback は従来どおりです
- WSL で画面の server を選ぶと、Windows のセッション0（ssh から起動した WSL。画面を取れない）を検出して警告します
- 選択は Claude では会話に結び付いた起動の記録（version 3）に、Codex では `child-agents/<name>.tools.json` に残し、resume は同じ設定を作り直すか、できなければ止めます。Claude child の MCP 設定は、launcher と dashboard の resume が同じ `hooks/child_tools.py` で作るようになりました

これは child への方針であって、技術的な隔離ではありません。動いている child への追加、resume での変更、roster・DECK の表示、NEW AGENT の欄はまだありません（[子に渡す道具を選ぶ](https://github.com/gyroid-eth/orrery/blob/master/docs/delegation.md#子に渡す道具を選ぶ--base----tools)）。

### 並行の hook と bridge の起動で、時間しだいで重複・拒否が起きていました（#55・#122）

Mail に届かないときの警告は、session ごとに 10 分に 1 回だけ出す設計でしたが、10 分の枠を `date +%s` から決めて `mkdir` で取っていたため、並行に走る hook の時計が枠の境目をまたぐと 2 つの枠を取り、同じ警告が 2 回出ました。session と状態ごとに 1 つの記録を `flock` の下で読み書きし、前回の報告から 600 秒経つまで出さないようにしました（#55）。

Codex App の bridge は、Unix socket を正式なパスに bind してから権限を変え、listen していました。その間に接続した hook は拒否され、socket が既定の権限のまま見える瞬間もありました。短い一時の名前で bind・権限の設定・listen を済ませてから、正式なパスに rename して公開します（#122）。同じ issue のもう 1 つ（lock を待つ時間の検査）はテストの前提の誤りで、子の起動からではなく、子が記録を始めてから数えるように直しました。

### テストがこの Mac の launchd に job を残していました

installer を走らせるテストの後片付けは dashboard の job だけを外していたため、同じ install が読み込んだ Mail の autostart と watcher が launchd に残り、消えた一時ディレクトリを指して再起動を繰り返しました（exit 78/127）。後片付けは、test 用の prefix の下にあり、plist か program がそのテストの HOME の中にある job を全部外します。それ以外の prefix（本物の `org.agentstack` を含む）は launchctl を呼ぶ前に拒否し、同じ prefix で並行して走る他のテストの job には触れません。

## 2026.10.01

### Claude の access token が更新されると、USAGE が dashboard を再起動するまで止まっていました（#53）

Claude Code が定期的に access token を更新すると、同じ account なのに Claude の quota が `account_identity_changed` になり、cockpit の USAGE は最後の値のまま数時間止まることがありました。account が変わったかどうかは、token ではなく Claude Code が記録した account（`~/.claude.json` の `oauthAccount` の account と organization）で判断するようにしました。記録が読めない場合（`CLAUDE_CODE_OAUTH_TOKEN` を使う場合を含む）は従来どおり token で判断します。記録が読めず token だけで判断した場合（`credential_changed_unverified`。多くは token の更新）は、前の値は消したうえで、その後に status line が観測した値を表示します。記録で account が変わったと分かった場合は、新しい account の値が届くまで status line の値も出しません（前の account で動いている session が書いた値が混ざるため）。`~/.claude.json` は版（mtime と大きさ）ごとに 1 回だけ読み、16 MB を超えるときは読まずに token で判断します。account の取得に失敗するたびに、理由・失敗の種類・次に取りに行くまでの秒数を dashboard の log に 1 行出します（token は出しません）。

### cockpit を開いていると、dashboard が CPU を数コア使っていました

ORRERY cockpit は `/api/graph?all=1&spawn_only=1` を 6 秒ごとに呼びます。dashboard はそのたびに全 agent（約 2,000 行）の resume の可否を計算して捨て、行ごとに SQLite を開き直していました（1 回あたり約 3,000 回）。複数の poll が重なると 1 本が 10 秒を超え、cockpit の timeout で取り直しが積み上がっていました。

- `spawn_only` は親子の線だけを返し、行ごとの計算をしません。返す内容は以前と同じです
- graph と agents の 1 回の計算では、Mail の登録を 1 回の問い合わせで読みます
- 同じ graph / agents の計算は同時に 1 本だけにします。計算中に来た問い合わせは、その計算が終わった直後に始まる次の 1 回の結果を、ほかの問い合わせとまとめて受け取ります。どの問い合わせも自分が来た後に始まった計算の結果を受け取り、結果は時間で使い回さないので、表示が以前より古くなることはありません

2,000 行での計測: `spawn_only` 1 回 0.94 秒 → 0.01 秒、`all=1` 0.83 秒 → 0.21 秒、`/api/agents?days=all` 1.08 秒 → 0.20 秒。4 本同時の `spawn_only` は最長 3.65 秒・CPU 7.9 秒 → 0.01 秒未満。API と表示の内容は変わりません。

### 入れ直しで、前回変えた設定が既定値に戻っていました（#137）

`git pull && ./scripts/install.sh` を環境変数のない端末で実行すると、port・label prefix・terminal・MCP URL・service の `PATH`・Python・ORRERY Mail の state root（DB の場所）・`LANG` / `MURMUR` / `DELIVERABLE_ROOTS`・`AGENTSTACK_VAULT` などが既定値に戻り、dashboard が別の port・別の launchd label で登録し直されていました。installer はすべての設定を「明示した値（option・環境変数）> 前回の `env.sh` > 既定値」の順で決めるようにしました。`AGENTSTACK_VAULT` は明示しても env.sh・service に空で書かれていたので、明示した値も届くようにしました。`AGENTSTACK_MANAGED_AGENTS_FILE`・dashboard の log と再起動の設定・Mail の management socket も引き継ぎます。引き継ぐのは選んだ値だけです（`env.sh` に `AGENTSTACK_CHOSEN_SETTINGS` として記録します）。書き出された既定値は固定されず、次の版で既定値が変われば新しい既定値になります。1 つだけ既定値に戻すには空の値を明示し（`AGENTSTACK_VAULT=`、`--codex-add-dirs ""`）、まとめて戻すには `--reset-settings`（`AGENTSTACK_RESET_SETTINGS=1`）を使います。project key・protected roots・Mail の state / service root と management socket・label prefix・Mail の launchd label・MCP URL は、データの置き場所とそこで動く service の名前なので reset でも引き継ぎます（reset で戻すと、前の Mail が残ったまま同じ DB に 2 つ目の Mail が立ちえました）。`env.sh` と同じ値の環境変数（`env.sh` を読み込んだ shell や cockpit の更新 script から来たもの）は新しい選択として扱いません。`AGENTSTACK_CLAUDE_JSON` は試験用の差し替え口なので引き継ぎません。dashboard の plist に入れる値はすべて XML として escape し、`&` や `"` を含む path（vault など）でも plist が壊れないようにしました。前回記録した Python が無くなっていた場合は通知して探し直します。dry-run の冒頭に port・label prefix・terminal・MCP URL を表示します。

### launcher が、明示した project key を install 時の値で上書きしていました（#33）

`agent-start`・`agent-start-codex`・`agent-start-gemini` が起動の途中で `env.sh` を source し、起動前に設定した `AGENTSTACK_PROJECT_KEY` などを install 時の値に戻していました。起動前に設定された値は `env.sh` より優先し、明示した project key に合わせて protected roots も決めます。明示しなければ従来どおり `env.sh` の値を使います。

この順序は `hooks/project-context.sh`（`AGENTSTACK_INHERITED_SETTINGS`）の 1 か所で定義し、installer と launcher の両方が使います。`env.sh` を shell の起動時に読み込んでいる場合、その shell の値は明示した値として扱われるため、入れ直した後は新しい shell を開いてください。

### installer が稼働中の ORRERY Mail を新しい build に差し替えられるようになりました

これまで `install.sh` の再実行は稼働中の Mail を採用し、build には触れませんでした。そのため Mail 側の変更（2026.09.30.4 の `register_agent(existing_agent_id=…)` など）は普通の update では届かず、以前の版の Claude の子は会話だけの resume になっていました。

`./scripts/install.sh --update-mail` は次の順で差し替えます。まず稼働中の Mail を止めずに、新しい build の用意、scratch port で database の snapshot に対する検証、database の backup を済ませます。そのうえで切り替え、新しい build が共有 database で応答しなければ前の build を起動し直します。`env.sh`・autostart・`install-state.json` は、実際に動いている方の build で書きます。差し替えなかったときと戻したときは、終了 status 1 で知らせます。途中で Ctrl-C などで止めた場合も、検証用の snapshot と server を残さず、Mail は前の build か新しい build のどちらかで `env.sh` と一致した状態で終わります。稼働中の接続・token・enrollment の pin・database は失いません。systemd の timer（WSL2 など）でも同じです。`--update-mail` を付けない再実行は、これまでどおり稼働中の build を使い続けます。build が違うときは `notice:` でそれを示します。手順と影響は [docs/agentstack-mail-update.md](https://github.com/gyroid-eth/orrery/blob/master/docs/agentstack-mail-update.md#--update-mail-による差し替え) を参照してください。

### resume すると whois の model が claude-code に変わっていました（#144）

resume した Claude の SessionStart hook は shell から再登録しますが、model を受け取っていなかったため、登録済みの model（例: `opus-5.5`）を `claude-code`、または tmux server の環境に残った別の agent の model で上書きしていました。resume は登録済みの model（無ければ `claude-code`）をその session の `CLAUDE_CHILD_MODEL` として渡し、SessionStart の再登録はこれを `AGENTSTACK_CLAUDE_MODEL` より優先します。

### resume の前に、Mail まで戻るのか会話だけなのかが分かるようにしました（#145、API 世代5）

`resume_capability: ready` は会話だけの resume でも出るため、resume した体が Mail を使えるかは `/api/jump` を実行した後の応答でしか分かりませんでした。`/api/agents` / `/api/graph` の resume できる Claude row（`ready` / `verification_required`）に `resume_mode` を追加し、`mail`（owner を認証して unretire する。できなければ起動しない）か `conversation_only`（Mail に触れない。`mail_reason` 付き）かを resume の前に出します。`/api/jump` も Mail まで戻した場合に `resume_mode: mail` を返します。`resume_capability` の code と意味は変えていません。利用側が頼る field を足したため `/api/version` の `api` を5にしました。

### token だけの Claude を resume して exit すると、Mail の row が active のまま残っていました（#143）

子の state が無く owner token だけを持つ Claude を resume すると、resume は Mail の row を unretire しますが、exit の後に retired へ戻す処理がありませんでした（子の state を持つ体だけが cleanup で戻っていました）。resume の前に retired だった体は、CLI が正常に終了した後に同じ token で再 retire します。reservation の解放は SessionEnd hook に任せ、同じ identity が別の tmux pane や端末の session で生きている間は retire もしません。token は削除せず次の resume に残します。元から active だった体は retire しません。

対になる側として、端末から `claude --resume` で開き直した体も（`/clear` や compaction では、動いている間に意図して retire した状態を戻しません）、SessionStart が保存した owner credential で本人を確かめ、retained（保持期間内）の子か token だけの体なら unretire します（これまでは dashboard の resume だけが unretire していました）。旧形式・期限切れ・purge 済みは retired のままです。

### session binding の receipt が無い環境で、長い応答の Codex の子の起動が約 90 秒待っていました（#118）

receipt が無い環境（WSL など）では、launcher は Codex の画面を見て、最初の task が始まったことが分かった時点で待つのをやめます。手掛かりは実行中の表示と、task の末尾の後に続く応答です。ところが長い応答では、実行中の表示は約 2 秒、task の末尾は数秒しか画面に出ません。3 秒ごとの確認が両方を逃すと、上限の 90 秒まで待っていました。Codex 0.158 は、task が画面の外に出たあと、その 1 行目を `…` で切って画面の 1 行目に固定表示します。この行がこの task の 1 行目（16 文字以上）と一致し、入力欄が空になっていれば、応答が出ていると判断します。task の末尾が折り返しで 2 行に分かれていても見つけます。WSL で 1 秒ごとに採った実画面で、どの位相から確認を始めても 3〜6 秒で終わることを確かめました（以前は最長 90 秒）。この判定は待ちを終えるためだけに使い、キーは送りません。task が始まった証拠にもしません。

### 以前の版の Claude の子を、同じ名前で起動し直せるようになりました（WSL2 の報告の問題 3）

`spawn_child.sh --pre-registered` は、以前の版の 3 項目の state を「child state belongs to another registration」で拒否し、preregister のやり直しを勧めていました。やり直すと別の名前が登録され、同じ役割の体が二重になりました。旧 state を見つけたら、whois で得た ID で `register_agent(existing_agent_id=…)` を呼び、保存済みの credential を照合します。照合できたときだけ 5 項目の state に移して起動します。照合できなければ state と token を変えずに止め、dashboard の再開を案内します。

### 子の lineage に親を示すようになりました（WSL2 の報告の問題 4）

launcher が子に渡す proxy（direct binding）は親を知らず、`runtime_status` の lineage は常に root でした。`PARENT_AGENT` 付きの Codex の子は、正本の親と食い違うとして起動処理を止めていました。proxy は `AGENTSTACK_PROXY_PARENT_AGENT` を受け、lineage を `kind: child`・`parent_agent: <親>` にします。親を反映できない組み合わせは、CLI の起動前に止めます。

### 子の proxy が、schema に無い引数で落ちていました（WSL2 の報告の問題 2）

direct binding の proxy は、モデルが付けた `sender_name` などで `TypeError` になっていました。binding と一致する値は捨て、食い違う値は理由を返して拒否します。モデルが渡した token は Mail へ送りません。schema に無い引数は、受け付ける引数の一覧つきで拒否します。direct binding の `runtime_status` は `bound` を返します。

### retire された子を起動し直すと、retired のまま動いていました（#153）

`--pre-registered` で以前に動いた子を起動するとき、起動前に Mail の `retired_at` を確かめます。retired なら子自身の token で `unretire_agent` を呼び、active に戻ったことを確かめてから起動します。戻せなければ起動しません。起動に失敗したら retire し直します。

## 2026.09.30.4

### 以前の版で作った Claude child が resume できなくなっていました（#140）

2026.09.30.3 が旧3項目形式の state を `identity_mismatch` と拒否していた回帰を修正しました。既存の正式 Claude 登録・owner と private token を検証し、明示 resume の token 認証が成功した後だけ同じ identity を新形式へ移行します。表示 GET は移行しません。保持期限は認証移行時点から設定日数（既定30日）、設定0では移行を拒否します。認証・起動の失敗では旧 material と元の Mail / husk を保持し、世代付き undo で古い rollback が新しい試行を消すのを防ぎます。会話だけの再開と Mail 不可の表示 field を追加したため API 世代は4です。

bundled Mail の `register_agent` に既存 owner だけを認証する optional `existing_agent_id` を追加しました。旧形式の移行はこのガードを必須とし、古い Mail では登録を代用せず、会話だけ再開します。Mail まで復帰するには dashboard と bundled Mail を一緒に更新・再起動してください。通常の登録と名前生成の動作は変えません。

旧形式の子を exit した際に cleanup が state と token を削除する回帰も修正しました。private な旧3項目 state と一致する token を元のまま保持し、明示 resume で認証して移行します。旧 material の検証エラーでは削除に進まず、保持設定0だけは従来の opt-out に従います。

通常の更新が稼働中の古い Mail を採用する環境でも、以前できていた Claude の会話 resume を戻しました。実 token 欠落・検証済み期限切れ・schema で確認した旧 Mail では、Mail を遮断して会話だけ再開し、応答・DECK・NETWORK・端末に Mail 不可と固定 reason を表示します。既存 material の安全性と identity/pending を先に検査し、認証拒否・不一致・unsafe・破損・明示 purge・schema 取得失敗は拒否します。対応した Mail では認証付きの完全な復帰を維持します。追加 field のため API 世代を4へ上げ、既存 `ok` / `action` / `detail` / `resume_capability` は保持します。

## 2026.09.30.3

### resume も子の窓の自動表示設定に従います（#138、API 世代3）

`AGENTSTACK_AUTO_OPEN_CHILD=0` の Claude / Codex resume は detached tmux で実行し、OS の窓を開きません。未設定 / `1` は従来どおりです。`POST /api/jump` に boolean `open` を明示すると設定より優先します。後から Open tmux や cockpit で開けます。この利用側 field を追加したため `/api/version` の `api` を3にしました。

### Claude の resume 後に Mail を送受信できるようにしました（#135・#136）

正常終了した Claude の子も、Codex と同じく再開用 state と owner credential を既定30日、0600で保持します。dashboard の Claude resume は保存済みの正式 ID と credential を検証し、子専用 Mail proxy config を再生成、同じ identity の再登録・unretire を完了してから起動します。top-level も既存 token で復帰します。credential 欠落、期限切れ、purge、認証や unretire の失敗では起動しません。incoming receipt の provider 不一致や metadata 不備を保存前に拒否し、起動失敗でも既存 credential を保持します。undo は起動ごとの nonce で照合し、purge 後の再試行を旧 launcher の cleanup が消しません。Claude の起動準備が失敗した場合は元の husk と Mail の状態を戻し、元から active だった identity を retire しません。Codex の top-level resume で unretire を飛ばしていた箇所も直しました。履歴は保持・purge の対象外です。

## 2026.09.30.2

### Codex を子としてしか使わない環境で、正常終了した子の会話の記録が消えていました（#133）

子の Codex home は、利用者の `~/.codex` にある項目だけを link で映します。Codex を直接起動したことが無い環境（新しく入れた WSL など）では `sessions/`・`history.jsonl`・`session_index.jsonl` が無く、子は会話の記録を自分の home の中に書き、正常終了の片付けで home ごと消していました。そのため、きちんと終わった子ほど resume できませんでした。子の home を作る前に、この 3 つを利用者の Codex home に用意してから link します。既にあるものは開かずにそのまま残し、欠けたものだけを作ります（読み取り専用の履歴でも子を起動できます）。片付けで実体の記録を消す前には警告を出します。

### `/api/spawn` の `dry_run` を実装し、知らない指定を拒否するようにしました（#132）

これまで `/api/spawn` は `dry_run` を処理せず、知らない指定を黙って捨てて、本当に agent を登録・起動していました。`"dry_run": true` を付けると、登録・予約・Mail・tmux・起動・一時ファイルの作成を一切行わず、組み立てた起動の内容（argv と解決した provider・model・effort・dir）だけを返します。Codex の版を確かめる読み取り専用の `--version` だけは走ります。知らない指定は 400 で拒否します。cockpit の NEW AGENT が送る指定はすべて受け付けます。

### `/api/version` の `api` を 2 にし、利用者との互換の世代として運用し始めました（#134）

ORRERY cockpit は、orrery-telemetry が必要な版かどうかを、日付ではなく `api` で判定します。`api` は、利用者が頼る endpoint や field を足す・意味を変えるときだけ上げます（[docs/api.md](docs/api.md#get-apiversion)）。これより前の版は、中身にかかわらずどれも 1 を返していたので、この版で 2 にしました。`agentstack-doctor` と Windows の確認は、`api` が 1 以上であれば ORRERY Telemetry と認めます（世代は問いません）。

## 2026.09.30.1

### Codex の既定と「sol」を GPT-6.1 Sol にしました（#128）

NEW AGENT と `/delegate` の Codex の既定、別名 `sol` を `gpt-6.1-sol` にしました。GPT-6.1 Sol は Codex CLI 0.159.0 以上でしか使えないので、使えるかどうかは、実際に子を起動する Codex CLI（`AGENTSTACK_CODEX_BIN`、子と同じ login shell と PATH で解決）の版で決めます。`~/.codex/models_cache.json` は最後に一覧を取った Codex の版で上書きされ、古い Codex の session が残っていると数分ごとに 6.1 の有無が入れ替わるので、この一覧には頼りません。CLI が古い環境では既定を `gpt-6-sol` に戻し、`agentstack-doctor` が Codex CLI の更新を促します。dashboard の API と `/delegate` は、選んだ CLI と正式なモデル ID を組で固定して起動に渡します。Gemini や Claude の起動では Codex CLI を起動しません。`python3 ~/.agentstack/dashboard/codex_models.py resolve sol` で、選ばれるモデル・CLI・版・判断の理由を確かめられます。

### Codex の子の resume が必ず失敗し、失敗すると resume できなくなっていました（#127）

telemetry の deck から Codex の子を resume すると、tmux の session が 1 秒ほどで消え、cockpit にも出ませんでした。resume の起動処理が program を `codex` と書いて照合し、子の記録（receipt）の `codex-cli` と一致しなかったためです。さらに、拒否の前に登録をやり直していたので、一度失敗するとその子は二度と resume できなくなっていました。照合は、照らし合わせた元の receipt の表記を基準にし、書き込まずに照合してから再登録するようにしました。resume して何も入力せずに閉じても、次の resume はできるままです。

### docs

- 「Obsidian と一緒に使う」のページを足しました（`docs/obsidian.md`、#119）
- README 冒頭の GIF を今の画面で撮り直しました（#124）。紹介動画「Orrery」への案内を足し、英語の README は英語版を指します（#126・#130）

## 2026.09.30

### WSL で、Codex の子の起動の確定に毎回約90秒かかっていました（#117・#120）

Codex の子は、task が始まったことを Codex の記録（receipt）で確かめてから起動を確定します。WSL では Codex の連携（lifecycle hooks）が入っていないことが多く、receipt が無いので、launcher が上限の90秒まで見張ってから「確認できない」と確定していました。子は動いていましたが、spawn の完了と次の操作がその間待たされました。

- **連携を入れれば約7秒になります（根本の対処）。** `scripts/install-codex-app-integration.sh` が WSL でも動くようにしました。これまでは PATH の先頭にある Windows 側の `codex`（`/mnt/c/...`）を拾っていたので、core の installer と同じ規則（WSL では `/mnt` 配下を除き、`--version` に答えるものだけ）で選びます。macOS 以外では launchd の service を作らない `--no-service` が既定です。入れた後に Codex で一度 `/hooks` を開き、AgentStack の hooks を承認してください。手順と画面は [docs/codex-app.md](https://github.com/gyroid-eth/orrery/blob/master/docs/codex-app.md) にあります。承認の後、長い task でも起動の確定は約7秒でした（実機で 7.1〜7.3 秒）
- **連携が無い環境でも、短い task は早く確定します。** receipt が無いとき、子の画面に Codex の実行中の表示か応答の表示が出たら、そこで確定します（93秒 → 約10秒）。長い応答の途中で task の文面が画面の外に出ると、これまでどおり90秒待つことがあります（#118 で追跡中）

### WSL で窓を閉じたときの説明を、実測に合わせました（#116）

docs は「Windows Terminal を閉じると WSL が止まり、agent も止まる」と説明していましたが、これは ssh から起こした場合だけでした。デスクトップ（Windows Terminal など）から起こした tmux や dashboard は、窓を閉じても動き続けます。止めるには `wsl --shutdown` を使いますが、これはすべての distro を止めるので、その範囲も書き添えました。

## 2026.09.29

### Claude の子が、利用者向けの質問画面に答えずに60秒待って失敗していました（#110）

Claude の子の起動直後に、1回限りの質問（「Claude in Chrome extension detected」など）が出ると、準備完了の判定がこの画面を認識できず、何も押さないまま60秒待って失敗していました。この答えは利用者の今後の既定になりうるので、launcher は答えません。質問画面を検出したらキーを送らずにすぐ止め、「通常の端末で `claude` を一度開いて答えてから、もう一度起動してください」と案内し、失敗の時点の画面を記録に残します。trust の画面は、いま選ばれている選択肢を画面の構造から読み、trust のときだけキーを送ります。

### bound proxy の親が /delegate を断っていました。古い managed block も検出します（#113）

dashboard から起動した Codex の親が、自分の接続（bound proxy）に `register_agent` などの道具が無いことを理由に、`/delegate` を断っていました。子の登録は shell の helper（`agentstack-preregister-child`）が別の identity として行うので、親の接続にそれらが無いのは正常です。delegate の skill、managed block、起動の案内をそのように書き直しました。あわせて、`~/.codex/AGENTS.md` や project の `CLAUDE.md` に古い managed block が残っていると、doctor と installer が知らせ、更新のコマンドを示すようにしました（これまでは block があるだけで `ok` でした）。

### dashboard の肖像の来歴を、実際のとおりに記録しました（#114）

dashboard の肖像（`portraits_64`・`portraits_pixel`）は、作者が画像生成で文章だけから作ったドット絵です。Wikimedia Commons の写真ではありません。これまでの記録は Commons の写真だと説明していたので、`docs/third-party.md` と各 manifest、公開デモの説明を実際のとおりに直しました。画像そのものは変えていません。ドット絵は repo と同じ条件で配布します。

### WSL で、agent が起動した Codex の子が Windows の codex を使って即終了していました

dashboard から起動した agent が `/delegate` で Codex の子を作ると、spawn_child.sh が PATH の先頭にある Windows の `codex`（`/mnt/c/.../npm/codex`）を選び、`Missing optional dependency @openai/codex-linux-x64` で数秒で終わっていました。agent の shell には `AGENTSTACK_CODEX_BIN` が無く、PATH の検索に頼っていたためです。spawn_child.sh は、環境の `AGENTSTACK_CODEX_BIN`、次に installer が `~/.agentstack/env.sh` に保存した値（1行だけ読み、実行はしません）、最後に検索の順で探し、installer と同じ規則（WSL では `/mnt` 配下を除く、`--version` に答えるものだけ）で使えるものを選びます。使えない候補は理由を表示して飛ばし、見つからなければ試したものと理由を示して止まります。

### Linux（WSL）で ORRERY Mail の通知が最大30秒遅れていました

Linux の fswatch（inotify）は、新しくできたフォルダの watch を後から足すため、その前に書かれた signal を通知しません。受信者のフォルダは配送のたびに消えて次の1通で作り直されるので、WSL ではほとんどの通知が30秒ごとの回復 scan を待っていました。Linux では回復 scan を2秒にしました（macOS は30秒のまま。`AGENTSTACK_MAIL_WATCHER_SCAN_INTERVAL` で変えられます）。同じ message の再試行間隔は30秒のままです。あわせて、配送の lease を取った直後にもう一度配送済みかを確かめ、前の配送と入れ違いで同じ通知が二重に送られる隙間をふさぎました。また、書きかけで JSON として読めない signal を、件名なしの通知として送って消していたのをやめ、次の scan で読み直すようにしました。

### Codex の子の最初の task を、起動引数で渡すようにしました

Codex の子の最初の task を、画面に貼り付けて送信する代わりに、Codex の公式の `[PROMPT]` 引数（`codex -- "<task>"`）で渡します。WSL で、Codex 0.158 の子が8回に1回、貼り付けた task で turn を始めないまま待っていました。Codex 0.158 は起動途中にも入力欄を描き、確認画面の前に入力を捨てる処理を持つため、貼り付けと画面の切り替わりの競争が最も有力な仮説です（原因は断定できていません）。そこで task を端末経由で渡すこと自体をやめました。task は 0600 のファイルを通して子の shell が読み、1つの引数として渡すので、shell のコマンドとして解釈されることはありません。task が始まったかは、画面の文字ではなく、この起動の Codex の記録（rollout）で確かめます。これは Codex の history binding（任意）が receipt を残した場合だけで、無い環境では最大90秒見張ったあと「確認できない」と残して子はそのままにします（失敗ではなく、再送もしません。その間 spawn の確定は待たされます）。見張りのあいだ launcher がキーを送るのは、実画面で確かめた形の trust 画面だけで、会話の中に出てきた同じ文言や、形を確かめていない model・sign-in の画面には応じません。Claude の子と resume は変わりません。

### WSL で Codex の子が起動直後に終わっていました

WSL の PATH には Windows の PATH（`/mnt/c/...`）が混ざるため、installer が Windows 側の npm の `codex` を選び、`AGENTSTACK_CODEX_BIN` に保存していました。これは Ubuntu の node では `Missing optional dependency @openai/codex-linux-x64` で即座に終わり、NEW AGENT の Codex の子がすべて、指示が届く前に終わっていました。installer は、WSL では `/mnt/<drive>/` 配下の `codex` を候補から外し、どの候補も `--version` に短い時間で答えるものだけを使うようにしました。PATH に無い `~/.npm-global/bin` なども探します。以前の install で保存された値が使えなければ選び直し、`--codex-bin` で明示した値が使えなければ理由を示して止まります。`agentstack-doctor` も、使われる `codex` が動かないときは `ok` ではなく `warn` と直し方を出し、0.157 より古い Codex CLI には更新を促す note を出します（0.153.4 では ChatGPT アカウントで GPT-6 系のモデルが拒否されました）。`--version` の確認は、応答しない候補を TERM のあと KILL してでも時間内に打ち切ります。

### Codex の新しい trust 画面で、指示が送られずに止まっていました

Codex 0.153〜0.157 の trust 画面（「Trust this folder?」「1. Trust and continue / 2. Quit」）を trust 画面と見分けられず、入力できる状態と誤認して、指示を貼ったまま送らずに止まっていました。新旧どちらの文言も trust 画面として扱い、新しい画面では「Trust and continue」が選ばれているときだけ Enter で受けます。「Quit」が選ばれていれば一度上に移して確かめ、移らなければ Enter を押しません。ラベルが折り返された画面や、読み取れなかった画面でも Enter を押さず、Enter を無条件に押すのは旧い画面と確かめられたときだけです。

## 2026.09.27

### Claude の子が、利用者向けの質問画面に答えずに止まるようにしました

Claude Code が「Claude in Chrome extension detected」とブラウザ操作の既定を尋ねる画面では、launcher はキーを押さずにすぐ止まり、「通常の `claude` で自分で答えるか `/chrome` で決めてから、もう一度起動する」よう案内します。答えが利用者の今後の既定になる可能性があるためです。これまでは何も押さずに 60 秒待ってから、理由を示さずに失敗していました。未知の選択画面は 10 秒で止めます。失敗時の画面（空行を除いた最大 40 行）を `spawn_incidents.log` にも残し、待機中は 10 秒ごとに経過を出します。pre-registered と legacy の両方の起動経路が、同じ待機処理を使うようにしました。

### bound proxy の親でも /delegate できるように説明を直し、古い managed block を doctor が見つけるようにしました

WSL で、bound proxy の Codex の親が「proxy に register_agent などが無い」ことを理由に /delegate を止めていました。子の登録は shell の `agentstack-preregister-child` が別の identity として行うので、親の proxy にそれらのツールが無いのは正常です。delegate skill と managed block（Codex / Claude）で、「自分の再登録の禁止」と「子の事前登録」を分けて書きました。standalone の起動 prompt にも「登録済み。自分を再登録せず、起動の儀式として inbox を読まない。子を起動するのは可」と明記しました。

`agentstack-codex-setup --check` / `agentstack-claude-setup --check` を追加しました。marker 間の文面を、インストール済みの template と比べます。doctor と installer の最後が同じ検査を使います。これまでの doctor は開始 marker があるだけで `ok` を出していたため、WSL に残っていた古い block（proxy の経路を導入する前の版）も `ok` と表示していました。一致しない場合は、更新コマンドを表示します。

### Claude の子に Claude in Chrome（ブラウザ操作）を明示して渡せるようにしました

`spawn_child.sh --claude-chrome` / `--claude-chrome-device <deviceId>`、`/delegate` の同名フラグ、NEW AGENT の「Explicitly enable Claude in Chrome」で、Claude の子を `--chrome` 付きで起動します。指定しない子の起動コマンドは従来と同じ（inherit）で、Chrome を使えるかは利用者の Claude 設定で決まります。deviceId は子への選択ポリシーで、技術的な隔離ではありません。子は `list_connected_browsers` で接続を確かめて `select_browser` が成功してから自分のタブで操作し、見つからないときは止まって報告します。指定した子は warm pool を使わず cold start します。保証する範囲は新規の cold 起動です。dashboard からの resume は補助機能で、その会話（session ID）の記録があれば `--chrome` とブラウザの選び方を復元し、記録が壊れていれば止めます。記録が無ければ従来どおり再開します（指定したブラウザの復元は保証しません）。公式 docs では WSL は非対応です。Claude Code 2.1.283 のアカウント接続で WSL から Windows のブラウザを操作できたことを 1 台で確認しています。詳細は [docs/delegation.md](https://github.com/gyroid-eth/orrery/blob/master/docs/delegation.md#claude-child-とブラウザ操作claude-in-chrome)。

### NEW AGENT の Codex でも、旧世代のモデルを「more models」に畳みます

Claude と同じく、Codex の `gpt-5.6-sol`・`gpt-5.6-luna`・`gpt-5.5` を NEW AGENT の「more models」の中に移しました。`gpt-6-astra`・`gpt-6-sol`・`gpt-6-luna`・`gpt-5.6-terra` は前面のままです。どれを畳むかは同梱の表で決め、番号の大小では決めません。既定のモデルは畳みません。期限内のローカル catalog が隠しているモデル（`visibility` が `list` 以外）は、同梱の候補に入っていても一覧から外し、畳む対象にも入れません（launcher の既定 `gpt-6-sol` だけは残します）。`AGENTSTACK_CODEX_MODELS` で許可リストを明示している場合は畳みません。`/api/spawn-names` の Codex provider は `overflow_models` を返します。

### Codex の子が起動した Codex の子（孫）でも、ローカルのモデル一覧を読めるようにしました

孫の `CODEX_HOME` の `models_cache.json` は「孫→子→元」と symlink を2段たどる必要があり、1段しかたどらなかったため、孫では同梱の候補に戻っていました。launcher が作る子の home の中だけを通る連鎖を、段数の上限（8）と循環の検査付きでたどるようにしました。途中の home 自体が symlink の場合や、実体が `child-agents` の直下に無い場合はたどりません。

### NEW AGENT の Codex 既定を GPT-6 Sol に更新しました（#97）

Codex のローカル model catalog 追従に合わせ、短縮名 `sol` とモデル無指定時の既定をどちらも `gpt-6-sol` に揃えました。以前の世代を固定して使う場合は `gpt-5.6-sol` のように正式 ID を指定してください。`AGENTSTACK_CODEX_MODELS` で許可モデルを明示している環境では、新しい既定の `gpt-6-sol` が許可リストに無ければ、これまで無指定で通っていた起動が拒否されます。短縮名も同じで、`--model sol` は `gpt-6-sol` に展開されてから許可リストと照合されるため、`gpt-6-sol` が許可されていなければ拒否されます（`luna`・`astra`・`terra` も展開先の正式 ID で照合されます）。

ローカル cache は候補表示と無指定 effort の補助に使い、期限切れや候補情報だけを理由に明示 effort を拒否しません。launcher が child の `CODEX_HOME` に作る正規の `models_cache.json` symlink も読み取れるようにし、Gemini provider では `gpt-*` 名前空間を予約して provider 間のモデル名衝突を防ぎます。

### Codex の子を何体か起動すると、全員の履歴の紐付けがぶつかっていました（#95）

子を登録したとき、ORRERY Mail の応答から子の番号を読み取る処理が、応答の外側にある JSON-RPC の id（通信の受付番号）を子の番号と取り違えていました。受付番号を数値で送る経路では全員が `1` になり、同じ `codex_launches/1.json` を共有して、dashboard で UNBOUND になっていました。JSON-RPC の応答では外側の id を使わず、応答の中身から子の番号を読むようにしました。外側の包みが無い応答は、これまでどおり読めます。調査と修正は kame447 さんによるものです。

### NEW AGENT で最初に選ばれる Claude のモデルを、launcher の既定に揃えました

dashboard の NEW AGENT は Claude のモデルとして `claude-sonnet-5` を最初から選んでいましたが、`spawn_child.sh` など launcher の既定は `claude-opus-5-5` で、起動経路によって既定が違っていました。NEW AGENT と `/api/spawn` でモデルを省略したときも `claude-opus-5-5` を使うようにし、両者がずれたらテストで分かるようにしました。選択肢の一覧は変わりません。

## 2026.09.26.1

### Codex の子の履歴が UNBOUND のとき、何を確かめればよいかが分かるようにしました（#86）

Codex の子を dashboard の履歴と結び付けるには、任意の plugin `agentstack-codex-app` を入れて有効にするだけでなく、Codex の `/hooks` でその hook を承認する必要があります。これがセットアップからも診断からも分からず、子は正常に動いているのに履歴だけが UNBOUND のまま、という状態になっていました。

- `install-codex-app-integration.sh` は、plugin を入れた後と `--refresh-plugin-only` の後に、`/hooks` での承認と新しい Codex process での起動を案内します
- `agentstack-doctor` は、子の起動に実際に使う `codex` と `CODEX_HOME` を表示し、plugin が未導入・無効・有効のどれかを見分けます。承認状態は Codex の内部ファイルからは推測せず、「不明」として `/hooks` での確認を案内します。Claude だけで使う環境は故障として扱いません
- self-test は、Codex の hook と履歴の対応を検査していないことを結果に書きます
- dashboard は UNBOUND の判定を変えず、理由の文に確認すべき点を添えます

hook の自動承認はしません。調査と実装は kame447 さんによるものです。

### installer の完了表示に、子の窓の自動表示だけを止める設定の案内を足しました（#87）

`automatically open child terminals: 1` の後ろに、再インストール時に `AGENTSTACK_AUTO_OPEN_CHILD=0` にすれば Open tmux を残して自動表示だけ止められる、という案内を出します。表示だけの変更です。

## 2026.09.26

### 子のターミナルの自動表示だけを止められるようにしました（#87）

子を起動すると OS のターミナルが自動で開きますが、これを止める手段は `AGENTSTACK_TERMINAL=none` しかなく、dashboard の Open tmux まで使えなくなっていました。新しい設定 `AGENTSTACK_AUTO_OPEN_CHILD` を足し、`0` にすると自動表示だけが止まります。tmux session、Open tmux、Mail には影響しません。既定は `1` で、これまでと挙動は変わりません。dashboard から子を見ている場合は `AGENTSTACK_AUTO_OPEN_CHILD=0 ./scripts/install.sh ...` で切り替えられ、再インストールしても保持されます。実装は kame447 さんによるものです。

### Codex の子が、親への完了報告を送れないことがありました（#85）

事前登録して起動した Codex の子が、`bootstrap` に自分の名前を `agent_id` として渡すと、`MCP process is already bound to another runtime` で拒否されていました。子は誤った送信者で送るのを避けて送信そのものをやめるため、親は timeout まで待たされていました。`bootstrap` をこの形で呼ぶかはモデル次第なので、失敗は間欠的に見えていました。直接束縛の子では、自分の名前の `agent_id` を取り除いて続けるようにしました。別の名前はこれまでどおり拒否します。

### Mail パッケージのテストが、稼働中の Mail に触れることがありました（#80）

稼働中の Mail の設定を読み込んだ shell から `packages/agentstack_mail/tests` を流すと、テスト内の Mail が本物の管理 socket を開こうとして失敗していました。`tests/` と同じく、Mail パッケージのテストでも継承した `AGENTSTACK_*` を消すようにしました。

### Mail 更新手順の検証と確認が、環境によって失敗していました（#79・#84）

[docs/agentstack-mail-update.md](https://github.com/gyroid-eth/orrery/blob/master/docs/agentstack-mail-update.md) の手順3で、隔離した検証用の Mail が稼働中の Mail と同じ管理 socket を開こうとして起動直後に落ちていました。管理 socket も検証用の場所に書き換え、稼働中の場所を指したままの設定が残っていれば起動前に止まるようにしました。手順7の稼働確認も、Homebrew の Python から作った venv では process が `Python.app` として見えて失敗していたので、判定を `candidates/<sha>/venv/bin/` に変えました。

## 2026.09.25

### Claude Code 2.1.282 で、Claude の子が全部起動に失敗していました（#81）

Claude Code 2.1.282 は、起動直後の入力欄にプレースホルダ（`❯ Try "fix lint errors"`）を出し、`? for shortcuts` を出さなくなりました。`spawn_child.sh` は「空の `❯` 行」か「`for shortcuts`」でしか起動完了を判定していなかったため、60 秒待って打ち切り、`Claude readiness timeout (60s)` で Claude の子を1体も起動できませんでした。`❯` の直後が `Try "` の行も入力待ちとして扱うようにしました。安全確認ダイアログの `❯ No, exit`・`❯ Yes, I trust` は、従来どおり入力待ちとして扱いません。

## 2026.09.24

### 子の事前登録が、ハイフン付きの名前で既存の agent と衝突していました（#72）

ORRERY Mail は `register_agent` で名前の英数字以外を取り除いて保存する一方、`whois` などの参照は受け取った名前をそのまま探していました。そのため `agentstack-preregister-child` が生成した `Hardy-Somerville` のような名前は、空きの確認では見つからないのに、登録すると既存の `HardySomerville` と同じ名前になり、事前登録が失敗していました。参照を「完全一致を先に探し、無ければ同じ規則で正規化して探す」に揃え、`agentstack-register.sh` も同じ正規化を使うようにしました。旧形式の名前での参照は、そのまま既存の agent に解決されます。

### install 系のテストが、本物の `~/.codex/AGENTS.md` を書き換えることがありました（#73）

Codex の子の中でテストを流すと、子から受け継いだ `CODEX_HOME` が本物の `~/.codex` を指したまま install 系のテストが走り、managed block の project key を pytest の一時ディレクトリに書き換えていました。テストの前に `CODEX_HOME` と `CLAUDE_CONFIG_DIR` を消し、実ホームを書き換えようとしたテストを止める検査を足しました。

### managed block と docs の記述が実態とずれていました（#74）

Codex 向けの managed block が「Codex には PostToolUse hook が無い」「skill registry が無い」と説明し、docs には存在しない見出し `#credential-unavailable` へのリンクがありました。記述を実態に合わせ、見出しを追加しました。docs 内のアンカーが実在するかを検査するテストも足しました。

### `agentstack-selftest` が、正常なのに「dashboard が別の database を読んでいる」と失敗することがありました

dashboard はグラフを 8 秒 cache します。selftest は agent を登録した直後に1回だけグラフを読むため、直前に cockpit などがグラフを読んでいると、登録前の古いグラフを受け取って失敗していました。2つの agent とそのリンクが揃うまで最大 12 秒読み直し、それでも無いときだけ失敗とするようにしました。

## 2026.09.23

### Claude Opus 5.5 を child の current model として選べませんでした

child launcher の無指定 `opus` と warm pool は Claude Opus 5 のままで、2026-09-22 に公開された Opus 5.5 を選べませんでした。既定を `claude-opus-5-5` に更新し、current 1M alias を `claude-opus-5-5[1m]` に向けました。generic な `opus[1m]` は既存どおり legacy Opus 4.8 1M のままにし、`claude-opus-5`、`opus-5`、`opus-5[1m]` は旧世代を明示指定する互換形として維持しています。dashboard の Claude model allow-list にも Opus 5.5 を追加しました。

### 正常終了した Codex child を再開できませんでした（#59）

Codex child は正常終了時に owner credential と専用 home を削除していたため、履歴と provenance が残っていても同じ identity を再登録できず、dashboard の resume は `credential_missing` で止まっていました。正常 cleanup では remote retire と reservation release を維持したまま、schema version・`retired_at`・`resume_expires_at` 付き state と canonical credential を既定30日保持するようにしました。専用 home、proxy runtime、旧 MCP config は毎回削除し、resume 時に現在の source home と保存済み `codex_mcp_profile` から新しく作ります。credential 付き再登録と fresh binding expectation が成功した後、Codex exec の直前にだけ unretire します。保持期間は `AGENTSTACK_CHILD_RESUME_RETENTION_DAYS` で変更でき、`0` は従来どおり全削除です。明示 purge と期限切れ maintenance を追加し、doctor は削除せず期限切れ・purge 待ちだけを報告します。resume 後の receipt にも child provenance を引き継ぐため、cleanup を挟んだ2回目以降の resume も可能です。また、provenance gate が従来 resume できた `cx` 起動の top-level Codex まで child 扱いで拒否していたため、製品の top-level launch / receipt には `launch_origin: standalone` を記録し、private owner credential を検証したうえで child 専用 home・cleanup・unretire を使わない従来経路を維持します。実 Codex は resume の `SessionStart` を REPL 起動時ではなく最初の prompt 送信時に発火するため、prompt を送らず終了すると fresh receipt が無いまま旧 receipt も無効になり、次回以降を resume できませんでした。resume expectation は dashboard が選んだ session ID を旧 receipt と rollout header の両方で照合し、hook が未発火の間だけその receipt の nonce pair を fallback として保持します。別 session の hook、競合、startup、または別の fresh receipt が現れれば fail-closed で無効にします。SessionStart hook の1秒 deadline が recorder の途中で切れると、lock file だけ作られて launch transition と receipt が残らず、原因も観測できませんでした。deadline を5秒へ延ばし、lock・header・write・outcome の時間を session ID、path、nonce、credential を含まない runtime log へ記録するようにしました。

upgrade 前に起動した top-level Codex の receipt は origin 不明のため、次に製品 launcher から起動して `standalone` provenance を記録するまでは dashboard から resume できません。

### cleanup 済み Codex child と unmanaged session を区別できませんでした（#59）

正常終了時に child state と専用 home を削除すると、残った履歴だけでは製品が起動した child か、もともと管理外の Codex session かを判定できませんでした。Codex child の launch expectation と bound receipt に、秘密を含まない `launch_origin: child`、`codex_mcp_profile`、数値 agent ID、project、provider を保存し、cleanup 後も dashboard が child provenance を検証できるようにしました。既存の provenance 無し receipt は推測で child に昇格しません。

### resume できない終了済み agent に、resume 操作を案内していました（#59）

DECK と NETWORK は `gone` / `retired` という表示状態だけで resume 操作を出していたため、検証済み transcript、元の cwd、CLI、Codex の launch provenance・credential・設定が無い row も resume 可能に見えていました。backend が row ごとに固定理由コードの `resume_capability` を返すようにし、DECK card、NETWORK の一括選択、詳細 panel、`/api/jump` が同じ判定を使うようにしました。新しい製品 launch は `child` または `standalone` を receipt に記録し、provenance 導入前や製品外の origin 不明 row は推測で `ready` にせず、API から直接呼んでも terminal を開く前に拒否します。終了済み Claude row の表示判定が agent ごとに数千件の transcript を全読みして dashboard を止めていたため、表示では exact index または transcript directory mtime 付きの確定済み cache だけを使い、未検証 row は `verification_required` とするようにしました。この row は一括 resume には含めず、詳細 panel の `VERIFY & RESUME` を1回押すと `/api/jump` が full 検証し、成功時はその呼び出しのまま resume します。

### fresh install と CI が `sqlmodel 0.0.45` 以降で動かなくなっていました（#67）

ORRERY Mail は datetime を naive UTC で書き込んでいますが、依存に上限が無かったため、fresh venv は naive datetime を拒否する新しい `sqlmodel` を解決し、Mail の tool と installer が database write で失敗していました。隔離した同じ fixture は `0.0.44` で通り、`0.0.45` から失敗します。まず稼働中と同じ挙動へ戻す即応として `sqlmodel<0.0.45` に pin しました。

続く本修正では database への書き込みと検索条件を timezone-aware UTC に統一しました。SQLModel の版に依存しない型で、既存 database に保存済みの naive 値は UTC として読み出し、新規の naive 値は拒否します。API・signal・通知の timestamp 文字列は従来形式を保ったまま、`sqlmodel` の上限 pin を外しました。

## 2026.09.19

### 正常終了した Codex child の履歴が `receipt_missing` になっていました（#58）

Codex child の履歴 receipt は child 専用 `CODEX_HOME` 経由の rollout path を記録していました。正常終了時の cleanup がその home と `sessions` symlink を削除するため、共有 Codex home に rollout の実体が残っていても dashboard は履歴との対応を確認できず、resume の手前で拒否していました。recorder は symlink を解決した実体 path を記録するようにしました。既存 receipt は、消えた path が同じ child の runtime 内 `codex-home/sessions` 配下にある場合だけ共有 Codex home の同じ相対 path へ引き直し、receipt と rollout header の session id が一致するときだけ採用します。

### `--worktree` の child が、再起動後に作業 directory を失っていました（#57）

isolated worktree は `/tmp/cc-worktrees` に固定されていたため、再起動や OS の一時 file 掃除で cwd や tracked file が消え、残っている child state と rollout から resume できませんでした。新規 worktree の既定を install root 配下の永続な `worktrees/` に変更し、`AGENTSTACK_WORKTREE_ROOT` で上書きできるようにしました。上書き先は Codex child の writable scope と dashboard resume にも渡します。`agentstack-doctor` は live でも active registration でもない worktree を報告しますが、削除しません。既存の `/tmp/cc-worktrees` は移動・削除しません。

## 2026.09.18

### launcher を通らずに起動した常駐 bot が、local credential を持てませんでした（#56）

tmux に常駐する親なしの bot（Claude Channels bot など）は、launcher の外で素の `claude --channels ...` として起動されてきました。そのため local credential が一度も保存されず、SessionStart の案内が誘導する `agentstack-reregister` は `stage=local-token reason=credential-unavailable` で必ず失敗していました。credential が消えたのではなく、保存される経路が無かったためです。こうした bot を製品の経路に乗せる部品を 3 つ加えました。手順は [docs/persistent-agents.md](https://github.com/gyroid-eth/orrery/blob/master/docs/persistent-agents.md) にあります。

- **credential の enroll**（`agentstack-enroll inspect | claim | recover`）。ORRERY Mail がローカルの Unix 管理 socket（0600、peer UID 検査、稼働中の server instance に pin）を公開します。CLI は数値 agent id・project・期待する `credential_generation` を固定し、既存 row を compare-and-swap で更新して、server が受理した後にだけ 0600 の local credential を有効にします。alias も新しい row も作らず、結果・audit・log に secret は出ません。MCP / proxy の catalog には存在せず、operator が local terminal で実行するものです
- **常駐 profile と起動 wrapper**（`agentstack-persistent inspect | run --profile`）。wrapper は instance lock を取り、保存済み credential を同じ row と照合し、観測された standalone の Mail alias を同名の bound proxy に置き換える MCP overlay を書いてから、設定された command を `exec` します。該当する alias が無ければ `orrery-mail` を 1 本生成します。interactive の Claude は通常の `--channels plugin:...` をそのまま使います（`--strict-mcp-config` は Channels を無効化するため使いません）。exec 前の検査は Claude の実効設定源を有限に列挙し、固定の reason と path で fail-closed します
- **installer と入口**。`install.sh` は自分が動かす Mail deployment を記録し、再 install では稼働中の健全な Mail を adopt して、enroll CLI を未 build の candidate ではなくその deployment のものに向けます。install される `agentstack-persistent` は、installer が選んだ絶対パスの interpreter で実装を `exec` します。ambient `PATH` の `python3` へは fallback しません
- DB に列 `agents.credential_generation` を加えました（default 0）。旧 server は読まないので、この版が claim した DB を前の版で開いても row・name・credential は同じままです
- dashboard は headless profile にだけ `BRIDGE · HEADLESS` を表示します

macOS 1 台で、既存の Channels bot 1 体を `recover` で enroll して確認しました。launchd から起動した wrapper、本番の headless provider 配送、2 台目の機体は未検証です。

enroll の socket は新しい Mail build が公開します。稼働中の Mail は再 install で adopt されるだけで入れ替わらないので、enroll を使うには [docs/agentstack-mail-update.md](https://github.com/gyroid-eth/orrery/blob/master/docs/agentstack-mail-update.md) の手順で Mail を切り替えてください。

### docs: ORRERY Mail の更新手順を installer の配置に合わせました

`docs/agentstack-mail-update.md`（英語版も）は 8 月の手作業配置（`cutover-maintenance/` と pointer file）を前提にしていました。現在の配置では `install.sh` が「健康な listener があれば再利用、無ければ candidate を用意して起動」の二択で、更新は「`agentstack-mailctl stop` → installer」です。候補の事前 build、scratch port での offline 検証、autostart unit の退避、切替後の確認、`AGENTSTACK_MAIL_CANDIDATE_ID` による rollback を、実機で通した手順として書き直しました。dashboard の `/api/version` は Mail の切替の証拠にならないことも明記しています。

## 2026.09.17.1

### tool 引数の validation error が、引数の値ごと server log に出ていました（#49）

FastMCP は tool の引数を pydantic で検証し、失敗すると ValidationError の全文（`input_value='…'` を含む）を `fastmcp.tools.tool_manager` の logger に記録します。これは ORRERY Mail 側の引数の伏せ字処理より前の層です。登録 helper（`agentstack-reregister` と SessionStart hook）は `set_contact_policy` を **まず `registration_token` 付きで**呼び、この tool がその引数を受けなかったため、毎回この経路で失敗し、owner token が server log に書かれうる状態でした。helper は token なしで再試行して exit 0 で終わるので、気づきません。隔離 fixture で canary token が log に出ることを確認しました。稼働中の 1 台では同じ失敗が記録されている一方で値の形は出ておらず、その差の原因は未確定です。

- tool 呼び出しの境界（middleware）で、tool が受けない引数があれば **件数だけ**を挙げて拒否し、名前も値も出しません（名前は呼び手が自由に置ける文字列です）。残った ValidationError も、公開 schema で確認できた tool 名と field 名、件数、error type だけを持つ error に置き換えて client に返します
- `fastmcp.tools.tool_manager` の logger に filter を入れ、ValidationError を伴う記録を「固定の placeholder・件数・error type」だけに書き換え、例外本体を落とします（logger の側では schema を参照できないので、tool 名も field 名も繰り返しません）。他の tool error の診断は変えていません
- `set_contact_policy` の schema は変えていません（公開 tool の schema は upstream の捕捉 fixture と一致させる契約があります）。helper の token 付きの最初の呼び出しは引き続き失敗しますが、その error と log に値は含まれず、helper はこれまでどおり token なしで再試行して成功します
- 回帰テスト: canary を値・引数名・dict の key のそれぞれに置き、未知の引数・型不正・入れ子で client 応答と server log の両方に現れないこと、helper と同じ順（token 付き → token なし）の `set_contact_policy` 呼び出しで token が漏れず policy が更新されること

過去の log に値が残っているかは、この修正では判定も削除もしません。

## 2026.09.17

### macOS の autostart trigger が起動した Mail server を、launchd が直後に kill していました（#46）

launchd は job が終了すると、job と同じ process group に残っているプロセスを終了処理の対象にします。`agentstack-mailctl start` は runner を `nohup` で起動して終了しますが、`nohup` は process group を変えません。そのため trigger 自身が spawn した runner と server は、log に「ORRERY Mail started」と書かれたあと job の終了直後に消え（reboot 直後の Mac での観測では、次の 2 秒刻みの観測までに消失）、5 分後の sweep でも同じことが繰り返されていました。別の process group で既に動いている server（手で `start` したものなど）には及ばないので、そういう server が動いているあいだは気づきません。key の有無だけを変えて、消失と生存を確認しました。

これは #44 とは別の不具合です。#44 は health 待ちが切れたときに controller 自身が runner を kill するもので、#46 は health が通ったあとでも launchd が process group を片付けるものです。上記の Mac では #46 を観測し、#44 は再現しませんでした。それ以前の別の Mac で起きた失敗の原因は、この観測だけでは確定しません。

- installer が書く launchd plist に `AbandonProcessGroup = true` を加えました（systemd 側の `KillMode=process` と同じ目的の設定）。既存の install は `install.sh` の再実行で plist が再生成されます

### `start` が、起動に時間のかかる Mail server を殺していました（#44）

controller が自分で runner を spawn する経路では、`agentstack-mailctl start` は health を **probe 150 回**待ち、切れると**自分が起動したばかりの runner を kill** していました。probe ごとに Python を起動するため、この窓は計測した Mac で port が閉じたまま約 48 秒です。起動にそれ以上かかる server は listen する直前に殺され、Mail は次の sweep（5 分後）まで存在しません。その間に起動した agent は Mail 不在のまま登録に失敗し、失敗メッセージが指す `agentstack-mail.log` には殺された runner は何も書いていません。遅い runner の fixture でこの kill は再現します。2026-09-16 の reboot 直後に login 時の `start` がこの失敗で終わった事象がありますが、その runner が何秒目で殺されたかは記録が無く、cold start が原因かどうかは未確定です。

- 待ちを 2 段に分け、どちらも**壁時計の期限**にしました（probe 回数は時間の上限にならない）。port が開くまで `AGENTSTACK_MAIL_START_GRACE`（既定 180 秒）、開いてから health が返るまで `AGENTSTACK_MAIL_HEALTH_GRACE`（既定 30 秒）。0 は probe 1 回
- grace を使い切っても**生きている runner は kill しません**。pidfile を残し、次の `start`（timer または operator）が同じ runner を見つけます。その `start` は port が閉じていれば待たずに報告して lock を手放し、port が開いていれば health grace だけ待ちます
- 失敗メッセージに**経過秒と port の状態**を出し、「起動中か stuck」と言います。runner が exit した場合はそう言います
- `status` も「port が閉じていて起動中か stuck」と「port は開いているが health が失敗」を区別します
- launchd が server を直接 supervise する経路は、controller が runner を kill しないので対象外です（health の待ちは同じ期限を使います）

### spawner 側の `codex` が `--help` に答えられないと、child の承認ポリシーが落ちていました（#45）

`spawn_child.sh` は `codex --help` の出力を見て `--ask-for-approval` か `--full-auto` を選び、どちらも無ければ何も付けません。help が**取れなかった**場合（npm wrapper が platform package の欠落で落ちる、別 shell で古い node が先に解決される、など）も同じ「何も付けない」に落ちていました。child 自身は login shell で正常に起動するので、設定（`AGENTSTACK_CODEX_CHILD_APPROVAL=never`）だけが抜けた child ができ、policy で切ったはずの承認要求が戻ってきます。

- `--help` が非 0 で終わるか出力が空なら probe 失敗として扱い、binary が無い場合と同じく `--ask-for-approval <policy>` を固定します。stderr に警告を出します
- help が正常に返り、どちらのフラグも無い場合だけ、従来どおり何も付けません

## 2026.09.16.3

### Claude 側の案内にも、同じ分岐を入れました

前の版（`2026.09.16.2`）で分岐させたのは Codex 向けの案内だけでした。**Claude 向けのテンプレートは手つかずのままで、proxy 経由の Claude エージェントは同じ壁に当たり続けます。** `file_reservation_paths` で予約し `renew_file_reservations` で更新せよ、という案内を読みますが、bound な schema にその名前はありません。

Claude 側のテンプレートにも同じ分岐を入れました。あわせて、**通常の委任 child が task をどこから受け取るのか**を明記しています。すでに持っている接続でその child 自身の inbox から取る、というのが既定です。起動時に完全な task を渡された場合（embedded / standalone）はそちらが優先で、その場合に起動儀式としての取得は命じません。

予約 hook 自体の契約は変えていません。**変えたのは hook の周りの案内であって、実際の強制ではありません。**

### 再登録の失敗を、秘密を出さずに分類します

`agentstack-reregister` の失敗が 1 つの不透明なメッセージにまとまっており、**サーバーに届いていないのか、token を拒否されたのか、応答が壊れているのかを区別できませんでした。** 区別できないと、次に取る手はたいてい「送った内容を出力してみる」になります。秘密が画面に出る経路を、こちらが用意していたことになります。

失敗に**段階と数値コード**が付きました。成功したときは静かなままです。

- ensure の成功判定を、応答が空でないことではなく **project id が数値であること**に変えました
- policy が有効なときに不正な応答を受けても、**成功した実行の stderr に traceback が出ません**
- 出力へ向かう値は allowlist を通ります

## 2026.09.16.2

### 認証済みのセッションが、存在しない道具を要求されて止まっていた

ローカルの MCP proxy 経由で起動したエージェントは、接続の時点で認証が済んでいます。ところが起動時の案内文は、接続方式に関係なく「まず `agentstack-reregister` を実行しろ」と書いていました。必要のない helper と token ファイルを探させ、承認を 1 回よぶだけの手順です。

**予約の案内はさらに実害がありました。** 案内文は `macro_file_reservation_cycle` や `renew_file_reservations` を無条件で指定しますが、proxy が見せる schema にその名前はありません（`reserve_files` / `renew_reservations` / `release_reservations` で、呼び手と project は proxy が持つため引数に取りません）。案内どおりに動いたエージェントは、**ファイルを編集する直前に存在しない道具へ手を伸ばし、そこで止まります**。調整は fail-closed に設計してあるので、何も壊れていないのに黙って進まない、という形になります。

起動 prompt・managed の予約節・task 依頼の本文が、**接続方式で分岐する**ようになりました。

| 接続 | inbox | 予約 |
|---|---|---|
| proxy 経由 | 自分の inbox を直接読む。helper も token も不要 | `reserve_files` / `renew_reservations` / `release_reservations` |
| 直接 | 従来どおり | `macro_file_reservation_cycle` / `file_reservation_paths` / `renew_file_reservations` |

**proxy の不調は、直接接続へ切り替える理由にはしません。** それは認証を迂回することになるためです。inbox が task の正本であること、embedded / standalone の案内、登録・credential・予約の実処理は変わっていません。

直接接続の復旧手順にも 1 つ誤りがありました。「通知やセッション名から既存の名前を確定せよ」と書いた直後に、`AGENT_NAME` が空のままコマンドを実行していました。先に設定する、と明記しています。**新しい名前を生成することはありません。**

この版への更新に特別な手順は要りません。

```bash
git pull
./scripts/install.sh
```

## 2026.09.16.1

### 更新手順が、installer 自身の出力で止まっていた

`AGENTSTACK_MAIL_ENV` は installer が `env.sh` に書き出す値で、shell 起動時に読まれます。render のパスは source id と venv / endpoint / state の hash から決まるため、**前回の install が書いた値は次の upgrade の期待値と一致しません**。

その結果、docs に書いてある手順が、稼働中のサービスを引き継ぐ前に停止していました。

```
error: AGENTSTACK_MAIL_ENV must equal the native service env '…/renders/<id>/service.env'
```

**回避するには変数を手で外すしかなく、そのことはどこにも書かれていませんでした。**

継承した値が「**`env.sh` から読んだ literal の値と一致し、かつこの install の管理 render 配置にある**」ときだけ、set されていなかったものとして扱うようにしました。値が等しいことは誰が設定したかの証明にならないので、**upgrade をまたいで native path を固定したい場合は `AGENTSTACK_MAIL_SERVICE_ENV` を明示**してください。そちらが優先され、免除の対象になりません。管理 render 配置の外にあるパスは、従来どおり停止します。

値は**読むだけで、source しません**。source すると `env.sh` の中の他のコードが走り、途中で失敗したファイルでも値を返してしまうためです。

**`2026.09.16` を使っている場合は、この版へ更新してください。** 前の版は、この不具合により上書き更新そのものが通りません。変数を外して 1 度だけ実行すれば、この版に移れます。

```bash
git pull
env -u AGENTSTACK_MAIL_ENV ./scripts/install.sh
```

## 2026.09.16

> **この版は上書き更新に失敗します。** `AGENTSTACK_MAIL_ENV` の扱いに不具合があり、`2026.09.16.1` で修正しました。新規に入れる場合も新しい版を使ってください。

### Codex の会話を、推測ではなく記録で対応付ける

これまで telemetry は、Codex エージェントがどの会話ファイルを使っているかを**推測で特定**していました。時刻や作業ディレクトリが近いものを選ぶ方式で、複数のエージェントが同時に動いていると取り違えます。

正式な登録から作った起動の期待値と、Codex 自身が渡してくる session の情報を照合し、**一致したときだけ記録する**ようになりました。一致しない、または確認できない場合は、推測で埋めずに未確認のままにします。

**RESUME した直後に `? UNBOUND` と表示されるのは仕様です。** Codex CLI 0.154.0 では、会話を開いただけの状態では本人確認の情報が届かず、**最初に何か入力した時点で確定**します。それまでは「まだ確認できていない」を正しく表示しています。古い記録を今回の起動の結果として流用することはしません。

- DECK の NEW AGENT、`/delegate`、DECK の RESUME のいずれから起動しても同じ経路を通ります
- launcher を経由しない素の `codex` / `codex resume` は対象外です。対応付けが必要な復帰には RESUME を使ってください

### RESUME で子の設定が失われなくなった

DECK から RESUME した Codex の子が、起動時に選ばれた専用の設定を引き継がず、既定の設定で復帰していました。認証済みの ORRERY Mail の接続設定もそこにあるため、**復帰した子は親に報告できず、追加の指示も受け取れない状態**になっていました。画面に警告が 1 行出るだけで、外からは分かりません。

確認できる証拠（登録情報、専用の状態ファイル、所有者の資格情報）が揃ったときだけ、その設定を復元します。壊れている、一致しない、所有者が違う場合は、端末を開く前に停止します。

専用の設定を持たない子（以前の版で起動したものなど）は、これまでどおり既存の設定で復帰します。**その場合はそうと分かるよう、RESUME の結果とログに残します。**

### 子に渡す MCP を絞れる（`--codex-mcp`）

親が多くの MCP を持っていると、それが子にそのまま複製されます。文献を読むだけの子にもブラウザ操作の MCP が付いてくるため、待機しているだけの子が実メモリを使います。

`--codex-mcp orrery-only` を指定すると、shell とファイル操作、認証済みの ORRERY Mail、session の記録に必要なものだけを残し、他を無効にします。**既定は `inherit` で、従来の動作から変わりません。**

手元の macOS での実測（Codex CLI 0.154.0、待機のみの子、プロセス木全体の `phys_footprint` 合計）では、10 プロセス 658 MB が 5 プロセス 318 MB になりました。**環境と構成に依存する値**で、物理メモリがその分解放されることを保証するものではありません。

絞った子には、初回のプロンプトで「持っていないツール」と「必要なら親に相談すること」を伝えます。**測った範囲では、後から設定を有効に戻しても、その会話では呼び出せませんでした**（設定変更後、`/mcp` の実行後、同じ会話を新しいプロセスで再開した後、いずれも呼び出しを確認できていません）。詳細と限界は [docs/delegation.md](https://github.com/gyroid-eth/orrery/blob/master/docs/delegation.md) にあります。

### エージェントの使用量表示

ヘッダーの使用量表示で、同じ観測時刻が複数箇所に重複していたのを 1 箇所にまとめました。provider ごとに違っていた表記も揃えています。
