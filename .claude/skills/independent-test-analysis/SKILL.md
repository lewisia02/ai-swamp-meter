---
name: independent-test-analysis
description: 元要件からの独立分析でDev Plannerの分解漏れを検出し、標準テスト観点の適用とCoverage Matrix・Test Caseの作成を行う手順。test-decomposition-auditor・test-plannerが参照する。
when_to_use: test-decomposition-auditor・test-plannerがFeatureのテスト計画を作るときに使う。単体では起動しない。
allowed-tools: Read, Grep, Glob
user-invocable: false
---

# independent-test-analysis — 独立分析・照合・Coverage Matrix

## 目的

Dev Plannerの機能分解（Functional Unit）が、元のRequirement・Acceptance Criteria・Use Caseを正しく・漏れなく反映しているかを、**Dev Planner自身の出力を見ずに**独立して確かめる。これにより、同じ人・同じAgentが分解と検証の両方を行うことで見落としが素通りする事態を防ぐ。

この手順は3つのStageに分かれ、**2つの異なるAgentが分担する**（`policy.yaml`のAgent定義）。Stageを1つのAgentが兼ねると、独立性が指示文だけの建前になり、Hookで機械的に強制できなくなるため分けている。

- **Stage 1（独立分析）**：`test-decomposition-auditor`が行う。`ledger.py`からヘッドレス実行（`claude -p --agent test-decomposition-auditor`）で呼ばれる。`ledger/functional_units/*.yaml`・`ledger/tasks/*.yaml`（Dev Plannerの成果物）はHook（`enforce_scope.py`のforbidden_read_paths）が読取を拒否する。
- **Stage 2（照合）・Stage 3（標準テスト観点・Coverage Matrix）**：`test-planner`が行う。`ledger.py run-plan --role test`がヘッドレスで起動する（後付けの検証はメインセッションがAgent toolで呼ぶ）。Stage 1の出力とDev Planの両方を読める。

## Stage 1：独立分析（test-decomposition-auditorが行う）

- **入力（これだけを読む）**：対象Featureの要件定義書該当行、対応するUse Case、Acceptance Criteria。
- **読んではいけないもの**：`ledger/functional_units/*.yaml`・`ledger/tasks/*.yaml`（Dev Plannerの成果物そのもの）。読もうとしてもHookが拒否する。これは指示上の順番の問題ではなく、機構で強制される。
- **やること**：Requirement・Acceptance Criteria・Use Caseだけから、「この機能が持つべき振る舞い」を独立に列挙する。Dev Plannerがどう分解したかを一切参照しない。
- **出力**：

```yaml
feature_id: FUNC-XXX
stage: independent_analysis
candidate_behaviors:
  - name: <短い名前>
    description: <この機能が持つべき振る舞いを一文で>
    source_requirements: [REQ-XXX]
    source_acceptance_criteria: [AC-XXX]
    source_use_cases: [UC-XXX]
notes: []   # 要件・ACの曖昧さ・矛盾に気づいた場合はここに書く（推測で埋めない）
```

- 分解の細かさはDev Plannerの`functional_units`と揃える必要はない。**独立性を優先し、後でStage 2が対応関係を照合する。**

## Stage 2：照合（test-plannerが行う。Dev Planと両方を読む）

