# 開発の記録の送信を、プロジェクト定義書 1.12 の選択（project_scope.yaml の telemetry.send。ledger.py init-scope が書く）に従わせる。
#
# - send: false：接続文字列が端末にあっても送らない（ホーム直下の .env.telemetry は案件ごとでないため、別の案件の宛先へ送らない）。
#   起動の終了時の送信もしない。export は理由を出して止める。
# - send: true：ledger.py check-env が、送るための準備（送信の部品・接続文字列）を確かめる（export_telemetry.py check。値は出さない）。
#   セッション開始（Hook の --derived-only）と run の前の確認には入れない。
# - 書いていない（未定・1.12 の無い案件）：今までどおり。
# - project_scope.yaml が読めない・値の形が違う：「無い」と読まず、送らない／知らせる。
import os
import subprocess
import sys

import pytest
import yaml
from test_export_telemetry import SECRET, _exec, _w, ws  # noqa: F401  （ws は fixture）
from test_init_scope import _ledger, repo  # noqa: F401  （repo は fixture：tools と Hook を写した一時の場所）

import export_telemetry as et  # noqa: E402
import telemetry_run_end as tre  # noqa: E402

KEY = "APPLICATIONINSIGHTS_CONNECTION_STRING"
SECTION = "仕組みの道具の準備"


def _scope(root, telemetry) -> None:
    data = {} if telemetry is ... else {"telemetry": telemetry}
    (root / "project_scope.yaml").write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")


class Boom:
    """作られたら落ちる送信器（送らないはずの経路で、送信の準備まで進んでいないことを確かめる）。"""
    def __init__(self, *a, **k):
        raise AssertionError("送信器が作られた")


@pytest.fixture(autouse=True)
def _no_real_outside_env(tmp_path_factory, monkeypatch):
    """この端末の本物の設定ファイル（ホーム直下の .env.telemetry）を、どのテストも読まない（読むと環境変数に残り、他のテストを壊す）。"""
    monkeypatch.setattr(et, "_outside_env_file", lambda: tmp_path_factory.mktemp("noenv") / ".env.telemetry")


@pytest.fixture()
def no_sending(monkeypatch):
    monkeypatch.setattr(et, "AzureMonitorSender", Boom)
    monkeypatch.setattr(tre, "_state", {"settings_loaded": False, "sender": None})
    monkeypatch.setattr(tre, "_new_sender", Boom)
    monkeypatch.setenv(KEY, SECRET)


# --- 設定の読み方 ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("telemetry, expected", [(..., None), (None, None), ({}, None), ({"send": None}, None),
                                                  ({"send": True}, True), ({"send": False}, False)])
def test_send_setting(ws, telemetry, expected):  # noqa: F811
    _scope(ws, telemetry)
    assert et.send_setting(ws) is expected


def test_send_setting_without_a_scope_file_is_undecided(tmp_path):
    assert et.send_setting(tmp_path) is None


@pytest.mark.parametrize("text", ["telemetry: {send: 'no'}\n", "telemetry: {send: 0}\n", "telemetry: true\n", "telemetry: [\n"])
def test_unreadable_or_wrong_setting_is_an_error_not_undecided(tmp_path, text):
    (tmp_path / "project_scope.yaml").write_text(text, encoding="utf-8")
    with pytest.raises(ValueError):
        et.send_setting(tmp_path)


# --- send: false なら送らない ---------------------------------------------------------------------------


def _execution(root) -> dict:
    """送る対象になる実行の記録（test_run_end_telemetry と同じ形。薄い記録だと、送る判定の前にイベントにならず抜ける）。"""
    record = _exec("EXEC-DEV-XXX-01-02", "DEV-XXX-01", 2, "succeeded", executor="試験者")
    _w(root / "ledger" / "executions" / "EXEC-DEV-XXX-01-02.yaml", record)
    return record


def test_the_execution_record_would_be_sent_otherwise(ws):  # noqa: F811
    """前提の確認：この記録は、送らない判定が無ければイベントになる（下の2件が、判定で止まったことを示すため）。"""
    assert et.run_end_event(ws, "task", _execution(ws), "") is not None


def test_run_end_does_not_send_when_send_is_false(ws, no_sending, capsys):  # noqa: F811
    _scope(ws, {"send": False})

    tre.send_run_end("task", _execution(ws), root=ws)

    out = capsys.readouterr()
    assert "送りました" not in out.out and out.err == ""      # 送信器が作られれば Boom が「送れませんでした」を出す


def test_run_end_does_not_send_when_the_setting_is_unreadable(ws, no_sending, capsys):  # noqa: F811
    _scope(ws, {"send": "no"})

    tre.send_run_end("task", _execution(ws), root=ws)

    err = capsys.readouterr().err
    assert "送れませんでした（ValueError）" in err and SECRET not in err


def test_export_stops_when_send_is_false(ws, no_sending, capsys):  # noqa: F811
    _scope(ws, {"send": False})

    assert et.main(["--root", str(ws), "export"]) == 1
    assert "telemetry.send が false" in capsys.readouterr().err
    assert et.load_sent(ws) == set()


def test_export_dry_run_is_allowed_when_send_is_false(ws, no_sending):  # noqa: F811
    _scope(ws, {"send": False})
    assert et.main(["--root", str(ws), "export", "--dry-run"]) == 0


