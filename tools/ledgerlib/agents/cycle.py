"""ledger.py cycle：1 つの Task（段5〜6：テストを書く・実装）を、台帳の状態から冪等に回す。

流れ：載せ直し → run → validate →（ゲートが無ければ）マージ → 台帳のコミット。人・メインの判断が要る所では、標準入力を待たずに
終わり、終了コード（vocab.CYCLE_EXIT_CODES の区分）と1行を出す。次の一手の判定は domain/cycle.py（読むだけ）。

cycle は、承認・解消・受け入れ・計画の取り込み・範囲の変更を呼ばない。呼べる ledger.py のサブコマンドと git の操作は、下の一覧
だけで、_call_ledger・_call_git が一覧の外を拒む（tests/test_cycle.py が、一覧と実装の呼び出しを突き合わせる）。
"""
from __future__ import annotations

import argparse
import contextlib
import os
import re
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import yaml

from ledgerlib.domain.cycle import CycleStep, _stop, decide, gather_state
from ledgerlib.domain.cycle_lock import CYCLE_ID_ENV, acquire, lock_path, release
from ledgerlib.agents.notify import notify
from ledgerlib.domain.waits import bind_answer, unanswered_waits
from ledgerlib.gitops import _git_text
from ledgerlib.paths import REPO_ROOT
from ledgerlib.reporting.stage_events import record_cycle_stopped
from ledgerlib.store import entity_path, load_rules, load_yaml, now_iso
from ledgerlib.vocab import CYCLE_EXIT_CODES, CYCLE_STOP_REASONS

# cycle が呼んでよい ledger.py のサブコマンド（承認系・解消・受け入れ・取り込み・範囲の変更は入れない）
CYCLE_LEDGER_CALLS = ("run", "check-report", "validate", "wait-open", "run-test-code-review", "import-test-code-review")
# cycle が使ってよい git の操作（書くもの）と、読むだけの操作
CYCLE_GIT_CALLS = ("switch", "branch", "merge", "add", "commit")
CYCLE_GIT_READS = ("status", "diff", "branch")
# 主ブランチでコミットする、台帳の操作が書き換える置き場所（ほかに変更があれば、コミットせずに止まる）。
# docs/overview.html は台帳の各コマンドが作り直す生成物で、.gitignore の対象なので入れない（無視されるパスを git add に渡すと終了コード1で失敗する）
LEDGER_COMMIT_PATHS = ("ledger/", "docs/06_Testing/")
# 人の判断の番で止まるとき、cycle が開く待ちの種類（止まる理由のコード → 待ちの種類）。loop_budget は loop が Feature を対象に開く
WAIT_FOR_STOP = {"attempts_exhausted": "task_cancel", "loop_limit": "loop_limit", "loop_budget": "loop_budget"}
# 1回の cycle で進める一手の上限（同じ一手を繰り返して状態が変わらないときは、上限より前に止まる）
MAX_STEPS = 12
# 子の ledger.py を起動する入口を差し替える環境変数（テストで、偽の claude を差し込むドライバを通すためだけに使う）
LAUNCHER_ENV = "LEDGER_CYCLE_LAUNCHER"
# 直前に起動した子（run・validate）の出力の最後の1行。状態が変わらずに止まるときの理由に添える
_LAST_CHILD: dict[str, str] = {}
# 子の ledger.py に足す環境変数（自分の目印の ID。子の書き込みを、目印の守りで止めないため）
_CHILD_ENV: dict[str, str] = {}
# この cycle のログの置き場所（cmd_cycle が決める）
_LOG: dict[str, Path | None] = {}


class NotAllowed(RuntimeError):
    """cycle が呼んでよい一覧の外の操作。"""


def _ledger_prefix() -> list[str]:
    launcher = os.environ.get(LAUNCHER_ENV)
    if launcher:
        return [sys.executable, launcher, str(REPO_ROOT)]
    return [sys.executable, str(REPO_ROOT / "tools" / "ledger.py")]


def _log(label: str, result: subprocess.CompletedProcess) -> subprocess.CompletedProcess:
    """子の出力をログへ書く（標準出力には出さない）。ログを書けなくても、cycle の結果は変えない。"""
    path = _LOG.get("path")
    if path is not None:
        try:
            with path.open("a", encoding="utf-8") as f:
                f.write(f"===== {label}（終了コード {result.returncode}）=====\n{result.stdout or ''}{result.stderr or ''}\n")
        except OSError:
            pass
    return result


