# 設定

このページは ORRERY の文書に移りました。[ORRERY でこのガイドを読む](https://github.com/gyroid-eth/orrery/blob/master/docs/telemetry-configuration.md)。

<a id="明示freshの設定切替準備"></a><a id="準備済みfreshを通常起動へ保存する"></a><a id="dashboard-service-の-log-と再起動"></a><a id="dashboard--serverpy"></a>
<a id="lan--vpn-から使う場合の-host-設定"></a><a id="project-key-がない場合"></a><a id="deepseekやlocalの接続先を複数残す"></a><a id="output--deliverables"></a>
<a id="installer"></a><a id="reservation-の保護範囲と移行"></a><a id="launcher"></a><a id="child-spawn"></a>
<a id="skill"></a><a id="advanced-helper-override"></a><a id="内部値"></a><a id="mcp-endpoint-の注意"></a>
<a id="spawn-directory"></a><a id="claude-model-catalog"></a><a id="codex-model-catalog"></a><a id="portrait-overlay"></a>
<a id="annotation"></a><a id="security-boundary"></a><a id="関連文書"></a><a id="agentstack_mail_launchd_label"></a>
<a id="native-connections"></a>

## エージェントが以前の会話を探す

`orrery-find 設計 変更 --since 7d` は、この PC の過去 7 日間の発言から両方の語を含むものを探します。ツールの出力は対象外です。既定は 30 日間、最新 20 件です。`--since all` で全期間、`--agent NAME` で相手を限定します。`orrery-find --open ID --around 3` に結果の ID を渡すと前後も読めます。45 秒で中断した場合は、表示された `--continue` 付きの命令で再開できます。

## ローカルモデルの操作

鍵の要らない Local 接続（llama.cpp ルーター、llama-swap、Ollama）は、設定ファイルなしで **Machine resources** から一覧・Load・Unload が動きます（Ollama は `/api/tags` と `/api/ps` で自動判別し、導入済みモデルだけを表示します）。

自作の起動スクリプトやモデルの組を操作したい場合は、モデルのある PC の実行環境に `model-profiles.json`（通常は `~/.agentstack/runtime/model-profiles.json`）を置きます。最小構成は次の 4 項目（`name`・`id`・`load`・`unload`）だけです。命令は絶対パスの引数配列で書き、shell を通しません。

```json
{"provider":"studio","models":[{"name":"Harbor","id":"harbor-8b",
 "load":["/opt/bin/modelctl","start","harbor-8b"],
 "unload":["/opt/bin/modelctl","stop","harbor-8b"]}]}
```

必要に応じて `gpus`・`members`（組）・`exclusive`（同時入れ替え）・`estimate_seconds`・`previous_seconds`・`before_load`・`on_stop`・`status`（JSON 読み取り命令）・`check`（終了 0 で稼働、`stopped_codes` で停止）を追加できます。直接検出・`model-profiles.json`・`ORRERY_MODEL_COMMAND` は同じ一覧に並び、同じ接続に重複がある場合は `ORRERY_MODEL_COMMAND` を優先し、同一操作の二重定義は無効と明示します。

**エージェントへの依頼例**: 「この PC の Harbor を ORRERY に追加して。今の接続と起動・停止コマンドを確認し、設定案と止まる物を見せて。実行はしないで。」

### 既存の `ORRERY_MODEL_COMMAND` を使う場合

管理用プログラムを使う場合は、モデルのある PC でダッシュボードの起動環境に次のように設定し、再起動します。実行ファイルは絶対パスで指定します。別接続の直接検出とは併用でき、直接検出したモデルの操作はそのまま直接送ります。同じ接続に重複がある場合は `ORRERY_MODEL_COMMAND` を優先します（故障時に別経路へ切り替えません）。解除するには変数を削除して再起動します。

Ollama 1 台を外部命令として動かす場合は、[Python 標準ライブラリだけで動く例](../examples/ollama_control.py)も使えます。Python とスクリプトのパスは実際の絶対パスに置き換えてください。

```sh
export ORRERY_MODEL_COMMAND='["/usr/bin/python3", "/opt/orrery-telemetry/examples/ollama_control.py"]'
```

操作を有効にするには、`OLLAMA_CONTROL_PROVIDER`（既定 `ollama`）を Local の登録名に、`OLLAMA_CONTROL_URL`（既定 `http://127.0.0.1:11434`）をその先頭の接続先（`url_index=0`）から末尾の `/v1` を除いた URL に合わせます。
Ollama は処理中の要求数を返さないため、確認画面では外部からの利用状況は不明と表示されます。

標準入力が `{"operation":"status"}` の場合の標準出力例を設定例の下に示します。

```sh
export ORRERY_MODEL_COMMAND='["/opt/example/model-control", "--json"]'
```

```json
[{"provider":"example","url_index":0,"revision":"v1","busy":false,"inflight":0,"models":[{"id":"sample","phase":"idle","load":{"drops":[]}}]}]
```

`drops` は解放されるモデル ID の全件です。読み込み済みなら `phase` を `ready` にし、`unload.drops` に自身を含めます。確認後の要求には `operation`（`load` または `unload`）、`provider`、`url_index`、`model`、`revision`、`drops` が入ります。実行前に版と影響範囲を再確認し、変化があれば拒否します。成功時は `{"ok":true}` を返し、次の状態取得に結果を反映します。「全部」で接続した PC からも操作できます。

## Worktrees の仕事名

Graph の Worktrees で題を押すと、この端末の実行環境に名前を保存できます。空欄で保存すると自動の題に戻ります。スマホでは Reader と送信の許可が必要です。Git の履歴や設定は変更しません。

表示中、GitHub の origin と基準枝を確認できる場合は、認証済みの `gh` で対象リポジトリの基準枝宛ての PR を最大 1,000 件、15 分間隔で取得します。取得項目は題・状態・基準枝・先端のコミット ID です。手動の題は送信しません。取得できなくてもローカル履歴を使えます。

全 5 ハーネスで共通です。`X-Orrery-Worktrees: 1` を付けた `GET /api/worktrees` で対象の行を確認し、`id` と `revision` をそれぞれ `ID` と `REV` に設定します。任意の入力を渡すときは JSON エンコーダを使ってください。

```sh
curl -fsS --noproxy '*' -H 'X-Orrery-Worktrees: 1' -H 'Content-Type: application/json' -d "{\"id\":\"$ID\",\"revision\":\"$REV\",\"title\":\"Full access\"}" "http://127.0.0.1:${AGENTSTACK_PORT:-8770}/api/worktrees/title"
```

- **表示対象リポジトリ（`All repos` / `Hidden`）**: `All repos` からローカルや接続先（フルアクセス peer）のリポジトリを追加でき（上限 12 件）、目のボタンで隠したリポジトリは `Hidden` から戻せます。設定は接続先ユーザーの runtime に保存され、同じダッシュボードを開く端末で共有されます。
- **予約の理由からの題と記録期間**: 最初のファイル予約の `reason` を `Task: 短い目的`（72 文字以内、改行・秘密・パスなし）にすると、照合できた管理下 Git 更新に題が残ります（手動の題を優先）。作業場所ごとのファイル予約と滞在の記録は、この端末に最長 30 日分保持します。

## 新規 worktree の作成先（`AGENTSTACK_WORKTREE_ROOT`）

**New agent** で Git リポジトリを選ぶと、既存の worktree への合流（**Join**）か、管理用フォルダへの新しい worktree 作成（**New worktree**）を選べます。既定の作成先は `<install_root>/worktrees`（通常は `~/.agentstack/worktrees`）で、`AGENTSTACK_WORKTREE_ROOT` で変更できます。起動先のフォルダを絞っている PC でも、条件を満たせば管理用フォルダへ作成できます。

`AGENTSTACK_WORKTREE_ROOT` が次のいずれかに当たる場合は新規作成を止め、理由（`create_reason`）を表示します: 非対応の OS（Linux / macOS 以外）、`..` を含む、相対パス、symlink を含む、ディレクトリでない、`Syncthing` または `Obsidian` を含む、書き込み不可。
