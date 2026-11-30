"""指摘の事実確認（FCK-*）の台帳の意味：対象の指摘、指紋、有効な記録、仕分けの前提、人に示す行。

計画の敵対検証・テストコードの敵対レビューの指摘を、取り込みの後・仕分けの前に、fact-checker が現物で確かめる
（`ledger.py run-fact-check`）。記録は書き換えず、指紋（指摘の中身と、指摘が引く記述の今の中身）が変われば新しい記録を足す。
今の指紋と同じ記録が、その指摘の有効な事実確認。仕分けを自動で記録することはしない（判断は人。結果は判断の材料）。
"""
from __future__ import annotations

from ledgerlib.domain.review import (
    REPORT_SCHEMA_BY_POINT, REPORT_TO_LEDGER_FIELDS, TRIAGE_REVIEW_POINTS, _doc_path_in_ref, _entity_fingerprint, _plan_entity_in_ref,
    _quote_source_text,
)
from ledgerlib.paths import REPO_ROOT
from ledgerlib.store import _all_entities, _next_number, load_entity, load_schema
from ledgerlib.text import _digest, _truncate
from ledgerlib.vocab import _BLOCKING_SEVERITIES

# 事実確認の対象になる指摘の地点（仕分け triage-adversary を持つもの）
FACT_CHECK_POINTS = TRIAGE_REVIEW_POINTS
# 判定の語彙と、人に示す言い方。語彙の正本は Schema（fact_check_report.schema.json）。tests/test_fact_check.py が一致を確かめる
HOLDS, DOES_NOT_HOLD, CANNOT_TELL = "holds", "does_not_hold", "cannot_tell"
VERDICT_LABELS = {HOLDS: "成り立つ", DOES_NOT_HOLD: "成り立たない", CANNOT_TELL: "判定できない"}
LINE_LIMIT = 110   # 人に示す1行の根拠・付随する事実の長さ


def finding_report_schema(rf: dict) -> dict:
    """指摘の地点の報告の Schema（レビュアーに渡した語彙と、指摘の項目の正本）。"""
    return load_schema(REPORT_SCHEMA_BY_POINT[rf["review_point"]])


def _claim_fields() -> list[str]:
    """指摘の中身（レビュアーが書いた項目）の名前。報告の Schema の指摘の項目から導く（台帳の状態・仕分け・確認の項目を含めない）。"""
    names: set[str] = set()
    for schema_name in REPORT_SCHEMA_BY_POINT.values():
        names |= set(load_schema(schema_name)["$defs"]["finding"]["properties"])
    return sorted(REPORT_TO_LEDGER_FIELDS.get(n, n) for n in names)


def is_fact_checkable(rf: dict) -> bool:
    """事実確認ができる指摘か：仕分けを持つ地点の指摘で、確かめられなかった範囲（unverified。確かめる反例が無い）でないもの。"""
    return rf.get("review_point") in FACT_CHECK_POINTS and rf.get("type") != "unverified"


def _record_number(record: dict) -> int:
    """FCK-NNN の番号（記録の新しさを、文字列でなく数で比べる。4桁以上になっても順が崩れないように）。"""
    return int(str(record.get("id", "FCK-0")).rsplit("-", 1)[-1])


def finding_claim(rf: dict) -> dict:
    """指摘の中身（依頼文に渡し、指紋に入れるもの）。仕分け・状態・確認の結果は入れない（メインセッションの見立てを渡さない）。"""
    return {k: rf[k] for k in _claim_fields() if rf.get(k) not in (None, "", [])}


def _cited_sources(rf: dict) -> list[str]:
    """指摘が引く記述の所在：設計・計画の引用（spec_refs・plan_refs）、対象（targets）、通ってしまう Test Case、テストコードの箇所。"""
    refs = [str(r.get("ref", "")) for key in ("spec_refs", "plan_refs") for r in rf.get(key) or [] if isinstance(r, dict)]
    refs += [str(t) for key in ("targets", "passing_cases") for t in rf.get(key) or []]
    refs += [f"file:{r.get('file')}" for r in rf.get("test_refs") or [] if isinstance(r, dict) and r.get("file")]
    return sorted(set(r for r in refs if r.strip()))


def _source_digest(ref: str) -> str:
    """引く記述の今の中身の指紋。計画の要素（FU・Task・Test Case。台帳のパスやチェックリスト項目の ID で書かれたものを含む）は、
    計画の中身の指紋（台帳が書く状態・実行結果を除く）にする（Task の状態が変わっただけで、確かめ直しにしないため）。
    テストコード（file:）はファイルの中身、文書・決定は引用の照合と同じ読み方（_quote_source_text）。見つからなければ空の指紋。"""
    if ref.startswith("file:"):
        path = REPO_ROOT / ref[len("file:"):]
        return _digest(path.read_text(encoding="utf-8", errors="replace") if path.is_file() else "")
    doc_path = _doc_path_in_ref(ref)
    if not doc_path or doc_path.replace("\\", "/").startswith("ledger/"):
        found = _plan_entity_in_ref(ref)
        if found and found[0]:
            entity = load_entity(*found)
            if entity:
                return _entity_fingerprint(entity)
    return _digest(_quote_source_text(ref))


