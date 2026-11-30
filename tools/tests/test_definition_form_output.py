"""プロジェクト定義書フォーム（tools/project-definition-form.html）の実際の出力を、読む側に通して確かめる。

test_definition_form_contract.py は、フォームの定数と読む側の定数を比べる（語彙の一致）。ここでは、フォームの JS を node で
動かして定義書.md を作り、その出力を読む側（ledger.py init-scope・台帳の文書の置き場所・閲覧の画面の読み取り）に通す。
語彙が揃っていても、出力の書き方（表の欄の逃がし方、ファイル名の作り方）が読む側と食い違うと、読めないため。

フォームの本体のスクリプトは DOM を使うので、最小限の偽の DOM（要素は何を呼んでも受け流し、value・textContent だけを持つ）の上で
読み込み、入力欄の値と state を与えてから、buildMarkdown()・warnings() を呼ぶ。
"""
import json
import re
import subprocess

import pytest

from conftest import TOOLS_DIR, load_ledger, node_or_skip

FORM = TOOLS_DIR / "project-definition-form.html"

HARNESS = r"""
const vm = require('vm');
let input = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', d => { input += d; });
process.stdin.on('end', async () => {
  const { scripts, values, state, then, expr } = JSON.parse(input);
  const elements = new Map();
  const fakeElement = () => {
    const props = { value: '', textContent: '', hidden: false, disabled: false, checked: false, style: {}, dataset: {} };
    const self = new Proxy(function () {}, {
      get(t, k) {
        if (k in props) return props[k];
        if (k === Symbol.toPrimitive) return () => '';
        if (k === 'classList') return { add() {}, remove() {}, toggle() {}, contains: () => false };
        if (k === 'closest' || k === 'querySelector') return () => null;
        if (k === 'querySelectorAll') return () => [];
        return () => self;
      },
      set(t, k, v) { props[k] = v; return true; },
      apply() { return self; },
    });
    return self;
  };
  const byId = id => { if (!elements.has(id)) elements.set(id, fakeElement()); return elements.get(id); };
  const store = {};
  const ctx = {
    console, TextDecoder, URL, setTimeout, clearTimeout,
    document: {
      getElementById: byId,
      querySelector: s => (/^#[\w-]+$/.test(s) ? byId(s.slice(1)) : null),
      querySelectorAll: () => [],
      createElement: fakeElement,
      addEventListener() {},
      body: fakeElement(), documentElement: fakeElement(),
    },
    localStorage: { getItem: k => store[k] ?? null, setItem: (k, v) => { store[k] = String(v); }, removeItem: k => { delete store[k]; } },
    location: { hash: '', reload() {} },
    confirm: () => false, addEventListener() {}, scrollTo() {},
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  scripts.forEach(s => {
    if (!s.external) { vm.runInContext(s.code, ctx); return; }
    try { vm.runInContext(s.code, ctx); } catch (e) { /* ブラウザと同じく、外のファイルの誤りはそのファイルだけを止める */ }
    if (s.onload) vm.runInContext(s.onload, ctx);          /* 読み込めたファイルには load が来る（中身の誤りでも） */
  });
  Object.entries(values).forEach(([id, v]) => { byId(id).value = v; });
  ctx.__state = state;
  vm.runInContext('Object.assign(state, __state)', ctx);
  if (then) vm.runInContext(then, ctx);                     /* 出力の前に行う操作（行の削除など）。画面の操作と同じ関数を呼ぶ */
  const md = vm.runInContext('buildMarkdown()', ctx);
  const out = {
    md,
    warnings: vm.runInContext('warnings()', ctx),
    stkNumbers: vm.runInContext('stkNumbers(state.stakeholders)', ctx),
    parsed: vm.runInContext('parseDefinition', ctx)(md, vm.runInContext('SKELETON_HEADING', ctx)),
    extra: expr ? await vm.runInContext(expr, ctx) : null,    /* 定義書のほかに確かめたい値（背景情報の出力など。Promise は待つ） */
  };
  process.stdout.write(JSON.stringify(out));
});
"""

REQUIRED = {"pjName": "点検の記録", "purpose": "点検の結果をその場で残す"}


LOCAL_CATALOG = "../成果物の候補.js"


def _scripts(files: dict[str, str | None]) -> list[dict]:
    """フォームの <script> を、ページと同じ順に並べる。src のものは、フォームからの相対パスのファイルを読む（ブラウザと同じく、
    無ければ読まずに先へ進む）。files は src → 中身の差し替え（None は「ファイルが無い」）。
    会社・案件の候補（LOCAL_CATALOG）は、差し替えを与えなければ「無い」とする（作業ツリーの直下の状態でテストが変わらないように）。"""
    out = []
    for m in re.finditer(r"<script([^>]*)>([\s\S]*?)</script>", FORM.read_text(encoding="utf-8")):
        src = re.search(r'\bsrc="([^"]+)"', m.group(1))
        if not src:
            out.append({"code": m.group(2), "external": False})
            continue
        if src.group(1) in files:
            text = files[src.group(1)]
        elif src.group(1) == LOCAL_CATALOG:
            text = None
        else:
            path = FORM.parent / src.group(1)
            text = path.read_text(encoding="utf-8") if path.is_file() else None
        if text is not None:
            onload = re.search(r'\bonload="([^"]+)"', m.group(1))
            out.append({"code": text, "external": True, "onload": onload.group(1) if onload else None})
    return out


