"""機能一覧の依存の線の一覧（runs/plans/feature-links.yaml）の読み取りと検査。

線の一覧は承認の対象ではなく、機能一覧を作る根拠。形は tools/schemas/feature_links.schema.json、
種類ごとの性質は tools/ledger_rules.yaml の feature_link_kinds が正本（ここに写さない）。
"""
from __future__ import annotations

import re

from pathlib import Path

from ledgerlib.domain.decisions_link import _is_unresolved_decision
from ledgerlib.store import load_rules, load_schema, validate_against_schema
from ledgerlib.text import _cells
from ledgerlib.vocab import _ID_END, _ID_START

DECISION_ID = re.compile(r"^(TBD|DEC)-[0-9]{3}$")
ELEMENT_ID = re.compile(r"^[A-Z]{2,5}-[0-9]{3}$")

# 設計書の表の、要素どうしの依存を書く列（契約。作る側は requirements-authoring・detailed-design-authoring が同じ名前で書く。
# 突き合わせは tests/test_decision_register_contract.py）。direction は、行の要素と欄の要素の向き：
#   row_uses_cell：行の要素が、欄に挙げた要素を使う（from＝行、to＝欄）
#   cell_calls_row：欄に挙げた要素が、行の要素を呼ぶ（from＝欄、to＝行）
# map_kind は、拾った線（calls）が連携の地図のどの種類に当たるか（共通部品の利用／画面→API）
DEPENDENCY_COLUMNS = {"使う設計要素": {"direction": "row_uses_cell", "map_kind": "shared_component"},
                      "呼ぶ画面": {"direction": "cell_calls_row", "map_kind": "screen_api"}}
MAX_RANGE = 50   # 「API-XXX〜YYY」のような範囲を展開する上限（超えたら展開せず、読めなかった書き方として示す）
_REF = re.compile(rf"{_ID_START}([A-Z]{{2,5}})-(\d{{3}})(?:\s*[〜~～]\s*(?:\1-)?(\d{{3}}))?{_ID_END}")
_ALL_OF_KIND = re.compile(r"(?:全|すべての)\s*([A-Z]{2,5})(?![A-Za-z0-9-])")


def link_kinds() -> dict[str, dict]:
    """種類 → 性質（order・replaceable・verify_at・map_kinds・dependency）。正本は ledger_rules.yaml。"""
    return load_rules()["feature_link_kinds"]


def _confidence_problems(link: dict) -> list[str]:
    """自信が、根拠の規則（出どころの数と種類）に合っているか。印象で上げた自信を止める。"""
    lid, conf, sources = link["id"], link["confidence"], link["sources"]
    types = {s["type"] for s in sources}
    narrow_body = any(s["type"] == "body" and not s.get("broad") for s in sources)
    errors: list[str] = []
    if conf == "high" and not ("table" in types and narrow_body):
        errors.append(f"{lid}: 自信が high なのに、表と本文の2つの出どころがありません（high は、表の出どころと、"
                      "広い書き方でない本文の出どころが両方あるときだけ）")
    if conf == "medium" and not sources:
        errors.append(f"{lid}: 自信が medium なのに、出どころがありません（出どころの無い、AIの推定だけの線は low）")
    if conf in ("medium", "low") and not link.get("raise_by"):
        errors.append(f"{lid}: 自信が {conf} なのに、raise_by（何を確かめれば上がるか）がありません")
    return errors


