# Telemetry の CPU 計測と Rust JSONL PoC

上流承認未確認の提案段階です。今回の合成 fixture では Rust を採用しません。長いログの末尾と追記前後の再読込では、標準デコーダーを直接使う Python が、両方のバッチで Rust より CPU 時間と経過時間を短縮しました。Python の変更は [PR #741](https://github.com/gyroid-eth/orrery-telemetry/pull/741) に提出しました。Rust のコードは [fork の PoC](https://github.com/kame447/orrery-telemetry/tree/bench/rust-jsonl-poc-739-20261202/bench/rust-jsonl-poc) にあります。

## 先行改善後のプロファイル

macOS 27.2.1 arm64、CPython 3.14.9、RAM 32 GiB、tmux 3.8。master `cfa371e6a0e1` に #728、#729、#733、#734、#736 を順に重ねた隔離チェックアウトを使用しました。計測対象は生成した SQLite、会話 JSONL、成果物と専用 tmux ソケットです。

各行は別プロセスで実行し、最初の一回を除く 11 回の中央値です。最大 RSS は起動と fixture の準備を含むプロセス全体です。I/O カウンターと cProfile は計時とは別に一回ずつ採取しました。CPU は計測プロセスの user＋system time です。wall との差には外部プロセス待ちやスケジューリングも含まれます。

| 処理と fixture | wall ms | CPU ms | Peak RSS MiB | I/O と計算の内訳 |
| --- | ---: | ---: | ---: | --- |
| Live roster、登録 1,000・live 2 | 20.015 | 17.055 | 96.02 | SQLite 5 接続／約 236,000 VM 命令。残りは行の組み立て・モデル名正規化など。tmux とプロセスの応答は固定。 |
| 親子グラフ、登録 1,000・宛先行 25,000 | 60.829 | 50.079 | 96.19 | SQLite 1 接続、5 文、約 2,011,000 VM 命令。クエリとカーソルの走査が残る。 |
| 全グラフ、同じ fixture | 200.688 | 100.453 | 96.23 | SQLite 1 接続、7 文、約 4,806,000 VM 命令。単独の cProfile ではカーソルの `execute` が約 157/206 ms。 |
| 成果物、500 ファイル・変更なしの TTL 更新 | 69.664 | 20.729 | 87.89 | `stat` 527、`lstat` 5,008、本文 open 0、ディレクトリ列挙 0。主にメタデータとパスの解決。 |
| ターン状態、変更後の Codex ログ末尾 | 19.006 | 8.767 | 41.20 | 1 open、512 KiB 読み込み。cProfile の約 13/17 ms が `_rows` 内の分割、JSON デコードとリスト作成。 |
| ターン状態、同じログのキャッシュヒット | 0.005 | 0.005 | 40.91 | `stat` 1、本文読み込み 0。 |
| tmux 一覧、専用ソケットの 12 セッション | 46.008 | 4.622 | 31.88 | 3 クライアント呼び出し。cProfile の約 24/36 ms は Python 側の `poll`。tmux プロセスの CPU は表の CPU に含めていない。 |

#733 の Mail キューは既存の [隔離 Git 計測](https://github.com/gyroid-eth/orrery-telemetry/pull/733) を参照しました。今回の計測対象のうち、JSONL の `turn_outcome._rows` は I/O や状態判定を動かさずに差し替えられる CPU 処理でした。

## Python と Rust の比較

各セルは **wall ms / CPU ms / peak RSS MiB** です。7 個の独立プロセスの中央値を 2 バッチ採取し、その範囲を記載します。実行順はバッチ内で交替させました。定常は各プロセス内 30 回の再読込を平均し、起動込みは新しい Python プロセスで一回だけ観測します。両方ともファイル読み取り、UTF-8 デコード、Python の結果オブジェクトへの変換と状態判定を含みます。起動込みには Python とモジュールの起動も含みます。OS のページキャッシュはそのままです。

| fixture | 計測 | 現行 Python | Python デコーダー再利用 | Rust / PyO3 |
| --- | --- | ---: | ---: | ---: |
| 短いログ、7.5 KB | 定常 | 0.169–0.172 / 0.141–0.147 / 26.31–26.34 | 0.144–0.185 / 0.132–0.142 / 26.25–26.33 | 0.154–0.191 / 0.148–0.157 / 26.77–26.78 |
| 短いログ | 起動込み | 97.090–107.119 / 84.787–90.762 / 26.41–26.50 | 87.310–98.915 / 82.074–87.791 / 26.42–26.53 | 98.642–139.133 / 87.529–89.189 / 26.86–26.91 |
| 28.38 MB の末尾 512 KiB | 定常 | 10.759–11.145 / 8.588–8.965 / 35.22–35.23 | 9.795–10.375 / 8.298–8.419 / 35.20–35.34 | 10.564–12.528 / 8.812–8.853 / 33.77–33.80 |
| 長いログの末尾 | 起動込み | 117.903–199.618 / 102.146–103.907 / 35.00–35.11 | 118.795–171.176 / 92.328–99.049 / 35.00–35.11 | 114.657–174.850 / 94.856–103.514 / 33.69–33.75 |
| 破損・Unicode、12.6 KB | 定常 | 0.234–0.262 / 0.210–0.211 / 26.23–26.34 | 0.228–0.248 / 0.205–0.207 / 26.25–26.27 | 0.309–0.313 / 0.262–0.276 / 26.89–26.95 |
| 破損・Unicode | 起動込み | 79.983–125.895 / 75.847–86.487 / 26.52–26.53 | 76.104–111.687 / 72.211–89.491 / 26.55–26.58 | 85.886–120.923 / 81.591–89.080 / 26.86–26.91 |
| 追記前後、末尾の再読込 2 回 | 定常 | 14.127–22.241 / 13.712–16.573 / 35.31–38.16 | 11.794–20.069 / 11.583–15.069 / 35.45–38.00 | 15.026–20.871 / 14.487–15.740 / 36.78–37.27 |
| 追記前後 | 起動込み | 72.682–169.218 / 69.778–105.024 / 35.33–35.41 | 74.094–138.747 / 71.085–117.335 / 35.33–35.48 | 74.607–187.552 / 71.979–119.262 / 33.83–33.98 |

デコーダー再利用は長い末尾の wall を 7–9%、追記前後の CPU を 9–16% 短縮しました。Rust は長い末尾の peak RSS を約 1.4 MiB 減らしましたが、最適化した Python より定常 CPU が約 5–6% 多くなりました。破損・Unicode のケースでは Rust が Python の互換デコーダーに戻る行があり、定常 CPU は約 28–33% 増えました。起動込みの wall は変動が大きく、Rust を採用する根拠には使いません。

全行を JSON として再シリアライズし、キー順、重複キーの結果、巨大整数、非有限値、符号付きゼロを含めて完全一致を確認しました。破損 JSON、無効 UTF-8、Unicode の行区切りとエスケープ、ネスト上限も fixture に含まれます。追記の時間計測は固定した二つのスナップショットを読み、回帰照合では同じファイルへ実際に追記してキャッシュ失効と状態の更新を確認します。隔離した統合ツリーの関連テストは 133 件成功しました。

## 配布境界とフォールバック

| 対象 | ビルド・配布境界 | 確認結果 |
| --- | --- | --- |
| macOS | Rust/Cargo、Apple SDK/リンカー、対象 CPython。arm64 と x86_64 は別 wheel、または両方を確認した universal2。wheel の最小 macOS は実際の deployment target に合わせる。 | arm64 の `cp311-abi3-macosx_11_0_arm64` をビルドし、隔離した CPython 3.11.17 / 3.14.9 の両方でインストールと一致検証に成功。Intel macOS 向けの解決ではこの wheel が拒否された。 |
| Linux / WSL | 対象 CPU ごとに manylinux の glibc 基準を選び、対応するビルド環境か Zig でビルドして監査する。musl は musllinux wheel を別途用意する。 | Linux x86_64 向けの依存解決で macOS wheel が拒否された。本 PoC の Linux wheel のビルドと実行は未検証。 |
| Windows | 対象 CPU の MSVC リンカーと Python の import library が必要。対象ごとに win wheel を作る。Windows 内の WSL は Linux 側バイナリーを使う。 | Windows x86_64 向けの依存解決で macOS wheel が拒否された。本 PoC の Windows wheel のビルドと実行は未検証。 |

ベンチマークは macOS/Linux の `resource` と `wait4` を使用します。通常の GIL 付き CPython を対象とし、free-threaded ABI は別の配布・試験対象です。macOS のローカルビルドでは既存ツールチェーンの `rust-objcopy` が strip 時に LLVM ライブラリーを解決できない警告を出しました。生成 wheel のインストールと実行は成功しました。配布条件は [Maturin の配布ガイド](https://www.maturin.rs/distribution) と [PyO3 の ABI ガイド](https://pyo3.rs/main/building-and-distribution) を参照しています。

現行インストールでは Python 経路が使われます。bench も既定は Python の既存版と最適化版だけです。将来ネイティブ版を再検討する際は、対応 wheel がない環境・import やロードに失敗した環境でも Python で処理できることが条件です。PoC 内の JSON 互換フォールバックは入力行単位で働きます。

## 再現

先行 PR の head は次のとおりです。

| PR | head |
| --- | --- |
| #728 | `9219d28f37f0dc443ebef97506ac05b3d2e3a74d` |
| #729 | `c4298aae2ba8e1b00b007cab97cd22446b7a02b0` |
| #733 | `8d3acd287ac5eac4695d2684f4e4fbec0da6be1a` |
| #734 | `1b614a04cc97023f3e1f97d212bf7cb0076e6564` |
| #736 | `ac70b9dce551dfc96086fed204f9d588ca25cf48` |

各 head の `cfa371e6a0e1..<head>` を古いコミットから順に別 worktree に適用します。#736 の適用で `dashboard/server.py` の `_AgentsAnswer.__init__` が競合するため、#728 の `live_first` と `defer` を残し、`self.payload` の計算全体を #736 の `with _display_observation_scope():` で囲みます。計測時は `--source` をその隔離 worktree に向けます。

```sh
for selected in roster graph-lineage graph-full deliverables transcript transcript-hit tmux; do
  python bench/profile_cpu_739.py --source "$BENCH_SOURCE" --case "$selected" --repetitions 11
done
python bench/compare_jsonl_739.py --source "$BENCH_SOURCE" --verify-only
python bench/compare_jsonl_739.py --source "$BENCH_SOURCE"
```

Rust の列を再現する場合は、fork の手順でリリース wheel を作り、隔離環境にだけインストールします。その環境の Python から最後のコマンドに `--rust` を付けて実行します。出力照合だけなら `--rust --verify-only` を使います。
