# 途中で止まった run（ledger.py の強制終了・端末の終了）の見つけ方と、recover での戻し方の回帰テスト。
#
# run は、running にする前に gitの設定に実行中の目印（実行記録のID・ledger.py のpid・claude のpid）を書き、書き戻した後に消す。
# 強制終了では書き戻しも目印の削除も動かないため、目印が残り、そのpidがどれも動いていなければ「止まった」と分かる。
# 止まった実行は自動では戻さず、知らせる（Workerの変更が作業ツリーに残っていることがあるため）。戻すのは recover。
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

import yaml

from test_blind_worker_phase2_hide import HIDDEN, exists, fake_log, git, repo, run_fake  # noqa: F401  repo は fixture

EXEC = "EXEC-DEV-100-01-01"
DEAD_PID = 2_000_000_000          # 動いていないpid


def ledger(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(root / "tools" / "ledger.py"), *args], cwd=root, capture_output=True,
                          encoding="utf-8", errors="replace")


def status(root: Path, rel: str) -> dict:
    return yaml.safe_load((root / "ledger" / rel).read_text(encoding="utf-8"))


def marker(root: Path) -> str:
    return git(root, "config", "--get", "ledger.runmarker").stdout.strip()


def alive(pid: int) -> bool:
    if sys.platform == "win32":
        return str(pid) in subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True,
                                          encoding="utf-8", errors="replace").stdout
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def kill(pid: int, tree: bool = False) -> None:
    """強制終了（後始末の処理は動かない）。tree=False は、そのプロセスだけ（起動した子は残る）。"""
    if sys.platform == "win32":
        subprocess.run(["taskkill", *(["/T"] if tree else []), "/F", "/PID", str(pid)], capture_output=True)
    else:
        try:
            os.killpg(pid, signal.SIGKILL) if tree else os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    for _ in range(50):
        if not alive(pid):
            return
        time.sleep(0.1)


def leave_running(root: Path, run_marker: str | None, base: str | None = None) -> None:
    """止まった run の跡を作る（実行記録とTaskが running。目印は渡したものを書く）。base は実装前のコミット（既定はいまのHEAD）。"""
    task = status(root, "tasks/DEV-100-01.yaml")
    task["status"] = "running"
    (root / "ledger" / "tasks" / "DEV-100-01.yaml").write_text(yaml.safe_dump(task, allow_unicode=True, sort_keys=False), encoding="utf-8")
    execution = {"execution_id": EXEC, "task_id": "DEV-100-01", "attempt": 1, "base_revision": base or git(root, "rev-parse", "--short", "HEAD").stdout.strip(),
                 "base_branch": "main", "plan_version": None, "status": "running", "execution_mode": "headless",
                 "started_at": "2026-10-14T10:00:00+09:00", "runner_pid": DEAD_PID}
    (root / "ledger" / "executions").mkdir(parents=True, exist_ok=True)
    (root / "ledger" / "executions" / f"{EXEC}.yaml").write_text(yaml.safe_dump(execution, allow_unicode=True, sort_keys=False), encoding="utf-8")
    if run_marker:
        git(root, "config", "--local", "ledger.runmarker", run_marker)


# ---------- 目印を書く・消す ----------

def test_run_writes_the_marker_while_running_and_clears_it_after(repo):
    result = run_fake(repo)
    assert result.returncode == 0, result.stderr
    assert fake_log(repo)["run_marker"].startswith(f"{EXEC}:"), fake_log(repo)      # Workerの実行中は目印がある
    assert marker(repo) == ""                                                       # 書き戻した後に消える
    execution = status(repo, f"executions/{EXEC}.yaml")
    assert isinstance(execution["runner_pid"], int) and execution["runner_pid"] > 0


def test_an_interrupted_run_that_wrote_itself_back_leaves_no_marker(repo):
    result = run_fake(repo, FAKE_RAISE="KeyboardInterrupt")
    assert "ready に戻しました" in result.stderr, result.stderr
    assert marker(repo) == ""


# ---------- 本物の強制終了 ----------

