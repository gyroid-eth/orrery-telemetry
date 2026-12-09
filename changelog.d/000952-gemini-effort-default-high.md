### Antigravity の New agent を effort high 選択済みで開く

- New agent とスマホの Antigravity 起動フォームは、effort の既定値 `high` が選ばれた状態で開き、そのまま Launch できます。別の effort を選べばその値で起動します。スマホで effort が任意の経路では、未操作のまま起動すると選んだモデルの既定値を使います。
- Antigravity の `effort_default` を `high` にしました。`effort_required` は `true` のままで、effort 無しの API 要求は従来どおり拒否し、`gemini-4-neon-high` / `medium` / `low` を 1 つのモデルとしてまとめる表示も維持します。
