"""許される次の一手と、止める理由（層2。台帳の状態を読むだけで、書き込まない）。

Feature・結合テスト計画の状態から（段・種類・何をするか・コマンド・止める理由のコード）を返す。進み具合の画面（reporting/progress.py）と
`ledger.py next` が同じ判定を使う。承認の前提は既存の関数（計画の承認・人の最終承認・結合テストの状態）を呼び、ここで書き直さない。
"""
from __future__ import annotations

import argparse
import re
from dataclasses import dataclass, replace

from ledgerlib.domain.catalog import _uncovered_elements
from ledgerlib.domain.connection_map import _map_gaps
from ledgerlib.domain.decisions_link import DecisionsUnavailable
from ledgerlib.domain.fact_check import missing_fact_checks
from ledgerlib.domain.feature import (
    _PLANNABLE_STATUSES, _current_process_version, _feature_process_version, _is_integration, _is_legacy_retrofit, _is_manual, _pending_gates,
    _test_analysis_path,
)
from ledgerlib.domain.gates import _adversary_gate_problems, _is_test_code_review_gate, _open_blocking_quality_findings
from ledgerlib.domain.human_gate import _human_gate_problems
from ledgerlib.domain.integration import CLOSING_KINDS, _integration_closing_items, _it_missing
from ledgerlib.domain.mutant import _mutation_gate_problems
from ledgerlib.domain.plan_gate_check import _plan_gate_problems, _plan_spec_problem
from ledgerlib.domain.plan_import import _unimported_feature_its
from ledgerlib.domain.review import QUALITY_REVIEW_POINT, TEST_CODE_REVIEW_POINT
from ledgerlib.store import _all_entities
from ledgerlib.vocab import APPROVAL_STAGES

_UNFINISHED = ("blocked", "ready", "running", "verification", "failed")
_NO_ACCEPTS = argparse.Namespace()   # 何も受け入れない・確認しない場合の、承認の前提

# 計画の点検（_adversary_gate_problems）が返す文の先頭 → 次の一手の分岐。文の書き出しに頼っているため、
# 関数の文が変わると分岐が黙って外れる。tests/test_next_move.py が、この先頭が関数の文に残っていることを確かめる
ADVERSARY_PROBLEM_PREFIXES = {"stale": "今の計画", "untriaged": "仕分けの無い", "blocking": "未解決の"}


def cmd(*parts: str) -> str:
    return "python tools/ledger.py " + " ".join(parts)


def _ids(text: str, prefix: str = "RVF") -> list[str]:
    return re.findall(rf"{prefix}-\d+", text)


@dataclass(frozen=True)
class Move:
    command: str    # コマンドの雛形（<STK> などは人が埋める）。空なら、コマンドでは進まない（書類を作る・判断する）
    summary: str    # 何をするか


@dataclass(frozen=True)
class NextMove:
    stage: str      # vocab.STAGES または vocab.IT_STAGES の名前
    kind: str       # vocab.MOVE_KINDS
    todo: str       # 何をするか（人が読む1行）
    cmd: str        # コマンド（無ければ空）
    stop: str = ""  # 止める理由のコード（vocab.STOP_REASONS）。kind が blocked・decide のときだけ付く
    extra: tuple[Move, ...] = ()   # ほかに許される一手。画面に出す1つ目（todo・cmd）には含めない

    @property
    def moves(self) -> tuple[Move, ...]:
        """許される一手の一覧。1つ目は画面に出す一手（todo・cmd）、続きは extra。"""
        first = (Move(self.cmd, self.todo),) if self.todo or self.cmd else ()
        return first + tuple(m for m in self.extra if m not in first)


def _rework_move(stage: str) -> NextMove:
    """差し戻し（rework）の後の一手。rework は終端で、レビュー・承認へは進めない（run-review・human-gate が断る）。
    計画へ戻す（規則の正本は ledger_rules.yaml の feature_states.replan）。段は、戻る先の段の名前（新しい段は作らない）。"""
    return NextMove(stage, "command", "計画へ戻す（rework は終端。戻したあと plan-gate で再承認し、run-review で見直す）",
                    cmd("import-plan", "<計画>", "--reason-ref", "<DEC>"))


