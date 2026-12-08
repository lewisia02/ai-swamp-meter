"""台帳・Schema・規則の場所。ファイルの位置（tools/ledgerlib/paths.py）から計算する。"""
from __future__ import annotations

from pathlib import Path

_TOOLS_DIR = Path(__file__).resolve().parent.parent
TOOLS_DIR = _TOOLS_DIR   # tools/（ledger.py と同じ場所のファイル。decisions.py など）
REPO_ROOT = _TOOLS_DIR.parent
LEDGER_DIR = REPO_ROOT / "ledger"
SCHEMA_DIR = _TOOLS_DIR / "schemas"
RULES_FILE = _TOOLS_DIR / "ledger_rules.yaml"
POLICY_FILE = REPO_ROOT / ".claude" / "hooks" / "policy.yaml"   # Hook の規則。ledger.py のサブコマンドの分類（ledger_command_classes）もここ
FIX_PATTERNS_FILE = REPO_ROOT / ".claude" / "reference" / "fix_patterns.yaml"   # 修正・指摘の型の一覧（案件によらない。発生は台帳の ledger/patterns/）
CATALOG_FILE = LEDGER_DIR / "catalog.yaml"   # 機能一覧（import-catalogが書く。固定の部分だけを持ち、進捗は持たない）
CATALOG_LINKS_FILE = LEDGER_DIR / "catalog_links.yaml"   # 承認した機能一覧の検査に通した、依存の線の一覧の写し（import-catalog --by --links が書く。承認の対象でなく記録。進み具合の画面が読む）
CONNECTION_MAP_FILE = LEDGER_DIR / "connection_map.yaml"   # 連携の地図（import-mapが書く。機能間のつながりの組 LNK-*）
RENDER_ASSETS_DIR = _TOOLS_DIR / "ledgerlib" / "reporting" / "render" / "assets"   # 描画が埋め込むCSS・JS
RETRO_DIR = REPO_ROOT / "docs" / "05_Development" / "03_Notes"   # 実装後の振り返り（retroが雛形を置く）

ENTITY_DIRS = {
    "feature": LEDGER_DIR / "features",
    "functional_unit": LEDGER_DIR / "functional_units",
    "task": LEDGER_DIR / "tasks",
    "execution": LEDGER_DIR / "executions",
    "evidence": LEDGER_DIR / "evidence",
    "test_case": LEDGER_DIR / "test_cases",
    "review_finding": LEDGER_DIR / "review_findings",
    "environment": LEDGER_DIR / "environments",   # 結合テストの環境の能力（ENV-*）
    "mutant": LEDGER_DIR / "mutants",             # 変異の待ち行列（MUT-*。passing_mutant の指摘を実行で閉じる）
    "wait": LEDGER_DIR / "waits",                 # 人の答えを待っている記録（WAIT-*）。無い古い台帳は「待ちが無い」として読む
    "event": LEDGER_DIR / "events",               # 段の出入りの記録（EVT-*。派生の記録で、判定に読み戻さない）
    "fact_check": LEDGER_DIR / "fact_checks",     # 指摘の事実確認（FCK-*。仕分けの前に fact-checker が確かめた記録）
    "pattern": LEDGER_DIR / "patterns",           # 修正・指摘の型の発生（<型のID>.yaml。型の一覧は FIX_PATTERNS_FILE）
}

SCHEMA_FILES = {
    "feature": "function.schema.json",
    "functional_unit": "functional_unit.schema.json",
    "task": "task.schema.json",
    "report": "report.schema.json",
    "execution": "execution.schema.json",
    "evidence": "evidence.schema.json",
    "test_case": "test_case.schema.json",
    "review_report": "review_report.schema.json",
    "feature_catalog": "feature_catalog.schema.json",
    "feature_links": "feature_links.schema.json",
    "feature_links_check": "feature_links_check.schema.json",
    "environment": "environment.schema.json",
    "connection_map": "connection_map.schema.json",
    "adversary_report": "adversary_report.schema.json",
    "quality_report": "quality_report.schema.json",
    "duplication_result": "duplication_result.schema.json",
    "test_references_result": "test_references_result.schema.json",
    "test_code_review_report": "test_code_review_report.schema.json",
    "symbol_index_result": "symbol_index_result.schema.json",
    "reject_check_report": "reject_check_report.schema.json",
    "failure_review_report": "failure_review_report.schema.json",
    "mutant": "mutant.schema.json",
    "wait": "wait.schema.json",
    "event": "event.schema.json",
    "mutant_report": "mutant_report.schema.json",
    "propagation_report": "propagation_report.schema.json",
    "fact_check": "fact_check.schema.json",
    "code_facts_report": "code_facts_report.schema.json",
    "fact_check_report": "fact_check_report.schema.json",
    "pattern": "pattern.schema.json",
    "fix_patterns": "fix_patterns.schema.json",
    "definition_draft": "definition_draft.schema.json",
}

PROJECT_SCOPE_FILE = REPO_ROOT / "project_scope.yaml"
PROJECT_STATE_FILE = REPO_ROOT / "project_state.yml"   # 案件名・現フェーズ（進み具合の画面が読む）
PLANS_DIR = REPO_ROOT / "runs" / "plans"   # 計画役の出力・機能一覧の案・依存の線の一覧（ledger_rules.yaml の runs_layout）
FEATURE_LINKS_FILE = PLANS_DIR / "feature-links.yaml"   # 依存の線の一覧（catalog-links・import-catalog --links・import-map が読む）
QUALITY_PACK_DIR = REPO_ROOT / "runs" / "quality-pack"
MUTANT_PACK_DIR = REPO_ROOT / "runs" / "mutant-pack"   # 変異の書き手（mutant-writer）への入力。policy.yaml で書き手に読ませる場所
REVIEW_PACK_DIR = REPO_ROOT / "runs" / "review-pack"
PROPAGATION_DIR = REPO_ROOT / "runs" / "propagation"   # 決定の波及（propagate-pack が <DEC-ID>/ に、書き手への入力を書く）
# run が実行ごとに作る置き場所（<実行のID>/）。テストを書く役が感度確認の一時ファイルを置く。LEDGER_WORK_DIR で渡し、
# Hook（enforce_scope.py）はその下だけ Write を許す（policy.yaml の run_work_dir_writable）。消さない（感度確認の証拠）
RUN_WORK_DIR = REPO_ROOT / "runs" / "work"
RUN_WORK_DIR_ENV = "LEDGER_WORK_DIR"
SCREEN_IF_LIST_FILE = REPO_ROOT / "docs" / "03_Requirements" / "画面・外部I_F一覧.md"   # 設計要素ごとの「対応FUNC」欄を持つ（docs/README.mdが固定する置き場所）
UNIT_SPEC_DIR = REPO_ROOT / "docs" / "06_Testing" / "01_Unit"   # docs/README.md・プロジェクト定義書フォームが固定する置き場所
INTEGRATION_SPEC_DIR = REPO_ROOT / "docs" / "06_Testing" / "02_Integration"
