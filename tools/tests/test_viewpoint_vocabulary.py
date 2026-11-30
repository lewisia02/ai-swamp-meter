"""Test Caseの`viewpoint`（標準テスト観点）の語彙が、Schemaとエージェント・Skillの指示文で一致していること。

SchemaのenumとSkillの指示文が同じ固定語彙を別々に持つと、必ず食い違う。「型・形式」は中点を含む1項目だが、
指示文が観点を「・」で区切って並べると、語中の「・」と区切りの「・」が区別できず、エージェントが「型」「形式」に
分けて書いて`import-plan`に拒否される（繰り返し起きた）。区切りは「／」にそろえ、全項目が区切り文字まで含めて
現れることを見る（「型・形式」が部分文字列として含まれるだけでは通らない）。
"""
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = ROOT / "tools" / "schemas" / "test_case.schema.json"

# 観点を列挙している指示文。列挙の先頭は`正常系`、末尾は`時間`（Schemaのenumの先頭・末尾）
DOCS = [
    ".claude/skills/independent-test-analysis/SKILL.md",
    ".claude/agents/test-planner.md",
    ".claude/skills/integration-test-analysis/SKILL.md",
]


def schema_viewpoints() -> list[str]:
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    return schema["properties"]["viewpoint"]["enum"]


def listed_viewpoints(text: str) -> list[str]:
    """`正常系／…／時間`の形の列挙を取り出し、「／」で分けた項目を返す。"""
    m = re.search(r"正常系／[^|\n）)（(]*?時間", text)
    assert m, "観点を「／」で区切った列挙（正常系／…／時間）が見つかりません"
    return m.group(0).split("／")


def test_schema_enum_has_the_expected_boundaries():
    # 列挙の取り出し（listed_viewpoints）が前提にする先頭・末尾。Schemaの順序を変えたら、ここと指示文を一緒に直す
    values = schema_viewpoints()
    assert values[0] == "正常系" and values[-1] == "時間"
    assert "型・形式" in values          # 中点を含む1項目


@pytest.mark.parametrize("doc", DOCS)
def test_doc_lists_every_schema_viewpoint_with_slash_separators(doc):
    items = listed_viewpoints((ROOT / doc).read_text(encoding="utf-8"))
    assert items == schema_viewpoints(), f"{doc}の観点の列挙が、Schemaのenumと（順序・区切り・表記まで）一致しません"


def test_the_checker_rejects_the_old_dot_separated_form():
    # 検出が効くことの確認（肯定側）：「・」で区切った旧い形は、列挙として取り出せず、Schemaとも一致しない
    old = "正常系・異常系・境界値・Null/Empty・型・形式・状態遷移・組み合わせ・例外・権限・セキュリティ・副作用・冪等性・並行性・時間"
    with pytest.raises(AssertionError):
        listed_viewpoints(old)
