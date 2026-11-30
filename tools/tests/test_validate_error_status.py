# ledger.py _check_checklist の「実装前に失敗する」確認（require_red）の回帰テスト。
#
# ERRORは収集エラー・環境不備（DB未起動等）でも出るため、既定ではFAILEDだけを
# 確認として認め、ERRORは--accept-error（人の明示的な承認）が無い限り不合格にする。
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]
LEDGER_PATH = ROOT / "tools" / "ledger.py"

from conftest import load_ledger  # noqa: E402

ledger = load_ledger(LEDGER_PATH, "ledger_under_test")


def make_task_and_report():
    task = {
        "id": "TST-XXX-01",
        "checklist": [
            {"id": "TST-XXX-01-C01", "required": True, "verified_by": ["UT-021"]},
        ],
    }
    report = {
        "task_id": "TST-XXX-01",
        "checklist_results": [
            {"checklist_id": "TST-XXX-01-C01", "status": "satisfied"},
        ],
    }
    return task, report


def test_failed_status_is_accepted_as_red_by_default():
    task, report = make_task_and_report()
    node_statuses = {"tests/test_x.py::test_foo_UT_021": "FAILED"}
    ok, detail, confirmed = ledger._check_checklist(task, report, node_statuses)
    assert ok, detail
    assert confirmed["UT-021"] == "red"


def test_error_status_is_rejected_by_default():
    task, report = make_task_and_report()
    node_statuses = {"tests/test_x.py::test_foo_UT_021": "ERROR"}
    ok, detail, confirmed = ledger._check_checklist(task, report, node_statuses)
    assert not ok
    assert "既定では認めない" in " ".join(detail)


def test_error_status_is_accepted_when_explicitly_approved():
    task, report = make_task_and_report()
    node_statuses = {"tests/test_x.py::test_foo_UT_021": "ERROR"}
    ok, detail, confirmed = ledger._check_checklist(
        task, report, node_statuses, accept_error_ids={"UT-021"},
    )
    assert ok, detail
    assert confirmed["UT-021"] == "red"


def test_validate_requires_by_when_accept_error_is_given(tmp_path, monkeypatch):
    import subprocess
    import sys

    result = subprocess.run(
        [sys.executable, str(LEDGER_PATH), "validate", "TST-DOES-NOT-EXIST-01",
         str(tmp_path / "nope.yaml"), "--accept-error", "UT-021"],
        capture_output=True, encoding="utf-8", errors="replace",
    )
    assert result.returncode == 1
    assert "--by" in result.stdout or "--by" in result.stderr
