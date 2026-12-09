# ledger.py validate の差分検査の基準・lint/type_checkの対象範囲・import-planのlint警告の回帰テスト。
import pathlib

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
from conftest import load_ledger, patch_ledger  # noqa: E402

ledger = load_ledger(ROOT / "tools" / "ledger.py", "ledger_under_test")


def write_execution(dirpath, task_id, attempt, base):
    (dirpath / f"EXEC-{task_id}-{attempt:02d}.yaml").write_text(
        yaml.safe_dump({"execution_id": f"EXEC-{task_id}-{attempt:02d}", "task_id": task_id,
                        "attempt": attempt, "base_revision": base}),
        encoding="utf-8")


def use_exec_dir(monkeypatch, tmp_path):
    dirs = dict(ledger.ENTITY_DIRS)
    dirs["execution"] = tmp_path
    patch_ledger(monkeypatch, ledger, "ENTITY_DIRS", dirs)


def test_base_defaults_to_latest_execution(monkeypatch, tmp_path):
    use_exec_dir(monkeypatch, tmp_path)
    write_execution(tmp_path, "DEV-X-01", 1, "aaa111")
    write_execution(tmp_path, "DEV-X-01", 2, "bbb222")
    write_execution(tmp_path, "DEV-X-02", 1, "ccc333")
    base, how = ledger._resolve_validate_base("DEV-X-01", None)
    assert base == "bbb222" and "EXEC-DEV-X-01-02" in how


def test_explicit_base_wins(monkeypatch, tmp_path):
    use_exec_dir(monkeypatch, tmp_path)
    write_execution(tmp_path, "DEV-X-01", 1, "aaa111")
    assert ledger._resolve_validate_base("DEV-X-01", "zzz999")[0] == "zzz999"


def test_no_execution_means_whole_head(monkeypatch, tmp_path):
    use_exec_dir(monkeypatch, tmp_path)
    assert ledger._resolve_validate_base("DEV-X-01", None)[0] is None


def make_tree(tmp_path):
    (tmp_path / "be" / "app").mkdir(parents=True)
    (tmp_path / "be" / "app" / "a.py").write_text("")
    (tmp_path / "be" / "tests").mkdir()
    (tmp_path / "be" / "tests" / "test_a.py").write_text("")
    (tmp_path / "be" / "tests" / "test_b.py").write_text("")


def test_dev_task_scope_includes_paired_test_task_files(monkeypatch, tmp_path):
    patch_ledger(monkeypatch, ledger, "REPO_ROOT", tmp_path)
    make_tree(tmp_path)
    paired = {"id": "TST-X-01", "allowed_scope": ["be/tests/test_a.py"]}
    patch_ledger(monkeypatch, ledger, "load_entity", lambda kind, i: paired if i == "TST-X-01" else None)
    dev = {"id": "DEV-X-01", "allowed_scope": ["be/app/a.py"], "depends_on": ["DEV-X-00", "TST-X-01"]}
    assert ledger._task_scope_paths(dev, tmp_path / "be") == ["app/a.py", "tests/test_a.py"]


def test_test_task_scope_is_only_its_own_files(monkeypatch, tmp_path):
    patch_ledger(monkeypatch, ledger, "REPO_ROOT", tmp_path)
    make_tree(tmp_path)
    patch_ledger(monkeypatch, ledger, "load_entity", lambda kind, i: pytest_fail())
    tst = {"id": "TST-X-01", "allowed_scope": ["be/tests/test_a.py"], "depends_on": ["TST-X-00"]}
    assert ledger._task_scope_paths(tst, tmp_path / "be") == ["tests/test_a.py"]


def pytest_fail():
    raise AssertionError("Test Taskは依存先を読まない")


def test_test_tasks_without_lint_are_listed():
    tasks = [
        {"id": "TST-X-01", "completion_checks": ["test_collection"]},
        {"id": "TST-X-02", "completion_checks": ["test_collection", "lint"]},
        {"id": "DEV-X-01", "completion_checks": ["unit_test"]},
        {"id": "TST-X-03"},
    ]
    assert ledger._test_tasks_without_lint(tasks) == ["TST-X-01", "TST-X-03"]


def test_base_uses_fork_point_with_recorded_branch(monkeypatch, tmp_path):
    use_exec_dir(monkeypatch, tmp_path)
    (tmp_path / "EXEC-DEV-X-01-01.yaml").write_text(
        yaml.safe_dump({"execution_id": "EXEC-DEV-X-01-01", "attempt": 1,
                        "base_revision": "old0000", "base_branch": "main"}), encoding="utf-8")
    patch_ledger(monkeypatch, ledger, "_merge_base", lambda ref: "fork111" if ref == "main" else None)
    base, how = ledger._resolve_validate_base("DEV-X-01", None)
    assert base == "fork111" and "分岐点" in how


