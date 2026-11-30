# Workerからテストを隠す作業の区切り②（1）：実行中だけ、主の作業ツリーからテストの置き場所を外す（方式C）。
#
# - 外す：project_scope.yamlのtest_code_paths、ledger_rules.yamlのblind_worker.hidden_paths（Test Case・Test Taskの台帳・単体テスト仕様書）。
#   gitのsparse-checkoutを使う（追跡されているものだけが外れる。管理外の.venv・node_modulesは残る）。外した状態でWorkerがコミットしても、
#   テストは削除としてコミットされない。外したディレクトリの中の追跡外のファイルは残る（.pycにテストの内容が残る）ため、
#   外す前に、__pycache__だけを消し、他の追跡外のファイルがあれば外さずに止める。
# - 戻す：Workerが成功・失敗・中断のどれで終わっても戻す。中断で外れたままになったら、次のledger.pyのコマンドが検出して戻す
#   （実行中の別のプロセスが外しているときは、戻さない）。
# - 版3のFeatureのDev Taskだけ。依頼文からTest Caseの節とprotected_pathsを外し、契約を足す。版2は、今までどおり。
# 実際のgitで確かめる（実験で確かめた動作：tmp_pathの中のリポジトリ）。
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import yaml
from conftest import FAKE_POPEN

REAL_ROOT = Path(__file__).resolve().parents[2]

DRIVER = FAKE_POPEN + textwrap.dedent('''
    import importlib.util, json, os, subprocess, sys
    from pathlib import Path
    root = Path(sys.argv[1])
    spec = importlib.util.spec_from_file_location("ledger_driver", root / "tools" / "ledger.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    real_run = subprocess.run

    def fake_run(cmd, **kw):
        if cmd and cmd[0] == "claude":
            cwd = Path(kw["cwd"])
            work_dir = (kw.get("env") or {}).get("LEDGER_WORK_DIR")
            log = {"blind_env": (kw.get("env") or {}).get("LEDGER_BLIND_WORKER"),
                   "work_dir": work_dir, "work_dir_exists": bool(work_dir) and Path(work_dir).is_dir(),
                   "exec_env": (kw.get("env") or {}).get("LEDGER_EXEC_ID"),
                   "tests_visible": (cwd / "src/backend/tests/test_a.py").exists(),
                   "cases_visible": (cwd / "ledger/test_cases/UT-100.yaml").exists(),
                   "spec_visible": (cwd / "docs/06_Testing/spec.md").exists(),
                   "product_visible": (cwd / "src/backend/app/a.py").exists(),
                   "marker": real_run(["git", "config", "--get", "ledger.blindworker"], cwd=cwd, capture_output=True, text=True).stdout.strip(),
                   "run_marker": real_run(["git", "config", "--get", "ledger.runmarker"], cwd=cwd, capture_output=True, text=True).stdout.strip(),
                   "prompt": kw.get("input", "")}
            Path(os.environ["FAKE_LOG"]).write_text(json.dumps(log, ensure_ascii=False), encoding="utf-8")
            if os.environ.get("FAKE_RAISE") == "KeyboardInterrupt":
                raise KeyboardInterrupt                # 端末の Ctrl+C で、待っている間に止められた
            if os.environ.get("FAKE_RAISE"):
                raise RuntimeError("boom")
            if "FAKE_STDOUT" in os.environ:          # claude -p の出力を、そのまま差し替える（壊れた出力の扱いを確かめる）
                return subprocess.CompletedProcess(cmd, 0, stdout=os.environ["FAKE_STDOUT"], stderr="")
            (cwd / "runs" / "reports").mkdir(parents=True, exist_ok=True)
            # FAKE_REPORT：完了報告の中身を差し替える（形の誤りがある報告を、runの直後にどう扱うかを確かめる）
            report = os.environ.get("FAKE_REPORT", "task_id: DEV-100-01\\nstatus: completed\\nchecklist_results: []\\n")
            (cwd / "runs" / "reports" / "DEV-100-01.yaml").write_text(report, encoding="utf-8")
            result = {"is_error": False, "result": "done", "total_cost_usd": 0.1, "num_turns": 3, "session_id": "s-1"}
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(result), stderr="")
        return real_run(cmd, **kw)

    subprocess.run = fake_run
    install_fake_popen(fake_run)
    if os.environ.get("FAKE_BUILD_RAISE"):     # running にした直後（依頼文の組み立て）で止まる
        import ledgerlib.agents.runner as runner
        def broken_build(*a, **k):
            raise ValueError("broken prompt")
        runner._build_context_pack = broken_build
    sys.argv = ["ledger.py"] + sys.argv[2:]
    mod.main()
''')


