"""機能一覧の依存の線の一覧（feature_links.schema.json）の検査と、種類の語彙の突き合わせ。

自信は根拠の規則（出どころの数と種類）で決めるので、規則に合わない自信を検査が止めることを、
止まる入力と通る入力の対で確かめる。種類ごとの性質の正本（ledger_rules.yaml の feature_link_kinds）と、
Schema の語彙・連携の地図の語彙が食い違わないことも確かめる。
"""
import copy
import json
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from ledgerlib.domain import catalog_links  # noqa: E402


def schema_enum(name: str, *path: str) -> set[str]:
    node = json.loads((ROOT / "tools" / "schemas" / f"{name}.schema.json").read_text(encoding="utf-8"))
    for key in path:
        node = node["items"]["properties"][key] if "items" in node else node["properties"][key]
    return set(node["enum"])


TABLE = {"type": "table", "doc": "docs/設計書.md", "where": "2.1 の表 MOD-XXX の行"}
BODY = {"type": "body", "doc": "docs/処理詳細設計.md", "where": "3.1"}


def link(**over) -> dict:
    base = {"id": "DEP-001", "from": "API-001", "to": "MOD-001", "kind": "calls", "strength": "required",
            "sources": [TABLE, BODY], "confidence": "high"}
    return {**base, **over}


def problems(*links, **extra) -> tuple[list[str], list[str]]:
    return catalog_links.links_problems({"links": list(links), **extra})


# ---- 語彙の突き合わせ ----


def test_rule_table_has_exactly_the_schema_kinds():
    assert set(catalog_links.link_kinds()) == schema_enum("feature_links", "links", "kind")


def test_rule_table_values_are_in_their_vocabularies():
    map_vocab = schema_enum("connection_map", "links", "kind")
    for kind, props in catalog_links.link_kinds().items():
        assert props["order"] in {"strong", "weak", "none"}, kind
        assert props["replaceable"] in {"yes", "hard", "no"}, kind      # 引用符が無いと YAML の真偽値になる
        assert props["verify_at"] in {"unit", "integration"}, kind
        assert set(props["map_kinds"]) <= map_vocab, kind
        assert props["dependency"] in {"uses", "order_only"}, kind


CATALOG_MD = ROOT / ".claude" / "skills" / "coding-authoring" / "catalog.md"


def _md_table(header: str) -> list[list[str]]:
    """catalog.md の、1列目の見出しが header の表の行（見出しと区切りを除く）。各行は欄の文字列。"""
    lines = CATALOG_MD.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(f"| {header} |"))
    rows = []
    for line in lines[start + 2:]:
        if not line.startswith("|"):
            break
        rows.append([c.strip() for c in line.strip("|").split("|")])
    return rows


def test_kind_labels_match_the_kind_table_of_the_skill():
    # 画面に出す名前（規則）と、手順の表（catalog.md）の「何の依存か」が食い違わない。種類の過不足も見る
    rows = {r[0].strip("`"): r[1] for r in _md_table("種類")}
    kinds = catalog_links.link_kinds()
    assert set(rows) == set(kinds)
    for kind, props in kinds.items():
        assert rows[kind].startswith(props["label"]), (kind, props["label"], rows[kind])


def test_strength_and_relation_labels_match_the_skill():
    rules = yaml.safe_load((ROOT / "tools" / "ledger_rules.yaml").read_text(encoding="utf-8"))
    strengths = rules["feature_link_strength_labels"]
    assert set(strengths) == schema_enum("feature_links", "links", "strength")
    text = CATALOG_MD.read_text(encoding="utf-8")
    for value, label in strengths.items():
        assert f"`{value}`（{label}。" in text, value
    relations = rules["feature_pair_relation_labels"]
    assert [r[0] for r in _md_table("関係の強さ")] == [relations[k] for k in ("strong", "medium", "weak")]


def test_the_rule_table_is_read_as_strings():
    rules = yaml.safe_load((ROOT / "tools" / "ledger_rules.yaml").read_text(encoding="utf-8"))
    assert all(isinstance(p["replaceable"], str) for p in rules["feature_link_kinds"].values())


# ---- 自信の規則 ----


def test_a_well_founded_link_passes():
    assert problems(link()) == ([], [])


