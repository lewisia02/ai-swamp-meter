# 検査のコマンド（completion_checks等）の時間の上限の検査。
#
# pytestがconftestのimportの途中で固まり、validateが終わらなかったことがある。上限を過ぎた検査は、
# Taskの状態・検査の結果の記録を変えずに止める（Workerの実装の誤りとは限らないため）。
import sys
import time
import types
from pathlib import Path

import pytest
from conftest import load_ledger, patch_ledger

ROOT = Path(__file__).resolve().parents[2]
ledger = load_ledger(ROOT / "tools" / "ledger.py", "ledger_under_test_timeout")

SLEEP = [sys.executable, "-c", "import time; time.sleep(60)"]
QUICK = [sys.executable, "-c", "print('ok')"]


def test_timeout_prefers_the_component_then_the_rules_then_the_default(monkeypatch):
    patch_ledger(monkeypatch, ledger, "load_rules", lambda: {"checks": {"timeout_sec": 900}})
    assert ledger._check_timeout({"check_timeouts": {"integration_test": 3600}}, "integration_test") == 3600
    assert ledger._check_timeout({"check_timeouts": {"integration_test": 3600}}, "unit_test") == 900
    patch_ledger(monkeypatch, ledger, "load_rules", lambda: {})
    assert ledger._check_timeout({}, "unit_test") == ledger.DEFAULT_CHECK_TIMEOUT_SEC


def test_the_real_rules_have_a_limit():
    assert int(ledger.load_rules()["checks"]["timeout_sec"]) > 0


def test_a_hanging_check_is_stopped_at_the_limit(tmp_path, capsys):
    component = {"commands": {"lint": SLEEP}, "check_timeouts": {"lint": 1}}
    started = time.monotonic()
    with pytest.raises(ledger.CheckTimeout, match="上限の1秒"):
        ledger._run_check(tmp_path, component, "lint")
    assert time.monotonic() - started < 30
    assert "実行中：lint" in capsys.readouterr().err  # 途中経過は標準エラーに出す


def test_a_check_that_leaves_a_grandchild_is_still_stopped_at_the_limit(tmp_path):
    # 検査が起動した孫（テストが起動したサーバー等）が出力を開いたまま残ると、subprocess.run は上限を過ぎても
    # 戻らなかった（Windowsで確かめた）。上限で孫まで止め、時間どおりに戻る
    pid_file = tmp_path / "child.pid"
    hang = [sys.executable, "-c",
            "import subprocess, sys, time, pathlib\n"
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'])\n"
            f"pathlib.Path(r'{pid_file}').write_text(str(child.pid), encoding='utf-8')\n"
            "time.sleep(600)\n"]
    started = time.monotonic()
    with pytest.raises(ledger.CheckTimeout):
        ledger._run_check(tmp_path, {"commands": {"lint": hang}, "check_timeouts": {"lint": 5}}, "lint")
    assert time.monotonic() - started < 120
    child = int(pid_file.read_text(encoding="utf-8"))
    for _ in range(50):
        if not ledger._pid_alive(child):
            break
        time.sleep(0.1)
    assert not ledger._pid_alive(child), f"孫のプロセス（pid {child}）が、時間切れの後も動いています"


def test_a_quick_check_is_not_affected(tmp_path, capsys):
    passed, desc, _ = ledger._run_check(tmp_path, {"commands": {"lint": QUICK}, "check_timeouts": {"lint": 30}}, "lint")
    assert passed is True and "exit=0" in desc
    assert capsys.readouterr().out == ""  # 標準出力（機械が読むコマンドがある）には何も足さない


def test_validate_stops_without_changing_the_task(monkeypatch, tmp_path):
    report = tmp_path / "report.yaml"
    report.write_text("task_id: DEV-100-01\n", encoding="utf-8")
    task = {"id": "DEV-100-01", "feature_id": "FUNC-100", "status": "verification"}
    changes = []
    patch_ledger(monkeypatch, ledger, "load_entity", lambda kind, i: task if i == "DEV-100-01" else None)
    patch_ledger(monkeypatch, ledger, "validate_against_schema", lambda *a: [])
    patch_ledger(monkeypatch, ledger, "_blind_worker", lambda t: False)
    patch_ledger(monkeypatch, ledger, "_resolve_validate_base", lambda t, b: (None, "テスト"))
    patch_ledger(monkeypatch, ledger, "_check_git_scope", lambda t, b: (True, []))
    patch_ledger(monkeypatch, ledger, "_set_task_status", lambda t, s: changes.append(s))
    patch_ledger(monkeypatch, ledger, "save_yaml", lambda path, data: changes.append(str(path)))

    def hang(t, cwd):
        raise ledger.CheckTimeout("unit_test（…）が、上限の1秒までに終わりませんでした")

    patch_ledger(monkeypatch, ledger, "_rerun_completion_checks", hang)
    args = types.SimpleNamespace(task_id="DEV-100-01", report_file=str(report), accept_error=None, by=None,
                                 base_revision=None, cwd=None, accept_unaudited=False)
    with pytest.raises(ledger.CheckTimeout):
        ledger.cmd_validate(args)
    assert changes == [] and task["status"] == "verification"


def test_main_reports_the_timeout_and_exits_with_1(monkeypatch, capsys):
    def hang(args):
        raise ledger.CheckTimeout("integration_test（…）が、上限の5秒までに終わりませんでした")

    patch_ledger(monkeypatch, ledger, "cmd_it_board", hang)
    monkeypatch.setattr(sys, "argv", ["ledger.py", "it-board"])
    with pytest.raises(SystemExit) as exc:
        ledger.main()
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "時間切れ" in err and "Taskの状態と、検査の結果の記録は変えていません" in err and "check_timeouts" in err