def git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=root, capture_output=True,
                          encoding="utf-8", errors="replace")


def write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def write_yaml(root: Path, rel: str, data: dict) -> None:
    write(root, rel, yaml.safe_dump(data, allow_unicode=True, sort_keys=False))


def seed(root: Path, version: int) -> None:
    write_yaml(root, "ledger/features/FUNC-100.yaml", {
        "feature_id": "FUNC-100", "title": "t", "status": "executing", "plan_version": 1, "process_version": version,
        "source_requirements": ["REQ-001"], "functional_units": ["FU-100-01"]})
    write_yaml(root, "ledger/functional_units/FU-100-01.yaml", {
        "id": "FU-100-01", "feature_id": "FUNC-100", "name": "貸出", "source_decisions": ["DEC-001"], "conditions": ["当日を基準にする"]})
    write_yaml(root, "ledger/test_cases/UT-100.yaml", {
        "id": "UT-100", "functional_unit_id": "FU-100-01", "viewpoint": "時間", "applicability": "applicable", "risk_level": "high",
        "condition": "システム日時を日付の境目に固定する", "expected_result": "当日の日付が出る", "test_level": "unit", "decision_refs": ["DEC-001"]})
    write_yaml(root, "ledger/tasks/TST-100-01.yaml", {
        "id": "TST-100-01", "feature_id": "FUNC-100", "title": "テスト", "objective": "テスト", "status": "completed", "execution_mode": "headless",
        "test_mode": "test_first", "functional_units": ["FU-100-01"], "allowed_scope": ["src/backend/tests/test_a.py"],
        "checklist": [{"id": "TST-100-01-C01", "description": "UT-100を実装前に失敗させる", "required": True, "verified_by": ["UT-100"]}]})
    write_yaml(root, "ledger/tasks/DEV-100-01.yaml", {
        "id": "DEV-100-01", "feature_id": "FUNC-100", "title": "実装", "objective": "当日の判定", "status": "ready", "execution_mode": "headless",
        "component": "backend", "functional_units": ["FU-100-01"], "depends_on": ["TST-100-01"], "allowed_scope": ["src/backend/app/a.py"],
        "protected_paths": ["src/backend/tests/test_a.py"], "completion_checks": [],
        "interface_contract": [{"kind": "function", "path": "src/backend/app/a.py", "name": "today_in_japan", "signature": "() -> date", "basis": "処理詳細設計 API-100"}],
        "checklist": [{"id": "DEV-100-01-C01", "description": "当日を日本時間で返す", "required": True, "verified_by": ["UT-100"]}]})
    write(root, "src/backend/app/a.py", "def today_in_japan():\n    return None\n")
    write(root, "src/backend/tests/test_a.py", "def test_x_UT_100():\n    assert True\n")
    write(root, "docs/06_Testing/spec.md", "# 単体テスト仕様書\n")


@pytest.fixture()
def repo(tmp_path):
    root = tmp_path
    (root / "tools").mkdir()
    from conftest import copy_agents, copy_tools

    copy_tools(root / "tools")
    copy_agents(root, "dev-worker")
    (root / "driver.py").write_text(DRIVER, encoding="utf-8")
    write_yaml(root, "project_scope.yaml", {
        "product_code_paths": ["src/backend/app/**"], "test_code_paths": ["src/backend/tests/**"],
        "test_runner": {"default_component": "backend", "components": {"backend": {"cwd": "src/backend", "commands": {}}}}})
    write(root, ".gitignore", "runs/\n__pycache__/\n.venv/\nnode_modules/\ndriver.py\nprompts.log\n")
    git(root, "init", "-q", "-b", "main")
    r = subprocess.run([sys.executable, str(root / "tools" / "ledger.py"), "init"], cwd=root, capture_output=True)
    assert r.returncode == 0
    seed(root, 3)
    write(root, "docs/01_Management/01_ScheduleProgress/未決事項・意思決定管理表.md",
          "# 未決事項・意思決定管理表\n\n## 意思決定\n\n| ID | 決定内容 | 理由 | 決定日 | 決定者 | 承認区分 | 最終判断者の承認 | 関連項目 |\n|---|---|---|---|---|---|---|---|\n"
          "| DEC-001 | 当日は日本時間で判定する | 設計 | 2026-10-01 | STK-004 | 個別承認 | 承認済み（2026-10-01・STK-004） | API-100 |\n\n## 未決事項\n\n| ID | 内容 | 担当 | 期限 | 状態 | 関連項目 |\n|---|---|---|---|---|---|\n")
    git(root, "add", "-A")
    assert git(root, "commit", "-q", "-m", "base").returncode == 0
    return root


