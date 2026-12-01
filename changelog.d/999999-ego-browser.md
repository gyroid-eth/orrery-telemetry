### ego lite browser for child agents

- Claude の ego skill 隠しは、その skill が実際にインストールされている時だけ `--settings` を足す（CI の ego 無し環境を変えない）。
- 古い child_tools stub（`ego_state` なし）でも spawn catalog が壊れないようにする。
