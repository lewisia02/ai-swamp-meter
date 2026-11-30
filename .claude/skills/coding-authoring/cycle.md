# coding-authoring：Feature単位のTask Ledgerサイクル

### Step 4. 実装を進める（Feature単位のTask Ledgerサイクル）

開発ルール・環境構築・実行手順が承認され、実行できる状態になったら、**Feature（システム機能一覧のFUNC-*）単位で、下記のサイクルを1件ずつ回して実装する。** メインセッションが自分で製品コードを書き進めない。実装はdev-worker、テストコードはtester、計画とレビューはそれぞれの読み取り専用エージェントが担い、メインセッションは「呼び出す・取り込む・ゲートを行う・人に上げる」役に徹する。

**TDDの順で進める：実装する内容を選ぶ → テストを作る → テストが失敗することを確認する → 実装する → テストが通ることを確認する。** Dev Task（DEV-*）ごとに、そのテストを先に書くTest Task（TST-*）を対にし、この順序と各段の結果を `ledger.py` が機械的に保証する。

| TDDの段 | 担うTask | 保証するもの |
|---|---|---|
| 実装する内容を選ぶ | Dev Task（`depends_on`の順） | 計画の承認（段4の`plan-gate`）までTaskを実行できない |
| テストを作る | 対になるTest Task | 単体テスト仕様書のUT-*を、テストコードにする |
| 失敗を確認する | 同上（`validate`） | 対象のUT-*がすべて「実行されて失敗する」こと。通ってしまう・収集できないテストは不合格 |
| 実装する | Dev Task | Test Taskが完了するまで着手できない（`depends_on`。対になっていない計画は`import-plan`が拒否）。テストファイルは保護対象で変更できない |
| 成功を確認する | 同上（`validate`） | 同じUT-*がすべてpassedであること |

単体テスト仕様書（DOC-F5-001）はFeatureごとに `docs/06_Testing/01_Unit/単体テスト仕様書_<FUNC>.md` として、Task Ledgerから生成する。単体テスト結果（DOC-F5-002）はFeatureの提出物（`ledger.py report`）に含まれ、Human Gateの承認時（`ledger.py human-gate --approve`）に `docs/06_Testing/01_Unit/単体テスト結果_<FUNC>.md` として保存される。単体テストを後工程として別に行わない。**単体では確かめられない観点は、結合テストへ引き継ぐ観点として計画時に記録し、落とさない。**

**「成功を確認する」の後、同じ`allowed_scope`の中で整えてよい（TDDの3段目）。** 新しい振る舞いを追加せず、テストが全てpassedのまま重複や構造の崩れを整理する。整理後は`ledger.py validate`を再実行し、保護テスト（`protected_paths`）の差分がゼロであることを確認する。Featureをまたぐ・`allowed_scope`を超える整理は、その場で行わず、新しいUT-*を持たない「リファクタリングTask」（既存テストが全てpassed、保護テストの差分ゼロが完了条件）として別途計画する。

#### 準備（工程で1回）

