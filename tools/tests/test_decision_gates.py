# 決定（DEC-*）の確認と計画への対応を、承認（plan-gate・human-gate）とレビュー（run-review）で検査することの回帰テスト。
#
# 背景：担当判断・事後報告の決定が、ユーザーに確認されないまま仕様として効いた。さらに、計画の途中で決まった
# 決定の一部が、FU・Test Caseに伝わらないまま実装・レビューが進んだ。
# (1) Featureに関係する確認待ちの決定は、承認の際に --confirm-decision で確認するまで通さない。
# (2) Featureの着手以降の決定は、FUのsource_decisionsとTest Caseのdecision_refsの両方に対応が無ければ[gap]とし、
#     plan-gate・run-reviewを止める。免除はユーザーが --exempt-decision と理由で行う。
#     本文が(1)(2)…の項目に分かれた決定は項目ごとに対応を求める（DEC-006(2)）。一部の項目だけの参照では通さない。
# (3) FU・Test Caseが参照する決定の本文を、Context Packに入れる。
#
# 何も起きないのが正常な検査（承認の拒否）なので、「拒否される」側を先に確かめる。
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REAL_ROOT = Path(__file__).resolve().parents[2]
REGISTER_PATH = Path("docs/01_Management/01_ScheduleProgress/未決事項・意思決定管理表.md")

REGISTER = """# 未決事項・意思決定管理表

## 意思決定

| ID | 決定内容 | 理由 | 決定日 | 決定者 | 承認区分 | 最終判断者の承認 | 関連項目 |
|---|---|---|---|---|---|---|---|
| DEC-001 | 要確認を付けたら結果を未選択に戻す | 細部 | 2026-10-01 | メインセッション | 担当判断（細部） | 要（細部の確認。事後にユーザーへ報告） | REQ-001、SCR-005 |
| DEC-002 | 一覧の既定の並びは締切日の昇順 | 選択 | 2026-10-01 | STK-004 | ユーザー選択（STK-004） | 不要（ユーザーが選択） | SCR-005 |
| DEC-003 | 着手より前の決定 | 設計 | 2026-09-01 | STK-004 | 個別承認 | 承認済み（2026-09-01・STK-004） | SCR-005 |
| DEC-004 | ~~撤回した決定~~ | 撤回 | 2026-10-01 | STK-004 | 個別承認 | 承認済み（2026-10-01・STK-004） | SCR-005 |
| DEC-005 | 別の機能の決定 | 別 | 2026-10-01 | STK-004 | 個別承認 | 承認済み（2026-10-01・STK-004） | API-999 |
| DEC-006 | (1)進行中の行は太字にする。(2)期限超過の行は赤くする | 見やすさ | 2026-10-01 | STK-004 | ユーザー選択（STK-004） | 不要（ユーザーが選択） | SCR-005 |

## 未決事項

| ID | 内容 | 担当 | 期限 | 状態 | 関連項目 |
|---|---|---|---|---|---|
"""


@pytest.fixture()
def repo(tmp_path):
    tools_dst = tmp_path / "tools"
    tools_dst.mkdir()
    from conftest import copy_tools

    copy_tools(tools_dst)
    register = tmp_path / REGISTER_PATH
    register.parent.mkdir(parents=True)
    register.write_text(REGISTER, encoding="utf-8", newline="\n")
    ledger(tmp_path, "init")
    return tmp_path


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


def register_text(root: Path) -> str:
    return (root / REGISTER_PATH).read_text(encoding="utf-8")


