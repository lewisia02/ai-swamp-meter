"""run の実行中の目印（gitの設定）と、止まった実行の見分け方。

run は、実行記録とTaskを running にする前に、gitの設定（端末ごと・コミットされない）に「<実行記録のID>:<ledger.py のpid>:<claude のpid>」
を書き、状態を書き戻した後に消す。ledger.py が強制終了・端末の終了で止まると、目印が残る。目印のpidがどちらも動いていなければ、
その実行は止まっている（ledger.py が止まっても、claude が動いていれば Worker はまだ書いているため、止まったとはみなさない）。
"""
from __future__ import annotations

from ledgerlib.gitops import _git_config_get, _git_out, _pid_alive
from ledgerlib.store import _all_entities

_RUN_MARKER_KEY = "ledger.runmarker"


def _run_marker() -> dict | None:
    """目印を読む。無ければ None。claude をまだ起動していなければ worker_pid は None。
    git で読めないときは GitReadError（「無い」と読むと、実行中の run に重ねて始める・止まった run を見逃すため）。"""
    value = _git_config_get(_RUN_MARKER_KEY)
    if not value:
        return None
    execution_id, _, rest = value.partition(":")
    runner, _, worker = rest.partition(":")
    return {"execution_id": execution_id,
            "runner_pid": int(runner) if runner.isdigit() else None,
            "worker_pid": int(worker) if worker.isdigit() else None}


def _set_run_marker(execution_id: str, runner_pid: int, worker_pid: int | None = None) -> bool:
    value = f"{execution_id}:{runner_pid}:{worker_pid if worker_pid and worker_pid > 0 else '-'}"
    return _git_out("config", "--local", _RUN_MARKER_KEY, value).returncode == 0


def _clear_run_marker() -> None:
    _git_out("config", "--local", "--unset", _RUN_MARKER_KEY)


def _alive_pids(marker: dict) -> list[int]:
    """目印のpidのうち、動いているもの（判定できないときは、動いているとみなす：_pid_alive）。"""
    return [pid for pid in (marker.get("runner_pid"), marker.get("worker_pid")) if pid and _pid_alive(pid)]


# _running_executions の state の表示（ボードの「実行中」の節・進み具合の画面の実行の警告）
_RUNNING_STATE_LABELS = {
    "running": "実行中（この端末）",
    "stopped": "途中で止まった（ledger.py・claude のプロセスが動いていない）。`ledger.py recover {task}` で確かめて戻す",
    "no_marker": "running だが、この端末に実行中の目印が無い（別の端末で実行中か、目印を書く前の版で止まった）。"
                 "どこでも動いていないと確かめたら `ledger.py recover {task} --force`",
}


def _running_executions() -> list[dict]:
    """status が running の実行記録と、その見分け（state）。
    state：running＝この端末で動いている、stopped＝目印のプロセスがどれも動いていない（止まった）、
    no_marker＝目印が無い（別の端末で実行中か、目印を書く前の版で止まったもの。この端末からは判定できない）。"""
    marker = _run_marker()
    found = []
    for execution in sorted(_all_entities("execution"), key=lambda e: e.get("execution_id", "")):
        if execution.get("status") != "running":
            continue
        if marker and marker["execution_id"] == execution.get("execution_id"):
            alive = _alive_pids(marker)
            found.append({"execution": execution, "state": "running" if alive else "stopped", "alive_pids": alive})
        else:
            found.append({"execution": execution, "state": "no_marker", "alive_pids": []})
    return found


def _run_guard() -> str | None:
    """どの ledger.py のコマンドも、最初に、止まった run が残っていないかを確かめる。自動では戻さず、知らせる
    （Workerの変更が作業ツリーに残っていることがあり、捨てるか使うかは人が決めるため）。
    目印の実行が既に running でなく、目印のプロセスも動いていなければ（書き戻した後、目印を消す前に止まった）、目印だけを消す。"""
    marker = _run_marker()
    if not marker:
        return None
    running = [r for r in _running_executions() if r["execution"].get("execution_id") == marker["execution_id"]]
    if not running:
        if not _alive_pids(marker):     # 動いていれば、running にする直前（目印を書いた後）なので消さない
            _clear_run_marker()
        return None
    if running[0]["state"] != "stopped":
        return None
    task_id = running[0]["execution"].get("task_id")
    return (f"注意: {marker['execution_id']}（Task {task_id}）の run が途中で止まっています（ledger.py・claude のプロセスが動いていません）。"
            f"Task と実行記録が running のまま残っています。`python tools/ledger.py recover {task_id}` で確かめて、戻してください")