def test_a_killed_run_is_found_and_recovered_but_not_while_claude_still_runs(repo):
    pid_file = repo.parent / f"{repo.name}-child.pid"
    env = dict(os.environ, FAKE_LOG=str(repo / "fake.json"), FAKE_CLAUDE_HANG=str(pid_file))
    driver = subprocess.Popen([sys.executable, str(repo / "driver.py"), str(repo), "run", "DEV-100-01"], cwd=repo, env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(300):                                # 固まる claude（の代わり）が孫を起動するまで
            if pid_file.exists() and pid_file.read_text(encoding="utf-8").strip():
                break
            time.sleep(0.1)
        else:
            raise AssertionError("偽の claude が起動しませんでした")
        execution = status(repo, f"executions/{EXEC}.yaml")
        runner, worker = execution["runner_pid"], execution["worker_pid"]
        assert execution["status"] == "running" and alive(runner) and alive(worker)
        assert marker(repo) == f"{EXEC}:{runner}:{worker}", marker(repo)

        # ledger.py だけを強制終了する（書き戻しは動かない）。claude はまだ動いているので、止まったとはみなさない
        kill(runner)
        assert not alive(runner) and alive(worker)
        shown = ledger(repo, "show", "task", "DEV-100-01")
        assert "途中で止まっています" not in shown.stderr, shown.stderr
        refused = ledger(repo, "recover", "DEV-100-01")
        assert refused.returncode == 1 and "まだ動いています" in refused.stderr and str(worker) in refused.stderr

        # claude も止まると、どのコマンドでも知らせる（自動では戻さない）
        kill(worker, tree=True)
        shown = ledger(repo, "show", "task", "DEV-100-01")
        assert "途中で止まっています" in shown.stderr and "recover DEV-100-01" in shown.stderr, shown.stderr
        assert status(repo, "tasks/DEV-100-01.yaml")["status"] == "running"
        for rel in HIDDEN:                                  # 外したテストは、テストを外す側の確認が戻す
            assert exists(repo, rel), rel
        again = ledger(repo, "run", "DEV-100-01")              # 戻すまで、もう一度 run はできない（Taskが running のまま）
        assert again.returncode == 1 and "recover DEV-100-01" in again.stderr, again.stderr

        recovered = ledger(repo, "recover", "DEV-100-01")
        assert recovered.returncode == 0, recovered.stderr
        execution = status(repo, f"executions/{EXEC}.yaml")
        assert execution["status"] == "failed" and execution["finished_at"]
        assert execution["excluded_from_attempts"] is True and execution["excluded_reason"].startswith("人が止めた中断")
        assert status(repo, "tasks/DEV-100-01.yaml")["status"] == "ready"
        assert marker(repo) == ""
        assert "作業ツリーには触っていません" in recovered.stdout and "--base-revision" in recovered.stdout
        assert "途中で止まっています" not in ledger(repo, "show", "task", "DEV-100-01").stderr
    finally:
        kill(driver.pid, tree=True)
        if pid_file.exists():
            kill(int(pid_file.read_text(encoding="utf-8")))


def test_recover_shows_the_worker_changes_and_commits_but_does_not_touch_them(repo):
    base = git(repo, "rev-parse", "--short", "HEAD").stdout.strip()
    git(repo, "checkout", "-q", "-b", "feature/DEV-100-01")
    (repo / "src" / "backend" / "app" / "a.py").write_text("x = 1\n", encoding="utf-8")
    git(repo, "commit", "-q", "-am", "DEV-100-01: 途中のコミット")
    (repo / "src" / "backend" / "app" / "b.py").write_text("y = 2\n", encoding="utf-8")      # 未コミット
    leave_running(repo, f"{EXEC}:{DEAD_PID}:-", base=base)

    result = ledger(repo, "recover", "DEV-100-01")

    assert result.returncode == 0, result.stderr
    out = result.stdout
    assert "src/backend/app/b.py" in out and "途中のコミット" in out and f"--base-revision {base}" in out
    assert "ledger/tasks" not in out and "ledger/executions" not in out          # 台帳の変更（recover が書いた）は、Workerの変更に数えない
    assert (repo / "src" / "backend" / "app" / "b.py").exists()                   # 作業ツリーはそのまま
    assert git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip() == "feature/DEV-100-01"


# ---------- 「捨てる」の案内を、そのとおりに打つ ----------

GIT_ID = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}


