### NETWORK を差分更新にし、閉じている間は本当に止め、DECK を外す

NETWORK は poll のたびに全部の node と edge を作り直し、力学も再点火していました。600 体・Mail 4,000 件の fixture では、1 回の更新が平均 224 ms でした。変わった node の属性だけを更新し、edge は組が同じなら数と幅だけを直すようにして、48 ms になりました。全体の作り直しは、node の増減や edge の組が変わったときだけです。

`net-pause` は、これまで poll を止めるだけで、走っている力学・Mail の彗星・CSS の animation は動き続けていました。pause で rAF と彗星を止め、animation も止めます。resume で戻ります。

カード表示（DECK）と、その切り替えを外しました。古い `?view=deck` のリンクは NETWORK を開きます。