def links_problems(data: dict, catalog: dict | None = None) -> tuple[list[str], list[str]]:
    """線の一覧を検査する。errors（直すまで使わない）と warnings（人に示す）を返す。
    catalog を渡すと、線の両端・境目・作り物の Feature が機能一覧にあるかも確かめる。"""
    errors = validate_against_schema(data, "feature_links", "links")
    if errors:
        return errors, []
    kinds = link_kinds()
    warnings: list[str] = []
    links = data["links"]
    ids = [lk["id"] for lk in links]
    dup = sorted({i for i in ids if ids.count(i) > 1})
    if dup:
        errors.append(f"線のIDが重複しています: {', '.join(dup)}")
    by_id = {lk["id"]: lk for lk in links}

    for lk in links:
        lid, kind = lk["id"], lk["kind"]
        if lk["strength"] == "replaceable" and kinds[kind]["replaceable"] == "no":
            errors.append(f"{lid}: 種類 {kind} は作り物で代えられません（足す先そのものが要る）。strength は required にする")
        if lk["strength"] == "replaceable" and kinds[kind]["replaceable"] == "hard":
            warnings.append(f"{lid}: 種類 {kind} を作り物で代えると、肝心の食い違いが単体テストから消えます。"
                            "結合テストで本物をつなぐ（連携の地図の候補になる）")
        to_is_decision = bool(DECISION_ID.match(lk["to"]))
        if kind == "decision_wait" and not to_is_decision:
            errors.append(f"{lid}: 決定待ち（decision_wait）の to は、未決事項・決定のID（TBD-*・DEC-*）にする: {lk['to']}")
        if kind != "decision_wait" and to_is_decision:
            errors.append(f"{lid}: to が未決事項・決定のIDです（{lk['to']}）。決定待ちなら kind を decision_wait にする")
        if lk["from"] == lk["to"]:
            errors.append(f"{lid}: from と to が同じ要素です: {lk['from']}")
        if "map_kind" in lk and lk["map_kind"] not in kinds[kind]["map_kinds"]:
            allowed = "・".join(kinds[kind]["map_kinds"]) or "無し（地図の組にならない種類。map_kind を消す）"
            errors.append(f"{lid}: map_kind {lk['map_kind']} は、種類 {kind} の地図の種類（{allowed}）にありません")
        errors.extend(_confidence_problems(lk))

    for i, fake in enumerate(data.get("fakes") or [], 1):
        for lid in fake["links"]:
            lk = by_id.get(lid)
            if lk is None:
                errors.append(f"作り物のデータ{i}件目: 線の一覧に無い線を指しています: {lid}")
            elif lk["strength"] != "replaceable":
                errors.append(f"作り物のデータ{i}件目: {lid} は replaceable ではありません（作り物で代える線だけを挙げる）")
        if fake["made_by"] in fake["used_by"]:
            warnings.append(f"作り物のデータ{i}件目: 作る Feature（{fake['made_by']}）が使う Feature にも入っています")

    if catalog is not None:
        errors.extend(_catalog_reference_problems(data, catalog))
    return errors, warnings


def _catalog_reference_problems(data: dict, catalog: dict) -> list[str]:
    """線の両端・境目・作り物の Feature が、機能一覧にあるか（線の一覧と機能一覧が別の版を見ていないか）。"""
    elements = {e["id"] for e in catalog.get("design_elements", [])}
    features = {f["feature_id"]: f for f in catalog.get("features", [])}
    errors: list[str] = []
    for lk in data["links"]:
        ends = [lk["from"]] + ([] if DECISION_ID.match(lk["to"]) else [lk["to"]])
        unknown = [e for e in ends if e not in elements]
        if unknown:
            errors.append(f"{lk['id']}: 機能一覧の design_elements に無い設計要素です: {', '.join(unknown)}")
    for b in data.get("boundaries") or []:
        f = features.get(b["feature_id"])
        if f is None or f["scope"] != "in_scope":
            errors.append(f"境目の自信: {b['feature_id']} は機能一覧の in_scope の Feature ではありません")
    for i, fake in enumerate(data.get("fakes") or [], 1):
        for fid in [fake["made_by"], *fake["used_by"]]:
            f = features.get(fid)
            if f is None or f["scope"] != "in_scope":
                errors.append(f"作り物のデータ{i}件目: {fid} は機能一覧の in_scope の Feature ではありません")
    return errors


# ---------- 機能一覧に写して確かめる（import-catalog --links） ----------

LOW_SHOWN = 10   # 要約に出す「自信の低い所」の上限（超えたら件数だけ）
_PRIORITY_RANK = {"high": 0, "medium": 1, "low": 2}


def gating_decision_waits(entry: dict, links: list[dict]) -> dict[str, list[str]]:
    """この Feature（機能一覧の行）の着手を止めうる決定待ち：先の未決事項・決定 → 線のID（無ければ元の設計要素）の一覧。
    Feature の設計要素（implements・extends）から出る、必須（required）の decision_wait の線だけ。作り物・仮の値で進められる線
    （replaceable）は止めない。実物で確かめる前提の確かめも、未決事項（TBD-*）に登録して決定待ちの線で指す（coding-authoring catalog.md）。
    start（着手）と、取り込みの要約（着手で止まる線）が同じ選び方を使う。"""
    own = set(entry.get("implements") or []) | set(entry.get("extends") or [])
    out: dict[str, list[str]] = {}
    for lk in links:
        if lk.get("kind") == "decision_wait" and lk.get("strength") == "required" and lk.get("from") in own:
            out.setdefault(lk["to"], []).append(lk.get("id") or lk["from"])
    return {t: sorted(ids) for t, ids in sorted(out.items())}


