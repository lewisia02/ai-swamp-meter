---
name: task-planning
description: Functional UnitからDev Task・Checklistへの分割手順（粒度、verified_by、許可範囲）。dev-plannerが参照する。
when_to_use: dev-plannerがFunctional Unitの分解を終え、Dev Taskへ落とすときに使う。単体では起動しない。
allowed-tools: Read, Grep, Glob
user-invocable: false
---

# task-planning — Dev Task・Checklistの設計

## 目的

Functional Unitを、Agentへ委譲でき独立して完了判定できる作業単位（Dev Task）へ分割する。過剰分割を避け、各Taskに実行制御情報（`allowed_scope`・`protected_paths`・`execution_mode`）とChecklistを持たせる。

## Taskの粒度

Taskは「独立して実行・差分確認・再実行できる最小作業単位」。Functional Unitの「検証できる最小単位」とは異なる粒度である（functional-decomposition Skill参照）。

### 良いTaskの条件

- 目的と完了条件が一文で説明できる
- 変更対象の範囲を限定できる（`allowed_scope`で表現できる）
- 依存Taskを明示できる
- 一つのWorkerセッションで完結する見込みがある
- 差分とEvidenceを独立してレビューできる
- 失敗時にTask単位で再実行できる

### 過剰分割の防止

次のようなTaskは原則として作成しない。細かな項目はTaskではなくChecklistで表現する。

- ファイルを作るだけ
- importを追加するだけ
- 一つのif文またはreturn文を書くためだけ
- 単独では価値も完了判定も持たない操作
- 同じファイルの密接な変更を不必要に複数Agentへ分けるもの

### 大きすぎるTaskは、計画の時点で分ける

実行中に「大きい」「難しい」「時間がない」を理由に項目をスキップしない。そうならないよう、Checklistを作る時点で大きさを見て、大きいTaskはサブタスク（依存関係で順序づけた複数のTask）に分ける。`ledger.py import-plan`は、次の目安を超えるTaskを「分割を検討」と警告する（`tools/ledger_rules.yaml`の`planning`）。

- 必須のChecklist項目が`planning.max_required_checklist_items_per_task`を超える
- `allowed_scope`のファイルが`planning.max_allowed_scope_files_per_task`を超える

分け方の目安：層（router／service／repository）、画面の操作の流れ（入力→確認→完了）、正常系と異常系のまとまり。分けても不自然な依存が増えるだけの場合は、警告を承知のうえで1つのTaskにしてよい（その理由を`assumptions`に書く）。

## Checklistの設計

- **Checklistが作業の正である。** Taskは、必須の項目がすべて満たされるまで終わらない。項目を落とすのは、①実装する（大きければ計画の時点で分ける）か、②技術的な理由で不要になり、理由を明記して計画から外す（Test Caseなら`not_applicable`に理由の種類と理由を付ける）ときだけ。時間・工数・難しさ・後回しを理由にしない。

- 各Checklist Itemに `verified_by` の項目を必ず置く。使える値は次の3種類に限る（`tools/schemas/task.schema.json` と同じ語彙。類義語・省略形を使わない）。

  | 値 | 誰が満たすか | 判定のしかた |
  |---|---|---|
  | Test Case ID（`UT-*`／`IT-*`／`ST-*`） | Worker（テストを通す） | `ledger.py validate`がテスト結果と照合する |
  | `review` | Worker（完了報告にEvidenceを添える） | `ledger.py validate`がEvidenceの有無で判定する |
  | `gate` | メインセッション・人（`code-review`・`security-review`等） | `validate`は判定しない。`ledger.py record-gate`で登録したEvidenceが揃うまでTaskはcompletedにならない |

