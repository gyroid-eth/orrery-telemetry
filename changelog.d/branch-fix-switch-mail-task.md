### 切り替えの確認の答えに、親からの最初の Mail を足す

`POST /api/switch` の `check_only` の答えに、親から届いた最初の Mail を `request` として足しました。別のプロバイダーに替えた agent へ、Mail で受け取った依頼を渡すために Cockpit が使います。