@pytest.mark.parametrize("over, expected", [
    ({"sources": [TABLE]}, "表と本文の2つの出どころがありません"),                          # 表だけで high
    ({"sources": [BODY, BODY]}, "表と本文の2つの出どころがありません"),                    # 本文だけで high
    ({"sources": [TABLE, {**BODY, "broad": True}]}, "表と本文の2つの出どころがありません"),  # 本文が広い書き方
    ({"confidence": "medium", "sources": [], "raise_by": "3.1 を読む"}, "出どころがありません"),
    ({"confidence": "medium", "sources": [TABLE]}, "raise_by"),
    ({"confidence": "low", "sources": []}, "raise_by"),
])
def test_confidence_against_its_sources(over, expected):
    errors, _ = problems(link(**over))
    assert any(expected in e for e in errors), errors


@pytest.mark.parametrize("over", [
    {"confidence": "medium", "sources": [TABLE], "raise_by": "本文の 3.1 を読む"},
    {"confidence": "medium", "sources": [{**TABLE, "broad": True}], "raise_by": "本文で確かめる"},
    {"confidence": "low", "sources": [], "raise_by": "最初の Feature で試す"},
])
def test_lower_confidence_with_its_reason_passes(over):
    assert problems(link(**over))[0] == []


# ---- 種類と強さ・決定待ち ----


def test_extends_base_cannot_be_replaced():
    errors, _ = problems(link(kind="extends_base", strength="replaceable"))
    assert any("代えられません" in e for e in errors), errors
    assert problems(link(kind="extends_base"))[0] == []


def test_replacing_shared_state_is_warned_not_rejected():
    errors, warnings = problems(link(kind="shared_state", strength="replaceable"))
    assert errors == [] and len(warnings) == 1 and "DEP-001" in warnings[0]
    assert problems(link(kind="calls", strength="replaceable"))[1] == []


@pytest.mark.parametrize("over, expected", [
    ({"kind": "decision_wait", "to": "MOD-001"}, "TBD-*・DEC-*"),
    ({"kind": "calls", "to": "TBD-001"}, "decision_wait にする"),
    ({"to": "API-001"}, "同じ要素"),
])
def test_link_ends_must_fit_the_kind(over, expected):
    errors, _ = problems(link(**over))
    assert any(expected in e for e in errors), errors


def test_a_decision_wait_on_a_tbd_passes():
    assert problems(link(kind="decision_wait", to="TBD-001"))[0] == []


def test_duplicate_ids_and_schema_errors_are_rejected():
    errors, _ = problems(link(), link(**{"from": "API-002"}))
    assert any("重複" in e for e in errors), errors
    errors, _ = problems(link(kind="uses"))                           # 語彙の外
    assert errors and "kind" in errors[0]


# ---- 作り物のデータ ----


def fake(**over) -> dict:
    return {"links": ["DEP-001"], "shape_source": "docs/処理詳細設計.md 5.2", "made_by": "FUNC-001",
            "used_by": ["FUNC-002"], **over}


def test_a_fake_must_point_at_an_existing_replaceable_link():
    errors, _ = problems(link(strength="replaceable"), fakes=[fake()])
    assert errors == []
    errors, _ = problems(link(), fakes=[fake()])
    assert any("replaceable ではありません" in e for e in errors), errors
    errors, _ = problems(link(strength="replaceable"), fakes=[fake(links=["DEP-009"])])
    assert any("DEP-009" in e for e in errors), errors


# ---- 機能一覧との突き合わせ ----


CATALOG = {
    "design_elements": [{"id": "API-001", "title": "a", "scope": "in_scope"}, {"id": "MOD-001", "title": "m", "scope": "in_scope"}],
    "features": [
        {"feature_id": "FUNC-001", "title": "f1", "scope": "in_scope", "implements": ["MOD-001"], "uses": []},
        {"feature_id": "FUNC-002", "title": "f2", "scope": "in_scope", "implements": ["API-001"], "uses": ["MOD-001"]},
        {"feature_id": "FUNC-003", "title": "f3", "scope": "deferred", "implements": [], "uses": []},
    ],
}


