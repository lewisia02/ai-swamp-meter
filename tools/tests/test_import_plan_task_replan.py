# import-plan で、既にある Task を登録し直すときの扱いの回帰テスト。
#
# (1) 状態は、遷移の表の task_states.replan（計画のやり直しの別枠）の検査を通して決める。
#     依存が満たされていなければ blocked、元が failed なら failed のまま、それ以外は ready。
#     以前は、遷移の検査を通らずに task["status"] へ直接書き、failed の事実が ready で消えていた。
# (2) ledger.py が書いた項目（contract_check・test_side_check）は、計画に無ければ前の値を引き継ぐ。
#     以前は、計画で丸ごと上書きして消えていた。
import copy

import pytest
import yaml

from conftest import load_ledger
from test_decision_gates import REAL_ROOT, ledger, read_yaml, repo, write_yaml  # noqa: F401  repo は fixture

ledger_module = load_ledger(REAL_ROOT / "tools" / "ledger.py", "ledger_task_replan_under_test")


def _task(task_id: str, depends_on: list[str] | None = None) -> dict:
    return {
        "id": task_id, "feature_id": "FUNC-100", "functional_units": ["FU-100-01"], "title": f"{task_id} の作業",
        "objective": "一覧を表示する", "status": "draft", "execution_mode": "headless",
        "depends_on": depends_on or [],
        "checklist": [{"id": f"{task_id}-C01", "description": "一覧が表示される", "required": True, "verified_by": ["review"]}],
    }


PLAN = {
    "feature_id": "FUNC-100", "feature_title": "テスト機能", "source_requirements": ["REQ-001"],
    "functional_units": [{"id": "FU-100-01", "feature_id": "FUNC-100", "name": "画面の操作", "objective": "一覧を表示する",
                          "source_requirements": ["REQ-001"]}],
    "dev_tasks": [_task("DEV-100-01"), _task("DEV-100-02")], "test_tasks": [], "test_cases": [],
}


def import_plan(root, plan: dict):
    write_yaml(root / "plan.yaml", plan)
    return ledger(root, "import-plan", str(root / "plan.yaml"))


def task_path(root, task_id: str):
    return root / "ledger" / "tasks" / f"{task_id}.yaml"


def set_task(root, task_id: str, **fields) -> None:
    data = read_yaml(task_path(root, task_id))
    data.update(fields)
    write_yaml(task_path(root, task_id), data)


def replan(root, *, deps: dict[str, list[str]] | None = None):
    """中身を変えた計画を取り込み直す（同じ中身だと、何も変えずに終わるため）。deps で depends_on を足す。"""
    plan = copy.deepcopy(PLAN)
    plan["functional_units"][0]["objective"] = "一覧を締切順に表示する"
    for t in plan["dev_tasks"]:
        t["depends_on"] = (deps or {}).get(t["id"], [])
    return import_plan(root, plan)


def status(root, task_id: str) -> str:
    return read_yaml(task_path(root, task_id))["status"]


@pytest.fixture()
def planned(repo):
    assert import_plan(repo, PLAN).returncode == 0
    assert status(repo, "DEV-100-01") == "ready" and status(repo, "DEV-100-02") == "ready"
    # 計画の外の、完了済みの Task（依存を満たす側）
    write_yaml(task_path(repo, "DEV-100-09"), {**_task("DEV-100-09"), "status": "completed"})
    return repo


# ---------- (1) 状態 ----------


def test_a_failed_task_stays_failed_when_its_dependencies_are_met(planned):
    set_task(planned, "DEV-100-01", status="failed")

    result = replan(planned, deps={"DEV-100-01": ["DEV-100-09"]})

    assert result.returncode == 0, result.stderr
    assert status(planned, "DEV-100-01") == "failed"
    assert status(planned, "DEV-100-02") == "ready"


def test_a_failed_task_becomes_blocked_when_a_dependency_is_not_met(planned):
    set_task(planned, "DEV-100-01", status="failed")

    result = replan(planned, deps={"DEV-100-01": ["DEV-100-02"]})   # DEV-100-02 は ready（未完了）

    assert result.returncode == 0, result.stderr
    assert status(planned, "DEV-100-01") == "blocked"


def test_a_ready_task_becomes_blocked_when_an_unmet_dependency_is_added(planned):
    result = replan(planned, deps={"DEV-100-01": ["DEV-100-02"]})

    assert result.returncode == 0, result.stderr
    assert status(planned, "DEV-100-01") == "blocked"
    assert status(planned, "DEV-100-02") == "ready"


def test_a_blocked_task_becomes_ready_when_its_dependencies_are_met(planned):
    set_task(planned, "DEV-100-01", status="blocked", depends_on=["DEV-100-02"])

    result = replan(planned, deps={"DEV-100-01": ["DEV-100-09"]})

    assert result.returncode == 0, result.stderr
    assert status(planned, "DEV-100-01") == "ready"


