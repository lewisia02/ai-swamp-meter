# 修正・指摘の入口（record-failure・triage-adversary・resolve-finding・import-plan --reason-ref）の --pattern・--no-pattern の回帰テスト。
#
# - 必須の範囲では、どちらも無ければ拒否し、入口の状態を変えない（型の誤りでも変えない）。
# - 必須の範囲の外（軽微・reject・仕分けで型を付けた指摘・--final・計画を戻さない取り込み）は、無くても通る。
# - 指定した型へ発生を記録する（発生の ID・Feature・種類は入口から決まる）。--no-pattern の理由は入口の記録に残り、patterns が数える。
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from conftest import copy_tools

REAL_ROOT = Path(__file__).resolve().parents[2]
CATALOG_PATH = Path(".claude/reference/fix_patterns.yaml")
REGISTER_PATH = Path("docs/01_Management/01_ScheduleProgress/未決事項・意思決定管理表.md")
REGISTER = """# 未決事項・意思決定管理表

## 意思決定

| ID | 決定内容 | 理由 | 決定日 | 決定者 | 承認区分 | 最終判断者の承認 | 関連項目 |
|---|---|---|---|---|---|---|---|
| DEC-001 | 何かを決めた | 理由 | 2026-10-01 | STK-001 | ユーザー選択（STK-001） | 不要（ユーザーが選択） | API-001 |

## 未決事項

| ID | 内容 | 担当 | 期限 | 状態 | 関連項目 |
|---|---|---|---|---|---|
| TBD-001 | 認証の接続先 | STK-001 | 結合テスト | Open | API-001 |
"""
PATTERN = "date-basis"
OTHER = "weak-assertion"
NEEDS_CHOICE = "--no-pattern <理由> が必要です"
RECORD_FAILURE = ("record-failure", "UT-100", "--class", "environment", "--note", "DBに接続できない", "--by", "STK-001")
FACT_WAIVER = ("--without-fact-check", "テストのため", "--by", "STK-001")


def write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def read_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def put_finding(root: Path, fid: str, severity: str = "major", point: str = "plan_adversary", **extra) -> Path:
    path = root / "ledger" / "review_findings" / f"{fid}.yaml"
    write_yaml(path, {"id": fid, "feature_id": "FUNC-100", "review_point": point, "type": "passing_mutant", "severity": severity,
                      "status": "open", "description": "d", **extra})
    return path


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    copy_tools(tmp_path / "tools")
    (tmp_path / CATALOG_PATH).parent.mkdir(parents=True)
    shutil.copy(REAL_ROOT / CATALOG_PATH, tmp_path / CATALOG_PATH)
    (tmp_path / REGISTER_PATH).parent.mkdir(parents=True)
    (tmp_path / REGISTER_PATH).write_text(REGISTER, encoding="utf-8")
    ledger = tmp_path / "ledger"
    write_yaml(ledger / "features" / "FUNC-100.yaml", {"feature_id": "FUNC-100", "title": "t", "status": "executing", "plan_version": 1,
                                                        "source_requirements": [], "functional_units": []})
    write_yaml(ledger / "features" / "FUNC-200.yaml", {"feature_id": "FUNC-200", "title": "t", "status": "planning", "plan_version": 1,
                                                        "source_requirements": [], "functional_units": []})
    write_yaml(ledger / "functional_units" / "FU-100-01.yaml", {"id": "FU-100-01", "feature_id": "FUNC-100", "name": "u"})
    write_yaml(ledger / "tasks" / "DEV-200-01.yaml", {"id": "DEV-200-01", "feature_id": "FUNC-200"})
    write_yaml(ledger / "test_cases" / "UT-100.yaml", {"id": "UT-100", "functional_unit_id": "FU-100-01", "condition": "c", "expected_result": "e"})
    (tmp_path / "plan.yaml").write_text("feature_id: FUNC-100\n", encoding="utf-8")
    (tmp_path / "plan200.yaml").write_text("feature_id: FUNC-200\n", encoding="utf-8")
    return tmp_path


