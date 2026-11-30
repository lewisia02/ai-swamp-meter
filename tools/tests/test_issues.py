# 案件の課題の一覧（`ledger.py issues`）のテスト。
#
# 読むだけのコマンド：未決事項の管理表と台帳から、閉じていない問題点を1行1件にまとめ、runs/reports/issues.yaml にも書く。
# - 反応の確認を先に：5種類の元の記録と、指す先の無い待ちが、それぞれ1行になる
# - 閉じたものは載らない
# - 同じ話の記録（指摘 → TBD → 待ち、失敗した Task → 待ち）は1行にまとまり、related_ids・waiting に入る
#   （取り違えると、二重の行が出るか、問題点が消える）
# - 管理表を読めないときは「読めなかった」と出し、終了コード1（読めないことを「無い」と読まない）。ほかの種類は出す
# - 台帳・管理表を書き換えない
import hashlib
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from conftest import copy_tools, decision_register_path, write_empty_decision_register

REGISTER = """# 未決事項・意思決定管理表

## 意思決定

| ID | 決定内容 | 理由 | 決定日 | 決定者 | 承認区分 | 最終判断者の承認 | 関連項目 |
|---|---|---|---|---|---|---|---|

## 未決事項

| ID | 内容 | 担当 | 期限 | 状態 | 関連項目 |
|---|---|---|---|---|---|
| TBD-001 | 検索の上限件数を決める | STK-001 | コーディング工程 | Open | API-001 |
| TBD-002 | 閉じた件 | STK-001 | コーディング工程 | Closed（DEC-001） | API-002 |
"""


def ledger(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(root / "tools" / "ledger.py"), *args], cwd=root, capture_output=True,
                          encoding="utf-8", errors="replace", env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"})


def write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def feature(root: Path, fid: str, status: str = "executing", **extra) -> None:
    write_yaml(root / "ledger" / "features" / f"{fid}.yaml",
               {"feature_id": fid, "title": f"{fid}の機能", "status": status, "plan_version": 1, **extra})


def finding(root: Path, rid: str, *, severity="major", status="open", type="spec_conformance", triage=None) -> None:
    data = {"id": rid, "feature_id": "FUNC-100", "type": type, "severity": severity, "status": status, "description": f"{rid}の指摘"}
    if triage:
        data["triage"] = triage
    write_yaml(root / "ledger" / "review_findings" / f"{rid}.yaml", data)


def task(root: Path, tid: str, status: str) -> None:
    write_yaml(root / "ledger" / "tasks" / f"{tid}.yaml", {"id": tid, "feature_id": "FUNC-100", "title": f"{tid}の作業", "status": status})


def wait(root: Path, wid: str, kind: str, target_kind: str, target: str, answer: str | None = None) -> None:
    write_yaml(root / "ledger" / "waits" / f"{wid}.yaml", {
        "id": wid, "kind": kind, "stop_reason": None, "stage": None, "target": {"kind": target_kind, "id": target},
        "opened_at": "2026-11-11T10:00:00+09:00", "answers": [], "answer_ref": answer, "answered_at": None,
        "support": "none", "chosen_move": None, "role": None, "note": None})


def handover_it(root: Path, tc_id: str, taken: bool) -> None:
    write_yaml(root / "ledger" / "functional_units" / "FU-100-01.yaml", {"id": "FU-100-01", "feature_id": "FUNC-100"})
    write_yaml(root / "ledger" / "test_cases" / f"{tc_id}.yaml", {
        "id": tc_id, "functional_unit_id": "FU-100-01", "test_level": "integration", "applicability": "deferred",
        "condition": f"{tc_id}：画面からAPIまで通す"})
    if taken:
        feature(root, "INT-001", status="planning")
        write_yaml(root / "ledger" / "functional_units" / "FU-INT-001-01.yaml", {"id": "FU-INT-001-01", "feature_id": "INT-001"})
        write_yaml(root / "ledger" / "test_cases" / f"{tc_id}-INT.yaml", {
            "id": f"{tc_id}-INT", "functional_unit_id": "FU-INT-001-01", "test_level": "integration",
            "applicability": "applicable", "origin_test_case_id": tc_id, "condition": "取り込んだ"})


@pytest.fixture()
def repo(tmp_path):
    copy_tools(tmp_path / "tools")
    # フォームが作る管理表は、未決事項の表を必ず持ち、項目が無いときは空の初期行を置く（project-definition-form.html）。
    # 表が無いのは「読めない」側（下の読めないときのテスト）
    write_empty_decision_register(tmp_path)
    with decision_register_path(tmp_path).open("a", encoding="utf-8", newline="\n") as f:
        f.write("\n## 未決事項\n\n| ID | 内容 | 担当 | 期限 | 状態 | 関連項目 |\n|---|---|---|---|---|---|\n"
                "| TBD-001 |  |  |  | Open |  |\n")
    assert ledger(tmp_path, "init").returncode == 0
    feature(tmp_path, "FUNC-100")
    return tmp_path


def run_issues(root: Path, expect_rc: int = 0) -> tuple[str, dict]:
    result = ledger(root, "issues")
    assert result.returncode == expect_rc, result.stdout + result.stderr
    data = yaml.safe_load((root / "runs" / "reports" / "issues.yaml").read_text(encoding="utf-8"))
    return result.stdout, data


def by_id(data: dict) -> dict[str, dict]:
    ids = [i["ledger_id"] for i in data["issues"]]
    assert len(ids) == len(set(ids)), f"同じ ID の行が2つある：{ids}"
    return {i["ledger_id"]: i for i in data["issues"]}


# ---------- 反応の確認 ----------

