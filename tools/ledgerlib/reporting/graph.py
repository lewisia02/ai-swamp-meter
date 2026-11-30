"""機能一覧と結合テストのページ（docs/overview.html）に描くものを集める（台帳・機能一覧・連携の地図・git を読み、
結合テストのタブの「新たに着手できるようになった」の記録を書く）。描くのは render/ の graph・progress・it_tab。
判定は domain/ の関数を呼び、描く側（JS）は判定しない（ここで集めた値を描くだけ）。"""
from __future__ import annotations

from ledgerlib.domain.connection_map import _load_map, _map_gaps
from ledgerlib.domain.feature import _is_integration, _is_manual
from ledgerlib.domain.integration import (
    CLOSING_KINDS, IT_RESULT_LABELS, IT_RUN_CONDITIONS, IT_STATE_LABELS, _integration_closing_items, _integration_items, _it_code_written, _it_missing,
    _it_new_ids, _it_unlock_ranking,
)
from ledgerlib.domain.next_move import cmd as _cmd
from ledgerlib.domain.plan_import import _unimported_feature_its
from ledgerlib.gitops import _current_head
from ledgerlib.reporting.progress import _progress_data
from ledgerlib.reporting.render.graph import _render_graph_html
from ledgerlib.store import _all_entities, now_iso
from ledgerlib.text import _cell
from ledgerlib.vocab import _FAILURE_CLASSES, INTEGRATION_KIND_LABELS, VERIFICATION_METHOD_LABELS


SCENARIO = "業務シナリオ"
NO_FEATURE_ROW = "（共通部品だけ）"


def _it_category(tc: dict) -> str:
    """見取り図の列：業務シナリオ（test_level が system）か、結合テストの種類（integration_kind の表示名）。"""
    if tc.get("test_level") == "system":
        return SCENARIO
    return INTEGRATION_KIND_LABELS.get(tc.get("integration_kind"), tc.get("integration_kind") or "その他")


def _it_overview(rows: list[dict], closing: list[tuple[str, str]], in_scope: list[dict]) -> dict:
    """結合テストの見取り図：締めまでの残り（状態ごとの件数・締めの前提の種類ごとの件数）と、機能 × 種類の表
    （マスごとの状態ごとの件数と ID。1件が使う機能のすべての行に出るので、行の合計は延べ）。"""
    count = {s: sum(r["state"] == s for r in rows) for s in IT_RESULT_LABELS}
    by_cat = {c: sum(r["category"] == c for r in rows) for c in {r["category"] for r in rows}}
    categories = sorted(by_cat, key=lambda c: (-by_cat[c], c))   # 件数の多い種類から
    cells: dict[str, dict[str, dict]] = {}
    for r in rows:
        for fid in r["features"] or [NO_FEATURE_ROW]:
            cell = cells.setdefault(fid, {}).setdefault(r["category"], {"counts": dict.fromkeys(IT_RESULT_LABELS, 0), "ids": []})
            cell["counts"][r["state"]] += 1
            cell["ids"].append(r["id"])
    order = [f["feature_id"] for f in in_scope if f["feature_id"] in cells] + [k for k in cells if k == NO_FEATURE_ROW]
    names = {f["feature_id"]: f["title"] for f in in_scope}
    return {
        "states": count, "total": len(rows), "state_names": {s: list(names) for s, names in IT_RESULT_LABELS.items()},
        "closing": [{"label": label, "n": sum(1 for k, _ in closing if k == kind)} for kind, label in CLOSING_KINDS.items()],
        "categories": categories,
        "rows": [{"id": fid, "name": names.get(fid, ""), "cells": cells[fid]} for fid in order],
        "multi": sum(1 for r in rows if len(r["features"]) > 1),
    }


