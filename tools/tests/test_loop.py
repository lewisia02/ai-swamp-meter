"""ledger.py loop（Feature 1つの段5〜6 を、cycle を繰り返して回す）の、次に回す Task の選び方（domain/loop.py）と、
脇に置く止まり・すぐ止まる止まり・呼べる操作の固定（agents/loop.py）。

止まる側を先に確かめる：脇に置かない止まりは、回せる Task が残っていてもすぐ止まる。"""
import argparse
import pathlib
from datetime import datetime, timedelta, timezone
import subprocess
import sys

import pytest

TOOLS = pathlib.Path(__file__).resolve().parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))
from ledgerlib.agents import cycle as cycle_cmd  # noqa: E402
from ledgerlib.agents import loop as loop_cmd  # noqa: E402
from ledgerlib.domain import loop as loop_domain  # noqa: E402
from ledgerlib.domain.cycle import CycleStep  # noqa: E402
from ledgerlib.domain.loop import LoopPick, pick  # noqa: E402
from ledgerlib.vocab import CYCLE_EXIT_CODES, CYCLE_STOP_REASONS, LOOP_ONLY_STOP_REASONS  # noqa: E402

from conftest import patch_ledger  # noqa: E402
from test_cycle import calls_in_source  # noqa: E402


def act(action):
    return CycleStep(action=action)


def stop(code):
    return CycleStep(stop=code, detail=code)


# ---- 次に回す Task（domain/loop.py の pick） ----

@pytest.mark.parametrize("steps, expected", [
    # 回せる Task があれば回す。マージ（依存先を主ブランチへ）を、実行より先に
    ([("TST-1", act("run")), ("DEV-1", act("merge"))], ("DEV-1", "")),
    ([("TST-1", act("done")), ("TST-2", act("reset_branch")), ("DEV-1", act("run"))], ("TST-2", "")),
    # 段5a のレビューの起動・枝へのマージも、回せる一手（6d 順7b の B1・B3）
    ([("TST-1", stop("gate_pending")), ("TST-2", act("test_code_review"))], ("TST-2", "")),
    ([("TST-1", act("sync_branch")), ("DEV-1", act("run"))], ("TST-1", "")),
    # ゲート待ち・テスト側の直し待ちは脇に置き、ほかの Task を回す
    ([("TST-1", stop("gate_pending")), ("TST-2", act("run"))], ("TST-2", "")),
    ([("TST-1", stop("test_side_pending")), ("DEV-1", stop("blocked_by_dependency")), ("DEV-2", act("run"))], ("DEV-2", "")),
    # 回せる Task が無く、脇に置いた Task だけ → メインの番をまとめて1回
    ([("TST-1", stop("gate_pending")), ("TST-2", stop("test_side_pending")), ("DEV-1", stop("blocked_by_dependency"))],
     ("", "main_turn_batch")),
    # 脇に置かない止まりは、回せる Task が無ければ、その Task で止まる（脇に置いた Task があっても）
    ([("TST-1", stop("gate_pending")), ("TST-2", stop("task_failed"))], ("TST-2", "task_failed")),
    ([("TST-1", stop("retrofit_manual")), ("DEV-1", stop("blocked_by_dependency"))], ("TST-1", "retrofit_manual")),
    ([("DEV-1", stop("attempts_exhausted"))], ("DEV-1", "attempts_exhausted")),
    # 作業コピー全体の止まり（止める目印・主ブランチでない・止め時）は、全 Task に出るので、最初の Task で止まる
    ([("TST-1", stop("stop_file")), ("DEV-1", stop("stop_file"))], ("TST-1", "stop_file")),
    ([("TST-1", stop("loop_limit")), ("DEV-1", stop("loop_limit"))], ("TST-1", "loop_limit")),
    # すべて完了し主ブランチに入った → 段5〜6 の終わり
    ([("TST-1", act("done")), ("DEV-1", act("done"))], ("", "not_owned_stage")),
    # 依存待ちだけが残る（依存先が回せないのに、脇にも置かれていない）・Task が無い → 前提
    ([("TST-1", act("done")), ("DEV-1", stop("blocked_by_dependency"))], ("", "precondition")),
    ([], ("", "precondition")),
])
def test_the_next_task_or_the_stop(steps, expected):
    p = pick(steps)
    assert (p.task_id, p.stop) == expected


