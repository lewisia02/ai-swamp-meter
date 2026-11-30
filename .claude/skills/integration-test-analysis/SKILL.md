---
name: integration-test-analysis
description: 結合テスト計画（INT-*）を作る手順。上から下への独立分析（integration-analyst）、Featureから引き継いだ観点・連携の地図との照合と計画（integration-planner）、`ledger.py import-plan`へ渡す形を扱う。
when_to_use: integration-analyst・integration-plannerが結合テスト計画を作るときに使う。単体では起動しない。
allowed-tools: Read, Grep, Glob
user-invocable: false
---

# integration-test-analysis — 結合テスト計画の独立分析・照合・計画

## 目的

機能間の連携を、漏れなく確かめる結合テスト計画を作る。Featureごとの計画から結合テストへ送られた観点（下から積み上げたもの）だけでは、機能の間のつながり全体を押さえたかを判定できない。そこで、元の要求と連携の地図から上から下へ独立に分析し（Stage 1）、積み上げた観点と照合して（Stage 2）、計画にする（Stage 3）。

## 固定の語彙（この表の値だけを使う。類義語・省略形・日本語訳にしない）

| 項目 | 値 |
|---|---|
| 結合テストの種類 `integration_kind` | `contract`（単体でモックした相手と実物の一致）／`seam`（機能間のつなぎ目。連携の地図の組）／`real`（1つの機能を実物（実DB・別プロセス・実時間・実ネットワーク）と組み合わせた挙動） |
| 確かめ方 `verification_method` | `automated`（テストコード）／`browser_automation`（ブラウザの自動テスト）／`browser_agent`（エージェントによるブラウザ操作）／`user_check`（ユーザーが確かめて記録する） |
| テストレベル `test_level` | `integration`（IT-*）／`system`（ST-*。業務シナリオ） |
| 適用 `applicability` | `applicable`／`not_applicable`／`deferred` |
| 適用しない理由の種類 `applicability_reason_type` | `holds_without_implementation`／`covered_elsewhere`／`removed_by_decision`／`technically_infeasible` |
| 観点 `viewpoint` | 正常系／異常系／境界値／Null/Empty／型・形式／状態遷移／組み合わせ／例外／権限／セキュリティ／副作用／冪等性／並行性／時間 |
| 重要度 `risk_level` | `low`／`medium`／`high` |
| 地図の組の種類 `kind` | `data_flow`（データの書き手→読み手。導出された状態で組を作る）／`state_overlap`（同じ対象への状態変更の重なり）／`screen_api`（画面→API）／`screen_transition`（画面遷移）／`shared_component`（共通部品の利用） |
| 組の除外の理由の種類 `reason_type` | `shared_derivation`（読み手が共通の導出関数を使い、代表の組で担保済み）／`version_check`（版照合で担保済み）／`unit_tested`（単体テストで確認済み）／`cannot_co_occur`（同時に起こりえない）／`not_in_scope`（今回の範囲外） |
| 送り先 `deferred_until`（業務シナリオ） | `総合テスト工程` |

## Stage 1：上から下への分析（integration-analystが行う）

- **入力**：ユースケース・業務フロー、Acceptance Criteria、承認済みの連携の地図（`ledger/connection_map.yaml`）、機能一覧（`ledger/catalog.yaml`）。Featureから引き継いだ観点（IT-*・ST-*）・実装コードは読まない（Hookで強制）。
- **やること**
  1. 地図の、除外されていない組ごとに、「書き手・呼び出し元の変化が、読み手・呼び出し先にどう表れるべきか」を、要件・ACから書く。1つの組に、確かめるべきことが複数あれば分けて書く（例：状態が変わる・変わらない、権限で拒否される、同時に起きたときに片方だけ成功する）。
  2. ユースケースごとに、複数の機能を通した業務の流れ（業務シナリオ）を書く。流れに必要な設計要素（機能一覧のID）を挙げる。
  3. 要件から見て必要なのに地図に無いつながり、地図にあるのに要件から見て意味の無い組に気づいたら、`map_observations` に書く（自分で組を作らない）。
- **出力**（応答の最後にYAMLのコードブロックで）：

