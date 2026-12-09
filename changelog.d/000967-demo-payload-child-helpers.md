### dashboard demo で新規エージェントの一覧が 503 になる問題を一部修正

`scripts/dashboard-demo.py` が複製する payload に `hooks/child_tools.py` と `hooks/child_resume.py` を加えました。demo の `/api/spawn-names` が helper の欠落で 503 を返さなくなります。