def decision_wait_findings(catalog: dict, data: dict, states: dict[str, str]) -> tuple[list[str], list[str]]:
    """決定待ちの線の先を、未決事項・意思決定管理表（states：_decision_states の値。管理表が無ければ空）と突き合わせる。
    errors：管理表に無い先（取り込むと、その線は start で必ず止まる。先に管理表へ登録させる）。
    blocked：必須の決定待ちで、先がまだ決まっていないもの（要約の「着手で止まる線」。1行1 Feature）。"""
    errors = [f"{lk['id']}: 決定待ちの先 {lk['to']} が、未決事項・意思決定管理表にありません。先に管理表へ登録する"
              "（実物で確かめる前提の確かめも、未決事項に登録する）"
              for lk in data["links"] if lk["kind"] == "decision_wait" and lk["to"] not in states]
    blocked = []
    for f in sorted((f for f in catalog["features"] if f["scope"] == "in_scope"), key=lambda f: f["order"]):
        waits = {t: ids for t, ids in gating_decision_waits(f, data["links"]).items()
                 if t in states and _is_unresolved_decision(states[t])}
        if waits:
            blocked.append(f"{f['feature_id']}：" + "、".join(f"{t}（状態：{states[t] or '空'}。線 {', '.join(ids)}）"
                                                             for t, ids in waits.items()))
    return errors, blocked


def _owner_of(catalog: dict) -> dict[str, str]:
    """設計要素 → 実装を担う in_scope の Feature（担当がちょうど1つのものだけ。重複・抜けは機能一覧の検査が止める）。"""
    owner: dict[str, str] = {}
    for f in catalog["features"]:
        if f["scope"] == "in_scope":
            for el in f["implements"]:
                owner[el] = f["feature_id"]
    return owner


def pair_strengths(catalog: dict, data: dict) -> dict[tuple[str, str], str]:
    """Feature の組（ID の小さい方が先）→ 関係の強さ（strong・medium・weak）。Feature をまたぐ線と、機能一覧の extends から作る。
    strong＝強い順番の制約の必須の線が2本以上、または共有の状態・土台に足す線がある／medium＝強い順番の制約の必須の線が1本、
    または代えられないデータの線／weak＝代えられる線だけ（coding-authoring catalog.md の関係の強さの表）。"""
    kinds = link_kinds()
    owner = _owner_of(catalog)
    tally: dict[tuple[str, str], dict[str, int]] = {}

    def note(a: str, b: str, key: str) -> None:
        pair = (min(a, b), max(a, b))
        tally.setdefault(pair, {"strong_required": 0, "shared": 0, "required_data": 0, "weak": 0})
        tally[pair][key] += 1

    for lk in data["links"]:
        a, b = owner.get(lk["from"]), owner.get(lk["to"])
        if not a or not b or a == b:
            continue
        if lk["kind"] in ("shared_state", "extends_base"):
            note(a, b, "shared")
        elif lk["strength"] == "required" and kinds[lk["kind"]]["order"] == "strong":
            note(a, b, "strong_required")
        elif lk["strength"] == "required" and lk["kind"] == "data":
            note(a, b, "required_data")
        else:
            note(a, b, "weak")
    for f in catalog["features"]:
        if f["scope"] != "in_scope":
            continue
        for el in f.get("extends") or []:
            if owner.get(el) and owner[el] != f["feature_id"]:
                note(f["feature_id"], owner[el], "shared")
    result = {}
    for pair, t in tally.items():
        if t["shared"] or t["strong_required"] >= 2:
            result[pair] = "strong"
        elif t["strong_required"] == 1 or t["required_data"]:
            result[pair] = "medium"
        else:
            result[pair] = "weak"
    return result


