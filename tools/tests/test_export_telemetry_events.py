# tools/export_telemetry.py の、台帳の「段の出入り・cycle・loop・ループの外の一手」（ledger/events/）のイベント変換の検査（6e 順1）。
#
# 台帳は一時フォルダに最小の形で作る。Azureへは送らない（送信は偽の送り手）。
# 送る項目は「許可の一覧」（et.EVENT_FIELD_CLASSES）で決める：載っていない項目は送らない（6e 計画 D3）。
# 項目の出どころは tools/schemas/event.schema.json（正本）。
import json
import pathlib
import sys

import pytest
import yaml

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import export_telemetry as et  # noqa: E402  （tools/ を sys.path に入れてから読む）

SCHEMA = TOOLS / "schemas" / "event.schema.json"
SECRET = "InstrumentationKey=11111111-2222-3333-4444-555555555555;IngestionEndpoint=https://secret.example/"


@pytest.fixture(autouse=True)
def _no_real_outside_env(tmp_path_factory, monkeypatch):
    """この端末の本物の設定ファイルを、どのテストも読まない。"""
    monkeypatch.setattr(et, "_outside_env_file", lambda: tmp_path_factory.mktemp("noenv") / ".env.telemetry")


def _w(root: pathlib.Path, event: dict) -> None:
    path = root / "ledger" / "events" / f"{event['id']}.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(event, allow_unicode=True, sort_keys=False), encoding="utf-8")


STAGE_OUT = {"id": "EVT-20261030T150337768904-d743-1", "event_type": "stage_exited", "at": "2026-10-31T00:03:37+09:00",
             "feature_id": "INT-AAA", "stage": "実行", "stage_set": "integration", "command": "record-check",
             "execution_id": None}
STAGE_IN = {**STAGE_OUT, "id": "EVT-20261030T150337768904-d743-2", "event_type": "stage_entered", "stage": "締め"}
CYCLE = {"id": "EVT-20261031T152049531475-16cb-1", "event_type": "cycle_stopped", "at": "2026-11-01T00:20:49+09:00",
         "feature_id": "FUNC-AAA", "command": "cycle", "task_id": "TST-AAA-01", "cycle_id": "CYC-20261031T151552826403-5564",
         "started_at": "2026-11-01T00:15:59+09:00", "actions": ["sync_branch", "run", "merge"], "stop_reason": "precondition",
         "exit_code": 40, "wait_id": None}
LOOP = {"id": "EVT-20261031T152051356235-6102-1", "event_type": "loop_stopped", "at": "2026-11-01T00:20:51+09:00",
        "feature_id": "FUNC-AAA", "command": "loop", "cycle_id": "CYC-20261031T151552826403-5564",
        "started_at": "2026-11-01T00:15:52+09:00", "tasks": ["TST-AAA-01", "DEV-AAA-01", "TST-AAA-01"],
        "set_aside": ["DEV-AAA-02"], "cost_usd": 0.33,
        "budget": {"until": "2026-11-01T06:15+09:00", "max_cost": 30.0, "by": "STK-AAA"},
        "stop_reason": "loop_budget", "exit_code": 40, "wait_id": "WAIT-0007"}
OFF = {"id": "EVT-20261101T041910467701-9a8a-1", "event_type": "off_loop_move", "at": "2026-11-01T13:19:10+09:00",
       "feature_id": "FUNC-AAA", "command": "record-failure", "stage": "実装",
       "allowed": ["cancel DEV-AAA-01", "run TST-AAA-02", "validate TST-AAA-03"], "exit_code": 0}
ALL_EVENTS = [STAGE_OUT, STAGE_IN, CYCLE, LOOP, OFF]


@pytest.fixture()
def evws(tmp_path):
    (tmp_path / "project_state.yml").write_text(yaml.safe_dump({"案件名": "架空の案件"}, allow_unicode=True), encoding="utf-8")
    for e in ALL_EVENTS:
        _w(tmp_path, e)
    return tmp_path


def _by_id(events):
    return {e["attributes"]["ledger_event_id"]: e for e in events}


# ---------- 分類表（許可の一覧） ----------

