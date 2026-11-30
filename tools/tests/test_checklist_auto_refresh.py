# Ledgerを書き換えるコマンドの後に、実装チェックリスト（runs/reports/checklist-<FUNC>.md）が作り直されることの回帰テスト。
#
# チェックリストは実行時点のLedgerを写したスナップショットで、runs/（git管理外）にある。
# 作り直さないと、計画段階の全項目「未」の版が残り、実装完了後に進捗の根拠として誤読される。
# REPO_ROOT は ledger.py の `__file__` から固定されるため、tools/一式を
# 一時ディレクトリへ複写し、独立したLedgerで検証する（実データを汚さない）。
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REAL_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture()
def repo(tmp_path):
    tools_dst = tmp_path / "tools"
    tools_dst.mkdir()
    from conftest import copy_tools

    copy_tools(tools_dst)
    ledger_py = tools_dst / "ledger.py"
    subprocess.run([sys.executable, str(ledger_py), "init"], cwd=tmp_path, check=True,
                   capture_output=True, encoding="utf-8")
    plan = {
        "feature_id": "FUNC-100", "feature_title": "テスト用Feature", "source_requirements": ["REQ-100"],
        "functional_units": [{"id": "FU-100-01", "feature_id": "FUNC-100", "name": "テスト用FU",
                              "objective": "テスト用", "source_requirements": ["REQ-100"]}],
        "dev_tasks": [{
            "id": "DEV-100-01", "feature_id": "FUNC-100", "functional_units": ["FU-100-01"],
            "title": "テスト用Task", "objective": "テスト用", "status": "draft", "execution_mode": "headless",
            "depends_on": [], "allowed_scope": ["src/x.py"], "protected_paths": [], "forbidden_changes": [],
            "completion_checks": ["lint"],
            "checklist": [{"id": "DEV-100-01-C01", "description": "テスト用", "required": True,
                           "verified_by": ["gate"]}],
        }],
        "test_tasks": [], "test_cases": [],
    }
    plan_path = tmp_path / "plan.yaml"
    plan_path.write_text(yaml.safe_dump(plan, allow_unicode=True), encoding="utf-8")
    r = subprocess.run([sys.executable, str(ledger_py), "import-plan", str(plan_path)], cwd=tmp_path,
                       capture_output=True, encoding="utf-8", errors="replace")
    assert r.returncode == 0, r.stderr
    return tmp_path, ledger_py


def run(repo, *argv):
    tmp_path, ledger_py = repo
    return subprocess.run([sys.executable, str(ledger_py), *argv], cwd=tmp_path,
                          capture_output=True, encoding="utf-8", errors="replace")


def checklist_path(repo):
    return repo[0] / "runs" / "reports" / "checklist-FUNC-100.md"


def test_record_gate_refreshes_a_stale_checklist(repo):
    task_path = repo[0] / "ledger" / "tasks" / "DEV-100-01.yaml"
    task = yaml.safe_load(task_path.read_text(encoding="utf-8"))
    task["status"] = "verification"  # record-gateはvalidate済み（verification）のTaskだけ受け付ける
    task_path.write_text(yaml.safe_dump(task, allow_unicode=True), encoding="utf-8")
    path = checklist_path(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("STALE", encoding="utf-8")
    r = run(repo, "record-gate", "DEV-100-01-C01", "--method", "manual_review",
            "--source", "テスト", "--result", "passed", "--artifact", "tools/ledger.py")
    assert r.returncode == 0, r.stderr
    content = path.read_text(encoding="utf-8")
    assert "STALE" not in content
    assert "# 実装チェックリスト　FUNC-100" in content


def test_cancel_refreshes_checklist_via_task_feature(repo):
    # 引数がTask IDのコマンドでも、Taskの属するFeatureのチェックリストが作り直される。
    # draftのTaskは中止できず失敗するが、作り直しは本来の結果と無関係に行われる。
    path = checklist_path(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("STALE", encoding="utf-8")
    run(repo, "cancel", "DEV-100-01", "--by", "STK-01", "--reason", "テスト")
    assert "STALE" not in path.read_text(encoding="utf-8")


def test_unknown_task_does_not_create_a_checklist_or_change_the_result(repo):
    r = run(repo, "cancel", "DEV-999-99", "--by", "STK-01", "--reason", "テスト")
    assert r.returncode != 0  # 本来のエラーのまま
    assert "Traceback" not in r.stderr
    assert not checklist_path(repo).exists()


def test_read_only_command_does_not_write_a_checklist(repo):
    r = run(repo, "show", "feature", "FUNC-100")
    assert not checklist_path(repo).exists(), r.stderr
