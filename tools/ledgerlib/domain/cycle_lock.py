"""cycle の作業コピー単位のロック（目印のファイル）。層2。

cycle は、始めに作業コピーの git のフォルダ（git rev-parse --git-dir。worktree では .git/worktrees/<名前>/）に目印のファイルを
排他的に作り、終わりに消す。git の設定（--local）は worktree の間で共有されるので使わない。目印がある間は、2本目の cycle は待たずに
止まり、人・メインの ledger.py の書き込みのコマンドも止まる。cycle が起動した子の ledger.py には、環境変数で自分の目印の ID を渡し、
止めない。目印の pid が動いていなければ、止まった cycle の残りとして消す（Task が running のまま残っていれば、cycle の判定が
`recover` で戻すよう案内して止まる）。
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from ledgerlib.gitops import _git_text, _pid_alive
from ledgerlib.paths import REPO_ROOT

LOCK_NAME = "ledger-cycle.lock"
CYCLE_ID_ENV = "LEDGER_CYCLE_ID"     # cycle が起動した子の ledger.py に渡す、自分の目印の ID


def lock_path() -> Path | None:
    """この作業コピーの目印のファイルの場所。git の作業ツリーでなければ None。"""
    rc, out = _git_text("rev-parse", "--git-dir")
    if rc != 0 or not out.strip():
        return None
    git_dir = Path(out.strip())
    return (git_dir if git_dir.is_absolute() else REPO_ROOT / git_dir) / LOCK_NAME


def read_lock(path: Path | None = None) -> dict | None:
    path = path or lock_path()
    if path is None or not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"cycle_id": "?", "pid": None}             # 読めない目印は、動いているかを判定できないものとして扱う
    return data if isinstance(data, dict) else {"cycle_id": "?", "pid": None}


def _alive(lock: dict) -> bool:
    pid = lock.get("pid")
    return not isinstance(pid, int) or _pid_alive(pid)   # pid を読めないときは、動いているとみなす（消さない側に倒す）


def acquire(task_id: str, feature_id: str, kind: str = "cycle") -> tuple[dict | None, str]:
    """目印を排他的に作る。(目印, 一言)。目印が None なら、ほかの cycle が動いている（一言がその知らせ）。
    動いていない cycle の目印が残っていれば消してから作り、一言でそれを知らせる。kind は目印を持つコマンド（cycle・loop。
    loop は開始から終わりまで1つの目印を持ち、中で回す cycle は目印を作り直さない）。"""
    path = lock_path()
    if path is None:
        return None, "git の作業ツリーではないので、cycle の目印を置けません"
    note = ""
    for _ in range(2):
        lock = {"cycle_id": f"CYC-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')}-{os.getpid()}",
                "kind": kind, "task_id": task_id, "feature_id": feature_id, "pid": os.getpid(),
                "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        try:
            with path.open("x", encoding="utf-8") as f:
                json.dump(lock, f, ensure_ascii=False)
            return lock, note
        except FileExistsError:
            other = read_lock(path) or {}
            if _alive(other):
                return None, (f"この作業コピーで cycle が動いています（{other.get('task_id', '?')}・pid {other.get('pid')}・"
                              f"{other.get('started_at', '?')} から）")
            path.unlink(missing_ok=True)
            note = f"止まった cycle の目印（{other.get('task_id', '?')}・pid {other.get('pid')}）を消しました"
    return None, "cycle の目印を作れません（作ると同時に、ほかの cycle が作りました）"


def release(lock: dict) -> None:
    """自分の目印だけを消す（ほかの cycle の目印は消さない）。"""
    path = lock_path()
    if path is not None and (read_lock(path) or {}).get("cycle_id") == lock.get("cycle_id"):
        path.unlink(missing_ok=True)


def write_refusal(command: str, writing: bool) -> str | None:
    """動いている cycle の目印があるとき、ほかから打たれた書き込みのコマンドを止める理由。cycle・loop 自身（目印を取れずに locked で
    止まる）と、cycle が起動した子は止めない。"""
    if not writing or command in ("cycle", "loop"):
        return None
    lock = read_lock()
    if not lock or os.environ.get(CYCLE_ID_ENV) == lock.get("cycle_id") or not _alive(lock):
        return None
    return (f"{command} は実行しません。この作業コピーで cycle が動いています（{lock.get('task_id', '?')}・pid {lock.get('pid')}）。"
            "cycle が止まってから打ってください（ループの実行中は、その作業コピーで作業しない）")
