"""プロジェクト定義書フォーム（tools/project-definition-form.html）の閲覧の部品を、node で動かして確かめる。

フォームの `<script id="viewer-lib">` は、DOM を使わない関数だけを持つ（Markdown の表示、定義書 1.11・1.9 の読み取り、
文字として読めるかの判定、ファイルの木）。閲覧の画面は、ワークスペースの文書を、この関数の出した HTML でそのまま描くので、
生の HTML・危ないリンクを通さないことを、ここで確かめる。

node が無いとき：仕組みのリポジトリ（コピー単位の外の、企画の置き場 vision がある）では失敗にする。案件では skip にする
（tools/tests は案件にもコピーされ、node の無い案件がある）。
"""
import json
import re
import subprocess
from pathlib import Path

import pytest

from conftest import node_or_skip

ROOT = Path(__file__).resolve().parents[2]
FORM = ROOT / "tools" / "project-definition-form.html"
FORM_TEXT = FORM.read_text(encoding="utf-8")

HARNESS = r"""
const vm = require('vm');
let input = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', d => { input += d; });
process.stdin.on('end', () => {
  const { lib, calls } = JSON.parse(input);
  const ctx = { TextDecoder };
  vm.createContext(ctx);
  vm.runInContext(lib, ctx);
  const out = calls.map(([fn, args]) => {
    if (fn === 'decodeText') args = [new Uint8Array(args[0])];
    return vm.runInContext(fn, ctx)(...args);
  });
  process.stdout.write(JSON.stringify(out));
});
"""

# renderMarkdown が出してよいタグ（これ以外が出たら、入力の HTML が通っている）
ALLOWED_TAGS = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "div", "table", "thead", "tbody", "tr", "th", "td",
                "pre", "code", "blockquote", "hr", "br", "strong", "em", "a", "span"}


def _lib() -> str:
    m = re.search(r'<script id="viewer-lib">(.*?)</script>', FORM_TEXT, re.S)
    assert m, 'フォームに <script id="viewer-lib"> が無い'
    return m.group(1)


def _form_const(name: str) -> str:
    m = re.search(rf"^const {name} = '([^']*)';", FORM_TEXT, re.M)
    assert m, f"フォームに const {name} が無い"
    return m.group(1)


def run(*calls: tuple[str, list]) -> list:
    node = node_or_skip()
    proc = subprocess.run([node, "-e", HARNESS], input=json.dumps({"lib": _lib(), "calls": [list(c) for c in calls]}),
                          capture_output=True, text=True, encoding="utf-8", timeout=60, check=False)
    assert proc.returncode == 0, proc.stderr
    result: list = json.loads(proc.stdout)
    return result


def call(fn: str, *args):
    return run((fn, list(args)))[0]


def html(md: str) -> str:
    out: str = call("renderMarkdown", md)["html"]
    return out


def tags_in(h: str) -> set[str]:
    return set(re.findall(r"<([a-zA-Z][a-zA-Z0-9]*)", h))


# --- 生の HTML・危ないリンクを通さない ------------------------------------------------------------------


@pytest.mark.parametrize("md", [
    "<script>alert(1)</script>",
    "本文 <img src=x onerror=alert(1)> の途中",
    "| a |\n|---|\n| <img src=x onerror=alert(1)> |",
    "- <iframe src=x></iframe>",
    "# <svg onload=alert(1)>",
    "> <script>alert(1)</script>",
    "**<b>太字の中</b>**",
    "[<img src=x onerror=alert(1)>](https://example.com)",
    "[a](https://x.example/?q=\"><script>)",
])
def test_raw_html_in_documents_is_shown_as_text(md):
    h = html(md)
    assert tags_in(h) <= ALLOWED_TAGS, h
    assert not re.search(r"<[^>]*\son\w+\s*=", h), h
    assert "&lt;" in h


def test_tag_scanner_reacts():
    """上の検査が、通ったタグを見つけられること（何も見つけないのが正常な検査のため）。"""
    assert tags_in('<p>x</p><script>y</script><img src=x onerror=a>') - ALLOWED_TAGS == {"script", "img"}
    assert re.search(r"<[^>]*\son\w+\s*=", "<img src=x onerror=a>")


