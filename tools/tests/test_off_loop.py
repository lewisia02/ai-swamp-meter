"""ループの外の一手（domain/off_loop.py と cli.py の入口）。

loop の受け持ちの段（テストを書く・実装）の Feature に、`next` の許される一手（Task ごと）の外の書き込みのコマンドが打たれたら、
イベントを1件書いて警告する。拒まない。反応する入力（外の一手）を先に確かめてから、反応しない入力を確かめる。"""
import argparse
import os
import subprocess
import sys

import pytest
import yaml

from test_integration_readiness import ledger, put_feature, repo  # noqa: F401  repo はフィクスチャ
from test_progress_data import L, put, put_task
from test_stage_events import eventful_repo, events  # noqa: F401  eventful_repo はフィクスチャ


@pytest.fixture
def executing(eventful_repo):  # noqa: F811
    """FUNC-101 が段「テストを書く」（Test Task 2件が ready、Dev Task は依存待ち）。FUNC-102 は着手の前。"""
    root = eventful_repo
    put_feature(root, "FUNC-101", status="executing")
    put_task(root, "TST-101-01", "FUNC-101", "ready")
    put_task(root, "TST-101-02", "FUNC-101", "ready")
    put_task(root, "DEV-101-01", "FUNC-101", "blocked", depends_on=["TST-101-01"])
    put_task(root, "DEV-102-01", "FUNC-102", "blocked")
    return root


def off_loop_events(root):
    return [e for e in events(root) if e["event_type"] == "off_loop_move"]


# ---- 反応する入力：許される一手の外 ----

def test_a_move_outside_the_allowed_moves_is_recorded_after_the_command_with_a_warning(executing):
    r = ledger(executing, "wait-open", "DEV-101-01", "--kind", "task_cancel")
    [event] = off_loop_events(executing)
    assert (event["feature_id"], event["task_id"], event["command"], event["stage"], event["exit_code"]) == (
        "FUNC-101", "DEV-101-01", "wait-open", "テストを書く", r.returncode)
    assert {"run TST-101-01", "run TST-101-02", "cancel DEV-101-01"} <= set(event["allowed"])
    assert "wait-open DEV-101-01" not in event["allowed"]
    assert "`next` の許される一手の外" in r.stderr and "run TST-101-02" in r.stderr
    from ledgerlib.store import validate_against_schema
    assert validate_against_schema(event, "event", event["id"]) == []


def test_a_feature_level_command_is_matched_against_the_feature_moves(executing):
    put(executing, "review_findings", "RVF-001", id="RVF-001", feature_id="FUNC-101", status="open")
    mod = L(executing)
    allowed = mod.allowed_moves("FUNC-101")
    assert "resolve-finding FUNC-101" in allowed                          # 一手の RVF-001 は Feature に写す
    args = argparse.Namespace(command="run-review", feature_id="FUNC-101")
    stages = {"FUNC-101": ("テストを書く", "feature")}
    move = mod.off_loop_move(args, stages)
    assert move is not None and move.task_id is None and move.feature_id == "FUNC-101"


# ---- 反応しない入力 ----

def test_the_second_ready_task_is_allowed_although_the_next_list_shows_only_the_first(executing):
    mod = L(executing)
    with mod.reading_once():
        tasks = [t for t in mod._all_entities("task") if t["feature_id"] == "FUNC-101"]
        listed = [m.command for m in mod.feature_next_move("FUNC-101", mod.load_entity("feature", "FUNC-101"), tasks,
                                                            {"closed": lambda _: False}, set()).moves]
    assert not any("TST-101-02" in c for c in listed)                     # next の一覧には、最初の Task だけが出る
    r = ledger(executing, "cancel", "TST-101-02", "--by", "STK-001", "--reason", "r")
    assert r.returncode == 0, r.stderr
    assert off_loop_events(executing) == [] and "許される一手の外" not in r.stderr


def test_a_feature_outside_the_loop_stages_is_not_judged(executing):
    r = ledger(executing, "wait-open", "DEV-102-01", "--kind", "task_cancel")   # FUNC-102 は着手の前
    assert off_loop_events(executing) == [] and "ループの外の一手" not in r.stderr   # 照らそうとして失敗した警告も出さない


def test_a_child_of_cycle_or_loop_is_not_judged(executing):
    r = subprocess.run([sys.executable, str(executing / "tools" / "ledger.py"), "wait-open", "DEV-101-01", "--kind", "task_cancel"],
                       cwd=executing, capture_output=True, encoding="utf-8", env={**os.environ, "LEDGER_CYCLE_ID": "CYC-1"})
    assert off_loop_events(executing) == [] and "許される一手の外" not in r.stderr


def test_read_only_commands_and_the_loop_itself_are_not_judged(executing):
    mod = L(executing)
    stages = {"FUNC-101": ("テストを書く", "feature")}
    assert mod.off_loop_move(argparse.Namespace(command="loop", feature_id="FUNC-101"), stages) is None
    assert mod.off_loop_move(argparse.Namespace(command="cycle", task_id="DEV-101-01"), stages) is None
    assert mod.off_loop_move(argparse.Namespace(command="wait-open", target_id="DEV-101-01"), None) is None   # 書き込みでない
    ledger(executing, "show", "task", "DEV-101-01")
    assert off_loop_events(executing) == []


