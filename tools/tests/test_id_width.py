# IDの連番が1000を超えても、Schemaと検査が拒否しないことを確かめる。
#
# Evidence・Test Caseは、Featureを重ねるとIDが3桁を超える（EVD-1000、UT-1000）。Schemaの
# patternが3桁に固定されていると、record-gate等が「IDがpatternに合わない」と止まる。
from pathlib import Path

from conftest import load_ledger

ledger = load_ledger(Path(__file__).resolve().parents[1] / "ledger.py")


def test_test_case_id_regex_accepts_four_digits():
    assert ledger.TEST_CASE_ID_RE.match("UT-613")
    assert ledger.TEST_CASE_ID_RE.match("UT-1000")
    assert ledger.TEST_CASE_ID_RE.match("IT-1042")
    assert not ledger.TEST_CASE_ID_RE.match("UT-12")


def test_evidence_schema_accepts_four_digits():
    import json
    import re

    schema = json.loads((Path(ledger.__file__).parent / "schemas" / "evidence.schema.json")
                        .read_text(encoding="utf-8"))
    pattern = schema["properties"]["evidence_id"]["pattern"]
    assert re.match(pattern, "EVD-938")
    assert re.match(pattern, "EVD-1009")
    assert not re.match(pattern, "EVD-12")
