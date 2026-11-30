# ledger.py human-gate の、stale化したEvidenceに対する承認拒否判定の回帰テスト。
#
# 同じChecklist項目に対してvalidなEvidenceが別途登録されていれば（再確認・再登録済み。
# coding-authoring「stale化への対応」）、旧いstale Evidenceが残っていても承認を妨げない。
# 「stale化したEvidenceが1件でもあれば拒否する」という素朴な判定だと、旧Evidenceを
# 監査記録として残す設計（Evidence Schemaの方針）そのものが、二度と承認できない状態を
# 作ってしまう。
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
    from conftest import copy_tools, write_empty_decision_register

    copy_tools(tools_dst)
    write_empty_decision_register(tmp_path)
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


def _base_feature(status: str) -> dict:
    return {
        "feature_id": "FUNC-100",
        "title": "テスト機能",
        "status": status,
        "plan_version": 1,
        "source_requirements": ["REQ-001"],
    }


def _base_task() -> dict:
    return {
        "id": "DEV-100-01",
        "feature_id": "FUNC-100",
        "title": "テストTask",
        "objective": "テスト",
        "status": "completed",
        "execution_mode": "headless",
        "checklist": [
            {"id": "DEV-100-01-C01", "required": True, "verified_by": ["review"]},
        ],
    }


def _evidence(evd_id: str, validity: str) -> dict:
    return {
        "evidence_id": evd_id,
        "claim": "DEV-100-01-C01",
        "subject_revision": "abc1234",
        "method": "manual_review",
        "result": "passed",
        "artifact_refs": ["src/x.py"],
        "validity": validity,
        "related_checklist_id": "DEV-100-01-C01",
    }


def test_stale_evidence_does_not_block_when_valid_replacement_exists(repo: Path):
    write_yaml(repo / "ledger" / "features" / "FUNC-100.yaml", _base_feature("human_review"))
    write_yaml(repo / "ledger" / "tasks" / "DEV-100-01.yaml", _base_task())
    write_yaml(repo / "ledger" / "evidence" / "EVD-001.yaml", _evidence("EVD-001", "stale"))
    write_yaml(repo / "ledger" / "evidence" / "EVD-002.yaml", _evidence("EVD-002", "valid"))
    retro = repo / "docs" / "05_Development" / "03_Notes" / "実装後の振り返り_FUNC-100.md"
    retro.parent.mkdir(parents=True, exist_ok=True)
    retro.write_text("記入済みの振り返り", encoding="utf-8")

    result = ledger(repo, "human-gate", "FUNC-100", "--approve", "--by", "STK-004")

    assert result.returncode == 0, result.stderr
    feature = yaml.safe_load((repo / "ledger" / "features" / "FUNC-100.yaml").read_text(encoding="utf-8"))
    assert feature["status"] == "closed"


def test_stale_evidence_blocks_when_no_valid_replacement_exists(repo: Path):
    write_yaml(repo / "ledger" / "features" / "FUNC-100.yaml", _base_feature("human_review"))
    write_yaml(repo / "ledger" / "tasks" / "DEV-100-01.yaml", _base_task())
    write_yaml(repo / "ledger" / "evidence" / "EVD-001.yaml", _evidence("EVD-001", "stale"))

    result = ledger(repo, "human-gate", "FUNC-100", "--approve", "--by", "STK-004")

    assert result.returncode == 1
    assert "EVD-001" in result.stderr
