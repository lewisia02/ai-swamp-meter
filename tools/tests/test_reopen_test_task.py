# reopen-test-task（完了済みのTest Taskを、計画を取り直さずに failed へ開き直す。MT-05 の5.1(a)）の回帰テスト。
#
# 開き直しは、テストコードだけの不備（失敗の仕分けで、人・確認役が既に決めたもの）を直す道。
# 条件を満たさない入力（別のTaskのUT・仕分けが決まっていない・期待結果や設計の側の不備・実行中のTaskがある・Featureが実行中でない）は、
# 何も書き換えずに拒否する。通る入力は、Taskだけをfailedにし、Featureの状態・計画の版は変えない。
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from conftest import copy_tools

TST = "TST-100-01"
DEV = "DEV-100-01"
UT = "UT-9001"


@pytest.fixture()
def repo(tmp_path):
    tools_dst = tmp_path / "tools"
    tools_dst.mkdir()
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


def _feature(status: str = "executing") -> dict:
    return {"feature_id": "FUNC-100", "title": "テスト機能", "status": status, "plan_version": 3, "source_requirements": ["REQ-001"]}


def _test_task(status: str = "completed", verified_by: tuple[str, ...] = (UT,)) -> dict:
    return {
        "id": TST, "feature_id": "FUNC-100", "title": "テスト実装", "objective": "テスト", "status": status,
        "execution_mode": "headless", "test_mode": "test_first", "component": "backend",
        "allowed_scope": ["tests/test_x.py"],
        "checklist": [{"id": f"{TST}-C01", "required": True, "verified_by": list(verified_by)}],
    }


def _dev_task(status: str = "ready", test_side_check: dict | None = None) -> dict:
    task = {
        "id": DEV, "feature_id": "FUNC-100", "title": "実装", "objective": "実装", "status": status,
        "execution_mode": "headless", "component": "backend", "depends_on": [TST], "allowed_scope": ["app/x.py"],
        "checklist": [{"id": f"{DEV}-C01", "required": True, "verified_by": [UT]}],
    }
    if test_side_check:
        task["test_side_check"] = test_side_check
    return task


def _test_case(failure: dict | None) -> dict:
    tc = {"id": UT, "feature_id": "FUNC-100", "title": "ケース", "status": "approved"}
    if failure is not None:
        tc["execution_result"] = "failed"
        tc["failure"] = failure
    return tc


def _setup(repo: Path, *, feature="executing", test_task=None, dev=None, failure=None, extra_tc: dict | None = None):
    write_yaml(repo / "ledger" / "features" / "FUNC-100.yaml", _feature(feature))
    write_yaml(repo / "ledger" / "tasks" / f"{TST}.yaml", test_task or _test_task())
    write_yaml(repo / "ledger" / "tasks" / f"{DEV}.yaml", dev or _dev_task())
    write_yaml(repo / "ledger" / "test_cases" / f"{UT}.yaml", _test_case(failure))
    if extra_tc:
        write_yaml(repo / "ledger" / "test_cases" / f"{extra_tc['id']}.yaml", extra_tc)


def _reopen(repo: Path, task: str = TST, refs: str = UT) -> subprocess.CompletedProcess:
    return ledger(repo, "reopen-test-task", task, "--reason-ref", refs)


def _assert_untouched(repo: Path, tst_status: str = "completed"):
    task = read_yaml(repo / "ledger" / "tasks" / f"{TST}.yaml")
    assert task["status"] == tst_status
    assert "reopen_history" not in task


# --- 通す入力 -----------------------------------------------------------------------------------


@pytest.mark.parametrize("failure", [
    {"class": "test_static", "note": "型の誤り"},
    {"class": "test_defect", "note": "x", "review": {"status": "agreed"}},
    {"class": "test_defect", "note": "x", "review": {"status": "decided_by_user", "decided_by": "STK-01"}},
])
def test_reopen_allowed_for_decided_test_side_failures(repo, failure):
    _setup(repo, failure=failure)

    result = _reopen(repo)

    assert result.returncode == 0, result.stderr
    task = read_yaml(repo / "ledger" / "tasks" / f"{TST}.yaml")
    assert task["status"] == "failed"
    history = task["reopen_history"]
    assert len(history) == 1
    assert history[0]["reason_refs"] == [UT] and history[0]["reopened_at"]
    feature = read_yaml(repo / "ledger" / "features" / "FUNC-100.yaml")
    assert feature["status"] == "executing" and feature["plan_version"] == 3       # 計画の版・Featureの状態は変えない