- **入力**：Stage 1の出力（`candidate_behaviors`）と、Dev Plannerの計画（`ledger/functional_units/*.yaml`・`ledger/tasks/*.yaml`、または`import-plan`前の計画YAML）、依頼文で渡された詳細設計の該当箇所。
- **やること**：`candidate_behaviors`の各項目が、Dev Planのどの`functional_units`に対応するかを1件ずつ突き合わせる。
- **`source_decisions`のみを持ち`source_requirements`を持たないFunctional Unit（共通部分＝`MOD-*`等）は、`candidate_behaviors`との照合の対象外とする（次の詳細設計との照合は行う）。** Stage 1はRequirement・AC・Use Caseだけから独立分析するため、業務のRequirementに属さない共通部分の振る舞いは`candidate_behaviors`に現れようがない。対応させようとすると`excess`（過剰実装の可能性）と誤って指摘し続けることになる。これらのFunctional UnitはStage 3の標準テスト観点の適用へそのまま進める（`decomposition_findings`には計上しない）。
- **詳細設計との照合も行う。** 詳細設計の該当箇所から、確かめる要素を列挙する：APIの入力ごとの検査、エラーの区分、検査の順序、状態の遷移、副作用（DBの更新・記録・通知）、画面の入力項目・表示項目・既定の表示（最初の絞り込み・並び・列）。各要素を、Functional Unitの`behaviors`・`conditions`・`errors`・`side_effects`のどれかに1件ずつ結びつける。結びつかない要素は`gap`、結びつくが区分・順序・値が落ちている要素は`ambiguous`にする。Stage 1は詳細設計を読まないため、この粒度の漏れは`candidate_behaviors`との照合では見つからない。共通部分のFunctional Unitも、この照合の対象にする（結びつかない要素は、共通部分でも`gap`として`decomposition_findings`に挙げる）。
- **指摘の種類**（固定語彙。次のいずれかを使う。当てはまらない性質のものを無理にこの5つへ押し込めない場合は`type`に短い説明的な語を付けてよいが、まずこの5つを検討する）：
  - `gap`：`candidate_behaviors`、または詳細設計の要素にあるが、対応する`functional_units`（の項目）が無い（分解漏れ）
  - `excess`：`functional_units`にあるが、元のRequirement・AC・Use Caseに対応が無い（過剰実装の可能性）
  - `ambiguous`：対応関係はあるが、`functional_units`の`behaviors`・`conditions`・`errors`・`side_effects`が元のAC・Use Case・詳細設計の記述より曖昧・粗い
  - `mismatch`：対応関係はあるが、内容が食い違う（例：ACが禁止する動作をFunctional Unitが許可している）
  - `cross_feature`：`candidate_behaviors`にあるが、別のFeature（別のコンポーネント・バッチ等）の責務であり、このFeatureの分解漏れではない。`gap`と違って差し戻しは要らないが、つなぎ目を確かめる観点を結合テストへ引き継ぐ（`IT-*`の`deferred`）。どのFeatureの責務かを`description`に書く
- **出力**：

```yaml
feature_id: FUNC-XXX
stage: cross_check
decomposition_findings:
  - type: gap
    description: <何が漏れているか>
    related_candidate_behavior: <Stage 1のname>
    related_functional_unit_id: null   # 対応が無い場合はnull
    source_requirements: [REQ-XXX]
    source_design: null   # 詳細設計との照合で見つけたときは、文書名と節の見出し名（related_candidate_behaviorはnull）
```

- `gap`が1件でもあれば、Dev Plannerへ計画修正を差し戻す（推測で埋めて先に進まない）。

## Stage 3：標準テスト観点の適用・Coverage Matrix・Test Case作成（test-plannerが行う）

- **入力**：Stage 2で対応関係が確認された（`decomposition_findings`に`gap`が残っていない）`functional_units`、および`source_decisions`のみを持つ共通部分の`functional_units`（Stage 2の`candidate_behaviors`との照合の対象外だが、標準テスト観点の適用はここで行う）。
- 各Functional Unitに、次の標準テスト観点をすべて評価する：

  正常系／異常系／境界値／Null/Empty／型・形式／状態遷移／組み合わせ／例外／権限／セキュリティ／副作用／冪等性／並行性／時間

  **`viewpoint`には、この表記のまま書く**（`tools/schemas/test_case.schema.json`と同じ語彙。区切りは「／」で、「型・形式」は中点を含む1項目である。「型」「形式」に分けたり、類義語・省略形を使ったりしない。`ledger.py import-plan`が拒否する）。