def test_references_are_checked_against_the_catalog():
    data = {"links": [link(strength="replaceable"), link(id="DEP-002", to="TBD-001", kind="decision_wait")],
            "fakes": [fake()], "boundaries": [{"feature_id": "FUNC-002", "confidence": "high", "basis": "設計書 2.1"}]}
    assert catalog_links.links_problems(data, CATALOG)[0] == []
    broken = copy.deepcopy(data)
    broken["links"][0]["to"] = "MOD-099"
    broken["fakes"][0]["used_by"] = ["FUNC-003"]
    broken["boundaries"][0]["feature_id"] = "FUNC-009"
    errors, _ = catalog_links.links_problems(broken, CATALOG)
    assert any("MOD-099" in e for e in errors) and any("FUNC-003" in e for e in errors) \
        and any("FUNC-009" in e for e in errors), errors


def test_a_low_boundary_needs_its_handling():
    data = {"links": [], "boundaries": [{"feature_id": "FUNC-002", "confidence": "low", "basis": "AI の判断"}]}
    errors, _ = catalog_links.links_problems(data)
    assert errors and "low_handling" in " ".join(errors)
    data["boundaries"][0].update(low_handling="ask_user", raise_by="ユーザーに聞く")
    assert catalog_links.links_problems(data)[0] == []


# ---- 別の目による確かめ（check_items・render_check_pack・apply_check） ----


BASIS = "作った側だけが知る理由の文"


def checked_data() -> dict:
    return {
        "links": [link(id="DEP-001", **{"from": "API-001", "to": "MOD-001"}),                       # high：確かめない
                  link(id="DEP-002", **{"from": "SCR-001", "to": "API-001", "confidence": "medium",
                                        "sources": [TABLE], "raise_by": BASIS, "note": BASIS})],
        "boundaries": [{"feature_id": "FUNC-001", "confidence": "high", "basis": BASIS},
                       {"feature_id": "FUNC-002", "confidence": "medium", "basis": BASIS, "raise_by": BASIS}],
    }


def test_only_medium_and_low_items_are_asked_without_the_reasons():
    items = catalog_links.check_items(checked_data(), three_features())
    assert [it["id"] for it in items] == ["FUNC-002", "DEP-002"]
    pack = catalog_links.render_check_pack(items)
    assert BASIS not in pack and "docs/設計書.md" not in pack and "medium" not in pack
    assert "実装する設計要素：API-001" in pack and "SCR-001 → API-001（種類：calls）" in pack


def test_the_pack_lists_the_verdict_words_of_the_answer_schema():
    pack = catalog_links.render_check_pack(catalog_links.check_items(checked_data(), three_features()))
    for word in schema_enum("feature_links_check", "answers", "verdict"):
        assert f"- `{word}`" in pack
    assert "  - id: DEP-002\n    verdict: <判定>" in pack


def answer(*pairs_) -> dict:
    return {"answers": [{"id": i, "verdict": v, "evidence": ["docs/x.md 3.1"]} for i, v in pairs_]}


def test_a_disagreement_lowers_the_confidence_one_step_and_is_recorded():
    data = checked_data()
    items = catalog_links.check_items(data, three_features())
    errors, report = catalog_links.apply_check(data, answer(("FUNC-002", "does_not_hold"), ("DEP-002", "holds")), items)
    assert errors == []
    assert data["boundaries"][1]["confidence"] == "low" and data["links"][1]["confidence"] == "medium"
    assert data["boundaries"][1]["independent_check"] == {"verdict": "does_not_hold", "evidence": ["docs/x.md 3.1"],
                                                          "before": "medium"}
    assert report == ["FUNC-002：食い違い。自信を medium → low"]
    # low に下がった境目は、扱い（low_handling）が要る
    assert any("low_handling" in e for e in catalog_links.links_problems(data)[0])


def test_cannot_tell_keeps_the_confidence():
    data = checked_data()
    items = catalog_links.check_items(data, three_features())
    _, report = catalog_links.apply_check(data, answer(("FUNC-002", "cannot_tell"), ("DEP-002", "cannot_tell")), items)
    assert [b["confidence"] for b in data["boundaries"]] == ["high", "medium"] and data["links"][1]["confidence"] == "medium"
    assert len(report) == 2 and all("判断できない" in r for r in report)


