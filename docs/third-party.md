# 第三者コンポーネント

[前: トラブルシューティング](https://github.com/gyroid-eth/orrery/blob/master/docs/telemetry-troubleshooting.md) · [README に戻る](../README.md)

ORRERY Telemetry は identity、mail、reservation、signal の正本として、repository
内の `packages/agentstack_mail` から構築する ORRERY Mail を同梱します。installer が
外部 mail server repository を clone または実行する経路はありません。

ORRERY Mail には predecessor から継承または意味的に派生したコードがあります。
その provenance、原 copyright、固定 snapshot は
[`NOTICE.md`](../packages/agentstack_mail/NOTICE.md)、継承・派生部分の適用 license は
[`UPSTREAM_LICENSE`](../packages/agentstack_mail/UPSTREAM_LICENSE)、ORRERY Telemetry 側で新たに書いた部分（file 名の AgentStack は旧名称）の
license は [`AGENTSTACK_LICENSE`](../packages/agentstack_mail/AGENTSTACK_LICENSE) が正本です。
これは runtime component の attribution であり、別の third-party service を installer
が選択できるという意味ではありません。

| Component | 配置 | 役割 | License の正本 |
| --- | --- | --- | --- |
| ORRERY Telemetry | この repository | launcher、hook、dashboard、skill、installer | [`LICENSE`](../LICENSE) |
| ORRERY Mail | `packages/agentstack_mail` | identity、mail、reservation、signal、SQLite | [`NOTICE.md`](../packages/agentstack_mail/NOTICE.md)、[`UPSTREAM_LICENSE`](../packages/agentstack_mail/UPSTREAM_LICENSE)、[`AGENTSTACK_LICENSE`](../packages/agentstack_mail/AGENTSTACK_LICENSE) |
| Claude Code / Codex CLI | user install | agent runtime | vendor terms |
| tmux / uv / git / Python | user environment | local runtime dependency | 各 upstream |

## provider のロゴ

dashboard（と ORRERY cockpit の usage・ネットワーク表示）が各 provider・モデル作者を示すのに使うロゴです。cockpit の repository（`bridge/assets/`）も、Claude・OpenAI・Google・OpenCode Go・DeepSeek・Qwen・GLM・Thinking Machines Lab・dsh・Hermes の各ロゴ（SVG 10 点と `hermes.png`）を同梱しています。

| 配置 | マーク | 出典 | License |
| --- | --- | --- | --- |
| `dashboard/assets/anthropic.svg` | Claude | Simple Icons（Iconify の `simple-icons:claude`） | CC0 1.0 |
| `dashboard/assets/openai.svg` | OpenAI | SVG Logos（Gil Barbara 作、Iconify の `logos:openai-icon`） | CC0 1.0 |
| `dashboard/assets/google.svg` | Gemini | 出典の記録なし（dd6376a で追加。上の 2 つの icon 集のどちらとも一致しない、4 点の星の単純な図形） | — |

変更点: 上の3つの塗りの色を `#ece2cc` にした。各ロゴは各社の商標で、provider を識別するためだけに使います。

> Provider logos: `dashboard/assets/anthropic.svg` (Claude) is from Simple Icons (Iconify `simple-icons:claude`) and `dashboard/assets/openai.svg` (OpenAI) from SVG Logos by Gil Barbara (Iconify `logos:openai-icon`), both CC0 1.0; `dashboard/assets/google.svg` (Gemini) has no recorded source. Changes: the fill colour of the three files above is `#ece2cc`. Each logo is a trademark of its company and is used only to identify the provider.

OpenCodeのロゴは [公式ブランド資料](https://opencode.ai/brand) の `opencode-logo-light.svg` / `opencode-logo-dark.svg` を、形状・色・viewBox・mask を変えずに `dashboard/assets/opencode-go-light.svg` / `opencode-go-dark.svg` として同梱しています。デスクトップ Cockpit、ネットワーク図、スマホの usage に表示し、light theme では light 版に切り替えます。OpenCode の商標で、provider を識別するためだけに使います。

> OpenCode logos: `dashboard/assets/opencode-go-light.svg` and `opencode-go-dark.svg` are the official `opencode-logo-light.svg` and `opencode-logo-dark.svg` from the [OpenCode brand guidelines](https://opencode.ai/brand), bundled without changes to shape, colours, viewBox or masks. Desktop Cockpit, the network graph, and the phone usage sheet show the mark and use the light file in the light theme. OpenCode is a trademark of its owner, used only to identify the provider.

DeepSeekとQwenの利用は運営者の判断（2026-10-19）。
DeepSeekは [公式integration配布元](https://github.com/deepseek-ai/awesome-deepseek-integration/tree/main/docs/_logo%20svg)
の [ICON.svg](https://raw.githubusercontent.com/deepseek-ai/awesome-deepseek-integration/main/docs/_logo%20svg/ICON.svg)
を形状不変でboneにした。配置は `integrations/dsh/assets/deepseek.svg`、明示opt-in時だけ配信する。
Qwenは [公式組織](https://github.com/QwenLM) の
[avatar PNG](https://avatars.githubusercontent.com/u/141221163?v=4) を形状・alphaを保って
`dashboard/assets/qwen.svg` に埋め込み、bone filterを適用した。再描画はしていない。
専用許諾を確認できたとの主張ではなく、code licenseもlogoの許諾として扱わない。
確認した利用条件と加工の記録は、各asset近傍のREADMEに残す。

GLMの利用は運営者の判断（2026-11-08）。
公式 [Z.aiサイト](https://chat.z.ai/) の [logo SVG](https://z-cdn.chatglm.cn/z-ai/static/logo.svg) を
`dashboard/assets/glm.svg` に埋め込み、独立した背景path（`st194`、枠を含む）だけを透明にした。前景の形状とviewBoxは保ち、Qwenと同じalpha filterでboneにした。トレース・再描画はしていない。lightは既存の黒logo filterを使う。
[公式organizationのavatar](https://avatars.githubusercontent.com/u/223098841?v=4) は背景が不透明なため、このSVGを選んだ。
確認した [Z.ai Terms of Use](https://chat.z.ai/legal-agreement/terms-of-service)（更新日2026-04-14）のV.2は、事前の書面の同意なしのlogo・商標等の利用を制限している。
専用の再配布・再着色の許可は確認した公式資料では見つからなかった。この制限を承知の上で、運営者が2026-11-08にbone色の公式ロゴを使うと決めた記録であり、権利者からの許諾を主張しない。

Thinking Machines Lab のマーク（`dashboard/assets/thinking-machines.svg`）は、Inkling 2 Mini のモデル作者を示すために [公式 favicon](https://thinkingmachines.ai/images/favicon-32x32.png) を SVG に埋め込み、元の画素と形状を保って bone 色の濃淡に変換して同梱しています（詳細は [`dashboard/assets/README.md`](../dashboard/assets/README.md) を参照）。

Meta の利用は運営者の判断（2026-12-19）。決定は 2 点に分かれる。(1) 公式ロゴを使う。(2) 他の作者の印と同じモノクロ（暗い面は bone `#ece2cc`、light は既存の黒 filter）にそろえる。
Glimmer 1.5（Meta の Muse 系）の作者を示すため、公式 [Meta brand resources and guidelines](https://www.meta.com/brand/resources/meta/company-brand/) の `<link rel="icon" type="image/svg+xml">` である [公式 SVG](https://static.xx.fbcdn.net/rsrc.php/yf/r/-7pQO6hUGK_.svg) を無改変で `dashboard/assets/meta.svg` に埋め込み、Qwen・GLM と同じ `SourceAlpha` filter で bone `#ece2cc` にした。形状と正方形の viewBox は変えていない。light は既存の黒 logo filter（`brightness(0)`）を使う。既存の `muse.svg`（`orrery-muse` provider 用）は変更していない。公式ブランド資料（Updated June 2026）は利用に事前承認を求め、最小サイズ 12px/5mm・2× clear space を定め、商標ライセンスを与えないとしている。専用の再配布・再着色の許可は確認できなかった。これらの制限を承知の上で運営者が決めた記録であり、権利者からの許諾を主張しない（詳細は [`dashboard/assets/README.md`](../dashboard/assets/README.md#meta-metasvg) を参照）。

Mistral の利用は運営者の判断（2026-12-19）。決定は 2 点に分かれる。(1) 公式ロゴを使う。(2) 他の作者の印と同じモノクロ（暗い面は bone `#ece2cc`、light は既存の黒 filter）にそろえる。
Mistral 5 Nano（`nemochonk-nano-95b-heretic` / `mistralai/NemoChonk-Nano-95B-A7B-Preview`）の作者を示すため、公式 [Mistral brand assets and guidelines](https://mistral.ai/brand/) に inline で掲載されている単一 path の M シンボル SVG を `dashboard/assets/mistral.svg` に取り込んだ。path 座標は変えず、塗りを `#ece2cc` にし、六角の座金に収まるよう viewBox だけを正方形 `"-0.275 -9.625 66 66"` へ広げた。light は既存の黒 logo filter（`brightness(0)`）を使う。公式ブランド資料は Misusage で再着色・色付き背景・枠の使用を禁じており、専用の許可は確認できなかった。再着色の禁止を含む制限を承知の上で運営者が決めた記録であり、権利者からの許諾を主張しない（詳細は [`dashboard/assets/README.md`](../dashboard/assets/README.md#mistral-mistralsvg) を参照）。

## 肖像画像

dashboard が agent 名の科学者に対応させて表示する肖像は、第三者の画像ではありません。

| 配置 | 内容 | 来歴 | License |
| --- | --- | --- | --- |
| `dashboard/portraits_pixel/` | 50 名分のドット絵（1254 px 四方） | 作者（gyroid）が ChatGPT（OpenAI の画像生成）で、文章による指示だけから生成した。写真は入力していない | この repository と同じ（[`LICENSE`](../LICENSE)） |
| `dashboard/portraits_64/` | 同じ 50 名分の 64 px 版 | 上のドット絵を 64 px に縮小したもの | 同上 |

> The pixel-art portraits (`dashboard/portraits_pixel/`) were generated by the author (gyroid) with ChatGPT image generation from text prompts only; no photographs were used as input. `dashboard/portraits_64/` holds 64 px reductions of the same images. They are distributed under the same terms as the repository.

`dashboard/scientist_portraits.json` は agent 名に使う科学者の一覧（key）と表示名（`title`）で、画像の出典ではありません。公開デモ（`dashboard/demo/build.sh` の出力）が同梱する肖像も、`portraits_64/` のうちデモの登場人物の分だけです（[`dashboard/demo/PORTRAITS.txt`](../dashboard/demo/PORTRAITS.txt)）。

利用者が `AGENTSTACK_PORTRAITS_DIR` に置く画像は repository に含まれず、その権利は置いた人の責任です。

uninstall は mail state を既定で保持します。削除する場合だけ
`agentstack-uninstall --purge-data` を使い、先に `--dry-run` で exact path を確認して
ください。DB には task と message body が含まれ、dashboard は独自の remote 認証を
持たないため、既定の localhost bind を維持してください。
