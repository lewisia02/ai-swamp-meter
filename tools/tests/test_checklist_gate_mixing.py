# ledger.py import-plan の「gateとTest Case IDの混在を拒否する」回帰テスト。
#
# _check_checklist は verified_by に "gate" が1つでもあれば、その項目全体を
# ゲート判定のみで扱い、同じ項目内のTest Case IDの結果照合を完全にスキップする
# （early continue）。gateとTest Case IDを混在させたChecklist項目を取り込めてしまうと、
# 混ぜたTest Caseが実際にpassedになったかを確認する経路がどこにも無いまま、
# record-gateの登録だけで完了扱いになる（test-plannerがこの形を作ることがある）。
#
# REPO_ROOT はledger.py内で`__file__`から固定されるため、tools/一式を一時ディレクトリへ
# 複写し、独立したLedgerで検証する（実データを汚さない）。
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REAL_ROOT = Path(__file__).resolve().parents[2]

BASE_TASK = {
    "id": "DEV-100-01",
    "feature_id": "FUNC-100",
    "functional_units": ["FU-100-01"],
    "title": "テスト用Task",
    "objective": "テスト用",
    "status": "draft",
    "execution_mode": "headless",
    "depends_on": [],
    "allowed_scope": ["src/x.py"],
    "protected_paths": [],
    "forbidden_changes": [],
    "completion_checks": ["lint"],
}


@pytest.fixture()
def repo(tmp_path):
    tools_dst = tmp_path / "tools"
    tools_dst.mkdir()
    from conftest import copy_tools, set_process_version

    copy_tools(tools_dst)
    # このテストは、手順の版に依らない動きを、版2の計画（ゲート項目・契約なし）で見る。実物の版が上がっても、変わらないように固定する
    set_process_version(tmp_path, 2)
    subprocess.run(
        [sys.executable, str(tools_dst / "ledger.py"), "init"],
        cwd=tmp_path, check=True, capture_output=True, encoding="utf-8",
    )
    return tmp_path, tools_dst / "ledger.py"


def import_plan(repo, checklist, uses_test_case=True):
    tmp_path, ledger_py = repo
    dev_task = {**BASE_TASK, "checklist": checklist}
    test_tasks = []
    if uses_test_case:
        # UT-900を参照するDev Taskは、それを先に書くTest Taskへdepends_onしていないと拒否される。
        dev_task["depends_on"] = ["TST-100-01"]
        test_tasks = [{
            "id": "TST-100-01", "feature_id": "FUNC-100", "functional_units": ["FU-100-01"],
            "title": "テスト用Test Task", "objective": "テスト用", "status": "draft",
            "execution_mode": "headless", "test_mode": "test_first", "depends_on": [],
            "allowed_scope": ["src/test_x.py"], "protected_paths": [], "forbidden_changes": [],
            "completion_checks": ["test_collection"],
            "checklist": [{"id": "TST-100-01-C01", "description": "テスト用", "required": True, "verified_by": ["UT-900"]}],
        }]
    plan = {
        "feature_id": "FUNC-100",
        "feature_title": "テスト用Feature",
        "source_requirements": ["REQ-100"],
        "functional_units": [{
            "id": "FU-100-01", "feature_id": "FUNC-100", "name": "テスト用FU", "objective": "テスト用",
            "source_requirements": ["REQ-100"],
        }],
        "dev_tasks": [dev_task],
        "test_tasks": test_tasks,
        "test_cases": [{
            "id": "UT-900", "functional_unit_id": "FU-100-01", "viewpoint": "正常系",
            "applicability": "applicable", "risk_level": "low", "generation_reason": "テスト用",
            "condition": "テスト用", "expected_result": "テスト用", "test_level": "unit",
        }] if uses_test_case else [],
    }
    plan_path = tmp_path / "plan.yaml"
    plan_path.write_text(yaml.safe_dump(plan, allow_unicode=True), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(ledger_py), "import-plan", str(plan_path)],
        cwd=tmp_path, capture_output=True, encoding="utf-8", errors="replace",
    )


def test_gate_mixed_with_test_case_id_is_rejected(repo):
    r = import_plan(repo, [
        {"id": "DEV-100-01-C01", "description": "テスト用", "required": True, "verified_by": ["UT-900", "gate"]},
    ])
    assert r.returncode == 1
    assert "混在" in r.stderr and "UT-900" in r.stderr


def test_gate_alone_is_accepted(repo):
    r = import_plan(repo, [
        {"id": "DEV-100-01-C01", "description": "テスト用", "required": True, "verified_by": ["gate"]},
    ], uses_test_case=False)
    assert r.returncode == 0, r.stderr


def test_test_case_id_alone_is_accepted(repo):
    r = import_plan(repo, [
        {"id": "DEV-100-01-C01", "description": "テスト用", "required": True, "verified_by": ["UT-900"]},
    ])
    assert r.returncode == 0, r.stderr


def test_review_mixed_with_test_case_id_is_accepted(repo):
    # "review" はgateと違って早期continueを起こさない（TEST_CASE_ID_REにマッチしないだけで、
    # test_case_idsの抽出そのものは行われる）ため、混在させても実害が無い。拒否しない。
    r = import_plan(repo, [
        {"id": "DEV-100-01-C01", "description": "テスト用", "required": True, "verified_by": ["UT-900", "review"]},
    ])
    assert r.returncode == 0, r.stderr
