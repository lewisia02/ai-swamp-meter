# コピー単位（.claude/・tools/・docs/README.md）に、案件固有の値や経緯が混ざっていないかの検査。
#
# 案件固有のID・章番号での参照・コピーされない記録への参照は、書いた本人の読み返しだけでは
# 何度も漏れた。ここで機械的に検出する。見つかったら、例示は架空の値（`XXX`）に、章の参照は
# 見出し名に、経緯は規則と1行の理由だけに直す（`.claude/README.md` 書くときの原則）。
#
# 正当な例外（番号の形式そのものの説明、生成器が固定生成する構成など）は ALLOWED に理由つきで
# 登録する。登録したのに使われなくなった例外は、それ自体を失敗にする（例外の置き去りを防ぐ）。
import fnmatch
import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
THIS_FILE = pathlib.Path(__file__).resolve()
TEXT_SUFFIXES = {".md", ".py", ".yaml", ".yml", ".json", ".html", ".txt"}
EXCLUDED_NAMES = {"settings.local.json"}

# 連番が数字の具体的なID（例示は`XXX`で書く）。`DEV-XXX-01`の枝番は対象外。
CONCRETE_ID = re.compile(r"(?<![A-Za-z0-9_-])[A-Z]{2,5}[-_]\d{2,}")
DATE = re.compile(r"20\d\d-\d\d-\d\d")
# 文書の中の章番号での参照（見出し名で参照する）。
CHAPTER_NUMBER = re.compile(r"\d+章")
# コピー単位の外にある記録（振り返り・レビュー報告・開発リスト）への参照。
NON_COPIED_RECORD = re.compile(
    r"_コンテキスト企画|new_context2|反省メモ|開発リスト|企画書(?=[/「\s])|次の改善計画|検証結果\.md|改善提案書_"
    r"|BACKLOG\.md|(?<![\w/.-])plans/|(?<![\w/.-])vision/"
    r"|context-review\s*R-|context-review_\d|(?<![A-Za-z0-9-])R-\d{2}\b"
)

# (検査名, 対象パスのglob, 行に含まれる文字列, 理由)
ALLOWED = [
    ("id", ".claude/reference/文書フレームワーク.md", "STK-001", "Front Matterの記入例（ID体系の正本）"),
    ("id", ".claude/reference/文書フレームワーク.md", "REQ-001", "Front Matterの記入例（ID体系の正本）"),
    ("id", ".claude/reference/文書フレームワーク.md", "UC-001", "連番3桁という形式の説明"),
    ("id", ".claude/skills/basic-design-authoring/SKILL.md", "TBL-001", "採番形式の説明"),
    ("id", "tools/ledger_rules.yaml", "format:", "ID形式の定義"),
    ("id", "tools/ledgerlib/domain/evidence.py", "UT-001がUT-0010", "前後の数字で誤一致しないことの説明"),
    ("id", "tools/project-definition-form.html", "TBD-001", "フォームが生成する管理表の初期行"),
    ("id", "tools/project-definition-form.html", "DEC-001", "フォームが生成する管理表の初期行"),
    ("id", "tools/project-definition-form.html", "DEC-002", "フォームが生成する管理表の初期行"),
    ("id", "tools/project-definition-form.html", "DEC-003", "フォームが生成する管理表の初期行（1.9 でスケルトンを作らないとき）"),
    ("id", ".claude/hooks/policy.yaml", "id: ", "Hookの規則のid（仕組みの固定の契約。拒否・確認の理由に出し、テストの表が引く）"),
    ("date", ".claude/reference/文書フレームワーク.md", "last_updated:", "Front Matterの記入例"),
    ("date", ".claude/skills/context-review/viewpoints/anthropic.md", "確認済みの事実", "公式ドキュメントを確かめた時点（鮮度の表示）"),
    ("date", "tools/project-definition-form.html", "placeholder", "入力欄の記入例"),
    ("chapter", ".claude/rules/*", "", "rules/は章立ての固定契約そのもの"),
    ("chapter", ".claude/skills/coding-authoring/*.md", "仕様書4章", "ledger.py unit-specが固定生成する構成"),
    ("chapter", "tools/ledgerlib/checks/gate.py", "仕様書4章", "ledger.py unit-specが固定生成する構成（承認の判定がその章を指す）"),
    ("record", "tools/ledger_rules.yaml", "- plans/", "runs_layout.top_level の runs/plans/（仕組みのリポジトリの plans/ ではない）"),
]