def feature_link_pairs(catalog: dict, links: list[dict], deps: dict[str, list[str]]) -> list[dict]:
    """Feature をまたぐ線を、使う側 → 使われる側の組ごとにまとめる（進み具合の画面）。各組は
    {from, to, relation（組の関係の強さ。向きによらない）, dependency（使う側の依存 deps に使われる側があるか）,
     kinds: [{kind, required, replaceable}]（種類ごと・強さごとの本数。種類は規則の表の順）}。
    deps は機能一覧の依存（_catalog_deps。省く前のもの）。dependency が False の組は、依存にならない線（共有の状態など）だけの組。"""
    owner = _owner_of(catalog)
    order = list(link_kinds())
    tally: dict[tuple[str, str], dict[str, dict[str, int]]] = {}
    for lk in links:
        a, b = owner.get(lk["from"]), owner.get(lk["to"])
        if not a or not b or a == b:
            continue
        counts = tally.setdefault((a, b), {}).setdefault(lk["kind"], {"required": 0, "replaceable": 0})
        counts[lk["strength"]] += 1
    relations = pair_strengths(catalog, {"links": links})
    return [{"from": a, "to": b, "relation": relations[(min(a, b), max(a, b))], "dependency": b in deps.get(a, []),
             "kinds": [{"kind": k, **kinds[k]} for k in order if k in kinds]}
            for (a, b), kinds in sorted(tally.items())]


def catalog_link_findings(catalog: dict, data: dict) -> tuple[list[str], list[str]]:
    """線の一覧を機能一覧に写して確かめる。errors（機能一覧か線の一覧を直す）と warnings（人に示す）を返す。
    前提：機能一覧の検査（_catalog_problems）と線の一覧の検査（links_problems）が通っていること。"""
    kinds = link_kinds()
    owner = _owner_of(catalog)
    features = {f["feature_id"]: f for f in catalog["features"] if f["scope"] == "in_scope"}
    stage_rank = {s["id"]: i for i, s in enumerate(catalog.get("stages") or [])}
    errors: list[str] = []
    warnings: list[str] = []
    faked = {lid for fake in data.get("fakes") or [] for lid in fake["links"]}

    for lk in data["links"]:
        lid, kind, props = lk["id"], lk["kind"], kinds[lk["kind"]]
        a = owner.get(lk["from"])
        b = None if DECISION_ID.match(lk["to"]) else owner.get(lk["to"])
        if a is None or (b is None and kind != "decision_wait"):
            missing = lk["from"] if a is None else lk["to"]
            warnings.append(f"{lid}: {missing} を実装する Feature が機能一覧に無く（対象外を含む）、この線を写せません")
            continue
        if b is None or a == b:
            continue                       # 決定待ち・Feature の中で閉じる線は、Feature の依存にならない
        fa, fb = features[a], features[b]
        if lk["strength"] == "required" and props["dependency"] == "uses" \
                and lk["to"] not in fa["uses"] and lk["to"] not in (fa.get("extends") or []):
            errors.append(f"{lid}: 必須の線（{lk['from']}→{lk['to']}、{kind}）なのに、{a} の uses に {lk['to']} がありません"
                          f"（{b} への依存が機能一覧から消える。uses に足すか、作り物で代えられるなら strength を replaceable にする）")
        # 先の要素が uses にあれば、依存として残る（写しても消えない）。extends は依存にならないので、ここには数えない
        kept = lk["to"] in fa["uses"]
        if not kept and (props["dependency"] == "order_only" or lk["strength"] == "replaceable"):
            why = "作り物で代える" if lk["strength"] == "replaceable" else f"{kind} は依存にしない種類"
            if props["order"] == "strong" and lk["strength"] == "required" and fa["order"] < fb["order"]:
                warnings.append(f"{lid}: {a}（順{fa['order']}）が {b}（順{fb['order']}）より先です。{why}ため着手順の依存にならず、"
                                "順番は order で守る種類の線です（order か order_reason を直す）")
            else:
                warnings.append(f"{lid}: 機能一覧に写すと消える線です（{a}→{b}、{kind}、{why}）。"
                                + ("結合テストで本物をつなぐ（連携の地図の候補）" if props["verify_at"] == "integration"
                                   else "order_reason に書く"))
        if lk["strength"] == "replaceable" and lid not in faked:
            errors.append(f"{lid}: 作り物で代える線（{a}→{b}）なのに、作り物のデータの一覧（fakes）に、形の正本と作る Feature がありません")

    for f in features.values():
        for el in f.get("extends") or []:
            base = features.get(owner.get(el, ""))
            if base is None or f.get("priority") != "high":
                continue
            later_stage = (f.get("stage") in stage_rank and base.get("stage") in stage_rank
                           and stage_rank[base["stage"]] > stage_rank[f["stage"]])
            lower = _PRIORITY_RANK.get(base.get("priority", ""), 0) > 0
            if later_stage or lower:
                warnings.append(f"{f['feature_id']}（優先度 high）が、{base['feature_id']}（"
                                f"{'後の節目' if later_stage else '優先度 ' + str(base.get('priority'))}）の {el} に足します（extends）。"
                                "足す先が後回し・見送りになると、必須の機能が閉じられない")

    low_bounds = {b["feature_id"] for b in data.get("boundaries") or [] if b["confidence"] == "low"}
    for (a, b), strength in sorted(pair_strengths(catalog, data).items()):
        if strength == "strong" and (a in low_bounds or b in low_bounds):
            warnings.append(f"{a}・{b}: 関係が強いのに、境目の自信が低い Feature があります（分け方を疑う：要素の持ち主を寄せるか、"
                            "束ねるか、節目を同じにする）")
    return errors, warnings