@pytest.mark.parametrize("href", ["javascript:alert(1)", "JaVaScRiPt:alert(1)", "data:text/html,x", "vbscript:x",
                                  "file:///c:/x", "//evil.example/x"])
def test_links_with_other_schemes_are_not_links(href):
    assert html(f"[a]({href})") == '<p><span class="md-badlink">a</span></p>'


def test_external_local_and_anchor_links():
    assert html("[a](https://example.com/a_(b))") == \
        '<p><a href="https://example.com/a_(b)" target="_blank" rel="noopener noreferrer">a</a></p>'
    assert html("[設計](../04_Design/01_Basic/基本設計書.md#方針)") == \
        '<p><a href="#" data-local="../04_Design/01_Basic/基本設計書.md#方針">設計</a></p>'
    assert html("[上へ](#見出し)") == '<p><a href="#" data-local="#見出し">上へ</a></p>'


# --- Markdown の表示 -----------------------------------------------------------------------------


def test_table_with_escaped_pipe_line_break_alignment_and_short_row():
    md = "| 項目 | 値 | 右 |\n|:---|:-:|--:|\n| a\\|b | x<br>y | 1 |\n| c |"
    assert html(md) == (
        '<div class="md-table"><table><thead><tr><th style="text-align:left">項目</th><th style="text-align:center">値</th>'
        '<th style="text-align:right">右</th></tr></thead><tbody>'
        '<tr><td style="text-align:left">a|b</td><td style="text-align:center">x<br>y</td><td style="text-align:right">1</td></tr>'
        '<tr><td style="text-align:left">c</td><td style="text-align:center"></td><td style="text-align:right"></td></tr>'
        '</tbody></table></div>')


def test_line_break_tag_is_text_outside_tables():
    assert html("x<br>y") == "<p>x&lt;br&gt;y</p>"


def test_pipe_line_without_separator_is_a_paragraph():
    assert html("| a | b |\nつづき") == "<p>| a | b |\nつづき</p>"


def test_nested_lists_ordered_start_and_tasks():
    md = "- a\n  - b\n    - c\n  - d\n- e\n\n3. x\n4. y\n\n- [ ] 未\n- [x] 済\n\n段落"
    assert html(md) == (
        "<ul><li>a<ul><li>b<ul><li>c</li></ul></li><li>d</li></ul></li><li>e</li></ul>\n"
        '<ol start="3"><li>x</li><li>y</li></ol>\n'
        "<ul><li>☐ 未</li><li>☑ 済</li></ul>\n"
        "<p>段落</p>")


def test_code_fence_keeps_its_content_as_text():
    md = "````md\n# 見出しではない\n```\n| a |\n<b>\n````\nあと"
    got = call("renderMarkdown", md)
    assert got["html"] == '<pre data-lang="md"><code># 見出しではない\n```\n| a |\n&lt;b&gt;</code></pre>\n<p>あと</p>'
    assert got["headings"] == []


def test_headings_are_listed_with_unique_ids():
    got = call("renderMarkdown", "# A\n## 節 1.1\n## 節 1.1\n### `x` **y**\n#ハッシュだけ")
    assert got["headings"] == [
        {"level": 1, "text": "A", "id": "md-a"},
        {"level": 2, "text": "節 1.1", "id": "md-節-11"},
        {"level": 2, "text": "節 1.1", "id": "md-節-11-1"},
        {"level": 3, "text": "x y", "id": "md-x-y"},
    ]
    assert got["html"].endswith("<p>#ハッシュだけ</p>")


def test_inline_emphasis_code_and_escapes():
    assert html(r"a **b** *c* `**d**` \*e\* snake_case_name 2*3*4") == \
        "<p>a <strong>b</strong> <em>c</em> <code>**d**</code> *e* snake_case_name 2*3*4</p>"


def test_blockquote_and_rule():
    assert html("> 注意\n> **続き**\n\n---\n後") == "<blockquote><p>注意\n<strong>続き</strong></p></blockquote>\n<hr>\n<p>後</p>"


