### 同じ名前のまま、別のプロバイダーで会話を続けられるようにした

`agentstack-resume <名前> --provider <プロバイダー> --model <モデル>` で、名前・親・Mail・作業フォルダを保ったまま、Claude Code・Codex・Antigravity・dsh・Hermes のどれからどれへでも替えられます。利用枠が切れて止まった agent も替えられます。先に終了する必要はありません。`--check-only` を付けると、渡す量と変わる物を確かめられます。起動に失敗したときは、元の会話で開き直します。

Claude Code が利用枠の選択画面を出しているときも、普通の終了で閉じられるようになりました。`orrery-find --agent <名前>` は、替える前の会話も探します。詳しくは [`POST /api/jump`](../docs/api.md) を見てください。
