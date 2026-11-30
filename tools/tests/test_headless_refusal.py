"""ヘッドレスの印（LEDGER_HEADLESS=1）があるとき、ledger.py が書き換えるサブコマンドを拒むこと。

分類（書き換える／書き換えない）の正本は policy.yaml の ledger_command_classes.non_writing の1つで、Hook（LED-02）・
ledger.py（`_refuse_in_headless`）・分類の検査（test_ledger_output_cut_classification.py）の3つが同じ一覧を読む。環境変数は子のAIが外せるので、
これは柵の1枚（承認系を子のAIが打てない）。"""
import ast
import os
import pathlib
import shutil
import subprocess
import sys

import pytest
import yaml

from approval_cli_options import all_subcommands
from test_integration_readiness import ledger, repo  # noqa: F401  repo はフィクスチャ

ROOT = pathlib.Path(__file__).resolve().parents[2]
TOOLS = ROOT / "tools"
CLI_PY = TOOLS / "ledgerlib" / "cli.py"
CONFTEST_PY = TOOLS / "tests" / "conftest.py"
POLICY = yaml.safe_load((ROOT / ".claude" / "hooks" / "policy.yaml").read_text(encoding="utf-8"))
NON_WRITING = set(POLICY["ledger_command_classes"]["non_writing"])
SUBCOMMANDS = sorted(all_subcommands("ledger"))

if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))
from ledgerlib import cli  # noqa: E402
from ledgerlib.agents.common import HEADLESS_ENV_VAR  # noqa: E402


# ---- 判定：全サブコマンドで、印あり→書き換える側は拒否、印なし→通る ----

@pytest.mark.parametrize("command", SUBCOMMANDS)
def test_with_the_marker_exactly_the_writing_commands_are_refused(monkeypatch, command):
    monkeypatch.setenv(HEADLESS_ENV_VAR, "1")
    reason = cli._refuse_in_headless(command)
    assert (reason is None) == (command in NON_WRITING), reason
    if reason:
        assert command in reason and "報告" in reason          # 理由と、「報告で返す」を出す


@pytest.mark.parametrize("command", SUBCOMMANDS)
def test_without_the_marker_nothing_is_refused(monkeypatch, command):
    monkeypatch.delenv(HEADLESS_ENV_VAR, raising=False)
    assert cli._refuse_in_headless(command) is None
    monkeypatch.setenv(HEADLESS_ENV_VAR, "0")                   # 印は "1" のときだけ
    assert cli._refuse_in_headless(command) is None


def test_a_command_missing_from_the_classification_is_refused(monkeypatch):
    monkeypatch.setenv(HEADLESS_ENV_VAR, "1")
    assert cli._refuse_in_headless("brand-new-subcommand")     # 新しいサブコマンドは、分類されるまで拒否の側に倒れる


def test_an_unreadable_classification_refuses_instead_of_letting_everything_through(monkeypatch):
    monkeypatch.setenv(HEADLESS_ENV_VAR, "1")

    monkeypatch.setattr(cli, "load_non_writing_commands", lambda: None)      # policy.yaml が無い・読めない・形が違うとき
    reason = cli._refuse_in_headless("show")                    # 読み取りでも、分類が読めないときは拒む
    assert reason and "分類を読めません" in reason


# ---- 正本（SSoT） ----

def test_cli_uses_the_marker_constant_not_a_string():
    source = CLI_PY.read_text(encoding="utf-8")
    strings = {n.value for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    assert HEADLESS_ENV_VAR not in strings                      # 名前を文字列で書かない（agents/common.py の定数を import する）
    assert "HEADLESS_ENV_VAR" in {n.id for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Name)}


def test_conftest_removes_the_same_marker_from_the_test_environment():
    assert f'os.environ.pop("{HEADLESS_ENV_VAR}", None)' in CONFTEST_PY.read_text(encoding="utf-8")


def test_the_board_refresh_commands_are_all_writing_commands():
    # 画面の作り直し（と、段のイベントの入口）に使う一覧が、書き換えないコマンドを含むと、読むだけの呼び出しで書いてしまう
    assert not set(cli._BOARD_REFRESH_COMMANDS) & NON_WRITING
    assert set(cli._BOARD_REFRESH_COMMANDS) <= set(SUBCOMMANDS)


def test_the_classification_key_has_one_reader_set():
    # Hook・ledger.py は ledger_command_classes を読み、LED-02 の設定（ledger_output_cut）に分類を持たない
    assert "non_writing_commands" not in POLICY["ledger_output_cut"]
    source = CLI_PY.read_text(encoding="utf-8")
    assert '"non_writing_commands"' not in source and "'non_writing_commands'" not in source      # 旧いキーを名指ししない（関数 load_non_writing_commands を呼ぶ）
    assert "load_non_writing_commands" in source


# ---- 実際に動かす：隔離した台帳で、本物のプロセスの環境に印を付ける ----

@pytest.fixture
def headless_repo(repo):  # noqa: F811
    hooks = repo / ".claude" / "hooks"
    hooks.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(ROOT / ".claude" / "hooks", hooks, ignore=shutil.ignore_patterns("__pycache__", "*.log", "logs"), dirs_exist_ok=True)
    return repo


def run_ledger(root, *args, marker=True):
    env = {k: v for k, v in os.environ.items() if k != HEADLESS_ENV_VAR}
    if marker:
        env[HEADLESS_ENV_VAR] = "1"
    return subprocess.run([sys.executable, str(root / "tools" / "ledger.py"), *args], cwd=root, env=env,
                          capture_output=True, encoding="utf-8", errors="replace")


def test_a_writing_command_is_refused_in_a_real_process_and_nothing_is_written(headless_repo):
    before = sorted(p.as_posix() for p in (headless_repo / "ledger").rglob("*")) if (headless_repo / "ledger").exists() else []
    r = run_ledger(headless_repo, "stale", "--feature", "FUNC-001")
    assert r.returncode == 1 and "ヘッドレス" in r.stderr and "stale" in r.stderr, (r.returncode, r.stderr)
    after = sorted(p.as_posix() for p in (headless_repo / "ledger").rglob("*")) if (headless_repo / "ledger").exists() else []
    assert after == before


def test_the_same_command_runs_without_the_marker(headless_repo):
    r = run_ledger(headless_repo, "stale", marker=False)        # 引数なしは一覧するだけ。拒否の文面は出ない
    assert "ヘッドレスの実行" not in r.stderr, r.stderr


def test_the_read_commands_a_headless_child_needs_still_run(headless_repo):
    for args in (("show", "feature", "FUNC-999"), ("next",), ("check-adapters", "--brief")):
        r = run_ledger(headless_repo, *args)
        assert "ヘッドレスの実行" not in r.stderr, (args, r.stderr)     # 結果（見つからない等）は別。拒否されないこと


def test_help_of_a_writing_command_is_not_refused(headless_repo):
    r = run_ledger(headless_repo, "import-plan", "--help")
    assert r.returncode == 0 and "ヘッドレスの実行" not in r.stderr