def load(root: Path):
    from conftest import load_ledger

    return load_ledger(root / "tools" / "ledger.py", f"ledger_tmp_{abs(hash(str(root)))}")


def exists(root: Path, rel: str) -> bool:
    return (root / rel).exists()


HIDDEN = ["src/backend/tests/test_a.py", "ledger/test_cases/UT-100.yaml", "ledger/tasks/TST-100-01.yaml", "docs/06_Testing/spec.md"]
VISIBLE = ["src/backend/app/a.py", "ledger/tasks/DEV-100-01.yaml", "ledger/features/FUNC-100.yaml", "ledger/functional_units/FU-100-01.yaml", "project_scope.yaml"]


# ---------- 外す・戻す ----------

def test_the_rules_list_the_hidden_paths():
    rules = yaml.safe_load((REAL_ROOT / "tools" / "ledger_rules.yaml").read_text(encoding="utf-8"))
    assert {"ledger/test_cases/", "ledger/tasks/TST-*", "docs/06_Testing/"} <= set(rules["blind_worker"]["hidden_paths"])


def test_hiding_removes_the_tests_the_cases_and_the_spec_but_keeps_everything_else(repo):
    mod = load(repo)
    write(repo, "src/backend/.venv/Lib/marker.txt", "v")          # 管理外（.venv・node_modulesの代役）
    mod._hide_tests("DEV-100-01")
    for rel in HIDDEN:
        assert not exists(repo, rel), rel
    for rel in VISIBLE:
        assert exists(repo, rel), rel
    assert (repo / "src/backend/.venv/Lib/marker.txt").read_text(encoding="utf-8") == "v"
    assert git(repo, "config", "--get", "ledger.blindworker").stdout.strip().startswith("DEV-100-01:")
    mod._unhide_tests()


def test_a_commit_made_while_hidden_does_not_delete_the_tests(repo):
    mod = load(repo)
    base = git(repo, "rev-parse", "HEAD").stdout.strip()
    mod._hide_tests("DEV-100-01")
    write(repo, "src/backend/app/a.py", "def today_in_japan():\n    return 1\n")
    assert git(repo, "add", "-A").returncode == 0
    assert git(repo, "commit", "-q", "-m", "DEV-100-01: worker").returncode == 0
    changed = git(repo, "diff", "--name-status", f"{base}..HEAD").stdout.split()
    assert changed == ["M", "src/backend/app/a.py"]
    mod._unhide_tests()
    for rel in HIDDEN:
        assert exists(repo, rel), rel


def test_unhiding_restores_everything_and_leaves_the_tree_clean(repo):
    mod = load(repo)
    write(repo, "src/frontend/node_modules/x/marker.txt", "n")
    mod._hide_tests("DEV-100-01")
    mod._unhide_tests()
    for rel in HIDDEN + VISIBLE:
        assert exists(repo, rel), rel
    assert git(repo, "status", "--porcelain").stdout.strip() == ""
    assert git(repo, "config", "--get", "ledger.blindworker").stdout.strip() == ""
    assert git(repo, "config", "--get", "core.sparseCheckout").stdout.strip() in ("", "false")
    assert (repo / "src/frontend/node_modules/x/marker.txt").exists()


def test_pycache_in_a_hidden_directory_is_removed_before_hiding(repo):
    mod = load(repo)
    write(repo, "src/backend/tests/__pycache__/test_a.cpython-312.pyc", "bytecode")    # .pycには、テストの内容が残る
    mod._hide_tests("DEV-100-01")
    assert not exists(repo, "src/backend/tests"), "外したディレクトリに、追跡外のファイルが残っている"
    mod._unhide_tests()


def test_an_untracked_file_inside_a_hidden_directory_stops_the_hiding(repo):
    mod = load(repo)
    write(repo, "src/backend/tests/scratch_notes.txt", "メモ")
    with pytest.raises(mod.BlindWorkerError) as error:
        mod._hide_tests("DEV-100-01")
    assert "scratch_notes.txt" in str(error.value)
    assert exists(repo, "src/backend/tests/test_a.py")              # 何も外れていない
    assert git(repo, "config", "--get", "ledger.blindworker").stdout.strip() == ""