# 検査ごとに、対象から外すパス（テストの入力データは架空の具体値を使ってよい）。
# テストの入力データ（fixture）は架空の具体値を使ってよいが、コメントに前案件の経緯を書いてはならない
# （「history」は、tools/tests/*も対象にする）。
SKIP_PATHS = {
    "id": ["tools/tests/*"],
    "date": ["tools/tests/*"],
    "chapter": [],
    "record": [],
    "history": [],
    "history_id": [".claude/skills/context-review/*"],
}

# 「<具体ID>…で発生」の形の、前案件の経緯。規則と1行の理由だけにする（`.claude/README.md` 書くときの原則）。
HISTORY_NOTE = re.compile(r"[A-Z]{2,5}-\d{2,}[^\n]{0,30}で(実際に)?(発生|再発|発覚|起き)")

# 1文字の接頭辞と1〜2桁の、開発の経緯の ID（例は下の test_detectors_react_to_known_bad_samples）。CONCRETE_ID は2文字以上・2桁以上だけを拾うため、別に持つ。
# 経緯の ID は、括弧の閉じ・句読点・「で」「の」などの直前に来る。テストの入力の仮の ID（`plan-gate F-1 --approve`）は拾わない。
# 観点の ID（context-review の `A-1` など）は、その Skill の中の固定の契約なので、SKIP_PATHS で外す。
HISTORY_ID = re.compile(r"(?<![A-Za-z0-9_.-])[A-Z]-\d{1,2}(?=\s?(?:[）)、・。：:〜]|で|の))")

CHECKS = {
    "id": CONCRETE_ID,
    "date": DATE,
    "chapter": CHAPTER_NUMBER,
    "record": NON_COPIED_RECORD,
    "history": HISTORY_NOTE,
    "history_id": HISTORY_ID,
}


def _copy_unit_files() -> list[pathlib.Path]:
    files = [ROOT / "docs" / "README.md"]
    for base in (ROOT / ".claude", ROOT / "tools"):
        for path in base.rglob("*"):
            if not path.is_file() or path.suffix not in TEXT_SUFFIXES:
                continue
            if "__pycache__" in path.parts or path.name in EXCLUDED_NAMES:
                continue
            if path.resolve() == THIS_FILE:
                continue
            files.append(path)
    return files


def _rel(path: pathlib.Path) -> str:
    return path.relative_to(ROOT).as_posix()


def _is_allowed(check: str, rel: str, line: str, used: set[int]) -> bool:
    for i, (name, glob, needle, _reason) in enumerate(ALLOWED):
        if name == check and fnmatch.fnmatch(rel, glob) and needle in line:
            used.add(i)
            return True
    return False


def find_violations(check: str, rel: str, text: str, used: set[int]) -> list[str]:
    if any(fnmatch.fnmatch(rel, g) for g in SKIP_PATHS[check]):
        return []
    found = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for m in CHECKS[check].finditer(line):
            if not _is_allowed(check, rel, line, used):
                found.append(f"{rel}:{lineno}: {m.group(0)}")
    return found


def _scan(check: str, used: set[int]) -> list[str]:
    found = []
    for path in _copy_unit_files():
        found += find_violations(check, _rel(path), path.read_text(encoding="utf-8"), used)
    return found


# --- 検出器が反応することを先に確かめる（無反応が「正常」なのか「故障」なのかを区別するため） ---