def _task_next_move(feature_id: str, feature: dict, tasks: list[dict], running: set[str]) -> NextMove:
    """executing の段と種類・何をするか・コマンド。Task の状態と、品質チェック・変異・レビューの記録から決める。"""
    open_tst = [t for t in tasks if t["id"].startswith("TST-") and t.get("status") in _UNFINISHED]
    open_dev = [t for t in tasks if t["id"].startswith("DEV-") and t.get("status") in _UNFINISHED]
    if open_tst or open_dev:
        stage = "テストを書く" if open_tst else "実装"
        mine = open_tst or open_dev
        run = [t["id"] for t in mine if t["id"] in running or t.get("status") == "running"]
        if run:
            return NextMove(stage, "running", f"{', '.join(run)} を AI が実行中", "")
        failed = [t["id"] for t in mine if t.get("status") == "failed"]
        if failed:
            return NextMove(stage, "blocked", f"{', '.join(failed)} が不合格。原因を確かめ、扱いを決める", cmd("show", failed[0]), "task_failed")
        verifying = next((t for t in mine if t.get("status") == "verification"), None)
        if verifying:
            pending = set(_pending_gates(verifying))
            items = [i for i in verifying.get("checklist", []) if i["id"] in pending]
            if any(_is_test_code_review_gate(verifying, i) for i in items):
                untriaged = [f for f in _all_entities("review_finding") if f.get("review_point") == TEST_CODE_REVIEW_POINT
                             and f.get("task_id") == verifying["id"] and f.get("status") == "open" and not f.get("triage")]
                unchecked = missing_fact_checks(untriaged)
                if unchecked:
                    return NextMove(stage, "command", f"{verifying['id']} のテストコードの指摘 {len(unchecked)} 件の事実を、仕分けの前に AI に確かめさせる"
                                    f"（{', '.join(unchecked)}）", cmd("run-fact-check", feature_id))
                if untriaged:
                    return NextMove(stage, "decide", f"{verifying['id']} のテストコードの指摘 {len(untriaged)} 件を仕分ける（{', '.join(sorted(f['id'] for f in untriaged))}）",
                                    cmd("triage-adversary", "<RVF>", "--action", "…", "--reason", "…"), "plan_findings_untriaged")
                return NextMove(stage, "command", f"{verifying['id']} のテストコードを AI にレビューさせる", cmd("run-test-code-review", verifying["id"]))
            return NextMove(stage, "command", f"{verifying['id']} のゲートの項目を記録する（{', '.join(sorted(pending))}）", cmd("record-gate", verifying["id"], "…"))
        ready = [t["id"] for t in mine if t.get("status") == "ready"]
        if ready:
            return NextMove(stage, "command", f"次の Task {ready[0]} を流す", cmd("run", ready[0]))
        return NextMove(stage, "idle", "依存する Task の完了を待つ", "")
    # Task がすべて終わった後：品質の確認（品質チェック・変異の待ち行列）→ レビュー
    quality = _open_blocking_quality_findings(feature_id)
    if quality:
        return NextMove("品質の確認", "decide", f"品質チェックの重要な指摘 {len(quality)} 件を直すか決める（{', '.join(quality)}）", "", "quality_findings_open")
    if not int((feature.get("review_rounds") or {}).get(QUALITY_REVIEW_POINT, 0)):
        return NextMove("品質の確認", "command", "実装後の品質チェックを流す", cmd("run-quality-check", feature_id))
    mutation, _ = _mutation_gate_problems(feature_id, set())
    if mutation:
        return NextMove("品質の確認", "command", "変異の待ち行列を流す", cmd("apply-mutants", feature_id))
    return NextMove("レビュー", "command", "Feature のレビューを流す", cmd("run-review", feature_id))


