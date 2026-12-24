# dsh の標準 CLI 起動

薄い起動は upstream の dsh CLI をそのまま使い、ORRERY は子ごとの profile と provider/model/MCP/指示/skill の設定を生成します。通常の native tool と session の機能を使います。

`integrations/dsh/thin_config.py --input INPUT.json --out PLAN.json` は鍵を読まず、native argv・追加 env・cwd と guard の設定参照を返します。CLI の失敗は固定 reason の一行です。共有の標準 launcher が製品の Mail proxy を生成し、追加 MCP を合流してから入力します。stdio/http はコピーし、tool 単位の承認や filter を表現できない選択は拒否します。選択されていない MCP を空 map で止めたとは扱いません。dsh 用の明示 profile は固定 base/TUI bundles と生成した client 行だけをロードし、親の profile/plugin MCP はコピーしません。

install の opt-in は従来どおり `--enable-dsh`。同じ固定版でも新しい `-plain-datadir1` 世代を作り、検証済み tarball/lock を使って TUI の source は DATA_DIR を `DSH_TUI_DATA_DIR` で替える1行だけ変更します。旧 managed patch は使いません。owner receipt は `variant: plain-datadir` と `thin_config_contract: 1`、template は `generation_receipt` を参照します。旧 managed 世代は移行中も残し、古い receipt を薄い起動へ自動昇格させません。operator の template/manifest の配置は別作業です。

鍵は native credentials plugin が一度だけ取得して memory に保持します。macOS の `/usr/bin/security` による Keychain 参照に加え、Linux／WSL（および macOS）で `hooks/llm_secret_reader.py` 経由の Secret Service 参照に対応します。取得失敗は固定 error、再取得 loop はありません。選択 ref は env/file に fallback せず、native の set/unset からも disk へ保存しません。標準 API-key adapter は credentials service を必須の依存として設定します。plugin の欠落を generator が静的に検出しますが、実登録を起動前に検査する preflight は作りません。

生成patchはbundledのcredentials行を無効にし、別idでKeychain pluginを挿入します。native patchの`name`は既存行の一致条件であり、pluginの置換には使いません。

通常の native tool はそのまま使えます。`orrery_tools.mjs` が native の tool 名・入力・実 cwd を、共通の #289 鍵読取 guard、登録、予約 hook へ渡します。判定の再実装や read/write/Mail だけの制限はありません。成功した編集の予約解放も既存 hook です。これは同一ユーザーの任意 code を隔離する sandbox ではありません。

固定版の補助plugin `working-activity` は依存packageが不足して起動時に警告するため、生成設定で無効にします。通常の状態行と`esc to interrupt`による作業中の判定は維持し、依存のlockやruntimeの世代は変更しません。

共通hookがexit 2で編集を拒否した場合は、公開のJSON理由またはstderr理由を先頭2000文字まで子へ返します。内部診断の形は除外し、他の非0は固定文、exit 0は公開の`systemMessage`だけを表示します。Hermesと同じ扱いです。

`helper_model` は省略/`same` または同じ backend の正式 ID。候補は manifest の `models`（省略時は `model` 一件）で、別資格の route は推測しません。明示の helper は native subagent の agentOptions に投影し、fork は親継承の既定を保ちます。`effort` は明示した場合だけ設定します。

native session 作成イベントから本人の `harness_state_dir/native-session.json` に ID を保存します。subagent の ID で上書きせず、保存失敗で起動は止めません。再開は `resume_session_id` を native `--resume` へ渡し、その子の profile/履歴を再利用します。MRU で本人の ID を推測しません。指示は共有 renderer の出力を読み、skill は共通の元へ link します。Claude の子と同じ利用者の skill（`$CLAUDE_CONFIG_DIR/skills`、未設定なら `~/.claude/skills`）が使えれば、`DSH_AGENTS_HOME` に Claude の設定 dir を渡して探させ、dsh の filesystem provider が有効と認めた frontmatter の名前で一致する場合は、個人 skill を優先します。起動計画を作る間に root が消失・変更したり、一覧を読めなかったりしたときは、製品 skill の link で起動し、理由を `personal-skills.json` に残します。dsh-tui の preset は host の `skill-filesystem` の設定を使わないので、個人 skill の探索には `DSH_AGENTS_HOME` が必要です。

ORRERY の共通指示は、作業フォルダの指示ファイルとは別の必須の context として渡します。作業フォルダの `AGENTS.md` や `CLAUDE.md` が長くても、共通指示は dsh の読み込み量の上限で削られません。再開と会話の圧縮の後も残ります。dsh は 1 MiB を超える指示ファイルを読み飛ばすので、該当するファイルのパスを共通指示の末尾で子に知らせます。

legacy の会話記録用 receipt は native の保存先と inode を照合して発行します。TUI は最初の作業まで保存を遅らせるため、作成時に記録がまだ無ければ session の flush と turn 終了でも再試行します。同じ session の再試行は直列に処理し、発行済み receipt の inode と時刻は固定します。別の root、古い launch、lock・conflict の検査は再試行にも適用します。

再開時の任意入力 `native_profile_env: {DSH_HOME: 元の dir}` が生成予定と違う場合は、file/link を書く前に `native_resume_profile_changed` で拒否します。入力がない新規起動は従来どおりです。

