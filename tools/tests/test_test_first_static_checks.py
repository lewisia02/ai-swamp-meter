# テスト先行のTest Taskに、コンポーネントごとに必ず流す静的検査（project_scope.yaml の test_first_static_checks）を求める
# import-plan の検査の回帰テスト。出典：FUNC-019 で、テストコードの型の誤りが、テスト先行の段で型検査を流していなかったために、
# 実装の後（Dev Taskのvalidate）まで見つからなかった。
# 実装が無くても流せるか（未実装の呼び出し先を型検査が解決できるか）はコンポーネントごとに違うため、設定はコンポーネントごとに持つ。
# 設定が無いコンポーネントは、今までどおり（lintが無ければ警告だけ）。
import pytest
import yaml

from conftest import patch_ledger
from test_decision_gates import REAL_ROOT, ledger, read_yaml, repo, write_yaml  # noqa: F401  repo は fixture
from conftest import load_ledger

mod = load_ledger(REAL_ROOT / "tools" / "ledger.py", "ledger_test_first_static")


def _runner(**component):
    return {"default_component": "frontend", "components": {"frontend": {"cwd": "src/frontend", **component}}}


def _tst(task_id="TST-100-01", checks=("test_collection", "lint"), **extra) -> dict:
    return {"id": task_id, "completion_checks": list(checks), "component": "frontend", **extra}


def _errors(monkeypatch, tasks, runner):
    patch_ledger(monkeypatch, mod, "load_test_runner", lambda: runner)
    return mod._test_first_static_check_errors(tasks)


FRONT = _runner(test_first_static_checks=["lint", "type_check"], commands={"lint": ["x"], "type_check": ["x"]})


# --- 拒否する入力 -------------------------------------------------------------------------------


def test_a_test_first_task_without_a_required_check_is_reported(monkeypatch):
    errors = _errors(monkeypatch, [_tst()], FRONT)

    assert len(errors) == 1 and errors[0].startswith("TST-100-01") and "frontend" in errors[0]
    assert "type_check がありません" in errors[0] and "lint" not in errors[0].split("がありません")[0]      # 足りないのは type_check だけ


def test_every_missing_check_is_listed(monkeypatch):
    errors = _errors(monkeypatch, [_tst(checks=("test_collection",))], FRONT)

    assert len(errors) == 1 and "lint" in errors[0] and "type_check" in errors[0]


def test_each_test_task_is_reported_separately(monkeypatch):
    errors = _errors(monkeypatch, [_tst("TST-100-01"), _tst("TST-100-02", checks=("test_collection", "lint", "type_check")),
                                   _tst("TST-100-03")], FRONT)

    assert len(errors) == 2 and errors[0].startswith("TST-100-01") and errors[1].startswith("TST-100-03")


def test_a_required_check_that_the_component_has_no_command_for_is_a_config_error(monkeypatch):
    runner = _runner(test_first_static_checks=["lint", "type_check"], commands={"lint": ["x"]})

    errors = _errors(monkeypatch, [_tst(checks=("test_collection", "lint", "type_check"))], runner)

    assert len(errors) == 1 and "type_check" in errors[0] and "commands" in errors[0]


def test_an_unknown_check_name_in_the_setting_is_a_config_error(monkeypatch):
    runner = _runner(test_first_static_checks=["lint", "typecheck"], commands={"lint": ["x"]})

    errors = _errors(monkeypatch, [_tst()], runner)

    assert any("typecheck" in e for e in errors)


# --- 通す入力・対象外 ----------------------------------------------------------------------------


def test_a_task_with_all_required_checks_passes(monkeypatch):
    assert _errors(monkeypatch, [_tst(checks=("test_collection", "lint", "type_check"))], FRONT) == []


