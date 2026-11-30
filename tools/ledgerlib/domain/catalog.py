"""機能一覧の読み取りと集計（Feature の依存・担当・進捗・着手できるか）。描画は reporting 側。"""
from __future__ import annotations

import re
from pathlib import Path

from ledgerlib.domain.feature import _catalog_features, _current_process_version, _feature_process_version, _feature_scope, _is_legacy_retrofit
from ledgerlib.paths import CATALOG_FILE, SCREEN_IF_LIST_FILE
from ledgerlib.store import load_yaml, validate_against_schema

# 画面・外部I_F一覧の、設計要素の表の「担当する機能」の列の見出し。作る側（requirements-authoring）が同じ名前で書く
# （突き合わせは tests/test_decision_register_contract.py）
UPSTREAM_OWNER_COLUMN = "対応FUNC"


def _load_catalog() -> dict | None:
    return load_yaml(CATALOG_FILE) if CATALOG_FILE.exists() else None


def _catalog_entry(catalog: dict | None, feature_id: str) -> dict | None:
    """機能一覧の、このFeatureの行。機能一覧が無い・一覧に無いときはNone。"""
    return next((f for f in (catalog or {}).get("features", []) if f["feature_id"] == feature_id), None)


def _catalog_owners(catalog: dict) -> dict[str, list[str]]:
    """設計要素ID → それをimplementsに持つin_scopeのFeature ID一覧。"""
    owners: dict[str, list[str]] = {}
    for f in catalog.get("features", []):
        if f.get("scope") != "in_scope":
            continue
        for el in f.get("implements") or []:
            owners.setdefault(el, []).append(f["feature_id"])
    return owners


def _catalog_deps(catalog: dict) -> dict[str, list[str]]:
    """in_scopeのFeature ID → 依存先のFeature ID一覧（usesの担当Feature。自分自身は除く）。"""
    owners = _catalog_owners(catalog)
    deps: dict[str, list[str]] = {}
    for f in catalog.get("features", []):
        if f.get("scope") != "in_scope":
            continue
        ds = {o for el in f.get("uses") or [] for o in owners.get(el, []) if o != f["feature_id"]}
        deps[f["feature_id"]] = sorted(ds)
    return deps


def _screen_if_list_features(path: Path | None = None) -> dict[str, set[str]]:
    """画面・外部I_F一覧の表から、設計要素ID → 対応FUNC（上流の担当欄）を読む。
    見出しに「対応FUNC」を持つ表の、先頭の列がID（英大文字-数字）の行だけを対象にする。表が無ければ空。"""
    path = path or SCREEN_IF_LIST_FILE
    if not path.exists():
        return {}
    result: dict[str, set[str]] = {}
    col = None
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.lstrip().startswith("|"):
            col = None
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if UPSTREAM_OWNER_COLUMN in cells:
            col = cells.index(UPSTREAM_OWNER_COLUMN)
            continue
        if col is None or len(cells) <= col or not re.fullmatch(r"[A-Z]+-\d+", cells[0]):
            continue
        result.setdefault(cells[0], set()).update(re.findall(r"FUNC-\d+", cells[col]))
    return result


def _catalog_upstream_warnings(catalog: dict, upstream: dict[str, set[str]] | None = None) -> list[str]:
    """上流（画面・外部I_F一覧）が「このFeatureが担当に関わる」とする設計要素を、機能一覧のそのFeatureが
    implements・uses・extendsのいずれにも持たないものを警告する。
    取り込みは止めない：上流の担当欄が誤りのこともあるため、人が「一覧側を直す」か「上流を直す」かを決める。"""
    upstream = _screen_if_list_features() if upstream is None else upstream
    if not upstream:
        # 黙って空にしない。途中導入で一覧が別の場所・別の形にある案件では、担当の抜けが警告されないため
        return ["上流の担当欄（画面・外部I_F一覧の「対応FUNC」）が読めないため（ファイルが無い、または欄が無い）、"
                "上流との担当の照合を行っていません。担当の抜けは警告されません"]
    elements = {e["id"] for e in catalog["design_elements"] if e["scope"] == "in_scope"}
    by_feature = {f["feature_id"]: f for f in catalog["features"] if f["scope"] == "in_scope"}
    waived = {(n["feature_id"], n["element_id"]) for n in catalog.get("upstream_notes") or []}
    warnings: list[str] = []
    for el, funcs in sorted(upstream.items()):
        if el not in elements:
            continue
        for fid in sorted(funcs):
            f = by_feature.get(fid)
            if f is None:
                continue
            if (fid, el) in waived:
                continue
            if el not in set(f["implements"]) | set(f["uses"]) | set(f.get("extends") or []):
                warnings.append(f"{fid}: 画面・外部I_F一覧は{el}の対応FUNCに{fid}を挙げていますが、機能一覧の{fid}は"
                                f"{el}をimplements・uses・extendsのいずれにも持ちません（{el}の一部の操作を担うなら"
                                "extends、使うだけならuses。上流の担当欄が誤りなら上流を直す）")
    return warnings


