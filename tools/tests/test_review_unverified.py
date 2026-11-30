# レビュアーが「確認できなかった」とした項目（type=unverifiedのFinding）の扱いの回帰テスト。
#
# 背景：feature-reviewerは、確認できなかった項目をnotesに書いたままapprovedを返せた。
# ledger.pyはnotesを読まず、台帳にも提出物にも残らないため、「確認できていない」が「問題なし」と
# 同じ見た目で承認に届いた。unverifiedのFindingにすることで、(1)台帳に残り、(2)提出物の冒頭と
# 承認サマリーに出て、(3)human-gate --approve が、人が受け入れるまで通らないようにする。
#
# 何も起きないのが正常な検査（承認の拒否）なので、「拒否される」側を先に確かめる。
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


def read_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def seed(root: Path, status: str) -> None:
    """Feature（指定の状態）・完了済みTask・validなEvidence・記入済みの振り返りを置く。"""
    write_yaml(root / "ledger" / "features" / "FUNC-100.yaml", {
        "feature_id": "FUNC-100", "title": "テスト機能", "status": status, "plan_version": 1,
        "source_requirements": ["REQ-001"],
    })
    write_yaml(root / "ledger" / "tasks" / "DEV-100-01.yaml", {
        "id": "DEV-100-01", "feature_id": "FUNC-100", "title": "テストTask", "objective": "テスト",
        "status": "completed", "execution_mode": "headless",
        "checklist": [{"id": "DEV-100-01-C01", "required": True, "verified_by": ["review"]}],
    })
    write_yaml(root / "ledger" / "evidence" / "EVD-001.yaml", {
        "evidence_id": "EVD-001", "claim": "DEV-100-01-C01", "subject_revision": "abc1234",
        "method": "manual_review", "result": "passed", "artifact_refs": ["src/x.py"],
        "validity": "valid", "related_checklist_id": "DEV-100-01-C01",
    })
    retro = root / "docs" / "05_Development" / "03_Notes" / "実装後の振り返り_FUNC-100.md"
    retro.parent.mkdir(parents=True, exist_ok=True)
    retro.write_text("記入済みの振り返り", encoding="utf-8")


def unverified_finding(rid: str, status: str = "open", severity: str = "medium") -> dict:
    return {
        "id": rid, "feature_id": "FUNC-100", "type": "unverified", "severity": severity,
        "description": "確認できなかった範囲：保護テストの本文と仕様書の突合", "status": status,
    }


def review_report(findings: list[dict], notes: list[str] | None = None, judgment: str = "approved") -> dict:
    report = {
        "feature_id": "FUNC-100", "reviewed_tasks": ["DEV-100-01"], "findings": findings,
        "overall_judgment": judgment,
    }
    if notes is not None:
        report["notes"] = notes
    return report


UNVERIFIED_IN_REPORT = {
    "type": "unverified", "severity": "minor",
    "description": "確認できなかった範囲：保護テストの本文と仕様書の突合",
}


# ---------- 承認の拒否（反応することを先に確かめる） ----------


def test_approve_is_blocked_while_unverified_finding_is_open(repo: Path):
    seed(repo, "human_review")
    write_yaml(repo / "ledger" / "review_findings" / "RVF-001.yaml", unverified_finding("RVF-001"))

    result = ledger(repo, "human-gate", "FUNC-100", "--approve", "--by", "STK-004")

    assert result.returncode == 1
    assert "RVF-001" in result.stderr
    assert "--accept-unverified" in result.stderr
    feature = read_yaml(repo / "ledger" / "features" / "FUNC-100.yaml")
    assert feature["status"] == "human_review"  # 拒否では何も書き換えない
    assert read_yaml(repo / "ledger" / "review_findings" / "RVF-001.yaml")["status"] == "open"


def test_approve_passes_when_unverified_is_accepted_and_records_who(repo: Path):
    seed(repo, "human_review")
    write_yaml(repo / "ledger" / "review_findings" / "RVF-001.yaml", unverified_finding("RVF-001"))

    result = ledger(repo, "human-gate", "FUNC-100", "--approve", "--by", "STK-004",
                    "--accept-unverified", "RVF-001")

    assert result.returncode == 0, result.stderr
    assert read_yaml(repo / "ledger" / "features" / "FUNC-100.yaml")["status"] == "closed"
    finding = read_yaml(repo / "ledger" / "review_findings" / "RVF-001.yaml")
    assert finding["status"] == "accepted"
    assert finding["accepted_by"] == "STK-004"
    assert finding["accepted_at"]