def test_a_command_whose_feature_cannot_be_found_from_its_arguments_is_not_judged(executing):
    mod = L(executing)
    stages = {"FUNC-101": ("テストを書く", "feature")}
    assert mod.subject_of(argparse.Namespace(command="import-plan", plan_file="p.yaml")) == (None, None)
    assert mod.off_loop_move(argparse.Namespace(command="import-plan", plan_file="p.yaml"), stages) is None


# ---- 引数 → (Feature, Task) と、照らす鍵 ----

def test_the_subject_of_each_kind_of_argument(executing):
    put(executing, "review_findings", "RVF-001", id="RVF-001", feature_id="FUNC-101", status="open")
    put(executing, "mutants", "MUT-001", id="MUT-001", feature_id="FUNC-101")
    (executing / "ledger" / "waits").mkdir(exist_ok=True)                # put は「kind」を引数に持つので、待ちは直接書く
    (executing / "ledger" / "waits" / "WAIT-001.yaml").write_text(yaml.safe_dump(
        {"id": "WAIT-001", "kind": "task_cancel", "target": {"kind": "task", "id": "DEV-101-01"}}), encoding="utf-8")
    put(executing, "functional_units", "FU-101-01", id="FU-101-01", feature_id="FUNC-101")
    put(executing, "test_cases", "UT-101-01", id="UT-101-01", functional_unit_id="FU-101-01")
    mod = L(executing)
    ns = argparse.Namespace
    assert mod.subject_of(ns(task_id="TST-101-01")) == ("FUNC-101", "TST-101-01")
    assert mod.subject_of(ns(checklist_id="TST-101-01-C12")) == ("FUNC-101", "TST-101-01")
    assert mod.subject_of(ns(target_id="DEV-101-01")) == ("FUNC-101", "DEV-101-01")
    assert mod.subject_of(ns(target_id="FUNC-101")) == ("FUNC-101", None)
    assert mod.subject_of(ns(feature_id="FUNC-101")) == ("FUNC-101", None)
    assert mod.subject_of(ns(finding_id="RVF-001")) == ("FUNC-101", None)
    assert mod.subject_of(ns(mutant_id="MUT-001")) == ("FUNC-101", None)
    assert mod.subject_of(ns(wait_id="WAIT-001")) == ("FUNC-101", None)
    assert mod.subject_of(ns(test_case_id="UT-101-01")) == ("FUNC-101", None)
    assert mod.subject_of(ns(task_id="TST-999-01")) == (None, None)        # 無い Task


def test_a_checklist_item_and_a_move_template_are_matched_at_the_task(executing):
    mod = L(executing)
    tasks = {"TST-101-01"}
    gate = mod._move_key("python tools/ledger.py record-gate TST-101-01 …", tasks, "FUNC-101")
    assert gate == mod._key("record-gate", tasks, "FUNC-101", "TST-101-01-C3") == "record-gate TST-101-01"
    assert mod._move_key("python tools/ledger.py import-plan <計画> --reason-ref <DEC>", tasks, "FUNC-101") == "import-plan FUNC-101"
    assert mod._move_key("python tools/ledger.py rerun-integration", tasks, "FUNC-101") == "rerun-integration FUNC-101"
    assert mod._move_key("", tasks, "FUNC-101") is None


def test_the_schema_keeps_the_allowed_moves_to_this_kind_of_event():
    from ledgerlib.store import validate_against_schema
    good = {"id": "EVT-20261030T000000000000-abcd-1", "event_type": "off_loop_move", "at": "x", "feature_id": "FUNC-1",
            "command": "wait-open", "stage": "実装", "allowed": ["run TST-1-01"], "exit_code": 0}
    assert validate_against_schema(good, "event", "e") == []
    stage_event = {k: good[k] for k in ("id", "at", "feature_id", "command")} | {"event_type": "stage_entered", "stage": "実装", "stage_set": "feature"}
    assert validate_against_schema(stage_event, "event", "e") == []
    for bad in ({**stage_event, "allowed": []},                                   # ほかの種類は allowed を持たない
                {**good, "stage": "レビュー"},                                     # loop の受け持ちの段だけ
                {k: v for k, v in good.items() if k != "exit_code"}):
        assert validate_against_schema(bad, "event", "e") != [], bad


# ---- 書けなくても、コマンドの結果は変わらない ----

def test_a_failure_to_write_the_event_does_not_change_the_command_result(executing):
    import shutil
    shutil.rmtree(executing / "ledger" / "events", ignore_errors=True)
    (executing / "ledger" / "events").write_text("フォルダの代わりにファイル", encoding="utf-8")
    r = ledger(executing, "cancel", "DEV-101-01", "--by", "STK-001", "--reason", "r")    # 許される一手（書き込みは段の出入りだけ）
    assert r.returncode == 0, r.stderr
    r = ledger(executing, "wait-open", "TST-101-01", "--kind", "task_cancel")
    assert "ループの外の一手のイベントを書けませんでした" in r.stderr
