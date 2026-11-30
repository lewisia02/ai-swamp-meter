"""立場ごとのレビュー（stakeholder-reviewer）が観点を切り替える合図と、呼び出す側の言葉の突き合わせ。

エージェントは、依頼文の「開発担当の立場」か、定義書 1.6 の区分「開発者」で、開発担当の観点に切り替える。
区分の語はフォーム（STK_KINDS）が、合図の語は呼び出す Skill が、別々に持つので、片方だけ変えると、
開発担当のレビューが利用者向けの観点のまま走る（走ったことは分かるが、観点が違うことは分からない）。
"""
import re

import pytest

from conftest import TOOLS_DIR

ROOT = TOOLS_DIR.parent
AGENT = ROOT / ".claude" / "agents" / "stakeholder-reviewer.md"
FORM = TOOLS_DIR / "project-definition-form.html"
SKILLS = ROOT / ".claude" / "skills"
TRIGGER = "開発担当の立場"
DEVELOPER_KIND = "開発者"
# 開発担当の立場でエージェントを呼ぶ手順
DEVELOPER_CALLERS = [
    SKILLS / "basic-design-authoring" / "SKILL.md",
    SKILLS / "detailed-design-authoring" / "SKILL.md",
    SKILLS / "coding-authoring" / "setup.md",
    SKILLS / "coding-authoring" / "decisions.md",
]
# 1.6 の区分から、指定するステークホルダーを選ばせる手順
KIND_READERS = [SKILLS / "basic-design-authoring" / "SKILL.md", SKILLS / "detailed-design-authoring" / "SKILL.md"]


def _switch_sentence() -> str:
    """エージェントの、観点を切り替える条件の文。"""
    text = AGENT.read_text(encoding="utf-8")
    section = text.split("## 見ること", 1)[1].split("\n1. ", 1)[0]
    return section


def test_the_developer_kind_is_a_kind_the_form_has():
    kinds = re.search(r"^const STK_KINDS = \[(.*?)\];", FORM.read_text(encoding="utf-8"), re.M)
    assert kinds, "フォームに STK_KINDS が無い"
    assert DEVELOPER_KIND in re.findall(r"'([^']+)'", kinds.group(1))


def test_the_agent_switches_on_the_trigger_and_the_kind():
    sentence = _switch_sentence()
    assert f"「{TRIGGER}」" in sentence and f"「{DEVELOPER_KIND}」" in sentence, sentence
    assert f"### {TRIGGER}" in AGENT.read_text(encoding="utf-8"), "切り替えた先の観点の節が無い"


@pytest.mark.parametrize("path", DEVELOPER_CALLERS, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_callers_use_the_trigger_the_agent_reads(path):
    line = next((ln for ln in path.read_text(encoding="utf-8").splitlines() if "stakeholder-reviewer" in ln), "")
    following = path.read_text(encoding="utf-8").split(line, 1)[1][:600] if line else ""
    assert TRIGGER in line + following, f"{path.relative_to(ROOT)} の依頼に、エージェントが読む合図「{TRIGGER}」が無い"


@pytest.mark.parametrize("path", KIND_READERS, ids=lambda p: p.parent.name)
def test_skills_pick_the_stakeholder_by_the_kind_the_agent_reads(path):
    assert f"「{DEVELOPER_KIND}」" in path.read_text(encoding="utf-8")