- `project_scope.yaml` の `product_code_paths` が開発ルールのディレクトリ構成と、`test_runner` が開発ルールの検証コマンドと一致していることを確認する（Step 5の整合確認）。**`product_code_paths`が一致していないとtesterの製品コード書込み拒否が効かず、`test_runner`が一致していないと`validate`が正しく判定できない。**
- **`python tools/ledger.py check-env` が全段で合格していることを、実装の入口の前提にする**（機能一覧の作成と、最初の `ledger.py start` の前）。不合格の項目が残っていれば、機能一覧に進まず、出力の「直し方」と環境構築・実行手順で直してから、確かめ直す。結果（合格、または残した項目と理由）をユーザーに示す。**`ledger.py start`・`run` はこの全段を確かめない**（`run`・`run-review` の前は存在と依存サービスだけ。セッション開始は存在だけ）ため、ここで確かめないと、動作・結果の取り方の不備が最初の Task の `validate` まで見つからない。テストがまだ無いコンポーネントは、`no_tests_exit_code`（言語プロファイルから写す。pytest は5）を宣言していれば動作の段で合格する。宣言できない道具で落ちるときは、そのコンポーネントの最初の Test Task の後に確かめ直すことを、ユーザーに示して了承を得る
- **既存のコードがある場合**（手順を導入する前に実装したFeature、既存システムの改修）は、`stale-and-versions.md` の「手順の版が変わったとき・既存のコードがあるとき」に従う。
- `python tools/ledger.py init` で `ledger/` を作る（既にあれば不要）。
- **機能一覧を作り、ユーザーの承認を得る。** 何をどのFeatureで・どの順に作るかを、実装に入る前に1つの表で決める。書式は `tools/schemas/feature_catalog.schema.json`、置き場所は `runs/plans/feature-catalog.yaml`。
  1. **設計要素**：詳細設計書のトレーサビリティ表の対象（画面・外部I_F一覧の冒頭で選んだ種類の要素と、共通部分の`MOD-*`）を全件挙げる。**表に共通部分（`MOD-*`）や運用の定期処理（`BAT-*`）が無い、または選んだ種類なのに要素が無い場合は、詳細設計の不足として扱い（`/04-coding` Step 4「設計の不足・矛盾」）、一覧側で名前を付けて埋めない。**今回の実装対象外は `scope: deferred` と根拠のDEC-*で残す（消さない）。一部だけ対象外の要素は `in_scope` とし、対象外の部分を `note` に書く。
  2. **Feature**：システム機能一覧のFUNC-*を全件挙げ、設計要素ごとに**実装を担うFeatureをちょうど1つ**決めて `implements` に入れる。他のFeatureが実装する要素を使う場合は `uses` に入れる。複数のFeatureにまたがる要素（一覧取得のAPI等）は、利用する側が後になるFeatureに持たせる。Feature間の依存はここから `ledger.py` が導くため、人は書かない。**他のFeatureが土台を作る要素に、後から自分の操作を足す場合**（他のFeatureが作る画面に、このFeatureの操作を加える等）は `extends` に入れる。`extends` は着手順の依存にならず（`uses` にすると、互いに待ち合う循環になりやすい）、足す作業はこのFeatureの計画の`design_elements`で記録する。済むまで`board`は完了に数えないが、Human Gateは`implements`だけで判断するため、段階的に閉じて後で再開できる。**一覧を作る前に、Featureの範囲・順序・段階に関わる既存の決定（DEC-*）を読み返し、一覧に反映する。** **承認の前に、上流の文書（画面一覧・外部I/F一覧・システム機能一覧）で、画面ごとの操作と使うAPIを、各Featureの担当画面と突き合わせる**（`import-catalog`は、上流の「対応FUNC」欄との食い違いを警告する）。
  3. **推奨の着手順**（`order`）と、その位置にした理由（`order_reason`）を1行で書く。依存は守らないと実装できない順序で、推奨順はその中で得になる順序である。推奨順は次の観点で決める（効く順）：
     - **最初のFeatureで、その案件の構成にある層をすべて1本通す**（例：DB → API → 画面と認証。構成は詳細設計書のモジュール構成に従う）。規約・共通のエラー処理・テストの書き方がそこで試され、以降のFeatureはそれに倣える。中身は薄いものを選ぶ
     - **データや状態を作る機能 → それを使う機能 → 集計・出力・定期処理**。後のFeatureを動かして確かめるためのデータが先にそろう
     - **不確実なもの（外部連携、未決事項の残る機能）は早めに**。設計の不足が見つかっても戻りが小さいうちに見つける
     - 優先度（システム機能一覧の優先度）
  4. `python tools/ledger.py import-catalog runs/plans/feature-catalog.yaml --dry-run` で検査する（担当の抜け・重複、依存の循環、依存と逆の推奨順、対象外の要素の利用を拒否する）。表示された一覧をユーザーに示す。
  5. ユーザーが承認を明言したら、`--dry-run` を外して `--by <STK-*>` を付けて取り込む。**AIの判断で取り込まない。** 順や担当を後から変える場合も、同じく案を直して承認を取り直す（版が上がる）。
- **機能一覧の承認後、結合テストの全体計画を作る**（`integration-test-authoring` のA。連携の地図 → 上から下への分析 → 照合と計画 → 結合テスト仕様書の承認）。結合テストは、Featureの実装と並行して、前提（必要な設計要素・環境・決定）が揃ったものから実行する。計画の時点では、Featureから引き継いだ観点はまだ無い（各Featureの計画で生まれる）ため、取り込みはFeatureが閉じるたびに行う（`closing.md` の「進捗の正本」）。
- **既に計画・実装したFeatureがある場合**（手順の導入前、範囲を絞って閉じたFeature等）は、機能一覧の担当と、Feature側に記録された実装済みの設計要素（`design_elements`）を `board` が突き合わせて表示する。記録が無い・足りないFeatureは完了とみなされない（Human Gateでも承認できない）。**機能一覧より前に計画・実装したFeatureで、実装済みと確かめられる要素**は、ユーザーの判断で `python tools/ledger.py record-elements <FUNC> --elements <ID,...> --by <STK-*> --reason <どのTaskで実装したか>` で記録する（状態は変えない）。実装されていない要素は、後付け検証（`stale-and-versions.md`）か、足りない要素を実装する修正計画で埋める。
- Feature内のTaskの順序は、dev-plannerがTaskの`depends_on`で表す（DB・レイヤードアーキテクチャ・フロントエンド・バッチを持つ構成なら「マイグレーション → リポジトリ → サービス → ルーター → フロントエンド → バッチ」が一例。構成が異なる案件では詳細設計書から実際の依存順を組み立てる）。

#### サイクル（Featureごと）

計画ファイル・報告ファイルはメインセッションが `runs/plans/`・`runs/reports/` に保存する（エージェント自身は書き出せないものがあるため）。

| 段 | 誰が |
|---|---|
| 0. 着手 | ユーザー→メインセッション |
| 1. 開発計画 | `dev-planner`（headless） |
| 2. 独立分析 | `test-decomposition-auditor`（headless） |
| 3. テスト計画 | `test-planner`（headless） |
| 3a. 敵対検証 | `plan-adversary`（headless） |
| 3b. 指摘の仕分け | メインセッション（判断が要るものはユーザー）・`fact-checker`（headless） |
| 4. 計画の承認 | メインセッション→ユーザー |
| 5. テスト作成・失敗確認 | `tester`（headless） |
| 5a. テストコードの敵対レビュー（**手順の版3から必須**） | `test-code-adversary`（headless）→メインセッション |
| 6. 実装・成功確認 | `dev-worker`（headless） |
| 6a. 失敗の仕分けと確認（**手順の版3から**。単体のテストが落ちたとき） | メインセッション→`fact-checker`（headless） |
| 7. 整合確認 | メインセッション |
| 7a. 実装後の品質チェック | `implementation-quality-reviewer`（headless）→メインセッション |
| 7b. 変異の待ち行列（`queue_mutation`の指摘があるときだけ） | `mutant-writer`（headless）→`ledger.py`→メインセッション（裁定はユーザー） |
| 8. レビュー | `feature-reviewer`（headless） |
| 9. 提出物 | メインセッション |
| 10. Human Gate | ユーザー |

