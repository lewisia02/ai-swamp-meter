"""cycle（1 Task の段5〜6 を回すコマンド）の、次の一手と止まる理由（層2。台帳と git を読むだけで、書き込まない）。

次の一手は、台帳の状態（Task の status・試行・ゲート・検証の Evidence）と git の状態（今の枝・作業ツリー・Task の枝の先頭と
主ブランチとの関係）だけから決める。cycle 自身の途中の状態は持たない（途中で止めて打ち直すと、同じ所から続く）。
集める（gather_state）と決める（decide）を分け、決める側は状態だけを受け取る。止まる理由のコードは vocab.CYCLE_STOP_REASONS。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ledgerlib.domain.feature import _counted_attempts, _is_retrofit, _is_unit_test_first_task, _pending_gates
from ledgerlib.domain.gates import _is_test_code_review_gate
from ledgerlib.domain.loop_limits import feature_limit_problems, stop_file_path
from ledgerlib.domain.review import TEST_CODE_REVIEW_POINT
from ledgerlib.gitops import _git_text, _is_ancestor, _run_branch_problem, _task_branch_exists
from ledgerlib.scope import _load_project_scope, _matches_any
from ledgerlib.store import _all_entities, entity_path, load_rules, load_yaml
from ledgerlib.vocab import _BLOCKING_SEVERITIES, CYCLE_STOP_REASONS

# 次の一手（止まらないときに cycle が行うこと）。run は、実行に続けて、同じ作業ツリーで報告の形の検査と validate まで行う。
# sync_branch は、主ブランチを Task の枝へマージする（テスト先行の Test Task の枝だけ。枝の台帳を主ブランチにそろえる。rebase はしない：6c の D6）。
# test_code_review は、段5a のテストコードの敵対レビューを枝の上で起動し、主ブランチで取り込む（仕分けと record-gate はメインのまま：6c の D5）
ACTIONS = ("reset_branch", "sync_branch", "run", "test_code_review", "merge", "done")


@dataclass(frozen=True)
class CycleState:
    task_id: str
    task: dict | None
    feature_status: str | None = None
    branch_problem: str | None = None          # 主ブランチで始められない理由（_run_branch_problem）
    dirty: bool = False                        # 作業ツリーに未コミットの変更がある
    stop_file: bool = False                    # 止める目印のファイルがある
    limit_problems: tuple[str, ...] = ()       # 止め時（loop_limits）に達した・確かめられない
    attempts: int = 0
    max_attempts: int | None = None
    branch_exists: bool = False
    branch_has_main_head: bool = True          # Task の枝が主ブランチの先頭を含む
    branch_own_commits: int = 0                # Task の枝にあって主ブランチに無いコミットの数（-1 は数えられない）
    branch_merged: bool = False                # Task の枝の先頭が主ブランチに含まれる
    validated_at_head: bool = False            # Task の枝の先頭に対する validate の Evidence がある
    pending_gates: tuple[str, ...] = ()
    test_side_ng: bool = False
    review_needed: bool = False                # 段5a のゲートが残り、Task の枝の先頭がまだレビューされていない（テスト先行の Test Task だけ）
    branch_own_in_scope: bool = False          # Task の枝の独自のコミットが変えたファイルが、すべて Task の allowed_scope の中
    review_findings: tuple[int, int] = (0, 0)  # 段5a の未解決の指摘の数（全部、うち致命的・重要）。止まるときの1行に出す
    notes: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class CycleStep:
    action: str = ""      # ACTIONS のどれか。止まるときは空
    stop: str = ""        # CYCLE_STOP_REASONS のコード。進むときは空
    detail: str = ""      # 人が読む1行
    wait_id: str = ""     # 止まったときに開いた（または既に開いていた）待ちの ID

    def __post_init__(self) -> None:
        assert bool(self.action) != bool(self.stop), "進む一手か止まる理由の、どちらか1つ"
        assert not self.action or self.action in ACTIONS, self.action
        assert not self.stop or self.stop in CYCLE_STOP_REASONS, self.stop


def _stop(code: str, detail: str = "") -> CycleStep:
    return CycleStep(stop=code, detail=detail or CYCLE_STOP_REASONS[code][0])


def decide(s: CycleState, *, override_limit: bool = False, retry: bool = False) -> CycleStep:
    """次の一手か、止まる理由。override_limit は人の --override（止め時を超えて続ける）、retry は人の --retry（不合格の Task を
    もう一度回す。失敗の仕分けをメインが済ませた後）。"""
    t = s.task
    if t is None:
        return _stop("precondition", f"{s.task_id} は台帳にありません")
    if s.stop_file:
        return _stop("stop_file")
    if s.branch_problem:
        return _stop("precondition", s.branch_problem)
    if s.dirty:
        return _stop("precondition", "作業ツリーに未コミットの変更があります（cycle は空の作業ツリーから始めます）")
    status = t.get("status")
    if status == "completed":
        if s.branch_exists and not s.branch_merged:
            return CycleStep(action="merge", detail=f"feature/{s.task_id} を主ブランチへマージする")
        return CycleStep(action="done", detail=f"{s.task_id} は完了し、主ブランチに入っています")
    if _is_retrofit(t):                     # 完了の後は回す作業が無いので、完了の判定の後に置く
        return _stop("retrofit_manual")
    if s.feature_status != "executing":
        return _stop("precondition", f"Feature が executing ではありません（{s.feature_status}）")
    if status == "blocked":
        return _stop("blocked_by_dependency")
    if status == "running":
        return _stop("precondition", "Task が実行中です（止まった実行なら `ledger.py recover` で戻してから）")
    if status == "verification":
        if not s.validated_at_head:
            # run の後の検証は、run と同じ一手の中で、台帳の記録を作業ツリーに置いたまま Task の枝の上で行う。主ブランチで
            # verification のまま検証されていないのは、その途中で止まったか、手で台帳をコミットしたとき（枝の台帳は run の前のまま）
            return _stop("precondition", f"{s.task_id} は run の後に検証されないまま止まっています。Task の枝で手で validate してください")
        if s.test_side_ng:
            return _stop("test_side_pending")
        if s.pending_gates and s.review_needed and _is_unit_test_first_task(t):
            if s.branch_exists and not s.branch_has_main_head:
                return _sync_or_stop(s)
            return CycleStep(action="test_code_review", detail=f"{s.task_id} のテストコードの敵対レビューを起動して取り込む")
        if s.pending_gates:
            total, blocking = s.review_findings
            found = f"（テストコードの敵対レビューの未解決の指摘 {total}件、うち致命的・重要 {blocking}件）" if total else ""
            return _stop("gate_pending", f"ゲートの項目が残っています：{', '.join(s.pending_gates)}{found}")
        return _stop("precondition", "検証は済んでいるのに completed になっていません（台帳を確かめてください）")
    if status not in ("ready", "failed"):
        return _stop("precondition", f"Task の状態 {status} は cycle で回せません")
    if status == "failed" and not retry:
        return _stop("task_failed")
    if s.max_attempts is not None and s.attempts >= s.max_attempts:
        return _stop("attempts_exhausted", f"試行の上限（{s.attempts}/{s.max_attempts}）に達しています")
    if s.limit_problems and not override_limit:
        return _stop("loop_limit", s.limit_problems[0])
    if s.branch_exists and not s.branch_has_main_head:
        if s.branch_own_commits < 0:
            return _stop("rebase_needed", f"feature/{s.task_id} の独自のコミットを数えられません（付け直しません）")
        if s.branch_own_commits:
            if _is_unit_test_first_task(t):
                return _sync_or_stop(s)
            return _stop("rebase_needed", f"feature/{s.task_id} に独自のコミットが {s.branch_own_commits} 件あります")
        return CycleStep(action="reset_branch", detail=f"feature/{s.task_id} を主ブランチの先頭に付け直す（独自のコミットは無い）")
    return CycleStep(action="run", detail=f"{s.task_id} を実行する")


def _sync_or_stop(s: CycleState) -> CycleStep:
    """テスト先行の Test Task の枝が主ブランチの先頭を含まないとき：独自のコミットが Task の範囲の中だけなら、主ブランチを枝へマージする。
    範囲の外を変えた（または確かめられない）枝は、人が見る（rebase_needed）。"""
    if s.branch_own_in_scope:
        return CycleStep(action="sync_branch", detail=f"主ブランチを feature/{s.task_id} へマージする（枝の台帳を主ブランチにそろえる）")
    return _stop("rebase_needed", f"feature/{s.task_id} の独自のコミットが、Task の allowed_scope の外のファイルを変えています（または確かめられません）")


def _same_own_work(revision: str | None, head: str | None, main: str) -> bool:
    """記録した版（revision）と Task の枝の先頭（head）が、同じ作業を指すか。同じコミットか、revision から head までに、
    主ブランチから来たもの以外の独自のコミット（マージを除く）が無いとき（sync_branch で主ブランチを取り込んだだけ）。
    git で確かめられないときは、同じと見なさない。"""
    if not revision or not head:
        return False
    if head.startswith(revision):
        return True
    if not _is_ancestor(revision, head):
        return False
    rc, out = _git_text("rev-list", "--no-merges", f"{revision}..{head}", f"^{main}")
    return rc == 0 and not out.strip()


def _validated_at_head(task_id: str, head: str | None, main: str = "HEAD") -> bool:
    if not head:
        return False
    for e in _all_entities("evidence"):
        if e.get("source") != "ledger.py validate":
            continue
        claim = str(e.get("related_checklist_id") or e.get("claim") or "")
        if claim.rsplit("-C", 1)[0] == task_id and _same_own_work(str(e.get("subject_revision") or "") or None, head, main):
            return True
    return False


def gather_state(task_id: str) -> CycleState:
    """今の台帳と git から、cycle の判定に使う状態を集める（読むだけ）。"""
    path = entity_path("task", task_id)
    if not path.exists():
        return CycleState(task_id=task_id, task=None)
    task = load_yaml(path)
    feature_id = task.get("feature_id") or ""
    fpath = entity_path("feature", feature_id)
    feature_status = load_yaml(fpath).get("status") if feature_id and fpath.exists() else None
    declared = str((_load_project_scope() or {}).get("integration_branch") or "") or None
    main = declared or "HEAD"
    rc, porcelain = _git_text("status", "--porcelain")
    stop = stop_file_path()
    branch = f"feature/{task_id}"
    exists = _task_branch_exists(task_id)
    has_main_head = merged = True
    own = 0
    head = None
    if exists:
        has_main_head = _is_ancestor(main, branch)
        merged = _is_ancestor(branch, main)
        rc_count, count = _git_text("rev-list", "--count", f"{main}..{branch}")
        own = int(count.strip()) if rc_count == 0 and count.strip().isdigit() else -1   # 数えられない（付け直さない側に倒す）
        rc_head, out = _git_text("rev-parse", "--verify", "--quiet", branch)
        head = out.strip() if rc_head == 0 else None
    side = task.get("test_side_check") or {}
    test_first = _is_unit_test_first_task(task)
    pending = tuple(_pending_gates(task))
    review_gates = {i["id"] for i in task.get("checklist") or [] if _is_test_code_review_gate(task, i)}
    reviewed = (task.get("test_code_review") or {}).get("reviewed_revision")
    review_needed = bool(test_first and set(pending) & review_gates and not _same_own_work(reviewed, head, main))
    in_scope = False
    if test_first and exists and own > 0:
        rc_diff, changed = _git_text("diff", "--name-only", f"{main}...{branch}")
        files = [f for f in changed.splitlines() if f.strip()]
        in_scope = rc_diff == 0 and bool(files) and all(_matches_any(f, task.get("allowed_scope") or []) for f in files)
    findings = [f for f in _all_entities("review_finding")
                if f.get("task_id") == task_id and f.get("review_point") == TEST_CODE_REVIEW_POINT and f.get("status") == "open"]
    return CycleState(
        task_id=task_id, task=task, feature_status=feature_status,
        branch_problem=_run_branch_problem(declared),
        dirty=rc != 0 or bool(porcelain.strip()),
        stop_file=bool(stop and stop.exists()),
        limit_problems=tuple(feature_limit_problems(feature_id)) if feature_id else ("Task に feature_id がありません",),
        attempts=_counted_attempts(task_id),
        max_attempts=load_rules().get("headless_execution", {}).get("max_attempts"),
        branch_exists=exists, branch_has_main_head=has_main_head, branch_own_commits=own, branch_merged=merged,
        validated_at_head=_validated_at_head(task_id, head, main),
        pending_gates=pending,
        test_side_ng=side.get("status") == "ng",
        review_needed=review_needed, branch_own_in_scope=in_scope,
        review_findings=(len(findings), sum(1 for f in findings if f.get("severity") in _BLOCKING_SEVERITIES)),
    )
