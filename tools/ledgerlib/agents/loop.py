"""ledger.py loop：Feature 1つの段5〜6（テストを書く・実装）を、cycle を繰り返して回す（6d）。

次に cycle を当てる Task と止まる理由は domain/loop.py（各 Task に cycle の判定を当てる。読むだけ）。Task を回すのは agents/cycle.py の
run_cycle だけで、loop は ledger.py のサブコマンドも git の書き込みも自分では呼ばない（呼べる操作は cycle の一覧と同じ。
tests/test_loop.py が確かめる）。--retry・--override・--reason は持たない（不合格の回し直しと、止め時を越える判断は、人・メインが
cycle で行う）。例外は、段5a の不合格の後の打ち直し：メインが record-gate で不合格にし、指摘をすべて fix_test_code に仕分けた
Test Task は、loop が --retry と同じ扱いで回す（domain/loop.py の retriable_after_review。6d 順7b の B4）。
目印は開始から終わりまで1つ持ち、中で回す cycle は目印を作り直さない。

ゲート待ち・テスト側の直し待ちで止まった Task は脇に置いて、ほかの Task を回し続け、回せる Task が無くなってから main_turn_batch で
1回だけ返す。それ以外の止まりは、cycle の止まる理由のまま止まる。標準出力の1行・終了コードの区分は cycle と同じ。
"""
from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from ledgerlib.agents.cycle import (REVIEW_COSTS, _commit_ledger, _current_branch, _finish, _open_wait, exit_code_of, holding,
                                    one_line, run_cycle)
from ledgerlib.domain.catalog import _load_catalog
from ledgerlib.domain.cycle import CycleStep, _stop
from ledgerlib.domain.cycle_lock import acquire, lock_path, release
from ledgerlib.domain.loop import (SET_ASIDE, LoopPick, budget_problem, cost_since, feature_task_ids, parse_until, pick,
                                   retriable_after_review, task_steps)
from ledgerlib.domain.waits import bind_answer
from ledgerlib.reporting.next_view import _rows
from ledgerlib.reporting.stage_events import record_loop_stopped
from ledgerlib.store import _all_entities, entity_path, load_yaml, now_iso, reading_once
from ledgerlib.vocab import CYCLE_EXIT_CODES, LOOP_ONLY_STOP_REASONS

# 1回の loop で cycle を当てる回数の上限（Task の数に対して十分大きい。台帳が変わらずに同じ Task を選び続けるときの守り）
MAX_PICKS = 100


@dataclass(frozen=True)
class Budget:
    """人が開始時に指定した、ループ全体の上限（6d の 3.3）。"""
    started: datetime
    until: datetime
    max_cost: float
    by: str = ""

    def cost(self, feature_id: str) -> float:
        # Task の実行（run）の分と、この loop の中で cycle が起動した段5a のレビューの分（6d 順7b の D13）
        return cost_since(feature_id, self.started, _all_entities("task"), _all_entities("execution")) + sum(REVIEW_COSTS)

    def as_record(self) -> dict:
        return {"until": self.until.isoformat(timespec="minutes"), "max_cost": self.max_cost, "by": self.by}

    def problem(self, feature_id: str) -> str | None:
        return budget_problem(feature_id, self.started, self.until, self.max_cost, datetime.now().astimezone(),
                              _all_entities("task"), _all_entities("execution"), extra_cost=sum(REVIEW_COSTS))


def budget_of(args: argparse.Namespace) -> tuple[Budget | None, str | None]:
    """--until・--max-cost・--by から上限を作る。(上限, None) か (None, 引数の誤り)。"""
    missing = [name for name, value in (("--until", args.until), ("--max-cost", args.max_cost), ("--by", args.by)) if value is None]
    if missing:
        return None, f"{'・'.join(missing)} が要ります（ループ全体の終了時刻・費用の上限と、それを決めた人。--dry-run 以外は必須）"
    if not args.by.strip():
        return None, "--by が空です"
    if not args.max_cost > 0:
        return None, f"--max-cost は正の数です（{args.max_cost}）"
    now = datetime.now().astimezone()
    until, problem = parse_until(args.until, now)
    if until is None:
        return None, problem
    return Budget(started=now, until=until, max_cost=args.max_cost, by=args.by.strip()), None