def test_hiding_twice_is_refused(repo):
    mod = load(repo)
    mod._hide_tests("DEV-100-01")
    with pytest.raises(mod.BlindWorkerError):
        mod._hide_tests("DEV-100-01")
    mod._unhide_tests()


# ---------- 実験（本物のWorker）で見つかった不具合 ----------

def test_tracked_files_with_japanese_names_are_listed_unquoted_and_hiding_and_restoring_work(repo):
    # git ls-filesは、日本語のファイル名を"\345\215\230..."のようにエスケープして出す。そのまま使うと、「戻っていない」と誤って判定した
    # （隠した確認も、常に「外れている」と誤って通る）。-z（区切りがNUL）で読む
    write(repo, "docs/06_Testing/01_Unit/単体テスト仕様書_FUNC-100.md", "# 仕様書\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "jp")
    mod = load(repo)
    assert "docs/06_Testing/01_Unit/単体テスト仕様書_FUNC-100.md" in mod._tracked_files(mod._hidden_patterns())
    mod._hide_tests("DEV-100-01")
    assert not exists(repo, "docs/06_Testing/01_Unit/単体テスト仕様書_FUNC-100.md")
    mod._unhide_tests()                                             # 例外にならない
    assert exists(repo, "docs/06_Testing/01_Unit/単体テスト仕様書_FUNC-100.md")


def test_the_guard_message_goes_to_stderr_so_a_silent_command_stays_silent(repo):
    mark_hidden_by(repo, 2_000_000_000)
    write(repo, "project_scope.yaml", yaml.safe_dump({"test_runner": {"components": {"backend": {"cwd": "src/backend", "code_checks_waiver": "テスト"}}}}))
    result = subprocess.run([sys.executable, str(repo / "tools" / "ledger.py"), "check-adapters", "--brief"], cwd=repo, capture_output=True,
                            encoding="utf-8", errors="replace")
    assert result.returncode == 0 and result.stdout.strip() == ""        # --brief は、問題が無ければ、何も出さない
    assert "戻しました" in result.stderr


def test_the_guard_can_be_skipped_for_calls_made_by_the_hook(repo):
    mark_hidden_by(repo, 2_000_000_000)
    import os as _os
    subprocess.run([sys.executable, str(repo / "tools" / "ledger.py"), "show", "task", "DEV-100-01"], cwd=repo, capture_output=True,
                   env={**_os.environ, "LEDGER_NO_BLIND_GUARD": "1"})
    assert not exists(repo, HIDDEN[0])                                   # 戻していない（Workerのセッションの開始時のHookが、実行中のテストを戻さないため）


def test_a_process_that_cannot_be_checked_is_treated_as_alive(repo, monkeypatch):
    mod = load(repo)
    monkeypatch.setattr(os, "name", "nt")
    def broken(*a, **k):
        raise OSError("tasklistが動かない")
    monkeypatch.setattr(subprocess, "run", broken)
    assert mod._pid_alive(12345) is True                                 # 判定できないときに「止まっている」とみなして戻すと、実行中のWorkerにテストが見える


# ---------- 外れたままの検出（中断のあと） ----------

def mark_hidden_by(repo: Path, pid: int) -> None:
    mod = load(repo)
    mod._hide_tests("DEV-100-01")
    git(repo, "config", "--local", "ledger.blindworker", f"DEV-100-01:{pid}")


def test_the_guard_restores_tests_left_hidden_by_a_dead_process(repo):
    mark_hidden_by(repo, 2_000_000_000)                             # 存在しないプロセス
    message = load(repo)._blind_guard()
    assert message and "戻しました" in message
    for rel in HIDDEN:
        assert exists(repo, rel), rel
    assert git(repo, "config", "--get", "ledger.blindworker").stdout.strip() == ""


def test_the_guard_leaves_tests_hidden_by_a_running_process(repo):
    mark_hidden_by(repo, os.getpid())                               # 実行中のプロセス（このテスト自身）
    message = load(repo)._blind_guard()
    assert message and "実行中" in message
    assert not exists(repo, HIDDEN[0])
    load(repo)._unhide_tests()


def test_the_guard_does_nothing_when_nothing_is_hidden(repo):
    assert load(repo)._blind_guard() is None


def test_every_command_runs_the_guard(repo):
    mark_hidden_by(repo, 2_000_000_000)
    result = subprocess.run([sys.executable, str(repo / "tools" / "ledger.py"), "show", "task", "DEV-100-01"], cwd=repo,
                            capture_output=True, encoding="utf-8", errors="replace")
    assert result.returncode == 0 and "戻しました" in result.stdout + result.stderr
    assert exists(repo, HIDDEN[0])


# ---------- run への組み込み ----------

def run_fake(root: Path, task: str = "DEV-100-01", **env) -> subprocess.CompletedProcess:
    full = dict(os.environ, FAKE_LOG=str(root / "fake.json"), **env)
    return subprocess.run([sys.executable, str(root / "driver.py"), str(root), "run", task], cwd=root, capture_output=True,
                          encoding="utf-8", errors="replace", env=full)


def fake_log(root: Path) -> dict:
    return json.loads((root / "fake.json").read_text(encoding="utf-8"))


def test_run_hides_the_tests_while_the_blind_worker_runs_and_restores_them_after(repo):
    result = run_fake(repo)
    log = fake_log(repo)
    assert log["blind_env"] == "1"
    assert not log["tests_visible"] and not log["cases_visible"] and not log["spec_visible"]
    assert log["product_visible"] and log["marker"].startswith("DEV-100-01:")
    for rel in HIDDEN:
        assert exists(repo, rel), (rel, result.stdout, result.stderr)
    assert git(repo, "config", "--get", "ledger.blindworker").stdout.strip() == ""


def test_run_checks_the_report_shape_right_after_the_worker_and_warns_before_validate(repo):
    # 完了報告に、Schemaに無い項目（problems の classification）がある。validate（長い実行）の前に、runが知らせる。
    # 知らせるだけで、runの結果（Taskの状態・終了コード）は変えない（検査の誤りで、実装を不合格にしない）
    bad = ("task_id: DEV-100-01\nstatus: completed\nchecklist_results: []\n"
           "problems:\n- type: risk\n  description: x\n  classification: none\n")
    result = run_fake(repo, FAKE_REPORT=bad)
    assert result.returncode == 0, result.stderr
    out = result.stdout + result.stderr
    assert "形に合っていません" in out and "classification" in out and "check-report" in out
    task = yaml.safe_load((repo / "ledger" / "tasks" / "DEV-100-01.yaml").read_text(encoding="utf-8"))
    assert task["status"] == "verification"


def test_run_does_not_warn_when_the_report_shape_is_valid(repo):
    result = run_fake(repo)
    assert result.returncode == 0, result.stderr
    assert "形に合っていません" not in result.stdout + result.stderr
    assert "次は次のコマンドで検証してください" in result.stdout


def test_run_restores_the_tests_even_if_the_worker_crashes(repo):
    run_fake(repo, FAKE_RAISE="1")
    for rel in HIDDEN:
        assert exists(repo, rel), rel
    assert git(repo, "config", "--get", "ledger.blindworker").stdout.strip() == ""


@pytest.mark.parametrize("env, reason", [
    ({"FAKE_RAISE": "KeyboardInterrupt"}, "中断（Ctrl+C）"),
    ({"FAKE_RAISE": "1"}, "ledger.py の例外（RuntimeError）"),
    ({"FAKE_BUILD_RAISE": "1"}, "ledger.py の例外（ValueError）"),
])
def test_an_interrupted_run_is_written_back_without_using_an_attempt(repo, env, reason):
    # running にした後、どこで止まっても running のまま残さない。実行記録は failed・試行に数えない（Workerの誤りではない）、
    # Taskは ready（もう一度 run できる）。外したテストは戻る
    result = run_fake(repo, **env)
    assert result.returncode != 0
    assert "ready に戻しました" in result.stderr, result.stderr
    execution = yaml.safe_load((repo / "ledger" / "executions" / "EXEC-DEV-100-01-01.yaml").read_text(encoding="utf-8"))
    assert execution["status"] == "failed" and execution["finished_at"]
    assert execution["excluded_from_attempts"] is True and execution["excluded_reason"] == reason
    assert yaml.safe_load((repo / "ledger" / "tasks" / "DEV-100-01.yaml").read_text(encoding="utf-8"))["status"] == "ready"
    for rel in HIDDEN:
        assert exists(repo, rel), rel


@pytest.mark.parametrize("stdout", ["null", "[]", "not json"])
def test_run_records_a_failure_when_the_output_is_not_a_json_object(repo, stdout):
    # 出力がJSONの辞書でないとき、Traceback で止まって Task・実行記録を running のまま残さず、失敗として記録する
    result = run_fake(repo, FAKE_STDOUT=stdout)
    assert result.returncode == 1 and "Traceback" not in result.stderr, result.stderr
    assert "JSONとして解釈できませんでした" in result.stderr
    status = lambda rel: yaml.safe_load((repo / "ledger" / rel).read_text(encoding="utf-8"))["status"]  # noqa: E731
    assert status("tasks/DEV-100-01.yaml") == "failed"
    assert status("executions/EXEC-DEV-100-01-01.yaml") == "failed"
    for rel in HIDDEN:
        assert exists(repo, rel), rel


def test_run_stops_a_hung_worker_at_the_timeout_and_counts_the_attempt(repo):
    # 固まったWorker（claude の代わりに、子を起動して固まる本物のプロセス）を、時間の上限で子まで止める。
    # Taskは failed（試行に数える）、実行記録の terminal_reason は timeout。外したテストは戻る
    rules_path = repo / "tools" / "ledger_rules.yaml"
    rules = yaml.safe_load(rules_path.read_text(encoding="utf-8"))
    rules["headless_execution"]["timeout_sec"] = 5
    rules_path.write_text(yaml.safe_dump(rules, allow_unicode=True, sort_keys=False), encoding="utf-8")
    git(repo, "commit", "-q", "-am", "short timeout")
    pid_file = repo.parent / f"{repo.name}-child.pid"

    result = run_fake(repo, FAKE_CLAUDE_HANG=str(pid_file))

    assert result.returncode == 1 and "時間の上限" in result.stderr, result.stderr
    child = int(pid_file.read_text(encoding="utf-8"))
    if sys.platform == "win32":
        alive = str(child) in subprocess.run(["tasklist", "/FI", f"PID eq {child}", "/NH"], capture_output=True,
                                             encoding="utf-8", errors="replace").stdout
    else:
        alive = subprocess.run(["kill", "-0", str(child)], capture_output=True).returncode == 0
    assert not alive, f"子のプロセス（pid {child}）が、時間切れの後も動いています"
    execution = yaml.safe_load((repo / "ledger" / "executions" / "EXEC-DEV-100-01-01.yaml").read_text(encoding="utf-8"))
    assert execution["status"] == "failed" and execution["terminal_reason"] == "timeout"
    assert not execution.get("excluded_from_attempts")
    assert yaml.safe_load((repo / "ledger" / "tasks" / "DEV-100-01.yaml").read_text(encoding="utf-8"))["status"] == "failed"
    for rel in HIDDEN:
        assert exists(repo, rel), rel


def test_run_does_not_start_the_worker_when_hiding_fails(repo):
    write(repo, "src/backend/tests/scratch_notes.txt", "メモ")
    git(repo, "add", "-A")                                           # 追跡されていないと外せない。コミットして、作業ツリーをきれいにする
    # 追跡外のファイルが残った状態を作る（.gitignoreに入れて、作業ツリーはきれいに見せる）
    git(repo, "reset", "-q")
    with (repo / ".gitignore").open("a", encoding="utf-8") as f:
        f.write("src/backend/tests/scratch_notes.txt\n")
    git(repo, "add", ".gitignore")
    git(repo, "commit", "-q", "-m", "ignore scratch")
    result = run_fake(repo)
    assert result.returncode == 1 and "scratch_notes.txt" in result.stdout + result.stderr
    assert not (repo / "fake.json").exists()                        # Workerを起動していない
    assert exists(repo, HIDDEN[0])


def test_run_does_not_hide_anything_for_a_version_two_feature(repo):
    feature = yaml.safe_load((repo / "ledger/features/FUNC-100.yaml").read_text(encoding="utf-8"))
    feature["process_version"] = 2
    write_yaml(repo, "ledger/features/FUNC-100.yaml", feature)
    git(repo, "commit", "-qam", "v2")
    run_fake(repo)
    log = fake_log(repo)
    assert log["blind_env"] is None and log["tests_visible"] and log["cases_visible"] and log["marker"] == ""
    assert "## 対応するTest Case" in log["prompt"] and "protected_paths" in log["prompt"]       # 版2の依頼文は、今までどおり


def test_run_does_not_hide_anything_for_the_tester(repo):
    t = yaml.safe_load((repo / "ledger/tasks/TST-100-01.yaml").read_text(encoding="utf-8"))
    t["status"] = "ready"
    write_yaml(repo, "ledger/tasks/TST-100-01.yaml", t)
    git(repo, "commit", "-qam", "ready")
    from conftest import copy_agents

    copy_agents(repo, "tester")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "tester")
    run_fake(repo, "TST-100-01")
    log = fake_log(repo)
    assert log["blind_env"] is None and log["tests_visible"]
    # tester の依頼文にも、完了報告の形と evidence.type の語彙（Schema の全部）が入る（開き直しの後の書き誤りを防ぐ）
    assert "## 完了報告の形" in log["prompt"] and "task_id: TST-100-01" in log["prompt"]
    assert "`test_case_result`" in log["prompt"] and "git add は、変更したファイルを名指しで" in log["prompt"]