```yaml
connection_checks:
  - link: LNK-XXX
    check: <何を確かめるか（要件・ACの言葉で）>
    expected: <期待結果>
    viewpoint: <固定の語彙>
    risk_level: <固定の語彙>
    sources: [REQ-XXX, AC-XXX]
scenarios:
  - title: <業務シナリオの名前>
    flow: <手順>
    expected: <期待結果>
    elements: [SCR-XXX, API-XXX]
    sources: [UC-XXX, AC-XXX]
map_observations:
  - <地図への気づき>
```

## Stage 2：照合（integration-plannerが行う）

- **入力**：Stage 1の出力、Featureから引き継いだ観点（`ledger/test_cases/` の IT-*・ST-* のうち、Featureの計画で `applicability: deferred` になっているもの。一覧は依頼文に添付される）、連携の地図、機能一覧、プロジェクト定義書の「1.9」。
- **照合のしかた**
  1. **地図の組ごと**に、Stage 1の `connection_checks` と、引き継いだ観点のうちその組に当たるものを並べる。どちらにも無い組は、確かめるITを新しく作るか、地図の改訂案で除外の理由を書く。
  2. **引き継いだ観点ごと**に、次のどれかに決める。決めずに残さない（`plan-gate` が承認を拒否する）。
     - 取り込む：新しいID（`IT-*`）で作り、元のIDを `origin_test_case_id` に書く。元のITは書き換えない。
     - 同じ型の観点をまとめる：代表の1件を元のIDつきで取り込み（パラメータ化した1本のテスト）、残りは元のIDを持つ `not_applicable`（`applicability_reason_type: covered_elsewhere`、理由に代表のITのIDを書く）で記録する。
     - 取り込まない：元のIDを持つ `not_applicable`（理由の種類つき）か `deferred`（送り先と理由）で記録する。本番の環境でしか確かめられないものは、`deferred` にし、理由に「未検証のまま受け入れる候補」と書く（受け入れるかは人が決める）。
  3. **業務シナリオ**：プロジェクト定義書の「1.9」で総合テストを実施する案件では、`applicability: deferred`、`deferred_until: 総合テスト工程` にする（結合テストの締めの対象にしない）。実施しない案件では `applicable` にする。
  4. 引き継いだ観点のうち、業務シナリオの性格のもの（複数の機能を通した業務の流れ）は、ST-*として取り込む。

## Stage 3：計画（integration-plannerが行う）

- **束（Functional Unit）**：地図の組の種類や対象のまとまりごとに束ねる（例：データの書き手→読み手、状態変更の重なり、画面→API・画面遷移、共通部品、実物との結合、業務シナリオ）。IDは `FU-INT-NNN-NN`。要件（`source_requirements`）か決定（`source_decisions`）に結び付ける。
- **各Test Case**（`IT-*`・`ST-*`）に次を書く。
  - `integration_kind`（ITのみ）、`viewpoint`、`risk_level`、`generation_reason`、`condition`（確認内容）、`expected_result`（期待結果）、`verification_method`
  - `requires_elements`（実行に必要な設計要素。無ければ `[]`）、`requires_env`（必要な環境の能力 `ENV-*`。無ければ `[]`）、必要なら `requires_decisions`（`TBD-*`・`DEC-*`）
  - `seam` のITには `connection_refs`（確かめる地図の組）
  - 引き継いだ観点から作ったものには `origin_test_case_id`
  - 同時実行・時刻の境目を確かめるものは、繰り返す回数と合否の基準を `condition` に書く
  - 何を本物にし、何をスタブにするかを `condition` に書く（本物にすると決めた相手をモックにすると、つなぎ目を確かめなくなる）
  - `verification_method` は、下の「確かめ方の選び方」に従って決める
  - **`expected_result` に画面の表示（画面に出る・一覧に載る・履歴に残る・ある表示が出ない）を書くときは、その画面の設計（表示項目・既定の絞り込み・既定の並び・状態ごとの表示）と、決定（未決事項・意思決定管理表で「表示しない」等と決めたもの）を読んで、期待が設計に載っているかを確かめる。** 設計の置き場所は `docs/README.md` に従う。載っていない表示を期待に書くと、実行して初めて食い違いが分かり、期待の直し（決定と計画の再承認）か製品の修正になる。例：一覧の既定の絞り込みが一部の状態だけを出す画面に、「その一覧に出る」と書く／履歴の列に無い区分を「履歴で分かる」と書く。設計が決めていない、または設計と期待のどちらが正しいか分からないときは、推測で書かず `open_questions` に書く