def test_a_pick_carries_the_tasks_set_aside():
    p = pick([("TST-1", stop("gate_pending")), ("TST-2", stop("test_side_pending")), ("DEV-1", act("run"))])
    assert p.set_aside == ("TST-1", "TST-2")
    batch = pick([("TST-1", stop("gate_pending")), ("TST-2", stop("test_side_pending"))])
    assert batch.set_aside == ("TST-1", "TST-2") and "TST-1, TST-2" in batch.detail


def test_a_running_task_is_not_set_aside():
    # 実行中・検証の途中で止まった Task（precondition）は、回せる Task があっても後回しにせず、回せる Task が無くなれば止まる
    assert pick([("TST-1", stop("precondition")), ("TST-2", act("run"))]).task_id == "TST-2"
    assert (pick([("TST-1", stop("precondition")), ("TST-2", stop("gate_pending"))]).stop) == "precondition"


def test_the_tasks_are_taken_tests_first_then_by_id(monkeypatch):
    tasks = [{"id": "DEV-001-02", "feature_id": "FUNC-001", "status": "ready"},
             {"id": "TST-001-02", "feature_id": "FUNC-001", "status": "ready"},
             {"id": "DEV-001-01", "feature_id": "FUNC-001", "status": "ready"},
             {"id": "TST-001-01", "feature_id": "FUNC-001", "status": "cancelled"},
             {"id": "TST-002-01", "feature_id": "FUNC-002", "status": "ready"}]
    patch_ledger(monkeypatch, loop_domain, "_all_entities", lambda kind: tasks)
    assert loop_domain.feature_task_ids("FUNC-001") == ["TST-001-02", "DEV-001-01", "DEV-001-02"]


def test_the_loop_only_reasons_are_never_returned_by_cycle_and_go_back_to_main():
    assert set(LOOP_ONLY_STOP_REASONS) <= set(CYCLE_STOP_REASONS)
    assert {code: cycle_cmd.exit_code_of(CycleStep(stop=code)) for code in LOOP_ONLY_STOP_REASONS} == {
        "main_turn_batch": CYCLE_EXIT_CODES["main_turn"], "not_owned_stage": CYCLE_EXIT_CODES["main_turn"],
        "loop_budget": CYCLE_EXIT_CODES["limit"]}
    with pytest.raises(AssertionError):
        LoopPick(stop="no_such_reason")


# ---- 回し続けるか、止まるか（agents/loop.py の _run_tasks。cycle と台帳は差し替える） ----

def drive(monkeypatch, picks, results, budget=None, retriable=()):
    """pick が picks を順に返し、cycle を当てると results を順に返すとき、loop が止まる理由と、cycle を当てた Task。
    retriable：段5a の不合格の後の打ち直しとして、loop が回し直してよい Task（B4）。"""
    picks, results, ran = list(picks), list(results), []
    patch_ledger(monkeypatch, loop_cmd,"task_steps", lambda ids: [])
    patch_ledger(monkeypatch, loop_cmd,"feature_task_ids", lambda fid: [])
    patch_ledger(monkeypatch, loop_cmd,"pick", lambda steps: picks.pop(0))
    patch_ledger(monkeypatch, loop_cmd,"_not_owned_detail", lambda fid: "次の段")
    patch_ledger(monkeypatch, loop_cmd,"_progress", lambda fid, trail, what: None)
    patch_ledger(monkeypatch, loop_cmd,"retriable_after_review", lambda tid: tid in retriable)

    def fake_cycle(args, feature_id, lock):
        # loop は --override を付けない。--retry は、段5a の不合格の後の打ち直し（retriable）だけ（6d 順7b の B4）
        assert (args.retry, args.override) == (args.task_id in retriable, False)
        assert args.auto_retry is True                                 # loop の打ち直しは「手で打った回し直し」に数えない
        ran.append(args.task_id)
        return results.pop(0), []
    patch_ledger(monkeypatch, loop_cmd,"run_cycle", fake_cycle)
    trail = loop_cmd.Trail()
    subject, step = loop_cmd._run_tasks("FUNC-001", {"cycle_id": "CYC-x"}, budget or NO_LIMIT, trail)
    assert trail.tasks == ran and not trail.acted                     # cycle を当てた Task が残る（偽の cycle は一手を進めない）
    LAST_TRAIL[:] = [trail]
    return subject, step.stop, ran


LAST_TRAIL: list = []          # 直前の drive の trail（脇に置いた Task・完了の数を確かめるテストが読む）


