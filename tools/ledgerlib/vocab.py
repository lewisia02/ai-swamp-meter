"""固定の語彙・IDの形・状態の集合（実行時に変わらない定数）。"""
from __future__ import annotations

import re

# 未解決なら完了を止める重大度。critical・majorは3段階（致命的・重要・軽微）の語彙、highは4段階の旧い語彙（レビューの報告が残す）
_BLOCKING_SEVERITIES = {"critical", "high", "major"}

# TaskのIDプレフィックスごとに、`run`がheadless実行するAgentを決める。
AGENT_FOR_TASK_PREFIX = {
    "DEV": "dev-worker",
    "TST": "tester",
}

TEST_CASE_ID_RE = re.compile(r"^(UT|IT|ST)-[0-9]{3,}$")

# verified_byにこの値を持つChecklist項目は、Worker（dev-worker・tester）ではなく
# メインセッション・人が行う確認（code-review・security-review等）で満たす。
# validateはWorkerの完了報告からは判定せず、`record-gate`で登録したEvidenceを待つ。
GATE_VERIFIER = "gate"

# 計画の要素が、決定（DEC-*）を参照する項目の名前。Functional Unitはsource_decisions、Test Caseはdecision_refs。
# 決定との対応の検査（decisions_link）と、計画の差分の分類（plan_diff）が、同じ項目を見る
FU_DECISION_REF_FIELD = "source_decisions"
TEST_CASE_DECISION_REF_FIELD = "decision_refs"

# Test Task（TST-*）の進め方。test_first（既定）はテスト先行（実装前に失敗することを確認）、
# retrofitは既存の実装への後付け（通ることを確認。失敗確認はできないため、その旨をTest Caseに記録する）。
TEST_MODE_TEST_FIRST = "test_first"
TEST_MODE_RETROFIT = "retrofit"

# 結合テスト計画（INT-*）。Featureと同じ型の単位（状態遷移・ゲートは共通）だが、機能一覧の機能ではないため、
# 機能一覧・board・handover・旧い手順の扱いでは数えない。結合テストのTest Taskは既存の実装に対して通ることを
# 確かめるため後付け（retrofit）で計画する。仕様書・結果は結合テストの置き場所・文書IDで生成する。
INTEGRATION_PREFIX = "INT-"

# Test Caseのうち、ledger.pyだけが書く項目（計画の再取り込みで失わない）
_LEDGER_OWNED_TEST_CASE_FIELDS = ("preparation_status", "execution_result", "red_confirmed_revision",
                                  "verification_mode", "deferred_approver", "executed_revision",
                                  "sensitivity", "sensitivity_history", "manual_check", "failure", "failure_history")
# 失敗の分類。単体のTest Case（UT-*）は6つ、結合テスト（IT-*・ST-*）は今までの3つ（手順の版3の単体の仕分け：実装のずれ・テストのずれ・
# 契約の不足・設計の不足／矛盾・環境問題・テスト側の静的検査）。
_INTEGRATION_FAILURE_CLASSES = {"product_defect": "製品不具合", "test_defect": "テスト不良", "environment": "環境問題"}
_FAILURE_CLASSES = {**_INTEGRATION_FAILURE_CLASSES, "contract_gap": "契約の不足", "design_gap": "設計の不足・矛盾",
                    "test_static": "テスト側の静的検査"}
# 戻し先へ進む前に、別の目（fact-checker）の確認が要る仕分け：テストを実装に合わせて通す流れに戻る入口になる分類
_FAILURE_REVIEW_CLASSES = ("test_defect", "contract_gap", "design_gap")

# Taskのうち、ledger.pyだけが書く検査の記録（計画の再取り込みで失わない。計画の中身の指紋にも入れない）。
# import-planで上書きしてよいTaskの状態は、ledger_rules.yamlのtask_states.replan.fromが正本
_LEDGER_OWNED_TASK_FIELDS = ("contract_check", "test_side_check", "reopen_history", "test_code_review")

