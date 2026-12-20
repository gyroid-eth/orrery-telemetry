# provider assetの出典

アプリのロゴ `orbit.svg` / `orbit-light.svg` は ORRERY 用のオリジナル
vectorです。第三者providerのロゴではありません。両者は同じ形のdark/light版で、
headerはページのtheme、faviconはブラウザーのlight設定に合わせます。
dashboard coreの配布と公開demoには、既存のassetsコピー経路で含まれます。

Qwenの利用は運営者の判断（2026-10-19）。
公式 [Qwen組織](https://github.com/QwenLM) の
[avatar PNG](https://avatars.githubusercontent.com/u/141221163?v=4) をSVGへ埋め込み、
元のalphaと形状を保ったfilterでbone `#ece2cc` にした。再描画はしていない。
専用の再配布・再着色の許可は、確認した公式資料では見つからなかった。
Qwenのcode licenseをlogoの許諾とみなさない。lightでは既存の黒logo filterを使う。
その他のassetは [第三者コンポーネント](../../docs/third-party.md#provider-のロゴ) を参照。

## GLM (`glm.svg`)

GLMの利用は運営者の判断（2026-11-08）。
公式 [Z.aiサイト](https://chat.z.ai/) の
[logo SVG](https://z-cdn.chatglm.cn/z-ai/static/logo.svg) を埋め込んだ。
[公式organizationのavatar](https://avatars.githubusercontent.com/u/223098841?v=4) は暗い背景が不透明なため、背景pathを分離できる公式サイトのSVGを使った。
背景と枠を描く独立したpath（class `st194`）だけopacityを0にし、3つの前景図形の座標・形状と正方形のviewBoxは変えていない。トレース・再描画はしていない。
Qwenと同じalpha filterでbone `#ece2cc` にし、lightでは既存の黒logo filterを使う。
確認した [Z.ai Terms of Use](https://chat.z.ai/legal-agreement/terms-of-service)（更新日2026-04-14）のV.2は、事前の書面の同意なしのlogo・商標等の利用を制限している。
専用の再配布・再着色の許可は、確認した公式資料では見つからなかった。
この制限を承知の上で、運営者が2026-11-08にbone色の公式ロゴを使うと決めた記録であり、権利者からの許諾を主張しない。

## OpenCode Go (`mobile/assets/opencode-go-dark.svg` / `-light.svg`)

OpenCode のロゴは [公式ブランド資料](https://opencode.ai/brand) の
`opencode-logo-dark.svg` / `opencode-logo-light.svg` を無改変で同梱している。
スマホの usage に表示し、light theme では light 版に切り替える。
OpenCode の商標で、provider を識別するためだけに使う。

## Thinking Machines Lab (`thinking-machines.svg`)

- Inkling 2 Mini の作者は Thinking Machines Lab です。[公式モデルカード](https://thinkingmachines.ai/model-card/inkling-2-mini/) · [配布元とモデルカード](https://huggingface.co/thinkingmachines/Inkling-2-Mini)
- 公式サイトの favicon を SVG に埋め込み、元の画素と形状を保って明るさを bone 色の濃淡に変換しています。light テーマの既存フィルターでも濃淡を保ちます。[公式 favicon](https://thinkingmachines.ai/images/favicon-32x32.png)
- この印はモデルの作者を示します。モデルの Apache 2.0 ライセンスは重みのものです。[Thinking Machines Lab の利用規約](https://thinkingmachines.ai/legal/terms/)

## Meta (`meta.svg`)

Meta の利用は運営者の判断（2026-12-19）。決定は 2 点に分かれる。(1) 公式ロゴを使う。(2) 他の作者の印と同じモノクロ（暗い面は bone `#ece2cc`、light は既存の黒 filter）にそろえる。
Glimmer 1.5（Meta の Muse 系）の作者を示すため、公式 [Meta brand resources and guidelines](https://www.meta.com/brand/resources/meta/company-brand/)（`about.meta.com` からの転送先）が `<link rel="icon" type="image/svg+xml">` として配信する [公式 SVG](https://static.xx.fbcdn.net/rsrc.php/yf/r/-7pQO6hUGK_.svg) を無改変のまま data URI で SVG へ埋め込んだ。
Qwen・GLM と同じ `SourceAlpha` filter で bone `#ece2cc` にし、元の形状と正方形の `viewBox="0 0 32 32"` は変えていない。トレース・再描画はしていない。light では既存の黒 logo filter（`brightness(0)`）を使う。
なお、既存の `muse.svg`（`orrery-muse` provider 用に ORRERY が描いた印）とは別ファイルで、変更していない。
[モデル配布元（Muse-Glimmer-1.5-30B）](https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B) のライセンスは重みのもので、logo や商標の許諾とみなさない。
確認した公式ブランド資料（Updated June 2026）は、Meta logo の利用に事前の承認（Brand Review）を求め、最小サイズ 12px/5mm・周囲 2× symbol height の clear space を定め、ガイドラインや利用規約は商標ライセンスを構成しないとしている。
専用の再配布・再着色の許可は確認した公式資料では見つからなかった。これらの制限を承知の上で、運営者が 2026-12-19 に (1) 公式ロゴを使い、(2) 他の作者の印と同じモノクロにそろえると決めた記録であり、権利者からの許諾を主張しない。

## Mistral (`mistral.svg`)

Mistral の利用は運営者の判断（2026-12-19）。決定は 2 点に分かれる。(1) 公式ロゴを使う。(2) 他の作者の印と同じモノクロ（暗い面は bone `#ece2cc`、light は既存の黒 filter）にそろえる。
Mistral 5 Nano（`nemochonk-nano-95b-heretic` / `mistralai/NemoChonk-Nano-95B-A7B-Preview`）の作者を示すため、公式 [Mistral brand assets and guidelines](https://mistral.ai/brand/) に inline で掲載されている単一 path の M シンボル SVG（元の `viewBox="0 0 66 47"`）を取り込んだ。
path の座標・形状は変えていない。トレース・再描画はしていない。塗りを `currentColor` から bone `#ece2cc` に変え、六角の座金に角がはみ出さないよう `viewBox` だけを対称に正方形 `"-0.275 -9.625 66 66"` へ広げた。light では既存の黒 logo filter（`brightness(0)`）を使う。
ブランド資料ページ上の ZIP 配布元（`cms.mistral.ai`）は challenge 応答を返したため取得していない。
確認した公式ブランド資料は、logo・アイコン等の権利を Mistral に帰属するとし、Misusage 欄で再着色（Do not recolor）・背景色の上での利用（Do not use on a colored background）・枠で囲うこと（Do not use a frame）を禁じている。
専用の再配布・再着色の許可は確認した公式資料では見つからなかった。再着色の禁止を含むこれらの制限を承知の上で、運営者が 2026-12-19 に (1) 公式ロゴを使い、(2) 他の作者の印と同じモノクロにそろえると決めた記録であり、権利者からの許諾を主張しない。