def _call_ledger(sub: str, *args: str) -> subprocess.CompletedProcess:
    if sub not in CYCLE_LEDGER_CALLS:
        raise NotAllowed(f"cycle は ledger.py {sub} を呼びません")
    return _log(f"ledger.py {sub} {' '.join(args)}", subprocess.run(
        [*_ledger_prefix(), sub, *args], cwd=REPO_ROOT, env={**os.environ, **_CHILD_ENV},
        capture_output=True, encoding="utf-8", errors="replace"))


def _call_git(op: str, *args: str) -> subprocess.CompletedProcess:
    if op not in CYCLE_GIT_CALLS:
        raise NotAllowed(f"cycle は git {op} を使いません")
    return _log(f"git {op} {' '.join(args)}", subprocess.run(
        ["git", op, *args], cwd=REPO_ROOT, capture_output=True, encoding="utf-8", errors="replace"))


def exit_code_of(step: CycleStep) -> int:
    if step.action:
        return CYCLE_EXIT_CODES["done"]
    return CYCLE_EXIT_CODES[CYCLE_STOP_REASONS[step.stop][1]]


def one_line(task_id: str, step: CycleStep) -> str:
    """標準出力の1行：<止まる理由のコード／done（完了）／next:<一手>（--dry-run）> <待ちのID か Task ID> <一言>。"""
    head = step.stop or ("done" if step.action == "done" else f"next:{step.action}")
    return f"{head} {step.wait_id or task_id} {step.detail}"


def _open_wait(task: dict, step: CycleStep, main: str) -> CycleStep:
    """人の判断の番で止まるとき、待ちを開いて台帳をコミットする。同じ種類の開いた待ちがあれば、それを使う。task は待ちの対象
    （id と feature_id を持つ辞書。loop は Feature 自身を渡す）。"""
    kind = WAIT_FOR_STOP[step.stop]
    existing = [w for w in unanswered_waits(task["id"]) if w["kind"] == kind]
    if existing:
        return replace(step, wait_id=existing[0]["id"])
    r = _call_ledger("wait-open", task["id"], "--kind", kind, "--note", step.detail[:200])
    if r.returncode != 0:
        print(f"警告: 待ちを開けませんでした（{_last_line(r)}）", file=sys.stderr)
        return step
    opened = [w for w in unanswered_waits(task["id"]) if w["kind"] == kind]
    stopped = _back_to(main) or _commit_ledger(task, "待ち")
    return stopped or replace(step, wait_id=opened[0]["id"] if opened else "")


def args_problem(args: argparse.Namespace) -> str | None:
    if args.override and not (args.by and args.reason):
        return "--override には --by（判断した人）と --reason（止め時を超えて続ける理由）が要ります"
    if (args.by or args.reason) and not args.override:
        return "--by・--reason は --override（止め時を超えて続ける判断）のときだけ使います"
    return None


def _last_line(result: subprocess.CompletedProcess) -> str:
    lines = [ln for ln in (result.stderr or result.stdout or "").splitlines() if ln.strip()]
    return lines[-1].strip() if lines else f"終了コード{result.returncode}"


def _current_branch() -> str:
    rc, out = _git_text("branch", "--show-current")
    return out.strip() if rc == 0 else ""


def _back_to(main: str) -> CycleStep | None:
    """主ブランチへ戻る（台帳の未コミットの変更は持ったまま）。戻れなければ止まる理由。"""
    if _current_branch() == main:
        return None
    r = _call_git("switch", main)
    return None if r.returncode == 0 else _stop("precondition", f"主ブランチ {main} へ戻れません（{_last_line(r)}）")


