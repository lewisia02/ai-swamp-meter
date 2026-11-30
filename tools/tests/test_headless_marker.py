"""ヘッドレス実行の印（LEDGER_HEADLESS）が、起動する全箇所で付き、Hookの値と一致していること。

Hook（enforce_scope.py）は、サブエージェントのBashを明示的にallowするのを、この印があるヘッドレス実行と、
読み取り専用Agentの許可リストを通ったものに限る。ヘッドレス（dontAsk）は、明示的にallowされないBashを確認なしで
拒否するため、印を付け忘れた起動箇所のWorkerは、Bashが全部拒否されて止まる。
"""
import ast
import os
import pathlib
import re

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
LEDGER_PY = ROOT / "tools" / "ledger.py"
HOOK_PY = ROOT / ".claude" / "hooks" / "enforce_scope.py"

from conftest import load_ledger, patch_ledger  # noqa: E402

ledger = load_ledger(LEDGER_PY, "ledger_under_test")
RULES = yaml.safe_load((ROOT / "tools" / "ledger_rules.yaml").read_text(encoding="utf-8"))


def hook_marker_name() -> str:
    m = re.search(r'^HEADLESS_ENV_VAR = "([A-Z_]+)"', HOOK_PY.read_text(encoding="utf-8"), re.M)
    assert m, "enforce_scope.pyにHEADLESS_ENV_VARが無い"
    return m.group(1)


def test_marker_name_matches_the_hook():
    assert ledger.HEADLESS_ENV_VAR == hook_marker_name()


def _with_environ(monkeypatch, environ: dict) -> None:
    # 親の環境を、テストが決めた内容に置き換える（_headless_env は os.environ を読む）
    monkeypatch.setattr(os, "environ", dict(environ))


def _with_rules(monkeypatch, allowlist, extra=()):
    patch_ledger(monkeypatch, ledger, "load_rules", lambda: {"headless_execution": {"env_allowlist": allowlist}})
    patch_ledger(monkeypatch, ledger, "load_headless_env_extra", lambda: list(extra))


def test_headless_env_sets_the_marker(monkeypatch):
    _with_environ(monkeypatch, {"PATH": "p"})
    _with_rules(monkeypatch, ["PATH"])
    assert ledger._headless_env()[ledger.HEADLESS_ENV_VAR] == "1"


# --- 環境変数の許可リスト：ヘッドレスの子（claude -p）には、許可した名前だけを渡す（秘密を子に渡さない） ---

def test_headless_env_passes_only_the_allowed_names(monkeypatch):
    _with_environ(monkeypatch, {"PATH": "p", "SYSTEMROOT": "s", "DB_PASSWORD": "secret", "OTHER": "x"})
    _with_rules(monkeypatch, ["PATH", "SYSTEMROOT"])
    env = ledger._headless_env()
    assert set(env) == {"PATH", "SYSTEMROOT", ledger.HEADLESS_ENV_VAR}
    assert "DB_PASSWORD" not in env and "secret" not in env.values()


def test_headless_env_compares_names_case_insensitively_and_keeps_the_original_spelling(monkeypatch):
    # Windows は名前の大文字・小文字を区別しない。許可リストの形と違う綴りでも、許可した名前は渡る。許可外は、綴りを変えても渡らない
    _with_environ(monkeypatch, {"Path": "p", "http_proxy": "h", "db_password": "secret", "Db_Password": "secret2"})
    _with_rules(monkeypatch, ["PATH", "HTTP_PROXY"])
    env = ledger._headless_env()
    assert env["Path"] == "p" and env["http_proxy"] == "h"
    assert "db_password" not in env and "Db_Password" not in env


def test_headless_env_compares_the_allowlist_entries_case_insensitively_too(monkeypatch):
    # 許可リスト（基本・案件の追加）の項目が小文字・混在の綴りでも、環境側の名前に当たる
    _with_environ(monkeypatch, {"PATH": "p", "LEDGER_X": "1", "AWS_PROFILE": "prof", "OTHER": "x"})
    _with_rules(monkeypatch, ["path", "Ledger_*"], extra=["aws_Profile"])
    env = ledger._headless_env()
    assert {"PATH", "LEDGER_X", "AWS_PROFILE"} <= set(env) and "OTHER" not in env


