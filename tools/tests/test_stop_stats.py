"""ledger.py stop-stats（止まるたびの記録を Feature ごとに数える。読むだけ。6d の 3b）。

数え方の各部を、必ず数える入力で数えることを先に確かめる（実データの過去の Feature は、どれも「なし」になるため）。"""
import json
import pathlib
import subprocess
import sys
from collections import Counter

import pytest

TOOLS = pathlib.Path(__file__).resolve().parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))
from ledgerlib.reporting import stop_stats  # noqa: E402


def failure(cls, at, replaced=False):
    f = {"class": cls, "note": "n", "recorded_by": "m", "recorded_at": at}
    return {**f, "replaced_at": "x"} if replaced else f


@pytest.mark.parametrize("history, current, expected", [
    ([failure("test_defect", "1", replaced=True)], failure("test_defect", "2"), ("test_defect", 2)),     # 合格をはさまず同じ分類
    ([failure("test_defect", "1")], failure("test_defect", "2"), None),                                  # 間に合格（履歴へ移った）
    ([failure("product_defect", "1", replaced=True)], failure("test_defect", "2"), None),                # 分類が変わった
    ([failure("test_defect", "1", replaced=True), failure("test_defect", "2", replaced=True)], failure("test_defect", "3"),
     ("test_defect", 3)),
    ([failure("environment", "2", replaced=True), failure("test_defect", "1", replaced=True)], failure("test_defect", "3"), None),
    # ↑ 時刻の順に並べる（並べないと、test_defect の 1 と 3 が続いて見える）
    ([], failure("test_defect", "1"), None),
    ([failure("environment", "1", replaced=True), failure("environment", "2")], failure("environment", "3", replaced=False),
     ("environment", 2)),                                                                                 # 2回目で合格。3回目は数え直す
])
def test_the_longest_run_of_the_same_class_between_passes(history, current, expected):
    tc = {"id": "UT-1", "failure_history": history, **({"failure": current} if current else {})}
    assert stop_stats.repeated_classes(tc) == expected


def test_hook_denials_are_counted_per_task_only_when_the_task_was_recorded(tmp_path):
    lines = [{"decision": "deny", "task_id": "DEV-1-01"}, {"decision": "deny", "task_id": "DEV-1-01"},
             {"decision": "allow", "task_id": "DEV-1-01"}, {"decision": "deny", "task_id": None}, {"decision": "deny"},
             {"decision": "ask", "task_id": "TST-1-01"}]
    (tmp_path / "hook_log.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n{壊れた\n", encoding="utf-8")
    (tmp_path / "hook_log.20261030-1.jsonl").write_text(json.dumps({"decision": "deny", "task_id": "TST-1-01"}) + "\n", encoding="utf-8")
    (tmp_path / "other.jsonl").write_text(json.dumps({"decision": "deny", "task_id": "TST-1-01"}) + "\n", encoding="utf-8")
    assert stop_stats.hook_denials(tmp_path) == Counter({"DEV-1-01": 2, "TST-1-01": 1})


def test_the_stats_of_a_feature_take_only_its_own_records():
    tasks = [{"id": "TST-1-01", "feature_id": "FUNC-1"}, {"id": "DEV-1-01", "feature_id": "FUNC-1"}, {"id": "DEV-2-01", "feature_id": "FUNC-2"}]
    test_cases = [{"id": "UT-1", "functional_unit_id": "FU-1-01", "failure_history": [failure("test_defect", "1", replaced=True)],
                   "failure": failure("test_defect", "2")},
                  {"id": "UT-2", "functional_unit_id": "FU-2-01", "failure_history": [failure("test_defect", "1", replaced=True)],
                   "failure": failure("test_defect", "2")}]
    events = [{"feature_id": "FUNC-1", "event_type": "loop_stopped", "stop_reason": "main_turn_batch"},
              {"feature_id": "FUNC-1", "event_type": "loop_stopped", "stop_reason": "main_turn_batch"},
              {"feature_id": "FUNC-1", "event_type": "cycle_stopped", "stop_reason": "gate_pending"},
              {"feature_id": "FUNC-1", "event_type": "cycle_stopped", "stop_reason": "task_failed", "task_id": "TST-1-01", "retry": True},
              {"feature_id": "FUNC-1", "event_type": "cycle_stopped", "stop_reason": None, "task_id": "TST-1-01", "retry": True},
              {"feature_id": "FUNC-1", "event_type": "cycle_stopped", "stop_reason": "gate_pending", "task_id": "DEV-1-01", "retry": False},
              {"feature_id": "FUNC-2", "event_type": "cycle_stopped", "stop_reason": None, "task_id": "DEV-2-01", "retry": True},
              {"feature_id": "FUNC-1", "event_type": "stage_entered", "stage": "実装", "command": "validate"},
              {"feature_id": "FUNC-1", "event_type": "off_loop_move", "command": "wait-open"},
              {"feature_id": "FUNC-1", "event_type": "off_loop_move", "command": "wait-open"},
              {"feature_id": "FUNC-2", "event_type": "off_loop_move", "command": "recover"},
              {"feature_id": "FUNC-2", "event_type": "loop_stopped", "stop_reason": "task_failed"}]
    waits = [{"kind": "loop_budget", "target": {"id": "FUNC-1"}, "answer_ref": "loop:FUNC-1"},
             {"kind": "task_cancel", "target": {"id": "DEV-1-01"}, "answer_ref": None},
             {"kind": "failure_final", "target": {"id": "UT-1"}, "answer_ref": "record-failure:UT-1"},
             {"kind": "task_cancel", "target": {"id": "DEV-2-01"}, "answer_ref": "cancel:DEV-2-01"}]
    s = stop_stats.feature_stats("FUNC-1", tasks, test_cases, {"FU-1-01": "FUNC-1", "FU-2-01": "FUNC-2"}, events, waits,
                                 Counter({"DEV-1-01": 3, "DEV-2-01": 5}))
    assert s["loop_stopped"] == Counter({"main_turn_batch": 2})
    assert s["cycle_stopped"] == Counter({"gate_pending": 2, "task_failed": 1, "None": 1})
    assert s["retried"] == Counter({"TST-1-01": 2})                        # 手で打った回し直し（retry: true だけ。他の Feature は数えない）
    assert s["waits_answered"] == Counter({("loop_budget", "loop"): 1, ("failure_final", "record-failure"): 1})
    assert s["waits_open"] == Counter({"task_cancel": 1})
    assert s["repeated_classes"] == {"UT-1": ("test_defect", 2)}
    assert s["hook_denials"] == {"DEV-1-01": 3}
    assert s["off_loop"] == Counter({"wait-open": 2})                      # 段の出入り（command を持つ）は数えない


def test_the_command_reads_only_and_says_what_it_does_not_count():
    r = subprocess.run([sys.executable, str(TOOLS / "ledger.py"), "stop-stats", "FUNC-999"], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0 and r.stdout.startswith("FUNC-999\n") and "Task の ID を記録し始めた後だけ" in r.stdout


def test_the_command_is_classified_as_not_writing():
    import yaml
    policy = yaml.safe_load((TOOLS.parent / ".claude" / "hooks" / "policy.yaml").read_text(encoding="utf-8"))
    assert "stop-stats" in policy["ledger_command_classes"]["non_writing"]