def test_reopen_allowed_when_paired_dev_task_waits_for_test_side_fix(repo):
    # 対のDev Taskのvalidateが「テスト側の直し待ち」（test_side_check=ng）で止めている。Test Caseの失敗の記録は無い
    ng = {"status": "ng", "detail": ["type_check：エラー"], "checked_at": "2026-10-19T00:00:00+09:00"}
    _setup(repo, dev=_dev_task("verification", test_side_check=ng), failure=None)

    result = _reopen(repo)

    assert result.returncode == 0, result.stderr
    assert read_yaml(repo / "ledger" / "tasks" / f"{TST}.yaml")["status"] == "failed"


def test_reopen_twice_records_both_in_history(repo):
    _setup(repo, failure={"class": "test_static", "note": "x"})
    assert _reopen(repo).returncode == 0
    task = read_yaml(repo / "ledger" / "tasks" / f"{TST}.yaml")
    task["status"] = "completed"                      # 直して完了した状態に戻す（validateの結果の代わり）
    write_yaml(repo / "ledger" / "tasks" / f"{TST}.yaml", task)

    assert _reopen(repo).returncode == 0

    assert len(read_yaml(repo / "ledger" / "tasks" / f"{TST}.yaml")["reopen_history"]) == 2


# --- 拒否する入力（誤って通さない） -------------------------------------------------------------


@pytest.mark.parametrize("failure", [
    {"class": "test_defect", "note": "x", "review": {"status": "pending"}},          # 確認が済んでいない
    {"class": "test_defect", "note": "x", "review": {"status": "disagreed"}},       # 食い違い（ユーザーの決定が無い）
    {"class": "test_defect", "note": "x"},                                          # 確認の記録が無い
    {"class": "contract_gap", "note": "x", "review": {"status": "agreed"}},         # 契約の側の不備（テストだけの不備でない）
    {"class": "design_gap", "note": "x", "review": {"status": "agreed"}},           # 設計の側の不備（期待結果を変える道が要る）
    {"class": "product_defect", "note": "x"},                                       # 実装の不備
    {"class": "environment", "note": "x"},                                          # 環境の問題
    None,                                                                           # 失敗の記録が無い
])
def test_reopen_rejected_when_failure_is_not_a_decided_test_side_failure(repo, failure):
    _setup(repo, failure=failure)

    result = _reopen(repo)

    assert result.returncode == 1
    assert result.stderr.strip()
    _assert_untouched(repo)


def test_reopen_rejected_when_dev_task_test_side_check_is_not_ng(repo):
    for status in ("ok", "skipped"):
        ok = {"status": status, "detail": [], "checked_at": "2026-10-19T00:00:00+09:00"}
        _setup(repo, dev=_dev_task("verification", test_side_check=ok), failure=None)

        assert _reopen(repo).returncode == 1
        _assert_untouched(repo)


def test_reopen_rejected_when_ref_is_not_verified_by_this_test_task(repo):
    # UT-9002 は、このTest Taskのchecklistの verified_by に無い（別のTaskのテスト）
    other = _test_case({"class": "test_static", "note": "x"}) | {"id": "UT-9002"}
    _setup(repo, failure=None, extra_tc=other)

    result = _reopen(repo, refs="UT-9002")

    assert result.returncode == 1
    assert "UT-9002" in result.stderr
    _assert_untouched(repo)


def test_reopen_rejected_when_one_of_several_refs_does_not_qualify(repo):
    other = _test_case({"class": "product_defect", "note": "x"}) | {"id": "UT-9002"}
    _setup(repo, test_task=_test_task(verified_by=(UT, "UT-9002")), failure={"class": "test_static", "note": "x"}, extra_tc=other)

    result = _reopen(repo, refs=f"{UT},UT-9002")

    assert result.returncode == 1
    _assert_untouched(repo)


def test_reopen_rejected_for_dev_task(repo):
    _setup(repo, dev=_dev_task("completed"), failure={"class": "test_static", "note": "x"})

    result = _reopen(repo, task=DEV)

    assert result.returncode == 1
    assert read_yaml(repo / "ledger" / "tasks" / f"{DEV}.yaml")["status"] == "completed"