- **Workerの持つツール（Read・Edit・Write・Bash）で満たせない確認を、`review`やTest Case IDの項目にしない。** Skillの実行や人の判断が要る確認は`gate`にする。**版3（Workerがテストを実行しない手順。`task-execution`の「進め方：版3」）では、テストの通過（「既存のテストが通り続ける」「回帰確認のテストが通る」など）を`review`の項目の中身にしない。** Workerは通ったかを確かめられず、`satisfied`と書けない（`implemented`と書くと`validate`が不合格にする）。テストの通過は、`validate`の`unit_test`が全件で確かめる。どのTaskに`gate`の項目を入れるかは、開発ルールの「ゲートの対象」の条件に従う（例：全Taskに「`code-review`で指摘が解消されている」、認証・個人情報・外部連携を扱うTaskに「`security-review`で指摘が解消されている」）。開発ルールがレビューの強度の基準を定めている場合は、Taskの変更内容から強度を選び、項目の文言に含める（例：「`code-review`（medium）で指摘が解消されている」）。
- **1つのChecklist項目の`verified_by`に`gate`を入れる場合、その項目には`gate`だけを入れる。Test Case ID（`UT-*`等）と混在させない。** `ledger.py validate`は、`verified_by`に`gate`を含む項目を検出すると、その項目のTest Case結果の自動照合を行わない（`record-gate`の登録だけで完了扱いにする）。混在させると、混ぜたTest Caseが実際にpassedになったかを確認する経路がどこにも無くなる（`import-plan`が拒否する）。ある実装がTest Caseとゲートの両方の確認を要る場合は、同じ振る舞いに対して2つの独立したChecklist項目（Test Case ID用と`gate`用）に分ける。
- **コードパス・シンボルの存在は達成の証明にしない。** `verified_by`が無い、または対応するEvidenceが無いChecklist Itemは、`ledger.py validate`が不合格として扱う。
- **Checklist項目のIDは、`<Task ID>-C`に2桁の数字を続ける（例：`DEV-XXX-01-C01`。`tools/schemas/task.schema.json`の`-C[0-9]{2}`）。** 英字の後ろ付け（`C01b`）は使えない（`ledger.py import-plan`が拒否する）。既存のTaskに項目を足すときは、そのTaskの既存の最大番号の次にする。
- Test Case IDが未確定の段階では `verified_by` に空配列を許容してよい（test-plannerの照合結果で後から埋める運用。dev-plannerがIDを先回りで作らない）。

- **Checklist項目の文面には、設計の振る舞いと、接点の契約の要素（関数名・画面の目印など）だけを書く。テストの詳細（期待値・テストデータ・テストの手順）は書かない。** テストの詳細はTest Caseが持つ。Checklistに書くと、実装がテストの写しになり、設計から独立に実装できなくなる。

## 接点の契約（`interface_contract`）

テストと実装が出会う点（両者が見てよい唯一の共有物）。テストコードも実装も、**ここにある要素だけで接する**。テストや実装の中で決めない。`tools/schemas/task.schema.json`と同じ語彙を使う（類義語・省略形を使わない）。名前の似た別のものと混同しない：結合テストの種類`integration_kind: contract`、テストコードの「契約コメント」（モックの出典を書くコメント）とは別のもの。

| `kind` | 必須の項目 | 書くこと | 機械の照合 |
|---|---|---|---|
| `module` | `path` | モジュール・ファイルの置き場所 | する |
| `function` | `path`・`name`・`signature` | 公開する関数・コンポーネントの名前と、引数・戻り値 | する |
| `api_call` | `method`・`path`・`fields` | 呼び出すAPIと、本文・応答の項目名 | しない（レビューが見る） |
| `ui_marker` | `marker`・`path`・`target` | 画面の要素の目印（`data-testid`の値）と、置くファイル、指す要素 | する |
| `message` | `text` | テストが確かめる表示の文言（設計にある文言の写し） | しない（レビューが見る） |

- **すべての要素に、出どころ`basis`を必ず書く。** 設計にあるものは、文書と節（例：`<文書名> <設計要素のID>`）。設計に無く、計画が決めるもの（画面の目印など）は、`plan_decision`と書く。`plan_decision`は計画の承認の場で人が確認する。設計にあるのに`plan_decision`と書かない。**`basis`には出どころだけを書く。`plan_decision`に補足（「（理由…）」）を付けず、設計の出どころと混ぜない**（関数名だけが設計に無いときも、その要素は`plan_decision`、設計から写した部分の説明は別の要素や`open_questions`に書く）。補足は`open_questions`に書く。
- `function`の`signature`は、引数と戻り値を書く（名前を含めても含めなくてもよい。例：`(<引数>) -> <戻り値>`）。エラーの扱いなどの説明は、`signature`に混ぜず`Checklist`に書く。
- `api_call`の`fields`は、項目名の**配列**（`[new_due_on, expected_updated_at]`）。説明文を1つの文字列にしない（`import-plan`が拒否する）。必須・型・エラーの条件は`Checklist`に書く。`path`はAPIのパスだけを書き、`（応答）`のような注記を付けない（リクエストと応答の項目は、同じ要素の`fields`にまとめてよい）。
- `module`・`function`・`ui_marker`の`path`は、そのDev Taskの`allowed_scope`の中のファイルにする（契約に書いたものを、そのTaskが作れなくなるため。`ledger.py import-plan`が拒否する）。
- 設計に無い項目名・文言を、類推で作らない。決められないものは、Planning Blocker（`open_questions`）に書く。
- テストが使う関数・目印は、すべて契約に載せる。契約に無いものをテストが使うと、Test Taskの`ledger.py validate`が不合格にする（案件の設定に`test_references`があるとき）。

