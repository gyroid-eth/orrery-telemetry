### スマホの Reader で `show_files` のファイル札が二重に出る不具合を修正

スマホの Reader で、1 回の `show_files` がファイル札（`File · 名前`）を 1 つだけ表示するようになりました。
Claude・Codex・dsh・Hermes・Antigravity のいずれの履歴でも同じで、別々に 2 回 `show_files` を呼んだ場合はこれまでどおり 2 つ表示されます。札を押したときのプレビューは変わりません。