def build(values: dict | None = None, files: dict[str, str | None] | None = None, then: str = "", expr: str = "",
          **state) -> dict:
    """入力欄の値（id → 文字列）と state の差分を与えて、フォームの出力（md・warnings・stkNumbers・parsed・extra）を返す。
    files は、フォームが <script src> で読むファイルの差し替え（_scripts）。then は、出力の前にフォームの中で実行する JS。
    expr は、出力の後にフォームの中で評価する式（結果を extra に入れる。JSON にできる値にする）。"""
    proc = subprocess.run([node_or_skip(), "-e", HARNESS],
                          input=json.dumps({"scripts": _scripts(files or {}), "values": {**REQUIRED, **(values or {})},
                                            "state": state, "then": then, "expr": expr}),
                          capture_output=True, text=True, encoding="utf-8", timeout=60, check=False)
    assert proc.returncode == 0, proc.stderr
    result: dict = json.loads(proc.stdout)
    return result


def section(md: str, head: str) -> str:
    """「## <head>」（節番号か、未決事項などの見出し）から次の「## 」までの本文。"""
    m = re.search(rf"^## {re.escape(head)}(?:[ \t][^\n]*)?\n(.*?)(?=^## |\Z)", md, re.M | re.S)
    assert m, f"出力に ## {head} が無い"
    return m.group(1)


def open_items(out: dict) -> list[str]:
    return re.findall(r"^\| TBD-\d+ \| ([^|]+?) \|", section(out["md"], "未決事項"), re.M)


@pytest.fixture(scope="module")
def mod():
    return load_ledger(TOOLS_DIR / "ledger.py")


# --- 1.7 → init-scope ---------------------------------------------------------------------------


def test_init_scope_reads_a_component_whose_value_has_a_pipe(mod):
    """フォームは値の中の | を \\| と書く。init-scope が区切りとして読むと、言語・フレームワークの列がずれる。"""
    out = build(components=[{"name": "backend", "role": "API", "lang": "その他", "langOther": "Py|thon", "fw": "Fast|API"},
                            {"name": "web", "role": "Web画面", "lang": "TypeScript", "langOther": "", "fw": "Next.js"}])
    assert "| backend | API | Py\\|thon | Fast\\|API |" in out["md"]          # 出力の書き方（読む側の前提）

    rows, _ = mod.read_components(out["md"])

    assert [(r["コンポーネント"], r["役割"], r["言語"], r["フレームワーク"]) for r in rows] == [
        ("backend", "API", "Py|thon", "Fast|API"), ("web", "Web画面", "TypeScript", "Next.js")]
    text, _ = mod.render(out["md"], (TOOLS_DIR / "project_scope.template.yaml").read_text(encoding="utf-8"), git=lambda args: None)
    assert "default_component: web" in text                                    # プロファイルのある最初のもの（列がずれていない）


# --- 1.11 → 台帳の文書の置き場所 ---------------------------------------------------------------------


def test_test_documents_paths_are_where_the_ledger_writes_them(mod):
    out = build(phases=["req", "code", "ut", "it"])
    expected = {}
    for docs in (mod._test_docs("<FUNC>"), mod._test_docs("INT-001")):       # 単体（Feature ごと）・結合（案件に1つ）
        folder = docs["dir"].relative_to(mod.REPO_ROOT).as_posix()
        expected[docs["spec_id"]] = f"{folder}/{docs['spec_file']}"
        expected[docs["result_id"]] = f"{folder}/{docs['result_file']}"

    paths = {d["id"]: d["path"] for d in out["parsed"]["docs"]}               # 閲覧の画面と同じ読み方で、1.11 の正本パスを取る

    assert {k: paths.get(k) for k in expected} == expected
    assert expected["DOC-F5-001"] == "docs/06_Testing/01_Unit/単体テスト仕様書_<FUNC>.md"   # Feature ごと（<FUNC> を台帳が埋める）
    assert "Task Ledger（`ledger/`）が正本" in section(out["md"], "1.11")


def test_output_stops_when_the_catalog_cannot_be_read():
    """HTML だけを持ち出すと候補が空になる。黙って「作成ドキュメントなし」の定義書を出さず、読めないことを警告して止める。"""
    missing, present = build(files={"document-catalog.js": None}), build()

    assert "1.10 成果物の候補（tools/document-catalog.js を読めない）" in missing["warnings"]
    assert "1.10 成果物の候補（tools/document-catalog.js を読めない）" not in present["warnings"]
    assert "DOC-F1-001" in section(present["md"], "1.11") and "DOC-F1-001" not in section(missing["md"], "1.11")


def test_ledger_note_is_not_output_without_test_documents():
    out = build(phases=["req"])
    assert "Task Ledger" not in section(out["md"], "1.11")


# --- 「未定」と書いた欄 ---------------------------------------------------------------------------


def test_typed_undecided_is_an_open_item_like_a_blank():
    blank, typed, decided = build({"pjBg": ""}), build({"pjBg": "未定"}), build({"pjBg": "紙の点検票が溜まる"})

    assert "背景・課題 が未確定" in open_items(blank)
    assert "背景・課題 が未確定" in open_items(typed)
    assert "背景・課題 が未確定" not in open_items(decided)


def test_typed_undecided_does_not_satisfy_a_required_field():
    assert "1.1 プロジェクト名" in build({"pjName": "未定"})["warnings"]
    assert "1.1 プロジェクト名" not in build({"pjName": "点検の記録"})["warnings"]


# --- 1.6 の番号 -------------------------------------------------------------------------------