@pytest.mark.parametrize("status", ["draft", "blocked", "ready", "running", "verification", "failed", "cancelled"])
def test_reopen_rejected_unless_test_task_is_completed(repo, status):
    _setup(repo, test_task=_test_task(status), failure={"class": "test_static", "note": "x"})

    result = _reopen(repo)

    assert result.returncode == 1
    _assert_untouched(repo, tst_status=status)


@pytest.mark.parametrize("dev_status", ["running", "verification"])
def test_reopen_rejected_while_a_dependent_task_is_in_flight(repo, dev_status):
    # 対のDev Taskが実行中・検証中のときに、依存先のTest Taskを開き直すと、実行中の作業の前提が変わる
    _setup(repo, dev=_dev_task(dev_status), failure={"class": "test_static", "note": "x"})

    result = _reopen(repo)

    assert result.returncode == 1
    assert DEV in result.stderr
    _assert_untouched(repo)


@pytest.mark.parametrize("feature", ["draft", "ready", "planning", "human_review", "rework", "closed"])
def test_reopen_rejected_unless_feature_is_executing(repo, feature):
    _setup(repo, feature=feature, failure={"class": "test_static", "note": "x"})

    result = _reopen(repo)

    assert result.returncode == 1
    _assert_untouched(repo)


def test_reopen_rejected_for_unknown_task_and_integration_task(repo):
    _setup(repo, failure={"class": "test_static", "note": "x"})
    assert _reopen(repo, task="TST-999-01").returncode == 1
    integ = _test_task() | {"id": "TST-INT-001"}
    write_yaml(repo / "ledger" / "tasks" / "TST-INT-001.yaml", integ)
    assert _reopen(repo, task="TST-INT-001").returncode == 1
    assert read_yaml(repo / "ledger" / "tasks" / "TST-INT-001.yaml")["status"] == "completed"


def test_reopen_rejected_without_reason_ref(repo):
    _setup(repo, failure={"class": "test_static", "note": "x"})

    result = ledger(repo, "reopen-test-task", TST)

    assert result.returncode != 0
    _assert_untouched(repo)


# --- 開き直したTaskのゲート（開き直す前のレビューの合格を、直した後のテストに使わない） -----------------


GATE = f"{TST}-C02"


def _evidence(evd_id: str, item_id: str) -> dict:
    return {
        "evidence_id": evd_id, "claim": item_id, "subject_revision": "abc1234", "method": "manual_review",
        "source": "メインセッション：テストコードの敵対レビュー", "result": "passed", "artifact_refs": ["tests/test_x.py"],
        "validity": "valid", "related_checklist_id": item_id,
    }


def _setup_with_gate(repo: Path):
    """UTの項目（C01）とゲートの項目（C02）を持つ完了済みのTest Taskに、両方のvalidなEvidenceを置く。
    別のTaskのゲートのEvidence（EVD-003）も置く（開き直しの対象外）。"""
    task = _test_task()
    task["checklist"].append({"id": GATE, "required": True, "verified_by": ["gate"]})
    _setup(repo, test_task=task, failure={"class": "test_static", "note": "x"})
    write_yaml(repo / "ledger" / "evidence" / "EVD-001.yaml", _evidence("EVD-001", GATE))
    write_yaml(repo / "ledger" / "evidence" / "EVD-002.yaml", _evidence("EVD-002", f"{TST}-C01"))
    other = _test_task() | {"id": "TST-100-02"}
    other["checklist"] = [{"id": "TST-100-02-C02", "required": True, "verified_by": ["gate"]}]
    write_yaml(repo / "ledger" / "tasks" / "TST-100-02.yaml", other)
    write_yaml(repo / "ledger" / "evidence" / "EVD-003.yaml", _evidence("EVD-003", "TST-100-02-C02"))


def _evd(repo: Path, evd_id: str) -> dict:
    return read_yaml(repo / "ledger" / "evidence" / f"{evd_id}.yaml")


