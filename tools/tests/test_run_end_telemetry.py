# OB-01 順3：ヘッドレスの起動が終わるたびに、その1回分を送る（実行した端末の人が、その場で送る）。
#
# - 台帳のコード（ledgerlib）は、送る道具を知らない。`ledgerlib/agents/run_end.py` の呼び出し口に、入口が関数を登録する。
# - 送る条件は、接続文字列が登録されていること（環境変数・設定ファイル）。無い・空・空白だけなら、何も送らず、何も出さない。
# - 送れなくても、送信器が作れなくても、通知先が例外を投げても、実行の結果は変わらない（型名だけを出す。接続文字列を出さない）。
# - 同じ鍵は二重に送らない。1つのプロセスでは、送信器を1回だけ作る。
# - テストは、本物に送らない（conftest が接続文字列を空文字にする）。
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from test_export_telemetry import SECRET, _exec, _w, ws  # noqa: F401  （ws は fixture）
from test_failure_triage import DRIVER
from test_run_brief import repo  # noqa: F401  （repo は fixture：隔離した台帳と偽の claude で `run` を流せる）

import export_telemetry as et  # noqa: E402  （test_export_telemetry が tools/ を sys.path に入れる）
import telemetry_run_end as tre  # noqa: E402
from ledgerlib.agents import run_end  # noqa: E402

TOOLS = Path(__file__).resolve().parents[1]
KEY = "APPLICATIONINSIGHTS_CONNECTION_STRING"


class FakeSender:
    created = 0
    sent: list = []
    ok = True
    boom: BaseException | None = None
    closed = 0
    timeout = 0

    def __init__(self, connection_string: str = "", flush_timeout_millis: int = 0) -> None:
        FakeSender.created += 1
        FakeSender.timeout = flush_timeout_millis

    def send(self, events):
        if FakeSender.boom:
            raise FakeSender.boom
        FakeSender.sent += events
        return FakeSender.ok

    def close(self):
        FakeSender.closed += 1


@pytest.fixture(autouse=True)
def _fresh(monkeypatch, tmp_path_factory):
    FakeSender.created, FakeSender.sent, FakeSender.ok, FakeSender.boom, FakeSender.closed = 0, [], True, None, 0
    monkeypatch.setattr(tre, "_state", {"settings_loaded": False, "sender": None, "not_from_here_noted": False})
    monkeypatch.setattr(tre, "_new_sender", lambda conn: FakeSender(conn, tre.RUN_END_FLUSH_TIMEOUT_MILLIS))
    monkeypatch.setattr(tre.atexit, "register", lambda *a, **k: None)           # テストのプロセスの終わりに、何も登録しない
    monkeypatch.setattr(et, "_outside_env_file", lambda: tmp_path_factory.mktemp("noenv") / ".env.telemetry")
    yield
    run_end.unregister_all_run_end_handlers()


FROM_HERE = f"{et.SEND_FROM_HERE_KEY}=true\n"


@pytest.fixture()
def registered(monkeypatch, ws):  # noqa: F811
    """接続文字列があり、この作業ツリーから送ると書いてある（作業ツリー直下の .env.telemetry）。"""
    monkeypatch.setenv(KEY, SECRET)
    (ws / ".env.telemetry").write_text(FROM_HERE, encoding="utf-8")


def _execution(root, eid="EXEC-DEV-XXX-01-02", attempt=2, status="succeeded", **extra):
    record = _exec(eid, "DEV-XXX-01", attempt, status, **extra)
    _w(root / "ledger" / "executions" / f"{eid}.yaml", record)
    return record


def test_a_registered_connection_string_sends_exactly_one_event(ws, registered, capsys):  # noqa: F811
    record = _execution(ws, executor="早川")
    tre.send_run_end("task", record, root=ws)
    [ev] = FakeSender.sent
    assert ev["key"] == "execution:EXEC-DEV-XXX-01-02" and ev["name"] == et.EVENT_COMPLETED
    a = ev["attributes"]
    assert a["user_name"] == "早川" and a["event_key"] == ev["key"] and a["project"] == "架空の案件"
    assert a["cost_usd"] == 0.5 and a["feature_id"] == "FUNC-AAA" and a["work_item_id"] == "15"
    assert a["test_result"] == "" and a["result_summary"] == ""          # 実行の後の検証で決まる値は、まだ無い
    assert a["retry_reason"] == "api_error_cancelled"                    # 前の実行（cancelled）から決まる
    assert FakeSender.timeout == 10000
    assert "開発の記録：1件送りました" in capsys.readouterr().out
    assert ev["key"] in et.load_sent(ws)


