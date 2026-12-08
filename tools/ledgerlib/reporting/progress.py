"""進み具合の画面（docs/overview.html の「進み具合」タブ）に描くものを集める。台帳・機能一覧・git を読むだけで、書き込まない。
段・種類の判定、次にやることとコマンド、承認の前に片付けること、ループの回数とコスト、実行の警告、結合テスト計画の段と次の一手。
段・種類・次の一手の判定は domain/next_move.py（`ledger.py next` と同じ関数）。承認の前提などの判定は既存の関数を呼び、
画面のために書き直さない。ここは、その結果に、回数・コスト・文書へのリンクなど画面だけが使うものを足して集める。"""
from __future__ import annotations

import os
from pathlib import Path

from ledgerlib.domain.catalog import _approved_links, _board_state, _feature_progress
from ledgerlib.domain.catalog_links import feature_link_pairs, link_kinds
from ledgerlib.domain.integration import IT_RESULT_LABELS, _integration_context, _integration_items
from ledgerlib.domain.next_move import approval_needs, feature_next_move, integration_plan, it_next_move, it_summary
from ledgerlib.domain.review import ADVERSARY_REVIEW_POINT, FEATURE_REVIEW_POINT, QUALITY_REVIEW_POINT, review_round_limit
from ledgerlib.domain.run_marker import _RUNNING_STATE_LABELS, _running_executions
from ledgerlib.gitops import _current_head
from ledgerlib.paths import PROJECT_STATE_FILE, REPO_ROOT
from ledgerlib.reporting.cost import _execution_usd, _rework_counts
from ledgerlib.reporting.waits_view import labeled, labeled_bundle, orphan_rows, wait_rows, waits_by_owner
from ledgerlib.store import _all_entities, load_rules, load_yaml, now_iso
from ledgerlib.vocab import IT_STAGES, STAGES, URGENCY


def _cost_and_loops(feature: dict | None, tasks: list[dict], executions: list[dict]) -> tuple[dict, float]:
    """ループの回数とコスト。AI の点検の周回（imported_reports）・レビューの回数（review_rounds）は、記録を始める前に閉じた機能には
    記録が無い。記録を始めた時期は記録の種類ごとに違い、手順の版とも一致しないため、版の境目では決めない。
    閉じた機能で記録そのものが無いものは None（画面は「記録なし」）にし、0回と区別する。"""
    f = feature or {}
    mine = [e for e in executions if e.get("task_id") in {t["id"] for t in tasks}]
    rc = _rework_counts(f, tasks, mine)
    closed = f.get("status") == "closed"
    reports = f.get("imported_reports")
    rounds = f.get("review_rounds")
    loops = {**rc,
             "adversary": None if closed and not reports else sum(1 for r in reports or [] if r.get("command") == "import-adversary"),
             "review": None if closed and not rounds else int((rounds or {}).get(FEATURE_REVIEW_POINT, 0)),
             # 地点ごとの周回の数と上限（上限で止まる前に、あと何周かを見せる）。記録を始める前に閉じた機能は None
             "rounds": None if closed and not rounds else {point: int((rounds or {}).get(point, 0))
                                                         for point in (ADVERSARY_REVIEW_POINT, QUALITY_REVIEW_POINT, FEATURE_REVIEW_POINT)},
             "round_limit": review_round_limit(),
             # 金額の記録が無い実行（古い実行記録）。コストの合計に含まれないことを画面に添える
             "runs_without_cost": sum(1 for e in mine if not (e.get("model_usage") or e.get("total_cost_usd")))}
    return loops, sum(_execution_usd(e) for e in mine)


def _doc_link(label: str, path: Path) -> list[str] | None:
    """判断に使う文書へのリンク（docs/overview.html からの相対）。ファイルが無ければ出さない。"""
    if not path.is_file():
        return None
    return [label, os.path.relpath(path, REPO_ROOT / "docs").replace(os.sep, "/")]