def run(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(root / "tools" / "ledger.py"), *args], cwd=root, capture_output=True, text=True,
                          encoding="utf-8", env={**os.environ, "PYTHONUTF8": "1"})


def occurrences(root: Path, pattern: str = PATTERN) -> list[dict]:
    path = root / "ledger" / "patterns" / f"{pattern}.yaml"
    return read_yaml(path)["occurrences"] if path.exists() else []


def tc_path(root: Path) -> Path:
    return root / "ledger" / "test_cases" / "UT-100.yaml"


def feature_path(root: Path, feature: str = "FUNC-100") -> Path:
    return root / "ledger" / "features" / f"{feature}.yaml"


# ---------- record-failure ----------

def test_record_failure_without_a_choice_is_refused_and_changes_nothing(repo):
    before = tc_path(repo).read_bytes()
    result = run(repo, *RECORD_FAILURE)
    assert result.returncode == 1 and NEEDS_CHOICE in result.stderr
    assert "date-basis：日付の基準の取り違え" in result.stderr            # 型の一覧を誤りの文で示す
    assert tc_path(repo).read_bytes() == before


def test_record_failure_with_an_unknown_pattern_changes_nothing_and_lists_the_catalog(repo):
    before = tc_path(repo).read_bytes()
    result = run(repo, *RECORD_FAILURE, "--pattern", "no-such-pattern")
    assert result.returncode == 1 and "型の一覧に無い型です" in result.stderr and "date-basis：" in result.stderr
    assert tc_path(repo).read_bytes() == before and occurrences(repo) == []


def test_record_failure_records_every_pattern(repo):
    result = run(repo, *RECORD_FAILURE, "--pattern", PATTERN, "--pattern", OTHER)
    assert result.returncode == 0, result.stderr
    for pattern in (PATTERN, OTHER):
        entry = occurrences(repo, pattern)[0]
        assert (entry["occurrence"], entry["feature_id"], entry["kind"], entry["note"]) == ("UT-100", "FUNC-100", "fix", "DBに接続できない")
    assert read_yaml(tc_path(repo))["execution_result"] == "failed"


@pytest.mark.parametrize("fix, feature", [("DEV-200-01", "FUNC-200"), ("FUNC-200", "FUNC-200"), ("環境構築手順の確認", "FUNC-100")])
def test_record_failure_uses_the_feature_being_worked_on(repo, fix, feature):
    assert run(repo, *RECORD_FAILURE, "--pattern", PATTERN, "--fix", fix).returncode == 0
    assert occurrences(repo)[0]["feature_id"] == feature


def test_the_same_test_failing_in_another_feature_is_a_new_occurrence(repo):
    assert run(repo, *RECORD_FAILURE, "--pattern", PATTERN).returncode == 0
    result = run(repo, *RECORD_FAILURE, "--pattern", PATTERN)
    assert result.returncode == 0 and "既に記録があるので書きません" in result.stdout
    assert len(occurrences(repo)) == 1
    assert run(repo, *RECORD_FAILURE, "--pattern", PATTERN, "--fix", "FUNC-200").returncode == 0
    assert [o["feature_id"] for o in occurrences(repo)] == ["FUNC-100", "FUNC-200"]


def test_record_failure_no_pattern_keeps_the_reason_and_is_counted(repo):
    assert run(repo, *RECORD_FAILURE, "--no-pattern", "一度きりの環境の問題").returncode == 0
    assert read_yaml(tc_path(repo))["failure"]["no_pattern"] == "一度きりの環境の問題"
    result = run(repo, "patterns")
    assert "型を付けなかった記録（--no-pattern）：1 件（失敗の記録 1・指摘 0・計画の戻し 0）" in result.stdout, result.stdout


