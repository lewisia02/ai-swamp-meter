---
name: 05-integration-test
description: 結合テスト工程を締める。コーディング工程の中で前提が揃ったものから進めてきた結合テスト（計画・実行は integration-test-authoring）の残りを終え、今のコードで全件を再実行し、レビューと結合テスト結果の承認（Human Gate）を経て工程を終える
when_to_use: コーディング工程を終えた後（/04-coding のフェーズを終えた後）。ユーザーが明示的に起動する（自動起動しない）。
disable-model-invocation: true
allowed-tools: Read, Glob, Grep, Write, Edit, Bash
---

# /05-integration-test — 結合テスト工程（締め）

結合テストは、1つの期間ではなく、計画・実行・締めに分けて進める。計画と実行は、コーディング工程の中で前提が揃ったものから行う（`integration-test-authoring`）。本スキルは、締めだけを行う。計画・実行の手順が要るときは、`Skill` ツールで `integration-test-authoring` を読み込む。

## Step 1. 前提を確認する

- `project_state.yml` の `現フェーズ` が「結合テスト」であることを確認する。「コーディング」のままであれば `/04-coding` Step 5（フェーズを終える）が済んでいないため、先にそちらを案内して本スキルを終了する。
- `docs/00_ProjectInfo/プロジェクト定義書.md` の「1.11」から、工程が「結合テスト」の正式成果物（結合テスト仕様書・結合テスト結果）の正本パスを確認する。どちらも正本はTask Ledgerで、`ledger.py` が生成する。
- `python tools/ledger.py board`：対象の全Featureが、後から足す作業まで含めて完了していることを確認する（「完了（後から足す作業まで）」が全件）。残っていれば、コーディング工程に戻るかをユーザーに確認する。
- 結合テスト計画（`ledger/features/INT-XXX.yaml`）があり、`plan-gate` で承認済み（executing以降）であることを確認する。無ければ `integration-test-authoring` のA（計画）から行う。
- 未決事項・意思決定管理表から、期限が「結合テスト工程」の未決事項（TBD-*）を抜き出し、件数をユーザーに示す（無ければ「無し」）。
- プロジェクト定義書の「1.9」で総合テストを実施するかを確認する。実施する案件では、業務シナリオ（ST-*）は総合テストへ送られている（deferred）ことを、結合テスト仕様書の「総合テストへ送る業務シナリオ」で確かめる。

## Step 2. 残りを終える

`python tools/ledger.py it-board` で、失敗・着手できる・前提待ち・Featureから引き継いだ観点（未取り込み）・テストが無いつなぎ目を確認し、`integration-test-authoring` のB（実行）・C（失敗したとき）・A（計画の修正）で、すべてを合格か、取り込まない理由のある状態にする。

- 前提待ちが残る場合は、何を待っているか（未用意の環境・未決事項）をユーザーに示し、用意するか、計画を直して送る（`deferred`）かを決める。本番の環境でしか確かめられないものは、計画で `deferred` にし、未検証のまま受け入れることをユーザーが判断する。
- 失敗は分類して戻し先へ戻し、直した後に確かめ直す。

## Step 3. 今のコードで全件を再実行する

1. 作業ツリーをクリーンにする（製品コードの未コミットの変更があると、結果を記録しても「再実行が必要」のまま残る）。
2. `python tools/ledger.py rerun-integration`：結合テストを実行し、テストコードで確かめるIT・業務シナリオの結果を記録し直す（Taskの状態は変えない）。失敗・テスト結果に見つからないものがあればStep 2に戻る。
3. 手で確かめるもの（`record-check` で記録したもの）のうち、`it-board` が「再実行が必要」と示すものを、ユーザーと確かめ直して記録し直す。
4. 自動テストの合格したITに、感度確認の記録があることを確かめる（無ければ `integration-test-authoring` のB1の3）。

## Step 4. レビュー

