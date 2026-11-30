# 開き直したTest Task（reopen_history を持つ）の、validate の確認（失敗確認／成功確認）と、run の依頼文の「テストの直し」の節の回帰テスト。
#
# 対の実装がまだ無い（Dev Taskが完了していない）ときは、今までどおり「実装前に失敗する」ことを求める。
# 対のDev Taskが完了していれば、実装に対して「通る」ことを求める。開き直していないTest Taskの確認は変えない。
import pytest

from conftest import load_ledger
from test_reopen_test_task import DEV, TST, UT, _dev_task, _setup, _test_task, read_yaml, repo, write_yaml  # noqa: F401

NODES_FAILED = {"tests/test_x.py::test_a_UT_9001": "FAILED"}
NODES_PASSED = {"tests/test_x.py::test_a_UT_9001": "PASSED"}
REOPENED = [{"reason_refs": [UT], "reopened_at": "2026-10-19T00:00:00+09:00"}]


def _mod(repo):
    return load_ledger(repo / "tools" / "ledger.py", f"ledger_reopen_{abs(hash(str(repo)))}")


def _report():
    return {"task_id": TST, "checklist_results": [{"checklist_id": f"{TST}-C01", "status": "satisfied"}]}


def _prepare(repo, *, reopened: bool, dev_status: str):
    task = _test_task("failed")
    if reopened:
        task["reopen_history"] = REOPENED
    _setup(repo, test_task=task, dev=_dev_task(dev_status), failure={"class": "test_static", "note": "型の誤り"})
    return _mod(repo)


# --- validate の確認 --------------------------------------------------------------------------


def test_reopened_task_with_completed_impl_requires_passed(repo):
    mod = _prepare(repo, reopened=True, dev_status="completed")

    ok, detail, confirmed = mod._check_checklist(mod.load_entity("task", TST), _report(), NODES_PASSED)

    assert ok, detail
    assert confirmed[UT] == "reopen_passed"


def test_reopened_task_with_completed_impl_rejects_a_failing_test(repo):
    mod = _prepare(repo, reopened=True, dev_status="completed")

    ok, detail, confirmed = mod._check_checklist(mod.load_entity("task", TST), _report(), NODES_FAILED)

    assert not ok and UT not in confirmed
    assert "未passed" in " ".join(detail)


@pytest.mark.parametrize("dev_status", ["ready", "failed", "verification", "blocked"])
def test_reopened_task_without_completed_impl_still_requires_red(repo, dev_status):
    mod = _prepare(repo, reopened=True, dev_status=dev_status)
    task = mod.load_entity("task", TST)

    ok, detail, confirmed = mod._check_checklist(task, _report(), NODES_FAILED)
    assert ok, detail
    assert confirmed[UT] == "red"
    ok, detail, _ = mod._check_checklist(task, _report(), NODES_PASSED)
    assert not ok and "実装前なのに失敗しない" in " ".join(detail)


def test_task_that_was_not_reopened_is_unchanged_even_if_impl_is_completed(repo):
    mod = _prepare(repo, reopened=False, dev_status="completed")
    task = mod.load_entity("task", TST)

    ok, _, confirmed = mod._check_checklist(task, _report(), NODES_FAILED)
    assert ok and confirmed[UT] == "red"
    ok, _, _ = mod._check_checklist(task, _report(), NODES_PASSED)
    assert not ok


def test_reopen_passed_records_success_without_touching_the_red_record(repo):
    mod = _prepare(repo, reopened=True, dev_status="completed")
    tc = mod.load_entity("test_case", UT)
    tc.update({"preparation_status": "implemented", "red_confirmed_revision": "aaa1111", "verification_mode": "test_first"})
    write_yaml(repo / "ledger" / "test_cases" / f"{UT}.yaml", tc)

    mod._update_test_case_execution_results({UT: "reopen_passed"})

    after = read_yaml(repo / "ledger" / "test_cases" / f"{UT}.yaml")
    assert after["execution_result"] == "passed" and after["executed_revision"]
    assert "failure" not in after and after["failure_history"][0]["class"] == "test_static"      # 失敗の記録は履歴へ
    assert after["red_confirmed_revision"] == "aaa1111" and after["verification_mode"] == "test_first"


