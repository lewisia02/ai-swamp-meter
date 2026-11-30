# 計画を承認した時点の指紋を残し（plan-gate --approve）、前回承認した版との差分を仕様書に示すことのテスト（1' 4-1）。
#
# 残すもの：Feature の approved_plan（最後に承認した版の、要素ごと・項目ごとの指紋）と、承認の記録 plan_gates[] の plan_diff
# （その承認で、前回承認した版から変わった要素）。前の承認に指紋が無いときは、差分を出せないことを明示する（全件を示す）。
# 差分の計算は `_diff_plan_elements` の1つ（敵対検証の `_plan_diff` もそれを使う）。
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from conftest import copy_tools, load_ledger, patch_ledger, write_empty_decision_register

REAL_ROOT = Path(__file__).resolve().parents[2]
SPEC = Path("docs/06_Testing/01_Unit/単体テスト仕様書_FUNC-100.md")
HEADING = "前回承認した版からの差分"


def ledger(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(root / "tools" / "ledger.py"), *args],
        cwd=root, capture_output=True, encoding="utf-8", errors="replace",
        env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"},
    )


def write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def read_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def feature_path(root: Path) -> Path:
    return root / "ledger" / "features" / "FUNC-100.yaml"


@pytest.fixture()
def repo(tmp_path):
    tools_dst = tmp_path / "tools"
    tools_dst.mkdir()
    copy_tools(tools_dst)
    write_empty_decision_register(tmp_path)
    ledger(tmp_path, "init")
    write_yaml(feature_path(tmp_path), {
        "feature_id": "FUNC-100", "title": "テスト機能", "status": "planning", "plan_version": 1,
        "source_requirements": ["REQ-001"], "functional_units": ["FU-100-01"], "design_elements": ["SCR-005"],
        "selection": {"selected_by": "STK-004", "selected_at": "2026-10-01T00:00:00+09:00"},
        "adversary": {"checked_version": 1},
    })
    write_yaml(tmp_path / "ledger" / "functional_units" / "FU-100-01.yaml", {
        "id": "FU-100-01", "feature_id": "FUNC-100", "name": "画面の操作", "objective": "テスト", "source_requirements": ["REQ-001"]})
    write_yaml(tmp_path / "ledger" / "test_cases" / "UT-901.yaml", {
        "id": "UT-901", "functional_unit_id": "FU-100-01", "viewpoint": "正常系", "applicability": "applicable",
        "condition": "要確認を付ける", "expected_result": "結果が未選択になる"})
    for task_id in ("TST-100-01", "DEV-100-01"):
        write_yaml(tmp_path / "ledger" / "tasks" / f"{task_id}.yaml", {
            "id": task_id, "feature_id": "FUNC-100", "title": "Task", "objective": "テスト", "status": "ready",
            "execution_mode": "headless", "functional_units": ["FU-100-01"],
            "checklist": [{"id": f"{task_id}-C01", "required": True, "verified_by": ["review"]}]})
    return tmp_path


def approve(root: Path) -> subprocess.CompletedProcess:
    made = ledger(root, "unit-spec", "FUNC-100")
    assert made.returncode == 0, made.stderr
    return ledger(root, "plan-gate", "FUNC-100", "--approve", "--by", "STK-004")


def replan(root: Path, **test_case_changes) -> None:
    """承認後に計画を直したことにする：Test Case を変え、計画の版を上げ、計画中に戻す（import-plan の結果と同じ状態）。"""
    tc_path = root / "ledger" / "test_cases" / "UT-901.yaml"
    tc = read_yaml(tc_path)
    tc.update(test_case_changes)
    write_yaml(tc_path, tc)
    feature = read_yaml(feature_path(root))
    feature.update({"status": "planning", "plan_version": feature["plan_version"] + 1})
    feature["adversary"] = {"checked_version": feature["plan_version"]}
    write_yaml(feature_path(root), feature)


def spec_text(root: Path) -> str:
    return (root / SPEC).read_text(encoding="utf-8")


def section(text: str) -> str:
    """見出し HEADING から、次の同じ階層以上の見出しの前まで。"""
    start = text.index(HEADING)
    start = text.rindex("\n", 0, start) + 1
    level = len(text[start:].split(" ", 1)[0])
    rest = text[start:].splitlines()[1:]
    body = []
    for line in rest:
        if line.startswith("#") and len(line.split(" ", 1)[0]) <= level:
            break
        body.append(line)
    return "\n".join(body)


# ---------- 承認で指紋を残す ----------


def test_the_first_approval_records_the_fingerprints_and_no_diff(repo: Path):
    result = approve(repo)

    assert result.returncode == 0, result.stderr
    feature = read_yaml(feature_path(repo))
    assert feature["status"] == "executing"
    assert set(feature["approved_plan"]) == {"fingerprints"}
    assert sorted(feature["approved_plan"]["fingerprints"]) == ["DEV-100-01", "FU-100-01", "TST-100-01", "UT-901"]
    # 項目ごとの指紋。ledger.py だけが書く項目（status）は含まない
    assert "status" not in feature["approved_plan"]["fingerprints"]["DEV-100-01"]
    assert set(feature["approved_plan"]["fingerprints"]["UT-901"]) == {
        "id", "functional_unit_id", "viewpoint", "applicability", "condition", "expected_result"}
    assert "plan_diff" not in feature["plan_gates"][-1]  # 比べる前の版が無い