def entry_problem(feature_id: str) -> str | None:
    """loop を始められない理由（機能一覧にあり in_scope で、計画が承認済み（executing）であること）。"""
    catalog = _load_catalog()
    if catalog is None:
        return "機能一覧がありません（`ledger.py import-catalog` で取り込んでから）"
    entry = next((f for f in catalog.get("features", []) if f.get("feature_id") == feature_id), None)
    if entry is None or entry.get("scope") != "in_scope":
        return f"{feature_id} は機能一覧の対象（in_scope）の機能ではありません"
    path = entity_path("feature", feature_id)
    status = (load_yaml(path) or {}).get("status") if path.exists() else None
    if status != "executing":
        return f"{feature_id} の計画が実行中（executing）ではありません（{status or '台帳に無い'}）"
    return None


def _not_owned_detail(feature_id: str) -> str:
    """段5〜6 を抜けた Feature の、次の段と一手（next と同じ判定）。読めなければ next を案内する。"""
    try:
        with reading_once():
            row = _rows(_load_catalog() or {}, feature_id)[0]
        return f"次の段：{row['stage']}（{row['todo']}）" + (f"：{row['cmd']}" if row["cmd"] else "")
    except Exception:  # noqa: BLE001 案内の文だけなので、止まる理由は変えない
        return f"次の段は `ledger.py next {feature_id}` で確かめる"


def _step_of(feature_id: str, p: LoopPick) -> CycleStep:
    if p.stop == "not_owned_stage":
        return _stop("not_owned_stage", _not_owned_detail(feature_id))
    return _stop(p.stop, p.detail)


def dry_run(feature_id: str) -> int:
    """何もせずに、各 Task の cycle --dry-run の1行と、loop が次にすること（最後の1行）を出す。"""
    problem = entry_problem(feature_id)
    if problem:
        step = _stop("precondition", problem)
        print(one_line(feature_id, step))
        return exit_code_of(step)
    steps = task_steps(feature_task_ids(feature_id))
    for tid, s in steps:
        print(one_line(tid, s))
    p = pick(steps)
    step = _step_of(feature_id, p) if p.stop else CycleStep(action="run", detail=f"{p.task_id} に cycle を当てる")
    print(one_line(p.task_id or feature_id, step) if p.stop else f"loop:next {p.task_id} {step.detail}")
    return exit_code_of(step)


def cmd_loop(args: argparse.Namespace) -> int:
    feature_id = args.feature_id
    if args.dry_run:                             # 読むだけ。目印は取らず、通知も出さない
        return dry_run(feature_id)
    budget, problem = budget_of(args)
    if budget is None:
        print(f"エラー: {problem}", file=sys.stderr)
        return CYCLE_EXIT_CODES["error"]
    problem = entry_problem(feature_id)
    if problem:
        return _finish(feature_id, _stop("precondition", problem), "loop")
    if lock_path() is None:
        return _finish(feature_id, _stop("precondition", "git の作業ツリーではないので、loop の目印を置けません"), "loop")
    lock, note = acquire(feature_id, feature_id, kind="loop")
    if note:
        print(note, file=sys.stderr)
    if lock is None:
        return _finish(feature_id, _stop("locked", note), "loop")
    trail = Trail()
    try:
        with holding(lock):                      # 子の ledger.py（cycle の run・validate、待ちを開く wait-open）を目印で止めない
            subject, step = _bind_previous_budget(feature_id) or _run_tasks(feature_id, lock, budget, trail)
            _record_loop_and_commit(feature_id, lock, budget, trail, step)
    finally:                                     # 例外・Ctrl+C でも自分の目印を消す
        release(lock)
    _progress(feature_id, trail, f"止まった：{step.stop or '完了'}")
    return _finish(subject, step, "loop")


@dataclass
class Trail:
    """この loop で起きたこと（loop_stopped のイベントと経過の表示に使う）。"""
    tasks: list[str] = field(default_factory=list)       # cycle を当てた Task（順に）
    acted: bool = False                                  # 一手を1つでも進めたか
    set_aside: tuple[str, ...] = ()                      # 最後に選んだ時点の、脇に置いた Task
    done: int = 0                                        # 最後に選んだ時点の、完了して主ブランチに入った Task の数
    total: int = 0