def test_stakeholder_numbers_on_screen_are_the_numbers_in_the_output():
    """名前の無い行は番号を持たない。画面の番号（stkNumbers）と、出力の 1.6・意思決定の決定者が同じ番号を指す。"""
    out = build(stakeholders=[{"name": "", "kind": "利用者"}, {"name": "工場長", "kind": "意思決定者"},
                              {"name": "点検員", "kind": "利用者"}])

    assert out["stkNumbers"] == ["", "STK-001", "STK-002"]
    rows = re.findall(r"^\| (STK-\d+) \| ([^|]+?) \|", section(out["md"], "1.6"), re.M)
    assert rows == [("STK-001", "工場長"), ("STK-002", "点検員")]
    assert "| STK-001（工場長） |" in section(out["md"], "意思決定")


# --- 会社・案件の成果物の候補（成果物の候補.js） ------------------------------------------------------------

GLOSSARY = {"id": "DOC-F1-101", "phase": "req", "kind": "標準", "name": "用語集", "role": "業務の用語と定義",
            "outline": ["用語の一覧", "略語"], "review": ["業務の言葉と一致する", "同じ意味の用語が2つ無い"]}
LOCAL_WARNING = "1.10 成果物の候補.js（"


def local(obj) -> dict[str, str | None]:
    return {LOCAL_CATALOG: "window.DOC_CATALOG_LOCAL = " + json.dumps(obj, ensure_ascii=False) + ";"}


def local_problems(out: dict) -> list[str]:
    return [w for w in out["warnings"] if w.startswith(LOCAL_WARNING)]


def ids_in_1_11(out: dict) -> list[str]:
    return [d["id"] for d in out["parsed"]["docs"]]


def test_added_and_excluded_documents_are_in_1_10_and_1_11():
    out = build(phases=["req"], targets=["web"], files=local({"exclude": ["DOC-F1-002"], "add": [GLOSSARY]}))

    assert local_problems(out) == []
    assert ids_in_1_11(out) == ["DOC-F0-001", "DOC-F1-001", "DOC-F1-003", "DOC-F1-004", "DOC-F1-005", "DOC-F1-101"]
    added = next(d for d in out["parsed"]["docs"] if d["id"] == "DOC-F1-101")
    assert added["path"] == "docs/03_Requirements/用語集.md"                      # 工程のフォルダの直下（エージェントが集める場所）
    assert "| 要件定義 | 追加・標準 | 用語集.md | Yes | 業務の用語と定義 |" in section(out["md"], "1.10")
    assert "業務・ユースケース定義" not in section(out["md"], "1.10")          # 外した標準の候補は、No でなく候補から消える


def test_added_documents_writing_guide_is_output_for_the_selected_ones_only():
    with_guide = build(phases=["req"], files=local({"add": [GLOSSARY]}))
    guide = with_guide["md"].split("### 足した文書の書き方", 1)[1].split("> 上表で", 1)[0]
    assert "#### DOC-F1-101 用語集" in guide
    assert "  1. 用語の一覧\n  2. 略語" in guide                                  # 章立ては順を保つ
    assert "  - 業務の言葉と一致する\n  - 同じ意味の用語が2つ無い" in guide

    for out in (build(phases=["req"]),                                             # 足していない
                build(phases=["bd"], files=local({"add": [GLOSSARY]})),            # 足した文書の工程を選んでいない
                build(phases=["req"], docs={"DOC-F1-101": False}, files=local({"add": [GLOSSARY]}))):   # チェックを外した
        assert "足した文書の書き方" not in out["md"]
        assert "DOC-F1-101" not in ids_in_1_11(out)


def test_a_conditional_added_document_follows_the_targets():
    api_doc = {**GLOSSARY, "id": "DOC-F2-101", "phase": "bd", "name": "API規約", "kind": "条件付き", "targets": ["api"]}
    assert "DOC-F2-101" in ids_in_1_11(build(phases=["bd"], targets=["api"], files=local({"add": [api_doc]})))
    assert "DOC-F2-101" not in ids_in_1_11(build(phases=["bd"], targets=["web"], files=local({"add": [api_doc]})))


def test_the_template_is_valid_and_changes_nothing():
    template = (TOOLS_DIR / "templates" / "成果物の候補.js").read_text(encoding="utf-8")
    with_template, without = build(phases=["req", "code"], files={LOCAL_CATALOG: template}), build(phases=["req", "code"])
    assert local_problems(with_template) == []
    assert with_template["md"] == without["md"]


def _bad(**change):
    return {"add": [{**GLOSSARY, **change}]}


def _without(key):
    return {"add": [{k: v for k, v in GLOSSARY.items() if k != key}]}