def discard_steps(out: str) -> list[list[str]]:
    """recover の出力の「捨てる」の手順ごとに、`…` で囲んだコマンドを取り出す。"""
    section = out.split("  捨てる：")[1].split("  使う：")[0]
    return [re.findall(r"`([^`]+)`", line) for line in section.splitlines() if line.strip()]


def follow_discard_steps(root: Path, out: str) -> None:
    """案内のコマンドを順に打つ。run は後で偽の Worker で流すので打たない。退避用の枝を消す最後の手順も打たない（残ることを確かめる）。"""
    for commands in discard_steps(out):
        for command in commands:
            if command.startswith("python tools/ledger.py run") or command.startswith("git branch -D recover/"):
                continue
            done = subprocess.run(shlex.split(command), cwd=root, capture_output=True, encoding="utf-8", errors="replace",
                                  env=dict(os.environ, **GIT_ID))
            assert done.returncode == 0, f"{command}: {done.stderr}"


def test_following_the_discard_steps_keeps_the_worker_changes_and_lets_run_start_again(repo):
    base = git(repo, "rev-parse", "--short", "HEAD").stdout.strip()
    git(repo, "checkout", "-q", "-b", "feature/DEV-100-01")
    (repo / "src" / "backend" / "app" / "a.py").write_text("x = 1\n", encoding="utf-8")
    git(repo, "commit", "-q", "-am", "DEV-100-01: 途中のコミット")
    (repo / "src" / "backend" / "app" / "b.py").write_text("y = 2\n", encoding="utf-8")      # 未コミット（追跡外）
    leave_running(repo, f"{EXEC}:{DEAD_PID}:-", base=base)

    result = ledger(repo, "recover", "DEV-100-01")
    assert result.returncode == 0, result.stderr
    assert "stash" not in result.stdout                                             # 同じ作業ツリーの別のセッションの変更まで動かすため使わない
    follow_discard_steps(repo, result.stdout)

    keep = f"recover/{EXEC}"
    assert git(repo, "branch", "--show-current").stdout.strip() == "main"
    assert git(repo, "status", "--porcelain").stdout == ""                          # run の前提（作業ツリーがきれい）
    assert git(repo, "show", f"{keep}:src/backend/app/b.py").stdout == "y = 2\n"    # 未コミットだった変更も、コミットも残る
    assert "途中のコミット" in git(repo, "log", "--oneline", keep).stdout
    assert git(repo, "show", f"{keep}:ledger/tasks/DEV-100-01.yaml").returncode == 0
    assert git(repo, "diff", "--quiet", "main", keep, "--", "ledger").returncode != 0   # 台帳の変更は退避用の枝に入れず、主ブランチへ
    assert yaml.safe_load(git(repo, "show", "main:ledger/tasks/DEV-100-01.yaml").stdout)["status"] == "ready"
    assert git(repo, "rev-parse", "--verify", "--quiet", "refs/heads/feature/DEV-100-01").returncode == 1

    again = run_fake(repo)                                                          # 主ブランチの先頭から、Task の枝を作り直して動く
    assert again.returncode == 0 and "載せ直して" not in again.stderr, again.stderr
    assert not (repo / "src" / "backend" / "app" / "b.py").exists()                 # 捨てた変更は戻ってこない


