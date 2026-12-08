"""報告のSchemaの固定語彙（enum）が、その報告を書くエージェントへの指示（定義・Skill・ledger.pyが作る依頼文）に、
そのまま列挙されていること。

SchemaのenumとSkillの指示文が同じ固定語彙を別々に持つと、必ず食い違う（CLAUDE.md）。エージェントは指示文に
無い語（`high`・`info` 等）を選び、報告の取り込みがSchema違反で止まった（4回以上再発）。指示文に、Schemaの語を
1つずつ、表記どおりに埋め込んであることを確かめる。新しい報告のSchemaや項目を足したら、SPECS にも足す。
"""
import ast
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCHEMAS = ROOT / "tools" / "schemas"
LEDGER = ROOT / "tools" / "ledger.py"
_STRUCTURAL = {"properties", "items", "$defs", "definitions", "allOf", "anyOf", "oneOf", "then", "if", "else"}

WORKER_DOCS = [".claude/skills/task-execution/SKILL.md", ".claude/skills/test-implementation/SKILL.md"]
# (Schema, 項目のパス, 指示の出どころ)。出どころは、文書（`語` の形で探す）か、"ledger.py:<関数名>"（依頼文を作る関数。"語" で探す）
SPECS = [
    ("report", "status", [".claude/skills/task-execution/SKILL.md"]),
    ("report", "checklist_results/status", [".claude/skills/task-execution/SKILL.md"]),
    ("report", "checklist_results/evidence/type", [".claude/skills/task-execution/SKILL.md"]),
    ("report", "problems/severity", [".claude/skills/task-execution/SKILL.md"]),
    ("report", "problems/severity", [".claude/skills/test-implementation/SKILL.md"]),
    ("report", "findings/type", [".claude/skills/task-execution/SKILL.md"]),
    ("report", "findings/type", [".claude/skills/test-implementation/SKILL.md"]),
    ("review_report", "findings/type", [".claude/agents/feature-reviewer.md"]),
    ("review_report", "findings/severity", [".claude/agents/feature-reviewer.md"]),
    ("review_report", "overall_judgment", [".claude/agents/feature-reviewer.md"]),
    ("adversary_report", "finding/kind", [".claude/agents/plan-adversary.md"]),
    ("adversary_report", "finding/severity", [".claude/agents/plan-adversary.md"]),
    ("quality_report", "finding/kind", [".claude/agents/implementation-quality-reviewer.md"]),
    ("quality_report", "finding/severity", [".claude/agents/implementation-quality-reviewer.md"]),
    ("test_code_review_report", "finding/kind", [".claude/agents/test-code-adversary.md"]),
    ("test_code_review_report", "finding/severity", [".claude/agents/test-code-adversary.md"]),
    ("reject_check_report", "results/verdict", ["ledger.py:cmd_verify_rejects"]),
    ("failure_review_report", "class", ["ledger.py:_failure_review_prompt"]),
    # 依頼文（fact_check_prompt）は語を Schema から写すので、書く側の手順の Skill に列挙する
    ("fact_check_report", "counterexample_holds", [".claude/skills/claim-verification/SKILL.md"]),
    # 台帳の変異（mutant）は、エージェントでなく ledger.py が状態を書く。人とメインセッションが状態ごとの次の手順を
    # 読む Skill（段7b）に、同じ語を列挙する
    ("mutant", "status", [".claude/skills/coding-authoring/review-and-mutants.md"]),
    ("mutant", "resolution/kind", [".claude/skills/coding-authoring/review-and-mutants.md"]),
    # 計画の側（計画役が書き、import-plan・import-catalog・import-map が取り込むもの）。書く側の指示は、定義か、手順を持つ Skill
    ("test_case", "applicability", [".claude/agents/test-planner.md", ".claude/skills/independent-test-analysis/SKILL.md"]),
    ("test_case", "applicability_reason_type", [".claude/agents/test-planner.md", ".claude/skills/independent-test-analysis/SKILL.md"]),
    ("test_case", "verification_mode", [".claude/skills/independent-test-analysis/SKILL.md"]),
    ("test_case", "integration_kind", [".claude/skills/integration-test-analysis/SKILL.md"]),
    ("test_case", "verification_method", [".claude/skills/integration-test-analysis/SKILL.md"]),
    ("test_case", "risk_level", [".claude/skills/integration-test-analysis/SKILL.md"]),
    ("test_case", "test_level", [".claude/skills/independent-test-analysis/SKILL.md"]),
    ("task", "completion_checks", [".claude/skills/task-planning/SKILL.md"]),
    ("task", "execution_mode", [".claude/skills/task-planning/SKILL.md"]),
    ("task", "test_mode", [".claude/skills/independent-test-analysis/SKILL.md"]),
    ("task", "interface_contract/kind", [".claude/skills/task-planning/SKILL.md"]),
    ("connection_map", "links/kind", [".claude/skills/integration-test-analysis/SKILL.md"]),
    ("connection_map", "links/exclusion/reason_type", [".claude/skills/integration-test-analysis/SKILL.md"]),
    # 機能一覧の手順（準備）は catalog.md。`deferred` は整合確認の表（closing.md）にも書かれている
    ("feature_catalog", "design_elements/scope", [".claude/skills/coding-authoring/catalog.md", ".claude/skills/coding-authoring/closing.md"]),
    ("feature_catalog", "features/scope", [".claude/skills/coding-authoring/catalog.md", ".claude/skills/coding-authoring/closing.md"]),
    # 依存の線の一覧は、メインセッションが catalog.md の手順で書く
    ("feature_links", "links/kind", [".claude/skills/coding-authoring/catalog.md"]),
    ("feature_links", "links/strength", [".claude/skills/coding-authoring/catalog.md"]),
    ("feature_links", "links/sources/type", [".claude/skills/coding-authoring/catalog.md"]),
    ("feature_links", "links/confidence", [".claude/skills/coding-authoring/catalog.md"]),
    ("feature_links", "boundaries/confidence", [".claude/skills/coding-authoring/catalog.md"]),
    ("feature_links", "boundaries/low_handling", [".claude/skills/coding-authoring/catalog.md"]),
    # 優先度の語は、機能一覧の語としては列挙されておらず、setup.md の code-review の強度の列挙に一致して通っている（未解決）
    ("feature_catalog", "features/priority", [".claude/skills/coding-authoring/setup.md"]),
]

