# .claude/rules/ の frontmatter が、Claude Code の読み方で意図どおりに読まれるかの検査。
#
# Claude Code は、frontmatter の YAML が読めないとき、エラーを出さずに `paths` が無いものとして
# 扱い、その規則を毎回のセッションで読み込む（公式のメモリーのページ。原因は `claude --debug`
# でだけ見える）。読み取る項目は `paths` だけで、他の項目（`path:` の書き誤りなど）は黙って
# 無視される。どちらも、対象のファイルを開いたときだけ読ませるつもりの規則が、常に読まれる。
#
# `paths` はカンマ区切りの文字列でも読まれるが、ここでは書き方を揃えるため YAML の list に限る。
# この仕組みの規則は、すべて対象のファイルに絞って読ませる。常に読ませる規則を足すときは、
# ALWAYS_LOADED に理由つきで登録する。
import pathlib

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
RULES_DIR = ROOT / ".claude" / "rules"

# 常に読ませる（`paths` を持たない）規則と、その理由。今は無い。
ALWAYS_LOADED: dict[str, str] = {}


def frontmatter_problems(text: str, always_loaded: bool = False) -> list[str]:
    """規則のファイルの本文から、frontmatter の問題を返す。問題が無ければ空。"""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        if always_loaded:
            return []
        return ["先頭に frontmatter（--- で囲んだ paths）が無い。常に読み込まれる"]
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration:
        return ["frontmatter の閉じの --- が無い"]
    try:
        data = yaml.safe_load("\n".join(lines[1:end]))
    except yaml.YAMLError as exc:
        return [f"frontmatter の YAML が読めない（paths が無いものとして常に読み込まれる）：{exc}"]
    if not isinstance(data, dict):
        return ["frontmatter が項目の集まり（マッピング）でない"]
    problems = [f"Claude Code が読まない項目：{key}" for key in data if key != "paths"]
    paths = data.get("paths")
    if always_loaded:
        if paths is not None:
            problems.append("ALWAYS_LOADED に登録したのに paths がある")
        return problems
    if not isinstance(paths, list) or not paths:
        problems.append("paths が、空でない並び（YAML の list）でない")
    elif not all(isinstance(p, str) and p.strip() for p in paths):
        problems.append("paths に、空または文字列でない要素がある")
    return problems


def rule_files() -> list[pathlib.Path]:
    files = sorted(RULES_DIR.rglob("*.md"))
    if not files:
        raise AssertionError(f"規則のファイルが1つも見つからない：{RULES_DIR}")
    return files


@pytest.mark.parametrize("path", rule_files(), ids=lambda p: p.relative_to(RULES_DIR).as_posix())
def test_rule_frontmatter_is_read_as_intended(path: pathlib.Path) -> None:
    name = path.relative_to(RULES_DIR).as_posix()
    text = path.read_text(encoding="utf-8")
    assert frontmatter_problems(text, always_loaded=name in ALWAYS_LOADED) == []


def test_always_loaded_entries_exist() -> None:
    names = {p.relative_to(RULES_DIR).as_posix() for p in rule_files()}
    assert set(ALWAYS_LOADED) <= names


GOOD = '---\npaths:\n  - "**/*.py"\n---\n\n# 規則\n'


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        ("# 規則\n", "frontmatter（--- で囲んだ paths）が無い"),
        ('---\npaths:\n  - "**/*.py"\n\n# 規則\n', "閉じの --- が無い"),
        ('---\npaths:\n  - "**/*.py\n---\n', "YAML が読めない"),
        ("---\n- a\n---\n", "マッピング"),
        ('---\npath:\n  - "**/*.py"\n---\n', "読まない項目：path"),
        ('---\npaths: "**/*.py"\n---\n', "list"),
        ("---\npaths: []\n---\n", "list"),
        ('---\npaths:\n  - ""\n---\n', "空または文字列でない"),
        ("---\npaths:\n  - 3\n---\n", "空または文字列でない"),
    ],
)
def test_frontmatter_problems_rejects(text: str, fragment: str) -> None:
    problems = frontmatter_problems(text)
    assert any(fragment in p for p in problems), problems


def test_frontmatter_problems_accepts_scoped_rule() -> None:
    assert frontmatter_problems(GOOD) == []


def test_always_loaded_rule_without_frontmatter_is_accepted() -> None:
    assert frontmatter_problems("# 規則\n", always_loaded=True) == []
    assert frontmatter_problems(GOOD, always_loaded=True) == ["ALWAYS_LOADED に登録したのに paths がある"]
