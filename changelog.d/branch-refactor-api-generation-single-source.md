### API の世代番号を、文書に書き写さない形に変更

`docs/api.md` と ChatGPT 読み取りアダプターの README から、今の API 世代の番号を外しました。今の番号は `GET /api/version` の `api` で、アダプターが対応する世代は `SUPPORTED_APIS` で確かめられます。API の動きと番号は変わりません。