def _feature_docs(feature_id: str, feature: dict | None, stage: str, closed: bool) -> list[list[str]]:
    """段に応じて、判断に使う文書（計画の承認：判断してほしいこと・単体テスト仕様書、人の最終承認・完了：提出物）。"""
    reports = REPO_ROOT / "runs" / "reports"
    docs: list[list[str] | None] = []
    if stage == "計画の承認":
        spec = ((feature or {}).get("unit_spec") or {}).get("path")
        docs += [_doc_link("判断してほしいこと（brief）", reports / f"brief-{feature_id}.md"),
                 _doc_link("単体テスト仕様書", REPO_ROOT / spec) if spec else None]
    if stage == "人の最終承認" or closed:
        docs.append(_doc_link("提出物", reports / f"feature-report-{feature_id}.md"))
    return [d for d in docs if d]


def _reduce_deps(deps: dict[str, list[str]]) -> dict[str, list[str]]:
    """他の依存先を経由して届く依存先を除く（A→B→Cがあれば、A→Cの線は引かない）。依存の判定には使わず、地図を読みやすくする
    ためだけに使う。選んだ機能の前後の強調も、省いた線の上で上流・下流をたどる。"""
    def reach(fid: str, seen: set[str]) -> set[str]:
        for d in deps.get(fid, []):
            if d not in seen:
                seen.add(d)
                reach(d, seen)
        return seen

    return {fid: [d for d in ds if not any(d in reach(o, set()) for o in ds if o != d)] for fid, ds in deps.items()}


def _add_waits(view: dict, waits: list[dict], stop_now: str) -> None:
    """記録された待ちを、その行の今の止める理由で判定して付ける（`next` と同じ関数）。待ちが無い行には項目を足さない
    （待ちの無い台帳では、画面のデータを変えない）。"""
    if not waits:
        return
    rows, bundles = wait_rows(waits, stop_now)
    view["waits"] = [labeled(r) for r in rows]
    view["wait_bundles"] = [labeled_bundle(b) for b in bundles]


def _it_progress(items: list[dict], ctx: dict, executions: list[dict], tasks_all: list[dict], running: set[str],
                 waits_of: dict[str | None, list[dict]]) -> dict:
    """結合テスト計画の段と次の一手と、件数の内訳。結合テストは機能と並行して進む（integration-test-authoring）。
    段は、計画が無い → 計画の改訂が要る → 計画の承認 → 実行 → 締め → 人の最終承認 → 完了 の順に当てはめる。"""
    s = it_summary(items, ctx)
    plan = integration_plan(ctx)
    tasks = sorted((t for t in tasks_all if plan and t.get("feature_id") == plan["feature_id"]), key=lambda t: t["id"])
    it = it_next_move(s, plan, tasks, running)
    view = {"id": "", "title": "結合テスト計画", "stage": it.move.stage, "kind": it.move.kind, "todo": it.move.todo,
            "detail": it.detail, "cmd": it.move.cmd, "needs": it.needs, "counts": s.counts, "total": s.total,
            "runnable": s.runnable, "to_write": len(s.ready_items) - s.runnable, "env_waits": s.env_waits,
            "wait_kinds": s.wait_kinds,
            "unimported_due": len(s.due), "unimported_later": s.unimported_later, "map_gaps": len(s.gaps),
            "loops": {}, "usd": 0.0, "plan_version": None, "status": None, "docs": []}
    if plan is None:
        return view
    pid, status = plan["feature_id"], plan.get("status")
    loops, usd = _cost_and_loops(plan, tasks, executions)
    spec = (plan.get("unit_spec") or {}).get("path")
    view.update(id=pid, title=plan.get("title") or "結合テスト計画", plan_version=plan.get("plan_version"), status=status,
                loops=loops, usd=usd,
                docs=[d for d in [_doc_link("結合テスト仕様書", REPO_ROOT / spec) if spec else None,
                                  _doc_link("提出物", REPO_ROOT / "runs" / "reports" / f"feature-report-{pid}.md")
                                  if status in ("human_review", "closed") else None] if d])
    _add_waits(view, waits_of.get(pid, []), it.move.stop)
    return view


