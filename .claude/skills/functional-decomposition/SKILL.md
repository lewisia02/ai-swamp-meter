---
name: functional-decomposition
description: Featureを、検証できる最小単位（Functional Unit）へ分解する手順。dev-plannerが参照する。
when_to_use: dev-plannerがFeature（FUNC-*）の計画を作るときに使う。単体では起動しない。
allowed-tools: Read, Grep, Glob
user-invocable: false
---

# functional-decomposition — Featureの機能分解

## 目的

Featureを直接実装Task（Dev Task）へ落とさず、まずFunctional Unit（検証できる最小単位）を作る。これにより、実装計画とテスト計画が共通の中間表現を持ち、後工程（test-planner）が独立に分解した結果と照合できるようになる。

## 分解の考え方

- **「最小単位まで分解する」とは、コードの一行や操作一つまで分けることではない。** Functional Unitは「振る舞いを検証できる最小単位」である。Taskの粒度（「独立して実行できる最小作業単位」）とは別物であり、混同しない（task-planning Skillが扱う）。
- Featureが複数の主要な振る舞いを持つ場合、振る舞いごとにFunctional Unitを分ける。
- 分解できない場合（元のRequirement・Acceptance Criteriaが曖昧・不足している場合）は、**推測で埋めず、Planning Blockerとして報告する。**
- **依頼文の「実装する設計要素」（`TBL-*`・`API-*`・`MOD-*`等。種類は案件の画面・外部I_F一覧の冒頭で決まる）は、すべて`design_elements`に挙げ、いずれかのFunctional Unitで実装する。**「手を加える既存の設計要素（extends）」も、この計画で足す作業を行うものは`design_elements`に挙げる**（挙げないと、Featureを閉じても足す作業が済んだと記録されず、その要素を待つ結合テストが待ち続ける。`extends`だけを持つFeatureでも同じ）。「利用する設計要素」は他のFeatureが実装するものであり、`design_elements`に入れず、作り直さない。** 計画に含められない要素があれば、その理由を`open_questions`に書く（黙って落とすと、そのFeatureを閉じられない）。
- **Planning Blockerの解決として新しいID（`API-XXX`等）の新設を提案する場合、その番号が既存のどの成果物でも未使用であることを、候補番号自体で検索して確認する。** 「次の空き番号のはず」という推測では、既に他の設計要素（別Featureの`API-XXX`等）が使用済みの番号と衝突することがある。
- **共通部分（`MOD-*`）だけを実装するFunctional Unitは、特定のRequirementに属さない。** 業務のRequirementへ無理に紐づけない（内容的に無関係なREQへ形だけ合わせると、後工程の独立分析で「元のRequirementに対応が無い」と誤って指摘され続ける）。かわりに、その実装契約を定めたDEC-*（詳細設計書がMOD-*を採番したときの根拠）へ`source_decisions`で紐づける。
- **呼び出し口・処理・外部I/Fにあたる設計要素（`API-*`・`BAT-*`・`IF-*`、構成によっては`WRK-*`・`CMD-*`・`LIB-*`等）に関わるFunctional Unitは、詳細設計相当のwireレベルの契約（メソッド・パス・クエリパラメータ名・応答フィールド名・状態値の表現等）が上位資料に含まれているかを、この時点で確認する。** 業務レベルの記述（Requirement・Acceptance Criteria）だけでは、この契約は決まらない。含まれていない場合は、Functional Unit自体は業務レベルで作ってよいが、対応するDev Task・Test Taskへ進める前に確定させるべき事項として**必ずPlanning Blockerに挙げる**。ここで見送ると、実装・テストコード化の段階（Dev Worker・Tester）まで気づかれずに進み、そこで初めて止まる（手戻りの原因）。**バッチ・外部連携・定期処理の場合は、次も資料にあるかを確かめる：公開関数の名前・引数・戻り値、失敗した日（処理）の終了コード、同じ日の再実行の扱い、記録・ログに出してはならない値、基準日・時刻のタイムゾーン、設定（環境変数・設定ファイル）を誰が読み込むか、外部へ送る内容の書式。** 無ければ、計画の取り込みの前に決めるため、Planning Blockerに挙げる。

## Functional Unitの必須項目

