# 指摘の重大度を3段階（critical・major・minor）にした変更の回帰テスト。
#
# - レビューの報告（review_report）は3段階の語彙だけを受け付ける（旧い4段階の語彙は拒否する）。
# - 致命的・重要があるのに承認（approved）とする報告は、自己申告の矛盾として取り込まない。
# - 重要の受け入れ（human-gate --accept-major）は、未決事項（TBD-*）の登録を必須にし、受け入れた人と参照を記録する。
# - 開発ルール違反（lint・型・テストの不合格）は重大度に関係なく、Featureレビューの前に機械で止める。
# 何も起きないのが正常な検査（拒否）なので、拒否される側を先に確かめる。
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REAL_ROOT = Path(__file__).resolve().parents[2]
from conftest import load_ledger, patch_ledger  # noqa: E402

ledger_mod = load_ledger(REAL_ROOT / "tools" / "ledger.py", "ledger_under_test_severity")

REGISTER_PATH = Path("docs/01_Management/01_ScheduleProgress/未決事項・意思決定管理表.md")
REGISTER = """# 未決事項・意思決定管理表

## 意思決定

| ID | 決定内容 | 理由 | 決定日 | 決定者 | 承認区分 | 最終判断者の承認 | 関連項目 |
|---|---|---|---|---|---|---|---|

## 未決事項

| ID | 内容 | 担当 | 期限 | 状態 | 関連項目 |
|---|---|---|---|---|---|
| TBD-001 | 設計の決定待ちの食い違い | STK-004 | 次の工程 | Open（2026-10-07） | FUNC-100 |
"""


def _report(severity: str, judgment: str = "approved") -> dict:
    return {"feature_id": "FUNC-100", "reviewed_tasks": ["DEV-100-01"], "overall_judgment": judgment,
            "findings": [{"type": "spec_conformance", "severity": severity, "description": "設計と食い違う"}]}


# ---------- Schema ----------

@pytest.mark.parametrize("old", ["high", "medium", "low"])
def test_review_report_rejects_old_severity(old):
    assert ledger_mod.validate_against_schema(_report(old), "review_report", "r")


@pytest.mark.parametrize("new", ["critical", "major", "minor"])
def test_review_report_accepts_three_levels(new):
    judgment = "approved" if new == "minor" else "rework_required"
    assert ledger_mod.validate_against_schema(_report(new, judgment), "review_report", "r") == []


# ---------- HEADの完了チェックの不合格を拾う ----------

def test_gate_failures_are_collected(monkeypatch):
    patch_ledger(monkeypatch, ledger_mod, "load_test_runner",
                 lambda: {"components": {"web": {"cwd": ".", "commands": {"lint": ["x"], "unit_test": ["y"]}}}})
    results = {"lint": (False, "lint：不合格\nE1 未使用のimport", {}), "unit_test": (True, "unit_test：合格", {})}
    patch_ledger(monkeypatch, ledger_mod, "_run_check", lambda cwd, comp, check, *a, **k: results[check])
    failures: list[str] = []
    text = ledger_mod._render_review_gate_results(False, failures)
    assert "不合格" in text
    assert len(failures) == 1 and "lint" in failures[0]


# ---------- 取り込みと受け入れ（隔離した台帳） ----------

@pytest.fixture()
def repo(tmp_path):
    tools_dst = tmp_path / "tools"
    tools_dst.mkdir()
    from conftest import copy_tools

    copy_tools(tools_dst)
    run(tmp_path, "init")
    (tmp_path / REGISTER_PATH).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / REGISTER_PATH).write_text(REGISTER, encoding="utf-8")
    return tmp_path


def run(root: Path, *args: str) -> subprocess.CompletedProcess:
    from conftest import with_pattern_choice
    return subprocess.run([sys.executable, str(root / "tools" / "ledger.py"), *with_pattern_choice(args)],
                          cwd=root, capture_output=True, encoding="utf-8", errors="replace")


def write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def read_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def seed(root: Path, status: str) -> None:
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


