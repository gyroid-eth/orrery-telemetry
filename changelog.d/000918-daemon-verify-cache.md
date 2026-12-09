### Codex App bridge と決定的daemonの health_check 連打を止める

Codex App bridge の wake は、binding ごとに delivery DB へ接続するたび `active_instance_id()` で `health_check` を打っていました。旧既定の 0.25 秒 poll と6 session では5秒に240回になります。`AgentMailClient` が直前の成功を最大5秒（`INSTANCE_CACHE_SECONDS`）再利用し、失敗は覚えないようにしました。隔離したMailと6 bindingの実wake tickでは、5秒あたり240回から1回（0.2回/秒）になります。wake の既定 poll も 0.25 秒から1秒へ上げました（coalesce は2秒のまま）。

決定的daemonも、呼ばれるたびに `health_check` と自分の `whois` をHTTPで打っていました。直前の成功から最大5秒（`VERIFY_TTL_SECONDS`）だけ再利用し、`runtime_status` は窓の間、profileとconnectionのlocal値だけを返します。隔離したMailで連続100回の通常呼び出しを数えると、`health_check` は100回から1回になります。

安全のためmanagement socketのinspectは各callで続け、binding・credentialの世代・instanceの変化は待ち時間なしで拒否します。HTTP側だけのinstance不一致と自分のwhois rowの変化は最大5秒遅れます。どの照合失敗でも覚えを捨て、次のcallで必ず照合し直します。peerのwhoisとsend直前のrow確認は変えていません。