def links_summary(catalog: dict, data: dict) -> list[str]:
    """人に出す1枚の要約：節目ごとの Feature と工数、自信の低い所（上限つき）、境目を評価していない Feature、人に決めてほしい問い。"""
    features = sorted((f for f in catalog["features"] if f["scope"] == "in_scope"), key=lambda f: f["order"])
    owner = _owner_of(catalog)
    lines = ["# 機能一覧の要約", ""]
    groups: list[tuple[str, list[dict]]] = [(f"{s['id']} {s['name']}（到達点：{s['goal']}）",
                                             [f for f in features if f.get("stage") == s["id"]])
                                            for s in catalog.get("stages") or []] or [("（節目なし）", features)]
    lines += ["## 節目ごとの Feature", "", "| 節目 | Feature | 工数（日） |", "|---|---|---|"]
    for name, fs in groups:
        known = [f["effort_days"] for f in fs if "effort_days" in f]
        effort = f"{sum(known):g}" + ("" if len(known) == len(fs) else f"（{len(fs) - len(known)}件は未記入）")
        lines.append(f"| {name} | {', '.join(f['feature_id'] for f in fs) or '—'} | {effort if fs else '—'} |")

    lows = [f"境目 {b['feature_id']}：{b['basis']}（扱い：{b.get('low_handling')}。上げるには：{b.get('raise_by')}）"
            for b in data.get("boundaries") or [] if b["confidence"] == "low"]
    lows += [f"線 {lk['id']}（{lk['from']}→{lk['to']}、{lk['kind']}）：上げるには：{lk.get('raise_by')}"
             for lk in data["links"] if lk["confidence"] == "low"
             and owner.get(lk["from"]) and owner.get(lk["to"]) and owner[lk["from"]] != owner[lk["to"]]]
    lines += ["", f"## 自信の低い所（{len(lows)}件）", ""]
    lines += [f"- {x}" for x in lows[:LOW_SHOWN]] or ["- なし"]
    if len(lows) > LOW_SHOWN:
        lines.append(f"- ほか{len(lows) - LOW_SHOWN}件（線の一覧を見る）")
    order = {f["feature_id"]: f["order"] for f in features}
    strong = [(a, b) for (a, b), s in sorted(pair_strengths(catalog, data).items()) if s == "strong"]
    lines += ["", f"## 関係の強い Feature の組（{len(strong)}組。同じ節目に置き、着手順を近づける）", ""]
    lines += [f"- {a}（順{order[a]}）・{b}（順{order[b]}）" for a, b in strong] or ["- なし"]
    rated = {b["feature_id"] for b in data.get("boundaries") or []}
    unrated = [f["feature_id"] for f in features if f["feature_id"] not in rated]
    if unrated:
        lines += ["", f"境目の自信を評価していない Feature（{len(unrated)}件。高とはみなさない）：{', '.join(unrated)}"]
    lines += ["", "## 人に決めてほしい問い", ""]
    lines += [f"{i}. {q}" for i, q in enumerate(data.get("questions") or [], 1)] or ["- なし"]
    return lines


# ---------- 別の目による確かめ（catalog-links --check-pack・--apply-check） ----------

_LOWER = {"high": "medium", "medium": "low", "low": "low"}


# 承認した版の記録（ledger/catalog_links.yaml）に写す線の項目。作った側の理由（出どころ・自信・raise_by・note・別の目の結果）は
# 写さない：台帳は git で管理し、investigator は git show で読める（取り直しの確かめで、前の版の理由が見える）。画面に要るのはこれだけ
APPROVED_LINK_FIELDS = ("id", "from", "to", "part", "kind", "strength")