def test_headless_env_supports_prefix_entries(monkeypatch):
    _with_environ(monkeypatch, {"LEDGER_FOO": "1", "ledger_bar": "2", "LEDGERX": "3", "ANTHROPIC_BASE_URL": "u", "ANTHROPIC": "a"})
    _with_rules(monkeypatch, ["LEDGER_*", "ANTHROPIC_*"])
    env = ledger._headless_env()
    # 前方一致は「LEDGER_」で始まるものだけ（LEDGERX・名前が ANTHROPIC だけのものは別）
    assert {"LEDGER_FOO", "ledger_bar", "ANTHROPIC_BASE_URL"} <= set(env) and "LEDGERX" not in env and "ANTHROPIC" not in env


def test_headless_env_adds_the_per_project_names(monkeypatch):
    _with_environ(monkeypatch, {"PATH": "p", "AWS_PROFILE": "prof", "OTHER": "x"})
    _with_rules(monkeypatch, ["PATH"], extra=["AWS_PROFILE"])
    env = ledger._headless_env()
    assert env["AWS_PROFILE"] == "prof" and "OTHER" not in env


def test_headless_env_marker_is_set_even_if_the_parent_has_another_value(monkeypatch):
    # 本物の許可リストは LEDGER_* を通すため、親に値があれば、写された値を印が上書きしなければならない
    _with_environ(monkeypatch, {"PATH": "p", ledger.HEADLESS_ENV_VAR: "0"})
    _with_rules(monkeypatch, ["PATH", "LEDGER_*"])
    assert ledger._headless_env()[ledger.HEADLESS_ENV_VAR] == "1"


def test_headless_env_fails_closed_without_an_allowlist(monkeypatch):
    # 許可リストが無い（壊れた・古いコピー）ときに、親の環境を丸ごと渡さない
    _with_environ(monkeypatch, {"PATH": "p", "DB_PASSWORD": "secret"})
    patch_ledger(monkeypatch, ledger, "load_rules", lambda: {"headless_execution": {}})
    patch_ledger(monkeypatch, ledger, "load_headless_env_extra", lambda: [])
    with pytest.raises(ValueError, match="env_allowlist"):
        ledger._headless_env()


@pytest.mark.parametrize("entry", ["*", "", None, 5])
def test_headless_env_rejects_entries_that_would_pass_everything_or_are_not_names(monkeypatch, entry):
    _with_environ(monkeypatch, {"PATH": "p", "DB_PASSWORD": "secret"})
    _with_rules(monkeypatch, ["PATH", entry])
    with pytest.raises(ValueError):
        ledger._headless_env()


def test_the_allowlist_in_the_rules_keeps_the_names_a_child_needs_and_not_the_secrets():
    names = [str(n).upper() for n in RULES["headless_execution"]["env_allowlist"]]
    # SYSTEMROOT が無いと claude -p が起動しない（2026-10-25 に実測。Bun が要求する）。PATH が無いとコマンドが動かない
    assert "SYSTEMROOT" in names and "PATH" in names
    assert "LEDGER_*" in names     # 子のコマンドが ledger.py の設定を引き継ぐ
    # 秘密・親のセッションに結び付いた変数・何も指さない全許可は、基本の一覧に入れない
    for forbidden in ("*", "DB_PASSWORD", "DB_USER", "CLAUDE_CODE_MESSAGING_TOKEN", "AZURE_DEVOPS_PAT",
                      "APPLICATIONINSIGHTS_CONNECTION_STRING", "AWS_SECRET_ACCESS_KEY"):
        assert forbidden not in names, forbidden
    assert all(isinstance(n, str) and n.strip() and n.strip() != "*" for n in RULES["headless_execution"]["env_allowlist"])


def test_project_scope_extra_names_are_read_as_a_list_of_strings(monkeypatch, tmp_path):
    scope = tmp_path / "project_scope.yaml"
    scope.write_text("headless_env_extra:\n  - AWS_PROFILE\n  - MY_CA_*\n", encoding="utf-8")
    patch_ledger(monkeypatch, ledger, "PROJECT_SCOPE_FILE", scope)
    assert ledger.load_headless_env_extra() == ["AWS_PROFILE", "MY_CA_*"]
    scope.write_text("test_runner: {}\n", encoding="utf-8")
    assert ledger.load_headless_env_extra() == []          # 無ければ空（案件の追加は任意）
    patch_ledger(monkeypatch, ledger, "PROJECT_SCOPE_FILE", tmp_path / "none.yaml")
    assert ledger.load_headless_env_extra() == []          # project_scope.yaml 自体が無くても空


