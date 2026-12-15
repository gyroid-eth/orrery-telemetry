### install の共通指示の案内に、端末が無い agent 向けの更新手順を追加

「managed instructions differ」の案内に、端末が無い agent やスクリプト向けの行を足しました。各 harness の setup を `--plan --json` で確かめ、`--apply --assume-yes --plan-id <plan_id>` で入れます。`--instructions-only` などの対話用の 1 行コマンドは、これまでどおり案内に残ります。