- 観点ごとに`applicability`（`applicable`／`not_applicable`／`deferred`）を判断する。`not_applicable`・`deferred`には理由（`applicability_reason`）を書く。`deferred`はさらに対応期限または対応条件（`deferred_until`）が必須。承認者（`deferred_approver`）は書かない（単体テスト仕様書を人が承認したときに`ledger.py`が記録する）。
- **`not_applicable`にしてよいのは技術的な理由がある場合だけで、理由の種類（`applicability_reason_type`）を次の4つから1つ選んで必ず付ける**（`tools/schemas/test_case.schema.json`と同じ語彙。類義語・省略形を使わない）。「時間がない」「難しい」「後回し」は理由にできない（`ledger.py import-plan`が拒否する）。大きい・難しいと感じたら、`not_applicable`にせず、計画の時点でFunctional UnitやTaskを分ける。

  | `applicability_reason_type` | 使う場面 | `applicability_reason`に書くこと |
  |---|---|---|
  | `holds_without_implementation` | 対象の実装の有無によらず結果が成立する（「〜が表示されない」型の否定、既存の共有処理が一律に担う挙動）。実装前の失敗確認と両立しない | なぜ実装前から成立するか。確認は、実装側のDev Taskの`review`項目へ移す |
  | `covered_elsewhere` | 別のTest Case・Task・Featureで確認済み | 確認している側のID（`UT-*`・`TST-*`・`DEV-*`・`FUNC-*`） |
  | `removed_by_decision` | 要件・設計の変更で対象外になった | 根拠の`DEC-*` |
  | `technically_infeasible` | 単体レベルの自動テストにできない技術的な理由がある（結合テストへ送るなら`deferred`にする） | 何が、なぜできないか（具体的に） |
- **単体（Functional Unit単位）では確かめられない観点は、捨てずに結合テストへ引き継ぐ。** コンポーネントをまたぐもの、DB・外部I/Fとの実際のつなぎ目、画面からAPIまでの通しの動き、**開発計画の`assumptions`にある「既存の部品で設計の書式を実現できる」という前提**（単体テストでは部品をモックにするため通ってしまう。例：呼び出し側の共通部品が、設計どおりのクエリの形を作れるか）は、`IT-*`・`test_level: integration`・`applicability: deferred`・`deferred_until: 結合テスト工程`のTest Caseとして記録する。単体テスト仕様書の「結合テストへ引き継ぐ観点」に載り、結合テスト計画（`integration-test-analysis`）が新しいIDで取り込む（元のIDを`origin_test_case_id`に記録する）。
  - **分かる範囲で、結合テストの種類（`integration_kind`：`contract`＝単体でモックした相手と実物の一致／`seam`＝機能間のつなぎ目／`real`＝この機能を実物（実DB・別プロセス・実時間・実ネットワーク）と組み合わせた挙動）と、前提（`requires_elements`：実行に必要な設計要素、`requires_env`：必要な環境の能力 `ENV-*`）を書く。** 待っている相手（他のFeatureの実装・環境・決定）を、理由の文章だけに書かない。書けば取り込むときに書き直しが減る（Featureの計画では必須にしない）。
  - **複数の機能を通した業務の流れ**（業務シナリオ）は、`IT-*`ではなく`ST-*`・`test_level: system`・`applicability: deferred`・`deferred_until: 結合テスト工程`として記録する（総合テストで確かめるか、結合テストの中で確かめるかは、結合テスト計画がプロジェクト定義書の「1.9」で決める）。