def test_detectors_react_to_known_bad_samples():
    samples = {
        "id": "例：" + "DEV" + "-006-01 を実装する",
        "date": "（" + "2026" + "-09-25 に追加）",
        "chapter": "開発ルール" + "7" + "章を参照",
        "record": "（context-review " + "R" + "-07）",
        "history": "（" + "FUNC" + "-003で発生）",
        "history_id": "推奨を出さない（" + "K" + "-9）",
    }
    for check, sample in samples.items():
        assert find_violations(check, ".claude/skills/x/SKILL.md", sample, set()), check


@pytest.mark.parametrize("sample", ["BACKLOG" + ".md を見る", "（" + "plans" + "/x.md）", "（" + "vision" + "/x.md）", "new_" + "context2 の書庫", "反省" + "メモの残課題",
                                    "開発" + "リストの行", "企画" + "書/bk/x.md", "企画" + "書「x」"])
def test_the_record_detector_reacts_to_the_names_of_the_development_records(sample):
    assert find_violations("record", "tools/x.py", sample, set())


@pytest.mark.parametrize("sample", ["企画" + "書、提案書など案件の資料", "skeleton/plan/x.md", "docs/plans/x.md", "docs/vision/x.md"])
def test_the_record_detector_passes_ordinary_project_words(sample):
    assert not find_violations("record", "tools/x.py", sample, set())


def test_detectors_pass_placeholder_examples():
    ok = "例：DEV-XXX-01-C01、TST-XXX-01、UT_XXX、見出し「開発ルール」の節を参照"
    for check in CHECKS:
        assert not find_violations(check, ".claude/skills/x/SKILL.md", ok, set()), check


# --- コピー単位の実ファイル ---

def test_no_concrete_ids():
    found = _scan("id", set())
    assert not found, "具体的なIDは架空の例（XXX）にする:\n" + "\n".join(found)


def test_no_dates():
    found = _scan("date", set())
    assert not found, "経緯の日付は書かない（規則と理由だけを残す）:\n" + "\n".join(found)


def test_no_chapter_number_references():
    found = _scan("chapter", set())
    assert not found, "文書内の章は見出し名で参照する:\n" + "\n".join(found)


def test_no_references_to_non_copied_records():
    found = _scan("record", set())
    assert not found, "コピーされない記録（振り返り・レビュー報告等）を参照しない:\n" + "\n".join(found)


def test_no_incident_history_notes():
    found = _scan("history", set())
    assert not found, "前案件の経緯（「〜で発生」）は書かない。規則と1行の理由だけにする:\n" + "\n".join(found)


def test_no_development_history_ids():
    found = _scan("history_id", set())
    assert not found, "開発の経緯の ID（1文字の接頭辞）は書かない。規則と1行の理由だけにする:\n" + "\n".join(found)


@pytest.mark.parametrize("sample", ["（" + "J" + "-21）", "6節の 6、" + "J" + "-7）", "（" + "F" + "-2）"])
def test_the_history_id_detector_reacts_to_short_ids(sample):
    assert find_violations("history_id", "tools/x.py", sample, set())


@pytest.mark.parametrize("sample", ["（LED-02）", "（RW-04）", "DEV-XXX-01-C01", "UTF-8）", "x.C-3）", "（FU-1）", "TST-XXX-01",
                                    "python tools/ledger.py plan-gate " + "F" + "-1 --approve", "`ledger.py run " + "F" + "-1`"])
def test_the_history_id_detector_passes_rule_ids_and_placeholders(sample):
    assert not find_violations("history_id", "tools/x.py", sample, set())


def test_every_allowed_entry_is_still_used():
    used: set[int] = set()
    for check in CHECKS:
        _scan(check, used)
    stale = [f"{ALLOWED[i][0]} {ALLOWED[i][1]} {ALLOWED[i][2]!r}" for i in range(len(ALLOWED)) if i not in used]
    assert not stale, "使われなくなった例外（ALLOWEDから消す）:\n" + "\n".join(stale)