def test_each_kind_of_open_record_becomes_one_row(repo):
    decision_register_path(repo).write_text(REGISTER, encoding="utf-8", newline="\n")
    finding(repo, "RVF-001")
    finding(repo, "RVF-002", severity="minor", type="unverified")
    task(repo, "DEV-100-01", "failed")
    handover_it(repo, "IT-001", taken=False)
    feature(repo, "FUNC-200", status="closed", process_version=1)
    wait(repo, "WAIT-001", "plan_approval", "feature", "FUNC-100")

    text, data = run_issues(repo)
    rows = by_id(data)

    assert {k: rows[k]["kind"] for k in rows} == {
        "TBD-001": "decision", "RVF-001": "finding", "RVF-002": "finding", "DEV-100-01": "task",
        "IT-001": "handover", "FUNC-200": "legacy", "WAIT-001": "wait"}
    assert rows["RVF-001"]["parent"] == "FUNC-100" and rows["IT-001"]["parent"] == "FUNC-100"
    assert rows["WAIT-001"]["related_ids"] == ["FUNC-100"] and rows["WAIT-001"]["opened_at"]
    assert rows["TBD-001"]["source"].endswith("未決事項・意思決定管理表.md")
    assert rows["DEV-100-01"]["source"] == "ledger/tasks/DEV-100-01.yaml"
    for row in rows.values():      # チケットへ写すときの項目がそろっている
        assert row["title"] and row["close_when"] and row["close_by"]
        assert set(row) == {"ledger_id", "kind", "title", "parent", "source", "close_when", "close_by", "related_ids", "waiting", "opened_at"}
    assert "全7件" in text and "検索の上限件数を決める" in text and data["unreadable"] == []


# ---------- 閉じたものは載らない ----------

def test_closed_records_are_left_out(repo):
    decision_register_path(repo).write_text(REGISTER, encoding="utf-8", newline="\n")
    finding(repo, "RVF-010", status="resolved")
    finding(repo, "RVF-011", severity="minor")                      # 軽微は課題にしない
    finding(repo, "RVF-012", status="accepted")
    task(repo, "DEV-100-02", "completed")
    handover_it(repo, "IT-002", taken=True)
    feature(repo, "FUNC-201", status="closed", process_version=1, legacy={"decision": "accepted"})
    wait(repo, "WAIT-002", "plan_approval", "feature", "FUNC-100", answer="plan-gate:FUNC-100")

    _, data = run_issues(repo)

    assert set(by_id(data)) == {"TBD-001"}                           # TBD-002 は Closed


# ---------- 同じ話の記録は1行 ----------

def test_a_design_gap_finding_its_tbd_and_the_waits_become_one_row(repo):
    decision_register_path(repo).write_text(REGISTER, encoding="utf-8", newline="\n")
    finding(repo, "RVF-020", triage={"action": "design_gap", "reason": "設計に無い", "ref": "TBD-001"})
    wait(repo, "WAIT-010", "design_gap", "decision", "TBD-001")
    wait(repo, "WAIT-011", "accept_major", "review_finding", "RVF-020")

    _, data = run_issues(repo)
    rows = by_id(data)

    assert set(rows) == {"TBD-001"}
    assert rows["TBD-001"]["related_ids"] == ["RVF-020"]
    assert [w["id"] for w in rows["TBD-001"]["waiting"]] == ["WAIT-010", "WAIT-011"]


def test_a_failed_task_and_its_wait_become_one_row(repo):
    task(repo, "DEV-100-03", "failed")
    wait(repo, "WAIT-020", "failure_final", "task", "DEV-100-03")

    _, data = run_issues(repo)
    rows = by_id(data)

    assert set(rows) == {"DEV-100-03"} and rows["DEV-100-03"]["waiting"] == [{"id": "WAIT-020", "kind": "failure_final"}]


def test_a_design_gap_finding_whose_ref_is_a_decision_stays_its_own_row(repo):
    # 決定（DEC）になった後も指摘が開いていれば、指摘を元にした行（未決事項の行は無い）
    finding(repo, "RVF-030", triage={"action": "design_gap", "reason": "決めた", "ref": "DEC-009"})

    _, data = run_issues(repo)

    assert set(by_id(data)) == {"RVF-030"}


def test_the_empty_placeholder_row_of_the_form_is_not_an_issue(repo):
    # フォームの空の初期行（TBD-001、状態 Open、内容が空）だけの管理表は、課題0件で、読めた扱い
    text, data = run_issues(repo)
    assert data["issues"] == [] and data["unreadable"] == [] and "全0件" in text


# ---------- 読めないときは黙らない ----------

@pytest.mark.parametrize("broken", ["missing_file", "no_tbd_table"])
def test_an_unreadable_register_is_reported_and_the_other_kinds_are_still_listed(repo, broken):
    if broken == "missing_file":
        decision_register_path(repo).unlink()
    else:
        write_empty_decision_register(repo)                        # 意思決定の表だけで、未決事項の表が無い
    task(repo, "DEV-100-04", "failed")

    text, data = run_issues(repo, expect_rc=1)

    assert "読めなかった" in text and data["unreadable"] and "未決事項" in data["unreadable"][0]
    assert set(by_id(data)) == {"DEV-100-04"}


# ---------- 読むだけ ----------

def test_issues_changes_nothing_in_the_ledger_or_the_register(repo):
    decision_register_path(repo).write_text(REGISTER, encoding="utf-8", newline="\n")
    finding(repo, "RVF-040")
    wait(repo, "WAIT-030", "plan_approval", "feature", "FUNC-100")

    def digest() -> dict[str, str]:
        files = list((repo / "ledger").rglob("*.yaml")) + [decision_register_path(repo)]
        return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}

    before = digest()
    run_issues(repo)
    assert digest() == before
