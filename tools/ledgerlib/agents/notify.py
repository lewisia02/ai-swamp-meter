"""OS の通知（cycle が止まった・終わったことを、AI の応答や画面に頼らずに知らせる）。

Windows はトースト（PowerShell から Windows の通知の API を呼ぶ。追加のモジュールは使わない）、macOS は osascript、Linux は
notify-send。通知のコマンドが無い・失敗・時間切れでも、呼ぶ側の結果は変えない（何も返さない）。文面は環境変数で渡し、
コマンドの文字列に埋め込まない。ledger_rules.yaml の cycle.notify が false なら出さない。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

from ledgerlib.store import load_rules

NOTIFY_LOG_ENV = "LEDGER_NOTIFY_LOG"     # テスト用：OS に出さず、このファイルに1行ずつ書く
_TIMEOUT_SEC = 15
_WINDOWS_APP_ID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
_WINDOWS_SCRIPT = (
    "$ErrorActionPreference='Stop';"
    "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null;"
    "$t = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
    "$x = $t.GetElementsByTagName('text');"
    "$x.Item(0).AppendChild($t.CreateTextNode($env:LEDGER_NOTIFY_TITLE)) | Out-Null;"
    "$x.Item(1).AppendChild($t.CreateTextNode($env:LEDGER_NOTIFY_BODY)) | Out-Null;"
    "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($env:LEDGER_NOTIFY_APP).Show("
    "[Windows.UI.Notifications.ToastNotification]::new($t))"
)


def _command(title: str, body: str) -> list[str] | None:
    """OS ごとの通知のコマンド（引数のリスト。シェルを通さない）。Windows・macOS は文面を環境変数で渡す。"""
    if sys.platform == "win32":
        exe = shutil.which("powershell")
        return [exe, "-NoProfile", "-NonInteractive", "-Command", _WINDOWS_SCRIPT] if exe else None
    if sys.platform == "darwin":
        exe = shutil.which("osascript")
        return [exe, "-e", "display notification (system attribute \"LEDGER_NOTIFY_BODY\") with title "
                           "(system attribute \"LEDGER_NOTIFY_TITLE\")"] if exe else None
    exe = shutil.which("notify-send")
    return [exe, title, body] if exe else None


def notify(title: str, body: str) -> bool:
    """通知を出す。出せたら True。出せなくても例外にしない。"""
    log = os.environ.get(NOTIFY_LOG_ENV)
    if log:
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps({"title": title, "body": body}, ensure_ascii=False) + "\n")
        return True
    if not ((load_rules().get("cycle") or {}).get("notify", True)):
        return False
    env = {**os.environ, "LEDGER_NOTIFY_TITLE": title, "LEDGER_NOTIFY_BODY": body, "LEDGER_NOTIFY_APP": _WINDOWS_APP_ID}
    cmd = _command(title, body)
    if not cmd:
        return False
    try:
        return subprocess.run(cmd, env=env, capture_output=True, timeout=_TIMEOUT_SEC).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False
