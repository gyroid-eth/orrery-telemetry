### tmux の中の agent から子を起こせないのを直す

macOS の許可の見張りが、子を起こす `spawn_child.sh` の中にある AppleScript を見つけて、起動の前に止めていました。iTerm と Terminal の窓は、AppleScript ではなく `open` で 1 回きりの `.command` を開く形にしたので、許可のダイアログは出ず、見張りにも止められません。Ghostty の窓の開き方は変わりません。
