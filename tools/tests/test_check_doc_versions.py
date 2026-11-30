# 手書きの版上げの検査（`ledger.py check-doc-versions`）のテスト。
#
# 読み取りだけのコマンドで、「問題が無い」と言うことが危ない検査。通らない入力（版を上げずに承認済みの本文を変える、
# 版だけ上げて履歴・日付を直さない、整数部を変える、同じ版の行を足す）を先に確かめ、通る入力は「正当な直し」が通ることを見る。
# git が使えないときに「変わった文書は無い」と読まないことも確かめる。隔離した台帳（tools 一式の複製）は洗い出しのテストの部品を使う。
import shutil
import subprocess
from pathlib import Path

import pytest

import test_propagate_pack as pack_tests
from conftest import load_ledger

document, run, write = pack_tests.document, pack_tests.run, pack_tests.write
repo = pack_tests.repo

ledger = load_ledger(Path(__file__).resolve().parents[1] / "ledger.py")

REQ = "docs/03_Requirements/要件定義書.md"
DRAFT = "docs/03_Requirements/下書き.md"
GENERATED = "docs/06_Testing/01_Unit/単体テスト仕様書_FUNC-011.md"
RECORD = "docs/05_Development/03_Notes/実装後の振り返り_FUNC-011.md"
BODY = "| REQ-008 | 貸出履歴検索 | SCR-007 | 第2次へ |\n| AC-022〜023 | REQ-008 | SCR-007 | 第1次では満たさない |\n"
CHANGED_BODY = BODY.replace("第2次へ", "第2次で着手")
ROWS = [("1.10", "2026-10-08", "ユーザー本人"), ("1.11", "2026-10-16", "ユーザー本人")]
NEW_ROW = ("1.12", "2026-10-23", "（承認待ち）")


def git(root: Path, *args: str) -> None:
    done = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=root, capture_output=True)
    assert done.returncode == 0, done.stderr


@pytest.fixture()
def committed(repo):
    """文書をコミットした隔離した台帳。以後の変更が「HEAD から変わった」になる。"""
    write(repo / DRAFT, document("0.1", "2026-10-01", [("0.1", "2026-10-01", "（作成中）")], status="draft"))
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    return repo


def check(root: Path, *args: str):
    return run(root, "check-doc-versions", *args)


def put(root: Path, rel: str, version: str, updated: str, rows, body: str, status: str = "approved") -> None:
    write(root / rel, document(version, updated, rows, status=status, body=body))


# ---------- 通る入力 ----------

def test_nothing_changed_is_reported_as_nothing_to_check(committed):
    proc = check(committed)

    assert proc.returncode == 0, proc.stderr
    assert "対象の文書はありません" in proc.stdout


def test_a_body_change_with_the_version_the_date_and_the_history_all_raised_passes(committed):
    put(committed, REQ, "1.12", "2026-10-23", [*ROWS, NEW_ROW], CHANGED_BODY)

    proc = check(committed)

    assert proc.returncode == 0, proc.stderr
    assert "問題はありません（見た文書 1件）" in proc.stdout


def test_filling_in_the_approver_without_a_version_change_passes(committed):
    # 承認の後に「（承認待ち）」を書き換える直し：変更履歴の行だけが変わり、本文は変わらない
    put(committed, REQ, "1.11", "2026-10-16", [ROWS[0], ("1.11", "2026-10-16", "ユーザー本人（再承認）")], BODY)

    assert check(committed).returncode == 0


def test_a_draft_document_may_change_its_body_without_raising_the_version(committed):
    put(committed, DRAFT, "0.1", "2026-10-01", [("0.1", "2026-10-01", "（作成中）")], "書き足した\n", status="draft")

    proc = check(committed)

    assert proc.returncode == 0, proc.stderr
    assert "見た文書 1件" in proc.stdout


def test_several_rows_for_a_version_before_1_0_are_not_a_duplicate(committed):
    rows = [("0.1", "2026-10-01", "（作成中）"), ("0.1", "2026-10-01", "（作成中）")]
    put(committed, DRAFT, "0.1", "2026-10-01", rows, "書き足した\n", status="draft")

    assert check(committed).returncode == 0


def test_documents_that_are_generated_or_past_records_are_not_checked(committed):
    put(committed, GENERATED, "1.0", "2026-01-01", [("9.9", "2026-12-31", "（作成中）")], "変わった\n")
    put(committed, RECORD, "1.0", "2026-01-01", [("9.9", "2026-12-31", "（作成中）")], "変わった\n")

    proc = check(committed)

    assert proc.returncode == 0, proc.stderr
    assert "対象の文書はありません" in proc.stdout


def test_a_document_without_front_matter_is_outside_the_check(committed):
    write(committed / "docs/00_ProjectInfo/メモ.md", "ただのメモ\n")

    assert check(committed).returncode == 0


# ---------- 通さない入力 ----------

def test_changing_an_approved_body_without_raising_the_version_is_refused(committed):
    put(committed, REQ, "1.11", "2026-10-16", ROWS, CHANGED_BODY)

    proc = check(committed)

    assert proc.returncode == 1
    assert f"{REQ}：版が上がっていません（1.11→1.11）" in proc.stderr
    assert "承認済みの文書の本文を変えています" in proc.stderr


def test_lowering_the_version_of_an_approved_document_is_refused(committed):
    put(committed, REQ, "1.10", "2026-10-08", ROWS[:1], CHANGED_BODY)

    proc = check(committed)

    assert proc.returncode == 1
    assert "版が上がっていません（1.11→1.10）" in proc.stderr


def test_changing_the_integer_part_after_approval_is_refused(committed):
    put(committed, REQ, "2.0", "2026-10-23", [*ROWS, ("2.0", "2026-10-23", "（承認待ち）")], CHANGED_BODY)

    proc = check(committed)

    assert proc.returncode == 1
    assert "版の整数部を変えています（1.11→2.0）" in proc.stderr


