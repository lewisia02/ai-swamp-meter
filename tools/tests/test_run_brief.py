# `ledger.py run --brief <ファイル>`：メインセッションの補足（画面の下見の表など）を、依頼文（Context Pack）の末尾に足す。
#
# - 補足は「出力先」の前の節に入り、Test Case・設計が正であることを添える。実行記録に、ファイルの場所と中身の指紋を残す。
# - 読めない・空のファイル、テストを見ないWorkerのTaskでは、何も記録せずに止まる（補足にテストの中身が混ざると、見ない仕組みが崩れる）。
# - 付けなければ、依頼文も実行記録も今までと同じ。
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from test_failure_triage import DRIVER, git, read_yaml, write, write_yaml

REAL_ROOT = Path(__file__).resolve().parents[2]
BRIEF = "## 下見\n\n| 手順 | 目印 |\n|---|---|\n| 一覧を開く | `list-row` |\n"
SECTION = "## メインセッションからの補足"


@pytest.fixture()
def repo(tmp_path):
    root = tmp_path
    (root / "tools").mkdir()
    from conftest import copy_agents, copy_tools

    copy_tools(root / "tools")
    copy_agents(root, "dev-worker", "tester")
    write(root, "driver.py", DRIVER)
    write_yaml(root, "project_scope.yaml", {
        "product_code_paths": ["src/app/**"], "test_code_paths": ["src/tests/**"],
        "test_runner": {"default_component": "app", "components": {"app": {"cwd": "src", "commands": {
            "unit_test": [sys.executable, "-c", "pass"]}}}}})
    (root / "src").mkdir(exist_ok=True)     # 作業場所（cwd）。無いと run の前の確認が「作業場所：まだありません」で止める
    write(root, ".gitignore", "runs/\n__pycache__/\ndriver.py\nprompts.log\nresult.txt\n")
    git(root, "init", "-q", "-b", "main")
    assert subprocess.run([sys.executable, str(root / "tools" / "ledger.py"), "init"], cwd=root, capture_output=True).returncode == 0
    write_yaml(root, "ledger/features/FUNC-100.yaml", {
        "feature_id": "FUNC-100", "title": "t", "status": "executing", "plan_version": 1, "process_version": 3,
        "source_requirements": ["REQ-001"], "functional_units": ["FU-100-01"]})
    write_yaml(root, "ledger/functional_units/FU-100-01.yaml", {"id": "FU-100-01", "feature_id": "FUNC-100", "name": "一覧"})
    write_yaml(root, "ledger/test_cases/UT-100.yaml", {
        "id": "UT-100", "functional_unit_id": "FU-100-01", "viewpoint": "正常系", "applicability": "applicable", "risk_level": "low",
        "condition": "一覧を開く", "expected_result": "行が出る", "test_level": "unit"})
    write_yaml(root, "ledger/tasks/TST-100-01.yaml", {
        "id": "TST-100-01", "feature_id": "FUNC-100", "title": "テスト", "objective": "テスト", "status": "ready", "execution_mode": "headless",
        "test_mode": "test_first", "functional_units": ["FU-100-01"], "allowed_scope": ["src/tests/test_a.py"],
        "checklist": [{"id": "TST-100-01-C01", "description": "UT-100", "required": True, "verified_by": ["UT-100"]}]})
    write_yaml(root, "ledger/tasks/DEV-100-01.yaml", {
        "id": "DEV-100-01", "feature_id": "FUNC-100", "title": "実装", "objective": "一覧", "status": "ready", "execution_mode": "headless",
        "component": "app", "functional_units": ["FU-100-01"], "allowed_scope": ["src/app/a.py"],
        "protected_paths": ["src/tests/test_a.py"], "completion_checks": ["unit_test"],
        "checklist": [{"id": "DEV-100-01-C01", "description": "一覧", "required": True, "verified_by": ["UT-100"]}]})
    write(root, "brief/preview.md", BRIEF)
    write(root, "brief/empty.md", "  \n")
    git(root, "add", "-A")
    assert git(root, "commit", "-q", "-m", "base").returncode == 0
    write(root, "result.txt", "done")
    return root


def run(root: Path, task: str, *extra: str) -> subprocess.CompletedProcess:
    import os
    return subprocess.run([sys.executable, str(root / "driver.py"), str(root), "run", task, *extra], cwd=root, capture_output=True,
                          encoding="utf-8", errors="replace",
                          env={**os.environ, "PYTHONUTF8": "1", "FAKE_LOG": str(root / "prompts.log"), "FAKE_RESULT": str(root / "result.txt")})


def prompt(root: Path) -> str:
    return json.loads((root / "prompts.log").read_text(encoding="utf-8"))["prompt"]


def executions(root: Path) -> list[dict]:
    return [yaml.safe_load(p.read_text(encoding="utf-8")) for p in sorted((root / "ledger" / "executions").glob("*.yaml"))]


def test_the_brief_goes_into_the_prompt_before_the_output_section_and_is_fingerprinted(repo):
    r = run(repo, "TST-100-01", "--brief", "brief/preview.md")
    assert (repo / "prompts.log").exists(), r.stdout + r.stderr
    text = prompt(repo)
    assert SECTION in text
    section = text.split(SECTION)[1].split("\n## 出力先")[0]
    assert "| 一覧を開く | `list-row` |" in section
    assert "Test Caseの確認内容・期待結果、設計と食い違うときは、それらが正" in section
    assert text.index(SECTION) < text.index("## 出力先")
    [execution] = executions(repo)
    assert execution["brief"] == {"path": "brief/preview.md",
                                  "sha256": hashlib.sha256((repo / "brief/preview.md").read_bytes()).hexdigest()}


def test_without_a_brief_nothing_changes(repo):
    r = run(repo, "TST-100-01")
    assert (repo / "prompts.log").exists(), r.stdout + r.stderr
    assert SECTION not in prompt(repo)
    assert "brief" not in executions(repo)[0]


@pytest.mark.parametrize("path, message", [
    pytest.param("brief/no-such.md", "読めません", id="missing"),
    pytest.param("brief/empty.md", "空です", id="empty"),
])
def test_an_unreadable_or_empty_brief_stops_before_recording_anything(repo, path, message):
    r = run(repo, "TST-100-01", "--brief", path)
    assert r.returncode == 1 and message in r.stderr and "何も記録していません" in r.stderr
    assert not (repo / "prompts.log").exists()
    assert executions(repo) == []
    assert read_yaml(repo, "ledger/tasks/TST-100-01.yaml")["status"] == "ready"


def test_a_brief_is_refused_for_a_blind_worker_task(repo):
    r = run(repo, "DEV-100-01", "--brief", "brief/preview.md")
    assert r.returncode == 1 and "テストを見ないWorker" in r.stderr
    assert not (repo / "prompts.log").exists()
    assert executions(repo) == []
    assert read_yaml(repo, "ledger/tasks/DEV-100-01.yaml")["status"] == "ready"
