# 検査のツールが起動できないことを、Workerの実装の不合格と取り違えないことの回帰テスト。
#
# (a) run・run-review は、実行の前に project_scope.yaml の environment_checks を確かめ（判定はセッション開始の Hook と同じ）、
#     動かないものがあれば、Workerを起動せず・台帳を変えずに止まる（以前は、別の端末で作った .venv 等で検査が起動できず、
#     Taskが failed になって試行を1回使った）。
# (b) validate の完了チェックで、検査を実行できなかった（コマンドが無い・定義が無い）ときは、合否が分からないので
#     failed にせず、時間切れと同じく、状態を変えずに止まる。
#
# 何も起きないのが正常な検査なので、止まる側を先に確かめる。
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

from test_blind_worker_phase2_hide import REAL_ROOT, git, repo, run_fake  # noqa: F401  repo は fixture

FAILING = {"name": "検査のツール", "run": [sys.executable, "-c", "import sys; sys.exit(3)"], "fix": "作り直す"}
PASSING = {"name": "検査のツール", "run": [sys.executable, "-c", "pass"]}


def set_environment_checks(root: Path, items: list[dict], with_hook: bool = True) -> None:
    if with_hook:
        (root / ".claude" / "hooks").mkdir(parents=True, exist_ok=True)
        shutil.copy(REAL_ROOT / ".claude" / "hooks" / "check_environment.py", root / ".claude" / "hooks" / "check_environment.py")
    scope_path = root / "project_scope.yaml"
    scope = yaml.safe_load(scope_path.read_text(encoding="utf-8"))
    scope["environment_checks"] = items
    scope_path.write_text(yaml.safe_dump(scope, allow_unicode=True, sort_keys=False), encoding="utf-8")
    git(root, "add", "-A")
    assert git(root, "commit", "-q", "-m", "環境の確認").returncode == 0


def task_status(root: Path) -> str:
    return yaml.safe_load((root / "ledger" / "tasks" / "DEV-100-01.yaml").read_text(encoding="utf-8"))["status"]


# ---------- (a) run の前の環境の確認 ----------


def test_run_stops_before_starting_the_worker_when_the_environment_does_not_work(repo):
    set_environment_checks(repo, [FAILING])

    result = run_fake(repo)

    assert result.returncode == 1
    assert "環境の確認で動かないものがあるため、run を実行しません" in result.stderr
    assert "検査のツール：終了コード3" in result.stderr and "直し方：作り直す" in result.stderr
    assert task_status(repo) == "ready"
    assert not (repo / "fake.json").exists()                              # Worker（claude）を起動していない
    assert list((repo / "ledger" / "executions").glob("*.yaml")) == []    # 実行記録も作らない


def test_run_stops_when_the_checks_are_defined_but_the_judge_is_missing(repo):
    set_environment_checks(repo, [PASSING], with_hook=False)

    result = run_fake(repo)

    assert result.returncode == 1 and "check_environment.py）がありません" in result.stderr
    assert task_status(repo) == "ready"


def test_run_goes_on_when_the_environment_works(repo):
    set_environment_checks(repo, [PASSING])

    result = run_fake(repo)

    assert result.returncode == 0, result.stderr
    assert "環境の確認" not in result.stderr
    assert (repo / "fake.json").exists()


# ---------- (b) validate で検査を実行できないとき ----------


def test_validate_stops_without_failing_the_task_when_a_check_cannot_run(tmp_path):
    from conftest import copy_tools

    (tmp_path / "tools").mkdir()
    copy_tools(tmp_path / "tools")
    subprocess.run([sys.executable, str(tmp_path / "tools" / "ledger.py"), "init"], cwd=tmp_path, check=True, capture_output=True)
    (tmp_path / "src").mkdir()
    (tmp_path / "project_scope.yaml").write_text(yaml.safe_dump({
        "product_code_paths": ["src/**"],
        "test_runner": {"default_component": "app", "components": {"app": {"cwd": "src", "commands": {
            "lint": ["no-such-command-for-ledger-test"]}}}}}), encoding="utf-8")
    task_file = tmp_path / "ledger" / "tasks" / "DEV-100-01.yaml"
    task_file.write_text(yaml.safe_dump({
        "id": "DEV-100-01", "feature_id": "FUNC-100", "title": "t", "objective": "o", "status": "verification",
        "execution_mode": "headless", "completion_checks": ["lint"],
        "checklist": [{"id": "DEV-100-01-C01", "required": True, "verified_by": ["review"]}],
    }, allow_unicode=True), encoding="utf-8")
    report = tmp_path / "report.yaml"
    report.write_text(yaml.safe_dump({"task_id": "DEV-100-01", "status": "completed", "checklist_results": [
        {"checklist_id": "DEV-100-01-C01", "status": "satisfied", "evidence": [{"type": "code_symbol", "path": "src/a.py"}]}]}),
        encoding="utf-8")

    result = subprocess.run([sys.executable, str(tmp_path / "tools" / "ledger.py"), "validate", "DEV-100-01", str(report)],
                            cwd=tmp_path, capture_output=True, encoding="utf-8", errors="replace")

    assert result.returncode == 1
    assert "検査を実行できません" in result.stderr and "コマンド未導入" in result.stderr
    assert "Traceback" not in result.stderr
    assert yaml.safe_load(task_file.read_text(encoding="utf-8"))["status"] == "verification"   # failed にしない
    assert list((tmp_path / "ledger" / "evidence").glob("*.yaml")) == []
