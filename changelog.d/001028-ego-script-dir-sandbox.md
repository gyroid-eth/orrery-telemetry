### ego lite の子は script をファイルに書かなくなりました

- ego lite を使う子への指示は、script を child runtime dir に保存するのをやめ、`ego-browser nodejs` の標準入力へ quoted here-document で渡します。
- dsh の既定 `workspace-write` など、作業フォルダ外への書き込みを承認制にしているハーネスでも、最初のブラウザ操作で承認を求めません。WSL の `wslpath` 指示はそのままです。