## 既存のコードに触れる計画

- **既存の部品を使う計画**：計画の処理が、依頼文の既存の公開関数の一覧にある処理と同じなら、作り直さず、既存のものを使う計画にする（使う処理は、Dev Taskの`forbidden_changes`に「変更しない」と書くか、変更が要るなら理由つきで計画に含める）。一覧に載らない種類のコンポーネントを新しく作るときは、同じ部品が既存に無いとは確かめられていないので、その旨を`assumptions`に書く。
- **既存のファイルを変えるTask**：変える関数・部品・表示を定義しているファイルを、依頼文の既存の公開関数の一覧と「既存のコードの事実」で確かめて`allowed_scope`に挙げる。どちらにも無いもの（非公開の関数、画面の中で表示を描く部品など）は、画面名・機能名からの連想で決めず、`open_questions`に「<何>を定義しているファイル」と問いを書く（表示を描く部品が別のファイルにあると、Workerが範囲外を直せず、計画の取り直しになる）。
- **既存の関数を変える計画**：「既存のコードの事実」の呼び出し元と、その呼び出し元の設計（依頼文で渡された節）を見て、変更が呼び出し元の前提（エラーの扱い・戻り値の型・同期か非同期か）を変えないかを確かめる。前提を守る決まりを、Functional Unitの`errors`・`conditions`と、Dev Taskの`forbidden_changes`に書く（例：「<関数>の失敗は、例外として送出したままにする。<呼び出し元の設計要素>が、送出されることを前提にしている」）。呼び出し元が渡されていなければ、推測で「影響なし」とせず、`open_questions`に「<関数>の呼び出し元」と問いを書く。
- **設計の書式を既存の部品で実現する計画**（APIの呼び方・クエリ・応答の形などを、既存の共通部品に任せる）：「その部品でその書式が作れる」ことを前提として`assumptions`に書き、事実の出どころ（「既存のコードの事実」のどの項か）を添える。確かめられていなければ、`open_questions`に「<部品>で<書式>を作れるか」と問いを書く。単体テストでは部品をモックにするため、この前提は通ってしまう。結合テストへ引き継ぐ観点の材料になる（`independent-test-analysis`）。
- 問いは、設計の不足と区別できるよう、先頭に`[既存のコードの事実]`を付けて、何の事実が要るか（定義しているファイル・呼び出し元・部品の能力）を書く。すべての問いにこの印があれば、`ledger.py run-plan`が調査役に答えさせ、答えを足して計画をやり直させる。設計の不足の問いには付けない。

## 先に作った素材・デザインのコードを取り込むTask

素材の正本・デザインのコードの流用を決めた決定を`source_decisions`に持つFunctional Unit（`functional-decomposition`）は、取り込みのDev Taskにする。