- `applicable`な観点ごとにTest Case（`UT-*`／`IT-*`／`ST-*`。テストレベルで接頭辞を選ぶ）を作る。**すべての入力組み合わせを機械的に生成しない。** Requirement・AC対応、障害時の影響度、発生可能性、セキュリティ・法令・データ損失リスク、変更範囲、過去の不具合実績で優先順位を付け、各Test Caseに`risk_level`と`generation_reason`を記録する。
- **Functional Unitの`behaviors`・`conditions`・`errors`・`side_effects`の各項目に、少なくとも1つのTest Caseを対応させる。** Stage 2で詳細設計の要素を結びつけた先と同じ4つである（`behaviors`も、処理の呼び方・受け付けない入力の扱いなど、正常系の1件では確かめられない要素を持つ）。確かめない項目は、`not_applicable`（理由の種類つき）か`deferred`のTest Caseとして残す。観点ごとに判断するだけでは、同じ観点に入る別の条件・エラーが1件のTest Caseにまとめられ、残りが確かめられないまま落ちる。
- **Functional Unitの`source_decisions`にある決定（依頼文で「Featureの着手以降に決まった決定」として本文が渡されたもの）は、それを確かめるTest Caseの`decision_refs`に入れる。** Functional Unitに書かれた参照の表記（`DEC-XXX`、または項目に分かれた決定の`DEC-XXX(1)`）をそのまま写す。項目ごとに、少なくとも1つのTest Caseから参照する。確かめる観点が`not_applicable`になる場合は、`applicability_reason`に同じ表記で書けば参照に数えられる（`removed_by_decision`等）。`ledger.py`は、Featureの着手以降に決まった、Featureに関係する決定（項目）がどのTest Caseにも無ければ、`[gap]`として計画の承認を止める。
- **Functional Unitの`source_decisions`に、見た目の正本・素材の正本を決めた決定があるとき**（`functional-decomposition`。Featureの着手より前の決定なので、依頼文で本文は渡されない。未決事項・意思決定管理表で本文を読む）：
  - **素材を取り込むFunctional Unit**には、「配置先のファイルが、正本と同じである」を確かめるTest Case（`UT-*`、`viewpoint: 正常系`）を必ず1つ作る。`condition`に、正本の置き場所と配置先、比べ方（ファイルの一覧が一致し、ファイルごとの中身が一致する。正本に無いファイルが配置先に無い）を書く。期待する一覧・中身をテストに書き写さず、テストが正本を読んで比べる形にする（書き写すと、正本を直したときにテストが古い中身を守る）。取り込む前は配置先が無いので、実装前の失敗確認と両立する。`decision_refs`に素材の決定を入れる。
  - **見た目の正本を持つ、画面のFunctional Unit**では、デザインとの一致（配色・書体・余白・部品の形）を単体テストにしない（目で見て判断するもの）。画面ごとに、結合テストへ引き継ぐ観点（`IT-*`・`test_level: integration`・`applicability: deferred`・`deferred_until: 結合テスト工程`・`integration_kind: real`・`viewpoint: 正常系`）として記録し、`condition`に、比べるデザインのファイルと、決定が決めた合わせる範囲を書く。`decision_refs`に見た目の決定を入れる。確かめ方は、結合テスト計画が決める（`integration-test-analysis`）。