def _commit_ledger(task: dict, what: str) -> CycleStep | None:
    """主ブランチで、台帳の操作が書き換えた置き場所だけをコミットする。ほかに変更があれば、コミットせずに止まる。"""
    rc, out = _git_text("status", "--porcelain")
    if rc != 0:
        return _stop("precondition", "作業ツリーの状態を読めません（git status が失敗しました）")
    paths = [line[3:].strip().strip('"') for line in out.splitlines() if line.strip()]
    others = [p for p in paths if not p.startswith(LEDGER_COMMIT_PATHS)]
    if others:
        return _stop("precondition", f"台帳の外に未コミットの変更があります（{', '.join(others[:3])}）。コミットせずに止めました")
    if not paths:
        return None
    r = _call_git("add", "--", *[p.rstrip("/") for p in LEDGER_COMMIT_PATHS if (REPO_ROOT / p).exists()])
    if r.returncode != 0:
        return _stop("precondition", f"台帳の変更を載せられません（{_last_line(r)}）")
    r = _call_git("commit", "-m", f"{task.get('feature_id', '')}: {task['id']} の{what}の記録（cycle）")
    return None if r.returncode == 0 else _stop("precondition", f"台帳の記録をコミットできません（{_last_line(r)}）")


def merge_subject(task: dict) -> str:
    """マージの件名：Task ID の直後に、接点の契約の根拠（basis）に書かれた設計要素の ID。無ければ Task の題名だけ。"""
    ids: list[str] = []
    for item in task.get("interface_contract") or []:
        for found in re.findall(r"(?<![A-Za-z0-9-])[A-Z]{2,5}-\d{2,}", str(item.get("basis") or "")):
            if found not in ids:
                ids.append(found)
    title = task.get("title") or ""
    return f"{task['id']}{' ' + ' '.join(ids) if ids else ''}: {title}をマージ（cycle）"


def _advance(step: CycleStep, task_id: str, main: str) -> CycleStep | None:
    """一手を進める。進めた後に止まるときは、止まる理由を返す。"""
    branch = f"feature/{task_id}"
    task = load_yaml(entity_path("task", task_id))
    report = str(REPO_ROOT / "runs" / "reports" / f"{task_id}.yaml")
    if step.action == "reset_branch":
        r = _call_git("branch", "-f", branch, main)
        return None if r.returncode == 0 else _stop("precondition", f"{branch} を付け直せません（{_last_line(r)}）")
    if step.action == "run":
        # run は Task の枝へ移り、台帳の記録を作業ツリーに書いて終わる。枝の台帳は run の前のままなので、記録を作業ツリーに
        # 置いたまま、同じ枝の上で報告の形の検査と validate を行い、主ブランチへ戻ってからまとめてコミットする
        r = _call_ledger("run", task_id)
        _LAST_CHILD[task_id] = _last_line(r)
        after = load_yaml(entity_path("task", task_id))
        if after.get("status") == "verification" and _current_branch() == branch:
            shape = _call_ledger("check-report", report, "--kind", "report")
            if shape.returncode != 0:
                return (_back_to(main) or _commit_ledger(task, "実行")
                        or _stop("report_shape", f"完了報告の形の誤り：{_last_line(shape)}（{report}）"))
            r = _call_ledger("validate", task_id, report)
            _LAST_CHILD[task_id] = _last_line(r)
        return _back_to(main) or _commit_ledger(task, "実行と検証")
    if step.action == "merge":
        r = _call_git("merge", "--no-ff", "-m", merge_subject(task), branch)
        if r.returncode != 0:
            _call_git("merge", "--abort")
            return _stop("merge_conflict", f"{branch} のマージが衝突しました。マージを取り消しました（{_last_line(r)}）")
        return None
    if step.action == "sync_branch":
        # 主ブランチを枝へマージする（枝の台帳を主ブランチにそろえる。rebase はしない）。衝突したら取り消して主ブランチへ戻る
        r = _call_git("switch", branch)
        if r.returncode != 0:
            return _stop("precondition", f"{branch} へ移れません（{_last_line(r)}）")
        r = _call_git("merge", "--no-ff", "-m", f"{task.get('feature_id', '')}: {task_id} の枝に主ブランチを取り込む（cycle）", main)
        if r.returncode != 0:
            _call_git("merge", "--abort")
            return (_back_to(main)
                    or _stop("merge_conflict", f"主ブランチを {branch} へマージすると衝突しました。マージを取り消しました（{_last_line(r)}）"))
        return _back_to(main)
    if step.action == "test_code_review":
        # レビューは枝の上で（テストコードが作業ツリーにある）、取り込みは主ブランチで（台帳のコミットは主ブランチ）
        r = _call_git("switch", branch)
        if r.returncode != 0:
            return _stop("precondition", f"{branch} へ移れません（{_last_line(r)}）")
        started = now_iso()
        review = _call_ledger("run-test-code-review", task_id)
        _LAST_CHILD[task_id] = _last_line(review)
        cost = review_cost_since(REPO_ROOT / "runs" / "reports" / f"test-code-review-{task_id}-exec.yaml", started)
        if cost is not None:
            REVIEW_COSTS.append(cost)          # loop がループ全体の費用の上限に足す（6d 順7b の D13）
        back = _back_to(main)
        if back is not None:
            return back
        if review.returncode != 0:
            # 周回の上限などで始められない。続けるかは人の判断（--override は run-test-code-review を手で打つ）
            return _stop("gate_pending", f"テストコードの敵対レビューを起動できませんでした：{_last_line(review)}")
        reviewed = str(REPO_ROOT / "runs" / "reports" / f"test-code-review-{task_id}.yaml")
        imported = _call_ledger("import-test-code-review", reviewed)
        _LAST_CHILD[task_id] = _last_line(imported)
        if imported.returncode != 0:
            return _commit_ledger(task, "テストコードの敵対レビュー") or _stop(
                "gate_pending", f"テストコードの敵対レビューの報告を取り込めませんでした：{_last_line(imported)}（{reviewed}）")
        return _commit_ledger(task, "テストコードの敵対レビュー")
    return _stop("precondition", f"知らない一手 {step.action}")


