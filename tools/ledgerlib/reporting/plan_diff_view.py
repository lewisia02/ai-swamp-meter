"""前回承認した版からの差分の表示（仕様書の節。1ページの「判断してほしいこと」も、これを使う）。

差分は、`domain/plan_diff.py` が計算する（承認した時点の指紋と今の計画を比べる）。ここは見せ方だけを持つ。
"""
from __future__ import annotations

from ledgerlib.domain.plan_diff import _approved_plan_gates, _diff_from_approved, _plan_field_fingerprints
from ledgerlib.domain.review import _plan_entities

_NO_DIFF_REASONS = {
    "first": "初回の承認です（前回承認した版が無い）。計画の全件が対象です。",
    "unrecorded": "差分を出せません：前回の承認に、承認した版の指紋の記録がありません（この記録を残す前の承認）。計画の全件が対象です。",
}


def _plan_diff_lines(feature_id: str, feature: dict, status: str, heading: str) -> list[str]:
    """仕様書の節（見出し heading）。status が approved なら、最後の承認で変わった要素（承認の記録 plan_diff）を、
    それ以外なら、前回承認した版から今の計画までに変わった要素を示す。"""
    approvals = _approved_plan_gates(feature)
    if status == "approved":
        diff = approvals[-1].get("plan_diff") if approvals else None
        has_base = len(approvals) > 1
    else:
        diff = _diff_from_approved(feature, _plan_field_fingerprints(_plan_entities(feature_id, feature)))
        has_base = bool(approvals)
    lines = [heading, ""]
    if diff is None:
        return lines + [_NO_DIFF_REASONS["unrecorded" if has_base else "first"], ""]
    changed = diff["changed"]
    if not (diff["added"] or diff["removed"] or changed):
        return lines + ["前回承認した版から、計画の要素（Functional Unit・Task・Test Case）の中身は変わっていません。", ""]
    lines += [f"増えた {len(diff['added'])}件・消えた {len(diff['removed'])}件・変わった {len(changed)}件"
              "（変わっていない要素は並べない）。", "",
              "| 区分 | 要素 | 変わった項目 |", "|---|---|---|"]
    lines += [f"| 増えた | {element_id} | - |" for element_id in diff["added"]]
    lines += [f"| 消えた | {element_id} | - |" for element_id in diff["removed"]]
    lines += [f"| 変わった | {element_id} | {', '.join(fields)} |" for element_id, fields in changed.items()]
    return lines + [""]
