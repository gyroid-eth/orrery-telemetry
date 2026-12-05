### インスタンススコープで終了したエージェントを再開できるように

Mail がインスタンススコープの環境では、resume が `Claude Mail could not be unretired; refusing resume` で必ず止まっていました。Dashboard は正規の project key を省いて Mail を呼ぶため、応答の `project_key` は `null` になります。この場合に限り `null` を受け付けます。エージェント名と状態の確認は変わらず、別の project key が返れば拒否します。project モードの動作は変わりません。
