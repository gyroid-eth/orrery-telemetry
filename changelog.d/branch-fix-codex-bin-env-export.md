### login shell の設定が Codex の場所を上書きしても、子が起動できるようにした

Codex の子を起動する時、利用者の login profile が `env.sh` などで `AGENTSTACK_CODEX_BIN` を空や古い値に上書きしても、起動元が決めた Codex の場所を復元してから実行するようにしました。上書きが無い時の動きは変わりません。
