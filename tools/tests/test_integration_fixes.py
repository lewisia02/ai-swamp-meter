"""結合テストの仕組みの点検で見つかった修正：共通部品はMOD-*だけ、IDの形、総合テストへ送る業務シナリオ、
結合テスト計画は1案件に1つ、Featureから引き継いだ観点の取り込み漏れ。"""
import copy
from pathlib import Path

import yaml

from test_graph_integration_tab import it_data, row
from test_integration_readiness import CATALOG, PLAN, approve, import_plan, ledger, put_feature, repo, tc  # noqa: F401


def save(root: Path, kind: str, eid: str, data: dict) -> None:
    (root / "ledger" / kind / f"{eid}.yaml").write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")


def board(root: Path) -> str:
    r = ledger(root, "it-board")
    assert r.returncode == 0, r.stderr
    return r.stdout


def spec(root: Path) -> str:
    assert ledger(root, "unit-spec", "INT-001").returncode == 0
    return (root / "docs" / "06_Testing" / "02_Integration" / "結合テスト仕様書.md").read_text(encoding="utf-8")


# ---- 共通部品の行はMOD-*だけ。IF-*は、それを作るFeatureの行に出す（文書フレームワークの定義） ----


def test_if_element_goes_to_owner_feature_row_not_component_row(repo):
    c = copy.deepcopy(CATALOG)
    c["design_elements"].append({"id": "IF-001", "title": "外部連携", "scope": "in_scope"})
    c["features"][1]["implements"].append("IF-001")
    path = repo / "catalog2.yaml"
    path.write_text(yaml.safe_dump(c, allow_unicode=True), encoding="utf-8")
    assert ledger(repo, "import-catalog", str(path), "--by", "STK-001").returncode == 0
    plan = copy.deepcopy(PLAN)
    plan["test_cases"].append(tc("IT-905", "integration", "contract", ["IF-001", "API-001"], ["ENV-DB"]))
    plan["test_tasks"][0]["checklist"][0]["verified_by"].append("IT-905")
    assert import_plan(repo, plan).returncode == 0
    d = it_data(repo)
    assert "IF-001" not in [f["id"] for f in d["filters"]]               # 共通部品として絞り込みに出さない
    r = row(d, "IT-905")
    assert r["components"] == [] and "FUNC-102" in r["features"]       # 作る機能（FUNC-102）で絞り込める


# ---- IDの形は機能一覧のSchemaに揃える ----


def test_element_id_shape_matches_catalog(repo):
    plan = copy.deepcopy(PLAN)
    plan["test_cases"][0]["requires_elements"] = ["ABCDEF-001"]   # 機能一覧は2〜5文字
    r = import_plan(repo, plan)
    assert r.returncode == 1 and "ABCDEF-001" in r.stderr


# ---- 総合テストへ送る業務シナリオ（deferred）は、結合テストの締めの対象にしない ----


def test_deferred_scenario_is_listed_for_system_test_and_not_required(repo):
    plan = copy.deepcopy(PLAN)
    st = next(t for t in plan["test_cases"] if t["id"] == "ST-901")
    st.update({"applicability": "deferred", "applicability_reason": "総合テストを実施する案件のため、業務シナリオは総合テストで確かめる",
               "deferred_until": "総合テスト工程"})
    assert import_plan(repo, plan).returncode == 0
    assert "ST-901" not in board(repo)
    text = spec(repo)
    sent = text.split("総合テストへ送る業務シナリオ")[1].split("\n## ")[0]
    assert "ST-901" in sent and "総合テスト工程" in sent


# ---- 結合テスト計画は1案件に1つ ----


def test_only_one_integration_plan_per_project(repo):
    assert import_plan(repo, PLAN).returncode == 0
    plan = copy.deepcopy(PLAN)
    plan["feature_id"] = "INT-002"
    for fu in plan["functional_units"]:
        fu["id"], fu["feature_id"] = "FU-INT-002-01", "INT-002"
    for t in plan["test_tasks"]:
        t["id"], t["feature_id"] = "TST-INT-002-01", "INT-002"
        t["checklist"][0]["id"] = "TST-INT-002-01-C01"
    for t in plan["test_cases"]:
        t["id"] = t["id"].replace("-9", "-8")
        t["functional_unit_id"] = "FU-INT-002-01"
    plan["test_tasks"][0]["checklist"][0]["verified_by"] = [t["id"] for t in plan["test_cases"]]
    r = import_plan(repo, plan)
    assert r.returncode == 1 and "INT-001" in r.stderr


# ---- Featureから引き継いだ観点（deferredのIT）の取り込み漏れ ----


def put_deferred_it(root: Path) -> None:
    save(root, "functional_units", "FU-101-01", {"id": "FU-101-01", "feature_id": "FUNC-101", "name": "x", "objective": "x",
                                                 "source_requirements": ["REQ-001"]})
    save(root, "test_cases", "IT-050", {"id": "IT-050", "functional_unit_id": "FU-101-01", "viewpoint": "並行性",
                                        "applicability": "deferred", "applicability_reason": "単体では同時実行を再現できない",
                                        "deferred_until": "結合テスト工程", "risk_level": "medium", "generation_reason": "x",
                                        "test_level": "integration", "condition": "同時に登録する", "expected_result": "片方だけ成功"})