def test_the_run_end_event_equals_the_batch_event_except_the_verification_fields(ws, registered):  # noqa: F811
    """まとめて送る側と同じ形・同じ鍵。実行の後で決まる2項目だけが違う（取りこぼしの補充で、鍵が一致して二重にならない）。"""
    record = _execution(ws, executor="早川")
    tre.send_run_end("task", record, root=ws)
    run_end_ev = FakeSender.sent[0]
    batch_ev = {e["key"]: e for e in et.build_events(ws, "executions")}[run_end_ev["key"]]
    assert run_end_ev["name"] == batch_ev["name"] and run_end_ev["time"] == batch_ev["time"]
    differing = {k for k in batch_ev["attributes"] if batch_ev["attributes"][k] != run_end_ev["attributes"].get(k)}
    assert differing <= {"test_result", "result_summary"}
    assert differing                                                     # 比べる対象が空でない（2項目は実際に違う）


@pytest.mark.parametrize("value", [None, "", "   "])
def test_without_a_connection_string_nothing_is_sent_and_nothing_is_printed(ws, monkeypatch, capsys, value):  # noqa: F811
    if value is None:
        monkeypatch.delenv(KEY, raising=False)
    else:
        monkeypatch.setenv(KEY, value)
    tre.send_run_end("task", _execution(ws), root=ws)
    assert FakeSender.created == 0 and FakeSender.sent == []
    out = capsys.readouterr()
    assert out.out == "" and out.err == ""
    assert not (ws / "runs" / "telemetry" / "sent.jsonl").exists()


def test_an_empty_environment_value_keeps_a_settings_file_from_being_used(ws, monkeypatch, tmp_path_factory):  # noqa: F811
    """conftest の柵そのもの：空文字の環境変数は「設定済み」なので、設定ファイルの本物の値で上書きされない。"""
    home_file = tmp_path_factory.mktemp("home") / ".env.telemetry"
    home_file.write_text(f"{KEY}={SECRET}\n", encoding="utf-8")
    monkeypatch.setattr(et, "_outside_env_file", lambda: home_file)
    (ws / ".env.telemetry").write_text(FROM_HERE, encoding="utf-8")       # この作業ツリーからは送る（柵だけを確かめる）
    assert os.environ[KEY] == ""                                          # conftest が設定した
    tre.send_run_end("task", _execution(ws), root=ws)
    assert FakeSender.created == 0 and os.environ[KEY] == ""
    # 反応する入力：変数が無ければ、同じファイルの値が使われて送る
    monkeypatch.delenv(KEY)
    monkeypatch.setattr(tre, "_state", {"settings_loaded": False, "sender": None})
    tre.send_run_end("task", _execution(ws), root=ws)
    assert FakeSender.created == 1


def test_the_same_event_is_not_sent_twice(ws, registered):  # noqa: F811
    record = _execution(ws)
    tre.send_run_end("task", record, root=ws)
    tre.send_run_end("task", record, root=ws)
    assert len(FakeSender.sent) == 1
    # まとめて送る側（補充）も、送信済みの鍵を飛ばす。ws の実行は4件で、残りの3件が未送信
    assert et.export(ws, et.build_events(ws, "executions"), lambda: FakeSender())[0] == 3
    assert [e["key"] for e in FakeSender.sent].count("execution:EXEC-DEV-XXX-01-02") == 1


def test_one_sender_is_made_per_process_even_for_many_runs(ws, registered):  # noqa: F811
    for n, eid in enumerate(["EXEC-DEV-XXX-01-02", "EXEC-DEV-XXX-01-03"]):
        tre.send_run_end("task", _execution(ws, eid, attempt=2 + n), root=ws)
    assert FakeSender.created == 1 and len(FakeSender.sent) == 2
    tre._close_sender()
    assert FakeSender.closed == 1


@pytest.mark.parametrize("how", ["send_raises", "send_times_out", "sender_cannot_be_made"])
def test_failures_never_reach_the_run_and_never_print_the_secret(ws, registered, capsys, monkeypatch, how):  # noqa: F811
    if how == "send_raises":
        FakeSender.boom = ConnectionError(SECRET)
    elif how == "send_times_out":
        FakeSender.ok = False
    else:
        def broken(conn):
            raise ImportError(SECRET)
        monkeypatch.setattr(tre, "_new_sender", broken)
    tre.send_run_end("task", _execution(ws), root=ws)                      # 例外にならない
    err = capsys.readouterr().err
    assert "開発の記録：送れませんでした" in err
    assert "InstrumentationKey" not in err and "secret.example" not in err
    assert not (ws / "runs" / "telemetry" / "sent.jsonl").exists() or "EXEC-DEV-XXX-01-02" not in (
        ws / "runs" / "telemetry" / "sent.jsonl").read_text(encoding="utf-8")      # 送れなかった分は、送信済みに入れない