def _catalog_problems(catalog: dict) -> tuple[list[str], list[str]]:
    """機能一覧の整合を検査する。errors（取り込みを止める）とwarnings（人に示す）を返す。"""
    errors = validate_against_schema(catalog, "feature_catalog", "catalog")
    if errors:
        return errors, []
    warnings: list[str] = []
    elements = {e["id"]: e for e in catalog["design_elements"]}
    features = catalog["features"]

    for kind, ids in (("設計要素", [e["id"] for e in catalog["design_elements"]]),
                      ("Feature", [f["feature_id"] for f in features])):
        dup = sorted({i for i in ids if ids.count(i) > 1})
        if dup:
            errors.append(f"{kind}のIDが重複しています: {', '.join(dup)}")

    in_scope = [f for f in features if f["scope"] == "in_scope"]
    orders = [f["order"] for f in in_scope]
    dup_orders = sorted({o for o in orders if orders.count(o) > 1})
    if dup_orders:
        errors.append(f"推奨の着手順（order）が重複しています: {', '.join(map(str, dup_orders))}")

    for f in features:
        fid = f["feature_id"]
        impl, uses, ext = set(f["implements"]), set(f["uses"]), set(f.get("extends") or [])
        unknown = sorted((impl | uses | ext) - elements.keys())
        if unknown:
            errors.append(f"{fid}: design_elementsに無い設計要素を参照しています: {', '.join(unknown)}")
        both = sorted(impl & uses)
        if both:
            errors.append(f"{fid}: 同じ設計要素をimplementsとusesの両方に挙げています: {', '.join(both)}")
        ext_overlap = sorted(ext & (impl | uses))
        if ext_overlap:
            errors.append(f"{fid}: extendsの設計要素を、implementsまたはusesにも挙げています: {', '.join(ext_overlap)}"
                          "（自分が土台を作る要素はimplements、使うだけの要素はuses、他のFeatureが作った要素に後から足す場合だけextends）")
        if f["scope"] == "in_scope":
            deferred_refs = sorted(el for el in impl | uses | ext if elements.get(el, {}).get("scope") == "deferred")
            if deferred_refs:
                errors.append(f"{fid}: 今回の実装対象外（deferred）の設計要素を実装・利用しています: {', '.join(deferred_refs)}")

    owners = _catalog_owners(catalog)
    for el in catalog["design_elements"]:
        if el["scope"] != "in_scope":
            continue
        o = owners.get(el["id"], [])
        if not o:
            errors.append(f"{el['id']}（{el['title']}）: 実装を担うFeatureがありません（いずれか1つのFeatureのimplementsに入れる）")
        elif len(o) > 1:
            errors.append(f"{el['id']}（{el['title']}）: 実装を担うFeatureが複数あります: {', '.join(o)}"
                          "（1つに決め、他のFeatureはusesに入れる）")

    deps = _catalog_deps(catalog)
    order_of = {f["feature_id"]: f["order"] for f in in_scope}
    # 依存の循環（A→B→A）。循環があると、どちらからも着手できない
    state: dict[str, int] = {}

    def visit(fid: str, path: list[str]) -> None:
        state[fid] = 1
        for d in deps.get(fid, []):
            if state.get(d) == 1:
                errors.append(f"Feature間の依存が循環しています: {' → '.join(path + [fid, d])}")
            elif d not in state:
                visit(d, path + [fid])
        state[fid] = 2

    for fid in deps:
        if fid not in state:
            visit(fid, [])
    for fid, ds in deps.items():
        late = [d for d in ds if order_of.get(d, 0) > order_of[fid]]
        if late:
            errors.append(f"{fid}（順{order_of[fid]}）: 依存先より推奨順が前です: "
                          + ", ".join(f"{d}（順{order_of[d]}）" for d in late))

    warnings.extend(_catalog_upstream_warnings(catalog))

    listed = {f["feature_id"] for f in features}
    for ent in _catalog_features():
        if ent["feature_id"] not in listed:
            warnings.append(f"{ent['feature_id']}（status={ent.get('status')}）はLedgerにありますが、機能一覧にありません")
    return errors, warnings


