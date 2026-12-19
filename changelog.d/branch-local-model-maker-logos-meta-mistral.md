### ローカルモデルの作者ロゴに Meta（Muse Glimmer / Spark）と Mistral（NemoChonk）を追加しました

- `muse-glimmer-1.5-30b` や `muse-glimmer-1.5-30b-uncensored` など Meta の Muse 系（`muse-glimmer` / `muse-spark`）のローカルモデルに、公式の Meta ロゴ（`dashboard/assets/meta.svg`）を表示します。既存の `orrery-muse` provider 用アイコン `muse.svg` は変わりません。
- `nemochonk-nano-95b-heretic` や `mistralai/NemoChonk-Nano-95B-A7B-Preview`、`mistral-*` など Mistral のローカルモデルに、公式の Mistral ロゴ（`dashboard/assets/mistral.svg`）を表示します。
- HTTP 許可一覧とスマホ画面は `dashboard/local_model_makers.js` から派生して自動で対応し、デモ配布（`dashboard/demo/build.sh`）は `local_model_makers.js` と `dashboard/assets/*.svg` をコピーして含めます。出典・加工・確認した利用規約と運営者の判断（2026-12-19）は `dashboard/assets/README.md` と `docs/third-party.md` に記録しています。
