# Taskの allowed_scope のパスが、Taskのコンポーネントの置き場所（project_scope.yaml の test_runner.components.<名前>.cwd）の
# 下にあるかを、import-plan で検査する回帰テスト。
# 置き場所の先頭が抜けたパス（tests/integration/… と書かれ、実ファイルは src/backend/tests/integration/…）は、計画の確認を通っても、
# 実行時に tester の編集が Hook に範囲外として拒否され、Taskが failed になる。取り込みの時点で止める。
# 何も起きないのが正常な検査なので、拒否される側を先に確かめる。
import pytest
import yaml

from conftest import load_ledger, patch_ledger
from test_decision_gates import REAL_ROOT, ledger, read_yaml, repo, write_yaml  # noqa: F401  repo は fixture

mod = load_ledger(REAL_ROOT / "tools" / "ledger.py", "ledger_allowed_scope_component")

RUNNER = {
    "default_component": "backend",
    "components": {
        "backend": {"cwd": "src/backend"},
        "frontend": {"cwd": "src/frontend"},
        "root_component": {"cwd": "."},
    },
}


def _task(*scope, task_id="TST-100-01", **extra) -> dict:
    return {"id": task_id, "allowed_scope": list(scope), **extra}


def _errors(monkeypatch, tasks, runner=RUNNER):
    patch_ledger(monkeypatch, mod, "load_test_runner", lambda: runner)
    return mod._allowed_scope_component_errors(tasks)


# --- 拒否する入力 -------------------------------------------------------------------------------


def test_the_path_that_lacks_the_component_directory_is_rejected(monkeypatch):
    # 置き場所の先頭（src/backend/）が抜けたパス
    errors = _errors(monkeypatch, [_task("tests/integration/test_fu_int_001_04_relay_cache_control.py")])

    assert len(errors) == 1
    assert errors[0].startswith("task TST-100-01") and "tests/integration/test_fu_int_001_04_relay_cache_control.py" in errors[0]
    assert "backend" in errors[0] and "src/backend/" in errors[0]


def test_every_path_outside_is_listed_in_one_error_per_task(monkeypatch):
    errors = _errors(monkeypatch, [_task("a.py", "src/backend/ok.py", "b/c.py", task_id="DEV-100-01"), _task("d.py", task_id="TST-100-02")])

    assert len(errors) == 2
    assert "a.py" in errors[0] and "b/c.py" in errors[0] and "ok.py" not in errors[0]
    assert errors[1].startswith("task TST-100-02") and "d.py" in errors[1]


@pytest.mark.parametrize("path", [
    "src/backendX/app/x.py",                  # 置き場所の名前で始まるが、別のディレクトリ
    "src/backend",                            # 置き場所そのもの（ファイルではない）
    "src/frontend/app/x.tsx",                 # 別のコンポーネントの置き場所
    "src/backend/../frontend/app/x.tsx",      # 畳むと別のコンポーネントの置き場所
    "src/backend/../../tools/ledger.py",      # 置き場所の外へ抜ける
    "/src/backend/app/x.py",                  # 絶対パス
    "docs/05_Development/x.md",
    "**/*.py",
])
def test_a_path_that_only_looks_inside_is_rejected(monkeypatch, path):
    assert len(_errors(monkeypatch, [_task(path)])) == 1


def test_the_component_of_the_task_decides_the_directory(monkeypatch):
    # frontend の Task に backend のパスを書くと、拒否する。逆も同じ
    assert len(_errors(monkeypatch, [_task("src/backend/app/x.py", component="frontend")])) == 1
    assert len(_errors(monkeypatch, [_task("src/frontend/app/x.tsx", component="backend")])) == 1


def test_a_task_without_component_uses_the_default_component(monkeypatch):
    assert len(_errors(monkeypatch, [_task("src/frontend/app/x.tsx")])) == 1


# --- 通す入力 -----------------------------------------------------------------------------------