def test_a_replaced_failure_stays_counted(repo):
    assert run(repo, *RECORD_FAILURE, "--no-pattern", "理由1").returncode == 0
    assert run(repo, *RECORD_FAILURE, "--no-pattern", "理由2").returncode == 0
    assert "失敗の記録 2" in run(repo, "patterns").stdout


def test_pattern_and_no_pattern_cannot_be_given_together(repo):
    assert run(repo, *RECORD_FAILURE, "--pattern", PATTERN, "--no-pattern", "理由").returncode == 2


def test_blank_no_pattern_counts_as_missing(repo):
    result = run(repo, *RECORD_FAILURE, "--no-pattern", "   ")
    assert result.returncode == 1 and NEEDS_CHOICE in result.stderr


@pytest.mark.parametrize("reason", ["password=abcdefgh", "あ" * 201])
def test_a_reason_that_cannot_be_kept_is_refused_and_changes_nothing(repo, reason):
    before = tc_path(repo).read_bytes()
    result = run(repo, *RECORD_FAILURE, "--no-pattern", reason)
    assert result.returncode == 1 and "--no-pattern" in result.stderr
    assert tc_path(repo).read_bytes() == before


def test_final_does_not_need_a_choice_and_keeps_the_first_reason(repo):
    tc = read_yaml(tc_path(repo))
    tc["failure"] = {"class": "test_defect", "note": "n", "no_pattern": "最初の理由", "review": {"status": "disagreed"}, "recorded_by": "x", "recorded_at": "t"}
    write_yaml(tc_path(repo), tc)
    result = run(repo, "record-failure", "UT-100", "--class", "test_defect", "--note", "決めた", "--by", "STK-001", "--final")
    assert result.returncode == 0, result.stderr
    assert read_yaml(tc_path(repo))["failure"]["no_pattern"] == "最初の理由"


def test_a_long_note_is_cut_for_the_ledger_and_a_secret_is_not_copied(repo):
    assert run(repo, "record-failure", "UT-100", "--class", "environment", "--note", "あ" * 500, "--by", "S", "--pattern", PATTERN).returncode == 0
    assert len(occurrences(repo)[0]["note"]) == 200
    assert len(read_yaml(tc_path(repo))["failure"]["note"]) == 500           # 全文は入口の記録に残る
    assert run(repo, "record-failure", "UT-100", "--class", "environment", "--note", "password=abcdefgh", "--by", "S",
               "--pattern", OTHER).returncode == 0
    assert "abcdefgh" not in occurrences(repo, OTHER)[0]["note"]


def test_a_new_local_pattern_must_be_created_first(repo):
    result = run(repo, *RECORD_FAILURE, "--pattern", "local-only-here")
    assert result.returncode == 1 and "先に `ledger.py record-pattern`" in result.stderr


# ---------- triage-adversary ----------

def triage(root: Path, fid: str, action: str, *extra: str) -> subprocess.CompletedProcess:
    reason = "手順1 で食い違った。根拠は文書の該当箇所" if action == "reject" else "理由"
    return run(root, "triage-adversary", fid, "--action", action, "--reason", reason, *FACT_WAIVER, *extra)


def test_triage_of_a_major_finding_needs_a_choice(repo):
    path = put_finding(repo, "RVF-001")
    before = path.read_bytes()
    result = triage(repo, "RVF-001", "fix_test_design")
    assert result.returncode == 1 and NEEDS_CHOICE in result.stderr
    assert path.read_bytes() == before


def test_triage_of_a_minor_finding_does_not_need_a_choice(repo):
    path = put_finding(repo, "RVF-001", severity="minor")
    assert triage(repo, "RVF-001", "fix_test_design").returncode == 0
    assert read_yaml(path)["triage"]["action"] == "fix_test_design"


def test_a_minor_finding_may_still_get_a_pattern(repo):
    put_finding(repo, "RVF-001", severity="minor")
    assert triage(repo, "RVF-001", "fix_test_design", "--pattern", PATTERN).returncode == 0
    assert occurrences(repo)[0]["occurrence"] == "RVF-001"


