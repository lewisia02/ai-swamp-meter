"""決定（DEC-*）と Feature・Functional Unit・Test Case の対応（決定の読み取り・未対応の検出・決定のゲートの記録）。"""
from __future__ import annotations

import argparse
import re
import sys
import unicodedata
from typing import Any

from ledgerlib.domain.feature import _feature_process_version, _feature_scope, _is_integration
from ledgerlib.paths import REPO_ROOT, TOOLS_DIR
from ledgerlib.store import _all_entities, load_entity, load_rules, now_iso
from ledgerlib.text import _cell
from ledgerlib.vocab import _ID_END, _ID_START, FU_DECISION_REF_FIELD, TEST_CASE_DECISION_REF_FIELD


def _decisions_module():
    """decisions.py（同じtools/配下）。表の形式の正本を二重に持たないため、読み書きはこれに任せる。"""
    tools_dir = str(TOOLS_DIR)
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    import decisions as decisions_mod
    return decisions_mod


def _decision_states() -> dict[str, str]:
    """未決事項・意思決定管理表のID→状態。DEC-*は存在すれば「決定」、TBD-*は状態列の値。管理表が無ければ空。"""
    decisions_mod = _decisions_module()
    path = REPO_ROOT / decisions_mod.LEDGER
    if not path.exists():
        return {}
    lines = decisions_mod.load(path)
    states: dict[str, str] = {}
    for prefix in ("DEC", "TBD"):
        try:
            table = decisions_mod.find_table(lines, prefix)
        except SystemExit:
            continue
        i_id = decisions_mod.col(table, "ID")
        i_state = table.header.index("状態") if "状態" in table.header else None
        for _, cells in table.rows():
            states[cells[i_id]] = "決定" if prefix == "DEC" else (cells[i_state] if i_state is not None else "")
    return states


def _is_unresolved_decision(state: str | None) -> bool:
    """管理表の状態（_decision_states の値）が、まだ決まっていないか。管理表に無い（None）ものも、決まったと確かめられないので未決とする。
    結合テストの前提（requires_decisions）と、機能の着手（決定待ちの線）が同じ読み方を使う。"""
    return state is None or state.startswith("Open")


def _reason_ref_exists(reason_ref: str) -> bool:
    """--reason-refに渡されたTBD-*/DEC-*が、未決事項・意思決定管理表に実在するかを確認する。
    decisions.py（同じtools/配下）のテーブル読み込みをそのまま使う（表の形式の正本を二重に
    持たないため）。管理表・該当の表自体が無ければFalse（存在確認できないものは通さない）。"""
    decisions_mod = _decisions_module()

    prefix = reason_ref.split("-", 1)[0].upper()
    if prefix not in ("TBD", "DEC"):
        return False
    ledger_path = REPO_ROOT / decisions_mod.LEDGER
    if not ledger_path.exists():
        return False
    lines = decisions_mod.load(ledger_path)
    try:
        table = decisions_mod.find_table(lines, prefix)
    except SystemExit:
        return False
    i_id = decisions_mod.col(table, "ID")
    return any(cells[i_id] == reason_ref for _, cells in table.rows())


_RELATED_ID_RE = re.compile(rf"{_ID_START}[A-Z]{{2,5}}-\d{{3}}{_ID_END}")


_DECISION_GAP_SIDES = (f"Functional Unit（{FU_DECISION_REF_FIELD}）", f"Test Case（{TEST_CASE_DECISION_REF_FIELD}）")


#: 計画からの決定の参照（DEC-XXX、またはその項目 DEC-XXX(3)）。全角の括弧・数字も受ける。
_DECISION_REF_RE = re.compile(rf"{_ID_START}(DEC-\d{{3}})(?:[(（]([0-9０-９]+)[)）])?")


#: 決定の本文の項目番号（文頭・句点・空白・閉じ括弧の直後の「(1)」）
_DECISION_ITEM_RE = re.compile(r"(?:^|[。．\s）)])[（(]([0-9０-９]+)[）)]")


class DecisionsUnavailable(RuntimeError):
    """意思決定管理表が無い（missing=True）か、読めない（表・列が壊れている）。
    空として扱うと、承認の前提（確認待ち・計画への対応の抜け）と決定の実在の検査が、黙って通るため止める。"""

    def __init__(self, message: str, missing: bool):
        super().__init__(message)
        self.missing = missing


