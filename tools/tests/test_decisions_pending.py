"""decisions.py pending（人の確認が済んでいない決定と、工程が期限の未決事項。残っていれば終了コード1）。

成果物のレビューと工程の終わりに、設計工程の Skill が流す。読めない書き方を「済んだ」と読むと、AIが決めた決定が
人の確認を経ずに後の工程へ渡るので、済んだと読めないものは必ず残りに数える。
"""
import os
import pathlib
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
DECISIONS_PY = ROOT / "tools" / "decisions.py"

TBD_HEAD = "## 未決事項\n\n| ID | 内容 | 担当 | 期限 | 状態 | 関連項目 |\n|---|---|---|---|---|---|\n"
DEC_HEAD = ("## 意思決定\n\n| ID | 決定内容 | 理由 | 検討した他の案 | 決定日 | 決定者 | 承認区分 | 最終判断者の承認 | 関連項目 | 状態 | 置き換え先／元 |\n"
            "|---|---|---|---|---|---|---|---|---|---|---|\n")


def dec(n: int, kind: str, approval: str, body: str = "本文", state: str = "有効") -> str:
    return f"| DEC-{n:03d} | {body} | 理由 |  | 2026-09-01 | STK-XX | {kind} | {approval} | API-XXX | {state} |  |\n"


def tbd(n: int, body: str, due: str, state: str = "Open") -> str:
    return f"| TBD-{n:03d} | {body} | STK-XX | {due} | {state} |  |\n"


def register(decs: str = "", tbds: str = "") -> str:
    return "# 管理表\n\n" + TBD_HEAD + tbds + "\n" + DEC_HEAD + decs


def run(tmp_path, content: str | None, *args: str, command: str = "pending"):
    ledger = tmp_path / "ledger.md"
    if content is not None:
        ledger.write_text(content, encoding="utf-8")
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"  # Windowsのコンソールコードページ由来の文字化けを避ける
    return subprocess.run([sys.executable, str(DECISIONS_PY), "--ledger", str(ledger), command, *args],
                          capture_output=True, encoding="utf-8", errors="replace", env=env)


def listed(result) -> list[str]:
    """出力の行のうち、1件を表す行のID。"""
    return [line[2:].split("｜")[0] for line in result.stdout.splitlines() if line.startswith("- ")]


SETTLED = (dec(1, "個別承認", "承認済み（2026-09-02・STK-XX）") + dec(2, "一括承認", "却下（2026-09-02・STK-XX）")
           + dec(3, "担当判断", "不要") + dec(4, "担当判断（細部）", "承認済み（2026-09-03・STK-XX） 事後確認")
           # 承認区分を語彙の外の言葉で書いた古い管理表：人の諾否・「不要」が記録されていれば、済んでいる
           + dec(10, "ユーザー選択（案のとおり）", "不要（会話で選択）") + dec(11, "", "承認済み（2026-09-02・STK-XX）"))


def test_settled_decisions_leave_nothing(tmp_path):
    result = run(tmp_path, register(SETTLED))
    assert result.returncode == 0, result.stdout + result.stderr
    assert listed(result) == []


@pytest.mark.parametrize("row, title", [
    (dec(9, "個別承認", "要"), "人が決めるもの"),
    (dec(9, "一括承認", ""), "人が決めるもの"),
    (dec(9, "個別承認", "保留（2026-09-02・STK-XX）"), "人が決めるもの"),
    (dec(9, "担当判断", "要（事後にユーザーへ報告）"), "AIが決めたもの"),
    (dec(9, "担当判断（細部）", "要（細部の確認。事後にユーザーへ報告）"), "AIが決めたもの"),
    # 済んだと読めない書き方（誤って通してはいけない入力）
    (dec(9, "個別承認", "不要（細部）"), "人が決めるもの"),          # 人が決める区分に「不要」は書けない
    (dec(9, "担当判断", "保留（2026-09-02・STK-XX）"), "人が決めるもの"),
    (dec(9, "", "要"), "書き方の不備"),
    (dec(9, "未分類", ""), "書き方の不備"),
    (dec(9, "ユーザー選択", "要（あとで確認）"), "書き方の不備"),
    (dec(9, "担当判断", "未"), "書き方の不備"),
    (dec(9, "担当判断", ""), "書き方の不備"),
    (dec(9, "担当判断", "要"), "書き方の不備"),
])
def test_an_unsettled_decision_is_listed_under_its_group(tmp_path, row, title):
    result = run(tmp_path, register(SETTLED + row))
    assert result.returncode == 1, result.stdout + result.stderr
    assert listed(result) == ["DEC-009"]
    assert [line for line in result.stdout.splitlines() if line.startswith("## ")] == [
        next(line for line in result.stdout.splitlines() if title in line)]