@pytest.mark.parametrize("task", [
    {"id": "TST-100-01", "test_mode": "retrofit", "component": "frontend", "completion_checks": []},    # 後付け（別の規則）
    {"id": "TST-INT-001", "component": "frontend", "completion_checks": []},                              # 結合テスト
    {"id": "DEV-100-01", "component": "frontend", "completion_checks": []},                               # Dev Task
])
def test_only_unit_test_first_tasks_are_checked(monkeypatch, task):
    assert _errors(monkeypatch, [task], FRONT) == []


def test_a_component_without_the_setting_is_left_as_before(monkeypatch):
    assert _errors(monkeypatch, [_tst(checks=("test_collection",))], _runner(commands={"lint": ["x"]})) == []


def test_a_task_whose_component_cannot_be_resolved_is_not_judged_here(monkeypatch):
    # 設定の誤り（componentが無い等）は、他の検査が扱う。ここで「問題なし」とも「不足」とも言わない
    assert _errors(monkeypatch, [_tst(component="nope")], FRONT) == []


# --- import-plan に組み込まれていること（本物のコマンド） --------------------------------------------


PLAN = {
    "feature_id": "FUNC-100", "feature_title": "テスト機能", "source_requirements": ["REQ-001"],
    "functional_units": [{"id": "FU-100-01", "feature_id": "FUNC-100", "name": "画面", "objective": "表示する", "source_requirements": ["REQ-001"]}],
    "dev_tasks": [],
    "test_tasks": [{"id": "TST-100-01", "feature_id": "FUNC-100", "functional_units": ["FU-100-01"], "title": "テスト", "objective": "テストを書く",
                    "status": "draft", "execution_mode": "headless", "component": "frontend", "allowed_scope": ["src/frontend/tests/x.test.ts"],
                    "depends_on": [], "completion_checks": ["test_collection", "lint"],
                    "checklist": [{"id": "TST-100-01-C01", "description": "書く", "required": True, "verified_by": ["review"]},
                                  {"id": "TST-100-01-C02", "description": "テストコードの敵対レビューで、致命的・重要が解消されている",
                                   "required": True, "verified_by": ["gate"]}]}],
    "test_cases": [],
}


def _write_scope(root, **component):
    write_yaml(root / "project_scope.yaml", {"test_runner": {"default_component": "frontend", "components": {
        "frontend": {"cwd": "src/frontend", "commands": {"lint": ["x"], "type_check": ["x"]}, **component}}}})


def test_import_plan_rejects_a_plan_missing_the_required_check_and_registers_nothing(repo):
    _write_scope(repo, test_first_static_checks=["lint", "type_check"])
    write_yaml(repo / "plan.yaml", PLAN)

    result = ledger(repo, "import-plan", str(repo / "plan.yaml"))

    assert result.returncode == 1 and "TST-100-01" in result.stderr and "type_check" in result.stderr
    assert not (repo / "ledger" / "tasks" / "TST-100-01.yaml").exists()


def test_import_plan_accepts_the_plan_once_the_check_is_added(repo):
    _write_scope(repo, test_first_static_checks=["lint", "type_check"])
    plan = yaml.safe_load(yaml.safe_dump(PLAN))
    plan["test_tasks"][0]["completion_checks"] = ["test_collection", "lint", "type_check"]
    write_yaml(repo / "plan.yaml", plan)

    result = ledger(repo, "import-plan", str(repo / "plan.yaml"))

    assert result.returncode == 0, result.stderr
    assert read_yaml(repo / "ledger" / "tasks" / "TST-100-01.yaml")["status"] == "ready"


def test_import_plan_without_the_setting_only_warns_about_lint_as_before(repo):
    _write_scope(repo)
    plan = yaml.safe_load(yaml.safe_dump(PLAN))
    plan["test_tasks"][0]["completion_checks"] = ["test_collection"]
    write_yaml(repo / "plan.yaml", plan)

    result = ledger(repo, "import-plan", str(repo / "plan.yaml"))

    assert result.returncode == 0 and "lint がありません" in result.stdout