def approved_links_copy(data: dict) -> list[dict]:
    """承認した版の記録に写す線（APPROVED_LINK_FIELDS だけ）。"""
    return [{k: lk[k] for k in APPROVED_LINK_FIELDS if k in lk} for lk in data["links"]]


def check_items(data: dict, catalog: dict) -> list[dict]:
    """別の目に確かめさせる項目：自信が medium・low の境目と線。作った側の理由（basis・raise_by・出どころ・自信・note）は含めない。
    各項目は {id, question, facts}。facts は、確かめる対象を特定するための事実（機能一覧の担当と要件・線の両端）だけ。"""
    features = {f["feature_id"]: f for f in catalog["features"]}
    bundled = {}
    for f in catalog["features"]:
        if f["scope"] == "bundled":
            bundled.setdefault(f["bundled_into"], []).append(f["feature_id"])
    items = []
    for b in data.get("boundaries") or []:
        if b["confidence"] == "high":
            continue
        f = features[b["feature_id"]]
        facts = [f"Feature {f['feature_id']}（{f['title']}）",
                 f"実装する設計要素：{', '.join(f['implements']) or 'なし'}",
                 f"後から足す設計要素（extends）：{', '.join(f.get('extends') or []) or 'なし'}",
                 f"使う設計要素（uses）：{', '.join(f['uses']) or 'なし'}",
                 f"要件：{', '.join(f.get('source_requirements') or []) or 'なし'}",
                 f"AC：{', '.join(f.get('acceptance_criteria') or []) or 'なし'}"]
        if bundled.get(f["feature_id"]):
            facts.append(f"束ねた機能：{', '.join(sorted(bundled[f['feature_id']]))}")
        items.append({"id": f["feature_id"], "facts": facts,
                      "question": "このFeatureは、自分のACを、他のFeatureの本物の実装なしに（作り物のデータ・部品で）閉じられるか。"
                                  "境目が、設計書の要素・節の区切りに沿っているか"})
    for lk in data["links"]:
        if lk["confidence"] == "high":
            continue
        facts = [f"{lk['from']} → {lk['to']}（種類：{lk['kind']}）"] + ([f"要素の一部：{lk['part']}"] if lk.get("part") else [])
        items.append({"id": lk["id"], "facts": facts,
                      "question": f"設計書の本文で、{lk['from']} が {lk['to']} に、この種類で依存すると言えるか"})
    return items


def render_check_pack(items: list[dict]) -> str:
    """investigator への依頼文。判定の語彙は答えの Schema から作る（語彙を2か所に持たない）。"""
    vocab = load_schema("feature_links_check")["properties"]["answers"]["items"]["properties"]["verdict"]
    lines = [
        "# 機能一覧の分け方・依存の線の確かめ",
        "",
        "次の項目のそれぞれが、設計書（docs/ の要件定義・基本設計・詳細設計）で成り立つかを、設計書を読んで確かめてください。",
        "作った側の理由・自信は渡していません。この依頼にある事実と、設計書だけで判断してください。",
        "成果物・記録は書き換えないでください。答えは、下の形の YAML だけを返してください（説明の文を前後に付けない）。",
        "",
        f"判定（verdict）は、次の{len(vocab['enum'])}語のどれか1つを、表記どおりに書く：",
        "",
    ]
    lines += [f"- `{v}`" for v in vocab["enum"]]
    lines += ["", f"（{vocab['description']}）", "",
              "evidence には、根拠の文書のパスと節・表の行を書く。cannot_tell のときは、探した所を書く。", "",
              "```yaml", "answers:"]
    lines += [f"  - id: {it['id']}\n    verdict: <判定>\n    evidence: [<文書のパスと節>]" for it in items]
    lines += ["```", "", "## 項目", ""]
    for it in items:
        lines += [f"### {it['id']}", "", *[f"- {x}" for x in it["facts"]], "", f"問い：{it['question']}", ""]
    return "\n".join(lines)


