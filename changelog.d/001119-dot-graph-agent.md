### OpenAI dot を ORRERY の agent として名簿とグラフに表示する

OpenAI dots の常駐イベントシンクを ORRERY の 1 体の agent として、DECK の名簿・Planetarium・Lineage・cockpit の小地図に表示し、ほかの agent との ORRERY Mail のやり取りもグラフ上で確認できるようにしました。既存のメダリオンに専用の小さなアイコン（`dot.svg`）を表示し、カスタムプロフィール画像にも対応しています。文字のチップは追加していません。dot は端末を持たないため Exit・端末操作・effort・resume は非対応として扱い、生存確認は既存の永続ブリッジ検査に同乗して行うので、新規の `ps`・ポーリング・タイマーは増えません。dot がいないときはマニフェスト候補を先に絞って DB 照会をスキップします。
