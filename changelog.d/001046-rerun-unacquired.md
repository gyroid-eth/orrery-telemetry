### macOS の runner が付かず cancel された tests を 1 回だけ自動で回し直す

- runner が付かずに cancel された job があり、head が最新のときに限り、`tests` の run を `--failed` で 1 回回し直します。PR の code は checkout しません。
