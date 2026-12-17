# 旧世代を整理する

[English](cleanup-generations.en.md)

WSL / macOS で、同じユーザーのエージェントとサービスを停止し、更新・起動・アンインストールが並行しない時間にリポジトリから実行します。プロセス検査は一時点の観測で、起動をロックしません。別ユーザーとの共有環境や世代内にマウントがある場合は使わないでください。

```sh
python3 scripts/cleanup-generations.py --dry-run
# would remove の全行を確認してから実行
python3 scripts/cleanup-generations.py --apply
```

既定は ~/.agentstack です。別の設置先は両方に `--install-dir` で物理パスを指定します。通常のインストールでは削除しません。`scripts/storage-report.py` は容量の確認専用です。

現行と直前の世代を保持します。旧版で直前の記録がない場合は、更新記録などで確認したディレクトリ名だけを `--previous-hermes`、`--previous-dsh`、`--previous-mail` で両方のコマンドに指定できます。推測せず、不明なら省略してその種類をスキップしてください。

所有証明のない世代（managed_root のない旧 DSH を含む）、共有 profiles、既定外の Mail 配備、renders は残します。古い render は削除済みの venv を指すことがあります。ps と lsof が必要です。検査に失敗すると停止します。削除は取り消せません。