- **新しいTest Case IDは、依頼文の「Test Case の ID と書式」にある空き番号から使う。** 依頼文に空き番号が無いとき（後付けの検証で Agent tool から呼ばれたとき）だけ、`ledger/test_cases/`配下の既存ファイルを確認し、使用中の最大番号の続きから採番する。Test Case IDはFeatureをまたいでグローバルに一意である必要がある（`ledger.py import-plan`は、既存の別Featureが使うIDとの衝突を検出して取り込みを拒否する。番号1から振り直すと、他Featureが既に使っている番号と衝突する）。
- Test CaseはCoverage Matrix（`tools/schemas/test_case.schema.json`）に沿った形で出力し、`ledger.py import-plan`に渡す計画YAMLへ`test_cases:`として含める。
- **各Test Caseには、人が読んで実装前に承認できる形で `condition`（何をして確かめるか：前提・入力・操作）と `expected_result`（何が起きれば合格か）を書く。** 単体テスト仕様書にそのまま載る。`generation_reason`（なぜこのケースを作ったか）とは別に書く。
- **Checklist項目のIDは、`<Task ID>-C`に2桁の数字を続ける（Test Taskも同じ。例：`TST-XXX-01-C01`。`tools/schemas/task.schema.json`の`-C[0-9]{2}`）。** 英字の後ろ付け（`C01b`）は使えない（`ledger.py import-plan`が拒否する）。Task IDの部分を省かない（`ledger.py`は、項目のIDから`-C`以降を除いてTaskを探す）。既存のTaskに項目を足すときは、そのTaskの既存の最大番号の次にする。
- 対応するDev Taskの`checklist[].verified_by`へ、作成したTest Case IDを埋め戻す（未確定のまま空配列にしていた項目を埋める）。**埋め戻したDev Taskは、定義全体（Checklist以外の項目も元のまま）を出力の`dev_tasks:`に含める。** あなたはLedgerを直接書き換えられないため、出力に含めない埋め戻しはLedgerに反映されない。
- **`applicable`なTest Caseは、少なくとも1つのDev Task（`DEV-*`）のChecklist項目の`verified_by`に必ず入れる。** Test Task（`TST-*`）のChecklistはテストの収集までしか求めないため、Dev Task側に無いとそのTest Caseのpassedを要求するTaskがどこにも無くなる。`ledger.py import-plan`はこの状態の計画を拒否する。
- **既存の実装を確かめるテスト（後付け）は、Test Taskを`test_mode: retrofit`で作り、対になるDev Taskは作らない。** 手順を導入する前に実装したFeatureや、既存システムの改修で既にある部分が対象になる（依頼文でどちらか示される）。既存のテストがあれば、同じことを確かめているものは新しく作らず結びつける（testerが行う）。**後付けでも、Test Caseの確認内容・期待結果は、実装ではなく要件・受入条件・設計から書く**（実装から書くと、実装の誤りを正しいと固定してしまう）。後付けのTest Taskが確かめるUT-*は、Dev Taskから参照されていなくてよい。**ただし、`condition`（手順）は、確かめたい経路に実際に届くかを、実装の入口（公開関数・分岐・例外の変換）を読んで確かめてから書く**（期待結果は、実装ではなく要件・設計から書く。手順だけを実装に合わせる）。外部コマンドや下位の関数の例外が、途中で別の例外に変換される場合など、書いた手順が目的の経路に届かないと、仕様書の手順と、テストコードの実際の手順がずれる。後付けのTest Taskの`completion_checks`は`[test_collection, lint, type_check]`とする（既存の実装があり、型が解決する）。
- **Test Task（`TST-*`、`test_mode: test_first`。省略時の既定）は、これから実装するUT-*を持つDev Taskごとに1本ずつ対にして作る。** Test TaskのChecklistの`verified_by`には、対になるDev Taskが確かめるUT-*をすべて入れ、`completion_checks`は`[test_collection, lint]`を基本とする（`ledger.py validate`が、対象のUT-*が実装前に実行されて失敗することを確認する）。**そのコンポーネントの`project_scope.yaml`の`test_runner.components.<component>.test_first_static_checks`に挙がった静的検査（語彙は`lint`・`type_check`）は、必ず`completion_checks`に入れる**（足りない計画は、`ledger.py import-plan`が拒否する）。`lint`を入れるのは、テストファイルのlintの指摘が、他のどの検証にも掛からず残るため。**`type_check`を入れるかは、コンポーネントごとに違う。** テストが未実装のモジュールを静的に取り込む書き方（Pythonの`from … import`など）では、実装前は未実装の呼び出し先が解決できず、必ず失敗するので、そのコンポーネントの設定に`type_check`は無く、入れない。未実装のものを動的な取り込み（`await import`など）で参照する書き方で、実装が無くても流せるコンポーネント（TypeScriptの型検査など）は、設定に`type_check`が挙がっており、入れる（テストコードの型の誤りを、実装の前に見つけるため。実装の後まで持ち越すと、対のDev Taskが誤って失敗する）。設定に`type_check`が無いコンポーネントのテストファイルの型は、対のDev Taskの検証が、実装後に確かめる。IDは対になるDev Taskの番号に合わせる（例：`DEV-XXX-02`と`TST-XXX-02`）。実装対象はテストコードのみ。**依頼文に「テストコードの敵対レビューのゲートを入れる」（手順の版3以上）とあるときは、各Test Task（テスト先行）のChecklistに、必須の項目を1つ加える。項目の文面は、`テストコードの敵対レビューで、致命的・重要が解消されている`で始め（`tools/ledger_rules.yaml`の`test_code_review.gate_phrase`と同じ書き出し。`ledger.py import-plan`が、この書き出しで見分ける）、`verified_by: [gate]`だけにする（Test Case IDと混ぜない）。**
  - **既存の共有部品（認証ミドルウェア等）が既に提供する挙動を確かめるTest Case（実装前から成立し、収集はできるが失敗しない）は、同じChecklist項目に「実装前に失敗する」ことを求めるTest Caseと混在させない。** `validate`は同一項目内のTest Case IDそれぞれに「実装前に失敗する」ことを機械的に要求するため、1件でも既に成立するTest Caseが混ざると不合格になる。こうしたTest Caseは`verified_by: [review]`の別項目に分け、「既存の挙動であり実装前から成立することを確認する」旨を説明に書く。**版3では、この説明を、テストの通過ではなく、コードを読んで確かめられる形（例：共有部品が既にその挙動を提供している）にする**（`task-planning`の、Workerの持つツールで満たせない確認の規則）。
