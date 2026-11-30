# 検査の説明に、失敗したテストの名前と出力の末尾が残ることの検査。
#
# 以前は、出力の最後の1行だけを残していたため、どのテストが落ちたか追えず、同じテストを単独で再実行していた。
import sys
from pathlib import Path

from conftest import load_ledger, patch_ledger

ROOT = Path(__file__).resolve().parents[2]
ledger = load_ledger(ROOT / "tools" / "ledger.py", "ledger_under_test_check_output")

JUNIT = """<?xml version="1.0"?><testsuites><testsuite>
<testcase classname="tests.test_a" name="test_ok"/>
<testcase classname="tests.test_a" name="test_broken"><failure message="x"/></testcase>
<testcase classname="tests.test_b" name="test_crash"><error message="y"/></testcase>
</testsuite></testsuites>"""

SCRIPT = (
    "import sys\n"
    "open(sys.argv[1], 'w', encoding='utf-8').write(JUNIT)\n"
    "for i in range(30):\n"
    "    print(f'line {i}')\n"
    "print('=== 2 failed, 1 passed ===')\n"
    "sys.exit(1)\n"
)


def component(tmp_path: Path) -> dict:
    script = tmp_path / "fake_pytest.py"
    script.write_text(f"JUNIT = {JUNIT!r}\n" + SCRIPT, encoding="utf-8")
    return {"commands": {"unit_test": [sys.executable, str(script), "{junit}"]}, "check_timeouts": {"unit_test": 60}}


def test_failed_test_names_and_the_output_tail_are_kept(tmp_path):
    passed, desc, statuses = ledger._run_check(tmp_path, component(tmp_path), "unit_test")
    assert passed is False
    assert "失敗したテスト（2件）：tests.test_a::test_broken、tests.test_b::test_crash" in desc
    assert "test_ok" not in desc.split("失敗したテスト")[1].splitlines()[0]
    lines = desc.splitlines()
    assert lines[-1].strip() == "=== 2 failed, 1 passed ==="  # 最後の行は、今までどおり標準出力の最後の行
    tail = [line for line in lines if line.strip().startswith("line ")]
    assert len(tail) == ledger._OUTPUT_TAIL_LINES - 1 and tail[-1].strip() == "line 29"


def test_many_failures_are_cut_with_a_count(tmp_path, monkeypatch):
    patch_ledger(monkeypatch, ledger, "_FAILED_TESTS_SHOWN", 1)
    _passed, desc, _ = ledger._run_check(tmp_path, component(tmp_path), "unit_test")
    assert "失敗したテスト（2件）：tests.test_a::test_broken ほか1件" in desc


def test_a_passing_check_adds_nothing(tmp_path):
    passed, desc, _ = ledger._run_check(tmp_path, {"commands": {"lint": [sys.executable, "-c", "print('fine')"]}}, "lint")
    assert passed is True and "\n" not in desc