@pytest.mark.parametrize("ans, expected", [
    (answer(("FUNC-002", "holds")), "無い：DEP-002"),
    (answer(("FUNC-002", "holds"), ("DEP-002", "holds"), ("DEP-001", "holds")), "余分：DEP-001"),
    (answer(("FUNC-002", "holds"), ("DEP-002", "holds"), ("DEP-002", "holds")), "重複：DEP-002"),
    (answer(("FUNC-002", "agree"), ("DEP-002", "holds")), "verdict"),
])
def test_an_answer_that_does_not_match_the_pack_changes_nothing(ans, expected):
    data = checked_data()
    before = copy.deepcopy(data)
    errors, _ = catalog_links.apply_check(data, ans, catalog_links.check_items(data, three_features()))
    assert errors and expected in errors[0], errors
    assert data == before


# ---- 機能一覧に写して確かめる（catalog_link_findings） ----


def three_features() -> dict:
    """FUNC-001（土台 MOD-001）→ FUNC-002（API-001。MOD-001 を使う）→ FUNC-003（画面 SCR-001。API-001 を使う）。"""
    return {
        "stages": [{"id": "STG-01", "name": "土台", "goal": "g", "check": "c"},
                   {"id": "STG-02", "name": "画面", "goal": "g", "check": "c"}],
        "design_elements": [{"id": e, "title": e, "scope": "in_scope"} for e in ("MOD-001", "API-001", "SCR-001")],
        "features": [
            {"feature_id": "FUNC-001", "title": "f1", "scope": "in_scope", "order": 1, "stage": "STG-01", "priority": "high",
             "effort_days": 2, "implements": ["MOD-001"], "uses": []},
            {"feature_id": "FUNC-002", "title": "f2", "scope": "in_scope", "order": 2, "stage": "STG-01", "priority": "high",
             "effort_days": 1.5, "implements": ["API-001"], "uses": ["MOD-001"]},
            {"feature_id": "FUNC-003", "title": "f3", "scope": "in_scope", "order": 3, "stage": "STG-02", "priority": "low",
             "implements": ["SCR-001"], "uses": ["API-001"]},
        ],
    }


# ---- 連携の地図への引き渡し（map_candidates・map_kind） ----


def candidates(*links, cmap=()):
    return catalog_links.map_candidates(three_features(), {"links": list(links)}, list(cmap))


def test_only_crossing_replaceable_and_shared_state_links_become_candidates():
    got, undecided = candidates(
        link(id="DEP-001", **{"from": "SCR-001", "to": "API-001", "strength": "replaceable", "map_kind": "screen_api"}),
        link(id="DEP-002", **{"from": "API-001", "to": "MOD-001"}),                                        # required の calls：出ない
        link(id="DEP-003", **{"from": "API-001", "to": "MOD-001", "kind": "shared_state"}),                # required でも出る
        link(id="DEP-004", **{"from": "SCR-001", "to": "API-001", "kind": "data", "strength": "replaceable"}))
    assert undecided == []
    assert [(c["id"], c["kind"], c["from"], c["to"]) for c in got] == [
        ("LNK-001", "screen_api", ["SCR-001"], ["API-001"]),
        ("LNK-002", "state_overlap", ["API-001"], ["MOD-001"]),
        ("LNK-003", "data_flow", ["SCR-001"], ["API-001"])]
    assert got[0]["description"].startswith("DEP-001（FUNC-003 → FUNC-002。calls・replaceable）")


def test_a_link_inside_one_feature_is_not_a_candidate():
    catalog = three_features()
    catalog["features"][1]["implements"] = ["API-001", "SCR-001"]
    catalog["features"][2]["implements"] = []
    lk = link(**{"from": "SCR-001", "to": "API-001", "kind": "shared_state"})
    assert catalog_links.map_candidates(catalog, {"links": [lk]}, []) == ([], [])


def test_a_calls_link_without_map_kind_is_undecided_not_guessed():
    got, undecided = candidates(link(**{"from": "SCR-001", "to": "API-001", "strength": "replaceable"}))
    assert got == [] and len(undecided) == 1 and "DEP-001" in undecided[0] and "screen_api・shared_component" in undecided[0]


