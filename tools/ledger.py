#!/usr/bin/env python
"""ledger.py — Task Ledgerを扱う薄いCLI。

状態変更・ID採番・完了検証・トレース出力だけを決定論的に行う、常駐型の実行エンジンではなく薄いCLI。

Task Ledgerの正本はここが書く `ledger/` 配下のYAMLファイルのみ。
Agent（dev-planner・dev-worker）はここを直接編集せず、
`import-plan`・`validate` を介して間接的に反映させる。

このファイルは入口だけで、中身は同じ tools/ の ledgerlib/ にある（変更の理由ごとに分けたモジュール。
層の向きは ledgerlib/__init__.py）。引数の組み立てとコマンドの振り分けは ledgerlib/cli.py の main。

サブコマンド（使う順）：
  init               ledger/ の初期化
  import-catalog     機能一覧（Featureごとの担当する設計要素・推奨の着手順）を検証してLedgerへ取り込む
  board              機能一覧に、Ledgerから作った状態を重ねて表示する（どれが完了・実装中・着手可か）。進み具合の画面（HTML）も生成する
  next               許される次の一手と、止める理由を示す（読むだけ。IDを省くと、全Featureと結合テスト計画を急ぐ順に並べる）
  wait-open          人の答えを待って止まっている所を、待ち（WAIT-*）として記録する（next は自動では開かない）
  wait-resolve       答えのコマンドが結び付けなかった待ちに、答えの参照を結び付ける（状態は変えない）
  start              機能一覧から着手するFeatureを記録する（依存先が未完了・待つ未決事項が未決なら理由が要る）
  record-elements    機能一覧の導入前に計画・実装したFeatureの、実装済みの設計要素を記録する
  import-plan        dev-planner・test-plannerの計画(YAML)を検証してLedgerへ取り込む
  run-plan           計画役（dev-planner・test-planner）をヘッドレス実行し、計画を監査・検査して、通れば取り込む
  run-test-analysis  test-decomposition-auditor（独立分析）をヘッドレス実行する
  run-adversary      plan-adversary（計画の敵対検証）を、固定の依頼文でヘッドレス実行する
  run-quality-check  implementation-quality-reviewer（実装後の品質チェック）を、パックと固定の依頼文でヘッドレス実行する
  import-quality     品質チェックの報告を検査し、指摘を台帳に登録する（Featureの状態は変えない）
  run-mutants        待ち行列（queue_mutation）の指摘ごとに、mutant-writerをヘッドレス実行して変異（mutant）を作る
  apply-mutants      待ち行列の変異を、隔離した作業ツリーに直列で当ててテストを流し、結果を記録する
  resolve-mutant     テストを通り抜けた変異を、等価と裁定する（ユーザーだけ）
  run-review         feature-reviewerを、ツールが作ったレビューパックと固定の依頼文でヘッドレス実行する
  unit-spec          単体テスト仕様書（Featureごと）を生成する
  brief              計画の承認の場で示す、1ページの「判断してほしいこと」を生成する（読み取りだけ）
  propagate-pack     承認された決定1件から、直すべき文書の候補を洗い出す（読み取りだけ）
  propagate-run      承認された決定1件のパックを作り、decision-propagatorをヘッドレス実行して修正案を作る（文書は書かない）
  propagate-apply    書き手の修正案を検査し、全部通ったときだけ文書に当てる
  check-doc-versions 手書きの版上げの検査（読み取りだけ。コミットの前に。変わった文書の版・日付・変更履歴の一致）
  gaps               計画に対応が無い決定（[gap]）がある Feature と、足す先を知らせる（読み取りだけ）
  checklist          実装チェックリスト（Dev Task×確認項目×TDDの4段）を生成する
  plan-gate          仕様書・チェックリストに対する人の判断を記録する（承認でTaskを実行できる）
  run                Taskを `claude -p --agent <dev-worker|tester>` でヘッドレス実行する
  cancel             方針変更・スコープ外化等でTaskを中止する（blocked・ready・failedに限る）
  reopen-test-task   完了済みのTest Taskを、計画を取り直さずfailedへ開き直す（テストコードだけの不備の直し。仕分けが済んだ失敗に限る）
  validate           Workerの完了報告を検証し、Evidence登録・Task状態を更新する
                     （Test Taskは実装前の失敗、Dev Taskは実装後の成功を確認する）
  check-report       報告・計画のYAMLを、取り込む前にSchemaで検査する（読むだけ。エージェントが書いた直後に確かめる）
  symbols            公開要素の一覧を、案件の変換器（symbol_index）で作る（計画の依頼文に渡す）
  check-adapters     言語に対応する変換器が、コンポーネントごとに用意されているかを確かめる（はじめの確認）
  adapter-test       変換器が規約を満たすかを、案件の正解データで確かめる
  run-test-code-review     test-code-adversaryで、失敗確認の済んだテストコード（Test Task）を攻撃させる
  import-test-code-review  テストコードの敵対レビューの報告を検査し、指摘を台帳に登録する
  record-gate        メインセッション・人が行ったゲート確認の結果をEvidenceとして登録する
  stale / trace      Evidenceの陳腐化検出 / 要件〜Evidenceの対応確認
  import-review      feature-reviewerの報告を取り込む
  report             Featureの提出物（実装チェックリストの結果・単体テスト結果等）を生成する
  human-gate         提出物に対する人の判断を記録する
  handover           全Featureの結合テストへ引き継ぐ観点と、旧い手順で完了したFeatureを一覧にする
  legacy             旧い手順の版で閉じたFeatureの扱い（受入／後付け検証）を記録する
  show               Feature/Task等の現在の状態を表示する
"""
from __future__ import annotations

import sys
from pathlib import Path

# 分けたモジュール（tools/ledgerlib/）。このファイルと同じ tools/ の ledgerlib を読み込む。
# 別の場所の ledgerlib（テストが同じプロセスで読み込んだ複製など）を使うと、別の台帳を読み書きするため、止める。
_TOOLS_DIR = Path(__file__).resolve().parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))
import ledgerlib  # noqa: E402

if Path(ledgerlib.__file__).resolve().parent.parent != _TOOLS_DIR:
    raise ImportError(f"別の場所の ledgerlib が読み込まれています（{ledgerlib.__file__}）。"
                      f"このファイル（{__file__}）と同じ tools/ の ledgerlib を使う必要があります")

from ledgerlib.cli import main  # noqa: E402

if __name__ == "__main__":
    # 開発の記録の送信を、ヘッドレスの起動の終了時の呼び出し口に登録する（台帳のコードは送信の道具を知らない）。
    # 接続文字列が登録されていなければ、何も送らない
    import telemetry_run_end
    telemetry_run_end.register()
    main()
