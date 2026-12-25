### Added
- Phone Access（Android・iPhone・iPad）で、付箋・会話の `show_files`・Markdown 埋め込みの PDF を画面内で読めるようにしました（`pdfjs-dist@6.5.438` `legacy/build/` を遅延読込。100 ページ超でも近傍ページだけを描画し、拡大時は再描画してぼやけを防ぎ、PC ブラウザは選択・検索・印刷のため既存の `iframe` 表示を維持）。