def test_a_rejection_does_not_replace_the_recorded_fingerprints(repo: Path):
    approve(repo)
    before = read_yaml(feature_path(repo))["approved_plan"]
    replan(repo, condition="変えた条件")

    ledger(repo, "unit-spec", "FUNC-100")
    result = ledger(repo, "plan-gate", "FUNC-100", "--reject", "--by", "STK-004")

    assert result.returncode == 0, result.stderr
    feature = read_yaml(feature_path(repo))
    assert feature["approved_plan"] == before
    assert "plan_diff" not in feature["plan_gates"][-1]


def test_a_failed_approval_does_not_record_fingerprints(repo: Path):
    write_yaml(repo / "ledger" / "features" / "FUNC-100.yaml", {**read_yaml(feature_path(repo)), "adversary": {}})

    result = approve(repo)

    assert result.returncode == 1
    assert "approved_plan" not in read_yaml(feature_path(repo))


def test_the_second_approval_records_which_fields_changed(repo: Path):
    approve(repo)
    replan(repo, condition="変えた条件")

    result = approve(repo)

    assert result.returncode == 0, result.stderr
    feature = read_yaml(feature_path(repo))
    assert feature["plan_gates"][-1]["plan_diff"] == {"added": [], "removed": [], "changed": {"UT-901": ["condition"]}}
    # 記録した Feature が Schema に合う（Schema は追加の項目を許さない。許さないことも、同じ検査で確かめる）
    errors = ledger_module.validate_against_schema(feature, "feature", "FUNC-100")
    assert not [e for e in errors if "approved_plan" in e or "plan_diff" in e], errors
    bad = {**feature, "approved_plan": {"fingerprints": {}, "extra": 1}}
    assert any("extra" in e for e in ledger_module.validate_against_schema(bad, "feature", "FUNC-100"))


def test_an_added_and_a_removed_element_are_recorded(repo: Path):
    approve(repo)
    write_yaml(repo / "ledger" / "test_cases" / "UT-902.yaml", {
        "id": "UT-902", "functional_unit_id": "FU-100-01", "viewpoint": "異常系", "applicability": "applicable",
        "condition": "追加", "expected_result": "エラー"})
    (repo / "ledger" / "tasks" / "DEV-100-01.yaml").unlink()
    replan(repo)

    result = approve(repo)

    assert result.returncode == 0, result.stderr
    diff = read_yaml(feature_path(repo))["plan_gates"][-1]["plan_diff"]
    assert diff == {"added": ["UT-902"], "removed": ["DEV-100-01"], "changed": {}}


def test_an_approval_with_no_change_records_an_empty_diff(repo: Path):
    approve(repo)
    replan(repo)

    result = approve(repo)

    assert result.returncode == 0, result.stderr
    assert read_yaml(feature_path(repo))["plan_gates"][-1]["plan_diff"] == {"added": [], "removed": [], "changed": {}}


def test_an_approval_after_an_older_one_without_fingerprints_records_no_diff(repo: Path):
    approve(repo)
    feature = read_yaml(feature_path(repo))
    del feature["approved_plan"]  # この仕組みの前に承認した Feature
    write_yaml(feature_path(repo), feature)
    replan(repo, condition="変えた条件")

    result = approve(repo)

    assert result.returncode == 0, result.stderr
    feature = read_yaml(feature_path(repo))
    assert "plan_diff" not in feature["plan_gates"][-1]
    assert "approved_plan" in feature  # 次の承認からは、比べられる
    body = section(spec_text(repo))  # 承認済みの仕様書：2回目の承認だが、比べる前の版が無いので「初回」ではない
    assert "差分を出せません" in body and "初回の承認" not in body


def test_the_draft_spec_lists_an_added_and_a_removed_element(repo: Path):
    approve(repo)
    write_yaml(repo / "ledger" / "test_cases" / "UT-902.yaml", {
        "id": "UT-902", "functional_unit_id": "FU-100-01", "viewpoint": "異常系", "applicability": "applicable",
        "condition": "追加", "expected_result": "エラー"})
    (repo / "ledger" / "tasks" / "DEV-100-01.yaml").unlink()
    replan(repo)

    ledger(repo, "unit-spec", "FUNC-100")

    rows = [line for line in section(spec_text(repo)).splitlines() if line.startswith("| ") and "---" not in line]
    assert rows == ["| 区分 | 要素 | 変わった項目 |", "| 増えた | UT-902 | - |", "| 消えた | DEV-100-01 | - |"]


def test_an_empty_recorded_plan_is_still_a_base():
    feature = {"approved_plan": {"plan_version": 1, "fingerprints": {}}}
    now = {"UT-1": {"condition": "0123456789abcdef"}}

    assert ledger_module._diff_from_approved(feature, now) == {"added": ["UT-1"], "removed": [], "changed": {}}
    assert ledger_module._diff_from_approved({}, now) is None