def seed(root: Path, status: str, fu_decisions: list[str], tc_decisions: list[str]) -> None:
    """SCR-005を実装するFeature（2026-10-01着手）・FU・Test Case・Task。plan-gate・human-gateの他の前提は満たす。"""
    task_status = "completed" if status in ("executing", "human_review") else "ready"
    write_yaml(root / "ledger" / "features" / "FUNC-100.yaml", {
        "feature_id": "FUNC-100", "title": "テスト機能", "status": status, "plan_version": 1,
        "source_requirements": ["REQ-001"], "functional_units": ["FU-100-01"], "design_elements": ["SCR-005"],
        "selection": {"selected_by": "STK-004", "selected_at": "2026-10-01T00:00:00+09:00"},
        "unit_spec": {"path": "docs/06_Testing/01_Unit/単体テスト仕様書_FUNC-100.md", "plan_version": 1,
                      "generated_at": "2026-10-01T00:00:00+09:00"},
        # 計画の承認の前提（今の計画の版に対する敵対検証）。このテストの確かめたい中身ではないので、済みにしておく
        "adversary": {"checked_version": 1},
    })
    fu = {"id": "FU-100-01", "feature_id": "FUNC-100", "name": "画面の操作", "objective": "テスト",
          "source_requirements": ["REQ-001"]}
    if fu_decisions:
        fu["source_decisions"] = fu_decisions
    write_yaml(root / "ledger" / "functional_units" / "FU-100-01.yaml", fu)
    tc = {"id": "UT-901", "functional_unit_id": "FU-100-01", "viewpoint": "正常系", "applicability": "applicable",
          "condition": "要確認を付ける", "expected_result": "結果が未選択になる"}
    if tc_decisions:
        tc["decision_refs"] = tc_decisions
    write_yaml(root / "ledger" / "test_cases" / "UT-901.yaml", tc)
    for task_id in ("TST-100-01", "DEV-100-01"):
        write_yaml(root / "ledger" / "tasks" / f"{task_id}.yaml", {
            "id": task_id, "feature_id": "FUNC-100", "title": "テストTask", "objective": "テスト",
            "status": task_status, "execution_mode": "headless", "functional_units": ["FU-100-01"],
            "checklist": [{"id": f"{task_id}-C01", "required": True, "verified_by": ["review"]}],
        })
    for i, task_id in enumerate(("TST-100-01", "DEV-100-01"), start=1):
        write_yaml(root / "ledger" / "evidence" / f"EVD-00{i}.yaml", {
            "evidence_id": f"EVD-00{i}", "claim": f"{task_id}-C01", "subject_revision": "abc1234",
            "method": "manual_review", "result": "passed", "artifact_refs": ["src/x.py"],
            "validity": "valid", "related_checklist_id": f"{task_id}-C01",
        })
    retro = root / "docs" / "05_Development" / "03_Notes" / "実装後の振り返り_FUNC-100.md"
    retro.parent.mkdir(parents=True, exist_ok=True)
    retro.write_text("記入済みの振り返り", encoding="utf-8")


ITEMS = ["DEC-006(1)", "DEC-006(2)"]
FULLY_MAPPED = (["DEC-001", "DEC-002", *ITEMS], ["DEC-001", "DEC-002", *ITEMS])


# ---------- plan-gate：確認待ちの決定（反応することを先に確かめる） ----------


def test_plan_gate_is_blocked_by_an_unconfirmed_decision_and_shows_its_body(repo: Path):
    seed(repo, "planning", *FULLY_MAPPED)
    before = register_text(repo)

    result = ledger(repo, "plan-gate", "FUNC-100", "--approve", "--by", "STK-004")

    assert result.returncode == 1
    assert "DEC-001" in result.stderr and "要確認を付けたら結果を未選択に戻す" in result.stderr
    assert "--confirm-decision DEC-001" in result.stderr
    assert read_yaml(repo / "ledger" / "features" / "FUNC-100.yaml")["status"] == "planning"
    assert register_text(repo) == before  # 拒否では管理表も書き換えない


def test_plan_gate_confirms_the_decision_in_the_register_and_records_it(repo: Path):
    seed(repo, "planning", *FULLY_MAPPED)

    result = ledger(repo, "plan-gate", "FUNC-100", "--approve", "--by", "STK-004", "--confirm-decision", "DEC-001")

    assert result.returncode == 0, result.stderr
    feature = read_yaml(repo / "ledger" / "features" / "FUNC-100.yaml")
    assert feature["status"] == "executing"
    assert feature["plan_gates"][-1]["confirmed_decisions"] == ["DEC-001"]
    row = next(line for line in register_text(repo).splitlines() if line.startswith("| DEC-001 |"))
    assert "承認済み（" in row and "STK-004" in row and "plan-gate FUNC-100" in row
    # 他の行は変わらない
    dec002 = next(line for line in REGISTER.splitlines() if line.startswith("| DEC-002 |"))
    assert dec002 in register_text(repo)


def test_confirming_a_decision_that_is_not_awaiting_is_rejected(repo: Path):
    seed(repo, "planning", *FULLY_MAPPED)

    result = ledger(repo, "plan-gate", "FUNC-100", "--approve", "--by", "STK-004",
                    "--confirm-decision", "DEC-001,DEC-002")

    assert result.returncode == 1
    assert "確認待ちの決定ではありません: DEC-002" in result.stderr


def test_decision_options_cannot_be_combined_with_reject(repo: Path):
    seed(repo, "planning", *FULLY_MAPPED)

    result = ledger(repo, "plan-gate", "FUNC-100", "--reject", "--by", "STK-004", "--confirm-decision", "DEC-001")

    assert result.returncode == 1
    assert "--approveと一緒にのみ" in result.stderr