@pytest.mark.parametrize("files, expected", [
    (local(_bad(phase="ut", id="DOC-F5-101")), "phase は req・bd・dd・code のどれか"),
    (local(_bad(id="DOC-F1-001")), "id は DOC-F1-101〜199 の形"),
    (local(_bad(id="DOC-F1-201")), "id は DOC-F1-101〜199 の形"),
    (local(_bad(id="DOC-F2-101")), "id は DOC-F1-101〜199 の形"),             # 工程の番号と食い違う
    (local(_bad(name="用語/集")), "name にファイル名に使えない文字"),
    (local(_bad(name="用語\\集")), "name にファイル名に使えない文字"),
    (local(_bad(name="用語:集")), "name にファイル名に使えない文字"),
    (local(_bad(name="要件定義書")), "同じ工程に、同じ name の文書がある"),
    (local(_bad(name=" 要件定義書 ")), "同じ工程に、同じ name の文書がある"),        # 前後の空白は名前に含めない
    (local(_bad(name=" ")), "name が無い"),
    (local(_bad(kind="必須")), "kind は 標準 か 条件付き"),
    (local(_bad(kind="条件付き")), "条件付きの targets は"),
    (local(_bad(kind="条件付き", targets=["web", "nope"])), "条件付きの targets は"),
    (local(_bad(targets=["web"])), "標準には targets を書かない"),
    (local(_without("role")), "role（主な内容）が無い"),
    (local(_without("outline")), "outline（章立て）を"),
    (local(_bad(outline=[])), "outline（章立て）を"),
    (local(_bad(outline=["章", ""])), "outline（章立て）を"),
    (local(_bad(review="観点")), "review（レビューの観点）を"),
    (local(_bad(ledger=True)), "ledger は標準の候補だけが持つ"),
    (local(_bad(subdir="01_Glossary")), "subdir は標準の候補だけが持つ"),
    (local(_bad(outlines=["章"])), "知らない項目 outlines"),
    (local({"exclude": ["DOC-F1-099"]}), "exclude の DOC-F1-099 は標準の候補に無い"),
    (local({"exclude": "DOC-F1-002"}), "exclude は ID の配列で書く"),
    (local({"adds": [GLOSSARY]}), "知らない項目 adds"),
    (local([GLOSSARY]), "window.DOC_CATALOG_LOCAL は { exclude: [...], add: [...] } の形で書く"),
    ({LOCAL_CATALOG: "window.DOC_CATALOG_LOCAL = { add: [ { id: 'DOC-F1-101', } };"}, "window.DOC_CATALOG_LOCAL が無い"),   # 構文の誤り
])
def test_a_mistake_in_the_local_candidates_stops_the_output(files, expected):
    out = build(phases=["req"], files=files)

    problems = local_problems(out)
    assert len(problems) == 1 and expected in problems[0], problems
    assert [d for d in ids_in_1_11(out) if re.fullmatch(r"DOC-F\d-1\d\d", d)] == []    # 誤りのある追加は、候補に入れない


@pytest.mark.parametrize("second, expected", [
    ({**GLOSSARY, "name": "略語集"}, "add の 2 件目（DOC-F1-101）：id が重なっている"),
    ({**GLOSSARY, "id": "DOC-F1-102"}, "add の 2 件目（DOC-F1-102）：同じ工程に、同じ name の文書がある"),
])
def test_a_duplicate_added_document_is_refused_and_the_first_is_kept(second, expected):
    out = build(phases=["req"], files=local({"add": [GLOSSARY, second]}))
    assert local_problems(out) == [LOCAL_WARNING + expected + "）"]
    assert [d for d in ids_in_1_11(out) if re.fullmatch(r"DOC-F\d-1\d\d", d)] == ["DOC-F1-101"]


# --- 「その他の成果物」の ID ------------------------------------------------------------------------


def extra_ids(out: dict) -> dict[str, str]:
    return {d["name"]: d["id"] for d in out["parsed"]["docs"] if d["id"] != "DOC-F0-001" and d["name"] in "ABCDE"}


def test_extra_ids_do_not_change_when_a_row_is_deleted_and_are_not_reused():
    """画面の削除・追加と同じ操作（state.extras を変えて描き直す）。行を消すと、今までは後ろの行の ID が繰り上がった。"""
    rows = [{"phase": "req", "name": n, "why": "", "body": ""} for n in "ABC"]
    first = build(phases=["req", "code"], extras=rows, then="renderExtras();")
    after = build(phases=["req", "code"], extras=rows, then="""renderExtras();
        state.extras.splice(0, 1); renderExtras();                                         // A（先頭）を消す
        state.extras.splice(1, 1); renderExtras();                                         // C（末尾。最大の番号）を消す
        state.extras.push({ phase: 'req', name: 'D', why: '', body: '' }); renderExtras();  // D を足す
        state.extras[0].phase = 'code'; renderExtras();                                    // B を別の工程へ
        state.extras[0].phase = 'req'; renderExtras();                                     // B を戻す
    """)

    assert extra_ids(first) == {"A": "DOC-F1-201", "B": "DOC-F1-202", "C": "DOC-F1-203"}
    assert extra_ids(after) == {"D": "DOC-F1-204", "B": "DOC-F1-205"}   # 消した 201・203、移す前の 202 は使わない


def test_extra_ids_saved_without_an_id_are_numbered_in_row_order():
    """前の版で保存した行（id を持たない）は、読み込んだときに並び順で番号を付ける。id を持つ行は、そのまま。"""
    out = build(phases=["req"], extras=[{"phase": "req", "name": "A"}, {"phase": "req", "name": "B", "id": "DOC-F1-207"},
                                        {"phase": "req", "name": "C"}], then="renderExtras();")
    assert extra_ids(out) == {"A": "DOC-F1-208", "B": "DOC-F1-207", "C": "DOC-F1-209"}


def test_the_correct_local_candidates_have_no_problem():
    """上の誤りの対になる、正しい書き方（同じ形で、誤りの箇所だけが違う）。"""
    out = build(phases=["req", "bd"], files=local({"exclude": ["DOC-F1-002"], "add": [
        GLOSSARY, {**GLOSSARY, "id": "DOC-F1-199", "name": "略語集"},
        {**GLOSSARY, "id": "DOC-F2-101", "phase": "bd", "name": "用語集", "kind": "条件付き", "targets": ["web"]}]}))
    assert local_problems(out) == []


# --- 背景情報（定義書の前に書く「何をしたいか」）---------------------------------------------------------

