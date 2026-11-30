"""ledger.py loop を、本物の git と偽の claude（test_cycle_run と同じドライバ）で、通しで動かす。"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

from test_blind_worker_phase2_hide import git, repo, write_yaml  # noqa: F401  repo はフィクスチャ
from test_cycle_lock import with_policy
from test_cycle_run import assert_clean_on_main, commits, notify_log, task, worktree  # noqa: F401  worktree はフィクスチャ
from test_run_recover import alive, kill

pytestmark = pytest.mark.slow


# 回すときの既定の上限（遠い終了時刻と、十分な費用）。--dry-run・上限を自分で渡すテストには付けない
LIMITS = ("--until", "2999-01-01T00:00", "--max-cost", "100", "--by", "STK-001")


def env_of(root: Path, **extra: str) -> dict:
    # 経過のログ（ステータスラインが読む）は、リポジトリの外のテスト用の置き場所へ
    return {**os.environ, "FAKE_LOG": str(root.parent / f"{root.name}-fake.json"), "CLAUDE_PROGRESS_DIR": str(progress_of(root)),
            "LEDGER_CYCLE_LAUNCHER": str(root / "driver.py"), "LEDGER_NOTIFY_LOG": str(notify_log(root)), **extra}


def progress_of(root: Path) -> Path:
    return root.parent / f"{root.name}-progress"


def loop_events(root: Path) -> list[dict]:
    found = (yaml.safe_load(p.read_text(encoding="utf-8")) for p in sorted((root / "ledger" / "events").glob("EVT-*.yaml")))
    return [e for e in found if e["event_type"] == "loop_stopped"]


def loop(root: Path, *args: str) -> subprocess.CompletedProcess:
    if "--dry-run" not in args and "--max-cost" not in args:
        args = (*args, *LIMITS)
    return subprocess.run([sys.executable, str(root / "tools" / "ledger.py"), "loop", *args], cwd=root, env=env_of(root),
                          capture_output=True, encoding="utf-8", errors="replace")


def waits(root: Path) -> list[dict]:
    return [yaml.safe_load(p.read_text(encoding="utf-8")) for p in sorted((root / "ledger" / "waits").glob("WAIT-*.yaml"))]


def lock_file(root: Path) -> Path:
    return root / ".git" / "ledger-cycle.lock"


@pytest.fixture()
def feature(worktree):  # noqa: F811
    """FUNC-100 を機能一覧の対象にする（TST-100-01 は完了、DEV-100-01 は ready）。"""
    write_yaml(worktree, "ledger/catalog.yaml", {"features": [{"feature_id": "FUNC-100", "title": "t", "scope": "in_scope", "order": 1}]})
    git(worktree, "add", "-A")
    assert git(worktree, "commit", "-q", "-m", "機能一覧").returncode == 0
    return worktree


def test_the_loop_runs_the_ready_task_and_stops_at_once_when_it_fails(feature):
    # loop の開始より前の実行記録（7 ドル）は、loop の費用に数えない
    write_yaml(feature, "ledger/executions/EXEC-TST-100-01-01.yaml", {
        "execution_id": "EXEC-TST-100-01-01", "task_id": "TST-100-01", "attempt": 1, "plan_version": 1, "status": "succeeded",
        "started_at": "2000-01-01T00:00:00+09:00", "total_cost_usd": 7.0})
    git(feature, "add", "-A")
    assert git(feature, "commit", "-q", "-m", "前の実行記録").returncode == 0
    r = loop(feature, "FUNC-100")
    # TST-100-01 は完了（枝が無い）なので飛ばし、DEV-100-01 に cycle を当てる。偽の Worker の報告は不合格になる
    assert (r.returncode, r.stdout.split(" ", 2)[:2]) == (20, ["task_failed", "DEV-100-01"]), r.stderr
    assert r.stdout.strip().splitlines() == [r.stdout.strip()]
    assert "loop: DEV-100-01" in r.stderr and "loop: TST-100-01" not in r.stderr
    assert_clean_on_main(feature)
    assert commits(feature)[:3] == ["FUNC-100: FUNC-100 のloopの記録（cycle）", "FUNC-100: DEV-100-01 のcycleの記録（cycle）",
                                    "FUNC-100: DEV-100-01 の実行と検証の記録（cycle）"]
    [event] = loop_events(feature)
    assert (event["tasks"], event["set_aside"], event["stop_reason"], event["exit_code"], event["cost_usd"]) == (
        ["DEV-100-01"], [], "task_failed", 20, 0.1)                       # 偽の claude の費用 0.1 ドル（開始の後の実行）
    assert event["budget"]["until"].startswith("2999-01-01T00:00") and (event["budget"]["max_cost"], event["budget"]["by"]) == (100.0, "STK-001")
    progress = (progress_of(feature) / "loop-FUNC-100.log").read_text(encoding="utf-8").splitlines()
    assert [ln.split(" ", 1)[1] for ln in progress] == ["[1/2] DEV-100-01 task_failed", "[1/2] 止まった：task_failed"]
    assert not (feature / ".git" / "ledger-cycle.lock").exists()
    notes = [json.loads(line) for line in notify_log(feature).read_text(encoding="utf-8").splitlines()]
    assert notes == [{"title": "loop DEV-100-01：task_failed", "body": r.stdout.strip()}]     # 内側の cycle は通知しない


def test_the_loop_has_cycle_run_the_test_code_review_and_returns_it_in_the_batch(feature, monkeypatch):
    # 6d 順7b の B1・B3 を loop から：段5a のゲート待ちの Test Task は、loop が cycle を当て、cycle が枝へのマージ・レビュー・取り込みまで
    # 行い、脇に置いてまとめて返す。Dev Task は、その Test Task を待つ（偽の claude の出力は、レビュー役の報告だけにするため）
    from test_cycle_run import review_stdout, seed_review_wait
    dev = task(feature, "DEV-100-01")
    write_yaml(feature, "ledger/tasks/DEV-100-01.yaml", {**dev, "status": "blocked", "depends_on": ["TST-100-01", "TST-100-02"]})
    seed_review_wait(feature)
    monkeypatch.setenv("FAKE_STDOUT", review_stdout())
    r = loop(feature, "FUNC-100")
    assert (r.returncode, r.stdout.split(" ", 2)[:2]) == (20, ["main_turn_batch", "FUNC-100"]), r.stdout + r.stderr
    assert "TST-100-02" in r.stdout
    assert task(feature, "TST-100-02")["test_code_review"]["findings"] == 0                     # 取り込みまで済んだ
    assert loop_events(feature)[-1]["set_aside"] == ["TST-100-02"]
    assert_clean_on_main(feature)


def test_running_the_loop_again_stops_on_the_failed_task_without_running_it(feature):
    loop(feature, "FUNC-100")
    before = commits(feature)
    r = loop(feature, "FUNC-100")
    # loop は --retry を持たない。不合格の Task は回さず、その理由で止まる（一手も進めないので、記録もコミットも増えない。
    # loop_stopped も書かない）
    assert (r.returncode, r.stdout.split(" ", 2)[:2]) == (20, ["task_failed", "DEV-100-01"]), r.stderr
    assert commits(feature) == before
    assert task(feature, "DEV-100-01")["status"] == "failed"


def test_the_dry_run_lists_every_task_and_the_next_move_without_changing_anything(feature):
    before = commits(feature)
    r = loop(feature, "FUNC-100", "--dry-run")
    lines = r.stdout.strip().splitlines()
    assert [ln.split(" ", 2)[:2] for ln in lines] == [["done", "TST-100-01"], ["next:run", "DEV-100-01"], ["loop:next", "DEV-100-01"]]
    assert r.returncode == 0
    assert commits(feature) == before and not notify_log(feature).exists()
    assert_clean_on_main(feature)


def test_when_every_task_is_done_the_loop_names_the_next_stage(feature):
    t = yaml.safe_load((feature / "ledger" / "tasks" / "DEV-100-01.yaml").read_text(encoding="utf-8"))
    write_yaml(feature, "ledger/tasks/DEV-100-01.yaml", {**t, "status": "completed"})
    git(feature, "add", "-A")
    assert git(feature, "commit", "-q", "-m", "完了").returncode == 0
    r = loop(feature, "FUNC-100")
    assert (r.returncode, r.stdout.split(" ", 2)[:2]) == (20, ["not_owned_stage", "FUNC-100"]), r.stderr
    assert "次の段" in r.stdout or "ledger.py next FUNC-100" in r.stdout


def test_a_feature_without_an_approved_plan_is_refused_before_anything(feature):
    f = yaml.safe_load((feature / "ledger" / "features" / "FUNC-100.yaml").read_text(encoding="utf-8"))
    write_yaml(feature, "ledger/features/FUNC-100.yaml", {**f, "status": "planning"})
    git(feature, "add", "-A")
    assert git(feature, "commit", "-q", "-m", "計画中").returncode == 0
    before = commits(feature)
    r = loop(feature, "FUNC-100")
    assert (r.returncode, r.stdout.split(" ", 2)[:2]) == (40, ["precondition", "FUNC-100"])
    assert commits(feature) == before


# ---- 順2：ループ全体の上限（3.3・D3）と、目印を持ち続ける形（3.2） ----

def test_a_run_without_limits_is_refused_and_touches_nothing(feature):
    before = commits(feature)
    r = subprocess.run([sys.executable, str(feature / "tools" / "ledger.py"), "loop", "FUNC-100"], cwd=feature, env=env_of(feature),
                       capture_output=True, encoding="utf-8", errors="replace")
    assert r.returncode == 1 and r.stdout == "" and "--until・--max-cost・--by が要ります" in r.stderr
    assert commits(feature) == before and not lock_file(feature).exists()


def test_the_budget_stops_before_the_next_task_opens_a_wait_and_the_next_loop_answers_it(feature):
    # 開始の後に始まった実行記録（費用 5 ドル）を置く。上限 1 ドルの loop は、DEV-100-01 を始めずに止まる
    write_yaml(feature, "ledger/executions/EXEC-TST-100-01-01.yaml", {
        "execution_id": "EXEC-TST-100-01-01", "task_id": "TST-100-01", "attempt": 1, "plan_version": 1, "status": "succeeded",
        "started_at": "2999-01-01T00:00:00+09:00", "total_cost_usd": 5.0})
    git(feature, "add", "-A")
    assert git(feature, "commit", "-q", "-m", "実行記録").returncode == 0
    r = loop(feature, "FUNC-100", "--until", "2999-01-01T00:00", "--max-cost", "1", "--by", "STK-001")
    assert (r.returncode, r.stdout.split(" ", 2)[:2]) == (30, ["loop_budget", "WAIT-001"]), r.stdout + r.stderr
    assert "5.0 ドル" in r.stdout and "loop: DEV-100-01" not in r.stderr
    assert task(feature, "DEV-100-01")["status"] == "ready"                  # 始めていない
    [w] = waits(feature)
    assert (w["kind"], w["target"], w["answer_ref"]) == ("loop_budget", {"kind": "feature", "id": "FUNC-100"}, None)
    [event] = loop_events(feature)                                          # loop だけの止まりは、一手を進めなくても書く
    assert (event["tasks"], event["stop_reason"], event["exit_code"], event["wait_id"], event["cost_usd"]) == (
        [], "loop_budget", 30, "WAIT-001", 5.0)
    assert_clean_on_main(feature)                                           # 待ちはコミットされている
    assert not lock_file(feature).exists()

    again = loop(feature, "FUNC-100", "--until", "2999-01-01T00:00", "--max-cost", "50", "--by", "STK-001")
    # 新しい上限の起動が答えになり（D3 (e)）、DEV-100-01 を回して不合格で止まる
    assert (again.returncode, again.stdout.split(" ", 2)[:2]) == (20, ["task_failed", "DEV-100-01"]), again.stdout + again.stderr
    [w] = waits(feature)
    assert w["answer_ref"] == "loop:FUNC-100" and w["answered_at"]
    assert "FUNC-100: FUNC-100 の上限の待ちの答えの記録（cycle）" in commits(feature)
    assert_clean_on_main(feature)


def test_a_dry_run_does_not_answer_the_budget_wait(feature):
    write_yaml(feature, "ledger/waits/WAIT-001.yaml", {
        "id": "WAIT-001", "kind": "loop_budget", "stop_reason": None, "stage": None, "target": {"kind": "feature", "id": "FUNC-100"},
        "opened_at": "2026-10-30T10:00:00+09:00", "answers": [], "answer_ref": None, "answered_at": None, "support": "none",
        "chosen_move": None, "role": None, "note": None})
    git(feature, "add", "-A")
    assert git(feature, "commit", "-q", "-m", "待ち").returncode == 0
    assert loop(feature, "FUNC-100", "--dry-run").returncode == 0
    assert waits(feature)[0]["answer_ref"] is None


def test_a_running_loop_stops_a_second_loop_a_cycle_and_writes_from_outside_and_a_real_ctrl_c_leaves_no_lock(feature, tmp_path):
    if sys.platform != "win32":
        pytest.skip("Windowsのコンソールの Ctrl+C の確認")
    with_policy(feature)                                         # 書き込みの分類を置く（loop の開始前にコミットする）
    side = feature.parent / f"{feature.name}-side"               # tmp_path はリポジトリそのもの。合図のファイルは外に置く
    side.mkdir()
    pid_file, out = side / "hang.pid", side / "out.txt"
    script = ("import ctypes, sys, pathlib, time\n"
              "ctypes.windll.kernel32.SetConsoleCtrlHandler(None, False)\n"
              "root, ready, out = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3])\n"
              "go = pathlib.Path(sys.argv[4])\n"
              "sys.path.insert(0, str(root / 'tools'))\n"
              "import threading\n"
              "def press():\n"
              "    while not go.exists():\n"
              "        time.sleep(0.1)\n"
              "    ctypes.windll.kernel32.GenerateConsoleCtrlEvent(0, 0)\n"
              "threading.Thread(target=press, daemon=True).start()\n"
              f"sys.argv = ['ledger.py', 'loop', 'FUNC-100', *{list(LIMITS)!r}]\n"
              "from ledgerlib.cli import main\n"
              "try:\n"
              "    main()\n"
              "    out.write_text('returned')\n"
              "except KeyboardInterrupt:\n"
              "    out.write_text('interrupted')\n"
              "except SystemExit as e:\n"
              "    out.write_text(f'exit {e.code}')\n")
    go = side / "go"
    proc = subprocess.Popen([sys.executable, "-c", script, str(feature), str(pid_file), str(out), str(go)], cwd=feature,
                            env=env_of(feature, FAKE_CLAUDE_HANG=str(pid_file)), creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        for _ in range(600):                                     # 固まる claude（の代わり）が起動するまで
            if pid_file.exists() and pid_file.read_text(encoding="utf-8").strip():
                break
            time.sleep(0.1)
        else:
            raise AssertionError("偽の claude が起動しませんでした")
        held = json.loads(lock_file(feature).read_text(encoding="utf-8"))
        assert (held["kind"], held["pid"], held["feature_id"]) == ("loop", proc.pid, "FUNC-100")      # 目印は loop のもの1つ

        second = loop(feature, "FUNC-100")
        assert (second.returncode, second.stdout.split(" ", 1)[0]) == (50, "locked"), second.stdout + second.stderr
        other = subprocess.run([sys.executable, str(feature / "tools" / "ledger.py"), "cycle", "DEV-100-01"], cwd=feature,
                               env=env_of(feature), capture_output=True, encoding="utf-8", errors="replace")
        assert (other.returncode, other.stdout.split(" ", 1)[0]) == (50, "locked"), other.stdout + other.stderr
        refused = subprocess.run([sys.executable, str(feature / "tools" / "ledger.py"), "wait-open", "FUNC-100", "--kind", "loop_budget"],
                                 cwd=feature, capture_output=True, encoding="utf-8", errors="replace")
        assert refused.returncode == 1 and "cycle が動いています" in refused.stderr, refused.stderr

        go.write_text("x")                                       # 本物の Ctrl+C（コンソールの全プロセスへ）
        proc.wait(timeout=180)
    except subprocess.TimeoutExpired:
        kill(proc.pid, tree=True)
        raise AssertionError("Ctrl+C を送っても、loop が戻りませんでした（180 秒）")
    finally:
        kill(proc.pid, tree=True)
        if pid_file.exists() and pid_file.read_text(encoding="utf-8").strip():
            kill(int(pid_file.read_text(encoding="utf-8")))
    assert out.read_text(encoding="utf-8") == "interrupted"
    assert not lock_file(feature).exists()                       # 後始末の処理で、目印を消した
    assert not alive(int(pid_file.read_text(encoding="utf-8")))

    # run は中断を書き戻した（Task は ready・実行記録は試行に数えない）。作業ツリーは Task の枝の上で、台帳の変更が未コミット
    assert task(feature, "DEV-100-01")["status"] == "ready"
    assert git(feature, "branch", "--show-current").stdout.strip() == "feature/DEV-100-01"
    after = loop(feature, "FUNC-100")                           # 次の loop は、主ブランチでないので何もせずに止まり、案内する
    assert (after.returncode, after.stdout.split(" ", 1)[0]) == (40, "precondition") and "主ブランチへ移って" in after.stdout, after.stdout
    assert git(feature, "switch", "-q", "main").returncode == 0  # 案内どおり主ブランチへ移り、中断の記録をコミットする
    git(feature, "add", "-A", "ledger")
    git(feature, "commit", "-q", "-m", "中断の記録")
    resumed = loop(feature, "FUNC-100")                          # 続きから回る（固まらない偽物で、不合格まで）
    assert (resumed.returncode, resumed.stdout.split(" ", 2)[:2]) == (20, ["task_failed", "DEV-100-01"]), resumed.stdout + resumed.stderr
    assert_clean_on_main(feature)