各段の手順と通過の条件は、下の節（「段N.」の見出し）にある。

##### 段0. 着手

**誰が**：ユーザー→メインセッション

`python tools/ledger.py board` の一覧（▶が着手可、先頭が次の推奨）をユーザーに示し、次に作るFeatureを選んでもらう。ユーザーが画面で見るときは、`board` が作る進み具合の画面（`docs/overview.html`）の「次に着手できる」が同じFeatureを同じ順に並べる（先頭が次の推奨。地図の「着手できる」の箱も同じ）。選ばれたら `python tools/ledger.py start <FUNC> --by <STK-*>`。依存先が完了していないFeatureを選んだ場合は、その旨を示し、それでも進めるなら理由を `--reason` で記録する（単体テストはテストデータで回るため止めはしない）

**通過の条件**：Featureがready。**機能一覧がある案件では、startしていないFeatureは`import-plan`が拒否する**

##### 段1. 開発計画

**誰が**：`dev-planner`（headless）

`python tools/ledger.py run-plan <FUNC> --role dev`。`ledger.py`が、機能一覧の行（実装する・手を加える・利用する設計要素）・文書の置き場所・Featureの着手以降に決まった決定・既存の公開関数の一覧・既存のコードの事実（下の段落）から固定の依頼文を作り（`runs/plan-pack/<FUNC>/dev.md`）、`dev-planner`を起動し、会話記録を監査して、`import-plan`まで行う。出力はIDと件数。取り込めない計画は、理由を添えて1回だけ差し戻す。取り込めた計画だけが`runs/plans/<FUNC>-dev.yaml`に残る（止めた計画は`.invalid.yaml`）。計画があるFeatureの作り直しは`--replace`。**テスト計画があるFeatureの開発計画は作り直せない**（計画のYAMLを直して`import-plan`する）。`planning`より先のFeatureの計画を戻すときは`--reason-ref <TBD-*／DEC-*>`と`--pattern <型>`（または`--no-pattern <理由>`）を付ける（修正分だけの計画を作らせる。先に`record-sweep`）。免除の予定の決定は`--acknowledge-gap`。

**通過の条件**：終了コード0で取り込まれる。計画の`design_elements`に他のFeatureの担当要素があれば拒否され、担当要素が足りなければ注意が出る（足りないままではHuman Gateで承認できない）。**問い（`open_questions`）が残ると取り込まれない。** 印`[既存のコードの事実]`の無い問いは、`/04-coding` Step 4の「設計の不足・矛盾」の扱いで上流を直してから、案内のコマンドで段1をやり直す。すべて印つきの問いは、`run-plan`が調査役に1回答えさせて動かし直す（2回目も問いが残れば止まる）。

##### 段2. 独立分析

**誰が**：`test-decomposition-auditor`（headless）

`python tools/ledger.py run-test-analysis <FUNC>`。要件・AC・Use Caseだけから、テスト対象の候補を独立に出す（開発計画・コードはHookで読めない）

**通過の条件**：`runs/reports/test-analysis-<FUNC>.yaml` が出力される

**段1と段2の間の独立性について：** `test-decomposition-auditor`はHookでdev-planner由来のファイル（`runs/plans/<FUNC>-dev.yaml`・`ledger/functional_units/`等）を読めないが、未決事項・意思決定管理表（`docs/01_Management/01_ScheduleProgress/未決事項・意思決定管理表.md`）は読める。**段1（dev-planner）が見つけたPlanning Blockerを解決するためにDEC-*を段2より前に登録する場合、その行の「関連項目」欄にFunctional Unit ID（`FU-*`）・Task ID（`DEV-*`・`TST-*`）を書かない。** 書くと、独立分析のはずのGrep結果にdev-plannerの分解が紛れ込み、独立性が崩れる。関連項目にはREQ/AC/UC/API/SCR等の上位IDだけを書き、FU-*/Task IDは段2完了後に追記する。

**段1の、既存のコードの事実：** `dev-planner`は製品コードを読めない（Hookで強制。既存の実装の名前・引数を計画に写さないため）。既存の公開関数の一覧に載らない事実（非公開の関数、画面の中で表示を描く部品、変える関数の呼び出し元、既存の部品の能力）は、`run-plan`が**`fact-checker`に**調べさせて渡す（メインセッションが自分で製品コードを読んで書かない。メインの文脈を使わず、見立てを混ぜないため）。
- **いつ**：機能一覧の`extends`があるFeatureの`--role dev`で、計画役の前に1回。`dev-planner`の問いがすべて`[既存のコードの事実]`の印つきのときも、答えさせて1回だけ動かし直す。
- **渡す範囲**：報告は`tools/schemas/code_facts_report.schema.json`の形で、`ledger.py`が検査し（製品コードの下の実在のファイル、引用の実在）、置き場所・公開の名前・引数と戻り値（同期か非同期か）・呼び出し元・設計要素のID・部品の能力の答えだけを依頼文へ書き出す。**関数の本文・テストコードの中身・根拠の引用・推測は渡さない。**
- **結果の置き場所**：`runs/plan-pack/<FUNC>/facts.yaml`、問いへの答えは`facts-questions.yaml`。止まったときに自分で調べるなら、`investigator`に状態の調査を頼む（渡す範囲は上と同じ）。
##### 段3. テスト計画