def fact_check_fingerprint(rf: dict) -> str:
    """指紋：指摘の中身と、引く記述の今の中身。どちらかが変われば、前の事実確認は今の指摘・現物に対するものではない。
    引く記述が見つからないときは空として入れる（見つかるようになれば変わる）。"""
    sources = {ref: _source_digest(ref) for ref in _cited_sources(rf)}
    return _digest({"claim": finding_claim(rf), "sources": sources})[:16]


def next_fact_check_id() -> str:
    return f"FCK-{_next_number('fact_check', 'FCK'):03d}"


def current_fact_check(rf: dict, records: list[dict] | None = None) -> dict | None:
    """指摘の有効な事実確認：今の指紋と同じ記録のうち、最後のもの。無ければ None。"""
    fingerprint = fact_check_fingerprint(rf)
    mine = [r for r in (records if records is not None else _all_entities("fact_check"))
            if r.get("finding_id") == rf.get("id") and r.get("fingerprint") == fingerprint]
    return max(mine, key=_record_number) if mine else None


def latest_fact_check(finding_id: str, records: list[dict] | None = None) -> dict | None:
    """指摘の事実確認のうち、最後のもの（指紋が今と違っても）。無ければ None。"""
    mine = [r for r in (records if records is not None else _all_entities("fact_check")) if r.get("finding_id") == finding_id]
    return max(mine, key=_record_number) if mine else None


def requires_fact_check(rf: dict) -> bool:
    """仕分けの前に、事実確認が必須の指摘か：事実確認ができる指摘のうち、致命的・重要のもの。"""
    return is_fact_checkable(rf) and rf.get("severity") in _BLOCKING_SEVERITIES


def fact_check_targets(feature_id: str, include_minor: bool = False) -> list[dict]:
    """事実確認の対象：Feature の、仕分けの前（open・triage なし）の指摘のうち、必須のもの（include_minor なら軽微も）。"""
    out = []
    for rf in _all_entities("review_finding"):
        if rf.get("feature_id") != feature_id or rf.get("status") != "open" or rf.get("triage"):
            continue
        if requires_fact_check(rf) or (include_minor and is_fact_checkable(rf)):
            out.append(rf)
    return sorted(out, key=lambda rf: rf["id"])


def missing_fact_checks(findings: list[dict]) -> list[str]:
    """必須なのに、有効な事実確認が無い指摘の ID。"""
    records = _all_entities("fact_check")
    return [rf["id"] for rf in findings if requires_fact_check(rf) and current_fact_check(rf, records) is None]


def fact_check_lines(findings: list[dict], indent: str = "") -> list[str]:
    """人に示す、指摘ごとの事実確認の行（1件1行、付随する事実は続く行）。事実確認の対象でない指摘は出さない。
    判定と、根拠の引用の頭だけを出す（全文は `ledger.py show fact_check <FCK>`）。推奨は出さない。"""
    records = _all_entities("fact_check")
    lines = []
    for rf in sorted(findings, key=lambda r: r["id"]):
        if not is_fact_checkable(rf):
            continue
        triage = (rf.get("triage") or {}).get("action") or "未仕分け"
        head = f"{indent}- {rf['id']}（{rf.get('severity')}・{triage}"
        if rf.get("reject_check"):
            head += f"・reject_check {rf['reject_check']}"
        head += "）："
        triage_record = rf.get("triage") or {}
        if triage_record:
            # 仕分けた指摘は、仕分けたときに使った記録を出す（仕分けの後に計画を直すと指紋は変わるが、判断の材料は仕分けの時点のもの）
            used = triage_record.get("fact_check")
            record = next((r for r in records if r.get("id") == used), None) if used else None
            if record is None:
                waived = triage_record.get("fact_check_waived")
                if waived:
                    who = triage_record.get("fact_check_waived_by")     # 判断した人を記録する前の仕分けには無い
                    lines.append(head + f"事実確認なしで仕分けた（人の判断{f'：{who}' if who else ''}。"
                                        f"理由：{_truncate(' '.join(str(waived).split()), LINE_LIMIT, '…')}）")
                elif requires_fact_check(rf):
                    lines.append(head + "事実確認の記録が無いまま仕分けた（事実確認の段より前の仕分け）")
                continue
        else:
            record = current_fact_check(rf, records)
            if record is None:
                older = latest_fact_check(rf["id"], records)
                if older is not None:
                    lines.append(head + f"事実確認（{older['id']}）の後に、指摘か引く記述が変わった（`ledger.py run-fact-check` で確かめ直す）")
                elif requires_fact_check(rf):
                    lines.append(head + "事実確認が無い（`ledger.py run-fact-check` で確かめる）")
                continue
        evidence = _truncate(" ".join(str(record.get("evidence") or "").split()), LINE_LIMIT,
                             f"…（全文は `ledger.py show fact_check {record['id']}`）")
        verdict = str(record.get("counterexample_holds"))
        lines.append(head + f"反例は{VERDICT_LABELS.get(verdict, verdict)}"
                     f"（{record['id']}）。根拠：{evidence}")
        for fact in record.get("side_facts") or []:
            lines.append(f"{indent}  - 付随する事実：{_truncate(' '.join(str(fact.get('fact') or '').split()), LINE_LIMIT, '…')}")
    return lines
