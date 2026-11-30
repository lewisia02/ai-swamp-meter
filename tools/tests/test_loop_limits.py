"""止め時（L1）：機能・結合テスト計画ごとの実行記録の累計の上限（ledgerlib/domain/loop_limits.py）と、その設定（ledger_rules.yaml）。

cycle が Task を回す前に見る。止まる側（上限に達したら止める、設定が欠けたら止める）を先に確かめる。"""
import pathlib
import sys

import pytest
import yaml

TOOLS = pathlib.Path(__file__).resolve().parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))
from ledgerlib.domain import loop_limits  # noqa: E402
from ledgerlib.vocab import CYCLE_EXIT_CODES, CYCLE_STOP_REASONS  # noqa: E402

RULES = yaml.safe_load((TOOLS / "ledger_rules.yaml").read_text(encoding="utf-8"))
LIMITS = {"loop_limits": {"feature": {"max_cost_usd": 10, "max_runs": 3, "max_excluded_failures": 2},
                          "integration": {"max_cost_usd": 100, "max_runs": 30, "max_excluded_failures": 5}}}
TASKS = [{"id": "DEV-001-01", "feature_id": "FUNC-001"}, {"id": "TST-001-01", "feature_id": "FUNC-001"},
         {"id": "DEV-002-01", "feature_id": "FUNC-002"}, {"id": "DEV-INT-001-01", "feature_id": "INT-001"}]


def run(task, cost, excluded=False):
    return {"task_id": task, "total_cost_usd": cost, **({"excluded_from_attempts": True} if excluded else {})}


def test_totals_count_only_the_tasks_of_the_feature():
    executions = [run("DEV-001-01", 1.25), run("TST-001-01", 2.5, excluded=True), run("DEV-002-01", 40.0, excluded=True),
                  run("DEV-001-01", None)]
    assert loop_limits.totals_of("FUNC-001", TASKS, executions) == loop_limits.Totals(cost_usd=3.75, runs=3, excluded_failures=1)
    assert loop_limits.totals_of("FUNC-003", TASKS, executions) == loop_limits.Totals(cost_usd=0, runs=0, excluded_failures=0)


@pytest.mark.parametrize("totals, expected_keys", [
    (loop_limits.Totals(9.99, 2, 1), []),                                          # どれも上限の手前
    (loop_limits.Totals(10, 2, 1), ["max_cost_usd"]),                               # ちょうど上限で止まる
    (loop_limits.Totals(1, 3, 1), ["max_runs"]),
    (loop_limits.Totals(1, 1, 2), ["max_excluded_failures"]),
    (loop_limits.Totals(12, 5, 4), ["max_cost_usd", "max_runs", "max_excluded_failures"]),
])
def test_a_feature_stops_when_a_total_reaches_its_limit(totals, expected_keys):
    problems = loop_limits.limit_problems("FUNC-001", totals, LIMITS)
    assert [k for k in loop_limits.LIMIT_KEYS if any(f"feature.{k}" in p for p in problems)] == expected_keys
    assert len(problems) == len(expected_keys)


def test_an_integration_plan_uses_its_own_limits():
    totals = loop_limits.Totals(50, 20, 0)                                         # 機能の上限は超え、結合テスト計画の上限は超えない
    assert loop_limits.limit_problems("INT-001", totals, LIMITS) == []
    assert len(loop_limits.limit_problems("FUNC-001", totals, LIMITS)) == 2


@pytest.mark.parametrize("rules", [
    {},                                                                             # 節が無い
    {"loop_limits": {"integration": LIMITS["loop_limits"]["integration"]}},          # 機能の節が無い
    {"loop_limits": {"feature": {"max_cost_usd": 10, "max_runs": 3}}},              # 項目が欠けた
    {"loop_limits": {"feature": {"max_cost_usd": "10", "max_runs": 3, "max_excluded_failures": 2}}},   # 数でない
    {"loop_limits": {"feature": {"max_cost_usd": 0, "max_runs": 3, "max_excluded_failures": 2}}},     # 正でない
    {"loop_limits": {"feature": {"max_cost_usd": True, "max_runs": 3, "max_excluded_failures": 2}}},  # 真偽値は数に数えない
])
def test_a_missing_or_broken_setting_stops_instead_of_meaning_no_limit(rules):
    problems = loop_limits.limit_problems("FUNC-001", loop_limits.Totals(0, 0, 0), rules)
    assert problems and all("確かめられない" in p for p in problems)


def test_the_shipped_settings_have_every_limit_for_both_kinds():
    for fid in ("FUNC-001", "INT-001"):
        assert loop_limits.limit_problems(fid, loop_limits.Totals(0, 0, 0), RULES) == []


def test_the_stop_file_is_resolved_under_the_given_root(tmp_path):
    assert loop_limits.stop_file_path({"loop_limits": {"stop_file": "runs/STOP"}}, tmp_path) == tmp_path / "runs" / "STOP"
    assert loop_limits.stop_file_path({"loop_limits": {}}, tmp_path) is None
    assert loop_limits.stop_file_path(RULES, tmp_path) is not None


def test_every_cycle_stop_reason_maps_to_an_exit_class():
    assert {cls for _label, cls in CYCLE_STOP_REASONS.values()} <= set(CYCLE_EXIT_CODES)
    assert len(set(CYCLE_EXIT_CODES.values())) == len(CYCLE_EXIT_CODES)            # 値が重ならない
    assert CYCLE_EXIT_CODES["done"] == 0 and all(v > 0 for k, v in CYCLE_EXIT_CODES.items() if k != "done")