def test_partial_acceptance_is_blocked_and_leaves_everything_unchanged(repo: Path):
    seed(repo, "human_review")
    write_yaml(repo / "ledger" / "review_findings" / "RVF-001.yaml", unverified_finding("RVF-001"))
    write_yaml(repo / "ledger" / "review_findings" / "RVF-002.yaml", unverified_finding("RVF-002"))

    result = ledger(repo, "human-gate", "FUNC-100", "--approve", "--by", "STK-004",
                    "--accept-unverified", "RVF-001")

    assert result.returncode == 1
    assert "RVF-002" in result.stderr
    # 一部だけ受け入れても、承認が通らない限り受け入れの記録は書かない
    assert read_yaml(repo / "ledger" / "review_findings" / "RVF-001.yaml")["status"] == "open"
    assert read_yaml(repo / "ledger" / "features" / "FUNC-100.yaml")["status"] == "human_review"


def test_accepting_an_id_that_is_not_an_unverified_finding_is_rejected(repo: Path):
    seed(repo, "human_review")
    other = unverified_finding("RVF-001")
    other["type"] = "code_quality"
    write_yaml(repo / "ledger" / "review_findings" / "RVF-001.yaml", other)

    result = ledger(repo, "human-gate", "FUNC-100", "--approve", "--by", "STK-004",
                    "--accept-unverified", "RVF-001,RVF-999")

    assert result.returncode == 1
    assert "RVF-001" in result.stderr and "RVF-999" in result.stderr
    assert read_yaml(repo / "ledger" / "features" / "FUNC-100.yaml")["status"] == "human_review"


def test_accept_unverified_cannot_be_combined_with_reject(repo: Path):
    seed(repo, "human_review")
    write_yaml(repo / "ledger" / "review_findings" / "RVF-001.yaml", unverified_finding("RVF-001"))

    result = ledger(repo, "human-gate", "FUNC-100", "--reject", "--by", "STK-004",
                    "--accept-unverified", "RVF-001")

    assert result.returncode == 1
    assert read_yaml(repo / "ledger" / "features" / "FUNC-100.yaml")["status"] == "human_review"


def test_resolved_unverified_does_not_block(repo: Path):
    seed(repo, "human_review")
    write_yaml(repo / "ledger" / "review_findings" / "RVF-001.yaml", unverified_finding("RVF-001", status="resolved"))

    result = ledger(repo, "human-gate", "FUNC-100", "--approve", "--by", "STK-004")

    assert result.returncode == 0, result.stderr


def test_feature_without_unverified_is_not_affected(repo: Path):
    seed(repo, "human_review")

    result = ledger(repo, "human-gate", "FUNC-100", "--approve", "--by", "STK-004")

    assert result.returncode == 0, result.stderr


# ---------- 取り込み（import-review） ----------


def test_import_review_registers_unverified_and_keeps_notes(repo: Path):
    seed(repo, "executing")
    report = repo / "review.yaml"
    write_yaml(report, review_report([UNVERIFIED_IN_REPORT], notes=["テストを自分では実行していない"]))

    result = ledger(repo, "import-review", str(report))

    assert result.returncode == 0, result.stderr
    assert "unverified" in result.stdout
    finding = read_yaml(repo / "ledger" / "review_findings" / "RVF-001.yaml")
    assert finding["type"] == "unverified" and finding["status"] == "open"
    feature = read_yaml(repo / "ledger" / "features" / "FUNC-100.yaml")
    assert feature["status"] == "human_review"
    assert feature["last_review"]["notes"] == ["テストを自分では実行していない"]  # notesは捨てない


def test_schema_still_rejects_unknown_finding_type(repo: Path):
    seed(repo, "executing")
    report = repo / "review.yaml"
    bad = dict(UNVERIFIED_IN_REPORT, type="not_a_type")
    write_yaml(report, review_report([bad]))

    result = ledger(repo, "import-review", str(report))

    assert result.returncode == 1


# ---------- 追補（--supplement） ----------