def test_the_trail_keeps_the_last_set_aside_and_the_count_of_done_tasks(monkeypatch):
    steps = [("TST-1", act("done")), ("TST-2", stop("gate_pending")), ("DEV-1", act("run")), ("DEV-2", stop("blocked_by_dependency"))]
    drive(monkeypatch, [LoopPick(task_id="DEV-1", set_aside=("TST-2",)), LoopPick(stop="main_turn_batch", set_aside=("TST-2", "DEV-1"))],
          [stop("gate_pending")])
    assert LAST_TRAIL[0].set_aside == ("TST-2", "DEV-1")
    patch_ledger(monkeypatch, loop_cmd,"task_steps", lambda ids: steps)                 # 完了の数は、選ぶ前の各 Task の判定から数える
    patch_ledger(monkeypatch, loop_cmd,"pick", lambda s: LoopPick(stop="main_turn_batch", set_aside=("TST-2",)))
    trail = loop_cmd.Trail()
    loop_cmd._run_tasks("FUNC-001", {"cycle_id": "CYC-x"}, NO_LIMIT, trail)
    assert (trail.done, trail.total) == (1, 4)


class _Budget:
    """上限の差し替え：problems を順に返す（尽きたら上限に達していない）。"""
    def __init__(self, *problems):
        self.problems, self.asked = list(problems), 0

    def problem(self, feature_id):
        self.asked += 1
        return self.problems.pop(0) if self.problems else None


NO_LIMIT = _Budget()


def test_a_gate_wait_is_set_aside_and_the_loop_goes_on_until_the_batch(monkeypatch):
    got = drive(monkeypatch,
                [LoopPick(task_id="TST-1"), LoopPick(task_id="TST-2", set_aside=("TST-1",)),
                 LoopPick(task_id="DEV-1", set_aside=("TST-1",)), LoopPick(stop="main_turn_batch", set_aside=("TST-1",))],
                [stop("gate_pending"), act("done"), stop("test_side_pending")])
    assert got == ("FUNC-001", "main_turn_batch", ["TST-1", "TST-2", "DEV-1"])


def test_the_loop_retries_only_a_test_task_failed_at_the_test_code_review(monkeypatch):
    got = drive(monkeypatch, [LoopPick(task_id="TST-1"), LoopPick(stop="main_turn_batch", set_aside=("TST-1",))],
                [stop("gate_pending")], retriable=("TST-1",))
    assert got == ("FUNC-001", "main_turn_batch", ["TST-1"])


GATE_PHRASE = "テストコードの敵対レビューで、致命的・重要が解消されている"


def ledger_of(status="failed", task_id="TST-1-01", gate_results=("failed",), triage=("fix_test_code",), finding_status="open"):
    task = {"id": task_id, "feature_id": "FUNC-1", "status": status, "test_mode": "test_first",
            "checklist": [{"id": f"{task_id}-C01", "verified_by": ["UT-1"], "required": True},
                          {"id": f"{task_id}-C02", "description": GATE_PHRASE, "verified_by": ["gate"], "required": True}]}
    # ID の桁は、999 の次で増える（台帳の実物：EVD-999 の次が EVD-1000）。最後の Evidence は、文字列でなく番号の順で選ぶ
    evidence = [{"evidence_id": f"EVD-{n}", "related_checklist_id": f"{task_id}-C02", "result": r, "validity": "valid"}
                for n, r in enumerate(gate_results, start=999)]
    findings = [{"id": f"RVF-{n:03d}", "task_id": task_id, "review_point": "test_code_adversary", "status": finding_status,
                 **({"triage": {"action": a}} if a else {})} for n, a in enumerate(triage, start=1)]
    return {"task": [task], "evidence": evidence, "review_finding": findings}


