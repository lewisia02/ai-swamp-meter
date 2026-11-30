"""プロジェクト定義書フォーム（tools/project-definition-form.html）が持つ固定の語彙と、それを読む側の突き合わせ。

フォームは静的な HTML で、出力（定義書.md）の見出し・列名・項目名を固定で生成する。読む側（ledger.py init-scope、Skill）は
同じ言葉を別々に持つので、片方だけ変えると読めなくなる（CLAUDE.md の「SchemaとSkillが同じ語彙を扱う箇所」。test_screen_checks_vocab.py と同じ型）。
ここではフォームの JS は動かさず、定数と出力の行を HTML から取り出して比べる。フォームの実際の出力を読む側に通す確かめは、
test_definition_form_output.py（node でフォームを動かす）。

- 1.7・1.12：フォームの見出し・列名・項目名・選択肢 ＝ init-scope（ledgerlib/scope_init.py）の取り決め
- 1.12 の送信：送る作業ツリーの印の名前 ＝ export_telemetry.py
- 1.10・1.11：標準の候補（tools/document-catalog.js。node で評価する）の「条件付き」は条件を持ち、ID は標準の帯。
  台帳が作る文書の ID ＝ 台帳（ledgerlib/domain/feature.py）
- 言語プロファイル：フォームの「プロファイルのある言語」＝ tools/env_profiles/*.yaml の language
- 未対応の選択肢：番号つきの Skill が増えたら、フォームの未対応の一覧を見直す
- スケルトン作成：「作らない」の3点の要となる語句が、正本の 00-project-setup Step 1b とフォームの両方にある
- 節番号の参照：Skill・道具が書く「定義書 1.N」が、フォームの出す節にある
"""
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from conftest import TOOLS_DIR, load_ledger, node_or_skip

ROOT = TOOLS_DIR.parent
FORM = TOOLS_DIR / "project-definition-form.html"
SETUP_SKILL = ROOT / ".claude" / "skills" / "00-project-setup" / "SKILL.md"
FORM_TEXT = FORM.read_text(encoding="utf-8")


def _const(name: str):
    """フォームの `const NAME = …;` の値（文字列か、文字列・定数名の配列）。配列の中の定数名（TICKET_NOT_USED 等）は値に置き換える。"""
    m = re.search(rf"^const {name} = (.*?);\s*$", FORM_TEXT, re.M | re.S)
    assert m, f"フォームに const {name} が無い"
    raw = m.group(1).strip()
    if raw.startswith("'"):
        return raw.strip("'")
    assert raw.startswith("["), (name, raw)
    items = re.findall(r"'([^']*)'|\b([A-Z][A-Z_]+)\b", raw)
    return [s if s else _const(ident) for s, ident in items]


def _form_headings() -> dict[str, str]:
    """フォームが出す節（番号 → 名前）。"""
    return dict(re.findall(r"L\.push\('## (1\.\d+) ([^']+)'\);", FORM_TEXT))


@pytest.fixture(scope="module")
def scope_init():
    return load_ledger(TOOLS_DIR / "ledger.py")


# --- 1.7・1.12（フォーム ⇔ init-scope） ---------------------------------------------------------------


def test_components_table_matches_init_scope(scope_init):
    assert "### " + _const("COMPONENTS_HEADING") == scope_init.COMPONENTS_HEADING
    assert "### " + _const("DATABASE_HEADING") == scope_init.DATABASE_HEADING
    assert tuple(_const("COMPONENT_COLUMNS")) == scope_init.COMPONENT_COLUMNS
    form_re = re.search(r"^const COMPONENT_NAME_RE = /\^(.*)\$/;", FORM_TEXT, re.M)
    assert form_re and form_re.group(1) == scope_init._NAME_RE.pattern
    assert "L.push('### ' + COMPONENTS_HEADING);" in FORM_TEXT and "L.push('### ' + DATABASE_HEADING);" in FORM_TEXT
    assert _form_headings()["1.7"] == "技術構成"