def _load_decisions() -> list[dict]:
    """意思決定管理表の決定。無い・読めないときは DecisionsUnavailable（空として扱わない）。
    決定がまだ無い表（見出しだけ）は、decisions.py が空の一覧として返す。"""
    decisions_mod = _decisions_module()
    path = REPO_ROOT / decisions_mod.LEDGER
    if not path.exists():
        raise DecisionsUnavailable(
            f"意思決定管理表がありません: {decisions_mod.LEDGER}。決定の確認待ち・計画への対応を確かめられないため止めました。"
            "置き場所が変わっていないか、消えていないかを確かめてください", missing=True)
    try:
        return decisions_mod.read_decisions(path)
    except SystemExit as exc:
        raise DecisionsUnavailable(
            f"意思決定管理表を読めません: {decisions_mod.LEDGER}（{exc}）。決定の確認待ち・計画への対応を確かめられないため止めました。"
            "DEC-*の表の見出しと列（ID・決定内容・理由・関連項目・最終判断者の承認）を直してから、もう一度実行してください",
            missing=False) from None


def _referenced_decisions(ref_ids: set[str]) -> tuple[list[dict], str | None]:
    """依頼文に載せる、参照されている決定と、載せられないときの注記。参照が無ければ管理表を読まない。
    管理表が無いときは、載せられないことを依頼文に明示する（読めない＝壊れているときは止める）。"""
    if not ref_ids:
        return [], None
    try:
        return [d for d in _load_decisions() if d["id"] in ref_ids], None
    except DecisionsUnavailable as exc:
        if not exc.missing:
            raise
        return [], (f"（参照されている決定 {', '.join(sorted(ref_ids))} は、意思決定管理表が無いため本文を載せられません。"
                    "決定の中身が必要な判断は推測せず、報告に書いてください）")


def _feature_decisions(feature: dict) -> list[dict]:
    """関連項目に、Featureの設計要素かFeature IDを含む決定。取り消し線で改訂・撤回されたものは除く。"""
    decisions_mod = _decisions_module()
    keys = set(feature.get("design_elements") or []) | {feature.get("feature_id")}
    return [
        d for d in _load_decisions()
        if not decisions_mod.is_struck(d["body"]) and keys & set(_RELATED_ID_RE.findall(d.get("related") or ""))
    ]


def _awaiting_decisions(feature: dict) -> list[dict]:
    """Featureに関係する決定のうち、担当判断で、ユーザーの事後確認を待っているもの。"""
    decisions_mod = _decisions_module()
    return [d for d in _feature_decisions(feature) if decisions_mod.is_awaiting_confirmation(d["kind"], d["approval"])]


def _decision_keys(d: dict) -> list[str]:
    """計画が対応すべき単位。本文が(1)から始まる連番の項目に分かれていれば項目ごと（DEC-XXX(1)…）、無ければ決定のID。"""
    numbers = sorted({int(unicodedata.normalize("NFKC", n)) for n in _DECISION_ITEM_RE.findall(d.get("body") or "")})
    if len(numbers) >= 2 and numbers == list(range(1, len(numbers) + 1)):
        return [f"{d['id']}({n})" for n in numbers]
    return [d["id"]]


def _normalize_decision_refs(text_or_refs: Any) -> set[str]:
    """計画の参照を、DEC-XXX / DEC-XXX(3) の形にそろえる。"""
    texts = text_or_refs if isinstance(text_or_refs, list) else [text_or_refs or ""]
    refs = set()
    for text in texts:
        for dec_id, n in _DECISION_REF_RE.findall(str(text)):
            refs.add(f"{dec_id}({int(unicodedata.normalize('NFKC', n))})" if n else dec_id)
    return refs


def _decision_ref_ids(refs: set[str]) -> set[str]:
    return {r.split("(", 1)[0] for r in refs}


def _fu_decision_refs(fu: dict) -> set[str]:
    return _normalize_decision_refs(fu.get(FU_DECISION_REF_FIELD) or [])


def _test_case_listed_decision_refs(tc: dict) -> set[str]:
    """Test Caseの決定の参照の項目（decision_refs）に書かれた決定だけ。"""
    return _normalize_decision_refs(tc.get(TEST_CASE_DECISION_REF_FIELD) or [])


def _test_case_decision_refs(tc: dict) -> set[str]:
    """Test Caseが参照する決定。not_applicableの理由に書いたDEC-*（removed_by_decision等）も含める。"""
    return _test_case_listed_decision_refs(tc) | _normalize_decision_refs(tc.get("applicability_reason"))


def _is_exempted(key: str, exempted: set[str]) -> bool:
    """免除は、決定のID（すべての項目）か、項目（DEC-XXX(3)）で指定する。"""
    return key in exempted or key.split("(", 1)[0] in exempted


def _decided_since_selection(feature: dict, decisions: list[dict]) -> list[dict]:
    """決定のうち、Featureの着手の日以降のもの。着手より前の決定は、計画の入力の設計書に反映済みとして扱う。"""
    since = str((feature.get("selection") or {}).get("selected_at") or "")[:10]
    return [d for d in decisions if not (since and d.get("date") and d["date"] < since)]