@pytest.mark.parametrize("entities, expected", [
    (ledger_of(), True),                                                   # 段5a の不合格で、指摘はすべて「テストコードを直す」に仕分け済み
    (ledger_of(gate_results=("failed", "passed")), False),                 # 最後のゲートは合格（打ち直しの理由が無い）
    (ledger_of(gate_results=()), False),                                   # 段5a のゲートの不合格が無い（validate の不合格など）
    (ledger_of(triage=("fix_test_code", None)), False),                    # 仕分けの無い指摘が残る（メインの番）
    (ledger_of(triage=("fix_plan",)), False),                              # 計画を直す仕分け（テストの直しでは消えない）
    (ledger_of(triage=("fix_test_code",), finding_status="resolved"), False),   # 直す指摘が無い
    (ledger_of(status="verification"), False),
    (ledger_of(task_id="DEV-1-01"), False),                                # Dev Task は対象外
])
def test_which_failed_task_the_loop_may_retry_after_the_test_code_review(monkeypatch, entities, expected):
    patch_ledger(monkeypatch, loop_domain, "_all_entities", lambda kind: entities.get(kind, []))
    patch_ledger(monkeypatch, loop_domain, "load_entity", lambda kind, i: next((t for t in entities["task"] if t["id"] == i), None))
    assert loop_domain.retriable_after_review(entities["task"][0]["id"]) is expected


@pytest.mark.parametrize("code", ["task_failed", "report_shape", "merge_conflict", "attempts_exhausted", "loop_limit", "stop_file",
                                  "precondition", "rebase_needed", "retrofit_manual"])
def test_a_stop_that_is_not_set_aside_ends_the_loop_at_once(monkeypatch, code):
    got = drive(monkeypatch, [LoopPick(task_id="TST-1"), LoopPick(task_id="TST-2")], [stop(code)])
    assert got == ("TST-1", code, ["TST-1"])                       # TST-2 は回さない


def test_the_end_of_the_tasks_names_the_next_stage(monkeypatch):
    got = drive(monkeypatch, [LoopPick(task_id="DEV-1"), LoopPick(stop="not_owned_stage")], [act("done")])
    assert got == ("FUNC-001", "not_owned_stage", ["DEV-1"])


def test_a_pick_that_never_changes_stops_at_the_upper_bound(monkeypatch):
    patch_ledger(monkeypatch, loop_cmd,"MAX_PICKS", 3)
    got = drive(monkeypatch, [LoopPick(task_id="TST-1")] * 3, [act("done")] * 3)
    assert got == ("FUNC-001", "precondition", ["TST-1"] * 3)


# ---- 呼べる操作の固定（loop は cycle の一覧の外を呼ばない・人の判断の引数を持たない） ----

@pytest.mark.parametrize("module", ["agents/loop.py", "domain/loop.py"])
def test_the_loop_calls_no_ledger_command_or_git_by_itself(module):
    source = (TOOLS / "ledgerlib" / module).read_text(encoding="utf-8")
    assert calls_in_source(source) == {"ledger": [], "git": [], "git_read": [], "other": []}
    assert "import subprocess" not in source and "os.system" not in source