def test_origin_must_be_a_deferred_feature_it(repo):
    put_deferred_it(repo)
    plan = copy.deepcopy(PLAN)
    plan["test_cases"][0]["origin_test_case_id"] = "IT-999"
    r = import_plan(repo, plan)
    assert r.returncode == 1 and "IT-999" in r.stderr


def test_unimported_feature_its_are_shown_and_block_approval(repo):
    put_deferred_it(repo)
    assert import_plan(repo, PLAN).returncode == 0
    out = board(repo)
    assert "## Featureから引き継いだ観点（未取り込み 1）" in out and "IT-050" in out
    assert [u["id"] for u in it_data(repo)["unimported"]] == ["IT-050"]
    assert ledger(repo, "unit-spec", "INT-001").returncode == 0
    r = ledger(repo, "plan-gate", "INT-001", "--approve", "--by", "STK-001")
    assert r.returncode == 1 and "IT-050" in r.stderr
    # 新しいIDで取り込み、元のIDを記録すると承認できる（元のIT-050はFeature側にそのまま残す）
    plan = copy.deepcopy(PLAN)
    plan["test_cases"][2]["origin_test_case_id"] = "IT-050"
    assert import_plan(repo, plan).returncode == 0
    approve(repo)
    assert yaml.safe_load((repo / "ledger" / "test_cases" / "IT-050.yaml").read_text(encoding="utf-8"))["functional_unit_id"] == "FU-101-01"
    assert "未取り込み 0" in board(repo)


def test_scenario_sent_from_feature_is_also_tracked(repo):
    # Featureの計画で送った業務シナリオ（ST-*）も、取り込み漏れの対象にする
    put_deferred_it(repo)
    save(repo, "test_cases", "ST-050", {"id": "ST-050", "functional_unit_id": "FU-101-01", "viewpoint": "正常系",
                                        "applicability": "deferred", "applicability_reason": "複数の機能を通した業務の流れ",
                                        "deferred_until": "結合テスト工程", "risk_level": "medium", "generation_reason": "x",
                                        "test_level": "system", "condition": "借りて返す", "expected_result": "流れが通る"})
    plan = copy.deepcopy(PLAN)
    plan["test_cases"][2]["origin_test_case_id"] = "IT-050"
    assert import_plan(repo, plan).returncode == 0
    assert "未取り込み 1" in board(repo) and "ST-050" in board(repo)
    plan["test_cases"][3]["origin_test_case_id"] = "ST-050"
    assert import_plan(repo, plan).returncode == 0
    assert "未取り込み 0" in board(repo)


def test_closed_feature_id_is_a_valid_reason_to_replan_integration_plan(repo):
    # 承認済みの結合テスト計画に、新しく閉じたFeatureの観点を取り込むのは想定どおりの流れ。
    # 管理表のTBD・DECを毎回作らず、閉じたFeatureのIDを理由として認める（閉じていないFeatureは認めない）
    assert import_plan(repo, PLAN).returncode == 0
    approve(repo)
    path = repo / "plan-int.yaml"
    path.write_text(yaml.safe_dump(PLAN, allow_unicode=True, sort_keys=False), encoding="utf-8")
    r = ledger(repo, "import-plan", str(path), "--reason-ref", "FUNC-101")
    assert r.returncode == 1 and "FUNC-101" in r.stderr                    # まだ閉じていない
    put_feature(repo, "FUNC-101", status="closed", design_elements=["API-001", "SCR-001"])
    r = ledger(repo, "import-plan", str(path), "--reason-ref", "FUNC-101")
    assert r.returncode == 0, r.stderr
    f = yaml.safe_load((repo / "ledger" / "features" / "INT-001.yaml").read_text(encoding="utf-8"))
    assert f["status"] == "planning" and f["replan_history"][-1]["reason_ref"] == "FUNC-101"


def test_feature_id_is_not_a_reason_for_feature_plans(repo):
    put_feature(repo, "FUNC-101", status="closed", design_elements=["API-001"])
    put_feature(repo, "FUNC-102", status="executing")
    path = repo / "plan-102.yaml"
    path.write_text(yaml.safe_dump({"feature_id": "FUNC-102"}), encoding="utf-8")
    r = ledger(repo, "import-plan", str(path), "--reason-ref", "FUNC-101")
    assert r.returncode == 1


def test_feature_it_can_be_accounted_as_not_applicable(repo):
    # 取り込まないと判断した観点は、元のIDを持つnot_applicable（理由の種類つき）で記録する
    put_deferred_it(repo)
    plan = copy.deepcopy(PLAN)
    plan["test_cases"].append({**tc("IT-906", "integration", "real", [], []), "origin_test_case_id": "IT-050",
                               "applicability": "not_applicable", "applicability_reason_type": "covered_elsewhere",
                               "applicability_reason": "IT-903 で同じ同時実行を確かめる"})
    assert import_plan(repo, plan).returncode == 0
    assert "未取り込み 0" in board(repo)
