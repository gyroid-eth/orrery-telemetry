### 再インストール時に Gemini CLI のモデルと effort を引き継ぐ

core installer は、明示した `AGENTSTACK_GEMINI_MODEL` と `AGENTSTACK_GEMINI_EFFORT` を保存します。再インストール時は新たな指定を優先し、`--reset-settings` で保存値を初期化できます。

インストール状態の見本にも、installer が作成する `bin/lib/scope_namespace` を追加しました。