def test_with_nothing_left_the_discard_steps_only_commit_the_ledger_and_remove_the_branch(repo):
    base = git(repo, "rev-parse", "--short", "HEAD").stdout.strip()
    git(repo, "checkout", "-q", "-b", "feature/DEV-100-01")                         # run が枝を作った直後に止まった
    leave_running(repo, f"{EXEC}:{DEAD_PID}:-", base=base)

    result = ledger(repo, "recover", "DEV-100-01")
    assert result.returncode == 0, result.stderr
    commands = [c for step in discard_steps(result.stdout) for c in step]
    assert not any(c.startswith("git switch -c") for c in commands), commands      # 残すものが無いので、退避用の枝は作らない
    assert "git branch -d feature/DEV-100-01" in commands, commands                 # 統合済みなので -d（確認なしで消せる）
    follow_discard_steps(repo, result.stdout)

    assert git(repo, "status", "--porcelain").stdout == ""
    assert git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/recover/{EXEC}").returncode == 1
    again = run_fake(repo)
    assert again.returncode == 0 and "載せ直して" not in again.stderr, again.stderr


# ---------- 目印が無い・残った目印 ----------

def test_a_running_task_without_a_marker_needs_force(repo):
    leave_running(repo, None)
    assert "途中で止まっています" not in ledger(repo, "show", "task", "DEV-100-01").stderr     # 判定できないので、知らせない
    refused = ledger(repo, "recover", "DEV-100-01")
    assert refused.returncode == 1 and "--force" in refused.stderr
    assert status(repo, "tasks/DEV-100-01.yaml")["status"] == "running"
    forced = ledger(repo, "recover", "DEV-100-01", "--force")
    assert forced.returncode == 0, forced.stderr
    assert status(repo, "tasks/DEV-100-01.yaml")["status"] == "ready"
    assert status(repo, f"executions/{EXEC}.yaml")["excluded_from_attempts"] is True


def test_recover_refuses_a_task_that_is_not_running(repo):
    result = ledger(repo, "recover", "DEV-100-01")
    assert result.returncode == 1 and "running のまま残った Task だけ" in result.stderr


def test_a_leftover_marker_of_a_finished_run_is_removed_quietly(repo):
    git(repo, "config", "--local", "ledger.runmarker", f"{EXEC}:{DEAD_PID}:-")     # 書き戻した後、目印を消す前に止まった
    shown = ledger(repo, "show", "task", "DEV-100-01")
    assert shown.returncode == 0 and "途中で止まっています" not in shown.stderr
    assert marker(repo) == ""


def test_a_marker_of_a_live_process_is_kept_even_before_the_execution_exists(repo):
    # 目印を書いてから running にするまでの間に、別のコマンドが目印を消さない
    git(repo, "config", "--local", "ledger.runmarker", f"{EXEC}:{os.getpid()}:-")
    ledger(repo, "show", "task", "DEV-100-01")
    assert marker(repo) == f"{EXEC}:{os.getpid()}:-"


def test_run_refuses_to_start_while_another_run_is_live(repo):
    git(repo, "config", "--local", "ledger.runmarker", f"EXEC-DEV-100-02-01:{os.getpid()}:-")
    result = ledger(repo, "run", "DEV-100-01")
    assert result.returncode == 1 and "実行中です" in result.stderr, result.stderr


# ---------- board ----------

def test_the_board_lists_running_executions_by_state(repo):
    code =("import sys; sys.path.insert(0, sys.argv[1]); from ledgerlib.reporting.catalog import _running_section; "
            "print('\\n'.join(_running_section()))")
    env = dict(os.environ, PYTHONIOENCODING="utf-8")

    def section() -> str:
        out = subprocess.run([sys.executable, "-c", code, str(repo / "tools")], cwd=repo, capture_output=True,
                             encoding="utf-8", errors="replace", env=env)
        assert out.returncode == 0, out.stderr
        return out.stdout

    assert section() == "\n"                                   # running の実行が無ければ、節を出さない（空の1行）
    leave_running(repo, f"{EXEC}:{DEAD_PID}:-")
    shown = section()
    assert EXEC in shown and "途中で止まった" in shown and "recover DEV-100-01" in shown
    git(repo, "config", "--local", "--unset", "ledger.runmarker")
    shown = section()
    assert "目印が無い" in shown and "--force" in shown
    git(repo, "config", "--local", "ledger.runmarker", f"{EXEC}:{os.getpid()}:-")
    assert "実行中（この端末）" in section()
