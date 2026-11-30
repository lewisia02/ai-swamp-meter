# import-plan が、計画に対応が無い決定（[gap]）を、取り込みの前に断ることの回帰テスト。
#
# 背景：結合テスト計画の取り込みで、決定の参照が足りない計画を取り込んでから [gap] に気づく、が同じ日に3回続いた
# （取り込んだ後は、台帳に版が残り、plan-gate・run-review で止まって、やり直しになる）。
# (1) 取り込む計画（台帳の計画に、同じIDの計画のものを置き換えたもの）に [gap] があれば、取り込みの前に断る（台帳は変えない）。
# (2) --check は、取り込まずに同じ検査だけを行う。
# (3) 計画に加える要素が無い決定は、--acknowledge-gap で「免除の予定」と明示すれば通る。明示は免除ではなく、plan-gate は
#     免除（--exempt-decision）が無い限り止まる。
# (4) 計画を持たないFeature（最初の取り込み）は対象にしない。管理表が読めないときは、「抜けなし」と読まずに止まる。
# 何も起きないのが正常な検査（拒否）なので、拒否される側を先に確かめる。
import re
from pathlib import Path

from test_decision_gates import REGISTER_PATH, ledger, read_yaml, repo, write_yaml  # noqa: F401  repo は fixture

ALL_REFS = ["DEC-001", "DEC-002", "DEC-006(1)", "DEC-006(2)"]
GAP_KEY = re.compile(r"\[gap\] (DEC-\d+(?:\(\d+\))?)")


def _fu(refs: list[str]) -> dict:
    fu = {"id": "FU-100-01", "feature_id": "FUNC-100", "name": "画面の操作", "objective": "テスト",
          "source_requirements": ["REQ-001"]}
    if refs:
        fu["source_decisions"] = refs
    return fu


def _tc(refs: list[str]) -> dict:
    # 実装で確かめるTest Caseは、Dev Taskとの対応の検査が要るので、この検査の対象外の形（not_applicable）にする
    tc = {"id": "UT-901", "functional_unit_id": "FU-100-01", "viewpoint": "正常系", "applicability": "not_applicable",
          "applicability_reason": "実装が無くても成り立つ", "applicability_reason_type": "holds_without_implementation",
          "condition": "要確認を付ける", "expected_result": "結果が未選択になる",
          "risk_level": "low", "generation_reason": "要件の対応", "test_level": "unit"}
    if refs:
        tc["decision_refs"] = refs
    return tc


def _plan(fu_refs: list[str], tc_refs: list[str]) -> dict:
    return {"feature_id": "FUNC-100", "feature_title": "テスト機能", "source_requirements": ["REQ-001"],
            "design_elements": ["SCR-005"], "functional_units": [_fu(fu_refs)], "dev_tasks": [], "test_tasks": [],
            "test_cases": [_tc(tc_refs)]}


def seed(root: Path, status: str = "planning", fu_refs: list[str] | None = None, tc_refs: list[str] | None = None) -> None:
    """SCR-005を実装するFeature（2026-10-01着手。関係する決定は DEC-001・002・006(1)(2)）と、台帳の計画。"""
    write_yaml(root / "ledger" / "features" / "FUNC-100.yaml", {
        "feature_id": "FUNC-100", "title": "テスト機能", "status": status, "plan_version": 1,
        "source_requirements": ["REQ-001"], "functional_units": ["FU-100-01"], "design_elements": ["SCR-005"],
        "selection": {"selected_by": "STK-004", "selected_at": "2026-10-01T00:00:00+09:00"},
    })
    write_yaml(root / "ledger" / "functional_units" / "FU-100-01.yaml", _fu(fu_refs or []))
    write_yaml(root / "ledger" / "test_cases" / "UT-901.yaml", _tc(tc_refs or []))


def import_plan(root: Path, plan: dict, *args: str):
    write_yaml(root / "plan.yaml", plan)
    return ledger(root, "import-plan", str(root / "plan.yaml"), *args)


def snapshot(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted((root / "ledger").rglob("*")) if p.is_file()}


def gap_keys(text: str) -> list[str]:
    return sorted(GAP_KEY.findall(text))


# ---------- (1) 取り込みの前に断る ----------