def test_a_failed_send_is_sent_by_the_later_batch_export(ws, registered):  # noqa: F811
    FakeSender.ok = False
    tre.send_run_end("task", _execution(ws), root=ws)
    FakeSender.ok = True
    done, left = et.export(ws, et.build_events(ws, "executions"), lambda: FakeSender())
    assert left == 0 and "execution:EXEC-DEV-XXX-01-02" in {e["key"] for e in FakeSender.sent}


def test_a_local_run_record_is_sent_with_its_executor(ws, registered):  # noqa: F811
    record = {"feature_id": "FUNC-AAA", "agent_type": "feature-reviewer", "is_error": False, "executor": "早川",
              "started_at": "2026-01-10T10:00:00+09:00", "finished_at": "2026-01-10T10:01:00+09:00", "total_cost_usd": 0.2}
    tre.send_run_end("local", record, "review-FUNC-AAA-exec", root=ws)
    [ev] = FakeSender.sent
    assert ev["key"] == "local-run:review-FUNC-AAA-exec:2026-01-10T10:00:00+09:00" and ev["name"] == et.EVENT_COMPLETED
    assert ev["attributes"]["user_name"] == "早川" and ev["attributes"]["cost_usd"] == 0.2


def test_an_execution_in_a_status_that_has_no_event_is_not_sent(ws, registered):  # noqa: F811
    tre.send_run_end("task", _execution(ws, status="running"), root=ws)
    assert FakeSender.sent == []


def test_the_previous_execution_is_found_by_exact_file_name(ws):  # noqa: F811
    """別の Task（接頭辞が同じ）の記録を、前の実行と取り違えない。"""
    # 別の Task の記録。取り違えたら、開始が遅いので「前の実行」に選ばれてしまう日時にする
    _w(ws / "ledger" / "executions" / "EXEC-DEV-XXX-01-05-01.yaml",
       _exec("EXEC-DEV-XXX-01-05-01", "DEV-XXX-01-05", 1, "failed", started_at="2026-01-10T10:30:00+09:00"))
    second = _exec("EXEC-DEV-XXX-01-02", "DEV-XXX-01", 2, "succeeded")
    assert et._previous_execution(ws, second)["execution_id"] == "EXEC-DEV-XXX-01-01"
    assert et._previous_execution(ws, _exec("EXEC-DEV-XXX-01-01", "DEV-XXX-01", 1, "cancelled")) is None


# ---------- 呼び出し口（ledgerlib/agents/run_end.py） ----------

def test_notify_with_nothing_registered_does_nothing(capsys):
    run_end.notify_run_end("task", {"x": 1})
    assert capsys.readouterr().err == ""


def test_notify_survives_a_handler_that_raises_and_still_calls_the_others(capsys):
    calls = []

    def bad(kind, record, stem):
        raise RuntimeError(SECRET)

    run_end.register_run_end_handler(bad)
    run_end.register_run_end_handler(lambda kind, record, stem: calls.append((kind, record, stem)))
    run_end.notify_run_end("task", {"x": 1}, "s")
    err = capsys.readouterr().err
    assert "RuntimeError" in err and "InstrumentationKey" not in err
    assert calls == [("task", {"x": 1}, "s")]


def test_registering_the_same_handler_twice_calls_it_once():
    calls = []

    def handler(kind, record, stem):
        calls.append(kind)

    run_end.register_run_end_handler(handler)
    run_end.register_run_end_handler(handler)
    run_end.notify_run_end("task", {})
    assert calls == ["task"]


def test_the_ledger_package_does_not_name_the_sender():
    """向きの固定：run_end は中立で、送る道具の名前を持たない。"""
    text = (TOOLS / "ledgerlib" / "agents" / "run_end.py").read_text(encoding="utf-8")
    assert "export_telemetry" not in text and "Application Insights" not in text


def test_the_entry_script_registers_the_sender_only_when_run_as_a_script():
    text = (TOOLS / "ledger.py").read_text(encoding="utf-8")
    before, after = text.split('if __name__ == "__main__":')
    assert "telemetry_run_end.register()" in after and "telemetry_run_end" not in before


# ---------- ledger.py run を通して（偽の claude。登録した入口と同じ形） ----------

