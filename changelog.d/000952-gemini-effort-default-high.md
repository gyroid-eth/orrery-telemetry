### Antigravity の New agent を effort high 選択済みで開く

- New agent とスマホの effort は、catalog が既定を報告していれば最初からその値（Antigravity は `high`）を選んだ状態で開き、そのまま Launch できます。別の effort を選べばその値で起動します。
- Antigravity の `effort_default` を `high` にしました。`effort_required` は `true` のままで、effort 無しの API 要求は従来どおり拒否し、`gemini-4-neon-high` / `medium` / `low` を 1 つのモデルとしてまとめる表示も維持します。