# 共通部品は、文書フレームワークの「共通部分」（MOD-*）だけ。外部連携（IF-*）はそれを実装するFeatureの設計要素として扱う
_COMMON_ELEMENT_PREFIXES = ("MOD-",)

# 進み具合の段（coding-authoring の段0〜10をまとめたもの。計画づくり＝1〜3、計画の点検＝3a・3b、品質の確認＝7〜7b など）。
# 次の一手の判定（domain/next_move.py）・進み具合の画面・段の出入りの記録が、同じ名前を使う（ここが正本）
STAGES = ["着手", "計画づくり", "計画の点検（AI）", "計画の承認", "テストを書く", "実装", "品質の確認", "レビュー", "人の最終承認", "完了"]
IT_STAGES = ["計画が無い", "計画の改訂が要る", "計画の承認", "実行", "締め", "人の最終承認", "完了"]
# 段の出入りのイベント（ledger/events/EVT-*.yaml）。種類は、6b では2つだけ（6c が増やせる形）。stage_set は、段の名前がどちらの語彙か
# （「計画の承認」「人の最終承認」「完了」は2つの語彙に重なるため、名前だけでは決まらない）。イベントは台帳の状態から計算した段の
# 派生の記録で、正本ではない。読み戻して判定に使わない（tests/test_stage_events.py）
STAGE_EVENT_TYPES = ("stage_exited", "stage_entered")
# cycle（1 Task を回すコマンド）のイベント。一手を1つでも進めた cycle が、終わりに1件だけ書く（開始の時刻・進めた一手・止まる理由・
# 終了コード・待ちの ID）。開始の時点で書くと作業ツリーが汚れて run が始まらないので、開始と停止を1件にまとめた
CYCLE_EVENT_TYPES = ("cycle_stopped",)
# loop（Feature 1つの段5〜6 を cycle で回す）のイベント。cycle と同じく、終わりに1件だけ書く（6d）
LOOP_EVENT_TYPES = ("loop_stopped",)
# ループの外の一手：loop の受け持ちの段の Feature に、`next` の許される一手の外の書き込みのコマンドが打たれたとき、1件書く
OFF_LOOP_EVENT_TYPES = ("off_loop_move",)
EVENT_TYPES = STAGE_EVENT_TYPES + CYCLE_EVENT_TYPES + LOOP_EVENT_TYPES + OFF_LOOP_EVENT_TYPES
STAGE_SETS = {"feature": STAGES, "integration": IT_STAGES}
# 承認の前に片付けることを、1つずつ並べる段（それより前の段では件数の1行にたたむ。まだ先の承認の項目で、今の作業を埋もれさせない）
APPROVAL_STAGES = frozenset({"計画の承認", "締め", "人の最終承認"})
# 次の一手の種類：decide＝あなたの判断、blocked＝止まっている、running＝AI が実行中、command＝コマンドで進む、startable＝着手できる、
# idle＝未着手（依存先を待つ）・前提を待つ、done＝完了
MOVE_KINDS = ("blocked", "decide", "running", "command", "startable", "idle", "done")
# 工程全体の「次にやること」で、急ぐ順（止まっている → 判断 → 実行中 → コマンド → 着手できる）
URGENCY = {"blocked": 0, "decide": 1, "running": 2, "command": 3, "startable": 4}
# 止める理由（種類が blocked・decide の次の一手に付く）。コード → 表示名。判定は domain/next_move.py
STOP_REASONS = {
    "task_failed": "Task が不合格",
    "quality_findings_open": "品質チェックの重要な指摘が未解決",
    "design_elements_unrecorded": "実装した設計要素の記録が無い",
    "design_elements_uncovered": "担当の設計要素が未実装のまま閉じた",
    "plan_findings_untriaged": "AI の点検の指摘が仕分けられていない",
    "plan_findings_blocking": "計画の重要な指摘が未解決",
    "plan_approval": "計画の承認待ち",
    "final_approval": "人の最終承認待ち",
    "it_failed": "結合テストの失敗・不合格の Task",
    "it_closing": "結合テストの締め待ち",
    "it_env_schedule": "環境をいつ用意するか決める",
}

