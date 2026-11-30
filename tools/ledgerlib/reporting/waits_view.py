"""`next` と進み具合の画面に付ける待ちの表示（domain/waits.py の意味を、人が読む形にする）。読むだけ。

同じ種類の「まとめてよい」（hold=batch）の待ちは、持ち主の Feature ごとに1つの束として並べる
（並べるだけ。1件ずつ答える形のまま、まとめての選択はさせない。推奨は出さない）。待ちを開く・答えを結び付けるコマンドは waits_cmd.py。
持ち主ごとの集め方・状態の判定・表示の文言は、`next` と画面（reporting/progress.py）が同じものを使う。"""
from __future__ import annotations

from ledgerlib.domain.waits import feature_of_wait, judge, unanswered_waits
from ledgerlib.vocab import STOP_TO_WAIT_KIND, WAIT_KINDS

STATE_LABEL = {"open": "開いている", "mismatch": "食い違い（状態では既に解けている）", "answered": "答え済み"}
HOLD_LABEL = {"stop": "止める", "batch": "まとめてよい"}
BUNDLE_NOTE = "1件ずつ答える。まとめての選択はしない"


def waits_by_owner() -> dict[str | None, list[dict]]:
    """開いている待ちを、持ち主の Feature（または結合テスト計画）の ID ごとに集める。持ち主の分からない待ちは None の下。"""
    mine: dict[str | None, list[dict]] = {}
    for wait in unanswered_waits():
        mine.setdefault(feature_of_wait(wait), []).append(wait)
    return mine


def _wait_row(wait: dict, stop_now: str) -> dict:
    kind = WAIT_KINDS[wait["kind"]]
    return {"id": wait["id"], "kind": wait["kind"], "label": kind["label"], "hold": kind["hold"], "state": judge(wait, stop_now),
            "target": wait["target"]["id"], "stop_reason": wait.get("stop_reason"), "opened_at": wait["opened_at"],
            "support": wait.get("support", "none"), "answers": wait.get("answers") or []}


def _bundles(waits: list[dict]) -> list[dict]:
    """同じ Feature の、同じ種類の「まとめてよい」（batch）の開いた待ちを、1つの束にする。2件以上のときだけ。"""
    groups: dict[str, list[dict]] = {}
    for w in waits:
        if w["hold"] == "batch" and w["state"] == "open":
            groups.setdefault(w["kind"], []).append(w)
    return [{"kind": kind, "label": items[0]["label"], "wait_ids": [w["id"] for w in items], "targets": [w["target"] for w in items]}
            for kind, items in groups.items() if len(items) > 1]


def wait_rows(waits: list[dict], stop_now: str) -> tuple[list[dict], list[dict]]:
    """1つの持ち主の待ちを、その行の今の止める理由で判定した行と、束ねた表示にする。"""
    rows = [_wait_row(w, stop_now) for w in waits]
    return rows, _bundles(rows)


def orphan_rows(mine: dict[str | None, list[dict]], shown: set[str]) -> list[dict]:
    """表示した行（機能・結合テスト計画）のどれにも属さない待ち（持ち主の分からない TBD・DEC の design_gap、範囲外の機能など）。
    止める理由を比べる行が無いので、止める理由を持つ待ちは食い違いとして出る。"""
    return [_wait_row(w, "") for owner, ws in mine.items() if owner not in shown for w in ws]


def labeled(row: dict) -> dict:
    """画面に渡す形：表示の文言をここで付け、描く側に語彙を持たせない。"""
    return {**row, "state_label": STATE_LABEL[row["state"]], "hold_label": HOLD_LABEL[row["hold"]]}


def labeled_bundle(bundle: dict) -> dict:
    return {**bundle, "note": BUNDLE_NOTE}


def attach_waits(rows: list[dict]) -> list[dict]:
    """`next` の各行に、持ち主の待ち（開いているもの）と、束ねた表示を付ける。持ち主の分からない待ち（TBD・DEC の design_gap 等）を返す。"""
    mine = waits_by_owner()
    for row in rows:
        row["waits"], row["wait_bundles"] = wait_rows(mine.get(row["id"], []), row["stop"])
    return orphan_rows(mine, {row["id"] for row in rows})


def wait_mismatches(rows: list[dict]) -> list[str]:
    """待ちと止まりの食い違い（attach_waits の後の行から）。2つの向きを数える：(1) 待ちが開いているが、状態では既に解けている
    (2) 状態は、待ちの種類に対応する止める理由（STOP_TO_WAIT_KIND）で止まっているのに、その種類の待ちが開いていない。"""
    found = []
    for row in rows:
        for w in row["waits"]:
            if w["state"] == "mismatch":
                found.append(f"{w['id']}（{w['label']}）は開いているが、{row['id']} の状態では既に解けている（`ledger.py wait-resolve` か、答えのコマンドで閉じる）")
        kind = STOP_TO_WAIT_KIND.get(row.get("stop") or "")
        if kind and not any(w["kind"] == kind for w in row["waits"]):
            found.append(f"{row['id']} は {row['stop']} で止まっているが、{kind} の待ちが開いていない（`ledger.py wait-open {row['id']} --from-next`）")
    return found


def print_waits(row: dict) -> None:
    for w in row["waits"]:
        print(f"  待ち {w['id']}  [{w['label']}] {STATE_LABEL[w['state']]}  対象 {w['target']}  ({HOLD_LABEL[w['hold']]})")
    for b in row["wait_bundles"]:
        print(f"  束ねた表示  [{b['label']}] {len(b['wait_ids'])}件を並べる：{', '.join(b['targets'])}（{BUNDLE_NOTE}）")
