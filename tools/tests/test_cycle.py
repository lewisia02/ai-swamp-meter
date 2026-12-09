"""ledger.py cycle（1 Task の段5〜6 を回す）の、次の一手の判定（domain/cycle.py）と、呼べる操作の固定（agents/cycle.py）。

止まる側を先に確かめる：止まる理由ごとに、それを引き起こす入力で止まり、ほかの理由と取り違えない。"""
import argparse
import ast
import dataclasses
import pathlib
import re
import subprocess
import sys

import pytest

TOOLS = pathlib.Path(__file__).resolve().parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))
from ledgerlib.agents import cycle as cycle_cmd  # noqa: E402
from ledgerlib.domain.cycle import CycleState, CycleStep, decide  # noqa: E402
from ledgerlib.vocab import CYCLE_EXIT_CODES, CYCLE_STOP_REASONS, LOOP_ONLY_STOP_REASONS  # noqa: E402

READY = CycleState(task_id="DEV-001-01", task={"id": "DEV-001-01", "status": "ready", "feature_id": "FUNC-001"},
                   feature_status="executing", max_attempts=3)


def with_(state=READY, **task_fields):
    fields = {k: v for k, v in task_fields.items() if k in {f.name for f in dataclasses.fields(CycleState)}}
    task = {**state.task, **{k: v for k, v in task_fields.items() if k not in fields}} if state.task else None
    return dataclasses.replace(state, task=task, **fields)


@pytest.mark.parametrize("state, expected", [
    (with_(), ("run", "")),
    (dataclasses.replace(READY, task=None), ("", "precondition")),
    (with_(stop_file=True), ("", "stop_file")),
    (with_(branch_problem="今のブランチは feature/x"), ("", "precondition")),
    (with_(dirty=True), ("", "precondition")),
    (with_(test_mode="retrofit", id="TST-001-01"), ("", "retrofit_manual")),
    (with_(test_mode="retrofit", id="TST-001-01", status="completed", branch_exists=True, branch_merged=True), ("done", "")),   # 実データの46件
    (with_(test_mode="retrofit", id="TST-001-01", status="completed", branch_exists=True, branch_merged=False), ("merge", "")),
    (with_(feature_status="planning"), ("", "precondition")),
    (with_(status="blocked"), ("", "blocked_by_dependency")),
    (with_(status="running"), ("", "precondition")),
    (with_(status="failed"), ("", "task_failed")),
    (with_(attempts=3), ("", "attempts_exhausted")),
    (with_(limit_problems=("上限",)), ("", "loop_limit")),
    (with_(branch_exists=True, branch_has_main_head=False, branch_own_commits=0), ("reset_branch", "")),
    (with_(branch_exists=True, branch_has_main_head=False, branch_own_commits=2), ("", "rebase_needed")),
    (with_(branch_exists=True, branch_has_main_head=False, branch_own_commits=-1), ("", "rebase_needed")),   # 数えられないときは付け直さない
    (with_(branch_exists=True, branch_has_main_head=True), ("run", "")),                                      # 主ブランチの先頭を含む枝はそのまま
    (with_(status="verification"), ("", "precondition")),       # 検証は run と同じ一手の中。主ブランチで未検証なら手で直す
    (with_(status="verification", validated_at_head=True, pending_gates=("DEV-001-01-C05",)), ("", "gate_pending")),
    (with_(status="verification", validated_at_head=True, test_side_ng=True, pending_gates=("C05",)), ("", "test_side_pending")),
    (with_(status="verification", validated_at_head=True), ("", "precondition")),
    (with_(status="completed", branch_exists=True, branch_merged=False), ("merge", "")),
    (with_(status="completed", branch_exists=True, branch_merged=True), ("done", "")),
    (with_(status="completed", feature_status="human_review"), ("done", "")),                                  # 完了の判断は Feature の状態に依らない
    (with_(status="cancelled"), ("", "precondition")),
])
def test_the_next_step_from_the_state(state, expected):
    step = decide(state)
    assert (step.action, step.stop) == expected


