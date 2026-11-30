# 採番と、文中のTest Case IDの拾い方の回帰テスト。
#
# (1) 採番は「<接頭辞>-<数字>.yaml」に合うファイルだけを見る。控えのファイル（RVF-012.bak.yaml）が1つあると、
#     番号を int に直せず、指摘の取り込み4コマンドと validate（Evidence の採番）が止まっていた。
#     実行記録は「EXEC-<Task>-<数字>」なので、DEV-001 と DEV-001-01 のように一方が他方の前方に一致する Task の
#     記録を、互いに混ぜていた（試行の回数・最新の実行・次の番号を取り違える）。
# (2) 文中のTest Case IDは、前後に英数字が続かないものだけを拾う。Task ID（TST-003-01）の中から ST-003 を拾うと、
#     Dev Task の検証で、関係の無いテストの失敗を「期待された失敗」として除いていた。
import pathlib
import re

import yaml
from conftest import load_ledger, patch_ledger
from test_next_id_with_gaps import _run_snippet, fake_repo  # noqa: F401
from test_review_unverified import UNVERIFIED_IN_REPORT, repo, review_report, seed, write_yaml  # noqa: F401
from test_review_unverified import ledger as review_ledger

ROOT = pathlib.Path(__file__).resolve().parents[2]
ledger = load_ledger(ROOT / "tools" / "ledger.py", "ledger_numbering_under_test")


def write(path: pathlib.Path, data: dict) -> None:
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")


# ---------- (1) 採番 ----------


def test_a_backup_file_does_not_stop_import_review(repo):
    seed(repo, "executing")
    findings = repo / "ledger" / "review_findings"
    findings.mkdir(parents=True, exist_ok=True)
    rf = {"id": "RVF-012", "feature_id": "FUNC-999", "type": "unverified", "severity": "medium",
          "description": "別の機能の指摘", "status": "resolved"}
    write(findings / "RVF-012.yaml", rf)
    write(findings / "RVF-099.bak.yaml", {**rf, "id": "RVF-099"})  # 控えの番号は数えない
    report = repo / "review.yaml"
    write_yaml(report, review_report([UNVERIFIED_IN_REPORT]))

    result = review_ledger(repo, "import-review", str(report))

    assert result.returncode == 0, result.stderr
    assert (findings / "RVF-013.yaml").exists()


def test_a_backup_file_does_not_break_evidence_numbering(fake_repo):
    tmp_path, ledger_py = fake_repo
    evidence = tmp_path / "ledger" / "evidence"
    write(evidence / "EVD-003.yaml", {"evidence_id": "EVD-003"})
    write(evidence / "EVD-003.bak.yaml", {"evidence_id": "EVD-003"})

    assert _run_snippet(ledger_py, tmp_path, "ledger._next_evidence_num()") == "4"


def test_executions_of_a_task_whose_id_is_a_prefix_of_another_are_not_mixed(fake_repo):
    tmp_path, ledger_py = fake_repo
    executions = tmp_path / "ledger" / "executions"
    write(executions / "EXEC-DEV-001-01.yaml", {"execution_id": "EXEC-DEV-001-01", "task_id": "DEV-001", "status": "failed"})
    for n in (1, 5):
        write(executions / f"EXEC-DEV-001-01-{n:02d}.yaml",
              {"execution_id": f"EXEC-DEV-001-01-{n:02d}", "task_id": "DEV-001-01", "status": "failed"})
    write(executions / "EXEC-DEV-001-01-07.bak.yaml", {"execution_id": "EXEC-DEV-001-01-07", "status": "failed"})

    result = _run_snippet(ledger_py, tmp_path, (
        "[ledger._next_attempt('DEV-001'), ledger._next_attempt('DEV-001-01'), "
        "ledger._latest_execution('DEV-001')['execution_id'], ledger._latest_execution('DEV-001-01')['execution_id'], "
        "ledger._counted_attempts('DEV-001'), ledger._counted_attempts('DEV-001-01')]"
    ))

    assert result == "[2, 6, 'EXEC-DEV-001-01', 'EXEC-DEV-001-01-05', 1, 2]"


def test_numbering_is_done_only_by_the_shared_function():
    # 採番を書き写すと、控えのファイル・前方一致への耐性が、直した1か所にしか効かない
    pattern = re.compile(r"\.stem\.r?split\(|\.glob\(f?\"(?:RVF|EVD|EXEC)-")
    offenders = [f"{p.relative_to(ROOT)}:{i}"
                 for p in sorted((ROOT / "tools" / "ledgerlib").rglob("*.py"))
                 for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), start=1)
                 if pattern.search(line) and p.name != "store.py"]
    assert offenders == []


# ---------- (2) 文中のTest Case ID ----------


def test_test_case_ids_are_not_picked_out_of_task_ids(monkeypatch):
    this = {"id": "DEV-X-01", "status": "failed"}
    others = [
        {"id": "DEV-X-02", "status": "blocked", "depends_on": ["TST-X-02"], "checklist": []},
        {"id": "TST-X-02", "status": "completed",
         "objective": "TST-003-01 の手順で、既存の UT-050 と UT-0501 を更新する（MUT-123 は対象外）",
         "checklist": [{"description": "UT-051で確かめる", "verified_by": []}]},
        this,
    ]
    patch_ledger(monkeypatch, ledger, "_all_entities", lambda kind: others)

    assert ledger._awaiting_test_case_ids(this) == {"UT-050", "UT-051", "UT-0501"}
