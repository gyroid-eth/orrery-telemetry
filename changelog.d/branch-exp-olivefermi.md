### instance scope の環境では子への依頼文から project_key の指示を外す

`skills/delegate/SKILL.md` の依頼文雛形から `project_key` の行を外し、雛形の直後に project scope のときだけ付ける案内に移しました。
`hooks/spawn_child.sh` の埋め込みタスク（`--embed-task`）とタスク Mail 本文も、`connections/local.json` の `scope_mode` が `instance` のときは `project_key` の行を入れません。project scope の環境では従来どおり `project_key` を伝えます。