def test_the_retry_and_override_are_needed_to_go_on_and_only_open_their_own_stop():
    assert decide(with_(status="failed"), retry=True).action == "run"
    assert decide(with_(limit_problems=("上限",)), override_limit=True).action == "run"
    assert decide(with_(status="failed", attempts=3), retry=True).stop == "attempts_exhausted"       # retry でも試行の上限は越えない
    assert decide(with_(attempts=3), override_limit=True).stop == "attempts_exhausted"              # 止め時の上書きは試行の上限を越えない
    assert decide(with_(stop_file=True), override_limit=True, retry=True).stop == "stop_file"


REVIEW_WAIT = with_(id="TST-001-01", status="verification", validated_at_head=True, pending_gates=("TST-001-01-C02",),
                    review_needed=True)


@pytest.mark.parametrize("state, expected", [
    # 段5a：レビューされていない版なら、cycle がレビューを起動する（6d 順7b の B1）
    (with_(REVIEW_WAIT), ("test_code_review", "")),
    # 枝が主ブランチの先頭を含まない（枝の台帳が古い）ときは、先に主ブランチを枝へマージする。独自のコミットが Task の範囲の中だけのとき（B3）
    (with_(REVIEW_WAIT, branch_exists=True, branch_has_main_head=False, branch_own_commits=1, branch_own_in_scope=True), ("sync_branch", "")),
    (with_(REVIEW_WAIT, branch_exists=True, branch_has_main_head=False, branch_own_commits=1, branch_own_in_scope=False), ("", "rebase_needed")),
    # レビュー済みの版なら、今までどおりメインの番（仕分けと record-gate）
    (with_(REVIEW_WAIT, review_needed=False), ("", "gate_pending")),
    # テスト側の直し待ちが先
    (with_(REVIEW_WAIT, test_side_ng=True), ("", "test_side_pending")),
])
def test_the_test_code_review_is_started_by_cycle_only_for_an_unreviewed_revision(state, expected):
    step = decide(state)
    assert (step.action, step.stop) == expected


def test_a_retried_test_task_branch_is_synced_only_when_its_own_commits_stay_in_its_scope():
    # 段5a の不合格の後の打ち直し（--retry）：テスト先行の Test Task の枝は、主ブランチを枝へマージしてから回す（B3）。範囲の外を変えた枝は止める
    failed = with_(id="TST-001-01", status="failed", branch_exists=True, branch_has_main_head=False, branch_own_commits=2)
    assert decide(with_(failed, branch_own_in_scope=True), retry=True).action == "sync_branch"
    assert decide(with_(failed, branch_own_in_scope=False), retry=True).stop == "rebase_needed"
    # Dev Task の枝は、今までどおり止まる（Worker の途中の作業は人が見る。6c の D6）
    dev = with_(status="failed", branch_exists=True, branch_has_main_head=False, branch_own_commits=2, branch_own_in_scope=True)
    assert decide(dev, retry=True).stop == "rebase_needed"


def test_a_step_is_either_an_action_or_a_known_stop():
    with pytest.raises(AssertionError):
        CycleStep(action="run", stop="task_failed")
    with pytest.raises(AssertionError):
        CycleStep(stop="no_such_reason")


@pytest.mark.parametrize("step, code", [
    (CycleStep(action="run"), 0), (CycleStep(stop="gate_pending"), 20), (CycleStep(stop="attempts_exhausted"), 10),
    (CycleStep(stop="loop_limit"), 30), (CycleStep(stop="precondition"), 40), (CycleStep(stop="locked"), 50),
])
def test_the_exit_code_follows_the_class_of_the_stop(step, code):
    assert cycle_cmd.exit_code_of(step) == code


def test_the_output_is_one_line_with_the_code_and_the_task():
    line = cycle_cmd.one_line("DEV-001-01", CycleStep(stop="gate_pending", detail="ゲートの項目が残っています：C05"))
    assert line.split(" ", 2)[:2] == ["gate_pending", "DEV-001-01"] and "\n" not in line
    assert cycle_cmd.one_line("DEV-001-01", CycleStep(action="run", detail="x")).startswith("next:run DEV-001-01 ")
    assert cycle_cmd.one_line("DEV-001-01", CycleStep(action="done", detail="x")).startswith("done DEV-001-01 ")


# ---- 呼べる操作の固定（ループのコードは、承認・解消・受け入れ・取り込み・範囲の変更を呼ばない） ----