def test_reject_does_not_need_a_choice_and_refuses_one(repo):
    put_finding(repo, "RVF-001")
    assert triage(repo, "RVF-001", "reject", "--pattern", PATTERN).returncode == 1
    assert triage(repo, "RVF-001", "reject", "--no-pattern", "理由").returncode == 1
    result = triage(repo, "RVF-001", "reject")
    assert result.returncode == 0, result.stderr
    assert occurrences(repo) == []


@pytest.mark.parametrize("action, extra, kind", [("fix_test_design", (), "finding"), ("design_gap", ("--ref", "DEC-001"), "design_gap")])
def test_triage_records_the_kind_from_the_action(repo, action, extra, kind):
    put_finding(repo, "RVF-001")
    assert triage(repo, "RVF-001", action, *extra, "--pattern", PATTERN).returncode == 0
    entry = occurrences(repo)[0]
    assert (entry["occurrence"], entry["feature_id"], entry["kind"]) == ("RVF-001", "FUNC-100", kind)


def test_triage_no_pattern_is_kept_and_cleared_by_a_later_pattern(repo):
    path = put_finding(repo, "RVF-001")
    assert triage(repo, "RVF-001", "fix_test_design", "--no-pattern", "単発の誤り").returncode == 0
    assert read_yaml(path)["no_pattern"] == "単発の誤り"
    assert triage(repo, "RVF-001", "fix_test_design", "--pattern", PATTERN).returncode == 0
    assert "no_pattern" not in read_yaml(path)


# ---------- resolve-finding ----------

RESOLUTION = ("--resolution", "DEV-100-01 で直して確かめた")


@pytest.mark.parametrize("severity", ["critical", "high", "major"])
def test_resolving_a_blocking_finding_needs_a_choice(repo, severity):
    path = put_finding(repo, "RVF-001", severity=severity, point="quality_check")
    before = path.read_bytes()
    result = run(repo, "resolve-finding", "RVF-001", *RESOLUTION)
    assert result.returncode == 1 and NEEDS_CHOICE in result.stderr
    assert path.read_bytes() == before


def test_resolving_a_minor_finding_does_not_need_a_choice(repo):
    path = put_finding(repo, "RVF-001", severity="minor", point="quality_check")
    assert run(repo, "resolve-finding", "RVF-001", *RESOLUTION).returncode == 0
    assert read_yaml(path)["status"] == "resolved"


def test_resolving_records_the_pattern(repo):
    put_finding(repo, "RVF-001", point="quality_check")
    assert run(repo, "resolve-finding", "RVF-001", *RESOLUTION, "--pattern", PATTERN).returncode == 0
    entry = occurrences(repo)[0]
    assert (entry["occurrence"], entry["kind"], entry["note"]) == ("RVF-001", "finding", "DEV-100-01 で直して確かめた")


def test_a_finding_typed_at_triage_needs_no_choice_at_resolve(repo):
    put_finding(repo, "RVF-001")
    assert triage(repo, "RVF-001", "fix_test_design", "--pattern", PATTERN).returncode == 0
    assert run(repo, "resolve-finding", "RVF-001", *RESOLUTION).returncode == 0
    assert len(occurrences(repo)) == 1


def test_a_finding_with_a_reason_at_triage_needs_no_choice_at_resolve(repo):
    put_finding(repo, "RVF-001")
    assert triage(repo, "RVF-001", "fix_test_design", "--no-pattern", "単発の誤り").returncode == 0
    assert run(repo, "resolve-finding", "RVF-001", *RESOLUTION).returncode == 0


def test_another_findings_record_does_not_excuse_this_one(repo):
    put_finding(repo, "RVF-001")
    put_finding(repo, "RVF-002", point="quality_check")
    assert triage(repo, "RVF-001", "fix_test_design", "--pattern", PATTERN).returncode == 0
    assert run(repo, "resolve-finding", "RVF-002", *RESOLUTION).returncode == 1


