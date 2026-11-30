# 決定の波及の修正案の検査と適用（`ledger.py propagate-apply`。MV-01 手順2）のテスト。
#
# 文書を書き換えるコマンドなので、拒否する入力を先に確かめる：どれも、終了コード1・メッセージ・文書が1バイトも変わらない、の3つを見る。
# 通る入力は、書いた後の文書を、洗い出し側の部品（document_state）で読み直して確かめる（適用と検査の判定が食い違わないこと）。
# 隔離した台帳（tools 一式の複製）は test_propagate_pack.py の部品を使う。
import os
import stat
from pathlib import Path

import pytest
import yaml

import test_propagate_pack as pack_tests
from conftest import load_ledger

document, run, snapshot, write = pack_tests.document, pack_tests.run, pack_tests.snapshot, pack_tests.write
repo = pack_tests.repo          # 隔離した台帳の fixture（洗い出しのテストと同じ準備を使う）

ledger = load_ledger(Path(__file__).resolve().parents[1] / "ledger.py")

REQ = "docs/03_Requirements/要件定義書.md"
PLAIN = "docs/00_ProjectInfo/無関係.md"
STATE = "project_state.yml"
PENDING = "（承認待ち）"
HISTORY_LAST = "| 1.11 | 2026-10-16 | メイン | 変更 | ユーザー本人 |"


def edit(file: str, old: str, new: str, reason: str = "決定の本文のとおり", derivable: bool = True) -> dict:
    return {"file": file, "old_string": old, "new_string": new, "reason": reason, "derivable": derivable}


def req_edits(row: str = "| 第2次で着手（DEC-300） |", version: str = "1.12", approver: str = PENDING) -> list[dict]:
    """要件定義書の本文・版・日付・変更履歴を、承認済みの文書の直し方どおりに直す編集の組。"""
    return [
        edit(REQ, "| 第2次へ |", row),
        edit(REQ, "version: 1.11", f"version: {version}"),
        edit(REQ, "last_updated: 2026-10-16", "last_updated: 2026-10-23"),
        edit(REQ, HISTORY_LAST, f"{HISTORY_LAST}\n| {version} | 2026-10-23 | メイン | 第2次に着手（DEC-300） | {approver} |"),
    ]


def write_answer(root: Path, edits: list[dict], decision: str = "DEC-300", **extra) -> Path:
    answer = {"decision_id": decision, "edits": edits, "not_changed": [], "open_questions": [], **extra}
    path = root / "runs" / "propagation" / decision / "answer.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(answer, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return path


def apply(root: Path, *args: str):
    return run(root, "propagate-apply", "DEC-300", *args)


def read(root: Path, rel: str) -> str:
    return (root / rel).read_bytes().decode("utf-8")


# ---------- 通る入力 ----------

def test_a_valid_answer_is_applied_and_the_result_reads_back_cleanly(repo):
    write_answer(repo, req_edits())
    before = snapshot(repo)

    proc = apply(repo)

    assert proc.returncode == 0, proc.stderr
    state = ledger.document_state(read(repo, REQ))
    assert (state.status, state.version, state.last_updated) == ("approved", "1.12", "2026-10-23")
    assert state.problems == [] and state.latest["承認者"] == PENDING
    assert "| REQ-008 | 貸出履歴検索 | SCR-007 | 第2次で着手（DEC-300） |" in read(repo, REQ)
    after = snapshot(repo)
    assert {k for k in after if after[k] != before[k]} == {REQ.replace("/", os.sep)}      # ほかの文書・台帳は変わらない
    assert f"{REQ}　版 1.11→1.12（承認者は{PENDING}）" in proc.stdout
    assert not list(repo.rglob("*.propagate.tmp"))


def test_check_validates_without_writing(repo):
    write_answer(repo, req_edits())
    before = snapshot(repo)

    proc = apply(repo, "--check")

    assert proc.returncode == 0, proc.stderr
    assert "検査に通りました（--check のため書いていません）" in proc.stdout
    assert snapshot(repo) == before


def test_check_rejects_what_apply_would_reject(repo):
    write_answer(repo, [edit(REQ, "この文字列は無い", "x")])

    proc = apply(repo, "--check")

    assert proc.returncode == 1 and "0回現れます" in proc.stderr


