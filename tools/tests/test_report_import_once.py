# 同じ報告の2回目の取り込みの回帰テスト。
#
# 指摘を登録する4つのコマンド（import-adversary・import-quality・import-test-code-review・import-review（--supplement を含む））は、
# 取り込んだ報告を覚えていなかった。同じ報告をもう一度流すと、同じ指摘が新しい番号で二重に登録され、周回も進んでいた。
# 指摘のある報告は、中身の指紋を Feature の imported_reports に残し、同じ中身の2回目は何も変えずに終了コード0で終える。
# 指摘0件の報告は判定しない（別々の実行でも中身が同じになるため。正当な2回目の周回を数える）。
import copy
from pathlib import Path

import pytest

import test_test_code_review as tcr
from conftest import copy_tools, write_empty_decision_register
from test_review_rounds_and_since import feature_path, read_yaml, run, seed, write_yaml

ADVERSARY_FINDING = {"kind": "spec_gap", "severity": "minor", "targets": ["FU-100-01"],
                     "summary": "空と未指定の区別が無い", "counterexample": "空文字列を送る",
                     "spec_refs": [{"ref": "FU-100-01", "quote": "当日は日本時間で判定する"}]}
QUALITY_FINDING = {"kind": "duplicate_logic", "severity": "minor", "summary": "同じ日付の計算が2か所にある",
                   "locations": [{"file": "src/a/x.py", "line": 10}, {"file": "src/b/y.py", "line": 20}],
                   "canonical": "src/common/dates.py に寄せる"}
REVIEW_FINDING = {"type": "code_quality", "severity": "minor", "description": "関数名が処理と合っていない"}


def rvf_count(root: Path) -> int:
    return len(list((root / "ledger" / "review_findings").glob("RVF-*.yaml")))


def import_twice(root: Path, command: str, report: dict, *extra: str):
    path = root / "runs" / "reports" / f"{command}.yaml"
    write_yaml(path, report)
    first = run(root, command, str(path), *extra)
    assert first.returncode == 0, first.stderr
    after_first = (rvf_count(root), read_yaml(feature_path(root)))
    # 2回目は、キーの順だけ違う同じ中身（指紋はキーの順に依らない）
    write_yaml(path, {k: report[k] for k in reversed(list(report))})
    second = run(root, command, str(path), *extra)
    return first, second, after_first


@pytest.fixture()
def repo(tmp_path):
    (tmp_path / "tools").mkdir()
    copy_tools(tmp_path / "tools")
    write_empty_decision_register(tmp_path)
    run(tmp_path, "init")
    seed(tmp_path)
    return tmp_path


def complete_tasks_with_evidence(root: Path) -> None:
    """import-review の approved は、完了した Task と、必須の Checklist の valid な Evidence を要る。"""
    for n, task_id in enumerate(("DEV-100-01", "TST-100-01"), start=1):
        path = root / "ledger" / "tasks" / f"{task_id}.yaml"
        write_yaml(path, {**read_yaml(path), "status": "completed"})
        write_yaml(root / "ledger" / "evidence" / f"EVD-00{n}.yaml", {
            "evidence_id": f"EVD-00{n}", "claim": f"{task_id}-C01", "subject_revision": "abc1234", "method": "manual_review",
            "result": "passed", "artifact_refs": ["src/x.py"], "validity": "valid", "related_checklist_id": f"{task_id}-C01"})


# ---------- 同じ報告の2回目は、何も変えない ----------


def test_import_adversary_twice_registers_the_findings_once(repo):
    report = {"feature_id": "FUNC-100", "plan_version": 2, "findings": [ADVERSARY_FINDING]}

    first, second, (count, feature) = import_twice(repo, "import-adversary", report)

    assert second.returncode == 0, second.stderr
    assert "取り込み済み" in second.stdout and "RVF-001" in second.stdout
    assert rvf_count(repo) == count == 1
    assert read_yaml(feature_path(repo)) == feature
    assert feature["review_rounds"]["plan_adversary"] == 1 and len(feature["adversary"]["runs"]) == 1


def test_import_quality_twice_registers_the_findings_once(repo):
    seed(repo, status="executing")
    report = {"feature_id": "FUNC-100", "findings": [QUALITY_FINDING]}

    first, second, (count, feature) = import_twice(repo, "import-quality", report)

    assert second.returncode == 0 and "取り込み済み" in second.stdout
    assert rvf_count(repo) == count == 1
    assert read_yaml(feature_path(repo)) == feature and feature["review_rounds"]["quality_check"] == 1


def test_import_review_twice_does_not_add_a_second_review(repo):
    """1回目の approved で human_review になり、同じ報告の2回目が「追加のレビュー」として受け付けられていた。"""
    seed(repo, status="executing")
    complete_tasks_with_evidence(repo)
    report = {"feature_id": "FUNC-100", "reviewed_tasks": ["DEV-100-01"], "findings": [REVIEW_FINDING],
              "overall_judgment": "approved"}

    first, second, (count, feature) = import_twice(repo, "import-review", report)

    assert feature["status"] == "human_review"
    assert second.returncode == 0 and "取り込み済み" in second.stdout
    assert rvf_count(repo) == count == 1
    assert read_yaml(feature_path(repo)) == feature
    assert feature["review_rounds"]["feature_review"] == 1 and feature["last_review"]["findings"] == ["RVF-001"]


