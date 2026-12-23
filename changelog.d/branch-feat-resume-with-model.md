### 閉じた子エージェントを、同じ名前と会話のまま別のモデルで再開できるようにした

`agentstack-resume <名前> --model <モデル>` で、会話を保ったまま同じハーネスの別のモデルに替えられます。Claude Code・Codex・Antigravity・dsh・Hermes（Local を含む）で使えます。選べないモデルは起動の前に断ります。effort は新しいモデルの既定に替わり、結果に書きます。Claude Code が確認を求める設定で始まったときは、結果に書きます。詳しくは [`POST /api/jump`](../docs/api.md) を見てください。
