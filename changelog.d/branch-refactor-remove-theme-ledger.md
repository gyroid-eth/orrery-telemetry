### Dashboard の CSS を変えたときのテーマ台帳の更新が不要に

`dashboard/index.html` に埋め込んでいたテーマの台帳（生成した JSON）と、それを使う実行時の自己検査を削除しました。画面の HTML は約 1.2 MB から約 0.5 MB になります。CSS を変えるたびに `scripts/dashboard_theme_manifest.py` を動かす手順もなくなり、この script と `dashboard/theme_effect_manifest.json` も削除しました。

通常の画面と dark / light の切り替えは変わりません。cockpit から送るテーマの軸では、自己検査が拒否していた dark の background と light の glow が適用されるようになります。軸の結果の message（`agentstack-theme-axis-result`）からは、検査の結果だった `source` と `effect` がなくなります。