**レビューの前に、実装後の品質チェックを行う**：`python tools/ledger.py run-quality-check INT-XXX` → `import-quality`（`coding-authoring` の段7aと同じ手順）。結合テスト計画の中の修正のDev Taskも、重複・似た処理と、テストの意味的な品質を確かめる。行わないと、レビュアーが「品質チェックが行われていない」を確認できなかった範囲として毎回出し、承認のときに受け入れる項目が増える。結合テスト計画には着手時刻（`selection.selected_at`）が無いため、差分の起点を `--base`（結合テスト計画を最初に取り込んだコミットの1つ前）で指定する。`run-review` も同じ。

`python tools/ledger.py run-review INT-XXX` → `import-review`（`coding-authoring` の段8と同じ手順）。レビュアー（`feature-reviewer`）は「結合テスト計画（INT-*）のとき」の観点（連携の網羅・確かめ方・感度確認・失敗の扱い・今のコードで通っているか）で確かめる。指摘への対応も `coding-authoring` と同じ。

**判定ごとの次の手**（`rework` は終端。規則の正本は `tools/ledger_rules.yaml` の `replan`。写さない）：

| `import-review` の結果 | 次の手 |
|---|---|
| `approved`（`unverified` なし） | Step 5 へ |
| `approved`（`unverified` あり） | 確かめられるものは、現物で確かめて `resolve-finding`。残るものは、Step 5 の最終承認で `--accept-unverified` として人が受け入れるか決める（推奨は出さず、確認してほしいことを示す） |
| `rework_required` | 状態は `rework`（終端）。指摘を1件ずつ現物で確かめる。**「設計との食い違い」は、設計側（要素のIDで検索し、記述をすべて）も読む。設計書どうしの食い違いなら、決定（DEC）で設計を直す**→ 計画へ戻す（`import-plan --reason-ref <DEC>`。内容を変えないときも）→ 再承認（`plan-gate`。計画に加える要素が無い決定は `--exempt-decision`）→ `run-review`（差分が大きいときは `--base` で範囲を絞る）。内容を変えない取り込みでも、この順に行う |

## Step 5. 結合テスト結果の承認（Human Gate）

1. `python tools/ledger.py retro INT-XXX` で実装後の振り返りの雛形（`docs/05_Development/03_Notes/実装後の振り返り_INT-XXX.md`）を作り、【要記入】をすべて自分の言葉で埋める（雛形の表は自動で書かれるので、書き写すだけで直さない。【要記入】が残ると `human-gate --approve` は通らない）。書くこと：結合テストで見つかった不具合とその原因（どの工程で防げたか）、仕組みの不備。
2. `python tools/ledger.py report INT-XXX`：提出物（結合テスト結果の節：実施結果・検出不具合・残課題・合否判定）をユーザーに示す。
3. ユーザーが承認を明言したら `python tools/ledger.py human-gate INT-XXX --approve --by <STK-*>`。前提（全件が今のコードで合格・感度確認・テストが無いつなぎ目と取り込み漏れが無い。同じ型の2回目の止めは `coding-authoring` の段10と同じ）は `ledger.py` が確かめる。承認すると、結合テスト結果（`docs/06_Testing/02_Integration/結合テスト結果.md`）が保存される。

## Step 6. フェーズを終える

- 期限が「結合テスト工程」の未決事項が残っていないことを確認する。残っている場合は、決めるか、期限と担当を付け直して持ち越すかをユーザーに確認する。
- 総合テストを実施する案件では、総合テストへ送る業務シナリオ（結合テスト仕様書の「総合テストへ送る業務シナリオ」）を、次の工程への引継ぎとしてユーザーに示す。
- `project_state.yml` の `現フェーズ` を「フェーズ一覧」の次の工程へ、`フェーズ状態` を「着手前」へ、`次の一手` を次の工程の着手内容へ更新する。次の工程が無ければ、`フェーズ状態` を「完了」にする。
