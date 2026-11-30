# 承認した版と今の版の、計画の要素の差分の計算（`_diff_plan_elements`・`_changed_fields`）のテスト。
#
# 4-3 (a)（差が無いときだけ、レビューをやり直す）と、4-1（前回承認した版との差分を示す）が使う。
# 「差が無い」を誤って返すと、内容の変わった計画で承認を引き継ぐことになるため、差を見落とす向きの誤りを先に確かめる。
import copy
from pathlib import Path

import pytest

from conftest import load_ledger

REAL_ROOT = Path(__file__).resolve().parents[2]
ledger_module = load_ledger(REAL_ROOT / "tools" / "ledger.py", "ledger_plan_diff_under_test")
diff = ledger_module._diff_plan_elements
changed_fields = ledger_module._changed_fields
fingerprint = ledger_module._entity_fingerprint


def fu(fu_id="FU-100-01", **fields) -> dict:
    return {"id": fu_id, "feature_id": "FUNC-100", "name": "画面の操作", "objective": "一覧を表示する",
            "source_requirements": ["REQ-001"], **fields}


def tc(tc_id="UT-100", **fields) -> dict:
    return {"id": tc_id, "functional_unit_id": "FU-100-01", "viewpoint": "正常系", "applicability": "applicable",
            "condition": "一覧を開く", "expected_result": "一覧が出る", **fields}


def task(task_id="DEV-100-01", verified_by=("UT-100",), **fields) -> dict:
    return {"id": task_id, "feature_id": "FUNC-100", "title": "実装", "objective": "目的", "status": "ready",
            "execution_mode": "headless", "depends_on": [], "allowed_scope": ["src/a.py"],
            "checklist": [{"id": f"{task_id}-C01", "description": "満たす", "required": True,
                           "verified_by": list(verified_by)}], **fields}


def plan(*elements: dict) -> dict:
    return {e["id"]: e for e in elements}


# ---------- 差が無い ----------


def test_an_equal_copy_of_the_plan_has_no_difference():
    before = plan(fu(), tc(), task())

    assert diff(before, copy.deepcopy(before)) == {"added": [], "removed": [], "changed": {}}


def test_fields_written_by_the_ledger_do_not_count_as_a_change():
    """status・実行結果・検査の記録は、ledger.py だけが書く。計画の中身の変化ではない。"""
    before = plan(fu(), tc(), task())
    after = plan(fu(), tc(execution_result="passed", preparation_status="done"),
                 task(status="completed", contract_check={"status": "ok", "detail": [], "checked_at": "x"}))

    assert diff(before, after) == {"added": [], "removed": [], "changed": {}}


def test_the_order_of_keys_is_not_a_change():
    a = {"id": "UT-1", "condition": "x", "expected_result": "y"}
    b = {"expected_result": "y", "condition": "x", "id": "UT-1"}

    assert diff({"UT-1": a}, {"UT-1": b})["changed"] == {}


# ---------- 差がある ----------


def test_added_removed_and_changed_elements_are_listed_with_the_changed_fields():
    before = plan(fu(), tc("UT-100"), tc("UT-101"), task("DEV-100-01"))
    after = plan(fu(objective="別の目的"), tc("UT-100", expected_result="別", condition="別"), tc("UT-102"),
                 task("DEV-100-01"))

    assert diff(before, after) == {"added": ["UT-102"], "removed": ["UT-101"],
                                   "changed": {"FU-100-01": ["objective"], "UT-100": ["condition", "expected_result"]}}


def test_a_field_that_appears_or_disappears_is_a_change():
    before = plan(tc("UT-100"), tc("UT-101", decision_refs=["DEC-100"]))
    after = plan(tc("UT-100", decision_refs=["DEC-100"]), tc("UT-101"))

    assert diff(before, after)["changed"] == {"UT-100": ["decision_refs"], "UT-101": ["decision_refs"]}


def test_an_absent_field_and_an_empty_list_are_different():
    """計画の指紋は、項目が無いことと空のリストを区別する。差を、指紋と同じ側に倒す（見落とさない）。"""
    before = plan(task("DEV-100-01"))
    after = copy.deepcopy(before)
    del after["DEV-100-01"]["depends_on"]

    assert diff(before, after)["changed"] == {"DEV-100-01": ["depends_on"]}


def test_the_order_of_a_list_is_a_change():
    before = plan(task("DEV-100-01", verified_by=("UT-100", "UT-101")))
    after = plan(task("DEV-100-01", verified_by=("UT-101", "UT-100")))

    assert diff(before, after)["changed"] == {"DEV-100-01": ["checklist"]}


def test_a_change_of_a_value_inside_a_nested_list_is_found():
    before = plan(task("DEV-100-01"))
    after = copy.deepcopy(before)
    after["DEV-100-01"]["checklist"][0]["required"] = False

    assert diff(before, after)["changed"] == {"DEV-100-01": ["checklist"]}


# ---------- 入力 ----------


@pytest.mark.parametrize("side", ["before", "after"])
def test_an_element_that_is_not_a_dict_stops_the_comparison(side):
    """台帳から読めなかった要素（None）を、黙って「差が無い」にしない。"""
    good = plan(tc("UT-100"))
    broken = {"UT-100": None}

    with pytest.raises(ValueError, match="UT-100"):
        diff(*((broken, good) if side == "before" else (good, broken)))


# ---------- 計画の指紋との対応 ----------


@pytest.mark.parametrize("make_after", [
    lambda e: e,                                                  # 同じ
    lambda e: {**e, "status": "completed"},                       # ledger.py だけが書く項目
    lambda e: {**e, "execution_result": "passed"},
    lambda e: {**e, "condition": "別の条件"},                      # 中身
    lambda e: {k: v for k, v in e.items() if k != "condition"},   # 項目が消える
    lambda e: {**e, "decision_refs": ["DEC-100"]},                # 項目が増える
    lambda e: {**e, "decision_refs": []},                         # 空のリストが増える
])
def test_the_fingerprint_differs_exactly_when_a_field_differs(make_after):
    """承認した時点の指紋（4-1）と、項目の比べ方（この関数）が、同じ要素について食い違わない。"""
    before = tc("UT-100")
    after = make_after(copy.deepcopy(before))

    assert (fingerprint(before) != fingerprint(after)) == bool(changed_fields(before, after))
