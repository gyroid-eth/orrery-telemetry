# Hooks と運用 helper

> English version: [hooks.en.md](hooks.en.md)

[前: 委任と child agent](https://github.com/gyroid-eth/orrery/blob/master/docs/delegation.md) · [README に戻る](../README.md) · [次: Codex App 統合](https://github.com/gyroid-eth/orrery/blob/master/docs/codex-app.md)

`hooks/` には、Claude Code の lifecycle event から自動実行される hook と、launcher・dashboard・skill が明示的に呼ぶ運用 helper、event hook が source / 起動する内部 library・worker が同居しています。Claude Code event hook は9件です。

[`hooks/settings.template.json`](../hooks/settings.template.json) は event と command の対応を定義し、[`hooks/README.md`](../hooks/README.md) は settings merge の安全方針を定義します。この文書は、実際にいつ起動し、何を保証するかを説明する利用者向け reference です。


停止した子の道具を変更する `agentstack-resume` は `/api/jump` を呼びます。`child_resume.py` が変更世代と生成設定の復元を管理します。[道具変更](https://github.com/gyroid-eth/orrery/blob/master/docs/delegation.md#停止した子の道具を変更して-resume-する)を参照してください。

## Claude Code event hook（9件）

installer が `settings.template.json` を `~/.claude/settings.json` へ merge すると、次の event で自動実行されます。

| Event / matcher | 実行ファイル | 発火タイミング | 主な動作 |
| --- | --- | --- | --- |
| `SessionStart` | [`set-ghostty-title.sh`](../hooks/set-ghostty-title.sh) | startup / resume / `/clear` / compact の直後 | 既知の identity を pane metadata、tmux session、managed agent list へ反映 |
| `SessionStart` | [`session-start-reminder.sh`](../hooks/session-start-reminder.sh) | 同上。title helper の後 | ORRERY Mail health と既存 identity を確認し、embedded task・bound proxy・raw/direct の優先順位に沿う案内を session context へ出力 |
| `PreToolUse` / `Edit|Write` | [`check-file-reservation.sh`](../hooks/check-file-reservation.sh) | Claude Code が file edit を実行する直前 | protected root 内の既存 exact path reservation を renew-only で確認。0件は1回だけ再確認し、なお0件なら exit 2 で block |
| `PreToolUse` / `Edit|Write|Bash` | [`check-agent-registered.sh`](../hooks/check-agent-registered.sh) | edit、write、shell command の直前 | 現在の Claude session が `register_agent` 済みか session flag で検査。未登録なら exit 2 で block |
| `PreToolUse` / `Bash` | [`deny-llm-key-read.sh`](../hooks/deny-llm-key-read.sh) | shell実行の直前 | model定義の鍵参照と一致する値の取出し、socket を明示しない `tmux kill-server`、および macOS tmux 内の `screencapture` / `osascript` / Quartz 撮影（`macos_consent_guard.py`）を拒否 |
| `PreToolUse` / reservation tools | [`invalidate-release-debounce.sh`](../hooks/invalidate-release-debounce.sh) | file reservation の取得・renew 直前 | 同じ agent/path に対する古い release worker の token を無効化し、新しい reservation が直後に消される競合を防止 |
| `PostToolUse` / `Edit|Write` | [`release-file-reservation.sh`](../hooks/release-file-reservation.sh) | 成功した file edit の直後 | 既定90秒の grace 後に、guard と同じ project・identity・相対/絶対 path で reservation を release |
| `PostToolUse` / `register_agent` | [`mark-agent-registered.sh`](../hooks/mark-agent-registered.sh) | `mcp__orrery-mail__register_agent` または互換 tool の応答直後 | 応答を検証し、明示した要求名との完全一致後だけ session flag、session index、pane / tmux metadata を更新 |
| `SessionEnd` | [`release-all-reservations.sh`](../hooks/release-all-reservations.sh) | Claude session 終了時 | 現在 identity の全 file reservation を release。identity 自体は retire しない |

`Edit` / `Write` では2つの PreToolUse hook がともに走ります。登録済みでも reservation がなければ書けず、reservation があっても未登録 session なら書けません。成功後だけ PostToolUse release が arm され、失敗・block・protected root 外では何もしません。

installer は endpoint と transport credential selector を同じ generated `env.sh` で
配布します。ORRERY Mail は `AGENTSTACK_MAIL_HTTP_BEARER_MODE=disabled` を生成し、
hook と `spawn_child.sh` / `cleanup-child-agent.sh` は Authorization header を付けず
endpoint へ接続します。agent owner token は別の identity credential で、child token
file と tool argument の境界を変えません。旧 Keychain service は既存環境の fallback
読み取りだけに残します。

### `set-ghostty-title.sh`

- **発火:** `SessionStart`。さらに `mark-agent-registered.sh` が現在 session 自身の canonical name を取得した後にも background で呼びます。
- **動作:** `AGENT_NAME` または引数を使い、`TMUX_PANE` ごとの identity metadata を runtime directory へ書きます。tmux rename は `pending-*` session にだけ許し、確立済みの親 session を child 名で上書きしません。
- **再起動後:** 名前の記録は socket ごとに保存し、サーバーの PID と起動時刻を照合します。同じ pane 番号を次に確認するときに、以前のサーバーの記録を片付けます。旧形式の記録も更新時刻が現行サーバーの起動より前なら片付けます。
- **衝突時:** 同名 tmux session を kill せず、rename を拒否して fail-closed にします。名前が未解決なら何もしません。

### `session-start-reminder.sh`

- **発火:** すべての `SessionStart` source。startup だけでなく resume、`/clear`、compact 後にも走ります。
- **入れ子の起動:** macOS・Linux 共通の `ps` で shell wrapper を越えて祖先をたどり、Claude が別の Claude または Codex の内側にいると確認できた場合は、SessionStart の登録・owner token・セッション索引の更新を省きます。内側の Claude の会話は続行します。祖先から確認できない起動では、通常どおり identity の解決へ進みます。
- **名前を引き継いだ外部の起動:** エージェントから開いた別のアプリなどが `AGENT_NAME` や `TMUX_PANE` を引き継いで Claude を起動した場合も、登録・セッション索引・稼働記録（lease）・identity の案内を省きます。解決した名前の tmux pane のプロセスが祖先にいないとき、または同じ名前の稼働記録を別の生きているプロセスが持っているときに、外部の起動と判定します。
- 従来の shell 登録経路では、Mail が応答したら同じ project・名前のプロフィールを `whois` で確認します。登録済みの `program` が `claude` または `claude-code` の場合にだけ shell から再登録します。非 Claude の名前を継承した場合やプロフィールを確認できない場合は、owner token やセッション索引、稼働記録に触れる前にフックを終えます。
- 再登録時のモデルは `CLAUDE_CHILD_MODEL`、`AGENTSTACK_CLAUDE_MODEL`、SessionStart のモデル ID、確認済みプロフィールのモデル ID の順に選びます。いずれも無い場合は `claude-code` を使います。
- **動作:** identity を `AGENT_NAME` → pane metadata → exact tmux session の順で解決し、ORRERY Mail の liveness を確認します。確認済みの Claude identity を owner token で shell 側から再登録します。そのうえで、登録済み・儀式不要を明示した embedded task、提供 tool schema が示す bound proxy、raw/direct 接続の順に最初に一致した経路だけを使うよう案内します。embedded task は parent の有無だけで除外しません。shell 登録と raw MCP tool session の認証は別です。
- **経路の境界:** child proxy の設定 artifact は案内を具体化する hint にだけ使い、model に実際に提供された tool の説明と引数 schema を優先します。bound proxy では helper・再登録・token file 読取を指示せず、障害時も raw/helper へ自動 fallback させません。raw/direct の既存 identity だけ token-safe helper に進み、新規 raw 登録とは分けます。generic な登録失敗を stale token と断定しません。
- **raw/direct の登録後:** `fetch_inbox` と `whois` の引数 schema を確認します。従来の ORRERY Mail では `registration_token` を渡さず、token file も読みません。schema が `registration_token` を受け付ける場合だけ、最初の該当する呼び出しで token を渡します。

### `check-file-reservation.sh`

**instance scope（新しい方式・新規 install の既定）** では、通常ランタイムの編集フックが `$AGENTSTACK_HOME/protected-roots.json` を編集直前に読みます。有効な台帳が空なら予約は不要です。保護フォルダ内では `agentstack-protected-roots status --json --check-path <file>` が返す物理絶対パスを取得・確認・更新・解放に使います。台帳の欠落、破損、移行中は `PROTECTED_ROOTS_STATE_INVALID` で編集を拒否します。成功後の解放フックがあるツールは、編集中に台帳が変わっても事前に確認した予約 ID を解放します。Codex CLI の `apply_patch` は引き続き手動で解放します。

**project scope（古い方式・切替前の既存環境）** では、以下の従来の保護フォルダ設定・project key 解決が適用されます。

- **発火:** `Edit` / `Write` の直前。managed 起動（project scope）では、計算済み `AGENTSTACK_PROTECTED_ROOTS`（設定順の意図的な `AGENTSTACK_EXTRA_PROTECTED_ROOTS`、次に実際の起動 workspace）内だけ enforcement します。保護するかどうかは root との一致で決めますが、managed 起動の予約識別子は root に依存しない物理絶対 path とし、同じ file を別の起動 folder から編集しても衝突を検知します。managed hook は file/root の canonical path を比較します。direct session（古い方式）は、root 未設定時の project root fallback を含む従来の root/path 解決を維持します。新しい managed 起動は path 形式の namespace を追加保護 root と見なしません。旧 session の restart 前に[保護設定の移行](https://github.com/gyroid-eth/orrery/blob/master/docs/telemetry-configuration.md#reservation-の保護範囲と移行)を確認してください。
- **project key（古い方式・project scope 用）:** `AGENTSTACK_PROJECT_KEY` → `PROJECT_KEY` → `${AGENTSTACK_HOME:-$HOME/.agentstack}/env.sh` の `AGENTSTACK_PROJECT_KEY` → hook input の cwd の順で解決します。installed `env.sh` は shell として source せず、対象の `export AGENTSTACK_PROJECT_KEY=...` だけを literal として読みます。この共通 resolver は registration guard、session reminder、child cleanup、`agentstack-await-reply` も使うため、launcher を経由しない editor session でも install 時と同じ project を参照します。
- **identity:** `AGENT_NAME` を優先します。無い場合は `TMUX_PANE` で対象 pane の tmux session を明示取得し、pane metadata は一致確認にだけ使います。metadata と session が違う、placeholder、または解決不能なら HTTP を送る前に exit 2 で block します。untargeted な ambient tmux session は使いません。tmux 外の client でも、`register_agent` を呼んで `<runtime>/session_index/` に記録されていれば、hook input の `session_id` から identity を解決します（優先度は env → tmux → session index）。`session_id` は `[a-zA-Z0-9_-]` 以外を含むなら使わず、symlink の index entry は読みません。identity source が1つも無い session の扱いは下記「unmanaged session」に従います。
- **動作:** managed 起動では物理絶対 path、従来の direct session では相対 path / absolute path の両方で既存 reservation を renew-only 確認し、他者の有効な exclusive 予約との重複も read-only で照会します。重複時は予約者を理由に示します。owner `registration_token` は読み込まず tool arguments に送りません。legacy HTTP bearer は別の transport credential で、generated selector が `disabled` の native endpoint には送りません。0件なら非同期 commit を考慮して1回だけ再確認し、auto-acquire はしません。
- **判定:** 既存 reservation は exit 0、definitive zero、HTTP rejection、JSON-RPC error、MCP `isError=true`または非boolean、schema違反、malformed response、zero後のretry failureは exit 2 です。`isError` は省略または boolean `false` だけを成功として許します。exact identity と protected scope の確定後、**最初の照会**が transport unreachable の場合だけ運用上の fail-open があります。pathなしと protected root外は enforcement 対象外なので exit 0 です。
- **予約の取得:** managed `workspace-v1` の拒否文は、必要な物理絶対 path を示します。bound proxy の `reserve_files` にその path を渡し、更新・解放にも同じ path を使います（上流の `file_reservation_paths` 等の名前は二重に出しません）。相対予約を自動で絶対化する機能はありません。[共通 proxy の path 契約と更新手順](https://github.com/gyroid-eth/orrery/blob/master/docs/codex-app.md#agent-の利用手順)を参照してください。dsh/Hermes の native adapter と Codex の承認済み hook も同じ guard を使います。なお、bound proxy の予約 tool は `reserve_files` 系のままですが、親なし standalone の direct binding（`AGENTSTACK_PROXY_STANDALONE=1`、親なし）では `ensure_project` や contact 系を含む 28 個の tool も利用できます（親のある子と Codex App bridge は 11 個のまま。自動承認は 23 個で、`macro_contact_handshake` / `search_messages` / `summarize_thread` / `retire_agent` / `unretire_agent` の 5 個は自動承認外。最初の道具の一覧に失敗した client は `/mcp` でつなぎ直すまで 11 個のままです）。
- **deploy順:** strict identity版を既存sessionへ途中適用しません。cutover C5で全clientを`agent-start`経由でrestart/rebindし、exact identityを確認してからrepo版をliveへ同期し、予約あり/なしの両方向testを通します。

### macOS の同意ダイアログ

macOS の tmux 内では、Claude Code、Codex、dsh、Hermes、Antigravity CLI がシェル実行前に共通の [macOS consent guard](../hooks/macos_consent_guard.py) を参照します。直接の `screencapture`、`osascript` と、一般的な Python・Swift の Quartz 撮影を止めます。画面操作は Cua Driver、ブラウザーは chrome MCP または CDP service を使います。対象はシェルの実行位置と明示的に起動するスクリプトで、Linux と tmux 外では判定しません。

Claude 子はインストール済みの Bash hook を継承します。Antigravity は対話型と headless の両方で PreToolUse を設定します。headless の子 worktree に追跡済みの `.agents/hooks.json` がある場合は、プロジェクトの設定を保護するために起動を止めます。

**instance scope** の Antigravity CLI では、利用者設定のフックが直接起動時の編集を確認します。対話型の管理起動では、利用者フックが起動記録と管理フックを照合し、同じ編集の確認と解放を管理フックに任せます。管理指示は Claude・Codex と同じ共通 block を `~/.gemini/config/AGENTS.md` に書き、project scope でも instance scope でも子を含む全 session がそこから読みます。workspace 側には同じ指示を重ねません。

管理下の対話型 Antigravity CLI で Steer を使えるのは、1.5.21 以降の 1.5.x と 1.6.x の正式版です。1.7.0 以降は statusLine の入力待ち判定と送信操作を再確認するまで拒否します。

管理下の Antigravity 子エージェントで端末サンドボックスが無効の場合、起動・再開時に組み込みの URL 取得に `execute_url(*)` を許可します。`browser_mode` が `ego` や `off` の場合も対象です。`permissions.deny` または `permissions.ask` に同じ規則があれば追加しません。単独起動と Chrome DevTools MCP の許可条件は変わりません。

Codex は有効かつ人がレビュー済みの ORRERY plugin hook を使い、予約は core の共通判定で確認します。

### 共有フォルダで起動した子の作業範囲

親がいる子を `worktree: false`、`AGENTSTACK_CHILD_SANDBOX=off` で起動した場合、次の設定では起動ディレクトリの外という理由だけで ORRERY が編集やコマンド実行を拒否することはありません。各製品の承認設定と保護対象の予約チェックは引き続き適用されます。

| ハーネス | 適用される設定 |
| --- | --- |
| Claude Code | `sandbox.enabled=false` |
| Codex | `--sandbox danger-full-access` |
| dsh | 新規起動の既定は `danger-full-access`。個別の承認モードが優先されます。 |
| Hermes | `TERMINAL_ENV=local`。個別に Workspace を選んだ場合はその制限が優先されます。 |
| Antigravity CLI（対話型） | 編集ツールの対象と `run_command` 開始時の `Cwd` に外部パスを指定できます。 |

Antigravity では `worktree` が未指定または true の子と、サンドボックスが有効な子はこの2つのパスを起動ディレクトリ内に限ります。ただし `worktree` が未指定または true の子は、編集ツールで自分の会話の `scratch/`（`~/.gemini/antigravity-cli/brain/<会話ID>/scratch/`）にも書けます。このパス検査はコマンド開始後のディレクトリ移動を制限しません。共有子でも、インストール先・ランタイム・Git 管理領域や管理用設定ファイルの保護と、鍵の読み取り検査は継続します。

### tmux server の誤停止防止

管理起動のシェルツールは、`-L` または `-S` を指定しない `tmux kill-server` を実行前に拒否します。子のシェルが `TMUX` を継承している場合、`TMUX_TMPDIR` を設定しても共有 server が選ばれることがあります。隔離した server の作成と停止には、同じ `tmux -L <名前>` を使ってください。シェルで連結したコマンドも判定し、検索語や commit message 内の文字列は通します。

| Harness | 共通判定を呼ぶ経路 |
| --- | --- |
| Claude Code | インストール済みの Bash hook、または隔離起動が生成する Bash hook |
| Codex | ORRERY plugin のシェル鍵読取 hook。plugin を有効にし、人が `/hooks` で承認した状態で新しい Codex process を起動 |
| Antigravity/Gemini | 対話型の `guard`、または headless の `run_command` hook。headless の子 worktree に追跡済みの `.agents/hooks.json` がある場合は起動を停止 |
| dsh | ORRERY adapter の `tools/pre-execute` |
| Hermes | ORRERY plugin の `pre_tool_call` |

### `check-agent-registered.sh`

- **発火:** `Edit` / `Write` / `Bash` の直前。
- **動作:** `mark-agent-registered.sh` が作る `/tmp/.claude-agent-registered-<session_id>` を検査します。`/clear` などで `session_id` が変わると旧 flag は一致しないため、再登録まで保護対象 tool を block します。
- **例外:** launcher から `AGENT_NAME` を受け取る bot channel は再登録に必要な shell を使えるよう許可します。hook input に session ID がなければ fail-open です。
- **復旧手段の所在:** flag を書くのは `mark-agent-registered.sh` だけで、それは mail MCP の `register_agent` の PostToolUse です。したがって **この block を解除できるのは、その MCP を持つ session だけ**です。`agentstack-reregister` は flag を書かないので、この guard の解除手段ではありません（remote 側の登録を直す道具です）。

### reservation release hook 群

- **同じ座標系:** [`reservation-common.sh`](../hooks/reservation-common.sh) を `check-file-reservation.sh` と release hook が source し、endpoint、legacy bearer selector、identity、project key、protected root、相対/絶対 path を同じ規則で解決します。HTTP request は常に `Accept: application/json, text/event-stream` を付けます。
- **grace / debounce:** `release-file-reservation.sh` は `AGENTSTACK_RELEASE_GRACE_SECONDS`（既定90秒、旧 `FILE_RESERVATION_RELEASE_GRACE_SECONDS` も可）だけ待ってから [`release-file-reservation-worker.py`](../hooks/release-file-reservation-worker.py) が解放します。state は `$AGENTSTACK_RUNTIME_DIR/file_release_debounce/` にあり、次の edit は token を更新し、再予約 hook は state file を消して古い worker を no-op にします。
- **Bash・script での書込み:** Claude の予約 hook は `Edit` / `Write` だけが対象です。予約した file はそれらで編集してください。`Bash`・script・別 tool で書く場合は予約の確認も自動解放も働かないため、書き終えた直後に自分で解放します（bound proxy は `release_reservations`、raw/direct は `release_file_reservations`）。
- **欠損・障害:** worker が配布されていなければ同期の即時 release に fallback します。HTTP 406、接続不能、JSON-RPC / MCP error などの解放失敗は `$AGENTSTACK_RUNTIME_DIR/release-failures.log` に1行記録します。hook 自体は edit 完了や session 終了を失敗扱いにしません。
- **SessionEnd の境界:** `release-all-reservations.sh` は reservation だけを解放します。agent を retire しないため、crash / resume でも irreversible な identity 変更を起こしません。

### service outage と unmanaged session（2つの別々の問い）

guard は編集を止める前に、順に2つを問います。**混ぜると起動経路で開閉することになります**（healthy なサーバーでも raw client を通し、outage でも tmux client を止める、という実測がありました）。

**1. mail service は応答しているか（transport）**

応答していない間は、**どのクライアントでも登録は不可能**です。flag を書けるのは `register_agent` の PostToolUse だけで、その呼び出しは応答しない endpoint には通りません。同時に、誰も予約を取れず・確認もできません。

- 判定は endpoint への **HTTP HEAD 1回**（2秒 deadline）。結果は3値です
  - `reachable`: **何らかの HTTP 応答があった**（401 / 500 / 404 を含む）。「サーバーが no と言った」は「サーバーが無い」ではないので guard は閉じたまま
  - `unreachable`: 接続拒否、または **accept されたが期限内に応答が無い**。後者でも登録はできないので outage 扱いにします
  - `invalid`: endpoint が設定されていない、または URL として不正。**常に block**（authority の宛先の typo が authority を消してはならないため）
- endpoint の解決順は `AGENTSTACK_MCP_URL` → `MCP_URL` → インストール先の `env.sh`。launcher を経由しない client は installer の環境を持たないので、**固定ポートへ fallback しません**（別ポートで動く install を「停止中」と誤判定して guard を開いてしまうため）
- 警告に出す endpoint は scheme / host / port / path だけに切り詰めます（userinfo・query に秘密が入りうるため）
- `AGENTSTACK_MAIL_OUTAGE_POLICY=warn-open`（既定）: 通す。`systemMessage` で可視警告（10分バケットで再掲）し、毎回 JSONL に記録する。**flag も binding も作りません**。復旧後の次の呼び出しは再評価され、未登録セッションは再び block されます
- `AGENTSTACK_MAIL_OUTAGE_POLICY=block`: 拒否する。復旧手順（`agentstack-mailctl start` / `agentstack-doctor`）を示します
- **identity conflict は outage 中でも block** です。障害を identity の曖昧さの逃げ道にしません。両 guard が検査します（Bash は任意のファイルを書けるので、Edit/Write 側だけでは不十分）
- conflict の検査は **identity の優先順位解決とは別**の走査です。優先順位 resolver は `AGENT_NAME` があればそこで返すので、それ経由で聞くと名前つきセッションは何も検査されません。`AGENT_NAME` が binding と食い違う場合も conflict として扱います（どちらかが他方の名前で書くことになるため）
- **identity が解決できたセッションも同じ policy に従います**。予約の renew が transport failure で終わった場合も同じ handler を通ります（名前があるエージェントが、名前の無いセッションより無協調な書き込みを許されることはありません）

**2. このセッションに identity source があるか（identity）**

service が応答しているなら登録は可能なので、既定は**要求する**（block）です。`AGENTSTACK_UNMANAGED_SESSION_POLICY=warn-open` は「サーバーは動いているが、この client は協調に参加しない」という operator の明示的な opt-out です。

| identity / local state | transport | 挙動 |
|---|---|---|
| self binding あり・project 一致 | reachable | 通常の enforcement |
| 未 binding / flag 無し | reachable | block（`register_agent` を案内） |
| binding の有無を問わず | unreachable | `AGENTSTACK_MAIL_OUTAGE_POLICY` に従う |
| identity conflict | 全状態 | block |
| HTTP / auth / MCP / schema の拒否 | 応答あり | block（outage として扱わない） |
| 明示 opt-out | reachable | `AGENTSTACK_UNMANAGED_SESSION_POLICY` に従う（既定 block） |

**identity source が無いこと ≠ mail MCP を持たないこと。** IDE の agent panel から `register_agent` が成功した実績があります。hook の入力に client の MCP inventory を示す field は無いので（実測: PreToolUse の共通 input は9 key のみ）、判定できるのは endpoint が今この瞬間 reachable かどうかだけです。

両 guard は同じ順序で同じ判定を使います。片方だけ開けると、もう片方で同じ行き止まりに落ちるためです。

### `mark-agent-registered.sh`

- **発火:** `register_agent` MCP tool の PostToolUse。`tool_input` と error でない server response の両方が必要です。response の canonical name を取得できない場合に tool input の明示名へ fallback しません。
- **検証:** `name` が明示されていれば response の `name` と完全一致を要求します。別名、error response、入力または応答の解析失敗は `registration-failures.log` へ記録し、exit 2 で caller に返します。名前を省略した登録だけは response の生成名を採用します。
- **動作:** 検証後に `record-session-index.py` を**同期実行してから** registration flag を作ります（flag が先だと、登録済みなのに identity が未記録という窓ができ、予約 guard が誰を照合すべきか分からなくなるため）。現在が `pending-*`、既に同名、または env の `AGENT_NAME` と一致する場合だけ title helper を呼びます。
- **親子保護:** 親が child を preregister した PostToolUse でも、親 pane metadata を child identity に書き換えません。
- **保証境界:** PostToolUse は server call 後なので、拒否した別名 row を transaction rollback はしません。また `check-agent-registered.sh` は既存 `AGENT_NAME` を持つ channel を flag なしでも許可します。この hook の保証は「不一致を黙って受理せず、成功 state を新規作成しない」であり、全 session の後続操作を強制停止することではありません。

## 運用 helper と内部 library

以下は `settings.template.json` の event へ直接登録されません。caller と起動条件を明示して運用します。

| 実行ファイル | 呼び出し元 / 起動タイミング | 主な動作 |
| --- | --- | --- |
| [`record-session-index.py`](../hooks/record-session-index.py) | PostToolUse・SessionStart・Claude 再登録成功時に**同期**起動 | ORRERY Mail ID と Claude `session_id`、transcript、cwd、`project_key`、`registered_by` の exact mapping を atomic write。他人を登録した呼び出しは記録しない |
| [`prepare-codex-session-binding.py`](../hooks/prepare-codex-session-binding.py) | Codex CLI launcher が ORRERY Mail 登録後、CLI 起動直前に実行 | server 応答由来の project・数値 agent ID・name・program に fresh `launch_id` を加える。child は非秘密の launch origin / MCP profile も加え、今回の receipt 期待を atomic write |
| [`record-codex-session-index.py`](../integrations/codex_app/plugin/scripts/record-codex-session-index.py) | 公式 Codex `SessionStart` payload を plugin runner が同期入力 | payload の `session_id` と rollout header ID を照合し、同じ `launch_id` の current launch だけを Codex session index として atomic write。検証済み `child` / `standalone` provenance も receipt へ引き継ぐ |
| [`resolve-agent-name.sh`](../hooks/resolve-agent-name.sh) | identity が必要な reminder、reservation、cleanup helper が source | env → exact tmux session → session index（caller が `AGENTSTACK_SESSION_ID` を渡した場合）の順で identity を解決 |
| [`spawn_child.sh`](../hooks/spawn_child.sh) | `/delegate` または dashboard の `POST /api/spawn`（cockpit とスマホの New Agent が使う）が child 起動時に明示実行 | identity、token、task mail、reservation、tmux、Claude / Codex、worktree、readiness を一つの launch transaction にまとめる |
| [`spawn_gemini_child.sh`](../hooks/spawn_gemini_child.sh) | 親 agent や CLI から Gemini（Antigravity）子を委任起動するときに実行 | 事前登録・worktree 作成・予約を行い、`spawn_gemini_preregistered.sh` へ引き渡す |
| [`spawn_gemini_preregistered.sh`](../hooks/spawn_gemini_preregistered.sh) | Dashboard または `spawn_gemini_child.sh` が事前登録済み Gemini を起動するときに実行 | 親なし／委任 Antigravity セッションの専用設定・MCP・hook を用意し、`agy` の対話または stream-json 実行を管理 |
| [`cleanup-child-agent.sh`](../hooks/cleanup-child-agent.sh) | `spawn_child.sh` が起動した child の REPL command が終了した直後 | reservation release と remote identity retire を確認後、managed list / state / credential / MCP config を整理。失敗時は state と資格を保持し非0 |
| [`monitor_child_agent.sh`](../hooks/monitor_child_agent.sh) | `/delegate` の親が監視頻度ごとに一回ずつ実行 | tmux pane を採取し、完了、session 消失、permission prompt、stasis、任意の danger pattern を判定して exit code で返す |
| [`watch_agent_mail_signals.sh`](../hooks/watch_agent_mail_signals.sh) | 主経路は OS サービス（macOS の `org.agentstack.mail-watcher` launchd / Linux の systemd ユニット）。未稼働時のみ launcher 登録処理が `mail-watcher` tmux session へフォールバック | ORRERY Mail signal を監視し、対象と完全一致する agent tmux session へ通知文と `C-m` を注入 |
| [`check-codex-file-reservation.py`](../hooks/check-codex-file-reservation.py) | Codex ORRERY plugin の `PreToolUse`（`apply_patch`・shell 書き込み）が実行 | patch 本文や shell 書き込み先を抽出し、共通の `check-file-reservation.sh` で予約を確認 |
| [`codex_shell_targets.py`](../hooks/codex_shell_targets.py) | `check-codex-file-reservation.py` が import | シェルコマンドを実行せずにリダイレクト・`tee`・`sed -i` の書き込み先パスを抽出 |

上記のほか、`hooks/` には event hook・launcher・dashboard が共有する内部 library / worker があります。

| カテゴリ | 実行ファイル | 主な役割 |
| --- | --- | --- |
| 予約・境界 | [`reservation-common.sh`](../hooks/reservation-common.sh) · [`instance-reservation.py`](../hooks/instance-reservation.py) · [`check-reservation-conflicts.py`](../hooks/check-reservation-conflicts.py) · [`release-file-reservation-worker.py`](../hooks/release-file-reservation-worker.py) · [`project-context.sh`](../hooks/project-context.sh) · [`installed-env.py`](../hooks/installed-env.py) · [`session-identity-policy.sh`](../hooks/session-identity-policy.sh) | 予約の共通解決・instance scope 台帳参照・衝突証明書検証・遅延解放 worker・`env.sh` リテラル読取・未管理 session 方針 |
| シェル guard | [`deny-llm-key-read.py`](../hooks/deny-llm-key-read.py) · [`macos_consent_guard.py`](../hooks/macos_consent_guard.py) · [`tmux_server_guard.py`](../hooks/tmux_server_guard.py) | モデル鍵参照の読取拒否・macOS 同意ダイアログ誘発コマンド拒否・`-L`/`-S` なし `tmux kill-server` 拒否 |
| 起動・再開・道具 | [`child_resume.py`](../hooks/child_resume.py) · [`child_tools.py`](../hooks/child_tools.py) · [`claude_chrome_policy.py`](../hooks/claude_chrome_policy.py) · [`screen_state.py`](../hooks/screen_state.py) · [`ego_launch_environment.sh`](../hooks/ego_launch_environment.sh) · [`claude-child-bin.sh`](../hooks/claude-child-bin.sh) · [`codex-bin.sh`](../hooks/codex-bin.sh) · [`claude-initial-task-status.py`](../hooks/claude-initial-task-status.py) · [`codex-initial-task-status.py`](../hooks/codex-initial-task-status.py) · [`gemini_interactive.py`](../hooks/gemini_interactive.py) | 子の再開状態・道具選択・Chrome/画面/ego lite 起動設定・CLI バイナリ解決・初回タスク確認・対話 Antigravity 起動と Steer 証明 |
| Native harness・観測 | [`harness_child.py`](../hooks/harness_child.py) · [`native_connections.py`](../hooks/native_connections.py) · [`native_server_models.py`](../hooks/native_server_models.py) · [`native_web_search.py`](../hooks/native_web_search.py) · [`opencode_go_models.py`](../hooks/opencode_go_models.py) · [`llm_secret_reader.py`](../hooks/llm_secret_reader.py) · [`notification_key.py`](../hooks/notification_key.py) · [`pane-name.py`](../hooks/pane-name.py) | dsh / Hermes 起動設定・接続定義・モデル一覧・検索設定・非秘密資格読取・通知キー導出・tmux pane 名管理 |

### `record-session-index.py`

PostToolUse payload から ORRERY Mail の数値 ID、canonical name、Claude `session_id`、transcript path、cwd を取り出し、`$AGENTSTACK_RUNTIME_DIR/session_index/<agent_id>.json` へ一時 file + `os.replace` で書きます。record は `schema_version: 2` と `binding_kind: "self"` を持ちます。**呼び出し元が別の agent を登録した場合（親による child 登録）は record を書きません** — この index は dashboard の resume と guard の identity 解決の両方に読まれるので、読む側で除外するのではなく、書かない方が誤用の余地が残りません。dashboard はこの exact mapping を session resume に優先し、古い session だけ heuristic へ fallback します。入力不備や I/O failure は registration を妨げない quiet no-op です。

SessionStart の shell 登録成功時も、同じ writer にその event の payload を渡します。Mail 不在や credential 不足で登録できなかった場合、名前が解決済みで `CLAUDE_ENV_FILE` があれば、session ID・transcript・cwd・名前・project を `AGENTSTACK_CLAUDE_SESSION_CONTEXT` として後続の Bash に引き継ぎます。値は shell quote し、credential は含めません。通常の登録成功時は既に receipt があるため、この回復用 context を空にするだけで追加の Python は起動しません。回復用 context の記録と消去はローカルで完結します。

同じ session の Bash で `agentstack-reregister <name> claude-code` が成功したときだけ、この context と現在の identity・project が一致することを再確認し、現在の SessionStart payload から receipt を書きます。他人の再登録、identity conflict、別 project、失敗した登録では receipt を更新しません。remote 登録は成功しても receipt を書けなければ、exit 0 と登録成功の stdout を維持しつつ stderr に `stage=session-receipt reason=binding-not-written` を出します。未 enroll の identity は引き続き operator による credential 復旧が必要です。`CLAUDE_ENV_FILE` がない起動や更新前に開始した session は自動補修できず、古い receipt や transcript 検索からの推測も行いません。dashboard の self receipt 検証・古い receipt の拒否は変更しません。

### Codex CLI session binding helper

`prepare-codex-session-binding.py` は launcher が取得した正式な登録情報を `$AGENTSTACK_RUNTIME_DIR/codex_launches/<agent_id>.json` に記録します。`launch_id` は起動ごとに新しく、`binding_expected` と起動種別を含みます。Codex child では `launch_origin: child` と `codex_mcp_profile: inherit | orrery-only` も明示し、recorder が数値 ID・name・project・provider と一緒に bound receipt へコピーします。これらは非秘密で、owner credential を含みません。prepare は CLI 起動前の必要条件で、helper が無い、lock を作れない、または metadata を atomically 保存できない場合、launcher は新しい CLI を開始しません。これにより旧 launch / receipt を新 run の成功として残しません。pre-register helper と dashboard の `POST /api/spawn` は数値 ID を token とは別の非秘密 sidecar に残し、`spawn_child.sh` が child state へ取り込むため、名前による DB 再検索や親の一般 env を identity 根拠にしません。

`record-codex-session-index.py` が identity に使う runtime 値は SessionStart stdin の `session_id` だけです。`CODEX_THREAD_ID`、`CODEX_SESSION_ID`、cwd、時刻、候補数は使いません。payload path の実体が通常 file で、先頭 `session_meta` ID が一致し、launch metadata の project・数値 ID・name・program と launcher がこの process に渡した `launch_id` がすべて一致したときだけ `provider: codex` の receipt を書きます。provenance は launcher が `standalone`、または `child` と有効な MCP profile の組を明示した場合だけコピーし、矛盾する metadata は invalid binding として拒否します。receipt は通常 cleanup が削除する state / token / child home の外に残るため、dashboard は cleanup 済み child、製品起動の top-level session、origin 不明の session を名前から推測せず区別できます。provenance 導入前の receipt はどちらにも昇格しません。recorder は trusted plugin runner と同梱し、index の runtime root は launch metadata path から導出します。login shell が親の `AGENTSTACK_RUNTIME_DIR` を復元しても保存先をすり替えられません。内蔵 subagent event は別 CLI process ではなく root ID を共有するため除外します。

この recorder は `agentstack-codex-app` の SessionStart hook plugin が導入・有効で、かつ Codex でその lifecycle hooks が承認されている場合にだけ呼ばれます。Codex CLI と既存の Codex home がある環境では、core install/update が local marketplace と plugin を `codex plugin` 経由で登録・更新します。disabled の plugin は自動で有効化せず、hook の承認も自動化しません。有効かどうかは Codex の `config.toml` の値で判断します。レビュー待ちの場合は、Codex の `/hooks` で現在の ORRERY hooks をレビューして承認します。有効な plugin を持つ legacy の子は、tmux セッションを開く前に、子が使う Codex home の承認状態を確認します。plugin が無い/disabled の子は起動を止めず、stderr・doctor・Reader の理由で知らせます。plugin cache に置くのは、plugin の定義、`hooks.json` と、install 先の script を呼ぶだけの小さな launcher です。hook script、`hook_entry.py`、MCP server、daemon、schema は install 先から実行するので、これらの更新では cache が変わらず、再承認は要りません。`hooks.json` や launcher、install 先の場所が変わると、再承認が要ることがあります。`coordinate` skill は plugin に含めず、installer が `~/.codex/skills/coordinate` にリンクします。同じ名前の skill が既にあれば変更しません。

launcher と recorder は同じ agent-ID lock を取ります。launch metadata は最初の `session_id` を一方向に claim し、別 ID を一度でも検出するとその generation を競合状態に固定します。各 callback は fresh receipt nonce を launch metadata に先に書き、index は同じ nonce を持つときだけ有効です。したがって index の削除に失敗しても古い receipt は通らず、新 launch まで別 ID、`clear`、再入力、`compact` で自動復旧しません。新 launch を記録した後に旧 callback が遅着しても current `launch_id` と一致せず、現在の receipt を上書きしません。SessionStart hook 自体は fail-open で CLI を止めませんが、`no_transcript`、`id_mismatch`、`write_failed` 等を launch metadata / stderr に残します。dashboard は約10秒の表示猶予後も current receipt が無ければ詳細表示に `? UNBOUND`、明示的に履歴保存なしなら `— NO HISTORY` を表示し、理由は History tab だけに出します。

### `resolve-agent-name.sh`

source 専用 helper で、`RESOLVED_AGENT` と解決 source を caller へ返します。優先順位は `AGENT_NAME`、次に`TMUX_PANE`で明示した pane の exact tmux session、最後に session index です。session index を使うのは caller が `AGENTSTACK_SESSION_ID` を渡した場合だけで、`schema_version: 2` かつ `binding_kind: "self"` の record に限り、`AGENTSTACK_LOOKUP_PROJECT_KEY` が与えられていればその project と exact match した record だけを採用します。同一 session に複数の identity が結び付いていれば時刻で選ばず `identity-conflict` を返します。pane metadata は権威ではなく一致確認にだけ使い、不一致なら`identity-conflict`を返します。`pending-*`、`warm-*`、`claimed-*`、`mail-watcher`はidentityと見なしません。pane指定なしでambient tmux sessionを照会せず、解決不能時は空文字を返してcallerが境界を適用します。

### `spawn_child.sh`

`--resources` による対象宣言を既定で必須にし、競合を確認してから child を起動します。Claude / Codex、model、pre-registered identity、child-owned token file、per-child MCP proxy、任意 worktree に対応します。tmux REPL が ready または早期終了と判定されるまで待ち、正本 task を注入します。引数 / server / worktree failure は exit 1、resource 未宣言は2、reservation conflict は21です。通常は直接叩かず、[/delegate](https://github.com/gyroid-eth/orrery/blob/master/docs/launchers.md#delegate) または dashboard から利用します。

`AGENTSTACK_CHILD_DEFAULT_TOOLS` は、CLI で `--base` / `--tools` / `--codex-mcp` を、標準の `/api/spawn` で `base` / `tools` を省略した Claude・Codex・dsh・Hermes の新規起動に適用します。最終の作業フォルダと provider で確認して使えない既定項目だけを外し、spawn 出力と最初の指示に残します。明示選択と resume は既存の fail-closed 経路です。[既定の道具](https://github.com/gyroid-eth/orrery/blob/master/docs/delegation.md#installer-の既定の道具)。

子の My Browser と一時ブラウザー用に自動生成する Chrome DevTools MCP は `1.10.1` に固定し、リリース時に `tools/list` と分類表を確認して固定版を更新します。

My Browser を明示するには `--tools browser-mode:personal,browser-personal:<id>` を使います。ID は Google Chrome の `chrome`、Brave Browser の `brave`、Microsoft Edge の `edge` です。従来の My Chrome は Chrome のデータフォルダーだけを探索していました。ブラウザーを明示すると、起動前の確認と MCP が同じブラウザーの安定版の `DevToolsActivePort` を参照します。macOS では macOS の Node.js、WSL2 では Windows の Node.js を使います。macOS と WSL2 のどちらでも 3 ブランドすべてを選べ、接続できない場合は readiness の理由を表示します。選んだブラウザーの Inspect ページでリモートデバッグを有効にし、接続許可を求められたらブラウザー上で応答します。従来の Claude 拡張機能は `--claude-chrome` または device 指定を使います。Temporary には専用の一時データフォルダーを使います。

Temporary は Chrome、Chromium、Brave、Edge、Vivaldi の順に探します。macOS では `/Applications` と `~/Applications`、Linux と WSL では `PATH` を確認します。自動探索で `/Applications` の Chrome が見つかった場合は Chrome DevTools MCP の既定の起動方法を使います。`~/Applications` の Chrome などは実行ファイルを `--executablePath` に渡します。Temporary は常に `--isolated` で起動し、専用のデータフォルダーを使います。

実行ファイルを固定するには、`${AGENTSTACK_HOME:-$HOME/.agentstack}/env.sh` に絶対パスを書きます。記入例は `export AGENTSTACK_TEMPORARY_BROWSER_EXECUTABLE='/Applications/Brave Browser.app/Contents/MacOS/Brave Browser'` です。ランチャーの環境変数に同じ項目があれば優先します。WSL では Linux 側の実行ファイルを指定します。空なら自動探索します。パスが存在しない、相対パス、実行不可の場合は、起動カタログに理由を表示して自動探索に戻ります。

Claude in Chrome の起動時の質問は、子の端末を開いたまま デスクトップクライアント の「need you」に表示します。端末で利用者が答えると、Claude は起動時に受け取った依頼を続けます。

Claude が `AskUserQuestion` で選択肢つきの質問をした場合も、端末を開いたまま待ちます。回答するまで初回タスクの未開始通知は送らず、回答後に続きを確認します。transcript の行が改行される前に書き出された場合も、その行が完全な JSON ならすぐ読みます。

### `cleanup-child-agent.sh`

child の Claude / Codex command の後段へ連結され、REPL が戻った時だけ実行されます。全 reservation を release し、child owner token で identity を retire します。remote release / retire と managed-list 更新は従来どおり best-effort で試し、その後に local child state を片付けます。

`AGENTSTACK_CHILD_RESUME_RETENTION_DAYS=0` の Claude / Codex child は state、token、MCP config、分離 home を全削除します。既定の Claude / Codex child は MCP config、home、proxy runtime を削除しますが、schema version、`retired_at`、`resume_expires_at`、非秘密 provenance を含む state と canonical owner credential を0600で保持します。保持処理が安全に完了しない場合は credential を推測で削除せず、明示 recovery / purge 用に private state を残して非0で終わります。bound session receipt と transcript はどちらの cleanup / purge の対象にも含みません。

共有 `child_resume.py` helper は fresh spawn / resume の state 準備、private material の検証、current source home からの child home 再生成、期限切れ maintenance、明示 purge を同じ lock と判定で行います。Codex の子の home を作る前に利用者の Codex home（`CODEX_HOME`、未指定なら `~/.codex`）に `sessions/`・`history.jsonl`・`session_index.jsonl` を作り、子からは symlink で共有します。既存の記録は上書きしません。子としてしか Codex を使わない初回環境でも、記録は cleanup 後に残ります。旧 home などに実体の `sessions/` が残っていた場合、cleanup は会話の記録が失われる旨と対象パスを stderr に警告してから削除します。operator 向け入口は `agentstack-purge-child-resume <agent>` と `agentstack-purge-child-resume --expired` です。`agentstack-doctor` は期限切れを報告するだけで、この helper の purge を呼びません。

dashboard は30秒間隔で子の終了状態を確認します。終了処理を通らずに停止した子は、起動や再開から60秒が経過し、tmux セッションや生きている lease が見つからず、保留中の登録・移行・道具変更がなく、保存済みの認証情報が一致した時点で、再開用の状態を修復します。今のマシン起動中に書かれた状態は、別の tmux サーバーに残っている子を保護するため、端末に接続されたプロセスに子の名前がないことも確認します。子が起動した端末のない GUI アプリやサーバーは再開を妨げません。プロセスの有無を判定できない場合は修復を見送ります。中断された再開の保持期限は元のままです。ORRERY Mail の復帰は実際に再開するときに行います。

ダッシュボードの毎時の期限切れ削除と `agentstack-purge-child-resume --expired` は、tmux セッション、生きている lease、端末に接続された子のプロセスを調べ、停止が確認できた子だけを削除します。最後の lease 確認は、資格を削除する処理と同じ lock の内側で行います。

端末から保持期間内の Claude の子を再開する際は、SessionStart が Mail の退役を解除する前に `resume_in_progress_at` を記録します。退役解除に失敗した場合はマーカーを取り消します。

これは Claude Code `SessionEnd` hook ではありません。`SessionEnd` は crash や resume でも発生しうるため、remote identity の retire をその event へ結びつけていません。

### `monitor_child_agent.sh`

常駐 daemon ではなく one-shot monitor です。親は risk に応じた cadence で繰り返し呼びます。exit code は `0` 継続、`10` shell return、`11` session 消失、`20` warning、`30` soft stop、`40` process group を `SIGSTOP`、`50` session kill です。

dangerous command pattern の検査は `AGENTSTACK_MONITOR_DANGER_CHECK=1` のときだけ有効です。一方、pane output が反復して変わらない stasis は常に数え、Escape / `C-c` → freeze → kill と段階的に escalation します。

### `watch_agent_mail_signals.sh`

macOS では `fswatch`、Linux では `inotifywait` があれば、signal の書き込みや一時ファイルからの rename をイベントで検出します。対応するツールが無ければ2秒 polling を使います。runtime の delivery state と短期 lease で同じ `(agent, message)` の重複注入を抑えます。配送成功時は per-message signal を削除し、legacy signal は `fetch_inbox` が消します。session一覧で宛先不在を確認した場合は、その通知signalだけを削除して再試行を止めます。Mail本体やinboxは変更しません。timeout・権限エラーなど不在を確定できない失敗とheadless配送の失敗は再試行します。読み取り後に更新されたlegacy signalは削除しません。leaseのguardは固定256個を共有し、標準の`mail-watcher.log`はscan時に5MiBを超えていれば末尾5MiBを`.1`へ残して同じfileを切り詰めます。配送後も受信者フォルダを残し、Linux では既存の inotify watch を次の配送に使います。periodic scan（macOS は30秒、Linux は2秒）は、新規フォルダへの watch 登録前に届いた signal などの取りこぼしを救済します。古くて session が無い signal の health 判定と任意の片付け方は [トラブルシューティング](https://github.com/gyroid-eth/orrery/blob/master/docs/telemetry-troubleshooting.md#mail-watcher-が-yellow--red) を参照してください。

guard方式の変更を反映する更新では、旧watcherと配送workerを通常の管理元で停止してから新しいwatcherを起動します。古いguardは自動削除しません。片付ける場合も、旧workerが動いたままlockを削除しないでください。

配送先は agent 名と完全一致する tmux session だけです。bare shell や無関係 session を避け、通知 text を literal send した後、submit を別 call の `C-m` で送ります。tmux call は timeout 付き worker に分離し、server stall が watcher 全体を止めないようにします。同じ通知を 3 回保留すると、watcher log に宛先・メッセージ ID・理由を記録します。その後に理由が変わった場合にも記録します。

Claude Code の会話圧縮中は貼り付けと送信を待機します。貼り付け済みの通知を入力欄で照合できる場合は、次の試行で送信を再開します。編集中の下書きはそのまま残ります。更新前から残った折りたたみ通知や、画面がスクロールして末尾しか見えない通知は、`mail delayed` で宛先を確認し、端末で本文を確かめてから手動で送信してください。

照合できた通知が3分以上滞留すると、dashboard と デスクトップクライアント に宛先が表示され、親エージェントへの Mail またはデスクトップ通知を試みます。デスクトップ通知を出せない PC（WSL など）では付箋を1枚出し、通知がまた届くようになると閉じます。付箋も出せなかった場合は、1分以上あけて再試行します。端末に入力欄が見つからず同じ通知が3回以上保留された場合も、同じ経路で1回知らせます。許可や質問などの確認画面で止まっていると判別できる間は、この知らせを出しません。

端末への送信試行ごとに、同じ `attempt` を持つ3行の `Submission` を watcher log に記録します。`paste` は tmux への貼り付け、`submit` は送信キー、`confirm` は入力欄の確認結果です。`sent` は tmux がキー送信を受理したことを示します。`empty_stable` は入力欄が空になったことを確認できた状態で、`empty_unconfirmed` は一時的に空に見えた状態です。記録項目は宛先、メッセージ ID、試行 ID と各段の結果です。

## Codex との違い

Codex CLI の optional ORRERY plugin に、`PreToolUse` / `^apply_patch$` の予約 guard があります。Codex の `tool_input.command` に入る patch 本文から、Add / Update / Delete の全 path と Move の移動元・移動先を取り出し、payload の絶対 cwd で解決して [`check-file-reservation.sh`](../hooks/check-file-reservation.sh) に渡します。header と filename は Codex 0.159.2 の状態別規則に合わせ、先頭空白名を保持し、Add/Delete のインデント付き header と Update の context を区別します。Environment 選択 header は拒否します。Delete と Move 元は親 directory を解決した entry、書き込みは参照先の物理 path を確認します。休眠中の global mode は server が最終 symlink を参照先に正規化するため、その entry の削除を拒否します。

専用 adapter は path の取り出しだけを行い、identity・保護 root・自己予約の renew-only 確認・zero の1回 retry・unmanaged/outage policy は Claude と同じ実装です。`renew_file_reservations` の同じ応答で自己予約と他者の ACTIVE exclusive 衝突を確認し、重なれば予約者を理由に示して拒否します。Mail は有効期限内の予約だけを更新し、同じ transaction で衝突を照合します。失効した予約は取得し直してください。project mode の保護ルートは、綴りが異なる場合も既存ディレクトリの同一性で照合します。`conflict_check` に version・project・検査した paths・衝突を返します。

pattern の正本は Mail の `_patterns_overlap` だけです。hook に照合実装を複製せず、directory pattern・double star・slash 正規化・文字 class・Unicode を実 Mail HTTP と両 guard で確認します。到達した Mail の照会拒否・不正応答・scope 不一致は fail-closed です。renew は redirect を追わず、最初の HTTP 応答を受けた後の本文読取失敗も拒否します。応答前の通信不能は identity の有無を問わず既存の `AGENTSTACK_MAIL_OUTAGE_POLICY` に従います。`warn-open` は可視警告つきで許可し、`block` は拒否します。definitive zero 後の retry 失敗は引き続き拒否します。unmanaged policy と休眠中の global mode の既存 policy は変更しません。共有 context 解析は指定時の `AGENTSTACK_PYTHON` を使い、起動や解析の失敗を「対象なし」の許可に変えません。休眠中の global mode は既存の共通 client と server の coverage / 排他制約を使います。

**配備順序:** この hook には更新済みの Mail が必要です。Mail の更新を先に行い、その後に hook を配備してください。新 hook × 旧 Mail は `conflict_check` 欠落として拒否し、Mail の更新を案内します。旧 hook（#269 より前）× 新 Mail は追加 field を無視して従来どおり動きます。resource は引き続き非公開で、予約の一覧を hook 用に公開しません。

Codex は guard の exit 2 と stderr を編集前の拒否として扱います。対象のうち1つでも必要な予約が無ければ tool call 全体を実行しません。予約照会の上限は編集全体で25秒（外側の30秒 hook 制限より前に終了）で、超過時は何件目の確認で止まったかと予約確認・分割編集の案内を出します。作業が終わったら Codex の予約を明示的に解放します。

### 管理された Codex CLI の shell 書き込み

shell hook は、ファイルへの直接の出力リダイレクト、`tee` の出力先、`sed` のインプレース編集とバックアップを確認します。コマンド置換の中も確認し、未引用のヒアドキュメントで展開されるコマンドも対象です。保護 root 内の各ファイルを物理 path で予約し、コマンドに絶対 path をリテラルで指定してください。Codex 0.159.2 はコマンドの作業ディレクトリを hook に渡さないため、相対 path や展開が必要な出力先は拒否します。相対 path でパッチを適用する場合は native `apply_patch` を使えます。対象形式のリモート書き込みと分かる場合、ローカル予約で検証できないため拒否します。

バックアップを作る場合は `sed -i.bak` のように接尾辞を明示してください。バックアップが不要な場合は macOS で `sed -i ''`、GNU sed で `sed --in-place` を使えます。BSD sed と GNU sed で次の引数の解釈が分かれる曖昧な `-i` 構文は拒否します。

読み取り、入力リダイレクト、ファイル記述子の複製、標準ストリームや `/dev/null` への出力に予約は不要です。スクリプト、インタープリター、上記以外の shell 操作で書き込む場合は明示的に予約してください。shell hook は管理された CLI 起動に適用されます。管理外の shell はそのまま利用でき、古い core と組み合わせた場合は更新案内を表示します。モデルの鍵読取 guard は別の hook として承認します。

保護が有効になるのは plugin が導入・有効で、**現在の hook 定義を人が `/hooks` でレビュー・承認した新しい Codex process**だけです。core を更新し、[plugin-only refresh](https://github.com/gyroid-eth/orrery/blob/master/docs/codex-app.md#core-更新後の既存-plugin-refresh) 後に現在の hook 定義を確認してください。起動や更新は hook を自動承認しません。`agentstack-doctor` は読み取り専用の `hooks/list` で、`apply_patch` と管理された shell の hook の承認状態を個別に報告します。警告時は編集前に予約を明示的に確認してください。 必須の core ファイルが未配備なら、信頼済みの hook も非稼働として表示します。

2026.12.22 以前から更新すると、PC ごとに1回、`/hooks` での再承認が必要です。plugin に入る hook のスクリプトが、導入済みの本体を呼ぶだけの短いものに変わるためです。以後は本体のスクリプトやスキルが更新されても承認は残り、hook の定義か plugin 内のスクリプトが変わったときだけ再承認します。

公式 `SessionStart` hook は引き続き履歴 receipt に使います。Claude Code の registration `PostToolUse` とは別で、`mark-agent-registered.sh` は走りません。`agent-start-codex` は bootstrap で identity 登録、tmux rename、launch expectation を済ませ、予約済み child/resume と reregister は応答名不一致で停止します。direct spawn は警告後に応答名を採用し、raw MCP 登録は自動検出されません。managed `~/.codex/AGENTS.md` の reserve / renew / release 指示は引き続き必要です。mail watcher と ORRERY Mail registry は両 CLI 共通です。

Codex Desktop はさらに別の plugin hook / Bridge lifecycle を使います。詳しくは [Codex App 統合](https://github.com/gyroid-eth/orrery/blob/master/docs/codex-app.md)を参照してください。

### plugin を更新したら `/hooks` で承認し直す

ORRERY plugin の `PreToolUse` は次の 3 つです。plugin の更新で hook の定義か plugin 内の launcher が変わると、Codex は承認をやり直すよう求めます。そのときは Codex の `/hooks` で ORRERY の hook をすべて承認し、新しい Codex process を起動してください。承認するまで、これらの確認は働きません。

| matcher | 確認すること |
| --- | --- |
| `apply_patch` | patch で書く file の予約 |
| shell（`Bash`・`exec_command`・`shell_command`・`shell`） | 出力リダイレクト・`tee`・`sed` のインプレース編集で書く file の予約 |
| shell（同じ 4 つ） | model の鍵の読み取りと、`-L` / `-S` のない `tmux kill-server` を拒否 |

Codex の子で「Hooks need review」を一度承認すれば、以後の子では聞かれません。hook の中身が変わったときは、一度だけまた聞かれます。子の承認を利用者の config へ引き継ぐのは、Codex が返す現在の hook の hash と一致するときだけです。現在の hash を確認できないときは書きません。終わった子の home に残った古い承認が、`/hooks` で付けた新しい承認を上書きすることはありません。

## 関連文書

- [インストール](https://github.com/gyroid-eth/orrery/blob/master/docs/telemetry-install.md)
- [Launcher と identity / Skills](https://github.com/gyroid-eth/orrery/blob/master/docs/launchers.md)
- [Codex App 統合](https://github.com/gyroid-eth/orrery/blob/master/docs/codex-app.md)
- [設定](https://github.com/gyroid-eth/orrery/blob/master/docs/telemetry-configuration.md)
- [トラブルシューティング](https://github.com/gyroid-eth/orrery/blob/master/docs/telemetry-troubleshooting.md)

## 過去の会話を探す `orrery-find`

```bash
~/.agentstack/bin/orrery-find 付箋                 # 直近 30 日・新しい順に 20 件
~/.agentstack/bin/orrery-find 付箋 色 --since all  # 全部の日から、両方の語を含む発言
~/.agentstack/bin/orrery-find --open ID            # 見つけた発言の前後
```

Claude Code・Codex・Antigravity・dsh・Hermes が残した、この機械の自分の記録を読むだけです。索引・写し・検索した語の記録は作りません。45 秒で止まり、その時は `NOT FINISHED` の行に、残りの記録の数と続きの打ち方を出します。続きは残りの記録だけを探し、`--limit` で切った当たりは出ません（`--seconds` で変えられます。読み始めた 1 記録は最後まで読みます）。同時に打つと 1 つずつ動き、順番が来なければ `NOT SEARCHED` と出ます。
探すのは人とエージェントの発言で、ツールの出力は含みません。`--agent`・`--harness`・`--from user|agent|mail|auto`・`--limit` で絞れます。
鍵らしい部分は `[hidden]` にしますが、形から見分けるので、すべては防げません。Demo は端末の会話文を隠しません。画面を見せている間は使わないでください。
終了コードは、0 が見つかった、1 が無い、2 が使い方の誤り、3 が「見つからないが、まだ読み終えていない、または読めない記録や、名前の分からない記録に当たりがある」か、命令の失敗です。読めなかった記録の件数と理由は `NOT READ` の行に、`--agent` で名前が分からず出さなかった件数は `NOT SHOWN` の行に出ます。
全角と半角、大文字と小文字、改行と空白は同じに扱います。ただし、日本語の語の途中に改行がある所は見つかりません。

## 決定的daemonのlocal entry

[daemon-agents.md](daemon-agents.md) の新しいoperator専用CLIは、既存bound proxyとagentstack-await-replyの共通wait primitiveを使います。通常のlifecycle hookやchild registrationは変更しません。live配備は別承認です。

Codex plugin の対象 hook だけを承認する API と未確認時の `/hooks` 案内は [導入処理の再利用](codex-plugin-lifecycle.md#hook-の定義確認と信頼) に記載しています。

`reservation-common.sh` は `$AGENTSTACK_HOME/connections/local.json` が存在する場合に `instance-reservation.py`（`$AGENTSTACK_HOME/protected-roots.json`）を自動で呼び出します（project mode では従来の resolver を使います）。絶対 path の正規化と予約 adapter の設計は[絶対 path の予約](absolute-reservations.md)を参照してください。

ORRERY に参加する Claude Code の SessionStart は、指示ファイルの移行で確認が必要なファイル、警告の種類、利用者が行う確認手順を表示します。bare session の Mail 登録は行わず、編集 guard の方針は保持します。[指示ファイルの移行](https://github.com/gyroid-eth/orrery/blob/master/docs/instruction-migration.md#legacy-blocks)

## ローカルモデルの鍵をagentのshellから読まない

Claude の Bash、Codex、dsh、Hermes は共通の `deny-llm-key-read.py` を使います。
Codex の plugin は、shell hook の `Bash` と従来の shell ツール名に一致します。
更新した hook 定義は、利用者が `/hooks` で確認・承認すると有効になります。

macOS と WSL では、ORRERY が Codex の起動・再開用 HOME に
`rules/orrery-child-shell-guard.rules` を生成します。Mac では
`screencapture`・`osascript` の直接実行と `security find-generic-password`、
WSL では `secret-tool lookup`・`secret-tool search` の直接実行を拒否します。
既存のユーザー rules は併用できます。この policy は生成された Codex の中で働き、
ORRERY 自身の unlock や他のハーネスの key_cmd はその外で動きます。
Codex は起動時に rules を読み込み、hook の承認操作は不要です。
Quartz の呼び出しや別のスクリプトの内部は接頭辞ルールの対象外です。

鍵の値は読まず、既存の定義にある参照だけを読みます。既定は
`$AGENTSTACK_HOME/integrations/dsh/backend.json`（`backends.*.keychain`）。別の既存定義を
使う場合は、起動環境の`AGENTSTACK_LLM_KEY_DEFINITIONS`にbackend JSON、R3 profile TOML、
またはそのTOML directoryのpathを指定します。R3の`claude/codex.auth_command`も参照できます。
新しい鍵一覧を作る設定ではありません。定義なしでは何もしません。

Macの`security find-generic-password -w/-g`と、Linux/WSLの`secret-tool lookup`の
selectorを照合します。同じ鍵を返しうるselectorの省略や変数指定も拒否します。
属性だけの照会、別の鍵、設定を読むgrepは通します。定義のauth helperの直接実行も
modelのshell toolなら拒否しますが、launcher/key_cmd内部のsubprocessにはhookは発火しません。

失敗時は鍵の取出し形を含むcommandだけを拒否し、通常のshellは通します。
鍵の漏れを止めつつ、壊れた設定1つで全shell作業を止めないためです。commandや鍵参照を
理由にechoせず、固定の理由だけを返します。専用ユーザーやOS sandboxの代わりではありません。
native dsh/Hermes の adapter も同じ判定へ tool 名と入力を渡します。小文字の `bash` / `terminal` と `read` / `read_file` を扱い、`AGENTSTACK_LLM_KEY_FILES`（絶対pathのJSON配列）にある provider・credential file の通常の shell / native read を拒否します。判定は参照pathを比較するだけで、保護対象fileの内容を読みません。相対pathはpayloadのcwdから解決します。

既知の限界: base64等で組み立てるcommand、任意scriptの内部、adapterを通らない別toolの読取りは解析しません。

取り出し形はcommand全文から照合し、if/then・brace等の前置にも適用します。既知の限界として、quoted heredocの例示やinterpreter欠落時の鍵読取りに似た文字列は、保守的に誤拒否することがあります。
