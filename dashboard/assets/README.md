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