#: DRIVER（偽の claude で ledger.py を読み込み main() を呼ぶ）に、送信の登録と偽の送信器を足したもの。
#: ledger.py を `__main__` として動かさないので、登録はここで行う（入口の登録の有無は上のテストが確かめる）。
_REGISTER = '''
import telemetry_run_end as tre
class _S:
    def __init__(self, *a, **k): pass
    def send(self, events):
        if os.environ.get("FAKE_SEND_MODE") == "raise":
            raise ConnectionError(os.environ.get("APPLICATIONINSIGHTS_CONNECTION_STRING", ""))
        with open(os.environ["SENT_LOG"], "a", encoding="utf-8") as f:
            for ev in events:
                f.write(json.dumps(ev, ensure_ascii=False) + "\\n")
        return True
    def close(self): pass
tre._new_sender = lambda conn: _S()
tre.register()
'''


#: DRIVER の偽の claude に、結果を選べる環境変数を足す（FAKE_NO_CLAUDE：claude が無い／FAKE_INTERRUPT：Ctrl+C／FAKE_REPORT：完了報告を書く／
#: FAKE_IS_ERROR・FAKE_TERMINAL：エラー終了と打ち切りの理由）
_FAKE_RESULT_LINE = 'result = {"is_error": False,'
_FAKE_RESULT_REPLACEMENT = '''if os.environ.get("FAKE_NO_CLAUDE"): raise FileNotFoundError("claude")
{i}if os.environ.get("FAKE_INTERRUPT"): raise KeyboardInterrupt()
{i}if os.environ.get("FAKE_REPORT"):
{i}    Path(os.environ["FAKE_REPORT"]).parent.mkdir(parents=True, exist_ok=True)
{i}    Path(os.environ["FAKE_REPORT"]).write_text("status: completed\\n", encoding="utf-8")
{i}result = {{"is_error": os.environ.get("FAKE_IS_ERROR") == "1", "terminal_reason": os.environ.get("FAKE_TERMINAL", "completed"),'''


def _driver_with_sender() -> str:
    assert _FAKE_RESULT_LINE in DRIVER
    start = DRIVER.index(_FAKE_RESULT_LINE)
    indent = " " * (start - DRIVER.rindex("\n", 0, start) - 1)
    driver = DRIVER.replace(_FAKE_RESULT_LINE, _FAKE_RESULT_REPLACEMENT.format(i=indent), 1)
    head, tail = driver.rsplit("\nsys.argv = [", 1)
    return head + "\n" + _REGISTER + "\nsys.argv = [" + tail


def _run_registered(root, task, *, secret, mode="", name="早川", fake=None, from_here=True):
    (root / "driver.py").write_text(_driver_with_sender(), encoding="utf-8")
    if from_here:     # 案件の .gitignore の雛形（tools/templates/gitignore.template の `.env.*`）と同じく、git の管理外に置く
        with (root / ".git" / "info" / "exclude").open("a", encoding="utf-8") as exclude:
            exclude.write(".env.telemetry\n")
        (root / ".env.telemetry").write_text(FROM_HERE, encoding="utf-8")
    env = {**os.environ, "PYTHONUTF8": "1", "FAKE_LOG": str(root / "prompts.log"), "FAKE_RESULT": str(root / "result.txt"),
           "SENT_LOG": str(root / "sent-events.jsonl"), "TELEMETRY_USER_NAME": name, KEY: secret, "FAKE_SEND_MODE": mode,
           **(fake or {})}
    return subprocess.run([sys.executable, str(root / "driver.py"), str(root), "run", task], cwd=root, capture_output=True,
                          encoding="utf-8", errors="replace", env=env)


def _sent_events(root):
    path = root / "sent-events.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


#: 偽の claude の `run` の結果（実行の状態, Task の状態）。偽の claude は完了報告を書かないので failed になる。送信の有無・成否に左右されない
FAKE_RUN_OUTCOME = ("failed", "failed")


def _task_status(root):
    return yaml.safe_load((root / "ledger" / "tasks" / "TST-100-01.yaml").read_text(encoding="utf-8"))["status"]


def _only_execution(root):
    [path] = list((root / "ledger" / "executions").glob("*.yaml"))
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_run_sends_one_event_with_the_executor_when_registered(repo):  # noqa: F811
    r = _run_registered(repo, "TST-100-01", secret=SECRET)
    assert (repo / "prompts.log").exists(), r.stdout + r.stderr
    [ev] = _sent_events(repo)
    execution = _only_execution(repo)
    assert execution["executor"] == "早川"
    assert ev["key"] == f"execution:{execution['execution_id']}" and ev["name"] == et.STATUS_TO_EVENT[execution["status"]]
    assert ev["attributes"]["user_name"] == "早川" and ev["attributes"]["task_id"] == "TST-100-01"
    assert ev["attributes"]["cost_usd"] == 0.1
    assert "開発の記録：1件送りました" in r.stdout