**誰が**：`test-planner`（headless）

`python tools/ledger.py run-plan <FUNC> --role test`（段1の計画の取り込みと段2の出力が要る）。`ledger.py`が固定の依頼文を作り（独立分析と計画の置き場所、段1と同じ文書と決定、手順の版のゲートの指示、Test Caseの空き番号と書式、連携の地図の関係する組）、Stage 2（照合）とStage 3を1回で行わせる。計画は`runs/plans/<FUNC>-test.yaml`に残る。**Stage 2で`gap`があれば、取り込まずに止まる。** 開発計画を直すなら案内の`run-plan <FUNC> --role dev --replace`（`gap`は依頼文に自動で載る）の後に、もう一度`--role test`。設計の不足なら上流を直す。作り直しは`--replace`。**後付けの検証（`legacy --retrofit`）は`run-plan`の対象外**で、`test-planner`をAgent toolで動かす（`stale-and-versions.md`）

**通過の条件**：終了コード0で取り込まれる。`import-plan`は次の計画を拒否する：applicableなTest CaseがどのDev TaskのChecklistにも無い／Dev Taskが、自分のUT-*を書くTest Taskに`depends_on`していない／Test Caseに確認内容・期待結果が無い

##### 段3a. 敵対検証

**誰が**：`plan-adversary`（headless）

`python tools/ledger.py run-adversary <FUNC>`。実装計画（FU・Task）とテスト設計（Test Case）を、設計（要件・AC・決定・詳細設計）に照らして攻撃させる。**依頼文は固定で、既知の指摘・見立てを書かない。** 製品コード・テストコード・過去の指摘はHookで読めない。1回に渡すTest Caseの上限（`ledger_rules.yaml`の`headless_execution.max_test_cases_per_run`）を超えるFeatureは、FUの単位で自動的に分けて動かし、**最後に、FUをまたぐ食い違い（同じ共通処理を呼ぶ処理の片方にだけ対処がある、など）だけを見る「横断」の1回を足す**（全FUとDEV Taskの計画だけを渡し、Test Caseは渡さない。FUごとの実行では、ほかのFUの計画が見えないため。`--since`でも、変更があれば動く）。報告はまとめる（1つでも失敗したら全体が失敗。ただし**完了したまとまりの報告は残り、同じコマンドをもう一度実行すると、失敗したまとまりだけをやり直す**。計画・範囲・`HEAD`が変わっていれば、残した報告は使わずにやり直す。段7aの`run-quality-check`も同じ）。報告（`runs/reports/adversary-<FUNC>.yaml`）を `python tools/ledger.py import-adversary runs/reports/adversary-<FUNC>.yaml` で取り込む。**取り込みは、報告の計画の版が今の版と一致するときだけ通る**（敵対検証の後に計画が変わっていたら、やり直す）。取り込みで、指摘が台帳（`RVF-*`、`review_point: plan_adversary`）に入り、引用（設計・計画の引用）が引用元に実在するかを機械が照合して、見つからないものに「引用が引用元に見つからない」の印を付ける

**通過の条件**：取り込みが成功する。周回（地点ごとの検証の回数）が上限（`headless_execution.max_review_rounds`）に達していると`run-adversary`は止まる（`review-and-mutants.md` の「周回の上限」）

##### 段3b. 指摘の仕分け

**誰が**：メインセッション（判断が要るものはユーザー）・`fact-checker`（headless）

**先に `python tools/ledger.py run-fact-check <FUNC>` で、未仕分けの致命的・重要の指摘を、`fact-checker` に1件ずつ確かめさせる**（依頼文は固定で、仕分け・理由を渡さない。結果は台帳の`FCK-*`で、`next`・`brief`に判定と根拠が出る。指摘と引く記述が変わっていなければ流し直さない）。**今の記録が無い致命的・重要は、`triage-adversary`が受け付けない**（記録を作れない事情があるときだけ、ユーザーの判断で`--without-fact-check <理由> --by <判断した人>`。実行の前に確認が出る）。軽微も確かめるなら`--include-minor`。`next <FUNC>`には、指摘の要素のうち前の周までに直したものの集計も出る（読み方は `review-and-mutants.md`）。そのうえで**指摘を1件ずつ、事実を確かめてから仕分ける**（確かめ方は `review-and-mutants.md` の「敵対検証の指摘の事実の確かめ方」。事実確認の記録は出発点で、正解ではない）。`python tools/ledger.py triage-adversary <RVF-ID> --action <fix_test_design｜fix_plan｜design_gap｜reject｜queue_mutation> --reason <理由>`。致命的・重要（`reject`を除く）には `--pattern <型>`（`ledger.py patterns` の一覧。複数可）か、型に当たらないとき `--no-pattern <理由>` を付ける（`resolve-finding` も同じ。仕分けで型を付けた指摘には要らない）。`fix_test_design`（テスト設計を直す→段3へ）・`fix_plan`（実装計画・契約を直す→段1へ）・`design_gap`（設計の不足・矛盾。先に未決事項・決定を登録して `--ref <TBD-*／DEC-*>` を付ける）・`reject`（採らない。理由に、どの手順で食い違ったかと証拠の引用を書く）・`queue_mutation`（`passing_mutant` のうち、Test Caseを直しても言葉の読み合わせでは閉じないものを、実装の後に変異の実行で確かめる→段7b。`review-and-mutants.md` の「変異の待ち行列」）。**一部だけ正しい指摘（反例の一部・より狭い形が成り立つもの）は`reject`にせず、正しい部分を直す仕分けにする。** 反例が成り立たず、付随する事実だけが正しい指摘は、これに当たらない（`review-and-mutants.md`）。 仕分けはメインセッションの推奨の記録で、ユーザーの最終判断（承認時の受け入れ・差し戻し）ではない。直した後は、計画を取り込み直し（`plan_version`が上がる）、**変わった部分だけを `python tools/ledger.py run-adversary <FUNC> --since` で再検証**して取り込む（前回の取り込みで記録した指紋と比べ、変わった・増えた・消えた要素だけを攻撃の対象にする）。直し終えた指摘は `resolve-finding` で解消する。致命的・重要を`reject`にしたもので確認待ちになったもの（どれが確認待ちになるかは `review-and-mutants.md` の「致命的・重要の`reject`の確認」）は、`python tools/ledger.py verify-rejects <FUNC>`（`fact-checker`が1回でまとめて、証拠どおりに指摘が事実と違うかを確かめる。「指摘は正しい」とされたら`reject`が取り消されるので、仕分けをやり直す）