def test_a_document_without_front_matter_needs_no_version(repo):
    write(repo / PLAIN, "何も関係しない\nDEC-300 の注記を足す行\n")
    write_answer(repo, [edit(PLAIN, "DEC-300 の注記を足す行", "DEC-300 の注記を足した行")])

    proc = apply(repo)

    assert proc.returncode == 0, proc.stderr
    assert read(repo, PLAIN) == "何も関係しない\nDEC-300 の注記を足した行\n"
    assert f"{PLAIN}　（Front Matter なし）" in proc.stdout


def test_crlf_line_endings_of_the_document_are_kept(repo):
    write(repo / PLAIN, b"first\r\nDEC-300 old\r\nlast\r\n")
    write_answer(repo, [edit(PLAIN, "first\nDEC-300 old", "first\nDEC-300 new\nextra")])

    proc = apply(repo)

    assert proc.returncode == 0, proc.stderr
    assert (repo / PLAIN).read_bytes() == b"first\r\nDEC-300 new\r\nextra\r\nlast\r\n"


def test_a_yaml_document_that_stays_valid_is_applied(repo):
    write_answer(repo, [edit(STATE, "next: SCR-007 の設計", "next: SCR-007 の詳細設計")])

    assert apply(repo).returncode == 0
    assert read(repo, STATE) == "next: SCR-007 の詳細設計\n"


def test_an_answer_with_only_questions_writes_nothing_and_is_not_an_error(repo):
    write_answer(repo, [], not_changed=[{"file": REQ, "reason": "直す記述が無い"}],
                 open_questions=[{"question": "桁数は？", "derivable": False}])
    before = snapshot(repo)

    proc = apply(repo)

    assert proc.returncode == 0, proc.stderr
    assert snapshot(repo) == before
    assert "人への問い：桁数は？" in proc.stdout
    assert f"直さなかった文書：{REQ}（直す記述が無い）" in proc.stdout


def test_edits_that_a_writer_could_not_derive_are_listed_for_the_approval(repo):
    edits = req_edits()
    edits[0] = edit(REQ, "| 第2次へ |", "| 第2次で着手（30文字） |", reason="桁数を足した", derivable=False)
    write_answer(repo, edits)

    proc = apply(repo)

    assert proc.returncode == 0, proc.stderr
    assert f"  - {REQ}：桁数を足した" in proc.stdout


def test_a_second_run_of_the_same_answer_is_refused_and_changes_nothing(repo):
    write_answer(repo, req_edits())
    assert apply(repo).returncode == 0
    after_first = snapshot(repo)

    proc = apply(repo)

    assert proc.returncode == 1
    assert "0回現れます" in proc.stderr
    assert snapshot(repo) == after_first


# ---------- 拒否する入力（文書は1バイトも変わらない） ----------

def two_same_lines(root: Path) -> None:
    write(root / PLAIN, "同じ行\n同じ行\nDEC-300\n")