- **対になるDev Taskの`depends_on`に、そのTest Taskを加える**（テスト作成→失敗確認→実装→成功確認の順を強制するため）。`depends_on`を変えたDev Taskも`dev_tasks:`に含める。対になっていない計画は`ledger.py import-plan`が拒否する。
- **テスト先行では、テストが先に前提とする名前・振る舞いが、資料に決まっているかを、Test Caseを作る前に確かめる。** 公開関数の名前・引数・戻り値、失敗した日（処理）の終了コード、同じ日の再実行の扱い、記録・ログに出してはならない値、基準日・時刻のタイムゾーン、設定（環境変数・設定ファイル）を誰が読み込むか。決まっていなければ、推測でテストを書かせず、`open_questions`に挙げる（testerは、決まっていない名前でテストを書けない）。
- **画面の入力項目は、画面設計の入力項目と、画面が呼ぶAPIの入力の必須条件を突き合わせて、Test Caseを洗い出す。** 選択によって必須になる項目（ある値を選ぶと理由の入力が必須になる等）は、APIの必須条件から引き、「その値を選ぶと入力欄が出て、入力して登録できる」ことを確かめるTest Caseを作る。APIが必須とするのに、画面設計に入力欄が無いときは、`open_questions`に挙げる。
- **画面のTest Caseが期待する表示は、画面が呼ぶAPIの応答の定義に含まれるかを確かめる。** 含まれないときは、Test Caseを作らずに`open_questions`に挙げる（画面側で補う前提にしない）。確認の手段が、後続のTaskが作るもの（まだ無い画面・API）に依存しないかも確かめる。依存するなら、そのTest Caseは、それを作るTaskの側（対のTest Task）に割り当てる。
- **画面のTest Caseの期待（一覧に出る・履歴に残る・件数・並び）は、画面設計の表示項目と既定の表示（最初の絞り込み・並び・列）に載っているかを確かめる。** 載っていないときは、Test Caseを作らずに`open_questions`に挙げる。既定の絞り込みで出ない行を「出る」と期待すると、実装が設計どおりでもテストが落ちる。
- **失敗系のTest Caseは、処理詳細設計の検査の順序を見て、その検査が、同じFeatureの前のTaskで既に成立していないかを確かめる。** 対象の検査が、このDev Taskが実装する分岐（本人・代行の判定等）より前にあれば、前のTaskの実装で成立し、実装前に失敗しない。そのTest Caseは、その検査を最初に実装するDev Taskの対のTest Taskに割り当てる。後のTaskの経路でも成り立つことを確かめたいときは、上の「既存の共有部品が既に提供する挙動」と同じく、`verified_by: [review]`の別項目にする。
- **`condition`・`expected_result`にAPI・DBの項目名を書くときは、処理詳細設計等の定義から写す。** 似た別の項目（別の履歴の項目名等）から類推しない。設計に定義が無いときは、`open_questions`に挙げる。Test Caseの項目名が誤っていると、testerのモックとWorkerの実装が同じ誤りに合わせ、テストは通るのに実際には動かない。
- **登録の有無で結果が変わるもの（登録の一覧・拡張点）は、期待結果に現時点の件数・中身（空・1件など）を書かない。** 後続のTaskが登録を足すと、必ず落ちる。登録に依存する確認は、`condition`に「テストの中で登録を空にして確かめ、終わったら戻す」と書く。
- **「出ない」ことを確かめるTest Case（ログ・記録に個人情報や秘密が出ない等）は、同じ条件で「出る」ことを確かめるTest Caseと対にする。** ロガーの無効化・環境の汚染で、何も出力されない状態になると、「出ない」の確認が、何も確かめずに通る。
- **入力を「無視する」・結果を「変えない」ことを確かめるTest Caseは、無視しなかった場合に結果が変わるデータにする**（例：並べ替えの指定を無視するなら、指定どおりに並べると既定の順と違う並びになる値を`condition`に書く）。既定の順と指定の順が一致するデータでは、無視しない実装も通る。
- **画面・サービス・共通部品に、新しい外部呼び出しや依存を足すDev Taskを計画するときは、既存のテストがその変更で壊れないかを、計画の段階で確かめる。** 確かめる対象は、テストの補助関数（モック・フィクスチャ）、呼び出し回数や要素数の断言、エラー表示の個数の断言。壊れるなら、そのテストを更新する項目を計画に含める（更新後のテストが実装前から通るなら`retrofit`、実装前に失敗するなら`test_first`のTest Task）。更新するTest Taskは、そのテストを壊す変更をするDev Taskの`depends_on`に加える（実装の前にテストを直しておく）。実装してから見つけると、完了済みのTest Taskは上書きできず、修正Taskと計画の再承認が要る。
- **テストが検査する要素（印・属性・出力）が、対のDev Taskの`allowed_scope`から変更できるかを確かめる。** 共通部品の内部や`protected_paths`にある要素への印をテストが求めると、Dev Taskは満たせない。検査は、そのDev Taskが実際に変更できるもの（自分が描画する要素・設定・出力）に向けるか、`allowed_scope`を広げる（共通部品なら別Taskで先に変える）。
- **テストの準備（DBの準備・スタブ・時刻の固定など）を、2つ以上のTest Taskが同じ形で必要とするときは、共通の置き場に作るTest Taskを先に立てる。** その`allowed_scope`に共通の置き場のファイルを入れ、準備を使うTest Taskの`depends_on`に加える。各Test Taskの`allowed_scope`は自分のテストファイルだけなので、計画に無いと、testerは共通の置き場を作れず、各ファイルに書き写す。既にある共通の準備は、`project_scope.yaml`の`test_runner.components.<component>.shared_test_setup`に宣言され、testerの依頼文に載る。新しく作った置き場は、メインセッションがそこへ宣言を足す。
- **別Feature（完了済み）の回帰確認として既存のUT-*・IT-*をDev Taskのchecklistで挙げる場合も、`verified_by: [review]`にする。** `ledger.py import-plan`のTest Task対応チェックは対象Featureの中だけを見るため、他Featureが書いたTest Task（`TST-*`）にdepends_onしていないUT-*を`verified_by`へそのまま入れると、常に取り込みが拒否される。新しく同じ内容のTest Caseを重複作成する必要はない。**版3では、この回帰確認を項目にしない**（既存のテストの通過は、`validate`の`unit_test`が確かめる。`task-planning`の、Workerの持つツールで満たせない確認の規則）。

