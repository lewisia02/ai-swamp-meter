# 外部プロセスの時間の上限と、子まで含めた停止（_run_tree）の回帰テスト。
#
# subprocess.run の時間の上限は、Windowsでは直接の子しか止めない。claude -p が起動した Bash・テスト、
# 重複の検出の道具が起動した node 等が動き続け、止めた後も作業ツリーに書き続ける。
# 本物のプロセス（子を起動して固まる）を使い、上限で子まで止まることを確かめる。
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ledgerlib import gitops  # noqa: E402
from ledgerlib.agents import quality  # noqa: E402
from ledgerlib.checks.adapters import CheckTimeout  # noqa: E402

# 子を起動し、子のpidをファイルに書いてから固まる
HANG = ("import subprocess, sys, time, pathlib\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'])\n"
        "pathlib.Path(sys.argv[1]).write_text(str(child.pid), encoding='utf-8')\n"
        "time.sleep(600)\n")


def _wait_for_pid(pid_file: Path) -> int:
    for _ in range(100):
        if pid_file.exists() and pid_file.read_text(encoding="utf-8").strip():
            return int(pid_file.read_text(encoding="utf-8"))
        time.sleep(0.1)
    raise AssertionError("子のプロセスが起動しませんでした")


def _gone(pid: int) -> bool:
    for _ in range(50):                  # 止まるまで少し待つ
        if not gitops._pid_alive(pid):
            return True
        time.sleep(0.1)
    return False


def test_a_normal_command_returns_its_output_and_reads_the_input(tmp_path):
    result = gitops._run_tree([sys.executable, "-c", "import sys; print(sys.stdin.read().upper())"],
                              cwd=tmp_path, input_text="日本語 abc", timeout=60)
    assert result.returncode == 0 and result.stdout.strip() == "日本語 ABC"


def test_the_timeout_stops_the_child_processes_too(tmp_path):
    # 肯定側を先に：孫のプロセスが本当に起動し、動いていること（そうでないと「止まった」が何も示さない）
    pid_file = tmp_path / "child.pid"
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        gitops._run_tree([sys.executable, "-c", HANG, str(pid_file)], cwd=tmp_path, timeout=5)
    child = _wait_for_pid(pid_file)
    assert time.monotonic() - started < 120
    assert _gone(child), f"子のプロセス（pid {child}）が、時間切れの後も動いています"


def test_the_timeout_works_even_if_the_process_never_reads_a_large_input(tmp_path):
    # 依頼文（標準入力）を読まずに固まると、Windowsの communicate は、管の容量を超えたところで入力の書き込みで止まり、
    # 時間の上限に届かない（固まったWorkerを模した run のテストで見つかった）。入力は別のスレッドで書く
    pid_file = tmp_path / "child.pid"
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        gitops._run_tree([sys.executable, "-c", HANG, str(pid_file)], cwd=tmp_path,
                         input_text="依頼文" * 500_000, timeout=5)
    assert time.monotonic() - started < 120
    assert _gone(_wait_for_pid(pid_file))


# 自分だけのコンソールで _run_tree に固まるコマンドを実行し、孫が起動したらコンソールへ本物の Ctrl+C を送る
CTRL_C = ("import ctypes, json, sys, threading, time, pathlib\n"
          "sys.path.insert(0, sys.argv[1])\n"
          "from ledgerlib import gitops\n"
          "ctypes.windll.kernel32.SetConsoleCtrlHandler(None, False)\n"   # 親から引き継いだ「Ctrl+C を無視」を外す
          "pid_file, out = pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3])\n"
          "def press():\n"
          "    while not (pid_file.exists() and pid_file.read_text(encoding='utf-8').strip()):\n"
          "        time.sleep(0.1)\n"
          "    time.sleep(1)\n"
          "    out.write_text(json.dumps({'pressed': time.monotonic()}), encoding='utf-8')\n"
          "    ctypes.windll.kernel32.GenerateConsoleCtrlEvent(0, 0)\n"
          "threading.Thread(target=press, daemon=True).start()\n"
          "try:\n"
          "    gitops._run_tree([sys.executable, '-c', sys.argv[4], str(pid_file)], cwd='.', input_text='x', timeout=600)\n"
          "except KeyboardInterrupt:\n"
          "    data = json.loads(out.read_text(encoding='utf-8'))\n"
          "    out.write_text(json.dumps({'interrupted_after': time.monotonic() - data['pressed']}), encoding='utf-8')\n")