def test_base_falls_back_when_fork_point_unknown(monkeypatch, tmp_path):
    use_exec_dir(monkeypatch, tmp_path)
    (tmp_path / "EXEC-DEV-X-01-01.yaml").write_text(
        yaml.safe_dump({"execution_id": "EXEC-DEV-X-01-01", "attempt": 1,
                        "base_revision": "old0000", "base_branch": "gone"}), encoding="utf-8")
    patch_ledger(monkeypatch, ledger, "_merge_base", lambda ref: None)
    assert ledger._resolve_validate_base("DEV-X-01", None)[0] == "old0000"


def test_type_check_excludes_test_files_shared_with_later_tasks(monkeypatch, tmp_path):
    patch_ledger(monkeypatch, ledger, "REPO_ROOT", tmp_path)
    make_tree(tmp_path)
    tasks = {
        "TST-X-01": {"id": "TST-X-01", "allowed_scope": ["be/tests/test_a.py", "be/tests/test_b.py"]},
        "TST-X-02": {"id": "TST-X-02", "allowed_scope": ["be/tests/test_b.py"]},
        "DEV-X-02": {"id": "DEV-X-02", "status": "blocked", "depends_on": ["TST-X-02"]},
        "DEV-X-03": {"id": "DEV-X-03", "status": "completed", "depends_on": ["TST-X-01"]},
    }
    patch_ledger(monkeypatch, ledger, "load_entity", lambda kind, i: tasks.get(i))
    patch_ledger(monkeypatch, ledger, "_all_entities", lambda kind: list(tasks.values()))
    dev = {"id": "DEV-X-01", "allowed_scope": ["be/app/a.py"], "depends_on": ["TST-X-01"]}
    cwd = tmp_path / "be"
    # test_b.py は未完了のDEV-X-02の対のTest Taskも変更する → type_checkでは除く。lintでは除かない
    assert ledger._task_scope_paths(dev, cwd, "type_check") == ["app/a.py", "tests/test_a.py"]
    assert ledger._task_scope_paths(dev, cwd, "lint") == ["app/a.py", "tests/test_a.py", "tests/test_b.py"]
    # 後続が完了していれば除かない
    tasks["DEV-X-02"]["status"] = "completed"
    assert ledger._task_scope_paths(dev, cwd, "type_check") == ["app/a.py", "tests/test_a.py", "tests/test_b.py"]


def test_scope_suffix_filter_drops_non_source_files(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "a.py").write_text("")
    (tmp_path / ".env.example").write_text("")
    paths = ["app/a.py", ".env.example", "app"]
    assert ledger._filter_scope_suffixes(paths, tmp_path, [".py"]) == ["app/a.py", "app"]
    assert ledger._filter_scope_suffixes(paths, tmp_path, None) == paths
    assert ledger._filter_scope_suffixes(paths, tmp_path, []) == paths


# --- 変更範囲検査（_check_git_scope）：Bash経由の`ledger/`への書込みを事後に検出するか ---
# Hook はシェルの書き込みも止める（PRT-01・SCW-*）が、Hook が書き込みと読めない形（shutil.copy・os.rename・テストの実行が書くもの等）は残る。
# この検査は、コミット済みの差分（<基準>..HEAD）と、コミットしていない変更（台帳を除く）を見る。
# ledger/以外の範囲外の検出は、allowed_scopeが非空のTaskに限る。

def git_repo(tmp_path):
    import subprocess

    def git(*args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                       cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "x.py").write_text("")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp_path, check=True,
                          capture_output=True, encoding="utf-8").stdout.strip()
    return git, base


def commit_ledger_write(tmp_path, git):
    """Bashのリダイレクト（echo x > ledger/tasks/other.yaml）に相当する書込みを、実装の変更と一緒にコミットする。"""
    (tmp_path / "ledger" / "tasks").mkdir(parents=True)
    (tmp_path / "ledger" / "tasks" / "other.yaml").write_text("x: 1\n")
    (tmp_path / "src" / "x.py").write_text("print(1)\n")
    git("add", "-A")
    git("commit", "-q", "-m", "impl")