def test_run_gives_the_worker_its_own_work_dir_and_keeps_it(repo):
    """run が実行ごとの置き場所 runs/work/<実行のID>/ を作り、LEDGER_WORK_DIR で渡す。実行の後も消さない（感度確認の証拠）。"""
    result = run_fake(repo)
    log = fake_log(repo)
    exec_id = log["exec_env"]
    assert exec_id and exec_id.startswith("EXEC-DEV-100-01-"), result.stdout + result.stderr
    expected = repo / "runs" / "work" / exec_id
    assert Path(log["work_dir"]) == expected and log["work_dir_exists"]
    assert expected.is_dir()                                              # 実行の後も残る
    assert git(repo, "status", "--porcelain", "--", "runs").stdout == ""   # runs/ は git の管理外（作業ツリーを汚さない）


# ---------- 依頼文 ----------

def test_the_blind_prompt_has_no_test_cases_no_protected_paths_but_the_contract_and_the_decisions(repo):
    run_fake(repo)
    prompt = fake_log(repo)["prompt"]
    assert "## 対応するTest Case" not in prompt
    assert "システム日時を日付の境目に固定する" not in prompt and "当日の日付が出る" not in prompt     # Test Caseの中身
    assert "protected_paths" not in prompt and "src/backend/tests/test_a.py" not in prompt
    assert "## 接点の契約" in prompt and "today_in_japan" in prompt
    assert "UT-100" in prompt                                         # Checklistのverified_byのIDは、中身が分からないので残す
    assert "当日は日本時間で判定する" in prompt                          # 決定の本文は、設計なので渡す（Test Caseだけが参照する決定が落ちない）
    assert "進め方：版3" in prompt