def _task_moves(tasks: list[dict], executing: bool) -> list[Move]:
    """Task の状態で許される一手（run・validate・cancel が受け付ける状態は、各コマンドの前提の検査と同じ）。
    run は ready・failed（Feature が executing のとき）、validate は verification・failed、cancel は blocked・ready・failed。"""
    def first(*statuses: str):
        return next((t["id"] for t in tasks if t.get("status") in statuses), None)

    moves = []
    if executing and (tid := first("failed")):
        moves.append(Move(cmd("run", tid), f"{tid} を再実行する"))
    if tid := first("verification", "failed"):
        moves.append(Move(cmd("validate", tid, "<報告>"), f"{tid} の完了報告を検証する"))
    if tid := first("blocked", "ready", "failed"):
        moves.append(Move(cmd("cancel", tid, "--by", "<STK>", "--reason", "…"), f"{tid} を中止する（人が明言した場合だけ）"))
    return moves


def _open_finding_ids(feature_id: str) -> list[str]:
    return sorted(f["id"] for f in _all_entities("review_finding") if f.get("feature_id") == feature_id and f.get("status") == "open")


def _feature_extra_moves(feature_id: str, feature: dict | None, tasks: list[dict]) -> tuple[Move, ...]:
    """画面に出す一手のほかに、今の状態で許される一手。"""
    status = (feature or {}).get("status", "draft")
    moves = _task_moves(tasks, executing=status == "executing")
    if status in _PLANNABLE_STATUSES and not any(t["id"].startswith("TST-") for t in tasks):
        moves.append(Move(cmd("import-plan", "<計画>"), "計画役の出力を取り込む"))
    if status not in ("draft", "ready"):
        moves.append(Move(cmd("import-plan", "<計画>", "--reason-ref", "<DEC>"), "計画を取り直す（理由の決定・未決事項を添える）"))
    if open_ids := _open_finding_ids(feature_id):
        moves.append(Move(cmd("resolve-finding", open_ids[0], "--resolution", "…"), f"指摘 {len(open_ids)} 件のうち、解消したものを記録する"))
    if status == "closed" and _feature_process_version(feature or {}) < _current_process_version():
        moves.append(Move(cmd("legacy", feature_id, "--accept", "--by", "<STK>", "--reason", "…"), "旧い手順で閉じたことの扱いを決める"))
    return tuple(moves)


def feature_next_move(feature_id: str, feature: dict | None, tasks: list[dict], st: dict, running: set[str]) -> NextMove:
    """画面に出す一手（_feature_primary_move）と、ほかに許される一手（extra）。"""
    move = _feature_primary_move(feature_id, feature, tasks, st, running)
    return replace(move, extra=_feature_extra_moves(feature_id, feature, tasks))


