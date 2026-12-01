### ローカルと OpenCode Go の model の effort を選び、dsh では会話の途中でも変えられるように

- 接続の manifest にある `efforts` / `default_effort` を catalog に出し、harness が effort を報告しない model でも選べるようにした。model ごとの上書きは `model_efforts` / `model_effort_defaults`。
- spawn は、宣言されていない effort をサーバーへ送る前に断る。
- dsh は再起動せずに次の要求から effort を変える。plugin が `agent/request` で次の要求の設定を作り直し、実際に使った値と revision を `effort-applied.json` に返す。返るまでは pending と出す。
- reset は起動時の effort に戻す。Hermes・Claude・Codex・Antigravity は起動時の値を表示するだけ。
- スマホの Phone Reader の scrubber も同じ経路で動かせる。Claude・Codex は effort の段の数から目盛りを出す。
- 接続ごとの effort の宣言を Settings から保存する API を足した（該当のキーだけを書き、直前の manifest を直近 3 個まで残す）。