def test_resolve_no_pattern_is_kept_and_counted(repo):
    path = put_finding(repo, "RVF-001", point="quality_check")
    assert run(repo, "resolve-finding", "RVF-001", *RESOLUTION, "--no-pattern", "確かめられなかった範囲").returncode == 0
    assert read_yaml(path)["no_pattern"] == "確かめられなかった範囲"
    assert "指摘 1" in run(repo, "patterns").stdout


# ---------- import-plan --reason-ref ----------

REPLAN = ("import-plan", "plan.yaml", "--reason-ref", "DEC-001")


def sweep(root: Path, *patterns: str, occurrence: str = "DEC-001", feature: str = "FUNC-100", method: str = "再現の確認を候補に当てた",
          candidates: list | None = None) -> subprocess.CompletedProcess:
    how = ("--none-found",)
    if candidates is not None:
        write_yaml_list(root / "candidates.yaml", candidates)
        how = ("--candidates", "candidates.yaml")
    return run(root, "record-sweep", *patterns, "--occurrence", occurrence, "--feature", feature, "--method", method, *how)


def write_yaml_list(path: Path, data: list) -> None:
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def test_replanning_without_a_choice_is_refused_and_changes_nothing(repo):
    before = feature_path(repo).read_bytes()
    result = run(repo, *REPLAN)
    assert result.returncode == 1 and NEEDS_CHOICE in result.stderr
    assert feature_path(repo).read_bytes() == before


def test_the_check_mode_reports_a_missing_choice_too(repo):
    result = run(repo, *REPLAN, "--check")
    assert result.returncode == 1 and NEEDS_CHOICE in result.stderr
    assert run(repo, *REPLAN, "--check", "--no-pattern", "設計の追加").returncode == 0


def test_a_bad_pattern_on_replan_changes_nothing(repo):
    before = feature_path(repo).read_bytes()
    assert run(repo, *REPLAN, "--pattern", "no-such-pattern").returncode == 1
    assert feature_path(repo).read_bytes() == before


def test_replanning_records_the_pattern_against_the_reason(repo):
    assert sweep(repo, PATTERN).returncode == 0
    result = run(repo, *REPLAN, "--pattern", PATTERN)
    assert result.returncode == 0, result.stderr
    entry = occurrences(repo)[0]
    assert (entry["occurrence"], entry["feature_id"], entry["kind"]) == ("DEC-001", "FUNC-100", "fix")
    feature = read_yaml(feature_path(repo))
    assert feature["status"] == "planning" and "no_pattern" not in feature["replan_history"][0]


def test_replanning_no_pattern_is_kept_and_counted(repo):
    assert run(repo, *REPLAN, "--no-pattern", "設計の追加で修正ではない").returncode == 0
    assert read_yaml(feature_path(repo))["replan_history"][0]["no_pattern"] == "設計の追加で修正ではない"
    assert occurrences(repo) == []
    assert "計画の戻し 1" in run(repo, "patterns").stdout


def test_a_reason_ref_on_a_feature_still_in_planning_needs_no_choice(repo):
    result = run(repo, "import-plan", "plan200.yaml", "--reason-ref", "DEC-001")
    assert result.returncode == 0, result.stderr
    assert occurrences(repo) == []


def test_an_unknown_reason_ref_still_says_it_is_not_found(repo):
    result = run(repo, "import-plan", "plan.yaml", "--reason-ref", "TBD-999")
    assert result.returncode == 1 and "見つかりません" in result.stderr and NEEDS_CHOICE not in result.stderr


def _integration_replan_repo(repo: Path, reason_status: str) -> None:
    write_yaml(feature_path(repo, "INT-001"), {"feature_id": "INT-001", "kind": "integration", "title": "t", "status": "executing", "plan_version": 1,
                                               "source_requirements": [], "functional_units": []})
    write_yaml(feature_path(repo, "FUNC-101"), {"feature_id": "FUNC-101", "title": "t", "status": reason_status, "plan_version": 1,
                                                "source_requirements": [], "functional_units": []})
    (repo / "plan_int.yaml").write_text("feature_id: INT-001\n", encoding="utf-8")


