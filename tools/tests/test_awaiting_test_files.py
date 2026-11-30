# Dev Task の検証で、「他の未完了 Dev Task の実装待ちの失敗」を、ファイルで帰属させる回帰テスト。
# 出典：FUNC-019 の実運用で、先行の Test Task が更新した既存のテスト（navigationLinks。名前に Test Case ID が無い）が、対の Dev Task
# （DEV-019-04）の実装待ちで落ちたが、名前の ID 照合では「期待された失敗」と認められず、DEV-019-03 の検証が不合格になった。
# - 未完了の Dev Task と対になる Test Task（depends_on）の allowed_scope にあるファイルの失敗は、期待された失敗とする（名前の ID 照合と併用）。
# - 自分（検証している Dev Task）と対の Test Task のファイル、完了・中止した Dev Task の対のファイル、範囲の外のファイルは除外しない。
# - 収集の失敗（ファイル単位。"::" が無い）は、ファイルの範囲でも除外しない（構文・取り込みの誤りを隠さないため）。
# 除外しない側（誤って通す入力）を先に確かめる。
import pathlib

import pytest

from conftest import load_ledger, patch_ledger

ROOT = pathlib.Path(__file__).resolve().parents[2]
ledger = load_ledger(ROOT / "tools" / "ledger.py", "ledger_awaiting_files")

AWAITED_FILE = "src/frontend/tests/lib/navigationLinks.test.ts"
NODE = "tests/lib/navigationLinks.test.ts::getNavItems > 項目の出し分け・順序は変わらない"
OWN_NODE = "tests/api/own.test.ts::own behaviour without an id"
OTHER_NODE = "tests/unrelated.test.ts::something else"

THIS = {"id": "DEV-X-01", "status": "failed", "depends_on": ["TST-X-01"]}


def tasks(**overrides):
    base = {
        "TST-X-01": {"id": "TST-X-01", "status": "completed", "allowed_scope": ["src/frontend/tests/api/own.test.ts"]},
        "DEV-X-02": {"id": "DEV-X-02", "status": "ready", "depends_on": ["TST-X-02"], "checklist": []},
        "TST-X-02": {"id": "TST-X-02", "status": "completed", "allowed_scope": [AWAITED_FILE, "src/frontend/tests/api/**"]},
        "THIS": THIS,
    }
    base.update(overrides)
    return list(base.values())


def use(monkeypatch, items):
    patch_ledger(monkeypatch, ledger, "_all_entities", lambda kind: items if kind == "task" else [])


def excuse(statuses, cwd_rel="src/frontend"):
    return ledger._excuse_awaiting_failures(THIS, False, "unit_test: exit=1", statuses, cwd_rel)[0]


# --- 除外しない側 -----------------------------------------------------------------------------------


def test_a_failure_in_a_file_outside_every_awaited_scope_is_not_excused(monkeypatch):
    use(monkeypatch, tasks())
    assert excuse({OTHER_NODE: "FAILED"}) is False


def test_the_own_test_task_files_are_never_excused(monkeypatch):
    # 自分の対の Test Task のファイル（TST-X-01）は、他の Dev Task の対の範囲（src/frontend/tests/api/**）に入っていても除外しない
    use(monkeypatch, tasks())
    assert excuse({OWN_NODE: "FAILED"}) is False


@pytest.mark.parametrize("dev_status", ["completed", "cancelled"])
def test_files_paired_with_a_finished_dev_task_are_not_excused(monkeypatch, dev_status):
    use(monkeypatch, tasks(**{"DEV-X-02": {"id": "DEV-X-02", "status": dev_status, "depends_on": ["TST-X-02"], "checklist": []}}))
    assert excuse({NODE: "FAILED"}) is False


def test_a_collection_error_is_not_excused_even_in_an_awaited_file(monkeypatch):
    use(monkeypatch, tasks())
    assert excuse({"tests/lib/navigationLinks.test.ts": "ERROR"}) is False


def test_the_component_directory_is_part_of_the_match(monkeypatch):
    # 同じ相対パスでも、別のコンポーネント（cwd が違う）のファイルは、範囲の外
    use(monkeypatch, tasks())
    assert excuse({NODE: "FAILED"}, cwd_rel="src/backend") is False


def test_one_unexcused_failure_keeps_the_check_failed(monkeypatch):
    use(monkeypatch, tasks())
    assert excuse({NODE: "FAILED", OTHER_NODE: "FAILED"}) is False


def test_a_dev_task_without_a_paired_test_task_excuses_nothing_by_file(monkeypatch):
    use(monkeypatch, tasks(**{"DEV-X-02": {"id": "DEV-X-02", "status": "ready", "checklist": []}}))
    assert excuse({NODE: "FAILED"}) is False


# --- 除外する側 -------------------------------------------------------------------------------------


def test_a_failure_in_a_file_of_an_awaiting_dev_tasks_test_task_is_excused(monkeypatch):
    use(monkeypatch, tasks())
    ok, desc = ledger._excuse_awaiting_failures(THIS, False, "unit_test: exit=1", {NODE: "FAILED"}, "src/frontend")
    assert ok is True and "期待された失敗" in desc


def test_a_glob_in_the_allowed_scope_matches(monkeypatch):
    use(monkeypatch, tasks())
    assert excuse({"tests/api/anything.test.ts::x": "FAILED"}) is True


def test_windows_separators_in_the_node_id_are_normalised(monkeypatch):
    use(monkeypatch, tasks())
    assert excuse({NODE.replace("/", "\\", 2): "FAILED"}) is True


def test_passed_tests_do_not_matter(monkeypatch):
    use(monkeypatch, tasks())
    assert excuse({NODE: "FAILED", OTHER_NODE: "PASSED"}) is True


def test_a_dev_task_waiting_for_its_gate_is_still_awaited_by_file_and_by_id(monkeypatch):
    # 出典：FUNC-021 の loop。ゲート待ち（verification）の DEV-021-01 を脇に置いて独立した DEV-021-02 を回すと、DEV-021-01 の
    # 実装は枝にだけあり、DEV-021-02 の枝では DEV-021-01 のテストが落ちる。ゲート待ちも「実装がまだ主ブランチに無い」ので除外する
    items = tasks(**{"DEV-X-02": {"id": "DEV-X-02", "status": "verification", "depends_on": ["TST-X-02"],
                                  "checklist": [{"verified_by": ["UT-200"]}]}})
    use(monkeypatch, items)
    assert excuse({NODE: "FAILED"}) is True
    assert excuse({"tests/elsewhere.test.ts::case UT-200": "FAILED"}) is True


def test_the_existing_id_match_still_works_alongside_the_file_match(monkeypatch):
    items = tasks(**{"DEV-X-02": {"id": "DEV-X-02", "status": "ready", "depends_on": ["TST-X-02"],
                                  "checklist": [{"verified_by": ["UT-200"]}]}})
    use(monkeypatch, items)
    assert excuse({NODE: "FAILED", "tests/elsewhere.test.ts::case UT-200": "FAILED"}) is True