TUI の状態は本人の `harness_state_dir/tui` に保存し、起動時に選択した provider/model をその中の `model.json` へ設定します。native `/model` が変更するのもこの子の file だけです。他の子と利用者の `~/.dsh-tui` は共有せず、HOME は変更しません。resume は同じ state dir を再利用します。env 未指定の通常の upstream TUI は従来どおり `~/.dsh-tui` を使います。

標準launcherからの子は英語の画面で起動します。生成時に`DSH_TUI_LANG=en`と子の`lang.json`を設定し、同じdirの`onboarding.json`を完了済みにして初回設定・移行pickerが初期入力を塞ぐことを防ぎます。利用者のTUI設定は読み書きしません。

この最小 patch は固定版の preimage と適用後 hash を別世代の receipt に記録します。旧い `plain` と旧 managed の世代は書き換えずに残し、現在の generator は明示の `plain-datadir` を要求します。upstream に同等の設定が入ったら patch を外します。

## 子の承認モード

cockpit の New Agent の承認の選択と [spawn API](api.md#post-apispawn) は、Workspace（`workspace-write` と `ask`）、Auto review、Full access を選べます。標準 launcher では `--dsh-approval-mode` に API と同じ値を渡します。省略時はマシンごとの `AGENTSTACK_DSH_APPROVAL_MODE` が3つの値のいずれかならそれを使い、未設定なら Full access、不正なら Workspace です。明示した起動モードが常に優先します。`AGENTSTACK_DSH_APPROVAL_MODE=auto-review ./scripts/install.sh` のように installer に渡すか env.sh に書くと、その値は再インストールでも保持されます。選択を記録していない子の managed resume では Workspace を使います。dsh の子は `AGENTSTACK_CHILD_SANDBOX` に代わり、この起動モードで権限を決めます。

Auto review は固定版に同梱された `@deepseek-ai/dsh-experimental-auto-review` を profile に追加します。起動時は Workspace で、画面で `/permission auto` を実行すると有効になります。Auto が保存された native セッションは、同じ reviewer を読み込んで再開します。新規セッションや Auto が記録されていないセッションは Workspace で始まります。reviewer の登録が失われたり、Auto review で起動したセッションが Full access に切り替わったりした場合は tool の実行を拒否します。

Full access（`danger-full-access`）は新規起動の既定で、dsh の sandbox と承認プロンプトを外します。制限するには New Agent で Workspace を選ぶか、env.sh で `AGENTSTACK_DSH_APPROVAL_MODE=workspace-write` を設定します。作業フォルダ外の承認が頻出するときは、子が実際に変更するファイルを含むフォルダを cwd に選ぶと、sandbox の拡張要求を減らせます。Workspace の子が worktree で commit するときは、[git の承認](api.md#dsh-worktree-git)が必要です。

## モデルの画像入力

動的 backend は起動直前の `/v1/models` の選択行から `architecture.input_modalities` を読み、native Messages adapter の `model_definition.inputModalities` に渡します。32要素以内の文字列配列に `text` があれば、対応する `text` / `image` だけを重複なく残します。`video` など未知の種類は除き、`["text","image","video"]` でも画像入力を使えます。欠落・型が不正・32要素超・`text` がない場合は従来どおり text のみです。モデル名や提供元から画像対応を推測しません。context と同じ1回の取得を使い、再開時にも取得し直すため、以前の画像対応を引き継ぎません。固定 backend の `model_definition.inputModalities` はそのまま尊重します。

## Compaction の予算

動的 model の選択 context `C` は従来どおり server の `meta.n_ctx`、`context_override`、64,000 の順に決めます。ただし server が `status.value: unloaded` と答え、前の2つがどちらも無い時だけ、64,000 の代わりに 32,768 を使います。一度も載せていないモデルの上限は server にも分からず、dsh は会話の途中で上限を直せないためです。生成する通常出力予算 `O` は `min(65536, floor(C/4))` です。Go では catalog の `limit.output` があれば、それでも頭打ちにします。`C` が16未満なら別の値へ置き換えず `invalid_compaction_context` で拒否します。server/override/default は由来であり、fallback の値は実測ではありません。

選択した provider/model の exact route だけに、TUI の公開 `preset-patch` で `standard` / `ptc` / `cordis` の compaction を設定します。`H=floor(C/10)`、summary 出力上限は `min(O,H)`、threshold ratio は 0.8、retain ratio は 0.16 です。native の閾値は `floor(min(C*0.8, C-O-H))`、保持量は `floor((C-O)*0.16)` です。例えば `C=131072`、`O=32768` では閾値85197、headroom 13107、summary上限13107、保持量15728です。`C=1000000`、`O=65536` では閾値800000、headroom 100000、summary上限65536、保持量149514です。これらは生成時の設定値であり、モデルの認可、serverの実 context や compaction の成功を保証しません。native は最新 request の出力上限を使って閾値を再計算するため、明示的な変更後は値が異なります。別 model に切り替えた場合に、元 model の予算を適用しません。`minimal` preset の compaction 設定は変更しません。

固定 backend は `model_definition.id` が選択モデルと一致し、正の `contextWindow` / `maxTokens` が有効な予算を作れる場合だけ同じ policy を付けます。それ以外は既存 native default のままです。生成された `launch.json` の `compaction.policy` / `reason` は、適用または見送りの理由を示します。既定を引き継ぐ場合も native の大きな固定 headroom は小さい context と整合しないことがあります。値が不明な場合は推測せず、backend の定義を確認してください。
