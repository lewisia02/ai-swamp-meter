"""先に作った素材を取り込む計画の形が、計画の取り込みに通る。

`functional-decomposition`・`task-planning`・`independent-test-analysis` Skill は、素材の正本を決めた決定があるとき、次の形を指示している。
- 決定（Featureの着手より前に決まったもの）だけに結び付くFunctional Unit（`source_decisions` だけを持つ）
- 配置先だけを範囲（ディレクトリのglob）にした、取り込みのDev Task。Checklistは、正本との一致を単体テスト（`UT-*`）で確かめる（`review` にしない）
- 正本と配置先を読み比べる単体テスト（`decision_refs` にその決定）と、それを書くTest Task
指示どおりの形が `import-plan` に拒否されると、計画が取り込めない。デザインとの一致のITの形は、`test_design_match_it.py`。
"""
import copy

import yaml

from test_decision_gates import REAL_ROOT, ledger, read_yaml, repo, write_yaml  # noqa: F401  repo は fixture

# DEC-003 は、test_decision_gates の管理表にある「着手より前の決定」（素材の正本を決めた決定に当たる）
ASSET_DECISION = "DEC-003"
DEST = "src/frontend/public/assets"
GATE_PHRASE = yaml.safe_load((REAL_ROOT / "tools" / "ledger_rules.yaml").read_text(encoding="utf-8"))["test_code_review"]["gate_phrase"]

PLAN = {
    "feature_id": "FUNC-100", "feature_title": "テスト機能", "source_requirements": ["REQ-001"],
    "functional_units": [{
        "id": "FU-100-01", "feature_id": "FUNC-100", "name": "素材の取り込み",
        "objective": "素材の正本を、配置先へそのまま写す",
        "behaviors": ["正本のファイルを、名前と中身を変えずに配置先へ写す"], "outputs": [f"{DEST}/"],
        "source_decisions": [ASSET_DECISION],
    }],
    "dev_tasks": [{
        "id": "DEV-100-01", "feature_id": "FUNC-100", "functional_units": ["FU-100-01"], "title": "素材を取り込む",
        "objective": "素材の正本を、配置先へそのまま写す", "status": "draft", "execution_mode": "headless",
        "depends_on": ["TST-100-01"], "allowed_scope": [f"{DEST}/**"],
        "forbidden_changes": ["素材の中身を変えない（描き直し・書き直し・圧縮・名前の付け替えをしない）"],
        "checklist": [{"id": "DEV-100-01-C01", "description": "配置先のファイルが、正本と同じである（ファイルの一覧と中身が一致する）",
                       "required": True, "verified_by": ["UT-950"]}],
    }],
    "test_tasks": [{
        "id": "TST-100-01", "feature_id": "FUNC-100", "functional_units": ["FU-100-01"], "title": "素材の一致のテスト",
        "objective": "正本と配置先を読み比べるテストを書く", "status": "draft", "execution_mode": "headless",
        "test_mode": "test_first", "depends_on": [], "allowed_scope": ["src/frontend/tests/assets.test.ts"],
        "checklist": [{"id": "TST-100-01-C01", "description": "正本と配置先を読み比べるテストを書く", "required": True, "verified_by": ["UT-950"]},
                      {"id": "TST-100-01-C02", "description": f"{GATE_PHRASE}こと", "required": True, "verified_by": ["gate"]}],
        "completion_checks": ["test_collection", "lint"],
    }],
    "test_cases": [{
        "id": "UT-950", "functional_unit_id": "FU-100-01", "viewpoint": "正常系", "applicability": "applicable",
        "risk_level": "medium", "generation_reason": "素材の正本を決めた決定への対応", "test_level": "unit",
        "condition": f"docs/00_ProjectInfo/04_Common/素材/ と {DEST}/ の、ファイルの一覧と、ファイルごとの中身を比べる",
        "expected_result": "一覧が一致し、中身が一致する。正本に無いファイルが配置先に無い",
        "decision_refs": [ASSET_DECISION],
    }],
}


def import_plan(root, plan: dict):
    write_yaml(root / "plan.yaml", plan)
    return ledger(root, "import-plan", str(root / "plan.yaml"))


# ---- 先に「反応する」ことを確かめる ----


def test_an_intake_unit_without_any_source_is_rejected(repo):  # noqa: F811
    plan = copy.deepcopy(PLAN)
    del plan["functional_units"][0]["source_decisions"]
    r = import_plan(repo, plan)
    assert r.returncode == 1
    assert "FU-100-01" in r.stderr


def test_an_intake_unit_with_an_unknown_decision_is_rejected(repo):  # noqa: F811
    plan = copy.deepcopy(PLAN)
    plan["functional_units"][0]["source_decisions"] = ["DEC-999"]
    r = import_plan(repo, plan)
    assert r.returncode == 1
    assert "DEC-999" in r.stderr


# ---- Skill が指示する形は、取り込める ----


def test_the_intake_plan_is_imported(repo):  # noqa: F811
    r = import_plan(repo, PLAN)
    assert r.returncode == 0, r.stderr
    fu = read_yaml(repo / "ledger" / "functional_units" / "FU-100-01.yaml")
    assert fu["source_decisions"] == [ASSET_DECISION] and "source_requirements" not in fu
    dev = read_yaml(repo / "ledger" / "tasks" / "DEV-100-01.yaml")
    assert dev["allowed_scope"] == [f"{DEST}/**"]
    assert dev["checklist"][0]["verified_by"] == ["UT-950"]
    assert read_yaml(repo / "ledger" / "test_cases" / "UT-950.yaml")["decision_refs"] == [ASSET_DECISION]