@pytest.mark.parametrize("flag", ["--retry", "--override", "--reason"])
def test_the_loop_has_no_flag_for_a_human_decision(flag):
    r = subprocess.run([sys.executable, str(TOOLS / "ledger.py"), "loop", "FUNC-999", "--dry-run", flag],
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 2 and "unrecognized arguments" in r.stderr


def test_the_dry_run_refuses_a_feature_outside_the_catalog_in_one_line():
    r = subprocess.run([sys.executable, str(TOOLS / "ledger.py"), "loop", "FUNC-999", "--dry-run"],
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == CYCLE_EXIT_CODES["precondition"]
    assert r.stdout.strip().splitlines() == [r.stdout.strip()] and r.stdout.startswith("precondition FUNC-999 ")


@pytest.mark.parametrize("catalog, status, expected", [
    (None, "executing", "機能一覧がありません"),
    ({"features": [{"feature_id": "FUNC-001", "scope": "deferred"}]}, "executing", "in_scope"),
    ({"features": [{"feature_id": "FUNC-001", "scope": "in_scope"}]}, "planning", "planning"),
    ({"features": [{"feature_id": "FUNC-001", "scope": "in_scope"}]}, None, "台帳に無い"),
    ({"features": [{"feature_id": "FUNC-001", "scope": "in_scope"}]}, "executing", None),
])
def test_the_entry_needs_an_in_scope_feature_with_an_approved_plan(monkeypatch, tmp_path, catalog, status, expected):
    patch_ledger(monkeypatch, loop_cmd,"_load_catalog", lambda: catalog)
    path = tmp_path / "FUNC-001.yaml"
    if status:
        path.write_text(f"status: {status}\n", encoding="utf-8")
    patch_ledger(monkeypatch, loop_cmd,"entity_path", lambda kind, fid: path)
    problem = loop_cmd.entry_problem("FUNC-001")
    assert problem is None if expected is None else expected in problem


def test_the_args_of_the_inner_cycle_are_the_ones_run_steps_reads():
    # loop が cycle に渡す引数の名前は、cycle の _run_steps が読む名前と同じ（名前がずれると、AttributeError で初めて分かる）
    import inspect
    used = set(__import__("re").findall(r"args\.(\w+)", inspect.getsource(cycle_cmd._run_steps)))
    used |= set(__import__("re").findall(r"args\.(\w+)", inspect.getsource(cycle_cmd.run_cycle)))
    assert used <= set(vars(argparse.Namespace(task_id="T", retry=False, override=False)))


# ---- ループ全体の上限（3.3・D3） ----

JST = timezone(timedelta(hours=9))
NOW = datetime(2026, 10, 30, 10, 0, tzinfo=JST)


def budget_drive(monkeypatch, picks, results, budget):
    opened = []
    patch_ledger(monkeypatch, loop_cmd,"_open_wait", lambda target, step, main: opened.append((target["id"], step.stop)) or step)
    patch_ledger(monkeypatch, loop_cmd,"_current_branch", lambda: "main")
    return drive(monkeypatch, picks, results, budget), opened


def test_the_budget_is_checked_before_each_cycle_and_opens_a_wait_on_the_feature(monkeypatch):
    budget = _Budget(None, "開始からの費用 5.0 ドルが、上限 5.0 ドルに達しました")
    got, opened = budget_drive(monkeypatch, [LoopPick(task_id="TST-1"), LoopPick(task_id="TST-2", set_aside=("TST-1",))],
                               [stop("gate_pending")], budget)
    assert got == ("FUNC-001", "loop_budget", ["TST-1"])            # TST-2 は始めない
    assert opened == [("FUNC-001", "loop_budget")] and budget.asked == 2


def test_a_stop_found_when_picking_does_not_wait_for_the_budget(monkeypatch):
    # 回さずに止まる所（その Task に cycle を当てても一手を進めない）では、上限を見ない
    budget = _Budget("上限")
    got, opened = budget_drive(monkeypatch, [LoopPick(task_id="TST-1", stop="task_failed")], [stop("task_failed")], budget)
    assert got == ("TST-1", "task_failed", ["TST-1"]) and opened == [] and budget.asked == 0
    got, opened = budget_drive(monkeypatch, [LoopPick(stop="main_turn_batch", set_aside=("TST-1",))], [], _Budget("上限"))
    assert got[1] == "main_turn_batch" and opened == []


def run(task_id, cost, started):
    return {"task_id": task_id, "total_cost_usd": cost, "started_at": started}


TASKS = [{"id": "TST-001-01", "feature_id": "FUNC-001"}, {"id": "DEV-002-01", "feature_id": "FUNC-002"}]


@pytest.mark.parametrize("now, executions, expected", [
    (NOW, [], None),
    (NOW.replace(hour=12), [], "終了時刻"),                                                      # 終了時刻ちょうどで止まる
    (NOW, [run("TST-001-01", 5.0, "2026-10-30T09:29:59+09:00")], None),                          # 開始より前の実行は数えない
    (NOW, [run("TST-001-01", 3.0, "2026-10-30T09:30:01+09:00"), run("TST-001-01", 2.0, "2026-10-30T09:40:00+09:00")], "5.0 ドル"),
    (NOW, [run("TST-001-01", 4.99, "2026-10-30T09:31:00+09:00")], None),
    (NOW, [run("DEV-002-01", 9.0, "2026-10-30T09:31:00+09:00")], None),                          # ほかの Feature の実行は数えない
    (NOW, [run("TST-001-01", 5.0, "壊れた")], "5.0 ドル"),                                        # 読めない開始時刻は、数える側に倒す
    (NOW, [run("TST-001-01", 5.0, "2026-10-30T00:31:00+00:00")], "5.0 ドル"),                     # 時差の違う表記（09:31 JST）
])
def test_the_budget_counts_the_runs_of_the_feature_since_the_start(now, executions, expected):
    started = datetime(2026, 10, 30, 9, 30, tzinfo=JST)
    problem = loop_domain.budget_problem("FUNC-001", started, NOW.replace(hour=12), 5.0, now, TASKS, executions)
    assert problem is None if expected is None else expected in problem


def test_the_budget_adds_the_reviews_started_by_cycle_in_this_loop(monkeypatch):
    # 6d 順7b の D13：段5a のレビューの費用は実行記録（台帳）に残らないので、loop の中で cycle が起動した分を足す
    started = datetime(2026, 10, 30, 9, 30, tzinfo=JST)
    runs = [run("TST-001-01", 4.0, "2026-10-30T09:31:00+09:00")]
    assert loop_domain.budget_problem("FUNC-001", started, NOW.replace(hour=12), 5.0, NOW, TASKS, runs, extra_cost=0.99) is None
    assert "5.0 ドル" in loop_domain.budget_problem("FUNC-001", started, NOW.replace(hour=12), 5.0, NOW, TASKS, runs, extra_cost=1.0)
    patch_ledger(monkeypatch, loop_cmd, "REVIEW_COSTS", [0.5, 0.5])
    patch_ledger(monkeypatch, loop_cmd, "_all_entities", lambda kind: {"task": TASKS, "execution": runs}.get(kind, []))
    budget = loop_cmd.Budget(started=started, until=NOW.replace(hour=12) + timedelta(days=36500), max_cost=5.0)
    assert budget.cost("FUNC-001") == 5.0 and budget.problem("FUNC-001")


def test_only_the_review_record_of_this_run_is_counted(tmp_path):
    record = tmp_path / "test-code-review-TST-1-exec.yaml"
    assert cycle_cmd.review_cost_since(record, "2026-11-02T13:00:00+09:00") is None                 # 記録が無い
    record.write_text("started_at: '2026-11-02T13:16:05+09:00'\ntotal_cost_usd: 0.12\n", encoding="utf-8")
    assert cycle_cmd.review_cost_since(record, "2026-11-02T13:16:00+09:00") == 0.12
    assert cycle_cmd.review_cost_since(record, "2026-11-02T13:17:00+09:00") is None                 # 前の実行の記録（今回は起動しなかった）
    record.write_text(":\n  - [", encoding="utf-8")
    assert cycle_cmd.review_cost_since(record, "2026-11-02T13:00:00+09:00") is None                 # 読めない記録


@pytest.mark.parametrize("text, expected", [
    ("12:30", datetime(2026, 10, 30, 12, 30, tzinfo=JST)),
    ("2026-10-31T08:00", datetime(2026, 10, 31, 8, 0, tzinfo=JST)),
    ("2026-10-30T02:00:00+00:00", datetime(2026, 10, 30, 11, 0, tzinfo=JST)),
    ("09:59", "過ぎています"), ("10:00", "過ぎています"), ("25:00", "読めません"), ("あした", "読めません"),
])
def test_the_until_is_today_or_a_full_time_and_must_be_ahead(text, expected):
    value, problem = loop_domain.parse_until(text, NOW)
    if isinstance(expected, datetime):
        assert (value, problem) == (expected, None)
    else:
        assert value is None and expected in problem


@pytest.mark.parametrize("until, max_cost, by, expected", [
    (None, None, None, "--until・--max-cost・--by が要ります"),
    ("23:59", 5.0, None, "--by が要ります"),
    ("23:59", 5.0, "  ", "--by が空です"),
    ("23:59", 0.0, "S", "正の数"),
    ("23:59", -1.0, "S", "正の数"),
])
def test_a_run_needs_the_until_the_max_cost_and_who_decided(until, max_cost, by, expected):
    budget, problem = loop_cmd.budget_of(argparse.Namespace(until=until, max_cost=max_cost, by=by))
    assert budget is None and expected in problem


def test_a_budget_starts_now_with_the_given_limits():
    budget, problem = loop_cmd.budget_of(argparse.Namespace(until="2999-01-01T00:00", max_cost=7.5, by=" STK-001 "))
    assert problem is None and budget.max_cost == 7.5 and budget.until.year == 2999
    assert abs((datetime.now().astimezone() - budget.started).total_seconds()) < 60
    assert budget.as_record() == {"until": budget.until.isoformat(timespec="minutes"), "max_cost": 7.5, "by": "STK-001"}


# ---- 順3a：loop_stopped のイベントと経過の表示 ----

@pytest.mark.parametrize("acted, code, written", [
    (True, "task_failed", True), (True, "gate_pending", True),            # 一手を進めた loop は、止まる理由にかかわらず書く
    (False, "main_turn_batch", True), (False, "not_owned_stage", True), (False, "loop_budget", True),   # loop だけの止まり
    (False, "task_failed", False), (False, "precondition", False), (False, "stop_file", False),          # 何もせずに止まった
])
def test_the_loop_event_is_written_when_the_loop_acted_or_stopped_for_its_own_reason(monkeypatch, acted, code, written):
    events, commits = [], []
    patch_ledger(monkeypatch, loop_cmd,"record_loop_stopped", lambda *a: events.append(a))
    patch_ledger(monkeypatch, loop_cmd,"_commit_ledger", lambda target, what: commits.append((target["id"], what)))
    budget = loop_cmd.Budget(started=NOW, until=NOW.replace(hour=12), max_cost=5.0, by="STK-001")
    monkeypatch.setattr(loop_cmd.Budget, "cost", lambda self, fid: 1.25)
    trail = loop_cmd.Trail(tasks=["TST-1", "DEV-1"], acted=acted, set_aside=("TST-1",))
    loop_cmd._record_loop_and_commit("FUNC-001", {"cycle_id": "CYC-x"}, budget, trail, CycleStep(stop=code, wait_id=""))
    assert bool(events) == written and commits == ([("FUNC-001", "loop")] if written else [])
    if written:
        fid, cycle_id, started, tasks, set_aside, cost, record, stop_reason, exit_code, wait_id = events[0]
        assert (fid, cycle_id, tasks, set_aside, cost, stop_reason, wait_id) == ("FUNC-001", "CYC-x", ["TST-1", "DEV-1"], ["TST-1"], 1.25, code, None)
        assert record["by"] == "STK-001" and exit_code == cycle_cmd.exit_code_of(CycleStep(stop=code))


def test_a_loop_event_passes_the_schema_and_a_cycle_event_cannot_carry_a_loop_only_reason():
    from ledgerlib.store import validate_against_schema
    base = {"id": "EVT-20261030T100000000000-abcd-1", "at": "2026-10-30T10:00:00+09:00", "feature_id": "FUNC-001",
            "cycle_id": "CYC-x", "started_at": "2026-10-30T09:00:00+09:00", "exit_code": 20, "wait_id": None}
    loop_event = {**base, "event_type": "loop_stopped", "command": "loop", "tasks": ["TST-1"], "set_aside": [], "cost_usd": 0.5,
                  "budget": {"until": "2026-10-30T12:00+09:00", "max_cost": 5.0, "by": "STK-001"}, "stop_reason": "main_turn_batch"}
    assert validate_against_schema(loop_event, "event", "x") == []
    assert validate_against_schema({k: v for k, v in loop_event.items() if k != "budget"}, "event", "x")       # 上限は必須
    cycle_event = {**base, "event_type": "cycle_stopped", "command": "cycle", "task_id": "TST-1", "actions": ["run"]}
    assert validate_against_schema({**cycle_event, "stop_reason": "gate_pending"}, "event", "x") == []
    assert validate_against_schema({**cycle_event, "stop_reason": "main_turn_batch"}, "event", "x")


@pytest.mark.parametrize("env", [{"CLAUDE_PROGRESS_DIR": "X:/p"}, {"LOCALAPPDATA": "X:/l"}, {}])
def test_the_progress_goes_where_the_status_line_reads(monkeypatch, env):
    import importlib.util
    spec = importlib.util.spec_from_file_location("statusline_progress", TOOLS.parent / ".claude" / "statusline" / "progress.py")
    statusline = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(statusline)
    for name in ("CLAUDE_PROGRESS_DIR", "LOCALAPPDATA"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert loop_cmd.progress_dir() == statusline.progress_dir()


def test_the_progress_line_is_read_by_the_status_line(monkeypatch, tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("statusline_progress", TOOLS.parent / ".claude" / "statusline" / "progress.py")
    statusline = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(statusline)
    monkeypatch.setenv("CLAUDE_PROGRESS_DIR", str(tmp_path))
    loop_cmd._progress("FUNC-001", loop_cmd.Trail(done=2, total=5), "TST-1 gate_pending")
    assert statusline.summarize(tmp_path / "loop-FUNC-001.log", 1) == ("loop-FUNC-001: 2/5", False)
    loop_cmd._progress("FUNC-001", loop_cmd.Trail(done=5, total=5), "止まった：not_owned_stage")
    assert statusline.summarize(tmp_path / "loop-FUNC-001.log", 120) == ("loop-FUNC-001: 済 5/5", True)