def _feature_primary_move(feature_id: str, feature: dict | None, tasks: list[dict], st: dict, running: set[str]) -> NextMove:
    """完了 → 着手 → 計画づくり → 計画の点検 → 計画の承認 → 人の最終承認 → Task の段、の順に当てはめる。"""
    status = (feature or {}).get("status", "draft")
    if st["closed"](feature_id):
        return NextMove("完了", "done", "", "")
    if status == "closed":
        # 閉じたが、依存の判定上は完了でない（担当の設計要素がそろっていない）。後続の機能は着手できない。ボードの※と同じ2つの場合
        missing = _uncovered_elements(feature_id, feature)
        if "design_elements" not in (feature or {}):
            return NextMove("完了", "decide", f"実装した設計要素の記録が無い（機能一覧の導入前に閉じた）。実装済みの要素を確かめて記録する（担当：{', '.join(missing)}）",
                            cmd("record-elements", feature_id, "--elements", ",".join(missing), "--by", "<STK>", "--reason", "…"), "design_elements_unrecorded")
        return NextMove("完了", "decide", f"担当の設計要素 {', '.join(missing)} が未実装のまま閉じた（範囲を絞った）。計画に含めて実装するか決める", "", "design_elements_uncovered")
    if status == "draft":
        if feature_id in st["startable"]:
            return NextMove("着手", "startable", "着手を決める", cmd("start", feature_id, "--by", "<STK>"))
        return NextMove("着手", "idle", "依存先の完了を待つ", "")
    if status == "ready" or (status == "planning" and not tasks):
        return NextMove("計画づくり", "command", "開発計画を作る（dev-planner）", cmd("run-plan", feature_id, "--role", "dev"))
    if status == "planning" and not any(t["id"].startswith("TST-") for t in tasks):
        if _is_legacy_retrofit(feature or {}):   # 後付けの検証は test_mode: retrofit の Task を手で計画する（coding-authoring の stale-and-versions.md）
            return NextMove("計画づくり", "command", "テスト計画を作る（test-decomposition-auditor → test-planner。後付けの検証）", "")
        if not _test_analysis_path(feature_id).exists():
            return NextMove("計画づくり", "command", "テスト計画の独立分析を作る（test-decomposition-auditor）", cmd("run-test-analysis", feature_id))
        return NextMove("計画づくり", "command", "テスト計画を作る（test-planner）", cmd("run-plan", feature_id, "--role", "test"))
    if status == "planning":
        problems = _adversary_gate_problems(feature_id, feature, set())
        if any(p.startswith(ADVERSARY_PROBLEM_PREFIXES["stale"]) for p in problems):
            return NextMove("計画の点検（AI）", "command", f"計画（版{feature.get('plan_version')}）を AI に点検させる",
                            cmd("run-adversary", feature_id, "--since"))
        untriaged = next((p for p in problems if p.startswith(ADVERSARY_PROBLEM_PREFIXES["untriaged"])), None)
        if untriaged:
            ids = _ids(untriaged)
            unchecked = missing_fact_checks([f for f in _all_entities("review_finding") if f.get("id") in set(ids)])
            if unchecked:
                return NextMove("計画の点検（AI）", "command", f"仕分けの前に、指摘 {len(unchecked)} 件の事実を AI に確かめさせる（{', '.join(unchecked)}）",
                                cmd("run-fact-check", feature_id))
            return NextMove("計画の点検（AI）", "decide", f"AI の点検の指摘 {len(ids)} 件を仕分ける（{', '.join(ids)}）",
                            cmd("triage-adversary", "<RVF>", "--action", "…", "--reason", "…"), "plan_findings_untriaged")
        blocking = next((p for p in problems if p.startswith(ADVERSARY_PROBLEM_PREFIXES["blocking"])), None)
        if blocking:
            ids = _ids(blocking.split("。")[0])
            return NextMove("計画の承認", "decide", f"重要な指摘 {len(ids)} 件を、直すか受け入れるか決める（{', '.join(ids)}）", "", "plan_findings_blocking")
        return NextMove("計画の承認", "decide", f"計画（版{feature.get('plan_version')}）を読んで承認する",
                        cmd("plan-gate", feature_id, "--approve", "--by", "<STK>"), "plan_approval")
    if status == "human_review":
        return NextMove("人の最終承認", "decide", "提出物を読んで、承認か差し戻しを決める", cmd("human-gate", feature_id, "--approve", "--by", "<STK>"), "final_approval")
    if status == "rework":
        return _rework_move("計画づくり")
    return _task_next_move(feature_id, feature or {}, tasks, running)


def plan_gate_needs(feature_id: str, feature: dict | None) -> list[str]:
    """plan-gate が止める理由。意思決定管理表が無い・読めないときは、plan-gate と同じく止める理由として出す
    （画面の生成は止めない。import-plan の決定の実在の検査と同じ扱い）。"""
    try:
        return _plan_gate_problems(feature_id, feature, _NO_ACCEPTS, _plan_spec_problem(feature_id, feature))[0]
    except DecisionsUnavailable as exc:
        return [str(exc)]


def human_gate_needs(feature_id: str, feature: dict | None) -> list[str]:
    """human-gate が止める理由。意思決定管理表の扱いは plan_gate_needs と同じ。"""
    try:
        return _human_gate_problems(feature_id, feature, _NO_ACCEPTS)[0]
    except DecisionsUnavailable as exc:
        return [str(exc)]


