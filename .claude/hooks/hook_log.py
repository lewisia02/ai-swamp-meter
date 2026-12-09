"""Hookの記録（runs/hook_log.jsonl）を書く共通の部品。enforce_scope.py・protect_skeleton_plan.py が使う。

- 1件を、ファイルに鍵を掛けて、1回の書き込みで書く。Write・Editでは2つのHookが同時に動き、同じファイルに追記する。
  ファイルを開いて文字列で書くと、1件が分かれて書かれ、もう一方の書き込みと混ざって行が壊れる。
  Windowsの追記（O_APPEND）は「末尾へ移ってから書く」が一体でないため、鍵が無いと互いに上書きして行が消える。
  鍵を取れない（MAX_LOCK_WAIT秒）ときは、その1件を捨てる（Hookの判定を待たせない）。
  1件は MAX_RECORD_BYTES 以下に切り詰める。
- 秘密の値を伏せる（接続文字列のパスワード・`PASSWORD=`・`TOKEN=`・`Bearer` 等）。
- 通した判定（allow）は、判定したコマンド・パスの先頭 ALLOW_SUMMARY_CHARS 文字だけを残す。
  拒否・確認・警告（deny・ask・warn）は、MAX_JUDGED_CHARS 文字まで残す。
- ファイルが ROTATE_BYTES を超えたら、`hook_log.<日時>.jsonl` に名前を変える。名前を変えたものは
  KEEP_ROTATED 個まで残し、それより古いものは消す。
- 出力先は、ENFORCE_SCOPE_LOG_DIR（テスト・模擬実行が実運用の記録を汚さないための逃がし先）、
  無ければ CLAUDE_PROJECT_DIR、無ければ入力の cwd の下の runs/。
- 記録に失敗しても、Hookの判定は止めない（例外は外へ出さない）。
- ヘッドレスの Worker の判定には、実行中の Task の ID（環境変数 LEDGER_TASK_ID。ledger.py run が渡す）を残す。
  止まった記録の集計（ledger.py stop-stats）が、Task・Feature ごとの拒否の回数を数える。それ以外は null。
- 入力の cwd（判定したときの作業場所）を残す。シェルの書き込み先の相対パスを、どこを基準に読んだかを後から確かめるため。
"""
from __future__ import annotations

import datetime
import json
import os
import pathlib
import re
import time

LOG_NAME = "hook_log.jsonl"
MAX_RECORD_BYTES = 3500
MAX_JUDGED_CHARS = 1500
ALLOW_SUMMARY_CHARS = 120
ROTATE_BYTES = 5 * 1024 * 1024
KEEP_ROTATED = 5
MAX_LOCK_WAIT = 2.0

_SECRET_PATTERNS = [
    # 接続文字列の利用者名:パスワード@（postgresql://user:pw@host 等）
    (re.compile(r"(://[^/\s:@'\"]+:)[^@\s/'\"]+@"), r"\1***@"),
    # PASSWORD=・PGPASSWORD=・SECRET:・API_KEY= 等の値
    (re.compile(r"(?i)\b([A-Z0-9_]*(?:PASSWORD|PASSWD|SECRET|TOKEN|API_?KEY|ACCESS_?KEY|PRIVATE_?KEY)[A-Z0-9_]*)"
                r"(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|[^\s;&|\"']+)"), r"\1\2***"),
    (re.compile(r"(?i)(\bBearer\s+)[A-Za-z0-9._~+/=-]+"), r"\1***"),
    # コマンドの引数（--password x・--superpassword=x・--api-key x 等）
    (re.compile(r"(?i)(\s--?[A-Za-z0-9-]*(?:password|passwd|secret|token|api-?key)[A-Za-z0-9-]*)(=|\s+)(\"[^\"]*\"|'[^']*'|[^\s;&|]+)"),
     r"\1\2***"),
    # SQL の PASSWORD 'x'（CREATE ROLE … PASSWORD 'x' 等）
    (re.compile(r"(?i)(\bPASSWORD\s+)('[^']*'|\"[^\"]*\")"), r"\1'***'"),
]


def mask_secrets(text: str) -> str:
    for pattern, replacement in _SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def log_dir(data: dict) -> pathlib.Path:
    root = os.environ.get("ENFORCE_SCOPE_LOG_DIR") or os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or "."
    return pathlib.Path(root) / "runs"


def _rotate(directory: pathlib.Path) -> None:
    path = directory / LOG_NAME
    try:
        if path.stat().st_size <= ROTATE_BYTES:
            return
    except FileNotFoundError:
        return
    # 名前は時刻の順に並ぶようにし、同じ秒に何度入れ替えても重ならないようにマイクロ秒まで入れる
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    try:
        os.replace(path, directory / f"hook_log.{stamp}-{os.getpid()}.jsonl")
    except OSError:
        return   # 同時に動いた別のHookが先に名前を変えた、または書き込み中で名前を変えられない
    rotated = sorted(directory.glob("hook_log.*.jsonl"))
    for old in rotated[:-KEEP_ROTATED]:
        try:
            old.unlink()
        except OSError:
            pass


def _append_locked(path: pathlib.Path, data: bytes) -> None:
    """ファイルの先頭1バイトに鍵を掛けてから、末尾に1回で書く。鍵を取れなければ OSError。"""
    fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o644)
    try:
        if os.name == "nt":
            import msvcrt
            deadline = time.monotonic() + MAX_LOCK_WAIT
            os.lseek(fd, 0, os.SEEK_SET)
            while True:
                try:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() > deadline:
                        raise
                    time.sleep(0.005)
            try:
                os.lseek(fd, 0, os.SEEK_END)
                os.write(fd, data)
            finally:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                os.write(fd, data)
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _clip(text: str | None, limit: int) -> str | None:
    if text is None:
        return None
    text = mask_secrets(str(text))
    return text if len(text) <= limit else text[:limit] + f"…（{len(text)}文字）"


def write_record(data: dict, hook: str, judged: str | None, decision: str, reason: str | None = None,
                 rule: str | None = None) -> None:
    """1件を記録する。judged は判定したコマンド・パス。rule は当たった規則の id（policy.yaml）。"""
    try:
        directory = log_dir(data)
        directory.mkdir(parents=True, exist_ok=True)
        _rotate(directory)
        record = {
            "time": datetime.datetime.now().isoformat(timespec="seconds"),
            "hook": hook,
            "tool_name": data.get("tool_name"),
            "agent_type": data.get("agent_type"),
            "agent_id": data.get("agent_id"),
            "task_id": os.environ.get("LEDGER_TASK_ID") or None,
            "cwd": data.get("cwd"),
            "judged_path": _clip(judged, ALLOW_SUMMARY_CHARS if decision == "allow" else MAX_JUDGED_CHARS),
            "decision": decision,
            "rule": rule,
            "reason": _clip(reason, MAX_JUDGED_CHARS),
        }
        line = json.dumps(record, ensure_ascii=False).encode("utf-8")
        if len(line) > MAX_RECORD_BYTES:
            record["judged_path"] = _clip(judged, ALLOW_SUMMARY_CHARS)
            record["reason"] = _clip(reason, ALLOW_SUMMARY_CHARS)
            line = json.dumps(record, ensure_ascii=False).encode("utf-8")
            if len(line) > MAX_RECORD_BYTES:   # それでも長い（ほかの欄が長い）ときは、判定の中身を落とす
                record["judged_path"] = record["reason"] = None
                line = json.dumps(record, ensure_ascii=False).encode("utf-8")
        _append_locked(directory / LOG_NAME, line + b"\n")
    except Exception:  # noqa: BLE001  記録の失敗で、Hook の判定を変えない
        pass