def test_supplement_adds_findings_without_changing_status(repo: Path):
    seed(repo, "human_review")
    report = repo / "supplement.yaml"
    write_yaml(report, review_report([UNVERIFIED_IN_REPORT], notes=["追加の注記"]))

    result = ledger(repo, "import-review", str(report), "--supplement")

    assert result.returncode == 0, result.stderr
    feature = read_yaml(repo / "ledger" / "features" / "FUNC-100.yaml")
    assert feature["status"] == "human_review"
    assert feature["last_review"]["findings"] == ["RVF-001"]
    assert feature["last_review"]["notes"] == ["追加の注記"]


def test_supplement_refuses_critical_or_major(repo: Path):
    seed(repo, "human_review")
    report = repo / "supplement.yaml"
    write_yaml(report, review_report([dict(UNVERIFIED_IN_REPORT, severity="major")]))

    result = ledger(repo, "import-review", str(report), "--supplement")

    assert result.returncode == 1
    assert not list((repo / "ledger" / "review_findings").glob("RVF-*.yaml"))


def test_supplement_requires_human_review_status(repo: Path):
    seed(repo, "executing")
    report = repo / "supplement.yaml"
    write_yaml(report, review_report([UNVERIFIED_IN_REPORT]))

    result = ledger(repo, "import-review", str(report), "--supplement")

    assert result.returncode == 1
    assert "human_review" in result.stderr


# ---------- 提出物（report） ----------


def test_report_shows_open_unverified_at_top_and_in_summary(repo: Path):
    seed(repo, "human_review")
    write_yaml(repo / "ledger" / "review_findings" / "RVF-001.yaml", unverified_finding("RVF-001"))

    result = ledger(repo, "report", "FUNC-100")

    assert result.returncode == 0, result.stderr
    text = (repo / "runs" / "reports" / "feature-report-FUNC-100.md").read_text(encoding="utf-8")
    assert "承認の前に：レビュアーが確認できなかった項目" in text
    assert text.index("承認の前に") < text.index("## 1. 実装チェックリスト")
    assert "未受入 1件（RVF-001）" in text


def test_report_summary_after_acceptance_has_no_top_block(repo: Path):
    seed(repo, "human_review")
    write_yaml(repo / "ledger" / "review_findings" / "RVF-001.yaml", unverified_finding("RVF-001", status="accepted"))

    result = ledger(repo, "report", "FUNC-100")

    assert result.returncode == 0, result.stderr
    text = (repo / "runs" / "reports" / "feature-report-FUNC-100.md").read_text(encoding="utf-8")
    assert "承認の前に" not in text
    assert "受け入れ済み 1件" in text


# ---------- 追加のレビュー（human_reviewでの再レビュー） ----------


def test_re_review_in_human_review_moves_to_rework_and_keeps_previous_findings(repo: Path):
    seed(repo, "human_review")
    feature_path = repo / "ledger" / "features" / "FUNC-100.yaml"
    feature = read_yaml(feature_path)
    feature["last_review"] = {"reviewed_tasks": ["DEV-100-01"], "findings": ["RVF-001"],
                              "overall_judgment": "approved", "notes": ["前回の注記"]}
    write_yaml(feature_path, feature)
    write_yaml(repo / "ledger" / "review_findings" / "RVF-001.yaml", unverified_finding("RVF-001"))
    report = repo / "re-review.yaml"
    major = {"type": "spec_conformance", "severity": "major", "description": "決定が実装に反映されていない"}
    write_yaml(report, review_report([major], notes=["今回の注記"], judgment="rework_required"))

    result = ledger(repo, "import-review", str(report))

    assert result.returncode == 0, result.stderr
    feature = read_yaml(feature_path)
    assert feature["status"] == "rework"
    assert feature["last_review"]["findings"] == ["RVF-001", "RVF-002"]  # 前回の分を残して足す
    assert feature["last_review"]["notes"] == ["前回の注記", "今回の注記"]
    assert feature["last_review"]["overall_judgment"] == "rework_required"


def test_re_review_approved_keeps_human_review(repo: Path):
    seed(repo, "human_review")
    report = repo / "re-review.yaml"
    write_yaml(report, review_report([]))

    result = ledger(repo, "import-review", str(report))

    assert result.returncode == 0, result.stderr
    assert read_yaml(repo / "ledger" / "features" / "FUNC-100.yaml")["status"] == "human_review"


def test_review_is_rejected_in_other_states(repo: Path):
    seed(repo, "closed")
    report = repo / "re-review.yaml"
    write_yaml(report, review_report([]))

    result = ledger(repo, "import-review", str(report))

    assert result.returncode == 1
