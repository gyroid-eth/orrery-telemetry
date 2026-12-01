### スマホの graph で exit 済みの agent を暗くする

`finished` / `retired` の node を `gone` と同じ濃さに落とし、動いている子・待機中の子は変えません。graph の `present` も exit 済みを「いる」と数えないようにします。
