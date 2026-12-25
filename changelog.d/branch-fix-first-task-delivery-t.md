### 子を起こす時の最初の依頼が赤い Not delivered にならないように

`GET /api/mail/terminal-delivery` で、登録直後の最初の 1 通（120 秒以内）に記録された `session_not_found` を表示対象から外します。届いた印（`Shown in terminal`）にはせず、本当に端末が無い相手や 2 通目以降はそのまま `Not delivered` を出します。過去の記録にもそのまま効きます。
