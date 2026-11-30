# ledger.py Dev Task検証の「担当範囲への絞り込み」の回帰テスト。
#
# テスト先行では後続Taskのテストが先にリポジトリへ入る。Dev Taskの検証が、担当外のTask向けの
# 期待された失敗で止まらず、かつ、それ以外の失敗（退行）は見逃さないことを確かめる。
import pathlib

from conftest import load_ledger, patch_ledger

ROOT = pathlib.Path(__file__).resolve().parents[2]
ledger = load_ledger(ROOT / "tools" / "ledger.py", "ledger_under_test")

THIS = {"id": "DEV-X-01", "status": "failed"}
OTHERS = [
    {"id": "DEV-X-02", "status": "blocked", "depends_on": ["TST-X-02"], "checklist": [{"verified_by": ["UT-200", "gate"]}]},
    {"id": "DEV-X-03", "status": "completed", "checklist": [{"verified_by": ["UT-300"]}]},
    {"id": "DEV-X-04", "status": "cancelled", "checklist": [{"verified_by": ["UT-400"]}]},
    {"id": "TST-X-02", "status": "completed", "objective": "既存の UT-050 を更新する",
     "checklist": [{"description": "UT-051 も", "verified_by": ["UT-500"]}]},
    THIS,
]


def use_others(monkeypatch):
    patch_ledger(monkeypatch, ledger, "_all_entities", lambda kind: OTHERS)


def test_awaiting_ids_only_from_unfinished_other_dev_tasks(monkeypatch):
    use_others(monkeypatch)
    assert ledger._awaiting_test_case_ids(THIS) == {"UT-200", "UT-050", "UT-051"}


def test_scoped_check_replaces_dot_target(monkeypatch):
    captured = {}

    class R:
        returncode, stdout = 0, ""

    # 検査のコマンドの起動（_run_tree。上限で子まで止めるため Popen を使う）を差し替える
    patch_ledger(monkeypatch, ledger, "_run_tree", lambda cmd, **kw: captured.setdefault("cmd", cmd) and R())
    ledger._run_check(ROOT, {"commands": {"lint": ["python", "-m", "ruff", "check", "."]}}, "lint", ["app/a.py"])
    assert captured["cmd"][-2:] == ["check", "app/a.py"] and "." not in captured["cmd"]


def test_failures_of_awaiting_test_cases_are_excused(monkeypatch):
    use_others(monkeypatch)
    st = {"t.py::test_a_UT_100": "PASSED", "t.py::test_b_UT_200": "FAILED"}
    ok, desc = ledger._excuse_awaiting_failures(THIS, False, "unit_test: exit=1", st)
    assert ok is True and "期待された失敗" in desc


def test_regression_in_completed_task_is_not_excused(monkeypatch):
    use_others(monkeypatch)
    st = {"t.py::test_b_UT_200": "FAILED", "t.py::test_c_UT_300": "FAILED"}
    ok, _ = ledger._excuse_awaiting_failures(THIS, False, "x", st)
    assert ok is False


def test_failure_without_test_case_id_or_collection_error_is_not_excused(monkeypatch):
    use_others(monkeypatch)
    for st in ({"t.py::test_plain": "FAILED"}, {"t.py": "ERROR"}):
        ok, _ = ledger._excuse_awaiting_failures(THIS, False, "x", st)
        assert ok is False


def test_no_junit_result_stays_failed(monkeypatch):
    use_others(monkeypatch)
    ok, _ = ledger._excuse_awaiting_failures(THIS, False, "x", {})
    assert ok is False


def test_scope_paths_keep_only_existing_paths_under_cwd(tmp_path, monkeypatch):
    patch_ledger(monkeypatch, ledger, "REPO_ROOT", tmp_path)
    (tmp_path / "be" / "app").mkdir(parents=True)
    (tmp_path / "be" / "app" / "a.py").write_text("")
    (tmp_path / "fe").mkdir()
    task = {"allowed_scope": ["be/app/a.py", "be/app/missing.py", "fe/x.ts", "be/app/*.py"]}
    assert ledger._task_scope_paths(task, tmp_path / "be") == ["app/a.py"]
    assert ledger._task_scope_paths({"allowed_scope": ["fe/x.ts"]}, tmp_path / "be") == []