# --- Front Matter ------------------------------------------------------------------------------


def test_front_matter_is_split_from_the_body():
    text = "\ufeff---\r\ndocument_id: DOC-F1-001\r\nstatus: draft\r\nrelated_documents:\r\n  - X\r\n  - Y\r\nreviewers: []\r\n---\r\n# 本文\r\n"
    assert call("parseFrontMatter", text) == {
        "meta": [["document_id", "DOC-F1-001"], ["status", "draft"], ["related_documents", ["X", "Y"]], ["reviewers", "[]"]],
        "body": "# 本文\n",
    }


@pytest.mark.parametrize("text", ["# 前書きなし\n---\nx: 1\n---\n", "---\nx: 1\n閉じない"])
def test_text_without_front_matter_is_left_as_is(text):
    assert call("parseFrontMatter", text) == {"meta": [], "body": text}


# --- リンク先のパス --------------------------------------------------------------------------------


@pytest.mark.parametrize("base, rel, want", [
    ("docs/03_Requirements/要件定義書.md", "../04_Design/01_Basic/基本設計書.md#x", "docs/04_Design/01_Basic/基本設計書.md"),
    ("docs/03_Requirements/要件定義書.md", "./業務・ユースケース定義.md", "docs/03_Requirements/業務・ユースケース定義.md"),
    ("docs/03_Requirements/要件定義書.md", "%E7%94%A8%E8%AA%9E.md", "docs/03_Requirements/用語.md"),
    ("docs/03_Requirements/要件定義書.md", "/skeleton/README.md", "skeleton/README.md"),
    ("docs/a.md", "../../outside.md", None),
    ("docs/a.md", "%E0%A4%A.md", "docs/%E0%A4%A.md"),
])
def test_resolve_path(base, rel, want):
    assert call("resolvePath", base, rel) == want


# --- 定義書の読み取り（1.11・1.9） ------------------------------------------------------------------

DOC_HEADER = "| Document ID | ドキュメント | 工程 | 区分 | 作成 | 正本パス |"
DEFINITION = f"""# プロジェクト定義書

## 1.9 実施工程

| 工程 | 実施 |
|---|---|
| 要件定義 | Yes |

### スケルトン作成

| 項目 | 値 |
|---|---|
| スケルトン作成 | 作らない |

### 画面の自動検査

| 項目 | 許可 |
|---|---|
| スケルトン作成 | 作る |

## 1.10 作成ドキュメント

| 工程 | 区分 | ドキュメント | 作成 | 主な内容・役割 |
|---|---|---|---|---|
| 要件定義 | 標準 | 1.10だけの文書.md | Yes | 1.10 の表は読まない |

## 1.11 正式成果物と正本の管理

{DOC_HEADER}
|---|---|---|---|---|---|
| DOC-F0-001 | プロジェクト定義書 | プロジェクト定義 | 標準 | Yes | `docs/00_ProjectInfo/プロジェクト定義書.md` |
| DOC-F1-001 | 要件定義書 | 要件定義 | 標準 | Yes | `docs/03_Requirements/要件定義書.md` |
| DOC-F1-004 | 画面・外部I\\|F一覧 | 要件定義 | 条件付き | Yes | `docs/03_Requirements/画面・外部I_F一覧.md` |
| DOC-F2-002 | 作らない文書 | 基本設計 | 条件付き | No | `docs/04_Design/01_Basic/作らない文書.md` |

| 項目 | ルール |
|---|---|
| 正本 | 上表の正本パスにあるファイル |

## 1.12 開発の基盤

| 項目 | 内容 |
|---|---|
| スケルトン作成 | 作る |
"""