def test_foundation_table_matches_init_scope(scope_init):
    assert tuple(_const("FOUNDATION_ITEMS")) == scope_init.FOUNDATION_ITEMS
    assert set(_const("TELEMETRY_CHOICES")) == set(scope_init.TELEMETRY_CHOICES)
    assert _const("TICKET_NOT_USED") == scope_init.TICKET_NOT_USED
    assert _form_headings()[scope_init.FOUNDATION_SECTION] == "開発の基盤"


def test_form_undecided_word_is_what_init_scope_skips(scope_init):
    assert _const("TBD") == "未定" and "未定" in scope_init._UNDECIDED


def test_send_from_here_key_is_the_one_the_telemetry_tool_reads():
    sys.path.insert(0, str(TOOLS_DIR))
    import export_telemetry
    assert _const("SEND_FROM_HERE_KEY") == export_telemetry.SEND_FROM_HERE_KEY


# --- 1.10・1.11 の成果物 ----------------------------------------------------------------------------


CATALOG = TOOLS_DIR / "document-catalog.js"


@pytest.fixture(scope="module")
def catalog() -> list[dict]:
    """tools/document-catalog.js の window.DOC_CATALOG（node で評価する。正規表現で JS を読むと、書き方の揺れで取り漏らす）。"""
    js = "const window = {}; " + CATALOG.read_text(encoding="utf-8") + "; process.stdout.write(JSON.stringify(window.DOC_CATALOG));"
    proc = subprocess.run([node_or_skip(), "-e", js], capture_output=True, text=True, encoding="utf-8", timeout=60, check=False)
    assert proc.returncode == 0, proc.stderr
    rows: list[dict] = json.loads(proc.stdout)
    return rows


def test_form_reads_the_catalog():
    assert '<script src="document-catalog.js"></script>' in FORM_TEXT and "const STANDARD_DOCS = window.DOC_CATALOG || [];" in FORM_TEXT


def test_conditional_documents_have_a_condition(catalog):
    """「条件付き」は、1.3 の開発対象で既定の作成が変わるもの。条件が無いと既定で作成になり、札と振る舞いが食い違う。"""
    assert {d["kind"] for d in catalog} == {"標準", "条件付き"}
    assert [d["id"] for d in catalog if d["kind"] == "条件付き" and not d.get("targets")] == []
    assert [d["id"] for d in catalog if d["kind"] == "標準" and "targets" in d] == []


def test_catalog_ids_are_in_the_standard_band(catalog):
    """標準の ID は 001〜099（101〜199 は会社・案件のファイル、201〜 はフォームの「その他の成果物」）。工程の番号は工程と一致する。"""
    phase_no = dict(re.findall(r"\['(\w+)','(F\d)',", FORM_TEXT.split("const PHASES = [", 1)[1].split("];", 1)[0]))
    bad = [d["id"] for d in catalog
           if not re.fullmatch(rf"DOC-{phase_no.get(d['phase'], '?')}-0(?!00)\d\d", d["id"])]
    assert bad == []
    assert len({d["id"] for d in catalog}) == len(catalog)


ADDED_DOC_READERS = [".claude/skills/01-requirements/SKILL.md", ".claude/skills/02-basic-design/SKILL.md",
                     ".claude/skills/03-detailed-design/SKILL.md", ".claude/skills/04-coding/SKILL.md",
                     ".claude/skills/requirements-authoring/SKILL.md", ".claude/skills/basic-design-authoring/SKILL.md",
                     ".claude/skills/detailed-design-authoring/SKILL.md", ".claude/skills/coding-authoring/setup.md"]


