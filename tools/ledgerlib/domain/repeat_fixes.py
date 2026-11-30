"""計画の敵対検証の、仕分けの前の指摘の要素を、前の周までに「直す」と仕分けた周の数で並べる（機械の集計。台帳を読むだけ）。

材料であって、証拠でも推奨でもない。`--since` は変わった要素を攻撃するので、直した要素は構造としてまた指摘されやすい。
要素と「直す」の定義は、答え合わせで測ったものと同じにする。答え合わせで測っていない定義に変えない。
"""
from __future__ import annotations

from ledgerlib.domain.review import ADVERSARY_REVIEW_POINT

ELEMENT_PREFIXES = ("UT-", "DEV-")                              # FU は粗いので除く
PLAN_FIX_ACTIONS = ("fix_plan", "fix_test_design", "design_gap")   # review._TRIAGE_ACTIONS のうち、計画の敵対検証で「直す」もの


def _elements(finding: dict) -> set[str]:
    return {str(t) for t in finding.get("targets") or [] if str(t).startswith(ELEMENT_PREFIXES)}


def _awaits_triage(finding: dict) -> bool:
    """仕分けの前の、計画の敵対検証の指摘か（unverified は確かめられなかった範囲で、直す対象の指摘ではない）。"""
    return (finding.get("review_point") == ADVERSARY_REVIEW_POINT and finding.get("status") == "open"
            and not finding.get("triage") and finding.get("type") != "unverified")


def _is_fix(finding: dict) -> bool:
    return (finding.get("triage") or {}).get("action") in PLAN_FIX_ACTIONS


def repeat_fix_lines(feature: dict | None, findings: list[dict], indent: str = "") -> list[str]:
    """人に示す行（要素ごとに1行、直した周の多い順）。findings はその Feature の全指摘。
    前の周の無い要素は出さない。周の記録にあるのに台帳に無い指摘は、黙って数えから落とさず、行で示す。"""
    runs = list(((feature or {}).get("adversary") or {}).get("runs") or [])
    by_id = {f["id"]: f for f in findings}
    round_of = {fid: index for index, run in enumerate(runs) for fid in run.get("findings") or []}
    pending_by_element: dict[str, list[str]] = {}
    for finding in findings:
        if _awaits_triage(finding):
            for element in _elements(finding):
                pending_by_element.setdefault(element, []).append(finding["id"])
    if not pending_by_element:
        return []
    rows: list[tuple[int, str, str]] = []
    for element, pending in pending_by_element.items():
        # 周の記録に無い指摘は、記録のある周より後のものとして扱う
        last_round = max(round_of.get(fid, len(runs)) for fid in pending)
        earlier = {index + 1: fixed for index in range(last_round)
                   if (fixed := [fid for fid in runs[index].get("findings") or []
                                 if fid in by_id and _is_fix(by_id[fid]) and element in _elements(by_id[fid])])}
        if earlier:
            history = "、".join(f"周{n} {'・'.join(ids)}" for n, ids in sorted(earlier.items()))
            rows.append((-len(earlier), element, f"{indent}- {element}：{len(earlier)}周で直した（{history}）。今回の指摘：{'・'.join(sorted(pending))}"))
    lines = [line for _, _, line in sorted(rows)]
    missing = sorted(fid for fid in round_of if fid not in by_id)
    if missing:
        lines.append(f"{indent}- 周の記録にあるのに台帳に無い指摘（数えていない）：{'・'.join(missing)}")
    return lines