def _gaps_in(feature: dict, decisions: list[dict], fus: list[dict], tcs: list[dict]) -> list[tuple[str, dict, list[str]]]:
    """計画に対応が無い決定（項目）の判定（何も読まず、何も書かない）。台帳の計画に対しても、取り込む前の計画ファイルに対しても、
    この関数が判定する。decisions は Featureに関係する決定（`_feature_decisions`）。"""
    exempted = {e["id"] for e in feature.get("decision_exemptions") or []}
    fu_refs = {r for fu in fus for r in _fu_decision_refs(fu)}
    tc_refs = {r for tc in tcs for r in _test_case_decision_refs(tc)}
    gaps = []
    for d in _decided_since_selection(feature, decisions):
        for key in _decision_keys(d):
            if _is_exempted(key, exempted):
                continue
            missing = [side for side, refs in zip(_DECISION_GAP_SIDES, (fu_refs, tc_refs)) if key not in refs]
            if missing:
                gaps.append((key, d, missing))
    return gaps


def _decision_gaps(feature_id: str) -> list[tuple[str, dict, list[str]]]:
    """Featureの着手以降に決まった、Featureに関係する決定（項目）のうち、計画に対応が無いもの（免除済みを除く）。
    対応＝FUのsource_decisionsと、Test Caseのdecision_refsの両方から参照されていること。
    着手より前の決定は、計画の入力の設計書に反映済みとして対象にしない。返す値は(決定・項目, 決定, 対応が無い側)。"""
    feature, fus, _, tcs = _feature_scope(feature_id)
    return _gaps_in(feature, _feature_decisions(feature), fus, tcs)


# 計画（Functional Unit・Test Case）が取り込まれていて、まだ閉じていない状態。draft・ready は計画が無いので対象にしない
_FEATURE_WITH_PLAN_OPEN = ("planning", "executing", "human_review", "rework")


def _plan_decision_gaps(feature_id: str, plan: dict) -> list[tuple[str, dict, list[str]]]:
    """計画ファイルを取り込んだ後の計画（台帳の Functional Unit・Test Case に、同じ ID の計画のものを置き換えたもの）に、
    対応が無い決定。取り込みの前に、台帳を変えずに判定する（`_decision_gaps` と同じ判定。取り込みの後の `gaps` と一致する）。
    計画を持たない Feature（まだ無い・draft・ready。最初の取り込み）は対象にしない。"""
    feature = load_entity("feature", feature_id)
    if feature is None or feature.get("status") not in _FEATURE_WITH_PLAN_OPEN:
        return []
    fus = {fu["id"]: fu for fu in _all_entities("functional_unit") if fu.get("feature_id") == feature_id}
    fus.update({fu["id"]: fu for fu in plan.get("functional_units") or []})
    tcs = {tc["id"]: tc for tc in _all_entities("test_case") if tc.get("functional_unit_id") in fus}
    tcs.update({tc["id"]: tc for tc in plan.get("test_cases") or [] if tc.get("functional_unit_id") in fus})
    merged = {**feature, "design_elements": sorted(set(feature.get("design_elements") or []) | set(plan.get("design_elements") or []))}
    return _gaps_in(merged, _feature_decisions(merged), list(fus.values()), list(tcs.values()))


def _open_feature_gaps(decision_id: str | None = None) -> list[tuple[dict, list[tuple[str, dict, list[str]]]]]:
    """計画があり、閉じていない Feature（結合テスト計画を含む）ごとの、計画に対応が無い決定（`_decision_gaps` と同じ判定）。
    decision_id を渡すと、その決定（の項目）だけ。対応が無い決定のある Feature だけを、ID の順に返す。"""
    found = []
    for feature in sorted(_all_entities("feature"), key=lambda f: f["feature_id"]):
        if feature.get("status") not in _FEATURE_WITH_PLAN_OPEN:
            continue
        gaps = [g for g in _decision_gaps(feature["feature_id"]) if decision_id is None or g[1]["id"] == decision_id]
        if gaps:
            found.append((feature, gaps))
    return found


def _open_features_related_to(decision_id: str) -> list[str]:
    """決定に関係する（関連項目に設計要素か Feature ID を含む）、計画があり閉じていない Feature の ID。"""
    return sorted(f["feature_id"] for f in _all_entities("feature")
                  if f.get("status") in _FEATURE_WITH_PLAN_OPEN and any(d["id"] == decision_id for d in _feature_decisions(f)))


def _decision_body(d: dict) -> str:
    """管理表のセルの本文（表の縦棒はエスケープされている）を、元の文に戻す。"""
    return ' '.join((d.get('body') or '').split()).replace('\\|', '|')