FORBIDDEN_LEDGER = {"plan-gate", "human-gate", "legacy", "cancel", "record-gate", "record-failure", "resolve-finding", "resolve-mutant",
                    "triage-adversary", "import-plan", "import-catalog", "import-map", "start", "record-elements", "env-ready",
                    "record-check", "record-sensitivity", "carry-over", "reopen-test-task", "wait-resolve", "cycle"}


def test_the_callable_list_has_no_approval_or_scope_changing_command():
    assert not set(cycle_cmd.CYCLE_LEDGER_CALLS) & FORBIDDEN_LEDGER
    assert not {"reset", "rebase", "push", "stash", "checkout", "restore", "clean"} & set(cycle_cmd.CYCLE_GIT_CALLS)


def test_a_call_outside_the_list_is_refused_at_run_time():
    with pytest.raises(cycle_cmd.NotAllowed):
        cycle_cmd._call_ledger("plan-gate", "FUNC-001", "--approve")
    with pytest.raises(cycle_cmd.NotAllowed):
        cycle_cmd._call_git("reset", "--hard")


def calls_in_source(source: str) -> dict[str, list[str]]:
    """実装の中の _call_ledger・_call_git の第1引数と、それ以外の外部の呼び出し（subprocess・os.system）。"""
    found: dict[str, list[str]] = {"ledger": [], "git": [], "git_read": [], "other": []}
    kinds = {"_call_ledger": "ledger", "_call_git": "git", "_git_text": "git_read"}
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
        if name in kinds:
            first = node.args[0] if node.args else None
            found[kinds[name]].append(first.value if isinstance(first, ast.Constant) and isinstance(first.value, str) else "<動的>")
        elif isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) and node.func.value.id in ("subprocess", "os"):
            found["other"].append(f"{node.func.value.id}.{name}")
    return found


def test_the_implementation_calls_only_listed_operations():
    source = (TOOLS / "ledgerlib" / "agents" / "cycle.py").read_text(encoding="utf-8")
    found = calls_in_source(source)
    assert set(found["ledger"]) <= set(cycle_cmd.CYCLE_LEDGER_CALLS), found["ledger"]
    assert set(found["git"]) <= set(cycle_cmd.CYCLE_GIT_CALLS), found["git"]
    assert found["git_read"] and set(found["git_read"]) <= set(cycle_cmd.CYCLE_GIT_READS), found["git_read"]
    assert found["other"] == ["subprocess.run", "subprocess.run"]          # 2つの入口（_call_ledger・_call_git）の中だけ


def test_the_source_check_catches_a_call_outside_the_list():
    found = calls_in_source('_call_ledger("plan-gate", "F")\n_call_git(op)\n_git_text("reset", "--hard")\nsubprocess.Popen(["x"])\n')
    assert found == {"ledger": ["plan-gate"], "git": ["<動的>"], "git_read": ["reset"], "other": ["subprocess.Popen"]}


