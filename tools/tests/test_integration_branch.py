# 主ブランチの宣言（project_scope.yaml の integration_branch）と、run が始められるブランチの確認の回帰テスト。
# 本物のgitで確かめる。出典：FUNC-019 の実運用で、run を Task の枝の上で始め、実行記録の base_branch が枝自身になって、
# validate の差分の基準が取れず「変更ファイルがありません」で誤って不合格になった（run は今のブランチを主ブランチと推測していた）。
# - 宣言があれば、今のブランチがそれ以外のとき run は何も記録せず止まる。宣言が無い案件は、Taskの枝（feature/*）の上でだけ止める。
# - 記録済みの base_branch が Task 自身の枝のとき、validate は止まる（既に壊れた記録の検出）。--base-revision の指定は問われない。
# 何も起きないのが正常な検査なので、拒否の側を先に確かめる。
import argparse
import subprocess
from pathlib import Path

import pytest
import yaml

from conftest import copy_tools, load_ledger, patch_ledger


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                          cwd=root, check=True, capture_output=True, encoding="utf-8").stdout.strip()


def write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def init_git(root: Path) -> None:
    git(root, "init", "-q", "-b", "master")
    (root / "base.txt").write_text("x\n", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "base")


@pytest.fixture()
def mod(tmp_path, monkeypatch):
    tools = tmp_path / "tools"
    tools.mkdir()
    copy_tools(tools)
    m = load_ledger(tools / "ledger.py", f"ledger_integration_branch_{abs(hash(str(tmp_path)))}")
    patch_ledger(monkeypatch, m, "REPO_ROOT", tmp_path)
    return m


# --- _run_branch_problem：run を始めてよいブランチか ------------------------------------------------


def test_declared_branch_and_on_it_is_fine(mod, tmp_path):
    init_git(tmp_path)
    assert mod._run_branch_problem("master") is None


def test_declared_branch_but_on_a_task_branch_is_refused_with_the_switch_command(mod, tmp_path):
    init_git(tmp_path)
    git(tmp_path, "checkout", "-q", "-b", "feature/DEV-X-01")
    problem = mod._run_branch_problem("master")
    assert problem and "master" in problem and "feature/DEV-X-01" in problem and "git switch master" in problem


def test_declared_branch_but_on_another_branch_is_refused(mod, tmp_path):
    init_git(tmp_path)
    git(tmp_path, "checkout", "-q", "-b", "develop")
    problem = mod._run_branch_problem("master")
    assert problem and "develop" in problem and "master" in problem


def test_undeclared_on_a_task_branch_is_refused(mod, tmp_path):
    init_git(tmp_path)
    git(tmp_path, "checkout", "-q", "-b", "feature/TST-X-01")
    problem = mod._run_branch_problem(None)
    assert problem and "feature/TST-X-01" in problem and "integration_branch" in problem


@pytest.mark.parametrize("branch", ["master", "develop", "main"])
def test_undeclared_on_an_ordinary_branch_is_fine(mod, tmp_path, branch):
    init_git(tmp_path)
    if branch != "master":
        git(tmp_path, "checkout", "-q", "-b", branch)
    assert mod._run_branch_problem(None) is None


@pytest.mark.parametrize("declared", ["master", None])
def test_a_detached_head_is_refused(mod, tmp_path, declared):
    init_git(tmp_path)
    git(tmp_path, "checkout", "-q", "--detach")
    problem = mod._run_branch_problem(declared)
    assert problem and "detached" in problem


def test_not_a_git_work_tree_is_not_questioned(mod, tmp_path):
    assert mod._run_branch_problem("master") is None


def test_an_unreadable_branch_is_not_read_as_fine(mod, tmp_path, monkeypatch):
    init_git(tmp_path)
    real = mod._git_text

    def failing(*args, **kwargs):
        return (1, "") if args[:2] == ("branch", "--show-current") else real(*args, **kwargs)

    patch_ledger(monkeypatch, mod, "_git_text", failing)
    problem = mod._run_branch_problem("master")
    assert problem and "確かめられません" in problem


# --- run：何も記録せずに止まる ----------------------------------------------------------------------


def _ready_workspace(root: Path, declared: str | None):
    scope = {"product_code_paths": ["src/**"], "test_code_paths": ["tests/**"], "test_runner": {"components": {}}}
    if declared:
        scope["integration_branch"] = declared
    write_yaml(root / "project_scope.yaml", scope)
    write_yaml(root / "ledger" / "features" / "FUNC-100.yaml", {"feature_id": "FUNC-100", "title": "x", "status": "executing", "plan_version": 1})
    write_yaml(root / "ledger" / "tasks" / "DEV-X-01.yaml", {
        "id": "DEV-X-01", "feature_id": "FUNC-100", "title": "t", "objective": "o", "status": "ready", "execution_mode": "headless",
        "component": "backend", "checklist": []})
    (root / ".gitignore").write_text("runs/\n__pycache__/\ntools/\n", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "ledger")


@pytest.mark.parametrize("declared", ["master", None])
def test_run_on_a_task_branch_stops_before_recording_anything(mod, tmp_path, capsys, declared):
    init_git(tmp_path)
    _ready_workspace(tmp_path, declared)
    git(tmp_path, "checkout", "-q", "-b", "feature/DEV-X-00")

    rc = mod.cmd_run(argparse.Namespace(task_id="DEV-X-01"))

    err = capsys.readouterr().err
    assert rc == 1 and "feature/DEV-X-00" in err and "何も記録していません" in err
    assert not list((tmp_path / "ledger" / "executions").glob("*.yaml")) if (tmp_path / "ledger" / "executions").exists() else True
    assert yaml.safe_load((tmp_path / "ledger" / "tasks" / "DEV-X-01.yaml").read_text(encoding="utf-8"))["status"] == "ready"


# --- validate：記録済みの base_branch が Task 自身の枝 ----------------------------------------------


def _record_execution(root: Path, base_branch: str):
    write_yaml(root / "ledger" / "executions" / "EXEC-DEV-X-01-01.yaml", {
        "execution_id": "EXEC-DEV-X-01-01", "task_id": "DEV-X-01", "attempt": 1,
        "base_revision": git(root, "rev-parse", "--short", "HEAD"), "base_branch": base_branch})


def test_a_recorded_base_branch_that_is_the_task_branch_stops_validate(mod, tmp_path):
    init_git(tmp_path)
    git(tmp_path, "checkout", "-q", "-b", "feature/DEV-X-01")
    _record_execution(tmp_path, "feature/DEV-X-01")
    problem = mod._validate_base_problem("DEV-X-01", None)
    assert problem and "feature/DEV-X-01" in problem and "--base-revision" in problem


def test_an_explicit_base_revision_is_not_questioned_even_then(mod, tmp_path):
    init_git(tmp_path)
    git(tmp_path, "checkout", "-q", "-b", "feature/DEV-X-01")
    _record_execution(tmp_path, "feature/DEV-X-01")
    assert mod._validate_base_problem("DEV-X-01", "HEAD") is None


def test_a_recorded_base_branch_of_the_main_branch_is_fine(mod, tmp_path):
    init_git(tmp_path)
    git(tmp_path, "checkout", "-q", "-b", "feature/DEV-X-01")
    _record_execution(tmp_path, "master")
    assert mod._validate_base_problem("DEV-X-01", None) is None
