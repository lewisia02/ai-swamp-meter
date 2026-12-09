# 機能一覧を作る（Step 4 の準備）

[cycle.md](cycle.md) の「準備（工程で1回）」から読む。何をどの Feature で・どの順に作るかを、実装に入る前に1つの表で決め、ユーザーの承認を得る。

| 置き場所 | 中身 | 承認の対象か |
|---|---|---|
| `runs/plans/feature-catalog.yaml` | 機能一覧の案（書式は `tools/schemas/feature_catalog.schema.json`） | 対象。承認後に `import-catalog` が `ledger/catalog.yaml` に取り込む |
| `runs/plans/feature-links.yaml` | 依存の線の一覧（書式は `tools/schemas/feature_links.schema.json`）。境目の自信・作り物のデータ・人への問いも持つ | 対象外。一覧の根拠として添える。線の結果は、検査で見つかった違いとして機能一覧の `uses` に写し、承認するのは `uses`。承認の取り込み（`--by --links`）は、線の両端・種類・強さだけを `ledger/catalog_links.yaml` に、承認した版の記録として写す（理由・自信は写さない） |
| `runs/reports/feature-catalog-summary.md` | 1枚の要約（`import-catalog --dry-run --links` が書く） | 一覧と一緒に示す |

## 考え方

- **分割を大・中・小の3つの粒度で考える。** 大＝節目（`stages`。そこまで進むと動くものが増え、到達点を確かめる所）、中＝Feature（システム機能一覧の FUNC-*）、小＝設計要素（とその一部）。Feature のサイクルの「段」（段0〜10）とは別のもの。Feature の中の分け方（Functional Unit・Task）は、Feature の計画（dev-planner）が決める。ここでは「どの Feature が持つか」だけを決める。
- **依存は手で書かない。** 設計書の表から機械で拾い、本文で確かめる。線は、有無と向きだけでなく、種類と強さで評価する。
- **境目と線のそれぞれに、根拠の規則で自信を付ける**（割合は付けない）。低いものは確定させない。
- **手間の上限は半日〜1日。** 機械で拾える所は機械に任せる。深く読むのは、下の「深く確かめる範囲」だけにする。
- **一覧を作る前に、Feature の範囲・順序・段階に関わる既存の決定（DEC-*）を読み返し、一覧に反映する。**

## ① 設計要素を挙げ、線を機械で拾う

- **設計要素**：詳細設計書のトレーサビリティ表の対象（画面・外部I_F一覧の冒頭で選んだ種類の要素と、共通部分の`MOD-*`）を全件、機能一覧の案の `design_elements` に挙げる。**表に共通部分（`MOD-*`）や運用の定期処理（`BAT-*`）が無い、または選んだ種類なのに要素が無い場合は、詳細設計の不足として扱い（`/04-coding` Step 4「設計の不足・矛盾」）、一覧側で名前を付けて埋めない。**今回の実装対象外は `scope: deferred` と根拠のDEC-*で残す（消さない）。一部だけ対象外の要素は `in_scope` とし、対象外の部分を `note` に書く。
- **線**：`python tools/ledger.py catalog-links --draft` が、`docs/` の表の「使う設計要素」「呼ぶ画面」の列から、要素→要素の線の下書きを `runs/plans/feature-links.draft.yaml` に作る。線ごとに出どころ（文書・表の見出し・行）が付き、範囲や「全 X」のような広い書き方から拾った線には印（`broad`）が付く。機能一覧の案があれば、その `design_elements` の要素だけに絞る（先に上の設計要素を挙げる）。
- 列を持つ表が1つも無いと、コマンドは止まる（線が無いのではなく、確かめていない）。出力の「読めなかった書き方」は、本文で確かめて手で足す。
- **機能一覧の前に実物で確かめきれなかった前提**（公開されていない形の記録・外部の道具の振る舞い・受け取った素材に依存する【前提】。`/04-coding` Step 1で、引き渡し先が「コーディング工程」の申し送りから拾う）は、確かめを未決事項（TBD-*）に登録し（期限：コーディング工程。内容に、確かめ方と、崩れたときに直す所を書く）、その前提に依存する設計要素から、その TBD への `decision_wait` の線を手で足す。申し送りのID（成果物ごとの番号）を線の先にしない（状態を機械で読めず、着手を止められない）。仮の値で進めず、確かめるまで作らない要素は `required` にする：TBD が閉じる（管理表の状態が Closed になる）まで、その要素を `implements`・`extends` に持つ Feature の `ledger.py start` が止まる（`--reason` で越えられ、理由が Feature に残る）。
- 下書きを `runs/plans/feature-links.yaml` に写してから、②へ進む。

## ② 線を確かめ、種類・強さ・自信を付ける

