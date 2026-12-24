### Codex の再開も、installer が記録した Codex を使うようにした

Codex の再開でも、`env.sh` などに記録された `AGENTSTACK_CODEX_BIN` と `hooks/codex-bin.sh` の `node` 探索パスを使うようにしました。記録された古い版がまだ動き、`PATH` に新しい版がある場合は、再開でも記録された古い版が動きます。別の版へ切り替えるには、`--codex-bin` を付けて installer を流し直してください。記録された場所が古くて動かない時や解決できない時は、これまでどおり `PATH` の `codex` を使います。
