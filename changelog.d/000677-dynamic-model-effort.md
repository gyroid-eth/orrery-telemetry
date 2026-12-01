### ローカル / OpenCode Go の model の effort を選び、dsh では会話中に変える

- manifest の接続に既にある `efforts` / `default_effort` を catalog に投影し、harness が報告しない model でも slider を出せるようにした。model ごとの上書きは `model_efforts` / `model_effort_defaults`。
- spawn は宣言された実効一覧に無い effort を、サーバーへ送る前に拒否する。
- 左 pane のカードと右 pane の詳細カードに同じ slider を出し、どちらでも動かせる。片方を動かすともう片方も追従し、確定時に 1 回だけ送る。スマホの Phone Reader の scrubber も同じ経路で動かせる。
- dsh は `session-action` の `effort` で、再起動せず次のリクエストから `reasoning_effort` を差し替える。plugin は `llm/stream` で適用し、送った値を `effort-applied.json` に残す。Hermes・Claude・Codex・Antigravity は起動時の値の表示のみ。
- Settings に Connections を足し、接続ごとの effort JSON を編集できる（該当キーだけを atomic に保存し、直前の manifest を backup）。