# 読む側（/00-project-draft・skeleton-interview・requirements-authoring）が前提にする見出し。出典はフォームの BG_FIELDS。
BG_HEADINGS = ["何をしたいか", "きっかけ・困っていること", "使う人・使うもの", "使われる場面", "今はどうしているか",
               "決まっていること", "そのほか"]
BG_IDS = ["bgWhat", "bgWhy", "bgWho", "bgScenes", "bgNow", "bgFixed", "bgOther"]


def background(values: dict[str, str]) -> str:
    text: str = build(values, expr="buildBackground()")["extra"]
    return text


def bg_sections(md: str) -> dict[str, str]:
    """「## 見出し」→ 本文（前後の空行を除く）。見出しの順を保つ。"""
    parts = re.split(r"^## (.+)\n", md, flags=re.M)
    return {parts[i]: parts[i + 1].strip() for i in range(1, len(parts), 2)}


def test_background_has_the_fixed_headings_in_order_and_each_value_under_its_own():
    md = background({i: f"値{n}" for n, i in enumerate(BG_IDS)})
    secs = bg_sections(md)
    assert list(secs) == BG_HEADINGS
    assert list(secs.values()) == [f"値{n}" for n in range(len(BG_IDS))]
    assert md.startswith("# 背景情報\n")
    assert re.search(r"^> .*正本はプロジェクト定義書.*後から直さない。$", md, re.M)


def test_background_marks_only_the_empty_fields_as_unwritten():
    secs = bg_sections(background({"bgWhat": "点検をその場で残す", "bgNow": "   "}))
    assert {h: v for h, v in secs.items() if v != "未記入"} == {"何をしたいか": "点検をその場で残す"}


def test_background_escapes_lines_that_would_become_headings():
    """書いた行の「## 」が見出しになると、読む側が節を取り違える。逃がした行は本文に残る。"""
    secs = bg_sections(background({"bgWho": "点検員\n## 管理者\n  # 外部の集計"}))
    assert list(secs) == BG_HEADINGS
    assert secs["使う人・使うもの"] == "点検員\n\\## 管理者\n  \\# 外部の集計"


def test_background_output_needs_at_least_one_field():
    assert build({}, expr="bgFilled()")["extra"] is False
    assert build({"bgOther": "x"}, expr="bgFilled()")["extra"] is True


# --- 定義書の下書き（/00-project-draft が置く JSON）の読み込みと札 ---------------------------------------

UNCONFIRMED = "下書きから入り、確かめていない欄"   # 出典：フォームの DRAFT_UNCONFIRMED_HEADING（読む側：scope_init・00-project-setup）
DRAFT = {
    "version": 1,
    "fields": {
        "pjName": {"value": "点検の記録", "basis": "同じ値"},                     # REQUIRED と同じ → 何もしない
        "purpose": {"value": "点検の状況が、その日のうちに見える", "basis": "背景情報「使われる場面」"},  # 値がある → 案
        "pjBg": {"value": "月末に打ち直している", "basis": "背景情報「きっかけ・困っていること」"},     # 空 → 入れて札
        "targets": {"value": ["web", "batch"], "basis": "背景情報「使われる場面」"},              # 触っていない → 入れて札
        "kindMain": {"value": "新規開発", "basis": "背景情報「今はどうしているか」"},             # 既定と同じ → 何もしない
    },
    "stakeholders": [
        {"name": "現場の点検員", "kind": "利用者", "role": "結果を入れる", "basis": "背景情報「使う人・使うもの」"},
        {"name": "管理者", "kind": "利用者", "basis": "背景情報「使われる場面」"},
    ],
    "notes": [{"section": "1.5", "text": "過去の点検表を取り込むか"}],
}
DRAFT_STATE = "JSON.stringify({ marks: state.draftMarks, props: state.draftProposals, notes: state.draftNotes, targets: state.targets," \
              " bg: document.getElementById('pjBg').value, purpose: document.getElementById('purpose').value," \
              " stk: state.stakeholders.map(s => [s.name, s.draftBasis || null]) })"


def load_draft(draft: dict, after: str = "", **state) -> dict:
    """フォームの中で下書きを読み込み（readDraft → applyDraft）、after を実行してから出力する。"""
    then = f"__draftResult = applyDraft(readDraft({json.dumps(draft, ensure_ascii=False)})); {after}"
    out = build(then=then, expr="[" + DRAFT_STATE + ", JSON.stringify(__draftResult)]", **state)
    got, res = out["extra"]
    return {**out, "state": json.loads(got), "res": json.loads(res)}


def unconfirmed_rows(md: str) -> list[list[str]]:
    if f"## {UNCONFIRMED}" not in md:
        return []
    return [[c.strip() for c in line.strip("|").split(" | ")] for line in section(md, UNCONFIRMED).splitlines()
            if line.startswith("| 1.")]


def test_a_draft_fills_only_empty_fields_and_marks_them_and_proposes_the_rest():
    out = load_draft(DRAFT, stakeholders=[{"name": "管理者", "kind": "意思決定者", "role": "", "freq": "", "care": "", "note": ""}])
    st = out["state"]
    assert st["bg"] == "月末に打ち直している" and st["targets"] == ["web", "batch"]
    assert st["purpose"] == REQUIRED["purpose"]                                  # 値のある欄は書き換えない
    assert st["marks"] == {"pjBg": "背景情報「きっかけ・困っていること」", "targets": "背景情報「使われる場面」"}
    assert st["props"] == {"purpose": DRAFT["fields"]["purpose"]}
    assert st["stk"] == [["管理者", None], ["現場の点検員", "背景情報「使う人・使うもの」"]]   # 同じ名前の行は足さない
    assert st["notes"] == DRAFT["notes"]
    assert out["res"] == {"filled": 2, "proposed": 1, "rows": 1, "same": 3}