REJECTED = [
    # (名前, 準備, 編集の組, メッセージ)
    ("old_string_missing", None, [edit(REQ, "文書に無い文字列", "x")], "old_string が文書に0回現れます"),
    ("old_string_twice", two_same_lines, [edit(PLAIN, "同じ行", "別の行")], "old_string が文書に2回現れます"),
    ("old_equals_new", None, [edit(REQ, "| 第2次へ |", "| 第2次へ |")], "old_string と new_string が同じです"),
    ("overlapping_edits", None, [edit(REQ, "| 第2次へ |", "| a |"), edit(REQ, "第2次へ |\n", "b")], "old_string が重なっています"),
    ("version_not_raised", None, [edit(REQ, "| 第2次へ |", "| 第2次で着手 |")], "版が上がっていません（1.11→1.11）"),
    ("history_row_missing", None, [edit(REQ, "version: 1.11", "version: 1.12")], "版が食い違う（Front Matter 1.12／変更履歴の最新 1.11）"),
    ("date_not_updated", None, [e for e in req_edits() if "last_updated" not in e["old_string"]], "日付が食い違う"),
    ("approver_filled_by_the_writer", None, req_edits(approver="ユーザー本人"), "承認者は「（承認待ち）」にしてください"),
    ("status_changed", None, [*req_edits(), edit(REQ, "status: approved", "status: review")], "Front Matter の status を変えています（approved→review）"),
    ("version_lowered", None, req_edits(version="1.10"), "版が上がっていません（1.11→1.10）"),
    ("version_major_part_changed", None, req_edits(version="2.0"), "版の整数部を変えています（1.11→2.0）"),
    ("generated_document", None, [edit("docs/06_Testing/01_Unit/単体テスト仕様書_FUNC-011.md", "SCR-007 の条件", "x")], "書いてよい文書ではありません（台帳から生成される）"),
    ("record_document", None, [edit("docs/05_Development/03_Notes/実装後の振り返り_FUNC-011.md", "SCR-007 を作った", "x")], "書いてよい文書ではありません（過去の事実の記録）"),
    ("ledger_file", None, [edit("ledger/features/FUNC-011.yaml", "feature_id: FUNC-011", "feature_id: FUNC-012")], "書いてよい文書ではありません（台帳）"),
    ("outside_search_range", None, [edit("tools/ledger.py", "import", "x")], "検索の範囲（project_scope.yaml の propagation.searchable_paths）の外か、存在しない文書です"),
    ("missing_document", None, [edit("docs/03_Requirements/無い.md", "a", "b")], "存在しない文書です"),
    ("parent_directory", None, [edit("../outside.md", "a", "b")], "リポジトリの外を指すパスです"),
    ("absolute_path", None, [edit("/etc/hosts", "a", "b")], "リポジトリの外を指すパスです"),
    ("invented_id", None, [*req_edits(row="| INT-002 で直す |")], "リポジトリに無いIDを新しく書いています（INT-002）"),
    ("invalid_yaml_result", None, [edit(STATE, "next: SCR-007 の設計", "next: [SCR-007")], "YAML として読めません"),
]


@pytest.mark.parametrize("prepare, edits, message", [pytest.param(p, e, m, id=n) for n, p, e, m in REJECTED])
def test_invalid_answer_is_refused_and_no_document_changes(repo, prepare, edits, message):
    if prepare:
        prepare(repo)
    write_answer(repo, edits)
    before = snapshot(repo)

    proc = apply(repo)

    assert proc.returncode == 1, proc.stdout
    assert message in proc.stderr
    assert "何も書いていません" in proc.stderr
    assert snapshot(repo) == before


def test_a_status_set_to_approved_on_a_draft_document_is_refused(repo):
    write(repo / "docs/03_Requirements/業務・ユースケース定義.md", document("0.2", "2026-10-16", [("0.2", "2026-10-16", PENDING)], status="draft"))
    edits = [edit("docs/03_Requirements/業務・ユースケース定義.md", "status: draft", "status: approved"),
             edit("docs/03_Requirements/業務・ユースケース定義.md", "version: 0.2", "version: 0.3"),
             edit("docs/03_Requirements/業務・ユースケース定義.md", "last_updated: 2026-10-16", "last_updated: 2026-10-23"),
             edit("docs/03_Requirements/業務・ユースケース定義.md", f"| 0.2 | 2026-10-16 | メイン | 変更 | {PENDING} |",
                  f"| 0.2 | 2026-10-16 | メイン | 変更 | {PENDING} |\n| 0.3 | 2026-10-23 | メイン | x | {PENDING} |")]
    write_answer(repo, edits)
    before = snapshot(repo)

    proc = apply(repo)

    assert proc.returncode == 1
    assert "Front Matter の status を変えています（draft→approved）" in proc.stderr
    assert snapshot(repo) == before


def test_one_bad_edit_keeps_every_document_unchanged(repo):
    write(repo / PLAIN, "何も関係しない\n")
    write_answer(repo, [*req_edits(), edit(PLAIN, "文書に無い文字列", "x")])
    before = snapshot(repo)

    proc = apply(repo)

    assert proc.returncode == 1
    assert "1件" in proc.stderr
    assert snapshot(repo) == before          # 通る側の要件定義書も書かれない


def test_every_problem_is_reported_at_once(repo):
    write_answer(repo, [edit(REQ, "文書に無い文字列", "x"), edit("ledger/features/FUNC-011.yaml", "a", "b"), edit("../x.md", "a", "b")])

    proc = apply(repo)

    assert proc.returncode == 1
    assert "（3件）" in proc.stderr


def test_a_document_with_a_byte_order_mark_is_refused(repo):
    write(repo / PLAIN, b"\xef\xbb\xbfDEC-300 old\n")
    write_answer(repo, [edit(PLAIN, "DEC-300 old", "DEC-300 new")])

    proc = apply(repo)

    assert proc.returncode == 1 and "BOM つき" in proc.stderr
    assert (repo / PLAIN).read_bytes() == b"\xef\xbb\xbfDEC-300 old\n"