@pytest.mark.parametrize("reader", ADDED_DOC_READERS)
def test_skills_read_the_added_documents_as_the_form_writes_them(reader):
    """足した文書（成果物の候補.js）の章立て・観点は、定義書の 1.10 の見出しで Skill へ渡る。区分の頭の語で、Skill が見分ける。"""
    text = (ROOT / reader).read_text(encoding="utf-8")
    assert "### " + _const("ADDED_DOCS_HEADING") in text
    assert "L.push('### ' + ADDED_DOCS_HEADING);" in FORM_TEXT
    prefix = re.search(r"^const docClass = d => \(d\.added \? '([^']+)' : ''\) \+ d\.kind;", FORM_TEXT, re.M)
    assert prefix and f"区分が「{prefix.group(1)}」で始まる" in text


def test_ledger_documents_are_the_ones_the_ledger_writes(scope_init, catalog):
    unit, integration = scope_init._test_docs("FUNC-001"), scope_init._test_docs("INT-001")
    assert {d["id"] for d in catalog if d.get("ledger")} == {unit["spec_id"], unit["result_id"], integration["spec_id"], integration["result_id"]}
    assert {d["id"] for d in catalog if d.get("perFeature")} == {unit["spec_id"], unit["result_id"]}


# --- 言語プロファイル -----------------------------------------------------------------------------------


def test_profile_languages_match_the_profiles():
    profiles = {yaml.safe_load(p.read_text(encoding="utf-8"))["language"] for p in (TOOLS_DIR / "env_profiles").glob("*.yaml")}
    assert set(_const("PROFILE_LANGUAGES")) == profiles
    assert profiles <= set(_const("LANGUAGES"))         # プロファイルのある言語は、選択肢から選べる（表記が揃う）


# --- 未対応の選択肢 -----------------------------------------------------------------------------


def test_unsupported_phases_are_reviewed_when_numbered_skills_change():
    """番号つきの Skill（工程を進める入口）は 00〜05。06 以降が増えたら、フォームの UNSUPPORTED_PHASES と UNSUPPORTED_PHASE_NOTE を見直し、
    この集合を直す（表示の外し忘れを止める）。"""
    numbered = {p.name[:2] for p in (ROOT / ".claude" / "skills").iterdir() if re.match(r"\d\d-", p.name)}
    assert numbered == {"00", "01", "02", "03", "04", "05"}
    assert _const("UNSUPPORTED_PHASES") == ["st", "rel", "ops"]
    phases = dict(re.findall(r"\['([a-z]+)','F\d','([^']+)'", FORM_TEXT))
    assert [phases[p] for p in _const("UNSUPPORTED_PHASES")] == ["総合テスト", "リリース", "運用設計"]


def test_unsupported_kinds_still_stop_in_project_setup():
    """1.2 の4つは Skill の有無で判定できない。Step 1b が未対応として止める文が残っている間だけ、表示が正しい。"""
    step = SETUP_SKILL.read_text(encoding="utf-8").split("## Step 1b", 1)[1].split("\n## ", 1)[0]
    assert "未対応である" in step
    kinds = dict(re.findall(r"\['([^']+)','([^']+)'\]", FORM_TEXT.split("const KINDS = [", 1)[1].split("];", 1)[0]))
    assert set(_const("UNSUPPORTED_KINDS")) <= set(kinds) and "新規開発" not in _const("UNSUPPORTED_KINDS")


# --- スケルトン作成 ----------------------------------------------------------------------------


@pytest.mark.parametrize("phrase", ["抜けが出やすい", "ヒアリングと現行業務の資料から", "スケルトンを作る工程には戻さない"])
def test_skeleton_skip_points_are_in_the_skill_and_the_form(phrase):
    step = SETUP_SKILL.read_text(encoding="utf-8").split("## Step 1b", 1)[1].split("\n## ", 1)[0]
    assert phrase in step, "正本（00-project-setup Step 1b）から消えた。フォームの SKELETON_SKIP_POINTS を合わせる"
    assert any(phrase in p for p in _const("SKELETON_SKIP_POINTS")), "フォームの要約から消えた"