def test_definition_docs_and_skeleton_are_read_from_their_sections():
    got = call("parseDefinition", DEFINITION, _form_const("SKELETON_HEADING"))
    assert got == {
        "docs": [
            {"id": "DOC-F0-001", "name": "プロジェクト定義書", "phase": "プロジェクト定義", "created": "Yes",
             "path": "docs/00_ProjectInfo/プロジェクト定義書.md"},
            {"id": "DOC-F1-001", "name": "要件定義書", "phase": "要件定義", "created": "Yes", "path": "docs/03_Requirements/要件定義書.md"},
            {"id": "DOC-F1-004", "name": "画面・外部I|F一覧", "phase": "要件定義", "created": "Yes",
             "path": "docs/03_Requirements/画面・外部I_F一覧.md"},
        ],
        "skeleton": "作らない",
    }


def test_definition_without_the_sections_gives_none():
    assert call("parseDefinition", "# 定義書\n\n## 1.10 作成ドキュメント\n\n" + DOC_HEADER + "\n|---|---|---|---|---|---|\n| X | Y | 要件定義 | 標準 | Yes | `a.md` |\n",
                _form_const("SKELETON_HEADING")) == {"docs": None, "skeleton": None}


def test_skeleton_value_is_not_taken_from_the_next_heading():
    text = "## 1.9 実施工程\n\n### スケルトン作成\n\n未定。\n\n### 画面の自動検査\n\n| 項目 | 許可 |\n|---|---|\n| スケルトン作成 | 作る |\n"
    assert call("parseDefinition", text, _form_const("SKELETON_HEADING"))["skeleton"] is None


def test_definition_reader_uses_the_words_the_form_writes():
    """読み取りの見出し・列・行の形は、フォームの buildMarkdown が出す行と同じ（上の DEFINITION はその写し）。"""
    assert f"L.push('{DOC_HEADER}');" in FORM_TEXT
    assert "L.push('## 1.11 正式成果物と正本の管理');" in FORM_TEXT and "L.push('## 1.9 実施工程');" in FORM_TEXT
    assert "L.push('### ' + SKELETON_HEADING);" in FORM_TEXT
    assert "L.push('| ' + SKELETON_HEADING + ' | ' + (state.skeleton || TBD) + ' |');" in FORM_TEXT
    assert "'Yes'].map(cell).join(' | ') + ' | `' + d.path + '` |'" in FORM_TEXT     # 1.11 の行：作成 Yes・正本パスはバッククォート


def test_view_phases_are_the_form_phases():
    """閲覧の工程（req・bd・dd）は PHASES の id。1.11 の「工程」列は PHASES の名前なので、名前も同じでないと一覧に出ない。"""
    views = re.findall(r"\['(\w+)', '([^']+)', '(?:入力|閲覧)'\]", FORM_TEXT)
    phases = dict(re.findall(r"\['([a-z]+)','F\d','([^']+)'", FORM_TEXT))
    assert [v for v, _ in views] == ["bg", "def", "skel", "req", "bd", "dd"]     # bg・def は入力の画面（工程ではない）
    assert not {"bg", "def", "skel"} & set(phases)
    assert {v: name for v, name in views if v in phases} == {"req": phases["req"], "bd": phases["bd"], "dd": phases["dd"]}


# --- ファイルの読み方 ------------------------------------------------------------------------------


@pytest.mark.parametrize("data, want", [
    (list("要件 ok".encode("utf-8")), "要件 ok"),
    (list(b"\xef\xbb\xbf" + "先頭のBOM".encode("utf-8")), "先頭のBOM"),
    ([0x50, 0x4E, 0x47, 0x00, 0x01], None),
    ([0x82, 0xA0, 0x82, 0xA2], None),         # Shift_JIS の「あい」
    ([0xFF, 0xFE, 0x41], None),
])
def test_decode_text(data, want):
    assert call("decodeText", data) == want


def test_build_tree_sorts_and_keeps_folded_dirs():
    assert call("buildTree", ["b.py", "a/z.py", "a/y.py", "a/b/c.txt"], ["node_modules", "a/dist"]) == {
        "dirs": [{"name": "a", "dirs": [{"name": "b", "dirs": [], "files": ["c.txt"], "folded": []}], "files": ["y.py", "z.py"], "folded": ["dist"]}],
        "files": ["b.py"],
        "folded": ["node_modules"],
    }
