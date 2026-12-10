<div align="center">

# ORRERY Telemetry

**ORRERY の裏側を動かす、ローカル観測エンジン・ORRERY Mail・マルチハーネスランチャー。**

エージェントの状態・履歴・利用枠の観測、エージェント間の自律メッセージ基盤（**ORRERY Mail**）、<br>
スマホ中継サーバー、そして一括インストーラーをまとめたコアバックエンド repository です。

[English](README.en.md) · [ORRERY 本体（Cockpit）](https://github.com/gyroid-eth/orrery) · [導入ガイド](https://github.com/gyroid-eth/orrery/blob/master/README.md#始める) · [Dashboard API](docs/api.md) · [開発者向け文書](docs/README.md) · [変更履歴](CHANGELOG.md)

</div>

<br>

> **はじめて ORRERY を使う方へ**
> 日常の操作と最初の導入は、ブラウザ画面を提供する本体 repository [**gyroid-eth/orrery**](https://github.com/gyroid-eth/orrery) から始めるのがおすすめです（1 行インストーラーで Cockpit と Telemetry がまとめて入ります）。
> → [**クイックスタートと使い方（ORRERY README）**](https://github.com/gyroid-eth/orrery/blob/master/README.md#始める)

---

## この repository の役割

ORRERY は 2 つの repository で構成されています。[`gyroid-eth/orrery`](https://github.com/gyroid-eth/orrery) が操作画面（Cockpit）を、この **ORRERY Telemetry** がローカル実行基盤とデータ層を担います。

![cockpit と Telemetry は同じ agent を見る 2 つの画面](https://raw.githubusercontent.com/gyroid-eth/orrery/master/docs/images/cockpit_telemetry_relation.svg)

| コンポーネント | 役割 | 既定の待ち受け |
| --- | --- | --- |
| **Dashboard & API** | エージェントの稼働状態・会話履歴・関係図・利用枠・コンテキスト残量などを観測し、Cockpit と CLI へ HTTP API を提供 | `127.0.0.1:8770` |
| **ORRERY Mail** | エージェント同士の依頼・報告・受信通知・ファイル予約（同時編集の衝突防止）を担うローカル MCP サーバー | loopback（既定 `127.0.0.1:18765`・`/mcp`） |
| **Multi-harness Launcher & Hooks** | Claude Code・Codex・Gemini（Antigravity）・dsh・Hermes の起動・再起動・権限切替・会話引き継ぎを共通化 | ローカル `tmux` |
| **Mobile Relay** | スマホ・タブレット向け画面の配信と、Tailscale 経由の安全な状態閲覧・割込指示（Steer）を中継 | `127.0.0.1:8781`（任意で Tailscale Serve） |
| **Installer & Diagnostics** | macOS / Ubuntu / WSL2 向け導入（`scripts/install.sh`）・診断（`agentstack-doctor`）・自己検査（`agentstack-selftest`） | ローカル CLI |

Dashboard API 74 では、稼働中の dsh と Hermes の effort を変更でき、モデルの選択可否をエージェント一覧で確認できます。API 75 では、標準起動時にファイルのまとめ読みと予約を伴う一括編集の指示を追加できます。[Dashboard API リファレンス](docs/api.md)

API 77 は macOS と Linux／WSL の負荷、メモリ、`/tmp` の空きを表示し、孤立した自動化ブラウザをローカル接続から閉じる操作に対応します。[マシンの状態とブラウザ](docs/api.md#machine-resources)

API 78 では、Peer Mail で接続した別の機械の計測結果を読み、その機械の孤立した自動化ブラウザを閉じられます。[マシンの状態とブラウザ](docs/api.md#machine-resources)

API 79 では、取得できる機械の計測結果に GPU 使用率が含まれます。[マシンの状態とブラウザ](docs/api.md#machine-resources)

API 80 では、1 つの Mail トピックのメッセージを宛先ごとの既読・確認つきで読めます。[Mail トピックの読み取り](docs/api.md#get-apimailtopic)

新規に install した ORRERY Mail は、空のデータベースを初期化する時点で単一の
canonical project と `namespace_metadata.scope_mode=instance` を書き込み、最初から
**instance scope**（新しい方式）で始まります。切り替え作業は不要です。既存の
**project scope**（古い方式）環境は通常の installer / updater では変更しません。
切り替える場合だけ [`agentstack-cutover`](docs/instance-scope-cutover.md) を使います（`agentstack-scope-migrate plan` は読むだけの事前検査です）。

---

## リポジトリ構成

| ディレクトリ | 役割 |
| --- | --- |
| `dashboard/` | ローカル HTTP API・Dashboard UI・Mobile Relay（`8770` / `8781`） |
| `packages/agentstack_mail/` | 同梱 ORRERY Mail サーバー＆CLI（既定 `18765`） |
| `hooks/` | Claude Code・Codex・Gemini（Antigravity）・dsh・Hermes 向けランチャー＆イベントフック |
| `scripts/` | `install.sh`・更新・事前検査・診断スクリプト（`doctor.sh`・`selftest.py` ほか） |
| `bin/` | `agentstack-mailctl`・`agentstack-mobile`・`agent-start` などの CLI 群 |
| `tests/` | pytest 回帰・隔離テストスイート（実行方法は [CONTRIBUTING.md](CONTRIBUTING.md)） |

---

## 目的別ナビゲーション

| やりたいこと | 参照先 |
| --- | --- |
| **ORRERY を丸ごと使い始めたい**（推奨） | [クイックスタートと使い方（ORRERY README）](https://github.com/gyroid-eth/orrery/blob/master/README.md#始める) |
| **Telemetry 単体で導入・確認したい** | [Telemetry 単体の導入と使い方](https://github.com/gyroid-eth/orrery/blob/master/docs/getting-started.md) |
| **HTTP API・フック・内部契約を調べたい** | [開発者向け文書](docs/README.md) · [Dashboard API リファレンス](docs/api.md) · [Hooks と運用 helper](docs/hooks.md) |
| **開発に参加・テストを実行したい** | [開発と試験（CONTRIBUTING）](CONTRIBUTING.md) · [変更履歴（CHANGELOG）](CHANGELOG.md) |
| **ライセンスと同梱コンポーネントの来歴を確認したい** | [ライセンス（LICENSE）](LICENSE) · [第三者コンポーネントと同梱 Mail の来歴](docs/third-party.md) |

---

## ライセンス

ORRERY Telemetry は **Apache License 2.0 と "Commons Clause" License Condition v1.0**（[LICENSE](LICENSE)）の下で公開しています。OSI の意味での open source ではなく、source-available です。

- **許可なくできること**: 使う（会社の仕事での利用を含む）、変える、移植する、fork する、無償で配る、plug-in やサービスを作る。
- **許可が要ること（売ること）**: ソフトウェア、またはその価値の全部か大部分がソフトウェアから来る製品・サービスを売ること（有料の hosting、有料のサポートやコンサルティングを含む）。
- **無保証**: ソフトウェアは現状のまま提供され、明示・黙示を問わずいかなる保証もありません。

これまでの版は PolyForm Perimeter License 1.0.1 のままです。販売の許可については maintainer（gyroid）に GitHub で連絡してください。