def test_import_review_rejects_approved_with_major(repo: Path):
    seed(repo, "executing")
    path = repo / "runs" / "reports" / "review-FUNC-100.yaml"
    write_yaml(path, _report("major", "approved"))
    result = run(repo, "import-review", str(path))
    assert result.returncode == 1
    assert read_yaml(repo / "ledger" / "features" / "FUNC-100.yaml")["status"] == "executing"


def _unverified_report(severity: str) -> dict:
    return {"feature_id": "FUNC-100", "reviewed_tasks": ["DEV-100-01"], "overall_judgment": "approved",
            "findings": [{"type": "unverified", "severity": severity, "description": "確認できなかった範囲"}]}


@pytest.mark.parametrize("severity", ["major", "critical"])
def test_import_review_rejects_approved_with_unverified_major_and_explains_rule(repo: Path, severity):
    seed(repo, "executing")
    path = repo / "runs" / "reports" / "review-FUNC-100.yaml"
    write_yaml(path, _unverified_report(severity))
    result = run(repo, "import-review", str(path))
    assert result.returncode == 1
    assert "unverifiedの重さはminorまで" in result.stderr
    assert read_yaml(repo / "ledger" / "features" / "FUNC-100.yaml")["status"] == "executing"


def test_import_review_unverified_message_not_used_for_other_major(repo: Path):
    seed(repo, "executing")
    path = repo / "runs" / "reports" / "review-FUNC-100.yaml"
    report = _report("major", "approved")
    report["findings"].append({"type": "unverified", "severity": "minor", "description": "確認できなかった範囲"})
    write_yaml(path, report)
    result = run(repo, "import-review", str(path))
    assert result.returncode == 1
    assert "unverifiedの重さはminorまで" not in result.stderr
    assert "rework_requiredに修正" in result.stderr


def test_import_review_accepts_approved_with_unverified_minor(repo: Path):
    seed(repo, "executing")
    path = repo / "runs" / "reports" / "review-FUNC-100.yaml"
    write_yaml(path, _unverified_report("minor"))
    result = run(repo, "import-review", str(path))
    assert result.returncode == 0, result.stderr
    assert read_yaml(repo / "ledger" / "features" / "FUNC-100.yaml")["status"] == "human_review"


def test_import_review_unverified_major_with_rework_still_imports(repo: Path):
    seed(repo, "executing")
    path = repo / "runs" / "reports" / "review-FUNC-100.yaml"
    report = _unverified_report("major")
    report["overall_judgment"] = "rework_required"
    write_yaml(path, report)
    result = run(repo, "import-review", str(path))
    assert result.returncode == 0, result.stderr


def _major(rid: str = "RVF-001") -> dict:
    return {"id": rid, "feature_id": "FUNC-100", "type": "spec_conformance", "severity": "major",
            "description": "設計と食い違う", "status": "open"}


def test_accept_major_requires_registered_tbd(repo: Path):
    seed(repo, "human_review")
    write_yaml(repo / "ledger" / "review_findings" / "RVF-001.yaml", _major())

    no_ref = run(repo, "human-gate", "FUNC-100", "--approve", "--by", "STK-004", "--accept-major", "RVF-001")
    assert no_ref.returncode == 1
    unknown = run(repo, "human-gate", "FUNC-100", "--approve", "--by", "STK-004",
                  "--accept-major", "RVF-001", "--accept-major-ref", "TBD-999")
    assert unknown.returncode == 1
    assert read_yaml(repo / "ledger" / "features" / "FUNC-100.yaml")["status"] == "human_review"


def test_accept_major_passes_and_records_who_and_ref(repo: Path):
    seed(repo, "human_review")
    write_yaml(repo / "ledger" / "review_findings" / "RVF-001.yaml", _major())

    result = run(repo, "human-gate", "FUNC-100", "--approve", "--by", "STK-004",
                 "--accept-major", "RVF-001", "--accept-major-ref", "TBD-001")

    assert result.returncode == 0, result.stderr
    assert read_yaml(repo / "ledger" / "features" / "FUNC-100.yaml")["status"] == "closed"
    finding = read_yaml(repo / "ledger" / "review_findings" / "RVF-001.yaml")
    assert finding["status"] == "accepted"
    assert finding["accepted_by"] == "STK-004"
    assert finding["accepted_ref"] == "TBD-001"