def test_export_still_sends_when_send_is_true(ws, monkeypatch):  # noqa: F811
    """反対側：true なら止めない（false の判定が、true・未定まで止めていないこと）。"""
    _scope(ws, {"send": True})
    monkeypatch.setenv(KEY, SECRET)
    (ws / ".env.telemetry").write_text(f"{et.SEND_FROM_HERE_KEY}=true\n", encoding="utf-8")
    calls = []
    monkeypatch.setattr(et, "export", lambda root, events, factory: (calls.append(len(events)), (0, 0))[1])

    assert et.main(["--root", str(ws), "export"]) == 0
    assert calls


# --- check（送るための準備） -----------------------------------------------------------------------------


def _check(root, home, **env_extra):
    env = {k: v for k, v in os.environ.items() if k != KEY}
    # 子の出力の文字コードを UTF-8 に固定する（下の encoding と合わせる。PowerShell の設定に PYTHONIOENCODING があり、
    # Bash には無い端末で、Bash から流すと cp932 の出力を UTF-8 として読み、文面の断言が落ちた）
    env.update({"USERPROFILE": str(home), "HOME": str(home), "PYTHONIOENCODING": "utf-8", **env_extra})
    return subprocess.run([sys.executable, str(et.Path(et.__file__)), "--root", str(root), "check"],
                          capture_output=True, encoding="utf-8", errors="replace", env=env, timeout=60)


@pytest.fixture()
def parts_installed():
    if et._missing_parts():
        pytest.skip("送信の部品（requirements-telemetry.txt）が入っていない")


def test_check_reports_a_missing_connection_string(tmp_path, parts_installed):
    home = tmp_path / "home"
    home.mkdir()

    proc = _check(tmp_path, home)

    assert proc.returncode == 1
    assert "接続文字列 APPLICATIONINSIGHTS_CONNECTION_STRING が" in proc.stderr and ".env.telemetry に書く" in proc.stderr


def test_check_finds_the_connection_string_in_the_home_file_without_showing_it(tmp_path, parts_installed):
    home = tmp_path / "home"
    home.mkdir()
    (home / ".env.telemetry").write_text(f"{KEY}={SECRET}\n", encoding="utf-8")
    (tmp_path / ".env.telemetry").write_text(f"{et.SEND_FROM_HERE_KEY}=true\n", encoding="utf-8")

    proc = _check(tmp_path, home)

    assert proc.returncode == 0, proc.stderr
    assert SECRET not in proc.stdout + proc.stderr and "11111111" not in proc.stdout + proc.stderr


def test_check_reports_missing_parts(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(et, "_missing_parts", lambda: ["dotenv", "azure.monitor.opentelemetry"])
    monkeypatch.delenv(KEY, raising=False)

    assert et.main(["--root", str(tmp_path), "check"]) == 1
    err = capsys.readouterr().err
    assert "送信の部品が入っていません" in err and "requirements-telemetry.txt" in err
    assert "設定ファイルは読んでいません" in err          # 部品が無いと、ファイルを読めたとは言わない


# --- check-env への登録 ----------------------------------------------------------------------------------


@pytest.mark.parametrize("telemetry", [..., None, {"send": None}, {"send": False}])
def test_no_check_unless_send_is_true(telemetry):
    scope = {} if telemetry is ... else {"telemetry": telemetry}
    assert tre.env_check_items(scope) == ([], [])


def test_send_true_adds_the_check_command():
    [item], static = tre.env_check_items({"telemetry": {"send": True}})

    assert static == []
    assert item["run"][0] == sys.executable and item["run"][1].endswith("export_telemetry.py") and item["run"][-1] == "check"


@pytest.mark.parametrize("telemetry", [{"send": "yes"}, "send", {"send": 1}])
def test_wrong_setting_is_reported_by_check_env(telemetry):
    items, [(name, status, _fix)] = tre.env_check_items({"telemetry": telemetry})

    assert items == [] and "true か false" in status


def _env_without_key(home):
    env = {k: v for k, v in os.environ.items() if k != KEY}
    env.update({"USERPROFILE": str(home), "HOME": str(home)})
    return env


def test_check_env_checks_telemetry_only_when_send_is_true(repo, tmp_path):  # noqa: F811
    home = tmp_path / "home"
    home.mkdir()
    _scope(repo, {"send": True})

    def run(*args):
        return subprocess.run([sys.executable, str(repo / "tools" / "ledger.py"), *args], cwd=repo, capture_output=True,
                              encoding="utf-8", errors="replace", env=_env_without_key(home), timeout=300)

    full = run("check-env")
    assert full.returncode == 1 and f"## {SECTION}" in full.stdout and "開発の記録の送信" in full.stdout
    hook = run("check-env", "--stage", "presence", "--derived-only", "--brief")      # セッション開始の Hook が呼ぶ形
    assert "開発の記録の送信" not in hook.stdout

    _scope(repo, {"send": False})
    assert f"## {SECTION}" not in run("check-env").stdout


def test_run_gate_does_not_check_telemetry(repo, tmp_path):  # noqa: F811
    """run・run-review の前の確認（存在と依存サービス）は、送信の準備が無くても止めない。"""
    home = tmp_path / "home"
    home.mkdir()
    _scope(repo, {"send": True})
    code = ("import sys; sys.path.insert(0, 'tools'); import telemetry_run_end as t; t.register();"
            "from ledgerlib.checks import environment as e; print(repr(e._environment_report()))")
    proc = subprocess.run([sys.executable, "-c", code], cwd=repo, capture_output=True, encoding="utf-8", errors="replace",
                          env=_env_without_key(home), timeout=300)

    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "None"