def test_withdrawn_and_replaced_decisions_are_not_counted(tmp_path):
    rows = dec(5, "個別承認", "要", body="~~撤回した決定~~") + dec(6, "担当判断", "要（事後にユーザーへ報告）", state="置換済み")
    result = run(tmp_path, register(rows))
    assert result.returncode == 0, result.stdout + result.stderr


def test_phase_adds_the_open_tbds_due_in_that_phase(tmp_path):
    tbds = (tbd(1, "基本設計で決める", "基本設計") + tbd(2, "詳細設計で決める", "詳細設計")
            + tbd(3, "閉じた", "基本設計", state="Closed（DEC-XXX）") + tbd(4, "基本設計の完了までに決める", "基本設計の完了まで"))
    content = register(SETTLED, tbds)
    assert run(tmp_path, content).returncode == 0                      # 工程を渡さなければ、未決事項は見ない
    result = run(tmp_path, content, "--phase", "基本設計")
    assert result.returncode == 1
    assert listed(result) == ["TBD-001", "TBD-004"]
    assert run(tmp_path, content, "--phase", "要件定義").returncode == 0


def test_an_open_tbd_without_a_deadline_is_not_passed(tmp_path):
    """期限が空の未決事項は、どの工程の検査にも掛からずに残り続けるので、不備として出す。番号だけの空欄の行は数えない。"""
    content = register(SETTLED, tbd(1, "期限を書いていない", "") + "| TBD-002 |  |  |  | Open |  |\n")
    result = run(tmp_path, content, "--phase", "要件定義")
    assert result.returncode == 1
    assert listed(result) == ["TBD-001"]


def test_tables_without_rows_are_read_as_empty(tmp_path):
    result = run(tmp_path, register(), "--phase", "要件定義")
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("content", [
    None,                                                                    # 管理表が無い
    "# 管理表\n\n" + TBD_HEAD,                                                # 意思決定の表が無い
    register(SETTLED).replace(" 最終判断者の承認 |", "").replace("| 不要 ", ""),   # 承認の列が無い（列がずれた表）
    "# 管理表\n\n## 意思決定\n\n| ID | 決定内容 | 理由 | 関連項目 |\n|---|---|---|---|\n| DEC-001 | 本文 | 理由 |  |\n",
])
def test_an_unreadable_register_is_an_error_not_ok(tmp_path, content):
    result = run(tmp_path, content)
    assert result.returncode == 2, result.stdout + result.stderr
    assert "OK" not in result.stdout


def test_recording_the_confirmation_clears_the_list(tmp_path):
    """出力が案内する次の手順（approve）を実行すると、確認待ちが消える。"""
    content = register(SETTLED + dec(7, "担当判断", "要（事後にユーザーへ報告）") + dec(8, "個別承認", "要"))
    assert listed(run(tmp_path, content)) == ["DEC-008", "DEC-007"]
    done = run(tmp_path, None, "DEC-007,DEC-008", "--by", "STK-XX", command="approve")
    assert done.returncode == 0, done.stderr
    assert run(tmp_path, None).returncode == 0


@pytest.mark.parametrize("ids", [
    ["DEC-007", "DEC-009"],          # 空白区切り
    ["DEC-007,DEC-009"],             # カンマ区切り
    ["DEC-007", "DEC-009,DEC-009"],  # 混ぜた書き方
])
def test_approve_takes_ids_separated_by_spaces_or_commas(tmp_path, ids):
    """指定した決定だけが承認され、間の DEC-008 は残る（範囲として読まない）。"""
    content = register(SETTLED + "".join(dec(n, "個別承認", "要") for n in (7, 8, 9)))
    run(tmp_path, content)
    done = run(tmp_path, None, *ids, "--by", "STK-XX", command="approve")
    assert done.returncode == 0, done.stderr
    assert listed(run(tmp_path, None)) == ["DEC-008"]


def test_approve_takes_a_range(tmp_path):
    content = register(SETTLED + "".join(dec(n, "個別承認", "要") for n in (7, 8, 9)))
    run(tmp_path, content)
    done = run(tmp_path, None, "DEC-007-008", "--by", "STK-XX", command="approve")
    assert done.returncode == 0, done.stderr
    assert listed(run(tmp_path, None)) == ["DEC-009"]


def test_approve_help_shows_how_to_give_several_ids(tmp_path):
    shown = run(tmp_path, None, "--help", command="approve")
    assert shown.returncode == 0, shown.stderr
    assert "空白区切り" in shown.stdout and "カンマ区切り" in shown.stdout