def test_a_closed_feature_as_the_reason_cannot_take_a_pattern(repo):
    _integration_replan_repo(repo, "closed")
    result = run(repo, "import-plan", "plan_int.yaml", "--reason-ref", "FUNC-101", "--pattern", PATTERN)
    assert result.returncode == 1 and "--no-pattern" in result.stderr
    assert occurrences(repo) == []


def test_a_feature_not_closed_still_says_so(repo):
    _integration_replan_repo(repo, "executing")
    result = run(repo, "import-plan", "plan_int.yaml", "--reason-ref", "FUNC-101")
    assert result.returncode == 1 and "このFeatureはまだ閉じていません" in result.stderr and NEEDS_CHOICE not in result.stderr


# ---------- 同種の洗い出し：import-plan --reason-ref の止め ----------

NEEDS_SWEEP = "同種の洗い出しの記録がありません"
LEFT = {"location": "api/orders.py の登録の経路", "outcome": "left", "reason": "入口から経路をたどると今は到達しない"}
INCLUDED = {"location": "api/items.py の更新の経路", "outcome": "included", "reason": "再現の確認を当てると落ちた"}
NOT_APPLICABLE = {"location": "api/users.py の取得の経路", "outcome": "not_applicable", "reason": "例外を握らず呼び出し元へ返していた"}


def test_replanning_with_a_pattern_and_no_sweep_is_refused_and_changes_nothing(repo):
    before = feature_path(repo).read_bytes()
    result = run(repo, *REPLAN, "--pattern", PATTERN)
    assert result.returncode == 1 and NEEDS_SWEEP in result.stderr and PATTERN in result.stderr
    assert feature_path(repo).read_bytes() == before and occurrences(repo) == []


def test_the_check_mode_reports_a_missing_sweep_too(repo):
    result = run(repo, *REPLAN, "--check", "--pattern", PATTERN)
    assert result.returncode == 1 and NEEDS_SWEEP in result.stderr


def test_following_the_refusal_lets_the_same_import_through(repo):
    refused = run(repo, *REPLAN, "--pattern", PATTERN, "--pattern", OTHER)
    guided = re.search(r"`ledger\.py (record-sweep [^`]*?) --method <確かめ方> --candidates <候補の YAML>`", refused.stderr)
    assert guided, refused.stderr
    assert run(repo, *guided.group(1).split(), "--method", "再現の確認を当てた", "--none-found").returncode == 0

    result = run(repo, *REPLAN, "--pattern", PATTERN, "--pattern", OTHER)

    assert result.returncode == 0, result.stderr
    assert read_yaml(feature_path(repo))["status"] == "planning" and occurrences(repo)[0]["occurrence"] == "DEC-001"


def test_every_pattern_needs_its_own_sweep(repo):
    assert sweep(repo, PATTERN).returncode == 0
    result = run(repo, *REPLAN, "--pattern", PATTERN, "--pattern", OTHER)
    assert result.returncode == 1 and f"record-sweep {OTHER} " in result.stderr


@pytest.mark.parametrize("pattern, occurrence, feature", [(OTHER, "DEC-001", "FUNC-100"), (PATTERN, "TBD-001", "FUNC-100"), (PATTERN, "DEC-001", "FUNC-200")])
def test_a_sweep_for_something_else_does_not_count(repo, pattern, occurrence, feature):
    assert sweep(repo, pattern, occurrence=occurrence, feature=feature).returncode == 0
    assert NEEDS_SWEEP in run(repo, *REPLAN, "--pattern", PATTERN).stderr


def register(root: Path, occurrence: str = "DEC-001", feature: str = "FUNC-100") -> None:
    result = run(root, "record-pattern", PATTERN, "--occurrence", occurrence, "--feature", feature, "--kind", "fix", "--note", "n")
    assert result.returncode == 0, result.stderr