**種類**（`kind`）。種類ごとの性質（順番の制約・作り物で代えられるか・確かめる場所・連携の地図のどの種類に当たるか・依存に写すか）の正本は `tools/ledger_rules.yaml` の `feature_link_kinds`。下の表は読み方。

| 種類 | 何の依存か | 順番の制約 | 作り物で代えられるか | 確かめること |
|---|---|---|---|---|
| `calls` | コードを呼ぶ | 強い（呼ばれる側が先） | 可（部品の作り物） | 呼び出しの形（引数・戻り値・誤りの型）が設計に書いてあるか。呼ぶ側が多いほど、形を先に固める |
| `data` | データ（ファイル・記録を介す。書く側→読む側） | 弱い（形が決まっていれば並行できる） | 可（③の作り物のデータ） | 形の正本の節があるか。書く側が1つか。結合テストで必ず本物をつなぐ |
| `shared_state` | 共有の状態（状態の持ち主と、それを見る側） | 表に出ない（同時に動いたときの食い違い） | 難しい（作り物にすると、肝心の食い違いが消える） | 状態の持ち主が1つか。移り方の表に、その線を使う口が載っているか。結合テストで必ず確かめる |
| `screen_transition` | 画面の移り | 弱い（仮の行き先で済む） | 可 | 渡す引数と戻り先が設計に書いてあるか |
| `extends_base` | 土台に足す（他の Feature が作る土台に） | 強い（土台が先） | 不可（足す先そのものが要る） | 登録の形が決まっているか。足した後に、土台の持ち主のテストを流し直すか |
| `decision_wait` | 決定待ち（未決事項 TBD・DEC の。実物での確かめを登録した TBD を含む。先（`to`）は TBD-*・DEC-*） | 決定の時期による。`required` は、先の TBD が閉じるまで `start` が止める | 仮の値で進められるなら可（`replaceable`。`start` は止めない） | 先が管理表にあるか。期限と仮の値が書いてあるか。やり直しの工数を見込んだか |

**種類の分からない線は `calls` にする**（いちばん強い順番の制約を置き、後で緩める）。`calls` の線は、連携の地図のどの種類に当たるかを `map_kind` に書く（画面が呼び口を呼ぶなら `screen_api`、共通部品を使うなら `shared_component`）。`--draft` は、拾った列から付ける。

**強さ**（`strength`）：`required`（必須。無いと作れない）／`replaceable`（作り物で代えられる。作り物で先に進める。③で作り物のデータを決める）。`extends_base` は `replaceable` にできない。`shared_state` を `replaceable` にすると警告が出る。

**出どころ**（`sources` の `type`）：`table`（設計書の表）／`body`（設計書の本文）。広い書き方から拾ったものは `broad: true`。

**自信**（`confidence`）は、出どころの規則で付ける（`import-catalog --links` と `catalog-links` が検査する）：

| 自信 | 規則 |
|---|---|
| `high` | 表と本文の2つの出どころがあり、本文は広い書き方でない |
| `medium` | 出どころが1つ以上ある（共有の状態は、表にあれば `medium`） |
| `low` | AI の推定だけ（出どころが無い） |

`medium`・`low` には、何を確かめれば上がるか（`raise_by`）を書く。片方の出どころにしか無い線は、設計の書き漏れの候補として、⑧で人に示す（直すときは `/04-coding` Step 4「設計の不足・矛盾」）。

**深く確かめる範囲**（本文を読み、出どころを足す）は、次の3つだけ。ほかは、機械で拾った自信のまま受け入れる。

- 多くの Feature にまたがる要素に出入りする線
- `data`・`shared_state` の線
- 最初の Feature（推奨順の先頭）に関わる線

## ③ 作り物のデータを決める

`replaceable` の線ごとに、作り物のデータを線の一覧の `fakes` に書く：対象の線（`links`）、形の正本（`shape_source`。文書と節）、作る Feature（`made_by`）、使う Feature（`used_by`）。各 Feature の計画が別々の作り物を作らないようにするため。単体テストに、自分の実データは使わない。

## ④ 節目を決める

節目（`stages`）を、到達点（`goal`）と確かめ方（`check`）つきで決め、各Featureの `stage` に入れる。推奨順は節目の順を逆にできない（`import-catalog` が拒否する）。

- 最初の節目は、案件の構成にある層をすべて薄く1本通す（例：DB → API → 画面と認証。構成は詳細設計書のモジュール構成に従う）。規約・共通のエラー処理・テストの書き方がそこで試され、以降のFeatureはそれに倣える。最初の Feature の中身は薄いものを選ぶ。
- 次に、いちばん不確かなもの（外部連携、未決事項の残る機能）を早く確かめられる節目を置く。設計の不足が見つかっても、戻りが小さいうちに見つける。
- あると良い・見送り候補は最後の節目にまとめ、いつでも外せる形にする。

## ⑤ 設計要素を Feature に割り当てる