def test_a_pair_already_in_the_map_is_not_repeated_and_numbering_continues():
    lk = link(**{"from": "SCR-001", "to": "API-001", "kind": "data", "strength": "replaceable"})
    in_map = {"id": "LNK-007", "kind": "data_flow", "from": ["SCR-001", "SCR-002"], "to": ["API-001"], "description": "d",
              "exclusion": {"reason_type": "unit_tested", "reason": "UT-001"}}
    assert candidates(lk, cmap=[in_map]) == ([], [])          # 除外した組も、人が判断したものとして含める
    other_kind = {**in_map, "kind": "screen_api"}
    got, _ = candidates(lk, cmap=[other_kind])
    assert [c["id"] for c in got] == ["LNK-008"]


@pytest.mark.parametrize("over, expected", [
    ({"map_kind": "data_flow"}, "screen_api・shared_component"),
    ({"kind": "extends_base", "map_kind": "screen_api"}, "地図の組にならない種類"),
])
def test_map_kind_must_be_one_of_the_kinds_map_kinds(over, expected):
    errors, _ = problems(link(**over))
    assert any("map_kind" in e and expected in e for e in errors), errors
    assert problems(link(map_kind="shared_component")) == ([], [])


def findings(*links, **extra):
    return catalog_links.catalog_link_findings(three_features(), {"links": list(links), **extra})


def test_links_already_in_uses_give_nothing():
    assert findings(link(**{"from": "API-001", "to": "MOD-001"}), link(id="DEP-002", **{"from": "SCR-001", "to": "API-001"})) == ([], [])


def test_a_required_link_missing_from_uses_is_an_error():
    errors, _ = findings(link(**{"from": "SCR-001", "to": "MOD-001"}))
    assert len(errors) == 1 and "FUNC-003 の uses に MOD-001 がありません" in errors[0]


def test_a_link_inside_one_feature_is_not_a_dependency():
    c = three_features()
    c["design_elements"].append({"id": "MOD-002", "title": "m", "scope": "in_scope"})
    c["features"][0]["implements"].append("MOD-002")
    assert catalog_links.catalog_link_findings(c, {"links": [link(**{"from": "MOD-001", "to": "MOD-002"})]}) == ([], [])


def test_a_replaceable_link_needs_a_fake_and_is_reported_as_lost():
    replaceable = link(**{"from": "SCR-001", "to": "MOD-001", "strength": "replaceable"})
    errors, _ = findings(replaceable)
    assert any("fakes" in e for e in errors), errors
    errors, warnings = findings(replaceable, fakes=[{"links": ["DEP-001"], "shape_source": "s", "made_by": "FUNC-001",
                                                     "used_by": ["FUNC-003"]}])
    assert errors == [] and len(warnings) == 1 and "写すと消える線" in warnings[0] and "連携の地図の候補" in warnings[0]


def test_a_shared_state_link_is_reported_as_lost():
    # FUNC-003（SCR-001）は MOD-001 を uses に持たない
    errors, warnings = findings(link(**{"from": "SCR-001", "to": "MOD-001", "kind": "shared_state"}))
    assert errors == [] and len(warnings) == 1 and "shared_state は依存にしない種類" in warnings[0]


@pytest.mark.parametrize("over", [{"kind": "shared_state"}, {"strength": "replaceable"}])
def test_a_link_whose_target_is_in_uses_is_not_lost(over):
    # FUNC-003（SCR-001）は API-001 を uses に持つ：依存として残るので「写すと消える」と言わない
    lk = link(**{"from": "SCR-001", "to": "API-001", **over})
    fakes = [{"links": ["DEP-001"], "shape_source": "s", "made_by": "FUNC-002", "used_by": ["FUNC-003"]}]
    assert findings(lk, fakes=fakes) == ([], [])


def test_an_order_only_link_against_the_order_is_warned():
    # 土台に足す線：FUNC-001（順1）の MOD-001 が、FUNC-003（順3）の SCR-001 を土台にしている
    _, warnings = findings(link(**{"from": "MOD-001", "to": "SCR-001", "kind": "extends_base"}))
    assert len(warnings) == 1 and "FUNC-001（順1）が FUNC-003（順3）より先" in warnings[0]
    _, warnings = findings(link(**{"from": "SCR-001", "to": "MOD-001", "kind": "extends_base"}))
    assert len(warnings) == 1 and "写すと消える線" in warnings[0]