def test_a_failed_launch_tells_which_names_were_not_passed(monkeypatch, capsys):
    # 子が起動しない・認証が通らないとき、環境変数を落としたせいかが分かるよう、名前だけを（値は出さず）知らせる
    _with_environ(monkeypatch, {"PATH": "p", "SYSTEMROOT": "s", "ANTHROPIC_FOO": "secret-value", "HTTPS_PROXY": "x",
                                "DB_PASSWORD": "secret-pw", "UNRELATED": "u"})
    _with_rules(monkeypatch, ["PATH", "SYSTEMROOT"])
    failing = type("R", (), {"returncode": 1, "stdout": "", "stderr": "boom"})()
    patch_ledger(monkeypatch, ledger, "_run_tree", lambda *a, **k: failing)
    ledger._run_claude_headless("investigator", "prompt")
    err = capsys.readouterr().err
    assert "env_allowlist" in err and "headless_env_extra" in err
    assert "ANTHROPIC_FOO" in err and "HTTPS_PROXY" in err      # 認証・接続に関わりそうな名前
    assert "secret-value" not in err and "secret-pw" not in err  # 値は出さない
    assert "UNRELATED" not in err and "DB_PASSWORD" not in err   # 関係の薄い名前は出さない（数だけ）


def test_a_successful_launch_does_not_print_the_note(monkeypatch, capsys):
    _with_environ(monkeypatch, {"PATH": "p", "ANTHROPIC_FOO": "v"})
    _with_rules(monkeypatch, ["PATH"])
    ok = type("R", (), {"returncode": 0, "stdout": '{"result": "x", "is_error": false}', "stderr": ""})()
    patch_ledger(monkeypatch, ledger, "_run_tree", lambda *a, **k: ok)
    result = ledger._run_claude_headless("investigator", "prompt")
    assert result is not None and "env_allowlist" not in capsys.readouterr().err


def test_a_missing_allowlist_stops_the_launch_with_a_message(monkeypatch, capsys):
    _with_environ(monkeypatch, {"PATH": "p"})
    patch_ledger(monkeypatch, ledger, "load_rules", lambda: {"headless_execution": {}})
    patch_ledger(monkeypatch, ledger, "load_headless_env_extra", lambda: [])
    called = []
    patch_ledger(monkeypatch, ledger, "_run_tree", lambda *a, **k: called.append(1))
    assert ledger._run_claude_headless("investigator", "prompt") is None
    assert not called and "env_allowlist" in capsys.readouterr().err   # 起動しない（親の環境を丸ごと渡す代わりに止まる）


def _functions_launching_claude() -> list[ast.FunctionDef]:
    # 実装は ledger.py と、そこから分けたモジュール（ledgerlib/）にある
    sources = [LEDGER_PY, *sorted((LEDGER_PY.parent / "ledgerlib").rglob("*.py"))]
    found = []
    for node in (n for p in sources for n in ast.walk(ast.parse(p.read_text(encoding="utf-8")))):
        if isinstance(node, ast.FunctionDef):
            for sub in ast.walk(node):
                # ["claude", "-p", ...] というリストリテラル（claudeをヘッドレスで起動するコマンド）
                if (isinstance(sub, ast.List) and len(sub.elts) >= 2
                        and all(isinstance(e, ast.Constant) for e in sub.elts[:2])
                        and [e.value for e in sub.elts[:2]] == ["claude", "-p"]):
                    found.append(node)
                    break
    return found


def test_every_function_that_launches_claude_headless_uses_the_marker():
    functions = _functions_launching_claude()
    # 起動する入口は1つだけ（起動の仕方・例外の扱い・出力の読み方を、呼ぶ側ごとに違えないため）。
    # 検出が効くことの確認（肯定側）も兼ねる：その入口が見つかること
    assert [f.name for f in functions] == ["_run_claude_headless"]
    for fn in functions:
        calls = [c for c in ast.walk(fn) if isinstance(c, ast.Call) and getattr(c.func, "id", "") == "_headless_env"]
        assert calls, f"{fn.name}: claude -p を起動するのに _headless_env() を使っていない（Workerの Bash が全部拒否される）"