def apply_check(data: dict, answer: dict, items: list[dict]) -> tuple[list[str], list[str]]:
    """答えを線の一覧に当てる（data を書き換える）。does_not_hold は自信を1段下げる（low は low のまま）。
    (直すもの〈当てられない理由〉, 結果の報告) を返す。直すものがあれば data は変えない。"""
    errors = validate_against_schema(answer, "feature_links_check", "answer")
    if errors:
        return errors, []
    asked = [it["id"] for it in items]
    got = [a["id"] for a in answer["answers"]]
    if sorted(got) != sorted(asked):
        missing, extra = sorted(set(asked) - set(got)), sorted(set(got) - set(asked))
        dup = sorted({i for i in got if got.count(i) > 1})
        return [f"答えの項目が、依頼の項目と一致しません（無い：{', '.join(missing) or '—'}／余分：{', '.join(extra) or '—'}"
                f"／重複：{', '.join(dup) or '—'}）。線の一覧を依頼の後に変えたなら、依頼を作り直す"], []
    targets = {lk["id"]: lk for lk in data["links"]} | {b["feature_id"]: b for b in data.get("boundaries") or []}
    report = []
    for a in answer["answers"]:
        t = targets[a["id"]]
        before = t["confidence"]
        t["independent_check"] = {"verdict": a["verdict"], "evidence": a["evidence"], "before": before}
        if a["verdict"] == "does_not_hold":
            t["confidence"] = _LOWER[before]
            report.append(f"{a['id']}：食い違い。自信を {before} → {t['confidence']}"
                          + ("（既に low。扱いを見直す）" if before == "low" else ""))
        elif a["verdict"] == "cannot_tell":
            report.append(f"{a['id']}：設計書から判断できない（自信は {before} のまま。raise_by の確かめ方を見直す）")
    return [], report


# ---------- 設計書の表から線を拾う（catalog-links --draft） ----------

def non_element_prefixes() -> set[str]:
    """設計要素でない ID の記号（REQ・AC・TBD・FU・DEV など）。正本は ledger_rules.yaml の id_schemes。"""
    schemes = load_rules()["id_schemes"]
    prefixes = {s["prefix"].rstrip("-") for s in (schemes.get("inherited") or []) + (schemes.get("new") or [])}
    return {p for p in prefixes if re.fullmatch(r"[A-Z]+", p)}


def cell_references(cell: str, elements: set[str] | None) -> tuple[list[tuple[str, bool]], list[str]]:
    """欄の中の設計要素の参照を (ID, 広い書き方か) で返す。2つ目は、読めなかった書き方（展開できない範囲・「全 X」）。
    elements（機能一覧の設計要素）を渡すと、そこに無い ID は除き、「全 X」をその記号の全要素に展開する。"""
    refs: list[tuple[str, bool]] = []
    unread: list[str] = []
    skip = non_element_prefixes()
    for m in _REF.finditer(cell):
        prefix, start, end = m.group(1), int(m.group(2)), m.group(3)
        if prefix in skip:
            continue
        if end is None:
            refs.append((f"{prefix}-{start:03d}", False))
        elif 0 <= int(end) - start <= MAX_RANGE:
            refs += [(f"{prefix}-{n:03d}", True) for n in range(start, int(end) + 1)]
        else:
            unread.append(m.group(0))
    for m in _ALL_OF_KIND.finditer(cell):
        if m.group(1) in skip:
            continue
        if elements is None:
            unread.append(m.group(0))
        else:
            refs += [(e, True) for e in sorted(elements) if e.startswith(m.group(1) + "-")]
    if elements is not None:
        refs = [(e, broad) for e, broad in refs if e in elements]
    return refs, unread


def table_links(path: Path, rel: str, elements: set[str] | None) -> tuple[list[dict], list[str], list[str]]:
    """1つの文書の表から、契約の列（DEPENDENCY_COLUMNS）にある線を拾う。
    (線の候補, 読んだ表〈「文書：見出し：列」〉, 読めなかった書き方) を返す。行の先頭の欄が設計要素の ID の行だけを読む。"""
    found: list[dict] = []
    tables: list[str] = []
    unread: list[str] = []
    heading = ""
    columns: dict[int, str] | None = None
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line.startswith("#"):
            heading = line.lstrip("#").strip()
        if not line.startswith("|"):
            columns = None
            continue
        cells = _cells(line)
        if columns is None:
            columns = {i: c for i, c in enumerate(cells) if c in DEPENDENCY_COLUMNS}
            tables += [f"{rel}：{heading}：{c}" for c in columns.values()]
            continue
        if not columns or not cells or not ELEMENT_ID.match(cells[0]):
            continue
        row = cells[0]
        for i, col in columns.items():
            if i >= len(cells):
                continue
            refs, bad = cell_references(cells[i], elements)
            unread += [f"{rel}：{heading}：{row} の「{col}」：{b}" for b in bad]
            for other, broad in refs:
                frm, to = (row, other) if DEPENDENCY_COLUMNS[col]["direction"] == "row_uses_cell" else (other, row)
                if frm != to:
                    found.append({"from": frm, "to": to, "map_kind": DEPENDENCY_COLUMNS[col]["map_kind"], "source": {
                        "type": "table", "doc": rel, "where": f"{heading} の {row} の行（{col}）", "broad": broad}})
    return found, tables, unread


