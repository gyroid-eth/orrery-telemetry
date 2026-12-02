### エージェントの生成速度を取得

Telemetry の `GET /api/agents` が、dsh の出力 stream と Claude Code／Codex CLI の
最近の要求から求めた生成速度を返します。測定に使った情報、平均、推定かどうかを
確認でき、測定できない行では速度欄を省略します。スマホ画面では稼働中の
生成速度をリングと詳細に表示します。Dashboard API は 67 です。