def test_every_schema_property_is_classified_exactly():
    """Schema に項目を足したのに分類が無い（または、Schema に無い項目が分類にある）と落ちる。"""
    props = set(json.loads(SCHEMA.read_text(encoding="utf-8"))["properties"])
    assert set(et.EVENT_FIELD_CLASSES) == props


def test_classification_kinds_are_known_and_every_omission_has_a_reason():
    for field, (kind, detail) in et.EVENT_FIELD_CLASSES.items():
        assert kind in {"send", "join", "count", "flatten", "omit"}, field
        assert isinstance(detail, str) and detail.strip(), field  # send/join/count/flatten は送る名前、omit は送らない理由


def test_attribute_names_do_not_collide_between_fields():
    names = []
    for kind, detail in et.EVENT_FIELD_CLASSES.values():
        if kind == "flatten":
            names += [f"{detail}_until", f"{detail}_max_cost", f"{detail}_by"]
        elif kind != "omit":
            names.append(detail)
    assert len(names) == len(set(names))


# ---------- 変換 ----------

def test_each_event_type_becomes_its_own_named_event(evws):
    got = {e["attributes"]["ledger_event_id"]: e["name"] for e in et.build_events(evws, "events")}
    assert got == {STAGE_OUT["id"]: "ledger_stage_exited", STAGE_IN["id"]: "ledger_stage_entered",
                   CYCLE["id"]: "ledger_cycle_stopped", LOOP["id"]: "ledger_loop_stopped",
                   OFF["id"]: "ledger_off_loop_move"}


def test_key_and_time(evws):
    ev = _by_id(et.build_events(evws, "events"))
    assert ev[LOOP["id"]]["key"] == f"ledger-event:{LOOP['id']}"
    assert ev[LOOP["id"]]["time"] == LOOP["at"]
    assert ev[LOOP["id"]]["attributes"]["event_key"] == f"ledger-event:{LOOP['id']}"


def test_stage_event_fields(evws):
    a = _by_id(et.build_events(evws, "events"))[STAGE_OUT["id"]]["attributes"]
    assert (a["feature_id"], a["stage"], a["stage_set"], a["command"]) == ("INT-AAA", "実行", "integration", "record-check")
    assert a["execution_id"] == ""  # null は空で送る（既存の変換と同じ）
    assert a["project"] == "架空の案件"
    assert "stop_reason" not in a and "cost_usd" not in a  # その種類に無い項目は付けない


def test_cycle_event_fields(evws):
    a = _by_id(et.build_events(evws, "events"))[CYCLE["id"]]["attributes"]
    assert a["task_id"] == "TST-AAA-01" and a["stop_reason"] == "precondition" and a["exit_code"] == 40
    assert a["actions"] == "sync_branch,run,merge"  # 並びは進めた順どおり（並べ替えると merge,run,sync_branch になる）
    assert a["wait_id"] == "" and a["cycle_id"] == CYCLE["cycle_id"]


def test_loop_event_fields_flatten_budget_and_count_lists(evws):
    a = _by_id(et.build_events(evws, "events"))[LOOP["id"]]["attributes"]
    assert a["cost_usd"] == 0.33 and a["stop_reason"] == "loop_budget" and a["wait_id"] == "WAIT-0007"
    assert (a["budget_until"], a["budget_max_cost"], a["budget_by"]) == ("2026-11-01T06:15+09:00", 30.0, "STK-AAA")
    assert a["tasks_count"] == 3  # 同じ Task が2回出ても、回した数
    assert a["set_aside_count"] == 1
    assert "TST-AAA-01" not in json.dumps(a, ensure_ascii=False) and "DEV-AAA-02" not in json.dumps(a, ensure_ascii=False)


def test_off_loop_move_sends_the_count_not_the_list(evws):
    a = _by_id(et.build_events(evws, "events"))[OFF["id"]]["attributes"]
    assert a["allowed_count"] == 3 and a["stage"] == "実装" and a["exit_code"] == 0
    assert "cancel DEV-AAA-01" not in json.dumps(a, ensure_ascii=False)


