"""`ledger.py next`：Feature・結合テスト計画の、許される次の一手と、止める理由を表示する（読むだけで、台帳を書き換えない）。
判定は domain/next_move.py（進み具合の画面と同じ関数）。"""
from __future__ import annotations

import argparse
import json
import sys

from ledgerlib.domain.catalog import _board_state, _load_catalog
from ledgerlib.domain.fact_check import fact_check_lines
from ledgerlib.domain.feature import _is_integration
from ledgerlib.domain.integration import _integration_context, _integration_items
from ledgerlib.domain.next_move import NextMove, approval_needs, feature_next_move, integration_plan, it_next_move, it_summary
from ledgerlib.domain.repeat_fixes import repeat_fix_lines
from ledgerlib.domain.run_marker import _running_executions
from ledgerlib.reporting.brief import brief_kind_for_stop
from ledgerlib.reporting.gaps import gap_notice_lines
from ledgerlib.reporting.waits_view import attach_waits, print_waits, wait_mismatches
from ledgerlib.store import _all_entities, reading_once
from ledgerlib.vocab import STOP_REASONS, URGENCY


def _row(subject: str, title: str, move: NextMove, detail: str = "", needs: dict | None = None) -> dict:
    return {"id": subject, "title": title, "stage": move.stage, "kind": move.kind, "todo": move.todo, "cmd": move.cmd,
            "stop": move.stop, "stop_label": STOP_REASONS.get(move.stop, ""), "detail": detail,
            "moves": [{"command": m.command, "summary": m.summary} for m in move.moves],
            "needs": needs or {"title": "", "items": [], "collapsed": False}}


def _rows(catalog: dict, wanted: str | None) -> list[dict]:
    """全 Feature（急ぐ順）と、結合テスト計画の次の一手。承認の前に片付けること（needs）は、1件ずつ指定したときだけ付ける。
    IDを指定したときは、その1件だけを判定する（結合テストの一覧は重いので、結合テスト計画を指定したときだけ読む）。"""
    st = _board_state(catalog)
    tasks_all = _all_entities("task")
    running = {r["execution"].get("task_id") for r in _running_executions()}
    rows = []
    for f in st["in_scope"]:
        fid = f["feature_id"]
        if wanted and fid != wanted:
            continue
        tasks = sorted((t for t in tasks_all if t.get("feature_id") == fid), key=lambda t: t["id"])
        rows.append({**_row(fid, f["title"], feature_next_move(fid, st["entities"].get(fid), tasks, st, running)), "order": f["order"]})
    rows.sort(key=lambda r: (URGENCY.get(r["kind"], len(URGENCY)), r["order"]))
    if wanted and not _is_integration(wanted):
        return rows
    ctx = _integration_context()
    plan = integration_plan(ctx)
    if plan is not None and (not wanted or plan["feature_id"] == wanted):
        pid = plan["feature_id"]
        tasks = sorted((t for t in tasks_all if t.get("feature_id") == pid), key=lambda t: t["id"])
        it = it_next_move(it_summary(_integration_items(catalog), ctx), plan, tasks, running)
        rows.append({**_row(pid, plan.get("title") or "結合テスト計画", it.move, it.detail, it.needs), "order": len(rows)})
    return rows


def _print_row(row: dict, with_needs: bool) -> None:
    head = f"{row['id']}  [{row['stage']}] {row['kind']}"
    if row["stop"]:
        head += f"  止める理由：{row['stop_label']}（{row['stop']}）"
    print(head)
    if row["todo"]:
        print(f"  やること：{row['todo']}")
    if row["cmd"]:
        print(f"  コマンド：{row['cmd']}")
    brief_kind = brief_kind_for_stop(row["stop"])
    if brief_kind:
        print(f"  判断の材料：`ledger.py brief {row['id']}` の出力（確認してほしいこと・判断軸・軸が割れる点）を示す。推奨は出さない（承認系の停止）")
    if row["detail"]:
        print(f"  補足：{row['detail']}")
    if with_needs and row["needs"]["items"]:
        print(f"  {row['needs']['title']}：")
        for item in row["needs"]["items"]:
            print(f"    - {item}")
    if with_needs and row.get("fact_checks"):
        print("  仕分けの前の指摘の事実確認（反例の判定と根拠の頭。判定は材料で、仕分けは人が決める）：")
        for line in row["fact_checks"]:
            print(line)
    if with_needs and row.get("repeat_fixes"):
        print("  指摘の要素のうち、前の周までに直したもの（機械の集計。同じ直しの繰り返しの疑いを見る材料で、証拠ではない。変わった要素は攻撃されやすい）：")
        for line in row["repeat_fixes"]:
            print(line)


def cmd_next(args: argparse.Namespace) -> int:
    catalog = _load_catalog()
    if catalog is None:
        print("エラー: 機能一覧がありません。先に `ledger.py import-catalog` で取り込んでください", file=sys.stderr)
        return 1
    with reading_once():
        wanted = getattr(args, "target_id", None)
        rows = _rows(catalog, wanted)
        if wanted:
            if not rows:
                print(f"エラー: {wanted} は機能一覧の機能でも、結合テスト計画でもありません", file=sys.stderr)
                return 1
            row = rows[0]
            if not _is_integration(wanted):
                ent = _board_state(catalog)["entities"].get(wanted)
                tasks = sorted((t for t in _all_entities("task") if t.get("feature_id") == wanted), key=lambda t: t["id"])
                row["needs"] = approval_needs(wanted, ent, tasks, row["stage"])
                findings = [f for f in _all_entities("review_finding") if f.get("feature_id") == wanted]
                row["fact_checks"] = fact_check_lines([f for f in findings if f.get("status") == "open" and not f.get("triage")], indent="    ")
                row["repeat_fixes"] = repeat_fix_lines(ent, findings, indent="    ")
        orphans = attach_waits(rows)       # ledger/waits/ が無い古い台帳は、待ちが無いものとして読む
    for r in rows:
        r.pop("order", None)
    if getattr(args, "check_waits", False):
        mismatches = wait_mismatches(rows)
        for line in mismatches:
            print(line)
        print(f"待ちと止まりの食い違い：{len(mismatches)}件")
        return 1 if mismatches else 0
    if getattr(args, "json", False):
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    for line in gap_notice_lines():
        print(line)
    for r in rows:
        _print_row(r, with_needs=bool(wanted))
        print_waits(r)
    if orphans and not wanted:
        print("持ち主の機能が分からない待ち（設計の穴の TBD・DEC など）：")
        for w in orphans:
            print(f"  待ち {w['id']}  [{w['label']}] 対象 {w['target']}")
    return 0
