"""決定を承認した後に、計画に対応が無くなる Feature（[gap]）を知らせる（`ledger.py gaps`）。

読み取りだけ：台帳も管理表も変えない。判定は plan-gate・run-review・human-gate と同じ `_decision_gaps`（ここに判定は持たない）。
`decisions.py` からは呼ばない（`ledgerlib` から `decisions.py` を呼ぶ向きで、逆にすると循環する）。管理表を読めないときは、
「無い」と読まず、止まる（`DecisionsUnavailable` が上で処理される）。
"""
from __future__ import annotations

import argparse
import sys

from ledgerlib.domain.decisions_link import (
    DecisionsUnavailable, _decision_body, _decisions_module, _load_decisions, _open_feature_gaps, _open_features_related_to,
)
from ledgerlib.text import _truncate

_BODY_LIMIT = 70


def gap_notice_lines() -> list[str]:
    """`ledger.py next` の先頭に出す、計画に対応が無い決定（[gap]）の知らせ。読み取りだけで、判定は `gaps` と同じ
    （`_open_feature_gaps`）。決定を登録したあと、`gaps` を流し忘れても気づけるようにする。管理表を読めないときは、
    「抜けなし」と読まず、その旨を1行で出す（`next` は止めない）。"""
    try:
        found = _open_feature_gaps()
    except DecisionsUnavailable as exc:
        return [f"決定の対応（[gap]）を確かめられません：{exc}", ""]
    if not found:
        return []
    lines = ["計画に対応が無い決定（[gap]）があります（`ledger.py gaps` で、決定の本文と足す先を見る）："]
    for feature, gaps in found:
        lines.append(f"  {feature['feature_id']}（{feature.get('status')}）：{', '.join(key for key, _, _ in gaps)}")
    return [*lines, ""]


def cmd_gaps(args: argparse.Namespace) -> int:
    decision_id = (args.decision or "").strip().upper() or None
    decisions = {d["id"]: d for d in _load_decisions()}
    if decision_id and decision_id not in decisions:
        print(f"エラー: {decision_id} は意思決定管理表にありません", file=sys.stderr)
        return 1
    found = _open_feature_gaps(decision_id)
    if not found:
        print(f"{decision_id + ' の' if decision_id else ''}計画に対応が無い決定はありません"
              "（閉じていない Feature すべて。plan-gate・human-gate・run-review と同じ判定）。")
        if decision_id and _decisions_module().is_struck(decisions[decision_id]["body"]):
            print(f"注意：{decision_id} は取り消し線で撤回されているため、対象になりません。")
        elif decision_id and not _open_features_related_to(decision_id):
            print(f"関係する Feature はありません（{decision_id} の関連項目に、閉じていない Feature の設計要素か Feature ID が無い）。")
        return 0
    for feature, gaps in found:
        fus = ", ".join(feature.get("functional_units") or []) or "-"
        print(f"{feature['feature_id']}（{feature.get('status')}）：計画に対応が無い決定 {len(gaps)}件")
        for key, d, missing in gaps:
            print(f"  [gap] {key}：{'・'.join(missing)}に無い　{_truncate(_decision_body(d), _BODY_LIMIT)}")
        print(f"  足す先：Functional Unit（{fus}）の source_decisions、その Test Case の decision_refs。"
              "dev-planner・test-planner に決定の本文を渡して計画を直し、import-plan する。"
              "対応が要らないものは、ユーザーが明言した場合に限り plan-gate の --exempt-decision で免除する。")
        print()
    return 0
