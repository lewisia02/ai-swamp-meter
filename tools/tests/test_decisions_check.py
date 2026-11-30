# decisions.py check（DEC-*の置き換え関係の整合検査）の回帰テスト。
import os
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
DECISIONS_PY = ROOT / "tools" / "decisions.py"

FIXTURE_OK = """# フィクスチャ

## 意思決定

| ID | 決定内容 | 理由 | 検討した他の案 | 決定日 | 決定者 | 関連項目 | 状態 | 置き換え先／元 |
|---|---|---|---|---|---|---|---|---|
| DEC-001 | A | 選択 |  | 2026-09-01 | STK-XX |  | 置換済み | DEC-002 |
| DEC-002 | B | 見直し |  | 2026-09-10 | STK-XX |  | 有効 | DEC-001 |
"""

FIXTURE_NG = """# フィクスチャ

## 意思決定

| ID | 決定内容 | 理由 | 検討した他の案 | 決定日 | 決定者 | 関連項目 | 状態 | 置き換え先／元 |
|---|---|---|---|---|---|---|---|---|
| DEC-001 | A | 選択 |  | 2026-09-01 | STK-XX |  | 有効 |  |
| DEC-002 | B（DEC-001を撤回） | 見直し |  | 2026-09-10 | STK-XX |  | 有効 | DEC-001 |
| DEC-003 | 存在しない参照 | ダミー |  | 2026-09-11 | STK-XX |  | 有効 | DEC-999 |
| DEC-004 | 置換済みなのに参照なし | ダミー |  | 2026-09-12 | STK-XX |  | 置換済み |  |
"""

FIXTURE_NO_COLUMNS = """# フィクスチャ（旧形式・新しい列を持たない）

## 意思決定

| ID | 決定内容 | 理由 | 決定日 | 決定者 | 関連項目 |
|---|---|---|---|---|---|
| DEC-001 | A | 選択 | 2026-09-01 | STK-XX |  |
"""


def run_check(tmp_path, content):
    ledger = tmp_path / "ledger.md"
    ledger.write_text(content, encoding="utf-8")
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"  # Windowsのコンソールコードページ由来の文字化けを避ける
    return subprocess.run(
        [sys.executable, str(DECISIONS_PY), "--ledger", str(ledger), "check"],
        capture_output=True, encoding="utf-8", errors="replace", env=env,
    )


def test_bidirectional_supersede_passes(tmp_path):
    result = run_check(tmp_path, FIXTURE_OK)
    assert result.returncode == 0
    assert "OK" in result.stdout


def test_one_directional_and_missing_reference_fails(tmp_path):
    result = run_check(tmp_path, FIXTURE_NG)
    assert result.returncode == 1
    assert "片方向" in result.stdout
    assert "DEC-999" in result.stdout
    assert "置換済み" in result.stdout


def test_old_format_without_new_columns_is_skipped_not_errored(tmp_path):
    result = run_check(tmp_path, FIXTURE_NO_COLUMNS)
    assert result.returncode == 0