# ---------- plan-gate：計画への対応（[gap]） ----------


def test_plan_gate_is_blocked_when_a_decision_is_missing_from_fu_or_test_case(repo: Path):
    seed(repo, "planning", fu_decisions=["DEC-001", *ITEMS], tc_decisions=["DEC-001", "DEC-002", *ITEMS])

    result = ledger(repo, "plan-gate", "FUNC-100", "--approve", "--by", "STK-004", "--confirm-decision", "DEC-001")

    assert result.returncode == 1
    assert "[gap] DEC-002：Functional Unit（source_decisions）に無い" in result.stderr
    assert "DEC-003" not in result.stderr  # 着手より前の決定は対象外
    assert "DEC-004" not in result.stderr  # 撤回した決定は対象外
    assert "DEC-005" not in result.stderr  # 関係しない決定は対象外
    assert read_yaml(repo / "ledger" / "features" / "FUNC-100.yaml")["status"] == "planning"


def test_test_case_side_is_also_required(repo: Path):
    seed(repo, "planning", fu_decisions=["DEC-001", "DEC-002", *ITEMS], tc_decisions=["DEC-001", *ITEMS])

    result = ledger(repo, "plan-gate", "FUNC-100", "--approve", "--by", "STK-004", "--confirm-decision", "DEC-001")

    assert result.returncode == 1
    assert "[gap] DEC-002：Test Case（decision_refs）に無い" in result.stderr


def test_exemption_requires_a_reason(repo: Path):
    seed(repo, "planning", fu_decisions=["DEC-001", *ITEMS], tc_decisions=["DEC-001", *ITEMS])

    result = ledger(repo, "plan-gate", "FUNC-100", "--approve", "--by", "STK-004",
                    "--confirm-decision", "DEC-001", "--exempt-decision", "DEC-002")

    assert result.returncode == 1
    assert "--exempt-reason" in result.stderr


def test_exemption_with_a_reason_passes_and_is_kept_for_later_checks(repo: Path):
    seed(repo, "planning", fu_decisions=["DEC-001", *ITEMS], tc_decisions=["DEC-001", *ITEMS])

    result = ledger(repo, "plan-gate", "FUNC-100", "--approve", "--by", "STK-004", "--confirm-decision", "DEC-001",
                    "--exempt-decision", "DEC-002", "--exempt-reason", "並びは既存の共通部品が担う")

    assert result.returncode == 0, result.stderr
    feature = read_yaml(repo / "ledger" / "features" / "FUNC-100.yaml")
    assert feature["plan_gates"][-1]["exempted_decisions"] == ["DEC-002"]
    assert feature["decision_exemptions"][0]["id"] == "DEC-002"
    assert feature["decision_exemptions"][0]["approved_by"] == "STK-004"
    spec = (repo / "docs" / "06_Testing" / "01_Unit" / "単体テスト仕様書_FUNC-100.md").read_text(encoding="utf-8")
    assert "免除（STK-004：並びは既存の共通部品が担う）" in spec


def test_decision_cited_in_not_applicable_reason_counts_as_test_case_side(repo: Path):
    seed(repo, "planning", fu_decisions=["DEC-001", "DEC-002", *ITEMS], tc_decisions=["DEC-001", *ITEMS])
    tc_path = repo / "ledger" / "test_cases" / "UT-902.yaml"
    write_yaml(tc_path, {"id": "UT-902", "functional_unit_id": "FU-100-01", "viewpoint": "境界値",
                         "applicability": "not_applicable", "applicability_reason_type": "removed_by_decision",
                         "applicability_reason": "DEC-002で対象外になった"})

    result = ledger(repo, "plan-gate", "FUNC-100", "--approve", "--by", "STK-004", "--confirm-decision", "DEC-001")

    assert result.returncode == 0, result.stderr


# ---------- 項目に分かれた決定 ----------


def test_a_decision_with_items_needs_every_item_and_a_plain_id_does_not_count(repo: Path):
    seed(repo, "planning", fu_decisions=["DEC-001", "DEC-002", *ITEMS],
         tc_decisions=["DEC-001", "DEC-002", "DEC-006(1)", "DEC-006"])

    result = ledger(repo, "plan-gate", "FUNC-100", "--approve", "--by", "STK-004", "--confirm-decision", "DEC-001")

    assert result.returncode == 1
    assert "[gap] DEC-006(2)：Test Case（decision_refs）に無い" in result.stderr
    assert "[gap] DEC-006(1)" not in result.stderr
    assert "期限超過の行は赤くする" in result.stderr