# 修正・指摘の型の発生の種類（語彙の正本は pattern.schema.json。tests/test_patterns.py が一致を確かめる）
OCCURRENCE_KINDS = ("fix", "finding", "design_gap")
OCCURRENCE_FINDING = "finding"
# 同種の洗い出しの候補の結果・恒久策の種類・反応の結果（語彙の正本は同じ Schema。同じテストが一致を確かめる）
SWEEP_OUTCOMES = ("included", "left", "not_applicable")
SWEEP_LEFT = "left"
PERMANENT_FIX_KINDS = ("check", "shared_code", "planner_fact")
REACTION_RESULTS = ("reacted", "did_not_react")
REACTION_REACTED = "reacted"

# 待ち（ledger/waits/WAIT-*.yaml）の種類。「答えを記録するコマンド」で決まる。answers は、そのサブコマンド名（承認系の確認の層は
# .claude/settings.json の ask と .claude/hooks/policy.yaml の human_decision_commands で、別の一覧を作らない。
# 突き合わせは tests/test_wait_ledger.py）。hold＝stop：1件ずつ読んで答える／batch：同じ種類の事実の確認で、1ページに並べてよい
# （並べるだけ。まとめての選択はさせない）。design_gap の答えはコマンドでなく、未決事項・意思決定管理表の TBD・DEC への参照
WAIT_KINDS = {
    "plan_approval": {"label": "計画の承認", "answers": ("plan-gate",), "hold": "stop"},
    "final_approval": {"label": "人の最終承認", "answers": ("human-gate",), "hold": "stop"},
    "legacy_decision": {"label": "旧い手順で閉じた機能の扱い", "answers": ("legacy",), "hold": "stop"},
    "review_override": {"label": "レビューの周回の上限を超える", "hold": "stop",
                        "answers": ("run-adversary", "run-quality-check", "run-review", "run-test-code-review", "run-failure-review")},
    "task_cancel": {"label": "Task の中止（試行の上限・方針の変更）", "answers": ("cancel",), "hold": "stop"},
    "accept_major": {"label": "重要な指摘を受け入れる", "answers": ("record-gate",), "hold": "stop"},
    "failure_final": {"label": "失敗の仕分けの最終判断", "answers": ("record-failure",), "hold": "stop"},
    "design_gap": {"label": "設計の穴（TBD の登録）", "answers": (), "hold": "stop"},
    "env_ready": {"label": "環境の用意", "answers": ("env-ready",), "hold": "batch"},
    "manual_check": {"label": "手で確かめる結果の記録", "answers": ("record-check",), "hold": "batch"},
    "loop_limit": {"label": "止め時（累計の上限）を超えて続けるか", "answers": ("cycle",), "hold": "stop"},
    # 答えは、新しい上限（--until・--max-cost・--by）つきの次の loop の起動（6d の D3 (e)）
    "loop_budget": {"label": "ループ全体の上限を越えて続けるか", "answers": ("loop",), "hold": "stop"},
}
WAIT_HOLDS = ("stop", "batch")
# 待ちの対象の種類（ENTITY_DIRS のキー）。design_gap の対象は decision（TBD・DEC の ID。台帳の実体ではない）
WAIT_TARGET_KINDS = ("feature", "task", "test_case", "environment", "review_finding", "decision")
# 待ちの種類ごとに、開けられる対象の種類。答えのコマンドが待ちを探す対象（domain/waits.py の answer_rule）と同じ
# （tests/test_wait_ledger.py が突き合わせる）。対象が違う待ちは、答えのコマンドが結び付けず、開いたまま残る
WAIT_KIND_TARGETS = {
    "plan_approval": ("feature",), "final_approval": ("feature",), "legacy_decision": ("feature",),
    "review_override": ("feature", "task", "test_case"), "task_cancel": ("task",), "accept_major": ("task",),
    "failure_final": ("test_case",), "design_gap": ("decision",), "env_ready": ("environment",), "manual_check": ("test_case",),
    "loop_limit": ("task",), "loop_budget": ("feature",),
}
# 人を支えた方法（人かメインが付ける）
WAIT_SUPPORTS = ("explanation", "investigation", "document_guide", "none")
# 止める理由のコード（STOP_REASONS）のうち、待ちの種類に対応するもの。`wait-open --from-next` が使う。対象が機能（Feature）か結合テスト計画で、
# 答えのコマンド（plan-gate・human-gate）が、その ID を対象に待ちを探すものだけ。it_env_schedule（環境の用意）は、答えのコマンド
# （env-ready）の対象が環境（ENV-*）で、機能を対象にした待ちには結び付かないので入れない（環境ごとに `wait-open ENV-* --kind env_ready`）
STOP_TO_WAIT_KIND = {"plan_approval": "plan_approval", "final_approval": "final_approval"}