システム機能一覧のFUNC-*を全件挙げ、次の規則で割り当てる。Feature 間の依存は `uses` から `ledger.py` が導くため、人は書かない。

| 規則 | 中身 |
|---|---|
| 担当はちょうど1つ | どの設計要素も、実装を担う Feature を1つに決めて `implements` に入れる。他のFeatureが実装する要素を使う場合は `uses` に入れる。複数のFeatureにまたがる要素（一覧取得のAPI等）は、利用する側が後になるFeatureに持たせる |
| 必須の線は `uses` に写す | ②で `required` にした線のうち、Feature をまたぐもの（種類が `calls`・`data`・`screen_transition`）は、先の要素を `uses`（または `extends`）に入れる（入れないと `import-catalog --links` が拒否する）。`shared_state`・`extends_base`・`decision_wait` は依存に写らないので、⑥の `order` で守る |
| 土台の約束は最初の Feature | 多くの Feature が使う土台（入口・誤りの型・ファイルの書き方・呼び出しの部品・部品の足し方）は、最初の Feature で骨組みと約束をテスト付きで固める |
| 土台に足す分は担当の作業 | 経路の登録・文言の追加のように、土台に1行足すだけの作業は `extends` にせず、その要素を `implements` する Feature の作業にする（足す側から登録する形）。その工数を担当の Feature の `effort_days` に含める |
| `extends` は画面の区画と計算の一部だけ | 1つの画面・計算を複数の Feature が分け合うときだけ使う。土台を作る Feature が `implements` し、残りが `extends`。`extends` は着手順の依存にならず（`uses` にすると、互いに待ち合う循環になりやすい）、足す作業はこのFeatureの計画の`design_elements`で記録する。済むまで`board`は完了に数えないが、Human Gateは`implements`だけで判断するため、段階的に閉じて後で再開できる |
| 要素を持たない機能は束ねる | 自分の設計要素を持たない・小さい機能は、他のFeature（宿主）に束ねる：その機能の行の `scope` を `bundled` にして `bundled_into: <宿主>` を書き、要件（`source_requirements`）とACを宿主の行にも入れる。束ねた機能は自分のFeatureを持たず、宿主の計画・承認で一緒に閉じる（`import-catalog` は、宿主が無い・束ねた機能が設計要素を持つ・宿主が要件かACを持たない・着手済みの機能を束ねる、を拒否する）。束ねるのでなく、中身のある要素への `extends` で表してもよい |
| 上流との食い違い | **承認の前に、上流の文書（画面一覧・外部I/F一覧・システム機能一覧）で、画面ごとの操作と使うAPIを、各Featureの担当画面と突き合わせる**（`import-catalog`は、上流の「対応FUNC」欄との食い違いを警告する）。違う割り当てにするときは、理由を `note` に書き、境目の自信を付ける |

多くの Feature にまたがる要素は、設計書の節の区切りで一部に割ってよい。割った部分は `note` に書き、各 Feature の計画（`design_elements`）で表す。

**境目の自信**を、Feature ごとに線の一覧の `boundaries` に付ける（`basis` に根拠、`medium`・`low` は `raise_by`）：

| 自信 | 規則 |
|---|---|
| `high` | 設計の境目（要素・節の区切り）どおりで、両側が自分の AC を作り物のデータで閉じられる |
| `medium` | 要素の中を割る、または AC が両側にまたがる |
| `low` | AI の判断だけ、または未決事項に左右される |

工数（`effort_days`）は、システム機能一覧の工数を写し、土台に足す分を足す。

## ⑥ 着手順を決める

**推奨の着手順**（`order`）と、その位置にした理由（`order_reason`）を1行で書く。依存は守らないと実装できない順序で、推奨順はその中で得になる順序である。次の順で決める。

1. 依存（`uses`）を守る。`extends` と、依存に写らない線（`shared_state`・`extends_base`・`decision_wait`）の順番は `order` で守り、`order_reason` に書く。
2. 節目の順に並べる。
3. 関係の強い組（下の表。`import-catalog --dry-run --links` の要約が出す）は、同じ節目に置き、隣り合わせる。
4. データや状態を作る機能 → それを使う機能 → 集計・出力・定期処理。後のFeatureを動かして確かめるためのデータが先にそろう。計算（純粋な処理）は、作り物のデータで前倒しできる。
5. 優先度（システム機能一覧の優先度）。
6. 0.5日ほどの小さい Feature は、ゲートを同じ日に見られるよう隣り合わせる。

| 関係の強さ | 目安 | 使い方 |
|---|---|---|
| 強い | 順番の制約が強い `required` の線が2本以上、または `shared_state`・`extends_base` の線か `extends` がある | 同じ節目に置き、隣り合わせる。土台の約束を先に固める。境目の自信が低ければ、境目を見直す（片方に要素を寄せる） |
| 中くらい | 順番の制約が強い `required` の線が1本、または代えられないデータの線 | 順番を守る。呼び出しの形・データの形を、先の Feature で固める |
| 弱い | `replaceable` の線だけ | 作り物で並行して作る。結合テストのつなぎ目として控える |

