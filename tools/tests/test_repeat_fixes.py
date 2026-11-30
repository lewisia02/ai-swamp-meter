"""前の周までに直した要素の集計（domain/repeat_fixes.py と `ledger.py next <FUNC>`）。

機械の集計なので、正解は入力から手で決められる。「直す」以外の仕分け・同じ周の直し・粗い要素を数えないことを、数える入力と並べて確かめる。"""
import test_integration_readiness
from test_integration_readiness import ledger, put_feature
from test_next_move import row_of
from test_progress_data import put, put_task

from conftest import seed_fact_check

tmp_repo = test_integration_readiness.repo   # フィクスチャ（pytest はモジュールの属性の名前で見つける）


def finding(root, rid, targets, action=None, **fields):
    data = {"id": rid, "feature_id": "FUNC-101", "type": "spec_gap", "severity": "minor", "status": "open",
            "review_point": "plan_adversary", "description": "d", "targets": targets, **fields}
    if action:
        data["triage"] = {"action": action, "reason": "r"}
    put(root, "review_findings", rid, **data)


def planning(root, *rounds):
    put_feature(root, "FUNC-101", status="planning", adversary={"checked_version": 1, "runs": [{"findings": list(r)} for r in rounds]})
    put_task(root, "DEV-101-01", "FUNC-101", "ready")
    put_task(root, "TST-101-01", "FUNC-101", "ready")


def repeats(root):
    return row_of(root, "FUNC-101")["repeat_fixes"]


def test_elements_fixed_in_earlier_rounds_are_listed_most_rounds_first(tmp_repo):
    planning(tmp_repo, ["RVF-001", "RVF-002"], ["RVF-003"], ["RVF-004", "RVF-005"])
    finding(tmp_repo, "RVF-001", ["UT-200"], "fix_test_design")
    finding(tmp_repo, "RVF-002", ["UT-100", "DEV-101-01"], "fix_plan")
    finding(tmp_repo, "RVF-003", ["UT-200"], "design_gap")
    finding(tmp_repo, "RVF-004", ["UT-100"])
    finding(tmp_repo, "RVF-005", ["UT-200", "DEV-101-01"])
    assert repeats(tmp_repo) == [
        "    - UT-200：2周で直した（周1 RVF-001、周2 RVF-003）。今回の指摘：RVF-005",
        "    - DEV-101-01：1周で直した（周1 RVF-002）。今回の指摘：RVF-005",
        "    - UT-100：1周で直した（周1 RVF-002）。今回の指摘：RVF-004",
    ]


def test_only_fix_triage_in_an_earlier_round_counts(tmp_repo):
    planning(tmp_repo, ["RVF-001", "RVF-002", "RVF-003"], ["RVF-004", "RVF-005", "RVF-006"])
    finding(tmp_repo, "RVF-001", ["UT-100"], "reject")                 # 直していない
    finding(tmp_repo, "RVF-002", ["UT-101"], "queue_mutation")         # 直していない
    finding(tmp_repo, "RVF-003", ["FU-101"], "fix_plan")               # FU は要素に数えない
    finding(tmp_repo, "RVF-004", ["UT-102"], "fix_plan")               # 同じ周の直しは「前の周」ではない
    finding(tmp_repo, "RVF-005", ["UT-100", "UT-101", "UT-102", "FU-101"])
    finding(tmp_repo, "RVF-006", ["UT-102"], "fix_test_design")
    assert repeats(tmp_repo) == []


def test_findings_that_do_not_await_triage_are_not_the_subject(tmp_repo):
    planning(tmp_repo, ["RVF-001"], ["RVF-002", "RVF-003", "RVF-004"])
    finding(tmp_repo, "RVF-001", ["UT-100", "UT-101", "UT-102", "UT-103"], "fix_plan")
    finding(tmp_repo, "RVF-002", ["UT-100"], type="unverified")
    finding(tmp_repo, "RVF-003", ["UT-101"], review_point="test_code_adversary")
    finding(tmp_repo, "RVF-004", ["UT-102"], "fix_plan")               # 仕分けた後（計画の承認の画面には出さない）
    finding(tmp_repo, "RVF-005", ["UT-103"])                           # 反応することの対照：周の記録に無い指摘は、記録のある周より後として数える
    assert repeats(tmp_repo) == ["    - UT-103：1周で直した（周1 RVF-001）。今回の指摘：RVF-005"]


def test_first_round_has_no_lines(tmp_repo):
    planning(tmp_repo, ["RVF-001"])
    finding(tmp_repo, "RVF-001", ["UT-100"])
    assert repeats(tmp_repo) == []


def test_round_record_without_ledger_row_is_shown_not_dropped(tmp_repo):
    planning(tmp_repo, ["RVF-001", "RVF-009"], ["RVF-002"])
    finding(tmp_repo, "RVF-001", ["UT-100"], "fix_plan")
    finding(tmp_repo, "RVF-002", ["UT-100"])
    assert repeats(tmp_repo) == ["    - UT-100：1周で直した（周1 RVF-001）。今回の指摘：RVF-002",
                             "    - 周の記録にあるのに台帳に無い指摘（数えていない）：RVF-009"]


def test_text_output_prints_the_heading_and_lines_only_when_there_are_lines(tmp_repo):
    planning(tmp_repo, ["RVF-001"], ["RVF-002"])
    finding(tmp_repo, "RVF-001", ["UT-100"], "fix_plan")
    finding(tmp_repo, "RVF-002", ["UT-100"], severity="major")
    seed_fact_check(tmp_repo, "RVF-002")
    out = ledger(tmp_repo, "next", "FUNC-101").stdout
    assert "前の周までに直したもの" in out and "UT-100：1周で直した（周1 RVF-001）。今回の指摘：RVF-002" in out
    finding(tmp_repo, "RVF-002", ["UT-100"], "fix_plan", severity="major")
    assert "前の周までに直したもの" not in ledger(tmp_repo, "next", "FUNC-101").stdout