def test_a_plan_with_gaps_is_refused_and_the_ledger_is_unchanged(repo: Path):
    seed(repo)
    before = snapshot(repo)

    result = import_plan(repo, _plan([], []))

    assert result.returncode == 1
    assert gap_keys(result.stderr) == sorted(ALL_REFS)
    assert "--acknowledge-gap" in result.stderr and "decision_refs" in result.stderr     # 次の手が2つ書いてある
    assert snapshot(repo) == before
    assert not list(repo.rglob("*.tmp"))


def test_the_missing_side_is_named(repo: Path):
    seed(repo)

    result = import_plan(repo, _plan(ALL_REFS, ["DEC-001", "DEC-002", "DEC-006(1)"]))

    assert result.returncode == 1
    assert gap_keys(result.stderr) == ["DEC-006(2)"]
    assert "[gap] DEC-006(2)：Test Case" in result.stderr and "Functional Unit（source_decisions）" not in result.stderr


def test_a_decision_with_items_needs_every_item(repo: Path):
    seed(repo)

    result = import_plan(repo, _plan(["DEC-001", "DEC-002", "DEC-006(1)"], ["DEC-001", "DEC-002", "DEC-006(1)"]))

    assert result.returncode == 1 and gap_keys(result.stderr) == ["DEC-006(2)"]


def test_a_plan_that_maps_every_decision_is_imported(repo: Path):
    seed(repo)

    result = import_plan(repo, _plan(ALL_REFS, ALL_REFS))

    assert result.returncode == 0, result.stderr
    assert read_yaml(repo / "ledger" / "features" / "FUNC-100.yaml")["plan_version"] == 2
    assert read_yaml(repo / "ledger" / "functional_units" / "FU-100-01.yaml")["source_decisions"] == ALL_REFS


def test_the_plan_replaces_the_ledger_when_judging(repo: Path):
    """台帳の計画が全部の決定に対応していても、取り込む計画が参照を落としていれば、取り込んだ後は [gap] になる（断る）。"""
    seed(repo, fu_refs=ALL_REFS, tc_refs=ALL_REFS)

    result = import_plan(repo, _plan([], ALL_REFS))

    assert result.returncode == 1 and gap_keys(result.stderr) == sorted(ALL_REFS)
    assert "Functional Unit" in result.stderr


def test_an_exempted_decision_is_not_a_gap(repo: Path):
    seed(repo)
    path = repo / "ledger" / "features" / "FUNC-100.yaml"
    data = read_yaml(path)
    data["decision_exemptions"] = [{"id": "DEC-001", "reason": "計画に加える要素が無い", "approved_by": "STK-004", "approved_at": "x"}]
    write_yaml(path, data)

    result = import_plan(repo, _plan([], []))

    assert result.returncode == 1 and gap_keys(result.stderr) == ["DEC-002", "DEC-006(1)", "DEC-006(2)"]


def test_decisions_before_the_start_and_struck_out_decisions_are_not_gaps(repo: Path):
    seed(repo)

    result = import_plan(repo, _plan([], []))

    assert "DEC-003" not in result.stderr and "DEC-004" not in result.stderr and "DEC-005" not in result.stderr


# ---------- (2) --check ----------


def test_check_reports_the_gaps_and_writes_nothing(repo: Path):
    seed(repo)
    before = snapshot(repo)

    result = import_plan(repo, _plan([], []), "--check")

    assert result.returncode == 1 and gap_keys(result.stderr) == sorted(ALL_REFS)
    assert snapshot(repo) == before


def test_check_passes_without_importing(repo: Path):
    seed(repo)
    before = snapshot(repo)

    result = import_plan(repo, _plan(ALL_REFS, ALL_REFS), "--check")

    assert result.returncode == 0, result.stderr
    assert "--check" in result.stdout and "台帳には何も書いていません" in result.stdout
    assert snapshot(repo) == before
    assert not list(repo.rglob("*.tmp"))


def test_check_and_the_gaps_command_agree(repo: Path):
    """取り込む前に見た [gap] と、取り込んだ後の `gaps` が、同じ決定を挙げる（同じ判定を2か所に書かない）。"""
    seed(repo)
    plan = _plan(["DEC-001", "DEC-006(1)"], ["DEC-002", "DEC-006(1)"])
    checked = import_plan(repo, plan, "--check")
    assert checked.returncode == 1

    imported = import_plan(repo, plan, "--acknowledge-gap", "DEC-001,DEC-002,DEC-006")
    assert imported.returncode == 0, imported.stderr
    after = ledger(repo, "gaps")

    assert gap_keys(checked.stderr) == gap_keys(after.stdout + after.stderr) != []


