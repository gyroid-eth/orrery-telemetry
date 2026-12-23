### WSL で dsh・Hermes だけが働いている間も WSL を保持するようにした

WSL の保持判定で数える対象に `dsh` と `hermes` を追加しました。Claude・Codex・Antigravity が動いていない状態でも、dsh・Hermes が動いていれば WSL が止まらないように保持します。