def _progress_data(catalog: dict) -> dict:
    """進み具合のタブに描くものを集める（台帳・機能一覧・git を読むだけ）。描く側は、ここで集めたものだけを使う。"""
    st = _board_state(catalog)
    tasks_all = _all_entities("task")
    executions = _all_entities("execution")
    runs = _running_executions()
    running = {r["execution"].get("task_id") for r in runs}
    ctx = _integration_context()
    items = _integration_items(catalog)
    waits_of = waits_by_owner()       # ledger/waits/ が無い古い台帳は、待ちが無いものとして読む
    # 機能ごとの「完了を待っている結合テスト」：前提待ちの IT が待つ機能から数える。「この機能だけを待つもの」は、
    # 待っている機能がこれ1つで、環境・決定・テストリストの承認を待っていないもの（この機能が閉じれば着手できる）
    waits_on: dict[str, int] = {}
    waits_only: dict[str, int] = {}
    for i in items:
        if i["state"] != "wait":
            continue
        for fid in i["waiting_features"]:
            waits_on[fid] = waits_on.get(fid, 0) + 1
        p = i["parts"]
        if len(i["waiting_features"]) == 1 and not (p["spec"] or p["env"] or p["decisions"]):
            fid = i["waiting_features"][0]
            waits_only[fid] = waits_only.get(fid, 0) + 1
    # 機能ごとの、その機能に関わる結合テストの状態ごとの件数（地図の箱の帯。1件が使う機能のすべてに数える）
    its_of: dict[str, dict[str, int]] = {}
    for i in items:
        for fid in i["features"]:
            its_of.setdefault(fid, dict.fromkeys(IT_RESULT_LABELS, 0))[i["state"]] += 1
    dependents: dict[str, set[str]] = {}
    for fid, ds in st["deps"].items():
        for d in ds:
            dependents.setdefault(d, set()).add(fid)

    def downstream(fid: str) -> set[str]:
        seen: set[str] = set()
        stack = [fid]
        while stack:
            for x in dependents.get(stack.pop(), ()):
                if x not in seen:
                    seen.add(x)
                    stack.append(x)
        return seen

    features = []
    for f in st["in_scope"]:
        fid = f["feature_id"]
        ent = st["entities"].get(fid)
        tasks = sorted((t for t in tasks_all if t.get("feature_id") == fid), key=lambda t: t["id"])
        move = feature_next_move(fid, ent, tasks, st, running)
        stage, kind = move.stage, move.kind
        dev, ut = _feature_progress(fid, ent)
        loops, usd = _cost_and_loops(ent, tasks, executions)
        closed = st["closed"](fid)
        runs_of = {t["id"]: [e for e in executions if e.get("task_id") == t["id"]] for t in tasks}
        replans = (ent or {}).get("replan_history") or []
        # 経緯：止まっている Task の実行の回数と、計画の取り直し（次にやることの下に添える）
        history = [f"{t['id']} が不合格（実行 {len(runs_of[t['id']])} 回）" for t in tasks if t.get("status") == "failed"]
        if replans and not closed:
            history.append(f"計画の取り直し {len(replans)} 回目（理由 {replans[-1].get('reason_ref', '-')}）")
        view = {
            "id": fid, "title": f["title"], "order": f["order"], "deps": st["deps"].get(fid, []),
            "milestone": f.get("stage"),   # 機能一覧の節目（stages の id）。"stage" はサイクルの段の名前
            "effort_days": f.get("effort_days"),
            "status": (ent or {}).get("status", "draft"), "stage": stage, "kind": kind, "todo": move.todo, "cmd": move.cmd,
            "needs": approval_needs(fid, ent, tasks, stage) if not closed else {"title": "", "items": [], "collapsed": False},
            "pending_extends": bool(closed and not st["done"](fid)), "dev": dev, "ut": ut,
            "blocks_features": sorted(x for x in downstream(fid) if not st["closed"](x)),
            "blocks_its": 0 if closed else waits_on.get(fid, 0), "blocks_its_only": 0 if closed else waits_only.get(fid, 0),
            "its": its_of.get(fid, dict.fromkeys(IT_RESULT_LABELS, 0)),
            "tasks": [{"id": t["id"], "status": t.get("status"), "runs": len(runs_of[t["id"]])} for t in tasks],
            "loops": loops, "usd": usd, "history": history, "docs": _feature_docs(fid, ent, stage, closed),
        }
        _add_waits(view, waits_of.get(fid, []), move.stop)
        features.append(view)
    active = sorted((f for f in features if f["kind"] in URGENCY), key=lambda f: (URGENCY[f["kind"]], f["order"]))
    state = load_yaml(PROJECT_STATE_FILE) if PROJECT_STATE_FILE.exists() else {}
    owners: dict[str, list[str]] = {}
    for f in st["in_scope"]:
        for el in f.get("implements") or []:
            owners.setdefault(el, []).append(f["feature_id"])
    in_ids = {f["feature_id"] for f in st["in_scope"]}
    it_view = _it_progress(items, ctx, executions, tasks_all, running, waits_of)
    orphans = orphan_rows(waits_of, in_ids | ({it_view["id"]} if it_view["id"] else set()))
    data = {
        "stages": STAGES, "it_stages": IT_STAGES, "features": features,
        "it_states": {s: list(names) for s, names in IT_RESULT_LABELS.items()},   # 結合テストの状態の並びと表示名（帯の描画）
        # 地図の線：依存（間接的に言える線は省く）と、後から足す作業（土台を作る機能 → 足す機能。依存の判定には使わない）
        "edges": [[d, fid] for fid, ds in _reduce_deps({k: v for k, v in st["deps"].items() if k in in_ids}).items()
                  for d in ds if d in in_ids],
        "ext_edges": [[o, f["feature_id"], el] for f in st["in_scope"] for el in f.get("extends") or []
                      for o in owners.get(el, []) if o != f["feature_id"]],
        "next_feature": active[0]["id"] if active else None,
        "it": it_view,
        "running": [{"task": r["execution"].get("task_id"), "execution": r["execution"].get("execution_id"), "state": r["state"],
                     "label": _RUNNING_STATE_LABELS[r["state"]].format(task=r["execution"].get("task_id"))} for r in runs],
        "deferred": [{"id": f["feature_id"], "title": f["title"]} for f in st["deferred"]],
        # 束ねた機能（scope: bundled）：自分の機能の行を持たず、宿主の機能で一緒に閉じる（画面から消えないように並べる）
        "bundled": [{"id": f["feature_id"], "title": f["title"], "host": f["bundled_into"]}
                    for f in catalog["features"] if f["scope"] == "bundled"],
        "project": (state or {}).get("案件名") or "", "phase": (state or {}).get("現フェーズ") or "",
        "generated_at": now_iso(), "head": _current_head(),
    }
    if orphans:      # 持ち主の分からない待ち（工程全体の枠に出す）。無ければ項目を足さない
        data["orphan_waits"] = [labeled(r) for r in orphans]
    data.update(_milestones_and_links(catalog, st))
    return data


def _milestones_and_links(catalog: dict, st: dict) -> dict:
    """節目（機能一覧の stages）ごとの Feature と完了の数、Feature の組ごとの依存の線（承認した版の写しから）、その表示名。
    link_pairs は、写しが無い・版が違うとき None（線の一覧を使わない案件。空の一覧〈Feature をまたぐ線が無い〉と区別する）。"""
    in_scope = st["in_scope"]
    milestones = [{"id": s["id"], "name": s["name"], "goal": s["goal"], "check": s["check"],
                   "features": [f["feature_id"] for f in in_scope if f.get("stage") == s["id"]]}
                  for s in catalog.get("stages") or []]
    for m in milestones:
        m["done"] = sum(1 for fid in m["features"] if st["done"](fid))
    links = _approved_links(catalog)
    rules = load_rules()
    return {
        "milestones": milestones,
        "link_pairs": None if links is None else feature_link_pairs(catalog, links, st["deps"]),
        "link_labels": {"kinds": {k: p["label"] for k, p in link_kinds().items()},
                        "strengths": rules["feature_link_strength_labels"],
                        "relations": rules["feature_pair_relation_labels"]},
    }
