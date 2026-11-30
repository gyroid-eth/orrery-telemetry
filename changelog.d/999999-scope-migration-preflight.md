### project → instance の移行を先に調べる CLI を足す

`agentstack-scope-migrate plan [--json]` が、Mail の管理形態、複数 project の名前・window の衝突、引き継ぐ保護、止める writer を読むだけで調べ、`ready` / `blocked` / `unknown` と終了コードを返します。`install.sh --dry-run` は同じ計画を表示し、実際の update の動きは変えません。