def test_item_cited_with_full_width_parentheses_in_not_applicable_reason_counts(repo: Path):
    seed(repo, "planning", fu_decisions=["DEC-001", "DEC-002", *ITEMS],
         tc_decisions=["DEC-001", "DEC-002", "DEC-006(1)"])
    write_yaml(repo / "ledger" / "test_cases" / "UT-902.yaml", {
        "id": "UT-902", "functional_unit_id": "FU-100-01", "viewpoint": "境界値", "applicability": "not_applicable",
        "applicability_reason_type": "removed_by_decision", "applicability_reason": "DEC-006（２）で色分けに変わった"})

    result = ledger(repo, "plan-gate", "FUNC-100", "--approve", "--by", "STK-004", "--confirm-decision", "DEC-001")

    assert result.returncode == 0, result.stderr


def test_a_single_item_can_be_exempted(repo: Path):
    seed(repo, "planning", fu_decisions=["DEC-001", "DEC-002", "DEC-006(1)"],
         tc_decisions=["DEC-001", "DEC-002", "DEC-006(1)"])

    wrong = ledger(repo, "plan-gate", "FUNC-100", "--approve", "--by", "STK-004", "--confirm-decision", "DEC-001",
                   "--exempt-decision", "DEC-006(1)", "--exempt-reason", "対応済みの項目")
    assert wrong.returncode == 1
    assert "対応の無い決定（項目）ではありません: DEC-006(1)" in wrong.stderr

    result = ledger(repo, "plan-gate", "FUNC-100", "--approve", "--by", "STK-004", "--confirm-decision", "DEC-001",
                    "--exempt-decision", "DEC-006(2)", "--exempt-reason", "色は共通のテーマが担う")
    assert result.returncode == 0, result.stderr
    feature = read_yaml(repo / "ledger" / "features" / "FUNC-100.yaml")
    assert feature["decision_exemptions"][0]["id"] == "DEC-006(2)"
    spec = (repo / "docs" / "06_Testing" / "01_Unit" / "単体テスト仕様書_FUNC-100.md").read_text(encoding="utf-8")
    assert "| DEC-006(1) | 2026-10-01 |" in spec and "| DEC-006(1) | FU-100-01 | UT-901 |" not in spec
    assert "| DEC-006(2) | 2026-10-01 | 〃 | 免除（STK-004：色は共通のテーマが担う） |" in spec


def test_import_plan_accepts_item_refs_and_checks_the_decision_exists(repo: Path):
    plan = {
        "feature_id": "FUNC-100", "feature_title": "テスト機能", "source_requirements": ["REQ-001"],
        "functional_units": [{"id": "FU-100-01", "feature_id": "FUNC-100", "name": "画面の操作", "objective": "テスト",
                              "source_requirements": ["REQ-001"], "source_decisions": ["DEC-006(2)", "DEC-997(1)"]}],
        "dev_tasks": [], "test_tasks": [], "test_cases": [],
    }
    write_yaml(repo / "plan.yaml", plan)

    result = ledger(repo, "import-plan", str(repo / "plan.yaml"))

    assert "意思決定管理表に無い決定を参照しています: DEC-997" in result.stderr
    assert "DEC-006" not in result.stderr


# ---------- 資料（単体テスト仕様書） ----------


def test_unit_spec_lists_related_decisions_with_state_and_gap(repo: Path):
    seed(repo, "planning", fu_decisions=["DEC-001", *ITEMS], tc_decisions=["DEC-001", *ITEMS])

    result = ledger(repo, "unit-spec", "FUNC-100")

    assert result.returncode == 0, result.stderr
    spec = (repo / "docs" / "06_Testing" / "01_Unit" / "単体テスト仕様書_FUNC-100.md").read_text(encoding="utf-8")
    section = spec.split("### 2.1 関係する決定")[1].split("## 3.")[0]
    assert "| DEC-001 | 2026-10-01 | **確認待ち** | FU-100-01 | UT-901 |" in section
    assert "DEC-002" in section and "**[gap]** Functional Unit（source_decisions）・Test Case（decision_refs）に無い" in section
    assert "DEC-003" in section  # 着手より前の決定も一覧には載る（対応の検査の対象外）
    assert "DEC-004" not in section and "DEC-005" not in section


# ---------- human-gate ----------


