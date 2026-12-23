### 修正

- `agentstack-await-reply` で返事を待つ間に、別の相手から届いた Mail の通知が消えることがある不具合を直しました。`fetch_inbox` は、返した message の通知だけを消します。