# ---------- 仕様書に差分を示す ----------


def test_the_draft_spec_before_the_first_approval_says_it_is_the_first_approval(repo: Path):
    assert ledger(repo, "unit-spec", "FUNC-100").returncode == 0

    body = section(spec_text(repo))

    assert "初回の承認" in body
    assert "UT-901" not in body  # 全件を並べない


def test_the_draft_spec_lists_what_changed_since_the_last_approval(repo: Path):
    approve(repo)
    write_yaml(repo / "ledger" / "test_cases" / "UT-902.yaml", {
        "id": "UT-902", "functional_unit_id": "FU-100-01", "viewpoint": "異常系", "applicability": "applicable",
        "condition": "追加", "expected_result": "エラー"})
    replan(repo, condition="変えた条件")

    assert ledger(repo, "unit-spec", "FUNC-100").returncode == 0

    rows = [line for line in section(spec_text(repo)).splitlines() if line.startswith("| ") and "---" not in line]
    assert rows == ["| 区分 | 要素 | 変わった項目 |", "| 増えた | UT-902 | - |", "| 変わった | UT-901 | condition |"]
    assert "DEV-100-01" not in section(spec_text(repo))  # 変わっていない要素は並べない


def test_the_draft_spec_says_when_nothing_changed(repo: Path):
    approve(repo)
    replan(repo)

    ledger(repo, "unit-spec", "FUNC-100")

    assert "変わっていません" in section(spec_text(repo))


def test_the_draft_spec_says_the_diff_cannot_be_shown_when_the_last_approval_has_no_fingerprints(repo: Path):
    approve(repo)
    feature = read_yaml(feature_path(repo))
    del feature["approved_plan"]
    write_yaml(feature_path(repo), feature)
    replan(repo, condition="変えた条件")

    ledger(repo, "unit-spec", "FUNC-100")

    body = section(spec_text(repo))
    assert "差分を出せません" in body and "全件" in body
    assert "初回の承認" not in body


def test_the_approved_spec_shows_the_diff_of_that_approval(repo: Path):
    approve(repo)
    replan(repo, condition="変えた条件")

    approve(repo)

    rows = [line for line in section(spec_text(repo)).splitlines() if line.startswith("| ") and "---" not in line]
    assert rows == ["| 区分 | 要素 | 変わった項目 |", "| 変わった | UT-901 | condition |"]
    assert "status: approved" in spec_text(repo)


def test_the_integration_spec_also_has_the_section(repo: Path):
    write_yaml(repo / "ledger" / "features" / "INT-001.yaml", {
        "feature_id": "INT-001", "title": "結合", "status": "planning", "plan_version": 1,
        "source_requirements": ["REQ-001"], "functional_units": ["FU-INT-001-01"], "design_elements": [],
        "selection": {"selected_by": "STK-004", "selected_at": "2026-10-01T00:00:00+09:00"},
    })
    write_yaml(repo / "ledger" / "functional_units" / "FU-INT-001-01.yaml", {
        "id": "FU-INT-001-01", "feature_id": "INT-001", "name": "つなぎ目", "objective": "テスト", "source_requirements": ["REQ-001"]})

    result = ledger(repo, "unit-spec", "INT-001")

    assert result.returncode == 0, result.stderr
    text = next((repo / "docs").rglob("結合テスト仕様書.md")).read_text(encoding="utf-8")
    assert "初回の承認" in section(text)


# ---------- 差分の計算は1つ ----------


ledger_module = load_ledger(REAL_ROOT / "tools" / "ledger.py", "ledger_plan_approval_diff_under_test")


def test_the_adversary_diff_uses_the_same_calculation_and_keeps_its_shape(monkeypatch):
    previous = {"A": "1", "B": "2", "C": "3"}
    feature = {"adversary": {"fingerprints": previous}}
    now = {"A": {"id": "A"}, "B": {"id": "B"}, "D": {"id": "D"}}
    fingerprints = {"A": "1", "B": "changed", "D": "4"}
    patch_ledger(monkeypatch, ledger_module, "_plan_entities", lambda feature_id, f: now)
    patch_ledger(monkeypatch, ledger_module, "_entity_fingerprint", lambda e: fingerprints[e["id"]])

    assert ledger_module._plan_diff("F", feature) == {"changed": ["B"], "added": ["D"], "removed": ["C"]}
    assert ledger_module._plan_diff("F", {"adversary": {}}) is None


def test_field_fingerprints_change_with_one_field_only():
    a = {"id": "X", "condition": "a", "expected_result": "b", "status": "ready"}
    b = {**a, "condition": "changed", "status": "completed"}

    fa = ledger_module._plan_field_fingerprints({"X": a})["X"]
    fb = ledger_module._plan_field_fingerprints({"X": b})["X"]

    assert set(fa) == {"id", "condition", "expected_result"}
    assert [k for k in fa if fa[k] != fb[k]] == ["condition"]


def test_field_fingerprints_reject_a_non_dict_element():
    with pytest.raises(ValueError):
        ledger_module._plan_field_fingerprints({"X": None})