# ---------- (3) --acknowledge-gap ----------


def test_an_acknowledged_gap_is_imported_and_recorded(repo: Path):
    seed(repo)

    result = import_plan(repo, _plan([], []), "--acknowledge-gap", "DEC-001,DEC-002,DEC-006")

    assert result.returncode == 0, result.stderr
    recorded = read_yaml(repo / "ledger" / "features" / "FUNC-100.yaml")["acknowledged_gaps"]
    assert recorded[0]["decisions"] == ["DEC-001", "DEC-002", "DEC-006"] and recorded[0]["plan_version"] == 2


def test_acknowledging_only_some_gaps_still_refuses_the_rest(repo: Path):
    seed(repo)
    before = snapshot(repo)

    result = import_plan(repo, _plan([], []), "--acknowledge-gap", "DEC-001")

    assert result.returncode == 1 and gap_keys(result.stderr) == ["DEC-002", "DEC-006(1)", "DEC-006(2)"]
    assert snapshot(repo) == before


def test_acknowledging_does_not_exempt_so_plan_gate_still_stops(repo: Path):
    """最重要：明示は免除ではない。免除（plan-gate --exempt-decision）をするまで、plan-gate は [gap] で止まる。"""
    seed(repo)
    assert import_plan(repo, _plan([], []), "--acknowledge-gap", "DEC-001,DEC-002,DEC-006").returncode == 0

    blocked = ledger(repo, "plan-gate", "FUNC-100", "--check")

    assert blocked.returncode == 1 and gap_keys(blocked.stderr + blocked.stdout) == sorted(ALL_REFS)
    approve = ledger(repo, "plan-gate", "FUNC-100", "--approve", "--by", "STK-004")
    assert approve.returncode == 1
    assert read_yaml(repo / "ledger" / "features" / "FUNC-100.yaml")["status"] == "planning"

    exempted = ledger(repo, "plan-gate", "FUNC-100", "--check", "--exempt-decision", "DEC-001,DEC-002,DEC-006",
                      "--exempt-reason", "計画に加える要素が無い")
    assert gap_keys(exempted.stderr + exempted.stdout) == []


def test_acknowledging_a_decision_that_is_not_a_gap_is_reported_and_not_recorded(repo: Path):
    seed(repo)

    result = import_plan(repo, _plan(ALL_REFS, ALL_REFS), "--acknowledge-gap", "DEC-001")

    assert result.returncode == 0, result.stderr
    assert "DEC-001 は、この計画では抜けではありません" in result.stdout
    assert "acknowledged_gaps" not in read_yaml(repo / "ledger" / "features" / "FUNC-100.yaml")


def test_acknowledge_gap_takes_decision_ids_only(repo: Path):
    seed(repo)
    before = snapshot(repo)

    for bad in ("TBD-001", "DEC-006(1)", "xxx"):
        result = import_plan(repo, _plan(ALL_REFS, ALL_REFS), "--acknowledge-gap", bad)
        assert result.returncode == 1 and "決定のID" in result.stderr, bad
    assert snapshot(repo) == before


# ---------- (4) 対象外・読めないとき ----------


def test_the_first_import_has_no_plan_to_judge(repo: Path):
    result = import_plan(repo, _plan([], []))

    assert result.returncode == 0, result.stderr
    assert read_yaml(repo / "ledger" / "features" / "FUNC-100.yaml")["plan_version"] == 1


def test_a_ready_feature_is_not_judged_either(repo: Path):
    seed(repo, status="ready")

    result = import_plan(repo, _plan([], []))

    assert result.returncode == 0, result.stderr


def test_an_unreadable_register_stops_instead_of_saying_there_are_no_gaps(repo: Path):
    seed(repo)
    (repo / REGISTER_PATH).write_text("# 管理表\n\n見出しの無い表\n", encoding="utf-8", newline="\n")
    before = snapshot(repo)

    result = import_plan(repo, _plan([], []))

    assert result.returncode == 1 and "意思決定管理表" in result.stderr
    assert snapshot(repo) == before