def test_the_blind_prompt_spells_out_the_report_format_and_vocabulary(repo):
    # 実験：Workerは、task-executionのSkillを自分から読まず（「見えない」と答える）、報告の最上位のキー名を取り違えた
    # （checklist・id・summary）。Skillの発見に頼らず、依頼文に、報告の形と固定の語彙を書く
    run_fake(repo)
    prompt = fake_log(repo)["prompt"]
    section = prompt.split("## 完了報告の形")[1].split("\n## ")[0]
    for needle in ("task_id", "status", "checklist_results", "checklist_id", "evidence", "problems", "findings", "implemented",
                   "satisfied", "not_applicable", "code_symbol", "git_diff", "summary", "runs/reports/DEV-100-01.yaml"):
        assert needle in section, needle
    assert "reviewの項目は`satisfied`" in section.replace(" ", "") or "review" in section


def test_a_version_two_prompt_has_no_report_format_section(repo):
    feature = yaml.safe_load((repo / "ledger/features/FUNC-100.yaml").read_text(encoding="utf-8"))
    feature["process_version"] = 2
    write_yaml(repo, "ledger/features/FUNC-100.yaml", feature)
    git(repo, "commit", "-qam", "v2")
    run_fake(repo)
    assert "## 完了報告の形" not in fake_log(repo)["prompt"]


def test_the_blind_prompt_says_satisfied_also_needs_evidence(repo):
    # 実験（FUNC-016）：Workerが、reviewの項目をevidenceなしでsatisfiedと報告し、検査で「証拠不十分」の不合格になった
    run_fake(repo)
    section = fake_log(repo)["prompt"].split("## 完了報告の形")[1].split("\n## ")[0]
    assert "satisfied" in section and "evidenceを必ず付ける" in section.replace(" ", "").replace("`", "")
