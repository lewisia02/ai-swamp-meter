# check_environment.py（SessionStart Hook）の回帰テスト。
#
# 「何も起きない」のが正常なHookのため、先に「動かない環境を報告する」ことを確かめ、
# そのうえで「動く環境では何も出さない」ことを確かめる（順序を逆にすると、Hookの故障と区別できない）。
#
# 実ワークスペースを使わない。Hookを一時ディレクトリの架空のプロジェクトへ複写し、架空の
# project_scope.yaml を置いて、そこへ向けて実行する（案件固有のproject_scope.yamlに依存しない）。
import json
import locale
import os
import pathlib
import shutil
import socket
import subprocess
import sys

import pytest
import yaml

REAL_ROOT = pathlib.Path(__file__).resolve().parents[2]


@pytest.fixture()
def project(tmp_path):
    shutil.copytree(REAL_ROOT / ".claude" / "hooks", tmp_path / ".claude" / "hooks",
                    ignore=shutil.ignore_patterns("__pycache__", "*.bak"))
    return tmp_path


def write_scope(project, checks):
    (project / "project_scope.yaml").write_text(
        yaml.safe_dump({"environment_checks": checks}, allow_unicode=True), encoding="utf-8")


def run_hook(project, drop_env=(), extra_env=None):
    env = {k: v for k, v in os.environ.items() if k not in drop_env}
    env.update(extra_env or {})
    env["CLAUDE_PROJECT_DIR"] = str(project)
    proc = subprocess.run([sys.executable, str(project / ".claude" / "hooks" / "check_environment.py")],
                          capture_output=True, text=True, encoding="utf-8", env=env, timeout=60)
    return proc


