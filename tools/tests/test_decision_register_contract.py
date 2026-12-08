"""設計工程の Skill が作る表の見出し・語彙と、それを列名で読むコードの突き合わせ。

作る側（Skill・文書フレームワーク）と読む側（tools/decisions.py・ledgerlib）が同じ言葉を別々に持つので、片方だけ変えると、
後の工程で読めなくなる（CLAUDE.md の「SchemaとSkillが同じ語彙を扱う箇所」。test_screen_checks_vocab.py と同じ型）。

- 未決事項・意思決定管理表：見出しの行の正本は `.claude/reference/文書フレームワーク.md`「管理表の表の列」。
  その行で作った表を `decisions.read_decisions` が読める。承認区分の語彙と、確認待ちになる値が、決定を登録する Skill にある
- プロジェクト定義書フォームの初期表：管理表の列から、承認の2列を除いた形
- 画面・外部I_F一覧：担当する機能の列の見出し（`catalog.UPSTREAM_OWNER_COLUMN`）が、作る側の requirements-authoring にある
- 依存を書く列（`catalog_links.DEPENDENCY_COLUMNS`）：見出しが、作る側の Skill（下の DEPENDENCY_COLUMN_WRITERS）にあり、
  その見出しで書いた表から `catalog-links --draft` が線を拾う
"""
import re
import sys
from pathlib import Path

import pytest

from conftest import TOOLS_DIR, load_ledger

ROOT = TOOLS_DIR.parent
REFERENCE = ROOT / ".claude" / "reference" / "文書フレームワーク.md"
FORM = TOOLS_DIR / "project-definition-form.html"
SKILLS = ROOT / ".claude" / "skills"
REGISTER_HEADING = "管理表の表の列"
# 決定（DEC-*）を登録する手順を持つ Skill
DECISION_WRITERS = [SKILLS / name / "SKILL.md" for name in
                    ("requirements-authoring", "basic-design-authoring", "detailed-design-authoring")]
# 管理表を作る Skill
REGISTER_CREATOR = SKILLS / "01-requirements" / "SKILL.md"
SCREEN_LIST_WRITER = SKILLS / "requirements-authoring" / "SKILL.md"
# 依存を書く列の見出し → その列を持つ表を作る Skill
DEPENDENCY_COLUMN_WRITERS = {"使う設計要素": SKILLS / "detailed-design-authoring" / "SKILL.md",
                             "呼ぶ画面": SKILLS / "requirements-authoring" / "SKILL.md"}


@pytest.fixture(scope="module")
def decisions():
    sys.path.insert(0, str(TOOLS_DIR))
    try:
        import decisions as mod
    finally:
        sys.path.remove(str(TOOLS_DIR))
    return mod


def _cells(row: str) -> list[str]:
    return [c.strip() for c in row.strip().strip("|").split("|")]


def _reference_headers() -> tuple[list[str], list[str]]:
    """文書フレームワークの「管理表の表の列」の、未決事項・意思決定の見出しの行（列名のリスト）。"""
    text = REFERENCE.read_text(encoding="utf-8")
    section = text.split(f"### {REGISTER_HEADING}", 1)
    assert len(section) == 2, f"文書フレームワークに「{REGISTER_HEADING}」の節が無い"
    rows = [_cells(line) for line in section[1].split("\n### ", 1)[0].splitlines() if line.startswith("| ID |")]
    tbd = [r for r in rows if "内容" in r]
    dec = [r for r in rows if "決定内容" in r]
    assert len(tbd) == 1 and len(dec) == 1, f"見出しの行が、未決事項・意思決定で1行ずつでない：{rows}"
    return tbd[0], dec[0]


def _register(header: list[str], row: dict[str, str]) -> str:
    line = "| " + " | ".join(header) + " |"
    sep = "|" + "---|" * len(header)
    data = "| " + " | ".join(row.get(name, "") for name in header) + " |"
    return f"# 未決事項・意思決定管理表\n\n## 意思決定\n\n{line}\n{sep}\n{data}\n"


def _read(decisions, tmp_path: Path, header: list[str], row: dict[str, str]) -> list[dict]:
    path = tmp_path / "register.md"
    path.write_text(_register(header, row), encoding="utf-8")
    return decisions.read_decisions(path)


ROW = {"ID": "DEC-001", "決定内容": "本文", "理由": "理由", "関連項目": "API-001"}


# --- 管理表の見出しの行（文書フレームワーク ⇔ decisions.py） -------------------------------------------