def test_a_touched_choice_gets_a_proposal_instead_of_being_overwritten():
    st = load_draft(DRAFT, targets=["cli"], choiceSet={"targets": True})["state"]
    assert st["targets"] == ["cli"] and "targets" not in st["marks"]
    assert st["props"]["targets"] == DRAFT["fields"]["targets"]


def test_a_choice_chosen_with_the_initial_values_is_not_overwritten():
    # 人が初めの値（web・api・db）をそのまま選んだ欄も、選んだ欄として扱う（初めの値と同じかでは判定しない）
    st = load_draft(DRAFT, choiceSet={"targets": True})["state"]
    assert st["targets"] == ["web", "api", "db"] and "targets" not in st["marks"]
    assert st["props"]["targets"] == DRAFT["fields"]["targets"]


def test_a_choice_filled_by_a_draft_gets_a_proposal_from_the_next_draft():
    second = {"version": 1, "fields": {"targets": {"value": ["cli"], "basis": "2回目"}}}
    st = load_draft(DRAFT, f"applyDraft(readDraft({json.dumps(second, ensure_ascii=False)}));")["state"]
    assert st["targets"] == ["web", "batch"] and st["marks"]["targets"] == "背景情報「使われる場面」"
    assert st["props"]["targets"] == second["fields"]["targets"]


def test_a_save_from_before_choice_set_lets_no_draft_overwrite_the_choices():
    old = json.dumps({"state": {"targets": ["web", "api", "db"], "kindMain": "新規開発"}})
    then =(f"localStorage.setItem(KEY, {json.dumps(old)}); load();"
            f" applyDraft(readDraft({json.dumps(DRAFT, ensure_ascii=False)}));")
    got = json.loads(build(then=then, expr=DRAFT_STATE)["extra"])
    assert got["targets"] == ["web", "api", "db"] and "targets" not in got["marks"]
    assert got["props"]["targets"] == DRAFT["fields"]["targets"]


def test_a_confirmed_mark_stays_off_after_reloading():
    # 「このままでよい」（clearDraftMark）は欄を変えない。外した札が保存に入っていなければ、開き直すと札が戻る
    after = "save(); clearDraftMark('pjBg');"
    out = build(then=f"applyDraft(readDraft({json.dumps(DRAFT, ensure_ascii=False)})); {after}",
                expr="JSON.stringify(JSON.parse(localStorage.getItem(KEY)).state.draftMarks)")
    assert json.loads(out["extra"]) == {"targets": "背景情報「使われる場面」"}


def test_a_mark_on_the_other_target_is_listed_only_while_other_is_chosen():
    draft = {**DRAFT, "fields": {**DRAFT["fields"], "targetOther": {"value": "帳票の出力", "basis": "背景情報「使う人・使うもの」"}}}
    hidden = unconfirmed_rows(load_draft(draft)["md"])            # 下書きの開発対象は web・batch（その他が無い）
    assert [r[1] for r in hidden if r[0] == "1.3"] == ["開発対象"]
    shown = unconfirmed_rows(load_draft(draft, "state.targets.push('other');")["md"])
    assert [r[1] for r in shown if r[0] == "1.3"] == ["その他の開発対象", "開発対象"]   # 同じ節では、文字の欄が先


def test_a_mark_on_a_disabled_tech_field_is_listed_only_while_its_target_is_chosen():
    draft = {**DRAFT, "fields": {**DRAFT["fields"], "techInfra": {"value": "AWS", "basis": "背景情報「使われる場面」"},
                                 "techAi": {"value": "Claude API", "basis": "背景情報「使われる場面」"}}}
    # 偽の DOM には data-targets が無いので、ページと同じ値を入れる（出典：フォームの techField_techInfra・techField_techAi）
    dom = ("document.getElementById('techField_techInfra').dataset.targets = 'infra';"
           " document.getElementById('techField_techAi').dataset.targets = 'aiml';")
    out = load_draft(draft, dom)                                    # 下書きの開発対象は web・batch（infra・aiml が無い）
    assert [r[1] for r in unconfirmed_rows(out["md"]) if r[0] == "1.7"] == []
    assert "| Infrastructure | - |" in section(out["md"], "1.7")       # 出力にも使わない
    shown = unconfirmed_rows(load_draft(draft, dom + " state.targets.push('infra');")["md"])
    assert [r[1] for r in shown if r[0] == "1.7"] == ["Infrastructure"]


def test_unconfirmed_fields_are_listed_at_the_end_and_values_stay_clean(mod):
    out = load_draft(DRAFT)
    assert unconfirmed_rows(out["md"]) == [
        ["1.1", "背景・課題", "背景情報「きっかけ・困っていること」"],
        ["1.3", "開発対象", "背景情報「使われる場面」"],
        ["1.6", "利用者・関係者「現場の点検員」", "背景情報「使う人・使うもの」"],
        ["1.6", "利用者・関係者「管理者」", "背景情報「使われる場面」"],
    ]
    assert out["md"].index(f"## {UNCONFIRMED}") > out["md"].index("## 意思決定")
    assert "月末に打ち直している" in section(out["md"], "1.1")                    # 値のセルに印は入れない
    assert "下書き" not in section(out["md"], "1.1") + section(out["md"], "1.6")
    assert mod.unconfirmed_draft_fields(out["md"]) == ["1.1 背景・課題", "1.3 開発対象", "1.6 利用者・関係者「現場の点検員」",
                                                       "1.6 利用者・関係者「管理者」"]