- **確かめ方の選び方**（画面を通すIT）：

  | 確かめたいこと | 両方を許可 | 画面の自動テストを許可しない | エージェントの操作を許可しない | 両方を許可しない |
  |---|---|---|---|---|
  | 操作と期待結果が決まっている（表示・入力・遷移・APIとのつながり） | `browser_automation` | `browser_agent` | `browser_automation` | `user_check` |
  | 目で見て判断する（見た目・印刷・文言の自然さ） | `browser_agent` | `browser_agent` | `user_check` | `user_check` |

  - 許可は、プロジェクト定義書の「1.9」の「画面の自動検査」の表に従う。表の項目「Playwright等による画面の自動テスト」が上の表の「画面の自動テスト」、「エージェントによる実ブラウザの操作（Claude in Chrome等）」が「エージェントの操作」に当たり、値は「許可する」か「許可しない」。表が無ければ（古いフォームで作った定義書）、画面を確かめる道具を決めた決定（意思決定管理表）に従う。どちらにも無い、または値が「未定」なら、推測で決めず `open_questions` に書く。
  - 画面を通さないIT（API・DB・別プロセスのつながり）は `automated`。
  - 自動テストで通せない準備や操作（ブラウザ上のログインの1往復など、環境構築・実行手順が画面の自動テストで扱わないと書いているもの）を含むITは、操作と期待結果が決まっていても `browser_agent` にする。
  - 業務シナリオ（ST-*）は、確かめ方にかかわらず手で確かめるものとして扱われる（`record-check` で記録する。Test Taskの `verified_by` には入れられない）。
- **デザインとの一致**（見た目の正本を決めた決定が、未決事項・意思決定管理表にあるときだけ）：画面設計がデザインを参照している画面（`SCR-*`）ごとに、できた画面がデザインと一致するかを確かめるITを作る。Featureの計画から引き継いだ観点（デザインとの一致の `IT-*`）があれば、それを取り込む（`origin_test_case_id`）。引き継ぎが無い画面にも作る。同じ共通部品だけで作る画面は、1件にまとめてよい（まとめた画面を `condition` に挙げる）。
  - `integration_kind: real`（実際のブラウザで描いた画面を見る）、`viewpoint: 正常系`、`requires_elements` にその画面の設計要素、`requires_decisions` に見た目の決定。
  - `condition` に、比べるデザインのファイル（`docs/00_ProjectInfo/04_Common/画面デザイン/` の下）と、決定が決めた合わせる範囲（配色・書体・余白・部品の形など）を書く。`expected_result` は、その範囲で一致すること。**表示項目・並び・遷移は、ここで比べない**（画面設計が正本で、ほかのITが確かめる。デザインと画面設計が食い違う点は、基本設計の決定に従う）。
  - `verification_method` は、上の表の「目で見て判断する」の行に従う（`browser_agent` か `user_check`）。動きのある表示（演出など）は、`condition` に見る点を書く。
  - 製品に載せた素材が画面に出ること（どの画面にどの素材が出るか）は、画面の表示としてほかのITで確かめる。素材の中身が正本と同じことは、Featureの単体テストが確かめているので、ここで比べ直さない。
