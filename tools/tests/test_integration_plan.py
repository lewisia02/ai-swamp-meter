"""結合テスト計画（INT-*）：Featureと同じ型の単位として台帳に置き、機能一覧の機能には混ぜない。"""
import copy
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REAL_ROOT = Path(__file__).resolve().parents[2]

CATALOG = {
    "design_elements": [
        {"id": "TBL-001", "title": "表A", "scope": "in_scope"},
        {"id": "API-001", "title": "API A", "scope": "in_scope"},
    ],
    "features": [
        {"feature_id": "FUNC-101", "title": "作る機能", "scope": "in_scope", "order": 1,
         "order_reason": "x", "source_requirements": ["REQ-001"], "implements": ["TBL-001", "API-001"], "uses": []},
    ],
}

PLAN = {
    "feature_id": "INT-001",
    "feature_title": "結合テスト計画",
    "source_requirements": ["REQ-001"],
    "functional_units": [
        {"id": "FU-INT-001-01", "feature_id": "INT-001", "name": "貸出の状態の書き手→読み手",
         "objective": "書き手の変更が読み手の導出に反映されることを確かめる", "source_requirements": ["REQ-001"]},
    ],
    "test_tasks": [
        {"id": "TST-INT-001-01", "feature_id": "INT-001", "title": "結合テストを書く", "objective": "IT-901を確かめる",
         "status": "draft", "execution_mode": "headless", "test_mode": "retrofit",
         "completion_checks": ["integration_test", "lint"],
         "checklist": [{"id": "TST-INT-001-01-C01", "description": "IT-901が通る", "required": True,
                        "verified_by": ["IT-901"]}]},
    ],
    "test_cases": [
        {"id": "IT-901", "functional_unit_id": "FU-INT-001-01", "viewpoint": "副作用", "applicability": "applicable",
         "risk_level": "medium", "generation_reason": "機能間のつなぎ目", "test_level": "integration",
         "condition": "更新した後に一覧を取得する", "expected_result": "更新後の締切日が出る",
         "integration_kind": "seam", "requires_elements": ["API-001"], "requires_env": []},
    ],
}


@pytest.fixture()
def repo(tmp_path):
    tools_dst = tmp_path / "tools"
    tools_dst.mkdir()
    from conftest import copy_tools

    copy_tools(tools_dst)
    # 計画に対応が無い決定（[gap]）の検査は、管理表が読めないと止まる（無いと「抜けなし」と読まない）ので、決定の無い表を置く
    from test_decision_gates import REGISTER_PATH
    register = tmp_path / REGISTER_PATH
    register.parent.mkdir(parents=True)
    register.write_text("# 未決事項・意思決定管理表\n\n## 意思決定\n\n"
                        "| ID | 決定内容 | 理由 | 決定日 | 決定者 | 承認区分 | 最終判断者の承認 | 関連項目 |\n|---|---|---|---|---|---|---|---|\n\n"
                        "## 未決事項\n\n| ID | 内容 | 担当 | 期限 | 状態 | 関連項目 |\n|---|---|---|---|---|---|\n",
                        encoding="utf-8", newline="\n")
    ledger(tmp_path, "init")
    path = tmp_path / "catalog.yaml"
    path.write_text(yaml.safe_dump(CATALOG, allow_unicode=True), encoding="utf-8")
    assert ledger(tmp_path, "import-catalog", str(path), "--by", "STK-001").returncode == 0
    return tmp_path


def ledger(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(root / "tools" / "ledger.py"), *args],
                          cwd=root, capture_output=True, encoding="utf-8", errors="replace")


