# 開発者向け文書

[English](README.en.md) · [Telemetry README](../README.md) · [ORRERY の利用者向けガイド](https://github.com/gyroid-eth/orrery/blob/master/docs/README.md)

## API と実行契約

- [API reference](api.md)
- [Hooks と運用 helper](hooks.md)
- [ORRERY Mail extraction](agentstack-mail.md)
- [決定的daemonの正規bindingと通知](daemon-agents.md)
- [tmux consumer の共有境界](runtime-tmux.md)
- [ローカル HTTP の信頼境界](local-http-security.md)
- [Embedded interaction notifications](embedded-tour-events.md)
- [Native context and helper models](native-capabilities.md)
- [Native catalog and effort capabilities](managed-catalog.md)
- [OpenCode Go の接続と利用枠](managed-catalog.md#現在の組合せ)

## 移行と受け入れ計画

- [絶対 path の正規化と予約 adapter](absolute-reservations.md)
- [空の Mail へ切り替える手順（準備中）](fresh-global-update.md)
- [global client の子・再開の準備](global-child-client.md)
- [global 子 client の契約表](global-child-client-contract.md)
- [隔離 global client の起動と配送](global-delivery-client.md)
- [隔離 global server の message と通知（S2b）](global-messages.md)
- [隔離 global 予約・contact welcome（S2c）](global-reservations.md)
- [global runtime client の4a準備](global-runtime-client.md)
- [global server の S1 / S2a 準備](global-server.md)
- [project → instance の事前検査（PR5a）](scope-migration-preflight.md)
- [Mail と配送の記録を統合する候補](namespace-state-migration.md)
- [project 廃止の契約と移行計画（PR1）](project-removal-plan.md)
- [R2-Tb v3: 起動・終了 lifecycle と red fixture](r2-tb-lifecycle-plan-v3.md)
- [保存元を維持する B1（未公開）](storage-origin-b1.md)

## 設計と来歴

- [ORRERY Mail claim and enrollment design](agentstack-mail-claim-enrollment-design.md)
- [ORRERY Mail performance gate design](agentstack-mail-performance-gate.md)
- [ORRERY Mail の build 差し替え: 設計メモ](agentstack-mail-update-design.md)
- [Codex plugin 導入処理の再利用](codex-plugin-lifecycle.md)
- [デザイン言語](design.md)
- [DeepSeekの表示と残高](dsh-stage-a.md)
- [dsh の標準 CLI 起動](dsh-thin.md)
- [第三者コンポーネント](third-party.md)
- [Windows Codex child launcher（PR1）](windows-codex-launcher.md)
- [ネイティブ Windows での起動境界](windows-spawn.md)

<details>
<summary>利用者向けガイドの旧 URL</summary>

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
- [スマホで見る・指示を送る](mobile.md)
- [DeepSeek・Local LLM を設定する](native-setup.md)
- [Obsidian と一緒に使う](obsidian.md)
- [常駐 agent を用意する](persistent-agents.md)
- [Telemetry のトラブルを調べる](troubleshooting.md)
- [native Windows の開発用起動を試す](windows-local.md)
- [WSL の鍵束に API キーを保存する](wsl-keyring.md)

</details>