**通過の条件**：仕分けの無い指摘・未解決の致命的・重要・確認されていない致命的・重要の`reject`が無い（`plan-gate --check`で確かめる）。`queue_mutation`の指摘は承認を止めない（1ページに件数が出る）

##### 段4. 計画の承認

**誰が**：メインセッション→ユーザー

`python tools/ledger.py unit-spec <FUNC>`（単体テスト仕様書を生成）と `python tools/ledger.py checklist <FUNC>`（実装チェックリストを生成。`runs/reports/checklist-<FUNC>.md`）を実行し、続けて **`python tools/ledger.py brief <FUNC>`（1ページの「判断してほしいこと」。`runs/reports/brief-<FUNC>.md`。読み取りだけ）を作って、まずこれをユーザーに示す。** 1ページには、何の承認か・前回承認した版からの差分（変わった・増えた・消えた要素と、変わった項目）・承認の前提（`plan-gate --check` と同じ検査の結果）・選択肢と承認のコマンドが入る。**承認の前提に満たしていない点があれば、ユーザーに承認を求める前に直し、`brief` を作り直す。** **仕様書・チェックリストの全体は、ユーザーに求められたら示す。ただし、1ページの差分の節が「初回の承認」か「差分を出せません」のとき（前回承認した版と比べられないとき）は、全体も示す。** あわせて`import-plan`が表示した【前提】を示す。仕様書の「6. 敵対検証の結果と扱い」（検証した計画の版・全体か差分か・指摘と仕分け）と、仕様書4章（結合テストへ引き継ぐ観点）も承認の対象であることを伝える（1ページには載らない。求められたら示す）

**通過の条件**：ユーザーが承認を明言したら `python tools/ledger.py plan-gate <FUNC> --approve --by <STK-*>`（Featureがexecutingになり、Taskを実行できる。仕様書はapprovedになる）。**承認・差し戻しのコマンドは、生成のコマンド（`unit-spec`・`checklist`・`brief`）と同じ呼び出しにつなげず、ユーザーの明言を受けてから単独で実行する**（`settings.json`の`permissions.ask`で確認のプロンプトが出る。`human-gate`も同じ）。直す場合は `--reject --note <理由>` を記録し、段1または段3からやり直す。**決定についての承認の前提も`ledger.py`が確認する**（`decisions.md` の「決定の確認と計画への対応」）。**Feature（FUNC-*）の承認は、今の計画の版に対する敵対検証が無いと止まる（飛ばす道は無い。小さな修正の計画は`--since`で済ませる）。** 今回直せない致命的・重要の指摘は、先に未決事項（TBD-*）に登録したうえで、ユーザーが受け入れると明言したものだけを `--accept-major RVF-xxx --accept-major-ref TBD-xxx` で受け入れる（メインセッションの判断では受け入れない）。承認で、地点ごとの周回の数が0に戻る。

##### 段5. テスト作成・失敗確認

**誰が**：`tester`（headless）

Dev Taskの`depends_on`順に、次に実装するDev Taskと対のTest Taskを `python tools/ledger.py run <TST-ID>` →（`task-run.md` の「各Taskの回し方」）

**通過の条件**：Taskがcompleted：対象のUT-*がすべて実行されて失敗した（`validate`が確認）。**失敗の理由が「未実装」であることはtesterが確かめて報告する**

##### 段5a. テストコードの敵対レビュー（**手順の版3から必須**）

**誰が**：`test-code-adversary`（headless）→メインセッション

