# 実装後の品質チェック（段7a。implementation-quality-reviewer）の回帰テスト。
#
# - 重複の検出は、案件の設定に書いた道具を実行し、出力を「対応表」に従って共通の形（重複の組）に読み替える。
#   tools/には特定の道具を書かない。そのFeatureで変えたファイルが関わる組だけをレビュアーに渡す。
# - レビュアーの報告はSchema（指摘の種類・重大度の固定語彙）で検査する。
# - import-qualityは、指摘を台帳（review_findings）に登録するが、Featureの状態は変えない。
# - 未解決の致命的・重要な品質の指摘があると、run-review・human-gateを止める（拒否される側を先に確かめる）。
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REAL_ROOT = Path(__file__).resolve().parents[2]
LEDGER_PATH = REAL_ROOT / "tools" / "ledger.py"

from conftest import load_ledger  # noqa: E402

ledger_mod = load_ledger(LEDGER_PATH, "ledger_under_test_quality")


# ---------- 重複の検出：対応表による読み替えと、Featureの変更での絞り込み ----------

MAPPING = {"items": "duplicates", "pair": ["firstFile", "secondFile"], "file": "name", "start": "start", "end": "end"}

RAW = {
    "duplicates": [
        {"firstFile": {"name": "src\\a\\x.py", "start": 1, "end": 9}, "secondFile": {"name": "src/b/y.py", "start": 3, "end": 11}},
        {"firstFile": {"name": "src/c/z.ts", "start": 5, "end": 8}, "secondFile": {"name": "src/d/w.ts", "start": 2, "end": 5}},
    ]
}


def test_duplicates_are_mapped_to_common_shape_with_posix_paths():
    pairs = ledger_mod._map_duplicates(RAW, MAPPING)
    assert pairs[0] == {"a": {"file": "src/a/x.py", "start": 1, "end": 9}, "b": {"file": "src/b/y.py", "start": 3, "end": 11}}
    assert len(pairs) == 2
    assert ledger_mod.validate_against_schema({"pairs": pairs}, "duplication_result", "dup") == []


def test_mapping_with_missing_field_is_an_error():
    with pytest.raises(ValueError):
        ledger_mod._map_duplicates(RAW, {**MAPPING, "file": "path"})


def test_only_pairs_touching_changed_files_are_kept():
    pairs = ledger_mod._map_duplicates(RAW, MAPPING)
    kept = ledger_mod._filter_duplicates(pairs, {"src/b/y.py"})
    assert len(kept) == 1 and kept[0]["b"]["file"] == "src/b/y.py"
    assert ledger_mod._filter_duplicates(pairs, set()) == []


# ---------- 報告のSchema（拒否すべきものを先に確かめる） ----------

def _report(**overrides):
    base = {
        "feature_id": "FUNC-100",
        "findings": [
            {"kind": "duplicate_logic", "severity": "minor", "summary": "同じ日付の計算が2か所にある",
             "locations": [{"file": "src/a/x.py", "line": 10}, {"file": "src/b/y.py", "line": 20}],
             "canonical": "src/common/dates.py に寄せる"},
            {"kind": "case_code_mismatch", "severity": "major", "summary": "Test Caseの条件とテストコードの入力が違う",
             "locations": [{"file": "src/tests/test_x.py", "line": 30}], "related_test_cases": ["UT-100"],
             "spec_refs": [{"ref": "UT-100", "quote": "(c) status_reason='broken'"}]},
        ],
    }
    base.update(overrides)
    return base


def _errors(report):
    return ledger_mod.validate_against_schema(report, "quality_report", "quality")


def test_quality_schema_rejects_old_severity():
    report = _report()
    report["findings"][0]["severity"] = "low"
    assert _errors(report)


def test_quality_schema_requires_two_locations_and_canonical_for_duplicates():
    report = _report()
    report["findings"][0]["locations"] = report["findings"][0]["locations"][:1]
    assert _errors(report)
    report = _report()
    del report["findings"][0]["canonical"]
    assert _errors(report)


def test_quality_schema_requires_test_case_and_quote_for_case_code_mismatch():
    report = _report()
    del report["findings"][1]["related_test_cases"]
    assert _errors(report)


def test_quality_schema_accepts_valid_report():
    assert _errors(_report()) == []


# ---------- レビューパックに載せる、品質チェックの指摘の一覧 ----------

