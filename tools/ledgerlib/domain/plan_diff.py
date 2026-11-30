"""承認した版と今の版の、計画の要素（Functional Unit・Task・Test Case）の差分を求める。

要素は、ID→要素（辞書）。ledger.py だけが書く項目（status・実行結果・検査の記録など）は、差に数えない。
計画の指紋（`review._entity_fingerprint`）と同じ除外を使うため、「指紋が違う ⇔ 項目が違う」が成り立つ。
差分の種類（決定の参照だけ・決定による Test Case の追加など）の判定は、仕組みには入れていない
（差分の種類で承認を引き継ぐ機能を作らなかったため）。

承認した時点の版は、要素ごと・項目ごとの指紋として Feature の approved_plan に残す（`_record_approved_plan`。
plan-gate --approve が呼ぶ）。次の承認と仕様書は、それと今の計画の差分を `_diff_plan_elements` で求める。
敵対検証が残す、要素ごとに1つの指紋の比べ方も、同じ計算を通す（`_diff_by_fingerprint`）。
"""
from __future__ import annotations

from ledgerlib.domain.review import _FINGERPRINT_EXCLUDED, _plan_entities
from ledgerlib.text import _digest


def _changed_fields(before: dict, after: dict) -> set[str]:
    """2つの計画の要素で、中身が違う項目の名前（ledger.py だけが書く項目は除く）。"""
    keys = (set(before) | set(after)) - _FINGERPRINT_EXCLUDED
    return {k for k in keys if before.get(k) != after.get(k)}


def _diff_plan_elements(before: dict[str, dict], after: dict[str, dict]) -> dict:
    """2つの版の計画の要素（ID→要素）を比べ、{"added": [ID]・"removed": [ID]・"changed": {ID: [項目名]}} を返す。
    要素が辞書でないとき（台帳から読めていない）は、黙って「差が無い」と誤らないよう、ValueError にする。"""
    for side, elements in (("前の版", before), ("今の版", after)):
        for element_id, element in elements.items():
            if not isinstance(element, dict):
                raise ValueError(f"{side}の要素 {element_id} が辞書ではありません（台帳から読めていない可能性）")
    changed = {}
    for element_id in sorted(set(before) & set(after)):
        fields = _changed_fields(before[element_id], after[element_id])
        if fields:
            changed[element_id] = sorted(fields)
    return {"added": sorted(set(after) - set(before)), "removed": sorted(set(before) - set(after)), "changed": changed}


def _diff_by_fingerprint(before: dict[str, str], after: dict[str, str]) -> dict:
    """要素ごとに1つの指紋（ID→指紋）を比べる。敵対検証が前回の取り込みで残す指紋用。形は `_diff_plan_elements` と同じ
    （changed は項目名でなく、ID の一覧）。比べる計算は1つにするため、指紋を1項目の辞書にして `_diff_plan_elements` に渡す。"""
    diff = _diff_plan_elements({i: {"fingerprint": fp} for i, fp in before.items()},
                               {i: {"fingerprint": fp} for i, fp in after.items()})
    return {"added": diff["added"], "removed": diff["removed"], "changed": sorted(diff["changed"])}


def _plan_field_fingerprints(entities: dict[str, dict]) -> dict[str, dict[str, str]]:
    """計画の要素ごとに、項目名→項目の中身の指紋。承認した時点の版として残し（`_record_approved_plan`）、
    次の承認で `_diff_plan_elements` に渡す。ledger.py だけが書く項目は含めない（`_changed_fields` と同じ除外）。
    項目の中身は残さない（承認のたびに台帳が肥大しないため）。要素が辞書でなければ ValueError。"""
    for element_id, element in entities.items():
        if not isinstance(element, dict):
            raise ValueError(f"要素 {element_id} が辞書ではありません（台帳から読めていない可能性）")
    return {element_id: {k: _digest(v)[:16] for k, v in sorted(element.items()) if k not in _FINGERPRINT_EXCLUDED}
            for element_id, element in sorted(entities.items())}


def _approved_plan_gates(feature: dict) -> list[dict]:
    """計画の承認（plan_gates のうち approved）。古い順。"""
    return [g for g in feature.get("plan_gates") or [] if g["decision"] == "approved"]


def _diff_from_approved(feature: dict, now: dict[str, dict[str, str]]) -> dict | None:
    """最後に承認した版（Feature の approved_plan）と、今の版（`_plan_field_fingerprints` の結果）の差分。
    承認した版の指紋が無い（初回の承認、またはこの記録を残す前の承認）ときは None。"""
    base = (feature.get("approved_plan") or {}).get("fingerprints")
    if base is None:
        return None
    return _diff_plan_elements(base, now)


def _record_approved_plan(feature_id: str, feature: dict, gate: dict) -> None:
    """計画の承認（plan-gate --approve）のとき、承認した版の指紋を Feature に残し、前回承認した版との差分を
    承認の記録（gate）に残す。前回の指紋が無ければ差分は残さない（「差分を出せない」と読む）。Feature を保存する前に呼ぶ。"""
    now = _plan_field_fingerprints(_plan_entities(feature_id, feature))
    diff = _diff_from_approved(feature, now)
    if diff is not None:
        gate["plan_diff"] = diff
    feature["approved_plan"] = {"fingerprints": now}