def test_project_setup_reads_the_skeleton_table_in_the_form_words():
    """00-project-setup Step 1b は、フォームの出す表（見出し・項目・値）と意思決定の行を、同じ言葉で読み・書く（順5）。"""
    step = SETUP_SKILL.read_text(encoding="utf-8").split("## Step 1b", 1)[1].split("\n## ", 1)[0]
    heading = _const("SKELETON_HEADING")
    assert f"### {heading}" in step and f"項目「{heading}」" in step
    for value in [*_const("SKELETON_CHOICES"), _const("TBD")]:      # 値ごとの扱いの箇条（値の語が他の文に出るだけでは足りない）
        assert re.search(rf"^\s*- 「{value}」[：、]", step, re.M), value
    decision = re.search(r"\| DEC-003 \| ([^|]+) \|", FORM_TEXT)
    assert decision and f"「{decision.group(1).strip()}」" in step
    assert "列「項目・値」" in step and "L.push('| 項目 | 値 |');" in FORM_TEXT


def test_skeleton_section_is_output_under_1_9():
    body = FORM_TEXT.split("L.push('## 1.9 実施工程');", 1)[1].split("L.push('## 1.10", 1)[0]
    assert "L.push('### ' + SKELETON_HEADING);" in body
    assert _const("SKELETON_HEADING") == "スケルトン作成" and _const("SKELETON_CHOICES") == ["作る", "作らない"]


# --- 背景情報（フォーム ⇔ 読む Skill） ---------------------------------------------------------------

SKILLS = ROOT / ".claude" / "skills"
# 背景情報を読む Skill と、その Skill が名前で指す背景情報の見出し（「未記入」は、空の欄にフォームが書く語）
BG_READERS = {
    SKILLS / "skeleton-interview" / "SKILL.md": ["今はどうしているか", "使う人・使うもの", "使われる場面", "未記入"],
    SKILLS / "skeleton-interview" / "templates" / "_共通_利用者とシナリオ.md": ["使う人・使うもの", "使われる場面"],
    SKILLS / "requirements-authoring" / "SKILL.md": ["今はどうしているか", "使う人・使うもの", "使われる場面", "未記入"],
    SKILLS / "00-project-draft" / "SKILL.md": ["何をしたいか", "きっかけ・困っていること", "使う人・使うもの", "使われる場面",
                                               "今はどうしているか", "決まっていること", "そのほか", "未記入"],
}


def _background_path() -> str:
    m = re.search(r"^const OUT_BACKGROUND = \{ name: '([^']+)', path: '([^']+)' \};", FORM_TEXT, re.M)
    assert m, "フォームに OUT_BACKGROUND が無い"
    assert m.group(2).endswith("/" + m.group(1))
    return m.group(2)