# 計画の側のSchemaで、SPECS に入れない enum の項目と、その理由。新しい enum の項目が増えたら、SPECS に足すか、ここに理由を書く
PLAN_SCHEMAS = ["test_case", "task", "connection_map", "feature_catalog", "feature_links", "feature_links_check"]
NOT_WRITTEN_BY_PLANNERS = {
    ("test_case", "viewpoint"): "test_viewpoint_vocabulary.py が検査する",
    ("test_case", "preparation_status"): "ledger.py が書く（計画役の指示に出ない）",
    ("test_case", "execution_result"): "ledger.py が書く（計画役の指示に出ない）",
    ("test_case", "manual_check/result"): "record-check が書く",
    ("test_case", "failure/class"): "record-failure が書く（語彙は failure_review_report の class と同じで、そちらを検査する）",
    ("test_case", "failure/review/status"): "ledger.py が書く",
    ("task", "status"): "計画では draft だけを書く。ほかの状態は ledger.py が書く",
    ("task", "test_side_check/status"): "ledger.py validate が書く",
    ("task", "contract_check/status"): "ledger.py validate が書く",
    ("task", "interface_contract/propertyNames"): "項目名の制約（語彙ではなく構造）",
    ("feature_links", "independent_check/verdict"): "catalog-links --apply-check が答えから写す",
    ("feature_links", "independent_check/before"): "catalog-links --apply-check が書く",
    ("feature_links_check", "answers/verdict"): "investigator への依頼文（render_check_pack）が答えの Schema から語を作る。"
                                                "test_feature_links.py が依頼文に全語があることを確かめる",
}
# 書き手の指示が、まだ語を全部は列挙していない項目。指示（Skill）を直すときに足して、ここから消して SPECS へ移す（直ったのにここに残ると失敗する）。今は無い
KNOWN_GAPS: dict[tuple[str, str], list[str]] = {}


def _enum_nodes(schema: str) -> list[tuple[str, list]]:
    """Schemaの enum を持つ所を、（項目のパス（構造のキーを除いたもの）, enum の値の一覧）で返す。Schemaを歩くのはここだけ。"""
    data = json.loads((SCHEMAS / f"{schema}.schema.json").read_text(encoding="utf-8"))
    found: list[tuple[str, list]] = []

    def walk(node, path):
        if isinstance(node, dict):
            if isinstance(node.get("enum"), list):
                found.append(("/".join(p for p in path if p not in _STRUCTURAL), node["enum"]))
            for k, v in node.items():
                if k != "enum":
                    walk(v, path + [k])
        elif isinstance(node, list):
            for v in node:
                walk(v, path)

    walk(data, [])
    return found


def schema_enum(schema: str, field: str) -> set[str]:
    """Schemaの、項目のパス（構造のキーを除いたもの）がちょうど field の enum の値（複数の定義があれば合わせる）。"""
    return {v for path, values in _enum_nodes(schema) if path == field for v in values if isinstance(v, str)}