def test_import_review_supplement_twice_adds_the_findings_once(repo):
    seed(repo, status="human_review")
    complete_tasks_with_evidence(repo)
    report = {"feature_id": "FUNC-100", "reviewed_tasks": ["DEV-100-01"], "findings": [REVIEW_FINDING],
              "overall_judgment": "approved"}

    first, second, (count, feature) = import_twice(repo, "import-review", report, "--supplement")

    assert second.returncode == 0 and "取り込み済み" in second.stdout
    assert rvf_count(repo) == count == 1
    assert read_yaml(feature_path(repo)) == feature and feature["last_review"]["findings"] == ["RVF-001"]


def test_a_report_imported_once_is_not_taken_again_as_a_supplement(repo):
    seed(repo, status="executing")
    complete_tasks_with_evidence(repo)
    report = {"feature_id": "FUNC-100", "reviewed_tasks": ["DEV-100-01"], "findings": [REVIEW_FINDING],
              "overall_judgment": "approved"}
    path = repo / "runs" / "reports" / "review.yaml"
    write_yaml(path, report)
    assert run(repo, "import-review", str(path)).returncode == 0

    result = run(repo, "import-review", str(path), "--supplement")

    assert result.returncode == 0 and "取り込み済み" in result.stdout
    assert rvf_count(repo) == 1


def test_the_import_is_recorded_on_the_feature(repo):
    report = {"feature_id": "FUNC-100", "plan_version": 2, "findings": [ADVERSARY_FINDING]}
    path = repo / "runs" / "reports" / "adversary.yaml"
    write_yaml(path, report)

    assert run(repo, "import-adversary", str(path)).returncode == 0

    records = read_yaml(feature_path(repo))["imported_reports"]
    assert [(r["command"], r["findings"], len(r["digest"])) for r in records] == [("import-adversary", ["RVF-001"], 64)]


# ---------- 取り込むもの ----------


def test_a_report_with_different_findings_is_imported(repo):
    path = repo / "runs" / "reports" / "adversary.yaml"
    write_yaml(path, {"feature_id": "FUNC-100", "plan_version": 2, "findings": [ADVERSARY_FINDING]})
    assert run(repo, "import-adversary", str(path)).returncode == 0
    changed = copy.deepcopy(ADVERSARY_FINDING)
    changed["summary"] = "空と未指定の区別が、画面とAPIで食い違う"
    write_yaml(path, {"feature_id": "FUNC-100", "plan_version": 2, "findings": [changed]})

    result = run(repo, "import-adversary", str(path))

    assert result.returncode == 0 and "取り込み済み" not in result.stdout
    assert rvf_count(repo) == 2
    assert read_yaml(feature_path(repo))["review_rounds"]["plan_adversary"] == 2


def test_an_empty_report_is_counted_again_because_another_run_gives_the_same_content(repo):
    path = repo / "runs" / "reports" / "adversary.yaml"
    write_yaml(path, {"feature_id": "FUNC-100", "plan_version": 2, "findings": []})

    assert run(repo, "import-adversary", str(path)).returncode == 0
    result = run(repo, "import-adversary", str(path))

    assert result.returncode == 0 and "取り込み済み" not in result.stdout
    feature = read_yaml(feature_path(repo))
    assert feature["review_rounds"]["plan_adversary"] == 2 and "imported_reports" not in feature


def test_a_refused_import_is_not_recorded_and_can_be_imported_later(repo):
    """取り込みを止めた報告（状態が合わない）は、取り込み済みにしない。"""
    seed(repo, status="planning")
    path = repo / "runs" / "reports" / "quality.yaml"
    write_yaml(path, {"feature_id": "FUNC-100", "findings": [QUALITY_FINDING]})
    assert run(repo, "import-quality", str(path)).returncode == 1
    assert "imported_reports" not in read_yaml(feature_path(repo))

    seed(repo, status="executing")
    result = run(repo, "import-quality", str(path))

    assert result.returncode == 0 and "取り込み済み" not in result.stdout
    assert rvf_count(repo) == 1


# ---------- テストコードの敵対レビュー（Test Task 単位） ----------


@pytest.fixture()
def tcr_repo(tmp_path):
    (tmp_path / "tools").mkdir()
    copy_tools(tmp_path / "tools")
    tcr.run(tmp_path, "init")
    for path, text in ((tcr.REGISTER_PATH, tcr.REGISTER), (tcr.DESIGN_PATH, tcr.DESIGN)):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text, encoding="utf-8")
    tcr.seed(tmp_path)
    return tmp_path


def test_import_test_code_review_twice_registers_the_findings_and_notes_once(tcr_repo):
    report = {**tcr.report(), "notes": ["UT-100 の期待結果が、日付の境目を区別しない"]}
    assert tcr.import_report(tcr_repo, report).returncode == 0
    feature = tcr.feature(tcr_repo)
    count = rvf_count(tcr_repo)

    result = tcr.import_report(tcr_repo, report)

    assert result.returncode == 0 and "取り込み済み" in result.stdout
    assert rvf_count(tcr_repo) == count == 1
    assert tcr.feature(tcr_repo) == feature
    assert feature["review_rounds"][tcr.POINT] == 1 and len(feature["test_code_review_notes"][tcr.TASK]) == 1
