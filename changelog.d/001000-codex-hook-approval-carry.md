### Codex の子で承認した hook を利用者の設定に引き継ぐ

Codex の子は子専用の `CODEX_HOME` を使い、終了時に削除されるため、子で「Hooks need review」を承認しても次の子でまた確認が出ていました。人が子で承認した `hooks.state` だけを利用者の `config.toml` に写し、子の cleanup 直前と新しい子の起動時に引き継ぎます。利用者のコメントや他の表はそのまま残し、変わるのは末尾に足す表と、同じ id で hash が違う表の `trusted_hash` 行だけです。製品が自動で書いた承認は写しません。写せなくても子の起動と cleanup は止めません。