## ⑦ 検査し、別の目で確かめる

1. `python tools/ledger.py catalog-links --check-pack` で、自信が `medium`・`low` の境目と線だけを、作った側の理由（`basis`・`raise_by`・出どころ・自信）を除いて、`investigator` への依頼（`runs/plans/feature-links-check/pack.md`）にする。
2. `investigator` を起動する。依頼文には「`runs/plans/feature-links-check/pack.md` を読み、そこに書かれた形の YAML だけを返す」とだけ書く（理由・見立てを足さない。Hook が `investigator` に線の一覧と機能一覧の案を読ませない）。答えの判定（`verdict`）は `holds`（成り立つ）／`does_not_hold`（成り立たない）／`cannot_tell`（判断できない）。
3. 返った YAML を、手を加えずに `runs/plans/feature-links-check/answer.yaml` に保存し、`python tools/ledger.py catalog-links --apply-check runs/plans/feature-links-check/answer.yaml` を流す。`does_not_hold` の項目は自信が1段下がり、結果が `independent_check` に残る（`cannot_tell` は変えない）。下がって `low` になった境目は、扱い（下の `low_handling`）を足す。
4. `python tools/ledger.py import-catalog runs/plans/feature-catalog.yaml --dry-run --links runs/plans/feature-links.yaml` で検査する。拒否するもの：担当の抜け・重複、依存の循環、依存と逆の推奨順、節目と逆の推奨順、対象外の要素の利用、束ねた機能の不備、`required` の線が `uses` に無い、`replaceable` の線に作り物のデータが無い、自信の規則に合わない線、決定待ちの先が未決事項・意思決定管理表に無い。示すもの（警告）：依存に写らない線、`order` で守る線が逆順、優先度の高い Feature が後の節目・優先度の低い Feature に `extends`、関係が強いのに境目の自信が低い組。

**自信の低いもの**は確定させない。境目が `low` のときは、扱い（`low_handling`）を選ぶ：`enlarge`（境目を広げ、片方の Feature に要素を寄せる）／`ask_user`（人への問い `questions` に入れる）／`check_in_first_feature`（最初の Feature の中で確かめ、確かめたら一覧を直す）。`low` の線は、`order_reason` に「自信：低。◯◯で確かめる」と書く。

## ⑧ 一覧と要約を人に示す

`import-catalog --dry-run --links` が表示する一覧と、1枚の要約（`runs/reports/feature-catalog-summary.md`。節目ごとの Feature と工数・自信の低い所〈10件まで〉・関係の強い組・評価していない境目・人に決めてほしい問い〈3件程度にする〉・着手で止まる Feature〈必須の決定待ちの先の TBD がまだ閉じていないもの〉）を示す。線の一覧は根拠として添えるだけで、人に全部を読ませない。片方の出どころにしか無い線（設計の書き漏れの候補）も、ここで示す。

## ⑨ 承認して取り込む

ユーザーが承認を明言したら、`--dry-run` を外して `--by <STK-*>` を付けて取り込む（`--links` も付けて、同じ検査を通す。線の一覧があるのに `--links` が無いと、取り込みは止まる）。**AIの判断で取り込まない。**

**承認の取り直し**（案を直し、⑦⑧をやり直して承認を取る。版が上がる）は、次のときだけ。注記（`note`・`order_reason` の文、自信の付け直し）だけの直しは、報告で済ませる。

- 推奨順・担当（`implements`・`uses`・`extends`・束ね方・節目）が変わる
- 検査で、依存の循環か、新しい `required` の線が出る

## 取り込んだ後につながること

| つながる先 | 中身 |
|---|---|
| 各 Feature の計画 | 要素の一部の割り方（`note`）と、作り物のデータ（`fakes`）を、計画役に渡す |
| Human Gate | `extends` を持つ Feature は、ゲートの前に、足す先の Feature の単体テストを流し直す |
| 結合テスト | Feature をまたぐ `replaceable` の線と `shared_state` の線を、`catalog-links --map-candidates` が連携の地図の組の候補にする（`integration-test-authoring` の A1） |
| 自信の低い線 | 確かめたら、線の一覧と機能一覧を直す（担当・順が変われば承認の取り直し） |
| 進み具合の画面 | `board` が作る `docs/overview.html` が、地図を節目ごとの帯に分け、線の形を組の関係の強さで変え、選んだ機能の依存を種類・強さの本数つきで出す（写しの `ledger/catalog_links.yaml` から。`--links` なしで取り直すと写しは消え、種類は「記録なし」になる） |