def test_review_pack_lists_quality_findings_and_says_when_none(tmp_path, monkeypatch):
    findings_dir = tmp_path / "review_findings"
    findings_dir.mkdir()
    monkeypatch.setitem(ledger_mod.ENTITY_DIRS, "review_finding", findings_dir)
    assert "行われていない" in ledger_mod._render_quality_findings("FUNC-100")

    (findings_dir / "RVF-001.yaml").write_text(yaml.safe_dump({
        "id": "RVF-001", "feature_id": "FUNC-100", "type": "duplicate_logic", "severity": "minor",
        "description": "同じ計算が2か所", "status": "open", "review_point": "quality_check"}, allow_unicode=True), encoding="utf-8")
    (findings_dir / "RVF-002.yaml").write_text(yaml.safe_dump({
        "id": "RVF-002", "feature_id": "FUNC-100", "type": "code_quality", "severity": "low",
        "description": "Featureレビューの指摘", "status": "open"}, allow_unicode=True), encoding="utf-8")
    text = ledger_mod._render_quality_findings("FUNC-100")
    assert "RVF-001" in text and "同じ計算が2か所" in text
    assert "RVF-002" not in text   # Featureレビューの指摘（既知の指摘）は載せない


# ---------- import-quality・止める条件（隔離した台帳） ----------

@pytest.fixture()
def repo(tmp_path):
    tools_dst = tmp_path / "tools"
    tools_dst.mkdir()
    from conftest import copy_tools, write_empty_decision_register

    copy_tools(tools_dst)
    write_empty_decision_register(tmp_path)
    run(tmp_path, "init")
    return tmp_path


def run(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(root / "tools" / "ledger.py"), *args],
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


def test_import_quality_registers_findings_without_changing_feature_status(repo: Path):
    seed(repo, "executing")
    report_path = repo / "runs" / "reports" / "quality-FUNC-100.yaml"
    write_yaml(report_path, _report())

    result = run(repo, "import-quality", str(report_path))

    assert result.returncode == 0, result.stderr
    assert read_yaml(repo / "ledger" / "features" / "FUNC-100.yaml")["status"] == "executing"
    findings = [read_yaml(p) for p in sorted((repo / "ledger" / "review_findings").glob("RVF-*.yaml"))]
    assert len(findings) == 2
    assert {f["review_point"] for f in findings} == {"quality_check"}
    assert {f["type"] for f in findings} == {"duplicate_logic", "case_code_mismatch"}
    assert all(f["status"] == "open" for f in findings)


def test_import_quality_rejects_invalid_report(repo: Path):
    seed(repo, "executing")
    bad = _report()
    bad["findings"][0]["severity"] = "high"
    report_path = repo / "runs" / "reports" / "quality-FUNC-100.yaml"
    write_yaml(report_path, bad)

    result = run(repo, "import-quality", str(report_path))

    assert result.returncode == 1
    assert not list((repo / "ledger" / "review_findings").glob("RVF-*.yaml"))


def _quality_finding(severity: str, status: str = "open") -> dict:
    return {"id": "RVF-001", "feature_id": "FUNC-100", "type": "case_code_mismatch", "severity": severity,
            "description": "Test Caseの条件とテストコードの入力が違う", "status": status, "review_point": "quality_check"}


def test_run_review_is_blocked_by_open_major_quality_finding(repo: Path):
    seed(repo, "executing")
    write_yaml(repo / "ledger" / "review_findings" / "RVF-001.yaml", _quality_finding("major"))

    result = run(repo, "run-review", "FUNC-100", "--pack-only")

    assert result.returncode == 1
    assert "RVF-001" in result.stderr


def test_run_review_is_not_blocked_by_minor_quality_finding(repo: Path):
    # 拒否されないことの確認は、品質の指摘の検査より後の段（git・決定の検査など）で止まるか、パックが作られるかで見る
    seed(repo, "executing")
    write_yaml(repo / "ledger" / "review_findings" / "RVF-001.yaml", _quality_finding("minor"))

    result = run(repo, "run-review", "FUNC-100", "--pack-only")

    assert "RVF-001" not in result.stderr


def test_human_gate_is_blocked_by_open_major_finding(repo: Path):
    seed(repo, "human_review")
    write_yaml(repo / "ledger" / "review_findings" / "RVF-001.yaml", _quality_finding("major"))

    result = run(repo, "human-gate", "FUNC-100", "--approve", "--by", "STK-004")

    assert result.returncode == 1
    assert "RVF-001" in result.stderr
    assert read_yaml(repo / "ledger" / "features" / "FUNC-100.yaml")["status"] == "human_review"