def test_confirming_or_taking_a_proposal_changes_what_is_listed():
    after = ("clearDraftMark('pjBg'); clearDraftMark('targets'); state.stakeholders.forEach(s => delete s.draftBasis);"
             " takeDraftProposal('purpose');")
    out = load_draft(DRAFT, after)
    assert out["state"]["purpose"] == DRAFT["fields"]["purpose"]["value"] and out["state"]["props"] == {}
    assert unconfirmed_rows(out["md"]) == [["1.4", "達成したい状態", "背景情報「使われる場面」"]]   # 採った案には札が付く
    out = load_draft(DRAFT, after + " clearDraftMark('purpose');")
    assert unconfirmed_rows(out["md"]) == [] and f"## {UNCONFIRMED}" not in out["md"]


def test_unconfirmed_fields_do_not_block_the_output_but_are_told():
    checks = {"screenChecks": {"browser_automation": "allowed", "browser_agent": "denied"}}   # 必須の残りを埋める
    out = load_draft(DRAFT, after="updateBuildGate();", **checks)
    assert out["warnings"] == []                                               # 出力は止めない（警告に入れない）
    hint = build(then=f"applyDraft(readDraft({json.dumps(DRAFT, ensure_ascii=False)})); updateBuildGate();",
                 expr="document.getElementById('buildHint').textContent", **checks)["extra"]
    assert hint.startswith("下書きから入り、確かめていない欄が 4 件")
    assert build(then="updateBuildGate();", expr="document.getElementById('buildHint').textContent", **checks)["extra"] == ""


def test_init_scope_stops_while_the_definition_lists_unconfirmed_fields(mod):
    comps = [{"name": "web", "role": "Web画面", "lang": "TypeScript", "langOther": "", "fw": ""}]
    template = (TOOLS_DIR / "project_scope.template.yaml").read_text(encoding="utf-8")
    marked = load_draft(DRAFT, components=comps)["md"]
    with pytest.raises(mod.InitScopeError, match="4件"):
        mod.render(marked, template, git=lambda args: None)
    clean = load_draft(DRAFT, "state.draftMarks = {}; state.stakeholders.forEach(s => delete s.draftBasis);", components=comps)["md"]
    text, _ = mod.render(clean, template, git=lambda args: None)
    assert "default_component: web" in text


@pytest.mark.parametrize("change, word", [
    ({"fields": {"mainBranch": {"value": "main", "basis": "x"}}}, "mainBranch：下書きでは書けない欄"),   # 1.12 は書けない
    ({"fields": {"pjBg": {"value": "x"}}}, "pjBg"),                                         # 根拠が無い
    ({"fields": {"pjBg": {"value": "x", "basis": "y", "why": "z"}}}, "pjBg"),
    ({"fields": {"targets": {"value": ["website"], "basis": "x"}}}, "targets"),
    ({"fields": {"kindSub": {"value": ["PoC", "PoC"], "basis": "x"}}}, "kindSub"),
    ({"stakeholders": [{"name": "部長", "kind": "意思決定者", "basis": "x"}]}, "kind"),     # 意思決定者は人が決める
    ({"stakeholders": [{"name": "部長", "kind": "利用者", "basis": "x", "email": "a"}]}, "email"),
    ({"notes": [{"section": "1.11", "text": "x"}]}, "notes"),
], ids=["foundation", "no-basis", "extra-key", "target", "dup-kind", "decision-maker", "stk-key", "note-1.11"])
def test_a_draft_part_that_may_not_be_written_is_not_read_and_is_told(change, word):
    draft = {"version": 1, "fields": {"pjBg": {"value": "読める値", "basis": "x"}}, **change}
    if "fields" in change:
        draft["fields"] = {"pjBg": {"value": "読める値", "basis": "x"}, **change["fields"]}
    out = build(expr=f"JSON.stringify(readDraft({json.dumps(draft, ensure_ascii=False)}))")
    got = json.loads(out["extra"])
    assert len(got["problems"]) == 1 and word in got["problems"][0], got["problems"]
    assert got["stakeholders"] == [] and got["notes"] == []
    expect = {} if word == "pjBg" else {"pjBg": {"value": "読める値", "basis": "x"}}
    assert got["fields"] == expect                                             # 誤りのある欄だけを読まない


def test_a_draft_of_another_version_is_not_read_at_all():
    got = json.loads(build(expr="JSON.stringify(readDraft({version: 2, fields: {pjBg: {value: 'x', basis: 'y'}}}))")["extra"])
    assert got["fields"] == {} and len(got["problems"]) == 1 and "version" in got["problems"][0]


# --- ワークスペースへの保存（File System Access API） ------------------------------------------------

# 偽のフォルダの扱い。形は File System Access API（FileSystemDirectoryHandle の requestPermission・getDirectoryHandle・
# getFileHandle、FileSystemFileHandle の createWritable・getFile、無いときは NotFoundError）から写した。
# 中身は { dirs, files }。failWrite を立てると write が失敗する。asked は requestPermission に渡した mode。
FAKE_DIR = r"""
const notFound = () => Object.assign(new Error('none'), { name: 'NotFoundError' });
const mkdir = () => ({ dirs: {}, files: {}, perm: 'granted', asked: [], failWrite: false, aborted: 0,
  async requestPermission(o) { this.asked.push(o.mode); return this.perm; },
  async getDirectoryHandle(n, o) {
    if (!this.dirs[n]) { if (!(o && o.create)) throw notFound(); this.dirs[n] = mkdir(); this.dirs[n].root = this.root || this; }
    return this.dirs[n];
  },
  async getFileHandle(n, o) {
    if (!(n in this.files)) { if (!(o && o.create)) throw notFound(); this.files[n] = ''; }
    const d = this, root = this.root || this;
    return {
      async createWritable() {
        let buf = '';
        return { async write(t) { if (root.failWrite) throw new Error('disk full'); buf += t; },
                 async close() { d.files[n] = buf; }, async abort() { root.aborted++; } };
      },
      async getFile() { return d.files[n]; },
    };
  },
});
const tree = d => ({ files: d.files, dirs: Object.fromEntries(Object.entries(d.dirs).map(([k, v]) => [k, tree(v)])) });
"""