def approval_needs(feature_id: str, feature: dict | None, tasks: list[dict], stage: str) -> dict:
    """承認の前に片付けること。計画の段は plan-gate の前提、実装の段以降は human-gate の前提（どちらも既存の関数）。
    承認の段より前は collapsed（件数の1行にたたむ）。"""
    status = (feature or {}).get("status")
    if status == "planning" and tasks:
        problems = plan_gate_needs(feature_id, feature)
        title = "計画の承認の前に片付けること"
    elif status in ("executing", "human_review"):
        problems = human_gate_needs(feature_id, feature)
        title = "人の最終承認の前に片付けること"
    else:
        return {"title": "", "items": [], "collapsed": False}
    return {"title": title, "items": problems, "collapsed": stage not in APPROVAL_STAGES}


# ---- 結合テスト計画 ----

@dataclass(frozen=True)
class ItSummary:
    """結合テスト計画の件数の内訳。次の一手の判定（it_next_move）と、画面の件数の表示が同じ数を使う。"""
    counts: dict
    total: int
    ready_items: list
    runnable: int           # 着手できる（ready）＝実行できる＋テストを書く
    env_waits: dict
    wait_kinds: dict        # 前提待ちの内訳（1件が複数を待つことがあるので、合計は前提待ちの件数を超えることがある）
    due: list               # 閉じた機能から引き継いだ、まだ取り込んでいない観点
    unimported_later: int   # まだ閉じていない機能の観点（引き継ぎ予定）
    gaps: list              # テストが無い連携のつなぎ目
    manual_open: list       # 手で確かめるもので、着手できる・確かめ直しが要るもの（record-check の対象）
    auto_open: list         # テストコードで確かめるもので、着手できる・再実行が要るもの（rerun-integration の対象）
    failed_ids: list        # 失敗したもの（record-failure の対象）
    passed_ids: list        # 合格しているもの（record-sensitivity の対象。合格の後に製品コードが変わったものを含む）
    manual_recheck: list    # 手で確かめるもので、合格・失敗が記録済みのもの（前提が揃っていれば、record-check で記録し直せる）


def it_summary(items: list[dict], ctx: dict) -> ItSummary:
    counts = {s: sum(i["state"] == s for i in items) for s in ("pass", "rerun", "ready", "fail", "wait")}
    ready_items = [i for i in items if i["state"] == "ready"]
    runnable = sum(not _it_missing(i) for i in ready_items)
    env_waits: dict[str, int] = {}
    for i in items:
        if i["state"] == "wait":
            for env_id in i["wait_ids"]["env"]:      # 用意されていない環境（判定は domain/integration.py の1か所）
                env_waits[env_id] = env_waits.get(env_id, 0) + 1
    # 引き継いだ観点の取り込みは、機能が閉じるたびに行う（coding-authoring の Step 4 の準備）。まだ閉じていない機能の観点は
    # 「引き継ぎ予定」として件数だけ出す（改訂を求めると、失敗している結合テストより先に改訂が出てしまう）
    unimported = _unimported_feature_its()
    due = [tc for tc in unimported
           if (ctx["features"].get(ctx["fu_feature"].get(tc.get("functional_unit_id"))) or {}).get("status") == "closed"]
    wait_kinds = {k: sum(1 for i in items if i["state"] == "wait" and i["parts"][k]) for k in ("elements", "env", "decisions", "spec")}
    open_items = [i for i in items if i["state"] in ("ready", "rerun")]
    return ItSummary(counts, len(items), ready_items, runnable, env_waits, wait_kinds, due, len(unimported) - len(due), _map_gaps(),
                     manual_open=[i["tc"]["id"] for i in open_items if _is_manual(i["tc"])],
                     auto_open=[i["tc"]["id"] for i in open_items if not _is_manual(i["tc"])],
                     failed_ids=[i["tc"]["id"] for i in items if i["state"] == "fail"],
                     passed_ids=[i["tc"]["id"] for i in items if i["state"] in ("pass", "rerun")],
                     manual_recheck=[i["tc"]["id"] for i in items if i["state"] in ("pass", "fail") and _is_manual(i["tc"])])


