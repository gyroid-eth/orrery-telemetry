### 鍵が引けない理由を分けて出す

Secret Service に一致する項目が無いことを確認できたときは `credential_item_missing`、鍵束が locked のときは従来の `credential_keyring_locked`、照会できないときは従来の `credential_unavailable` を出します。確認できない失敗を「項目なし」と断定しません。`ReadAlias` が `/` の Secret Service では、保存先の collection を指定するよう秘密を含まない警告を出し、起動は止めません。起動に失敗した画面でも、確認できた項目なしをその理由として表示します。残高・利用量では「鍵が無い」と「認証失敗」を別の表示にしました。