def test_a_register_made_from_the_reference_header_is_readable(decisions, tmp_path):
    _, dec = _reference_headers()
    row = {**ROW, decisions.KIND_COL: "個別承認", decisions.APPROVAL_COL: "要"}
    got = _read(decisions, tmp_path, dec, row)
    assert [(d["id"], d["kind"], d["approval"]) for d in got] == [("DEC-001", "個別承認", "要")]


def test_the_reader_stops_without_the_approval_column(decisions, tmp_path):
    """必ず反応する入力：承認の列を抜いた見出しは読めない（上のテストが、何でも通しているのではないこと）。"""
    _, dec = _reference_headers()
    with pytest.raises(SystemExit):
        _read(decisions, tmp_path, [c for c in dec if c != decisions.APPROVAL_COL], ROW)


def test_the_reference_header_has_the_columns_the_tools_read(decisions):
    tbd, dec = _reference_headers()
    assert {decisions.KIND_COL, decisions.APPROVAL_COL, "決定日", "決定者", "状態", "置き換え先／元"} <= set(dec)
    assert {"ID", "状態"} <= set(tbd)   # decisions.py list --kind tbd が読む列


def test_the_form_tables_are_the_reference_tables_without_the_approval_columns(decisions):
    form = FORM.read_text(encoding="utf-8")
    form_rows = [_cells(r) for r in re.findall(r"L\.push\('(\| ID \|[^']+)'\);", form)]
    tbd, dec = _reference_headers()
    assert tbd in form_rows, f"フォームの未決事項の初期表が、文書フレームワークの列と違う：{form_rows}"
    assert [c for c in dec if c not in (decisions.KIND_COL, decisions.APPROVAL_COL)] in form_rows, \
        f"フォームの意思決定の初期表が、文書フレームワークの列（承認の2列を除く）と違う：{form_rows}"


def test_the_skill_that_creates_the_register_points_to_the_reference(decisions):
    text = REGISTER_CREATOR.read_text(encoding="utf-8")
    missing = [w for w in (REGISTER_HEADING, decisions.KIND_COL, decisions.APPROVAL_COL) if w not in text]
    assert not missing, f"{REGISTER_CREATOR.relative_to(ROOT)} に無い：{missing}"


# --- 承認区分の語彙と、確認待ちになる値（Skill ⇔ decisions.py） ------------------------------------------

@pytest.mark.parametrize("path", [REFERENCE, *DECISION_WRITERS], ids=lambda p: p.parent.name)
def test_decision_writers_use_the_kinds_the_tool_has(decisions, path):
    text = path.read_text(encoding="utf-8")
    missing = [w for w in (*decisions.KINDS, decisions.KIND_COL, decisions.APPROVAL_COL) if f"`{w}`" not in text and f"「{w}」" not in text]
    assert not missing, f"{path.relative_to(ROOT)} に、承認区分の語が無い：{missing}"


@pytest.mark.parametrize("path", [REFERENCE, *DECISION_WRITERS], ids=lambda p: p.parent.name)
def test_the_value_for_ai_made_decisions_is_read_as_awaiting(decisions, path):
    """AIが決めた決定に書かせる値（`要（…）`）が、確認待ちとして読まれる。読まれない値を書かせると、確認されないまま下流へ渡る。"""
    values = re.findall(r"`(要（[^`]*）)`", path.read_text(encoding="utf-8"))
    assert values, f"{path.relative_to(ROOT)} に、AIが決めた決定に書く値（`要（…）`）が無い"
    not_awaiting = [v for v in values if not decisions.is_awaiting_confirmation("担当判断", v)]
    assert not not_awaiting, f"{path.relative_to(ROOT)} の値が、確認待ちとして読まれない：{not_awaiting}"


def test_the_reference_values_are_read_as_the_reference_says(decisions):
    """文書フレームワークの表が言う読まれ方：`不要`・`要` は確認待ちにならず、承認のコマンドが書く値は判断済み。"""
    text = REFERENCE.read_text(encoding="utf-8")
    assert "`不要`" in text and "`要`" in text
    assert not decisions.is_awaiting_confirmation("担当判断", "不要")
    assert not decisions.is_awaiting_confirmation("個別承認", "要（事後にユーザーへ報告）")   # 確認待ちは担当判断だけ
    for word in ("承認済み（", "保留（", "却下（"):
        assert f"`{word}" in text, f"文書フレームワークに、コマンドが書く値 {word} が無い"
        assert word.startswith(decisions.RESOLVED_PREFIXES)


# --- 人が決定を確かめる場面（Skill ⇔ 文書フレームワーク ⇔ decisions.py pending） -------------------------

CONFIRM_HEADING = "人が決定を確かめる場面"
PHASE_CLOSERS = {"01-requirements": "要件定義", "02-basic-design": "基本設計", "03-detailed-design": "詳細設計"}