def test_human_gate_is_blocked_by_an_unconfirmed_decision(repo: Path):
    seed(repo, "human_review", *FULLY_MAPPED)

    blocked = ledger(repo, "human-gate", "FUNC-100", "--approve", "--by", "STK-004")
    assert blocked.returncode == 1
    assert "DEC-001" in blocked.stderr and "--confirm-decision" in blocked.stderr
    assert read_yaml(repo / "ledger" / "features" / "FUNC-100.yaml")["status"] == "human_review"

    report = ledger(repo, "report", "FUNC-100")
    assert report.returncode == 0, report.stderr
    content = (repo / "runs" / "reports" / "feature-report-FUNC-100.md").read_text(encoding="utf-8")
    assert "## 承認の前に：確認待ちの決定・計画に対応が無い決定" in content

    passed = ledger(repo, "human-gate", "FUNC-100", "--approve", "--by", "STK-004", "--confirm-decision", "DEC-001")
    assert passed.returncode == 0, passed.stderr
    feature = read_yaml(repo / "ledger" / "features" / "FUNC-100.yaml")
    assert feature["status"] == "closed"
    assert feature["human_gate"]["confirmed_decisions"] == ["DEC-001"]


def test_report_has_no_decision_block_when_nothing_is_pending(repo: Path):
    seed(repo, "human_review", *FULLY_MAPPED)
    register = repo / REGISTER_PATH
    register.write_text(register_text(repo).replace("要（細部の確認。事後にユーザーへ報告）", "承認済み（2026-10-01・STK-004）"),
                        encoding="utf-8")

    assert ledger(repo, "report", "FUNC-100").returncode == 0
    content = (repo / "runs" / "reports" / "feature-report-FUNC-100.md").read_text(encoding="utf-8")
    assert "確認待ちの決定・計画に対応が無い決定" not in content


# ---------- run-review ----------


def test_run_review_is_blocked_by_a_gap(repo: Path):
    seed(repo, "executing", fu_decisions=["DEC-001", *ITEMS], tc_decisions=["DEC-001", *ITEMS])

    result = ledger(repo, "run-review", "FUNC-100", "--pack-only")

    assert result.returncode == 1
    assert "[gap] DEC-002" in result.stderr


# ---------- import-plan ----------


def test_import_plan_rejects_a_decision_missing_from_the_register(repo: Path):
    plan = {
        "feature_id": "FUNC-100", "feature_title": "テスト機能", "source_requirements": ["REQ-001"],
        "functional_units": [{"id": "FU-100-01", "feature_id": "FUNC-100", "name": "画面の操作", "objective": "テスト",
                              "source_requirements": ["REQ-001"], "source_decisions": ["DEC-999"]}],
        "dev_tasks": [], "test_tasks": [],
        "test_cases": [{"id": "UT-901", "functional_unit_id": "FU-100-01", "viewpoint": "正常系",
                        "applicability": "deferred", "applicability_reason": "結合で確かめる", "test_level": "integration",
                        "decision_refs": ["DEC-998"]}],
    }
    plan_path = repo / "plan.yaml"
    write_yaml(plan_path, plan)

    result = ledger(repo, "import-plan", str(plan_path))

    assert result.returncode == 1
    assert "functional_unit FU-100-01: 意思決定管理表に無い決定を参照しています: DEC-999" in result.stderr
    assert "test_case UT-901: 意思決定管理表に無い決定を参照しています: DEC-998" in result.stderr


# ---------- Context Pack ----------


def test_context_pack_contains_the_body_of_referenced_decisions(repo: Path):
    seed(repo, "executing", *FULLY_MAPPED)
    code = (
        f"import sys, json; sys.path.insert(0, 'tools'); sys.path.append({str(Path(__file__).resolve().parent)!r}); "
        "import ledger as L; from conftest import add_package_names; add_package_names(L); "
        "t = L.load_entity('task', 'TST-100-01'); fu = L.load_entity('functional_unit', 'FU-100-01'); "
        "tc = L.load_entity('test_case', 'UT-901'); "
        "print(json.dumps(L._build_context_pack(t, [fu], 'tester', [tc]), ensure_ascii=False))"
    )
    result = subprocess.run([sys.executable, "-c", code], cwd=repo, capture_output=True, encoding="utf-8",
                            env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"})

    assert result.returncode == 0, result.stderr
    pack = json.loads(result.stdout)
    section = pack.split("## 参照されている決定")[1].split("## 出力先")[0]
    assert "DEC-001" in section and "要確認を付けたら結果を未選択に戻す" in section
    assert "DEC-002" in section and "一覧の既定の並びは締切日の昇順" in section
    assert "DEC-003" not in section  # 参照されていない決定は入れない