def import_plan(root: Path, plan: dict) -> subprocess.CompletedProcess:
    path = root / "plan-int.yaml"
    path.write_text(yaml.safe_dump(plan, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return ledger(root, "import-plan", str(path))


def load(root: Path, kind: str, eid: str) -> dict:
    return yaml.safe_load((root / "ledger" / kind / f"{eid}.yaml").read_text(encoding="utf-8"))


# ---- 先に「反応する」ことを確かめる：形の崩れたIDは、広げた後も拒否する ----


@pytest.mark.parametrize("path,value", [
    (("functional_units", 0, "id"), "FU-INT-1-01"),
    (("test_tasks", 0, "id"), "TST-INT-01-01"),
    (("test_cases", 0, "functional_unit_id"), "FU-XYZ-001-01"),
])
def test_malformed_integration_ids_are_rejected(repo, path, value):
    plan = copy.deepcopy(PLAN)
    target = plan
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    r = import_plan(repo, plan)
    assert r.returncode == 1
    assert value in r.stderr


# ---- 取り込み ----


def test_integration_plan_is_imported_without_start(repo):
    # 機能一覧がある案件でも、INT-*は機能一覧の機能ではないため start を要求しない
    r = import_plan(repo, PLAN)
    assert r.returncode == 0, r.stderr
    f = load(repo, "features", "INT-001")
    assert f["kind"] == "integration" and f["status"] == "planning"
    assert load(repo, "tasks", "TST-INT-001-01")["test_mode"] == "retrofit"
    assert load(repo, "test_cases", "IT-901")["functional_unit_id"] == "FU-INT-001-01"


def test_integration_plan_records_the_process_version_at_the_first_import(repo):
    # 結合テスト計画は start を通らないので、最初の取り込みで手順の版を記録する。記録が無いと版2として扱われ、
    # 修正のDev TaskでWorkerからテストを隠せなかった
    rules = yaml.safe_load((repo / "tools" / "ledger_rules.yaml").read_text(encoding="utf-8"))
    assert import_plan(repo, PLAN).returncode == 0
    assert load(repo, "features", "INT-001")["process_version"] == rules["process"]["current_version"]
    # 2回目以降の取り込み（計画の更新）では、着手の時点の版を変えない
    f_path = repo / "ledger" / "features" / "INT-001.yaml"
    f = yaml.safe_load(f_path.read_text(encoding="utf-8"))
    f["process_version"] = 2
    f_path.write_text(yaml.safe_dump(f, allow_unicode=True), encoding="utf-8")
    assert import_plan(repo, PLAN).returncode == 0
    assert load(repo, "features", "INT-001")["process_version"] == 2


def _with_manual_it(method: str = "user_check") -> dict:
    plan = copy.deepcopy(PLAN)
    manual = copy.deepcopy(plan["test_cases"][0])
    manual.update({"id": "IT-902", "verification_method": method})
    plan["test_cases"].append(manual)
    return plan


def test_unreferenced_automated_it_is_still_rejected(repo):
    # 先に反応を確かめる：automatedのITがどのTaskにも無ければ拒否する（従来どおり）
    plan = copy.deepcopy(PLAN)
    plan["test_tasks"][0]["checklist"][0]["verified_by"] = []
    r = import_plan(repo, plan)
    assert r.returncode == 1 and "IT-901" in r.stderr


@pytest.mark.parametrize("method", ["user_check", "browser_agent"])
def test_manual_it_needs_no_task_reference(repo, method):
    # 手で確かめるITはrecord-checkで記録するため、Taskのverified_byに無くても取り込める
    r = import_plan(repo, _with_manual_it(method))
    assert r.returncode == 0, r.stderr
    assert load(repo, "test_cases", "IT-902")["verification_method"] == method


def test_manual_it_in_verified_by_is_rejected(repo):
    # テストコードの無いITをverified_byに入れると、検証で必ずmissingになるため取り込みで止める
    plan = _with_manual_it()
    plan["test_tasks"][0]["checklist"].append(
        {"id": "TST-INT-001-01-C02", "description": "手で確かめる", "required": False, "verified_by": ["IT-902"]})
    r = import_plan(repo, plan)
    assert r.returncode == 1
    assert "IT-902" in r.stderr and "record-check" in r.stderr


def test_browser_automation_it_is_a_test_code_item_and_may_be_in_verified_by(repo):
    # browser_automation（Playwright等のブラウザの自動テスト）はテストコードで確かめる側。automatedと同じく、
    # Taskのverified_byに入れられる（手で確かめるものは入れられない）
    plan = copy.deepcopy(PLAN)
    assert plan["test_cases"][0]["id"] == "IT-901"
    plan["test_cases"][0]["verification_method"] = "browser_automation"
    r = import_plan(repo, plan)
    assert r.returncode == 0, r.stderr
    assert load(repo, "test_cases", "IT-901")["verification_method"] == "browser_automation"


def test_unreferenced_browser_automation_it_is_rejected(repo):
    # automatedと同じく、どのTaskにも無いbrowser_automationのITは、テストコードが書かれないため取り込みで止める
    plan = _with_manual_it("browser_automation")
    r = import_plan(repo, plan)
    assert r.returncode == 1 and "IT-902" in r.stderr


def test_feature_plan_still_requires_start(repo):
    r = ledger(repo, "import-plan", str(_write(repo, {"feature_id": "FUNC-101"})))
    assert r.returncode == 1 and "start" in r.stderr


def _write(root: Path, data: dict) -> Path:
    path = root / "plan-func.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return path


# ---- 機能一覧の機能として数えない ----


def test_integration_plan_is_not_counted_as_a_feature(repo):
    assert import_plan(repo, PLAN).returncode == 0
    b = ledger(repo, "board")
    assert b.returncode == 0, b.stderr
    assert "INT-001" not in b.stdout and "INT-001" not in b.stderr   # 「機能一覧にありません」の警告も出さない
    assert ledger(repo, "handover").returncode == 0
    h = (repo / "runs" / "reports" / "integration-handover.md").read_text(encoding="utf-8")
    assert "INT-001" not in h


# ---- 仕様書は結合テストの置き場所・文書IDで生成する ----


def test_integration_spec_is_written_as_integration_document(repo):
    assert import_plan(repo, PLAN).returncode == 0
    r = ledger(repo, "unit-spec", "INT-001")
    assert r.returncode == 0, r.stderr
    spec = repo / "docs" / "06_Testing" / "02_Integration" / "結合テスト仕様書.md"
    assert spec.exists()
    text = spec.read_text(encoding="utf-8")
    assert "document_id: DOC-F6-001" in text and "# 結合テスト仕様書" in text
    # 結合テスト用の章立て（単体テスト仕様書の流用ではない）
    for heading in ("## 1. 方針", "## 2. 対象（連携の地図）", "## 3. 環境", "## 4. ケース", "## 5. 業務シナリオ",
                    "## 6. テストが無いつなぎ目"):
        assert heading in text, heading
    assert "### FU-INT-001-01" in text
    row = next(ln for ln in text.splitlines() if ln.startswith("| IT-901 "))
    assert "seam" in row and "API-001" in row and "更新後の締切日が出る" in row
    assert not (repo / "docs" / "06_Testing" / "01_Unit" / "単体テスト仕様書_INT-001.md").exists()
    assert load(repo, "features", "INT-001")["unit_spec"]["path"].endswith("結合テスト仕様書.md")
