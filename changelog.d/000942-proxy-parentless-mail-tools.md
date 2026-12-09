### 親のいない session の Mail 道具を Claude と同じにする

親のいない direct binding だけ、session-bound proxy が Claude の直接接続と同じ
ORRERY Mail の道具を出すようにしました。親のある子は今の 11 個のままです。

- `AGENTSTACK_PROXY_STANDALONE=1` を明示した standalone 起動だけが広い面を得ます。
  親の環境変数が無いだけでは広げず、判定できない Codex App bridge も 11 個のままです。
- 固定する引数（自分の名前・project・token）は 1 つの表から dispatch と schema の
  両方に適用し、上流 schema からはその引数を隠します。`reserve_files` などの
  既存名は残し、同じ働きの上流名は二重に出しません。
- `register_agent` / `macro_start_session` / `ensure_project` は、別の名前・project・
  token を渡す呼び方を拒否します。`register_agent` などの返り値からは
  `registration_token` 系を redact します。
- `retire_agent` / `unretire_agent` は自分だけ、contact 系は自分の側だけを固定します。
- standalone の Claude/Codex/Antigravity/永続 profile では 28 個を出したまま、
  `macro_contact_handshake`・`search_messages`・`summarize_thread`・
  `retire_agent`・`unretire_agent` の 5 つだけ自動承認から外します（Claude
  トップレベルと同じく確認を出します）。承認一覧は
  `hooks/child_resume.py` の `PARENTLESS_APPROVED_TOOLS` 1 つが正本です。
  親のある子の承認一覧は変えません。

固定引数の表の全行、別名の拒否、秘密の非表示、起動経路ごとの standalone 判定を
試験で固定しました。Codex App bridge は bootstrap 前には root と child を区別
できないため、狭い方（11 個）に倒しています。