def draft_links(docs: list[tuple[Path, str]], elements: set[str] | None) -> tuple[dict, list[str], list[str]]:
    """文書の表から線の一覧の下書きを作る。同じ向きの線は1本にまとめ、出どころを並べる。
    自信は、表だけが出どころなので medium（本文で確かめるまで high にしない）。種類は calls（分からない線は
    いちばん強い順番の制約を置き、確かめて緩める）、強さは required。
    (下書き, 読んだ表, 読めなかった書き方) を返す。"""
    merged: dict[tuple[str, str], list[dict]] = {}
    map_kinds: dict[tuple[str, str], set[str]] = {}
    tables: list[str] = []
    unread: list[str] = []
    for path, rel in docs:
        found, t, u = table_links(path, rel, elements)
        tables += t
        unread += u
        for f in found:
            sources = merged.setdefault((f["from"], f["to"]), [])
            if f["source"] not in sources:
                sources.append(f["source"])
            map_kinds.setdefault((f["from"], f["to"]), set()).add(f["map_kind"])
    links = []
    for n, ((frm, to), sources) in enumerate(sorted(merged.items()), 1):
        for s in sources:
            if not s["broad"]:
                s.pop("broad")
        link = {"id": f"DEP-{n:03d}", "from": frm, "to": to, "kind": "calls", "strength": "required",
                "sources": sources, "confidence": "medium",
                "raise_by": "本文（処理詳細設計・画面設計など）で、この依存が書かれているかを確かめる"
                            + ("。広い書き方から拾った線" if all(s.get("broad") for s in sources) else "")}
        if len(map_kinds[(frm, to)]) == 1:   # 2つの列から別の種類で拾った線は、確かめて決める（付けない）
            link["map_kind"] = next(iter(map_kinds[(frm, to)]))
        links.append(link)
    return {"links": links}, tables, unread


# ---------- 連携の地図への引き渡し（catalog-links --map-candidates・import-map） ----------


def _covered(link: dict, kind: str, cmap_links: list[dict]) -> bool:
    """地図に、同じ種類で、線の両端を含む組があるか（除外した組も、人が判断したものとして含める）。"""
    return any(m["kind"] == kind and link["from"] in m["from"] and link["to"] in m["to"] for m in cmap_links)


def map_candidates(catalog: dict, data: dict, cmap_links: list[dict]) -> tuple[list[dict], list[str]]:
    """線の一覧のうち、Feature をまたぐ replaceable の線と shared_state の線を、連携の地図の組の候補にする
    （単体では作り物で代えるか、単体で確かめられないため、結合テストで本物をつなぐ）。地図に既にある組は除く。
    (地図の組の候補〈connection_map.schema.json の links の形。ID は地図の続きの番号〉, 種類を決められない線) を返す。"""
    kinds = link_kinds()
    owner = _owner_of(catalog)
    used = [int(m["id"][4:]) for m in cmap_links]
    next_no = max(used, default=0) + 1
    candidates: list[dict] = []
    undecided: list[str] = []
    for lk in data["links"]:
        a, b = owner.get(lk["from"]), owner.get(lk["to"])
        if not a or not b or a == b:
            continue
        if not (lk["strength"] == "replaceable" or lk["kind"] == "shared_state"):
            continue
        options = kinds[lk["kind"]]["map_kinds"]
        kind = options[0] if len(options) == 1 else lk.get("map_kind")
        if kind is None:
            if options:
                undecided.append(f"{lk['id']}（{lk['from']} → {lk['to']}、種類 {lk['kind']}）：map_kind を"
                                 f" {'・'.join(options)} のどれかに決める")
            continue
        if _covered(lk, kind, cmap_links):
            continue
        candidates.append({"id": f"LNK-{next_no:03d}", "kind": kind, "from": [lk["from"]], "to": [lk["to"]],
                           "description": f"{lk['id']}（{a} → {b}。{lk['kind']}・{lk['strength']}）から。"
                                          "何を確かめるつなぎ目かを書き直す"})
        next_no += 1
    return candidates, undecided
