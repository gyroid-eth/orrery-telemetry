### Windows Chrome の接続判定タイムアウトとエージェントカードのブラウザ切替表示を修正する

WSL から Windows 側 Chrome の DevTools ポートを確認する際の内側タイムアウトを 700ms から 4000ms（外側 8 秒）へ引き上げ、ポート未開放時の接続拒否がタイムアウトへ誤分類されないようにしました。あわせて `/api/agents` の `permission_controls.browser_use` にライブの個人 Chrome 利用可否を反映し、表示ポーリング向けに 15 秒の TTL キャッシュを追加しています。
