# ledger.py import-plan の Test Case ID 衝突検査の回帰テスト。
#
# Test Case ID（UT-*/IT-*）はFeatureをまたいで一意であるはずだが、test-plannerが既存の
# ledger/test_cases/ を確認せずに番号を振ると、別Featureが既に使っているIDと衝突しうる。
# import-planは、既存のTest Caseが別のfunctional_unit_idを持つ場合に取り込みを拒否し、
# preparation_status等のledger-ownedフィールドをそのまま引き継ぐ既存の再取り込みロジック
# （同一Test Caseの計画更新）が、無関係な既存レコードを汚染しないようにする。
#
# REPO_ROOT はledger.py内で`__file__`から固定されるため、本物のリポジトリとは別に
# tools/一式を一時ディレクトリへ複写し、独立したLedgerで検証する（実データを汚さない）。
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REAL_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture()
def fake_repo(tmp_path):
    tools_dst = tmp_path / "tools"
    tools_dst.mkdir()
    from conftest import copy_tools, set_process_version

    copy_tools(tools_dst)
    # 計画に対応が無い決定（[gap]）の検査は、管理表が読めないと止まる（無いと「抜けなし」と読まない）ので、決定の無い表を置く
    from test_decision_gates import REGISTER_PATH
    register = tmp_path / REGISTER_PATH
    register.parent.mkdir(parents=True)
    register.write_text("# 未決事項・意思決定管理表\n\n## 意思決定\n\n"
                        "| ID | 決定内容 | 理由 | 決定日 | 決定者 | 承認区分 | 最終判断者の承認 | 関連項目 |\n|---|---|---|---|---|---|---|---|\n\n"
                        "## 未決事項\n\n| ID | 内容 | 担当 | 期限 | 状態 | 関連項目 |\n|---|---|---|---|---|---|\n",
                        encoding="utf-8", newline="\n")
    # このテストは、手順の版に依らない動きを、版2の計画（ゲート項目・契約なし）で見る。実物の版が上がっても、変わらないように固定する
    set_process_version(tmp_path, 2)

    subprocess.run(
        [sys.executable, str(tools_dst / "ledger.py"), "init"],
        cwd=tmp_path, check=True, capture_output=True, encoding="utf-8",
    )

    # 既存Feature（FUNC-100）が、Functional Unit FU-100-01・Test Case UT-001（execution_result:
    # passed、既に検証済み）を持っている状態を模擬する。
    feature_path = tmp_path / "ledger" / "features" / "FUNC-100.yaml"
    feature_path.write_text(yaml.safe_dump({
        "feature_id": "FUNC-100", "title": "既存Feature", "status": "planning",
        "plan_version": 1, "source_requirements": [], "functional_units": ["FU-100-01"],
    }, allow_unicode=True), encoding="utf-8")

    tc_path = tmp_path / "ledger" / "test_cases" / "UT-001.yaml"
    tc_path.write_text(yaml.safe_dump({
        "id": "UT-001", "functional_unit_id": "FU-100-01", "viewpoint": "正常系",
        "applicability": "applicable", "risk_level": "medium",
        "generation_reason": "既存Featureの既存Test Case", "test_level": "unit",
        "preparation_status": "implemented", "execution_result": "passed",
    }, allow_unicode=True), encoding="utf-8")

    return tmp_path, tools_dst / "ledger.py"


def _write_plan(tmp_path, feature_id, fu_id, tc_overrides=None):
    plan = {
        "feature_id": feature_id,
        "functional_units": [{
            "id": fu_id, "feature_id": feature_id, "name": "新規FU",
            "objective": "テスト用", "inputs": [], "preconditions": [], "behaviors": ["b"],
            "outputs": [], "conditions": [], "errors": [], "side_effects": [],
            "security_notes": [], "depends_on": [], "source_requirements": ["REQ-001"],
            "acceptance_criteria": [],
        }],
        "test_cases": [{
            "id": "UT-001", "functional_unit_id": fu_id, "viewpoint": "正常系",
            "applicability": "applicable", "risk_level": "medium",
            "generation_reason": "新規Featureの新しいTest Case", "test_level": "unit",
            "condition": "テスト用の条件", "expected_result": "テスト用の期待結果",
            **(tc_overrides or {}),
        }],
        "dev_tasks": [{
            "id": "DEV-200-01", "feature_id": feature_id, "functional_units": [fu_id],
            "title": "テスト用Task", "objective": "テスト用", "status": "draft",
            "execution_mode": "headless", "component": "backend",
            "depends_on": ["TST-200-01"],
            "allowed_scope": ["dummy.py"],
            "checklist": [{
                "id": "DEV-200-01-C01", "description": "テスト用の確認項目",
                "required": True, "verified_by": ["UT-001"],
            }],
            "completion_checks": [],
        }],
        "test_tasks": [{
            "id": "TST-200-01", "feature_id": feature_id, "functional_units": [fu_id],
            "title": "テスト用Test Task", "objective": "テスト用", "status": "draft",
            "execution_mode": "headless", "test_mode": "test_first",
            "component": "backend", "depends_on": [],
            "allowed_scope": ["dummy_test.py"],
            "checklist": [{
                "id": "TST-200-01-C01", "description": "テスト用の確認項目",
                "required": True, "verified_by": ["UT-001"],
            }],
            "completion_checks": ["test_collection"],
        }],
        "open_questions": [],
    }
    plan_path = tmp_path / "plan.yaml"
    plan_path.write_text(yaml.safe_dump(plan, allow_unicode=True), encoding="utf-8")
    return plan_path


def test_colliding_test_case_id_from_different_feature_is_rejected(fake_repo):
    tmp_path, ledger_py = fake_repo
    plan_path = _write_plan(tmp_path, "FUNC-200", "FU-200-01")

    result = subprocess.run(
        [sys.executable, str(ledger_py), "import-plan", str(plan_path)],
        cwd=tmp_path, capture_output=True, encoding="utf-8", errors="replace",
    )

    assert result.returncode == 1, result.stdout + result.stderr
    assert "UT-001" in (result.stdout + result.stderr)
    assert "FU-100-01" in (result.stdout + result.stderr)

    # 既存のTest Case（別Featureのもの）が書き換わっていないことを確認する。
    tc = yaml.safe_load((tmp_path / "ledger" / "test_cases" / "UT-001.yaml").read_text(encoding="utf-8"))
    assert tc["functional_unit_id"] == "FU-100-01"
    assert tc["execution_result"] == "passed"


def test_same_functional_unit_reimport_still_preserves_ledger_owned_fields(fake_repo):
    tmp_path, ledger_py = fake_repo
    # 同じFunctional Unit（FU-100-01）の計画を再取り込みする場合は、従来どおり
    # preparation_status・execution_resultが引き継がれ、拒否されないことを確認する。
    plan_path = _write_plan(tmp_path, "FUNC-100", "FU-100-01")

    result = subprocess.run(
        [sys.executable, str(ledger_py), "import-plan", str(plan_path)],
        cwd=tmp_path, capture_output=True, encoding="utf-8", errors="replace",
    )

    assert result.returncode == 0, result.stdout + result.stderr
    tc = yaml.safe_load((tmp_path / "ledger" / "test_cases" / "UT-001.yaml").read_text(encoding="utf-8"))
    assert tc["functional_unit_id"] == "FU-100-01"
    assert tc["generation_reason"] == "新規Featureの新しいTest Case"
    assert tc["preparation_status"] == "implemented"
    assert tc["execution_result"] == "passed"