| 項目 | 内容 |
|---|---|
| `id` | `FU-<feature連番3桁>` または `FU-<feature連番3桁>-<枝番2桁>`（`tools/ledger_rules.yaml`参照） |
| `feature_id` | 対象Feature（`FUNC-*`） |
| `name` | 短い名前 |
| `objective` | この機能要素が何を判定・実現するか、一文で |
| `inputs` | 入力 |
| `preconditions` | 前提条件 |
| `behaviors` | 主要な振る舞い（1つに絞る） |
| `outputs` | 出力 |
| `conditions` | 分岐条件（正常・異常等） |
| `errors` | エラー条件 |
| `side_effects` | 副作用（DB更新・通知等）。無ければ空配列 |
| `security_notes` | セキュリティ上の注意点（認可条件等） |
| `depends_on` | 依存する他のFunctional Unit |
| `source_requirements` | 上位のRequirement（`REQ-*`）。業務の振る舞いを表すFunctional Unitは必須 |
| `source_decisions` | 実装契約を定めたDEC-*。共通部分（`MOD-*`）等、業務のRequirementに属さないFunctional Unitはこちらだけを使う。業務のFunctional Unitも、Featureの着手以降に決まった決定を実装する場合は`source_requirements`と併せて書く。本文が(1)(2)…の項目に分かれた決定は`DEC-XXX(1)`のように項目ごとに書く |
| `acceptance_criteria` | 対応するAcceptance Criteria（`AC-*`） |

**`source_requirements`・`source_decisions`のどちらか一方は必須。両方空のFunctional Unitは作らない。**

**Featureの着手以降に決まった、Featureに関係する決定（依頼文で本文が渡される）は、それを実装するFunctional Unitの`source_decisions`に必ず入れ、決定の内容を`behaviors`・`conditions`・`errors`にも反映する。** 本文が(1)(2)…の項目に分かれた決定は、項目ごとに`DEC-XXX(1)`・`DEC-XXX(2)`と書き、各項目をどれかのFunctional Unitに割り当てる（項目を付けない`DEC-XXX`は、項目に分かれた決定の対応に数えられない）。割り当て先が無い項目は`open_questions`に書く。`ledger.py`は、どのFunctional Unitにも無い決定（項目）を`[gap]`として計画の承認を止める。

**画面設計・詳細設計が参照している、見た目の正本・素材の正本・デザインのコードの流用を決めた決定（DEC-*）は、Featureの着手より前に決まったものでも、次のFunctional Unitの`source_decisions`に入れる。** これらは依頼文で本文が渡されないので、設計書の参照から拾う。実装の担当への依頼文には、`source_decisions`の決定の本文が載る。入れないと、デザイン・素材の置き場所が実装の担当に届かず、見た目を実装の担当が自分で決めることになる。

| 決定 | 入れるFunctional Unit |
|---|---|
| 見た目の正本 | 画面を作るFunctional Unit（`source_requirements`と併せて書く）と、画面側の共通部分（共通レイアウト等の`MOD-*`）のFunctional Unit |
| 素材の正本 | 素材を配置先へ取り込むFunctional Unit（素材ごとに作らず、まとめて1つ。`source_decisions`だけを持つ）。`behaviors`に「正本のファイルを、配置先へそのまま写す」、`outputs`に配置先を書く。素材を使う画面のFunctional Unitは、これに`depends_on`で依存させる |
| デザインのコードの流用 | 決定が挙げたファイルを取り込んで土台にするFunctional Unit（共通レイアウト等の`MOD-*`のFunctional Unitと同じでよい） |

決定が無いのに、デザインのコード・`skeleton/src/`のコードを使う計画にしない。設計書がこれらの決定を参照しているのに、決定の本文が管理表で見つからないときは、`open_questions`に書く。

## 分解品質の判定

Functional Unitは次の条件をすべて満たすこと。満たさない場合は分解をやり直す。

- 一つの主要な振る舞いを表す
- 入力と結果を説明できる
- 正常・異常の少なくとも一方を検証可能である
- 上位のRequirement・Acceptance Criteria、または（共通部分の場合）実装契約を定めたDEC-*へ紐づく
- 実装方法に過度に依存しない（「どう実装するか」はTask・詳細設計側の関心事）
- 他のUnitと責務が重複しない
- 呼び出し口・処理・外部I/Fにあたる設計要素に関わる場合、wireレベルの契約が資料にあるか確認済みである（無ければPlanning Blockerに挙げてから先へ進む）

## Functional UnitとTaskの対応

- Functional UnitとTaskは一対一である必要はない。一つのTaskが複数の密接なFunctional Unitを実装してよい（task-planning Skillが判断する）。
- 対応関係はIDで明示し、未対応と不要な重複を検出可能にする。
