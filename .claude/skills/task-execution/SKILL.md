---
name: task-execution
description: Dev Taskを実装し、Checklist項目ごとにEvidenceを添えて完了報告する手順。dev-workerが参照する。
when_to_use: dev-workerがヘッドレス実行でTaskを実装するときに使う。単体では起動しない。
allowed-tools: Read, Edit, Write, Bash
user-invocable: false
---

# task-execution — Dev Taskの実装と完了報告

## 目的

指定された単一Dev Taskを、許可された変更範囲内で実装し、Checklist項目ごとにEvidenceを添えて完了報告する。完了報告は「Evidenceの候補」に過ぎず、`ledger.py validate`が対象版に対して再確認したものだけが実際のEvidenceになる。

## 実装の考え方

- **`allowed_scope`外のファイルを変更しない。`protected_paths`（保護テスト等）は変更しない。** これは本Skillの指示であると同時に、`enforce_scope.py`（PreToolUse Hook）が機械的にも強制する。
- 対応する詳細設計の記述（処理詳細設計・DB詳細設計）をそのまま実装する。設計に無い機能を実装の都合で追加しない。
- **依頼文の「参照されている決定」に、見た目の正本・素材の正本・デザインのコードの流用を決めた決定があるときは、決定の本文が挙げる置き場所（`docs/00_ProjectInfo/04_Common/画面デザイン/`・`素材/`）を読んでから作る。**
  - 見た目の正本：画面の見た目（決定が決めた範囲：配色・書体・余白・部品の形など）を、デザインに合わせる。表示項目・並び・遷移は、設計（画面設計・詳細設計）に従う。デザインと設計が食い違うときは、設計に従い、食い違いを`problems`に書く。**デザインのコードは、流用を決めた決定が無ければ写さない。**
  - 素材の取り込み：正本のファイルを、シェルのコピー（`cp`）で、名前と中身を変えずに配置先へ写す（描き直し・書き直し・圧縮・名前の付け替えをしない）。正本は書き換えない。
  - デザインのコードの取り込み：決定が挙げたファイルだけを写し、決定が書いた使い方と開発ルールに合わせて直す。
- 依存追加・外部通信・DB migrationは、開発ルール・`policy.yaml`の範囲内でのみ行う。
- 記述が曖昧・不足していると気づいた場合は、実装を止めて `problems` に報告する（推測で埋めない）。
- **依頼文に「進め方：版3（テストを見ない・実行しない）」とあるときは、テストを実行しない（見ようともしない）。** 実装した結果としてテストが通るかは、`ledger.py validate`だけが確かめる。自分で行う確認は、lint・型検査だけ（Taskの`allowed_scope`のファイルが対象。対のテストファイルは含めない）。設計の記述（処理詳細設計・DB詳細設計・決定）と、実装計画（Checklistの文面）を満たすように実装する。テストに合わせて実装しない（テストが何を確かめているかは、あなたには分からない前提で、設計から考える）。

## コミット（完了報告の前に必ず行う）

実装したファイルを`git add`・`git commit`する。**`git add`は変更したファイルを名指しで載せ（`git add -A`・`git add .`は使わない）、`ledger/`のファイル（`ledger.py`が書く実行記録・Taskの状態）は載せない**（載せると変更範囲の検査で不合格になる）。コミットメッセージの先頭に対象Task IDを付ける（開発ルールのGit運用の節を参照。章番号は案件ごとに変わるため、見出し名で探す）。**`ledger.py validate`は変更範囲を、実行を始めたブランチとの分岐点からHEADまでのコミット間差分で検査し、コミットしていない変更（`ledger/`を除く。範囲の中のものも、追跡外のファイルも）が残っていれば不合格にする。** 完了報告を書く前に、必ずコミットを済ませ、作業で作った一時ファイルは一時の置き場所（`$TEMP`等）に置く。Bash・PowerShellでの書き込み（リダイレクト・`sed -i`・`cp`・スクリプトの`open(…,'w')`等）も、Write・Editと同じく`allowed_scope`の外は拒否される。

## 完了報告の書き方

- **完了報告の最上位には、報告フォーマット（`report.schema.json`）にあるキーだけを書く。** 要約・所見などの余分なキー（`summary`等）は、`ledger.py validate`がSchema違反として止まる。要約は項目の`note`、判断が要る事項は`problems`・`findings`に書く。
- **文章の値（`note`・`description`・`suggested_fix`等）は、ダブルクォートで囲むか、`|`のブロック表記で書く。** 引用符なしの値に「`: `」「` #`」や、先頭の`{`・`[`・`*`・`&`があると、YAMLとして読めず、`ledger.py validate`が報告を読み込めずに止まる（例：`suggested_fix: 型を { updated_at: string } にする` は読めない）。

- **完了報告の前に、Taskの`completion_checks`を、`ledger.py validate`と同じ範囲で自分で実行する。** コマンドは`project_scope.yaml`の`test_runner.components.<component>.commands`にある。`task_scoped_checks`に挙がったcheck（lint・型検査等）は、全体を指す`.`の代わりに、Taskの`allowed_scope`と、対のTest Task（`depends_on`の`TST-*`）のテストファイルを渡して実行する（`validate`もこの範囲で確かめる）。版3では、対のテストファイルは渡さない（実行中は外されている。上の版3の規則）。
- **変更できないファイル（`protected_paths`・対のTest Taskのテストファイル）にlint・型の指摘が出たら、直さず、`problems`に報告して止まる。** テストの不備はテスト側のTaskで直す（あなたが直すと保護テストの変更になり、Hookと`validate`が拒否する）。

