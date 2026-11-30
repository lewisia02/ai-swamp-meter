"""ヘッドレスの起動が終わるたびに、その1回分を Application Insights へ送る（実行した端末の人が、その場で送る）。

`ledger.py` の入口が `register()` を呼ぶ。台帳のコード（`ledgerlib`）は、この送信の道具を知らない
（`ledgerlib/agents/run_end.py` の中立の呼び出し口に、ここで関数を登録する）。

送る条件：接続文字列（`APPLICATIONINSIGHTS_CONNECTION_STRING`）が登録されていること。無い・空のときは、何も送らず、何も出さない。
あわせて、作業ツリー直下の `.env.telemetry` に `TELEMETRY_SEND_FROM_HERE=true` と書いてあること（`export_telemetry.sends_from_here`）。
書いていなければ送らず、プロセスにつき1回だけ、送っていないことと書き方を知らせる（実験用の複製から本物の送信先へ送らないため）。
`project_scope.yaml` の `telemetry.send` が false（定義書 1.12 で送らないと決めた案件）なら、接続文字列があっても送らない。
`ledger.py check-env` には、`telemetry.send` が true の案件だけ、送るための準備の確認（`export_telemetry.py check`）を足す。
接続文字列の読み先と優先順は `export_telemetry.py`（環境変数 → ホーム直下 → ワークスペース直下の `.env.telemetry` → `.env`）。
送れなかったとき・送信器が作れないときも、実行の結果は変えない（型名を1行出す）。送れなかった分は、あとで
`export_telemetry.py export --include-executions` で補充できる（同じ鍵は二重に送らない）。
中断（Ctrl+C）・recover で止めた実行は、結果を持たないので送らない。

送信器は1つのプロセスにつき1回だけ作り、プロセスの終わりに閉じる（`loop`・`cycle` は1つのプロセスで何度も実行する）。
"""
from __future__ import annotations

import atexit
import os
import sys
from pathlib import Path
from typing import Any

import export_telemetry as et
from ledgerlib.agents import run_end
from ledgerlib.checks import environment
from ledgerlib.paths import REPO_ROOT

CONNECTION_STRING_ENV = "APPLICATIONINSIGHTS_CONNECTION_STRING"
#: 実行の終了時の送り切りの待ち時間（ミリ秒）。通信が詰まっても、実行の後ろで止まる時間を短く保つ（まとめて送る `export` は30秒）
RUN_END_FLUSH_TIMEOUT_MILLIS = 10000

_state: dict[str, Any] = {"settings_loaded": False, "sender": None, "not_from_here_noted": False}


def _connection_string(root: Path) -> str:
    """登録されている接続文字列（無い・空・空白だけなら空文字）。設定ファイルは、プロセスにつき1回だけ読む。"""
    if not _state["settings_loaded"]:
        et.load_settings(root)
        _state["settings_loaded"] = True
    return os.environ.get(CONNECTION_STRING_ENV, "").strip()


def _new_sender(connection_string: str) -> et.AzureMonitorSender:
    return et.AzureMonitorSender(connection_string, flush_timeout_millis=RUN_END_FLUSH_TIMEOUT_MILLIS)


def _sender(connection_string: str) -> et.AzureMonitorSender:
    """送信器（プロセスにつき1つ。作ったら、プロセスの終わりに閉じる）。"""
    if _state["sender"] is None:
        _state["sender"] = _new_sender(connection_string)
        atexit.register(_close_sender)
    return _state["sender"]


def _close_sender() -> None:
    sender = _state["sender"]
    _state["sender"] = None
    if sender is not None:
        sender.close()


def send_run_end(kind: str, record: dict, stem: str = "", root: Path = REPO_ROOT) -> None:
    """1回分の起動の結果を送る。失敗しても例外にしない（型名を1行出す）。"""
    try:
        if et.send_setting(root) is False:      # 定義書 1.12 で送らないと決めた案件（接続文字列が端末にあっても送らない）
            return
        connection_string = _connection_string(root)
        if not connection_string:
            return
        if not et.sends_from_here(root):        # 実験用の複製（worktree・clone）からは送らない。接続文字列があるので、黙らずに1回知らせる
            if not _state.get("not_from_here_noted"):
                _state["not_from_here_noted"] = True
                print(f"開発の記録：この作業ツリーからは送っていません。{et.SEND_FROM_HERE_FIX}", file=sys.stderr)
            return
        event = et.run_end_event(root, kind, record, stem)
        if event is None:
            return
        sent = et.send_pending(root, [event], _sender(connection_string))
    except Exception as exc:  # noqa: BLE001  付随の送信の境界。実行の結果を守る。メッセージは出さない（接続文字列を含みうる）
        print(f"開発の記録：送れませんでした（{type(exc).__name__}）。実行の結果は変わりません。"
              "あとで `export_telemetry.py export --include-executions` で補充できます", file=sys.stderr)
        return
    if sent:
        print("開発の記録：1件送りました")


CHECK_NAME = "開発の記録の送信（project_scope.yaml の telemetry.send: true）"
CHECK_FIX = ("接続文字列はホーム直下の .env.telemetry に書く（リポジトリ・定義書には書かない）。"
             "部品は pip install -r tools/requirements-telemetry.txt。送らないと決めたら、定義書 1.12 と telemetry.send を false に直す")


def env_check_items(scope: dict, root: Path = REPO_ROOT) -> tuple[list[dict], list[tuple[str, str, str]]]:
    """ledger.py check-env に足す確認：送ると決めた案件だけ、送るための準備が揃っているか（export_telemetry.py check）。"""
    telemetry = scope.get("telemetry")
    if telemetry is None:
        return [], []
    send = telemetry.get("send") if isinstance(telemetry, dict) else "（形が違う）"
    if send is None or send is False:
        return [], []
    if send is not True:
        return [], [(CHECK_NAME, "telemetry.send は true か false にしてください", CHECK_FIX)]
    item = {"name": CHECK_NAME, "cwd": ".", "timeout": 60, "fix": CHECK_FIX,
            "run": [sys.executable, str(Path(et.__file__).resolve()), "--root", str(root), "check"]}
    return [item], []


def register() -> None:
    """`ledgerlib` の「実行が終わった」呼び出し口に送る関数を、check-env の呼び出し口に送る準備の確認を、登録する。"""
    run_end.register_run_end_handler(send_run_end)
    environment.register_env_check_provider(env_check_items)