def _finish(task_id: str, step: CycleStep, command: str = "cycle") -> int:
    """1行を出し、OS の通知を出して、終了コードを返す（--dry-run 以外の、どの終わり方もここを通る。loop も使う）。"""
    line = one_line(task_id, step)
    print(line)
    notify(f"{command} {task_id}：{'完了' if step.action == 'done' else step.stop}", line)
    return exit_code_of(step)


def _record_and_commit(task_id: str, feature_id: str, lock: dict, started: str, actions: list[str], step: CycleStep,
                       retried: bool = False) -> None:
    """一手を1つでも進めた cycle の終わりに、イベントを1件書いてコミットする。失敗しても cycle の結果は変えない。
    retried：--retry で回し直した（run まで進んだ）か。"""
    try:
        record_cycle_stopped(feature_id, task_id, lock["cycle_id"], started, actions, step.stop or None,
                             exit_code_of(step), step.wait_id or None, retry=retried)
    except Exception as exc:  # noqa: BLE001 記録の失敗で、cycle の結果を変えない
        print(f"警告: cycle のイベントを書けませんでした（{exc}）", file=sys.stderr)
        return
    stopped = _commit_ledger(load_yaml(entity_path("task", task_id)) or {"id": task_id}, "cycle")
    if stopped is not None:
        print(f"警告: cycle のイベントをコミットできませんでした（{stopped.detail}）", file=sys.stderr)


def cmd_cycle(args: argparse.Namespace) -> int:
    problem = args_problem(args)
    if problem:
        print(f"エラー: {problem}", file=sys.stderr)
        return CYCLE_EXIT_CODES["error"]
    if args.dry_run:                             # 読むだけ。目印は取らず、通知も出さない
        step = decide(gather_state(args.task_id), override_limit=args.override, retry=args.retry)
        print(one_line(args.task_id, step))
        return exit_code_of(step)
    if lock_path() is None:
        return _finish(args.task_id, _stop("precondition", "git の作業ツリーではないので、cycle の目印を置けません"))
    task_path = entity_path("task", args.task_id)
    feature_id = (load_yaml(task_path) or {}).get("feature_id", "") if task_path.exists() else ""
    lock, note = acquire(args.task_id, feature_id)
    if note:
        print(note, file=sys.stderr)
    if lock is None:
        return _finish(args.task_id, _stop("locked", note))
    try:
        with holding(lock):
            step, _actions = run_cycle(args, feature_id, lock)
    finally:                                     # 例外・Ctrl+C でも自分の目印を消す（強制終了では残り、次の cycle が pid で見分ける）
        release(lock)
    return _finish(args.task_id, step)


@contextlib.contextmanager
def holding(lock: dict):
    """この中で起動する子の ledger.py に、自分の目印の ID を渡す（目印の守りで、自分の子を止めない）。cycle と loop が使う。"""
    _CHILD_ENV[CYCLE_ID_ENV] = lock["cycle_id"]
    try:
        yield
    finally:
        _CHILD_ENV.pop(CYCLE_ID_ENV, None)