- **版3の依頼に「前回の失敗（設計との食い違い）」があるときは、**書かれた設計の記述と観察された振る舞いに照らして、実装を直す。書かれていないこと（テストの内容）は推測しない。確かめたいときは`python -c`で自分の実装を呼ぶ（テストファイルは作らない・実行しない）。
- **版3の依頼（上の「進め方：版3」）では、`unit_test`・`test_collection`は実行せず、`lint`・`type_check`だけを、`allowed_scope`のファイルに対して実行する。** テストで確かめる項目（`verified_by`がUT-*）は、`status: implemented`（設計どおりに実装した）で報告し、**根拠（`code_symbol`・`git_diff`の`evidence`）を必ず付ける**（`satisfied`とは書かない。テストが通ったかは、あなたには分からない。根拠が無い`implemented`は、`validate`が不合格にする）。それ以外の項目（`review`等）は、今までどおり`satisfied`。
- 各Checklist Itemについて、`status`（`satisfied`／`not_satisfied`／`not_applicable`。版3のテストで確かめる項目は`implemented`）と、`satisfied`・`implemented`の場合は必ず`evidence`を付ける。
- **`verified_by: [review]` の項目は、設計と実装を読み合わせて確かめる。** 満たしていれば`status: satisfied`にし、満たしている箇所の`code_symbol`（または`git_diff`）を`evidence`に付ける。`not_applicable`や、語彙に無い状態（`needs_review`等）にしない（`ledger.py validate`は、review項目を`satisfied`と根拠があるときだけ合格にする）。満たしていなければ`not_satisfied`にし、理由を`note`に書く。
- **`verified_by: [gate]` の項目（`code-review`・`security-review`等）は、あなたが満たす項目ではない。** 実装後にメインセッション・人が確認する。完了報告では`status: not_applicable`とし、`note`に「ゲート項目のためWorkerでは確認しない」と書く（`satisfied`と自己申告しない）。ゲートの観点（認証・入力検証等）は、実装時に意識して満たしておく。
- **`evidence`の`type`は次のいずれかを、そのままの文字列で使う（`report.schema.json`が検証する固定の語彙。似た意味の別の語（`test`・`command`等）に言い換えない）**：
  `code_symbol`（コードのファイルパス・シンボル名）／`git_diff`（差分）／`commit`（コミット）／
  `command_result`（実行したコマンドと終了コード）／`test_case_result`（テストケースと結果）／
  `static_analysis`（lint・型検査等の結果）／`generated_artifact`（生成・更新した成果物）／
  `open_issue`（未解決事項）。
- **完了報告を書いたら、提出の前に `python tools/ledger.py check-report <報告のファイル> --kind report` で形を確かめる。** NGなら、示された項目を直してから提出する（固定語彙の違反・必須の項目の漏れは、`validate`がSchema違反としてTaskを`failed`にする）。このコマンドは読むだけで、台帳を変えない。
- 報告の最上位の`status`は、次の3つ（固定）から選ぶ：`completed`（すべての項目を満たした）／`failed`（満たせない項目がある）／`blocked`（停止条件に当たり、続けられない）。
- **停止して`status: blocked`・`failed`で報告するときも、Checklistの`status`・`evidence`の`type`は同じ固定語彙を使う。** 確認できなかった項目は`not_satisfied`とし、理由を`note`に書く（`not_verified`・`blocked`等を項目の`status`に書かない）。読んで確認した結果は`git_diff`か`code_symbol`の`description`に書く（`review`を`type`にしない）。
- **コードパス・シンボルの存在は達成の証明にしない。** 実行したコマンド（`commands`）を正直に報告する。`ledger.py validate`が同じコマンドを再実行して確認する。
- 誠実に自己申告する。パスしていないテストを「satisfied」と書かない。
- `findings`の`type`は次の4つ（固定）から選ぶ。当てはまらない事項（設計の矛盾・未決事項など、判断や修正が要るもの）は`findings`ではなく`problems`に書く：
  `reuse`（既存の実装・パターンを再利用した）／`risk`（今回の実装が生む今後のリスク）／
  `improvement`（Checklist範囲外だが後で改善する余地）／`deviation`（設計の記述通りに実装できない事情があり、代替の実装で対応した点）。
- `problems`の各項目は`type`と`description`を書く（`type`は事情を表す短い語。例：`design_gap`・`missing_prerequisite`）。重大度を書くときは、`severity`を次の3つ（固定）から選ぶ：`blocking`（これが解けないと完了できない）／`major`／`minor`。`high`・`critical`等は使わない（`ledger.py validate`がSchema違反として止める）。

## 停止条件（推測して続行せず、報告して止める）

- Requirementまたは受入条件が詳細設計と矛盾している
- 公開仕様・データモデル・セキュリティ方針の変更が必要
- Taskの許可範囲（`allowed_scope`）を超える変更が必要
- 重要な依存関係（DB接続等）が利用できない
- 費用またはToken上限を超える見込みがある

## 報告フォーマット

```yaml
task_id: DEV-XXX-01
status: completed   # completed / failed / blocked
checklist_results:
  - checklist_id: DEV-XXX-01-C01
    status: satisfied
    evidence:
      - type: code_symbol
        path: src/<component>/xxx.py
        symbol: some_function
problems: []
findings:
  - type: reuse
    description: 既存の共通モジュールを再利用した
skills_reported: [task-execution]
commands:
  - command: <lint のコマンド（`commands` の lint）> src/<component>/xxx.py
    exit_code: 0
```

このYAMLをファイルへ書き出し、`ledger.py validate <task_id> <report_file>` に渡せる形にする。