def test_a_failed_task_registered_again_can_be_validated_without_run(planned):
    """#71 の場面：計画（Test Case の扱い）だけを直して登録し直し、run を挟まずに validate を流す。"""
    set_task(planned, "DEV-100-01", status="failed")
    assert replan(planned).returncode == 0

    result = ledger(planned, "validate", "DEV-100-01", str(planned / "runs" / "no-report.yaml"))

    # 状態の入口は通り、次の段（報告の読み込み）で止まる
    assert "のため検証しません" not in result.stderr
    assert "完了報告が見つかりません" in result.stderr


def test_the_replan_states_are_the_ones_import_plan_accepts():
    """遷移の表の replan.from と、import-plan が登録し直しを受け付ける状態が食い違わない（片方から作る）。"""
    rules = yaml.safe_load((REAL_ROOT / "tools" / "ledger_rules.yaml").read_text(encoding="utf-8"))
    replan_rule = rules["task_states"]["replan"]
    assert set(replan_rule["from"]) == {"blocked", "ready", "failed"}
    assert set(replan_rule["to"]) == {"blocked", "ready", "failed"}
    assert ledger_module._replannable_task_states() == set(replan_rule["from"])


def test_a_plan_with_a_completed_task_is_refused_and_the_message_says_how_to_fix_it(planned):
    """完了済みの Task を計画に含めると、中身が同じでも拒否される。メッセージの案内（計画から除く）で、取り込める。"""
    plan = copy.deepcopy(PLAN)
    plan["functional_units"][0]["objective"] = "一覧を締切順に表示する"
    plan["dev_tasks"].append(_task("DEV-100-09"))   # 台帳では completed のまま、中身が同じ Task

    refused = import_plan(planned, plan)

    assert refused.returncode != 0
    assert "DEV-100-09（status=completed）" in refused.stderr
    assert "登録し直せない状態のため" in refused.stderr and "実行・検証・完了済み" not in refused.stderr   # 状態名は一覧と各行に任せる
    rules = yaml.safe_load((REAL_ROOT / "tools" / "ledger_rules.yaml").read_text(encoding="utf-8"))
    assert "・".join(sorted(rules["task_states"]["replan"]["from"])) in refused.stderr   # 状態の一覧は表から作る
    assert "計画から除いて取り込み直してください" in refused.stderr
    assert read_yaml(planned / "ledger" / "functional_units" / "FU-100-01.yaml")["objective"] == "一覧を表示する"  # 何も変えない

    # 案内のとおり、完了済みの Task を計画から除くと、取り込める（状態が変わる）
    plan["dev_tasks"] = [t for t in plan["dev_tasks"] if t["id"] != "DEV-100-09"]
    fixed = import_plan(planned, plan)
    assert fixed.returncode == 0, fixed.stderr
    assert read_yaml(planned / "ledger" / "functional_units" / "FU-100-01.yaml")["objective"] == "一覧を締切順に表示する"
    assert status(planned, "DEV-100-09") == "completed"


def test_a_new_task_goes_through_the_transition_from_draft(repo):
    """新しい Task は、draft からの遷移の表で検査する（表から draft→ready を外すと、取り込みが止まる）。"""
    rules = repo / "tools" / "ledger_rules.yaml"
    text = rules.read_text(encoding="utf-8")
    assert "draft: [blocked, ready]" in text
    rules.write_text(text.replace("draft: [blocked, ready]", "draft: [blocked]"), encoding="utf-8")

    result = import_plan(repo, PLAN)

    assert result.returncode != 0
    assert "draft から ready への遷移" in result.stderr
    assert not task_path(repo, "DEV-100-01").exists()


def test_the_replan_transition_rejects_states_outside_the_table():
    with pytest.raises(ledger_module.LedgerStateError):
        ledger_module._validate_transition("Task", "task_states", "completed", "ready", replan=True)
    with pytest.raises(ledger_module.LedgerStateError):
        ledger_module._validate_transition("Task", "task_states", "ready", "running", replan=True)
    # 通常の遷移には、replan の経路は足さない
    with pytest.raises(ledger_module.LedgerStateError):
        ledger_module._validate_transition("Task", "task_states", "failed", "ready")


# ---------- (2) ledger.py が書いた項目 ----------


CHECK = {"status": "ng", "detail": ["UT-001: 契約に無い関数"], "checked_at": "2026-10-16T10:00:00+09:00"}


def test_fields_written_by_the_ledger_are_kept_when_the_plan_does_not_have_them(planned):
    set_task(planned, "DEV-100-01", status="failed", contract_check=CHECK, test_side_check=CHECK)

    assert replan(planned).returncode == 0

    data = read_yaml(task_path(planned, "DEV-100-01"))
    assert data["contract_check"] == CHECK and data["test_side_check"] == CHECK
    assert data["functional_units"] == ["FU-100-01"]
    assert "contract_check" not in read_yaml(task_path(planned, "DEV-100-02"))


def test_fields_written_by_the_ledger_do_not_change_the_plan_fingerprint():
    task = _task("DEV-100-01")
    before = ledger_module._entity_fingerprint(task)
    assert ledger_module._entity_fingerprint({**task, "contract_check": CHECK, "test_side_check": CHECK}) == before
    assert ledger_module._entity_fingerprint({**task, "objective": "別の目的"}) != before