def test_raising_the_version_without_a_history_row_is_refused(committed):
    put(committed, REQ, "1.12", "2026-10-23", ROWS, CHANGED_BODY)

    proc = check(committed)

    assert proc.returncode == 1
    assert "版が食い違う（Front Matter 1.12／変更履歴の最新 1.11）" in proc.stderr


def test_raising_the_version_without_updating_the_date_is_refused(committed):
    put(committed, REQ, "1.12", "2026-10-16", [*ROWS, NEW_ROW], CHANGED_BODY)

    proc = check(committed)

    assert proc.returncode == 1
    assert "日付が食い違う（last_updated 2026-10-16／変更履歴の最新 2026-10-23）" in proc.stderr


def test_adding_a_history_row_with_an_existing_version_number_is_refused(committed):
    # 冒頭の版が上がらないまま、重複した番号で承認を記録した型
    put(committed, REQ, "1.11", "2026-10-16", [*ROWS, ("1.11", "2026-10-16", "（承認待ち）")], BODY)

    proc = check(committed)

    assert proc.returncode == 1
    assert "同じ版 1.11 の行が 2 行あります" in proc.stderr


def test_a_duplicate_that_was_already_committed_is_not_blamed_on_a_later_edit(committed):
    rows = [*ROWS, ("1.11", "2026-10-16", "ユーザー本人")]
    put(committed, REQ, "1.11", "2026-10-16", rows, BODY)
    git(committed, "add", "-A")
    git(committed, "commit", "-q", "-m", "legacy duplicate")
    put(committed, REQ, "1.12", "2026-10-23", [*rows, NEW_ROW], CHANGED_BODY)

    proc = check(committed)

    assert proc.returncode == 0, proc.stderr


def test_a_new_document_is_checked_too(committed):
    put(committed, "docs/03_Requirements/新規.md", "0.1", "2026-10-01", [("0.1", "2026-10-02", "（作成中）")], "新規\n", status="draft")

    proc = check(committed)

    assert proc.returncode == 1
    assert "docs/03_Requirements/新規.md：日付が食い違う" in proc.stderr


def test_several_problems_are_all_listed(committed):
    put(committed, REQ, "1.11", "2026-10-16", ROWS, CHANGED_BODY)
    put(committed, "docs/03_Requirements/新規.md", "0.1", "2026-10-01", [("0.1", "2026-10-02", "（作成中）")], "新規\n", status="draft")

    proc = check(committed)

    assert proc.returncode == 1
    assert "2件の問題があります" in proc.stderr
    assert "版が上がっていません" in proc.stderr and "新規.md：日付が食い違う" in proc.stderr


def test_a_failing_git_is_an_error_not_an_empty_list_of_changes(committed):
    shutil.rmtree(committed / ".git", onerror=lambda f, p, e: (Path(p).chmod(0o700), f(p)))
    put(committed, REQ, "1.11", "2026-10-16", ROWS, CHANGED_BODY)

    proc = check(committed)

    assert proc.returncode == 1
    assert "git" in proc.stderr and "失敗しました" in proc.stderr
    assert "問題はありません" not in proc.stdout


def test_all_also_reports_a_mismatch_that_is_already_committed(committed):
    put(committed, REQ, "1.11", "2026-09-01", ROWS, BODY)
    git(committed, "add", "-A")
    git(committed, "commit", "-q", "-m", "legacy mismatch")

    assert check(committed).returncode == 0                  # 既定は、変えた文書だけ
    proc = check(committed, "--all")

    assert proc.returncode == 1
    assert f"{REQ}：日付が食い違う（last_updated 2026-09-01／変更履歴の最新 2026-10-16）" in proc.stderr


def test_all_does_not_report_old_duplicate_rows_of_an_unchanged_document(committed):
    put(committed, REQ, "1.11", "2026-10-16", [*ROWS, ("1.11", "2026-10-16", "ユーザー本人")], BODY)
    git(committed, "add", "-A")
    git(committed, "commit", "-q", "-m", "legacy duplicate")

    assert check(committed, "--all").returncode == 0


# ---------- 判定の部品 ----------

def test_the_body_comparison_ignores_the_front_matter_the_history_rows_and_line_endings():
    old = document("1.11", "2026-10-16", ROWS, body=BODY)
    new = document("1.12", "2026-10-23", [*ROWS, NEW_ROW], body=BODY).replace("\n", "\r\n")

    assert ledger.body_without_meta(old) == ledger.body_without_meta(new)


@pytest.mark.parametrize("changed", [CHANGED_BODY, BODY + "追記\n", BODY.replace("REQ-008", "REQ-009", 1)])
def test_the_body_comparison_sees_any_change_outside_the_history(changed):
    assert ledger.body_without_meta(document("1.11", "2026-10-16", ROWS, body=BODY)) != \
        ledger.body_without_meta(document("1.11", "2026-10-16", ROWS, body=changed))


def test_text_after_the_history_table_still_counts_as_body():
    base = document("1.11", "2026-10-16", ROWS, body=BODY)

    assert ledger.body_without_meta(base + "\n## 付録\n\n追記\n") != ledger.body_without_meta(base)


def test_duplicate_versions_counts_rows_and_skips_versions_before_1_0():
    text = document("1.2", "2026-10-16", [("0.1", "d", "（作成中）"), ("0.1", "d", "（作成中）"), ("1.1", "d", "（作成中）"), ("1.1", "d", "（作成中）"), ("1.1", "d", "（作成中）"), ("1.2", "d", "（作成中）")])

    assert ledger.duplicate_versions(text) == {(1, 1): 3}