def test_committed_ledger_write_is_a_scope_violation_when_allowed_scope_is_set(monkeypatch, tmp_path):
    patch_ledger(monkeypatch, ledger, "REPO_ROOT", tmp_path)
    git, base = git_repo(tmp_path)
    commit_ledger_write(tmp_path, git)
    task = {"id": "DEV-X-01", "allowed_scope": ["src/x.py"], "protected_paths": []}
    ok, detail = ledger._check_git_scope(task, base)
    assert ok is False
    assert any("allowed_scope外への変更: ledger/tasks/other.yaml" in d for d in detail)


def test_empty_allowed_scope_still_detects_ledger_write(monkeypatch, tmp_path):
    """allowed_scopeが空のTaskでも、ledger/への書込み（Workerが台帳を一緒にコミットした）は範囲外として検出する。
    以前は既知の隙間だった（範囲外の判定をallowed_scopeが空のときに行わなかった）。ledger/以外の範囲外の検出は、今も空では行わない。"""
    patch_ledger(monkeypatch, ledger, "REPO_ROOT", tmp_path)
    git, base = git_repo(tmp_path)
    commit_ledger_write(tmp_path, git)
    task = {"id": "DEV-X-01", "allowed_scope": [], "protected_paths": []}
    ok, detail = ledger._check_git_scope(task, base)
    assert ok is False
    assert any(d.startswith("allowed_scope外への変更: ledger/tasks/other.yaml（Worker が台帳をコミットしました") for d in detail)


# --- 日本語のパス：git の既定（core.quotepath=true）では、差分のパスが "docs/\350..." の形にエスケープされて出る ---
# 端末のグローバル設定に左右されないよう、一時リポジトリで quotepath を true にしてから確かめる。

def commit_japanese_file(tmp_path, git):
    git("config", "core.quotepath", "true")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "設計書.md").write_text("x\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "doc")


def test_japanese_path_in_allowed_scope_passes_with_quotepath_true(monkeypatch, tmp_path):
    patch_ledger(monkeypatch, ledger, "REPO_ROOT", tmp_path)
    git, base = git_repo(tmp_path)
    commit_japanese_file(tmp_path, git)
    task = {"id": "DEV-X-01", "allowed_scope": ["docs/設計書.md"], "protected_paths": []}
    ok, detail = ledger._check_git_scope(task, base)
    assert ok is True, detail


def test_japanese_protected_path_is_reported_as_protected_with_quotepath_true(monkeypatch, tmp_path):
    patch_ledger(monkeypatch, ledger, "REPO_ROOT", tmp_path)
    git, base = git_repo(tmp_path)
    commit_japanese_file(tmp_path, git)
    task = {"id": "DEV-X-01", "allowed_scope": ["src/x.py"], "protected_paths": ["docs/*.md"]}
    ok, detail = ledger._check_git_scope(task, base)
    assert ok is False
    assert any("protected_pathsへの変更: docs/設計書.md" in d for d in detail), detail


def test_git_failure_stops_the_scope_check(monkeypatch, tmp_path):
    patch_ledger(monkeypatch, ledger, "REPO_ROOT", tmp_path)
    git_repo(tmp_path)
    task = {"id": "DEV-X-01", "allowed_scope": ["src/x.py"], "protected_paths": []}
    ok, detail = ledger._check_git_scope(task, "0123456789abcdef0123456789abcdef01234567")
    assert ok is False and "git diffの実行に失敗しました" in detail[0]


def test_uncommitted_ledger_write_is_not_in_the_diff(monkeypatch, tmp_path):
    """台帳（ledger/）のコミット前の変更は、差分（<基準>..HEAD）にも、コミットしていない変更の検査にも出ない（run・validate が書くため）。"""
    patch_ledger(monkeypatch, ledger, "REPO_ROOT", tmp_path)
    git, base = git_repo(tmp_path)
    (tmp_path / "ledger").mkdir()
    (tmp_path / "ledger" / "other.yaml").write_text("x: 1\n")
    task = {"id": "DEV-X-01", "allowed_scope": ["src/x.py"], "protected_paths": []}
    ok, detail = ledger._check_git_scope(task, base)
    assert ok is False and detail == ["変更ファイルがありません（実装が行われていない可能性）"]


# --- コミットしていない変更（BL-08）：差分の検査はコミットだけを見るため、Worker が残した変更は、範囲の中でも外でも不合格にする ---

def commit_in_scope_change(tmp_path, git):
    (tmp_path / "src" / "x.py").write_text("print(1)\n")
    git("add", "src/x.py")
    git("commit", "-q", "-m", "impl")


SCOPE_TASK = {"id": "DEV-X-01", "allowed_scope": ["src/**"], "protected_paths": []}


def test_committed_change_with_a_clean_tree_passes(monkeypatch, tmp_path):
    patch_ledger(monkeypatch, ledger, "REPO_ROOT", tmp_path)
    git, base = git_repo(tmp_path)
    commit_in_scope_change(tmp_path, git)
    ok, detail = ledger._check_git_scope(SCOPE_TASK, base)
    assert ok is True, detail


def test_uncommitted_change_inside_the_scope_fails(monkeypatch, tmp_path):
    patch_ledger(monkeypatch, ledger, "REPO_ROOT", tmp_path)
    git, base = git_repo(tmp_path)
    commit_in_scope_change(tmp_path, git)
    (tmp_path / "src" / "x.py").write_text("print(2)\n")          # 追跡中のファイルの、コミットしていない変更
    ok, detail = ledger._check_git_scope(SCOPE_TASK, base)
    assert ok is False
    assert [d for d in detail if d.startswith("コミットしていない変更: ")] == ["コミットしていない変更: src/x.py"]


def test_staged_but_uncommitted_change_fails(monkeypatch, tmp_path):
    patch_ledger(monkeypatch, ledger, "REPO_ROOT", tmp_path)
    git, base = git_repo(tmp_path)
    commit_in_scope_change(tmp_path, git)
    (tmp_path / "src" / "x.py").write_text("print(3)\n")
    git("add", "src/x.py")
    ok, detail = ledger._check_git_scope(SCOPE_TASK, base)
    assert ok is False and "コミットしていない変更: src/x.py" in detail


def test_untracked_file_outside_the_scope_fails_and_ledger_is_excluded(monkeypatch, tmp_path):
    patch_ledger(monkeypatch, ledger, "REPO_ROOT", tmp_path)
    git, base = git_repo(tmp_path)
    commit_in_scope_change(tmp_path, git)
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "out.txt").write_text("x\n")               # 範囲の外の追跡外のファイル
    (tmp_path / "ledger").mkdir()
    (tmp_path / "ledger" / "t.yaml").write_text("x: 1\n")            # 台帳は除く
    ok, detail = ledger._check_git_scope(SCOPE_TASK, base)
    assert ok is False
    assert [d for d in detail if d.startswith("コミットしていない変更: ")] == ["コミットしていない変更: other/out.txt"]
    assert any("名指しでコミット" in d for d in detail)