Test Taskが`verification`（失敗確認が合格し、ゲート項目を待っている）のとき、`python tools/ledger.py run-test-code-review <TST-ID>` → `python tools/ledger.py import-test-code-review runs/reports/test-code-review-<TST-ID>.yaml`（**`cycle`・`loop`で回しているときは、`cycle`がこの2つまで行って`gate_pending`で止まる**。`task-run.md` の「各Taskの回し方」。手で流すときは、先に Task の枝を主ブランチの上に載せ直す）。取り込みの後（`cycle`が`gate_pending`で止まった後も）、**`python tools/ledger.py run-fact-check <FUNC>` で、未仕分けの致命的・重要の指摘を`fact-checker`に確かめさせる**（段3bと同じ。`cycle`はこれを流さない。今の記録が無い致命的・重要は`triage-adversary`が受け付けない）。仕分けの`--pattern`・`--no-pattern`も段3bと同じ。**指摘を1件ずつ、事実確認の記録を出発点に、テストコードと設計を読み直して事実を確かめてから**、`triage-adversary <RVF> --action <fix_test_code（テストコードを直す）／fix_plan（Test Case・契約を直す）／design_gap（設計の不足・矛盾。TBD-*・DEC-*を`--ref`に）／reject（採らない。致命的・重要で確認待ちになったものは`verify-rejects <FUNC>`で別のエージェントに確認させる。段3bと同じ）>`で仕分ける。致命的・重要が残るなら、`record-gate <TST-ID>-C<NN> --method manual_review --source <主体> --result failed`（Taskは`failed`になり、この実行は試行（`max_attempts`）に数えない）→ testerを`run`で再実行して直し、失敗確認から**やり直す**（`run`の依頼文に、「テストコードの敵対レビューの指摘（直す）」として、未解決で`fix_test_code`と仕分けた指摘の内容・反例・場所が入る。採らない指摘・解消済みの指摘は入らない）。周回は、Test Taskごとに上限（`headless_execution.max_review_rounds`）まで（上限を超える周回は、ユーザーが判断して`--override --by <STK-*> --reason <理由>`）。直したら`resolve-finding`で解消し、`record-gate … --result passed`。**今回直せない重要は、未決事項（TBD-*）に登録してから**`--accept-major <RVF> --accept-major-ref <TBD> --by <STK-*>`で受け入れる（ユーザーだけ）

**通過の条件**：ゲート項目がpassed：レビューが取り込み済みで、未解決の致命的・重要・確認されていない「採らない」が0件（受け入れを除く）。`record-gate`が、満たさないpassedを拒否する。Taskがcompleted。**範囲（全Test Taskか、危険度の高いものだけか）は、答え合わせの後に、開発ルールの「レビュー体制」の節に追記する**

##### 段6. 実装・成功確認

**誰が**：`dev-worker`（headless）

**手順の版3のFeatureでは、`run`が、実行中だけ、主の作業ツリーからテストの置き場所（テストコード・Test Case・Test Taskの台帳・単体テスト仕様書）を外し、Workerにテストを見せず・実行させない**（Hookと`Bash`の拒否が重なる）。外せない（外す場所に追跡外のファイルがある）ときは、Workerを起動せずに止まる。中断で外れたままになったら、次の`ledger.py`のコマンドが戻す。**`validate`は、最初に、実行の会話記録を監査する**（テストの実行・履歴からの読み出し・禁止パスの読み取りの形跡があれば不合格。会話記録が無いときは止まり、確かめずに進めると人が決めた場合だけ`--accept-unaudited --by <STK-*>`）。対のテストファイルのlint・型が不合格でも、Taskは`failed`にならず「テスト側の直し待ち」（`verification`）で止まる。対のTest Taskが完了してreadyになったDev Taskを `run` →（`task-run.md` の「各Taskの回し方」）。保護テスト（`protected_paths`）はHookで変更できない。**Dev Taskごとに段5→段6を繰り返す**

**通過の条件**：Taskがcompleted：同じUT-*がすべてpassed、Checklist・ゲートがすべて満たされた

##### 段6a. 失敗の仕分けと確認（**手順の版3から**。単体のテストが落ちたとき）

**誰が**：メインセッション→`fact-checker`（headless）

`validate`でUT-*が落ちたら、**1件ずつ、設計に照らして仕分け**、`python tools/ledger.py record-failure <UT-ID> --class <分類> --note <理由> --pattern <型> --by <STK-*>` で記録する（型に当たらなければ`--no-pattern <理由>`。分類と戻し先は `task-run.md` の「失敗の仕分けと試行の数え方」）。**テストのずれ・契約の不足・設計の不足に仕分けたものは、戻し先へ進む前に**、`python tools/ledger.py run-failure-review <UT-ID>` →（`ledger.py`がテストを再実行して出力を渡し、`fact-checker`が、**メインセッションの結論を伏せたまま**仕分ける）→ `import-failure-review runs/reports/failure-review-<UT-ID>.yaml`。一致すれば戻し先へ進む。食い違えば、両方の根拠を示してユーザーが決め、`record-failure --final` で記録する

**通過の条件**：確認が済んでいない失敗（`pending`・`disagreed`）が0件（`human-gate --approve`が確かめる）

##### 段7. 整合確認

**誰が**：メインセッション

`python tools/ledger.py stale --feature <FUNC-ID>` → Featureの各FU・REQについて `python tools/ledger.py trace <ID>`

**通過の条件**：staleが0件、`[gap]`が0件。staleがあれば `stale-and-versions.md` の「stale化への対応」を行う

##### 段7a. 実装後の品質チェック

**誰が**：`implementation-quality-reviewer`（headless）→メインセッション