def test_a_document_that_is_not_utf8_is_refused(repo):
    write(repo / PLAIN, b"\xff\xfe DEC-300")
    write_answer(repo, [edit(PLAIN, "DEC-300", "x")])

    proc = apply(repo)

    assert proc.returncode == 1 and "UTF-8 の文書ではありません" in proc.stderr


# ---------- 修正案そのものの不備 ----------

@pytest.mark.parametrize("answer, message", [
    ({"decision_id": "DEC-300", "edits": [{"file": REQ, "old_string": "a", "new_string": "b", "reason": "r"}],
      "not_changed": [], "open_questions": []}, "derivable"),
    ({"decision_id": "DEC-300", "edits": [], "not_changed": [], "open_questions": [], "extra": 1}, "extra"),
    ({"decision_id": "300", "edits": [], "not_changed": [], "open_questions": []}, "decision_id"),
    ({"decision_id": "DEC-300", "edits": [edit(REQ, "", "b")], "not_changed": [], "open_questions": []}, "old_string"),
    ({"decision_id": "DEC-300", "edits": [], "not_changed": [], "open_questions": [{"question": "q"}]}, "derivable"),
])
def test_an_answer_that_does_not_fit_the_schema_is_refused(repo, answer, message):
    path = repo / "runs" / "propagation" / "DEC-300" / "answer.yaml"
    write(path, yaml.safe_dump(answer, allow_unicode=True))
    before = snapshot(repo)

    proc = apply(repo)

    assert proc.returncode == 1
    assert message in proc.stderr and "Schema" in proc.stderr
    assert snapshot(repo) == before


def test_an_answer_that_is_not_yaml_is_refused(repo):
    write(repo / "runs" / "propagation" / "DEC-300" / "answer.yaml", "edits: [\n  - {file: x\n")

    proc = apply(repo)

    assert proc.returncode == 1 and "YAML として読めません" in proc.stderr


def test_a_missing_answer_decision_mismatch_and_unknown_decision_are_refused(repo):
    assert "修正案がありません" in apply(repo).stderr

    write_answer(repo, [], decision="DEC-300")
    other = run(repo, "propagate-apply", "DEC-301")
    assert other.returncode == 1 and "修正案がありません" in other.stderr

    write_answer(repo, [], decision="DEC-999")
    unknown = run(repo, "propagate-apply", "DEC-999")
    assert unknown.returncode == 1 and "DEC-999 は意思決定管理表にありません" in unknown.stderr

    mismatch = apply(repo, "--answer", str(repo / "runs" / "propagation" / "DEC-999" / "answer.yaml"))
    assert mismatch.returncode == 1 and "decision_id（DEC-999）が、指定した DEC-300 と違います" in mismatch.stderr


def test_without_a_propagation_setting_nothing_is_applied(repo):
    write_answer(repo, req_edits())
    (repo / "project_scope.yaml").unlink()
    before = snapshot(repo)

    proc = apply(repo)

    assert proc.returncode == 1 and "project_scope.yaml がありません" in proc.stderr
    assert snapshot(repo) == before


@pytest.mark.skipif(os.name != "nt", reason="読み取り専用のファイルへの置き換えが失敗するのは Windows")
def test_a_failure_while_writing_restores_the_documents_already_written(repo):
    write(repo / PLAIN, "DEC-300 old\n")
    locked = repo / "docs/00_ProjectInfo/ロック.md"
    write(locked, "DEC-300 locked\n")
    os.chmod(locked, stat.S_IREAD)
    write_answer(repo, [edit(PLAIN, "DEC-300 old", "DEC-300 new"), edit("docs/00_ProjectInfo/ロック.md", "DEC-300 locked", "DEC-300 changed")])
    try:
        proc = apply(repo)
    finally:
        os.chmod(locked, stat.S_IWRITE | stat.S_IREAD)

    assert proc.returncode == 1
    assert "書いた分は元に戻しました" in proc.stderr
    assert read(repo, PLAIN) == "DEC-300 old\n"
    assert read(repo, "docs/00_ProjectInfo/ロック.md") == "DEC-300 locked\n"
    assert not list(repo.rglob("*.propagate.tmp"))