## 出力（`ledger.py import-plan`へ渡す形。Stage 3完了後）

`test_level`の値は、`unit`（単体。ここで作るTest Case）・`integration`（`IT-*`）・`system`（`ST-*`。業務シナリオ）。`integration`・`system`は、結合テスト計画の側が書く（`integration-test-analysis`）。

```yaml
feature_id: FUNC-XXX
feature_title: <Featureの名前>
test_cases:
  - id: UT-XXX
    functional_unit_id: FU-XXX-01
    viewpoint: 正常系
    applicability: applicable
    risk_level: high
    generation_reason: <なぜこのケースを作ったか>
    condition: <何をして確かめるか（前提・入力・操作）>
    expected_result: <何が起きれば合格か>
    test_level: unit
    requirement_refs: [REQ-XXX]
    acceptance_criteria_refs: [AC-XXX]
    decision_refs: [DEC-XXX(1)]   # このTest Caseが確かめる決定（下記）。無ければ省く
  - id: IT-XXX                 # 単体では確かめられない観点（結合テストへ引き継ぐ）
    functional_unit_id: FU-XXX-01
    viewpoint: 副作用
    applicability: deferred
    applicability_reason: <単体で確かめられない理由>
    deferred_until: 結合テスト工程
    risk_level: medium
    generation_reason: <理由>
    condition: <何をして確かめるか>
    expected_result: <何が起きれば合格か>
    test_level: integration
    integration_kind: seam       # 分かる範囲で（contract／seam／real）
    requires_elements: [API-XXX] # 分かる範囲で。実行に必要な設計要素
    requires_env: [ENV-XXX]      # 分かる範囲で。必要な環境の能力
test_tasks:
  - id: TST-XXX-01             # DEV-XXX-01と対
    feature_id: FUNC-XXX
    functional_units: [FU-XXX-01]
    title: <タイトル>
    objective: <一文>
    status: draft
    execution_mode: headless
    depends_on: []
    allowed_scope:
      - src/<component>/tests/xxx/test_xxx.py
    checklist:
      - id: TST-XXX-01-C01
        description: <確認項目>
        required: true
        verified_by: [UT-XXX]
    completion_checks: [test_collection, lint]
dev_tasks:           # verified_byを埋め戻したDev Task（定義全体。変更の無いDev Taskは含めなくてよい）
  - id: DEV-XXX-01
    # ...（dev-plannerの計画の定義をそのまま写し、checklist[].verified_byとdepends_onだけを変える）
    depends_on: [TST-XXX-01]   # 対になるTest Taskを加える
    checklist:
      - id: DEV-XXX-01-C01
        description: <確認項目>
        required: true
        verified_by: [UT-XXX]
open_questions: []   # Stage 1〜3のいずれかで見つかった、推測で埋められない不足・矛盾
```

## 確認

- Stage 1の出力に、Dev Plan由来の語彙（Functional Unit名やTask IDそのもの）が紛れ込んでいないか確認する。紛れ込んでいたら、独立分析として成立していない。
- Stage 2で、詳細設計の要素を列挙し、1件ずつFunctional Unitの項目に結びつけたか（結びつかないものを`gap`・`ambiguous`にしたか）を確認する。
- Stage 3で`applicable`な観点のうちTest Caseを作らなかったものが無いか、`not_applicable`・`deferred`の理由が空でないかを確認する。Functional Unitの`behaviors`・`conditions`・`errors`・`side_effects`の各項目から、Test Case（`not_applicable`・`deferred`を含む）へ逆にたどれるかを、出力の前に1件ずつ確かめる。
- 全Test Caseに`condition`・`expected_result`があるか、UT-*を持つ全Dev Taskに対のTest Taskがあり`depends_on`に入っているかを確認する。
