# ledger.py _extract_last_yaml_block の回帰テスト。
#
# run-test-analysisは以前、応答の最初のYAMLブロックを検証せずに保存していた
# （複数ブロックがあると結論ではなく途中の下書きを拾う・壊れたYAMLでも気づかない）。
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]
LEDGER_PATH = ROOT / "tools" / "ledger.py"

from conftest import load_ledger  # noqa: E402

ledger = load_ledger(LEDGER_PATH, "ledger_under_test_r20")


def test_picks_last_block_when_multiple_present():
    text = (
        "下書き：\n```yaml\ncandidate_behaviors:\n  - draft\n```\n"
        "結論：\n```yaml\ncandidate_behaviors:\n  - final\n```\n"
    )
    yaml_text, error = ledger._extract_last_yaml_block(text, required_key="candidate_behaviors")
    assert error is None
    assert "final" in yaml_text
    assert "draft" not in yaml_text


def test_missing_block_is_an_error():
    yaml_text, error = ledger._extract_last_yaml_block("応答にYAMLが無い", required_key="candidate_behaviors")
    assert yaml_text is None
    assert "見つかりません" in error


def test_broken_yaml_is_an_error():
    text = "```yaml\n{ broken :::\n```\n"
    yaml_text, error = ledger._extract_last_yaml_block(text, required_key="candidate_behaviors")
    assert yaml_text is None
    assert "読み込めません" in error


def test_missing_required_key_is_an_error():
    text = "```yaml\nsome_other_key: 1\n```\n"
    yaml_text, error = ledger._extract_last_yaml_block(text, required_key="candidate_behaviors")
    assert yaml_text is None
    assert "candidate_behaviors" in error