def integration_plan(ctx: dict) -> dict | None:
    """結合テスト計画の Feature（INT-*）。無ければ None。"""
    return next((e for e in ctx["features"].values() if _is_integration(e.get("feature_id"))), None)


@dataclass(frozen=True)
class ItMove:
    move: NextMove
    detail: str     # 次の一手の補足（無ければ空）
    needs: dict     # 承認・締めの前に片付けること


def _no_needs() -> dict:
    return {"title": "", "items": [], "collapsed": False}


def it_next_move(s: ItSummary, plan: dict | None, tasks: list[dict], running: set[str]) -> ItMove:
    """画面に出す一手（_it_primary_move）と、ほかに許される一手（extra）。"""
    result = _it_primary_move(s, plan, tasks, running)
    if plan is None:
        return result
    status, moves = plan.get("status"), []
    if status == "executing":
        moves += _task_moves(tasks, executing=True)
        if s.manual_open:
            moves.append(Move(cmd("record-check", s.manual_open[0], "--result", "passed", "--by", "<STK>"), f"手で確かめる {len(s.manual_open)} 件の結果を記録する"))
        elif s.manual_recheck:
            moves.append(Move(cmd("record-check", s.manual_recheck[0], "--result", "passed", "--by", "<STK>"), f"記録済みの手で確かめる {len(s.manual_recheck)} 件を、確かめ直して記録し直す"))
        if s.auto_open:
            moves.append(Move(cmd("rerun-integration"), f"テストコードで確かめる {len(s.auto_open)} 件を流す"))
        if s.failed_ids:
            moves.append(Move(cmd("record-failure", s.failed_ids[0], "--class", "…", "--note", "…", "--by", "<STK>"), f"失敗 {len(s.failed_ids)} 件の分類と戻し先を記録する"))
        if s.passed_ids:
            moves.append(Move(cmd("record-sensitivity", s.passed_ids[0], "--how", "…", "--by", "<STK>"), "合格したものの感度確認を記録する"))
    if status not in (None, "draft", "ready"):
        moves.append(Move(cmd("import-plan", "<計画>", "--reason-ref", "<FUNC>"), "結合テスト計画を取り直す・改訂する"))
    if open_ids := _open_finding_ids(plan["feature_id"]):
        moves.append(Move(cmd("resolve-finding", open_ids[0], "--resolution", "…"), f"指摘 {len(open_ids)} 件のうち、解消したものを記録する"))
    return replace(result, move=replace(result.move, extra=tuple(moves)))