def test_a_type_already_on_the_reason_needs_a_sweep_even_with_no_pattern(repo):
    register(repo)
    result = run(repo, *REPLAN, "--no-pattern", "理由")
    assert result.returncode == 1 and f"record-sweep {PATTERN} " in result.stderr
    assert sweep(repo, PATTERN).returncode == 0
    assert run(repo, *REPLAN, "--no-pattern", "理由").returncode == 0


@pytest.mark.parametrize("occurrence, feature", [("TBD-001", "FUNC-100"), ("DEC-001", "FUNC-200")])
def test_a_type_on_another_reason_or_feature_does_not_stop_the_import(repo, occurrence, feature):
    register(repo, occurrence, feature)
    assert run(repo, *REPLAN, "--no-pattern", "理由").returncode == 0


def test_no_pattern_without_a_recorded_type_needs_no_sweep(repo):
    assert run(repo, *REPLAN, "--no-pattern", "設計の追加で修正ではない").returncode == 0


def test_a_feature_still_in_planning_needs_no_sweep(repo):
    assert run(repo, "import-plan", "plan200.yaml", "--reason-ref", "DEC-001", "--pattern", PATTERN).returncode == 0


def test_a_closed_feature_as_the_reason_needs_no_sweep(repo):
    _integration_replan_repo(repo, "closed")
    assert run(repo, "import-plan", "plan_int.yaml", "--reason-ref", "FUNC-101", "--no-pattern", "引き継ぎの取り込み").returncode == 0


# ---------- 同種の洗い出し：record-sweep ----------

def sweeps(root: Path, pattern: str = PATTERN) -> list[dict]:
    path = root / "ledger" / "patterns" / f"{pattern}.yaml"
    return read_yaml(path).get("sweeps") or [] if path.exists() else []


def test_record_sweep_writes_to_every_pattern_and_keeps_the_candidates(repo):
    assert sweep(repo, PATTERN, OTHER, candidates=[LEFT, INCLUDED, NOT_APPLICABLE]).returncode == 0
    for pattern in (PATTERN, OTHER):
        entry = sweeps(repo, pattern)[0]
        assert (entry["occurrence"], entry["feature_id"], entry["method"]) == ("DEC-001", "FUNC-100", "再現の確認を候補に当てた")
        assert entry["candidates"] == [LEFT, INCLUDED, NOT_APPLICABLE] and entry["recorded_at"]
    assert occurrences(repo) == []                                          # 洗い出しは発生ではない


def test_none_found_records_an_empty_list(repo):
    assert sweep(repo, PATTERN).returncode == 0
    assert sweeps(repo)[0]["candidates"] == []


def test_a_bad_pattern_writes_to_no_pattern(repo):
    result = sweep(repo, PATTERN, "no-such-pattern")
    assert result.returncode == 1 and "型の一覧に無い型です" in result.stderr
    assert sweeps(repo) == []


def test_record_sweep_refuses_a_new_local_pattern(repo):
    result = sweep(repo, "local-only-here")
    assert result.returncode == 1 and "先に `ledger.py record-pattern`" in result.stderr


@pytest.mark.parametrize("occurrence, feature, message", [("DEC-999", "FUNC-100", "実在しません"), ("DEC-001", "FUNC-999", "Feature が台帳に実在しません")])
def test_record_sweep_refuses_a_target_that_does_not_exist(repo, occurrence, feature, message):
    result = sweep(repo, PATTERN, occurrence=occurrence, feature=feature)
    assert result.returncode == 1 and message in result.stderr and sweeps(repo) == []


@pytest.mark.parametrize("method", ["   ", "password=abcdefgh", "あ" * 201])
def test_record_sweep_refuses_a_method_it_cannot_keep(repo, method):
    result = sweep(repo, PATTERN, method=method)
    assert result.returncode == 1 and "--method" in result.stderr and sweeps(repo) == []


