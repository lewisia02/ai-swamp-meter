"""cycle の作業コピー単位のロック（domain/cycle_lock.py）。2本目の cycle と、ほかから打たれた書き込みのコマンドを止め、
止まった cycle の目印は pid で見分けて片付ける。強制終了は本物の信号（taskkill／SIGKILL）で確かめる。"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from test_blind_worker_phase2_hide import git, repo  # noqa: F401  repo はフィクスチャ
from test_cycle_run import assert_clean_on_main, cycle, task, worktree  # noqa: F401  worktree はフィクスチャ
from test_run_recover import DEAD_PID, alive, kill, ledger

pytestmark = pytest.mark.slow


def lock_file(root: Path) -> Path:
    return root / ".git" / "ledger-cycle.lock"


def put_lock(root: Path, pid, cycle_id: str = "CYC-other") -> None:
    lock_file(root).write_text(json.dumps({"cycle_id": cycle_id, "task_id": "DEV-100-01", "pid": pid}), encoding="utf-8")


@pytest.fixture()
def live_process():
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    yield p.pid
    kill(p.pid)


def test_a_finished_cycle_leaves_no_lock(worktree):  # noqa: F811
    r = cycle(worktree, "DEV-100-01")
    assert r.returncode == 20 and not lock_file(worktree).exists()


def with_policy(root: Path) -> None:
    """書き換えるかの分類（policy.yaml）を置く。読めないときは、どのコマンドも書き込みとみなして止める（F-2 と同じ倒し方）。"""
    (root / ".claude" / "hooks").mkdir(parents=True, exist_ok=True)
    real = Path(__file__).resolve().parents[2] / ".claude" / "hooks" / "policy.yaml"
    (root / ".claude" / "hooks" / "policy.yaml").write_text(real.read_text(encoding="utf-8"), encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "分類")


def test_a_running_cycle_stops_a_second_one_and_writes_from_outside(worktree, live_process):  # noqa: F811
    with_policy(worktree)
    put_lock(worktree, live_process)
    r = cycle(worktree, "DEV-100-01")
    assert (r.returncode, r.stdout.split(" ", 1)[0]) == (50, "locked"), r.stdout + r.stderr
    assert task(worktree, "DEV-100-01")["status"] == "ready"                     # 何も進めていない
    refused = ledger(worktree, "wait-open", "DEV-100-01", "--kind", "task_cancel")
    assert refused.returncode == 1 and "cycle が動いています" in refused.stderr, refused.stderr
    assert ledger(worktree, "show", "task", "DEV-100-01").returncode == 0        # 読むだけは通す
    assert cycle(worktree, "DEV-100-01", "--dry-run").returncode == 0             # 確かめるだけは通す（next:run）
    own = subprocess.run([sys.executable, str(worktree / "tools" / "ledger.py"), "wait-open", "DEV-100-01", "--kind", "task_cancel"],
                         cwd=worktree, env={**os.environ, "LEDGER_CYCLE_ID": "CYC-other"}, capture_output=True, encoding="utf-8")
    assert own.returncode == 0, own.stderr                                       # cycle が起動した子（自分の目印の ID）は止めない
    assert lock_file(worktree).exists()                                         # ほかの cycle の目印は消さない


@pytest.mark.parametrize("content", ["{壊れた", json.dumps({"cycle_id": "CYC-x", "pid": "abc"})])
def test_a_lock_that_cannot_be_judged_is_treated_as_running(worktree, content):  # noqa: F811
    with_policy(worktree)
    lock_file(worktree).write_text(content, encoding="utf-8")
    r = cycle(worktree, "DEV-100-01")
    assert (r.returncode, r.stdout.split(" ", 1)[0]) == (50, "locked") and lock_file(worktree).exists()
    refused = ledger(worktree, "wait-open", "DEV-100-01", "--kind", "task_cancel")     # ほかからの書き込みも止める
    assert refused.returncode == 1 and "cycle が動いています" in refused.stderr, refused.stderr


def test_releasing_leaves_a_lock_that_another_cycle_now_holds(worktree, live_process):  # noqa: F811
    put_lock(worktree, live_process, cycle_id="CYC-another")
    code = ("import sys; sys.path.insert(0, 'tools'); from ledgerlib.domain import cycle_lock; "
            "cycle_lock.release({'cycle_id': 'CYC-mine'})")
    assert subprocess.run([sys.executable, "-c", code], cwd=worktree, capture_output=True).returncode == 0
    assert json.loads(lock_file(worktree).read_text(encoding="utf-8"))["cycle_id"] == "CYC-another"


def test_the_lock_of_a_dead_cycle_is_cleared_and_the_cycle_goes_on(worktree):  # noqa: F811
    put_lock(worktree, DEAD_PID)
    r = cycle(worktree, "DEV-100-01")
    assert r.returncode == 20 and "止まった cycle の目印" in r.stderr and not lock_file(worktree).exists()


def test_a_killed_cycle_is_noticed_and_goes_on_after_recover(worktree):  # noqa: F811
    pid_file = worktree.parent / f"{worktree.name}-child.pid"
    env = {**os.environ, "FAKE_LOG": str(worktree.parent / f"{worktree.name}-fake.json"), "FAKE_CLAUDE_HANG": str(pid_file),
           "LEDGER_CYCLE_LAUNCHER": str(worktree / "driver.py"), "LEDGER_NOTIFY_LOG": str(worktree.parent / "notify.jsonl")}
    first = subprocess.Popen([sys.executable, str(worktree / "tools" / "ledger.py"), "cycle", "DEV-100-01"], cwd=worktree, env=env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(300):                                     # 固まる claude（の代わり）が起動するまで
            if pid_file.exists() and pid_file.read_text(encoding="utf-8").strip():
                break
            time.sleep(0.1)
        else:
            raise AssertionError("偽の claude が起動しませんでした")
        assert json.loads(lock_file(worktree).read_text(encoding="utf-8"))["pid"] == first.pid
        second = cycle(worktree, "DEV-100-01")
        assert (second.returncode, second.stdout.split(" ", 1)[0]) == (50, "locked"), second.stdout + second.stderr

        kill(first.pid, tree=True)                               # 本物の強制終了（後始末の処理は動かない）
        kill(int(pid_file.read_text(encoding="utf-8")))
        assert not alive(first.pid) and lock_file(worktree).exists()

        after = cycle(worktree, "DEV-100-01")                    # 目印を片付け、Task の枝の上・running のままなので前提で止まる
        assert (after.returncode, after.stdout.split(" ", 1)[0]) == (40, "precondition"), after.stdout + after.stderr
        assert "止まった cycle の目印" in after.stderr and not lock_file(worktree).exists()

        assert ledger(worktree, "recover", "DEV-100-01").returncode == 0     # 人が戻す（cycle は recover を呼ばない）
        git(worktree, "switch", "-q", "main")
        git(worktree, "add", "-A", "ledger")
        git(worktree, "commit", "-q", "-m", "recover の記録")
        resumed = cycle(worktree, "DEV-100-01")                  # 続きから回る（固まらない偽物で、不合格まで）
        assert (resumed.returncode, resumed.stdout.split(" ", 1)[0]) == (20, "task_failed"), resumed.stdout + resumed.stderr
        assert_clean_on_main(worktree)
    finally:
        kill(first.pid, tree=True)
        if pid_file.exists() and pid_file.read_text(encoding="utf-8").strip():
            kill(int(pid_file.read_text(encoding="utf-8")))
