# ORRERY Telemetry 開発者向けドキュメント

[English](README.en.md) · [Telemetry README](../README.md) · [ORRERY 利用者向けガイド](https://github.com/gyroid-eth/orrery/blob/master/docs/README.md) · [開発と試験](../CONTRIBUTING.md) · [変更履歴](../CHANGELOG.md)

> **はじめて ORRERY を使う方へ**: 導入・日常操作・スマホ閲覧などの利用者向けガイドは [ORRERY 本体のドキュメント](https://github.com/gyroid-eth/orrery/blob/master/docs/README.md) に集約されています。この目次では **ORRERY Telemetry の内部 API・実行契約・フック・設計文書** を案内します。

---

## まず読む現役リファレンス（API と実行契約）

実装や不具合調査で最初に参照する現役の仕様・契約です。

| ドキュメント | 主な内容 |
| --- | --- |
| [旧世代を整理する](cleanup-generations.md) | 管理ハーネスと Mail 配備候補の確認と削除 |
| [API reference](api.md) | Dashboard HTTP API（`8770`）のエンドポイント・応答契約・API 世代の更新ルール |
| [Hooks と運用 helper](hooks.md) | 各ハーネス向けフック・ランチャー・運用補助スクリプトの仕様 |
| [ORRERY Mail extraction](agentstack-mail.md) | 同梱 ORRERY Mail サーバー（`18765`）の構成・`instance scope`（新しい方式）と `project scope`（古い方式）・運用契約 |
| [project scope → instance scope の切り替え](instance-scope-cutover.md) | 既存の `project scope`（古い方式）環境を `agentstack-cutover` で `instance scope`（新しい方式）へ切り替える手順・agent 向け中断復旧 |
| [Peer Mail（コンピューター間の ORRERY Mail）](peer-mail.md) | `agentstack-peer-mail pair` と `join` で 2 台のコンピューターをつないで Mail を送る手順と、mTLS＋証明書 SHA-256 ピン留めの仕様 |
| [OpenAI dot 連携（dot 司令塔）](dot-commander.md) | OpenAI dots を司令塔にした ORRERY Mail 連携の opt-in 機能・`scope_policy`・段階別手動導入・撤去・既知の制約 |
| [Meta Muse 連携（Custom Connector）](muse-connector.md) | Meta Muse を Custom Connector（Bearer `/mcp` + 公開 HTTPS トンネル）で ORRERY Mail へ接続する opt-in 機能・導入手順・撤去 |
| [ローカル HTTP の信頼境界](local-http-security.md) | loopback 待ち受け・認証・アクセス境界のセキュリティ契約 |
| [tmux consumer の共有境界](runtime-tmux.md) | `tmux` セッションと観測コンシューマー間の共有仕様 |
| [決定的 daemon の正規 binding と通知](daemon-agents.md) | 常駐デーモンの正規登録バインディングと通知契約 |
| [Native catalog and effort capabilities](managed-catalog.md) | Native モデルカタログ・Effort 能力（[OpenCode Go の接続と利用枠](managed-catalog.md#現在の組合せ)） |
| [Native context and helper models](native-capabilities.md) | Native コンテキスト管理とヘルパーモデルの仕様 |
| [Embedded interaction notifications](embedded-tour-events.md) | 初回ガイド（Your first flight）の組み込み操作イベント通知契約 |

---

## 設計ノートと来歴

アーキテクチャの背景・プロバイダ固有の設計判断・第三者コンポーネントの来歴です。

### デザイン・ライセンス来歴
- [デザイン言語](design.md) — Telemetry Dashboard の配色・タイポグラフィ・UI 原則
- [第三者コンポーネント](third-party.md) — 同梱 ORRERY Mail と第三者ソフトウェアの来歴・ライセンス

### ORRERY Mail 設計ノート
- [ORRERY Mail claim and enrollment design](agentstack-mail-claim-enrollment-design.md) — エージェント登録・claim の設計
- [ORRERY Mail performance gate design](agentstack-mail-performance-gate.md) — 性能回帰ゲートの設計と計測基準
- [ORRERY Mail の build 差し替え: 設計メモ](agentstack-mail-update-design.md) — オンラインで候補を準備し、短い停止・起動を挟んで差し替える設計メモ

### ハーネス・プラットフォーム別設計
- [dsh の標準 CLI 起動](dsh-thin.md) — `dsh` 標準起動経路の設計
- [DeepSeek の表示と残高](dsh-stage-a.md) — DeepSeek 残高・モデル表示の設計
- [Codex plugin 導入処理の再利用](codex-plugin-lifecycle.md) — Codex プラグイン導入ライフサイクルの共有設計
- [ネイティブ Windows での起動境界](windows-spawn.md) — ネイティブ Windows 起動の境界仕様
- [Windows Codex child launcher（PR1）](windows-codex-launcher.md) — Windows 向け Codex 子ランチャーの設計

---

## 移行計画・旧 URL（折りたたみ）

<details>
<summary>移行計画・受け入れ設計メモ（14 件・内部開発履歴）</summary>

`project scope`（古い方式）から `instance scope`（新しい方式）への移行計画、低レベル事前検査、隔離 global テスト・受け入れ契約の文書です。通常の切り替え手順は上の [project scope → instance scope の切り替え](instance-scope-cutover.md) を参照してください。

- [project 廃止の契約と移行計画（PR1）](project-removal-plan.md)
- [project scope → instance scope の事前検査と低レベル仕様](scope-migration-preflight.md)
- [空の Mail へ切り替える手順（準備中）](fresh-global-update.md)
- [Mail と配送の記録を統合する候補](namespace-state-migration.md)
- [絶対 path の正規化と予約 adapter](absolute-reservations.md)
- [global server の S1 / S2a 準備](global-server.md)
- [隔離 global server の message と通知（S2b）](global-messages.md)
- [隔離 global 予約・contact welcome（S2c）](global-reservations.md)
- [global runtime client の 4a 準備](global-runtime-client.md)
- [隔離 global client の起動と配送](global-delivery-client.md)
- [global client の子・再開の準備](global-child-client.md)
- [global 子 client の契約表](global-child-client-contract.md)
- [R2-Tb v3: 起動・終了 lifecycle と red fixture](r2-tb-lifecycle-plan-v3.md)
- [保存元を維持する B1（未公開）](storage-origin-b1.md)

</details>

<details>
<summary>利用者向けガイドの旧 URL（ORRERY 本体へ移行済み・18 件）</summary>

以下の利用者向けガイドは `gyroid-eth/orrery` へ移行済みです。各ファイルは新しい URL への案内ページです。

- [ORRERY Mail の更新と復旧](agentstack-mail-update.md)
- [Gemini を使う](antigravity.md)
- [Codex App とつなぐ](codex-app.md)
- [画面を見て操作する](computer-use.md)
- [Telemetry の設定](configuration.md)
- [Telemetry の画面で状態と履歴を調べる](dashboard.md)
- [agent に仕事を分ける](delegation.md)
- [Telemetry 単体で始める](getting-started.md)
- [ORRERY の指示を移行する](instruction-migration.md)
- [Telemetry 単体を導入・更新・削除する](install.md)
- [agent を起動・再開する](launchers.md)
- [起動時の画面と入力待ちの判定](startup-screens.md)
- [スマホで見る・指示を送る](mobile.md)
- [OpenCode Go・DeepSeek・Local LLM を設定する](native-setup.md)
- [Obsidian と一緒に使う](obsidian.md)
- [常駐 agent を用意する](persistent-agents.md)
- [Telemetry のトラブルを調べる](troubleshooting.md)
- [native Windows の開発用起動を試す](windows-local.md)
- [WSL の鍵束に API キーを保存する](wsl-keyring.md)

</details>
