# Taskのブランチの確認（validate・run-test-code-review・run-failure-review）と、validateの差分の基準が壊れているときの停止の回帰テスト。
# 本物のgitで確かめる。出典：FUNC-019 の実運用で、(1) masterで validate を流して、実装の無い状態で誤って failed にした、
# (2) Workerがマージのcommitを amend し、枝が master の先頭を祖先に持たなくなって、差分の基準が取り違えられた。
import subprocess
from pathlib import Path

from conftest import load_ledger, patch_ledger
from test_reopen_test_task import TST, UT, _setup, _test_task, ledger, read_yaml, repo, write_yaml  # noqa: F401


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                          cwd=root, check=True, capture_output=True, encoding="utf-8").stdout.strip()


def commit_file(root: Path, rel: str, text: str = "x\n", msg: str = "c") -> str:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", msg)
    return git(root, "rev-parse", "HEAD")


def init_git(root: Path) -> None:
    git(root, "init", "-q", "-b", "master")
    commit_file(root, "base.txt", msg="base")


def _mod(root: Path):
    return load_ledger(root / "tools" / "ledger.py", f"ledger_branch_{abs(hash(str(root)))}")


# --- (c) Taskのブランチの確認 ---------------------------------------------------------------------


def test_no_problem_when_the_task_branch_does_not_exist(tmp_path, monkeypatch):
    init_git(tmp_path)
    ledger_mod = _mod_for(tmp_path, monkeypatch)
    assert ledger_mod._task_branch_problem("DEV-X-01") is None


def test_no_problem_on_the_task_branch(tmp_path, monkeypatch):
    init_git(tmp_path)
    git(tmp_path, "checkout", "-q", "-b", "feature/DEV-X-01")
    assert _mod_for(tmp_path, monkeypatch)._task_branch_problem("DEV-X-01") is None


def test_problem_on_another_branch_names_the_checkout_command(tmp_path, monkeypatch):
    init_git(tmp_path)
    git(tmp_path, "branch", "feature/DEV-X-01")
    problem = _mod_for(tmp_path, monkeypatch)._task_branch_problem("DEV-X-01")
    assert problem and "git checkout feature/DEV-X-01" in problem and "master" in problem


def test_problem_on_a_detached_head(tmp_path, monkeypatch):
    init_git(tmp_path)
    git(tmp_path, "branch", "feature/DEV-X-01")
    git(tmp_path, "checkout", "-q", "--detach")
    problem = _mod_for(tmp_path, monkeypatch)._task_branch_problem("DEV-X-01")
    assert problem and "git checkout feature/DEV-X-01" in problem


def test_a_similar_branch_name_is_not_the_task_branch(tmp_path, monkeypatch):
    init_git(tmp_path)
    git(tmp_path, "branch", "feature/DEV-X-01")
    git(tmp_path, "checkout", "-q", "-b", "feature/DEV-X-010")
    assert _mod_for(tmp_path, monkeypatch)._task_branch_problem("DEV-X-01")


def test_no_problem_outside_a_git_repository(tmp_path, monkeypatch):
    assert _mod_for(tmp_path, monkeypatch)._task_branch_problem("DEV-X-01") is None


def _mod_for(root: Path, monkeypatch):
    from conftest import copy_tools
    tools = root / "tools"
    if not tools.exists():
        tools.mkdir()
        copy_tools(tools)
    mod = _mod(root)
    patch_ledger(monkeypatch, mod, "REPO_ROOT", root)
    return mod


def _setup_with_branch(repo: Path, task_status="verification"):
    _setup(repo, test_task=_test_task(task_status), failure={"class": "test_defect", "note": "x", "review": {"status": "pending"}})
    init_git(repo)
    git(repo, "branch", f"feature/{TST}")


def test_validate_stops_on_the_wrong_branch_without_touching_the_task(repo):
    _setup_with_branch(repo)

    result = ledger(repo, "validate", TST, str(repo / "runs" / "none.yaml"))

    assert result.returncode == 1
    assert f"git checkout feature/{TST}" in result.stderr
    assert read_yaml(repo / "ledger" / "tasks" / f"{TST}.yaml")["status"] == "verification"     # failed にしていない


def test_run_test_code_review_stops_on_the_wrong_branch(repo):
    _setup_with_branch(repo)

    result = ledger(repo, "run-test-code-review", TST)

    assert result.returncode == 1
    assert f"git checkout feature/{TST}" in result.stderr


def test_run_failure_review_stops_on_the_wrong_branch(repo):
    _setup_with_branch(repo, task_status="completed")

    result = ledger(repo, "run-failure-review", UT)

    assert result.returncode == 1
    assert "git checkout feature/" in result.stderr