# cycle（1 Task の段5〜6 を回すコマンド）の終了コードの区分 → 値。人の判断の番（human_wait。待ちを開く）と、コードがまだ受け持たない
# 段の番（main_turn。メインが今の手順で作業する）を分ける（混ぜて数えると、伴走から無人へ移る目安が測れない）
CYCLE_EXIT_CODES = {"done": 0, "error": 1, "human_wait": 10, "main_turn": 20, "limit": 30, "precondition": 40, "locked": 50}
# cycle が止まる理由のコード → (表示名, 終了コードの区分)。判定は domain の cycle（6c の順2）
CYCLE_STOP_REASONS = {
    "precondition": ("前提が満たされない（主ブランチ・作業ツリー・環境）", "precondition"),
    "stop_file": ("止める目印のファイルがある", "precondition"),
    "retrofit_manual": ("後付けの Test Task は手で回す", "precondition"),
    "blocked_by_dependency": ("依存の Task が完了していない", "precondition"),
    "locked": ("この作業コピーで cycle が動いている", "locked"),
    "rebase_needed": ("Task の枝に独自のコミットがあり、載せ直しが要る", "main_turn"),
    "report_shape": ("完了報告の形の誤り", "main_turn"),
    "task_failed": ("Task が不合格（失敗の仕分けはメインの番）", "main_turn"),
    "gate_pending": ("ゲートの項目が残る", "main_turn"),
    "test_side_pending": ("テスト側の直し待ち", "main_turn"),
    "merge_conflict": ("マージが衝突した", "main_turn"),
    "attempts_exhausted": ("試行の上限に達した", "human_wait"),
    "loop_limit": ("止め時（機能・結合テスト計画の累計の上限）に達した", "limit"),
    # ここから下は loop（Feature 1つの段5〜6 を cycle で回す）だけが返す（6d）
    "main_turn_batch": ("回せる Task が無くなった。脇に置いた Task のゲートはメインの番", "main_turn"),
    "not_owned_stage": ("段5〜6 の Task がすべて完了した。次の段はメインの番", "main_turn"),
    "loop_budget": ("ループ全体の上限（終了時刻・費用。人が開始時に指定）に達した", "limit"),
}
# loop だけが返す止まる理由（cycle の判定 decide は返さない）
LOOP_ONLY_STOP_REASONS = ("main_turn_batch", "not_owned_stage", "loop_budget")

# 変異の待ち行列（mutant）の状態。Schema（mutant.schema.json）の enum と同じ並びで持つ（tests/test_mutant_ledger.py が確かめる）。
# queued と not_applicable は取り込みの時点で決まり、残りは実行（apply-mutants）の結果として記録する。
MUTANT_STATUSES = ("queued", "killed", "survived", "broken", "apply_failed", "not_applicable",
                   "equivalent_suspected", "baseline_failed")
MUTANT_RESULT_STATUSES = ("killed", "survived", "broken", "apply_failed", "equivalent_suspected", "baseline_failed")
# 実行をやり直せる状態（コード・テスト・環境が変わった後）。broken・apply_failed・not_applicable は、その変異では終わり
# （壊れた変異のやり直しは、新しい変異で行う）
MUTANT_RERUNNABLE_STATUSES = ("queued", "killed", "survived", "equivalent_suspected", "baseline_failed")