def _pending_gates(repo: Path) -> str:
    code = ("import sys; sys.path.insert(0, 'tools'); "
            "from ledgerlib.domain.feature import _pending_gates; from ledgerlib.store import load_entity; "
            f"print(_pending_gates(load_entity('task', '{TST}')))")
    return subprocess.run([sys.executable, "-c", code], cwd=repo, capture_output=True, encoding="utf-8",
                          errors="replace", check=True).stdout


def test_reopen_makes_the_gate_evidence_stale_so_the_gate_is_done_again(repo):
    _setup_with_gate(repo)
    assert GATE not in _pending_gates(repo)                       # 開き直す前は、ゲート済み

    result = _reopen(repo)

    assert result.returncode == 0, result.stderr
    gate_evidence = _evd(repo, "EVD-001")
    assert gate_evidence["validity"] == "stale"
    assert "開き直し" in gate_evidence["stale_reason"] and UT in gate_evidence["stale_reason"]
    assert "..HEAD" not in gate_evidence["stale_reason"]          # carry-over が引き継がない形
    assert _evd(repo, "EVD-002")["validity"] == "valid"           # ゲートでない項目（validate が確かめ直す）は触らない
    assert _evd(repo, "EVD-003")["validity"] == "valid"           # 別のTaskのゲートは触らない
    assert GATE in _pending_gates(repo)                           # validate は verification で止まる（ゲート待ち）
    assert "EVD-001" in result.stdout


def test_reopened_gate_evidence_cannot_be_carried_over(repo):
    _setup_with_gate(repo)
    for args in (("init", "-q"), ("config", "user.email", "t@example.com"), ("config", "user.name", "t"),
                 ("add", "-A"), ("commit", "-q", "-m", "first")):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)    # carry-over は HEAD を要る
    assert _reopen(repo).returncode == 0

    result = ledger(repo, "carry-over", "EVD-001", "--checked", "git logで既知の修正だけと確認")

    assert result.returncode == 1
    assert "EVD-001" in result.stderr and "stale_reason" in result.stderr     # stale だが、開き直しの印なので引き継がない
    assert sorted(p.name for p in (repo / "ledger" / "evidence").glob("EVD-*.yaml")) == \
        ["EVD-001.yaml", "EVD-002.yaml", "EVD-003.yaml"]           # 新しいEvidenceを作らない


def test_reopened_task_completes_after_the_gate_is_done_again(repo):
    """案内どおりに、検証（verification）の後でゲートをやり直すと、完了にできる。"""
    _setup_with_gate(repo)
    assert _reopen(repo).returncode == 0
    task = read_yaml(repo / "ledger" / "tasks" / f"{TST}.yaml")
    task["status"] = "verification"                               # validate の Worker の検証が合格した状態（validate の結果の代わり）
    write_yaml(repo / "ledger" / "tasks" / f"{TST}.yaml", task)

    result = ledger(repo, "record-gate", GATE, "--result", "passed", "--method", "manual_review",
                    "--source", "メインセッション：テストコードの敵対レビュー（やり直し）")

    assert result.returncode == 0, result.stderr
    assert read_yaml(repo / "ledger" / "tasks" / f"{TST}.yaml")["status"] == "completed"
    assert GATE not in _pending_gates(repo)


def test_reopen_without_gate_items_changes_no_evidence(repo):
    _setup(repo, failure={"class": "test_static", "note": "x"})
    write_yaml(repo / "ledger" / "evidence" / "EVD-002.yaml", _evidence("EVD-002", f"{TST}-C01"))

    assert _reopen(repo).returncode == 0

    assert _evd(repo, "EVD-002")["validity"] == "valid"


def test_rejected_reopen_leaves_the_gate_evidence_valid(repo):
    _setup_with_gate(repo)
    write_yaml(repo / "ledger" / "features" / "FUNC-100.yaml", _feature("closed"))

    assert _reopen(repo).returncode == 1

    assert _evd(repo, "EVD-001")["validity"] == "valid"


# --- 他の道を開けていないこと ---------------------------------------------------------------------


def test_completed_task_still_cannot_move_by_other_commands(repo):
    # 遷移表に completed → failed を足しても、cancel・validate など既存のコマンドは完了済みのTaskを動かさない
    _setup(repo, failure=None)

    assert ledger(repo, "cancel", TST, "--by", "STK-XX", "--reason", "x").returncode == 1
    _assert_untouched(repo)