def test_validate_on_the_task_branch_gets_past_the_branch_check(repo):
    _setup_with_branch(repo)
    git(repo, "checkout", "-q", f"feature/{TST}")

    result = ledger(repo, "validate", TST, str(repo / "runs" / "none.yaml"))

    assert "git checkout" not in result.stderr and "完了報告が見つかりません" in result.stderr


# --- (d) 履歴を書き換えて、差分の基準が壊れたとき --------------------------------------------------


def _amended_history(root: Path, *, amend: bool) -> str:
    """masterのマージcommit(M)から枝を切り、実装を足す。amend=Trueなら、Mをamendして足す（Workerの操作）。戻り値は、枝を切った時点のM。"""
    init_git(root)
    git(root, "checkout", "-q", "-b", "feature/TST")
    commit_file(root, "tests/t.py", msg="test")
    git(root, "checkout", "-q", "master")
    commit_file(root, "ledger/x.yaml", msg="record")
    git(root, "merge", "--no-ff", "-q", "feature/TST", "-m", "merge")
    merge = git(root, "rev-parse", "HEAD")
    git(root, "checkout", "-q", "-b", "feature/DEV")
    (root / "app").mkdir()
    (root / "app" / "impl.py").write_text("x = 1\n", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "--amend", "-m", "DEC: dummy") if amend else git(root, "commit", "-q", "-m", "impl")
    commit_file(root, "app/impl2.py", msg="impl2")
    return merge


def _record_execution(root: Path, base: str):
    write_yaml(root / "ledger" / "executions" / "EXEC-DEV-X-01-01.yaml",
               {"execution_id": "EXEC-DEV-X-01-01", "task_id": "DEV-X-01", "attempt": 1, "base_revision": base, "base_branch": "master"})


def test_amending_the_merge_commit_is_reported_as_a_broken_base(tmp_path, monkeypatch):
    mod = _mod_for(tmp_path, monkeypatch)
    merge = _amended_history(tmp_path, amend=True)
    _record_execution(tmp_path, merge)

    problem = mod._validate_base_problem("DEV-X-01", None)

    assert problem and merge[:7] in problem and "--base-revision" in problem


def test_a_normal_history_has_no_base_problem(tmp_path, monkeypatch):
    mod = _mod_for(tmp_path, monkeypatch)
    merge = _amended_history(tmp_path, amend=False)
    _record_execution(tmp_path, merge)

    assert mod._validate_base_problem("DEV-X-01", None) is None


def test_an_explicit_base_revision_is_not_questioned(tmp_path, monkeypatch):
    mod = _mod_for(tmp_path, monkeypatch)
    merge = _amended_history(tmp_path, amend=True)
    _record_execution(tmp_path, merge)

    assert mod._validate_base_problem("DEV-X-01", "HEAD~1") is None


def test_no_base_problem_without_an_execution_or_with_an_unknown_revision(tmp_path, monkeypatch):
    mod = _mod_for(tmp_path, monkeypatch)
    _amended_history(tmp_path, amend=False)
    assert mod._validate_base_problem("DEV-X-01", None) is None          # 実行記録が無い（run していない）
    _record_execution(tmp_path, "deadbeef")
    assert mod._validate_base_problem("DEV-X-01", None) is None          # このリポジトリに無いcommit（別の端末の記録など）


def test_the_old_behaviour_picked_one_of_two_merge_bases_silently(tmp_path, monkeypatch):
    # 問題の再現：amend したあと、master との merge-base が2つ出る。_merge_base は黙って1つを選ぶ（これが基準の取り違えの原因）
    _mod_for(tmp_path, monkeypatch)
    _amended_history(tmp_path, amend=True)
    assert len(git(tmp_path, "merge-base", "--all", "HEAD", "master").splitlines()) == 2


def test_validate_stops_before_recording_anything_when_the_base_is_broken(repo):
    merge = _amended_history(repo, amend=True)
    write_yaml(repo / "ledger" / "tasks" / "DEV-X-01.yaml", {
        "id": "DEV-X-01", "feature_id": "FUNC-100", "title": "t", "objective": "o", "status": "verification",
        "execution_mode": "headless", "checklist": [{"id": "DEV-X-01-C01", "required": True, "verified_by": ["review"]}]})
    _record_execution(repo, merge)
    report = repo / "runs" / "r.yaml"
    write_yaml(report, {"task_id": "DEV-X-01", "status": "completed", "checklist_results": [], "problems": [], "findings": []})
    git(repo, "checkout", "-q", "-b", "scratch")      # 検査の順序の確認：枝の確認（無い枝は対象外）と、基準の確認は別

    result = ledger(repo, "validate", "DEV-X-01", str(report))

    assert result.returncode == 1 and "--base-revision" in result.stderr
    assert read_yaml(repo / "ledger" / "tasks" / "DEV-X-01.yaml")["status"] == "verification"