# 実装後の振り返りの雛形で、人が自分の言葉で埋める箇所の印（埋まるまで human-gate --approve を通さない）
RETRO_TODO = "【要記入】"

# 決定の波及（propagate-*）で、候補の文書に付ける種別。書いてよいのは PROPAGATION_WRITABLE だけ
PROPAGATION_WRITABLE = "書いてよい"
PROPAGATION_GENERATED = "台帳から生成される"
PROPAGATION_RECORD = "過去の事実の記録"
PROPAGATION_LEDGER = "台帳"
# 適用が変更履歴の新しい行の承認者の欄に書く値。人が承認した後に、メインが書き換える（AIの判断で承認者を書かない）
PROPAGATION_APPROVAL_PENDING = "（承認待ち）"

# \b は日本語の文字を単語の一部とみなし、「UT-XXXで」のようにIDの直後が日本語だと境界にならないため、前後の文字を直接指定する
_ID_START = r"(?<![A-Za-z0-9])"
_ID_END = r"(?![0-9])"

#  テストを実行するcheck。案件側の設定（test_env）の環境変数を、これらにだけ渡す
#  （lint・type_checkへ.envの秘密情報を渡さない）。
_TEST_CHECKS = {"unit_test", "integration_test", "test_collection"}

#  静的検査のcheck（実装が無くても流せるかはコンポーネントごとに違う。project_scope.yaml の test_first_static_checks・retrofit_static_checks に挙げる）。
_STATIC_CHECKS = ("lint", "type_check")

#  verified_byのTest Case ID（UT-*/IT-*/ST-*）を、テストごとの結果（JUnit XML）で照合するcheck。
_TEST_RESULT_CHECKS = {"unit_test", "integration_test"}

#  実装がまだ主ブランチに無いDev Taskの状態（その担当のテストは、他のTaskの枝では失敗するのが正しい）。
#  verification（検証に通り、ゲート待ちでマージ前）も、実装はそのTaskの枝にだけある（loopがゲート待ちのTaskを脇に置いて、
#  独立した別のDev Taskを回すとき、その別のTaskの検証で、脇のTaskのテストが落ちる）。
_UNFINISHED_DEV_STATES = {"blocked", "ready", "running", "failed", "verification"}

#  テスト結果の読み取りは、テストランナーに依存しない共通形式（JUnit XML）に限る。
#  コマンド中のこの文字列を、ledger.pyが用意する出力先のパスに置き換える。
_JUNIT_PLACEHOLDER = "{junit}"

# 結合テストの確かめ方（test_case.schema.json の verification_method）のうち、テストコードで確かめるもの。
# 結果は validate・rerun-integration が記録する。これ以外（browser_agent・user_check）と業務シナリオは、手で確かめて
# record-check で記録する。automated＝pytest等、browser_automation＝Playwright等のブラウザの自動テスト
TEST_CODE_METHODS = {"automated", "browser_automation"}
# 確かめ方と結合テストの種類の表示名（進み具合の画面の結合テストのタブ）。キーは test_case.schema.json の enum と同じ（テストで突き合わせる）
VERIFICATION_METHOD_LABELS = {"automated": "自動", "browser_automation": "画面の自動", "browser_agent": "画面をAIが操作",
                              "user_check": "人が確かめる"}
INTEGRATION_KIND_LABELS = {"contract": "契約", "seam": "つなぎ目", "real": "本物と組む"}
_ADAPTER_SKIP_DIRS = {"node_modules", "__pycache__", ".venv", ".git", ".next", "dist", "build", ".pytest_cache"}

# 着手の時点の版を記録していないFeatureは、記録を始める前の手順（版2）で進めたものとして扱う。着手の版の記録は版3から始めたので、
# 記録の無いものは版2以前。進め方の判定（テストを隠すか）と、旧い版で閉じたFeatureの扱い（legacy）の両方で、この値を使う
_UNRECORDED_PROCESS_VERSION = 2

INTEGRATION_TESTER = "integration-tester"
TEST_AGENTS = ("tester", INTEGRATION_TESTER)