def test_the_reference_has_the_section_the_skills_point_to():
    assert f"### {CONFIRM_HEADING}" in REFERENCE.read_text(encoding="utf-8")


@pytest.mark.parametrize("path", DECISION_WRITERS, ids=lambda p: p.parent.name)
def test_review_steps_show_the_unsettled_decisions(path):
    text = path.read_text(encoding="utf-8")
    line = next((ln for ln in text.splitlines() if "decisions.py pending`" in ln), None)
    assert line and CONFIRM_HEADING in line, f"{path.relative_to(ROOT)} のレビューの手順に、確認の一覧（decisions.py pending）が無い"


@pytest.mark.parametrize("skill, phase", PHASE_CLOSERS.items())
def test_phase_closing_checks_the_phase_it_closes(skill, phase):
    text = (SKILLS / skill / "SKILL.md").read_text(encoding="utf-8")
    closing = text.split("## Step 5.", 1)[1]
    assert re.findall(r"decisions\.py pending --phase (\S+?)`", closing) == [phase]


# --- 画面・外部I_F一覧の担当の列（requirements-authoring ⇔ catalog.py） ---------------------------------

@pytest.fixture(scope="module")
def ledger():
    return load_ledger(TOOLS_DIR / "ledger.py")


def test_the_screen_list_writer_names_the_column_the_catalog_reads(ledger):
    text = SCREEN_LIST_WRITER.read_text(encoding="utf-8")
    assert f"「{ledger.UPSTREAM_OWNER_COLUMN}」" in text, \
        f"{SCREEN_LIST_WRITER.relative_to(ROOT)} に、担当の列の見出し「{ledger.UPSTREAM_OWNER_COLUMN}」が無い"


def test_a_table_written_as_the_skill_says_is_read(ledger, tmp_path):
    path = tmp_path / "list.md"
    column = ledger.UPSTREAM_OWNER_COLUMN
    path.write_text(f"| ID | 名前 | {column} |\n|---|---|---|\n| SCR-001 | 一覧 | FUNC-001、FUNC-002 |\n", encoding="utf-8")
    assert ledger._screen_if_list_features(path) == {"SCR-001": {"FUNC-001", "FUNC-002"}}
    path.write_text("| ID | 名前 | 対応機能 |\n|---|---|---|\n| SCR-001 | 一覧 | FUNC-001 |\n", encoding="utf-8")
    assert ledger._screen_if_list_features(path) == {}   # 別の見出しは読めない


# --- 依存を書く列（requirements-authoring・detailed-design-authoring ⇔ catalog_links.py） ----------------

@pytest.fixture(scope="module")
def catalog_links():
    sys.path.insert(0, str(TOOLS_DIR))
    try:
        from ledgerlib.domain import catalog_links as mod
    finally:
        sys.path.remove(str(TOOLS_DIR))
    return mod


def test_every_dependency_column_has_a_writer_and_every_writer_a_column(catalog_links):
    assert set(catalog_links.DEPENDENCY_COLUMNS) == set(DEPENDENCY_COLUMN_WRITERS)


@pytest.mark.parametrize("column", sorted(DEPENDENCY_COLUMN_WRITERS))
def test_the_writer_skill_names_the_dependency_column(column):
    writer = DEPENDENCY_COLUMN_WRITERS[column]
    assert f"「{column}」" in writer.read_text(encoding="utf-8"), \
        f"{writer.relative_to(ROOT)} に、依存を書く列の見出し「{column}」が無い"


@pytest.mark.parametrize("column, row, cell, expected", [
    ("使う設計要素", "MOD-002", "MOD-001、API-001", [("MOD-002", "MOD-001"), ("MOD-002", "API-001")]),
    ("呼ぶ画面", "API-001", "SCR-001・SCR-002", [("SCR-001", "API-001"), ("SCR-002", "API-001")]),
])
def test_a_table_written_as_the_writer_says_gives_links(catalog_links, tmp_path, column, row, cell, expected):
    path = tmp_path / "d.md"
    path.write_text(f"| ID | 名前 | {column} |\n|---|---|---|\n| {row} | x | {cell} |\n", encoding="utf-8")
    found, tables, _ = catalog_links.table_links(path, "d.md", None)
    assert [(f["from"], f["to"]) for f in found] == expected and len(tables) == 1
    path.write_text(f"| ID | 名前 | {column}（ID） |\n|---|---|---|\n| {row} | x | {cell} |\n", encoding="utf-8")
    assert catalog_links.table_links(path, "d.md", None)[:2] == ([], [])   # 別の見出しは読めない