def test_empty_lists_are_counted_as_zero(evws):
    _w(evws, {**LOOP, "id": "EVT-20261101T000000000000-0000-1", "tasks": [], "set_aside": []})
    a = _by_id(et.build_events(evws, "events"))["EVT-20261101T000000000000-0000-1"]["attributes"]
    assert a["tasks_count"] == 0 and a["set_aside_count"] == 0


# ---------- 誤って通す入力（許可の一覧が、送ってはいけないものを止める） ----------

def test_a_field_that_is_not_classified_is_not_sent(evws):
    _w(evws, {**CYCLE, "id": "EVT-20261102T000000000000-0000-1", "memo": SECRET, "api_key": SECRET})
    text = json.dumps(et.build_events(evws, "events"), ensure_ascii=False)
    assert SECRET not in text and "memo" not in text and "api_key" not in text


def test_a_non_scalar_value_in_a_sent_field_is_not_sent_as_text(evws):
    _w(evws, {**STAGE_OUT, "id": "EVT-20261102T000000000001-0000-1", "stage": {"x": SECRET}, "command": [SECRET]})
    a = _by_id(et.build_events(evws, "events"))["EVT-20261102T000000000001-0000-1"]["attributes"]
    assert SECRET not in json.dumps(a, ensure_ascii=False)
    assert a["stage"] == "" and a["command"] == ""


def test_a_broken_budget_is_not_sent_as_text(evws):
    _w(evws, {**LOOP, "id": "EVT-20261102T000000000002-0000-1", "budget": SECRET})
    a = _by_id(et.build_events(evws, "events"))["EVT-20261102T000000000002-0000-1"]["attributes"]
    assert SECRET not in json.dumps(a, ensure_ascii=False)


def test_long_strings_are_cut(evws):
    _w(evws, {**CYCLE, "id": "EVT-20261102T000000000003-0000-1", "command": "x" * 500})
    a = _by_id(et.build_events(evws, "events"))["EVT-20261102T000000000003-0000-1"]["attributes"]
    assert len(a["command"]) == et.SUMMARY_MAX


def test_an_event_without_a_time_is_still_sent_with_an_empty_time(evws):
    e = {k: v for k, v in CYCLE.items() if k != "at"} | {"id": "EVT-20261102T000000000004-0000-1"}
    _w(evws, e)
    got = _by_id(et.build_events(evws, "events"))["EVT-20261102T000000000004-0000-1"]
    assert got["time"] == ""


def test_a_broken_event_file_is_not_silently_skipped(evws):
    (evws / "ledger" / "events" / "EVT-broken.yaml").write_text("id: [unclosed", encoding="utf-8")
    with pytest.raises(yaml.YAMLError):
        et.build_events(evws, "events")


def test_an_unknown_event_type_is_named_unknown_not_by_its_text(evws):
    _w(evws, {**CYCLE, "id": "EVT-20261102T000000000005-0000-1", "event_type": SECRET})
    got = _by_id(et.build_events(evws, "events"))["EVT-20261102T000000000005-0000-1"]
    assert got["name"] == "ledger_unknown" and SECRET not in json.dumps(got, ensure_ascii=False)


def test_an_event_without_an_id_uses_its_file_name_as_the_key(evws):
    path = evws / "ledger" / "events" / "EVT-noid.yaml"
    path.write_text(yaml.safe_dump({k: v for k, v in CYCLE.items() if k != "id"}), encoding="utf-8")
    got = [e for e in et.build_events(evws, "events") if e["key"] == "ledger-event:EVT-noid"]
    assert len(got) == 1 and got[0]["attributes"]["ledger_event_id"] == "EVT-noid"


# ---------- 選び方・重複・台帳を変えない ----------

def test_only_selects_events_and_all_includes_them(evws):
    assert len(et.build_events(evws, "events")) == 5
    assert et.build_events(evws, "executions") == [] and et.build_events(evws, "gates") == []
    assert len(et.build_events(evws, "all")) == 5


def test_since_filters_events_by_their_time(evws):
    got = [e["attributes"]["ledger_event_id"] for e in et.build_events(evws, "events", since="2026-11-01")]
    assert sorted(got) == sorted([CYCLE["id"], LOOP["id"], OFF["id"]])