def _it_primary_move(s: ItSummary, plan: dict | None, tasks: list[dict], running: set[str]) -> ItMove:
    """結合テスト計画の段と次の一手。結合テストは機能と並行して進む（integration-test-authoring）。
    段は、計画が無い → 計画の改訂が要る → 計画の承認 → 実行 → 締め → 人の最終承認 → 完了 の順に当てはめる。"""
    counts, ready_items, runnable, env_waits, due, gaps = s.counts, s.ready_items, s.runnable, s.env_waits, s.due, s.gaps
    base = ItMove(NextMove("計画が無い", "command", "結合テスト計画を作る", ""),
                  "integration-test-authoring の A1〜A4（連携の地図 → 分析 → 計画 → 承認）", _no_needs())
    if plan is None:
        return base
    pid, status = plan["feature_id"], plan.get("status")
    failed_tasks = [t["id"] for t in tasks if t.get("status") == "failed"]
    stopped = status == "executing" and (counts["fail"] or failed_tasks)
    revise = None
    if due or gaps:
        what = "・".join(([f"閉じた機能から引き継いだ観点 {len(due)} 件"] if due else [])
                        + ([f"テストが無いつなぎ目 {len(gaps)} 件"] if gaps else []))
        revise = ItMove(NextMove("計画の改訂が要る", "command", f"結合テスト計画を改訂する（{what}を取り込む）",
                                 cmd("import-plan", "<計画>", "--reason-ref", "<FUNC>")),
                        "integration-test-authoring の A3", _no_needs())
    if revise and not stopped:
        return revise    # 失敗があるときは、失敗を先に出し、改訂は「その後」に添える
    if status == "rework":
        return ItMove(_rework_move("計画の改訂が要る"), "integration-test-authoring の E（締めのレビューで差し戻されたとき）", _no_needs())
    if status == "planning":
        return ItMove(NextMove("計画の承認", "decide", f"結合テスト仕様書（版{plan.get('plan_version')}）を読んで承認する",
                               cmd("plan-gate", pid, "--approve", "--by", "<STK>"), "plan_approval"), "",
                      {"title": "計画の承認の前に片付けること", "items": plan_gate_needs(pid, plan), "collapsed": False})
    if status == "executing":
        closing = _integration_closing_items(pid)
        # IT ごとの項目は件数が多いので、種類ごとの件数にまとめる。取り込んでいない観点は、閉じた機能の分を添える
        # （締めの判定は進行中の機能の観点も数えるが、取り込むのは機能が閉じたとき。2つの件数を別々に出すと紛らわしい）
        per_kind = {k: sum(1 for kind, _ in closing if kind == k) for k in CLOSING_KINDS}
        needs = {"title": "締める前に片付けること", "collapsed": True, "items": [
            f"{CLOSING_KINDS[k]} {n} 件" + (f"（うち閉じた機能から {len(due)} 件。残りは機能が閉じたときに取り込む）"
                                          if k == "unimported" else "")
            for k, n in per_kind.items() if n]}
        running_tasks = [t["id"] for t in tasks if t["id"] in running or t.get("status") == "running"]
        if not closing:
            needs["collapsed"] = False
            return ItMove(NextMove("締め", "decide", "全件が今のコードで合格。結合テスト工程で締める", "", "it_closing"),
                          "/05-integration-test（品質チェック → レビュー → 振り返り → 提出物 → human-gate）", needs)
        if running_tasks:
            return ItMove(NextMove("実行", "running", f"{', '.join(running_tasks)} を AI が実行中", ""), "", needs)
        if stopped:
            what = "・".join(([f"失敗した結合テスト {counts['fail']} 件"] if counts["fail"] else [])
                            + ([f"不合格の Task {', '.join(failed_tasks)}"] if failed_tasks else []))
            return ItMove(NextMove("実行", "blocked", f"{what}の原因を確かめ、戻し先を決める・直す", cmd("it-board"), "it_failed"),
                          f"その後：{revise.move.todo}" if revise else "", needs)
        if counts["rerun"]:
            return ItMove(NextMove("実行", "command", f"再実行が必要な {counts['rerun']} 件を流す", cmd("rerun-integration")),
                          "合格の後に製品コードが変わった・変わっていないと確かめられないもの（理由は it-board。"
                          "手で確かめるものは record-check）", needs)
        if ready_items:
            todo = "・".join(([f"実行できる {runnable} 件を流す"] if runnable else [])
                            + ([f"テストを書く {len(ready_items) - runnable} 件"] if len(ready_items) > runnable else []))
            return ItMove(NextMove("実行", "command", todo, cmd("it-board")), "", needs)
        if env_waits:
            return ItMove(NextMove("実行", "decide", f"環境 {len(env_waits)} 件をいつ用意するか決める（{sum(env_waits.values())} 件が環境待ち）", "", "it_env_schedule"),
                          "環境の用意は Task にならない。メインのセッションが用意する（A5）", needs)
        return ItMove(NextMove("実行", "idle", "前提（機能の実装・決定）がそろうのを待つ", ""), "", needs)
    if status == "human_review":
        return ItMove(NextMove("人の最終承認", "decide", "提出物を読んで、承認か差し戻しを決める", cmd("human-gate", pid, "--approve", "--by", "<STK>"), "final_approval"), "",
                      {"title": "人の最終承認の前に片付けること", "items": human_gate_needs(pid, plan), "collapsed": False})
    if status == "closed":
        return ItMove(NextMove("完了", "done", "", ""), "", _no_needs())
    return ItMove(NextMove("計画が無い", "command", "結合テスト計画を作る（取り込んで承認する）", ""), "", _no_needs())