- **環境の能力**（`environments`）：テストが使う環境（テスト用のデータベース、外部連携のスタブ、認証のモック等）を `ENV-*` として定義し、用意の手順の参照先（`setup_ref`。環境構築・実行手順の節の見出し名）を書く。
- **Test Task**：`TST-INT-NNN-NN`。`test_mode: retrofit`、`completion_checks` に `integration_test`・`lint`・`type_check`（後付けなので、型が解決する。コンポーネントの `project_scope.yaml` の `retrofit_static_checks` が必須の検査を決め、足りない計画は `import-plan` が拒否する）、`allowed_scope` は結合テストのコードの置き場所（`project_scope.yaml` の `integration_test` のコマンドが対象にするパス）に限る。確かめ方が `automated`・`browser_automation` のITだけを、Checklistの `verified_by` に入れる（`browser_agent`・`user_check` のITと業務シナリオは、どのTaskにも入れず、`ledger.py record-check` で記録する。`verified_by` に入れると `import-plan` が拒否する）。**`browser_automation` のITは、`automated` のITと同じTaskに入れない**：Taskの `component` が実行する検査を決めるため、`component` を画面の自動テストのコンポーネント（`project_scope.yaml` の `test_runner.components` のうち、画面の自動テストを `integration_test` に持つもの）にし、`allowed_scope` をそのテストコードの置き場所にする。前提の揃い方が違うものは、別のTaskに分ける（揃ったものから着手できるように）。

## 出力（`ledger.py import-plan`へ渡す形。Stage 3完了後）

```yaml
feature_id: INT-XXX
feature_title: 結合テスト計画
source_requirements: [REQ-XXX]
environments:
  - {id: ENV-XXX, title: <用意するもの>, setup_ref: <環境構築・実行手順の節の見出し名>}
functional_units:
  - {id: FU-INT-XXX-01, feature_id: INT-XXX, name: <束の名前>, objective: <何を確かめる束か>, source_requirements: [REQ-XXX]}
test_cases:
  - id: IT-XXX
    functional_unit_id: FU-INT-XXX-01
    test_level: integration
    integration_kind: seam
    viewpoint: 副作用
    applicability: applicable
    risk_level: medium
    generation_reason: <なぜこのテストか>
    condition: <確認内容。本物・スタブの別、繰り返す回数を含む>
    expected_result: <期待結果>
    verification_method: automated
    requires_elements: [API-XXX, BAT-XXX]
    requires_env: [ENV-XXX]
    connection_refs: [LNK-XXX]
    origin_test_case_id: IT-XXX
test_tasks:
  - id: TST-INT-XXX-01
    feature_id: INT-XXX
    title: <何を書くか>
    objective: <目的>
    status: draft
    execution_mode: headless
    test_mode: retrofit
    component: <省略すると既定のコンポーネント。browser_automation のITを確かめるTaskは、画面の自動テストのコンポーネント>
    completion_checks: [integration_test, lint, type_check]
    allowed_scope: [<結合テストのコードの置き場所>]
    checklist:
      - {id: TST-INT-XXX-01-C01, description: <確かめること>, required: true, verified_by: [IT-XXX]}
open_questions: []
assumptions: []
```

連携の地図の改訂案（除外の理由を足す・組を足す）は、`ledger/connection_map.yaml` と同じ形で、別のYAMLのコードブロックに書く。`import-map` は地図の全体を差し替えるため、取り込むのは変えない組も含めた全体にする（変える組だけを渡すと、ほかの組が消える）。改訂案では、変えた組のIDを冒頭に挙げる。組を消す（設計を変えて、つなぎ目が無くなった）ときは、消す組のIDと理由も冒頭に挙げる（`import-map` は、消える組を `--remove` に過不足なく挙げたときだけ取り込む）。地図の改訂は人が承認して `ledger.py import-map` で取り込む。

## 確認

- 除外されていない地図の組すべてに、`seam` のITの `connection_refs` があるか、改訂案で除外の理由を書いたか（`plan-gate` が「テストが無いつなぎ目」として拒否する）。
- 引き継いだ観点すべてに、取り込み先（`origin_test_case_id`）か、元のIDを持つ取り込まない記録があるか（`plan-gate` が「取り込み漏れ」として拒否する）。
- 固定の語彙の表に無い値を書いていないか（`import-plan` がSchemaで拒否する）。
- 画面を通すITの `verification_method` が「確かめ方の選び方」の表と許可に合っているか。`browser_automation` のITを入れたTaskの `component` が、画面の自動テストのコンポーネントか。
- 業務シナリオの `applicability` が、プロジェクト定義書の「1.9」（総合テストの有無）と合っているか。
- 画面の表示を期待に書いたIT・業務シナリオすべてについて、その表示が画面の設計（表示項目・既定の絞り込み）と決定に載っていることを確かめたか。
