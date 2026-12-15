### 本体 install で Codex plugin を登録

Codex CLI と既存の Codex home がある環境では、通常の install/update が local marketplace と ORRERY Codex plugin を `codex plugin` 経由で登録・更新し、無い環境では plugin の登録はしません。Bridge の service・env・runtime は導入せず、plugin cache は hook 実行に要るものだけにして MCP/daemon の更新では `/hooks` の再承認を求めず、hook の承認は従来どおり Codex の `/hooks` で人が行います。plugin が無い・無効のまま Codex の子を起動した場合は起動を止めず、警告と Reader の理由表示で知らせます。