def report_of(proc):
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert out["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert out["systemMessage"] == out["hookSpecificOutput"]["additionalContext"]
    return out["systemMessage"]


PY_OK = [sys.executable, "-c", "pass"]
PY_NG = [sys.executable, "-c", "import sys; sys.stderr.write('boom'); sys.exit(3)"]


def test_failing_command_is_reported_with_fix(project):
    write_scope(project, [{"name": "壊れた検査", "run": PY_NG, "fix": "直し方の文字列"}])
    report = report_of(run_hook(project))
    assert "1件、動きません" in report and "壊れた検査" in report
    assert "終了コード3" in report and "boom" in report and "直し方の文字列" in report


def test_passing_checks_print_nothing(project):
    write_scope(project, [{"name": "通る", "run": PY_OK}])
    proc = run_hook(project)
    assert proc.returncode == 0 and proc.stdout == "" and proc.stderr == ""


def test_only_failures_are_listed(project):
    write_scope(project, [{"name": "通る検査", "run": PY_OK}, {"name": "落ちる検査", "run": PY_NG}])
    report = report_of(run_hook(project))
    assert "落ちる検査" in report and "通る検査" not in report


def test_missing_executable_is_reported(project):
    write_scope(project, [{"name": "存在しないコマンド", "run": ["no-such-command-xyz", "--version"]}])
    assert "存在しないコマンド" in report_of(run_hook(project))


def test_broken_venv_python_is_reported(project):
    """起動できない仮想環境の実行ファイルは、cwd配下の.venvを優先して使われ、不合格になる（別の端末で作られた.venvの再現）。"""
    scripts = project / "app" / ".venv" / "Scripts"
    scripts.mkdir(parents=True)
    (scripts / "python.exe").write_bytes(b"not an executable")
    bindir = project / "app" / ".venv" / "bin"
    bindir.mkdir(parents=True)
    (bindir / "python").write_text("#!/nonexistent/interpreter\n", encoding="utf-8")
    write_scope(project, [{"name": "仮想環境", "cwd": "app", "run": ["python", "-c", "pass"]}])
    assert "仮想環境" in report_of(run_hook(project))


def test_timeout_is_reported(project):
    write_scope(project, [{"name": "終わらない", "run": [sys.executable, "-c", "import time; time.sleep(30)"],
                           "timeout": 1}])
    assert "1秒以内に終わりませんでした" in report_of(run_hook(project))


def test_missing_cwd_is_reported(project):
    write_scope(project, [{"name": "場所が無い", "cwd": "no/such/dir", "run": PY_OK}])
    assert "実行する場所がありません" in report_of(run_hook(project))


def test_tcp_closed_port_is_reported_and_open_port_passes(project):
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    open_port = server.getsockname()[1]
    closed = socket.socket()
    closed.bind(("127.0.0.1", 0))
    closed_port = closed.getsockname()[1]
    closed.close()
    try:
        write_scope(project, [{"name": "開いている", "tcp": {"host": "127.0.0.1", "port": open_port}},
                              {"name": "閉じている", "tcp": {"host": "127.0.0.1", "port": closed_port}}])
        report = report_of(run_hook(project))
    finally:
        server.close()
    assert "閉じている" in report and "開いている" not in report


def test_utf8_bytes_from_child_are_read_as_utf8(project):
    """Node のように UTF-8 で出す子の日本語が化けない（cp932 で読むと化けていた）。"""
    child = "import sys; sys.stderr.buffer.write('画面の道具が無い'.encode('utf-8')); sys.exit(1)"
    write_scope(project, [{"name": "UTF-8の子", "run": [sys.executable, "-c", child]}])
    assert "画面の道具が無い" in report_of(run_hook(project))


def test_python_child_writes_utf8(project):
    """Python の子には PYTHONIOENCODING=utf-8 が渡り、端末の既定の文字コード（cp932 など）に無い文字も出せる。
    Hook を起動する側（Claude Code のセッション）が PYTHONIOENCODING を持っていることがあるため、外して確かめる。"""
    child = "import sys; sys.stderr.write('café の失敗'); sys.exit(1)"
    write_scope(project, [{"name": "Pythonの子", "run": [sys.executable, "-c", child]}])
    assert "café の失敗" in report_of(run_hook(project, drop_env=("PYTHONIOENCODING", "PYTHONUTF8")))


@pytest.mark.skipif(locale.getpreferredencoding(False).lower().replace("-", "") in ("utf8", "ascii"),
                    reason="端末の既定の文字コードが UTF-8 のときは、読み直しの経路を通らない")
def test_locale_encoded_bytes_from_child_are_read(project):
    """UTF-8 として読めない出力（Windows のコマンドが cp932 で出すもの）は、端末の既定の文字コードで読む。"""
    enc = locale.getpreferredencoding(False)
    child = f"import sys; sys.stderr.buffer.write('接続の失敗'.encode({enc!r})); sys.exit(1)"
    write_scope(project, [{"name": "既定の文字コードの子", "run": [sys.executable, "-c", child]}])
    assert "接続の失敗" in report_of(run_hook(project))


def test_definition_without_run_or_tcp_is_reported(project):
    write_scope(project, [{"name": "定義不備"}])
    assert "run も tcp もありません" in report_of(run_hook(project))


def test_no_scope_file_or_no_checks_prints_nothing(project):
    assert run_hook(project).stdout == ""
    (project / "project_scope.yaml").write_text("product_code_paths: []\n", encoding="utf-8")
    assert run_hook(project).stdout == ""


def test_broken_scope_file_reports_without_blocking(project):
    (project / "project_scope.yaml").write_text("environment_checks: [unclosed\n", encoding="utf-8")
    proc = run_hook(project)
    assert "検査を実行できませんでした" in report_of(proc)


# --- runs/ の直下の、決まり（runs_layout.top_level）の外のもの ----------------------------------------------------------

def with_layout(project):
    """本物の ledger_rules.yaml を写す（runs_layout.top_level は本物の一覧で確かめる）。"""
    (project / "tools").mkdir(exist_ok=True)
    shutil.copy(REAL_ROOT / "tools" / "ledger_rules.yaml", project / "tools" / "ledger_rules.yaml")
    (project / "runs").mkdir(exist_ok=True)
    return project / "runs"


def note_of(proc):
    """注記だけの出力：AI にだけ渡り、ユーザー向けの表示（systemMessage）は出ない。"""
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert "systemMessage" not in out, out
    return out["hookSpecificOutput"]["additionalContext"]


def test_files_outside_the_runs_layout_are_noted_to_the_ai_only(project):
    # 反応の確認を先に：決まりの外があれば注記が出る
    runs = with_layout(project)
    for name in ("aa1.txt", "adv3.log", "gate5_out.txt", "i1.txt", "i2.txt", "i3.txt"):
        (runs / name).write_text("x", encoding="utf-8")
    (runs / "exp_m1").mkdir()
    note = note_of(run_hook(project))
    assert "の外のものが7件" in note, note
    assert "aa1.txt" in note and "exp_m1/" in note and "ほか2件" in note, note
    assert "作業用の出力の置き場所" in note and "消さない" in note, note


def test_names_in_the_runs_layout_are_not_noted(project):
    runs = with_layout(project)
    for d in ("plans", "reports", "plan-pack", "review-pack", "cycle", "scratch", "telemetry"):
        (runs / d).mkdir()
    for f in ("hook_log.jsonl", "hook_log.20261111-100000-000000-1.jsonl", "STOP", ".mutation.lock"):
        (runs / f).write_text("x", encoding="utf-8")
    assert run_hook(project).stdout == ""


def test_no_runs_directory_prints_nothing(project):
    (project / "tools").mkdir()
    shutil.copy(REAL_ROOT / "tools" / "ledger_rules.yaml", project / "tools" / "ledger_rules.yaml")
    assert run_hook(project).stdout == ""


@pytest.mark.parametrize("rules", [None, "runs_layout: [unclosed\n", "cycle: {}\n"])
def test_an_unreadable_layout_is_noted_as_not_checked(project, rules):
    # 決まりを読めないことを「決まりの外は無い」と読まない
    (project / "runs").mkdir()
    (project / "runs" / "aa1.txt").write_text("x", encoding="utf-8")
    if rules is not None:
        (project / "tools").mkdir()
        (project / "tools" / "ledger_rules.yaml").write_text(rules, encoding="utf-8")
    note = note_of(run_hook(project))
    assert "確かめていません" in note, note


def git_env(tmp_path, **extra):
    """利用者の git の設定（safe.directory 等）に左右されないよう、空の設定で git を動かす。"""
    empty = tmp_path / "empty.gitconfig"
    empty.write_text("", encoding="utf-8")
    return {"GIT_CONFIG_GLOBAL": str(empty), "GIT_CONFIG_NOSYSTEM": "1", **extra}


def git_init(project, env):
    subprocess.run(["git", "init", "-q", str(project)], check=True, env={**os.environ, **env})


def test_a_repository_git_cannot_use_is_reported_with_the_safe_directory_fix(project, tmp_path_factory):
    """フォルダの持ち主が違う（git の dubious ownership）リポジトリを、project_scope.yaml が無くても報告する。
    持ち主の違いは、git の検査用の環境変数で起こす。"""
    env = git_env(tmp_path_factory.mktemp("gitcfg"))
    git_init(project, env)
    report = report_of(run_hook(project, extra_env={**env, "GIT_TEST_ASSUME_DIFFERENT_OWNER": "1"}))
    assert "1件、動きません" in report and "git（作業場所のリポジトリ）" in report
    assert "dubious ownership" in report
    assert f"git config --global --add safe.directory {project.resolve().as_posix()}" in report


def test_another_git_failure_is_reported_without_the_safe_directory_fix(project, tmp_path_factory):
    env = git_env(tmp_path_factory.mktemp("gitcfg"))
    (project / ".git").write_text("gitdir: ./no-such-dir\n", encoding="utf-8")   # 壊れた worktree の目印
    report = report_of(run_hook(project, extra_env=env))
    assert "git（作業場所のリポジトリ）" in report and "git status が終了コード" in report
    assert "safe.directory" not in report


def test_a_usable_repository_and_a_non_repository_print_nothing(project, tmp_path_factory):
    env = git_env(tmp_path_factory.mktemp("gitcfg"))
    assert run_hook(project, extra_env=env).stdout == ""            # リポジトリでない
    git_init(project, env)
    assert run_hook(project, extra_env=env).stdout == ""            # 使えるリポジトリ


def test_the_runs_note_is_added_to_a_failure_report(project):
    write_scope(project, [{"name": "落ちる検査", "run": PY_NG, "fix": "直す"}])
    (with_layout(project) / "aa1.txt").write_text("x", encoding="utf-8")
    out = json.loads(run_hook(project).stdout)
    assert "落ちる検査" in out["systemMessage"] and "aa1.txt" not in out["systemMessage"]   # ユーザー向けは不合格だけ
    assert "落ちる検査" in out["hookSpecificOutput"]["additionalContext"]
    assert "aa1.txt" in out["hookSpecificOutput"]["additionalContext"]