def test_run_sends_nothing_when_the_connection_string_is_empty(repo):  # noqa: F811
    r = _run_registered(repo, "TST-100-01", secret="")
    assert (repo / "prompts.log").exists(), r.stdout + r.stderr
    assert _sent_events(repo) == [] and "開発の記録" not in r.stdout + r.stderr
    assert (_only_execution(repo)["status"], _task_status(repo)) == FAKE_RUN_OUTCOME


def test_a_failing_send_does_not_change_the_run(repo):  # noqa: F811
    r = _run_registered(repo, "TST-100-01", secret=SECRET, mode="raise")
    assert (repo / "prompts.log").exists(), r.stdout + r.stderr
    assert _sent_events(repo) == []
    assert "開発の記録：送れませんでした（ConnectionError）" in r.stderr
    assert "InstrumentationKey" not in r.stdout + r.stderr                 # 例外の本文（接続文字列）を出さない
    assert (_only_execution(repo)["status"], _task_status(repo)) == FAKE_RUN_OUTCOME      # 送れなくても、実行の結果は同じ


@pytest.mark.parametrize("fake, status, event", [
    ({"FAKE_REPORT": "runs/reports/TST-100-01.yaml"}, "succeeded", et.EVENT_COMPLETED),
    ({}, "failed", et.EVENT_FAILED),                                                    # 完了報告が無い
    ({"FAKE_IS_ERROR": "1", "FAKE_TERMINAL": "api_error"}, "cancelled", et.EVENT_CANCELLED),   # 実装の前に API エラーで打ち切り
    ({"FAKE_NO_CLAUDE": "1"}, "failed", et.EVENT_FAILED),                               # claude コマンドが無い
])
def test_every_way_a_run_ends_sends_its_event(repo, fake, status, event):  # noqa: F811
    fake = {k: str(repo / v) if k == "FAKE_REPORT" else v for k, v in fake.items()}
    r = _run_registered(repo, "TST-100-01", secret=SECRET, fake=fake)
    execution = _only_execution(repo)
    assert execution["status"] == status, r.stdout + r.stderr
    [ev] = _sent_events(repo)
    assert ev["name"] == event and ev["key"] == f"execution:{execution['execution_id']}"
    assert ev["attributes"]["status"] == status and ev["attributes"]["user_name"] == "早川"


def test_an_interrupted_run_sends_nothing(repo):  # noqa: F811
    """Ctrl+C で止めた実行は、結果（費用など）を持たない。実行の記録は failed・試行に数えない で書き戻されるが、送らない。"""
    r = _run_registered(repo, "TST-100-01", secret=SECRET, fake={"FAKE_INTERRUPT": "1"})
    execution = _only_execution(repo)
    assert execution["status"] == "failed" and execution.get("excluded_from_attempts") is True, r.stdout + r.stderr
    assert _sent_events(repo) == [] and "開発の記録" not in r.stdout


def test_a_lightweight_analysis_record_is_sent_when_registered(tmp_path, registered, monkeypatch, ws):  # noqa: F811
    """独立分析・レビューなどの軽量な記録（*-exec.yaml）。保存の後に、種類 local で通知する。"""
    from ledgerlib.agents import common
    run_end.register_run_end_handler(lambda kind, record, stem: tre.send_run_end(kind, record, stem, root=ws))
    monkeypatch.setenv("TELEMETRY_USER_NAME", "早川")
    fake = common.HeadlessResult(stdout="", stderr="", result_json={"is_error": True, "total_cost_usd": 0.3}, is_error=True,
                                 result_text="", started_at="2026-11-06T10:00:00+09:00", finished_at="2026-11-06T10:01:00+09:00")
    monkeypatch.setattr(common, "_run_claude_headless", lambda *a, **k: fake)
    rc = common._run_readonly_analysis("feature-reviewer", "FUNC-AAA", "p", tmp_path / "r.yaml", tmp_path / "review-FUNC-AAA-exec.yaml",
                                       "findings", "next")
    assert rc == 1                                                          # 分析がエラー終了でも、記録は保存して送る
    [ev] = FakeSender.sent
    assert ev["key"].startswith("local-run:review-FUNC-AAA-exec:") and ev["name"] == et.EVENT_FAILED
    assert ev["attributes"]["user_name"] == "早川" and ev["attributes"]["cost_usd"] == 0.3