def _describe_decision(d: dict) -> str:
    return f"{d['id']}（{d.get('kind')}、{d.get('date')}）：{_decision_body(d)}"


def _describe_gap(key: str, d: dict, missing: list[str], indent: str = "") -> str:
    return f"{indent}[gap] {key}：{'・'.join(missing)}に無い。{_describe_decision(d)}"


def _render_decision_rows(feature_id: str) -> list[str]:
    """Featureに関係する決定の一覧（単体テスト仕様書・レビューパック・提出物に載せる）。
    承認の場で、確認待ちと計画への対応の無さが、本文と一緒に見えるようにする。項目に分かれた決定は項目ごとの行にする。"""
    feature, fus, _, tcs = _feature_scope(feature_id)
    decisions = _feature_decisions(feature)
    if not decisions:
        return ["（無し）"]
    decisions_mod = _decisions_module()
    gaps = {key: missing for key, _, missing in _decision_gaps(feature_id)}
    exempted = {e["id"]: e for e in feature.get("decision_exemptions") or []}
    rows = ["| ID | 決定日 | 確認 | 対応するFU | 対応するTest Case | 決定内容 |", "|---|---|---|---|---|---|"]
    for d in decisions:
        state = "**確認待ち**" if decisions_mod.is_awaiting_confirmation(d["kind"], d["approval"]) else _cell(d["approval"])
        for i, key in enumerate(_decision_keys(d)):
            fu_ids = [fu["id"] for fu in fus if key in _fu_decision_refs(fu)]
            tc_ids = [tc["id"] for tc in tcs if key in _test_case_decision_refs(tc)]
            exemption = exempted.get(key) or exempted.get(d["id"])
            if key in gaps:
                fu_cell = f"**[gap]** {'・'.join(gaps[key])}に無い"
            elif exemption:
                fu_cell = f"免除（{exemption['approved_by']}：{exemption['reason']}）"
            else:
                fu_cell = ", ".join(fu_ids)
            rows.append(
                f"| {key} | {d.get('date') or '-'} | {state if i == 0 else '〃'} | {_cell(fu_cell)} "
                f"| {_cell(', '.join(tc_ids))} | {_cell(_decision_body(d)) if i == 0 else '〃'} |"
            )
    rows += ["", "着手より前の決定は、計画の入力の設計書に反映済みとして、対応の検査（[gap]）の対象にしない。"
             "項目に分かれた決定は、計画から「DEC-XXX(n)」の形で項目ごとに参照する。"]
    return rows


def _split_ids(value: str | None) -> list[str]:
    return sorted({x.strip().upper() for x in (value or "").split(",") if x.strip()})


def _record_decision_gate(feature: dict, gate: dict, args: argparse.Namespace,
                          confirm_ids: list[str], exempt_ids: list[str], gate_name: str) -> None:
    """確認した決定を管理表に承認済みとして書き、確認と免除をゲートの記録に残す。"""
    if confirm_ids:
        decisions_mod = _decisions_module()
        confirmed = decisions_mod.confirm(REPO_ROOT / decisions_mod.LEDGER, confirm_ids, by=args.by,
                                          note=f"事後確認：{gate_name} {feature['feature_id']}で確認")
        gate["confirmed_decisions"] = confirmed
        for i in confirmed:
            print(f"  決定 {i} を、{args.by}が確認したものとして管理表に記録しました")
    if exempt_ids:
        gate["exempted_decisions"] = exempt_ids
        for i in exempt_ids:
            feature.setdefault("decision_exemptions", []).append({
                "id": i, "reason": args.exempt_reason.strip(), "approved_by": args.by, "approved_at": now_iso(),
            })
            print(f"  決定 {i} の計画への対応を免除しました（{args.by}）")


def _missing_contract_errors(feature_id: str, tasks: list[dict]) -> list[str]:
    """接点の契約の必須化（開発ルールの「接点の契約」。手順の版3から）。Featureの着手時の手順の版が interface_contract.required_from_process_version
    以上なら、契約を持たないDev Taskを拒否する。結合テスト計画（INT-*）は対象外（ledger_rules.yaml の説明）。"""
    required = (load_rules().get("interface_contract") or {}).get("required_from_process_version")
    if not required or _is_integration(feature_id):
        return []
    if _feature_process_version(load_entity("feature", feature_id) or {}) < int(required):
        return []
    return [f"task {t.get('id')}: 接点の契約（interface_contract）がありません。手順の版{required}から着手したFeatureでは、"
            "Dev Taskに必須です（dev-plannerの「接点の契約」）"
            for t in tasks if str(t.get("id", "")).startswith("DEV-") and not t.get("interface_contract")]