def test_a_real_ctrl_c_interrupts_the_wait_and_stops_the_child_processes(tmp_path):
    # 端末の Ctrl+C は、例外を直接起こすテストでは確かめられない。Windowsの communicate は、出力を読むスレッドの
    # 終わりを待つ間 Ctrl+C を受け取らず、run が上限の時間いっぱい running のまま固まった（手で Ctrl+C を押して見つかった）
    if sys.platform != "win32":
        pytest.skip("Windowsのコンソールの Ctrl+C の確認")
    pid_file, out = tmp_path / "child.pid", tmp_path / "out.json"
    proc = subprocess.Popen([sys.executable, "-c", CTRL_C, str(Path(__file__).resolve().parents[1]),
                             str(pid_file), str(out), HANG], cwd=tmp_path,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        proc.wait(timeout=120)
    except subprocess.TimeoutExpired:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
        # 原因を後から分けられるように、止めた時点の状態を残す（孫が起動したか、Ctrl+C を送ったか。QC-27）
        state = {"孫のpid": pid_file.read_text(encoding="utf-8").strip() if pid_file.exists() else None,
                 "送信の記録": out.read_text(encoding="utf-8") if out.exists() else None}
        raise AssertionError(f"Ctrl+C を送っても、_run_tree が戻りませんでした（待った時間 120 秒。{state}）")
    child = _wait_for_pid(pid_file)          # 肯定側：孫が本当に起動していた
    result = json.loads(out.read_text(encoding="utf-8"))
    assert "interrupted_after" in result, f"KeyboardInterrupt になりませんでした: {result}"
    assert result["interrupted_after"] < 10
    assert _gone(child), f"子のプロセス（pid {child}）が、Ctrl+C の後も動いています"


def test_subprocess_run_alone_leaves_the_child_running(tmp_path):
    # 比較：subprocess.run の時間の上限だけでは、子が残る（この問題を直すために _run_tree がある）。
    # 出力を受け取る（capture_output）と、さらに悪い：直接の子を止めた後、子が開いたままの出力を読み終えるまで
    # 上限なしで待つため、子が終わるまで戻らない（Windowsで確かめた。このテストは、それを避けて出力を受け取らない）
    if sys.platform != "win32":
        pytest.skip("Windowsでの振る舞いの確認")
    pid_file = tmp_path / "child.pid"
    with pytest.raises(subprocess.TimeoutExpired):
        subprocess.run([sys.executable, "-c", HANG, str(pid_file)], cwd=tmp_path, timeout=5,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    child = _wait_for_pid(pid_file)
    try:
        assert gitops._pid_alive(child)
    finally:
        subprocess.run(["taskkill", "/F", "/PID", str(child)], capture_output=True)


@pytest.mark.parametrize("cmd", [["claude", "-p"], [r"C:\Users\x\.local\bin\claude.exe", "-p"]])
def test_the_tests_cannot_start_the_real_claude(cmd):
    # conftest の _no_real_claude が働くこと（働かないと、差し替え漏れのテストが本物を起動して費用がかかる）
    with pytest.raises(AssertionError, match="本物の claude"):
        subprocess.run(cmd, capture_output=True)
    with pytest.raises(AssertionError, match="本物の claude"):
        gitops._run_tree(cmd, cwd=".", input_text="依頼", timeout=5)


def test_the_duplication_check_stops_at_the_check_timeout(tmp_path, monkeypatch):
    # 重複の検出の時間切れは、検査の時間切れと同じ（CheckTimeout で、状態を変えずに止める）。子まで止める
    pid_file = tmp_path / "child.pid"
    scope = tmp_path / "project_scope.yaml"
    scope.write_text(yaml.safe_dump({"quality_checks": {"duplication_check": {
        "cwd": str(tmp_path), "command": [sys.executable, "-c", HANG, str(pid_file)],
        "result_file": "{outdir}/result.json", "mapping": {}}}}), encoding="utf-8")
    monkeypatch.setattr(quality, "PROJECT_SCOPE_FILE", scope)
    monkeypatch.setattr(quality, "load_rules", lambda: {"checks": {"timeout_sec": 5}})

    with pytest.raises(CheckTimeout, match="重複の検出"):
        quality._run_duplication_check(tmp_path / "out")
    assert _gone(_wait_for_pid(pid_file))
