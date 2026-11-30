# tools/ledger_rules.yaml の状態遷移表と、それを強制するledger.pyの実装
# （_set_task_status・_set_feature_status、および新設のcancelサブコマンド）の回帰テスト。
#
# ledger_rules.yamlは「唯一の正本」を名乗るため、表にある遷移が実装で使われる／
# 表に無い遷移は実装からも起こせないことを確かめる。
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REAL_ROOT = Path(__file__).resolve().parents[2]

from conftest import load_ledger  # noqa: E402

ledger_module = load_ledger(REAL_ROOT / "tools" / "ledger.py", "ledger_under_test")


@pytest.fixture()
def repo(tmp_path):
    tools_dst = tmp_path / "tools"
    tools_dst.mkdir()
    from conftest import copy_tools

    copy_tools(tools_dst)
    ledger(tmp_path, "init")
    return tmp_path


def ledger(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(root / "tools" / "ledger.py"), *args],
        cwd=root, capture_output=True, encoding="utf-8", errors="replace",
    )


def write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def read_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _feature(status: str) -> dict:
    return {
        "feature_id": "FUNC-100",
        "title": "テスト機能",
        "status": status,
        "plan_version": 1,
        "source_requirements": ["REQ-001"],
    }


def _task(status: str) -> dict:
    return {
        "id": "DEV-100-01",
        "feature_id": "FUNC-100",
        "title": "テストTask",
        "objective": "テスト",
        "status": status,
        "execution_mode": "headless",
        "checklist": [
            {"id": "DEV-100-01-C01", "required": True, "verified_by": ["review"]},
        ],
    }


def _review_report(feature_id: str, judgment: str) -> dict:
    return {
        "feature_id": feature_id,
        "reviewed_tasks": ["DEV-100-01"],
        "findings": [],
        "overall_judgment": judgment,
    }


# --- Feature: import-review はexecuting以外を拒否する（ガード漏れの回帰） -----


def test_import_review_rejects_feature_not_executing(repo: Path):
    write_yaml(repo / "ledger" / "features" / "FUNC-100.yaml", _feature("planning"))
    write_yaml(repo / "ledger" / "tasks" / "DEV-100-01.yaml", _task("completed"))
    report_path = repo / "runs" / "review.yaml"
    write_yaml(report_path, _review_report("FUNC-100", "approved"))

    result = ledger(repo, "import-review", str(report_path))

    assert result.returncode == 1
    assert "executing" in result.stderr
    feature = read_yaml(repo / "ledger" / "features" / "FUNC-100.yaml")
    assert feature["status"] == "planning"  # 拒否されて変化していないこと


def test_import_review_accepts_executing_feature(repo: Path):
    write_yaml(repo / "ledger" / "features" / "FUNC-100.yaml", _feature("executing"))
    write_yaml(repo / "ledger" / "tasks" / "DEV-100-01.yaml", _task("completed"))
    # 完了したTaskの必須Checklist項目には、validなEvidenceが要る（無いままのapprovedは登録できない）
    write_yaml(repo / "ledger" / "evidence" / "EVD-001.yaml", {
        "evidence_id": "EVD-001", "claim": "DEV-100-01-C01", "subject_revision": "abc1234",
        "method": "manual_review", "result": "passed", "artifact_refs": ["src/x.py"],
        "validity": "valid", "related_checklist_id": "DEV-100-01-C01",
    })
    report_path = repo / "runs" / "review.yaml"
    write_yaml(report_path, _review_report("FUNC-100", "approved"))

    result = ledger(repo, "import-review", str(report_path))

    assert result.returncode == 0, result.stderr
    feature = read_yaml(repo / "ledger" / "features" / "FUNC-100.yaml")
    assert feature["status"] == "human_review"


# --- Task: cancel サブコマンド -------------------------------------------------------


@pytest.mark.parametrize("status", ["blocked", "ready", "failed"])
def test_cancel_allowed_from_pre_execution_states(repo: Path, status):
    write_yaml(repo / "ledger" / "tasks" / "DEV-100-01.yaml", _task(status))

    result = ledger(repo, "cancel", "DEV-100-01", "--by", "STK-XX", "--reason", "スコープ外化")

    assert result.returncode == 0, result.stderr
    task = read_yaml(repo / "ledger" / "tasks" / "DEV-100-01.yaml")
    assert task["status"] == "cancelled"
    assert task["cancelled"]["reason"] == "スコープ外化"
    assert task["cancelled"]["decided_by"] == "STK-XX"


@pytest.mark.parametrize("status", ["running", "verification", "completed", "cancelled"])
def test_cancel_rejected_once_task_is_in_flight_or_terminal(repo: Path, status):
    write_yaml(repo / "ledger" / "tasks" / "DEV-100-01.yaml", _task(status))

    result = ledger(repo, "cancel", "DEV-100-01", "--by", "STK-XX", "--reason", "x")

    assert result.returncode == 1
    task = read_yaml(repo / "ledger" / "tasks" / "DEV-100-01.yaml")
    assert task["status"] == status  # 変化していないこと


# --- failedからの再検証（runを挟まないvalidateの再実行）は、verification・completedへ --------
# --- 直接進めること（validateはfailed状態のTaskへも、runなしで再実行されうるため）。 -----------


@pytest.mark.parametrize("to_status", ["verification", "completed", "running"])
def test_failed_task_can_reach_verification_or_completed_via_revalidate(to_status):
    _validate_transition = ledger_module._validate_transition
    _validate_transition("Task", "task_states", "failed", to_status)  # raises on failure


def test_failed_task_cannot_reach_blocked_directly():
    with pytest.raises(ledger_module.LedgerStateError):
        ledger_module._validate_transition("Task", "task_states", "failed", "blocked")


# --- ledger.py自身の状態変更の入口（_set_task_status・_set_feature_status）が、 ---
# --- ledger_rules.yamlに無い遷移を拒否すること（表と実装の一致をコード側からも縛る） -----


def test_ledger_rules_yaml_has_no_dead_enum_values_left_undocumented():
    """ledger_rules.yamlのvaluesと、実装が実際に代入する値の集合が一致することを、
    ソースを機械的に読んで確認する。ここでは「表にある値が最低1箇所は代入されている」ことだけを
    確認する（完全な静的解析は行わない。draft/blocked等、作成時にだけ登場する値も対象に含める）。"""
    rules = yaml.safe_load((REAL_ROOT / "tools" / "ledger_rules.yaml").read_text(encoding="utf-8"))
    # 実装は ledger.py と、そこから分けたモジュール（ledgerlib/）にある
    files = [REAL_ROOT / "tools" / "ledger.py", *sorted((REAL_ROOT / "tools" / "ledgerlib").rglob("*.py"))]
    source = "\n".join(p.read_text(encoding="utf-8") for p in files)

    for status in rules["task_states"]["values"]:
        if status == "draft":
            continue  # draftは作成中の一瞬だけ経由し、保存されない旨をmeaningに明記済み
        assert f'"{status}"' in source, f"task_states値 {status} がledger.py中に見当たりません"

    for status in rules["feature_states"]["values"]:
        if status in ("draft", "ready"):
            continue  # draft: エンティティ未作成の状態そのもの / ready: cmd_startが辞書リテラルで直接構成
        assert f'"{status}"' in source, f"feature_states値 {status} がledger.py中に見当たりません"
