### 稼働中の Claude Code と Codex CLI のコンテキスト使用率を表示

Claude Code の同梱 statusLine helper が受け取る JSON と Codex CLI の rollout を、稼働中の会話との紐づけを確認してから使用率の表示に使います。カスタム statusLine の表示を保ったまま利用でき、観測値がない場合は従来どおりペインの表示から読み取ります。
