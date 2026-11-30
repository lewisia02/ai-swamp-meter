# tools/export_telemetry.py（実行記録をApplication Insightsのカスタムイベントへ変換・送信）の検査。
#
# 台帳は一時フォルダに最小の形で作る。Azureへは送らない（送信は偽の送り手、またはローカルの偽の受け口）。
import http.server
import json
import os
import pathlib
import socket
import subprocess
import sys
import threading

import pytest
import yaml

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import export_telemetry as et  # noqa: E402

REPO_ROOT_FOR_TEST = TOOLS.parent
_REAL_OUTSIDE_ENV_FILE = et._outside_env_file  # 自動で差し替える前の本物（置き場所の検査用）

SECRET = "InstrumentationKey=11111111-2222-3333-4444-555555555555;IngestionEndpoint=https://secret.example/"


@pytest.fixture(autouse=True)
def _no_real_outside_env(tmp_path_factory, monkeypatch):
    """この端末の本物の設定ファイルを、どのテストも読まない。"""
    monkeypatch.setattr(et, "_outside_env_file", lambda: tmp_path_factory.mktemp("noenv") / ".env.telemetry")


def _w(path: pathlib.Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")


def _exec(eid, task, attempt, status, *, usage=True, model=True, finished=True, **extra):
    d = {"execution_id": eid, "task_id": task, "attempt": attempt, "status": status,
         "started_at": "2026-01-10T10:00:00+09:00", "execution_mode": "headless",
         "transcript_ref": "(session_id=abc-123)"}
    if finished:
        d["finished_at"] = "2026-01-10T10:02:30+09:00"
    if usage:
        d["usage"] = {"input_tokens": 10, "output_tokens": 20, "cache_read_input_tokens": 300,
                      "cache_creation_input_tokens": 40}
        d["total_cost_usd"] = 0.5
    if model:
        d["model_usage"] = {
            "provider.model-a": {"costUSD": 0.1, "canonicalModel": "model-a", "costBasis": "list"},
            "model-b": {"costUSD": 0.4, "canonicalModel": "model-b", "costBasis": "list"},
        }
    d.update(extra)
    return d


@pytest.fixture()
def ws(tmp_path):
    root = tmp_path
    _w(root / "project_state.yml", {"案件名": "架空の案件"})
    led = root / "ledger"
    _w(led / "tasks" / "DEV-XXX-01.yaml", {"id": "DEV-XXX-01", "feature_id": "FUNC-AAA", "status": "completed",
                                          "title": "一覧の画面を作る\n（改行を含む）",
                                          "objective": "秘密にしたい長い目的の本文"})
    _w(led / "tasks" / "TST-XXX-01.yaml", {"id": "TST-XXX-01", "feature_id": "FUNC-BBB", "status": "completed",
                                          "title": "あ" * 120})
    _w(led / "executions" / "EXEC-DEV-XXX-01-01.yaml", _exec("EXEC-DEV-XXX-01-01", "DEV-XXX-01", 1, "cancelled",
                                                            usage=False, model=False))
    _w(led / "executions" / "EXEC-DEV-XXX-01-02.yaml", _exec("EXEC-DEV-XXX-01-02", "DEV-XXX-01", 2, "succeeded"))
    _w(led / "executions" / "EXEC-DEV-XXX-01-03.yaml", _exec("EXEC-DEV-XXX-01-03", "DEV-XXX-01", 3, "succeeded"))
    _w(led / "executions" / "EXEC-TST-XXX-01-01.yaml", _exec("EXEC-TST-XXX-01-01", "TST-XXX-01", 1, "failed",
                                                            finished=False, terminal_reason="max_turns"))
    _w(led / "features" / "FUNC-AAA.yaml", {
        "feature_id": "FUNC-AAA",
        "plan_gates": [{"decision": "approved", "decided_by": "STK-X", "decided_at": "2026-01-09T09:00:00+09:00",
                        "plan_version": 1},
                       {"decision": "approved", "decided_by": "STK-X", "decided_at": "2026-01-11T09:00:00+09:00",
                        "plan_version": 2, "exempted_decisions": ["DEC-X(1)"]}],
        "human_gate": {"decision": "approved", "decided_by": "STK-X", "decided_at": "2026-01-12T09:00:00+09:00",
                       "subject_revision": "abc1234"},
    })
    _w(root / "telemetry_map.yaml", {"tasks": {"DEV-XXX-01": 15}, "features": {"FUNC-AAA": 7, "FUNC-BBB": 8}})
    return root


def _by_key(events):
    return {e["key"]: e for e in events}


def test_statuses_map_to_their_events(ws):
    ev = _by_key(et.build_events(ws, "executions"))
    assert ev["execution:EXEC-DEV-XXX-01-01"]["name"] == et.EVENT_CANCELLED
    assert ev["execution:EXEC-DEV-XXX-01-02"]["name"] == et.EVENT_COMPLETED
    assert ev["execution:EXEC-TST-XXX-01-01"]["name"] == et.EVENT_FAILED


def test_missing_fields_do_not_break_and_are_sent_empty(ws):
    ev = _by_key(et.build_events(ws, "executions"))
    a = ev["execution:EXEC-DEV-XXX-01-01"]["attributes"]  # usage・model_usage が無い
    assert a["model"] == "" and a["total_tokens"] == 0 and a["cost_usd"] == ""
    b = ev["execution:EXEC-TST-XXX-01-01"]["attributes"]  # finished_at が無い
    assert b["finished_at"] == "" and b["duration_sec"] == ""
    for e in ev.values():
        for v in e["attributes"].values():
            assert isinstance(v, (str, int, float, bool))


def test_values_are_converted_as_designed(ws):
    a = _by_key(et.build_events(ws, "executions"))["execution:EXEC-DEV-XXX-01-02"]["attributes"]
    assert a["model"] == "model-b"  # 費用の大きいモデルの正規化名
    assert a["cost_basis"] == "list"
    assert a["total_tokens"] == 370 and a["cache_read_tokens"] == 300
    assert a["duration_sec"] == 150.0
    assert a["session_id"] == "abc-123"
    assert a["project"] == "架空の案件"


def test_summary_removes_newlines_and_is_cut():
    assert et.summarize("あ\nい\r\n う") == "あ い う"
    s = et.summarize("x" * 200)
    assert len(s) == et.SUMMARY_MAX and s.endswith("…")


def test_retry_reason_and_test_result(ws):
    ev = _by_key(et.build_events(ws, "executions"))
    a1 = ev["execution:EXEC-DEV-XXX-01-01"]["attributes"]
    a2 = ev["execution:EXEC-DEV-XXX-01-02"]["attributes"]
    a3 = ev["execution:EXEC-DEV-XXX-01-03"]["attributes"]
    assert (a1["retry_reason"], a2["retry_reason"], a3["retry_reason"]) == ("", "api_error_cancelled", "test_failed")
    assert (a1["test_result"], a2["test_result"], a3["test_result"]) == ("", "failed", "passed")
    assert et.retry_reason({"status": "failed", "terminal_reason": "Timeout"}) == "timeout"
    assert et.retry_reason({"status": "failed", "terminal_reason": "max_turns"}) == "execution_error"


def test_work_item_prefers_task_then_feature(ws):
    ev = _by_key(et.build_events(ws, "executions"))
    assert ev["execution:EXEC-DEV-XXX-01-02"]["attributes"]["work_item_id"] == "15"
    assert ev["execution:EXEC-TST-XXX-01-01"]["attributes"]["work_item_id"] == "8"
    (ws / "telemetry_map.yaml").unlink()
    ev = _by_key(et.build_events(ws, "executions"))
    assert ev["execution:EXEC-DEV-XXX-01-02"]["attributes"]["work_item_id"] == ""


def test_forbidden_content_is_not_in_events(ws):
    text = json.dumps(et.build_events(ws, "all"), ensure_ascii=False)
    assert "秘密にしたい長い目的の本文" not in text  # Taskの objective は送らない
    assert "\n" not in "".join(e["attributes"]["task_summary"] for e in et.build_events(ws, "executions"))


def test_gate_events(ws):
    gates = [e for e in et.build_events(ws, "gates")]
    assert [g["attributes"]["gate_type"] for g in gates] == ["plan", "plan", "feature_close"]
    assert all(g["name"] == et.EVENT_GATE for g in gates)
    assert gates[1]["attributes"]["exempted_decision_count"] == 1
    assert gates[2]["attributes"]["work_item_id"] == "7"


def test_since_filters_by_event_time(ws):
    keys = [e["key"] for e in et.build_events(ws, "gates", since="2026-01-11")]
    assert len(keys) == 2


class FakeSender:
    def __init__(self, fail_on_batch=None):
        self.batches = []
        self.fail_on_batch = fail_on_batch
        self.closed = False

    def send(self, events):
        if self.fail_on_batch is not None and len(self.batches) == self.fail_on_batch:
            raise ConnectionError("down")
        self.batches.append(list(events))
        return True

    def close(self):
        self.closed = True


def test_export_does_not_send_twice(ws):
    events = et.build_events(ws, "all")
    s1 = FakeSender()
    assert et.export(ws, events, lambda: s1) == (len(events), 0)
    s2 = FakeSender()
    assert et.export(ws, events, lambda: s2) == (0, 0)
    assert s2.batches == [] and s1.closed


def test_partial_failure_records_only_sent_batches(ws, monkeypatch):
    monkeypatch.setattr(et, "BATCH_SIZE", 2)
    events = et.build_events(ws, "all")  # 4 + 3 = 7件
    s1 = FakeSender(fail_on_batch=1)
    done, left = et.export(ws, events, lambda: s1)
    assert (done, left) == (2, len(events) - 2)
    s2 = FakeSender()
    done, left = et.export(ws, events, lambda: s2)
    assert (done, left) == (len(events) - 2, 0)
    sent_keys = [k for b in s1.batches + s2.batches for k in (e["key"] for e in b)]
    assert sorted(sent_keys) == sorted(e["key"] for e in events)


def test_sender_setup_failure_does_not_raise(ws):
    def boom():
        raise ValueError("bad connection string")
    assert et.export(ws, et.build_events(ws, "all"), boom)[0] == 0
    assert not (ws / "runs" / "telemetry" / "sent.jsonl").exists()


def test_dry_run_writes_file_and_sends_nothing(ws, capsys):
    assert et.main(["--root", str(ws), "export", "--dry-run", "--include-executions"]) == 0
    lines = (ws / "runs" / "telemetry" / "dry-run.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 7
    assert not (ws / "runs" / "telemetry" / "sent.jsonl").exists()
    assert "送っていません" in capsys.readouterr().out


def test_export_without_connection_string_exits_zero(ws, monkeypatch, capsys):
    monkeypatch.delenv("APPLICATIONINSIGHTS_CONNECTION_STRING", raising=False)
    assert et.main(["--root", str(ws), "export"]) == 0
    assert "設定されていません" in capsys.readouterr().err


def test_ledger_is_not_modified(ws):
    before = {p: p.read_bytes() for p in (ws / "ledger").rglob("*.yaml")}
    et.main(["--root", str(ws), "export", "--dry-run"])
    et.export(ws, et.build_events(ws, "all"), FakeSender)
    assert before == {p: p.read_bytes() for p in (ws / "ledger").rglob("*.yaml")}


def test_local_runs_are_included_only_when_asked(ws):
    _w(ws / "runs" / "reports" / "review-FUNC-AAA-exec.yaml", {
        "feature_id": "FUNC-AAA", "agent_type": "feature-reviewer", "is_error": False,
        "started_at": "2026-01-12T08:00:00+09:00", "finished_at": "2026-01-12T08:05:00+09:00",
        "usage": {"input_tokens": 1, "output_tokens": 2}, "total_cost_usd": 0.2})
    assert not [e for e in et.build_events(ws, "executions") if e["key"].startswith("local-run:")]
    local = [e for e in et.build_events(ws, "executions", include_local_runs=True) if e["key"].startswith("local-run:")]
    assert len(local) == 1 and local[0]["attributes"]["work_item_id"] == "7"


class FakeResponse:
    def __init__(self, code):
        self.status_code = code


def test_check_work_items_reports_existence_only(ws, monkeypatch, capsys):
    monkeypatch.setenv("AZURE_DEVOPS_ORG", "org-secret")
    monkeypatch.setenv("AZURE_DEVOPS_PROJECT", "project-secret")
    monkeypatch.setenv("AZURE_DEVOPS_PAT", "pat-secret")
    codes = {"7": 200, "8": 404, "15": 500}
    seen = []

    def get(url):
        seen.append(url)
        return FakeResponse(codes[url.split("/workitems/")[1].split("?")[0]])

    assert et.check_work_items(ws, get) == {"7": "exists", "8": "missing", "15": "error:500"}
    assert all("pat-secret" not in u for u in seen)
    monkeypatch.setattr(et, "check_work_items", lambda root: {"7": "exists", "8": "missing"})
    assert et.main(["--root", str(ws), "check-work-items"]) == 1
    out = capsys.readouterr().out
    assert "org-secret" not in out and "project-secret" not in out and "pat-secret" not in out


def test_check_work_items_without_env_fails_clearly(ws, monkeypatch, capsys):
    for k in ("AZURE_DEVOPS_ORG", "AZURE_DEVOPS_PROJECT", "AZURE_DEVOPS_PAT"):
        monkeypatch.delenv(k, raising=False)
    assert et.main(["--root", str(ws), "check-work-items"]) == 1
    assert "設定されていません" in capsys.readouterr().err


def test_verify_work_items_without_env_blanks_ids_and_exits_zero(ws, monkeypatch, capsys):
    for k in ("AZURE_DEVOPS_ORG", "AZURE_DEVOPS_PROJECT", "AZURE_DEVOPS_PAT",
              "APPLICATIONINSIGHTS_CONNECTION_STRING"):
        monkeypatch.delenv(k, raising=False)
    sent = []
    monkeypatch.setattr(et, "export", lambda root, events, factory: (sent.extend(events), (0, 0))[1])
    monkeypatch.setenv("APPLICATIONINSIGHTS_CONNECTION_STRING", "x")
    (ws / ".env.telemetry").write_text(f"{et.SEND_FROM_HERE_KEY}=true\n", encoding="utf-8")
    assert et.main(["--root", str(ws), "export", "--verify-work-items"]) == 0
    assert sent and all(e["attributes"].get("work_item_id", "") == "" for e in sent)
    assert "確かめられません" in capsys.readouterr().err


# ---------- 設定ファイルの読み先（ワークスペースの外の .env.telemetry を優先） ----------

KEY = "APPLICATIONINSIGHTS_CONNECTION_STRING"


@pytest.fixture()
def outside_env(tmp_path_factory, monkeypatch):
    """ワークスペースの外のファイルの置き場（空）。読み込みで環境変数に入った値は、テストの後に戻す。"""
    path = tmp_path_factory.mktemp("home") / ".env.telemetry"
    monkeypatch.setattr(et, "_outside_env_file", lambda: path)
    monkeypatch.setenv(KEY, "x")
    monkeypatch.delenv(KEY)
    return path


def test_load_env_reads_the_file_outside_the_workspace(ws, outside_env):
    outside_env.write_text(f"{KEY}=from-outside\n", encoding="utf-8")
    et._load_env(ws)
    assert os.environ[KEY] == "from-outside"


def test_load_env_prefers_the_outside_file_over_the_workspace_env(ws, outside_env):
    outside_env.write_text(f"{KEY}=from-outside\n", encoding="utf-8")
    (ws / ".env").write_text(f"{KEY}=from-workspace\n", encoding="utf-8")
    et._load_env(ws)
    assert os.environ[KEY] == "from-outside"


def test_load_env_reads_the_workspace_env_telemetry(ws, outside_env):
    (ws / ".env.telemetry").write_text(f"{KEY}=from-workspace-telemetry\n", encoding="utf-8")
    et._load_env(ws)
    assert os.environ[KEY] == "from-workspace-telemetry"


def test_load_env_order_is_outside_then_workspace_telemetry_then_workspace_env(ws, outside_env):
    outside_env.write_text("AZURE_DEVOPS_ORG=org-outside\n", encoding="utf-8")
    (ws / ".env.telemetry").write_text(f"AZURE_DEVOPS_ORG=org-ws-telemetry\n{KEY}=ws-telemetry\n", encoding="utf-8")
    (ws / ".env").write_text(f"{KEY}=ws-env\nAZURE_DEVOPS_PROJECT=proj-env\n", encoding="utf-8")
    try:
        et._load_env(ws)
        assert os.environ["AZURE_DEVOPS_ORG"] == "org-outside"
        assert os.environ[KEY] == "ws-telemetry"
        assert os.environ["AZURE_DEVOPS_PROJECT"] == "proj-env"
    finally:
        for k in ("AZURE_DEVOPS_ORG", "AZURE_DEVOPS_PROJECT"):
            os.environ.pop(k, None)


def test_load_env_still_reads_the_workspace_env_for_names_missing_outside(ws, outside_env):
    outside_env.write_text("AZURE_DEVOPS_ORG=org-outside\n", encoding="utf-8")
    (ws / ".env").write_text(f"{KEY}=from-workspace\n", encoding="utf-8")
    et._load_env(ws)
    assert os.environ[KEY] == "from-workspace"


def test_load_env_does_not_override_a_real_environment_variable(ws, outside_env, monkeypatch):
    monkeypatch.setenv(KEY, "from-environment")
    outside_env.write_text(f"{KEY}=from-outside\n", encoding="utf-8")
    et._load_env(ws)
    assert os.environ[KEY] == "from-environment"


def test_load_env_reads_a_file_saved_with_a_bom(ws, outside_env):
    outside_env.write_bytes(f"{KEY}=from-outside\n".encode("utf-8-sig"))  # PowerShell・メモ帳で作ると付く
    et._load_env(ws)
    assert os.environ[KEY] == "from-outside"


def test_load_env_with_no_file_leaves_the_environment_alone(ws, outside_env):
    et._load_env(ws)
    assert KEY not in os.environ


def test_outside_env_file_is_under_the_home_and_not_inside_the_repository(tmp_path, monkeypatch):
    monkeypatch.setattr(pathlib.Path, "home", classmethod(lambda cls: tmp_path))
    path = _REAL_OUTSIDE_ENV_FILE()
    assert path == tmp_path / ".env.telemetry"
    assert REPO_ROOT_FOR_TEST not in path.resolve().parents


# ---------- SDKを通した送信（ローカルの偽の受け口） ----------

class _Receiver(http.server.BaseHTTPRequestHandler):
    bodies: list = []

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n)
        if self.headers.get("Content-Encoding") == "gzip":
            import gzip
            raw = gzip.decompress(raw)
        _Receiver.bodies.append(raw.decode("utf-8", "replace"))
        payload = json.dumps({"itemsReceived": 1, "itemsAccepted": 1, "errors": []}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.slow
def test_sdk_sends_custom_events_to_the_ingestion_endpoint(ws):
    pytest.importorskip("azure.monitor.opentelemetry")
    (ws / ".env.telemetry").write_text(f"{et.SEND_FROM_HERE_KEY}=true\n", encoding="utf-8")
    port = _free_port()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), _Receiver)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    _Receiver.bodies = []
    try:
        # 手元の受け口への送信を、プロキシに回さない（HTTP_PROXY があり NO_PROXY が無い端末で、届かずに落ちた）
        env = {**os.environ, "PYTHONUTF8": "1", "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost",
               "APPLICATIONINSIGHTS_CONNECTION_STRING":
                   f"InstrumentationKey=00000000-0000-0000-0000-000000000000;IngestionEndpoint=http://127.0.0.1:{port}/"}
        r = subprocess.run([sys.executable, str(TOOLS / "export_telemetry.py"), "--root", str(ws), "export", "--include-executions"],
                           env=env, capture_output=True, text=True, encoding="utf-8", timeout=120)
        assert r.returncode == 0, r.stderr
        assert "00000000-0000" not in r.stdout + r.stderr  # 接続文字列を出さない
    finally:
        server.shutdown()
    items = [it for body in _Receiver.bodies for it in json.loads(body)]
    assert {it["data"]["baseType"] for it in items} == {"EventData"}  # 性能値・SDK自身の件数を送らない
    by_id = {it["data"]["baseData"]["properties"].get("event_key"): it["data"]["baseData"] for it in items}
    assert len(by_id) == 7
    names = {d["name"] for d in by_id.values()}
    assert names == {et.EVENT_COMPLETED, et.EVENT_FAILED, et.EVENT_CANCELLED, et.EVENT_GATE}
    props = by_id["execution:EXEC-DEV-XXX-01-02"]["properties"]
    assert props["project"] == "架空の案件" and props["retry_reason"] == "api_error_cancelled"
    sent = (ws / "runs" / "telemetry" / "sent.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(sent) == 7