class FakeSender:
    def __init__(self):
        self.batches = []

    def send(self, events):
        self.batches.append(list(events))
        return True


def test_events_are_not_sent_twice(evws):
    events = et.build_events(evws, "events")
    s1, s2 = FakeSender(), FakeSender()
    assert et.export(evws, events, lambda: s1) == (5, 0)
    assert et.export(evws, et.build_events(evws, "events"), lambda: s2) == (0, 0)
    assert s2.batches == []


def test_the_ledger_is_not_modified(evws):
    before = {p: p.read_bytes() for p in (evws / "ledger").rglob("*.yaml")}
    et.main(["--root", str(evws), "export", "--dry-run"])
    et.export(evws, et.build_events(evws, "all"), FakeSender)
    assert before == {p: p.read_bytes() for p in (evws / "ledger").rglob("*.yaml")}


def test_dry_run_counts_events_by_name(evws, capsys):
    assert et.main(["--root", str(evws), "export", "--dry-run", "--only", "events"]) == 0
    out = capsys.readouterr().out
    assert "5件" in out and "ledger_loop_stopped: 1" in out and "ledger_stage_exited: 1" in out


def test_status_counts_events(evws, capsys):
    assert et.main(["--root", str(evws), "status"]) == 0
    assert "イベント：5件（送信済み 0件・未送信 5件）" in capsys.readouterr().out


# ---------- 元の時刻（event_time）と、1件の項目数の上限（6e 順2 の Step 0 の結果） ----------
# Azure は48時間より古いログの時刻を拒否するため、全件を送信した時刻で送り、元の時刻は属性 event_time で持つ（PoC提案書 20.4）。
# SDK は1件128項目まで（超えると、先に入れた項目〔イベント名・project〕から黙って捨て、customEvents に入らない）。

def test_every_event_carries_its_original_time_as_event_time(evws):
    """ログの時刻（送信した時刻）とは別に、元の時刻を属性で持つ。種類ごとに時刻が違うデータで、取り違えを見分ける。"""
    got = {e["attributes"]["ledger_event_id"]: e["attributes"]["event_time"] for e in et.build_events(evws, "events")}
    assert got == {e["id"]: e["at"] for e in ALL_EVENTS}
    assert len(set(got.values())) == 4  # STAGE_OUT と STAGE_IN は同じ時刻、ほかは別々


def test_event_time_is_empty_for_an_event_without_a_time(evws):
    no_time = {k: v for k, v in OFF.items() if k != "at"} | {"id": "EVT-notime"}
    _w(evws, no_time)
    got = _by_id(et.build_events(evws, "events"))["EVT-notime"]["attributes"]
    assert got["event_time"] == ""


def test_event_time_is_set_for_executions_and_gates_too(tmp_path):
    (tmp_path / "project_state.yml").write_text(yaml.safe_dump({"案件名": "架空の案件"}, allow_unicode=True), encoding="utf-8")
    feature = {"feature_id": "FUNC-AAA", "plan_gates": [{"decision": "approved", "decided_by": "STK-AAA",
               "decided_at": "2026-10-01T10:00:00+09:00", "plan_version": 1}]}
    path = tmp_path / "ledger" / "features" / "FUNC-AAA.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(yaml.safe_dump(feature, allow_unicode=True), encoding="utf-8")
    execution = {"execution_id": "EXEC-1", "task_id": "TST-AAA-01", "status": "succeeded", "attempt": 1,
                 "started_at": "2026-10-02T10:00:00+09:00", "finished_at": "2026-10-02T10:05:00+09:00"}
    epath = tmp_path / "ledger" / "executions" / "EXEC-1.yaml"
    epath.parent.mkdir(parents=True)
    epath.write_text(yaml.safe_dump(execution, allow_unicode=True), encoding="utf-8")
    got = {e["name"]: e["attributes"]["event_time"] for e in et.build_events(tmp_path)}
    assert got == {et.EVENT_GATE: "2026-10-01T10:00:00+09:00", et.EVENT_COMPLETED: "2026-10-02T10:05:00+09:00"}