@pytest.mark.parametrize("path", [
    "src/backend/app/common/csv_export.py",
    "src/backend/tests/integration/test_fu_int_001_04_relay_cache_control.py",
    "src/backend/app/schemas/**",              # これから作るディレクトリ（globも置き場所の下）
    "src/backend/tests/test_*.py",
    "src\\backend\\app\\x.py",                 # Windowsの区切り
    "./src/backend/app/x.py",                  # 先頭の ./
    "src/backend//app/x.py",
    "src/backend/app/../tests/x.py",           # 畳んでも置き場所の下
])
def test_a_path_inside_the_component_directory_passes(monkeypatch, path):
    assert _errors(monkeypatch, [_task(path)]) == []


def test_the_component_directory_may_be_written_with_a_trailing_slash_or_backslash(monkeypatch):
    for cwd in ("src/backend/", "src\\backend", "./src/backend"):
        runner = {"default_component": "backend", "components": {"backend": {"cwd": cwd}}}
        assert _errors(monkeypatch, [_task("src/backend/app/x.py")], runner) == []
        assert len(_errors(monkeypatch, [_task("app/x.py")], runner)) == 1


def test_a_task_without_allowed_scope_has_nothing_to_check(monkeypatch):
    assert _errors(monkeypatch, [{"id": "DEV-100-01"}, _task()]) == []


def test_a_component_at_the_repository_root_is_not_checked(monkeypatch):
    # 置き場所がリポジトリの直下なら、どのパスも下にある
    assert _errors(monkeypatch, [_task("anything/x.py", component="root_component")]) == []


def test_a_task_whose_component_cannot_be_resolved_is_left_to_other_checks(monkeypatch):
    # 不明なコンポーネントの誤りは別の検査が扱う。ここで重ねて報告しない
    assert _errors(monkeypatch, [_task("x.py", component="nope")]) == []
    assert _errors(monkeypatch, [_task("x.py")], {"components": {}}) == []


# --- import-plan に組み込まれていること（本物のコマンド） --------------------------------------------

PLAN = {
    "feature_id": "FUNC-100", "feature_title": "テスト機能", "source_requirements": ["REQ-001"],
    "functional_units": [{"id": "FU-100-01", "feature_id": "FUNC-100", "name": "画面", "objective": "表示する", "source_requirements": ["REQ-001"]}],
    "dev_tasks": [],
    "test_tasks": [{"id": "TST-100-01", "feature_id": "FUNC-100", "functional_units": ["FU-100-01"], "title": "テスト", "objective": "テストを書く",
                    "status": "draft", "execution_mode": "headless", "component": "frontend", "allowed_scope": ["src/frontend/tests/x.test.ts"],
                    "depends_on": [], "completion_checks": ["test_collection"],
                    "checklist": [{"id": "TST-100-01-C01", "description": "書く", "required": True, "verified_by": ["review"]},
                                  {"id": "TST-100-01-C02", "description": "テストコードの敵対レビューで、致命的・重要が解消されている",
                                   "required": True, "verified_by": ["gate"]}]}],
    "test_cases": [],
}


def _write_scope(root):
    write_yaml(root / "project_scope.yaml", {"test_runner": {"default_component": "frontend", "components": {
        "frontend": {"cwd": "src/frontend", "commands": {"lint": ["x"]}}}}})


def _plan_with_scope(*scope) -> dict:
    plan = yaml.safe_load(yaml.safe_dump(PLAN))
    plan["test_tasks"][0]["allowed_scope"] = list(scope)
    return plan


def test_import_plan_rejects_a_scope_outside_the_component_directory_and_registers_nothing(repo):
    _write_scope(repo)
    write_yaml(repo / "plan.yaml", _plan_with_scope("tests/x.test.ts"))

    result = ledger(repo, "import-plan", str(repo / "plan.yaml"))

    assert result.returncode == 1 and "TST-100-01" in result.stderr
    assert "tests/x.test.ts" in result.stderr and "src/frontend/" in result.stderr
    assert not (repo / "ledger" / "tasks" / "TST-100-01.yaml").exists()


def test_import_plan_accepts_the_plan_once_the_scope_is_under_the_component_directory(repo):
    _write_scope(repo)
    write_yaml(repo / "plan.yaml", _plan_with_scope("src/frontend/tests/x.test.ts"))

    result = ledger(repo, "import-plan", str(repo / "plan.yaml"))

    assert result.returncode == 0, result.stderr
    assert read_yaml(repo / "ledger" / "tasks" / "TST-100-01.yaml")["allowed_scope"] == ["src/frontend/tests/x.test.ts"]