`python tools/ledger.py run-quality-check <FUNC>`。`ledger.py`が、このFeatureの差分・Test Caseと、`project_scope.yaml`の`quality_checks`の重複の検出（このFeatureで変えたファイルが関わる組に絞る）と、**Test Caseごとの条件・期待結果とテストコードの所在の対（`case-code-pairs.md`。IDが出てくるファイル・行。見つからないものは「テストが見つからない」と出る）**をパックにまとめ、固定の依頼文でレビュアーを動かす（Test Caseの上限を超えるFeatureは、段3aと同じくFUの単位で分けて動かす。字面の重複の一覧は最初のまとまりにだけ渡す）。レビュアーは、テストの意味的な品質（承認したTest Caseとテストコードの食い違い、意図と断言、実装の内部への依存、基準のぶれ、期待値の出どころ）と、重複・類似処理を見る。報告（`runs/reports/quality-<FUNC>.yaml`）の指摘を1件ずつ、対象を読み直して事実を確かめ、重大度を確定してから `python tools/ledger.py import-quality runs/reports/quality-<FUNC>.yaml` で取り込む（Featureの状態は変わらない）。**致命的（critical）・重要（major）は直す**（このFeatureの範囲で寄せられる重複・テストの直しは修正Taskにし、Featureが実行中のため先に未決事項（TBD-*）に登録して `import-plan --reason-ref` で取り込む。共通部品・閉じた他のFeatureに触れる重複は、まとめて扱う整理として未決事項に登録する）。直したら `resolve-finding` で解消する。軽微（minor）は直すかを任意とし、記録だけ残す

**通過の条件**：未解決の致命的・重要（確認できなかった範囲の`unverified`を除く）が0件。残っていると`run-review`（段8）と`human-gate`が止まる

##### 段7b. 変異の待ち行列（`queue_mutation`の指摘があるときだけ）

**誰が**：`mutant-writer`（headless）→`ledger.py`→メインセッション（裁定はユーザー）

全Dev Task・Test Taskが完了した後（未完了があれば止まる）、`python tools/ledger.py run-mutants <FUNC>`：待ち行列の指摘ごとに依頼文（`runs/mutant-pack/<FUNC>/<RVF>.md`。指摘・反例・設計の根拠・関係するTest Case。仕分けと過去の変異の結果は入れない）を作り、`mutant-writer`が反例を製品コードへの最小の編集案にする。報告のSchema・`mutant_id`の照合・会話記録の監査を通ったものだけを変異（`MUT-*`）として取り込む。続けて `python tools/ledger.py apply-mutants <FUNC>`：HEADから作った隔離した作業ツリー（`runs/mutation-worktree`）に変異を1件ずつ当て、コンポーネントの単体テスト全体を流して結果を記録する（主の作業ツリーは変えない。コンポーネントの置き場所に未コミットの変更があると始めない。テスト用DBを使う他の処理と同時に動かさない）。状態ごとの扱いは `review-and-mutants.md` の「変異の待ち行列」

**通過の条件**：待ち行列の指摘がすべて閉じている（`human-gate`が確かめる）。結果の後に製品コード・テストコードを変えたら（段8の差し戻しの修正など）、`apply-mutants`をやり直す

##### 段8. レビュー

**誰が**：`feature-reviewer`（headless）

`python tools/ledger.py run-review <FUNC>`。差分の起点（Featureの着手より前の最後のコミット）・差分・`git log`・ゲート結果・整合検査を`ledger.py`がレビューパックにまとめ、固定の依頼文で`feature-reviewer`を実行し、報告を `runs/reports/review-<FUNC>.yaml` に保存する（取り込みはしない）。**HEADでlint・型・テストが不合格なら、レビュアーを起動せずに止まる**（開発ルールの違反は重大度では軽微だが、レビューの前に機械で止める）。**段7aの未解決の致命的・重要があっても止まる**。**計画に対応が無い決定（`[gap]`）があると実行を止める**ので、段4と同じく計画を直す。報告の事実を確かめてから `python tools/ledger.py import-review runs/reports/review-<FUNC>.yaml`

**通過の条件**：`overall_judgment: approved`（Featureがhuman_reviewへ）。**Reviewerの報告は鵜呑みにしない。** トレーサビリティ等の主張は、Ledgerを読んで事実を確かめてから取り込む。差し戻し（rework）なら、`suggested_fix`から修正Taskを段1の手順で計画する。**確認できなかった項目は、`type: unverified`のFindingとして登録される**（`notes`に書かれていたものは、取り込み前に`unverified`へ直させる）。メインセッションが自分で確かめて解消できた項目は、その旨を根拠に書いて`python tools/ledger.py resolve-finding <RVF-ID> --resolution "<根拠>"`でresolvedにし（台帳のYAMLを直接書き換えない。openのものだけ）、確かめられないものは`unverified`のまま人の判断に回す。**依頼文に、既知の指摘や解消済みの事項を書かない**（レビューの独立性のため。入力は資料のパスと範囲だけにする）。追加のFindingが後から見つかったときは、`import-review <報告> --supplement`（human_reviewの間だけ。状態は変わらない）で登録する。**差し戻し（`rework`）の後の道**：`rework` は終端（状態は戻らない）。計画へ戻す（`import-plan --reason-ref <DEC>`。内容を変えないときも）→ 再承認（`plan-gate`。内容を変えない決定は `--exempt-decision`）→ `run-review`（差分が大きいときは `--base` で範囲を絞る）。規則の正本は `tools/ledger_rules.yaml` の `replan`（ここに写さない）。**「設計との食い違い」の指摘は、コード側だけでなく設計側も読み直す**：要素のIDで設計書を検索し、要素固有の節と共通の規則の記述をすべて読む。記述どうしが食い違うときは、コードの設計違反でなく、設計書の不整合として扱う。重要な指摘の受け入れの停止では `ledger.py brief <ID> --kind accept_major`、最終承認の停止では `ledger.py brief <ID>`（承認待ちで、種類を省ける）の出力を示す（示し方は `CLAUDE.md` の「判断を求める停止では、推奨を出さない」。判断軸の表の正本は `tools/ledger_rules.yaml` の `decision_support`）