def _record_loop_and_commit(feature_id: str, lock: dict, budget: Budget, trail: Trail, step: CycleStep) -> None:
    """一手を1つでも進めたか、loop だけの理由で止まった loop の終わりに、イベントを1件書いてコミットする。失敗しても結果は変えない。"""
    if not trail.acted and step.stop not in LOOP_ONLY_STOP_REASONS:
        return
    try:
        record_loop_stopped(feature_id, lock["cycle_id"], budget.started.isoformat(timespec="seconds"), trail.tasks,
                            list(trail.set_aside), budget.cost(feature_id), budget.as_record(), step.stop or None,
                            exit_code_of(step), step.wait_id or None)
    except Exception as exc:  # noqa: BLE001 記録の失敗で、loop の結果を変えない
        print(f"警告: loop のイベントを書けませんでした（{exc}）", file=sys.stderr)
        return
    stopped = _commit_ledger(_feature_target(feature_id), "loop")
    if stopped is not None:
        print(f"警告: loop のイベントをコミットできませんでした（{stopped.detail}）", file=sys.stderr)


def progress_dir() -> Path:
    """経過のログの置き場所。ステータスライン（.claude/statusline/progress.py の progress_dir）と同じ決め方（tests/test_loop.py が
    突き合わせる）。リポジトリの外（端末ごとの一時的なもの）。"""
    if os.environ.get("CLAUDE_PROGRESS_DIR"):
        return Path(os.environ["CLAUDE_PROGRESS_DIR"])
    if os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "claude-progress"
    return Path.home() / ".cache" / "claude-progress"


def _progress(feature_id: str, trail: Trail, what: str) -> None:
    """経過を1行足す（ステータスラインが読む [完了した Task の数/全体] の形）。書けなくても loop の結果は変えない。"""
    try:
        directory = progress_dir()
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / f"loop-{feature_id}.log").open("a", encoding="utf-8") as f:
            f.write(f"{now_iso()} [{trail.done}/{trail.total}] {what}\n")
    except OSError:
        pass


def _feature_target(feature_id: str) -> dict:
    """待ち・台帳のコミットの対象としての Feature（cycle の _open_wait・_commit_ledger が読む形）。"""
    return {"id": feature_id, "feature_id": feature_id}


def _bind_previous_budget(feature_id: str) -> tuple[str, CycleStep] | None:
    """前の loop が上限で開いた待ちに、この起動（新しい上限つき）を答えとして結び付け、コミットする（D3 (e)）。止まるときだけ返す。"""
    if not bind_answer("loop_budget", feature_id, f"loop:{feature_id}"):
        return None
    stopped = _commit_ledger(_feature_target(feature_id), "上限の待ちの答え")
    return (feature_id, stopped) if stopped is not None else None


def _run_tasks(feature_id: str, lock: dict, budget: Budget, trail: Trail) -> tuple[str, CycleStep]:
    """回せる Task が無くなるか、脇に置かない止まりが出るか、上限に達するまで、Task を選んで cycle を当てる。
    （1行の対象, 止まる理由）を返し、起きたことを trail に残す。上限は各 cycle の前に見る（cycle の途中では止めない）。"""
    for _ in range(MAX_PICKS):
        steps = task_steps(feature_task_ids(feature_id))
        p = pick(steps)
        trail.set_aside, trail.done, trail.total = p.set_aside, sum(1 for _, s in steps if s.action == "done"), len(steps)
        if p.stop and not p.task_id:
            return feature_id, _step_of(feature_id, p)
        if not p.stop:
            over = budget.problem(feature_id)
            if over:
                return feature_id, _open_wait(_feature_target(feature_id), _stop("loop_budget", over), _current_branch())
        print(f"loop: {p.task_id}", file=sys.stderr)
        # --retry は、段5a の不合格の後の打ち直しの Task だけ（メインが仕分けを済ませたもの。6d 順7b の B4）。
        # auto_retry：loop の打ち直しは「手で打った回し直し」（cycle_stopped の retry の印）に数えない
        retry = retriable_after_review(p.task_id)
        step, actions = run_cycle(argparse.Namespace(task_id=p.task_id, retry=retry, override=False, auto_retry=True), feature_id, lock)
        trail.tasks.append(p.task_id)
        trail.acted = trail.acted or bool(actions)
        _progress(feature_id, trail, f"{p.task_id} {step.stop or step.action}")
        if step.stop and step.stop not in SET_ASIDE:
            return p.task_id, step
    return feature_id, _stop("precondition", f"cycle を当てる回数の上限（{MAX_PICKS}）に達しました")