def _uncovered_elements(feature_id: str, feature: dict | None, catalog: dict | None = None) -> list[str]:
    """機能一覧でこのFeatureの担当とされた設計要素のうち、取り込んだ計画（design_elements）に無いもの。
    機能一覧が無い・一覧に無いFeatureは空（照合の対象外）。"""
    catalog = catalog if catalog is not None else _load_catalog()
    entry = _catalog_entry(catalog, feature_id)
    if entry is None:
        return []
    return sorted(set(entry.get("implements") or []) - set((feature or {}).get("design_elements") or []))


def _pending_extends(feature_id: str, feature: dict | None, catalog: dict) -> list[str]:
    """機能一覧で、このFeatureが他のFeatureの要素に後から足す（extends）とされたもののうち、まだ計画に含まれていないもの。
    Human Gateの条件にはしない（段階的に閉じて、後で再開する形を許すため）。boardは残りとして表示し、完了に数えない。"""
    entry = _catalog_entry(catalog, feature_id)
    if entry is None:
        return []
    return sorted(set(entry.get("extends") or []) - set((feature or {}).get("design_elements") or []))


_FEATURE_STATE_LABELS = {
    "draft": "未着手",
    "ready": "着手決定（計画前）",
    "planning": "計画中",
    "executing": "実装中",
    "rework": "差し戻し（修正中）",
    "human_review": "人の判断待ち",
    "closed": "完了",
}


def _feature_state_label(feature: dict | None) -> str:
    if feature is None:
        return "未着手"
    status = feature.get("status")
    label = _FEATURE_STATE_LABELS.get(status, status)
    if status == "planning" and (feature.get("unit_spec") or {}).get("plan_version") == feature.get("plan_version"):
        label = "計画の承認待ち"
    legacy = feature.get("legacy") or {}
    if status == "closed" and _feature_process_version(feature) < _current_process_version():
        label = "完了（旧い手順のまま受入）" if legacy.get("decision") == "accepted" else "完了（旧い手順・扱い未決）"
    elif _is_legacy_retrofit(feature) and status != "closed":
        label = f"後付け検証：{label}"
    return label


def _feature_progress(feature_id: str, feature: dict | None) -> tuple[str, str]:
    """（Dev Taskの完了数／全数、単体テストの成功数／全数）の表示を返す。計画前は「—」。"""
    if feature is None or not feature.get("functional_units"):
        return "—", "—"
    _, _, tasks, tcs = _feature_scope(feature_id)
    devs = [t for t in tasks if t["id"].startswith("DEV-")]
    dev = f"{sum(t.get('status') == 'completed' for t in devs)}/{len(devs)}" if devs else "—"
    uts = [tc for tc in tcs if tc["id"].startswith("UT-") and tc.get("applicability") == "applicable"]
    ut = f"{sum(tc.get('execution_result') == 'passed' for tc in uts)}/{len(uts)}" if uts else "—"
    return dev, ut


def _board_state(catalog: dict) -> dict:
    """機能一覧（board）と進み具合の画面（graph）が共有する集計。判定を二重に持たないよう、両方ともここから作る。"""
    entities = {f["feature_id"]: f for f in _catalog_features()}
    in_scope = sorted((f for f in catalog["features"] if f["scope"] == "in_scope"), key=lambda f: f["order"])
    deps = _catalog_deps(catalog)

    def closed(fid: str) -> bool:
        # 依存の判定に使う：担当の設計要素（implements）をすべて計画に含めて閉じたか。
        # 範囲を絞って閉じたFeatureは完了とみなさない。後から足す作業（extends）の残りは、依存の判定には含めない
        # （含めると、足す先の要素の担当Featureと互いに待ち合って進めなくなる）
        ent = entities.get(fid) or {}
        return ent.get("status") == "closed" and not _uncovered_elements(fid, ent, catalog)

    def done(fid: str) -> bool:
        # 完了の数に使う：担当の要素に加え、後から足す作業（extends）も済んでいる
        return closed(fid) and not _pending_extends(fid, entities.get(fid), catalog)

    def not_started(fid: str) -> bool:
        return (entities.get(fid) or {}).get("status", "draft") == "draft"

    return {
        "entities": entities,
        "deps": deps,
        "owners": _catalog_owners(catalog),
        "in_scope": in_scope,
        "deferred": [f for f in catalog["features"] if f["scope"] == "deferred"],
        "closed": closed,
        "done": done,
        "startable": [f["feature_id"] for f in in_scope
                      if not_started(f["feature_id"]) and all(closed(d) for d in deps[f["feature_id"]])],
    }
