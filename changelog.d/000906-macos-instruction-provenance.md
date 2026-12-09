### A user-facing change

macOSで旧ユーザー指示ファイルを更新するとき、OSが新規一時ファイルに付与する `com.apple.provenance` 属性だけが増えても移行を続けられるようにしました。既存の拡張属性、ACL、権限、指示文本文の検査は維持します。
