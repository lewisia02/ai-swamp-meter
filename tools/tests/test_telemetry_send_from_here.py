# 開発の記録を送るのは、「この作業ツリーから送る」と明示した作業ツリーからだけ（BACKLOG の #292）。
#
# 接続文字列はホーム直下（端末に1つ）に置くので、それだけで送ると、実験用の複製（worktree・clone・一時のコピー）からも
# 本物の送信先へ送り、観測のデータ（無人へ移る目安を測る材料）を汚す。
# - 作業ツリー直下の .env.telemetry に TELEMETRY_SEND_FROM_HERE=true と書いたときだけ送る。
#   このファイルは git の管理外なので、worktree・clone・bundle には写らない。
# - 環境変数・ホーム直下の .env.telemetry に書いても効かない（どの複製からも送ることになるため）。
# - 書いていなければ、起動の終了時の送信は送らず、プロセスにつき1回だけ知らせる。export は理由を出して止まる。
#   check（check-env）は、足りないこととして示す。
import subprocess

import pytest
from test_export_telemetry import SECRET, _exec, _w, ws  # noqa: F401  （ws は fixture）

import export_telemetry as et  # noqa: E402
import telemetry_run_end as tre  # noqa: E402

KEY = "APPLICATIONINSIGHTS_CONNECTION_STRING"
FROM_HERE = f"{et.SEND_FROM_HERE_KEY}=true\n"


class FakeSender:
    created = 0

    def __init__(self, *a, **k):
        FakeSender.created += 1

    def send(self, events):
        return True

    def close(self):
        pass


@pytest.fixture(autouse=True)
def _isolated(tmp_path_factory, monkeypatch):
    """本物の設定ファイル（ホーム直下）を読まない。送信器は偽物。接続文字列はある（送るかは、この作業ツリーの1行で決まる）。"""
    home = tmp_path_factory.mktemp("home") / ".env.telemetry"
    monkeypatch.setattr(et, "_outside_env_file", lambda: home)
    FakeSender.created = 0
    monkeypatch.setattr(tre, "_state", {"settings_loaded": False, "sender": None, "not_from_here_noted": False})
    monkeypatch.setattr(tre, "_new_sender", FakeSender)
    monkeypatch.setattr(tre.atexit, "register", lambda *a, **k: None)
    monkeypatch.setenv(KEY, SECRET)
    return home


def _execution(root) -> dict:
    record = _exec("EXEC-DEV-XXX-01-02", "DEV-XXX-01", 2, "succeeded")
    _w(root / "ledger" / "executions" / "EXEC-DEV-XXX-01-02.yaml", record)
    return record


# --- 判定 -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, expected", [
    (None, False),                                         # ファイルが無い
    ("OTHER=1\n", False),                                  # 書いていない
    (f"{et.SEND_FROM_HERE_KEY}=false\n", False),
    (f"{et.SEND_FROM_HERE_KEY}=\n", False),
    (FROM_HERE, True),
    (f"# コメント\n{et.SEND_FROM_HERE_KEY} = TRUE \n", True),
])
def test_sends_from_here_reads_only_the_one_line(tmp_path, text, expected):
    if text is not None:
        (tmp_path / ".env.telemetry").write_text(text, encoding="utf-8")
    assert et.sends_from_here(tmp_path) is expected


def test_a_comment_is_not_the_line(tmp_path):
    (tmp_path / ".env.telemetry").write_text(f"# {et.SEND_FROM_HERE_KEY}=true\n", encoding="utf-8")
    assert et.sends_from_here(tmp_path) is False


def test_the_home_file_and_the_environment_do_not_count(tmp_path, _isolated, monkeypatch):
    _isolated.write_text(FROM_HERE, encoding="utf-8")                    # ホーム直下に書いても
    monkeypatch.setenv(et.SEND_FROM_HERE_KEY, "true")                    # 環境変数にあっても
    et.load_settings(tmp_path)
    assert et.sends_from_here(tmp_path) is False                         # この作業ツリーには書いていない


def test_an_unreadable_file_is_not_read_as_not_written(tmp_path):
    (tmp_path / ".env.telemetry").write_bytes(b"\xff\xfe\x00broken")
    with pytest.raises(ValueError, match="読めません"):
        et.sends_from_here(tmp_path)


def test_a_git_worktree_does_not_inherit_the_line(tmp_path):
    """本物の git で：本体に書いた1行は、管理外なので worktree に写らない（複製からは送らない）。"""
    main, wt = tmp_path / "main", tmp_path / "wt"
    main.mkdir()

    def git(*args, cwd=main):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=cwd, check=True,
                       capture_output=True)

    git("init", "-q", "-b", "master")
    (main / ".gitignore").write_text(".env.*\n", encoding="utf-8")      # 案件の雛形（tools/templates/gitignore.template）と同じ
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    (main / ".env.telemetry").write_text(FROM_HERE, encoding="utf-8")
    git("worktree", "add", "-q", str(wt))
    assert et.sends_from_here(main) is True
    assert et.sends_from_here(wt) is False


# --- 起動の終了時の送信 -----------------------------------------------------------------------------------

def test_run_end_sends_when_written(ws):  # noqa: F811
    (ws / ".env.telemetry").write_text(FROM_HERE, encoding="utf-8")
    tre.send_run_end("task", _execution(ws), root=ws)
    assert FakeSender.created == 1


def test_run_end_does_not_send_from_an_unmarked_tree_and_says_so_once(ws, capsys):  # noqa: F811
    tre.send_run_end("task", _execution(ws), root=ws)
    tre.send_run_end("task", _execution(ws), root=ws)                    # loop・cycle は1つのプロセスで何度も呼ぶ
    assert FakeSender.created == 0 and et.load_sent(ws) == set()
    err = capsys.readouterr().err
    assert err.count("この作業ツリーからは送っていません") == 1 and et.SEND_FROM_HERE_KEY in err
    assert SECRET not in err


# --- まとめて送る export・準備の確認 check -----------------------------------------------------------------

def test_export_stops_from_an_unmarked_tree(ws, monkeypatch, capsys):  # noqa: F811
    calls = []
    monkeypatch.setattr(et, "export", lambda root, events, factory: (calls.append(1), (0, 0))[1])
    assert et.main(["--root", str(ws), "export"]) == 1
    assert calls == []
    assert et.SEND_FROM_HERE_KEY in capsys.readouterr().err


def test_export_sends_from_a_marked_tree(ws, monkeypatch):  # noqa: F811
    (ws / ".env.telemetry").write_text(FROM_HERE, encoding="utf-8")
    calls = []
    monkeypatch.setattr(et, "export", lambda root, events, factory: (calls.append(1), (0, 0))[1])
    assert et.main(["--root", str(ws), "export"]) == 0
    assert calls == [1]


def test_check_reports_an_unmarked_tree(tmp_path, capsys):
    if et._missing_parts():
        pytest.skip("送信の部品（requirements-telemetry.txt）が入っていない")
    assert et.main(["--root", str(tmp_path), "check"]) == 1
    assert "この作業ツリーから送るとは書かれていません" in capsys.readouterr().err
    (tmp_path / ".env.telemetry").write_text(FROM_HERE, encoding="utf-8")
    assert et.main(["--root", str(tmp_path), "check"]) == 0
