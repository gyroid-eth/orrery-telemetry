### managed catalog の接続方式と Ubuntu WSL の確認範囲の説明を更新

[managed catalog リファレンス](../docs/managed-catalog.md)（[English](../docs/managed-catalog.en.md)）で、従来の「`legacy` mode に限る」という表現を通常の接続方式（`legacy` mode。`global` mode ではない方）と明示し、2回目以降は「通常の接続方式」で統一しました。機械向けの値（`legacy`、`unsupported_mode`、`unsupported_platform`）はそのまま残しています。

あわせて実 Ubuntu WSL の確認範囲を現状に合わせ、`OpenCode Go` × `dsh` のみ Secret Service 参照・実キーを使った子の起動、作業実行、ORRERY Mail の往復、終了までを確認済みである旨を記載しました。残りの5組（`OpenCode Go` × `Hermes`、`DeepSeek` × `dsh` / `Hermes`、`Local` × `dsh` / `Hermes`）および標準設定例からの新規導入・resume の通し受け入れは引き続き未確認であり、Linux 全般の動作保証ではない旨も明記しています。