def test_background_is_placed_where_docs_readme_says():
    path = _background_path()
    assert path == "docs/00_ProjectInfo/01_Overview/背景情報.md"
    assert "`" + path.rsplit("/", 1)[1] + "`" in (ROOT / "docs" / "README.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("reader", list(BG_READERS), ids=lambda p: str(p.relative_to(SKILLS)))
def test_skills_read_the_background_in_the_form_words(reader):
    headings = _const("BG_FIELDS")[1::2] + [_const("BG_EMPTY")]
    full = reader.read_text(encoding="utf-8")
    if reader.name == "SKILL.md":
        assert "`" + _background_path() + "`" in full
    # 背景情報を読む文（「背景情報」を含む行）の中で名指ししていること（同じ語が別の手順に出ているだけでは数えない）
    text = "\n".join(line for line in full.splitlines() if "背景情報" in line)
    for word in BG_READERS[reader]:
        assert word in headings, f"{word} は、フォームの背景情報の見出しに無い"
        assert "「" + word + "」" in text or "`" + word + "`" in text, f"{reader.name} に {word} が無い"


# --- 定義書の下書き（Schema ⇔ フォーム ⇔ /00-project-draft） ------------------------------------------

DRAFT_SKILL = SKILLS / "00-project-draft" / "SKILL.md"


@pytest.fixture(scope="module")
def draft_schema() -> dict:
    schema: dict = json.loads((TOOLS_DIR / "schemas" / "definition_draft.schema.json").read_text(encoding="utf-8"))
    return schema


def _draft_text_keys(schema: dict) -> set[str]:
    return {k for k, v in schema["properties"]["fields"]["properties"].items() if v["$ref"] == "#/$defs/text"}


def test_draft_text_fields_are_form_inputs_saved_with_the_form(draft_schema):
    """下書きの文字の欄は、フォームの入力欄の id（保存する TEXT_IDS）。1.9・1.10・1.12 の欄は無い。"""
    keys = _draft_text_keys(draft_schema)
    assert keys <= set(_const("TEXT_IDS"))
    for k in keys:
        assert re.search(rf'<(?:input|textarea)[^>]*\bid="{k}"', FORM_TEXT), k
    sections = {k: re.findall(r'<section id="([^"]+)"', FORM_TEXT[:FORM_TEXT.index(f'id="{k}"')])[-1] for k in keys}
    assert set(sections.values()) <= {"s1-1", "s1-3", "s1-4", "s1-5", "s1-7", "s1-8"}, sections


def test_draft_choices_are_the_form_choices(draft_schema):
    defs = draft_schema["$defs"]
    assert defs["kindName"]["enum"] == _const("KINDS")[0::2]
    assert defs["targets"]["properties"]["value"]["items"]["enum"] == _const("TARGETS")[0::3]
    stk_kinds = draft_schema["properties"]["stakeholders"]["items"]["properties"]["kind"]["enum"]
    assert stk_kinds == [k for k in _const("STK_KINDS") if k != "意思決定者"]
    stk_keys = set(draft_schema["properties"]["stakeholders"]["items"]["properties"]) - {"basis"}
    assert stk_keys == set(re.findall(r"^\s+\['(\w+)', '[^']+', '[^']*', '(?:text|select)'\],$",
                                      FORM_TEXT.split("const STK_FIELDS = [", 1)[1].split("];", 1)[0], re.M))


def test_the_draft_skill_names_exactly_the_fields_the_schema_has(draft_schema):
    """Skill の「書ける欄」の表は、Schema の fields のキーを過不足なく挙げる（片方だけ足すと、書けない欄を書く・書ける欄を書かない）。"""
    table = DRAFT_SKILL.read_text(encoding="utf-8").split("## Step 2.", 1)[1].split("- `stakeholders`", 1)[0]
    named = {n for cell in re.findall(r"^\| (`[^|]+`) \|", table, re.M) for n in re.findall(r"`(\w+)`", cell)}
    assert named == set(draft_schema["properties"]["fields"]["properties"])


def test_the_form_reads_the_fields_the_schema_has(draft_schema):
    """フォームが読み込む欄（DRAFT_TEXT_FIELDS・DRAFT_CHOICE_FIELDS）と、Schema の fields が過不足なく同じ。"""
    text_keys = set(re.findall(r"\['(\w+)', '1\.\d+', '[^']+'\]",
                               FORM_TEXT.split("const DRAFT_TEXT_FIELDS = [", 1)[1].split("];", 1)[0]))
    choice_keys = set(re.findall(r"\['(\w+)', '1\.\d+', '[^']+', '#\w+'\]",
                                 FORM_TEXT.split("const DRAFT_CHOICE_FIELDS = [", 1)[1].split("];", 1)[0]))
    fields = draft_schema["properties"]["fields"]["properties"]
    assert text_keys == _draft_text_keys(draft_schema)
    assert choice_keys == set(fields) - _draft_text_keys(draft_schema) == {"kindMain", "kindSub", "targets"}
    assert _const("DRAFT_KEYS") == list(draft_schema["properties"])


def test_the_draft_is_placed_where_the_form_and_the_skill_read_it():
    path = _const("DRAFT_PATH")
    assert path == "docs/00_ProjectInfo/01_Overview/定義書の下書き.json"
    assert path in DRAFT_SKILL.read_text(encoding="utf-8")
    assert "`" + path.rsplit("/", 1)[1] + "`" in (ROOT / "docs" / "README.md").read_text(encoding="utf-8")


def test_unconfirmed_heading_is_the_one_init_scope_and_project_setup_stop_on(scope_init):
    heading = _const("DRAFT_UNCONFIRMED_HEADING")
    assert "L.push('## ' + DRAFT_UNCONFIRMED_HEADING);" in FORM_TEXT
    assert scope_init.DRAFT_UNCONFIRMED_HEADING == heading
    assert f"「## {heading}」の節があり、表に行があれば、先に進まない" in SETUP_SKILL.read_text(encoding="utf-8")


def test_the_draft_skill_checks_the_draft_with_the_kind_ledger_has(scope_init):
    text = DRAFT_SKILL.read_text(encoding="utf-8")
    m = re.search(r"python tools/ledger\.py check-report (\S+) --kind (\S+)", text)
    assert m and m.group(2) in scope_init.CHECK_REPORT_KINDS
    assert m.group(1) == "docs/00_ProjectInfo/01_Overview/定義書の下書き.json"


# --- 節番号の参照 -----------------------------------------------------------------------

_REF = re.compile(r"定義書(?:\.md)?\s*の?\s*§?(1\.\d+)")
_NAMED = re.compile(r"(?<![\d.])(1\.\d+)「([^」]+)」")
_SKIP = {FORM, Path(__file__)}


def _reference_files() -> list[Path]:
    files = [*(ROOT / ".claude").rglob("*.md"), ROOT / "docs" / "README.md"]
    files += [p for p in TOOLS_DIR.rglob("*") if p.suffix in (".py", ".md", ".yaml") and "__pycache__" not in p.parts
              and "tests" not in p.relative_to(TOOLS_DIR).parts]
    return [p for p in files if p.is_file() and p not in _SKIP]


def test_section_references_point_to_sections_the_form_outputs():
    headings = _form_headings()
    titles = {name: num for num, name in headings.items()}
    problems = []
    for path in _reference_files():
        text = path.read_text(encoding="utf-8")
        for num in _REF.findall(text):
            if num not in headings:
                problems.append(f"{path.relative_to(ROOT)}：定義書 {num} は、フォームが出さない")
        for num, quoted in _NAMED.findall(text):
            name = quoted.lstrip("# ")      # 「### コンポーネント」のような見出しの書き方（フォームは '### ' と名前を別に持つ）
            if name in titles and titles[name] != num:
                problems.append(f"{path.relative_to(ROOT)}：{num}「{name}」は、フォームでは {titles[name]}")
            elif num in headings and name not in FORM_TEXT:
                problems.append(f"{path.relative_to(ROOT)}：{num}「{name}」が、フォームに無い")
    assert not problems, "\n".join(problems)


def test_the_reference_check_reacts():
    """必ず反応する入力で、検査が反応することを先に確かめる（何も見つけないのが正常な検査のため）。"""
    headings = _form_headings()
    assert "1.13" not in headings and _REF.findall("プロジェクト定義書.md 1.13 を読む") == ["1.13"]
    assert _NAMED.findall("1.9「開発対象」") == [("1.9", "開発対象")] and {v: k for k, v in headings.items()}["開発対象"] == "1.3"
    assert len(_reference_files()) > 20 and SETUP_SKILL in _reference_files()
    assert sorted(headings, key=lambda n: int(n.split(".")[1])) == [f"1.{i}" for i in range(1, 13)]