# --- 案内した次の手順（run・validate）が、開き直した後の状態を受け付けること ---------------------------------


def test_validate_accepts_the_reopened_task_after_reopen_command(repo):
    from test_reopen_test_task import ledger
    _setup(repo, failure={"class": "test_static", "note": "型の誤り"})
    assert ledger(repo, "reopen-test-task", TST, "--reason-ref", UT).returncode == 0
    assert read_yaml(repo / "ledger" / "tasks" / f"{TST}.yaml")["status"] == "failed"

    result = ledger(repo, "validate", TST, str(repo / "runs" / "reports" / "none.yaml"))

    assert "status=" not in result.stderr                       # 状態のために拒否していない（報告が無いことで止まる）
    assert "完了報告が見つかりません" in result.stderr


def test_run_accepts_the_reopened_task_state_and_stops_only_for_other_reasons(repo):
    from test_reopen_test_task import ledger
    _setup(repo, failure={"class": "test_static", "note": "型の誤り"})
    assert ledger(repo, "reopen-test-task", TST, "--reason-ref", UT).returncode == 0

    result = ledger(repo, "run", TST)

    assert "のため実行できません" not in result.stderr          # ready・failed のみ実行可、の拒否に当たっていない


# --- unit-spec・report の表示 -------------------------------------------------------------------


def test_unit_spec_mark_and_report_rows_show_the_reopen(repo):
    mod = _prepare(repo, reopened=True, dev_status="ready")
    task = mod.load_entity("task", TST)
    plain = _test_task("completed")

    assert "開き直し1回" in mod._test_task_marks(task) and mod._test_task_marks(plain) == ""
    rows = "\n".join(mod._render_reopen_rows([task, plain]))
    assert TST in rows and UT in rows and "2026-10-19T00:00:00+09:00" in rows and "failed" in rows
    assert mod._render_reopen_rows([plain]) == []


# --- run の依頼文 ------------------------------------------------------------------------------


def _pack(repo, agent="tester"):
    mod = _mod(repo)
    task = mod.load_entity("task", TST if agent == "tester" else DEV)
    return mod._build_context_pack(task, [], agent, [mod.load_entity("test_case", UT)])


def test_reopened_pack_has_the_fix_section_with_failure_note_and_the_prohibition(repo):
    _prepare(repo, reopened=True, dev_status="ready")

    prompt = _pack(repo)

    section = prompt.split("## テストの直し（開き直し）")[1].split("\n## ")[0]
    assert UT in section and "型の誤り" in section                     # 失敗の記録（note）
    assert "確認内容・期待結果を変えない" in section
    assert "problems" in section                                       # 変えないと直せないときは止まって報告する


def test_reopened_pack_gives_the_test_side_static_check_result_of_the_paired_dev_task(repo):
    ng = {"status": "ng", "detail": ["type_check：tests/test_x.py(94,26): error TS2345"], "checked_at": "2026-10-19T00:00:00+09:00"}
    task = _test_task("failed")
    task["reopen_history"] = REOPENED
    _setup(repo, test_task=task, dev=_dev_task("verification", test_side_check=ng), failure=None)

    section = _pack(repo).split("## テストの直し（開き直し）")[1].split("\n## ")[0]

    assert "TS2345" in section and DEV in section


def test_reopened_pack_with_completed_impl_says_the_impl_exists(repo):
    _prepare(repo, reopened=True, dev_status="completed")

    prompt = _pack(repo)

    assert "実装は既に入っています" in prompt and "通る" in prompt
    assert "対象の実装はまだありません" not in prompt


def test_reopened_pack_without_impl_keeps_the_test_first_instruction(repo):
    _prepare(repo, reopened=True, dev_status="ready")

    prompt = _pack(repo)

    assert "対象の実装はまだありません" in prompt and "実装は既に入っています" not in prompt
    assert "not_applicable" in prompt                                  # ゲート項目の語彙の案内は残る


def test_pack_without_reopen_has_no_fix_section_and_the_dev_worker_never_gets_it(repo):
    _prepare(repo, reopened=False, dev_status="ready")
    assert "## テストの直し" not in _pack(repo)
    _prepare(repo, reopened=True, dev_status="ready")
    assert "## テストの直し" not in _pack(repo, agent="dev-worker")
