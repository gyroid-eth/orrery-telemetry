### 子の生死が分からないときは消さない

`tmux has-session` が不明を返した場合は、生きていないと見なして片付けていた動作をやめました。確かめ直しても不明なら、session・登録・作業 folder を残して `runtime/spawn_incidents.log` に「unknown」と記録します。
