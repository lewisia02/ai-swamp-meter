"""ledger.py cycle を、本物の git と偽の claude（test_blind_worker_phase2_hide のドライバ）で、通しで動かす。

cycle は子の ledger.py を起動するので、環境変数 LEDGER_CYCLE_LAUNCHER でドライバを通し、孫の run にも偽の claude を差し込む。"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from test_blind_worker_phase2_hide import git, repo, write_yaml  # noqa: F401  repo はフィクスチャ

pytestmark = pytest.mark.slow


def cycle(root: Path, *args: str, **env: str) -> subprocess.CompletedProcess:
    # 偽の claude の記録はリポジトリの外に置く（中に置くと、台帳の外の変更として cycle がコミットせずに止まる）
    # OS の通知は出さず、リポジトリの外のファイルに記録する
    full_env = {**os.environ, "FAKE_LOG": str(root.parent / f"{root.name}-fake.json"),
                "LEDGER_CYCLE_LAUNCHER": str(root / "driver.py"), "LEDGER_NOTIFY_LOG": str(notify_log(root)), **env}
    return subprocess.run([sys.executable, str(root / "tools" / "ledger.py"), "cycle", *args], cwd=root, env=full_env,
                          capture_output=True, encoding="utf-8", errors="replace")


def notify_log(root: Path) -> Path:
    return root.parent / f"{root.name}-notify.jsonl"


def task(root: Path, task_id: str) -> dict:
    return yaml.safe_load((root / "ledger" / "tasks" / f"{task_id}.yaml").read_text(encoding="utf-8"))


def wait(root: Path, wait_id: str) -> dict:
    return yaml.safe_load((root / "ledger" / "waits" / f"{wait_id}.yaml").read_text(encoding="utf-8"))


def commits(root: Path) -> list[str]:
    return git(root, "log", "--format=%s").stdout.splitlines()


@pytest.fixture()
def worktree(repo):  # noqa: F811
    """版2の機能（テストを隠さない・会話記録を監査しない）にして、cycle がコミットできるようにする。"""
    feature = yaml.safe_load((repo / "ledger" / "features" / "FUNC-100.yaml").read_text(encoding="utf-8"))
    write_yaml(repo, "ledger/features/FUNC-100.yaml", {**feature, "process_version": 2})
    git(repo, "config", "user.name", "t")
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "add", "-A")
    assert git(repo, "commit", "-q", "-m", "版2").returncode == 0
    return repo


def fake_log_path(root: Path) -> Path:
    return root.parent / f"{root.name}-fake.json"


def committed_task(root: Path, task_id: str) -> dict:
    return yaml.safe_load(git(root, "show", f"HEAD:ledger/tasks/{task_id}.yaml").stdout)


def assert_clean_on_main(root: Path) -> None:
    assert git(root, "branch", "--show-current").stdout.strip() == "main"
    assert git(root, "status", "--porcelain").stdout == ""


def test_a_failing_task_is_run_validated_on_its_branch_and_recorded_on_main(worktree):
    r = cycle(worktree, "DEV-100-01")
    # 偽の Worker の報告は Checklist を満たさないので、validate が不合格にする
    assert (r.returncode, r.stdout.split(" ", 2)[:2]) == (20, ["task_failed", "DEV-100-01"]), r.stderr
    assert_clean_on_main(worktree)
    assert commits(worktree)[:2] == ["FUNC-100: DEV-100-01 のcycleの記録（cycle）", "FUNC-100: DEV-100-01 の実行と検証の記録（cycle）"]
    assert committed_task(worktree, "DEV-100-01")["status"] == "failed"       # 枝の上の validate の結果が、主ブランチにコミットされた
    events = [e for e in (yaml.safe_load(p.read_text(encoding="utf-8")) for p in (worktree / "ledger" / "events").glob("EVT-*.yaml"))
              if e["event_type"] == "cycle_stopped"]
    assert len(events) == 1 and (events[0]["actions"], events[0]["stop_reason"], events[0]["exit_code"]) == (["run"], "task_failed", 20)
    notes = [json.loads(line) for line in notify_log(worktree).read_text(encoding="utf-8").splitlines()]
    assert notes == [{"title": "cycle DEV-100-01：task_failed", "body": r.stdout.strip()}]
    log = next((worktree / "runs" / "cycle").glob("DEV-100-01-*.log")).read_text(encoding="utf-8")
    assert "ledger.py run DEV-100-01" in log and "ledger.py validate DEV-100-01" in log      # 子の出力はログへ


def test_a_cycle_that_does_nothing_writes_no_event(worktree):
    (worktree / "runs").mkdir(exist_ok=True)
    (worktree / "runs" / "STOP").write_text("", encoding="utf-8")
    cycle(worktree, "DEV-100-01")
    assert not list((worktree / "ledger" / "events").glob("EVT-*.yaml")) or all(
        yaml.safe_load(p.read_text(encoding="utf-8"))["event_type"] != "cycle_stopped" for p in (worktree / "ledger" / "events").glob("EVT-*.yaml"))
    assert notify_log(worktree).exists()                                    # 何もしなくても、止まったことは知らせる


def test_running_cycle_again_does_nothing_new(worktree):
    cycle(worktree, "DEV-100-01")
    before = commits(worktree)
    fake_log_path(worktree).unlink()
    r = cycle(worktree, "DEV-100-01")
    assert (r.returncode, r.stdout.split(" ", 1)[0]) == (20, "task_failed")
    assert commits(worktree) == before and not fake_log_path(worktree).exists()   # 実行も記録も増えない
    assert_clean_on_main(worktree)


def test_retry_resets_a_branch_without_own_commits_and_runs_again(worktree):
    cycle(worktree, "DEV-100-01")
    r = cycle(worktree, "DEV-100-01", "--retry")
    assert r.returncode == 20 and "reset_branch" in r.stderr and "run:" in r.stderr
    assert commits(worktree).count("FUNC-100: DEV-100-01 の実行と検証の記録（cycle）") == 2
    runs = sorted(p.name for p in (worktree / "ledger" / "executions").glob("EXEC-DEV-100-01-*.yaml"))
    assert runs == ["EXEC-DEV-100-01-01.yaml", "EXEC-DEV-100-01-02.yaml"]
    assert_clean_on_main(worktree)
    # 回し直し（--retry で run まで進んだ）の cycle だけに、retry の印が付く（手で打った回し直しの回数を stop-stats が数える。6d の順7）
    stopped = sorted((yaml.safe_load(p.read_text(encoding="utf-8")) for p in (worktree / "ledger" / "events").glob("EVT-*.yaml")),
                     key=lambda e: e["at"])
    marks = [e.get("retry") for e in stopped if e["event_type"] == "cycle_stopped"]
    assert marks == [None, True]


def test_retry_that_does_not_reach_the_run_is_not_marked(worktree):
    # --retry を付けても run まで進まなければ（ここでは止める目印で何もしない）、回し直しの印は付かない
    cycle(worktree, "DEV-100-01")
    (worktree / "runs" / "STOP").write_text("", encoding="utf-8")
    cycle(worktree, "DEV-100-01", "--retry")
    stopped = [yaml.safe_load(p.read_text(encoding="utf-8")) for p in (worktree / "ledger" / "events").glob("EVT-*.yaml")]
    assert [e.get("retry") for e in stopped if e["event_type"] == "cycle_stopped"] == [None]


GATE_PHRASE = "テストコードの敵対レビューで、致命的・重要が解消されている"


def seed_review_wait(root: Path, test_file_text: str = "def test_y_UT_100():\n    assert False\n") -> str:
    """段5a のゲート待ちの Test Task（TST-100-02）を作り、枝に独自のコミット（範囲の中のテスト）を置いて、主ブランチを進める。
    枝の先頭（validate の Evidence の版）を返す。"""
    (root / ".claude" / "agents" / "test-code-adversary.md").write_text(
        (Path(__file__).resolve().parents[2] / ".claude" / "agents" / "test-code-adversary.md").read_text(encoding="utf-8"), encoding="utf-8")
    write_yaml(root, "ledger/tasks/TST-100-02.yaml", {
        "id": "TST-100-02", "feature_id": "FUNC-100", "title": "テスト", "objective": "テスト", "status": "verification",
        "execution_mode": "headless", "test_mode": "test_first", "component": "backend", "functional_units": ["FU-100-01"],
        "allowed_scope": ["src/backend/tests/test_b.py"], "depends_on": [],
        "checklist": [{"id": "TST-100-02-C01", "description": "UT-100を実装前に失敗させる", "required": True, "verified_by": ["UT-100"]},
                      {"id": "TST-100-02-C02", "description": GATE_PHRASE, "required": True, "verified_by": ["gate"]}]})
    git(root, "add", "-A")
    assert git(root, "commit", "-q", "-m", "TST-100-02 を足す").returncode == 0
    git(root, "switch", "-q", "-c", "feature/TST-100-02")
    (root / "src" / "backend" / "tests" / "test_b.py").write_text(test_file_text, encoding="utf-8")
    git(root, "add", "-A")
    assert git(root, "commit", "-q", "-m", "TST-100-02: テスト").returncode == 0
    head = git(root, "rev-parse", "HEAD").stdout.strip()
    git(root, "switch", "-q", "main")
    write_yaml(root, "ledger/evidence/EVD-900.yaml", {
        "evidence_id": "EVD-900", "claim": "TST-100-02-C01", "subject_revision": head[:8], "method": "automated_test",
        "source": "ledger.py validate", "result": "passed", "artifact_refs": ["src/backend/tests/test_b.py"], "validity": "valid",
        "related_checklist_id": "TST-100-02-C01"})
    git(root, "add", "-A")
    assert git(root, "commit", "-q", "-m", "TST-100-02 の検証の記録").returncode == 0          # 主ブランチが進む（枝の台帳は古い）
    return head


def review_stdout(findings: str = "[]") -> str:
    text = f"```yaml\ntask_id: TST-100-02\nfindings: {findings}\n```"
    return json.dumps({"is_error": False, "result": text, "total_cost_usd": 0.05, "num_turns": 2, "session_id": "s-r"})


def test_cycle_syncs_the_test_task_branch_runs_the_review_imports_it_and_stops_for_the_main_turn(worktree):
    # 6d 順7b の B1・B3：段5a のゲート待ちの Test Task は、cycle が主ブランチを枝へマージし、枝の上でレビューを起動し、主ブランチで取り込む
    seed_review_wait(worktree)
    r = cycle(worktree, "TST-100-02", FAKE_STDOUT=review_stdout())
    assert (r.returncode, r.stdout.split(" ", 2)[:2]) == (20, ["gate_pending", "TST-100-02"]), r.stdout + r.stderr
    assert_clean_on_main(worktree)
    branch_head = git(worktree, "rev-parse", "feature/TST-100-02").stdout.strip()
    assert git(worktree, "merge-base", "--is-ancestor", "main~2", "feature/TST-100-02").returncode == 0     # 主ブランチを取り込んだ
    assert git(worktree, "show", "feature/TST-100-02:src/backend/tests/test_b.py").returncode == 0           # 独自のコミットは残る（rebase しない）
    assert committed_task(worktree, "TST-100-02")["test_code_review"]["reviewed_revision"] == branch_head
    stopped = [e for e in (yaml.safe_load(p.read_text(encoding="utf-8")) for p in (worktree / "ledger" / "events").glob("EVT-*.yaml"))
               if e["event_type"] == "cycle_stopped"]
    assert [e["actions"] for e in stopped] == [["sync_branch", "test_code_review"]]
    # もう一度打っても、同じ版のテストコードは二度レビューしない（取り込みの後に主ブランチが進んでも、枝の独自の作業は同じ）
    again = cycle(worktree, "TST-100-02", FAKE_STDOUT=review_stdout())
    assert again.stdout.split(" ", 1)[0] == "gate_pending" and "test_code_review:" not in again.stderr, again.stderr


def test_a_test_task_branch_that_changed_files_outside_its_scope_is_not_synced(worktree):
    # 打ち直し（--retry）の前の載せ直し：枝の独自のコミットが範囲の外を変えていれば、マージせずに止まる（人が見る）
    seed_review_wait(worktree)
    t = task(worktree, "TST-100-02")
    write_yaml(worktree, "ledger/tasks/TST-100-02.yaml", {**t, "status": "failed"})
    git(worktree, "add", "-A")
    git(worktree, "commit", "-q", "-m", "不合格")
    git(worktree, "switch", "-q", "feature/TST-100-02")
    (worktree / "src" / "backend" / "app" / "a.py").write_text("def today_in_japan():\n    return 1\n", encoding="utf-8")   # 範囲の外
    git(worktree, "add", "-A")
    git(worktree, "commit", "-q", "-m", "範囲の外")
    git(worktree, "switch", "-q", "main")
    r = cycle(worktree, "TST-100-02", "--retry")
    assert r.stdout.split(" ", 1)[0] == "rebase_needed" and "allowed_scope の外" in r.stdout, r.stdout + r.stderr
    assert git(worktree, "merge-base", "--is-ancestor", "main", "feature/TST-100-02").returncode != 0              # マージしていない


def test_a_conflicting_sync_is_aborted_and_stops(worktree):
    seed_review_wait(worktree)
    # 主ブランチの側でも同じテストファイルを書き、マージを衝突させる
    (worktree / "src" / "backend" / "tests" / "test_b.py").write_text("def test_other():\n    pass\n", encoding="utf-8")
    git(worktree, "add", "-A")
    git(worktree, "commit", "-q", "-m", "衝突させる")
    before = git(worktree, "rev-parse", "feature/TST-100-02").stdout.strip()
    r = cycle(worktree, "TST-100-02", FAKE_STDOUT=review_stdout())
    assert r.stdout.split(" ", 1)[0] == "merge_conflict", r.stdout + r.stderr
    assert git(worktree, "rev-parse", "feature/TST-100-02").stdout.strip() == before                              # 枝はそのまま
    assert git(worktree, "branch", "--show-current").stdout.strip() == "main"


def test_a_dirty_tree_stops_before_anything_runs(worktree):
    (worktree / "src" / "backend" / "app" / "a.py").write_text("x = 1\n", encoding="utf-8")
    r = cycle(worktree, "DEV-100-01")
    assert (r.returncode, r.stdout.split(" ", 1)[0]) == (40, "precondition")
    assert not fake_log_path(worktree).exists() and task(worktree, "DEV-100-01")["status"] == "ready"


def test_the_stop_file_stops_before_anything_runs(worktree):
    (worktree / "runs").mkdir(exist_ok=True)
    (worktree / "runs" / "STOP").write_text("", encoding="utf-8")
    r = cycle(worktree, "DEV-100-01")
    assert (r.returncode, r.stdout.split(" ", 1)[0]) == (40, "stop_file")
    assert not fake_log_path(worktree).exists()


def set_limit(root: Path, key: str, value: int) -> None:
    path = root / "tools" / "ledger_rules.yaml"
    rules = yaml.safe_load(path.read_text(encoding="utf-8"))
    rules["loop_limits"]["feature"][key] = value
    path.write_text(yaml.safe_dump(rules, allow_unicode=True, sort_keys=False), encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "上限を変える")


def test_the_loop_limit_stops_and_override_goes_on(worktree):
    cycle(worktree, "DEV-100-01")                        # 実行1回
    set_limit(worktree, "max_runs", 1)
    fake_log_path(worktree).unlink()
    r = cycle(worktree, "DEV-100-01", "--retry")
    assert (r.returncode, r.stdout.split(" ", 2)[:2]) == (30, ["loop_limit", "WAIT-001"]) and not fake_log_path(worktree).exists()
    w = wait(worktree, "WAIT-001")
    assert (w["kind"], w["target"], w["answer_ref"]) == ("loop_limit", {"kind": "task", "id": "DEV-100-01"}, None)
    assert_clean_on_main(worktree)                                          # 開いた待ちはコミットした
    again = cycle(worktree, "DEV-100-01", "--retry")
    assert again.stdout.split(" ", 2)[:2] == ["loop_limit", "WAIT-001"]      # 二重に開かない
    assert sorted(p.name for p in (worktree / "ledger" / "waits").glob("WAIT-*.yaml")) == ["WAIT-001.yaml"]
    r = cycle(worktree, "DEV-100-01", "--retry", "--override", "--by", "STK-001", "--reason", "試す")
    assert r.returncode == 20 and fake_log_path(worktree).exists()          # 上限を越えて回した（不合格で止まる）
    assert wait(worktree, "WAIT-001")["answer_ref"] == "cycle:DEV-100-01"   # 終了コードが 0 でなくても、答えを結び付けた
    assert_clean_on_main(worktree)


def test_the_attempts_limit_opens_a_cancel_wait(worktree):
    cycle(worktree, "DEV-100-01")
    for _ in range(2):
        cycle(worktree, "DEV-100-01", "--retry")                            # 不合格を3回（試行の上限）
    r = cycle(worktree, "DEV-100-01", "--retry")
    assert (r.returncode, r.stdout.split(" ", 2)[:2]) == (10, ["attempts_exhausted", "WAIT-001"]), r.stdout + r.stderr
    assert wait(worktree, "WAIT-001")["kind"] == "task_cancel"
    assert_clean_on_main(worktree)


def complete_on_a_branch(root: Path, main_change: str | None = None) -> None:
    """Task の枝に実装のコミットを置き、主ブランチの台帳で Task を completed にする（validate とゲートを済ませた後の形）。"""
    git(root, "switch", "-q", "-c", "feature/DEV-100-01")
    (root / "src" / "backend" / "app" / "a.py").write_text("def today_in_japan():\n    return 1\n", encoding="utf-8")
    git(root, "commit", "-q", "-am", "DEV-100-01: 実装")
    git(root, "switch", "-q", "main")
    t = task(root, "DEV-100-01")
    write_yaml(root, "ledger/tasks/DEV-100-01.yaml", {**t, "status": "completed"})
    if main_change is not None:
        (root / "src" / "backend" / "app" / "a.py").write_text(main_change, encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "台帳：completed")


def test_a_completed_task_is_merged_once(worktree):
    complete_on_a_branch(worktree)
    r = cycle(worktree, "DEV-100-01")
    assert (r.returncode, r.stdout.split(" ", 1)[0]) == (0, "done"), r.stdout + r.stderr
    assert commits(worktree)[1] == "DEV-100-01 API-100: 実装をマージ（cycle）"       # 件名は Task ID と、契約の根拠の設計要素の ID（先頭は cycle の記録）
    assert git(worktree, "merge-base", "--is-ancestor", "feature/DEV-100-01", "main").returncode == 0
    before = commits(worktree)
    r = cycle(worktree, "DEV-100-01")
    assert r.returncode == 0 and commits(worktree) == before                 # 2回目はマージしない
    assert_clean_on_main(worktree)


def test_a_merge_conflict_is_undone_and_stops(worktree):
    complete_on_a_branch(worktree, main_change="def today_in_japan():\n    return 2\n")
    r = cycle(worktree, "DEV-100-01")
    assert (r.returncode, r.stdout.split(" ", 1)[0]) == (20, "merge_conflict"), r.stdout + r.stderr
    assert_clean_on_main(worktree)                                           # マージを取り消して、空の作業ツリーに戻った
    assert git(worktree, "merge-base", "--is-ancestor", "feature/DEV-100-01", "main").returncode == 1


def test_a_report_with_a_wrong_shape_stops_before_validate(worktree):
    r = cycle(worktree, "DEV-100-01", FAKE_REPORT="task_id: DEV-100-01\nstatus: done\n")
    assert (r.returncode, r.stdout.split(" ", 1)[0]) == (20, "report_shape"), r.stdout + r.stderr
    assert_clean_on_main(worktree)
    assert committed_task(worktree, "DEV-100-01")["status"] == "verification"   # validate は流れず、run の記録だけがコミットされた


def test_a_change_outside_the_ledger_made_during_the_run_is_not_committed(worktree):
    head = git(worktree, "rev-parse", "HEAD").stdout
    r = cycle(worktree, "DEV-100-01", FAKE_LOG=str(worktree / "fake.json"))   # 偽の Worker が、リポジトリの中に記録を書く
    assert (r.returncode, r.stdout.split(" ", 1)[0]) == (40, "precondition") and "台帳の外" in r.stdout, r.stdout
    assert git(worktree, "rev-parse", "HEAD").stdout == head                    # 何もコミットしていない


def test_an_ignored_generated_page_does_not_stop_the_ledger_commit(worktree):
    # docs/overview.html は台帳の各コマンドが毎回作り直す生成物で、.gitignore の対象（実リポジトリ）。存在しても、台帳のコミットが失敗しない
    ignore = worktree / ".gitignore"
    ignore.write_text((ignore.read_text(encoding="utf-8") if ignore.exists() else "") + "docs/overview.html\n", encoding="utf-8")
    git(worktree, "add", ".gitignore")
    assert git(worktree, "commit", "-q", "-m", "生成物を無視する").returncode == 0
    (worktree / "docs").mkdir(exist_ok=True)
    (worktree / "docs" / "overview.html").write_text("<html></html>\n", encoding="utf-8")
    assert git(worktree, "check-ignore", "-q", "docs/overview.html").returncode == 0     # 無視されている（前提の確認）
    r = cycle(worktree, "DEV-100-01")
    assert (r.returncode, r.stdout.split(" ", 2)[:2]) == (20, ["task_failed", "DEV-100-01"]), r.stdout + r.stderr    # 台帳のコミットで止まらない
    assert_clean_on_main(worktree)
    assert commits(worktree)[:2] == ["FUNC-100: DEV-100-01 のcycleの記録（cycle）", "FUNC-100: DEV-100-01 の実行と検証の記録（cycle）"]


API_ERROR = json.dumps({"is_error": True, "terminal_reason": "api_error", "result": "接続エラー", "total_cost_usd": 0.01})


def test_an_api_error_on_a_branch_with_an_earlier_attempt_does_not_use_an_attempt(worktree):
    # 前回の試行のコミットが枝に残っている（RM-14 の (3)。base_revision から数えると、それを「この実行のコミット」と取り違えた）
    git(worktree, "switch", "-q", "-c", "feature/DEV-100-01")
    (worktree / "src" / "backend" / "app" / "a.py").write_text("def today_in_japan():\n    return 0\n", encoding="utf-8")
    git(worktree, "commit", "-q", "-am", "DEV-100-01: 前回の試行")
    git(worktree, "switch", "-q", "main")
    r = subprocess.run([sys.executable, str(worktree / "driver.py"), str(worktree), "run", "DEV-100-01"], cwd=worktree,
                       env={**os.environ, "FAKE_LOG": str(worktree.parent / "fake.json"), "FAKE_STDOUT": API_ERROR},
                       capture_output=True, encoding="utf-8")
    execution = yaml.safe_load((worktree / "ledger" / "executions" / "EXEC-DEV-100-01-01.yaml").read_text(encoding="utf-8"))
    assert execution["status"] == "cancelled", r.stdout + r.stderr          # 試行に数えない
    assert task(worktree, "DEV-100-01")["status"] == "ready"


def test_a_child_that_does_not_start_is_not_repeated(worktree):
    scope = yaml.safe_load((worktree / "project_scope.yaml").read_text(encoding="utf-8"))
    scope["environment_checks"] = [{"name": "落ちる確認", "command": [sys.executable, "-c", "import sys; sys.exit(1)"],
                                    "fix": "直す"}]
    write_yaml(worktree, "project_scope.yaml", scope)
    git(worktree, "add", "-A")
    git(worktree, "commit", "-q", "-m", "環境の確認が落ちる")
    r = cycle(worktree, "DEV-100-01")
    assert (r.returncode, r.stdout.split(" ", 1)[0]) == (40, "precondition"), r.stdout + r.stderr
    assert "状態が変わりません" in r.stdout and r.stderr.count("run:") == 1      # run を1回だけ試して止まる
    assert not fake_log_path(worktree).exists()