def run_cycle(args: argparse.Namespace, feature_id: str, lock: dict) -> tuple[CycleStep, list[str]]:
    """目印を持った状態（holding の中）で、1 Task（args.task_id）に一手の繰り返しを当て、（止まる理由か完了, 進めた一手）を返す
    （cmd_cycle と loop が使う。目印の取得・解放と、終わりの1行・通知は呼ぶ側）。一手を1つでも進めたら、イベントを1件書いてコミットする。"""
    _LOG["path"] = _start_log(args.task_id)
    actions: list[str] = []
    started = now_iso()
    try:
        step = _run_steps(args, actions)
        if actions:
            _record_and_commit(args.task_id, feature_id, lock, started, actions, step, retried(args, actions))
    finally:
        _LOG.pop("path", None)
    return step, actions


#  この process で cycle が起動した段5a のレビューの費用（ドル）。レビューの実行記録は Task ごとに上書きされ、台帳にも残らないので、
#  起動した直後に読んで、ここに足す。loop が、ループ全体の費用の上限に数える（6d 順7b の D13。上限は loop の開始からなので、process の中で足りる）
REVIEW_COSTS: list[float] = []


def review_cost_since(exec_record: Path, started: str) -> float | None:
    """レビューの実行記録の費用。記録が無い・読めない・started より前の記録（今回は実行しなかった）なら None。"""
    try:
        record = load_yaml(exec_record) if exec_record.exists() else None
    except (OSError, yaml.YAMLError):          # 読めない記録は数えない（限界：その分、上限に届くのが遅れる。文書に書く）
        return None
    if not isinstance(record, dict) or str(record.get("started_at") or "") < started:
        return None
    try:
        return float(record.get("total_cost_usd") or 0)
    except (TypeError, ValueError):
        return None


def retried(args: argparse.Namespace, actions: list[str]) -> bool:
    """この cycle を、回し直し（--retry）として記録するか。--retry は最初の run の1回だけに効く（_run_steps）ので、
    run まで進んだときだけ回し直しとする（載せ直し・マージだけで終わった cycle は数えない）。loop が打ち直した（auto_retry）ものは、
    手で打った回し直しに数えない。"""
    return bool(getattr(args, "retry", False)) and not getattr(args, "auto_retry", False) and "run" in actions


def _start_log(task_id: str) -> Path | None:
    """この cycle のログの置き場所（git の管理外）。作れなければ None（ログを書かずに続ける）。"""
    log_dir = REPO_ROOT / str((load_rules().get("cycle") or {}).get("log_dir") or "runs/cycle")
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    path = log_dir / f"{task_id}-{now_iso().replace(':', '').replace('-', '')[:15]}.log"
    print(f"ログ：{path}", file=sys.stderr)
    return path


def _run_steps(args: argparse.Namespace, actions: list[str]) -> CycleStep:
    """判定 → 一手 → 判定 … を、止まるか完了するまで繰り返す。進めた一手を actions に足す。"""
    main = _current_branch()
    previous = None
    retry = args.retry                           # --retry は、この cycle の最初の run の1回だけに効く（不合格のたびに回し直さない）
    step = CycleStep(stop="precondition", detail="一手の上限に達しました")
    for _ in range(MAX_STEPS):
        state = gather_state(args.task_id)
        step = decide(state, override_limit=args.override, retry=retry)
        if step.stop in WAIT_FOR_STOP and state.task is not None:
            return _open_wait(state.task, step, main)
        if step.stop or step.action == "done":
            break
        if step == previous:                     # 同じ一手で状態が変わらない（子が始めずに止まった等）
            step = _stop("precondition", f"{step.action} を進めても状態が変わりません（{_LAST_CHILD.get(args.task_id, '子の出力なし')}）")
            break
        print(f"{step.action}: {step.detail}", file=sys.stderr)
        actions.append(step.action)
        stopped = _advance(step, args.task_id, main)
        if step.action == "run":
            retry = False
            if args.override and state.limit_problems and stopped is None:
                # 止め時を越えて回した。cycle 自身の終了コードは 0 とは限らない（次の止まり）ので、ここで答えを結び付ける
                if bind_answer("loop_limit", args.task_id, f"cycle:{args.task_id}"):
                    stopped = _commit_ledger(state.task or {}, "止め時の答え")
        if stopped is not None:
            return stopped
        previous = step
    return step
