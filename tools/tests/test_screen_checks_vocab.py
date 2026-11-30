"""プロジェクト定義書フォームの 1.9「画面の自動検査」の項目名・値・見出しが、それを読む Skill に同じ言葉で書かれているか。

フォーム（tools/project-definition-form.html の SCREEN_CHECKS・SCREEN_CHECK_VALUES）が出力する表を、
integration-test-analysis（確かめ方の選び方）が読み、00-project-setup（Step 1）が古い定義書に同じ形で追記する。
同じ固定の語彙を3か所が別々に持つので、片方だけ変えると、計画役が表を読めなくなる（CLAUDE.md の「SchemaとSkillが同じ語彙を扱う箇所」）。
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FORM = ROOT / "tools" / "project-definition-form.html"
READERS = [
    ROOT / ".claude" / "skills" / "integration-test-analysis" / "SKILL.md",
    ROOT / ".claude" / "skills" / "00-project-setup" / "SKILL.md",
]
HEADING = "画面の自動検査"


def _form_vocab() -> list[str]:
    text = FORM.read_text(encoding="utf-8")
    checks = re.search(r"const SCREEN_CHECKS = \[(.*?)\n\];", text, re.S)
    values = re.search(r"const SCREEN_CHECK_VALUES = \[(.*?)\];", text, re.S)
    assert checks and values, "フォームに SCREEN_CHECKS・SCREEN_CHECK_VALUES が見つからない"
    names = re.findall(r"\['[a-z_]+', '([^']+)'", checks.group(1))
    labels = re.findall(r"\['[a-z]+', '([^']+)'\]", values.group(1))
    assert len(names) == 2 and len(labels) == 2, (names, labels)
    assert f"L.push('### {HEADING}');" in text, "フォームの出力の見出しが変わった"
    return names + labels


def test_readers_use_the_form_vocabulary():
    vocab = _form_vocab()
    for reader in READERS:
        text = reader.read_text(encoding="utf-8")
        missing = [w for w in vocab + [HEADING] if w not in text]
        assert not missing, f"{reader.relative_to(ROOT)} に、フォームの語が無い：{missing}"
