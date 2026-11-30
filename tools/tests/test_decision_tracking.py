# 「担当判断・事後にユーザーへ報告」の決定を、確認待ちとして追跡することの回帰テスト（decisions.py）。
#
# 背景：担当判断の決定は、設計書を直して先へ進んだ後にユーザーが確認する約束になっているが、
# 未承認の一覧（list --pending）は個別承認・一括承認しか数えず、確認したかどうかが追跡されなかった。
# 確認されていない決定が、そのまま仕様として下流の作業の根拠になった。
#
# あわせて、表のセルにエスケープされたパイプ（バックスラッシュ＋パイプ）を含む行で、列がずれて
# 別の列を読み書きしていた不具合の回帰テストを置く。
import pathlib
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
DECISIONS_PY = ROOT / "tools" / "decisions.py"
sys.path.insert(0, str(ROOT / "tools"))
import decisions  # noqa: E402

PIPE = "\\|"  # 表のセルの中で使うエスケープされたパイプ

REGISTER = f"""# フィクスチャ

## 意思決定

| ID | 決定内容 | 理由 | 決定日 | 決定者 | 承認区分 | 最終判断者の承認 | 関連項目 |
|---|---|---|---|---|---|---|---|
| DEC-001 | 事後報告の決定 | 細部 | 2026-10-01 | メインセッション | 担当判断（細部） | 要（細部の確認。事後にユーザーへ報告） | SCR-005 |
| DEC-002 | 事前に了承を得た決定 | 細部 | 2026-10-01 | メインセッション | 担当判断（ユーザーが了承） | 要（細部の確認。ユーザーが推奨案の反映で了承） | SCR-005 |
| DEC-003 | 確認済みの決定 | 細部 | 2026-10-01 | メインセッション | 担当判断（細部） | 承認済み（2026-10-02・STK-004） 事後確認 | SCR-005 |
| DEC-004 | パイプを含む `a{PIPE}b` の決定 | 理由 | 2026-10-01 | メインセッション | 担当判断（細部） | 要（細部の確認。事後にユーザーへ報告） | API-007 |
| DEC-005 | 個別承認の決定 | 理由 | 2026-10-01 | STK-004 | 個別承認 | 未 | API-007 |

## 未決事項
"""


@pytest.fixture()
def ledger(tmp_path):
    p = tmp_path / "register.md"
    p.write_text(REGISTER, encoding="utf-8", newline="\n")
    return p


def run(ledger_path, *args):
    return subprocess.run(
        [sys.executable, str(DECISIONS_PY), "--ledger", str(ledger_path), *args],
        capture_output=True, encoding="utf-8", errors="replace",
        env={"PYTHONIOENCODING": "utf-8", "PATH": "", "SYSTEMROOT": __import__("os").environ.get("SYSTEMROOT", "")},
    )


# ---------- 判定 ----------


@pytest.mark.parametrize("kind,approval,expected", [
    ("担当判断（細部）", "要（細部の確認。事後にユーザーへ報告）", True),
    ("担当判断", "要（事後に報告）", True),
    ("担当判断（ユーザーが了承）", "要（細部の確認。ユーザーが推奨案の反映で了承）", False),
    ("担当判断（細部）", "承認済み（2026-10-02・STK-004） 事後確認", False),
    ("担当判断（細部）", "確認済み（2026-10-02・STK-004）事後", False),
    ("担当判断（細部）", "却下（2026-10-02・STK-004）事後", False),
    ("担当判断", "不要", False),
    ("個別承認", "要（事後に報告）", False),  # 事後報告の約束は担当判断だけの区分
])
def test_is_awaiting_confirmation(kind, approval, expected):
    assert decisions.is_awaiting_confirmation(kind, approval) is expected


# ---------- 一覧（反応することを先に確かめる） ----------


def test_pending_list_shows_decisions_awaiting_confirmation(ledger):
    result = run(ledger, "list", "--pending")

    assert result.returncode == 0, result.stderr
    out = result.stdout
    assert "DEC-001" in out and "事後確認待ち" in out
    assert "DEC-004" in out  # エスケープされたパイプを含む行でも、承認列を正しく読める
    assert "DEC-005" in out  # 個別承認は従来どおり未承認として出る
    assert "DEC-002" not in out  # 事前に了承を得たものは出ない
    assert "DEC-003" not in out  # 確認済みは出ない


# ---------- 表の読み書き（エスケープされたパイプ） ----------


def test_escaped_pipe_does_not_shift_columns(ledger):
    rows = {d["id"]: d for d in decisions.read_decisions(ledger)}

    assert rows["DEC-004"]["date"] == "2026-10-01"
    assert rows["DEC-004"]["related"] == "API-007"
    assert rows["DEC-004"]["approval"].startswith("要（")
    assert PIPE in rows["DEC-004"]["body"]


def test_confirm_updates_only_the_approval_cell_and_keeps_other_rows_intact(ledger):
    before = ledger.read_text(encoding="utf-8").split("\n")

    changed = decisions.confirm(ledger, ["DEC-004", "DEC-001"], by="STK-004", date="2026-10-03", note="事後確認")

    assert sorted(changed) == ["DEC-001", "DEC-004"]
    after = ledger.read_text(encoding="utf-8").split("\n")
    diff = [(b, a) for b, a in zip(before, after) if b != a]
    assert len(before) == len(after) and len(diff) == 2
    for b, a in diff:
        # 承認列以外（パイプを含む決定内容を含む）が、1文字も変わらない
        assert a.replace("承認済み（2026-10-03・STK-004） 事後確認", "要（細部の確認。事後にユーザーへ報告）") == b
    rows = {d["id"]: d for d in decisions.read_decisions(ledger)}
    assert rows["DEC-004"]["approval"].startswith("承認済み（2026-10-03・STK-004）")
    assert not decisions.is_awaiting_confirmation(rows["DEC-004"]["kind"], rows["DEC-004"]["approval"])


def test_after_confirmation_the_decision_leaves_the_pending_list(ledger):
    decisions.confirm(ledger, ["DEC-001"], by="STK-004")

    out = run(ledger, "list", "--pending").stdout

    assert "DEC-001" not in out
    assert "DEC-004" in out