def save_to(setup: str, path: str = "docs/00_ProjectInfo/プロジェクト定義書.md", overwrite: str = "true") -> dict:
    """偽のフォルダに writeWorkspaceFile で書き、{state, overwrote, tree, asked, aborted, error} を返す。setup は root を整える JS。"""
    expr = (f"(async () => {{ {FAKE_DIR} const root = mkdir(); {setup}"
            f" let r, error = null; try {{ r = await writeWorkspaceFile(root, {json.dumps(path, ensure_ascii=False)}, '本文', () => {overwrite}); }}"
            " catch (e) { error = e.message; r = {}; }"
            " return JSON.stringify({ state: r.state || null, overwrote: r.overwrote ?? null, tree: tree(root), asked: root.asked,"
            " aborted: root.aborted, error }); })()")
    got: dict = json.loads(build(expr=expr)["extra"])
    return got


def test_saving_creates_the_fixed_folders_and_writes_after_asking_for_write_permission():
    got = save_to("", "docs/00_ProjectInfo/01_Overview/背景情報.md")
    assert got["state"] == "written" and got["overwrote"] is False and got["asked"] == ["readwrite"]
    assert got["tree"] == {"files": {}, "dirs": {"docs": {"files": {}, "dirs": {"00_ProjectInfo": {"files": {}, "dirs": {
        "01_Overview": {"files": {"背景情報.md": "本文"}, "dirs": {}}}}}}}}


def test_an_existing_file_is_overwritten_only_when_the_person_agrees():
    existing = ("const p = await (await root.getDirectoryHandle('docs', {create: true})).getDirectoryHandle('00_ProjectInfo', {create: true});"
                " p.files['プロジェクト定義書.md'] = '前の版';")
    kept = save_to(existing, overwrite="false")
    assert kept["state"] == "kept"
    assert kept["tree"]["dirs"]["docs"]["dirs"]["00_ProjectInfo"]["files"] == {"プロジェクト定義書.md": "前の版"}
    written = save_to(existing, overwrite="true")
    assert written["state"] == "written" and written["overwrote"] is True
    assert written["tree"]["dirs"]["docs"]["dirs"]["00_ProjectInfo"]["files"] == {"プロジェクト定義書.md": "本文"}


def test_nothing_is_created_when_write_permission_is_refused():
    got = save_to("root.perm = 'denied';")
    assert got["state"] == "denied" and got["tree"] == {"files": {}, "dirs": {}}


def test_a_failed_write_is_aborted_and_reported_and_the_old_content_stays():
    existing = ("const p = await (await root.getDirectoryHandle('docs', {create: true})).getDirectoryHandle('00_ProjectInfo', {create: true});"
                " p.files['プロジェクト定義書.md'] = '前の版'; root.failWrite = true;")
    got = save_to(existing)
    assert got["error"] == "disk full" and got["aborted"] == 1
    assert got["tree"]["dirs"]["docs"]["dirs"]["00_ProjectInfo"]["files"] == {"プロジェクト定義書.md": "前の版"}


def test_direct_saving_is_offered_only_for_a_folder_opened_with_its_handle():
    expr = ("JSON.stringify([canWriteWorkspace(),"
            " (ws = { name: 'w', handle: null, files: new Map(), cache: new Map() }, canWriteWorkspace()),"
            " (ws = { name: 'w', handle: { requestPermission() {} }, files: new Map(), cache: new Map() }, canWriteWorkspace())])")
    assert json.loads(build(expr=expr)["extra"]) == [False, False, True]     # 開いていない・<input> で開いた・扱いで開いた


def test_a_written_definition_replaces_what_the_open_workspace_had_read():
    """書いた後に、閲覧の画面が古い中身（キャッシュ・読み取り済みの定義書）を読まない。"""
    md = build(skeleton="作らない")["md"]
    expr = ("(async () => { ws = { name: 'w', handle: {}, files: new Map(), cache: new Map([[DEFINITION_PATH, {state: 'ok', text: '古い'}]]),"
            " def: null }; rememberWritten(DEFINITION_PATH, { async getFile() { return '新しい'; } }, " + json.dumps(md, ensure_ascii=False)
            + "); return JSON.stringify([ws.cache.has(DEFINITION_PATH), await ws.files.get(DEFINITION_PATH).file(), ws.def.skeleton]); })()")
    assert json.loads(build(expr=expr)["extra"]) == [False, "新しい", "作らない"]


def test_the_dialog_writes_to_the_paths_the_readers_use():
    got = json.loads(build(expr="JSON.stringify([OUT_DEFINITION.path, DEFINITION_PATH, OUT_BACKGROUND.path])")["extra"])
    assert got[0] == got[1] == "docs/00_ProjectInfo/プロジェクト定義書.md"
    assert got[2] == "docs/00_ProjectInfo/01_Overview/背景情報.md"
