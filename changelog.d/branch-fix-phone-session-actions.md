### スマホから Exit・Resume・モデルの切り替えなどができなかった不具合を修正

スマホで Exit・Resume・effort・権限の変更・モデルの切り替えをしようとすると、「Could not reach this agent. Try again.」などと出て、どれもできない事がありました。元どおり使えるようにしました。

agent の一覧を読むのに時間がかかる PC でも、スマホの切り替えと effort の変更は、途中で諦めずに 15 秒まで待つようにしました。effort の変更中は「Changing effort…」と出ます。