def test_ignored_files_are_not_uncommitted_changes(monkeypatch, tmp_path):
    patch_ledger(monkeypatch, ledger, "REPO_ROOT", tmp_path)
    git, base = git_repo(tmp_path)
    (tmp_path / ".gitignore").write_text("runs/\n__pycache__/\n")
    git("add", ".gitignore")
    commit_in_scope_change(tmp_path, git)
    (tmp_path / "runs" / "reports").mkdir(parents=True)
    (tmp_path / "runs" / "reports" / "DEV-X-01.yaml").write_text("x: 1\n")   # 完了報告（git の管理外）
    (tmp_path / "src" / "__pycache__").mkdir()
    (tmp_path / "src" / "__pycache__" / "x.pyc").write_bytes(b"\0")
    ok, detail = ledger._check_git_scope({**SCOPE_TASK, "allowed_scope": ["src/**", ".gitignore"]}, base)
    assert ok is True, detail


def test_uncommitted_change_is_reported_even_without_committed_changes(monkeypatch, tmp_path):
    patch_ledger(monkeypatch, ledger, "REPO_ROOT", tmp_path)
    git, base = git_repo(tmp_path)
    (tmp_path / "src" / "x.py").write_text("print(1)\n")            # 実装したが、コミットしていない
    ok, detail = ledger._check_git_scope(SCOPE_TASK, base)
    assert ok is False
    assert detail[0].startswith("変更ファイルがありません") and "コミットしていない変更: src/x.py" in detail


def test_git_failure_in_the_uncommitted_check_fails_the_scope_check(monkeypatch, tmp_path):
    patch_ledger(monkeypatch, ledger, "REPO_ROOT", tmp_path)
    git, base = git_repo(tmp_path)
    commit_in_scope_change(tmp_path, git)
    real = ledger._git_path_list

    def failing_ls_files(*args):
        return (None, "fatal: 読めない") if args[0] == "ls-files" else real(*args)
    patch_ledger(monkeypatch, ledger, "_git_path_list", failing_ls_files)
    ok, detail = ledger._check_git_scope(SCOPE_TASK, base)
    assert ok is False and detail == ["コミットしていない変更を確かめられません（git の実行に失敗しました: fatal: 読めない）"]