def test_the_dry_run_answers_in_one_line_with_the_exit_code(tmp_path):
    r = subprocess.run([sys.executable, str(TOOLS / "ledger.py"), "cycle", "NO-SUCH-TASK", "--dry-run"],
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == CYCLE_EXIT_CODES["precondition"]
    assert r.stdout.strip().splitlines() == [r.stdout.strip()] and r.stdout.startswith("precondition NO-SUCH-TASK ")


@pytest.mark.parametrize("argv", [["--override"], ["--override", "--by", "S"], ["--by", "S"], ["--reason", "x"]])
def test_override_needs_by_and_reason_and_they_need_override(argv):
    r = subprocess.run([sys.executable, str(TOOLS / "ledger.py"), "cycle", "NO-SUCH-TASK", "--dry-run", *argv],
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == CYCLE_EXIT_CODES["error"] and r.stdout == ""


def test_the_event_schema_lists_the_cycle_vocabulary():
    import json
    from ledgerlib.domain.cycle import ACTIONS
    schema = json.loads((TOOLS / "schemas" / "event.schema.json").read_text(encoding="utf-8"))
    props = schema["properties"]
    assert props["stop_reason"]["enum"] == [*CYCLE_STOP_REASONS, None]
    assert props["actions"]["items"]["enum"] == [a for a in ACTIONS if a != "done"]
    # cycle_stopped には、loop だけが返す理由（main_turn_batch 等）を書けない
    [cycle_rule] = [r for r in schema["allOf"] if r["if"]["properties"]["event_type"] == {"const": "cycle_stopped"}]
    assert cycle_rule["then"]["properties"]["stop_reason"]["not"]["enum"] == list(LOOP_ONLY_STOP_REASONS)


def test_validate_names_a_ledger_file_committed_by_the_worker(monkeypatch):
    # run が作業ツリーに書いた台帳を、Worker が一緒にコミットした（RM-14 の (1)）。allowed_scope が空でも範囲の外として止め、理由に書く
    from ledgerlib.checks import validate as v
    changed = ["src/backend/app/a.py", "ledger/executions/EXEC-DEV-001-01-01.yaml", "ledger/tasks/DEV-001-01.yaml"]
    # コミット済みの差分（abc..HEAD）だけに出す。コミットしていない変更の検査（diff HEAD・ls-files）には何も無い
    monkeypatch.setattr(v, "_git_path_list", lambda *a: (changed, "") if "abc..HEAD" in a else ([], ""))
    for allowed in (["src/backend/app/a.py"], []):
        ok, detail = v._check_git_scope({"id": "DEV-001-01", "allowed_scope": allowed}, "abc")
        assert not ok
        assert [d for d in detail if "ledger/" in d] == [
            "allowed_scope外への変更: ledger/executions/EXEC-DEV-001-01-01.yaml（Worker が台帳をコミットしました。git add は変更したファイルを名指しにします）"]


def test_the_skill_lists_every_cycle_stop_reason_and_exit_code():
    # 固定の語彙は、読む側の手順（Skill）に表記どおり列挙する（CLAUDE.md）。メインは止まる理由のコードで次の作業を選ぶ
    text = (TOOLS.parent / ".claude" / "skills" / "coding-authoring" / "task-run.md").read_text(encoding="utf-8")
    line = next(x for x in text.splitlines() if x.startswith("- **終了コードと止まる理由**"))
    listed = {}  # 止まる理由 → Skill が書いた終了コード（「／」で区切った各区分の先頭の数字）
    for part in line.split("）：", 1)[1].split("／"):
        code = int(re.match(r"\d+", part).group())
        listed.update({r: code for r in re.findall(r"`([a-z_]+)`", part) if r in CYCLE_STOP_REASONS})
    assert listed == {r: CYCLE_EXIT_CODES[kind] for r, (_, kind) in CYCLE_STOP_REASONS.items()}
    assert {int(m) for m in re.findall(r"(?:^|／)(\d+) ", line.split("）：", 1)[1])} == set(CYCLE_EXIT_CODES.values())


def test_every_stop_reason_is_reachable():
    reached = {decide(s).stop for s in [
        dataclasses.replace(READY, task=None), with_(stop_file=True), with_(test_mode="retrofit"), with_(status="blocked"),
        with_(status="failed"), with_(attempts=3), with_(limit_problems=("x",)),
        with_(branch_exists=True, branch_has_main_head=False, branch_own_commits=1),
        with_(status="verification", validated_at_head=True, pending_gates=("C",)),
        with_(status="verification", validated_at_head=True, test_side_ng=True)]}
    # report_shape・merge_conflict・locked は、一手を進める途中で起きる（順3・4）。loop だけが返す理由は tests/test_loop.py
    assert reached | {"report_shape", "merge_conflict", "locked"} == set(CYCLE_STOP_REASONS) - set(LOOP_ONLY_STOP_REASONS)

@pytest.mark.parametrize(("retry", "actions", "expected"), [
    (True, ["reset_branch", "run", "validate"], True),      # 回し直した
    (True, ["merge"], False),                                  # --retry を付けても、マージだけで終わった
    (True, ["reset_branch"], False),                           # 載せ直しだけで止まった
    (False, ["run", "validate"], False),                      # 回し直しでない、ふつうの run
])
def test_only_a_retry_that_reached_the_run_is_recorded_as_a_retry(retry, actions, expected):
    # 手で打った回し直しの回数（stop-stats）の元。6d の順7
    assert cycle_cmd.retried(argparse.Namespace(retry=retry), actions) is expected
