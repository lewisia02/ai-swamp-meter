# 結合テストの後付けのTest Task（TST-INT-*）に、コンポーネントごとに必ず流す静的検査（project_scope.yaml の
# retrofit_static_checks）を求める import-plan の検査の回帰テスト。
# 出典：結合テストの後付けのTest Taskの completion_checks が [integration_test, lint] で、足したテストの型の誤りが
# 完了の検査に掛からず、レビューの直前の型検査（HEAD）まで見つからなかった（EX-05）。
# 後付けは実装が既にあり、型が解決する。設定が無いコンポーネントと、結合テスト以外のTaskは、今までどおり判定しない。
# 何も起きないのが正常な検査（拒否）なので、拒否する側を先に確かめる。
from conftest import load_ledger, patch_ledger
from test_decision_gates import REAL_ROOT

mod = load_ledger(REAL_ROOT / "tools" / "ledger.py", "ledger_retrofit_static")


def _runner(**component):
    return {"default_component": "backend", "components": {"backend": {"cwd": "src/backend", **component}}}


def _tst(task_id="TST-INT-001-01", checks=("integration_test", "lint"), **extra) -> dict:
    return {"id": task_id, "completion_checks": list(checks), "component": "backend", "test_mode": "retrofit", **extra}


def _errors(monkeypatch, tasks, runner):
    patch_ledger(monkeypatch, mod, "load_test_runner", lambda: runner)
    return mod._retrofit_static_check_errors(tasks)


BACK = _runner(retrofit_static_checks=["lint", "type_check"], commands={"lint": ["x"], "type_check": ["x"]})


# --- 拒否する入力 -------------------------------------------------------------------------------


def test_a_retrofit_integration_task_without_type_check_is_reported(monkeypatch):
    errors = _errors(monkeypatch, [_tst()], BACK)

    assert len(errors) == 1 and errors[0].startswith("TST-INT-001-01") and "type_check がありません" in errors[0]
    assert "retrofit_static_checks" in errors[0]


def test_every_missing_check_is_listed(monkeypatch):
    errors = _errors(monkeypatch, [_tst(checks=("integration_test",))], BACK)

    assert len(errors) == 1 and "lint" in errors[0] and "type_check" in errors[0]


def test_each_task_is_reported_separately(monkeypatch):
    full = ("integration_test", "lint", "type_check")
    errors = _errors(monkeypatch, [_tst("TST-INT-001-01"), _tst("TST-INT-001-02", checks=full), _tst("TST-INT-001-03")], BACK)

    assert [e.split(":")[0] for e in errors] == ["TST-INT-001-01", "TST-INT-001-03"]


def test_a_required_check_without_a_command_is_a_config_error_reported_once(monkeypatch):
    runner = _runner(retrofit_static_checks=["lint", "type_check"], commands={"lint": ["x"]})
    full = ("integration_test", "lint", "type_check")

    errors = _errors(monkeypatch, [_tst(checks=full), _tst("TST-INT-001-02", checks=full)], runner)

    assert len(errors) == 1 and "type_check" in errors[0] and "commands" in errors[0]


def test_an_unknown_check_name_is_a_config_error(monkeypatch):
    runner = _runner(retrofit_static_checks=["typo_check"], commands={"typo_check": ["x"]})

    errors = _errors(monkeypatch, [_tst(checks=("integration_test", "typo_check"))], runner)

    assert len(errors) == 1 and "不明な検査名" in errors[0] and "typo_check" in errors[0]


# --- 通す入力 ----------------------------------------------------------------------------------


def test_a_task_with_every_required_check_passes(monkeypatch):
    assert _errors(monkeypatch, [_tst(checks=("integration_test", "lint", "type_check"))], BACK) == []


def test_a_component_without_the_setting_is_not_judged(monkeypatch):
    assert _errors(monkeypatch, [_tst()], _runner(commands={"lint": ["x"], "type_check": ["x"]})) == []


def test_only_integration_retrofit_test_tasks_are_judged(monkeypatch):
    tasks = [
        _tst("TST-100-01"),                                    # 単体の後付け
        _tst("TST-INT-001-02", test_mode="test_first"),        # 結合テストでも、後付けでなければ対象外
        _tst("DEV-INT-001-03"),                                # 修正のDev Task
    ]

    assert _errors(monkeypatch, tasks, BACK) == []


def test_the_test_first_check_is_unchanged_by_the_retrofit_setting(monkeypatch):
    runner = _runner(retrofit_static_checks=["lint", "type_check"], commands={"lint": ["x"], "type_check": ["x"]})
    patch_ledger(monkeypatch, mod, "load_test_runner", lambda: runner)
    first = {"id": "TST-100-01", "completion_checks": ["test_collection"], "component": "backend"}

    assert mod._test_first_static_check_errors([first]) == []      # test_first_static_checks が無いので、今までどおり判定しない