def _it_next_action(item: dict) -> dict:
    """IT 1件の次の一手（色の種類 kind：w＝前提待ち・f＝失敗・r＝流す・書く・p＝合格、文 text、コマンド cmd）。待っている段階のうち
    最も手前のものを示す。"""
    p, tc, task = item["parts"], item["tc"], item["task"] or "（Test Taskが無い）"
    if p["spec"]:
        return {"kind": "w", "text": "テストケースの承認待ち", "cmd": ""}
    for key, label in (("elements", "機能の実装待ち"), ("env", "環境待ち"), ("decisions", "決定待ち")):
        if p[key]:
            return {"kind": "w", "text": f"{label}：{'、'.join(p[key])}", "cmd": ""}
    if item["state"] == "fail":
        f = tc.get("failure")
        if not f:
            return {"kind": "f", "text": "失敗を分類して戻し先を決める", "cmd": _cmd("record-failure", tc["id"])}
        return {"kind": "f", "text": f"直す（{_FAILURE_CLASSES.get(f.get('class'), f.get('class', ''))}。戻し先：{f.get('fix') or '-'}）", "cmd": ""}
    if item["state"] == "pass":
        return {"kind": "p", "text": "—", "cmd": ""}
    manual = _is_manual(tc)
    if item["state"] == "rerun":
        return {"kind": "r", "text": "再実行する（合格の後に製品コードが変わった・変わっていないと確かめられない）",
                "cmd": _cmd("record-check", tc["id"]) if manual else _cmd("rerun-integration")}
    if manual:
        return {"kind": "r", "text": "確かめて記録する", "cmd": _cmd("record-check", tc["id"])}
    if not _it_code_written(tc):
        return {"kind": "r", "text": "テストを書く", "cmd": _cmd("run", task)}
    return {"kind": "r", "text": "実行する", "cmd": _cmd("validate", task)}


def _it_row(item: dict, new: set[str]) -> dict:
    """結合テストのタブの1行。条件がそろっているか（ok）は _it_missing の値から作る（画面で判定を書き直さない）。"""
    tc, ids, state = item["tc"], item["wait_ids"], item["state"]
    manual = _is_manual(tc)
    missing = _it_missing(item)
    sens = tc.get("sensitivity") or {}
    fail = tc.get("failure") or {}
    waiting: dict[str, list[str]] = {}
    for el, fid, extends in ids["elements"]:
        waiting.setdefault(fid, []).append(el + ("（後から足す作業）" if extends else ""))
    return {
        "id": tc["id"], "name": _cell(tc.get("condition")), "expected": _cell(tc.get("expected_result")),
        "level": "業務シナリオ" if _it_category(tc) == SCENARIO else "結合",
        "kind": INTEGRATION_KIND_LABELS.get(tc.get("integration_kind"), tc.get("integration_kind") or ""),
        "category": _it_category(tc),
        "method": VERIFICATION_METHOD_LABELS.get(tc.get("verification_method") or "automated", tc.get("verification_method") or ""),
        "features": item["features"], "components": item["components"], "manual": manual,
        "waiting_features": waiting, "env": tc.get("requires_env") or [], "env_waits": ids["env"], "decision_waits": ids["decisions"],
        "ok": {"elements": "elements" not in missing, "env": "env" not in missing, "spec": "spec" not in missing,
               "code": "code" not in missing, "runnable": not missing, "result": state == "pass",
               # 感度確認は、自動のもの（テストコードで確かめるもの）だけの締めの前提。手で確かめるものは対象外
               "sensitivity": manual or bool(sens.get("how") or sens.get("exempt_reason"))},
        "missing": [IT_RUN_CONDITIONS[k] for k in missing], "code_written": _it_code_written(tc), "task": item["task"] or "",
        "state": state, "revision": (tc.get("executed_revision") or "")[:8],
        "sensitivity": "n/a" if manual else "exempt" if sens.get("exempt_reason") else "done" if sens.get("how") else "none",
        "failure_class": _FAILURE_CLASSES.get(fail.get("class"), fail.get("class") or ""), "failure_fix": fail.get("fix") or "",
        "next": _it_next_action(item), "new": tc["id"] in new,
    }


def _chip(label: str, rows: list[dict], cls: str = "") -> dict | None:
    """上の枠の札（押すと、その行だけに絞り込む）。該当が無ければ出さない。"""
    return {"label": f"{label} {len(rows)}", "cls": cls, "ids": [r["id"] for r in rows]} if rows else None