def enum_fields(schema: str) -> set[str]:
    """Schemaの、enum を持つ項目のパス（構造のキーを除いたもの）。"""
    return {path for path, _ in _enum_nodes(schema)}


def function_source(name: str) -> str:
    # 実装は ledger.py と、そこから分けたモジュール（ledgerlib/）にある
    for path in [LEDGER, *sorted((LEDGER.parent / "ledgerlib").rglob("*.py"))]:
        source = path.read_text(encoding="utf-8")
        for node in ast.parse(source).body:
            if isinstance(node, ast.FunctionDef) and node.name == name:
                return ast.get_source_segment(source, node) or ""
    raise AssertionError(f"ledger.py・ledgerlib に {name} がありません（SPECSを直す）")


def missing_words(values: set[str], sources: list[str]) -> list[str]:
    missing = []
    for v in sorted(values):
        ok = False
        for src in sources:
            if src.startswith("ledger.py:"):
                text = function_source(src.split(":", 1)[1])
                ok = ok or f'"{v}"' in text or f" {v}（" in text or f"{v}（" in text
            else:
                ok = ok or f"`{v}`" in (ROOT / src).read_text(encoding="utf-8")
        if not ok:
            missing.append(v)
    return missing


@pytest.mark.parametrize("schema,field,sources", SPECS, ids=[f"{s}:{f}:{Path(d[0]).stem}" for s, f, d in SPECS])
def test_every_schema_word_is_listed_in_the_instructions(schema, field, sources):
    values = schema_enum(schema, field)
    assert values, f"{schema} の {field} に enum が見つかりません（SPECSのパスを直す）"
    missing = missing_words(values, sources)
    assert not missing, f"{schema}.{field} の語 {missing} が、{sources} に表記どおり（`語`）書かれていません"


def test_the_checker_reports_a_word_missing_from_the_instructions(tmp_path, monkeypatch):
    """検出が効くことの確認：指示文から1語を消すと、その語が報告される。"""
    doc = tmp_path / "doc.md"
    doc.write_text("`blocking`／`major`", encoding="utf-8")
    monkeypatch.setattr(__import__(__name__), "ROOT", tmp_path)
    assert missing_words({"blocking", "major", "minor"}, ["doc.md"]) == ["minor"]


def test_every_report_schema_with_a_fixed_vocabulary_is_covered():
    """報告のSchema（エージェントが書くもの）に、SPECSに無いenumの項目が増えていないこと。"""
    covered = {(s, f) for s, f, _ in SPECS}
    reports = ["report", "review_report", "adversary_report", "quality_report", "test_code_review_report",
               "reject_check_report", "failure_review_report", "mutant_report", "mutant", "fact_check_report"]
    uncovered = [f"{schema}:{field}" for schema in reports for field in enum_fields(schema) if (schema, field) not in covered]
    assert not uncovered, f"SPECSに無い固定語彙の項目：{sorted(set(uncovered))}"


def test_every_enum_of_the_planning_schemas_is_covered_or_has_a_reason():
    """計画のSchema（計画役が書く）に、SPECS にも理由にも無い enum の項目が増えていないこと。"""
    classified = {(s, f) for s, f, _ in SPECS} | set(NOT_WRITTEN_BY_PLANNERS) | set(KNOWN_GAPS)
    uncovered = sorted(f"{s}:{f}" for s in PLAN_SCHEMAS for f in enum_fields(s) if (s, f) not in classified)
    assert not uncovered, f"SPECS にも NOT_WRITTEN_BY_PLANNERS にも無い計画のSchemaの enum：{uncovered}"


@pytest.mark.parametrize("schema,field", sorted(KNOWN_GAPS), ids=[f"{s}:{f}" for s, f in sorted(KNOWN_GAPS)])
def test_a_known_gap_is_still_a_gap(schema, field):
    """直ったのに KNOWN_GAPS に残っていると失敗する（SPECS へ移す）。"""
    assert missing_words(schema_enum(schema, field), KNOWN_GAPS[(schema, field)]), \
        f"{schema}.{field} の語が全部書かれた。KNOWN_GAPS から SPECS へ移す"


def test_the_classification_lists_have_no_stale_entries():
    """理由の一覧と KNOWN_GAPS が、実在する enum の項目だけを指す（Schema の項目名を変えたときの置き去りを防ぐ）。"""
    existing = {(s, f) for s in PLAN_SCHEMAS for f in enum_fields(s)}
    stale = sorted(f"{s}:{f}" for s, f in [*NOT_WRITTEN_BY_PLANNERS, *KNOWN_GAPS] if (s, f) not in existing)
    assert not stale, f"Schema に無い項目：{stale}"