##### 段9. 提出物

**誰が**：メインセッション

**先に `python tools/ledger.py retro <FUNC>` で「実装後の振り返り」の雛形を作り（`docs/05_Development/03_Notes/実装後の振り返り_<FUNC>.md`）、【要記入】をすべて自分の言葉で埋める。** 雛形の表（完了の確認・スキップの理由・計画と実績の差分・修正の型の件数・コスト）は自動で書かれるので、書き写すだけで直さない。修正の型は件数だけなので、型の名前と詳細は `ledger.py patterns` と提出物で読んでから書く（型の名前は、この文書に書かない。この文書は型を見せない役も読める）。学んだことには、各項目に教訓の種類（スクリプト化可能／タスク化可能／散文のみ）を付ける。そのうえで `python tools/ledger.py report <FUNC>` で `runs/reports/feature-report-<FUNC>.md` を生成し、ユーザーに示す。**先頭は、段4で承認した実装チェックリストに結果を埋めたもの**（TDDの4段がすべて✓か）。単体テスト結果・トレーサビリティ・レビュー結果・結合テストへの引継ぎが続き、末尾にコスト実績（`ledger.py cost <FUNC>` と同じ内容。Task実行・メインセッション・サブエージェントのモデル別トークン数と、再計画・失敗の回数）が付く。**数値は自動集計なので書き写すだけとし、所見（高コストだった工程とその理由）だけを自分の言葉で書く。表の「計測方法と限界」（別端末の分は含まれない等）を必ず併せて示す**

##### 段10. Human Gate

**誰が**：ユーザー

提出物を読んで判断する。**承認・差し戻しはユーザーが明言した場合に限り**、`python tools/ledger.py human-gate <FUNC> --approve --by <STK-*>`（差し戻しは`--reject --note <理由>`）。**承認の前提は`ledger.py`が確認する**：**同じ型の2回目は、恒久策と反応の記録がそろっていること**（別の Feature で先に起きた型が、この Feature でまた起きたとき。AI が機械の恒久策を作り、拒否文の案内どおり `record-permanent-fix`・`record-reaction` で記録する。手順書の追記は恒久策にならない。AI が作れないときだけ、ユーザーが明言して `--override-pattern <型> --override-reason <理由>`）、validなEvidenceが無い必須項目が無いこと、実装後の振り返りが存在し【要記入】が残っていないこと、**レビュアーが確認できなかった項目（`unverified`）が、ユーザーに受け入れられていること**（`--accept-unverified RVF-xxx,RVF-yyy`。提出物の冒頭に一覧が出る。内容をユーザーに示し、受け入れると明言された項目だけを指定する。受け入れた人は`--by`として記録される）、**未解決の致命的・重要（critical・major）の指摘が無いこと**（今回直せない重要の指摘は、未決事項（TBD-*）に登録したうえで、ユーザーが受け入れると明言したものだけを `--accept-major RVF-xxx --accept-major-ref TBD-xxx` で受け入れる。受け入れた人と参照が記録される。メインセッションの判断では受け入れない）、**変異の待ち行列が閉じていること**（段7b。`queue_mutation`の指摘ごとに、最後の試行の変異が`killed`で指摘が解消済みか、人が裁定した。結果の後に製品コード・テストコードが変わっていれば止まる。今回直せない生き残りは、未決事項（TBD-*）に登録したうえで、ユーザーが受け入れると明言したものだけを `--accept-survivor MUT-xxx --accept-survivor-ref TBD-xxx` で受け入れる）、**決定が確認され、計画に対応していること**（`decisions.md` の「決定の確認と計画への対応」。提出物の冒頭に「承認の前に：確認待ちの決定・計画に対応が無い決定」として出る）

**通過の条件**：Featureがclosed。**`human-gate`・`run`・`validate`などFeature・Taskの状態を変えるコマンドは、台帳を書いたとき、終了時に機能一覧のボードと進み具合の画面（`docs/overview.html`）を自動で作り直す**（失敗で終わっても、Taskをfailedにするなど台帳を書いていれば作り直す）（「新たに着手できるようになった」の比較の基準は更新しない。基準を更新するのは、人が実行する`python tools/ledger.py board`だけ）。画面が古いときは`board`を実行する。

#### Checklistが作業の正（スキップの扱い）

- **Featureの作業は、Checklistの必須項目がすべて満たされるまで続ける。** 途中で「時間の都合」「難しい」「後回し」を理由に、項目やTest Caseを落としたり、閉じたことにしたりしない。`ledger.py`は、レビューの登録（approved）と承認の時点で、validなEvidenceが無い必須項目（Evidenceなし・staleのみ）が1件でも残っていれば拒否する。`ledger.py stale`も、進行中のFeatureの該当項目を一覧にする。
- **残っている項目は、次のどちらかで片づける。** ①実装する。大きすぎて終わらないなら、サブタスクに分けて（計画を直して）完了させる。②技術的な理由で不要になった場合に限り、理由を明記してスキップする（Test Caseは`not_applicable`に理由の種類と理由を付ける。Taskは`cancel`に理由を付ける）。②の理由に時間・工数・難しさ・後回しは書けない（`ledger.py`が明らかな言い回しを拒否する。機械が通したことは、理由が妥当だという意味ではない）。
- **大きすぎるTaskは、実行に入る前の計画（段1・段3）で分ける。** `import-plan`が目安を超えるTaskを警告する。実行中に大きさを理由にスキップせず、警告が出たら分割を検討する。