def test_a_high_priority_feature_extending_a_later_or_lower_one_is_warned():
    c = three_features()
    c["features"][0]["extends"] = ["SCR-001"]          # high が、後の節目・low の要素に足す
    _, warnings = catalog_links.catalog_link_findings(c, {"links": []})
    assert len(warnings) == 1 and "FUNC-001（優先度 high）が、FUNC-003（後の節目）" in warnings[0]
    c["features"][0]["priority"] = "medium"            # 必須でない機能なら出さない
    assert catalog_links.catalog_link_findings(c, {"links": []}) == ([], [])


def test_pair_strength_follows_the_rule_table():
    c = three_features()
    calls = link(**{"from": "API-001", "to": "MOD-001"})
    assert catalog_links.pair_strengths(c, {"links": [calls]}) == {("FUNC-001", "FUNC-002"): "medium"}
    two = [calls, link(id="DEP-002", **{"from": "API-001", "to": "MOD-001", "part": "別の部分"})]
    assert catalog_links.pair_strengths(c, {"links": two}) == {("FUNC-001", "FUNC-002"): "strong"}
    data = link(**{"from": "API-001", "to": "MOD-001", "kind": "data"})
    assert catalog_links.pair_strengths(c, {"links": [data]}) == {("FUNC-001", "FUNC-002"): "medium"}
    weak = link(**{"from": "API-001", "to": "MOD-001", "kind": "data", "strength": "replaceable"})
    assert catalog_links.pair_strengths(c, {"links": [weak]}) == {("FUNC-001", "FUNC-002"): "weak"}
    c["features"][2]["extends"] = ["MOD-001"]          # 機能一覧の extends は土台に足す関係
    assert catalog_links.pair_strengths(c, {"links": []}) == {("FUNC-001", "FUNC-003"): "strong"}


def test_a_strong_pair_with_a_low_boundary_is_warned():
    two = [link(**{"from": "API-001", "to": "MOD-001"}), link(id="DEP-002", **{"from": "API-001", "to": "MOD-001", "part": "p"})]
    low = {"feature_id": "FUNC-002", "confidence": "low", "basis": "b", "raise_by": "r", "low_handling": "ask_user"}
    _, warnings = findings(*two, boundaries=[low])
    assert len(warnings) == 1 and "FUNC-001・FUNC-002" in warnings[0] and "分け方を疑う" in warnings[0]
    assert findings(*two, boundaries=[{**low, "confidence": "medium"}])[1] == []


def test_the_summary_has_stages_efforts_lows_unrated_and_questions():
    low_link = link(id="DEP-009", **{"from": "SCR-001", "to": "API-001", "confidence": "low", "sources": [], "raise_by": "試す"})
    data = {"links": [low_link],
            "boundaries": [{"feature_id": "FUNC-002", "confidence": "low", "basis": "AI の判断", "raise_by": "聞く",
                            "low_handling": "ask_user"}, {"feature_id": "FUNC-001", "confidence": "high", "basis": "設計どおり"}],
            "questions": ["最初の節目をどこで区切るか"]}
    lines = catalog_links.links_summary(three_features(), data)
    text = "\n".join(lines)
    assert "| STG-01 土台（到達点：g） | FUNC-001, FUNC-002 | 3.5 |" in lines
    assert "| STG-02 画面（到達点：g） | FUNC-003 | 0（1件は未記入） |" in lines
    assert "## 自信の低い所（2件）" in lines
    assert "- 境目 FUNC-002：AI の判断（扱い：ask_user。上げるには：聞く）" in lines
    assert "- 線 DEP-009（SCR-001→API-001、calls）：上げるには：試す" in lines
    assert "境目の自信を評価していない Feature（1件。高とはみなさない）：FUNC-003" in text
    assert "1. 最初の節目をどこで区切るか" in lines


def test_the_summary_caps_the_low_list():
    lows = [{"feature_id": "FUNC-001", "confidence": "low", "basis": f"b{i}", "raise_by": "r", "low_handling": "enlarge"}
            for i in range(12)]
    lines = catalog_links.links_summary(three_features(), {"links": [], "boundaries": lows})
    assert sum(line.startswith("- 境目") for line in lines) == 10 and "- ほか2件（線の一覧を見る）" in lines
