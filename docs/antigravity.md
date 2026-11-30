# Google Antigravity / Gemini provider

<a id="gemini-consumer-terms"></a>
## 消費者のプランで Gemini を agent に使うときの注意

Google AI Pro / Ultra などの消費者のプラン（Google アカウントで `agy` にサインインする形）では、
Google の追加規約 6 条と FAQ が、第三者のソフト・道具・サービスから Antigravity にアクセスすることを
禁止しています。ORRERY では次の使い方がこれに当たります。

- Claude / Codex などの親 agent から Gemini の子に仕事を委任する（`spawn_gemini_child.sh`、Dashboard の委任起動）。
- 親や他の agent からの Mail を Gemini の子の入力欄に代理で注入する。
- `agy -p` を第三者のアプリから呼ぶ。利用枠の読み取り（`/usage`、`/credits`）も含む。

これらは消費者のプランではサポートされません。続ける場合は `GEMINI_API_KEY`（Google AI Studio）か
Gemini Enterprise の認証を使ってください。消費者のサインインのまま委任しないでください。
Google は 2026-12-02 に変更を予告しています。設定を変える前に最新の FAQ と規約を確認してください。

出典: [Antigravity FAQ](https://antigravity.google/docs/faq) ·
[Antigravity Additional Terms](https://antigravity.google/terms) ·
[読み取り専用 `/usage` の回答（2026-11-23）](https://discuss.ai.google.dev/t/tos-clarification-read-only-agy-p-usage-credits-from-acp-clients-or-native-quota-surface/203283) ·
[別 agent からの委任の回答（2026-11-23）](https://discuss.ai.google.dev/t/clarifying-headless-agy-cli-usage-with-gemini-subs-not-api/203835)

<a id="bundled-skills"></a>
## 同梱する skill

installer は同梱の `delegate` と `log` を `~/.agentstack/skills` から
`~/.gemini/config/skills/<name>` へ symlink します。置き場所は
`AGENTSTACK_GEMINI_SKILLS_DIR` で変更できます。既に同名の skill があれば
触りません。uninstall は `~/.agentstack/skills/<name>` を指す link を外し、
別の場所を指す同名の skill・directory・file は残します。
Antigravity は `SKILL.md` の `name` と `description` を読み、skill を slash
command としても表示します。

このページは ORRERY の文書に移りました。[ORRERY でこのガイドを読む](https://github.com/gyroid-eth/orrery/blob/master/docs/antigravity.md)。

<a id="prerequisites"></a><a id="gemini-を使うための設定"></a><a id="usage-left-に利用枠を表示"></a><a id="top-level-launcher"></a>
<a id="reader"></a><a id="delegated-child"></a><a id="dashboard-new-agent"></a><a id="dashboard-controls"></a>
<a id="headless-permission-caveat"></a><a id="credential-boundary"></a><a id="design-boundary"></a><a id="measured-macos-e2e"></a>