@pytest.mark.parametrize("bad", [
    {**LEFT, "outcome": "fixed"},                      # 順3 で included に変えた語
    {**LEFT, "outcome": "unknown"},
    {"location": "x", "outcome": "left"},              # 理由が無い
    {**LEFT, "reason": "   "},
    {**LEFT, "reason": "token=abcdefgh"},
    {**LEFT, "location": "   "},
    {**LEFT, "extra": "x"},
    "文字列だけの候補",
])
def test_record_sweep_refuses_a_bad_candidate(repo, bad):
    result = sweep(repo, PATTERN, candidates=[INCLUDED, bad])
    assert result.returncode == 1, result.stdout
    assert sweeps(repo) == []


@pytest.mark.parametrize("content", ["", "a: 1\n", "[]\n", "a: [\n"])
def test_record_sweep_refuses_a_candidates_file_it_cannot_use(repo, content):
    (repo / "candidates.yaml").write_text(content, encoding="utf-8")
    result = run(repo, "record-sweep", PATTERN, "--occurrence", "DEC-001", "--feature", "FUNC-100", "--method", "m", "--candidates", "candidates.yaml")
    assert result.returncode == 1 and "--candidates" in result.stderr and sweeps(repo) == []


@pytest.mark.parametrize("path", ["no-such.yaml", ""])   # 空の値（シェルの変数が空のときなど）を「候補が無い」と読まない
def test_record_sweep_refuses_a_candidates_path_it_cannot_read(repo, path):
    result = run(repo, "record-sweep", PATTERN, "--occurrence", "DEC-001", "--feature", "FUNC-100", "--method", "m", "--candidates", path)
    assert result.returncode == 1 and "--candidates" in result.stderr and sweeps(repo) == []


def test_record_sweep_needs_exactly_one_of_candidates_or_none_found(repo):
    base = ("record-sweep", PATTERN, "--occurrence", "DEC-001", "--feature", "FUNC-100", "--method", "m")
    assert run(repo, *base).returncode == 2
    assert run(repo, *base, "--none-found", "--candidates", "c.yaml").returncode == 2


# ---------- 同種の洗い出し：提出物 ----------

def report(root: Path, feature: str = "FUNC-100") -> str:
    result = run(root, "report", feature)
    assert result.returncode == 0, result.stderr
    return (root / "runs" / "reports" / f"feature-report-{feature}.md").read_text(encoding="utf-8")


SWEEP_SECTION = "### 同種の残り"


def test_the_report_shows_what_was_left_and_why(repo):
    assert sweep(repo, PATTERN, candidates=[LEFT, INCLUDED, NOT_APPLICABLE]).returncode == 0
    text = report(repo)
    assert SWEEP_SECTION in text and LEFT["location"] in text and LEFT["reason"] in text and "DEC-001" in text
    assert INCLUDED["location"] not in text and NOT_APPLICABLE["location"] not in text


def test_the_report_says_none_when_nothing_was_left(repo):
    assert sweep(repo, PATTERN, candidates=[INCLUDED]).returncode == 0
    assert f"{SWEEP_SECTION}（洗い出しで見つけ、今回は直さないと判断した箇所）\n\n（無し）" in report(repo)


def test_the_report_has_no_section_without_a_sweep(repo):
    assert SWEEP_SECTION not in report(repo)


def test_the_report_reads_only_the_latest_sweep(repo):
    assert sweep(repo, PATTERN, candidates=[LEFT]).returncode == 0
    assert sweep(repo, PATTERN, candidates=[{**LEFT, "outcome": "included"}]).returncode == 0
    assert len(sweeps(repo)) == 2 and LEFT["reason"] not in report(repo)


def test_the_report_shows_only_this_feature(repo):
    assert sweep(repo, PATTERN, feature="FUNC-200", candidates=[LEFT]).returncode == 0
    assert SWEEP_SECTION not in report(repo) and LEFT["reason"] in report(repo, "FUNC-200")