- **素材の取り込み**：正本（`docs/00_ProjectInfo/04_Common/素材/`）から、詳細設計が決めた配置先へ、ファイルをそのまま写す。
  - `allowed_scope`は、配置先だけにする。配置先は素材だけのディレクトリなので、ここに限り、ディレクトリのglob（例：`<配置先>/**`）で書いてよい。
  - Checklistは「配置先のファイルが、正本と同じである（ファイルの一覧と中身が一致する）」の1項目を必ず置き、`verified_by`は、それを確かめるTest Case（`UT-*`。test-plannerが作る）にする。**`review`にしない**（`validate`はEvidenceの有無しか見ず、写し漏れ・書き換えを見つけられない）。
  - `forbidden_changes`に「素材の中身を変えない（描き直し・書き直し・圧縮・名前の付け替えをしない。決定が許したものを除く）」と書く。
  - **他のTaskの`allowed_scope`に、配置先を入れない。** 素材を直すのは正本だけで、直したら決定を改めて取り込み直す。配置先の写しを別のTaskが直すと、正本と食い違う。範囲に無いTaskが配置先を書き換えると、Write・EditはHookが拒否し、シェルでの書き換えは`ledger.py validate`の変更範囲の検査と、上の一致のTest Caseが不合格にする。
  - Checklistの文面に、写し方を書く：「正本のファイルを、シェルのコピー（`cp`）で、名前と中身を変えずに配置先へ写す」。画像などのバイナリは、Writeでは書けない。
- **デザインのコードの取り込み**：決定が挙げたファイルを、詳細設計・開発ルールのディレクトリ構成に従った置き場所へ写し、同じTaskの中で、決定が書いた使い方と開発ルールに合わせて直す。
  - `allowed_scope`は、写した先のファイルを具体的に書く。`completion_checks`に`lint`（型のある言語は`type_check`も）を入れる。写したコードは、このTaskの成果物として、ほかのコードと同じ検査・レビューを受ける。
  - 決定が挙げていないファイルを写さない。足りないときは、`open_questions`に書く。

## 実行制御情報

| 項目 | 内容 |
|---|---|
| `execution_mode` | `headless`（既定。`claude -p`でのヘッドレス実行）または`subagent`。書込みを伴うTaskは`headless`とする |
| `component` | このTaskの検証に使う、案件側の設定（`project_scope.yaml` の `test_runner.components`）の名前。変更するファイルが属するコンポーネント（バックエンド・フロントエンド等）を指定する。省略すると既定のコンポーネントになる。**1つのTaskで複数のコンポーネントにまたがる変更をしない**（検証コマンドが1つに決まらないため） |
| `allowed_scope` | このTaskが変更してよいファイル・パス（glob可）。詳細設計・開発ルールのディレクトリ構成から具体的に書く。対象をディレクトリ＋複数ファイル（例：`AppShell/AppShell.tsx`・`AppShell/NavItems.tsx`）として構成する場合、他の設計要素からはディレクトリ単位のimport（`.../AppShell`）で参照される想定なら、その解決に使うバレルファイル（`index.ts`／`index.tsx`等）も併せて列挙する。単一ファイル（`AppShell.tsx`を`components/`直下に置く）にするか、ディレクトリ＋indexにするかを曖昧にしたまま個別ファイルだけを列挙しない |
| `protected_paths` | 変更禁止のパス（既存の承認済みテスト等） |
| `forbidden_changes` | パスで表現しにくい禁止事項（公開API仕様の変更等） |
| `depends_on` | 依存する他のTask（`DEV-*`・`TST-*`） |
| `interface_contract` | **接点の契約。** テストと実装が出会う点を、Dev Taskごとに、設計から写して書く（下の「接点の契約」）。Test Taskには書かない（対になるDev Taskの契約を使う）。書かないときは項目ごと省く（空の配列は不可） |
| `completion_checks` | 自動検証の種類（`type_check`・`unit_test`・`lint`・`integration_test`・`security_scan`・`test_collection`のどれか。開発ルールの完了条件と対応させる）。Test Taskの値は`independent-test-analysis`の規則に従う。Dev Taskの`lint`・`type_check`は、`project_scope.yaml`の`task_scoped_checks`を設定したコンポーネントでは、対のTest Taskのテストファイルも対象になる |

## 進め方

1. Functional Unitごとに、必要な実装層（詳細設計書のモジュール構成：router／service／repository等）を確認する。
2. 密接に関連する変更は1つのTaskにまとめ、無関係な変更は分ける。
3. 各Taskの`allowed_scope`を、実際に変更するファイルパスで具体的に書く（ディレクトリ全体を許可範囲にしない）。
4. Checklistを、Functional Unitの`conditions`・`errors`・`security_notes`から導く。
5. 分解できない、または詳細設計の記述が不足していると分かった場合は、推測で埋めず、Planning Blocker（`open_questions`）として報告する。