def test_the_attribute_limit_leaves_room_below_the_sdk_limit():
    """SDK は、イベント名の項目と logger_name を足す。余裕を持って、SDK の上限（128）より十分に小さい。"""
    assert et.SDK_ATTRIBUTE_LIMIT == 128
    assert et.MAX_ATTRIBUTES + 2 <= et.SDK_ATTRIBUTE_LIMIT // 2


def test_a_ledger_event_with_every_classified_field_stays_within_the_attribute_limit(evws):
    """分類表の項目を全部持つイベントでも、上限以下（Schema・分類表に項目を足して超えると落ちる）。"""
    full = {"id": "EVT-full", "event_type": "loop_stopped", "at": "2026-11-01T00:00:00+09:00"}
    for field, (kind, _) in et.EVENT_FIELD_CLASSES.items():
        if kind in ("join", "count"):
            full[field] = ["a", "b"]
        elif kind == "flatten":
            full[field] = {"until": "x", "max_cost": 1, "by": "y"}
        elif kind == "send":
            full.setdefault(field, "v")
    _w(evws, full)
    attrs = _by_id(et.build_events(evws, "events"))["EVT-full"]["attributes"]
    assert len(attrs) > len(_by_id(et.build_events(evws, "events"))[LOOP["id"]]["attributes"])  # 全項目の入ったイベントになっている
    assert len(attrs) <= et.MAX_ATTRIBUTES


def test_the_over_limit_check_finds_an_event_with_too_many_attributes():
    """上限を超えたイベントを見つける関数が、超えたものだけを返す（誤って通さない）。"""
    ok = {"key": "k1", "attributes": {f"a{i}": 1 for i in range(et.MAX_ATTRIBUTES)}}
    ng = {"key": "k2", "attributes": {f"a{i}": 1 for i in range(et.MAX_ATTRIBUTES + 1)}}
    assert et.events_over_attribute_limit([ok, ng]) == ["k2"]


def test_export_warns_when_an_event_is_over_the_attribute_limit(evws, monkeypatch, capsys):
    """上限を超えるイベントがあるとき、送る前（--dry-run でも）に警告する。超えていないときは出さない。"""
    assert et.main(["--root", str(evws), "export", "--dry-run", "--only", "events"]) == 0
    assert "上限" not in capsys.readouterr().err
    monkeypatch.setattr(et, "MAX_ATTRIBUTES", 12)  # 項目が多い cycle（15）・loop（19）だけが超える。stage・off_loop_move は11
    assert et.main(["--root", str(evws), "export", "--dry-run", "--only", "events"]) == 0
    err = capsys.readouterr().err
    assert "上限（12）を超えるイベントが 2 件" in err


# ---------- 実データ ----------

def test_every_real_event_file_becomes_one_event():
    """実データ（このリポジトリの ledger/events/）が、全件、1件ずつイベントになる。件数は固定しない（増える）。"""
    root = TOOLS.parent
    files = list((root / "ledger" / "events").glob("*.yaml"))
    if not files:
        pytest.skip("ledger/events/ が無い")
    events = et.build_events(root, "events")
    assert len(events) == len(files)
    assert len({e["key"] for e in events}) == len(files)
    assert {e["name"] for e in events} <= {f"ledger_{t}" for t in
            json.loads(SCHEMA.read_text(encoding="utf-8"))["properties"]["event_type"]["enum"]}


def test_every_real_event_has_event_time_and_stays_within_the_attribute_limit():
    """実データの全種類（実行・ゲート・台帳のイベント）。件数・最大の項目数は固定しない。"""
    root = TOOLS.parent
    events = et.build_events(root)
    if not events:
        pytest.skip("台帳が無い")
    assert all(e["attributes"]["event_time"] == e["time"] for e in events)
    assert et.events_over_attribute_limit(events) == []


def test_ledger_code_does_not_use_the_telemetry_exporter():
    """イベントは派生の記録で、判定に読み戻さない（6b 計画 4.4）。台帳のコード（ledgerlib）は、送る部品を使わない。"""
    offenders = [str(p) for p in (TOOLS / "ledgerlib").rglob("*.py") if "export_telemetry" in p.read_text(encoding="utf-8")]
    assert offenders == []