def _it_gates(rows: list[dict]) -> list[dict]:
    """条件ごとの「通っている件数 / 全体」と、通っていない理由の札。テストコードと感度確認は、自動のもの（手で確かめるものを除く）で数える。"""
    auto = [r for r in rows if not r["manual"]]

    def gate(title: str, key: str, base: list[dict], chips: list[dict | None]) -> dict:
        return {"title": title, "key": key, "n": sum(r["ok"][key] for r in base), "total": len(base),
                "excluded": len(rows) - len(base), "chips": [c for c in chips if c]}

    def by(ids_of) -> list[dict | None]:
        count: dict[str, list[dict]] = {}
        for r in rows:
            for k in ids_of(r):
                count.setdefault(k, []).append(r)
        return [_chip(k, rs) for k, rs in sorted(count.items(), key=lambda kv: (-len(kv[1]), kv[0]))]

    states = [("fail", "red"), ("rerun", "yel"), ("ready", ""), ("wait", "")]
    return [
        gate("依存：機能がそろっている", "elements", rows, by(lambda r: r["waiting_features"])),
        gate("準備：環境・決定がそろっている", "env", rows, by(lambda r: r["env_waits"] + r["decision_waits"])),
        gate("準備：テストリストを承認した", "spec", rows, [_chip("未承認", [r for r in rows if not r["ok"]["spec"]], "yel")]),
        gate("準備：テストコードを書いた", "code", auto, [_chip("未", [r for r in auto if not r["ok"]["code"]])]),
        gate("許可：実行できる", "runnable", rows, [_chip("実行できない", [r for r in rows if not r["ok"]["runnable"]])]),
        gate("今のコードで合格", "result", rows,
             [_chip("未実行" if s == "ready" else IT_STATE_LABELS[s], [r for r in rows if r["state"] == s], c) for s, c in states]),
        gate("感度確認がある（自動のもの）", "sensitivity", auto, [_chip("無し", [r for r in auto if not r["ok"]["sensitivity"]])]),
    ]


def _integration_tab_data(catalog: dict, write_snapshot: bool) -> dict:
    """結合テストのタブに描くもの（台帳・連携の地図を読み、「新たに着手できるようになった」の記録を書く）。"""
    items = _integration_items(catalog)
    unimported = [{"id": tc["id"], "name": _cell(tc.get("condition")), "unit": tc.get("functional_unit_id", "")}
                  for tc in _unimported_feature_its()]
    plan = next((e for e in _all_entities("feature") if _is_integration(e.get("feature_id"))), None)
    data = {"plan": {"id": (plan or {}).get("feature_id", ""), "status": (plan or {}).get("status", ""),
                     "version": (plan or {}).get("plan_version")},
            "rows": [], "gates": [], "unimported": unimported, "new_count": 0}
    if not items:
        return data
    new = _it_new_ids(items, write_snapshot)
    rows = [_it_row(i, new) for i in items]
    by_id = {r["id"]: r for r in rows}
    waits = {i["tc"]["id"]: [w for ws in i["parts"].values() for w in ws] for i in items if i["state"] == "wait"}
    # 次の一手：それだけで着手できるようになる件数の順（it-board と同じ集計）。押すと、それを待っている行だけに絞り込む
    unlock = [{"label": w, "only": only, "related": n, "ids": [tid for tid, ws in waits.items() if w in ws]}
              for w, only, n in _it_unlock_ranking(list(waits.values())) if only][:5]
    titles = {e["id"]: e.get("title", "") for e in catalog.get("design_elements", [])}
    builders: dict[str, list[str]] = {}
    for f in catalog.get("features", []):
        for el in f.get("implements") or []:
            builders.setdefault(el, []).append(f["feature_id"])
    in_scope = sorted((f for f in catalog.get("features", []) if f.get("scope") == "in_scope"), key=lambda f: f.get("order") or 0)
    used = {f for r in rows for f in r["features"]}
    data.update(
        rows=rows, gates=_it_gates(rows), unlock=unlock, new_count=len(new),
        overview=_it_overview(rows, _integration_closing_items(plan["feature_id"]) if plan else [], in_scope),
        new=[{"id": tid, "name": by_id[tid]["name"]} for tid in sorted(new)],
        gaps=_map_gaps(), map_missing=_load_map() is None,
        # 絞り込み：機能と共通部品。共通部品で絞ったとき、それを作る機能の IT は含めない（行の features が共通部品を除いて作られている）
        filters=[{"id": f["feature_id"], "label": f"{f['feature_id']} {f['title']}"} for f in in_scope if f["feature_id"] in used]
        + [{"id": c, "label": f"{c} {titles.get(c, '')}（{'、'.join(builders.get(c, [])) or '-'}が作る）"}
           for c in sorted({c for r in rows for c in r["components"]})],
    )
    return data


def _render_graph(catalog: dict, write_snapshot: bool = True) -> str:
    return _render_graph_html(_graph_data(catalog, write_snapshot))


def _graph_data(catalog: dict, write_snapshot: bool) -> dict:
    """ページに描くものを集める。自動の作り直し（_refresh_board_after）は write_snapshot=False で呼び、「前回の生成から
    新たに着手できるようになった」の比較の基準（記録）を更新しない。更新するのは、人が実行した `ledger.py board`・`import-catalog` だけ。"""
    it = _integration_tab_data(catalog, write_snapshot)
    return {"progress": _progress_data(catalog), "it": it, "generated_at": now_iso(), "head": _current_head(),
            "catalog_version": catalog.get("catalog_version"), "approved_by": catalog.get("approved_by")}
